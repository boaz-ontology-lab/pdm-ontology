"""조회 정책(#19): policies.yaml + policy_tags.yaml 로더와, 액션 엔진의 대상 찾기 404."""

from __future__ import annotations

from pathlib import Path

import action_memory_store
import pytest
import yaml
from action_memory_store import NOW, demo_store
from psycopg import sql

from app.action.engine import ActionEngine
from app.action.spec import load_actions
from app.policy.policy import (
    ONTOLOGY,
    PolicyError,
    Visibility,
    check_policy,
    load_policy,
    load_visibility,
    parse_policy,
)

POLICY = load_policy()
VENDOR_TABLES = {
    "core.machine",
    "core.maintenance",
    "ops.inspection_requests",
    "ops.work_orders",
    "raw.errors",
    "raw.failures",
    "raw.telemetry",
}
SENSORS = {"volt", "rotate", "pressure", "vibration"}
OBJECTS = yaml.safe_load((ONTOLOGY / "objects.yaml").read_text(encoding="utf-8"))
REAL_TAGS = yaml.safe_load((ONTOLOGY / "policy_tags.yaml").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 로더: 실제 ontology 파일
# ---------------------------------------------------------------------------


def test_vendor_policy_from_real_files():
    vendor = POLICY.for_role("VENDOR")
    assert set(vendor.rules_by_table) == VENDOR_TABLES
    assert {r.name for t in VENDOR_TABLES for r in vendor.row_rules(t)} == {"ownVendorMachines"}
    assert vendor.masked_columns("raw.telemetry") == SENSORS
    assert vendor.masked_columns("core.machine") == frozenset()


@pytest.mark.parametrize("role", ["FIELD_WORKER", "MECHANIC", "MANAGER", None])
def test_other_roles_are_unrestricted(role):
    policy = POLICY.for_role(role)
    assert not policy.restricted
    assert policy.row_rules("core.machine") == ()


def test_row_rule_sql():
    rule = POLICY.for_role("VENDOR").row_rules("raw.failures")[0]
    query, params = rule.sql("f", {"vendorId": 1, "userId": "venA"})
    assert query.as_string(None) == (
        '"f"."machine_id" IN (SELECT "machine_id" FROM "core"."machine" WHERE "vendor_id" = %s)'
    )
    assert params == (1,)


def test_row_rule_sql_with_value_expressions():
    """파생 속성처럼 여러 자리에 넣을 때는 파라미터 대신 식을 넣는다 (#33 리뷰)."""
    rule = POLICY.for_role("VENDOR").row_rules("raw.failures")[0]
    actor_vendor = sql.SQL("(SELECT vendor_id FROM actor)")
    query, params = rule.sql("f", values={"vendorId": actor_vendor})
    assert query.as_string(None) == (
        '"f"."machine_id" IN (SELECT "machine_id" FROM "core"."machine" '
        'WHERE "vendor_id" = (SELECT vendor_id FROM actor))'
    )
    assert params == ()
    with pytest.raises(KeyError):
        rule.sql("f", values={})
    with pytest.raises(TypeError):
        rule.sql("f")


def test_explain():
    vendor = POLICY.for_role("VENDOR")
    assert vendor.explain("raw.telemetry") == {
        "rowFilter": [
            {
                "rule": "ownVendorMachines",
                "description": "자기 회사가 납품한 설비와 그 설비의 기록만 보인다 (결정 5)",
            }
        ],
        "maskedColumns": ["pressure", "rotate", "vibration", "volt"],
    }
    assert POLICY.for_role("MANAGER").explain("raw.telemetry") == {}


# ---------------------------------------------------------------------------
# 로더: 틀린 정의
# ---------------------------------------------------------------------------

RULE = {
    "description": "x",
    "column": "machine_id",
    "lookup": "core.machine",
    "key": "machine_id",
    "where": {"vendor_id": "actor.vendorId"},
}
KINDS = {"VendorScoped": "table", "ProcessParameter": "column"}
TAGS = {
    "tags": {
        "VendorScoped": {"tables": ["raw.errors"]},
        "ProcessParameter": {"columns": ["raw.telemetry.volt"]},
    }
}


def vendor_filter(tag: str = "VendorScoped") -> dict:
    return {"tags": KINDS, "roles": {"VENDOR": {"row_filter": [{"tag": tag, "rule": "r"}]}},
            "rules": {"r": RULE}}  # fmt: skip


@pytest.mark.parametrize(
    ("roles", "rules", "message"),
    [
        ({"VENDOR": {"row_filter": [{"tag": "VendorScoped", "rule": "nope"}]}}, {}, "없는 규칙"),
        (
            {"VENDOR": {"row_filter": [{"tag": "ProcessParameter", "rule": "r"}]}},
            {"r": RULE},
            "컬럼에 붙는 태그",
        ),
        ({"VENDOR": {"mask": [{"tag": "VendorScoped"}]}}, {}, "테이블에 붙는 태그"),
        ({}, {"r": {**RULE, "where": {"vendor_id": "1 OR 1=1"}}}, "actor.속성"),
        ({}, {"r": {**RULE, "where": {}}}, "where가 비었다"),
        # 태그 이름 오타는 제한이 풀리지 않고 멈춘다
        ({"VENDOR": {"row_filter": [{"tag": "VendorScope", "rule": "r"}]}}, {"r": RULE},
         "모르는 태그 VendorScope"),
        ({"VENDOR": {"mask": [{"tag": "ProcessParam"}]}}, {}, "모르는 태그 ProcessParam"),
    ],
)  # fmt: skip
def test_bad_policy(roles, rules, message):
    with pytest.raises(PolicyError, match=message):
        parse_policy({"tags": KINDS, "roles": roles, "rules": rules}, TAGS)


@pytest.mark.parametrize(
    ("kinds", "tags", "message"),
    [
        ({"VendorScoped": "row"}, {"tags": {}}, "table 또는 column"),
        (KINDS, {"tags": {"VendorScoped": {"columns": ["raw.errors.machine_id"]}}},
         "테이블 태그가 컬럼에"),
        (KINDS, {"tags": {"ProcessParameter": {"tables": ["raw.telemetry"]}}},
         "컬럼 태그가 테이블에"),
    ],
)  # fmt: skip
def test_bad_tag_kinds(kinds, tags, message):
    with pytest.raises(PolicyError, match=message):
        parse_policy({"tags": kinds}, tags)


def test_tag_with_no_targets_means_nothing_to_filter():
    """OpenMetadata에서 태그를 모두 떼면 스냅샷에서 태그가 빠진다. 그때는 거를 것이 없다."""
    policy = parse_policy(vendor_filter(), {"tags": {}})
    assert not policy.for_role("VENDOR").restricted


# ---------------------------------------------------------------------------
# objects.yaml과 맞춰 보기 (load_policy와 Visibility가 같이 쓴다)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("policies", "tags", "message"),
    [
        # 어떤 객체도 raw.maintenance를 읽지 않는다 (Maintenance는 core.maintenance)
        (vendor_filter(), {"tags": {"VendorScoped": {"tables": ["raw.maintenance"]}}},
         "raw.maintenance은 객체나 시계열이 읽는 테이블이 아니다"),
        ({"tags": KINDS}, {"tags": {"ProcessParameter": {"columns": ["raw.maintenance.comp"]}}},
         "raw.maintenance은 객체나 시계열"),
        ({"tags": KINDS}, {"tags": {"ProcessParameter": {"columns": ["raw.telemetry.speed"]}}},
         "시계열 raw.telemetry의 값 컬럼이 아닌 speed"),
        # key와 시각을 가리면 결과가 바뀌지 않거나(key는 응답에 없다) 시계열을 쓸 수 없다
        ({"tags": KINDS}, {"tags": {"ProcessParameter": {"columns": ["raw.telemetry.machine_id"]}}},
         "값 컬럼이 아닌 machine_id"),
        ({"tags": KINDS}, {"tags": {"ProcessParameter": {"columns": ["raw.telemetry.datetime"]}}},
         "값 컬럼이 아닌 datetime"),
        ({"tags": KINDS}, {"tags": {"ProcessParameter": {"columns": ["core.machine.speed"]}}},
         "없는 컬럼 speed"),
        ({**vendor_filter(), "rules": {"r": {**RULE, "lookup": "raw.vendor_models"}}}, TAGS,
         "lookup raw.vendor_models은 객체의 source가 아니다"),
        ({**vendor_filter(), "rules": {"r": {**RULE, "key": "vendor_id"}}}, TAGS,
         "primary key여야 한다"),
        ({**vendor_filter(), "rules": {"r": {**RULE, "column": "machineid"}}}, TAGS,
         "없는 컬럼 machineid"),
        ({**vendor_filter(), "rules": {"r": {**RULE, "where": {"vendor_id": "actor.vendorID"}}}},
         TAGS, "actor.vendorID는 User에 없는 속성"),
        ({**vendor_filter(), "rules": {"r": {**RULE, "column": "datetime"}}},
         {"tags": {"VendorScoped": {"tables": ["raw.telemetry"]}}},
         "시계열 raw.telemetry의 key가 아닌 컬럼 datetime"),
    ],
)  # fmt: skip
def test_policy_must_match_objects(policies, tags, message):
    policy = parse_policy(policies, tags)
    with pytest.raises(PolicyError, match=message):
        check_policy(policy, OBJECTS)
    with pytest.raises(PolicyError, match=message):
        Visibility(policy, OBJECTS)


