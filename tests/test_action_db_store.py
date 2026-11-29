"""DbStore를 실제 Postgres에 붙여 액션 엔진을 돌린다. DB가 없으면 건너뛴다.

적재한 pdm DB는 건드리지 않는다. 같은 서버에 pdm_action_test DB를 따로 만들고 db/*.sql로
빈 스키마를 세운 뒤, 메모리 저장소의 demo_store()와 같은 작은 fixture를 넣는다.
테스트마다 ops를 비운다 (TRUNCATE ... RESTART IDENTITY. 교체 기록 번호는 3287부터 다시 시작한다).
실제 데이터로 도는 흐름은 tests/test_action_db_real.py에 있다.

로컬에서 돌리기: make up-db 뒤 uv run pytest tests/test_action_db_store.py -rs
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Any

import psycopg
import pytest
from action_memory_store import NOW, demo_store
from fastapi.testclient import TestClient
from psycopg import sql

from app import db
from app.action.db_store import DbStore
from app.action.engine import ActionEngine, ActionResponse
from app.action.expr import ExprError
from app.action.spec import load_actions
from app.action.store import StoreConflict
from app.engine import spec
from app.engine.engine import QueryEngine
from app.main import create_app, db_sessions

SPEC = load_actions()
ONTOLOGY = spec.load()
TEST_DB = "pdm_action_test"
DB_DIR = Path(__file__).resolve().parents[1] / "db"

# demo_store()와 같은 설비, 고장 (결정 14). riskLevel, errorCount7d는 여기서는 SQL이 계산하므로
# 메모리 fixture의 값이 나오도록 에러와 교체 기록을 넣었다
#   M17 comp1을 2015-05-01에 교체 → 90일 넘음 → MEDIUM
#   M49 error1(→comp1) 3건이 최근 24시간 안, comp1 교체는 그 전 → HIGH, errorCount7d 3
FIXTURE = """
INSERT INTO raw.vendors VALUES (1, 'Vendor A'), (2, 'Vendor B');
INSERT INTO raw.vendor_models VALUES ('model1', 1), ('model2', 1), ('model3', 2), ('model4', 2);
INSERT INTO raw.components VALUES ('comp1', 'comp1'), ('comp2', 'comp2'),
                                  ('comp3', 'comp3'), ('comp4', 'comp4');
INSERT INTO ref.error_component_map VALUES ('error1', 'comp1'), ('error2', 'comp2'),
                                           ('error3', 'comp3'), ('error4', 'comp4');
INSERT INTO raw.users VALUES
  ('fw1', 'fw1', 'FIELD_WORKER', NULL), ('fw2', 'fw2', 'FIELD_WORKER', NULL),
  ('mech1', 'mech1', 'MECHANIC', NULL), ('mech2', 'mech2', 'MECHANIC', NULL),
  ('mech3', 'mech3', 'MECHANIC', NULL), ('mgr1', 'mgr1', 'MANAGER', NULL),
  ('venA', 'venA', 'VENDOR', 1), ('venB', 'venB', 'VENDOR', 2);
INSERT INTO raw.machines VALUES (17, 'model1', 18), (88, 'model4', 2),
                                (49, 'model2', 10), (3, 'model3', 7);
INSERT INTO raw.failures (failure_id, datetime, machine_id, comp) OVERRIDING SYSTEM VALUE VALUES
  (121, '2015-11-27 06:00', 17, 'comp2'),
  (648, '2015-11-30 06:00', 88, 'comp2'), (649, '2015-11-30 06:00', 88, 'comp4'),
  (300, '2015-06-01 06:00', 49, 'comp1');
INSERT INTO raw.maintenance (maint_id, datetime, machine_id, comp) OVERRIDING SYSTEM VALUE VALUES
  (1500, '2015-05-01 06:00', 17, 'comp1'), (2000, '2015-06-01 06:00', 49, 'comp1');
INSERT INTO raw.errors (datetime, machine_id, error_type) VALUES
  ('2015-12-31 10:00', 49, 'error1'), ('2015-12-31 12:00', 49, 'error1'),
  ('2015-12-31 14:00', 49, 'error1');
