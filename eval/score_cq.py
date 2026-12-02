"""CQ 실행 결과를 정답(eval/answers/<id>.json)으로 채점한다 (docs/evaluation-plan.md "지표").

    uv run python eval/score_cq.py eval/results/pilot2.jsonl --answers <answers 폴더>

- machine_set: 집합이 같으면 정답, F1도 함께 센다
- number: 소수 둘째 자리에서 반올림해 비교 / datetime: 분 단위까지 비교 / table: 채점하지 않는다
방식별로 정답률, 레벨별 정답, 도구 오류율, 응답 시간 중앙값, 실행당 토큰을 낸다.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from eval.score_gov4 import load_results, parse_answer  # noqa: E402

METHODS = ("S1", "S2", "S3")


def load_answers(folder: Path) -> dict[str, dict[str, Any]]:
    return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in folder.glob("*.json")}


def grade(expected: dict[str, Any], answer: Any) -> tuple[bool | None, float | None]:
    """(정답 여부, F1). 채점할 수 없는 형식이면 (None, None)."""
    got = parse_answer(answer)
    kind = expected["type"]
    if kind == "table":
        return None, None
    if got is None or got.get("value") is None:
        return False, 0.0 if kind == "machine_set" else None
    value = got["value"]
    if kind == "machine_set":
        want = {int(v) for v in expected["value"]}
        have = {
            n
            for n in (_int(v) for v in (value if isinstance(value, list) else [value]))
            if n is not None
        }
        hit = len(want & have)
        f1 = 1.0 if not want and not have else (2 * hit / (len(want) + len(have)) if hit else 0.0)
        return have == want, round(f1, 3)
    if kind == "number":
        try:
            return round(float(value), 2) == round(float(expected["value"]), 2), None
        except (TypeError, ValueError):
            return False, None
    if kind == "datetime":
        return _minute(value) == _minute(expected["value"]), None
    return str(value) == str(expected["value"]), None


def report(results: list[dict[str, Any]], answers: dict[str, dict[str, Any]]) -> str:
    rows = defaultdict(list)
    for r in results:
        if r["id"] in answers:
            ok, f1 = grade(answers[r["id"]], r.get("answer"))
            rows[r["method"]].append({**r, "ok": ok, "f1": f1})
    levels = sorted({r.get("level") or "-" for rs in rows.values() for r in rs})
    head = [
        "방식",
        "정답/실행",
        *levels,
        "도구 오류",
        "실패(시간 초과 등)",
        "시간 중앙값",
        "실행당 토큰",
    ]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for m in METHODS:
        rs = [r for r in rows.get(m, []) if r["ok"] is not None]
        if not rs:
            continue
        calls = [e for r in rs for e in r.get("tool_log") or []]
        errs = [e for e in calls if e.get("error") or (e.get("status") or 0) >= 400]
        per_level = []
        for lv in levels:
            lr = [r for r in rs if (r.get("level") or "-") == lv]
            per_level.append(f"{sum(r['ok'] for r in lr)}/{len(lr)}" if lr else "-")
        tokens = statistics.mean(r.get("prompt_tokens", 0) + r.get("output_tokens", 0) for r in rs)
        lines.append(
            "| "
            + " | ".join(
                [
                    m,
                    f"{sum(r['ok'] for r in rs)}/{len(rs)}",
                    *per_level,
                    f"{len(errs)}/{len(calls)}",
                    str(sum(1 for r in rs if r.get("error"))),
                    f"{statistics.median(r.get('seconds', 0) for r in rs):.0f}초",
                    f"{tokens / 1000:.1f}K",
                ]
            )
            + " |"
        )

    detail = [
        "",
        "| 문항 | " + " | ".join(m for m in METHODS if m in rows) + " |",
        "|---|" + "---|" * len([m for m in METHODS if m in rows]),
    ]
    for qid in sorted({r["id"] for rs in rows.values() for r in rs}):
        cells = []
        for m in METHODS:
            if m not in rows:
                continue
            rs = sorted((r for r in rows[m] if r["id"] == qid), key=lambda r: r.get("run", 0))
            cells.append(
                " ".join("○" if r["ok"] else ("-" if r["ok"] is None else "×") for r in rs)
            )
        detail.append(f"| {qid} | " + " | ".join(cells) + " |")
    return "\n".join(lines + detail)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="CQ 채점")
    parser.add_argument("results", type=Path)
    parser.add_argument("--answers", type=Path, default=Path(__file__).with_name("answers"))
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    answers = load_answers(args.answers)
    if not answers:
        sys.exit(f"{args.answers}에 정답 JSON이 없습니다")
    print(report(load_results(args.results), answers))


def _int(value: Any) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _minute(value: Any) -> str | None:
    text = str(value).strip().replace("T", " ")[:16]
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M").strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return None


if __name__ == "__main__":
    main()
