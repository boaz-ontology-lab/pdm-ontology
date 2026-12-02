"""S1, S2, S3 공통 실행기. OpenAI 호환 API(OpenRouter 기본)로 질문을 돌려 JSON Lines로 남긴다.

세 방식은 같은 모델, temperature 0, 같은 최대 도구 호출 수, 같은 공통 지시문(context.py)을 쓰고,
받는 문서와 도구만 다르다 (docs/evaluation-plan.md "비교군").

| 방식 | 시스템 프롬프트 | 도구 |
|---|---|---|
| S1 | 읽기 전용 계정이 보는 테이블 DDL | query_sql |
| S2 | S1 + 온톨로지 업무 설명과 속성 ↔ 컬럼 대응표 | query_sql |
| S3 | 온톨로지 객체, 속성, 파생 속성 설명 | ontology_tool (질문자 권한의 조회 API) |

준비 (처음 한 번, 그리고 data/load.py로 다시 적재한 뒤):

    uv run python eval/runners/sql_tool.py --setup

실행 (API 서버가 떠 있어야 한다. 실행마다 문항의 state를 처음부터 준비한다):

    export OPENROUTER_API_KEY=sk-or-...
    uv run python eval/runners/run.py eval/gov4.yaml --methods S1,S2,S3 --runs 3 \\
        --out eval/results/gov4.jsonl
    uv run python eval/runners/run.py <questions.yaml> --ids CQ001,CQ011,CQ021,CQ037 \\
        --methods S1,S2,S3 --runs 3 --out eval/results/pilot2.jsonl

같은 --out에 이어 쓰고, 이미 끝난 (문항, 방식, 회차)는 건너뛴다.
중간에 멈춰도 다시 돌리면 이어서 한다.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from eval.runners import sql_tool, states  # noqa: E402
from eval.runners.context import system_prompt  # noqa: E402
from eval.runners.ontology_tool import OntologyTools, http_transport  # noqa: E402

METHODS = ("S1", "S2", "S3")

SQL_PROMPT = """\
너는 설비 예지보전 데이터베이스(PostgreSQL)를 SQL로 조회해 질문에 답한다.
- 데이터는 query_sql 도구로만 읽는다. 추측하지 않는다.
- 오류가 나면 메시지를 보고 SQL을 고쳐 다시 부른다. 같은 SQL을 그대로 반복하지 않는다.
- 조회할 수 있는 테이블:

