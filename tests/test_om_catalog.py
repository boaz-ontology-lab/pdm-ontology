"""om_catalog가 DB의 모든 테이블과 뷰에 설명과 소유자를 붙일 수 있는지 본다."""

import re
from pathlib import Path

import yaml
from om_catalog import CATALOG, descriptions, terms

DB = Path(__file__).resolve().parent.parent / "db"


def db_tables() -> set[str]:
    sql = "\n".join(p.read_text(encoding="utf-8") for p in DB.glob("*.sql"))
    return set(re.findall(r"CREATE (?:OR REPLACE )?(?:TABLE|VIEW) (\w+\.\w+)", sql))


def test_every_table_has_description_and_owner():
    wanted = descriptions()
    owners = yaml.safe_load(CATALOG.read_text(encoding="utf-8"))["owners"]
    tables = db_tables()
    assert len(tables) == 18
    assert sorted(tables - set(wanted)) == []
    assert all(wanted[t]["description"] for t in tables)
    assert {t.split(".")[0] for t in tables} <= set(owners)


def test_object_columns_come_from_objects_yaml():
    cols = descriptions()["raw.telemetry"]["columns"]
    assert cols["volt"] == "전압"


def test_glossary_term_per_object_on_its_source():
    got = terms()
    assert len(got) == 9
    assert got["Machine"]["table"] == "core.machine"
    assert {t["table"] for t in got.values()} <= db_tables()
    assert all(t["description"] for t in got.values())