"""
OPS_TABLES = ", ".join(
    ["ops.audit_log", "ops.machine_state", "ops.maintenance_log", "ops.work_orders",
     "ops.inspection_requests"]
)  # fmt: skip


def connect_test_db(**kwargs: Any) -> psycopg.Connection:
    s = db.settings()
    return psycopg.connect(
        host=s["POSTGRES_HOST"], port=s["POSTGRES_PORT"], dbname=TEST_DB,
        user=s["POSTGRES_USER"], password=s["POSTGRES_PASSWORD"], options=db.OPTIONS, **kwargs,
    )  # fmt: skip


@pytest.fixture(scope="module")
def conn():
    s = db.settings()
    try:
        admin = psycopg.connect(
            host=s["POSTGRES_HOST"], port=s["POSTGRES_PORT"], dbname="postgres",
            user=s["POSTGRES_USER"], password=s["POSTGRES_PASSWORD"],
            connect_timeout=2, autocommit=True,
        )  # fmt: skip
    except psycopg.OperationalError as e:
        pytest.skip(f"Postgres에 붙을 수 없습니다: {e}".splitlines()[0])
    with admin:
        try:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(TEST_DB)))
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(TEST_DB)))
        except psycopg.Error as e:
            pytest.skip(f"테스트 DB {TEST_DB}를 만들 수 없습니다: {e}".splitlines()[0])
    with connect_test_db(autocommit=True) as test:
        for path in sorted(DB_DIR.glob("*.sql")):
            test.execute(path.read_text(encoding="utf-8"))
        test.execute(FIXTURE)
        yield test


@pytest.fixture
def store(conn) -> DbStore:
    conn.execute(f"TRUNCATE {OPS_TABLES} RESTART IDENTITY")
    return DbStore(QueryEngine(ONTOLOGY, conn, clock=lambda: NOW))


@pytest.fixture
def engine(store: DbStore) -> ActionEngine:
    return ActionEngine(SPEC, store, clock=lambda: NOW)


def run(engine: ActionEngine, action: str, user: str | None, **body: Any) -> ActionResponse:
    return engine.execute(action, user, body)


def status_of(store: DbStore, machine_id: int) -> str:
    return store.attr(store.get("Machine", machine_id), "status")


def codes(res: ActionResponse) -> list[str]:
    return [v["code"] for v in res.body["violations"]]


def count(conn: psycopg.Connection, table: str) -> int:
    return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


# ---------------------------------------------------------------------------
# 엔진 테스트(P/C/S/A)를 DB 저장소로: 메모리 저장소와 같은 응답, 같은 감사 로그
# ---------------------------------------------------------------------------


def wo(machine_id: int, comp: str, type_: str = "CORRECTIVE", assignee: str = "mech1", **extra):
    body = {"machineId": machine_id, "comp": comp, "type": type_, "assigneeId": assignee}
    return ("createWorkOrder", "mgr1", {**body, **extra})


def done(user: str, work_order_id: int):
    return ("completeReplacement", user, {"workOrderId": work_order_id})


def restart(user: str, machine_id: int):
    return ("restartMachine", user, {"machineId": machine_id})


def inspect(user: str, machine_id: int, reason: str = "소음"):
    return ("requestInspection", user, {"machineId": machine_id, "reason": reason})


# test_action_engine.py의 케이스 번호. 케이스마다 빈 ops에서 시작한다
CASES: dict[str, list[tuple[str, str | None, dict[str, Any]]]] = {
    "P1": [inspect("venA", 49)],
    "P2": [("createWorkOrder", "mech1", wo(17, "comp2")[2])],
    "P3": [("createWorkOrder", "fw1", wo(17, "comp2")[2])],
    "P4": [wo(17, "comp2"), done("mgr1", 1)],
    "P5": [wo(17, "comp2"), done("mech2", 1)],
    "P6": [restart("fw1", 17)],
    "P7": [restart("mech1", 17)],
    "C1": [inspect("fw1", 17)],
    "C2": [inspect("fw1", 49), inspect("fw2", 49, "진동")],
    "C3": [wo(17, "comp5")],
    "C4": [wo(17, "comp2", assignee="fw1")],
    "C5": [wo(17, "comp1")],
    "C6": [wo(17, "comp1", "PREVENTIVE")],
    "C7": [wo(17, "comp2"), wo(17, "comp2", assignee="mech2")],
    "C8": [wo(17, "comp2"), done("mech1", 1), done("mech1", 1)],
    "C9": [restart("mgr1", 17)],
    "C10": [wo(17, "comp2"), restart("mgr1", 17)],
    "C11": [restart("mgr1", 49)],
    "ref": [wo(17, "comp2", failureId=300), wo(17, "comp2", failureId=999),
            wo(17, "comp2", inspectionRequestId=999)],
    "S1": [inspect("fw1", 49)],
    "S1-S4": [restart("fw1", 17), restart("mgr1", 17), wo(17, "comp2"), done("mech1", 1),
              restart("mgr1", 17)],
    "second-cycle": [wo(17, "comp2"), done("mech1", 1), restart("mgr1", 17),
                     wo(17, "comp1", "PREVENTIVE", "mech3"), done("mech3", 2),
                     restart("mgr1", 17), restart("mgr1", 17)],
    "S5-S7": [wo(88, "comp2"), restart("mgr1", 88), wo(88, "comp4", assignee="mech2"),
              done("mech1", 1), done("mech2", 2), restart("mgr1", 88)],
    "S8": [inspect("fw1", 49), wo(49, "comp3", "PREVENTIVE", "mech2", inspectionRequestId=1),
           done("mech2", 1), wo(49, "comp1", "PREVENTIVE", inspectionRequestId=1)],
    "errors": [inspect("ghost", 3), inspect(None, 3), ("deleteMachine", "mgr1", {}),
               inspect("fw1", 101), ("requestInspection", "fw1", {"machineId": "17"}),
               ("requestInspection", "fw1", {"machineId": 3, "reason": "x", "extra": 1})],
}  # fmt: skip


@pytest.mark.parametrize("case", CASES)
def test_same_as_memory_store(engine, store, case):
    """응답(status, 본문)과 감사 로그(A1, A2)가 메모리 저장소와 같다."""
    memory_store = demo_store()
    memory = ActionEngine(SPEC, memory_store, clock=lambda: NOW)
    for action, user, body in CASES[case]:
        expected = memory.execute(action, user, body)
        got = engine.execute(action, user, body)
        assert (got.status, got.body) == (expected.status, expected.body), (action, user, body)
    assert [e.record for e in store.find_audit({})] == [
        e.record for e in memory_store.find_audit({})
    ]


def test_find_audit_filters(engine, store):
    memory_store = demo_store()
    memory = ActionEngine(SPEC, memory_store, clock=lambda: NOW)
    for action, user, body in CASES["S1-S4"] + CASES["errors"]:
        memory.execute(action, user, body)
        engine.execute(action, user, body)
    entries = store.find_audit({})
    assert [e.action_id for e in entries] == list(range(1, len(entries) + 1))
    assert all(e.recorded_at.tzinfo is not None for e in entries)  # timestamptz
    for filters in [
        {"result": "DENIED", "actor_id": "mgr1"},
        {"target_type": "Machine", "target_id": 17},
        {"action": "completeReplacement", "result": "ALLOWED"},
        {"actor_id": "ghost"},
        {"stage": None},  # None은 IS NULL로 찾는다
    ]:
        assert [e.record for e in store.find_audit(filters)] == [
            e.record for e in memory_store.find_audit(filters)
        ], filters
    with pytest.raises(ValueError, match="없는 필터"):
        store.find_audit({"actionId": 1})


# ---------------------------------------------------------------------------
# 쓰기
# ---------------------------------------------------------------------------


def test_demo_2_writes_rows(engine, store, conn):
    res = run(engine, "createWorkOrder", "mgr1", machineId=17, comp="comp2",
              type="CORRECTIVE", assigneeId="mech1")  # fmt: skip
    assert res.status == 201
    assert status_of(store, 17) == "MAINTENANCE"
    res = run(engine, "completeReplacement", "mech1", workOrderId=1)
    maint = res.body["created"][0]
    # source는 core.maintenance 뷰가 붙인 값
    assert (maint["id"], maint["properties"]["source"]) == (3287, "ACTION")
    row = conn.execute(
        "SELECT status, completed_at FROM ops.work_orders WHERE work_order_id = 1"
    ).fetchone()
    assert row == ("DONE", NOW)
    res = run(engine, "restartMachine", "mgr1", machineId=17)
    assert res.status == 200
    row = conn.execute("SELECT * FROM ops.machine_state").fetchone()
    assert row == (17, NOW, "mgr1", 1)  # 첫 재가동은 행을 만든다
    assert status_of(store, 17) == "RUNNING"


def test_restart_upserts_machine_state(engine, store, conn):
    """두 번째 재가동은 같은 행을 바꾼다 (결정 21)."""
    for action, user, body in CASES["second-cycle"][:5]:
        assert engine.execute(action, user, body).status in (200, 201)
    assert status_of(store, 17) == "READY"
    res = run(engine, "restartMachine", "mgr1", machineId=17)
    assert res.body["changes"][-1] == {
        "type": "Machine", "id": 17, "field": "status", "before": "READY", "after": "RUNNING"
    }  # fmt: skip
    assert conn.execute("SELECT * FROM ops.machine_state").fetchall() == [(17, NOW, "mgr1", 2)]


def test_evidence_is_jsonb(engine, conn):
    run(engine, "requestInspection", "fw1", machineId=49, reason="소음")
    row = conn.execute("SELECT evidence FROM ops.inspection_requests").fetchone()
    assert row == ({"errorCount7d": 3, "riskLevel": "HIGH"},)


def test_unique_violation_becomes_409_and_rolls_back(store, conn):
    """사전조건을 함께 통과한 동시 요청. 먼저 커밋된 요청의 행을 같은 트랜잭션 안에서 흉내 낸다."""

    class RacingStore(DbStore):
        def create(self, type_name, values):
            if type_name == "WorkOrder":
                conn.execute(
                    "INSERT INTO ops.work_orders (machine_id, comp, type, status, assignee_id, "
                    "created_by, created_at, failure_id) "
                    "VALUES (17, 'comp2', 'CORRECTIVE', 'OPEN', 'mech2', 'mgr1', %s, 121)",
                    (NOW,),
                )
            return super().create(type_name, values)

    engine = ActionEngine(SPEC, RacingStore(store.engine), clock=lambda: NOW)
    res = run(engine, "createWorkOrder", "mgr1", machineId=17, comp="comp2",
              type="CORRECTIVE", assigneeId="mech1")  # fmt: skip
    assert (res.status, codes(res)) == (409, ["OPEN_WORK_ORDER"])
    assert count(conn, "ops.work_orders") == 0  # 흉내 낸 행까지 함께 되돌렸다
    assert count(conn, "ops.audit_log") == 1  # 감사 로그는 트랜잭션 밖에서 남는다


def test_conflict_codes_by_table(store):
    with store.transaction():
        store.create("InspectionRequest", {
            "machineId": 3, "requestedBy": "fw1", "reason": "x", "status": "REQUESTED",
            "createdAt": NOW, "evidence": {},
        })  # fmt: skip
    with pytest.raises(StoreConflict) as e, store.transaction():
        store.create("InspectionRequest", {
            "machineId": 3, "requestedBy": "fw2", "reason": "y", "status": "REQUESTED",
            "createdAt": NOW, "evidence": {},
        })  # fmt: skip
    assert e.value.reason_code == "DUPLICATE_REQUEST"


def test_check_violation_is_not_a_conflict(store):
    """CHECK 위반은 엔진 버그다. 409로 숨기지 않고 그대로 올린다."""
    wo_values = {
        "machineId": 17, "comp": "comp2", "type": "CORRECTIVE", "status": "OPEN",
        "assigneeId": "mech1", "createdBy": "mgr1", "createdAt": NOW, "failureId": 121,
    }  # fmt: skip
    with store.transaction():
        created = store.create("WorkOrder", wo_values)
    with pytest.raises(psycopg.errors.CheckViolation), store.transaction():
        store.update(created, {"status": "DONE"})  # completedAt 없이 DONE
    machine = store.get("Machine", 49)
    with pytest.raises(psycopg.errors.NotNullViolation), store.transaction():
        store.update(machine, {"lastRestartAt": NOW})  # 승인자 없이 재가동 시각


def test_reads_see_writes_in_transaction(store):
    """ObjectRecord는 읽은 순간의 값이다. 쓴 뒤에는 저장 속성도 새 값을 본다."""
    machine = store.get("Machine", 17)
    assert store.attr(machine, "status") == "DOWN"
    with store.transaction():
        created = store.create("WorkOrder", {
            "machineId": 17, "comp": "comp2", "type": "CORRECTIVE", "status": "OPEN",
            "assigneeId": "mech1", "createdBy": "mgr1", "createdAt": NOW, "failureId": 121,
        })  # fmt: skip
        assert store.attr(machine, "status") == "MAINTENANCE"
        store.update(created, {"status": "DONE", "completedAt": NOW})
        assert store.attr(created, "status") == "DONE"  # 저장 속성
        assert store.properties(created)["completedAt"] == NOW
        assert created.properties["status"] == "OPEN"  # 원래 객체는 그대로
        # 교체 기록 없이 DONE만 했으니 고장 121이 다시 덮이지 않는다
        assert store.attr(machine, "status") == "DOWN"


def test_write_rules_follow_objects_yaml(store):
    with pytest.raises(ExprError, match="쓸 수 없는 객체"), store.transaction():
        store.create("FailureEvent", {"machineId": 17})  # raw는 읽기 전용 (결정 6)
    with pytest.raises(ExprError, match="쓸 수 있는 속성"), store.transaction():
        store.update(store.get("Machine", 17), {"model": "model2"})  # write.fields 밖
    with pytest.raises(ExprError, match="쓸 수 있는 속성"), store.transaction():
        store.create("Maintenance", {"source": "RAW"})  # 뷰가 붙이는 값


def test_audit_log_is_append_only(engine, conn):
    run(engine, "requestInspection", "fw1", machineId=49, reason="소음")
    with pytest.raises(psycopg.errors.RaiseException):
        conn.execute("DELETE FROM ops.audit_log")


def test_needs_autocommit(conn):
    with connect_test_db() as plain, pytest.raises(ValueError, match="autocommit"):
        DbStore(QueryEngine(ONTOLOGY, plain))


# ---------------------------------------------------------------------------
# 서버: 요청마다 연결 (app.main.db_sessions)
# ---------------------------------------------------------------------------


@pytest.fixture
def sessions(store):
    return db_sessions(connect=lambda: connect_test_db(autocommit=True), clock=lambda: NOW)


def test_api_with_db_sessions(sessions):
    client = TestClient(create_app(sessions))
    res = client.post("/actions/requestInspection", headers={"X-User-Id": "fw1"},
                      json={"machineId": 49, "reason": "소음"})  # fmt: skip
    assert res.status_code == 201
    evidence = res.json()["created"][0]["properties"]["evidence"]
    assert evidence == {"errorCount7d": 3, "riskLevel": "HIGH"}
    res = client.get("/audit", params={"targetId": 49}, headers={"X-User-Id": "mgr1"})
    assert [i["actionId"] for i in res.json()["items"]] == [1]


def test_vendor_policy_is_on_in_server(sessions):
    """서버 세션은 조회 정책을 켠다 (#33 리뷰). 다른 회사 설비는 없는 설비와 같은 404."""
    client = TestClient(create_app(sessions))
    other = client.post("/actions/restartMachine", headers={"X-User-Id": "venA"},
                        json={"machineId": 88})  # fmt: skip
    own = client.post("/actions/restartMachine", headers={"X-User-Id": "venA"},
                      json={"machineId": 17})  # fmt: skip
    assert (other.status_code, other.json()["reasonCode"]) == (404, "NOT_FOUND")
    assert (own.status_code, own.json()["reasonCode"]) == (403, "ROLE_NOT_ALLOWED")
    # 조회와 액션이 같은 정책 객체를 쓴다. 태그를 바꾼 뒤 둘이 어긋나지 않는다 (#38 리뷰)
    with sessions() as session:
        assert session.query.policy is session.action.visibility.policy
    other_get = client.get("/objects/Machine/88", headers={"X-User-Id": "venA"})
    assert (other_get.status_code, other_get.json()["reasonCode"]) == (404, "NOT_FOUND")


def test_concurrent_requests_use_their_own_connections(sessions, conn):
    """같은 설비, 부품에 작업지시 두 개를 동시에 만들면 하나만 된다. 다른 하나는 409."""
    barrier = Barrier(2)

    def create(assignee: str) -> int:
        with sessions() as session:
            barrier.wait()
            body = {"machineId": 17, "comp": "comp2", "type": "CORRECTIVE", "assigneeId": assignee}
            return session.action.execute("createWorkOrder", "mgr1", body).status

    with ThreadPoolExecutor(2) as pool:
        statuses = sorted(pool.map(create, ["mech1", "mech2"]))
    assert statuses == [201, 409]
    assert count(conn, "ops.work_orders") == 1
    assert count(conn, "ops.audit_log") == 2
