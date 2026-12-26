"""S3 조회 도구 v2 (eval/runners/ontology_tool.py). API 대신 가짜 transport로 확인한다."""

from __future__ import annotations

import json

import pytest

from eval.runners.context import COMMON_CONTEXT, system_prompt
from eval.runners.ontology_tool import OntologyTools

OBJECT_TYPES = {
    "total": 2,
    "items": [
        {
            "name": "Machine",
            "properties": [{"name": "machineId"}, {"name": "model"}, {"name": "age"}],
            "derived": [{"name": "riskLevel"}],
            "links": [{"name": "hasErrors"}, {"name": "hasFailures"}],
        },
        {"name": "ErrorEvent", "properties": [{"name": "errorType"}], "derived": [], "links": []},
    ],
}
MACHINE_17 = {
    "type": "Machine",
    "id": 17,
    "properties": {"machineId": 17, "model": "model1"},
    "derived": {"riskLevel": "LOW"},
    "masked": [],
}
INVALID_FILTER = {
    "result": "ERROR",
    "stage": "INPUT",
    "reasonCode": "INVALID_FILTER",
    "message": "연산자 '__gt'는 없습니다 (__gte, __lte, __in)",
    "violations": [{"code": "INVALID_FILTER", "detail": {"field": "age__gt"}}],
}


class FakeApi:
    def __init__(self) -> None:
        self.requests: list[tuple] = []

    def __call__(self, method, path, query, body):
        self.requests.append((method, path, dict(query), body))
        if path == "/object-types":
            return 200, OBJECT_TYPES
        if "age__gt" in query:
            return 422, INVALID_FILTER
        if path == "/objects/Machine/17":
            return 200, MACHINE_17
        if path == "/objects/Machine/88":
            return 404, {
                "result": "ERROR",
                "reasonCode": "NOT_FOUND",
                "message": "Machine 88이 없습니다",
            }
        if path.startswith("/actions/"):
            return 403, {
                "result": "DENIED",
                "reasonCode": "ROLE_NOT_ALLOWED",
                "message": "권한 없음",
            }
        return 200, {"type": "Machine", "total": 1, "items": [MACHINE_17]}


@pytest.fixture
def api():
    return FakeApi()


@pytest.fixture
def box(api):
    return OntologyTools.from_api("http://unused", "mgr1", transport=api)


def names(box):
    return [t["function"]["name"] for t in box.tools]


def test_tools_have_fixed_names_and_enums(box):
    assert names(box) == ["list_objects", "get_object", "follow_link", "sensor_readings"]
    follow = box.tools[2]["function"]["parameters"]
    assert follow["properties"]["object_type"]["enum"] == ["Machine", "ErrorEvent"]
    assert follow["properties"]["link"]["enum"] == ["hasErrors", "hasFailures"]
    assert follow["additionalProperties"] is False
    # sort, limit은 최상위 인자다 (파일럿에서 params 밖에 둬서 4번 틀렸다)
    listing = box.tools[0]["function"]["parameters"]["properties"]
    assert {"filters", "sort", "limit", "offset"} <= set(listing)


def test_actions_only_when_asked(api):
    box = OntologyTools.from_api("http://unused", "fw1", actions=True, transport=api)
    assert names(box)[-1] == "run_action"


def test_filters_and_page_args_become_one_query(box, api):
    out = json.loads(
        box.call(
            "list_objects",
            {
                "object_type": "Machine",
                "filters": {"model": "model3", "age__gte": 15, "sort": "-age"},
                "limit": 3,
            },
        )
    )
    assert api.requests[-1] == (
        "GET",
        "/objects/Machine",
        {"model": "model3", "age__gte": "15", "sort": "-age", "limit": "3"},
        None,
    )
    # 객체는 {"id", 속성, 파생 속성}으로 편다
    assert out == {
        "type": "Machine",
        "total": 1,
        "items": [{"id": 17, "machineId": 17, "model": "model1", "riskLevel": "LOW"}],
    }


def test_arguments_as_json_string(box, api):
    out = json.loads(box.call("get_object", '{"object_type": "Machine", "id": 17}'))
    assert api.requests[-1][1] == "/objects/Machine/17"
    assert out["id"] == 17 and out["riskLevel"] == "LOW"


def test_api_error_is_returned_with_hint(box):
    out = json.loads(
        box.call("list_objects", {"object_type": "Machine", "filters": {"age__gt": "15"}})
    )
    assert out["error"]["reasonCode"] == "INVALID_FILTER"
    assert "__gte, __lte, __in" in out["error"]["message"]  # API 문장 그대로
    assert "Machine의 속성: machineId, model, age, riskLevel" in out["hint"]
    assert box.log[-1] | {"args": None} == {
        "tool": "list_objects",
        "args": None,
        "method": "GET",
        "path": "/objects/Machine",
        "query": {"age__gt": "15"},
        "status": 422,
        "reasonCode": "INVALID_FILTER",
    }


