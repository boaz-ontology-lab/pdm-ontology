"""조회 엔진. 객체 하나(get), 객체 목록(list), 링크 따라가기(follow, links), 시계열(series)을
DB에서 읽는다.

응답 모양은 docs/api.md 2절 "객체 표현"이다. masked(#19)는 아직 비어 있다.

파생 속성은 조회할 때마다 SQL로 계산한다 (결정 11, 12). 현재 시각은 생성자에 넘긴 clock에서만 얻고,
한 번의 호출(get, list, links) 안에서는 같은 시각을 쓴다.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row

from app.engine import query as q
from app.engine.query import ListQuery, QueryError, Statement
from app.engine.spec import Link, ObjectType, Ontology, Series

# 결정 7의 기준 시각. A의 가상 시계(#28)가 생기면 그 now를 QueryEngine에 넘긴다
BASE_TIME = datetime(2016, 1, 1, 6, 0)


def fixed_clock() -> datetime:
    return BASE_TIME


class LinkCardinalityError(LookupError):
    """객체 하나로 이어져야 할 링크에 여러 건이 걸렸다. 스펙이나 데이터가 틀린 경우다."""


@dataclass(frozen=True)
class ObjectRecord:
    type: str
    id: Any
    properties: Mapping[str, Any]
    derived: Mapping[str, Any] = field(default_factory=dict)
    masked: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "id": self.id,
            "properties": {k: _json(v) for k, v in self.properties.items()},
            "derived": {k: _json(v) for k, v in self.derived.items()},
            "masked": list(self.masked),
        }


@dataclass(frozen=True)
class Page:
    type: str
    total: int
    items: tuple[ObjectRecord, ...]
    statement: Statement  # explain용. QueryEngine.render로 문자열로 바꾼다

    def to_json(self) -> dict[str, Any]:
        return {"type": self.type, "total": self.total, "items": [i.to_json() for i in self.items]}


@dataclass(frozen=True)
class LinkPage:
    """GET /objects/{type}/{id}/links/{link}의 응답. 객체 하나로 이어지는 링크도 목록으로 준다."""

    source: ObjectRecord
    link: Link
    total: int
    items: tuple[ObjectRecord, ...]
    statement: Statement

    def to_json(self) -> dict[str, Any]:
        return {
            "from": {"type": self.source.type, "id": self.source.id},
            "link": self.link.name,
            "to": self.link.to_type,
            "total": self.total,
            "items": [i.to_json() for i in self.items],
        }


@dataclass(frozen=True)
class SeriesPage:
    """GET /objects/{type}/{id}/{시계열}의 응답. 범위는 start < 시각 <= end다."""

    source: ObjectRecord
    series: Series
    start: datetime
    end: datetime
    items: tuple[Mapping[str, Any], ...]
    statement: Statement

    def to_json(self) -> dict[str, Any]:
        return {
            "from": {"type": self.source.type, "id": self.source.id},
            "series": self.series.name,
            "range": {"from": _json(self.start), "to": _json(self.end)},
            "total": len(self.items),
            "items": [{k: _json(v) for k, v in row.items()} for row in self.items],
            "masked": [],
        }


class QueryEngine:
    def __init__(
        self,
        ontology: Ontology,
        conn: psycopg.Connection,
        clock: Callable[[], datetime] = fixed_clock,
    ) -> None:
        self.ontology = ontology
        self.conn = conn
        self.clock = clock

    def object_type(self, type_name: str) -> ObjectType:
        obj = self.ontology.object(type_name)
        if obj is None:
            raise QueryError("NOT_FOUND", f"객체 타입 {type_name}이 없습니다")
        return obj

    def get(self, type_name: str, object_id: Any) -> ObjectRecord | None:
        """primary key로 객체 하나를 찾는다. 없으면 None. 경로에서 온 문자열 id도 받는다."""
        obj = self.object_type(type_name)
        key = obj.key
        if isinstance(object_id, str) and (key.type != "string" or "\x00" in object_id):
            try:
                object_id = q.coerce(key, object_id)
            except QueryError:
                message = (
                    f"{type_name}의 id에 NUL 문자가 있습니다"
                    if "\x00" in object_id
                    else f"{type_name}의 id는 {key.type}입니다 ('{object_id}')"
                )
                detail = {"field": "id", "problem": message, "value": object_id}
                raise QueryError(
                    "INVALID_INPUT", message, [{"code": "INVALID_INPUT", "detail": detail}]
                ) from None
        rows = self._fetch(q.with_clock(q.select_by_id(obj, object_id), self.clock()))
        return self._record(obj, rows[0]) if rows else None

    def require(self, type_name: str, object_id: Any) -> ObjectRecord:
        """get과 같지만 없으면 NOT_FOUND다."""
        record = self.get(type_name, object_id)
        if record is None:
            raise QueryError("NOT_FOUND", f"{type_name} {object_id}이 없습니다")
        return record

    def derived_value(self, record: ObjectRecord, name: str) -> Any:
        """record의 파생 속성 name을 지금 다시 계산한다.

        record.derived는 읽은 시점의 값이다. 액션 엔진은 effect 뒤에 같은 트랜잭션에서
        같은 객체의 파생 속성을 다시 읽으므로, 식 평가기는 이 메서드로 매번 계산한다.
        """
        obj = self.object_type(record.type)
        statement = q.with_clock(q.select_derived(obj, name, record.id), self.clock())
        rows = self._fetch(statement)
        if not rows:
            raise QueryError("NOT_FOUND", f"{record.type}({record.id})가 없어졌습니다")
        return rows[0][name]

    def list(self, type_name: str, params: Mapping[str, str] | ListQuery | None = None) -> Page:
        """객체 목록. params는 쿼리 문자열 그대로(필터, sort, limit, offset)이거나 ListQuery다."""
        obj = self.object_type(type_name)
        if not isinstance(params, ListQuery):
            params = q.parse_list_query(obj, params or {})
        now = self.clock()
        with self._snapshot():
            total = self._fetch(q.with_clock(q.count_list(obj, params), now))[0]["count"]
            statement = q.with_clock(q.select_list(obj, params), now)
            items = tuple(self._record(obj, r) for r in self._fetch(statement))
        return Page(type=type_name, total=total, items=items, statement=statement)

    def link(self, type_name: str, link_name: str) -> Link:
        link = self.ontology.link(self.object_type(type_name).name, link_name)
        if link is None:
            raise QueryError("NOT_FOUND", f"{type_name}에 링크 {link_name}이 없습니다")
        return link

    def follow(
        self, source: ObjectRecord, link_name: str
    ) -> list[ObjectRecord] | ObjectRecord | None:
        """식 평가기가 x.링크를 부를 때.

        1:N이면 목록(primary key 오름차순), 아니면 객체 하나나 None.
        """
        link = self.link(source.type, link_name)
        items = self._link_items(source, link, q.ALL)
        if link.many:
            return list(items)
        if len(items) > 1:
            raise LinkCardinalityError(
                f"{source.type}({source.id}).{link.name}은 {link.cardinality}인데 "
                f"{len(items)}건이 이어집니다"
            )
        return items[0] if items else None

    def links(
        self,
        type_name: str,
        object_id: Any,
        link_name: str,
        params: Mapping[str, str] | ListQuery | None = None,
    ) -> LinkPage:
        """링크 API. params는 도착 객체 타입의 필터, sort, limit, offset이다."""
        link = self.link(type_name, link_name)
        to = self.object_type(link.to_type)
        now = self.clock()
        with self._snapshot():
            source = self.require(type_name, object_id)
            if not isinstance(params, ListQuery):
                params = q.parse_list_query(to, params or {})
            scope = self._link_scope(source, link)
            total = self._fetch(q.with_clock(q.count_list(to, params, scope), now))[0]["count"]
            statement = q.with_clock(q.select_list(to, params, scope), now)
            items = tuple(self._record(to, r) for r in self._fetch(statement))
        return LinkPage(source=source, link=link, total=total, items=items, statement=statement)

    def series(
        self,
        type_name: str,
        object_id: Any,
        series_name: str,
        params: Mapping[str, str] | None = None,
    ) -> SeriesPage:
        """시계열 API. params는 from, to다 (query.parse_series_range)."""
        series = self.object_type(type_name).timeseries.get(series_name)
        if series is None:
            raise QueryError("NOT_FOUND", f"{type_name}에 시계열 {series_name}이 없습니다")
        with self._snapshot():
            source = self.require(type_name, object_id)
            start, end = q.parse_series_range(params or {}, self.clock())
            statement = q.select_series(series, source.properties, start, end)
            items = tuple(self._fetch(statement))
        return SeriesPage(
            source=source, series=series, start=start, end=end, items=items, statement=statement
        )

    def _link_items(
        self, source: ObjectRecord, link: Link, params: ListQuery
    ) -> tuple[ObjectRecord, ...]:
        to = self.object_type(link.to_type)
        statement = q.select_list(to, params, self._link_scope(source, link))
        statement = q.with_clock(statement, self.clock())
        return tuple(self._record(to, r) for r in self._fetch(statement))

    def _link_scope(self, source: ObjectRecord, link: Link) -> q.Clause:
        original_from, original_to = (
            (link.to_type, link.from_type) if link.inverse_of else (link.from_type, link.to_type)
        )
        ends = {"from": self.object_type(original_from), "to": self.object_type(original_to)}
        return q.link_scope(link, ends, source.properties)

    @contextmanager
    def _snapshot(self) -> Iterator[None]:
        """여러 문장(대상 객체, total, items)을 한 스냅샷에서 읽는다.

        autocommit 연결(API 세션)이고 열린 트랜잭션이 없으면 읽기 전용 REPEATABLE READ 트랜잭션을
        열고 닫는다. 문장마다 커밋하면 그 사이에 다른 요청이 커밋한 행이 한 문장에만 보여 total과
        items가 어긋난다. 이미 트랜잭션 안이면(액션의 store.transaction(), autocommit이 아닌 테스트
        연결) 그 트랜잭션을 그대로 쓴다. autocommit 연결은 트랜잭션 안에서도 autocommit이 True라
        연결 모드만으로는 가릴 수 없다.
        """
        idle = self.conn.info.transaction_status == TransactionStatus.IDLE
        if not (self.conn.autocommit and idle):
            yield
            return
        with self.conn.transaction():
            self.conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            yield

    def render(self, statement: Statement) -> str:
        """파라미터를 채운 SQL 문자열.

        explain에서 사람에게 보여 주는 용도이고 실행에는 쓰지 않는다.
        """
        return psycopg.ClientCursor(self.conn).mogrify(statement.sql, statement.params)

    def _fetch(self, statement: Statement) -> list[dict[str, Any]]:
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(statement.sql, statement.params)
            return cur.fetchall()

    @staticmethod
    def _record(obj: ObjectType, row: Mapping[str, Any]) -> ObjectRecord:
        return ObjectRecord(
            type=obj.name,
            id=row[obj.primary_key],
            properties={name: row[name] for name in obj.properties},
            derived={name: row[name] for name in obj.derived},
        )


def _json(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    return value
