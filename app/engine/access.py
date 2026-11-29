"""조회 정책(#19, 결정 22)을 조회 SQL에 넣는다.

Access는 실행자 한 명이 볼 수 있는 범위다. 규칙은 app/policy/policy.py의 RolePolicy(테이블
단위)이고, 여기서는 그 규칙을 객체 타입과 시계열 단위로 읽어 SQL 조각으로 바꾼다.

- 행 필터: 객체를 읽는 모든 자리에 그 source의 규칙을 넣는다. 최상위 FROM은 WHERE에(conditions),
  파생 속성 SQL의 {객체타입} 별칭 자리와 링크 pick 하위 질의는 거른 하위 질의로(source) 바꾼다.
  그래서 파생 속성이나 링크를 거쳐도 다른 회사 행이 섞이지 않는다.
- actor 속성 값은 문장 앞 WITH actor(...)에서 한 번만 파라미터로 넘기고, 규칙의 값 자리는
  (SELECT "vendorId" FROM actor)로 읽는다. 자리가 여럿이어도 파라미터 순서가 흔들리지 않는다.
- 가림: 가릴 컬럼의 속성과 시계열 필드는 응답에서 null이고 이름을 masked에 담는다. 객체 속성은
  링크와 시계열의 키로 쓸 수 있어 원래 값을 읽은 뒤 engine이 지우고, 시계열 필드는 SELECT에서
  NULL로 고른다. 가린 속성으로 거르거나 정렬하면 값이 새므로 query.parse_list_query가 막는다
  (INVALID_FILTER).

정책이 없는 역할(policies.yaml에 없는 역할)의 Access는 아무것도 바꾸지 않는다.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache
from typing import Any

from psycopg import sql

from app.engine import derived as derived_sql
from app.engine.spec import ObjectType, Series
from app.policy.policy import Policy, RolePolicy, RowRule, load_policy

ACTOR = "actor"  # 실행자 속성을 담는 CTE 이름
INNER = "_policy"  # 거른 하위 질의 안에서 source 테이블을 부르는 별칭
# actor 속성의 ontology 타입 → CTE에서 붙일 SQL 형. 값이 None이어도 비교할 컬럼과 형이 맞게 한다
SQL_TYPES = {
    "int": "bigint",
    "float": "double precision",
    "string": "text",
    "enum": "text",
    "bool": "boolean",
    "datetime": "timestamp",
}


@cache
def default_policy() -> Policy:
    """ontology/policies.yaml과 policy_tags.yaml. 프로세스에서 한 번 읽는다.

    그래서 make om-tags로 스냅샷을 바꾸면 서버를 다시 띄워야 결과가 바뀐다.
    """
    return load_policy()


@dataclass(frozen=True)
class Access:
    role: RolePolicy
    actor: Mapping[str, Any]  # 실행자(User)의 속성 값
    objects: Mapping[str, ObjectType]  # 파생 속성을 다시 펼칠 때 쓰는 ontology.objects
    _derived: dict[tuple[str, str], sql.Composed] = field(
        default_factory=dict, compare=False, repr=False
    )

    @classmethod
    def unrestricted(cls, objects: Mapping[str, ObjectType]) -> Access:
        return cls(RolePolicy(""), {}, objects)

    @property
    def filters_rows(self) -> bool:
        return bool(self.role.rules_by_table)

    def rules(self, table: str) -> tuple[RowRule, ...]:
        return self.role.row_rules(table)

    # ---- 행 필터 -----------------------------------------------------------

    def conditions(self, table: str, alias: str) -> list[sql.Composable]:
        """table을 alias로 읽을 때 WHERE에 더할 조건. 파라미터는 없다. 값은 WITH actor에서 읽는다"""
        return [rule.sql(alias, values=self._slots(rule))[0] for rule in self.rules(table)]

    def source(self, obj: ObjectType) -> sql.Composable:
        """obj를 FROM에 둘 때 쓰는 SQL. 규칙이 걸렸으면 거른 하위 질의, 아니면 테이블 이름이다."""
        conditions = self.conditions(obj.source, INNER)
        if not conditions:
            return derived_sql.table(obj)
        return sql.SQL("(SELECT * FROM {table} {inner} WHERE {where})").format(
            table=derived_sql.table(obj),
            inner=sql.Identifier(INNER),
            where=sql.SQL(" AND ").join(conditions),
        )

    def derived(self, obj: ObjectType, name: str) -> sql.Composable:
        """obj.name 파생 속성의 SQL 식. {객체타입} 자리마다 그 객체의 행 필터가 들어간다."""
        if not self.filters_rows:
            return obj.derived[name].expr
        key = (obj.name, name)
        if key not in self._derived:
            self._derived[key] = derived_sql.expand(self.objects, obj, name, source=self.source)
        return self._derived[key]

    def cte(self) -> tuple[sql.Composable, tuple[Any, ...]] | None:
        """WITH에 더할 actor(속성, ...) AS (SELECT %s, ...)와 그 파라미터. 행 필터가 없으면 None."""
        rules = [rule for rules in self.role.rules_by_table.values() for rule in rules]
        attrs = sorted({attr for rule in rules for _, attr in rule.where})
        if not attrs:
            return None
        user = self.objects.get("User")
        values = []
        for attr in attrs:
            prop = user.properties.get(attr) if user else None
            sql_type = SQL_TYPES.get(prop.type) if prop else None
            cast = sql.SQL("::" + sql_type) if sql_type else sql.SQL("")
            values.append(sql.SQL("%s{}").format(cast))
        query = sql.SQL("{name}({columns}) AS (SELECT {values})").format(
            name=sql.Identifier(ACTOR),
            columns=sql.SQL(", ").join(map(sql.Identifier, attrs)),
            values=sql.SQL(", ").join(values),
        )
        return query, tuple(self.actor.get(attr) for attr in attrs)

    @staticmethod
    def _slots(rule: RowRule) -> dict[str, sql.Composable]:
        return {
            attr: sql.SQL("(SELECT {} FROM {})").format(sql.Identifier(attr), sql.Identifier(ACTOR))
            for _, attr in rule.where
        }

    # ---- 가림 ---------------------------------------------------------------

    def masked_properties(self, obj: ObjectType) -> tuple[str, ...]:
        """가릴 저장 속성 이름. objects.yaml의 정의 순서다."""
        columns = self.role.masked_columns(obj.source)
        return tuple(name for name, p in obj.properties.items() if p.column in columns)

    def masked_fields(self, series: Series) -> tuple[str, ...]:
        """가릴 시계열 필드 이름. objects.yaml의 정의 순서다."""
        columns = self.role.masked_columns(series.source)
        return tuple(name for name, f in series.fields.items() if f.column in columns)

    # ---- explain -----------------------------------------------------------

    def explain(self, table: str) -> dict[str, Any]:
        """explain 응답의 policy. 이 테이블에 걸린 것이 없으면 빈 dict다."""
        return self.role.explain(table)
