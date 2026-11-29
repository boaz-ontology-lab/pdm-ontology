"""조회 정책(#19)이 실제 DB 조회 결과를 바꾸는지 본다. DB가 없으면 건너뛴다 (conftest.pg).

벤더 A는 model1, model2 설비 33대, 벤더 B는 model3, model4 설비 67대다 (결정 5).
설비 17은 벤더 A, 설비 88은 벤더 B다 (결정 14의 데모 설비).
"""

from __future__ import annotations

from datetime import datetime

import pytest
from policy_snapshot import policy_with_tags, snapshot_tags

from app.engine import spec
from app.engine.engine import QueryEngine
from app.engine.query import QueryError

VEN_A = {"userId": "venA", "role": "VENDOR", "vendorId": 1}
VEN_B = {"userId": "venB", "role": "VENDOR", "vendorId": 2}
MGR = {"userId": "mgr1", "role": "MANAGER", "vendorId": None}
A_MACHINE, B_MACHINE = 17, 88
NOW = datetime(2016, 1, 1, 6)  # 기준 시각 (결정 7). 작업지시와 점검 요청을 넣을 때 쓴다
# 설비의 기록. 모두 machineId로 설비에 이어진다
RECORDS = ("ErrorEvent", "FailureEvent", "Maintenance")


@pytest.fixture(scope="module")
def base(pg):
    return QueryEngine(spec.load(), pg)


@pytest.fixture(scope="module")
def ven_a(base):
    return base.for_actor(VEN_A)


@pytest.fixture(scope="module")
def ven_b(base):
    return base.for_actor(VEN_B)


@pytest.fixture(scope="module")
def mgr(base):
    return base.for_actor(MGR)


def all_items(engine, type_name, params=None):
    page = engine.list(type_name, {**(params or {}), "limit": "500"})
    items, offset = list(page.items), 500
    while len(items) < page.total:
        more = engine.list(type_name, {**(params or {}), "limit": "500", "offset": str(offset)})
        items += more.items
        offset += 500
    return items


def machine_ids(engine) -> set[int]:
    return {m.id for m in all_items(engine, "Machine")}


def not_found(call) -> QueryError:
    with pytest.raises(QueryError) as e:
        call()
    assert (e.value.code, e.value.status) == ("NOT_FOUND", 404)
    return e.value


# ---- 완료 조건 1: venA는 33대, venB는 67대 -------------------------------------


def test_vendor_sees_only_own_machines(ven_a, ven_b, mgr):
    """완료 조건 1. 행 필터는 vendorId로 거르고, 두 벤더의 설비를 합치면 전체다."""
    a, b = all_items(ven_a, "Machine"), all_items(ven_b, "Machine")
    assert (len(a), len(b)) == (33, 67)
    assert {m.properties["vendorId"] for m in a} == {1}
    assert {m.properties["vendorId"] for m in b} == {2}
    assert {m.properties["model"] for m in a} == {"model1", "model2"}
    assert machine_ids(mgr) == {m.id for m in a} | {m.id for m in b}
    assert len(machine_ids(mgr)) == 100


@pytest.mark.parametrize("type_name", RECORDS)
def test_vendor_sees_only_records_of_own_machines(ven_a, ven_b, mgr, type_name):
    """vendorId가 없는 기록(에러, 고장, 교체 기록)도 machineId로 거른다. 둘을 합치면 전체다."""
    a_ids, b_ids = machine_ids(ven_a), machine_ids(ven_b)
    a, b = ven_a.list(type_name, {"limit": "500"}), ven_b.list(type_name, {"limit": "500"})
    assert {r.properties["machineId"] for r in a.items} <= a_ids
    assert {r.properties["machineId"] for r in b.items} <= b_ids
    assert a.total + b.total == mgr.list(type_name).total
    assert a.total == mgr.list(type_name, {"machineId__in": ",".join(map(str, a_ids))}).total


def test_unrestricted_role_sees_everything(base, mgr):
    """policies.yaml에 없는 역할(MANAGER)은 정책 없는 엔진과 결과가 같다."""
    for type_name in ("Machine", *RECORDS, "User", "Vendor"):
        assert mgr.list(type_name).total == base.list(type_name).total
    assert mgr.get("Machine", B_MACHINE) == base.get("Machine", B_MACHINE)


