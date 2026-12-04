"""정답 SQL(eval/reference/<id>.sql)을 실행해 정답 JSON(eval/answers/<id>.json)을 만든다.

문항마다 state를 처음부터 준비하고(eval/runners/states.py, API 서버 필요) 그 위에서 SQL을 돌린다.
쓰기 계정(POSTGRES_USER)으로 돌린다. 정답 SQL은 core.maintenance와 ops를 직접 본다.

    uv run python eval/make_answers.py eval/questions.yaml            # 전부 만든다
    uv run python eval/make_answers.py eval/questions.yaml --check    # 다르면 알리고 쓰지 않는다

answer_type별 모양
    machine_set  {"type": "machine_set", "value": [1, 2, ...]}      SQL 첫 열
    number       {"type": "number", "value": 12.34}                 1행 1열. 실수는 소수 둘째 자리
    datetime     {"type": "datetime", "value": "2016-01-01T06:00:00"}
    table        {"type": "table", "columns": [...], "value": [{...}, ...]}   SQL 열 이름이 곧 열
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import db  # noqa: E402
from eval.runners import states  # noqa: E402
from eval.runners.ontology_tool import http_transport  # noqa: E402


def _cell(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.isoformat(timespec="seconds")
    if isinstance(v, Decimal):
        v = float(v)
    if isinstance(v, float):
        return round(v, 2)
    return v


def answer_from_rows(kind: str, cols: list[str], rows: list[tuple]) -> dict[str, Any]:
    if kind == "machine_set":
        return {"type": kind, "value": sorted({int(r[0]) for r in rows})}
    if kind in ("number", "datetime"):
        if len(rows) != 1 or len(rows[0]) != 1:
            raise ValueError(f"{kind}는 1행 1열이어야 한다: {len(rows)}행")
        return {"type": kind, "value": _cell(rows[0][0])}
    if kind == "table":
        return {
            "type": kind,
            "columns": cols,
            "value": [{c: _cell(v) for c, v in zip(cols, r, strict=True)} for r in rows],
        }
    raise ValueError(f"모르는 answer_type: {kind}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description="정답 SQL로 정답 JSON 만들기")
    p.add_argument("questions", type=Path)
    p.add_argument("--ids", help="쉼표로 구분. 없으면 reference_sql이 있는 문항 전부")
    p.add_argument("--api", default="http://localhost:8000")
    p.add_argument("--out", type=Path, default=ROOT / "eval" / "answers")
    p.add_argument("--check", action="store_true", help="쓰지 않고 기존 파일과 비교만")
    args = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    qs = yaml.safe_load(args.questions.read_text(encoding="utf-8"))
    if args.ids:
        wanted = set(args.ids.split(","))
        qs = [q for q in qs if q["id"] in wanted]

    def post(user: str, path: str, body: dict[str, Any]):
        return http_transport(args.api, user)("POST", path, {}, body)

    # 같은 state끼리 묶어 준비를 한 번만 한다 (정답 SQL은 읽기만 한다)
    by_state: dict[str, list[dict[str, Any]]] = {}
    for q in qs:
        if q.get("reference_sql"):
            by_state.setdefault(q.get("state", "initial"), []).append(q)
    differ = 0
    for state, group in by_state.items():
        states.prepare(state, post)
        with db.connect() as conn:
            for q in group:
                sql = (ROOT / q["reference_sql"]).read_text(encoding="utf-8")
                cur = conn.execute(sql)
                cols = [d.name for d in cur.description]
                ans = answer_from_rows(q["answer_type"], cols, cur.fetchall())
                path = args.out / f"{q['id']}.json"
                text = json.dumps(ans, ensure_ascii=False, indent=2) + "\n"
                old = path.read_text(encoding="utf-8") if path.exists() else None
                if old is not None and json.loads(old) == ans:
                    mark = "같음"
                elif args.check:
                    mark, differ = "다름", differ + 1
                else:
                    path.write_text(text, encoding="utf-8")
                    mark = "새로 씀" if old is None else "바꿈"
                v = ans["value"]
                short = f"{len(v)}개" if isinstance(v, list) else v
                print(f"{q['id']} [{state}] {q['answer_type']}: {short} ({mark})")
    states.prepare("initial", post)  # 끝나면 ops를 비운 상태로 돌려 놓는다
    if differ:
        sys.exit(f"{differ}개 문항의 정답이 파일과 다르다")


if __name__ == "__main__":
    main()
