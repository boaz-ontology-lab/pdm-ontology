"""CQ 실행 결과를 정답(eval/answers/<id>.json)으로 채점하고 v3 가설을 검정한다.

    uv run python eval/score_cq.py eval/results/v3-cq.jsonl --questions eval/questions.yaml

채점 (docs/evaluation-plan.md "지표")
- machine_set: 집합이 같으면 정답, F1도 함께 센다
- number: 소수 둘째 자리에서 반올림해 비교 / datetime: 분 단위까지 비교
- table: 정답 JSON의 columns 열만 본다. 열 이름은 대소문자, 밑줄을 가리지 않는다.
  숫자는 소수 둘째 자리, 시각은 분 단위로 맞춘 뒤 행의 중복 집합이 같으면 정답. 행 단위 F1도 센다.
  행이 목록이면 columns 순서로 읽는다

출력
1. 방식별 정답률, 레벨별 정답, 도구 오류, 시간 중앙값, 실행당 토큰, 실행당 비용
2. 가설 (v3)
   H1  L3+L4 정답률 차이 S3 - S1 (S3 - S2도 함께).
       문항 단위 클러스터 부트스트랩 95% CI의 아래 끝 > 0이면 지지.
       문항별 다수결(회차 절반 초과 정답) 정답으로 정확 McNemar 검정도 낸다
   H2  L1 정답률 차이 |S3 - S1|, |S3 - S2|가 모두 10%p 이하면 지지 (점추정. CI도 함께 낸다)
   H4  L3+L4 정답 1개당 비용 비율 S3/S1, S3/S2. 부트스트랩 95% CI의 위 끝이 둘 다 1보다 작으면 지지.
       실행당 도구 호출 수 중앙값도 낸다
   H5  (사후) L4 정답률 차이 S3 - S1. 부트스트랩 95% CI의 아래 끝 > 0이면 지지. McNemar도 낸다
   H6  (사후) L4 실행당 도구 호출 수 차이 S3 - S1, S3 - S2. 95% CI의 위 끝이 둘 다 < 0이면 지지
   H5, H6은 v3 결과를 본 뒤 더한 가설이다. 다음 실험에서 미리 고정해 확인한다
3. 집계 도구 (S3A, 결과에 있을 때만, 사후): 집계 API(결정 23)를 더해 L3만 다시 돌린 S3A를
   같은 L3의 S3, S1, S2와 비교한다. 결함 문항(CQ027, CQ028)을 뺀 비교도 함께 낸다
   L3 재실험(held-out 문항이 결과에 있을 때)은 대신 "L3 재실험" 절을 낸다: 원래 L3 10문항과
   고치기 전에 고정한 held-out 문항(heldout: true)을 나눠, 방식별 정답률과 S3A와의 차이를 본다
4. 상태 짝 문항 (pair): 짝 문항과 그 문항의 방식별 정답. 액션 뒤 상태를 다시 읽는지 본다
5. 문항별 회차 결과

    uv run python eval/score_cq.py eval/results/v3-cq.jsonl eval/results/v3-l3-s3a.jsonl
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import statistics
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from eval.score_gov4 import load_results  # noqa: E402

METHODS = ("S1", "S2", "S3", "S3A")
DEFECTIVE = ("CQ027", "CQ028")  # 검토에서 결함으로 뺀 문항 (docs/evaluation-results.md)
B = 10_000  # 부트스트랩 반복
SEED = 20160101


# ---- 답 읽기 ----------------------------------------------------------------


def parse_answer(answer: Any) -> dict[str, Any] | None:
    """{"type", "value"} 형태로 맞춘다. 문자열이면 "type"이 든 마지막 JSON 객체를 찾는다.

    score_gov4.parse_answer는 중첩 없는 객체만 찾아서 table(행 객체 목록)을 못 읽는다.
    여기서는 '{' 위치마다 JSON을 끝까지 읽어 본다.
    """
    if isinstance(answer, dict):
        return answer if "type" in answer else None
    if not isinstance(answer, str):
        return None
    decoder = json.JSONDecoder()
    for m in reversed([m.start() for m in re.finditer(r"\{", answer)]):
        try:
            value, _ = decoder.raw_decode(answer[m:])
        except ValueError:
            continue
        if isinstance(value, dict) and "type" in value:
            return value
    return None


def load_answers(folder: Path) -> dict[str, dict[str, Any]]:
    return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in folder.glob("*.json")}


# ---- 채점 -------------------------------------------------------------------


def grade(expected: dict[str, Any], answer: Any) -> tuple[bool | None, float | None]:
    """(정답 여부, F1). 채점할 수 없는 정답 형식이면 (None, None)."""
    got = parse_answer(answer)
    kind = expected["type"]
    if kind == "table" and "columns" not in expected:
        return None, None
    if got is None or got.get("value") is None:
        return False, 0.0 if kind in ("machine_set", "table") else None
    value = got["value"]
    if kind == "machine_set":
        want = {int(v) for v in expected["value"]}
        have = {n for n in (_int(v) for v in _as_list(value)) if n is not None}
        return have == want, _f1(Counter(want), Counter(have))
    if kind == "number":
        try:
            return round(float(value), 2) == round(float(expected["value"]), 2), None
        except (TypeError, ValueError):
            return False, None
    if kind == "datetime":
        return _minute(value) == _minute(expected["value"]), None
    if kind == "table":
        cols = expected["columns"]
        want = Counter(_row(r, cols) for r in expected["value"])
        rows = value if isinstance(value, list) else [value]
        have = Counter(_row(r, cols) for r in rows)
        return have == want, _f1(want, have)
    return str(value) == str(expected["value"]), None


def _row(row: Any, cols: list[str]) -> tuple:
    if isinstance(row, dict):
        keyed = {_key(k): v for k, v in row.items()}
        return tuple(_cell(keyed.get(_key(c))) for c in cols)
    if isinstance(row, list | tuple):
        cells = list(row) + [None] * (len(cols) - len(row))
        return tuple(_cell(v) for v in cells[: len(cols)])
    return (_cell(row),) + (None,) * (len(cols) - 1)


def _key(name: Any) -> str:
    return re.sub(r"[^0-9a-z]", "", str(name).lower())


def _cell(value: Any) -> Any:
    if value is None or (isinstance(value, str) and value.strip().lower() in ("", "null", "none")):
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return round(float(value), 2)
    text = str(value).strip()
    minute = _minute(text) if re.match(r"\d{4}-\d{2}-\d{2}", text) else None
    if minute:
        return minute
    try:
        return round(float(text.replace(",", "")), 2)
    except ValueError:
        return text.lower()


def _f1(want: Counter, have: Counter) -> float:
    if not want and not have:
        return 1.0
    hit = sum((want & have).values())
    total = sum(want.values()) + sum(have.values())
    return round(2 * hit / total, 3) if hit else 0.0


# ---- 실행 기록 정리 -----------------------------------------------------------


def graded_rows(
    results: list[dict[str, Any]],
    answers: dict[str, dict[str, Any]],
    questions: dict[str, dict[str, Any]],
    price: tuple[float, float] | None = None,
) -> list[dict[str, Any]]:
    rows = []
    for r in results:
        if r["id"] not in answers:
            continue
        ok, f1 = grade(answers[r["id"]], r.get("answer"))
        if ok is None:
            continue
        q = questions.get(r["id"], {})
        cost = r.get("cost")
        if cost is None and price is not None:
            cost = (
                r.get("prompt_tokens", 0) * price[0] + r.get("output_tokens", 0) * price[1]
            ) / 1e6
        rows.append(
            {
                **r,
                "ok": ok,
                "f1": f1,
                "level": r.get("level") or q.get("level") or "-",
                "cost": cost,
                "calls": len(r.get("tool_log") or []),
            }
        )
    return rows


# ---- 통계 -------------------------------------------------------------------


def by_question(rows: list[dict[str, Any]], method: str, levels: Iterable[str]) -> dict[str, list]:
    """문항 id -> 그 방식의 실행 목록 (해당 레벨만)."""
    levels = set(levels)
    out: dict[str, list] = defaultdict(list)
    for r in rows:
        if r["method"] == method and r["level"] in levels:
            out[r["id"]].append(r)
    return out


def bootstrap(
    clusters: list[str], stat: Callable[[list[str]], float | None], b: int = B, seed: int = SEED
) -> tuple[float | None, float | None, float | None, int]:
    """(점추정, 2.5%, 97.5%, 계산 못 한 재표본 수). 문항을 복원 추출한다."""
    point = stat(clusters)
    rng = random.Random(seed)
    values, skipped = [], 0
    for _ in range(b):
        sample = [clusters[rng.randrange(len(clusters))] for _ in clusters]
        v = stat(sample)
        if v is None or math.isinf(v) or math.isnan(v):
            skipped += 1
        else:
            values.append(v)
    if not values:
        return point, None, None, skipped
    values.sort()
    lo = values[int(0.025 * (len(values) - 1))]
    hi = values[int(math.ceil(0.975 * (len(values) - 1)))]
    return point, lo, hi, skipped


def accuracy_diff(rows, a: str, b: str, levels) -> tuple:
    qa, qb = by_question(rows, a, levels), by_question(rows, b, levels)
    common = sorted(set(qa) & set(qb))
    if not common:
        return None, None, None, 0, 0

    def acc(qs: dict[str, list], sample: list[str]) -> float:
        runs = [r for q in sample for r in qs[q]]
        return sum(r["ok"] for r in runs) / len(runs)

    point, lo, hi, skipped = bootstrap(common, lambda s: acc(qa, s) - acc(qb, s))
    return point, lo, hi, skipped, len(common)


def calls_diff(rows, a: str, b: str, levels) -> tuple:
    """실행당 도구 호출 수 평균의 차이 a - b. 문항 단위 부트스트랩."""
    qa, qb = by_question(rows, a, levels), by_question(rows, b, levels)
    common = sorted(set(qa) & set(qb))
    if not common:
        return None, None, None, 0, 0

    def mean_calls(qs: dict[str, list], sample: list[str]) -> float:
        return statistics.mean(r["calls"] for q in sample for r in qs[q])

    point, lo, hi, skipped = bootstrap(common, lambda s: mean_calls(qa, s) - mean_calls(qb, s))
    return point, lo, hi, skipped, len(common)


def cost_ratio(rows, a: str, b: str, levels) -> tuple:
    """정답 1개당 비용 a / b. 정답이 0개인 재표본은 계산하지 않는다."""
    qa, qb = by_question(rows, a, levels), by_question(rows, b, levels)
    common = sorted(set(qa) & set(qb))
    if not common:
        return None, None, None, 0, 0
    if any(r["cost"] is None for q in common for r in qa[q] + qb[q]):
        return None, None, None, 0, len(common)

    def cpc(qs: dict[str, list], sample: list[str]) -> float | None:
        runs = [r for q in sample for r in qs[q]]
        correct = sum(r["ok"] for r in runs)
        return sum(r["cost"] for r in runs) / correct if correct else None

    def stat(sample: list[str]) -> float | None:
        x, y = cpc(qa, sample), cpc(qb, sample)
        return None if x is None or not y else x / y

    point, lo, hi, skipped = bootstrap(common, stat)
    return point, lo, hi, skipped, len(common)


def mcnemar(rows, a: str, b: str, levels, unit: str = "question") -> tuple[int, int, float | None]:
    """정확 McNemar (양측). unit=question이면 문항별 다수결 정답, run이면 (문항, 회차) 짝."""
    qa, qb = by_question(rows, a, levels), by_question(rows, b, levels)
    pairs = []
    for q in sorted(set(qa) & set(qb)):
        if unit == "question":
            pairs.append((_majority(qa[q]), _majority(qb[q])))
        else:
            ra = {r.get("run"): r["ok"] for r in qa[q]}
            rb = {r.get("run"): r["ok"] for r in qb[q]}
            pairs += [(ra[k], rb[k]) for k in sorted(set(ra) & set(rb))]
    only_a = sum(1 for x, y in pairs if x and not y)
    only_b = sum(1 for x, y in pairs if y and not x)
    n = only_a + only_b
    if n == 0:
        return only_a, only_b, None
    k = min(only_a, only_b)
    p = 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2**n
    return only_a, only_b, min(1.0, p)


def _majority(runs: list[dict[str, Any]]) -> bool:
    return sum(r["ok"] for r in runs) * 2 > len(runs)


# ---- 보고서 -----------------------------------------------------------------


def summary_table(rows: list[dict[str, Any]], methods: list[str]) -> list[str]:
    levels = sorted({r["level"] for r in rows})
    head = ["방식", "정답/실행", *levels, "도구 오류", "실패(시간 초과 등)", "시간 중앙값",
            "실행당 토큰", "도구 호출 중앙값", "실행당 비용"]  # fmt: skip
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for m in methods:
        rs = [r for r in rows if r["method"] == m]
        if not rs:
            continue
        calls = [e for r in rs for e in r.get("tool_log") or []]
        errs = [e for e in calls if e.get("error") or (e.get("status") or 0) >= 400]
        per_level = []
        for lv in levels:
            lr = [r for r in rs if r["level"] == lv]
            per_level.append(f"{sum(r['ok'] for r in lr)}/{len(lr)}" if lr else "-")
        tokens = statistics.mean(r.get("prompt_tokens", 0) + r.get("output_tokens", 0) for r in rs)
        costs = [r["cost"] for r in rs if r["cost"] is not None]
        cells = [
            m,
            f"{sum(r['ok'] for r in rs)}/{len(rs)} ({_pct(sum(r['ok'] for r in rs) / len(rs))})",
            *per_level,
            f"{len(errs)}/{len(calls)}",
            str(sum(1 for r in rs if r.get("error"))),
            f"{statistics.median(r.get('seconds', 0) for r in rs):.0f}초",
            f"{tokens / 1000:.1f}K",
            f"{statistics.median(r['calls'] for r in rs):g}",
            f"${statistics.mean(costs):.4f}" if costs else "-",
        ]
        lines.append("| " + " | ".join(cells) + " |")
    return lines


def hypotheses(rows: list[dict[str, Any]], methods: list[str]) -> list[str]:
    hard, easy = ("L3", "L4"), ("L1",)
    out = ["## 가설", ""]
    if "S3" not in methods:
        return out + ["S3 결과가 없어 가설을 검정하지 않는다"]
    others = [m for m in ("S1", "S2") if m in methods]

    out += ["### H1. L3+L4 정답률 S3 > S1", "",
            "| 비교 | 문항 수 | 차이 | 95% CI | McNemar(문항 다수결) | McNemar(회차 짝, 참고) |",
            "|---|---|---|---|---|---|"]  # fmt: skip
    h1 = None
    for o in others:
        d, lo, hi, _, n = accuracy_diff(rows, "S3", o, hard)
        qa, qb, qp = mcnemar(rows, "S3", o, hard, "question")
        ra, rb, rp = mcnemar(rows, "S3", o, hard, "run")
        out.append(
            f"| S3 - {o} | {n} | {_pp(d)} | {_ci(lo, hi, _pp)} | "
            f"S3만 {qa}, {o}만 {qb}, p={_p(qp)} | S3만 {ra}, {o}만 {rb}, p={_p(rp)} |"
        )
        if o == "S1":
            h1 = lo is not None and lo > 0
    out += ["", f"H1 {_verdict(h1)} (S3 - S1의 CI 아래 끝 > 0)", ""]

    out += ["### H2. L1 정답률 차이 10%p 이하", "", "| 비교 | 문항 수 | 차이 | 95% CI |",
            "|---|---|---|---|"]  # fmt: skip
    h2 = []
    for o in others:
        d, lo, hi, _, n = accuracy_diff(rows, "S3", o, easy)
        out.append(f"| S3 - {o} | {n} | {_pp(d)} | {_ci(lo, hi, _pp)} |")
        h2.append(d is not None and abs(d) <= 0.10)
    out += ["", f"H2 {_verdict(all(h2) if h2 else None)} (점추정 |차이| <= 10%p)", ""]

    out += [
        "### H4. L3+L4 정답 1개당 비용 S3가 더 싸다",
        "",
        "| 비교 | 문항 수 | 비율 | 95% CI | 정답 0개라 뺀 재표본 |",
        "|---|---|---|---|---|",
    ]
    h4 = []
    for o in others:
        ratio, lo, hi, skipped, n = cost_ratio(rows, "S3", o, hard)
        out.append(f"| S3 / {o} | {n} | {_x(ratio)} | {_ci(lo, hi, _x)} | {skipped} |")
        h4.append(hi is not None and hi < 1)
    calls = {m: [r["calls"] for r in rows if r["method"] == m and r["level"] in hard]
             for m in methods}  # fmt: skip
    cpc = []
    for m in methods:
        rs = [r for r in rows if r["method"] == m and r["level"] in hard and r["cost"] is not None]
        correct = sum(r["ok"] for r in rs)
        cost = sum(r["cost"] for r in rs)
        cpc.append(f"{m} ${cost / correct:.4f}" if correct else f"{m} 정답 없음")
    out += [
        "",
        "정답 1개당 비용: " + ", ".join(cpc),
        "도구 호출 중앙값(L3+L4): "
        + ", ".join(f"{m} {statistics.median(v):g}" for m, v in calls.items() if v),
        "",
        f"H4 {_verdict(all(h4) if h4 else None)} (두 비율 모두 CI 위 끝 < 1)",
        "",
    ]
    return out + post_hoc(rows, methods)


def post_hoc(rows: list[dict[str, Any]], methods: list[str]) -> list[str]:
    """H5, H6: v3 결과를 본 뒤 더한 가설. 업무 규칙(L4)에서 온톨로지의 이점을 본다."""
    rule = ("L4",)
    others = [m for m in ("S1", "S2") if m in methods]
    out = [
        "### H5 (사후). L4 정답률 S3 > S1",
        "",
        "| 비교 | 문항 수 | 차이 | 95% CI | McNemar(문항 다수결) |",
        "|---|---|---|---|---|",
    ]
    h5 = None
    for o in others:
        d, lo, hi, _, n = accuracy_diff(rows, "S3", o, rule)
        qa, qb, qp = mcnemar(rows, "S3", o, rule, "question")
        test = f"S3만 {qa}, {o}만 {qb}, p={_p(qp)}"
        out.append(f"| S3 - {o} | {n} | {_pp(d)} | {_ci(lo, hi, _pp)} | {test} |")
        if o == "S1" and lo is not None:
            h5 = lo > 0
    out += ["", f"H5 {_verdict(h5)} (S3 - S1의 CI 아래 끝 > 0)", ""]
    out += [
        "### H6 (사후). L4 실행당 도구 호출 수 S3 < S1, S2",
        "",
        "| 비교 | 문항 수 | 평균 차이(회) | 95% CI |",
        "|---|---|---|---|",
    ]
    h6 = []
    for o in others:
        d, lo, hi, _, n = calls_diff(rows, "S3", o, rule)
        fmt = lambda x: "-" if x is None else f"{x:+.2f}"  # noqa: E731
        out.append(f"| S3 - {o} | {n} | {fmt(d)} | {_ci(lo, hi, fmt)} |")
        if hi is not None:
            h6.append(hi < 0)
    limit = {
        m: sum(1 for r in rows if r["method"] == m and r["level"] in rule and r.get("error"))
        for m in methods
    }
    out += [
        "",
        "L4 답 못 냄(호출 한도 등): " + ", ".join(f"{m} {n}회" for m, n in limit.items()),
        "",
        f"H6 {_verdict(all(h6) if h6 else None)} (두 차이 모두 CI 위 끝 < 0)",
        "",
    ]
    return out


def aggregate_section(rows: list[dict[str, Any]], methods: list[str]) -> list[str]:
    """S3A(집계 도구를 더한 S3)를 L3에서 다른 방식과 비교한다. 결과를 본 뒤 더한 비교다."""
    if "S3A" not in methods:
        return []
    level = ("L3",)
    out = [
        "## 집계 도구 (S3A, 사후): L3",
        "",
        "S3A는 S3에 집계 API 도구(aggregate, aggregate_sensor_readings)를 더한 것이다. "
        "L3만 다시 돌렸으므로 S3A의 다른 레벨은 없다.",
        "",
        "| 방식 | 정답/실행 | 정답률 | 결함 문항 뺌 | 답 못 냄 | 도구 호출 평균 | 실행당 토큰 "
        "| 실행당 비용 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for m in methods:
        rs = [r for r in rows if r["method"] == m and r["level"] in level]
        if not rs:
            continue
        clean = [r for r in rs if r["id"] not in DEFECTIVE]
        ok, ok_clean = sum(r["ok"] for r in rs), sum(r["ok"] for r in clean)
        tokens = statistics.mean(r.get("prompt_tokens", 0) + r.get("output_tokens", 0) for r in rs)
        costs = [r["cost"] for r in rs if r["cost"] is not None]
        cells = [
            m,
            f"{ok}/{len(rs)}",
            _pct(ok / len(rs)),
            f"{ok_clean}/{len(clean)} ({_pct(ok_clean / len(clean))})" if clean else "-",
            str(sum(1 for r in rs if r.get("error"))),
            f"{statistics.mean(r['calls'] for r in rs):.1f}",
            f"{tokens / 1000:.1f}K",
            f"${statistics.mean(costs):.4f}" if costs else "-",
        ]
        out.append("| " + " | ".join(cells) + " |")
    out += [
        "",
        "| 비교 (L3) | 문항 수 | 정답률 차이 | 95% CI | McNemar(문항 다수결) | 결함 문항 뺌 |",
        "|---|---|---|---|---|---|",
    ]
    clean_rows = [r for r in rows if r["id"] not in DEFECTIVE]
    for o in (m for m in ("S3", "S1", "S2") if m in methods):
        d, lo, hi, _, n = accuracy_diff(rows, "S3A", o, level)
        if not n:
            continue
        qa, qb, qp = mcnemar(rows, "S3A", o, level, "question")
        cd, clo, chi, _, cn = accuracy_diff(clean_rows, "S3A", o, level)
        clean = f"{_pp(cd)} {_ci(clo, chi, _pp)} ({cn}문항)" if cn else "-"
        test = f"S3A만 {qa}, {o}만 {qb}, p={_p(qp)}"
        out.append(f"| S3A - {o} | {n} | {_pp(d)} | {_ci(lo, hi, _pp)} | {test} | {clean} |")
    return out + [""]


def retest_section(
    rows: list[dict[str, Any]], questions: dict[str, dict], methods: list[str]
) -> list[str]:
    """L3 재실험. 원래 L3과 held-out 문항을 나눠 본다. held-out이 없으면 빈 목록이다."""
    heldout = {qid for qid, q in questions.items() if q.get("heldout")}
    if not any(r["id"] in heldout for r in rows):
        return []
    level = ("L3",)
    groups = {
        "원래 L3": [r for r in rows if r["level"] in level and r["id"] not in heldout],
        "held-out": [r for r in rows if r["id"] in heldout],
    }
    groups["전체"] = groups["원래 L3"] + groups["held-out"]
    out = [
        "## L3 재실험 (원래 L3과 held-out)",
        "",
        "held-out은 API와 온톨로지를 고치기 전에 써서 고정한 문항이다. "
        "원래 L3에서만 좋아졌다면 문항에 맞춘 것일 수 있다.",
        "",
        "| 방식 | " + " | ".join(groups) + " | 답 못 냄 | 도구 호출 평균 | 실행당 비용 |",
        "|---|" + "---|" * (len(groups) + 3),
    ]
    for m in methods:
        rs = [r for r in groups["전체"] if r["method"] == m]
        if not rs:
            continue
        cells = [m]
        for g in groups.values():
            gr = [r for r in g if r["method"] == m]
            ok = sum(r["ok"] for r in gr)
            cells.append(f"{ok}/{len(gr)} ({_pct(ok / len(gr))})" if gr else "-")
        costs = [r["cost"] for r in rs if r["cost"] is not None]
        cells += [
            str(sum(1 for r in rs if r.get("error"))),
            f"{statistics.mean(r['calls'] for r in rs):.1f}",
            f"${statistics.mean(costs):.4f}" if costs else "-",
        ]
        out.append("| " + " | ".join(cells) + " |")
    if "S3A" in methods:
        out += [
            "",
            "| 비교 | 묶음 | 문항 수 | 정답률 차이 | 95% CI | McNemar(문항 다수결) |",
            "|---|---|---|---|---|---|",
        ]
        for o in (m for m in ("S1", "S2", "S3") if m in methods):
            for name, g in groups.items():
                d, lo, hi, _, n = accuracy_diff(g, "S3A", o, level)
                if not n:
                    continue
                qa, qb, qp = mcnemar(g, "S3A", o, level, "question")
                test = f"S3A만 {qa}, {o}만 {qb}, p={_p(qp)}"
                out.append(f"| S3A - {o} | {name} | {n} | {_pp(d)} | {_ci(lo, hi, _pp)} | {test} |")
    return out + [""]


def pair_table(rows: list[dict[str, Any]], questions: dict[str, dict], methods: list[str]):
    pairs = [(q["pair"], q["id"]) for q in questions.values() if q.get("pair")]
    if not pairs:
        return []
    out = [
        "## 상태 짝 문항 (pair로 이은 문항 → 이 문항, 같은 질문을 다른 state에서)",
        "",
        "| 짝 | " + " | ".join(methods) + " |",
        "|---|" + "---|" * len(methods),
    ]
    for base, after in pairs:
        cells = []
        for m in methods:
            a = [r["ok"] for r in rows if r["id"] == base and r["method"] == m]
            b = [r["ok"] for r in rows if r["id"] == after and r["method"] == m]
            cells.append(f"{sum(a)}/{len(a)} → {sum(b)}/{len(b)}" if a or b else "-")
        out.append(f"| {base} → {after} | " + " | ".join(cells) + " |")
    return out + [""]


def detail_table(rows: list[dict[str, Any]], methods: list[str]) -> list[str]:
    out = [
        "## 문항별 회차 결과 (○ 정답, × 오답)",
        "",
        "| 문항 | 레벨 | " + " | ".join(methods) + " |",
        "|---|---|" + "---|" * len(methods),
    ]
    for qid in sorted({r["id"] for r in rows}):
        level = next(r["level"] for r in rows if r["id"] == qid)
        cells = []
        for m in methods:
            rs = sorted((r for r in rows if r["id"] == qid and r["method"] == m),
                        key=lambda r: r.get("run", 0))  # fmt: skip
            cells.append(" ".join("○" if r["ok"] else "×" for r in rs) or "-")
        out.append(f"| {qid} | {level} | " + " | ".join(cells) + " |")
    return out


def report(
    results: list[dict[str, Any]],
    answers: dict[str, dict[str, Any]],
    questions: dict[str, dict] | None = None,
    price: tuple[float, float] | None = None,
) -> str:
    rows = graded_rows(results, answers, questions or {}, price)
    methods = [m for m in METHODS if any(r["method"] == m for r in rows)]
    lines = ["## 요약", ""] + summary_table(rows, methods) + [""]
    lines += hypotheses(rows, methods)
    retest = retest_section(rows, questions or {}, methods)
    lines += retest or aggregate_section(rows, methods)
    lines += pair_table(rows, questions or {}, methods)
    lines += detail_table(rows, methods)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="CQ 채점과 v3 가설 검정")
    parser.add_argument("results", type=Path, nargs="+", help="실행 결과 JSON Lines (여러 개 가능)")
    parser.add_argument("--answers", type=Path, default=Path(__file__).with_name("answers"))
    parser.add_argument(
        "--questions", type=Path, default=Path(__file__).with_name("questions.yaml")
    )
    parser.add_argument(
        "--price-in", type=float, help="cost가 없는 기록에 쓸 입력 100만 토큰당 달러"
    )
    parser.add_argument(
        "--price-out", type=float, help="cost가 없는 기록에 쓸 출력 100만 토큰당 달러"
    )
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    answers = load_answers(args.answers)
    if not answers:
        sys.exit(f"{args.answers}에 정답 JSON이 없습니다")
    questions = {}
    if args.questions.exists():
        questions = {q["id"]: q for q in yaml.safe_load(args.questions.read_text(encoding="utf-8"))}
    price = (args.price_in, args.price_out) if args.price_in is not None else None
    results = [r for path in args.results for r in load_results(path)]
    print(report(results, answers, questions, price))


# ---- 작은 도우미 --------------------------------------------------------------


def _as_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list | tuple | set) else [value]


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


def _pct(x: float) -> str:
    return f"{100 * x:.0f}%"


def _pp(x: float | None) -> str:
    return "-" if x is None else f"{100 * x:+.1f}%p"


def _x(x: float | None) -> str:
    return "-" if x is None else f"{x:.2f}배"


def _ci(lo, hi, fmt) -> str:
    return "-" if lo is None else f"[{fmt(lo)}, {fmt(hi)}]"


def _p(p: float | None) -> str:
    return "-" if p is None else f"{p:.3f}"


def _verdict(ok: bool | None) -> str:
    return "판정 불가" if ok is None else ("지지" if ok else "지지하지 않음")


if __name__ == "__main__":
    main()
