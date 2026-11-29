# pdm-ontology

[![CI](https://github.com/boaz-ontology-lab/pdm-ontology/actions/workflows/ci.yml/badge.svg)](https://github.com/boaz-ontology-lab/pdm-ontology/actions/workflows/ci.yml)

Microsoft Azure Predictive Maintenance 데이터 위에 **온톨로지와 데이터 거버넌스 계층**을 얹는 2주 미니 프로젝트다.
설비, 고장, 교체 기록 같은 데이터를 "객체와 링크"로 정의하고, 조회는 자유롭게 하되 쓰기는 권한과 사전조건을 거친 **액션**으로만 하게 만든다.
카탈로그, 태그, 리니지는 OpenMetadata가 맡는다.

## 원칙

- **정의는 한 곳에만 둔다.** 객체, 링크, 액션은 `ontology/*.yaml`에만 정의한다.
- **읽기는 자유, 쓰기는 액션으로만.** 모든 변경은 액션을 거치고 감사 로그를 남긴다.
- **입구는 API 하나.** 사람도 LLM도 같은 API를 쓴다.
- **원본은 읽기 전용.** 액션 결과는 `ops` 스키마에 따로 쓰고, 조회할 때 합친다.

## 객체와 링크

![온톨로지 다이어그램](docs/diagrams/ontology.png)

원본은 [docs/diagrams/ontology.drawio](docs/diagrams/ontology.drawio)이고, draw.io로 열어 고친다.

## 폴더 구조

```
pdm-ontology/
├── ontology/            온톨로지 스펙 (objects, links, actions)
├── app/                 FastAPI 앱 (조회 엔진, 액션 엔진, 정책, 가상 시계)
├── infra/               Docker Compose (Postgres, OpenMetadata)
├── db/                  스키마, 뷰, 권한 SQL (data/load.py가 실행)
├── data/                적재, 합성 데이터 스크립트 (원본 CSV는 data/raw/, git 제외)
├── scripts/             개발용 스크립트 (표기 규칙 검사 등)
├── tests/
├── docs/
│   ├── conventions.md   표기 규칙
│   ├── decisions.md     결정 기록
│   └── diagrams/        다이어그램 원본과 PNG
└── .github/             PR, 이슈 템플릿, CI
```

## 역할

| 파트 | 맡는 것 | 주로 만지는 곳 |
|---|---|---|
| A | 데이터 적재, 합성 데이터, DB 스키마, 가상 시계, OpenMetadata | `data/`, `db/` |
| B | 온톨로지 코어: 객체, 링크, 파생 속성, 조회 엔진 | `ontology/objects.yaml`, `ontology/links.yaml`, `app/` 조회 |
| C | 액션: 권한, 사전조건, 실행, 감사 로그 | `ontology/actions.yaml`, `app/` 액션 |

## 시작하기

[uv](https://docs.astral.sh/uv/)가 필요하다.

```bash
make setup    # 의존성 설치
make check    # 린트, 테스트, 표기 규칙 검사 (CI와 같음)
```

| 명령 | 하는 일 |
|---|---|
| `make lint` | ruff 린트와 형식 검사 |
| `make format` | ruff 자동 수정 |
| `make test` | pytest |
| `make conventions` | `ontology/*.yaml`이 표기 규칙을 따르는지 검사 |
| `make up` / `make down` | Postgres, OpenMetadata 실행과 중지 (UI: http://localhost:8585, admin@open-metadata.org / admin) |
| `make up-db` | Postgres만 실행 (가벼움). make가 없으면 `docker compose -f infra/docker-compose.yml up -d postgres` |
| `make demo` | 처음부터 한 번에: 컨테이너, 적재, OpenMetadata 수집과 태그, API 서버. 끝나면 http://localhost:8000/demo. make가 없으면 `uv run python scripts/demo_up.py` (`--no-om`이면 OpenMetadata 없이) |
| `make reset` | ops를 비워 데모를 처음 상태로. 서버는 띄워 둔 채로 된다. make가 없으면 `uv run python scripts/demo_up.py --reset` |
| `make serve` | API 서버 실행 (http://localhost:8000/docs). 아래 "서버 실행" 참고 |
| `make om-ingest` | OpenMetadata에 pdm DB의 `raw`, `ref`, `ops`, `core` 수집하고 테이블 설명, 소유자, 용어집(PdM) 용어를 붙임. `make up`과 `data/load.py` 다음에 실행. make가 없으면 `uv run python scripts/om_ingest.py` 다음에 `uv run python scripts/om_catalog.py` |
| `make om-tags-push` | `ontology/policy_tags.yaml`에 적힌 `PdmPolicy` 태그를 OpenMetadata에 붙임. `make om-ingest` 다음에 한 번 |
| `make om-tags` | OpenMetadata에서 `PdmPolicy` 태그가 붙은 테이블과 컬럼을 읽어 `ontology/policy_tags.yaml`을 덮어씀. 화면에서 태그를 바꾼 뒤 실행. 기존 태그가 통째로 빠지면 쓰지 않고 멈춘다(일부러 뺐으면 `uv run python scripts/sync_policy_tags.py --force`) |

## 서버 실행

```bash
make up-db                      # Postgres
uv run python data/load.py      # 처음 한 번, 또는 DB를 처음 상태로 되돌릴 때
make serve                      # make가 없으면 uv run uvicorn app.main:create_server --factory --reload
```

- API 문서와 시험 호출: http://localhost:8000/docs. 실행자는 `X-User-Id` 헤더로 보낸다 (`fw1`, `mech1`, `mgr1`, `venA` 등)
- 데모 콘솔: http://localhost:8000/demo. 데모 1, 2, 3의 요청을 장면별 버튼으로 보내고 응답, 상태 변화, 감사 로그를 보여 준다
- 연결 설정은 `app/db.py`를 따른다 (환경 변수, `infra/.env`, 기본값 순)
- 요청마다 DB 연결을 하나 열고 닫는다. 조회 정책(`ontology/policies.yaml`)은 서버를 띄울 때 읽고, 틀렸으면 서버가 뜨지 않는다
- 액션은 `ops` 스키마에만 쓴다. 데모를 처음부터 다시 하려면 `data/load.py`를 다시 실행한다

## 문서

- [협업 규칙](CONTRIBUTING.md): 브랜치, 커밋, PR, 리뷰
- [표기 규칙](docs/conventions.md): 이름, 코드 값, DB, API
- [API 명세](docs/api.md): 공통 규칙, 조회 API, 액션 API, 감사 로그 API
- [결정 기록](docs/decisions.md): 팀에서 정한 것과 아직 정하지 않은 것
