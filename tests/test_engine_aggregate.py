"""집계(docs/api.md 2장 "집계", 결정 23). 읽기는 DB 없이, 결과는 같은 뜻의 SQL과 맞춰 본다.

결과 테스트는 conftest.pg가 없으면 건너뛴다. 기준 시각은 2016-01-01 06:00이다 (결정 7).
"""

from __future__ import annotations

from datetime import datetime

import pytest

from app.engine import query as q
from app.engine import spec
from app.engine.engine import QueryEngine
from app.engine.query import Condition, Metric, QueryError, SortKey

NOW = datetime(2016, 1, 1, 6)
VEN_A = {"userId": "venA", "role": "VENDOR", "vendorId": 1}


@pytest.fixture(scope="module")
def ontology():
    return spec.load()


@pytest.fixture(scope="module")
def failure(ontology):
    return ontology.object("FailureEvent")


@pytest.fixture(scope="module")
def machine(ontology):
    return ontology.object("Machine")


def parse(obj, params, masked=frozenset()):
    return q.parse_aggregate_query(obj, params, masked)


def parse_error(obj, params, masked=frozenset()) -> QueryError:
    with pytest.raises(QueryError) as e:
        parse(obj, params, masked)
    return e.value


def series_parse(ontology, params, masked=frozenset()):
    machine = ontology.object("Machine")
    return q.parse_series_aggregate_query(
        machine, machine.timeseries["sensorReadings"], params, masked
    )


# ---------------------------------------------------------------------------
# 읽기 (DB 없음)


def test_defaults_count_everything(failure):
    a = parse(failure, {})
    assert a.group_by == () and a.metrics == (Metric("count", None, "int"),)
    assert (a.filters, a.having, a.sort, a.limit, a.offset) == ((), (), (), 50, 0)
    assert a.columns == ("count",)


def test_metric_names_and_types(machine):
    a = parse(machine, {"metrics": "count,countDistinct:model,avg:age,sum:age,max:errorCount7d"})
    assert [m.name for m in a.metrics] == [
        "count",
        "countDistinctModel",
        "avgAge",
        "sumAge",
        "maxErrorCount7d",
    ]
    assert [m.type for m in a.metrics] == ["int", "int", "float", "int", "int"]


def test_having_filters_and_sort_are_split(failure):
    a = parse(
        failure,
        {
            "groupBy": "machineId,comp",
            "metrics": "count,max:datetime",
            "comp": "comp1",
            "datetime__gte": "2015-07-01T00:00:00",
            "count__gte": "2",
            "maxDatetime__lte": "2015-12-01T00:00:00",
            "sort": "-count,comp",
        },
    )
    assert a.group_by == ("machineId", "comp")
    assert a.filters == (
        Condition("comp", "eq", "comp1"),
        Condition("datetime", "gte", datetime(2015, 7, 1)),
    )
    assert a.having == (
        Condition("count", "gte", 2),
        Condition("maxDatetime", "lte", datetime(2015, 12, 1)),
    )
    assert a.sort == (SortKey("count", True), SortKey("comp"))


@pytest.mark.parametrize(
    ("params", "code", "field"),
    [
        ({"groupBy": "alarm"}, "INVALID_FILTER", "groupBy"),
        ({"groupBy": "a,b,c,d"}, "INVALID_INPUT", "groupBy"),
        ({"groupBy": "comp,comp"}, "INVALID_INPUT", "groupBy"),
        ({"metrics": "median:datetime"}, "INVALID_INPUT", "metrics"),
        ({"metrics": "count:comp"}, "INVALID_INPUT", "metrics"),
        ({"metrics": "avg"}, "INVALID_INPUT", "metrics"),
        ({"metrics": ""}, "INVALID_INPUT", "metrics"),
        ({"metrics": "avg:comp"}, "INVALID_FILTER", "metrics"),  # 문자열 평균
        ({"metrics": "max:comp"}, "INVALID_FILTER", "metrics"),
        ({"metrics": "count,count"}, "INVALID_INPUT", "metrics"),
        ({"count__in": "1,2"}, "INVALID_FILTER", "count__in"),
        ({"count": "many"}, "INVALID_FILTER", "count"),
        ({"alarm": "1"}, "INVALID_FILTER", "alarm"),
        ({"sort": "-datetime"}, "INVALID_FILTER", "sort"),
        ({"limit": "501"}, "INVALID_INPUT", "limit"),
    ],
)
def test_invalid(failure, params, code, field):
    e = parse_error(failure, params)
    assert e.code == code
    assert e.violations[0]["detail"]["field"] == field