def test_undeclared_tags_are_ignored():
    """policies.yaml의 tags에 없는 태그는 정책에 쓰이지 않는다. 카탈로그에서 새 태그를 만들어
    어디에 붙여도(객체가 읽지 않는 raw.maintenance라도) 로드가 멈추지 않는다."""
    tags = {"tags": {**REAL_TAGS["tags"], "Pii": {"tables": ["raw.maintenance"],
                                                   "columns": ["raw.users.name"]}}}  # fmt: skip
    policies = yaml.safe_load((ONTOLOGY / "policies.yaml").read_text(encoding="utf-8"))
    policy = parse_policy(policies, tags)
    check_policy(policy, OBJECTS)
    assert "Pii" not in policy.tag_tables and "Pii" not in policy.tag_columns
    assert policy.for_role("VENDOR") == parse_policy(policies, REAL_TAGS).for_role("VENDOR")


def test_load_policy_checks_objects(tmp_path: Path):
    """조회 엔진만 쓰는 경로(load_policy)에서도 같은 검사가 돈다."""
    tags = tmp_path / "policy_tags.yaml"
    tags.write_text(
        yaml.safe_dump({"tags": {"VendorScoped": {"tables": ["raw.maintenance"]}}}),
        encoding="utf-8",
    )
    with pytest.raises(PolicyError, match="raw.maintenance"):
        load_policy(tags_path=tags)


