"""가상 시계 (#28): 기준 시각, 엔진에 시계 바꿔 끼우기, datetime.now() 금지."""

import ast
from datetime import datetime
from pathlib import Path

from app import clock
from app.engine import spec
from app.engine.engine import QueryEngine

ROOT = Path(__file__).resolve().parents[1]


def test_now_is_base_time():
    assert clock.now() == datetime(2016, 1, 1, 6, 0)  # 결정 7
    assert clock.now().tzinfo is None


def test_engine_uses_virtual_clock_by_default_and_accepts_another():
    ontology = spec.load()
    assert QueryEngine(ontology, conn=None).clock is clock.now

    earlier = datetime(2015, 6, 1, 6, 0)
    engine = QueryEngine(ontology, conn=None, clock=lambda: earlier)
    assert engine.clock() == earlier


REAL_CLOCK = {
    ("datetime", "now"),
    ("datetime", "utcnow"),
    ("datetime", "today"),
    ("date", "today"),
    ("time", "time"),
}


def test_app_does_not_read_real_clock():
    hits = []
    for path in (ROOT / "app").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            func = getattr(node, "func", None) if isinstance(node, ast.Call) else None
            if (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and (func.value.id, func.attr) in REAL_CLOCK
            ):
                hits.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert hits == [], "현재 시각은 app.clock.now()로 얻는다 (docs/conventions.md 6절)"
