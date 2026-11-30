"""데모 2. 액션 거버넌스: 같은 요청, 다른 결과.

설비 17(2015-11-27 comp2 고장이 미해결, 결정 14)의 재가동을 역할과 상태를 바꿔 가며 요청한다.

    현장 작업자 재가동      → 403 ROLE_NOT_ALLOWED  (권한)
    관리자 재가동           → 409 UNRESOLVED_FAILURE (미해결 고장)
    관리자 작업지시 생성     → 201  DOWN → MAINTENANCE
    다른 정비사 교체 완료    → 403 NOT_ASSIGNEE       (담당자만)
    담당 정비사 교체 완료    → 201  MAINTENANCE → READY
    관리자 재가동           → 200  READY → RUNNING
    감사 로그              → 거부와 성공이 모두 남아 있다

ops를 비운 상태(설비 17이 DOWN)에서 시작한다. 다시 하려면 make reset을 먼저 실행한다.

    uv run python scripts/demo/demo2_governance.py [--pause]
"""

from __future__ import annotations

import sys

from _client import (
    changes,
    check,
    finish,
    get,
    machine,
    note,
    outcome,
    post,
    request,
    scene,
    title,
)

MACHINE = 17


def act(action: str, user: str, body: dict):
    request("POST", f"/actions/{action}", user, body)
    res = post(f"/actions/{action}", user, body)
    outcome(res)
    if res.status < 400:
        changes(res)
    return res


def main() -> None:
    title(f"데모 2. 같은 재가동 요청, 다른 결과 (설비 {MACHINE})")

    status = machine(MACHINE)["derived"]["status"]
    if status != "DOWN":
        sys.exit(
            f"설비 {MACHINE}이 {status}입니다. DOWN에서 시작해야 합니다. "
            "`make reset`(make가 없으면 `uv run python scripts/demo_up.py --reset`)으로 "
            "ops를 비운 뒤 다시 실행하세요."
        )
    before = max((r["actionId"] for r in get("/audit", "mgr1")["items"]), default=0)

    scene("지금 설비 상태와 미해결 고장")
    failures = get(f"/objects/Machine/{MACHINE}/links/hasFailures", "mgr1", isResolved="false")
    for f in failures["items"]:
        p = f["properties"]
        print(f"  설비 {MACHINE}: DOWN, 미해결 고장 {f['id']} ({p['comp']}, {p['datetime']})")
    failure = failures["items"][0]

    scene("① 현장 작업자(fw1)가 재가동 → 권한 단계에서 거부")
    res = act("restartMachine", "fw1", {"machineId": MACHINE})
    check((res.status, res["reasonCode"]) == (403, "ROLE_NOT_ALLOWED"), "403 ROLE_NOT_ALLOWED")

    scene("② 관리자(mgr1)가 재가동 → 권한은 통과, 사전조건(미해결 고장)에서 거부")
    res = act("restartMachine", "mgr1", {"machineId": MACHINE})
    check((res.status, res["reasonCode"]) == (409, "UNRESOLVED_FAILURE"), "409 UNRESOLVED_FAILURE")
    for v in res["violations"]:
        for f in v["detail"].get("failures", []):
            note(f"막은 근거: 고장 {f['failureId']} ({f['comp']}, {f['datetime']})")

    scene("③ 관리자가 고장 부품 작업지시를 만들고 정비사 mech1에게 맡긴다")
    body = {
        "machineId": MACHINE,
        "comp": failure["properties"]["comp"],
        "type": "CORRECTIVE",
        "assigneeId": "mech1",
        "failureId": failure["id"],
    }
    res = act("createWorkOrder", "mgr1", body)
    check(res.status == 201, "201 작업지시 생성, 설비는 MAINTENANCE")
    work_order = res["created"][0]["id"]

    scene("④ 담당이 아닌 정비사(mech2)가 교체 완료 → 담당자만 할 수 있다")
    res = act("completeReplacement", "mech2", {"workOrderId": work_order})
    check((res.status, res["reasonCode"]) == (403, "NOT_ASSIGNEE"), "403 NOT_ASSIGNEE")

    scene("⑤ 담당 정비사(mech1)가 교체 완료 → 교체 기록이 생기고 고장이 해결된다")
    res = act("completeReplacement", "mech1", {"workOrderId": work_order})
    check(res.status == 201, "201 교체 완료, 고장 해결, 설비는 READY")

    scene("⑥ 관리자가 다시 재가동 → 이번엔 허용")
    res = act("restartMachine", "mgr1", {"machineId": MACHINE})
    check(res.status == 200, "200 재가동")
    check(machine(MACHINE)["derived"]["status"] == "RUNNING", "설비 17은 RUNNING")

    scene("⑦ 감사 로그: 거부도 성공도 모두 남는다 (GET /audit)")
    audit = get("/audit", "mgr1")
    rows = [r for r in audit["items"] if r["actionId"] > before]
    for r in rows:
        target = f"{r['target']['type']} {r['target']['id']}" if r["target"] else "-"
        reason = r["reasonCode"] or ""
        print(
            f"  #{r['actionId']:<4} {r['action']:20} {r['actor']['userId']:6} "
            f"{target:14} {r['result']:8} {reason}"
        )
    check(len(rows) == 6, "이번 데모의 호출 6건이 모두 감사 로그에 있다")
    check(
        [r["result"] for r in rows]
        == ["DENIED", "DENIED", "ALLOWED", "DENIED", "ALLOWED", "ALLOWED"],
        "거부 3건, 허용 3건",
    )
    note("감사 로그는 추가만 된다. 수정, 삭제는 DB 트리거가 막는다")

    finish()


if __name__ == "__main__":
    main()
