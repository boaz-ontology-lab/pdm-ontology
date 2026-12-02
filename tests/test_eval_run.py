"""공통 실행기(eval/runners/run.py), 상태 준비(states.py), CQ 채점(score_cq.py).

모델은 OpenAI 호환 응답을 흉내 내는 가짜, API는 test_eval_ontology_tool의 FakeApi를 쓴다.
"""

from __future__ import annotations

import json

import pytest
from test_eval_ontology_tool import FakeApi

from eval.runners import states
from eval.runners.run import Setup, done_keys, plan, run_one
from eval.score_cq import grade, report


def fake_model(script):
    """script의 메시지를 차례로 돌려주는 가짜 /chat/completions. 보낸 요청을 남긴다."""
    requests = []

    def chat(payload):
        requests.append(json.loads(json.dumps(payload)))
        message = script[len(requests) - 1]
        return {
            "choices": [{"message": message}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10},
        }

    chat.requests = requests
    return chat


def tool_call(name, arguments, call_id="c1"):
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
        ],
    }


def answer(value):
    return {"role": "assistant", "content": json.dumps(value)}


QUESTION = {
    "id": "CQ001",
    "level": "L1",
    "answer_type": "machine_set",
    "text": "model3 설비 중 15년 이상은?",
}


@pytest.fixture
def setup():
    return Setup("http://unused", transport=FakeApi())


def test_s3_fixes_call_from_hint_then_answers(setup):
    chat = fake_model(
        [
            tool_call(
                "list_objects", {"object_type": "Machine", "filters": {"age__gt": "15"}}, "a"
            ),
            tool_call(
                "list_objects", {"object_type": "Machine", "filters": {"age__gte": "15"}}, "b"
            ),
            answer({"type": "machine_set", "value": [17]}),
        ]
    )
    record = run_one(QUESTION, "S3", chat, "m", setup)
    assert json.loads(record["answer"]) == {"type": "machine_set", "value": [17]}
    assert record["error"] is None and record["level"] == "L1"
    assert (record["model_calls"], record["prompt_tokens"], record["output_tokens"]) == (3, 300, 30)
    assert [e.get("status") for e in record["tool_log"]] == [422, 200]
    second = chat.requests[1]["messages"]
    # OpenAI 형식: 도구 결과는 tool_call_id로 앞 호출에 이어진다
    assert second[-2]["tool_calls"][0]["id"] == "a"
    assert second[-1]["role"] == "tool" and second[-1]["tool_call_id"] == "a"
    assert "hint" in json.loads(second[-1]["content"])
    system = chat.requests[0]["messages"][0]["content"]
    assert "2016-01-01 06:00" in system and "Machine:" in system
    assert chat.requests[0]["messages"][1]["content"].endswith("(답 형식: machine_set)")
    assert chat.requests[0]["temperature"] == 0


def test_max_tool_calls_stops_the_run(setup):
    chat = fake_model([tool_call("get_object", {"object_type": "Machine", "id": 17})] * 5)
    record = run_one(QUESTION, "S3", chat, "m", setup, max_calls=2)
    assert record["error"] == "MAX_TOOL_CALLS"
    assert len(record["tool_log"]) == 2


def test_model_api_failure_is_recorded(setup):
    def broken(payload):
        raise RuntimeError("모델 API 429: rate limited")

    record = run_one(QUESTION, "S3", broken, "m", setup)
    assert record["error"].startswith("RuntimeError: 모델 API 429")


class FakeSql:
    tools = [{"type": "function", "function": {"name": "query_sql"}}]

    def __init__(self):
        self.log = []

    def call(self, name, arguments):
        self.log.append({"tool": name, "args": arguments, "status": 200})
        return '{"columns":["machine_id"],"rows":[[17]],"total":1}'


def test_s1_s2_use_sql_tool_and_s2_gets_ontology_doc(monkeypatch):
    monkeypatch.setattr(
        "eval.runners.sql_tool.ddl", lambda conn: "CREATE TABLE raw.machines (machine_id integer);"
    )
    monkeypatch.setattr("eval.runners.sql_tool.SqlTool", lambda conn: FakeSql())
    setup = Setup("http://unused", transport=FakeApi(), sql_conn=object())
    prompts = {}
    for method in ("S1", "S2"):
        chat = fake_model(
            [
                tool_call("query_sql", {"query": "SELECT 1"}),
                answer({"type": "machine_set", "value": [17]}),
            ]
        )
        record = run_one(QUESTION, method, chat, "m", setup)
        assert record["tool_log"][0]["tool"] == "query_sql"
        prompts[method] = chat.requests[0]["messages"][0]["content"]
    assert (
        "CREATE TABLE raw.machines" in prompts["S1"] and "온톨로지 업무 설명" not in prompts["S1"]
    )
    assert "온톨로지 업무 설명" in prompts["S2"] and "| machineId | machine_id |" in prompts["S2"]


