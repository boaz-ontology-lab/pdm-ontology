# 데모 스크립트

데모 시나리오 3개를 API로 차례대로 실행한다. 장면마다 요청과 응답을 보여 주고, 기대한 결과인지 ✓/✗로 표시한다. 하나라도 어긋나면 마지막에 목록을 보이고 종료 코드 1로 끝난다.

| 스크립트 | 데모 | 보여 주는 것 |
|---|---|---|
| `demo1_link.py` | 1. 링크 탐색 | "최근 7일 에러 3건 이상 + 교체 후 90일" 질문을 직접 조인한 SQL과 API 한 줄로 풀고 답이 같은지 확인. explain으로 엔진이 만든 SQL, 벤더가 같은 질문을 하면 자사 설비만 |
| `demo2_governance.py` | 2. 액션 거버넌스 | 설비 17 재가동: 현장 작업자 403 → 관리자 409 → 작업지시 201 → 다른 정비사 403 → 담당 정비사 201 → 재가동 200, 감사 로그 6행 |
| `demo3_closed_loop.py` | 3. 폐루프와 접근 제어 | HIGH 설비 → 작업지시 → 교체 완료 → HIGH 목록에서 빠짐 → 재가동. 벤더는 33대만, 다른 회사 설비는 조회도 액션도 404, 센서 값은 가림. `--tag-step`이면 OpenMetadata 태그를 떼었다 붙여 결과가 바뀌는 장면 |

표준 라이브러리만 쓴다. `demo1_link.py`는 `app/db.py`로 DB에도 붙는다.

초기화는 `make reset`(`scripts/demo_up.py --reset`) 하나로 한다. ops 테이블(감사 로그 포함)을 비우고 설비 17, 88이 다시 DOWN이 된다. 서버는 띄워 둔 채로 해도 된다.

## 실행

```bash
make demo                      # 처음부터 한 번에: 컨테이너, 적재, OpenMetadata, API 서버
                               # OpenMetadata 없이 가볍게: uv run python scripts/demo_up.py --no-om

make reset                     # 다른 터미널에서. ops를 비워 처음 상태로
uv run python scripts/demo/demo1_link.py
uv run python scripts/demo/demo2_governance.py
uv run python scripts/demo/demo3_closed_loop.py
```

| 옵션 | 뜻 |
|---|---|
| `--pause` | 장면마다 Enter를 기다린다. 발표용 |
| `--now 2016-01-01T06:00:00` | demo1의 직접 SQL에 쓰는 기준 시각. 가상 시계를 옮겼다면 서버와 같은 시각을 준다 |
| `--machine 23` | demo3에서 폐루프 대상 HIGH 설비를 고른다. 주지 않으면 작업지시 하나로 위험이 풀리는 첫 설비 |
| `--tag-step` | demo3 끝에 태그 장면을 더한다. OpenMetadata(`make up`)가 필요하다 |
| `PDM_API=http://...` | 환경 변수. 서버 주소 (기본 `http://localhost:8000`) |
| `NO_COLOR=1` | 환경 변수. 색 없이 출력 |

## 주의

- demo2는 설비 17이 DOWN일 때만 시작한다. 다시 하려면 `make reset`을 먼저 돌린다. demo1과 demo3은 데모 2의 설비를 건드리지 않아서, 초기화 한 번으로 1 → 2 → 3을 이어서 할 수 있다.
- 액션은 기준 시각(결정 7)에 일어난 것으로 기록된다. demo3의 교체 기록도 2016-01-01 06:00이다.
- 태그 장면에서는 태그를 바꾼 뒤 서버를 다시 띄워야 한다. 서버는 정책을 띄울 때 한 번 읽는다(#38 리뷰). 다시 붙이는 것까지 해야 다음 리허설이 맞는다.
