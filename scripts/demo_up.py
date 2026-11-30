"""데모를 처음부터 한 번에 띄운다 (D9 원클릭 실행).

    uv run python scripts/demo_up.py           # 또는 make demo
    uv run python scripts/demo_up.py --no-om   # OpenMetadata 없이 (Postgres, 적재, 서버만)
    uv run python scripts/demo_up.py --reset   # 또는 make reset. ops만 비운다

순서: docker compose up → Postgres 대기 → data/load.py → OpenMetadata 대기
→ 수집, 설명·소유자·용어집, 정책 태그 push → API 서버(http://localhost:8000/demo). Ctrl+C로 끈다.
OpenMetadata를 처음 띄우면 준비에 5분쯤 걸린다. 다시 실행해도 된다(적재는 매번 처음 상태로 만든다).
"""

import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.db import connect  # noqa: E402

COMPOSE = ["docker", "compose", "-f", str(ROOT / "infra" / "docker-compose.yml"), "up", "-d"]
OM_HEALTH = "http://localhost:8585/api/v1/system/version"
RAW_CSV = ROOT / "data" / "raw" / "PdM_telemetry.csv"
OPS_TABLES = (
    "ops.audit_log",
    "ops.maintenance_log",
    "ops.work_orders",
    "ops.inspection_requests",
    "ops.machine_state",
)


def step(title: str, *cmd: str) -> None:
    print(f"\n== {title}", flush=True)
    if cmd and subprocess.run(cmd, cwd=ROOT).returncode != 0:
        sys.exit(f"{title}에서 멈췄다. 위의 오류를 보고 고친 뒤 다시 실행한다")


def wait(title: str, ready, seconds: int) -> None:
    print(f"\n== {title} 기다리는 중", end="", flush=True)
    deadline = time.monotonic() + seconds
    while not ready():
        if time.monotonic() > deadline:
            sys.exit(f"\n{title}이 {seconds}초 안에 뜨지 않았다. docker compose ps로 상태를 본다")
        print(".", end="", flush=True)
        time.sleep(5)
    print(" 준비됨", flush=True)


def postgres_ready() -> bool:
    try:
        connect().close()
        return True
    except Exception:
        return False


def om_ready() -> bool:
    try:
        with urllib.request.urlopen(OM_HEALTH, timeout=5):
            return True
    except Exception:
        return False


def reset() -> None:
    """ops를 비운다. 원본과 합성 데이터는 그대로다 (결정 6). 데모 초기화는 이 함수 하나로 한다.

    TRUNCATE는 감사 로그 트리거(UPDATE, DELETE만 막는다)에 걸리지 않는다.
    RESTART IDENTITY로 maintenance_log는 원본 뒤 3287부터 다시 붙는다.
    """
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT to_regclass('ops.audit_log') IS NOT NULL")
        if not cur.fetchone()[0]:
            sys.exit(
                "ops 테이블이 없다. 적재하지 않았거나 예전 스키마로 적재한 DB다.\n"
                "`uv run python data/load.py`로 다시 적재한다. 적재하면 ops도 빈 상태로 만들어진다"
            )
        counts = {}
        for table in OPS_TABLES:
            cur.execute(f"SELECT count(*) FROM {table}")
            counts[table] = cur.fetchone()[0]
        cur.execute(f"TRUNCATE {', '.join(OPS_TABLES)} RESTART IDENTITY")
    for table, n in counts.items():
        print(f"  {table}: {n}행 삭제")
    print("ops를 비웠다. 설비 17과 88은 다시 DOWN이다")


def main() -> None:
    if "--reset" in sys.argv[1:]:
        reset()
        return
    with_om = "--no-om" not in sys.argv[1:]
    if not RAW_CSV.exists():
        sys.exit(f"{RAW_CSV.relative_to(ROOT)}이 없다. 원본 zip을 data/raw/ 바로 아래에 푼다")
    py = sys.executable
    step("컨테이너 실행", *COMPOSE, *([] if with_om else ["postgres"]))
    wait("Postgres", postgres_ready, 120)
    step("적재 (data/load.py)", py, "data/load.py")
    if with_om:
        wait("OpenMetadata", om_ready, 900)
        step("OpenMetadata 수집", py, "scripts/om_ingest.py")
        step("설명, 소유자, 용어집", py, "scripts/om_catalog.py")
        step("정책 태그 push", py, "scripts/sync_policy_tags.py", "--push")
    print("\n== API 서버: http://localhost:8000/demo (화면), http://localhost:8000/docs (API)")
    if with_om:
        print("   OpenMetadata: http://localhost:8585")
    print("   끄려면 Ctrl+C. 데모를 처음 상태로 되돌리려면 make reset", flush=True)
    serve = [py, "-m", "uvicorn", "app.main:create_server", "--factory"]
    try:
        subprocess.run(serve, cwd=ROOT)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
