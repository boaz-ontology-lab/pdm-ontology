"""조회 요청(필터, 정렬, 페이지)을 읽고 SQL로 바꾼다. DB에는 붙지 않는다.

- 값은 모두 파라미터(%s)로 넘긴다. 이름은 스펙에 있는 것만 sql.Identifier로 넣는다.
- 파생 속성도 저장 속성처럼 고르고, 거르고, 정렬한다. 그 자리에 derived.sql을 펼친 식이 들어간다.
  {now}는 문장 앞의 WITH clock(now)에서 읽는다. with_clock으로 감싸야 실행할 수 있다.
- 조회 정책(#19)은 access로 받는다. 행 필터는 최상위 WHERE와 {객체타입} 자리 모두에 넣는다
  (app/engine/access.py). access가 없으면 모두 읽는다. 가린 객체 속성은 engine이 응답에서 지우고,
  가린 시계열 필드는 SELECT에서 NULL로 고른다.
- 링크를 따라갈 때는 link_scope가 만든 조건을 목록 조회의 WHERE에 더한다.
- 집계(parse_aggregate_query, select_aggregate)는 같은 WHERE로 행을 고른 뒤 GROUP BY로 센다.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from psycopg import sql

from app.engine.derived import ROW_ALIAS
from app.engine.spec import Derived, Link, ObjectType, Property, Series, Side

if TYPE_CHECKING:
    from app.engine.access import Access

DEFAULT_LIMIT = 50
MAX_LIMIT = 500
MAX_OFFSET = 2**63 - 1  # Postgres OFFSET은 bigint다. 넘으면 DB 오류(500)가 난다
RESERVED = frozenset({"sort", "limit", "offset", "explain"})  # 필터가 아닌 쿼리 파라미터
ORDERED_TYPES = frozenset(
    {"int", "float", "datetime"}
)  # __gt, __gte, __lt, __lte를 쓸 수 있는 타입
OPERATORS = {
    "eq": "=",
    "gt": ">",
    "gte": ">=",
    "lt": "<",
    "lte": "<=",
}  # in은 = ANY(%s)로 따로 만든다
RANGE_OPERATORS = ("gt", "gte", "lt", "lte")
SERIES_PARAMS = frozenset({"from", "to", "explain"})  # 시계열 조회가 받는 쿼리 파라미터
SERIES_WINDOW = timedelta(hours=24)  # from이 없을 때 to에서 거슬러 올라가는 길이


class QueryError(Exception):
    """조회 요청이 틀렸다. to_body()가 docs/api.md 1절의 실패 응답 모양이다.

    violations에는 실패한 것을 모두 담는다. 비어 있으면 code 하나로 채운다.
    """

    STATUS = {"NOT_FOUND": 404, "INVALID_FILTER": 422, "INVALID_INPUT": 422}

    def __init__(
        self, code: str, message: str, violations: list[dict[str, Any]] | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.violations = violations or [{"code": code, "detail": {}}]

    @property
    def status(self) -> int:
        return self.STATUS[self.code]

    def to_body(self) -> dict[str, Any]:
        return {
            "result": "ERROR",
            "stage": "INPUT",
            "reasonCode": self.code,
            "message": self.message,
            "violations": self.violations,
        }


@dataclass(frozen=True)
class Condition:
    prop: str
    op: str  # eq | gt | gte | lt | lte | in
    value: Any  # in이면 list


@dataclass(frozen=True)
class SortKey:
    prop: str
    descending: bool = False


@dataclass(frozen=True)
class ListQuery:
    filters: tuple[Condition, ...] = ()
    sort: tuple[SortKey, ...] = ()
    limit: int | None = DEFAULT_LIMIT  # None이면 전부 (LIMIT NULL). 식 평가기가 링크에서 쓴다
    offset: int = 0


ALL = ListQuery(limit=None)


@dataclass(frozen=True)
class Clause:
    """WHERE에 더할 조건 하나와 그 파라미터."""

    sql: sql.Composable
    params: tuple[Any, ...] = ()


@dataclass(frozen=True)
class Statement:
    """실행할 SQL과 파라미터. explain은 이것을 값이 채워진 문자열로 바꿔 돌려준다."""

    sql: sql.Composed
    params: tuple[Any, ...] = ()


# ---------------------------------------------------------------------------
# 요청 읽기


def parse_list_query(
    obj: ObjectType, params: Mapping[str, str], masked: frozenset[str] = frozenset()
) -> ListQuery:
    """쿼리 문자열(GET /objects/{type}?...)을 ListQuery로 바꾼다.

    masked는 정책으로 가린 속성이다. 그 속성으로 거르거나 정렬하면 값이 새므로 INVALID_FILTER다.
    문제는 모두 모아 한 번에 알린다.
    """
    violations: list[dict[str, Any]] = []
    filters = []
    for key, raw in params.items():
        if key in RESERVED:
            continue
        try:
            filters.append(_condition(obj, key, raw, masked))
        except QueryError as e:
            violations.append(_violation(key, raw, e))
    try:
        sort = _sort(obj, params.get("sort"), masked)
    except QueryError as e:
        violations.append(_violation("sort", params.get("sort"), e))
        sort = ()
    page = {}
    bounds = (("limit", DEFAULT_LIMIT, 1, MAX_LIMIT), ("offset", 0, 0, MAX_OFFSET))
    for name, default, low, high in bounds:
        try:
            page[name] = _int_param(params, name, default, low, high)
        except QueryError as e:
            violations.append(_violation(name, params.get(name), e))
    if violations:
        # reasonCode는 violations의 첫 번째 코드다 (docs/api.md 1절)
        message = "; ".join(v["detail"]["problem"] for v in violations)
        raise QueryError(violations[0]["code"], message, violations)
    return ListQuery(filters=tuple(filters), sort=sort, limit=page["limit"], offset=page["offset"])


def _violation(field: str, value: Any, e: QueryError) -> dict[str, Any]:
    # 키는 액션 엔진의 입력 검증(field, problem, value)과 같다
    return {"code": e.code, "detail": {"field": field, "problem": e.message, "value": value}}


def _condition(obj: ObjectType, key: str, raw: str, masked: frozenset[str]) -> Condition:
    prop_name, sep, op = key.partition("__")
    prop = _filterable(obj, prop_name, masked)
    if sep and op not in (*RANGE_OPERATORS, "in"):
        # 같음은 속성=값으로만 쓴다 (docs/api.md 2절). __eq도 받지 않는다
        problem = f"연산자 '__{op}'는 없습니다 (__gt, __gte, __lt, __lte, __in)"
        raise QueryError("INVALID_FILTER", problem)
    op = op or "eq"
    if op in RANGE_OPERATORS and prop.type not in ORDERED_TYPES:
        raise QueryError("INVALID_FILTER", f"{prop_name}은 {prop.type}이라 __{op}를 쓸 수 없습니다")
    if op == "in":
        items = [v for v in raw.split(",") if v != ""]
        if not items:
            raise QueryError("INVALID_FILTER", f"{key}에 값이 없습니다")
        return Condition(prop_name, op, [coerce(prop, v) for v in items])
    return Condition(prop_name, op, coerce(prop, raw))


def _sort(obj: ObjectType, raw: str | None, masked: frozenset[str]) -> tuple[SortKey, ...]:
    keys = []
    for part in (raw or "").split(","):
        if not part:
            continue
        descending = part.startswith("-")
        name = part.removeprefix("-")
        _filterable(obj, name, masked)
        keys.append(SortKey(name, descending))
    return tuple(keys)


def _filterable(obj: ObjectType, name: str, masked: frozenset[str]) -> Property | Derived:
    prop = obj.properties.get(name) or obj.derived.get(name)
    if prop is None:
        raise QueryError("INVALID_FILTER", f"{obj.name}에 속성 {name}이 없습니다")
    if prop.type == "json":
        raise QueryError("INVALID_FILTER", f"{name}은 json이라 거르거나 정렬할 수 없습니다")
    if name in masked:
        raise QueryError(
            "INVALID_FILTER", f"{name}은 정책으로 가린 속성이라 거르거나 정렬할 수 없습니다"
        )
    return prop


def check_masked(q: ListQuery, masked: frozenset[str]) -> None:
    """이미 만든 ListQuery가 가린 속성으로 거르거나 정렬하지 않는지 본다.

    parse_list_query와 같은 오류다.
    """
    names = [c.prop for c in q.filters] + [k.prop for k in q.sort]
    violations = [
        _detail(
            "INVALID_FILTER",
            name,
            None,
            f"{name}은 정책으로 가린 속성이라 거르거나 정렬할 수 없습니다",
        )
        for name in dict.fromkeys(names)
        if name in masked
    ]
    if violations:
        message = "; ".join(v["detail"]["problem"] for v in violations)
        raise QueryError("INVALID_FILTER", message, violations)


def coerce(prop: Property | Derived, raw: str) -> Any:
    """문자열 값을 속성 타입으로 바꾼다. 바꿀 수 없으면 INVALID_FILTER."""
    if "\x00" in raw:  # Postgres text는 NUL 문자를 받지 않는다. 그대로 보내면 DB 오류(500)다
        raise QueryError("INVALID_FILTER", f"{prop.name}의 값에 NUL 문자가 있습니다")
    try:
        if prop.type == "int":
            return int(raw)
        if prop.type == "float":
            return float(raw)
        if prop.type == "bool":
            return {"true": True, "false": False}[raw]
        if prop.type == "datetime":
            return _naive_datetime(raw)
    except (ValueError, KeyError):
        raise QueryError(
            "INVALID_FILTER", f"{prop.name}의 값 '{raw}'를 {prop.type}로 읽을 수 없습니다"
        ) from None
    if prop.type == "enum" and raw not in prop.values:
        raise QueryError(
            "INVALID_FILTER",
            f"{prop.name}의 값 '{raw}'는 {', '.join(prop.values)} 중 하나여야 합니다",
        )
    return raw


def _int_param(
    params: Mapping[str, str], name: str, default: int, low: int, high: int | None
) -> int:
    raw = params.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        value = None
    if value is None or value < low or (high is not None and value > high):
        bound = f"{low}~{high}" if high is not None else f"{low} 이상"
        raise QueryError("INVALID_INPUT", f"{name}은 {bound}의 정수여야 합니다 ('{raw}')")
    return value


def parse_series_range(params: Mapping[str, str], now: datetime) -> tuple[datetime, datetime]:
    """시계열 조회의 from, to를 읽는다. 범위는 from < 시각 <= to다 (결정 19와 같은 경계).

    to가 없거나 기준 시각보다 뒤면 기준 시각이고, from이 없으면 to의 24시간 전이다.
    문제는 모두 모아 한 번에 알린다.
    """
    violations: list[dict[str, Any]] = []
    for key in params:
        if key not in SERIES_PARAMS:
            problem = f"없는 파라미터입니다 ({', '.join(sorted(SERIES_PARAMS))})"
            violations.append(_detail("INVALID_INPUT", key, params[key], problem))
    values: dict[str, datetime | None] = {}
    for name in ("from", "to"):
        raw = params.get(name)
        values[name] = None
        if raw is None:
            continue
        try:
            values[name] = _naive_datetime(raw)
        except ValueError:
            problem = f"{name}은 시간대 없는 ISO 8601 시각이어야 합니다 ('{raw}')"
            violations.append(_detail("INVALID_INPUT", name, raw, problem))
    if not violations:
        end = min(values["to"] or now, now)
        try:
            start = values["from"] or end - SERIES_WINDOW
        except OverflowError:  # to가 0001-01-01 같은 값이면 24시간 전이 없다
            start = end
        if start >= end:
            problem = f"from은 to와 기준 시각({now.isoformat()})보다 앞이어야 합니다"
            violations.append(_detail("INVALID_INPUT", "from", params.get("from"), problem))
    if violations:
        message = "; ".join(v["detail"]["problem"] for v in violations)
        raise QueryError(violations[0]["code"], message, violations)
    return start, end


def _detail(code: str, field: str, value: Any, problem: str) -> dict[str, Any]:
    return {"code": code, "detail": {"field": field, "problem": problem, "value": value}}


def _naive_datetime(raw: str) -> datetime:
    value = datetime.fromisoformat(raw)
    if value.tzinfo is not None:
        raise ValueError("시간대 없이 씁니다")
    return value


# ---------------------------------------------------------------------------
# SQL 만들기

T = ROW_ALIAS  # 조회하는 객체 행의 별칭
ALIAS = sql.Identifier(T)


def select_by_id(obj: ObjectType, object_id: Any, access: Access | None = None) -> Statement:
    """보이지 않는 객체(정책)는 없는 객체처럼 0행이다."""
    key = _id_condition(obj)
    where, params = _where(obj, (), access=access, extra=key)
    query = sql.SQL("SELECT {columns} FROM {source} {alias}{where}").format(
        columns=_columns(obj, access), source=_source(obj), alias=ALIAS, where=where
    )
    return Statement(query, (*params, object_id))


def select_derived(
    obj: ObjectType, name: str, object_id: Any, access: Access | None = None
) -> Statement:
    """객체 하나의 파생 속성 하나만 계산한다. 식 평가기가 attr을 부를 때 쓴다."""
    where, params = _where(obj, (), access=access, extra=_id_condition(obj))
    query = sql.SQL("SELECT {expr} AS {name} FROM {source} {alias}{where}").format(
        expr=_column(obj, name, access),
        name=sql.Identifier(name),
        source=_source(obj),
        alias=ALIAS,
        where=where,
    )
    return Statement(query, (*params, object_id))


def select_list(
    obj: ObjectType, q: ListQuery, scope: Clause | None = None, access: Access | None = None
) -> Statement:
    """scope는 필터보다 먼저 거는 조건이다. 링크를 따라갈 때 link_scope를 넣는다."""
    where, params = _where(obj, q.filters, scope, access)
    query = sql.SQL(
        "SELECT {columns} FROM {source} {alias}{where} ORDER BY {order} LIMIT %s OFFSET %s"
    ).format(
        columns=_columns(obj, access),
        source=_source(obj),
        alias=ALIAS,
        where=where,
        order=_order(obj, q.sort, access),
    )
    return Statement(query, (*params, q.limit, q.offset))


def count_list(
    obj: ObjectType, q: ListQuery, scope: Clause | None = None, access: Access | None = None
) -> Statement:
    where, params = _where(obj, q.filters, scope, access)
    query = sql.SQL("SELECT count(*) FROM {source} {alias}{where}").format(
        source=_source(obj), alias=ALIAS, where=where
    )
    return Statement(query, tuple(params))


def _source(obj: ObjectType) -> sql.Identifier:
    schema, table = obj.source.split(".")
    return sql.Identifier(schema, table)


def _id_condition(obj: ObjectType) -> sql.Composed:
    """primary key = %s. 파라미터는 부르는 쪽이 맨 뒤에 붙인다."""
    return sql.SQL("{} = %s").format(_column(obj, obj.primary_key))


def _column(obj: ObjectType, prop: str, access: Access | None = None) -> sql.Composable:
    """속성 하나를 가리키는 SQL 식. 파생 속성이면 그 sql을 펼친 식이다.

    access가 행을 거르면 파생 속성의 {객체타입} 자리마다 행 필터가 들어간다.
    """
    if prop in obj.derived:
        expr = access.derived(obj, prop) if access is not None else obj.derived[prop].expr
        return sql.SQL("({})").format(expr)
    return sql.Identifier(T, obj.properties[prop].column)


def _columns(obj: ObjectType, access: Access | None = None) -> sql.Composed:
    """저장 속성과 파생 속성을 모두 고르고 속성 이름으로 바꿔 부른다.

    이름은 겹치지 않는다 (spec._check_names). engine이 행을 properties와 derived로 나눈다.
    정책으로 가린 속성도 원래 값을 고른다. 링크와 시계열의 키로 쓰므로, 응답에서 지우는 것은
    engine(QueryEngine._record)이 한다.
    """
    return sql.SQL(", ").join(
        sql.SQL("{} AS {}").format(_column(obj, name, access), sql.Identifier(name))
        for name in (*obj.properties, *obj.derived)
    )


def with_clock(statement: Statement, now: datetime, access: Access | None = None) -> Statement:
    """{now}가 읽는 가상 시계 시각을 문장 앞에 붙인다. 시각도 파라미터로 넘긴다.

    시간대 없는 datetime은 psycopg가 timestamp로 보내므로 따로 형을 적지 않는다.
    access가 행을 거르면 행 필터가 읽는 actor도 같은 WITH에 붙인다 (with_actor).
    """
    return _with([(sql.SQL("clock(now) AS (SELECT %s)"), (now,))], statement, access)


def with_actor(statement: Statement, access: Access | None) -> Statement:
    """행 필터의 값 자리가 읽는 WITH actor(...)를 문장 앞에 붙인다. 걸린 규칙이 없으면 그대로다."""
    return _with([], statement, access)


def _with(
    ctes: list[tuple[sql.Composable, tuple[Any, ...]]],
    statement: Statement,
    access: Access | None,
) -> Statement:
    actor = access.cte() if access is not None else None
    if actor is not None:
        ctes = [*ctes, actor]
    if not ctes:
        return statement
    query = sql.SQL("WITH {} ").format(sql.SQL(", ").join(c for c, _ in ctes)) + statement.sql
    params = tuple(p for _, ps in ctes for p in ps)
    return Statement(query, (*params, *statement.params))


def _where(
    obj: ObjectType,
    filters: tuple[Condition, ...],
    scope: Clause | None = None,
    access: Access | None = None,
    extra: sql.Composable | None = None,
) -> tuple[sql.Composable, list[Any]]:
    """정책 행 필터, scope, 필터, extra 순서로 AND로 잇는다.

    extra의 파라미터는 부르는 쪽이 맨 뒤에 붙인다.
    """
    parts: list[sql.Composable] = []
    params: list[Any] = []
    if access is not None:
        parts.extend(access.conditions(obj.source, T))  # 파라미터 없음 (WITH actor에서 읽는다)
    if scope is not None:
        parts.append(scope.sql)
        params.extend(scope.params)
    for c in filters:
        column = _column(obj, c.prop, access)
        if c.op == "in":
            parts.append(sql.SQL("{} = ANY(%s)").format(column))
        else:
            parts.append(sql.SQL("{} {} %s").format(column, sql.SQL(OPERATORS[c.op])))
        params.append(c.value)
    if extra is not None:
        parts.append(extra)
    if not parts:
        return sql.SQL(""), []
    return sql.SQL(" WHERE ") + sql.SQL(" AND ").join(parts), params


def _order(
    obj: ObjectType, keys: tuple[SortKey, ...], access: Access | None = None
) -> sql.Composed:
    """요청한 정렬 뒤에 primary key 오름차순을 붙인다. 같은 값끼리도 페이지가 흔들리지 않는다.

    null은 오름차순이면 뒤, 내림차순이면 앞에 온다 (Postgres 기본).
    """
    if obj.primary_key not in {k.prop for k in keys}:
        keys = (*keys, SortKey(obj.primary_key))
    return sql.SQL(", ").join(
        sql.SQL("{} {}").format(
            _column(obj, k.prop, access), sql.SQL("DESC" if k.descending else "ASC")
        )
        for k in keys
    )


SERIES_TIME = "datetime"  # 시계열 응답 행에서 시각을 담는 키


def select_series(
    series: Series,
    key_values: Mapping[str, Any],
    start: datetime,
    end: datetime,
    access: Access | None = None,
) -> Statement:
    """객체 하나의 시계열에서 start < 시각 <= end인 행을 시각 순서로 고른다.

    key_values는 그 객체의 속성 값이다. series.key로 시계열의 행을 고른다.
    access가 있으면 시계열 source의 행 필터를 더하고 가린 필드는 NULL로 고른다.
    행 필터가 걸리면 with_actor로 감싸야 실행할 수 있다.
    """
    alias = sql.Identifier("s")
    time = sql.Identifier("s", series.time_column)
    policy = access.conditions(series.source, "s") if access is not None else []
    keys = policy + [
        sql.SQL("{} = %s").format(sql.Identifier("s", column)) for column in series.key.values()
    ]
    masked = set(access.masked_fields(series)) if access is not None else set()
    columns = [sql.SQL("{} AS {}").format(time, sql.Identifier(SERIES_TIME))] + [
        sql.SQL("{} AS {}").format(
            sql.SQL("NULL") if name in masked else sql.Identifier("s", f.column),
            sql.Identifier(name),
        )
        for name, f in series.fields.items()
    ]
    schema, table = series.source.split(".")
    query = sql.SQL(
        "SELECT {columns} FROM {source} {alias} WHERE {keys} AND {time} > %s AND {time} <= %s "
        "ORDER BY {time}"
    ).format(
        columns=sql.SQL(", ").join(columns),
        source=sql.Identifier(schema, table),
        alias=alias,
        keys=sql.SQL(" AND ").join(keys),
        time=time,
    )
    params = tuple(key_values.get(prop) for prop in series.key)
    return Statement(query, (*params, start, end))


# ---------------------------------------------------------------------------
# 링크

# 링크의 한쪽 끝을 무엇으로 채우나.
# 문자열이면 그 별칭의 행(컬럼), Mapping이면 객체 하나의 속성 값(파라미터)이다.
Binding = str | Mapping[str, Any]


def link_scope(
    link: Link,
    ends: Mapping[str, ObjectType],
    values: Mapping[str, Any],
    access: Access | None = None,
) -> Clause:
    """객체 하나(values)에서 link를 따라갈 때, 도착 객체 행(별칭 t)이 맞아야 하는 조건.

    ends는 links.yaml에 적힌 원래 방향의 {"from": 객체, "to": 객체}다. 역방향(inverse)이면
    values가 원래의 to이고 t가 원래의 from이다.

    pick이 있으면 "그 행이 pick으로 고른 행이다"를 조건으로 쓴다. ORDER BY ... LIMIT 1로 쓰면
    링크 API의 필터가 고르기 전에 걸려서 다른 행이 골라질 수 있다.
    access가 있으면 pick 후보도 보이는 행에서만 고른다. 도착 행 t의 행 필터는 select_list가 건다.
    """
    if link.inverse_of is None:
        parts, params = _match(link, ends, {"from": values, "to": T})
        if link.pick is not None:
            # 이 객체(원래 from)가 고른 행이 t여야 한다
            picked, picked_params = _picked(link, ends, values, access)
            to_key = sql.Identifier(T, ends["to"].key.column)
            parts.append(sql.SQL("{} = {}").format(to_key, picked))
            params += picked_params
    else:
        parts, params = _match(link, ends, {"from": T, "to": values})
        if link.pick is not None:
            # t(원래 from)가 고른 행이 이 객체(원래 to)여야 한다
            picked, picked_params = _picked(link, ends, T, access)
            parts.append(sql.SQL("%s = {}").format(picked))
            params += [values.get(ends["to"].primary_key), *picked_params]
    return Clause(sql.SQL("({})").format(sql.SQL(" AND ").join(parts)), tuple(params))


def _picked(
    link: Link, ends: Mapping[str, ObjectType], source: Binding, access: Access | None = None
) -> tuple[sql.Composable, list[Any]]:
    """source(원래 from)에서 pick 규칙으로 고른 to의 primary key를 돌려주는 하위 질의."""
    assert link.pick is not None
    to, candidate = ends["to"], "p"
    where, params = _match(link, ends, {"from": source, "to": candidate})
    pk = sql.Identifier(candidate, to.key.column)
    query = sql.SQL(
        "(SELECT {pk} FROM {source} {alias} WHERE {where} ORDER BY {pick} {dir}, {pk} LIMIT 1)"
    ).format(
        pk=pk,
        source=access.source(to) if access is not None else _source(to),
        alias=sql.Identifier(candidate),
        where=sql.SQL(" AND ").join(where),
        pick=sql.Identifier(candidate, to.properties[link.pick.prop].column),
        dir=sql.SQL("DESC" if link.pick.descending else "ASC"),
    )
    return query, params


def _match(
    link: Link, ends: Mapping[str, ObjectType], bind: Mapping[str, Binding]
) -> tuple[list[sql.Composable], list[Any]]:
    """links.yaml의 join이나 through를 SQL 조건 목록으로. 파라미터는 나오는 순서대로 담는다."""
    params: list[Any] = []

    def ref(side: Side) -> sql.Composable:
        target = bind[side.end]
        column = ends[side.end].properties[side.prop].column
        if isinstance(target, str):
            return sql.Identifier(target, column)
        params.append(target.get(side.prop))
        return sql.Placeholder()

    if link.through is None:
        parts = [
            sql.SQL("{} {} {}").format(ref(c.left), sql.SQL(c.op), ref(c.right)) for c in link.join
        ]
        return parts, params

    via = "via"
    pairs = [
        sql.SQL("{} = {}").format(sql.Identifier(via, column), ref(Side(end, prop)))
        for end in ("from", "to")
        for prop, column in link.through[end].items()
    ]
    schema, table = link.through["source"].split(".")
    exists = sql.SQL("EXISTS (SELECT 1 FROM {source} {alias} WHERE {where})").format(
        source=sql.Identifier(schema, table),
        alias=sql.Identifier(via),
        where=sql.SQL(" AND ").join(pairs),
    )
    return [exists], params


# ---------------------------------------------------------------------------
# 집계 (docs/api.md 2장 "집계", 결정 23)
#
# GROUP BY와 집계 함수를 SQL에서 한 번에 계산해, 목록을 받아 모델이 직접 세지 않게 한다.
# 행을 고르는 WHERE는 목록 조회와 같은 _where라서 정책 행 필터가 그대로 걸린다. 집계 결과에 거는
# 조건(having)은 집계한 하위 질의를 감싼 바깥 WHERE로 만든다. 그래서 집계 이름(count 등)을
# 바깥에서 그대로 쓸 수 있고, total(그룹 수)도 같은 하위 질의로 센다.

AGGREGATE_FUNCTIONS = ("count", "countDistinct", "sum", "avg", "min", "max")
AGGREGATE_RESERVED = frozenset({"groupBy", "metrics", "sort", "limit", "offset", "explain"})
SERIES_AGGREGATE_RESERVED = AGGREGATE_RESERVED | {"from", "to"}
NUMERIC_TYPES = frozenset({"int", "float"})
MAX_GROUP_BY = 3
MAX_METRICS = 10
GROUP = "g"  # 집계한 하위 질의의 별칭


@dataclass(frozen=True)
class Metric:
    """집계 하나. 요청은 함수나 함수:속성이다. 예: count, avg:vibration, countDistinct:comp."""

    function: str
    prop: str | None  # count면 None
    type: str  # 결과 타입. having 값을 읽을 때 쓴다

    @property
    def name(self) -> str:
        """응답과 sort, having에서 쓰는 이름. count, avgVibration, countDistinctMachineId."""
        if self.prop is None:
            return self.function
        return self.function + self.prop[0].upper() + self.prop[1:]


@dataclass(frozen=True)
class AggregateQuery:
    group_by: tuple[str, ...] = ()
    metrics: tuple[Metric, ...] = (Metric("count", None, "int"),)
    filters: tuple[Condition, ...] = ()  # 집계 전에 행을 거른다 (WHERE)
    having: tuple[Condition, ...] = ()  # 집계 결과를 거른다. prop은 Metric.name이다
    sort: tuple[SortKey, ...] = ()  # prop은 groupBy 이름이나 Metric.name이다
    limit: int = DEFAULT_LIMIT
    offset: int = 0

    @property
    def columns(self) -> tuple[str, ...]:
        """응답 항목의 키. groupBy 다음에 metrics 순서다."""
        return (*self.group_by, *(m.name for m in self.metrics))


@dataclass(frozen=True)
class _Field:
    """집계할 수 있는 값 하나. 객체 속성, 파생 속성, 시계열 필드를 같은 모양으로 다룬다."""

    name: str
    type: str
    values: tuple[str, ...] = ()


def parse_aggregate_query(
    obj: ObjectType, params: Mapping[str, str], masked: frozenset[str] = frozenset()
) -> AggregateQuery:
    """GET /aggregates/{type}의 쿼리 문자열을 읽는다.

    groupBy와 metrics에는 저장 속성과 파생 속성을 쓴다. metrics 이름에 __gte 등을 붙이면 having,
    그 밖의 이름은 목록 조회와 같은 필터다. 문제는 모두 모아 한 번에 알린다.
    """
    fields = {
        name: _Field(name, p.type, tuple(p.values))
        for name, p in (*obj.properties.items(), *obj.derived.items())
    }

    def condition(key: str, raw: str) -> Condition:
        return _condition(obj, key, raw, masked)

    return _parse_aggregate(
        params,
        label=obj.name,
        fields=fields,
        groupable=tuple(fields),
        masked=masked,
        reserved=AGGREGATE_RESERVED,
        condition=condition,
    )


def parse_series_aggregate_query(
    owner: ObjectType,
    series: Series,
    params: Mapping[str, str],
    masked: frozenset[str] = frozenset(),
) -> AggregateQuery:
    """GET /aggregates/{type}/{시계열}의 쿼리 문자열을 읽는다. 범위(from, to)는 따로 읽는다.

    groupBy와 필터에는 시계열의 키(machineId)만 쓴다.
    metrics에는 시계열 필드와 시각(datetime)을 쓴다.
    정책으로 가린 필드를 집계하면 평균 등으로 값이 새므로 INVALID_FILTER다.
    """
    keys = tuple(series.key)
    fields = {SERIES_TIME: _Field(SERIES_TIME, "datetime")}
    fields.update({name: _Field(name, f.type) for name, f in series.fields.items()})
    for key in keys:
        prop = owner.properties[key]
        fields[key] = _Field(key, prop.type, tuple(prop.values))

    def condition(key: str, raw: str) -> Condition:
        name = key.partition("__")[0]
        if name not in keys:
            problem = f"{series.name} 집계는 {', '.join(keys)}로만 거릅니다 (범위는 from, to)"
            raise QueryError("INVALID_FILTER", problem)
        return _condition(owner, key, raw, frozenset())

    return _parse_aggregate(
        params,
        label=series.name,
        fields=fields,
        groupable=keys,
        masked=masked,
        reserved=SERIES_AGGREGATE_RESERVED,
        condition=condition,
    )


def _parse_aggregate(
    params: Mapping[str, str],
    *,
    label: str,
    fields: Mapping[str, _Field],
    groupable: tuple[str, ...],
    masked: frozenset[str],
    reserved: frozenset[str],
    condition: Callable[[str, str], Condition],
) -> AggregateQuery:
    violations: list[dict[str, Any]] = []

    def fail(field: str, value: Any, e: QueryError) -> None:
        violations.append(_violation(field, value, e))

    group_by: list[str] = []
    raw_group = params.get("groupBy")
    names = [n for n in (raw_group or "").split(",") if n]
    if len(names) > MAX_GROUP_BY:
        problem = f"groupBy는 {MAX_GROUP_BY}개까지입니다"
        fail("groupBy", raw_group, QueryError("INVALID_INPUT", problem))
    elif len(set(names)) != len(names):
        fail(
            "groupBy",
            raw_group,
            QueryError("INVALID_INPUT", "groupBy에 같은 이름이 두 번 있습니다"),
        )
    else:
        for name in names:
            try:
                group_by.append(_group_field(label, fields, groupable, masked, name).name)
            except QueryError as e:
                fail("groupBy", raw_group, e)

    metrics: list[Metric] = []
    raw_metrics = params.get("metrics")
    specs = [s for s in (raw_metrics if raw_metrics is not None else "count").split(",") if s]
    if not specs:
        fail("metrics", raw_metrics, QueryError("INVALID_INPUT", "metrics가 비어 있습니다"))
    elif len(specs) > MAX_METRICS:
        problem = f"metrics는 {MAX_METRICS}개까지입니다"
        fail("metrics", raw_metrics, QueryError("INVALID_INPUT", problem))
    else:
        for spec in specs:
            try:
                metric = _metric(label, fields, masked, spec)
            except QueryError as e:
                fail("metrics", raw_metrics, e)
                continue
            if metric.name in group_by or any(m.name == metric.name for m in metrics):
                problem = f"{metric.name}이 groupBy나 metrics에 이미 있습니다"
                fail("metrics", raw_metrics, QueryError("INVALID_INPUT", problem))
                continue
            metrics.append(metric)

    by_name = {m.name: m for m in metrics}
    filters: list[Condition] = []
    having: list[Condition] = []
    for key, raw in params.items():
        if key in reserved:
            continue
        name = key.partition("__")[0]
        try:
            if name in by_name:
                having.append(_having(by_name[name], key, raw))
            else:
                filters.append(condition(key, raw))
        except QueryError as e:
            fail(key, raw, e)

    sort: list[SortKey] = []
    raw_sort = params.get("sort")
    columns = (*group_by, *by_name)
    for part in (raw_sort or "").split(","):
        if not part:
            continue
        name = part.removeprefix("-")
        if name not in columns:
            problem = f"sort에는 groupBy나 metrics 이름만 씁니다 ({', '.join(columns)})"
            fail("sort", raw_sort, QueryError("INVALID_FILTER", problem))
            continue
        sort.append(SortKey(name, part.startswith("-")))

    page = {}
    bounds = (("limit", DEFAULT_LIMIT, 1, MAX_LIMIT), ("offset", 0, 0, MAX_OFFSET))
    for name, default, low, high in bounds:
        try:
            page[name] = _int_param(params, name, default, low, high)
        except QueryError as e:
            fail(name, params.get(name), e)

    if violations:
        message = "; ".join(v["detail"]["problem"] for v in violations)
        raise QueryError(violations[0]["code"], message, violations)
    return AggregateQuery(
        group_by=tuple(group_by),
        metrics=tuple(metrics),
        filters=tuple(filters),
        having=tuple(having),
        sort=tuple(sort),
        limit=page["limit"],
        offset=page["offset"],
    )


def _group_field(
    label: str,
    fields: Mapping[str, _Field],
    groupable: tuple[str, ...],
    masked: frozenset[str],
    name: str,
) -> _Field:
    if name not in groupable:
        if name in fields:
            problem = f"{label} 집계의 groupBy는 {', '.join(groupable)}만 씁니다"
        else:
            problem = f"{label}에 속성 {name}이 없습니다"
        raise QueryError("INVALID_FILTER", problem)
    field_ = fields[name]
    if field_.type == "json":
        raise QueryError("INVALID_FILTER", f"{name}은 json이라 묶을 수 없습니다")
    if name in masked:
        raise QueryError("INVALID_FILTER", f"{name}은 정책으로 가린 속성이라 묶을 수 없습니다")
    return field_


def _metric(label: str, fields: Mapping[str, _Field], masked: frozenset[str], spec: str) -> Metric:
    function, sep, prop = spec.partition(":")
    if function not in AGGREGATE_FUNCTIONS:
        problem = f"집계 함수 '{function}'는 없습니다 ({', '.join(AGGREGATE_FUNCTIONS)})"
        raise QueryError("INVALID_INPUT", problem)
    if function == "count":
        if sep:
            problem = "count는 속성 없이 씁니다. 값의 종류 수는 countDistinct:속성입니다"
            raise QueryError("INVALID_INPUT", problem)
        return Metric("count", None, "int")
    if not prop:
        raise QueryError("INVALID_INPUT", f"{function}은 {function}:속성으로 씁니다")
    field_ = fields.get(prop)
    if field_ is None:
        raise QueryError("INVALID_FILTER", f"{label}에 속성 {prop}이 없습니다")
    if field_.type == "json":
        raise QueryError("INVALID_FILTER", f"{prop}은 json이라 집계할 수 없습니다")
    if prop in masked:
        raise QueryError("INVALID_FILTER", f"{prop}은 정책으로 가린 속성이라 집계할 수 없습니다")
    if function == "countDistinct":
        return Metric(function, prop, "int")
    if function in ("sum", "avg"):
        if field_.type not in NUMERIC_TYPES:
            problem = f"{prop}은 {field_.type}이라 {function}을 쓸 수 없습니다 (int, float만)"
            raise QueryError("INVALID_FILTER", problem)
        return Metric(function, prop, "float" if function == "avg" else field_.type)
    if field_.type not in ORDERED_TYPES:
        problem = f"{prop}은 {field_.type}이라 {function}을 쓸 수 없습니다 (int, float, datetime만)"
        raise QueryError("INVALID_FILTER", problem)
    return Metric(function, prop, field_.type)


def _having(metric: Metric, key: str, raw: str) -> Condition:
    _, sep, op = key.partition("__")
    if sep and op not in RANGE_OPERATORS:
        problem = f"집계 결과에는 연산자 '__{op}'를 쓸 수 없습니다 (=, __gt, __gte, __lt, __lte)"
        raise QueryError("INVALID_FILTER", problem)
    return Condition(metric.name, op or "eq", coerce(_Field(metric.name, metric.type), raw))


def select_aggregate(
    obj: ObjectType, a: AggregateQuery, access: Access | None = None
) -> tuple[Statement, Statement]:
    """(항목을 고르는 문장, 그룹 수를 세는 문장). 둘 다 with_clock으로 감싸야 실행할 수 있다."""
    where, params = _where(obj, a.filters, access=access)
    groups = [_column(obj, name, access) for name in a.group_by]
    metrics = [
        _metric_sql(m, None if m.prop is None else _column(obj, m.prop, access)) for m in a.metrics
    ]
    source = sql.SQL("{source} {alias}{where}").format(
        source=_source(obj), alias=ALIAS, where=where
    )
    return _aggregate_statements(a, groups, metrics, source, params)


def select_series_aggregate(
    series: Series,
    a: AggregateQuery,
    start: datetime,
    end: datetime,
    access: Access | None = None,
) -> tuple[Statement, Statement]:
    """시계열 전체에서 start < 시각 <= end인 행을 집계한다. with_actor로 감싸야 실행할 수 있다.

    access가 있으면 시계열 source의 행 필터가 걸린다. 가린 필드는 parse에서 이미 막았다.
    """
    alias = "s"

    def column(name: str) -> sql.Composable:
        if name == SERIES_TIME:
            return sql.Identifier(alias, series.time_column)
        if name in series.key:
            return sql.Identifier(alias, series.key[name])
        return sql.Identifier(alias, series.fields[name].column)

    time = column(SERIES_TIME)
    parts: list[sql.Composable] = access.conditions(series.source, alias) if access else []
    params: list[Any] = []
    for c in a.filters:
        if c.op == "in":
            parts.append(sql.SQL("{} = ANY(%s)").format(column(c.prop)))
        else:
            parts.append(sql.SQL("{} {} %s").format(column(c.prop), sql.SQL(OPERATORS[c.op])))
        params.append(c.value)
    parts += [sql.SQL("{} > %s").format(time), sql.SQL("{} <= %s").format(time)]
    params += [start, end]
    schema, table = series.source.split(".")
    source = sql.SQL("{source} {alias} WHERE {where}").format(
        source=sql.Identifier(schema, table),
        alias=sql.Identifier(alias),
        where=sql.SQL(" AND ").join(parts),
    )
    groups = [column(name) for name in a.group_by]
    metrics = [_metric_sql(m, None if m.prop is None else column(m.prop)) for m in a.metrics]
    return _aggregate_statements(a, groups, metrics, source, params)


def _metric_sql(metric: Metric, column: sql.Composable | None) -> sql.Composable:
    """avg와 float의 sum은 double precision, int의 sum은 bigint로 바꾼다.

    Postgres의 avg(int)와 sum(bigint)은 numeric이라 JSON에 그대로 넣을 수 없다.
    """
    if metric.function == "count":
        return sql.SQL("count(*)")
    if metric.function == "countDistinct":
        return sql.SQL("count(DISTINCT {})").format(column)
    if metric.function == "avg":
        return sql.SQL("avg({})::double precision").format(column)
    if metric.function == "sum":
        cast = "bigint" if metric.type == "int" else "double precision"
        return sql.SQL("sum({})::{}").format(column, sql.SQL(cast))
    return sql.SQL("{}({})").format(sql.SQL(metric.function), column)


def _aggregate_statements(
    a: AggregateQuery,
    groups: list[sql.Composable],
    metrics: list[sql.Composable],
    source: sql.Composable,
    params: list[Any],
) -> tuple[Statement, Statement]:
    columns = [
        sql.SQL("{} AS {}").format(expr, sql.Identifier(name))
        for expr, name in zip([*groups, *metrics], a.columns, strict=True)
    ]
    group_by = (
        sql.SQL(" GROUP BY ") + sql.SQL(", ").join(sql.SQL(str(i + 1)) for i in range(len(groups)))
        if groups
        else sql.SQL("")
    )
    inner = sql.SQL("SELECT {columns} FROM {source}{group_by}").format(
        columns=sql.SQL(", ").join(columns), source=source, group_by=group_by
    )
    having_parts = [
        sql.SQL("{} {} %s").format(sql.Identifier(GROUP, c.prop), sql.SQL(OPERATORS[c.op]))
        for c in a.having
    ]
    having = (
        sql.SQL(" WHERE ") + sql.SQL(" AND ").join(having_parts) if having_parts else sql.SQL("")
    )
    having_params = [c.value for c in a.having]
    grouped = sql.SQL("({inner}) {alias}{having}").format(
        inner=inner, alias=sql.Identifier(GROUP), having=having
    )
    # 요청한 정렬 뒤에 groupBy 오름차순을 붙인다. 같은 값끼리도 페이지가 흔들리지 않는다
    keys = list(a.sort)
    keys += [SortKey(name) for name in a.group_by if name not in {k.prop for k in keys}]
    order = (
        sql.SQL(" ORDER BY ")
        + sql.SQL(", ").join(
            sql.SQL("{} {}").format(
                sql.Identifier(GROUP, k.prop), sql.SQL("DESC" if k.descending else "ASC")
            )
            for k in keys
        )
        if keys
        else sql.SQL("")
    )
    select = sql.SQL("SELECT * FROM {grouped}{order} LIMIT %s OFFSET %s").format(
        grouped=grouped, order=order
    )
    count = sql.SQL("SELECT count(*) FROM {grouped}").format(grouped=grouped)
    all_params = (*params, *having_params)
    return Statement(select, (*all_params, a.limit, a.offset)), Statement(count, all_params)