{ddl}
"""
S3_PROMPT = """\
너는 설비 예지보전 온톨로지의 조회 도구로 질문에 답한다.
- 데이터는 도구로만 읽는다. 추측하지 않는다.
- 도구 결과의 total이 items 개수보다 크면 offset으로 나머지를 읽는다.
- 도구가 error를 돌려주면 hint를 보고 인자를 고쳐 다시 부른다. 같은 호출을 그대로 반복하지 않는다.
- 객체 타입과 속성:
{catalog}
"""

Chat = Callable[[dict[str, Any]], dict[str, Any]]  # /chat/completions 요청 -> 응답


def openai_chat(base_url: str, api_key: str, timeout: float = 180, retries: int = 5) -> Chat:
    """OpenAI 호환 /chat/completions.

    429와 5xx는 기다렸다 다시 보낸다. 모델 호출 수에는 세지 않는다.
    """
    url = base_url.rstrip("/") + "/chat/completions"

    def chat(payload: dict[str, Any]) -> dict[str, Any]:
        data = json.dumps(payload).encode()
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
        for attempt in range(retries + 1):
            try:
                req = urllib.request.Request(url, data=data, headers=headers)
                with urllib.request.urlopen(req, timeout=timeout) as res:
                    body = json.loads(res.read())
                if "error" in body and not body.get("choices"):
                    raise RuntimeError(f"모델 API 오류: {body['error']}")
                return body
            except urllib.error.HTTPError as e:
                text = e.read().decode(errors="replace")[:300]
                if (e.code == 429 or e.code >= 500) and attempt < retries:
                    time.sleep(min(60, 5 * 2**attempt))
                    continue
                raise RuntimeError(f"모델 API {e.code}: {text}") from None
        raise RuntimeError("모델 API 재시도 한도를 넘었다")

    return chat


def catalog(box: OntologyTools) -> str:
    """객체 타입마다 설명, 속성, 파생 속성을 한 줄씩. 파생 속성의 sql은 넣지 않는다."""
    lines = []
    for t in box.object_types:
        props = [f"{p['name']}({p.get('description', '')})" for p in t.get("properties", [])]
        derived = [f"{d['name']}({d.get('description', '')})" for d in t.get("derived", [])]
        lines.append(f"  {t['name']}: {t.get('description', '')}")
        lines.append(f"    속성: {', '.join(props)}")
        if derived:
            lines.append(f"    파생 속성: {', '.join(derived)}")
    return "\n".join(lines)


class Setup:
    """방식별 프롬프트와 도구를 만든다. DDL, 문서처럼 실행마다 같은 것은 한 번만 만든다."""

    def __init__(self, api: str, transport=None, sql_conn=None) -> None:
        self.api, self.transport, self.sql_conn = api, transport, sql_conn
        self._ddl: str | None = None
        self._doc: str | None = None

    def tools_for(self, method: str, question: dict[str, Any]):
        user = question.get("user", "mgr1")
        if method == "S3":
            box = OntologyTools.from_api(
                self.api, user, actions=question.get("kind") == "write", transport=self.transport
            )
            return box, system_prompt(S3_PROMPT.format(catalog=catalog(box)), user)
        if self.sql_conn is None:
            self.sql_conn = sql_tool.connect_ro()  # S1, S2가 한 연결을 같이 쓴다 (autocommit)
        if self._ddl is None:
            self._ddl = sql_tool.ddl(self.sql_conn)
        text = SQL_PROMPT.format(ddl=self._ddl)
        if method == "S2":
            self._doc = self._doc or sql_tool.ontology_doc()
            text += "\n" + self._doc
        return sql_tool.SqlTool(self.sql_conn), system_prompt(text, user)


def run_one(
    question: dict[str, Any],
    method: str,
    chat: Chat,
    model: str,
    setup: Setup,
    max_calls: int = 10,
    time_limit: float = 300,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """실행 한 번: 도구 호출을 따라가다 모델이 도구 없이 답하면 끝난다."""
    tool, prompt = setup.tools_for(method, question)
    text = question["text"]
    if question.get("answer_type"):
        text += f"\n(답 형식: {question['answer_type']})"
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": text},
    ]
    record: dict[str, Any] = {
        "id": question["id"],
        "method": method,
        "model": model,
        "user": question.get("user", "mgr1"),
        "level": question.get("level"),
        "answer": None,
        "error": None,
        "model_calls": 0,
        "prompt_tokens": 0,
        "output_tokens": 0,
    }
    started = time.monotonic()
    try:
        while record["error"] is None:
            if time.monotonic() - started > time_limit:
                record["error"] = "TIMEOUT"
                break
            payload = {"model": model, "messages": messages, "tools": tool.tools, "temperature": 0}
            response = chat({**payload, **(extra or {})})
            record["model_calls"] += 1
            usage = response.get("usage") or {}
            record["prompt_tokens"] += usage.get("prompt_tokens", 0)
            record["output_tokens"] += usage.get("completion_tokens", 0)
            message = response["choices"][0]["message"]
            calls = message.get("tool_calls") or []
            messages.append(
                {
                    "role": "assistant",
                    "content": message.get("content") or "",
                    **({"tool_calls": calls} if calls else {}),
                }
            )
            if not calls:
                record["answer"] = message.get("content") or ""
                break
            for call in calls:
                if len(tool.log) >= max_calls:
                    record["error"] = "MAX_TOOL_CALLS"
                    result = '{"error": "도구 호출 한도를 넘었다"}'
                else:
                    fn = call["function"]
                    result = tool.call(fn["name"], fn.get("arguments"))
                messages.append(
                    {"role": "tool", "tool_call_id": call.get("id", ""), "content": result}
                )
    except Exception as e:  # noqa: BLE001  실행 하나의 실패는 기록하고 다음으로 간다
        record["error"] = f"{type(e).__name__}: {e}"[:500]
    record["seconds"] = round(time.monotonic() - started, 1)
    record["tool_log"] = tool.log
    return record


def plan(questions: list[dict[str, Any]], methods: list[str], runs: int) -> list[tuple]:
    """(회차, 문항, 방식) 순서. 쓰기 문항은 S3만 (SQL 계정은 읽기 전용)."""
    return [
        (run, q, m)
        for run in range(1, runs + 1)
        for q in questions
        for m in methods
        if not (q.get("kind") == "write" and m != "S3")
    ]


def done_keys(out: Path) -> set[tuple]:
    if not out.exists():
        return set()
    keys = set()
    for line in out.read_text(encoding="utf-8").splitlines():
        if line.strip():
            r = json.loads(line)
            keys.add((r["id"], r["method"], r["run"]))
    return keys


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="S1, S2, S3 공통 실행기 (OpenAI 호환 API)")
    parser.add_argument("questions", type=Path, help="eval/gov4.yaml 또는 질문셋 YAML")
    parser.add_argument("--ids", help="돌릴 문항 id, 쉼표로 구분. 없으면 전부")
    parser.add_argument("--methods", default="S1,S2,S3")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--model", default="qwen/qwen3.8-27b")
    parser.add_argument("--base-url", default="https://openrouter.ai/api/v1")
    parser.add_argument("--key-env", default="OPENROUTER_API_KEY", help="API 키가 든 환경 변수")
    parser.add_argument("--api", default="http://localhost:8000", help="온톨로지 API 서버")
    parser.add_argument("--max-calls", type=int, default=10, help="실행당 최대 도구 호출 수")
    parser.add_argument("--time-limit", type=float, default=300, help="실행당 초")
    parser.add_argument(
        "--extra", default="{}", help='요청에 더할 JSON. 예: \'{"reasoning": {"enabled": false}}\''
    )
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    key = os.environ.get(args.key_env)
    if not key:
        sys.exit(
            f"환경 변수 {args.key_env}에 API 키를 넣으세요. 예: export {args.key_env}=sk-or-..."
        )
    questions = yaml.safe_load(args.questions.read_text(encoding="utf-8"))
    if args.ids:
        wanted = args.ids.split(",")
        questions = [q for q in questions if q["id"] in wanted]
        missing = set(wanted) - {q["id"] for q in questions}
        if missing:
            sys.exit(f"질문 파일에 없는 id: {', '.join(sorted(missing))}")
    methods = [m for m in args.methods.split(",") if m]
    if set(methods) - set(METHODS):
        sys.exit(f"방식은 {', '.join(METHODS)} 중에서 고릅니다")

    chat = openai_chat(args.base_url, key, timeout=args.time_limit)
    setup = Setup(args.api)
    extra = json.loads(args.extra)
    todo = plan(questions, methods, args.runs)
    skip = done_keys(args.out)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    finished = 0
    with args.out.open("a", encoding="utf-8") as out:
        for i, (run, q, method) in enumerate(todo, 1):
            if (q["id"], method, run) in skip:
                continue
            states.prepare(q.get("state", "initial"), _poster(args.api))
            record = run_one(
                q, method, chat, args.model, setup, args.max_calls, args.time_limit, extra
            )
            record["run"] = run
            out.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
            out.flush()
            finished += 1
            per = (time.monotonic() - started) / finished
            left = sum(1 for r, qq, m in todo[i:] if (qq["id"], m, r) not in skip)
            errors = sum(
                1 for e in record["tool_log"] if e.get("error") or (e.get("status") or 0) >= 400
            )
            print(
                f"[{i}/{len(todo)}] run {run} {q['id']} {method}: {record['error'] or '답함'}, "
                f"{record['seconds']}s, 도구 {len(record['tool_log'])}회(오류 {errors}), "
                f"남은 시간 약 {per * left / 60:.0f}분"
            )


def _poster(api: str):
    def post(user: str, path: str, body: dict[str, Any]):
        return http_transport(api, user)("POST", path, {}, body)

    return post


if __name__ == "__main__":
    main()