def test_other_vendor_machine_is_not_found(ven_a, mgr):
    """다른 회사 설비를 id로 찾으면 없는 설비와 같다 (403이 아니라 404)."""
    assert mgr.get("Machine", B_MACHINE) is not None
    assert ven_a.get("Machine", B_MACHINE) is None
    assert ven_a.get("Machine", A_MACHINE).properties["vendorId"] == 1
    other = not_found(lambda: ven_a.require("Machine", B_MACHINE))
    missing = not_found(lambda: ven_a.require("Machine", 999))
    assert other.to_body()["message"].replace("88", "999") == missing.to_body()["message"]


def test_filters_cannot_reach_other_vendor(ven_a):
    """필터로 다른 회사 설비를 골라도 0건이다."""
    assert ven_a.list("Machine", {"machineId": str(B_MACHINE)}).total == 0
    assert ven_a.list("Machine", {"model__in": "model3,model4"}).total == 0
    assert ven_a.list("FailureEvent", {"machineId": str(B_MACHINE)}).total == 0


# ---- 완료 조건 2: 링크로 우회해도 다른 회사 설비가 나오지 않는다 -----------------


@pytest.mark.parametrize("type_name, link", [
    ("ErrorEvent", "occurredOn"),
    ("FailureEvent", "failedOn"),
    ("Maintenance", "performedOn"),
])  # fmt: skip
def test_record_to_machine_link_never_reaches_other_vendor(ven_a, mgr, type_name, link):
    """완료 조건 2 (GOV3의 바탕). 링크로 우회해도 다른 회사 설비가 나오지 않는다.

    다른 회사 설비의 기록은 그 자체가 404라서 링크의 출발점이 될 수 없다.
    보이는 기록에서 링크를 따라가면 자기 회사 설비만 나온다.
    """
    other = mgr.list(type_name, {"machineId": str(B_MACHINE), "limit": "1"}).items[0]
    assert ven_a.get(type_name, other.id) is None
    not_found(lambda: ven_a.links(type_name, other.id, link))

    own = ven_a.list(type_name, {"limit": "20"}).items
    for record in own:
        page = ven_a.links(type_name, record.id, link)
        assert [m.properties["vendorId"] for m in page.items] == [1]
        assert ven_a.follow(record, link).properties["vendorId"] == 1


def test_machine_links_from_other_vendor_are_not_found(ven_a):
    for link in ("hasErrors", "hasFailures", "hasMaintenance", "hasWorkOrders", "suppliedBy"):
        not_found(lambda link=link: ven_a.links("Machine", B_MACHINE, link))
    not_found(lambda: ven_a.series("Machine", B_MACHINE, "sensorReadings"))


def test_vendor_to_machine_link_is_filtered(ven_a, mgr):
    """Vendor는 거르지 않는 객체라 벤더 B도 보인다. supplies로 따라가면 자기 회사 설비만 남는다."""
    assert ven_a.get("Vendor", 2) is not None
    assert mgr.links("Vendor", 2, "supplies").total == 67
    assert ven_a.links("Vendor", 2, "supplies").total == 0
    assert ven_a.links("Vendor", 1, "supplies").total == 33


def test_failure_resolved_by_reads_only_visible_maintenance(ven_a, mgr):
    """pick 링크(resolvedBy)도 보이는 교체 기록에서만 고른다. 자기 설비의 기록이라 결과는 같다."""
    for failure in ven_a.list("FailureEvent", {"limit": "30"}).items:
        expected = mgr.follow(failure, "resolvedBy")
        assert ven_a.follow(failure, "resolvedBy") == expected


def test_derived_property_reads_only_visible_rows(base, mgr):
    """파생 속성 SQL의 {객체타입} 자리에도 행 필터가 들어간다.

    지금 스냅샷은 파생 속성이 읽는 기록이 모두 같은 설비라 차이가 드러나지 않는다. 그래서 설비는
    거르지 않고 고장(raw.failures)만 거르는 스냅샷을 만든다. 설비 88(벤더 B)의 미해결 고장
    (결정 14)은 venA의 파생 속성 계산에서 빠져야 한다.
    """
    policy = policy_with_tags({"VendorScoped": {"tables": ["raw.failures"]}})
    ven_a = QueryEngine(base.ontology, base.conn, base.clock, policy).for_actor(VEN_A)
    assert mgr.require("Machine", B_MACHINE).derived["hasOpenFailure"] is True
    machine = ven_a.require("Machine", B_MACHINE)  # 설비는 보인다
    assert machine.derived["hasOpenFailure"] is False
    assert ven_a.links("Machine", B_MACHINE, "hasFailures").total == 0
    assert ven_a.list("Machine", {"hasOpenFailure": "true", "machineId": "88"}).total == 0


