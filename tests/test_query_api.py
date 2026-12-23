"""조회 API(docs/api.md 2장)를 HTTP로 검사한다. 조회 결과 자체는 test_engine_*.py가 본다.

DB가 필요한 테스트는 conftest.pg가 없으면 건너뛴다. OpenAPI와 api.md를 맞춰 보는 테스트와
쿼리 문자열 검사는 DB 없이 돈다.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from pathlib import Path

import pytest
from action_memory_store import NOW, MemoryStore, demo_store
from fastapi.testclient import TestClient

from app import db
from app.action.engine import ActionEngine
from app.action.spec import load_actions
from app.api.common import Session, fixed_sessions
from app.engine import spec
from app.engine.engine import QueryEngine
from app.engine.query import QueryError
from app.engine.router import _params
from app.main import create_app

API_DOC = Path(__file__).resolve().parents[1] / "docs" / "api.md"
MGR = {"X-User-Id": "mgr1"}


@pytest.fixture(scope="module")
def ontology():
    return spec.load()


def action_engine() -> ActionEngine:
    return ActionEngine(load_actions(), demo_store(), clock=lambda: NOW)


@pytest.fixture(scope="module")
def client(pg, ontology):
    """요청마다 autocommit 연결을 하나 열어 세션의 조회 엔진을 만들고, 닫을 때는 커밋 없이 닫는다.

    사용자 확인(current_user)은 세션의 users, 곧 조회 엔진으로 DB의 raw.users를 읽는다.
    액션 엔진은 DB 저장소가 생기기 전이라 메모리 저장소로 자리만 채운다.
    pg는 DB가 없으면 건너뛰려고 받는다.
    """
    engine = action_engine()

    @contextmanager
    def db_session():
        conn = db.connect(autocommit=True)
        try:
            query = QueryEngine(ontology, conn)
            yield Session(action=engine, query=query, users=query)
        finally:
            conn.close()

    return TestClient(create_app(db_session))


@pytest.fixture
def offline_client():
    """세션을 열면 실패하는 앱. DB에 닿기 전에 끝나야 하는 경로(OpenAPI)에 쓴다."""

    @contextmanager
    def no_session():
        raise AssertionError("이 테스트는 세션을 열면 안 됩니다")
        yield

    return TestClient(create_app(no_session))


def get(client: TestClient, url: str, user: str | None = "mgr1", **params):
    headers = {"X-User-Id": user} if user else {}
    return client.get(url, params=params, headers=headers)


def failure(res, status: int, code: str) -> dict:
    """docs/api.md 1장 실패 응답 모양인지 보고 본문을 돌려준다."""
    body = res.json()
    assert res.status_code == status, body
    assert set(body) == {"result", "stage", "reasonCode", "message", "violations"}
    assert body["reasonCode"] == code == body["violations"][0]["code"]
    return body


# ---------------------------------------------------------------------------
# 완료 조건 1: 엔드포인트마다 정상, 404, 422

OK = [
    ("/object-types", {}),
    ("/objects/Machine", {"riskLevel": "HIGH"}),
    ("/objects/Machine/17", {}),
    ("/objects/Machine/17/links/hasFailures", {"isResolved": "false"}),
    ("/objects/Machine/17/sensorReadings", {}),
    ("/aggregates/FailureEvent", {"groupBy": "machineId", "count__gte": "8"}),
    ("/aggregates/Machine/sensorReadings", {"groupBy": "machineId", "metrics": "avg:vibration"}),
]
NOT_FOUND = [
    "/objects/Alarm",  # 없는 객체 타입
    "/objects/Alarm/1",
    "/objects/Machine/999",  # 없는 객체
    "/objects/Machine/999/links/hasFailures",
    "/objects/Machine/17/links/hasAlarms",  # 없는 링크
    "/objects/Machine/999/sensorReadings",
    "/aggregates/Alarm",
]
INVALID = [
    ("/object-types", {"type": "Machine"}, "INVALID_INPUT"),  # 파라미터를 받지 않는다
    ("/objects/Machine", {"status": "BROKEN"}, "INVALID_FILTER"),
    ("/objects/Machine", {"limit": "501"}, "INVALID_INPUT"),
    ("/objects/Machine/abc", {}, "INVALID_INPUT"),
    ("/objects/Machine/17", {"explain": "true"}, "INVALID_INPUT"),
    ("/objects/Machine/17/links/hasFailures", {"comp__gte": "comp1"}, "INVALID_FILTER"),
    ("/objects/Machine/abc/links/hasFailures", {}, "INVALID_INPUT"),
    ("/objects/Machine/17/sensorReadings", {"from": "yesterday"}, "INVALID_INPUT"),
    ("/objects/Machine/abc/sensorReadings", {}, "INVALID_INPUT"),
    # DB가 받지 못하는 값도 500이 아니라 422다
    ("/objects/Machine", {"offset": str(2**63)}, "INVALID_INPUT"),
    ("/objects/Machine/17/links/hasFailures", {"offset": "9" * 20}, "INVALID_INPUT"),
    ("/objects/FailureEvent", {"comp": "a\x00b"}, "INVALID_FILTER"),
    ("/objects/ErrorEvent", {"errorType__in": "a\x00,b"}, "INVALID_FILTER"),
    ("/objects/User/a%00b", {}, "INVALID_INPUT"),
    ("/aggregates/FailureEvent", {"groupBy": "alarm"}, "INVALID_FILTER"),
    ("/aggregates/FailureEvent", {"metrics": "median:datetime"}, "INVALID_INPUT"),
    ("/aggregates/FailureEvent", {"metrics": "avg:comp"}, "INVALID_FILTER"),
    ("/aggregates/FailureEvent", {"count__in": "1,2"}, "INVALID_FILTER"),
    ("/aggregates/FailureEvent", {"sort": "-datetime"}, "INVALID_FILTER"),
    ("/aggregates/FailureEvent", {"limit": "0"}, "INVALID_INPUT"),
    ("/aggregates/Machine/sensorReadings", {"groupBy": "datetime"}, "INVALID_FILTER"),
    ("/aggregates/Machine/sensorReadings", {"vibration__gte": "40"}, "INVALID_FILTER"),
    ("/aggregates/Machine/sensorReadings", {"from": "yesterday"}, "INVALID_INPUT"),
]


@pytest.mark.parametrize(("url", "params"), OK)
def test_endpoint_ok(client, url, params):
    res = get(client, url, **params)
    assert res.status_code == 200, res.json()


@pytest.mark.parametrize("url", NOT_FOUND)
def test_endpoint_not_found(client, url):
    failure(get(client, url), 404, "NOT_FOUND")


@pytest.mark.parametrize(("url", "params", "code"), INVALID)
def test_endpoint_invalid(client, url, params, code):
    body = failure(get(client, url, **params), 422, code)
    assert body["stage"] == "INPUT"
    assert set(body["violations"][0]["detail"]) == {"field", "problem", "value"}


@pytest.mark.parametrize("url", [url for url, _ in OK])
@pytest.mark.parametrize("user", [None, "ghost"])
def test_endpoint_needs_user(client, url, user):
    """X-User-Id가 없거나 없는 사용자면 401. 사용자 확인이 입력 검사보다 먼저다."""
    body = failure(get(client, url, user, limit="abc"), 401, "UNKNOWN_USER")
    assert body["stage"] == "AUTH"
    assert body["violations"][0]["detail"] == {"userId": user}


def test_users_come_from_the_session(pg, ontology):
    """users를 준 세션은 그쪽(DB의 raw.users)에서 사용자를 찾는다.

    액션 저장소는 사용자가 하나도 없는 빈 메모리 저장소라, 그쪽을 보면 401이 된다.
    """
    empty = ActionEngine(load_actions(), MemoryStore(), clock=lambda: NOW)

    @contextmanager
    def db_session():
        conn = db.connect(autocommit=True)
        try:
            query = QueryEngine(ontology, conn)
            yield Session(action=empty, query=query, users=query)
        finally:
            conn.close()

    client = TestClient(create_app(db_session))
    assert get(client, "/objects/Machine/17", user="venA").status_code == 200
    failure(get(client, "/objects/Machine/17", user="ghost"), 401, "UNKNOWN_USER")


def test_session_without_users_falls_back_to_action_store():
    """users가 없는 세션(액션 메모리 테스트)은 지금처럼 액션 저장소에서 찾는다."""
    session = Session(action=action_engine())
    assert session.user_source() is session.action.store
    assert session.user_source().get("User", "mgr1") is not None


def test_empty_user_header_is_unknown(client):
    failure(client.get("/objects/Machine", headers={"X-User-Id": ""}), 401, "UNKNOWN_USER")


# ---------------------------------------------------------------------------
# 응답 모양 (docs/api.md 2장)


def test_get_object(client):
    body = get(client, "/objects/Machine/17").json()
    assert (body["type"], body["id"], body["masked"]) == ("Machine", 17, [])
    assert body["properties"]["machineId"] == 17
    assert body["derived"]["status"] == "DOWN"


def test_list_objects(client):
    body = get(client, "/objects/Machine", riskLevel="HIGH", sort="-machineId", limit="2").json()
    assert (body["type"], body["total"]) == ("Machine", 5)
    ids = [i["id"] for i in body["items"]]
    assert len(ids) == 2 and ids == sorted(ids, reverse=True)
    assert "explain" not in body


def test_list_empty(client):
    body = get(client, "/objects/Machine", machineId="999").json()
    assert (body["total"], body["items"]) == (0, [])


@pytest.mark.parametrize("type_name", ["Machine", "ErrorEvent", "FailureEvent", "Maintenance",
                                       "Component", "Vendor", "User", "WorkOrder",
                                       "InspectionRequest"])  # fmt: skip
def test_every_object_type_is_json(client, type_name):
    """모든 객체 타입의 저장 값과 파생 값이 JSON으로 나간다."""
    res = get(client, f"/objects/{type_name}", limit="5")
    assert res.status_code == 200
    assert res.json()["type"] == type_name


def test_follow_link(client):
    body = get(client, "/objects/Machine/17/links/hasFailures", isResolved="false").json()
    assert {k: body[k] for k in ("from", "link", "to", "total")} == {
        "from": {"type": "Machine", "id": 17},
        "link": "hasFailures",
        "to": "FailureEvent",
        "total": 1,
    }
    assert body["items"][0]["id"] == 121  # 데모 2번의 미해결 고장 (결정 14)


def test_follow_link_empty(client):
    body = get(client, "/objects/Machine/17/links/hasWorkOrders").json()
    assert (body["total"], body["items"]) == (0, [])


def test_follow_single_link_is_a_list(client):
    """객체 하나로 이어지는 링크(N:1)도 링크 API에서는 목록이다."""
    body = get(client, "/objects/FailureEvent/121/links/failedOn").json()
    assert [i["id"] for i in body["items"]] == [17]


def test_explain_returns_the_sql(client):
    body = get(client, "/objects/Machine", model__in="model1,model2", explain="true").json()
    assert body["total"] == 33
    sql = body["explain"]["sql"]
    assert sql.startswith("WITH clock(now) AS") and "ANY('{model1,model2}')" in sql

    body = get(client, "/objects/Machine/17/links/hasFailures", explain="true").json()
    assert "explain" in body
    body = get(client, "/objects/Machine/17/sensorReadings", explain="true").json()
    assert '"raw"."telemetry"' in body["explain"]["sql"]

    body = get(client, "/objects/Machine", explain="false").json()
    assert "explain" not in body


def test_object_types(client, ontology):
    body = get(client, "/object-types").json()
    assert body["total"] == len(ontology.objects)
    machine = next(i for i in body["items"] if i["name"] == "Machine")
    assert machine["primaryKey"] == "machineId"
    assert {"status", "riskLevel"} <= {d["name"] for d in machine["derived"]}
    assert "hasFailures" in {link["name"] for link in machine["links"]}
    (series,) = machine["timeseries"]
    assert series["name"] == "sensorReadings"
    assert [f["name"] for f in series["fields"]] == ["volt", "rotate", "pressure", "vibration"]
    status = next(d for d in machine["derived"] if d["name"] == "status")
    assert status["values"] == ["DOWN", "MAINTENANCE", "READY", "RUNNING"]
    # 컬럼 이름과 SQL은 내보내지 않는다
    assert "column" not in machine["properties"][0] and "sql" not in status

    failure_event = next(i for i in body["items"] if i["name"] == "FailureEvent")
    resolves = {link["name"]: link for link in failure_event["links"]}["resolvedBy"]
    assert (resolves["to"], resolves["cardinality"]) == ("Maintenance", "many_to_zero_or_one")


# ---------------------------------------------------------------------------
# 센서 시계열


def test_sensor_readings_default_is_last_24_hours(client):
    body = get(client, "/objects/Machine/17/sensorReadings").json()
    assert body["from"] == {"type": "Machine", "id": 17}
    assert body["series"] == "sensorReadings"
    assert body["range"] == {"from": "2015-12-31T06:00:00", "to": "2016-01-01T06:00:00"}
    assert body["total"] == len(body["items"]) == 24
    first, last = body["items"][0], body["items"][-1]
    assert (first["datetime"], last["datetime"]) == ("2015-12-31T07:00:00", "2016-01-01T06:00:00")
    assert set(first) == {"datetime", "volt", "rotate", "pressure", "vibration"}
    assert body["masked"] == []


def test_sensor_readings_range_excludes_from_and_includes_to(client):
    body = get(
        client,
        "/objects/Machine/17/sensorReadings",
        **{"from": "2015-06-01T00:00:00", "to": "2015-06-01T03:00:00"},
    ).json()
    times = [i["datetime"] for i in body["items"]]
    assert times == ["2015-06-01T01:00:00", "2015-06-01T02:00:00", "2015-06-01T03:00:00"]


def test_sensor_readings_stop_at_now(client):
    """to가 기준 시각보다 뒤여도 기준 시각까지만 준다 (결정 7)."""
    body = get(client, "/objects/Machine/17/sensorReadings", **{"to": "2016-02-01T00:00:00"}).json()
    assert body["range"]["to"] == "2016-01-01T06:00:00"
    assert body["items"][-1]["datetime"] == "2016-01-01T06:00:00"


@pytest.mark.parametrize(
    "params",
    [
        {"from": "2016-01-01T06:00:00"},  # 기준 시각과 같거나 뒤
        {"from": "2015-06-01T03:00:00", "to": "2015-06-01T03:00:00"},
        {"from": "2015-06-01T00:00:00+09:00"},  # 시간대를 붙임
        {"start": "2015-06-01T00:00:00"},  # 없는 파라미터
        {"to": "0001-01-01T00:00:00"},  # 24시간 전이 없다. 500이 아니라 422
    ],
)
def test_sensor_readings_invalid_range(client, params):
    failure(get(client, "/objects/Machine/17/sensorReadings", **params), 422, "INVALID_INPUT")


def test_sensor_readings_is_only_for_machine(client):
    """시계열 경로는 api.md 2장대로 Machine에만 있다. 다른 타입은 없는 경로다."""
    failure(get(client, "/objects/FailureEvent/121/sensorReadings"), 404, "NOT_FOUND")


# ---------------------------------------------------------------------------
# 쿼리 문자열 (DB 없이)


def test_repeated_parameter_is_rejected():
    """같은 이름을 두 번 쓰면 마지막 값만 남아 조건 하나가 조용히 빠지므로 422로 막는다."""
    from starlette.datastructures import QueryParams

    with pytest.raises(QueryError) as e:
        _params(QueryParams("model=model1&model=model2"))
    assert e.value.code == "INVALID_INPUT"
    assert e.value.violations[0]["detail"]["field"] == "model"
    assert "model__in" in e.value.violations[0]["detail"]["problem"]


@pytest.mark.parametrize(
    ("name", "filters"),
    [("limit", True), ("sort", True), ("explain", True), ("from", False), ("start", False)],
)
def test_repeated_non_filter_parameter_does_not_suggest_in(name, filters):
    """필터가 아닌 파라미터에 __in을 권하면 그대로 따랐을 때 422가 또 난다. 시계열은 필터가 없다."""
    from starlette.datastructures import QueryParams

    with pytest.raises(QueryError) as e:
        _params(QueryParams([(name, "true"), (name, "false")]), filters=filters)
    problems = [v["detail"]["problem"] for v in e.value.violations if v["detail"]["field"] == name]
    assert problems and all("__in" not in p for p in problems)


@pytest.mark.parametrize("value", ["1", "TRUE", "yes", ""])
def test_explain_is_true_or_false(value):
    from starlette.datastructures import QueryParams

    with pytest.raises(QueryError) as e:
        _params(QueryParams({"explain": value}))
    assert e.value.violations[0]["detail"] == {
        "field": "explain",
        "problem": "explain은 true나 false입니다",
        "value": value,
    }


# ---------------------------------------------------------------------------
# 완료 조건 2: /docs(OpenAPI)와 docs/api.md 2장이 맞음


def _documented_endpoints() -> set[tuple[str, str]]:
    """api.md 2장 엔드포인트 표의 (메서드, 경로)."""
    text = API_DOC.read_text(encoding="utf-8")
    section = text.split("## 2. 조회 API", 1)[1].split("\n## 3.", 1)[0]
    table = section.split("### 엔드포인트", 1)[1].split("\n### ", 1)[0]
    return set(re.findall(r"^\| `(GET|POST) (/[^`]*)` \|", table, flags=re.M))


def test_openapi_matches_api_doc(offline_client):
    doc = offline_client.get("/openapi.json").json()
    served = {
        (method.upper(), path)
        for path, item in doc["paths"].items()
        for method, op in item.items()
        if "query" in op.get("tags", [])
    }
    assert served == _documented_endpoints()
    assert len(served) == 7


def _query_operations(doc) -> dict[str, dict]:
    return {
        path: op
        for path, item in doc["paths"].items()
        for op in item.values()
        if "query" in op.get("tags", [])
    }


def test_openapi_documents_failure_shape(offline_client):
    """/docs의 401, 404, 422가 FastAPI 기본 {"detail": [...]}이 아니라 api.md 1장 실패 응답이다."""
    doc = offline_client.get("/openapi.json").json()
    for path, op in _query_operations(doc).items():
        responses = op["responses"]
        assert {"200", "401", "404", "422"} <= set(responses), path
        for status in ("401", "404", "422"):
            ref = responses[status]["content"]["application/json"]["schema"]["$ref"]
            assert ref == "#/components/schemas/FailureBody", (path, status)
    body = doc["components"]["schemas"]["FailureBody"]
    assert set(body["required"]) == {"result", "stage", "reasonCode", "message", "violations"}


def test_openapi_lists_query_parameters(offline_client):
    ops = _query_operations(offline_client.get("/openapi.json").json())

    def names(path, where="query"):
        return {p["name"] for p in ops[path].get("parameters", []) if p["in"] == where}

    assert names("/objects/{type}") == {"sort", "limit", "offset", "explain"}
    assert names("/objects/{type}/{id}/links/{link}") == {"sort", "limit", "offset", "explain"}
    assert names("/objects/Machine/{id}/sensorReadings") == {"from", "to", "explain"}
    page = {"groupBy", "metrics", "sort", "limit", "offset", "explain"}
    assert names("/aggregates/{type}") == page
    assert names("/aggregates/Machine/sensorReadings") == page | {"from", "to"}

    # 모든 조회 API가 X-User-Id 헤더를 알린다 (docs/api.md 2장)
    for path in ops:
        assert names(path, "header") == {"X-User-Id"}, path


def test_session_without_query_engine_is_a_setup_error():
    """액션만 넣은 세션(메모리 테스트)으로 조회 API를 부르면 조용히 넘어가지 않고 실패한다."""
    client = TestClient(create_app(fixed_sessions(Session(action=action_engine()))))
    with pytest.raises(RuntimeError, match="Session.query"):
        get(client, "/objects/Machine")


# ---------------------------------------------------------------------------
# 조회 정책 (#19, docs/api.md 2장 "벤더 조회 제한"). 결과 자체는 test_engine_policy_db.py가 본다

VEN_A = "venA"


def test_vendor_list_is_filtered(client):
    """완료 조건 1. 같은 요청이라도 실행자에 따라 설비 수가 다르다."""
    assert get(client, "/objects/Machine", user="venA").json()["total"] == 33
    assert get(client, "/objects/Machine", user="venB").json()["total"] == 67
    assert get(client, "/objects/Machine", user="mgr1").json()["total"] == 100


@pytest.mark.parametrize(
    "url",
    [
        "/objects/Machine/88",
        "/objects/Machine/88/links/hasFailures",
        "/objects/Machine/88/sensorReadings",
        "/objects/FailureEvent/648",  # 설비 88의 고장
        "/objects/FailureEvent/648/links/failedOn",  # 고장에서 설비로 우회
    ],
)
def test_other_vendor_is_not_found_like_missing(client, url):
    """다른 회사 설비와 그 기록은 403이 아니라 없는 것과 같은 404다. 응답에서 id만 다르다."""
    assert get(client, url).status_code == 200
    other = failure(get(client, url, user=VEN_A), 404, "NOT_FOUND")
    missing_url = url.replace("88", "999").replace("648", "99999")
    missing = failure(get(client, missing_url, user=VEN_A), 404, "NOT_FOUND")
    assert other["message"].replace("88", "999").replace("648", "99999") == missing["message"]


def test_vendor_link_reaches_only_own_machines(client):
    """완료 조건 2. Vendor는 보이지만 supplies로 따라가면 다른 회사 설비가 나오지 않는다."""
    body = get(client, "/objects/Vendor/2/links/supplies", user=VEN_A).json()
    assert (body["total"], body["items"]) == (0, [])
    body = get(client, "/objects/ErrorEvent", user=VEN_A, machineId="88").json()
    assert body["total"] == 0


def test_vendor_sensor_readings_are_masked(client):
    body = get(client, "/objects/Machine/17/sensorReadings", user=VEN_A).json()
    assert body["masked"] == ["volt", "rotate", "pressure", "vibration"]
    assert body["total"] == 24
    assert all(row["datetime"] for row in body["items"])
    assert {row["volt"] for row in body["items"]} == {None}
    assert get(client, "/objects/Machine/17/sensorReadings").json()["masked"] == []


def test_explain_shows_policy(client):
    """explain의 policy는 이 조회의 테이블에 걸린 정책이다. 없으면 {}다."""
    rule = "ownVendorMachines"
    body = get(client, "/objects/Machine", user=VEN_A, explain="true").json()
    assert [r["rule"] for r in body["explain"]["policy"]["rowFilter"]] == [rule]
    assert '"vendorId"' in body["explain"]["sql"]  # 실행한 SQL에 행 필터가 보인다

    body = get(client, "/objects/Machine/17/links/hasFailures", user=VEN_A, explain="true").json()
    assert [r["rule"] for r in body["explain"]["policy"]["rowFilter"]] == [rule]

    body = get(client, "/objects/Machine/17/sensorReadings", user=VEN_A, explain="true").json()
    policy = body["explain"]["policy"]
    assert policy["maskedColumns"] == ["pressure", "rotate", "vibration", "volt"]
    assert 'NULL AS "volt"' in body["explain"]["sql"]

    assert get(client, "/objects/Machine", explain="true").json()["explain"]["policy"] == {}


def test_aggregate_counts_failures_per_machine(client):
    """CQ026의 고장 조건. 2015년 하반기 고장 8건 이상인 설비를 한 번에 고른다."""
    body = get(
        client,
        "/aggregates/FailureEvent",
        groupBy="machineId",
        datetime__gte="2015-07-01T00:00:00",
        count__gte="8",
        sort="-count,machineId",
    ).json()
    assert body["groupBy"] == ["machineId"] and body["metrics"] == ["count"]
    assert body["total"] == len(body["items"]) == 6
    assert [i["machineId"] for i in body["items"]] == [13, 83, 21, 37, 49, 99]
    assert all(i["count"] >= 8 for i in body["items"])


def test_aggregate_sensor_readings_top_vibration(client):
    """CQ030. 최근 7일 평균 진동이 가장 높은 설비는 15다."""
    body = get(
        client,
        "/aggregates/Machine/sensorReadings",
        groupBy="machineId",
        metrics="avg:vibration,count",
        **{"from": "2015-12-25T06:00:00"},
        sort="-avgVibration",
        limit="1",
    ).json()
    assert body["range"] == {"from": "2015-12-25T06:00:00", "to": "2016-01-01T06:00:00"}
    assert body["total"] == 100
    assert body["items"][0]["machineId"] == 15
    assert body["items"][0]["count"] == 7 * 24
    assert isinstance(body["items"][0]["avgVibration"], float)


def test_vendor_aggregate_counts_only_own_rows(client):
    """같은 집계라도 벤더는 자기 설비의 고장만 센다."""
    body = get(client, "/aggregates/FailureEvent", user=VEN_A).json()
    mine = get(client, "/objects/FailureEvent", user=VEN_A).json()["total"]
    assert body["items"] == [{"count": mine}]
    assert get(client, "/aggregates/FailureEvent").json()["items"] == [{"count": 761}]
    body = get(client, "/aggregates/Machine", user=VEN_A, groupBy="vendorId").json()
    assert body["items"] == [{"vendorId": 1, "count": 33}]


def test_vendor_cannot_aggregate_masked_sensor_values(client):
    """가린 센서 값을 평균으로 돌려주면 가림이 무력해진다 (결정 22, 23)."""
    res = get(client, "/aggregates/Machine/sensorReadings", user=VEN_A, metrics="avg:vibration")
    body = failure(res, 422, "INVALID_FILTER")
    assert body["violations"][0]["detail"]["field"] == "metrics"
    res = get(client, "/aggregates/Machine/sensorReadings", user=VEN_A, groupBy="machineId")
    body = res.json()
    assert res.status_code == 200 and body["total"] == 33
    assert (
        get(client, "/aggregates/Machine/sensorReadings", metrics="avg:vibration").status_code
        == 200
    )


def test_aggregate_explain_shows_policy(client):
    body = get(client, "/aggregates/ErrorEvent", user=VEN_A, groupBy="errorType", explain="true")
    body = body.json()
    assert [r["rule"] for r in body["explain"]["policy"]["rowFilter"]] == ["ownVendorMachines"]
    assert "GROUP BY" in body["explain"]["sql"] and '"vendorId"' in body["explain"]["sql"]


def test_actor_from_action_store(pg, ontology):
    """사용자를 액션 저장소(메모리)에서 찾는 세션도 같은 정책이 걸린다 (router._actor)."""
    engine = action_engine()

    @contextmanager
    def db_session():
        conn = db.connect(autocommit=True)
        try:
            yield Session(action=engine, query=QueryEngine(ontology, conn))
        finally:
            conn.close()

    client = TestClient(create_app(db_session))
    assert get(client, "/objects/Machine", user=VEN_A).json()["total"] == 33
    assert get(client, "/objects/Machine", user="mgr1").json()["total"] == 100
