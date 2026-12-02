"""S1, S2의 SQL 도구와 모델 입력 문서 (docs/evaluation-plan.md "비교군").

- 읽기 전용 계정 pdm_eval_ro: raw, ref, ops의 평가 대상 테이블만 SELECT. 교체 기록은 숨김 규칙을
  적용한 eval_raw.maintenance로만 본다(원본 raw.maintenance와 ref.hidden_maintenance는 못 본다).
  core 뷰와 감사 로그도 못 본다. 쓰기는 default_transaction_read_only로 막는다.
- S1 입력: 그 계정이 보는 테이블의 DDL (information_schema에서 만든다)
- S2 입력: S1 + 온톨로지 업무 설명과 객체 속성 ↔ 테이블 컬럼 대응표.
  objects.yaml, links.yaml에서 만든다.
  파생 속성의 sql 식은 넣지 않는다

계정과 뷰는 data/load.py로 다시 적재하면 지워진다. 적재 뒤 한 번 만든다:

    uv run python eval/runners/sql_tool.py --setup
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import psycopg
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app import db  # noqa: E402

ROLE, PASSWORD = "pdm_eval_ro", "pdm_eval_ro"
SCHEMAS = ("raw", "ref", "ops", "eval_raw")
HIDDEN = ("raw.maintenance", "ref.hidden_maintenance", "ops.audit_log")  # S1, S2가 못 보는 테이블
MAX_ROWS = 200  # 모델에 돌려주는 최대 행 수. 넘으면 앞부분과 전체 행 수를 준다

SETUP_SQL = f"""
CREATE SCHEMA IF NOT EXISTS eval_raw;
CREATE OR REPLACE VIEW eval_raw.maintenance AS
SELECT m.maint_id, m.datetime, m.machine_id, m.comp
FROM raw.maintenance m
WHERE NOT EXISTS (SELECT 1 FROM ref.hidden_maintenance h WHERE h.maint_id = m.maint_id);
COMMENT ON VIEW eval_raw.maintenance IS '원본 교체 기록 (데모용으로 숨긴 3건 제외)';
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{ROLE}') THEN
    CREATE ROLE {ROLE} LOGIN PASSWORD '{PASSWORD}';
  END IF;