def test_two_objects_with_same_source():
    objects = {**OBJECTS, "Machine2": OBJECTS["Machine"]}
    with pytest.raises(PolicyError, match="source가 core.machine로 같다"):
        check_policy(POLICY, objects)


# ---------------------------------------------------------------------------
# 액션 엔진: 대상 찾기 단계
# ---------------------------------------------------------------------------

VISIBILITY = load_visibility(POLICY)


@pytest.fixture
def store(monkeypatch):
    # 메모리 저장소는 액션이 쓰는 객체만 안다. 에러(ErrorEvent)는 여기서만 더한다
    monkeypatch.setitem(action_memory_store.PK, "ErrorEvent", "errorEventId")
    s = demo_store()
    s.add("ErrorEvent", errorEventId=1, machineId=17, errorType="error1", datetime=NOW)
    s.add("ErrorEvent", errorEventId=2, machineId=88, errorType="error2", datetime=NOW)
    return s


@pytest.mark.parametrize(
    ("user", "type_name", "object_id", "visible"),
    [
        ("venA", "Machine", 17, True),  # model1, 벤더 A
        ("venA", "Machine", 49, True),  # model2, 벤더 A
        ("venA", "Machine", 88, False),  # model4, 벤더 B
        ("venB", "Machine", 88, True),
        ("venB", "Machine", 17, False),
        ("venA", "FailureEvent", 121, True),  # 설비 17의 고장
        ("venA", "FailureEvent", 648, False),  # 설비 88의 고장
        ("venA", "Maintenance", 2000, True),  # 설비 49의 교체 기록
        ("venB", "Maintenance", 2000, False),
        ("venA", "ErrorEvent", 1, True),  # 설비 17의 에러
        ("venA", "ErrorEvent", 2, False),  # 설비 88의 에러
        ("mgr1", "Machine", 88, True),  # 벤더가 아니면 제한 없음
        ("fw1", "FailureEvent", 648, True),
    ],
)
def test_visibility(store, user, type_name, object_id, visible):
    actor = store.get("User", user)
    obj = store.get(type_name, object_id)
    assert VISIBILITY.allows(store, actor, type_name, obj) is visible


def test_visibility_follows_machine_of_work_order(store):
    """작업지시는 machineId로 설비를 찾아 그 벤더를 본다. 다른 회사 작업지시 번호가 새지 않는다."""
    wo = store.create("WorkOrder", {
        "machineId": 88, "comp": "comp2", "type": "CORRECTIVE", "status": "OPEN",
        "assigneeId": "mech1", "createdBy": "mgr1", "createdAt": NOW, "completedAt": None,
        "failureId": 648, "inspectionRequestId": None,
    })  # fmt: skip
    assert not VISIBILITY.allows(store, store.get("User", "venA"), "WorkOrder", wo)
    assert VISIBILITY.allows(store, store.get("User", "venB"), "WorkOrder", wo)


