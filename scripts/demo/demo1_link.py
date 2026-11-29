"""데모 1. 링크 탐색: 흩어진 데이터를 하나의 질문으로.

질문: "최근 7일간 에러가 3건 이상이고, 부품 교체 후 90일이 지난 설비는?"

1) 테이블을 직접 조인한 SQL로 풀고 (DB에 바로 실행)
2) 온톨로지 API 한 번으로 푼다 (파생 속성 errorCount7d, riskReasons, riskLevel)
3) 두 답이 같은지 확인하고, API가 실제로 만든 SQL을 explain으로 보여 준다

    uv run python scripts/demo/demo1_link.py [--pause] [--now 2016-01-01T06:00:00]
"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

from _client import BOLD, RESET, check, finish, get, note, request, scene, title

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app.db import connect  # noqa: E402

# 기준 시각 (결정 7). 가상 시계를 옮겼다면 --now로 같은 시각을 준다
NOW = datetime.fromisoformat(
    sys.argv[sys.argv.index("--now") + 1] if "--now" in sys.argv else "2016-01-01T06:00:00"
)

# 온톨로지 없이 푼다면: 원본 교체 기록에서 데모용 숨김 기록을 빼고, 액션이 남긴 교체 기록을
# 합치고, 에러와 설비를 조인해야 한다. 이 규칙들을 쿼리를 쓰는 사람이 모두 알아야 한다
HAND_SQL = """
WITH maintenance AS (                       -- ① 교체 기록 = 원본 - 숨김 + 액션 기록
    SELECT m.machine_id, m.comp, m.datetime
    FROM raw.maintenance m
    WHERE NOT EXISTS (SELECT 1 FROM ref.hidden_maintenance h WHERE h.maint_id = m.maint_id)
    UNION ALL
    SELECT l.machine_id, l.comp, l.datetime FROM ops.maintenance_log l
),
last_replaced AS (                          -- ② 설비, 부품별 마지막 교체
    SELECT machine_id, comp, max(datetime) AS last_at
    FROM maintenance WHERE datetime <= %(now)s
    GROUP BY machine_id, comp
),
errors_7d AS (                              -- ③ 최근 7일 에러 (now - 7일 < datetime <= now)
    SELECT machine_id, count(*) AS n
    FROM raw.errors
    WHERE datetime > %(now)s - interval '7 days' AND datetime <= %(now)s
    GROUP BY machine_id
)
SELECT m.machine_id, m.model, e.n AS errors_7d,
       string_agg(r.comp || ' ' || extract(day FROM %(now)s - r.last_at)::int || '일', ', '
                  ORDER BY r.comp) AS over_90_days
FROM raw.machines m                         -- ④ 설비
JOIN errors_7d e ON e.machine_id = m.machine_id
JOIN last_replaced r ON r.machine_id = m.machine_id
WHERE e.n >= 3 AND %(now)s - r.last_at > interval '90 days'
GROUP BY m.machine_id, m.model, e.n
ORDER BY e.n DESC, m.machine_id
"""

API_PARAMS = {"errorCount7d__gte": 3, "sort": "-errorCount7d", "limit": 500}


def over_90(item: dict) -> list[str]:
    return [
        f"{r['comp']} {r['days']}일"
        for r in item["derived"]["riskReasons"]
        if r["rule"] == "REPLACED_OVER_90_DAYS"
    ]


def main() -> None:
    title('데모 1. "최근 7일 에러 3건 이상 + 부품 교체 후 90일이 지난 설비는?"')

    scene("① 온톨로지 없이: 테이블 4개(설비, 에러, 원본 교체, 액션 교체)와 숨김 규칙을 직접 조인")
    print(f"{HAND_SQL.strip()}\n")
    with connect() as conn, conn.cursor() as cur:
        cur.execute(HAND_SQL, {"now": NOW})
        sql_rows = cur.fetchall()
    print(f"  {'설비':>4}  {'모델':7} {'7일 에러':>6}  90일 넘은 부품")
    for machine_id, model, n, over in sql_rows:
        print(f"  {machine_id:>4}  {model:7} {n:>6}  {over}")
    note(f"{len(sql_rows)}대")

    scene("② 온톨로지로: 설비 객체를 파생 속성으로 거른다. 요청 한 줄")
    query = "&".join(f"{k}={v}" for k, v in API_PARAMS.items())
    request("GET", f"/objects/Machine?{query}", "mgr1")
    res = get("/objects/Machine", "mgr1", **API_PARAMS)
    items = [m for m in res["items"] if over_90(m)]
    print(
        f"  {'설비':>4}  {'모델':7} {'7일 에러':>6}  {'riskLevel':9}  {'status':11} 90일 넘은 부품"
    )
    for m in items:
        d = m["derived"]
        print(
            f"  {m['id']:>4}  {m['properties']['model']:7} {d['errorCount7d']:>6}  "
            f"{d['riskLevel']:9}  {d['status']:11} {', '.join(over_90(m))}"
        )
    note(
        f"errorCount7d >= 3인 설비 {res['total']}대 중, riskReasons에 REPLACED_OVER_90_DAYS가 있는 "
        f"{len(items)}대. riskLevel은 같은 근거로 계산한 위험도다"
    )

    scene("③ 두 답 비교")
    sql_ids = [r[0] for r in sql_rows]
    api_ids = [m["id"] for m in items]
    check(sql_ids == api_ids, f"직접 쓴 SQL과 API의 설비 목록이 같다: {api_ids}")
    check(
        [r[3] for r in sql_rows] == [", ".join(over_90(m)) for m in items],
        "90일 넘은 부품과 경과 일수도 같다",
    )

    scene(
        "④ API가 실제로 만든 SQL (explain=true). 숨김 규칙과 액션 기록은 core 뷰, 기준 시각은 엔진"
    )
    explain = get("/objects/Machine", "mgr1", **API_PARAMS, explain="true")["explain"]
    sql = explain["sql"]
    print(f"  {sql[:600]}{' ...' if len(sql) > 600 else ''}")
    note(f"엔진이 만든 SQL 길이 {len(sql):,}자. 사람이 쓰는 것은 위의 요청 한 줄이다")

    scene("⑤ 같은 질문을 벤더가 하면: 자기 회사 설비만 남는다 (정책은 엔진이 SQL에 넣는다)")
    vendor_ids = {}
    for user in ("venA", "venB"):
        request("GET", f"/objects/Machine?{query}", user)
        ven = get("/objects/Machine", user, **API_PARAMS, explain="true")
        vendor_ids[user] = [m["id"] for m in ven["items"] if over_90(m)]
        rule = ven["explain"]["policy"].get("rowFilter", [{}])[0].get("rule")
        print(f"  {user}가 보는 설비: {BOLD}{vendor_ids[user]}{RESET}  (적용된 정책: {rule})")
    check(
        sorted(vendor_ids["venA"] + vendor_ids["venB"]) == sorted(api_ids),
        "두 벤더의 답을 합치면 관리자 답과 같고, 서로 겹치지 않는다",
    )

    finish()


if __name__ == "__main__":
    main()