def test_all_problems_are_reported(failure):
    e = parse_error(failure, {"groupBy": "alarm", "metrics": "median:x", "limit": "0"})
    assert [v["detail"]["field"] for v in e.violations] == ["groupBy", "metrics", "limit"]


def test_json_cannot_be_grouped(ontology):
    request = ontology.object("InspectionRequest")
    assert parse_error(request, {"groupBy": "evidence"}).code == "INVALID_FILTER"
    assert parse_error(request, {"metrics": "countDistinct:evidence"}).code == "INVALID_FILTER"


def test_masked_property_cannot_be_grouped_or_aggregated(machine):
    masked = frozenset({"age"})
    assert parse_error(machine, {"groupBy": "age"}, masked).code == "INVALID_FILTER"
    assert parse_error(machine, {"metrics": "avg:age"}, masked).code == "INVALID_FILTER"
    assert parse_error(machine, {"age__gte": "10"}, masked).code == "INVALID_FILTER"


def test_series_groups_and_filters_only_by_key(ontology):
    a = series_parse(
        ontology,
        {"groupBy": "machineId", "metrics": "avg:vibration,max:datetime", "machineId__in": "1,2"},
    )
    assert a.columns == ("machineId", "avgVibration", "maxDatetime")
    assert a.filters == (Condition("machineId", "in", [1, 2]),)
    for params in ({"groupBy": "vibration"}, {"vibration__gte": "40"}, {"datetime": "x"}):
        with pytest.raises(QueryError) as e:
            series_parse(ontology, params)
        assert e.value.code == "INVALID_FILTER", params


def test_series_masked_field_cannot_be_aggregated(ontology):
    masked = frozenset({"volt", "rotate", "pressure", "vibration"})
    with pytest.raises(QueryError) as e:
        series_parse(ontology, {"metrics": "avg:vibration"}, masked)
    assert e.value.code == "INVALID_FILTER"
    a = series_parse(ontology, {"metrics": "count,min:datetime"}, masked)
    assert a.columns == ("count", "minDatetime")


# ---------------------------------------------------------------------------
# 결과 (DB)


@pytest.fixture(scope="module")
def engine(pg, ontology):
    return QueryEngine(ontology, pg, clock=lambda: NOW)


def rows(pg, query, *params):
    with pg.cursor() as cur:
        cur.execute(query, params)
        return cur.fetchall()


def test_failures_per_machine_match_sql(engine, pg):
    page = engine.aggregate(
        "FailureEvent",
        {"groupBy": "machineId", "metrics": "count,min:datetime,max:datetime", "limit": "500"},
    )
    expected = rows(
        pg,
        "SELECT machine_id, count(*), min(datetime), max(datetime) FROM raw.failures "
        "GROUP BY 1 ORDER BY 1",
    )
    got = [(i["machineId"], i["count"], i["minDatetime"], i["maxDatetime"]) for i in page.items]
    assert got == expected
    assert page.total == len(expected)


def test_having_and_sort(engine, pg):
    page = engine.aggregate(
        "FailureEvent",
        {
            "groupBy": "machineId",
            "datetime__gte": "2015-07-01T00:00:00",
            "count__gte": "8",
            "sort": "-count",
        },
    )
    expected = rows(
        pg,
        "SELECT machine_id, count(*) FROM raw.failures WHERE datetime >= %s "
        "GROUP BY 1 HAVING count(*) >= 8 ORDER BY 2 DESC, 1",
        datetime(2015, 7, 1),
    )
    assert [(i["machineId"], i["count"]) for i in page.items] == expected
    assert page.total == len(expected) == 6


def test_paging_keeps_order(engine):
    params = {"groupBy": "machineId", "sort": "-count"}
    whole = engine.aggregate("ErrorEvent", {**params, "limit": "500"}).items
    first = engine.aggregate("ErrorEvent", {**params, "limit": "10"}).items
    second = engine.aggregate("ErrorEvent", {**params, "limit": "10", "offset": "10"}).items
    assert list(first) + list(second) == list(whole[:20])


def test_group_by_derived_property_uses_the_clock(engine):
    """파생 속성(status, riskLevel)으로 묶어도 목록 조회와 같은 수가 나온다."""
    page = engine.aggregate("Machine", {"groupBy": "riskLevel"})
    counts = {i["riskLevel"]: i["count"] for i in page.items}
    for level, count in counts.items():
        assert engine.list("Machine", {"riskLevel": level}).total == count
    assert sum(counts.values()) == 100


