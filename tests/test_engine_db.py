"""조회 엔진을 data/load.py로 적재한 Postgres에 붙여 본다. DB가 없으면 건너뛴다 (conftest.pg)."""

from __future__ import annotations

from datetime import datetime

import psycopg
import pytest

from app import db
from app.engine import spec
from app.engine.engine import QueryEngine
from app.engine.query import QueryError


@pytest.fixture(scope="module")
def engine(pg):
    return QueryEngine(spec.load(), pg)


# 원본 건수는 docs/synthetic-data.md. Maintenance는 숨긴 3건을 뺀 수 (결정 14). ops는 처음에 0건이다
COUNTS = {
    "Machine": 100,
    "ErrorEvent": 3919,
    "FailureEvent": 761,
    "Maintenance": 3283,
    "Component": 4,
    "Vendor": 2,
    "User": 8,
    "WorkOrder": 0,
    "InspectionRequest": 0,
}


@pytest.mark.parametrize("type_name, total", COUNTS.items())
def test_every_object_type_runs(engine, type_name, total):
    """objects.yaml의 source와 column이 실제 DB와 맞아야 이 SELECT가 돈다."""
    page = engine.list(type_name, {"limit": "1"})
    assert page.total == total
    if total:
        item = page.items[0]
        obj = engine.ontology.object(type_name)
        assert set(item.properties) == set(obj.properties)
        assert engine.get(type_name, item.id) == item


def test_machine_filters(engine):
    assert engine.list("Machine", {"model": "model3"}).total == 35
    assert (
        engine.list("Machine", {"model__in": "model1,model2"}).total
        == 100 - 35 - engine.list("Machine", {"model": "model4"}).total
    )
    old = engine.list("Machine", {"age__gte": "15", "limit": "500"})
    assert old.total == len(old.items) and all(m.properties["age"] >= 15 for m in old.items)


def test_in_filter_on_int_and_datetime(engine):
    """__in은 = ANY(배열)로 넘긴다. 문자열이 아닌 컬럼에서도 배열 타입이 맞아야 한다."""
    page = engine.list("Machine", {"machineId__in": "88,17,3"})
    assert [m.id for m in page.items] == [3, 17, 88]
    page = engine.list(
        "FailureEvent",
        {"machineId": "88", "datetime__in": "2015-11-30T06:00:00,2015-12-30T06:00:00"},
    )
    assert {f.properties["comp"] for f in page.items} >= {"comp2", "comp4"}  # 결정 14의 648, 649
    assert engine.list("User", {"vendorId__in": "1,2"}).total == 2  # VENDOR 역할만 vendorId가 있다


def test_sort_and_paging(engine):
    by_age = engine.list("Machine", {"sort": "-age", "limit": "500"}).items
    ages = [m.properties["age"] for m in by_age]
    assert ages == sorted(ages, reverse=True)
    # 같은 나이끼리는 machineId 오름차순이라 페이지를 나눠도 이어 붙이면 같다
    pages = [
        engine.list("Machine", {"sort": "-age", "limit": "30", "offset": str(o)})
        for o in range(0, 100, 30)
    ]
    assert [m.id for p in pages for m in p.items] == [m.id for m in by_age]
    assert all(p.total == 100 for p in pages)
    assert engine.list("Machine", {"offset": "100"}).items == ()


def test_get(engine):
    m17 = engine.get("Machine", "17")
    assert m17.to_json() == {
        "type": "Machine",
        "id": 17,
        "properties": {
            "machineId": 17,
            "model": m17.properties["model"],
            "age": m17.properties["age"],
            "vendorId": m17.properties["vendorId"],
            "lastRestartAt": None,
            "lastRestartBy": None,
            "lastRestartWorkOrderId": None,
        },
        "derived": m17.to_json()["derived"],
        "masked": [],
    }
    assert set(m17.derived) == set(engine.ontology.object("Machine").derived)
    assert m17.derived["status"] == "DOWN"  # 결정 14
    assert engine.get("Machine", 101) is None
    assert engine.get("User", "mgr1").properties["role"] == "MANAGER"
    assert engine.get("Component", "comp2").id == "comp2"


def test_datetime_filter_and_json(engine):
    page = engine.list(
        "FailureEvent",
        {"machineId": "88", "datetime__gte": "2015-12-01T00:00:00", "sort": "datetime"},
    )
    assert page.total >= 1
    assert all(f.to_json()["properties"]["datetime"] >= "2015-12-01" for f in page.items)


def test_injection_is_just_a_value(engine):
    assert engine.list("Machine", {"model": "model1' OR '1'='1"}).total == 0


