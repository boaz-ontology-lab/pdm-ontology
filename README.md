# pdm-ontology

Microsoft Azure Predictive Maintenance 데이터 위에 **온톨로지와 데이터 거버넌스 계층**을 얹는 2주 미니 프로젝트다.
설비, 고장, 교체 기록 같은 데이터를 "객체와 링크"로 정의하고, 조회는 자유롭게 하되 쓰기는 권한과 사전조건을 거친 **액션**으로만 하게 만든다.
카탈로그, 태그, 리니지는 OpenMetadata가 맡는다.

## 원칙

- **정의는 한 곳에만 둔다.** 객체, 링크, 액션은 `ontology/*.yaml`에만 정의한다.
- **읽기는 자유, 쓰기는 액션으로만.** 모든 변경은 액션을 거치고 감사 로그를 남긴다.
- **입구는 API 하나.** 사람도 LLM도 같은 API를 쓴다.
- **원본은 읽기 전용.** 액션 결과는 `ops` 스키마에 따로 쓰고, 조회할 때 합친다.

## 해결하려는 문제

| 문제 | 이 시스템의 답 | 어디서 |
|---|---|---|
| 테이블은 있는데 업무 개념이 없다. "미해결 고장", "설비 상태", "위험도"를 물을 때마다 고장과 교체를 잇는 규칙(resolvedBy)을 SQL로 새로 짜야 하고, 사람도 LLM도 여기서 틀린다 | 객체, 링크, 파생 속성을 YAML 한 곳에 정의하고 엔진이 SQL로 계산한다. `explain=true`면 엔진이 만든 SQL을 그대로 보여 준다 | `ontology/objects.yaml`, `links.yaml`, `app/engine/` |
| 쓰기에 규칙이 없다. 누가, 어떤 상태에서, 무엇을 바꿀 수 있는지가 코드 여기저기에 흩어진다 | 쓰기는 액션으로만 한다. 사용자, 입력, 대상, 권한, 사전조건을 차례로 검사하고, 거부되면 단계와 사유 코드를 돌려준다. 호출마다 결과와 상관없이 감사 로그를 남기고, 감사 로그는 고칠 수 없다 | `ontology/actions.yaml`, `app/action/`, `ops.audit_log` |
| 같은 상태를 두 곳에 두면 어긋난다 | `status`, `isResolved` 같은 값은 저장하지 않고 조회할 때 계산한다. 원본은 건드리지 않고 액션은 `ops`에만 쓰며, `core` 뷰가 둘을 합친다. 그래서 액션 결과가 다음 조회에 바로 나타나고, `ops`만 비우면 처음 상태로 돌아간다 | `db/10_core_views.sql`, 결정 6, 11, 12 |
| 접근 제어를 코드로 짜면 조회와 쓰기에서 따로 놀고, 바꿀 때마다 배포해야 한다 | 대상은 OpenMetadata 태그, 규칙은 `policies.yaml`로 나눈다. 조회 엔진과 액션 엔진이 같은 규칙을 쓰고, 보이지 않는 객체는 없는 객체와 같게(404) 다뤄 다른 회사 설비가 있다는 사실도 새지 않는다 | `ontology/policies.yaml`, `policy_tags.yaml`, `app/policy/`, 결정 22 |
| 사람이 쓰는 입구와 LLM이 쓰는 입구가 다르면 규칙도 둘이 된다 | API 하나에 실패 응답 모양도 하나다. LLM은 같은 API를 도구로 쓰고, 상태 코드와 상관없이 본문만 읽으면 된다 | `app/api/common.py`, [API 명세](docs/api.md) |
| 시각이 움직이면 같은 질문의 답이 실행할 때마다 달라진다 | 가상 시계로 현재 시각을 2016-01-01 06:00에 고정한다. 데모와 테스트, 평가가 같은 답을 기대할 수 있다 | `app/clock.py`, 결정 7 |

