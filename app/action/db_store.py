"""액션 엔진의 Store를 Postgres로 구현한다.

읽기는 조회 엔진(app/engine)에 맡긴다. 객체는 조회 엔진의 ObjectRecord이고, 링크와 파생 속성도
조회 엔진이 SQL로 계산한다. 이 파일은 쓰기(create, update), 트랜잭션, 감사 로그만 더한다.

쓰는 곳은 ontology/objects.yaml 머리말의 "쓰기" 규칙을 따른다.
  - write가 있으면 write.table, 없고 source가 ops 테이블이면 source. 그 밖의 객체는 쓸 수 없다
  - 쓸 수 있는 속성은 write.fields. write가 없으면 primary key를 뺀 properties 전부
  - create는 INSERT 뒤 source에서 다시 읽는다 (core.maintenance의 source: ACTION처럼 뷰가 붙이는 값)
  - update는 source가 곧 쓰는 테이블이면 UPDATE, 아니면 primary key로 upsert한다
    (첫 재가동 때 ops.machine_state에 행이 생긴다)

ObjectRecord는 읽은 순간의 값을 담고 바뀌지 않는다. 파생 속성은 EngineResolver가 부를 때마다
다시 계산하지만, 저장 속성(작업지시 status 등)은 그렇지 않다. 그래서 트랜잭션 안에서 무언가를
쓴 뒤에는 attr, properties가 객체를 (타입, id)로 다시 읽는다. observe와 remaining이 이 값을 쓴다.

연결은 autocommit이어야 한다. 액션의 쓰기는 transaction() 블록 하나로 묶이고, 감사 로그는 그
밖에서 한 문장으로 커밋된다. 연결 하나는 한 번에 요청 하나만 쓴다 (app/main.py가 요청마다 연다).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import fields
from typing import Any

import psycopg
from psycopg import errors, sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app import db
from app.action.expr import ExprError
from app.action.store import AuditEntry, AuditRecord, StoreConflict
from app.engine.engine import ObjectRecord, QueryEngine
from app.engine.resolver import EngineResolver
from app.engine.spec import ObjectType

# 부분 유니크 인덱스(db/05_ops.sql)에 걸린 테이블 → 거부 코드. 사전조건 검사를 함께 통과한
# 동시 요청만 여기에 걸린다. 그 밖의 유니크 위반은 엔진 버그라 그대로 올린다
CONFLICTS = {
    "inspection_requests": "DUPLICATE_REQUEST",  # 설비마다 REQUESTED 하나
    "work_orders": "OPEN_WORK_ORDER",  # 설비, 부품마다 OPEN 하나
    "maintenance_log": "INVALID_STATE",  # 작업지시 하나에 교체 기록 하나 (이미 완료됨)
}

AUDIT_COLUMNS = tuple(f.name for f in fields(AuditRecord))
JSON_COLUMNS = {"input", "response"}


class DbStore:
    def __init__(self, engine: QueryEngine) -> None:
        if not engine.conn.autocommit:
            raise ValueError("DbStore는 autocommit 연결이 필요합니다 (db_store.connect())")
        self.engine = engine
        self.conn = engine.conn
        self.resolver = EngineResolver(engine)
        # 트랜잭션 안에서 쓴 횟수. 0보다 크면 읽어 둔 ObjectRecord가 낡았을 수 있다
        self._writes = 0
        self._fresh: dict[tuple[str, Any], tuple[int, ObjectRecord]] = {}

    # ---- Resolver ----------------------------------------------------------

    def has_type(self, type_name: str) -> bool:
        return self.resolver.has_type(type_name)

    def get(self, type_name: str, object_id: Any) -> ObjectRecord | None:
        return self.resolver.get(type_name, object_id)

    def attr(self, obj: Any, name: str) -> Any:
        return self.resolver.attr(self._latest(obj), name)

    # ---- Store -------------------------------------------------------------

    def is_object(self, value: Any) -> bool:
        return isinstance(value, ObjectRecord)

    def ref(self, obj: ObjectRecord) -> tuple[str, Any]:
        return obj.type, obj.id

    def properties(self, obj: ObjectRecord) -> dict[str, Any]:
        return dict(self._latest(obj).properties)

    def create(self, type_name: str, values: Mapping[str, Any]) -> ObjectRecord:
        obj = self.engine.object_type(type_name)
        table, _ = self._target(obj, values)
        names = list(values)
        query = sql.SQL("INSERT INTO {table} ({columns}) VALUES ({values}) RETURNING {key}").format(
            table=table,
            columns=sql.SQL(", ").join(_column(obj, n) for n in names),
            values=sql.SQL(", ").join(sql.Placeholder() * len(names)),
            key=_column(obj, obj.primary_key),
        )
        row = self._write(query, [_param(obj, n, values[n]) for n in names])
        record = self.engine.get(type_name, row[0])
        if record is None:  # source가 방금 넣은 행을 보여 주지 않는다. objects.yaml이 틀렸다
            raise LookupError(f"{type_name} {row[0]}을 넣었지만 {obj.source}에서 보이지 않습니다")
        return record

    def update(self, obj: ObjectRecord, values: Mapping[str, Any]) -> None:
        spec = self.engine.object_type(obj.type)
        table, upsert = self._target(spec, values)
        key = _column(spec, spec.primary_key)
        names = list(values)
        params = [_param(spec, n, values[n]) for n in names]
        if upsert:
            query = sql.SQL(
                "INSERT INTO {table} ({key}, {columns}) VALUES (%s, {values}) "
                "ON CONFLICT ({key}) DO UPDATE SET {excluded} RETURNING {key}"
            ).format(
                table=table,
                key=key,
                columns=sql.SQL(", ").join(_column(spec, n) for n in names),
                values=sql.SQL(", ").join(sql.Placeholder() * len(names)),
                excluded=sql.SQL(", ").join(
                    sql.SQL("{c} = EXCLUDED.{c}").format(c=_column(spec, n)) for n in names
                ),
            )
            params = [obj.id, *params]
        else:
            query = sql.SQL("UPDATE {table} SET {assignments} WHERE {key} = %s RETURNING {key}")
            query = query.format(
                table=table,
                assignments=sql.SQL(", ").join(
                    sql.SQL("{} = %s").format(_column(spec, n)) for n in names
                ),
                key=key,
            )
            params = [*params, obj.id]
        if self._write(query, params) is None:
            raise LookupError(f"{obj.type} {obj.id}의 행이 {spec.source}에 없습니다")

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self._writes, self._fresh = 0, {}
        try:
            with self.conn.transaction():
                yield
        finally:
            self._writes, self._fresh = 0, {}

    def append_audit(self, record: AuditRecord) -> int:
        query = sql.SQL(
            "INSERT INTO ops.audit_log ({columns}) VALUES ({values}) RETURNING action_id"
        )
        query = query.format(
            columns=sql.SQL(", ").join(map(sql.Identifier, AUDIT_COLUMNS)),
            values=sql.SQL(", ").join(sql.Placeholder() * len(AUDIT_COLUMNS)),
        )
        params = [
            Jsonb(getattr(record, c)) if c in JSON_COLUMNS else getattr(record, c)
            for c in AUDIT_COLUMNS
        ]
        with self.conn.cursor() as cur:
            cur.execute(query, params)
            return cur.fetchone()[0]

    def find_audit(self, filters: Mapping[str, Any]) -> list[AuditEntry]:
        if unknown := set(filters) - set(AUDIT_COLUMNS):
            raise ValueError(f"감사 로그에 없는 필터 {sorted(unknown)}")
        where = sql.SQL(" AND ").join(
            sql.SQL("{} IS NOT DISTINCT FROM %s").format(sql.Identifier(k)) for k in filters
        )
        query = sql.SQL("SELECT action_id, recorded_at, {columns} FROM ops.audit_log{where} "
                        "ORDER BY action_id").format(
            columns=sql.SQL(", ").join(map(sql.Identifier, AUDIT_COLUMNS)),
            where=sql.SQL(" WHERE ") + where if filters else sql.SQL(""),
        )  # fmt: skip
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(query, list(filters.values()))
            rows = cur.fetchall()
        return [
            AuditEntry(
                action_id=r["action_id"],
                record=AuditRecord(**{c: r[c] for c in AUDIT_COLUMNS}),
                recorded_at=r["recorded_at"],
            )
            for r in rows
        ]

    # ---- 내부 --------------------------------------------------------------

    def _latest(self, obj: Any) -> Any:
        """쓴 뒤라면 객체를 다시 읽는다. 같은 쓰기 사이에는 한 번만 읽는다."""
        if self._writes == 0 or not isinstance(obj, ObjectRecord):
            return obj
        key = (obj.type, obj.id)
        hit = self._fresh.get(key)
        if hit is not None and hit[0] == self._writes:
            return hit[1]
        record = self.engine.get(obj.type, obj.id) or obj
        self._fresh[key] = (self._writes, record)
        return record

    def _target(self, obj: ObjectType, values: Mapping[str, Any]) -> tuple[sql.Composable, bool]:
        """(쓰는 테이블, upsert 여부). 쓸 수 없는 객체나 속성이면 ExprError."""
        if obj.write is not None:
            table, allowed = obj.write.table, set(obj.write.fields)
        elif obj.source.startswith("ops."):
            table, allowed = obj.source, set(obj.properties) - {obj.primary_key}
        else:
            raise ExprError(f"{obj.name}은 쓸 수 없는 객체입니다 (source {obj.source})")
        if not values:
            raise ExprError(f"{obj.name}에 쓸 값이 없습니다")
        if bad := set(values) - allowed:
            raise ExprError(f"{obj.name}.{sorted(bad)}는 쓸 수 있는 속성이 아닙니다")
        return sql.Identifier(*table.split(".")), table != obj.source

    def _write(self, query: sql.Composable, params: list[Any]) -> tuple[Any, ...] | None:
        try:
            with self.conn.cursor() as cur:
                cur.execute(query, params)
                row = cur.fetchone()
        except errors.UniqueViolation as e:
            code = CONFLICTS.get(e.diag.table_name or "")
            if code is None:
                raise
            raise StoreConflict(code) from e
        self._writes += 1
        return row


def _column(obj: ObjectType, name: str) -> sql.Identifier:
    return sql.Identifier(obj.properties[name].column)


def _param(obj: ObjectType, name: str, value: Any) -> Any:
    if obj.properties[name].type == "json" and value is not None:
        return Jsonb(value)
    return value


def connect(**kwargs: Any) -> psycopg.Connection:
    """DbStore용 연결. app.db.connect에 autocommit만 켠다."""
    return db.connect(autocommit=True, **kwargs)
