"""조회 정책(#19)을 조회 SQL에 넣는 부분 (app/engine/access.py). DB 없이 SQL 문자열만 본다.

실제 DB에서 결과가 바뀌는지는 test_engine_policy_db.py가 본다.
"""

from __future__ import annotations

import re
from datetime import datetime

import pytest
from policy_snapshot import policy_with_tags

from app.engine import query as q
from app.engine import spec
from app.engine.access import Access
from app.engine.query import Condition, ListQuery, QueryError, SortKey
from app.policy.policy import load_policy

NOW = datetime(2016, 1, 1, 6)
VEN_A = {"userId": "venA", "role": "VENDOR", "vendorId": 1}
MGR = {"userId": "mgr1", "role": "MANAGER", "vendorId": None}
# 규칙 ownVendorMachines를 alias에 건 조건 (값 자리는 WITH actor에서 읽는다)
RULE = (
    '"{alias}"."machine_id" IN (SELECT "machine_id" FROM "core"."machine" '
    'WHERE "vendor_id" = (SELECT "vendorId" FROM "actor"))'
)
PLACEHOLDER = re.compile(r"(?<!%)%s")


@pytest.fixture(scope="module")
def ontology():
    return spec.load()


@pytest.fixture(scope="module")
def policy():
    return load_policy()


def access(ontology, policy, actor=VEN_A) -> Access:
    return Access(policy.for_role(actor["role"]), actor, ontology.objects)


def text(statement: q.Statement) -> str:
    return statement.sql.as_string(None)


def vendor_scoped_tables(policy) -> list[str]:
    return list(policy.for_role("VENDOR").rules_by_table)


def test_list_filters_rows_in_where_and_in_every_object_slot(ontology, policy):
    """완료 조건 2의 바탕: 최상위 WHERE와 파생 속성의 {객체타입} 자리 모두에 행 필터가 들어간다.

    VendorScoped 테이블을 별칭과 함께 읽는 곳은 모두 거른 하위 질의 안("_policy")이어야 한다.
    status와 riskLevel은 고장, 작업지시, 에러, 교체 기록을 모두 읽는다.
    """
    machine = ontology.object("Machine")
    lq = ListQuery(filters=(Condition("status", "eq", "RUNNING"),), sort=(SortKey("riskLevel"),))
    a = access(ontology, policy)
    sql = text(q.with_clock(q.select_list(machine, lq, access=a), NOW, a))

    assert f" WHERE {RULE.format(alias='t')} AND " in sql
    checked = 0
    for table in vendor_scoped_tables(policy):
        schema, name = table.split(".")
        for alias in re.findall(rf'"{schema}"\."{name}" "(\w+)"', sql):
            if (table, alias) == (machine.source, "t"):
                continue  # 최상위 FROM은 위의 WHERE로 거른다
            assert alias == "_policy", f"{table}를 거르지 않고 {alias}로 읽는다"
            checked += 1
    assert checked > 10  # 파생 속성 자리가 실제로 여러 곳 있었다
    assert sql.count(RULE.format(alias="_policy")) == checked


def test_actor_value_is_one_parameter_in_front(ontology, policy):
    """자리가 몇 곳이든 vendorId는 WITH actor의 파라미터 하나다. %s 개수와 파라미터 수가 맞는다."""
    machine = ontology.object("Machine")
    a = access(ontology, policy)
    lq = ListQuery(filters=(Condition("status", "eq", "RUNNING"),), sort=(SortKey("riskLevel"),))
    st = q.with_clock(q.select_list(machine, lq, access=a), NOW, a)

    assert text(st).startswith(
        'WITH clock(now) AS (SELECT %s), "actor"("vendorId") AS (SELECT %s::bigint) SELECT'
    )
    assert st.params == (NOW, 1, "RUNNING", 50, 0)
    assert len(PLACEHOLDER.findall(text(st))) == len(st.params)

    count = q.with_clock(q.count_list(machine, lq, access=a), NOW, a)
    assert count.params == (NOW, 1, "RUNNING")
    assert len(PLACEHOLDER.findall(text(count))) == len(count.params)


def test_missing_vendor_id_is_typed_null(ontology, policy):
    """vendorId가 없는 VENDOR는 NULL::bigint와 비교해 0행이다. 형이 없으면 integer = text 오류다."""
    a = access(ontology, policy, {"role": "VENDOR", "vendorId": None})
    sql, params = a.cte()
    assert sql.as_string(None) == '"actor"("vendorId") AS (SELECT %s::bigint)'
    assert params == (None,)


def test_unrestricted_role_gets_the_same_sql(ontology, policy):
    """policies.yaml에 없는 역할(MANAGER)은 정책이 없을 때와 SQL이 같다."""
    machine = ontology.object("Machine")
    lq = ListQuery(filters=(Condition("status", "eq", "DOWN"),), sort=(SortKey("riskLevel"),))
    mgr = access(ontology, policy, MGR)
    assert mgr.cte() is None
    assert text(q.with_clock(q.select_list(machine, lq, access=mgr), NOW, mgr)) == text(
        q.with_clock(q.select_list(machine, lq), NOW)
    )
    assert mgr.explain("core.machine") == {}


