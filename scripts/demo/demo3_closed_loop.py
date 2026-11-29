"""데모 3. 폐루프와 접근 제어.

[폐루프] 위험(riskLevel HIGH) 설비 조회 → 예방 정비 작업지시 → 교체 완료 → 다시 조회하면 빠짐
[접근 제어] 같은 조회를 벤더(venA)로 보내면 자사 모델 설비만 보이고, 공정 파라미터(센서)는 가려진다.
           다른 회사 설비는 조회도 액션도 "없는 설비"와 같은 404다
[태그, 선택] --tag-step: OpenMetadata에서 태그를 떼면 코드 수정 없이 벤더가 보는 것이 바뀐다

ops를 비운 상태에서 시작하는 것을 권장한다 (reset_ops.py).

    uv run python scripts/demo/demo3_closed_loop.py [--pause] [--machine 23] [--tag-step]
"""

from __future__ import annotations

import json
import sys

from _client import (
    BOLD,
    RESET,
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

NOW = "2016-01-01T06:00:00"  # 기준 시각 (결정 7). 교체 기록이 이 시각으로 남는다
DEMO_2 = {17, 88}  # 데모 2와 동시 고장 테스트 설비는 건드리지 않는다


def act(action: str, user: str, body: dict):
    request("POST", f"/actions/{action}", user, body)
    res = post(f"/actions/{action}", user, body)
    outcome(res)
    if res.status < 400:
        changes(res)
    return res


def recent_error_comps(m: dict) -> list[dict]:
    return [r for r in m["derived"]["riskReasons"] if r["rule"] == "RECENT_ERROR_NOT_REPLACED"]


def high_machines() -> list[dict]:
    return get("/objects/Machine", "mgr1", riskLevel="HIGH", limit=500)["items"]


def pick(candidates: list[dict]) -> dict:
    """작업지시 하나로 위험이 풀리는 설비: RUNNING, 위험 부품 하나, 에러가 기준 시각보다 앞."""
    if "--machine" in sys.argv:
        wanted = int(sys.argv[sys.argv.index("--machine") + 1])
        for m in candidates:
            if m["id"] == wanted:
                return m
        sys.exit(f"설비 {wanted}은 지금 HIGH가 아닙니다. HIGH: {[m['id'] for m in candidates]}")
    for m in candidates:
        reasons = recent_error_comps(m)
        if (
            m["id"] not in DEMO_2
            and m["derived"]["status"] == "RUNNING"
            and len({r["comp"] for r in reasons}) == 1
            and all(r["errorAt"] < NOW for r in reasons)
        ):
            return m
    sys.exit("작업지시 하나로 풀 수 있는 HIGH 설비가 없습니다. --machine으로 골라 주세요.")


def closed_loop() -> None:
    title("데모 3-1. 폐루프: 위험 설비 → 작업지시 → 교체 완료 → 위험 목록에서 빠짐")

    scene("① 위험(HIGH) 설비 조회: 최근 24시간 에러가 가리키는 부품을 아직 교체하지 않은 설비")
    request("GET", "/objects/Machine?riskLevel=HIGH", "mgr1")
    before = high_machines()
    for m in before:
        reasons = ", ".join(
            f"{r['errorType']}({r['errorAt'][11:16]}) → {r['comp']}" for r in recent_error_comps(m)
        )
        print(f"  설비 {m['id']:>3}  {m['derived']['status']:11} {reasons}")
    target = pick(before)
    machine_id = target["id"]
    comp = recent_error_comps(target)[0]["comp"]
    print(f"\n  → 설비 {BOLD}{machine_id}{RESET}의 {BOLD}{comp}{RESET}를 교체한다")

    scene(f"② 관리자가 {comp} 예방 정비(PREVENTIVE) 작업지시를 만든다")
    res = act(
        "createWorkOrder",
        "mgr1",
        {"machineId": machine_id, "comp": comp, "type": "PREVENTIVE", "assigneeId": "mech1"},
    )
    check(res.status == 201, "201 작업지시 생성, RUNNING → MAINTENANCE")
    work_order = res["created"][0]["id"]

    scene("③ 담당 정비사가 교체 완료")
    res = act("completeReplacement", "mech1", {"workOrderId": work_order})
    check(res.status == 201, "201 교체 완료, 교체 기록 생성")

    scene("④ 다시 위험 설비 조회: 교체 기록이 riskReasons를 바꿔 목록에서 빠진다")
    request("GET", "/objects/Machine?riskLevel=HIGH", "mgr1")
    after = high_machines()
    print(f"  전: {[m['id'] for m in before]}")
    print(f"  후: {[m['id'] for m in after]}")
    now = machine(machine_id)["derived"]
    check(machine_id not in {m["id"] for m in after}, f"설비 {machine_id}가 HIGH 목록에서 빠졌다")
    print(
        f"  설비 {machine_id}: riskLevel {target['derived']['riskLevel']} → {now['riskLevel']}, "
        f"{comp} 마지막 교체 {target['derived']['lastReplacedAt'][comp]} → "
        f"{now['lastReplacedAt'][comp]}"
    )
    note("액션은 ops.maintenance_log에 한 행을 더했을 뿐이다. 위험도는 조회할 때 다시 계산된다")

    scene("⑤ 관리자가 재가동해 루프를 닫는다 (READY → RUNNING)")
    res = act("restartMachine", "mgr1", {"machineId": machine_id})
    check(res.status == 200, "200 재가동")


def access_control() -> None:
    title("데모 3-2. 접근 제어: 같은 조회, 역할마다 다른 결과")

    scene("① 설비 목록: 관리자와 벤더 A(model1, model2 납품)")
    for user in ("mgr1", "venA"):
        request("GET", "/objects/Machine", user)
        res = get("/objects/Machine", user, limit=500)
        models = sorted({m["properties"]["model"] for m in res["items"]})
        print(f"  {user}: {res['total']}대, 모델 {models}")
    ven = get("/objects/Machine", "venA", limit=500)
    check(
        {m["properties"]["model"] for m in ven["items"]} <= {"model1", "model2"},
        "venA에게는 자사 모델 설비만 보인다",
    )
    own_ids = [m["id"] for m in ven["items"]]
    own = 17 if 17 in own_ids else own_ids[0]
    others = [
        m["id"] for m in get("/objects/Machine", "mgr1", limit=500)["items"]
        if m["properties"]["vendorId"] != 1
    ]  # fmt: skip
    other = 88 if 88 in others else others[0]

    scene(f"② venA가 다른 회사 설비 {other}을 조회 → 없는 설비(999)와 같은 404")
    for machine_id in (other, 999):
        request("GET", f"/objects/Machine/{machine_id}", "venA")
        res = get(f"/objects/Machine/{machine_id}", "venA")
        outcome(res)
    hidden = json.dumps(get(f"/objects/Machine/{other}", "venA").body, ensure_ascii=False)
    missing = json.dumps(get("/objects/Machine/999", "venA").body, ensure_ascii=False)
    check(
        hidden.replace(str(other), "999") == missing,
        "번호만 빼면 응답 본문이 같다. 설비가 있다는 사실도 새지 않는다",
    )

    scene(f"③ venA가 다른 회사 설비 {other}을 재가동 → 액션도 같은 정책으로 404")
    res = act("restartMachine", "venA", {"machineId": other})
    check(
        (res.status, res["reasonCode"]) == (404, "NOT_FOUND"),
        "404 NOT_FOUND (감사 로그에는 남는다)",
    )

    scene(f"④ 자사 설비 {own}의 센서 시계열: 관리자는 값이, 벤더는 공정 파라미터가 가려져 보인다")
    path = f"/objects/Machine/{own}/sensorReadings"
    for user in ("mgr1", "venA"):
        request("GET", path, user)
        res = get(path, user)
        row = res["items"][-1]
        values = ", ".join(f"{k}={row[k]}" for k in ("volt", "rotate", "pressure", "vibration"))
        print(f"  {user}: {row['datetime']}  {values}  masked={res['masked']}")
    masked = get(path, "venA")
    check(
        all(row["volt"] is None for row in masked["items"]) and bool(masked["masked"]),
        "venA에게는 volt, rotate, pressure, vibration이 null이고 masked에 이름이 있다",
    )

    scene("⑤ 어떤 정책이 걸렸나 (explain=true)")
    policy = get(path, "venA", explain="true")["explain"]["policy"]
    for r in policy.get("rowFilter", []):
        print(f"  행 필터 {r['rule']}: {r['description']}")
    print(f"  가린 컬럼: {policy.get('maskedColumns')}")
    note("규칙은 ontology/policies.yaml, 대상 테이블과 컬럼은 OpenMetadata 태그 스냅샷이다")


def tag_step() -> None:
    title("데모 3-3. 카탈로그 태그를 바꾸면 결과가 바뀐다 (코드 수정 없음)")
    machines = get("/objects/Machine", "mgr1", limit=500)["items"]
    other_vendor = {m["id"] for m in machines if m["properties"]["vendorId"] != 1}
    errors = get("/objects/ErrorEvent", "mgr1", sort="-datetime", limit=500)["items"]
    error = next((e for e in errors if e["properties"]["machineId"] in other_vendor), None)
    if error is None:
        print("  다른 회사 설비의 에러가 없어 이 장면을 건너뜁니다")
        return
    error_id, machine_id = error["id"], error["properties"]["machineId"]

    def show(label: str) -> int:
        total = get("/objects/ErrorEvent", "venA")["total"]
        status = get(f"/objects/ErrorEvent/{error_id}", "venA").status
        print(
            f"  {label}: venA가 보는 에러 {total}건, "
            f"다른 회사 설비 {machine_id}의 에러 {error_id} 조회 → {status}"
        )
        return status

    scene("① 지금: raw.errors에 VendorScoped 태그가 붙어 있다")
    check(show("태그 있음") == 404, "다른 회사 설비의 에러는 404")

    print(
        "\n  OpenMetadata(http://localhost:8585)에서 pdm.raw.errors의\n"
        "  PdmPolicy.VendorScoped 태그를 뗀 뒤 `make om-tags`로 스냅샷을 받고,\n"
        "  서버를 다시 띄우세요(정책은 서버를 띄울 때 읽는다)."
    )
    input("  다 했으면 Enter ")
    scene("② 태그를 뗀 뒤")
    check(show("태그 없음") == 200, "벤더 필터가 풀려 다른 회사 설비의 에러가 보인다")

    print("\n  태그를 다시 붙이고 `make om-tags`, 서버를 다시 띄우세요.")
    input("  다 했으면 Enter ")
    scene("③ 태그를 다시 붙인 뒤")
    check(show("태그 다시 붙임") == 404, "다시 404")


def main() -> None:
    closed_loop()
    access_control()
    if "--tag-step" in sys.argv:
        tag_step()
    finish()


if __name__ == "__main__":
    main()
