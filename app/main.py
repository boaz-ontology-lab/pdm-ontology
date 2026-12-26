"""FastAPI 앱을 만든다.

create_app은 요청마다 세션(엔진 묶음)을 여는 팩토리를 받는다 (app/api/common.py Session).
엔진 하나를 앱 전체가 나눠 쓰면, DB 연결 하나에 동시 요청의 트랜잭션이 섞인다.
조회 API는 Session.query(조회 엔진)를 쓴다. 조회 엔진의 입력 오류(QueryError)는 body_error_handler가
실패 응답으로 바꾼다.

서버 실행 (README "서버 실행"):

    make serve        # uv run uvicorn app.main:create_server --factory
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import psycopg
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.action import db_store
from app.action.db_store import DbStore
from app.action.engine import ActionEngine
from app.action.router import router as action_router
from app.action.spec import load_actions
from app.api.common import Session, SessionFactory, body_error_handler, install_error_handlers
from app.engine import spec as ontology_spec
from app.engine.engine import QueryEngine
from app.engine.query import QueryError
from app.engine.router import router as query_router
from app.policy.policy import load_policy, load_visibility

STATIC = Path(__file__).parent / "static"
DEMO_PAGE = STATIC / "demo" / "index.html"  # 설비보전 화면 (assets는 /demo/assets)
LEGACY_DEMO_PAGE = STATIC / "demo.html"  # 장면 버튼으로 요청을 보내는 이전 데모 콘솔


def create_app(sessions: SessionFactory) -> FastAPI:
    app = FastAPI(
        title="pdm-ontology",
        description="온톨로지 조회와 액션을 하나의 API로 연다. 실행자는 X-User-Id 헤더로 보낸다.",
    )
    install_error_handlers(app)
    app.add_exception_handler(QueryError, body_error_handler)
    app.state.sessions = sessions
    app.include_router(query_router, tags=["query"])
    app.include_router(action_router, tags=["action"])

    @app.get("/demo", include_in_schema=False)
    def demo_page() -> FileResponse:
        # 실제 설비보전 시스템처럼 만든 화면. 같은 조회, 액션 API를 브라우저에서 부른다
        return FileResponse(DEMO_PAGE)

    @app.get("/demo/legacy", include_in_schema=False)
    def legacy_demo_page() -> FileResponse:
        # 데모 1, 2, 3 시나리오를 장면 버튼으로 옮긴 이전 콘솔
        return FileResponse(LEGACY_DEMO_PAGE)

    app.mount("/demo/assets", StaticFiles(directory=STATIC / "demo" / "assets"), name="demo-assets")

    return app


def db_sessions(
    connect: Callable[[], psycopg.Connection] = db_store.connect,
    clock: Callable[[], datetime] | None = None,
) -> SessionFactory:
    """요청마다 DB 연결 하나를 열어 조회 엔진, DB 저장소, 액션 엔진을 만들고 응답 뒤 닫는다.

    스펙과 정책 파일은 서버를 띄울 때 한 번 읽는다. 틀린 정책은 여기서 PolicyError로 멈춘다.
    조회 엔진과 액션 엔진은 같은 Policy 객체를 쓴다. 따로 읽으면 태그를 바꾼 뒤 둘이 어긋난다.
    조회 엔진, 액션 엔진, 사용자 조회(users)는 같은 연결과 같은 시계를 쓴다 (#27에서 맞춘 것).
    clock을 주지 않으면 조회 엔진의 기본 시계(결정 7의 기준 시각, #28의 가상 시계)를 같이 쓴다.
    """
    engine_kwargs = {} if clock is None else {"clock": clock}
    ontology = ontology_spec.load()
    actions = load_actions()
    policy = load_policy()
    visibility = load_visibility(policy)

    @contextmanager
    def open_session() -> Iterator[Session]:
        # SessionFactory의 약속 (app/api/common.py): autocommit 연결, 닫을 때 커밋하지 않고 닫기만
        conn = connect()
        try:
            query = QueryEngine(ontology, conn, policy=policy, **engine_kwargs)
            action = ActionEngine(actions, DbStore(query), clock=query.clock, visibility=visibility)
            yield Session(action=action, query=query, users=query)
        finally:
            conn.close()

    return open_session


def create_server() -> FastAPI:
    """uvicorn --factory 진입점. 연결 설정은 app/db.py (환경 변수, infra/.env)를 따른다."""
    return create_app(db_sessions())
