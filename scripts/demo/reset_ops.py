"""데모를 다시 하기 전에 ops 테이블을 비운다 (결정 6). 원본과 합성 데이터는 그대로다.

감사 로그도 비운다. 감사 로그 트리거는 UPDATE, DELETE만 막고 TRUNCATE는 막지 않는다(db/05_ops.sql).
서버는 띄워 둔 채로 실행해도 된다.

    uv run python scripts/demo/reset_ops.py [--yes]
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app.db import connect  # noqa: E402

TABLES = (
    "ops.audit_log",
    "ops.maintenance_log",
    "ops.work_orders",
    "ops.inspection_requests",
    "ops.machine_state",
)


def main() -> None:
    if sys.stdout.isatty() and "--yes" not in sys.argv:
        answer = input(f"{', '.join(TABLES)}를 비웁니다. 계속할까요? [y/N] ")
        if answer.strip().lower() != "y":
            sys.exit("취소했습니다")
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT to_regclass('ops.audit_log') IS NOT NULL")
        if not cur.fetchone()[0]:
            sys.exit(
                "ops 테이블이 없습니다. 적재하지 않았거나 예전 스키마로 적재한 DB입니다.\n"
                "`uv run python data/load.py`로 다시 적재하세요.\n"
                "적재하면 ops도 빈 상태로 만들어져서 이 스크립트를 돌릴 필요가 없습니다."
            )
        counts = {}
        for table in TABLES:
            cur.execute(f"SELECT count(*) FROM {table}")
            counts[table] = cur.fetchone()[0]
        cur.execute(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY")
    for table, n in counts.items():
        print(f"  {table}: {n}행 삭제")
    print("ops를 비웠습니다. 설비 17과 88은 다시 DOWN이다")


if __name__ == "__main__":
    main()
