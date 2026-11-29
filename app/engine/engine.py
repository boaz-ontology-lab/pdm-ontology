"""조회 엔진. 객체 하나(get), 객체 목록(list), 링크 따라가기(follow, links), 시계열(series)을
DB에서 읽는다.

응답 모양은 docs/api.md 2절 "객체 표현"이다.

조회 정책(#19, 결정 22)은 for_actor로 얻은 엔진에만 걸린다. 조회 API는 요청마다 실행자의 엔진을
쓰고, 액션 엔진의 식 평가기(EngineResolver)는 정책 없는 엔진을 쓴다. 액션의 대상과 입력이 보이는지는
액션 엔진이 Visibility로 따로 본다. 보이지 않는 객체는 없는 객체와 같다(get이 None, require가 404).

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
from app.engine.access import Access, default_policy
from app.engine.query import ListQuery, QueryError, Statement
from app.engine.spec import Link, ObjectType, Ontology, Series
from app.policy.policy import Policy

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
    masked: tuple[str, ...] = ()  # 정책으로 가린 속성. properties의 값은 None이다
    # 가린 속성의 원래 값. 응답에는 나가지 않고, 링크와 시계열을 따라갈 때만 쓴다
    hidden: Mapping[str, Any] = field(default_factory=dict, compare=False, repr=False)

    def values(self) -> Mapping[str, Any]:
        """가리기 전의 저장 속성 값. 키 컬럼을 가려도 링크가 0건이 되지 않게 한다."""
        return {**self.properties, **self.hidden} if self.hidden else self.properties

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
    policy: Mapping[str, Any] = field(default_factory=dict)  # explain의 policy. 걸린 정책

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
    policy: Mapping[str, Any] = field(default_factory=dict)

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
    masked: tuple[str, ...] = ()  # 정책으로 가린 필드. 값은 null이다
    policy: Mapping[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {
            "from": {"type": self.source.type, "id": self.source.id},
            "series": self.series.name,
            "range": {"from": _json(self.start), "to": _json(self.end)},
            "total": len(self.items),
            "items": [{k: _json(v) for k, v in row.items()} for row in self.items],
            "masked": list(self.masked),
        }


class QueryEngine:
    def __init__(
        self,
        ontology: Ontology,
        conn: psycopg.Connection,
        clock: Callable[[], datetime] = fixed_clock,
        policy: Policy | None = None,
    ) -> None:
        """policy는 for_actor가 쓴다. 주지 않으면 ontology/policies.yaml을 읽는다."""
        self.ontology = ontology
        self.conn = conn
        self.clock = clock
        self.policy = policy
        self.access = Access.unrestricted(ontology.objects)

    def for_actor(self, actor: Mapping[str, Any]) -> QueryEngine:
        """actor(User 속성: role, vendorId)가 볼 수 있는 것만 읽는 엔진. 연결과 시계는 같다.

        정책이 없는 역할(policies.yaml에 없는 역할)이면 지금 엔진과 같은 결과다.
        """
        policy = self._policy()
        scoped = QueryEngine(self.ontology, self.conn, self.clock, policy)
        scoped.access = Access(policy.for_role(actor.get("role")), actor, self.ontology.objects)
        return scoped

    def actor_attributes(self) -> tuple[str, ...]:
        """for_actor가 actor에서 읽는 User 속성. role과 행 필터 규칙이 쓰는 속성(vendorId)이다."""
        attrs = {
            attr
            for role in self._policy().roles.values()
            for rules in role.rules_by_table.values()
            for rule in rules
            for _, attr in rule.where
        }
        return ("role", *sorted(attrs - {"role"}))

    def _policy(self) -> Policy:
        return self.policy if self.policy is not None else default_policy()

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
        statement = q.select_by_id(obj, object_id, self.access)
        rows = self._fetch(q.with_clock(statement, self.clock(), self.access))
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
        statement = q.select_derived(obj, name, record.id, self.access)
        statement = q.with_clock(statement, self.clock(), self.access)
        rows = self._fetch(statement)
        if not rows:
            raise QueryError("NOT_FOUND", f"{record.type}({record.id})가 없어졌습니다")
        return rows[0][name]

    def list(self, type_name: str, params: Mapping[str, str] | ListQuery | None = None) -> Page:
        """객체 목록. params는 쿼리 문자열 그대로(필터, sort, limit, offset)이거나 ListQuery다."""
        obj = self.object_type(type_name)
        params = self._list_query(obj, params)
        now, access = self.clock(), self.access
        with self._snapshot():
            count = q.count_list(obj, params, access=access)
            total = self._fetch(q.with_clock(count, now, access))[0]["count"]
            statement = q.with_clock(q.select_list(obj, params, access=access), now, access)
            items = tuple(self._record(obj, r) for r in self._fetch(statement))
        return Page(
            type=type_name,
            total=total,
            items=items,
            statement=statement,
            policy=access.explain(obj.source),
        )

    def _list_query(
        self, obj: ObjectType, params: Mapping[str, str] | ListQuery | None
    ) -> ListQuery:
        """쿼리 문자열을 읽는다. 정책으로 가린 속성으로 거르거나 정렬하면 INVALID_FILTER다."""
        masked = frozenset(self.access.masked_properties(obj))
        if isinstance(params, ListQuery):
            q.check_masked(params, masked)
            return params
        return q.parse_list_query(obj, params or {}, masked)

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
        now, access = self.clock(), self.access
        with self._snapshot():
            source = self.require(type_name, object_id)
            params = self._list_query(to, params)
            scope = self._link_scope(source, link)
            count = q.count_list(to, params, scope, access)
            total = self._fetch(q.with_clock(count, now, access))[0]["count"]
            statement = q.with_clock(q.select_list(to, params, scope, access), now, access)
            items = tuple(self._record(to, r) for r in self._fetch(statement))
        return LinkPage(
            source=source,
            link=link,
            total=total,
            items=items,
            statement=statement,
            policy=access.explain(to.source),
        )

    def series(
        self,
        type_name: str,
        object_id: Any,
        series_name: str,
        params: Mapping[str, str] | None = None,
    ) -> SeriesPage:
        """시계열 API. params는 from, to다 (query.parse_series_range).

        정책으로 가린 필드는 null이고 masked에 이름이 들어간다. 시각은 그대로 보인다.
        """
        series = self.object_type(type_name).timeseries.get(series_name)
        if series is None:
            raise QueryError("NOT_FOUND", f"{type_name}에 시계열 {series_name}이 없습니다")
        with self._snapshot():
            source = self.require(type_name, object_id)
            start, end = q.parse_series_range(params or {}, self.clock())
            statement = q.select_series(series, source.values(), start, end, self.access)
            statement = q.with_actor(statement, self.access)
            items = tuple(self._fetch(statement))
        return SeriesPage(
            source=source,
            series=series,
            start=start,
            end=end,
            items=items,
            statement=statement,
            masked=self.access.masked_fields(series),
            policy=self.access.explain(series.source),
        )

    def _link_items(
        self, source: ObjectRecord, link: Link, params: ListQuery
    ) -> tuple[ObjectRecord, ...]:
        to = self.object_type(link.to_type)
        statement = q.select_list(to, params, self._link_scope(source, link), self.access)
        statement = q.with_clock(statement, self.clock(), self.access)
        return tuple(self._record(to, r) for r in self._fetch(statement))

    def _link_scope(self, source: ObjectRecord, link: Link) -> q.Clause:
        original_from, original_to = (
            (link.to_type, link.from_type) if link.inverse_of else (link.from_type, link.to_type)
        )
        ends = {"from": self.object_type(original_from), "to": self.object_type(original_to)}
        return q.link_scope(link, ends, source.values(), self.access)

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

    def _record(self, obj: ObjectType, row: Mapping[str, Any]) -> ObjectRecord:
        """가린 속성은 properties에서 None이고 원래 값은 hidden에 둔다. id는 원래 값이다."""
        masked = self.access.masked_properties(obj)
        return ObjectRecord(
            type=obj.name,
            id=row[obj.primary_key],
            properties={name: None if name in masked else row[name] for name in obj.properties},
            derived={name: row[name] for name in obj.derived},
            masked=masked,
            hidden={name: row[name] for name in masked},
        )


def _json(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    return value