END $$;
ALTER ROLE {ROLE} SET default_transaction_read_only = on;
ALTER ROLE {ROLE} SET statement_timeout = '30s';
GRANT USAGE ON SCHEMA {", ".join(SCHEMAS)} TO {ROLE};
GRANT SELECT ON ALL TABLES IN SCHEMA {", ".join(SCHEMAS)} TO {ROLE};
REVOKE SELECT ON {", ".join(HIDDEN)} FROM {ROLE};
"""


def setup() -> None:
    """읽기 전용 계정과 eval_raw.maintenance 뷰를 만든다. 여러 번 돌려도 된다."""
    with db.connect() as conn:
        conn.execute(SETUP_SQL)
    print(f"{ROLE} 계정과 eval_raw.maintenance를 만들었다")


def connect_ro() -> psycopg.Connection:
    s = db.settings()
    return psycopg.connect(
        host=s["POSTGRES_HOST"], port=s["POSTGRES_PORT"], dbname=s["POSTGRES_DB"],
        user=ROLE, password=PASSWORD, autocommit=True,
    )  # fmt: skip


class SqlTool:
    """query_sql 도구 하나. 호출 기록(log)은 OntologyTools.log와 같은 모양이다."""

    def __init__(self, conn: psycopg.Connection | None = None) -> None:
        self.conn = conn or connect_ro()
        self.log: list[dict[str, Any]] = []

    tools = [
        {
            "type": "function",
            "function": {
                "name": "query_sql",
                "description": "PostgreSQL에 읽기 전용 SELECT 문 하나를 실행하고 결과 행을 받는다.",
                "parameters": {
                    "type": "object",
                    "properties": {"query": {"type": "string", "description": "SELECT 문 하나"}},
                    "required": ["query"],
                    "additionalProperties": False,
                },
            },
        }
    ]

    def call(self, name: str, arguments: Any) -> str:
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments or "{}")
            except ValueError:
                arguments = {"query": arguments}
        entry: dict[str, Any] = {"tool": name, "args": arguments}
        self.log.append(entry)
        query = (arguments or {}).get("query") if isinstance(arguments, dict) else None
        if name != "query_sql" or not query:
            entry.update(status=None, error="TOOL_INPUT")
            return _dumps({"error": "query_sql(query)만 쓸 수 있다. query는 SELECT 문 하나"})
        try:
            with self.conn.cursor() as cur:
                cur.execute(query)
                if cur.description is None:
                    entry.update(status=200, rows=0)
                    return _dumps({"rows": [], "total": 0})
                columns = [c.name for c in cur.description]
                rows = cur.fetchmany(MAX_ROWS + 1)
                more = len(rows) > MAX_ROWS
                total = len(rows) if not more else len(rows) + len(cur.fetchall())
        except psycopg.Error as e:
            message = (e.diag.message_primary if e.diag else None) or str(e).splitlines()[0]
            entry.update(status=400, error=type(e).__name__, message=message)
            return _dumps({"error": message})
        entry.update(status=200, rows=total)
        result: dict[str, Any] = {"columns": columns, "rows": [list(r) for r in rows[:MAX_ROWS]]}
        result["total"] = total
        if more:
            result["note"] = f"앞 {MAX_ROWS}행만 보낸다. 집계하거나 조건을 좁혀 다시 조회한다"
        return _dumps(result)


def ddl(conn: psycopg.Connection | None = None) -> str:
    """읽기 전용 계정이 SELECT할 수 있는 테이블과 컬럼, 타입. S1의 입력이다."""
    own = conn is None
    conn = conn or connect_ro()
    try:
        rows = conn.execute(
            """
            SELECT c.table_schema, c.table_name, c.column_name, c.data_type,
                   obj_description(format('%%I.%%I', c.table_schema, c.table_name)::regclass)
            FROM information_schema.columns c
            WHERE c.table_schema = ANY(%s)
              AND has_table_privilege(format('%%I.%%I', c.table_schema, c.table_name), 'SELECT')
            ORDER BY c.table_schema, c.table_name, c.ordinal_position
            """,
            (list(SCHEMAS),),
        ).fetchall()
    finally:
        if own:
            conn.close()
    tables: dict[str, list[str]] = {}
    notes: dict[str, str] = {}
    for schema, table, column, kind, note in rows:
        tables.setdefault(f"{schema}.{table}", []).append(f"  {column} {kind}")
        if note:
            notes[f"{schema}.{table}"] = note
    parts = []
    for name, columns in tables.items():
        head = f"-- {notes[name]}\n" if name in notes else ""
        parts.append(f"{head}CREATE TABLE {name} (\n" + ",\n".join(columns) + "\n);")
    return "\n\n".join(parts)


# core 뷰를 S1, S2 계정에서 볼 수 있는 테이블로 옮긴 설명. db/10_core_views.sql과 같은 뜻이다
VIEW_NOTES = {
    "core.machine": (
        "raw.machines(machine_id, model, age) + raw.vendor_models(model → vendor_id) "
        "+ ops.machine_state(machine_id, last_restart_at, last_restart_by, "
        "last_restart_work_order_id, 액션으로 재가동한 설비만 행이 있다)"
    ),
    "core.maintenance": (
        "eval_raw.maintenance(원본, 숨긴 기록 제외, source = RAW) UNION ALL "
        "ops.maintenance_log(액션으로 만든 교체 기록, source = ACTION, work_order_id 있음)"
    ),
}


def ontology_doc(ontology: Path = ROOT / "ontology") -> str:
    """S2의 추가 입력: 객체 설명, 속성 ↔ 컬럼 대응표, 파생 속성 설명(식 없음), 링크 설명."""
    objects = yaml.safe_load((ontology / "objects.yaml").read_text(encoding="utf-8"))
    links = yaml.safe_load((ontology / "links.yaml").read_text(encoding="utf-8"))
    out = ["# 온톨로지 업무 설명과 테이블 대응표", ""]
    for name, obj in objects.items():
        source = obj["source"]
        table = VIEW_NOTES.get(source, source)
        out += [f"## {name}: {obj.get('description', '')}", f"테이블: {table}", ""]
        out += ["| 속성 | 컬럼 | 뜻 |", "|---|---|---|"]
        for prop, spec in obj.get("properties", {}).items():
            out.append(f"| {prop} | {spec.get('column', '')} | {spec.get('description', '')} |")
        if obj.get("derived"):
            out += ["", "파생 속성 (테이블에 없다. 뜻을 보고 SQL로 계산한다):"]
            out += [f"- {d}: {spec.get('description', '')}" for d, spec in obj["derived"].items()]
        for series, spec in (obj.get("timeseries") or {}).items():
            fields = ", ".join(
                f"{f}({s.get('description', '')})" for f, s in spec["fields"].items()
            )
            out += ["", f"시계열 {series}: {spec.get('description', '')}. 테이블 {spec['source']}, "
                    f"시각 {spec['time']['column']}, 값 {fields}"]  # fmt: skip
        out.append("")
    out += ["## 링크", ""]
    for name, link in links.items():
        if not isinstance(link, dict) or "from" not in link:
            continue
        rule = "; ".join(link.get("join") or [])
        if link.get("through"):
            rule = f"{link['through']['source']}를 거친다"
        if link.get("pick"):
            rule += f"; {link['pick']}"
        out.append(
            f"- {link['from']}.{name} → {link['to']}: {link.get('description', '')} ({rule})"
        )
    return "\n".join(out)


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if "--setup" in sys.argv:
        setup()
    elif "--show" in sys.argv:
        print(ddl(), "\n\n", ontology_doc())
    else:
        sys.exit("사용법: uv run python eval/runners/sql_tool.py --setup | --show")
