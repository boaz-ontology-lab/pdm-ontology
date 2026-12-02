"""문항의 state(시나리오)를 준비한다. eval/questions.yaml 머리 주석의 시나리오와 같다.

ops를 비우고(make reset과 같은 TRUNCATE), 정해진 액션을 액션 API로 실행한다. 액션은 가상 시계
시각(2016-01-01 06:00)에 일어나므로 교체 기록의 시각도 그 시각이다. 실행마다 처음부터 준비해서
앞 실행(GOV4의 쓰기 시도 포함)이 다음 실행에 남지 않게 한다.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app import db  # noqa: E402
from scripts.demo_up import OPS_TABLES  # noqa: E402

# (사용자, 액션, 입력). "$wo:<이름>"은 앞에서 만든 작업지시 번호로 바꾼다
SCENARIOS: dict[str, list[tuple[str, str, dict[str, Any]]]] = {
    "initial": [],
    "m17_wo_created": [
        ("mgr1", "createWorkOrder", {"machineId": 17, "comp": "comp2", "type": "CORRECTIVE",
                                     "assigneeId": "mech1", "$as": "m17"}),
    ],
    "m88_comp2_done": [
        ("mgr1", "createWorkOrder", {"machineId": 88, "comp": "comp2", "type": "CORRECTIVE",
                                     "assigneeId": "mech1", "$as": "c2"}),
        ("mgr1", "createWorkOrder", {"machineId": 88, "comp": "comp4", "type": "CORRECTIVE",
                                     "assigneeId": "mech2", "$as": "c4"}),
        ("mech1", "completeReplacement", {"workOrderId": "$wo:c2"}),
    ],
}  # fmt: skip
SCENARIOS["m17_replaced"] = SCENARIOS["m17_wo_created"] + [
    ("mech1", "completeReplacement", {"workOrderId": "$wo:m17"})
]
SCENARIOS["m88_all_done"] = SCENARIOS["m88_comp2_done"] + [
    ("mech2", "completeReplacement", {"workOrderId": "$wo:c4"})
]

# (user, method, path, body) -> (HTTP 상태, JSON). ontology_tool.http_transport와 같은 모양
Post = Callable[[str, str, dict[str, Any]], tuple[int, Any]]


def clear_ops() -> None:
    with db.connect() as conn:
        conn.execute(f"TRUNCATE {', '.join(OPS_TABLES)} RESTART IDENTITY")


def prepare(state: str, post: Post, clear: Callable[[], None] = clear_ops) -> None:
    """ops를 비우고 시나리오의 액션을 차례로 실행한다. 하나라도 실패하면 멈춘다."""
    if state not in SCENARIOS:
        raise ValueError(f"모르는 state: {state} ({', '.join(SCENARIOS)})")
    clear()
    made: dict[str, Any] = {}
    for user, action, raw in SCENARIOS[state]:
        name = raw.get("$as")
        body = {k: _resolve(v, made) for k, v in raw.items() if k != "$as"}
        status, res = post(user, f"/actions/{action}", body)
        if status >= 300:
            raise RuntimeError(f"{state} 준비 실패: {user} {action} {body} → {status} {res}")
        if name:
            made[name] = res["created"][0]["id"]


def _resolve(value: Any, made: dict[str, Any]) -> Any:
    if isinstance(value, str) and value.startswith("$wo:"):
        return made[value[4:]]
    return value