def test_get_and_derived_by_id_are_filtered(ontology, policy):
    """다른 회사 설비를 id로 찾으면 0행이다 (404). 파라미터는 now, vendorId, id 순서다."""
    machine = ontology.object("Machine")
    a = access(ontology, policy)
    st = q.with_clock(q.select_by_id(machine, 88, a), NOW, a)
    assert f' WHERE {RULE.format(alias="t")} AND "t"."machine_id" = %s' in text(st)
    assert st.params == (NOW, 1, 88)

    st = q.with_clock(q.select_derived(machine, "status", 88, a), NOW, a)
    assert st.params == (NOW, 1, 88)
    assert len(PLACEHOLDER.findall(text(st))) == 3


def test_link_scope_and_pick_read_only_visible_rows(ontology, policy):
    """링크 도착 행은 WHERE로, pick(resolvedBy)의 후보는 거른 하위 질의로 고른다."""
    failure, maint = ontology.object("FailureEvent"), ontology.object("Maintenance")
    link = ontology.link("FailureEvent", "resolvedBy")
    a = access(ontology, policy)
    values = {"failureId": 1, "machineId": 17, "comp": "comp2", "datetime": NOW}
    scope = q.link_scope(link, {"from": failure, "to": maint}, values, a)
    st = q.with_clock(q.select_list(maint, q.ALL, scope, a), NOW, a)
    sql = text(st)
    assert f" WHERE {RULE.format(alias='t')} AND " in sql
    inner = RULE.format(alias="_policy")
    assert f'FROM (SELECT * FROM "core"."maintenance" "_policy" WHERE {inner}) "p"' in sql
    assert len(PLACEHOLDER.findall(sql)) == len(st.params)


def test_series_masks_fields_and_filters_rows(ontology, policy):
    """센서 시계열: 시각은 그대로, ProcessParameter 컬럼은 NULL. raw.telemetry도 VendorScoped다."""
    series = ontology.object("Machine").timeseries["sensorReadings"]
    a = access(ontology, policy)
    st = q.with_actor(q.select_series(series, {"machineId": 17}, NOW, NOW, a), a)
    sql = text(st)
    nulls = 'NULL AS "volt", NULL AS "rotate", NULL AS "pressure", NULL AS "vibration"'
    assert f'"s"."datetime" AS "datetime", {nulls} FROM' in sql
    assert f"WHERE {RULE.format(alias='s')} AND " in sql
    assert st.params == (1, 17, NOW, NOW)
    assert a.masked_fields(series) == ("volt", "rotate", "pressure", "vibration")
    assert a.explain("raw.telemetry")["maskedColumns"] == [
        "pressure",
        "rotate",
        "vibration",
        "volt",
    ]

    mgr = access(ontology, policy, MGR)
    st = q.with_actor(q.select_series(series, {"machineId": 17}, NOW, NOW, mgr), mgr)
    assert text(st) == text(q.select_series(series, {"machineId": 17}, NOW, NOW))
    assert mgr.masked_fields(series) == ()


# ---- 객체 속성 가림 ------------------------------------------------------------
# 지금 스냅샷은 시계열 컬럼만 가린다. 카탈로그에서 객체 컬럼(core.machine.model)에
# ProcessParameter를 붙인 경우를 정책으로 만들어 본다.


@pytest.fixture(scope="module")
def model_masked(ontology):
    p = policy_with_tags({"ProcessParameter": {"columns": ["core.machine.model"]}})
    return Access(p.for_role("VENDOR"), VEN_A, ontology.objects)


def test_masked_property_names(ontology, model_masked):
    """가릴 객체 속성. SQL은 원래 값을 고르고 응답에서 지운다 (링크 키로 쓸 수 있어서)."""
    machine = ontology.object("Machine")
    assert model_masked.masked_properties(machine) == ("model",)
    assert '"t"."model" AS "model"' in text(q.select_list(machine, q.ALL, access=model_masked))
    assert model_masked.masked_properties(ontology.object("FailureEvent")) == ()


@pytest.mark.parametrize(
    "params", [{"model": "model1"}, {"model__in": "model1,model2"}, {"sort": "-model"}]
)
def test_cannot_filter_or_sort_by_masked_property(ontology, params):
    """가린 속성으로 거르거나 정렬하면 값을 알아낼 수 있으므로 422 INVALID_FILTER다."""
    machine = ontology.object("Machine")
    with pytest.raises(QueryError) as e:
        q.parse_list_query(machine, {**params, "age__gte": "x"}, frozenset({"model"}))
    assert e.value.code == "INVALID_FILTER"
    problems = [v["detail"]["problem"] for v in e.value.violations]
    assert "model은 정책으로 가린 속성이라 거르거나 정렬할 수 없습니다" in problems
    assert len(problems) == 2  # 다른 필터의 문제도 함께 모은다


def test_list_query_object_is_checked_too():
    lq = ListQuery(filters=(Condition("model", "eq", "model1"),), sort=(SortKey("model"),))
    with pytest.raises(QueryError) as e:
        q.check_masked(lq, frozenset({"model"}))
    assert e.value.code == "INVALID_FILTER"
    assert len(e.value.violations) == 1
    q.check_masked(lq, frozenset())