## 시스템 구조

![시스템 구조](docs/diagrams/architecture.png)

- **스펙이 동작을 정한다.** 서버는 띄울 때 `ontology/*.yaml`을 한 번 읽고 검증한다. 스펙이나 정책이 틀리면 서버가 뜨지 않는다.
- **요청은 라우터로 들어온다.** 조회 API와 액션 API가 요청을 받고, 둘이 함께 쓰는 공통 부분(`app/api/common.py`)을 `Depends`로 부른다. 공통 부분은 요청마다 DB 연결 하나를 열고, `X-User-Id`로 사용자를 찾고(역할은 서버가 찾는다), 실패 응답을 같은 모양으로 만든다.
- **조회 엔진(`app/engine/`)** 은 객체, 링크, 시계열을 SQL로 읽는다. 파생 속성은 조회할 때 계산하고, 실행자 정책(벤더 행 필터)을 SQL 안에 넣으므로 링크나 파생 속성을 거쳐도 다른 회사 행이 섞이지 않는다.
- **액션 엔진(`app/action/`)** 은 `actions.yaml`대로 검사하고 통과하면 `ops`에 쓴다. 사전조건이 객체, 링크, 파생 속성을 읽을 때는 조회 엔진에 맡긴다. 그래서 조회와 액션이 같은 값을 본다.
- **정책(`app/policy/`)** 은 OpenMetadata 태그 스냅샷(대상)과 규칙을 합쳐, 조회 엔진에는 행 필터와 가림으로, 액션 엔진에는 대상이 보이는지 여부로 같은 규칙을 준다. API는 실행 중에 OpenMetadata를 부르지 않는다.

## 요청 흐름

![요청 흐름](docs/diagrams/request-flow.png)

- **조회**: 라우터(세션, 사용자 확인) → 실행자 정책 적용 → 쿼리 검사 → SQL 생성 → 읽기 전용 스냅샷 하나에서 `total`과 `items`를 읽는다.
- **액션**: 라우터는 세션만 열고 본문을 액션 엔진에 넘긴다. 사용자 확인도 엔진이 한다(401도 감사 로그에 남기려고). 엔진은 사용자, 액션, 입력, 대상 → 권한 → 사전조건 → 실행 순서로 검사한다. 어디서 거부되든 아무것도 쓰지 않고, 감사 로그 한 행과 `actionId`를 남긴다.
- **폐루프**: 액션은 `ops`에 쓰고, 다음 조회에서 파생 속성이 다시 계산되어 HIGH 목록에서 빠지거나 `READY`가 된다. 다음 액션의 사전조건도 그 값을 본다.
- **정책 변경**: OpenMetadata에서 태그를 바꾸고 `make om-tags`로 스냅샷을 받은 뒤 서버를 다시 띄우면, 코드를 고치지 않아도 보이는 범위가 바뀐다.

두 그림의 원본은 [docs/diagrams/architecture.drawio](docs/diagrams/architecture.drawio)(페이지 2개)이고, draw.io로 열어 고친다.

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
- 연결 설정은 `app/db.py`를 따른다 (환경 변수, `infra/.env`, 기본값 순)
- 요청마다 DB 연결을 하나 열고 닫는다. 조회 정책(`ontology/policies.yaml`)은 서버를 띄울 때 읽고, 틀렸으면 서버가 뜨지 않는다
- 액션은 `ops` 스키마에만 쓴다. 데모를 처음부터 다시 하려면 `data/load.py`를 다시 실행한다

## 문서

- [협업 규칙](CONTRIBUTING.md): 브랜치, 커밋, PR, 리뷰
- [표기 규칙](docs/conventions.md): 이름, 코드 값, DB, API
- [API 명세](docs/api.md): 공통 규칙, 조회 API, 액션 API, 감사 로그 API
- [결정 기록](docs/decisions.md): 팀에서 정한 것과 아직 정하지 않은 것