# ---- 센서 시계열 가림 ----------------------------------------------------------


def test_vendor_series_masks_process_parameters(ven_a, mgr):
    """시각은 보이고 volt, rotate, pressure, vibration은 null, masked에 이름이 들어간다."""
    params = {"from": "2016-01-01T00:00:00", "to": "2016-01-01T06:00:00"}
    a = ven_a.series("Machine", A_MACHINE, "sensorReadings", params)
    m = mgr.series("Machine", A_MACHINE, "sensorReadings", params)
    assert [r["datetime"] for r in a.items] == [r["datetime"] for r in m.items]
    assert len(a.items) == 6
    fields = ["volt", "rotate", "pressure", "vibration"]
    assert all(r[f] is None for r in a.items for f in fields)
    assert all(r[f] is not None for r in m.items for f in fields)
    assert a.to_json()["masked"] == fields
    assert m.to_json()["masked"] == []


def test_explain_policy(ven_a, mgr):
    machines = ven_a.list("Machine")
    assert [r["rule"] for r in machines.policy["rowFilter"]] == ["ownVendorMachines"]
    assert "maskedColumns" not in machines.policy
    series = ven_a.series("Machine", A_MACHINE, "sensorReadings")
    assert series.policy["maskedColumns"] == ["pressure", "rotate", "vibration", "volt"]
    assert mgr.list("Machine").policy == {}
    assert ven_a.list("User").policy == {}  # 거르지 않는 테이블


def test_masked_object_property_is_null(base, mgr):
    """카탈로그에서 객체 컬럼(core.machine.model)에 ProcessParameter를 붙이면 그 속성이 null이다.

    가린 속성을 읽는 파생 속성(riskLevel 등)은 원래 값으로 계산한다. 가린 속성으로는 거를 수 없다.
    """
    tags = snapshot_tags()
    tags["ProcessParameter"]["columns"].append("core.machine.model")
    policy = policy_with_tags(tags)
    ven_a = QueryEngine(base.ontology, base.conn, base.clock, policy).for_actor(VEN_A)
    machine = ven_a.require("Machine", A_MACHINE)
    assert machine.properties["model"] is None
    assert machine.masked == ("model",)
    assert machine.to_json()["masked"] == ["model"]
    assert machine.derived == mgr.require("Machine", A_MACHINE).derived
    with pytest.raises(QueryError) as e:
        ven_a.list("Machine", {"model": "model1"})
    assert e.value.code == "INVALID_FILTER"
    assert ven_a.list("Machine").items[0].properties["model"] is None
    assert ven_a.links("Vendor", 1, "supplies").items[0].masked == ("model",)


# ---- 완료 조건 4 (데모 3): 태그를 바꾸고 동기화하면 결과가 바뀐다 -------------------


def test_demo_3_tag_change_changes_what_vendor_sees(base, mgr):
    """완료 조건 4. 스냅샷에서 raw.errors의 VendorScoped를 떼면 venA에게 모든 에러가 보이고,
    다시 붙이면 자기 회사 설비의 에러만 보인다. policies.yaml과 엔진 코드는 그대로다.
    """
    tags = snapshot_tags()
    assert "raw.errors" in tags["VendorScoped"]["tables"]
    on = QueryEngine(base.ontology, base.conn, base.clock, policy_with_tags(tags))

    tags["VendorScoped"]["tables"].remove("raw.errors")
    off = QueryEngine(base.ontology, base.conn, base.clock, policy_with_tags(tags))

    everything = mgr.list("ErrorEvent").total
    a_ids = ",".join(map(str, machine_ids(on.for_actor(VEN_A))))
    own = mgr.list("ErrorEvent", {"machineId__in": a_ids}).total
    assert off.for_actor(VEN_A).list("ErrorEvent").total == everything
    assert off.for_actor(VEN_A).list("ErrorEvent", {"machineId": "88"}).total > 0
    assert on.for_actor(VEN_A).list("ErrorEvent").total == own < everything
    assert on.for_actor(VEN_A).list("ErrorEvent", {"machineId": "88"}).total == 0
    # 설비 목록은 그대로다
    assert off.for_actor(VEN_A).list("Machine").total == 33