def test_avg_and_sum_are_json_numbers(engine):
    item = engine.aggregate("Machine", {"metrics": "avg:age,sum:age"}).to_json()["items"][0]
    assert isinstance(item["avgAge"], float) and isinstance(item["sumAge"], int)
    assert item["sumAge"] / 100 == pytest.approx(item["avgAge"])


def test_empty_result(engine):
    page = engine.aggregate("FailureEvent", {"groupBy": "machineId", "machineId": "999"})
    assert (page.total, page.items) == (0, ())
    page = engine.aggregate("FailureEvent", {"machineId": "999"})
    assert [dict(i) for i in page.items] == [{"count": 0}]


def test_vendor_counts_only_own_rows(engine, pg):
    page = engine.for_actor(VEN_A).aggregate("FailureEvent", {"groupBy": "comp"})
    expected = rows(
        pg,
        "SELECT f.comp, count(*) FROM raw.failures f JOIN core.machine m USING (machine_id) "
        "WHERE m.vendor_id = 1 GROUP BY 1 ORDER BY 1",
    )
    assert [(i["comp"], i["count"]) for i in page.items] == expected


def test_series_average_matches_sql(engine, pg):
    page = engine.series_aggregate(
        "Machine",
        "sensorReadings",
        {
            "groupBy": "machineId",
            "metrics": "avg:vibration,count",
            "from": "2015-12-25T06:00:00",
            "sort": "-avgVibration",
            "limit": "3",
        },
    )
    expected = rows(
        pg,
        "SELECT machine_id, avg(vibration), count(*) FROM raw.telemetry "
        "WHERE datetime > %s AND datetime <= %s GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 3",
        datetime(2015, 12, 25, 6),
        NOW,
    )
    got = [(i["machineId"], i["avgVibration"], i["count"]) for i in page.items]
    assert [g[0] for g in got] == [e[0] for e in expected]
    assert [g[1] for g in got] == pytest.approx([float(e[1]) for e in expected])
    assert (page.start, page.end, page.total) == (datetime(2015, 12, 25, 6), NOW, 100)


def test_series_default_range_is_last_24_hours(engine):
    page = engine.series_aggregate("Machine", "sensorReadings", {"machineId": "17"})
    assert page.to_json()["range"] == {"from": "2015-12-31T06:00:00", "to": "2016-01-01T06:00:00"}
    assert [dict(i) for i in page.items] == [{"count": 24}]


def test_series_reports_range_and_query_problems_together(engine):
    with pytest.raises(QueryError) as e:
        engine.series_aggregate(
            "Machine", "sensorReadings", {"metrics": "median:volt", "from": "yesterday"}
        )
    assert [v["detail"]["field"] for v in e.value.violations] == ["metrics", "from"]


def test_series_not_found(engine):
    with pytest.raises(QueryError) as e:
        engine.series_aggregate("Machine", "noise", {})
    assert e.value.code == "NOT_FOUND"


def test_vendor_series_counts_own_machines_but_not_values(engine):
    vendor = engine.for_actor(VEN_A)
    page = vendor.series_aggregate("Machine", "sensorReadings", {"groupBy": "machineId"})
    assert page.total == 33 and {i["count"] for i in page.items} == {24}
    with pytest.raises(QueryError) as e:
        vendor.series_aggregate("Machine", "sensorReadings", {"metrics": "max:volt"})
    assert e.value.code == "INVALID_FILTER"


def test_strict_operators(failure):
    """__gt, __lt (결정 24). "최근 30일"의 시작 시각을 뺄 수 있다."""
    a = parse(failure, {"datetime__gt": "2015-12-02T06:00:00", "count__lt": "3"})
    assert a.filters == (Condition("datetime", "gt", datetime(2015, 12, 2, 6)),)
    assert a.having == (Condition("count", "lt", 3),)
    assert parse_error(failure, {"comp__gt": "comp1"}).code == "INVALID_FILTER"


def test_recent_30_days_excludes_the_start(engine):
    """CQ023의 경계. 2015-12-02 06:00의 설비 55 고장은 최근 30일에 들지 않는다."""
    params = {"groupBy": "machineId", "limit": "500"}
    gte = engine.aggregate("FailureEvent", {**params, "datetime__gte": "2015-12-02T06:00:00"})
    gt = engine.aggregate("FailureEvent", {**params, "datetime__gt": "2015-12-02T06:00:00"})
    ids = {i["machineId"] for i in gte.items} - {i["machineId"] for i in gt.items}
    assert ids == {55}
