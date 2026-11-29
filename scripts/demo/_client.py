"""데모 스크립트가 같이 쓰는 API 호출과 출력. 표준 라이브러리만 쓴다.

서버 주소는 환경 변수 PDM_API(기본 http://localhost:8000)를 따른다. 서버는 `make serve`로 띄운다.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

BASE = os.environ.get("PDM_API", "http://localhost:8000").rstrip("/")
PAUSE = "--pause" in sys.argv  # 발표 때 장면마다 Enter를 기다린다

# Windows 콘솔에서도 한글이 깨지지 않게 한다
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BOLD, DIM, GREEN, RED, YELLOW, RESET = (
    "\033[1m",
    "\033[2m",
    "\033[32m",
    "\033[31m",
    "\033[33m",
    "\033[0m",
)
if not sys.stdout.isatty() or os.environ.get("NO_COLOR"):
    BOLD = DIM = GREEN = RED = YELLOW = RESET = ""


class Response:
    def __init__(self, status: int, body: Any) -> None:
        self.status = status
        self.body = body

    def __getitem__(self, key: str) -> Any:
        return self.body[key]


def call(method: str, path: str, user: str, body: dict | None = None, **params: Any) -> Response:
    """API를 부르고 상태 코드와 JSON 본문을 돌려준다. 4xx도 예외 없이 돌려준다."""
    query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    url = f"{BASE}{path}" + (f"?{query}" if query else "")
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers={"X-User-Id": user})
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            return Response(res.status, json.loads(res.read() or b"null"))
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return Response(e.code, json.loads(raw))
        except ValueError:
            return Response(e.code, raw.decode(errors="replace"))
    except urllib.error.URLError as e:
        sys.exit(
            f"서버에 붙을 수 없습니다 ({BASE}): {e.reason}\n먼저 `make serve`로 서버를 띄우세요."
        )


def get(path: str, user: str, **params: Any) -> Response:
    return call("GET", path, user, **params)


def post(path: str, user: str, body: dict) -> Response:
    return call("POST", path, user, body)


# ---- 출력 -------------------------------------------------------------------


def title(text: str) -> None:
    print(f"\n{BOLD}{'=' * 70}\n{text}\n{'=' * 70}{RESET}")


def scene(text: str) -> None:
    if PAUSE:
        input(f"\n{DIM}[Enter] 다음 장면{RESET}")
    print(f"\n{BOLD}▶ {text}{RESET}")


def request(method: str, path: str, user: str, body: dict | None = None) -> None:
    line = f"  {DIM}{method} {path}  (X-User-Id: {user})"
    if body is not None:
        line += f"\n  {json.dumps(body, ensure_ascii=False)}"
    print(line + RESET)


def outcome(res: Response) -> None:
    """상태 코드와 결과 한 줄. 거부와 오류는 사유 코드와 메시지를 같이 보인다."""
    ok = res.status < 400
    color = GREEN if ok else (YELLOW if res.status in (403, 409) else RED)
    body = res.body if isinstance(res.body, dict) else {}
    if ok:
        line = f"{res.status} {body.get('result', 'OK')}"
    else:
        line = f"{res.status} {body.get('result')} {body.get('stage')} {body.get('reasonCode')}"
        if body.get("message"):
            line += f": {body['message']}"
    if body.get("actionId") is not None:
        line += f"  (감사 로그 #{body['actionId']})"
    print(f"  {color}{line}{RESET}")


def changes(res: Response) -> None:
    for c in res.body.get("changes", []):
        print(f"    {c['type']} {c['id']}.{c['field']}: {c['before']} → {c['after']}")
    for c in res.body.get("created", []):
        rest = {k: v for k, v in c.items() if k not in ("type", "id")}
        # created의 "type"은 WorkOrder의 type 속성(CORRECTIVE 등)에 덮일 수 있다.
        # 그래서 primary key로 이름을 정한다
        name = PK_TYPES.get(next(iter(rest), ""), c["type"])
        print(f"    + {name} {c['id']} {json.dumps(rest, ensure_ascii=False, default=str)}")


PK_TYPES = {
    "workOrderId": "WorkOrder",
    "maintId": "Maintenance",
    "inspectionRequestId": "InspectionRequest",
}


def note(text: str) -> None:
    print(f"  {DIM}{text}{RESET}")


def check(cond: bool, text: str) -> None:
    """데모에서 기대한 결과인지 표시한다. 어긋나면 끝에 실패로 끝난다."""
    print(f"  {GREEN + '✓' if cond else RED + '✗'} {text}{RESET}")
    if not cond:
        FAILED.append(text)


FAILED: list[str] = []


def finish() -> None:
    if FAILED:
        print(f"\n{RED}기대와 다른 결과 {len(FAILED)}건:{RESET}")
        for text in FAILED:
            print(f"  - {text}")
        sys.exit(1)
    print(f"\n{GREEN}데모 완료: 기대한 결과 모두 확인{RESET}")


def machine(machine_id: int, user: str = "mgr1") -> dict:
    res = get(f"/objects/Machine/{machine_id}", user)
    if res.status != 200:
        sys.exit(f"설비 {machine_id}를 읽지 못했습니다: {res.status} {res.body}")
    return res.body
