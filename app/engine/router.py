"""조회 API (docs/api.md 2장)

목록, 링크, 시계열에 더해 집계(/aggregates)도 이 라우터에 있다. 집계도 같은 엔진(for_actor)을 쓰므로
벤더 행 필터와 가림이 그대로 걸린다.

라우터는 쿼리 문자열을 그대로 조회 엔진에 넘기고, 엔진이 돌려준 객체를 JSON으로 바꾼다.
필터, 정렬, 페이지, 시계열 범위의 검사는 엔진(app/engine/query.py)이 한다. FastAPI의 검증을
거치지 않으므로 입력 오류는 모두 QueryError이고, detail은 field, problem, value다.

조회 엔진은 요청 세션(app/api/common.py Session.query)에서 받는다. 세션은 요청마다 열고 닫는다.
사용자 확인(401)은 액션 API와 같은 current_user다. 엔드포인트는 그 사용자의 엔진(for_actor)만
받으므로 조회 정책(#19)을 빠뜨린 경로가 없다. 다른 벤더의 객체는 없는 객체와 같은 404다.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, Protocol

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import QueryParams

from app.api.common import FAILURE_RESPONSES, CurrentUser, Session, SessionDep, current_user
from app.engine.engine import ObjectRecord, QueryEngine
from app.engine.query import RESERVED, QueryError, Statement
from app.engine.spec import ObjectType, Ontology


def get_query_engine(session: SessionDep, user: CurrentUser) -> QueryEngine:
    """이 요청 사용자가 볼 수 있는 것만 읽는 조회 엔진.

    조회 엔진 없이 만든 세션이면 앱 구성 오류다.
    """
    if session.query is None:
        raise RuntimeError("Session.query가 없습니다. 조회 API에는 조회 엔진이 필요합니다")
    return session.query.for_actor(_actor(session, session.query, user))


def _actor(session: Session, engine: QueryEngine, user: Any) -> Mapping[str, Any]:
    """current_user가 찾은 사용자 객체에서 정책이 읽는 User 속성(role, vendorId).

    조회 엔진이 찾았으면 ObjectRecord이고, 액션 저장소가 찾았으면 그 저장소의 attr로 읽는다
    (Users 프로토콜).
    """
    if isinstance(user, ObjectRecord):
        return user.properties
    return {name: session.action.store.attr(user, name) for name in engine.actor_attributes()}


Engine = Annotated[QueryEngine, Depends(get_query_engine)]


# 모든 조회 API는 사용자 확인부터 한다. 엔진(get_query_engine)도 같은 사용자로 정책을 건다
router = APIRouter(dependencies=[Depends(current_user)], responses=FAILURE_RESPONSES)

# 필터가 아닌 이름(페이지, 집계, 범위). 두 번 써도 __in을 권하지 않는다
NOT_FILTERS = RESERVED | {"groupBy", "metrics", "from", "to"}

# OpenAPI에 보이게만 적는 파라미터. 값은 request.query_params 그대로 엔진이 읽고 검사한다
Explain = Annotated[str | None, Query(description="true면 실행한 SQL을 explain에 함께 돌려준다")]
Sort = Annotated[str | None, Query(description="정렬할 속성. 앞에 -면 내림차순. 예: -age")]
Limit = Annotated[str | None, Query(description="페이지 크기. 기본 50, 최대 500")]
Offset = Annotated[str | None, Query(description="건너뛸 개수. 기본 0")]

FILTERS = (
    "필터는 `속성=값`, `속성__gt=값`(초과), `속성__gte=값`, `속성__lt=값`(미만), `속성__lte=값`, "
    "`속성__in=값1,값2`다. "
    "파생 속성으로도 거르고 정렬한다. 없는 속성이나 틀린 연산자는 422 INVALID_FILTER."
)


@router.get(
    "/object-types",
    summary="객체 타입 목록",
    description="객체 타입마다 속성, 파생 속성, 링크, 시계열을 돌려준다.",
)
def list_object_types(request: Request, engine: Engine) -> Response:
    _params(request.query_params, allowed=())
    items = [_object_type(engine.ontology, obj) for obj in engine.ontology.objects.values()]
    return JSONResponse({"total": len(items), "items": items})


@router.get(
    "/objects/{type}",
    summary="객체 목록",
    description=f"{FILTERS} 없는 객체 타입은 404 NOT_FOUND.",
)
def list_objects(
    type: str,
    request: Request,
    engine: Engine,
    sort: Sort = None,
    limit: Limit = None,
    offset: Offset = None,
    explain: Explain = None,
) -> Response:
    params = _params(request.query_params)
    page = engine.list(type, params)
    return _with_explain(engine, page.to_json(), page, params)


@router.get(
    "/objects/{type}/{id}",
    summary="객체 하나",
    description="없는 객체 타입이나 객체는 404 NOT_FOUND. id 형식이 틀리면 422 INVALID_INPUT.",
)
def get_object(type: str, id: str, request: Request, engine: Engine) -> Response:
    _params(request.query_params, allowed=())
    return JSONResponse(engine.require(type, id).to_json())


@router.get(
    "/objects/{type}/{id}/links/{link}",
    summary="링크를 따라간 객체 목록",
    description=(
        f"도착 객체 타입의 필터, 정렬, 페이지를 쓴다. {FILTERS} "
        "없는 객체 타입, 객체, 링크는 404 NOT_FOUND."
    ),
)
def follow_link(
    type: str,
    id: str,
    link: str,
    request: Request,
    engine: Engine,
    sort: Sort = None,
    limit: Limit = None,
    offset: Offset = None,
    explain: Explain = None,
) -> Response:
    params = _params(request.query_params)
    page = engine.links(type, id, link, params)
    return _with_explain(engine, page.to_json(), page, params)


@router.get(
    "/objects/Machine/{id}/sensorReadings",
    summary="센서 시계열",
    description=(
        "범위는 from < 시각 <= to다. to가 없거나 기준 시각보다 뒤면 기준 시각, "
        "from이 없으면 to의 24시간 전이다. 없는 설비는 404 NOT_FOUND."
    ),
)
def sensor_readings(
    id: str,
    request: Request,
    engine: Engine,
    from_: Annotated[
        str | None, Query(alias="from", description="시작 시각(포함하지 않음). ISO 8601")
    ] = None,
    to: Annotated[str | None, Query(description="끝 시각(포함). ISO 8601")] = None,
    explain: Explain = None,
) -> Response:
    params = _params(request.query_params, filters=False)
    page = engine.series("Machine", id, "sensorReadings", params)
    return _with_explain(engine, page.to_json(), page, params)


AGGREGATE = (
    "`groupBy`로 묶고 `metrics`로 센다. metrics는 `count`, `countDistinct:속성`, `sum:속성`, "
    "`avg:속성`, `min:속성`, `max:속성`을 쉼표로 잇는다(기본 count). 응답 키는 count, avgAge처럼 "
    "함수와 속성을 이은 이름이고, 그 이름에 `=`, `__gt`, `__gte`, `__lt`, `__lte`를 붙이면 "
    "집계 결과를 거른다(having). "
    "`sort`는 groupBy나 metrics 이름이다."
)
GroupBy = Annotated[str | None, Query(alias="groupBy", description="묶을 속성. 쉼표로 3개까지")]
Metrics = Annotated[str | None, Query(description="집계. 예: count,avg:age. 기본 count")]


@router.get(
    "/aggregates/{type}",
    summary="객체 집계",
    description=(
        f"{AGGREGATE} 그 밖의 이름은 집계 전에 행을 거르는 필터다. {FILTERS} "
        "total은 having까지 거친 그룹 수다. 없는 객체 타입은 404 NOT_FOUND."
    ),
)
def aggregate_objects(
    type: str,
    request: Request,
    engine: Engine,
    group_by: GroupBy = None,
    metrics: Metrics = None,
    sort: Sort = None,
    limit: Limit = None,
    offset: Offset = None,
    explain: Explain = None,
) -> Response:
    params = _params(request.query_params)
    page = engine.aggregate(type, params)
    return _with_explain(engine, page.to_json(), page, params)


@router.get(
    "/aggregates/Machine/sensorReadings",
    summary="센서 시계열 집계",
    description=(
        f"{AGGREGATE} 여러 설비의 센서 값을 한 번에 집계한다. groupBy와 필터는 machineId만, "
        "metrics에는 volt, rotate, pressure, vibration, datetime을 쓴다. "
        "범위 규칙은 센서 시계열과 같다. "
        "정책으로 가린 필드를 집계하면 422 INVALID_FILTER."
    ),
)
def aggregate_sensor_readings(
    request: Request,
    engine: Engine,
    group_by: GroupBy = None,
    metrics: Metrics = None,
    from_: Annotated[
        str | None, Query(alias="from", description="시작 시각(포함하지 않음). ISO 8601")
    ] = None,
    to: Annotated[str | None, Query(description="끝 시각(포함). ISO 8601")] = None,
    sort: Sort = None,
    limit: Limit = None,
    offset: Offset = None,
    explain: Explain = None,
) -> Response:
    params = _params(request.query_params)
    page = engine.series_aggregate("Machine", "sensorReadings", params)
    return _with_explain(engine, page.to_json(), page, params)


def _params(
    query: QueryParams, allowed: tuple[str, ...] | None = None, filters: bool = True
) -> dict[str, str]:
    """쿼리 문자열을 dict로. 같은 이름이 두 번 나오면 마지막 값만 남지 않도록 422로 막는다.

    allowed를 주면 그 밖의 이름도 422다. explain은 true, false만 받는다.
    filters가 False면(시계열) 같은 이름을 두 번 써도 __in을 권하지 않는다.
    이 검사에 걸리면 엔진 검사(필터, 범위) 전에 422로 끝난다.
    """
    violations: list[dict[str, Any]] = []
    seen: dict[str, str] = {}
    for name, value in query.multi_items():
        if allowed is not None and name not in allowed:
            problem = "이 API는 쿼리 파라미터를 받지 않습니다"
            violations.append(_invalid(name, value, problem))
        elif name in seen:
            problem = f"{name}을 두 번 썼습니다"
            if filters and name not in NOT_FILTERS:
                problem += f". 여러 값은 {name}__in=값1,값2로 씁니다"
            violations.append(_invalid(name, value, problem))
        seen.setdefault(name, value)
    if seen.get("explain", "false") not in ("true", "false"):
        violations.append(_invalid("explain", seen["explain"], "explain은 true나 false입니다"))
    if violations:
        message = "; ".join(v["detail"]["problem"] for v in violations)
        raise QueryError("INVALID_INPUT", message, violations)
    return seen


def _invalid(field: str, value: str, problem: str) -> dict[str, Any]:
    return {"code": "INVALID_INPUT", "detail": {"field": field, "problem": problem, "value": value}}


class Explained(Protocol):
    """explain을 붙일 수 있는 응답. Page, LinkPage, SeriesPage, 집계 응답이 이 모양이다."""

    statement: Statement
    policy: Mapping[str, Any]


def _with_explain(
    engine: QueryEngine, body: dict[str, Any], page: Explained, params: dict[str, str]
) -> Response:
    """explain=true면 items를 고른 SQL과 그 테이블에 걸린 정책을 담는다.

    걸린 정책이 없으면(MANAGER 등) policy는 {}다.
    """
    if params.get("explain") == "true":
        body["explain"] = {"sql": engine.render(page.statement), "policy": dict(page.policy)}
    return JSONResponse(body)


def _object_type(ontology: Ontology, obj: ObjectType) -> dict[str, Any]:
    """GET /object-types의 항목 하나. 컬럼 이름과 파생 속성 SQL은 내부 구현이라 내보내지 않는다."""
    return {
        "name": obj.name,
        "description": obj.description,
        "primaryKey": obj.primary_key,
        "properties": [
            {
                "name": p.name,
                "type": p.type,
                "description": p.description,
                "values": list(p.values),
                "ref": p.ref,
            }
            for p in obj.properties.values()
        ],
        "derived": [
            {"name": d.name, "type": d.type, "description": d.description, "values": list(d.values)}
            for d in obj.derived.values()
        ],
        "links": [
            {
                "name": link.name,
                "to": link.to_type,
                "cardinality": link.cardinality,
                "description": link.description,
            }
            for link in ontology.links.get(obj.name, {}).values()
        ],
        "timeseries": [
            {
                "name": s.name,
                "description": s.description,
                "fields": [
                    {"name": f.name, "type": f.type, "description": f.description}
                    for f in s.fields.values()
                ],
            }
            for s in obj.timeseries.values()
        ],
    }
