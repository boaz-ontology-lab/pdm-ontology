"""정답 JSON을 온톨로지 조회 API로 다시 계산해 맞춰 본다 (정답 SQL과 다른 경로의 교차 검증).

정답 SQL은 원본 테이블과 core.maintenance를 손으로 조인한다. 여기서는 API의 객체와 파생 속성
(isResolved, reason, status, riskLevel, riskReasons, lastReplacedAt)을 mgr1로 읽어 파이썬으로 센다.
둘이 다르면 정답 SQL이나 파생 속성 정의 중 하나가 문항 해석과 어긋난 것이다.

    uv run python eval/check_answers_api.py eval/questions.yaml   # API 서버가 떠 있어야 한다
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from statistics import mean
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from eval.runners import states  # noqa: E402
from eval.runners.ontology_tool import http_transport  # noqa: E402

NOW = datetime(2016, 1, 1, 6)
Y15 = (datetime(2015, 1, 1), datetime(2016, 1, 1))
DEC = (datetime(2015, 12, 1), datetime(2016, 1, 1))
COMP_OF_ERROR = {
    "error1": "comp1",
    "error2": "comp2",
    "error3": "comp2",
    "error4": "comp3",
    "error5": "comp4",
}  # fmt: skip  ref.error_component_map (indicates 링크)


class Api:
    def __init__(self, base: str) -> None:
        self.send = http_transport(base, "mgr1", timeout=120)
        self._cache: dict[str, list[dict[str, Any]]] = {}

    def all(self, kind: str) -> list[dict[str, Any]]:
        if kind not in self._cache:
            items, offset = [], 0
            while True:
                status, page = self.send("GET", f"/objects/{kind}",
                                         {"limit": "500", "offset": str(offset)}, None)  # fmt: skip
                if status != 200:
                    raise RuntimeError(f"{kind}: {status} {page}")
                items += [{**o["properties"], **o.get("derived", {})} for o in page["items"]]
                offset += len(page["items"])
                if offset >= page["total"] or not page["items"]:
                    break
            for o in items:
                if "datetime" in o:
                    o["dt"] = datetime.fromisoformat(o["datetime"])
            self._cache[kind] = items
        return self._cache[kind]

    def vib(self, machine: int, start: datetime, end: datetime) -> list[float]:
        status, page = self.send("GET", f"/objects/Machine/{machine}/sensorReadings",
                                 {"from": start.isoformat(), "to": end.isoformat()},
                                 None)  # fmt: skip
        if status != 200:
            raise RuntimeError(f"sensorReadings {machine}: {status} {page}")
        return [r["vibration"] for r in page["items"]]

    def clear(self) -> None:
        self._cache.clear()


def in_(dt: datetime, lo: datetime, hi: datetime) -> bool:
    return lo <= dt < hi


def recent(dt: datetime, days: float) -> bool:
    return NOW - timedelta(days=days) < dt <= NOW


def argmax_set(counter: dict[int, float], lowest: bool = False) -> list[int]:
    if not counter:
        return []
    best = (min if lowest else max)(counter.values())
    return sorted(k for k, v in counter.items() if v == best)


def compute(qid: str, api: Api) -> Any:
    M = {m["machineId"]: m for m in api.all("Machine")}
    F = [f for f in api.all("FailureEvent") if f["dt"] <= NOW]
    E = [e for e in api.all("ErrorEvent") if e["dt"] <= NOW]
    R = [r for r in api.all("Maintenance") if r["dt"] <= NOW]
    vendor = lambda mid: M[mid]["vendorId"]  # noqa: E731
    base = qid if int(qid[2:]) <= 40 else {"CQ041": "CQ041", "CQ042": "CQ034", "CQ043": "CQ031",
                                            "CQ044": "CQ044"}[qid]  # fmt: skip
    match base:
        case "CQ001":
            return sorted(k for k, m in M.items() if m["model"] == "model3" and m["age"] >= 15)
        case "CQ002":
            return argmax_set({k: m["age"] for k, m in M.items()})
        case "CQ003":
            return sum(m["age"] <= 5 for m in M.values())
        case "CQ004":
            return sum(m["vendorId"] == 2 for m in M.values())
        case "CQ005":
            return sum(in_(e["dt"], *DEC) for e in E)
        case "CQ006":
            return max(e["dt"] for e in E if e["errorType"] == "error5").isoformat()
        case "CQ007":
            return sum(f["comp"] == "comp1" and in_(f["dt"], *Y15) for f in F)
        case "CQ008":
            last = max(f["dt"] for f in F)
            return sorted({f["machineId"] for f in F if f["dt"] == last})
        case "CQ009":
            return round(mean(api.vib(1, NOW - timedelta(hours=24), NOW)), 2)
        case "CQ010":
            c = Counter(e["errorType"] for e in E if in_(e["dt"], *DEC))
            return [{"errorType": k, "count": v} for k, v in sorted(c.items())]
        case "CQ011":
            c = Counter(r["machineId"] for r in R if r["comp"] == "comp2" and recent(r["dt"], 30))
            return sorted(k for k, v in c.items() if v >= 2)
        case "CQ012":
            return argmax_set(Counter(f["machineId"] for f in F if in_(f["dt"], *Y15)))
        case "CQ013":
            return sorted(set(M) - {f["machineId"] for f in F})
        case "CQ014":
            c = Counter(M[f["machineId"]]["model"] for f in F if in_(f["dt"], *Y15))
            return [{"model": k, "count": v} for k, v in sorted(c.items())]
        case "CQ015":
            return argmax_set(Counter(e["machineId"] for e in E if recent(e["dt"], 30)))
        case "CQ016":
            rs = [r for r in R if r["machineId"] == 17]
            c = Counter(r["comp"] for r in rs)
            last = M[17]["lastReplacedAt"]
            return [{"comp": k, "count": c[k], "lastReplacedAt": last[k]} for k in sorted(c)]
        case "CQ017":
            return sorted(
                {
                    e["machineId"]
                    for e in E
                    if COMP_OF_ERROR[e["errorType"]] == "comp4" and recent(e["dt"], 30)
                }
            )
        case "CQ018":
            return sum(vendor(f["machineId"]) == 1 for f in F)
        case "CQ019":
            c = Counter(f["comp"] for f in F if M[f["machineId"]]["model"] == "model3")
            top = max(c.values())
            return [{"comp": k, "count": v} for k, v in sorted(c.items()) if v == top]
        case "CQ020":
            g = defaultdict(set)
            for f in F:
                g[(f["machineId"], f["dt"])].add(f["comp"])
            return sorted({m for (m, _), cs in g.items() if len(cs) >= 2})
        case "CQ021":
            c = Counter(e["machineId"] for e in E if recent(e["dt"], 7))
            return sorted(
                k
                for k, v in c.items()
                if v >= 3
                and any(
                    d and NOW - datetime.fromisoformat(d) > timedelta(days=90)
                    for d in M[k]["lastReplacedAt"].values()
                )
            )
        case "CQ022":
            errs = {
                (e["machineId"], e["dt"]) for e in E if COMP_OF_ERROR[e["errorType"]] == "comp1"
            }
            return sum(
                f["comp"] == "comp1"
                and in_(f["dt"], *Y15)
                and (f["machineId"], f["dt"] - timedelta(hours=24)) in errs
                for f in F
            )
        case "CQ023":
            return sorted(
                {f["machineId"] for f in F if vendor(f["machineId"]) == 2 and recent(f["dt"], 30)}
            )
        case "CQ024":
            g = defaultdict(list)
            for f in F:
                g[(f["machineId"], f["comp"])].append(f["dt"])
            out = set()
            for (m, _), ts in g.items():
                ts = sorted(set(ts))
                if any(
                    timedelta(0) < b - a <= timedelta(days=30)
                    for a, b in zip(ts, ts[1:], strict=False)
                ):
                    out.add(m)
            return sorted(out)
        case "CQ025":
            hit = {e["machineId"] for e in E if e["errorType"] == "error5" and recent(e["dt"], 7)}
            rep = {r["machineId"] for r in R if r["comp"] == "comp4" and recent(r["dt"], 60)}
            return sorted(hit - rep)
        case "CQ026":
            c = Counter(f["machineId"] for f in F if in_(f["dt"], datetime(2015, 7, 1), Y15[1]))
            return sorted(
                k for k, v in c.items() if v >= 8 and vendor(k) == 1 and M[k]["age"] >= 10
            )
        case "CQ027":
            t = next(
                f["dt"]
                for f in F
                if f["machineId"] == 17
                and f["comp"] == "comp2"
                and f["dt"].date().isoformat() == "2015-11-27"
            )
            # API 범위는 (from, to]. [t-24h, t)는 (t-25h, t-1h]와 같다 (1시간 간격 측정)
            return round(mean(api.vib(17, t - timedelta(hours=25), t - timedelta(hours=1))), 2)
        case "CQ028":
            out = set()
            for f in F:
                if in_(f["dt"], *Y15) and any(
                    r["machineId"] == f["machineId"]
                    and r["comp"] == f["comp"]
                    and timedelta(0) < f["dt"] - r["dt"] < timedelta(days=30)
                    for r in R
                ):
                    out.add(f["machineId"])
            return sorted(out)
        case "CQ029":
            g = defaultdict(set)
            for f in F:
                g[f["machineId"]].add(f["dt"])
            mtbf = {m: (max(ts) - min(ts)) / (len(ts) - 1) for m, ts in g.items() if len(ts) >= 2}
            return argmax_set(mtbf, lowest=True)
        case "CQ030":
            v = {m: mean(api.vib(m, NOW - timedelta(days=7), NOW)) for m in M}
            return argmax_set(v)
        case "CQ031":
            return sorted({f["machineId"] for f in F if not f["isResolved"]})
        case "CQ032":
            rows = [{"machineId": k, "comp": r["comp"], "errorType": r["errorType"],
                     "errorAt": r["errorAt"]}
                    for k, m in M.items() if m["riskLevel"] == "HIGH"
                    for r in m["riskReasons"]
                    if r["rule"] == "RECENT_ERROR_NOT_REPLACED"]  # fmt: skip
            return sorted(rows, key=lambda r: (r["machineId"], r["comp"], r["errorAt"]))
        case "CQ033" | "CQ038":
            return sum(m["riskLevel"] == "MEDIUM" for m in M.values())
        case "CQ034":
            return sorted(
                k
                for k, m in M.items()
                if (d := m["lastReplacedAt"].get("comp2"))
                and NOW - datetime.fromisoformat(d) > timedelta(days=90)
            )
        case "CQ035":
            return sum(r["reason"] == "PREVENTIVE" and in_(r["dt"], *Y15) for r in R)
        case "CQ036":
            return sorted(k for k, m in M.items() if m["status"] == "DOWN")
        case "CQ037":
            return M[17]["lastReplacedAt"]["comp2"]
        case "CQ039":
            return [
                {"machineId": 88, "comp": f["comp"], "datetime": f["datetime"]}
                for f in sorted(F, key=lambda f: (f["comp"], f["dt"]))
                if f["machineId"] == 88 and not f["isResolved"]
            ]
        case "CQ040":
            m = M[88]
            rows = [{"riskLevel": m["riskLevel"], "rule": r["rule"], "comp": r["comp"],
                     "days": r.get("days")} for r in m["riskReasons"]]  # fmt: skip
            return sorted(rows, key=lambda r: (r["rule"], r["comp"])) or [
                {"riskLevel": m["riskLevel"], "rule": None, "comp": None, "days": None}
            ]
        case "CQ041":
            return M[23]["lastReplacedAt"]["comp2"]
        case "CQ044":
            return [
                {"comp": k, "lastReplacedAt": v} for k, v in sorted(M[17]["lastReplacedAt"].items())
            ]
    raise KeyError(qid)


def norm(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, float):
        return round(v, 2)
    if isinstance(v, list):
        return [norm(x) for x in v]
    if isinstance(v, dict):
        return {k: norm(x) for k, x in v.items()}
    return v


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("questions", type=Path)
    p.add_argument("--api", default="http://localhost:8000")
    p.add_argument("--answers", type=Path, default=ROOT / "eval" / "answers")
    p.add_argument("--ids")
    args = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    qs = yaml.safe_load(args.questions.read_text(encoding="utf-8"))
    if args.ids:
        qs = [q for q in qs if q["id"] in args.ids.split(",")]
    api = Api(args.api)

    def post(user: str, path: str, body: dict[str, Any]):
        return http_transport(args.api, user)("POST", path, {}, body)

    by_state: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for q in qs:
        by_state[q.get("state", "initial")].append(q)
    bad = 0
    for state, group in by_state.items():
        states.prepare(state, post)
        api.clear()
        for q in group:
            want = json.loads((args.answers / f"{q['id']}.json").read_text(encoding="utf-8"))
            got = norm(compute(q["id"], api))
            ok = got == norm(want["value"])
            bad += not ok
            print(f"{q['id']} [{state}] {'일치' if ok else '불일치'}"
                  + ("" if ok else f"\n  SQL: {want['value']}\n  API: {got}"))  # fmt: skip
    states.prepare("initial", post)
    print(f"\n{len(qs) - bad}/{len(qs)} 일치")
    if bad:
        sys.exit(1)


if __name__ == "__main__":
    main()