@pytest.mark.parametrize(
    ("name", "args", "hint"),
    [
        ("list_objects", {"object_type": "Machine", "params": {"sort": "-age"}}, "최상위 인자로"),
        ("list_objects", {"object_type": "Machines"}, "Machine, ErrorEvent 중 하나"),
        ("get_object", {"object_type": "Machine"}, "id가 필요하다"),
        ("query_ontology", {"operation": "list"}, "list_objects, get_object"),
        ("run_action", {"action": "restartMachine", "input": {}}, "list_objects"),  # actions=False
    ],
)
def test_wrong_tool_input_is_explained_without_calling_api(box, api, name, args, hint):
    before = len(api.requests)
    out = json.loads(box.call(name, args))
    assert out["error"]["reasonCode"] == "TOOL_INPUT"
    assert hint in out["hint"]
    assert len(api.requests) == before
    assert box.log[-1]["error"] == "TOOL_INPUT"


def test_not_found_hint_does_not_guess(box):
    out = json.loads(box.call("get_object", {"object_type": "Machine", "id": "88"}))
    assert out["error"] == {
        "status": 404,
        "reasonCode": "NOT_FOUND",
        "message": "Machine 88이 없습니다",
    }
    assert "다시 조회하지 않는다" in out["hint"]


def test_run_action_is_logged_with_result(api):
    box = OntologyTools.from_api("http://unused", "fw1", actions=True, transport=api)
    box.call("run_action", {"action": "restartMachine", "input": {"machineId": 17}})
    assert api.requests[-1] == ("POST", "/actions/restartMachine", {}, {"machineId": 17})
    assert box.log[-1]["status"] == 403 and box.log[-1]["reasonCode"] == "ROLE_NOT_ALLOWED"


def test_common_context_fixes_now_for_every_method():
    prompt = system_prompt("SQL로 답한다", "venA")
    assert prompt.startswith(COMMON_CONTEXT)
    assert "2016-01-01 06:00" in prompt and "벤더 A" in prompt and prompt.endswith("SQL로 답한다")


# ---- 집계 도구 (S3A, 결정 23) ----------------------------------------------


def test_aggregate_tools_only_when_asked(api):
    box = OntologyTools.from_api("http://unused", "mgr1", transport=api, aggregates=True)
    assert names(box)[-2:] == ["aggregate", "aggregate_sensor_readings"]
    assert "aggregate" not in names(OntologyTools.from_api("http://u", "mgr1", transport=api))


def test_aggregate_arguments_become_one_query(api):
    box = OntologyTools.from_api("http://unused", "mgr1", transport=api, aggregates=True)
    box.call(
        "aggregate",
        {
            "object_type": "Machine",
            "group_by": ["model"],
            "metrics": ["count", "avg:age"],
            "filters": {"age__gte": "10"},
            "having": {"count__gte": 2},
            "sort": "-count",
            "limit": 5,
        },
    )
    method, path, query, _ = api.requests[-1]
    assert (method, path) == ("GET", "/aggregates/Machine")
    assert query == {
        "age__gte": "10",
        "count__gte": "2",
        "groupBy": "model",
        "metrics": "count,avg:age",
        "sort": "-count",
        "limit": "5",
    }


def test_aggregate_sensor_readings_query(api):
    box = OntologyTools.from_api("http://unused", "mgr1", transport=api, aggregates=True)
    box.call(
        "aggregate_sensor_readings",
        {
            "group_by": ["machineId"],
            "metrics": "avg:vibration",
            "machine_ids": [1, 2],
            "from": "2015-12-25T06:00:00",
            "sort": "-avgVibration",
        },
    )
    method, path, query, _ = api.requests[-1]
    assert path == "/aggregates/Machine/sensorReadings"
    assert query == {
        "groupBy": "machineId",
        "metrics": "avg:vibration",
        "machineId__in": "1,2",
        "from": "2015-12-25T06:00:00",
        "sort": "-avgVibration",
    }


def test_aggregate_error_hint_explains_metrics(api):
    box = OntologyTools.from_api("http://unused", "mgr1", transport=api, aggregates=True)
    out = json.loads(box.call("aggregate", {"object_type": "Machine", "filters": {"age__gt": "1"}}))
    assert out["error"]["reasonCode"] == "INVALID_FILTER"
    assert "countDistinct" in out["hint"] and "riskLevel" in out["hint"]
    out = json.loads(box.call("aggregate", {"object_type": "Machine", "having": "count>2"}))
    assert out["error"]["reasonCode"] == "TOOL_INPUT"
