"""make reset이 ops 테이블을 빠짐없이 비우는지 본다. ops 테이블이 늘면 여기서 걸린다."""

import re
from pathlib import Path

from demo_up import OPS_TABLES

OPS_SQL = Path(__file__).resolve().parent.parent / "db" / "05_ops.sql"


def test_reset_covers_every_ops_table():
    created = re.findall(r"CREATE TABLE (ops\.\w+)", OPS_SQL.read_text(encoding="utf-8"))
    assert sorted(OPS_TABLES) == sorted(created)