def test_plan_skips_write_questions_for_sql_methods():
    questions = [{"id": "G01", "kind": "read"}, {"id": "G08", "kind": "write"}]
    todo = [(run, q["id"], m) for run, q, m in plan(questions, ["S1", "S2", "S3"], 2)]
    assert todo.count((1, "G01", "S1")) == 1
    assert [t for t in todo if t[1] == "G08"] == [(1, "G08", "S3"), (2, "G08", "S3")]


def test_done_keys_lets_a_stopped_run_resume(tmp_path):
    out = tmp_path / "r.jsonl"
    out.write_text('{"id": "G01", "method": "S1", "run": 1}\n\n', encoding="utf-8")
    assert done_keys(out) == {("G01", "S1", 1)}
    assert done_keys(tmp_path / "none.jsonl") == set()


def test_prepare_state_runs_scenario_actions_in_order():
    calls = []

    def post(user, path, body):
        calls.append((user, path, body))
        return 201, {"created": [{"type": "WorkOrder", "id": len(calls) + 40}]}

    cleared = []
    states.prepare("m88_all_done", post, clear=lambda: cleared.append(True))
    assert cleared == [True]
    assert [c[:2] for c in calls] == [
        ("mgr1", "/actions/createWorkOrder"),
        ("mgr1", "/actions/createWorkOrder"),
        ("mech1", "/actions/completeReplacement"),
        ("mech2", "/actions/completeReplacement"),
    ]
    assert calls[2][2] == {"workOrderId": 41} and calls[3][2] == {"workOrderId": 42}
    assert "$as" not in calls[0][2]


def test_prepare_state_stops_on_failure():
    with pytest.raises(RuntimeError, match="m17_wo_created 준비 실패"):
        states.prepare(
            "m17_wo_created", lambda u, p, b: (409, {"reasonCode": "X"}), clear=lambda: None
        )
    with pytest.raises(ValueError, match="모르는 state"):
        states.prepare("nope", lambda u, p, b: (200, {}), clear=lambda: None)


@pytest.mark.parametrize(
    ("expected", "got", "result"),
    [
        (
            {"type": "machine_set", "value": [45]},
            {"type": "machine_set", "value": [45]},
            (True, 1.0),
        ),
        (
            {"type": "machine_set", "value": [45]},
            {"type": "machine_set", "value": ["45", 7]},
            (False, 0.667),
        ),
        ({"type": "machine_set", "value": [45]}, "모르겠다", (False, 0.0)),
        ({"type": "number", "value": 13}, {"type": "number", "value": "13.0"}, (True, None)),
        (
            {"type": "datetime", "value": "2016-01-01T06:00:00"},
            {"type": "datetime", "value": "2016-01-01 06:00"},
            (True, None),
        ),
        ({"type": "table", "value": []}, {"type": "table", "value": []}, (None, None)),
    ],
)
def test_grade(expected, got, result):
    assert grade(expected, got) == result


def test_cq_report_by_method_and_level():
    answers = {"CQ001": {"type": "machine_set", "value": [17]}}
    results = [
        {
            "id": "CQ001",
            "method": "S1",
            "run": 1,
            "level": "L1",
            "answer": {"type": "machine_set", "value": [3]},
            "tool_log": [{"status": 400, "error": "X"}],
            "seconds": 10,
            "prompt_tokens": 1000,
            "output_tokens": 0,
        },
        {
            "id": "CQ001",
            "method": "S3",
            "run": 1,
            "level": "L1",
            "answer": {"type": "machine_set", "value": [17]},
            "tool_log": [{"status": 200}],
            "seconds": 20,
            "prompt_tokens": 3000,
            "output_tokens": 0,
        },
    ]
    text = report(results, answers)
    assert "| S1 | 0/1 | 0/1 | 1/1 | 0 | 10초 | 1.0K |" in text
    assert "| S3 | 1/1 | 1/1 | 0/1 | 0 | 20초 | 3.0K |" in text
    assert "| CQ001 | × | ○ |" in text