def test_errors(engine):
    with pytest.raises(QueryError) as e:
        engine.list("Alarm")
    assert (e.value.code, e.value.status) == ("NOT_FOUND", 404)
    with pytest.raises(QueryError) as e:
        engine.get("Machine", "abc")
    assert e.value.code == "INVALID_INPUT"
    assert e.value.violations[0]["detail"] == {
        "field": "id",
        "problem": "Machine의 id는 int입니다 ('abc')",
        "value": "abc",
    }
    with pytest.raises(QueryError) as e:
        engine.list("Machine", {"lastReplacedAt": "x"})  # json 파생 속성으로는 거르지 않는다
    assert e.value.code == "INVALID_FILTER"


def test_render_for_explain(engine):
    page = engine.list("Machine", {"model__in": "model1,model2", "limit": "3"})
    text = engine.render(page.statement)
    assert "ANY('{model1,model2}')" in text and text.endswith("LIMIT 3 OFFSET 0")


def test_nul_in_a_string_id_is_an_input_error(engine):
    with pytest.raises(QueryError) as e:
        engine.get("User", "a\x00b")
    assert e.value.code == "INVALID_INPUT"
    assert e.value.violations[0]["detail"]["problem"] == "User의 id에 NUL 문자가 있습니다"


def test_series(engine):
    page = engine.series("Machine", "17", "sensorReadings")
    assert (page.source.id, len(page.items)) == (17, 24)
    assert page.items[-1]["datetime"] == datetime(2016, 1, 1, 6, 0)
    for type_name, name in (("Machine", "temperature"), ("FailureEvent", "sensorReadings")):
        with pytest.raises(QueryError) as e:
            engine.series(type_name, 1, name)
        assert e.value.code == "NOT_FOUND"
    with pytest.raises(QueryError) as e:
        engine.series("Machine", 999, "sensorReadings")
    assert (e.value.code, e.value.message) == ("NOT_FOUND", "Machine 999이 없습니다")


def test_require(engine):
    assert engine.require("Machine", 17).id == 17
    with pytest.raises(QueryError) as e:
        engine.require("Machine", 999)
    assert e.value.status == 404


class _RecordingEngine(QueryEngine):
    """문장마다 그 순간의 격리 수준과 읽기 전용 여부를 적어 둔다."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.seen: list[tuple[str, str]] = []

    def _fetch(self, statement):
        with self.conn.cursor() as cur:
            cur.execute("SELECT current_setting('transaction_isolation'), "
                        "current_setting('transaction_read_only')")  # fmt: skip
            self.seen.append(cur.fetchone())
        return super()._fetch(statement)


@pytest.fixture
def autocommit_conn(pg):
    conn = db.connect(autocommit=True)
    yield conn
    conn.close()


@pytest.mark.parametrize(
    "call",
    [
        lambda e: e.list("Machine", {"status": "DOWN"}),
        lambda e: e.links("Machine", 17, "hasFailures"),
        lambda e: e.series("Machine", 17, "sensorReadings"),
    ],
)
def test_autocommit_reads_one_snapshot(autocommit_conn, call):
    """autocommit 연결이면 total을 세는 문장과 items를 고르는 문장을 한 스냅샷에서 읽는다.

    문장마다 따로 커밋하면 그 사이에 커밋된 작업지시가 한쪽에만 보여 total과 items가 어긋난다.
    """
    engine = _RecordingEngine(spec.load(), autocommit_conn)
    call(engine)
    assert len(engine.seen) >= 2
    assert set(engine.seen) == {("repeatable read", "on")}
    assert autocommit_conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE


def test_inside_an_open_transaction_uses_it(pg):
    """autocommit이 아닌 연결(테스트)이면 그 트랜잭션을 그대로 쓴다."""
    engine = QueryEngine(spec.load(), pg)
    assert engine.list("Machine", {"limit": "1"}).total == 100


@pytest.mark.parametrize("read_first", [False, True])
def test_inside_a_transaction_on_autocommit_uses_it(autocommit_conn, read_first):
    """autocommit 연결에서 연 트랜잭션(액션의 store.transaction()) 안이면 새 트랜잭션을 열지 않는다.

    이때도 autocommit은 True라서 연결 모드만 보면 SET TRANSACTION이 바깥 트랜잭션 안에서 실패한다.
    """
    engine = QueryEngine(spec.load(), autocommit_conn)
    with autocommit_conn.transaction(force_rollback=True):
        if read_first:
            engine.get("Machine", 17)
        assert engine.list("Machine", {"limit": "1"}).total == 100
        assert engine.links("Machine", 17, "hasFailures").total >= 1
        assert engine.series("Machine", 17, "sensorReadings").items
