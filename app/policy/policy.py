"""조회 정책: 역할별 행 필터와 컬럼 가림 (#19, 결정 22).

규칙은 ontology/policies.yaml, 대상은 ontology/policy_tags.yaml(OpenMetadata 태그 스냅샷)에 있다.
둘을 합쳐 "이 역할은 이 테이블에서 어떤 행만 보고, 어떤 컬럼을 못 보는가"를 테이블 단위로 돌려준다.

- 조회 엔진(B): RolePolicy.row_rules(table)의 RowRule.sql()을 WHERE에 더하고,
  masked_columns(table)의 값은 null로 바꿔 masked에 담는다
- 액션 엔진(C): Visibility.allows()로 대상 객체가 보이는지 본다. 보이지 않으면 404

load_policy()와 Visibility는 objects.yaml과 맞춰 본다(check_policy). 접근 제어라 틀린 정의는
조용히 풀리지 않고 로드할 때 PolicyError로 멈춘다: 모르는 태그, 객체나 시계열이 읽지 않는 테이블에
붙은 태그, 없는 컬럼, User에 없는 actor 속성.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from psycopg import sql

ONTOLOGY = Path(__file__).resolve().parents[2] / "ontology"
ACTOR_ATTR = re.compile(r"^actor\.([a-z][a-zA-Z0-9]*)$")


class PolicyError(Exception):
    """policies.yaml, policy_tags.yaml, objects.yaml이 서로 맞지 않는다."""


@dataclass(frozen=True)
class RowRule:
    name: str
    description: str
    column: str
    lookup: str
    key: str
    where: tuple[tuple[str, str], ...]  # (lookup 테이블 컬럼, actor 속성)

    def sql(
        self,
        alias: str,
        actor: Mapping[str, Any] | None = None,
        *,
        values: Mapping[str, sql.Composable] | None = None,
    ) -> tuple[sql.Composed, tuple[Any, ...]]:
        """WHERE에 더할 조건과 파라미터. alias는 거를 테이블의 별칭 문자열이다.

        actor를 주면 actor 속성 값을 %s 파라미터로 돌려준다.
          "f"."machine_id" IN (SELECT "machine_id" FROM "core"."machine" WHERE "vendor_id" = %s)
        values를 주면 actor 속성 자리에 그 SQL 식을 그대로 넣고 파라미터는 없다. 파생 속성처럼
        여러 자리에 넣을 때 쓴다. 예: {"vendorId": sql.SQL("(SELECT vendor_id FROM actor)")}
        """
        if (actor is None) == (values is None):
            raise TypeError("actor와 values 중 하나만 준다")
        if values is not None:
            if missing := {attr for _, attr in self.where} - set(values):
                raise KeyError(f"{self.name}: values에 {sorted(missing)}가 없다")
            slots: list[sql.Composable] = [values[attr] for _, attr in self.where]
            params: tuple[Any, ...] = ()
        else:
            slots = [sql.Placeholder()] * len(self.where)
            params = tuple(actor.get(attr) for _, attr in self.where)  # type: ignore[union-attr]
        conditions = sql.SQL(" AND ").join(
            sql.SQL("{} = {}").format(sql.Identifier(column), slot)
            for (column, _), slot in zip(self.where, slots, strict=True)
        )
        query = sql.SQL("{} IN (SELECT {} FROM {} WHERE {})").format(
            sql.Identifier(alias, self.column),
            sql.Identifier(self.key),
            sql.Identifier(*self.lookup.split(".")),
            conditions,
        )
        return query, params


@dataclass(frozen=True)
class RolePolicy:
    role: str
    rules_by_table: Mapping[str, tuple[RowRule, ...]] = field(default_factory=dict)
    masked_by_table: Mapping[str, frozenset[str]] = field(default_factory=dict)

    @property
    def restricted(self) -> bool:
        return bool(self.rules_by_table or self.masked_by_table)

    def row_rules(self, table: str) -> tuple[RowRule, ...]:
        return self.rules_by_table.get(table, ())

    def masked_columns(self, table: str) -> frozenset[str]:
        return self.masked_by_table.get(table, frozenset())

    def explain(self, table: str) -> dict[str, Any]:
        """explain 응답의 policy. 걸린 것이 없으면 빈 dict.

        explain은 SQL 수준의 설명이라 maskedColumns는 table의 DB 컬럼 이름이다.
        응답의 masked(가린 속성 이름)와는 다를 수 있다.
        """
        out: dict[str, Any] = {}
        if rules := self.row_rules(table):
            out["rowFilter"] = [{"rule": r.name, "description": r.description} for r in rules]
        if masked := self.masked_columns(table):
            out["maskedColumns"] = sorted(masked)
        return out


@dataclass(frozen=True)
class Policy:
    roles: Mapping[str, RolePolicy]
    synced_from: str
    tag_tables: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    tag_columns: Mapping[str, tuple[tuple[str, str], ...]] = field(default_factory=dict)

    def for_role(self, role: str | None) -> RolePolicy:
        """여기 없는 역할은 제한이 없다."""
        return self.roles.get(role or "", RolePolicy(role or ""))


def load_policy(
    policies_path: Path = ONTOLOGY / "policies.yaml",
    tags_path: Path = ONTOLOGY / "policy_tags.yaml",
    objects_path: Path = ONTOLOGY / "objects.yaml",
) -> Policy:
    """정책을 읽고 objects.yaml과 맞춰 본다. 조회 엔진과 액션 엔진 모두 이 함수로 읽는다."""
    policy = parse_policy(_read(policies_path), _read(tags_path))
    check_policy(policy, _read(objects_path))
    return policy


def parse_policy(policies: Mapping[str, Any], tags: Mapping[str, Any]) -> Policy:
    """두 파일을 합친다. objects.yaml과의 검사는 check_policy가 한다."""
    kinds = _parse_kinds(policies.get("tags") or {})
    tag_tables, tag_columns = _parse_tags(tags.get("tags") or {}, kinds)
    rules = {name: _parse_rule(name, body) for name, body in (policies.get("rules") or {}).items()}

    roles: dict[str, RolePolicy] = {}
    for role, body in (policies.get("roles") or {}).items():
        by_table: dict[str, list[RowRule]] = {}
        for item in body.get("row_filter") or []:
            tag, rule_name = item["tag"], item["rule"]
            if rule_name not in rules:
                raise PolicyError(f"{role}.row_filter: 없는 규칙 {rule_name}")
            _expect_kind(kinds, tag, "table", f"{role}.row_filter")
            for table in tag_tables.get(tag, ()):
                by_table.setdefault(table, []).append(rules[rule_name])
        masked: dict[str, set[str]] = {}
        for item in body.get("mask") or []:
            tag = item["tag"]
            _expect_kind(kinds, tag, "column", f"{role}.mask")
            for table, column in tag_columns.get(tag, ()):
                masked.setdefault(table, set()).add(column)
        roles[role] = RolePolicy(
            role,
            {t: tuple(rs) for t, rs in by_table.items()},
            {t: frozenset(cs) for t, cs in masked.items()},
        )
    return Policy(roles, str(tags.get("synced_from", "manual")), tag_tables, tag_columns)


def _parse_kinds(declared: Mapping[str, Any]) -> dict[str, str]:
    """policies.yaml의 tags: {태그: table | column}. 여기 없는 태그 이름은 오타로 본다."""
    kinds = {}
    for tag, kind in declared.items():
        if kind not in ("table", "column"):
            raise PolicyError(f"tags.{tag}: table 또는 column이어야 한다 ('{kind}')")
        kinds[tag] = kind
    return kinds


def _expect_kind(kinds: Mapping[str, str], tag: str, kind: str, where: str) -> None:
    if tag not in kinds:
        raise PolicyError(f"{where}: 모르는 태그 {tag}. policies.yaml의 tags에 먼저 적는다")
    if kinds[tag] != kind:
        if kind == "table":
            raise PolicyError(f"{where}: {tag}는 컬럼에 붙는 태그라 행을 거를 수 없다")
        raise PolicyError(f"{where}: {tag}는 테이블에 붙는 태그라 컬럼을 가릴 수 없다")


def _parse_tags(
    tags: Mapping[str, Any], kinds: Mapping[str, str]
) -> tuple[dict[str, tuple[str, ...]], dict[str, tuple[tuple[str, str], ...]]]:
    """스냅샷의 태그. 태그를 모두 떼어 스냅샷에서 빠졌으면 대상이 없는 것이다.

    policies.yaml의 tags에 적지 않은 태그(분류에 새로 생긴 태그)는 어디에 붙어도 결과가 같으므로
    읽지 않는다. 카탈로그에서 태그를 만드는 일로 서버가 멈추지 않게 한다. 적은 태그가 종류와
    다르게 붙었으면(테이블 태그가 컬럼에) 오류다.
    """
    tables: dict[str, tuple[str, ...]] = {}
    columns: dict[str, tuple[tuple[str, str], ...]] = {}
    for tag, body in tags.items():
        body = body or {}
        kind = kinds.get(tag)
        if kind is None:
            continue
        if body.get("tables"):
            if kind == "column":
                raise PolicyError(f"policy_tags.{tag}: 컬럼 태그가 테이블에 붙었다")
            tables[tag] = tuple(body["tables"])
        if body.get("columns"):
            if kind == "table":
                raise PolicyError(f"policy_tags.{tag}: 테이블 태그가 컬럼에 붙었다")
            parsed = []
            for full in body["columns"]:
                schema, table, column = full.split(".")
                parsed.append((f"{schema}.{table}", column))
            columns[tag] = tuple(parsed)
    return tables, columns


def _parse_rule(name: str, body: Mapping[str, Any]) -> RowRule:
    where = []
    for column, value in (body.get("where") or {}).items():
        m = ACTOR_ATTR.match(str(value))
        if not m:
            raise PolicyError(f"rules.{name}.where: '{value}'는 actor.속성 형식이어야 한다")
        where.append((column, m.group(1)))
    if not where:
        raise PolicyError(f"rules.{name}: where가 비었다. 모든 행이 보이게 된다")
    return RowRule(
        name, body["description"], body["column"], body["lookup"], body["key"], tuple(where)
    )


def _read(path: Path) -> Mapping[str, Any]:
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


# ---------------------------------------------------------------------------
# objects.yaml과 맞춰 보기
# ---------------------------------------------------------------------------


class _Objects:
    """objects.yaml에서 정책 검사와 Visibility에 필요한 것만 읽는다."""

    def __init__(self, objects: Mapping[str, Any]) -> None:
        self.source: dict[str, str] = {}
        self.type_of: dict[str, str] = {}
        self.prop: dict[str, dict[str, str]] = {}  # 타입 → 컬럼 → 속성
        self.pk: dict[str, str] = {}
        self.series: dict[str, set[str]] = {}  # 시계열 source → 값 컬럼 (fields). 가릴 수 있는 것
        self.series_key: dict[str, set[str]] = {}  # 시계열 source → key 컬럼
        for name, body in objects.items():
            source = body["source"]
            if source in self.type_of:
                raise PolicyError(f"{name}과 {self.type_of[source]}의 source가 {source}로 같다")
            self.source[name] = source
            self.type_of[source] = name
            self.prop[name] = {
                p["column"]: prop for prop, p in (body.get("properties") or {}).items()
            }
            self.pk[name] = body["primary_key"]
            for series in (body.get("timeseries") or {}).values():
                keys = set(series["key"].values())
                fields = {f["column"] for f in series["fields"].values()}
                self.series_key[series["source"]] = keys
                self.series[series["source"]] = fields

    def column_prop(self, type_name: str, column: str, where: str) -> str:
        prop = self.prop[type_name].get(column)
        if prop is None:
            raise PolicyError(
                f"{where}: {type_name}({self.source[type_name]})에 없는 컬럼 {column}"
            )
        return prop


def check_policy(policy: Policy, objects: Mapping[str, Any]) -> None:
    """태그 대상과 규칙이 objects.yaml과 맞는지 본다. 효과 없는 태그도 오류다."""
    _check(policy, _Objects(objects))


def _check(policy: Policy, objs: _Objects) -> None:
    def table_kind(table: str, where: str) -> str:
        if table in objs.type_of:
            return "object"
        if table in objs.series:
            return "series"
        raise PolicyError(
            f"{where}: {table}은 객체나 시계열이 읽는 테이블이 아니다. 태그를 붙여도 결과가 같다"
        )

    for tag, tables in policy.tag_tables.items():
        for table in tables:
            table_kind(table, f"policy_tags.{tag}")
    for tag, columns in policy.tag_columns.items():
        for table, column in columns:
            where = f"policy_tags.{tag}"
            if table_kind(table, where) == "object":
                objs.column_prop(objs.type_of[table], column, where)
            elif column not in objs.series[table]:
                raise PolicyError(
                    f"{where}: 시계열 {table}의 값 컬럼이 아닌 {column}. key와 시각은 가릴 수 없다"
                )

    user_props = set(objs.prop.get("User", {}).values())
    for role in policy.roles.values():
        for table, rules in role.rules_by_table.items():
            for rule in rules:
                where = f"rules.{rule.name}"
                if table_kind(table, where) == "object":
                    objs.column_prop(objs.type_of[table], rule.column, where)
                elif rule.column not in objs.series_key[table]:
                    raise PolicyError(f"{where}: 시계열 {table}의 key가 아닌 컬럼 {rule.column}")
                lookup = objs.type_of.get(rule.lookup)
                if lookup is None:
                    raise PolicyError(f"{where}: lookup {rule.lookup}은 객체의 source가 아니다")
                if objs.column_prop(lookup, rule.key, where) != objs.pk[lookup]:
                    raise PolicyError(f"{where}: key {rule.key}는 {lookup}의 primary key여야 한다")
                for column, attr in rule.where:
                    objs.column_prop(lookup, column, where)
                    if attr not in user_props:
                        raise PolicyError(f"{where}: actor.{attr}는 User에 없는 속성이다")


# ---------------------------------------------------------------------------
# 액션 엔진: 객체가 보이는가
# ---------------------------------------------------------------------------


class Visibility:
    """객체 단위로 행 필터를 판정한다.

    테이블과 컬럼은 objects.yaml의 source, column으로 객체에 잇는다.
    """

    def __init__(self, policy: Policy, objects: Mapping[str, Any]) -> None:
        self.policy = policy
        self._objs = _Objects(objects)
        _check(policy, self._objs)

    def allows(self, store: Any, actor: Any, type_name: str, obj: Any) -> bool:
        """actor가 obj를 볼 수 있는가. store는 Resolver(get, attr)면 된다.

        SQL의 "= %s"처럼 어느 한쪽 값이 없으면(None) 보이지 않는다.
        """
        objs = self._objs
        role = self.policy.for_role(store.attr(actor, "role"))
        for rule in role.row_rules(objs.source[type_name]):
            value = store.attr(obj, objs.prop[type_name][rule.column])
            lookup = objs.type_of[rule.lookup]
            row = store.get(lookup, value) if value is not None else None
            if row is None:
                return False
            for column, attr in rule.where:
                expected = store.attr(actor, attr)
                actual = store.attr(row, objs.prop[lookup][column])
                if expected is None or actual is None or actual != expected:
                    return False
        return True


def load_visibility(policy: Policy | None = None) -> Visibility:
    return Visibility(policy or load_policy(), _read(ONTOLOGY / "objects.yaml"))
