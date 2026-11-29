"""적재한 실제 데이터(data/load.py)로 데모 흐름을 API 끝까지 돌린다 (#31 검증 조건).

적재한 DB(POSTGRES_DB, 기본 pdm)는 바꾸지 않는다. 그 DB를 템플릿으로 pdm_action_real을 복사해
ops를 비운 뒤 쓰고, 끝나면 지운다. 다음이면 건너뛴다.
  - Postgres에 붙을 수 없다
  - 아직 적재하지 않았다 (raw.machines가 100대가 아니다)
  - 다른 연결이 pdm을 쓰고 있어 복사할 수 없다 (DBeaver, OpenMetadata 수집 등을 닫고 다시)

    make up-db && uv run python data/load.py
    uv run pytest tests/test_action_db_real.py -v -rs
"""

from __future__ import annotations

from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from app import db
from app.main import create_app, db_sessions

REAL_DB = "pdm_action_real"
OPS_TABLES = ", ".join(
    ["ops.audit_log", "ops.machine_state", "ops.maintenance_log", "ops.work_orders",
     "ops.inspection_requests"]
)  # fmt: skip


def _connect(dbname: str, **kwargs: Any) -> psycopg.Connection:
    s = db.settings()
    return psycopg.connect(
        host=s["POSTGRES_HOST"], port=s["POSTGRES_PORT"], dbname=dbname,
        user=s["POSTGRES_USER"], password=s["POSTGRES_PASSWORD"], options=db.OPTIONS, **kwargs,
    )  # fmt: skip


@pytest.fixture(scope="module")
def real_db():
    source = db.settings()["POSTGRES_DB"]
    try:
        with _connect(source, connect_timeout=2) as conn:
            machines = conn.execute("SELECT count(*) FROM raw.machines").fetchone()[0]
    except psycopg.Error as e:
        pytest.skip(f"적재한 {source} DB를 읽을 수 없습니다: {e}".splitlines()[0])
    if machines != 100:
        pytest.skip(f"{source} DB에 설비가 {machines}대입니다. data/load.py로 적재하세요")
    with _connect("postgres", autocommit=True) as admin:
        name, template = sql.Identifier(REAL_DB), sql.Identifier(source)
        try:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(name))
            admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(name, template))
        except psycopg.Error as e:
            pytest.skip(
                f"{source}를 복사할 수 없습니다 (다른 연결을 닫고 다시): {e}".splitlines()[0]
            )
        try:
            with _connect(REAL_DB, autocommit=True) as conn:
                yield conn
        finally:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(name))


@pytest.fixture
def client(real_db) -> TestClient:
    real_db.execute(f"TRUNCATE {OPS_TABLES} RESTART IDENTITY")
    sessions = db_sessions(connect=lambda: _connect(REAL_DB, autocommit=True))
    return TestClient(create_app(sessions))


def post(client: TestClient, action: str, user: str, **body: Any) -> tuple[int, dict]:
    res = client.post(f"/actions/{action}", headers={"X-User-Id": user}, json=body)
    return res.status_code, res.json()


def work_order(client: TestClient, machine_id: int, comp: str, type_: str = "CORRECTIVE",
               assignee: str = "mech1") -> int:  # fmt: skip
    status, body = post(client, "createWorkOrder", "mgr1", machineId=machine_id, comp=comp,
                        type=type_, assigneeId=assignee)  # fmt: skip
    assert status == 201, body
    return body["created"][0]["id"]


def last_status(body: dict) -> str:
    """응답 changes에서 설비 status의 마지막 값."""
    statuses = [c for c in body["changes"] if (c["type"], c["field"]) == ("Machine", "status")]
    return statuses[-1]["after"]


def test_demo_2_machine_17(client):
    """403 → 409 → 201 → 201 → 200, 감사 로그 5행 (결정 14의 고장 121)."""
    status, body = post(client, "restartMachine", "fw1", machineId=17)
    assert (status, body["reasonCode"]) == (403, "ROLE_NOT_ALLOWED")
    status, body = post(client, "restartMachine", "mgr1", machineId=17)
    assert (status, body["reasonCode"]) == (409, "UNRESOLVED_FAILURE")
    failures = body["violations"][0]["detail"]["failures"]
    assert [(f["failureId"], f["comp"]) for f in failures] == [(121, "comp2")]

    wo = work_order(client, 17, "comp2")
    status, body = post(client, "completeReplacement", "mech1", workOrderId=wo)
    assert status == 201
    assert body["created"][0]["properties"]["source"] == "ACTION"
    assert last_status(body) == "READY"
    status, body = post(client, "restartMachine", "mgr1", machineId=17)
    assert (status, last_status(body)) == (200, "RUNNING")

    audit = client.get("/audit", headers={"X-User-Id": "mgr1"}).json()
    assert audit["total"] == 5
    assert [i["result"] for i in audit["items"]] == [
        "DENIED", "DENIED", "ALLOWED", "ALLOWED", "ALLOWED"
    ]  # fmt: skip


def test_second_cycle_machine_17(client):
    """재가동 뒤 예방 정비를 한 번 더 하고 다시 재가동한다 (결정 21)."""
    post(client, "completeReplacement", "mech1", workOrderId=work_order(client, 17, "comp2"))
    assert post(client, "restartMachine", "mgr1", machineId=17)[0] == 200
    wo = work_order(client, 17, "comp1", "PREVENTIVE", "mech3")
    status, body = post(client, "completeReplacement", "mech3", workOrderId=wo)
    assert (status, last_status(body)) == (201, "READY")
    status, body = post(client, "restartMachine", "mgr1", machineId=17)
    assert (status, last_status(body)) == (200, "RUNNING")
    status, body = post(client, "restartMachine", "mgr1", machineId=17)
    assert (status, body["reasonCode"]) == (409, "INVALID_STATE")


def test_simultaneous_failures_machine_88(client):
    """설비 88의 comp2, comp4 고장 (결정 14). 둘 다 고쳐야 재가동된다."""
    comp2 = work_order(client, 88, "comp2")
    status, body = post(client, "restartMachine", "mgr1", machineId=88)
    assert status == 409
    assert [v["code"] for v in body["violations"]] == ["UNRESOLVED_FAILURE", "OPEN_WORK_ORDER"]
    comp4 = work_order(client, 88, "comp4", assignee="mech2")
    assert post(client, "completeReplacement", "mech1", workOrderId=comp2)[0] == 201
    status, body = post(client, "completeReplacement", "mech2", workOrderId=comp4)
    assert (status, last_status(body)) == (201, "READY")
    assert post(client, "restartMachine", "mgr1", machineId=88)[0] == 200


def test_vendor_sees_only_own_machines(client, real_db):
    """다른 회사 설비는 없는 설비와 같은 404, 자기 회사 설비는 권한 단계 403."""
    vendor = dict(real_db.execute("SELECT machine_id, vendor_id FROM core.machine").fetchall())
    ven_a = real_db.execute("SELECT vendor_id FROM raw.users WHERE user_id = 'venA'").fetchone()[0]
    own = next(m for m, v in vendor.items() if v == ven_a)
    other = next(m for m, v in vendor.items() if v != ven_a)
    status, body = post(client, "restartMachine", "venA", machineId=other)
    assert (status, body["reasonCode"]) == (404, "NOT_FOUND")
    status, body = post(client, "restartMachine", "venA", machineId=own)
    assert (status, body["reasonCode"]) == (403, "ROLE_NOT_ALLOWED")