def test_masked_key_column_still_links(base, mgr):
    """키 컬럼(machine_id)을 가려도 링크와 시계열은 원래 값으로 따라간다. 응답 값만 null이다.

    가린 값으로 링크를 찾으면 결과가 조용히 0건이 된다 (셀프 리뷰 R2).
    """
    tags = snapshot_tags()
    tags["ProcessParameter"]["columns"] += ["raw.errors.machine_id", "core.machine.machine_id"]
    ven_a = QueryEngine(base.ontology, base.conn, base.clock, policy_with_tags(tags)).for_actor(
        VEN_A
    )

    machine = ven_a.require("Machine", A_MACHINE)
    assert (machine.id, machine.properties["machineId"], machine.masked) == (
        17,
        None,
        ("machineId",),
    )
    assert machine.to_json()["id"] == 17
    assert (
        ven_a.links("Machine", A_MACHINE, "hasErrors").total
        == mgr.links("Machine", A_MACHINE, "hasErrors").total
        > 0
    )
    assert len(ven_a.series("Machine", A_MACHINE, "sensorReadings").items) == 24

    error = ven_a.list("ErrorEvent", {"limit": "1"}).items[0]
    assert error.properties["machineId"] is None
    assert [m.id for m in ven_a.links("ErrorEvent", error.id, "occurredOn").items] == [
        mgr.get("ErrorEvent", error.id).properties["machineId"]
    ]


# ---- 작업지시와 점검 요청 (결정 22). 처음에는 0건이라 넣어 보고 되돌린다 ---------------


@pytest.fixture
def ops_rows(pg):
    """설비 17(벤더 A)과 88(벤더 B)에 OPEN 작업지시와 점검 요청을 하나씩 넣는다."""
    rows = {}
    with pg.transaction(force_rollback=True), pg.cursor() as cur:
        for machine_id in (A_MACHINE, B_MACHINE):
            cur.execute(
                "INSERT INTO ops.inspection_requests (machine_id, requested_by, reason, status,"
                " created_at, evidence) VALUES (%s, 'fw1', '진동', 'REQUESTED', %s, '{}')"
                " RETURNING inspection_request_id",
                (machine_id, NOW),
            )
            request_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO ops.work_orders (machine_id, comp, type, status, assignee_id,"
                " created_by, created_at, inspection_request_id) VALUES"
                " (%s, 'comp1', 'PREVENTIVE', 'OPEN', 'mech1', 'mgr1', %s, %s)"
                " RETURNING work_order_id",
                (machine_id, NOW, request_id),
            )
            rows[machine_id] = (cur.fetchone()[0], request_id)
        yield rows


def test_work_orders_and_inspection_requests_are_filtered(ven_a, mgr, ops_rows):
    """작업지시와 점검 요청도 machineId로 거른다. 다른 회사 것은 목록, id, 링크에서 안 보인다."""
    (own_wo, own_ir), (other_wo, other_ir) = ops_rows[A_MACHINE], ops_rows[B_MACHINE]
    for type_name, own, other in (
        ("WorkOrder", own_wo, other_wo),
        ("InspectionRequest", own_ir, other_ir),
    ):
        assert mgr.list(type_name).total == 2
        assert [r.id for r in ven_a.list(type_name).items] == [own]
        assert ven_a.get(type_name, other) is None
        link = "basedOn" if type_name == "WorkOrder" else "concerns"
        not_found(lambda t=type_name, i=other, link=link: ven_a.links(t, i, link))

    assert [m.id for m in ven_a.links("WorkOrder", own_wo, "targets").items] == [A_MACHINE]
    assert [r.id for r in ven_a.links("InspectionRequest", own_ir, "convertedTo").items] == [own_wo]
    assert ven_a.links("Machine", A_MACHINE, "hasWorkOrders").total == 1
    assert ven_a.links("Machine", A_MACHINE, "hasInspectionRequests").total == 1
    # 파생 속성(status)은 자기 설비의 작업지시로 계산한다. OPEN 작업지시가 걸려 MAINTENANCE다
    assert ven_a.require("Machine", A_MACHINE).derived == mgr.require("Machine", A_MACHINE).derived
    assert ven_a.require("Machine", A_MACHINE).derived["hasOpenWorkOrder"] is True