def test_visibility_follows_machine_of_inspection_request(store):
    req = store.create("InspectionRequest", {
        "machineId": 88, "requestedBy": "fw1", "reason": "소음", "status": "REQUESTED",
        "createdAt": NOW, "evidence": {},
    })  # fmt: skip
    assert not VISIBILITY.allows(store, store.get("User", "venA"), "InspectionRequest", req)
    assert VISIBILITY.allows(store, store.get("User", "venB"), "InspectionRequest", req)


def test_missing_vendor_id_is_not_visible(store):
    """SQL의 vendor_id = NULL처럼, 어느 한쪽이 None이면 보이지 않는다."""
    ghost = store.add("User", userId="venX", role="VENDOR", vendorId=None)
    assert not VISIBILITY.allows(store, ghost, "Machine", store.get("Machine", 17))


def test_demo_3_tag_change_changes_what_vendor_sees(store):
    """데모 3: 카탈로그에서 raw.errors의 VendorScoped를 뗐다가 다시 붙인다.

    ErrorEvent는 raw.errors를 읽으므로 태그를 떼면 venA에게 다른 회사 설비의 에러가 보이고,
    다시 붙이면 사라진다.
    """
    policies = yaml.safe_load((ONTOLOGY / "policies.yaml").read_text(encoding="utf-8"))
    tables = REAL_TAGS["tags"]["VendorScoped"]["tables"]
    untagged = {**REAL_TAGS, "tags": {
        **REAL_TAGS["tags"], "VendorScoped": {"tables": [t for t in tables if t != "raw.errors"]},
    }}  # fmt: skip
    ven_a, error_88 = store.get("User", "venA"), store.get("ErrorEvent", 2)

    before = Visibility(parse_policy(policies, untagged), OBJECTS)
    after = Visibility(parse_policy(policies, REAL_TAGS), OBJECTS)
    assert before.allows(store, ven_a, "ErrorEvent", error_88)
    assert not after.allows(store, ven_a, "ErrorEvent", error_88)
    assert after.policy.for_role("VENDOR").explain("raw.errors")["rowFilter"][0]["rule"] == (
        "ownVendorMachines"
    )


@pytest.fixture
def engine(store):
    return ActionEngine(load_actions(), store, clock=lambda: NOW, visibility=VISIBILITY)


def test_vendor_gets_404_for_other_vendors_machine(engine, store):
    res = engine.execute("restartMachine", "venA", {"machineId": 88})
    assert res.status == 404
    assert res.body["reasonCode"] == "NOT_FOUND"
    assert res.body["violations"][0]["detail"] == {"type": "Machine", "id": 88}
    # 없는 설비와 응답이 같다
    missing = engine.execute("restartMachine", "venA", {"machineId": 999})
    assert {k: v for k, v in missing.body.items() if k != "actionId"} == {
        **{k: v for k, v in res.body.items() if k != "actionId"},
        "violations": [{"code": "NOT_FOUND", "detail": {"type": "Machine", "id": 999}}],
    }
    assert store.audit[0].reason_code == "NOT_FOUND"  # 404도 감사 로그에 남는다


def test_vendor_gets_403_for_own_machine(engine):
    """자기 회사 설비는 보이므로 권한 단계까지 가서 403이다."""
    res = engine.execute("restartMachine", "venA", {"machineId": 17})
    assert (res.status, res.body["reasonCode"]) == (403, "ROLE_NOT_ALLOWED")


def test_invisible_input_ref_is_like_missing(engine):
    """입력이 가리키는 다른 회사 객체도 없는 객체와 같은 422다. 존재가 새어 나가지 않는다."""
    body = {"machineId": 17, "comp": "comp2", "type": "CORRECTIVE", "assigneeId": "mech1"}
    other = engine.execute("createWorkOrder", "venA", {**body, "failureId": 648})  # 설비 88
    missing = engine.execute("createWorkOrder", "venA", {**body, "failureId": 99999})
    assert other.status == missing.status == 422
    [o], [m] = other.body["violations"], missing.body["violations"]
    assert o["detail"]["problem"] == m["detail"]["problem"] == "없는 FailureEvent입니다"
    # 보이는 고장은 입력을 통과해 권한 단계에서 막힌다
    own = engine.execute("createWorkOrder", "venA", {**body, "failureId": 121})
    assert (own.status, own.body["reasonCode"]) == (403, "ROLE_NOT_ALLOWED")


def test_other_roles_unchanged(engine):
    res = engine.execute("restartMachine", "mgr1", {"machineId": 88})
    assert (res.status, res.body["reasonCode"]) == (409, "UNRESOLVED_FAILURE")
