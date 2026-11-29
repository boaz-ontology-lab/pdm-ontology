"""가상 시계 (#28). 코드 전체가 이 now()를 "현재 시각"으로 쓴다.

현재 시각은 2016-01-01 06:00에 고정한다 (결정 7). 시간대 없는 datetime이다.
`datetime.now()`를 직접 부르지 않는다 (docs/conventions.md 6절).

엔진은 시계를 함수로 받는다 (`QueryEngine(..., clock=now)`, `ActionEngine(..., clock=now)`).
테스트에서 다른 시각이 필요하면 `clock=lambda: datetime(...)`을 넘긴다.

시각을 앞으로 돌리는 기능은 두지 않는다.
- "재가동 이후에 끝난 작업지시"는 시각이 아니라 작업지시 번호로 가린다 (결정 21).
  시각이 멈춰 있어도 수리와 재가동을 몇 번이고 반복할 수 있다.
- riskLevel, errorCount7d, 데모 시나리오와 테스트 기대값이 모두 06:00을 전제로 한다.
  시각이 움직이면 같은 질문의 답이 실행할 때마다 달라진다.
"""

from datetime import datetime

BASE_TIME = datetime(2016, 1, 1, 6, 0)


def now() -> datetime:
    return BASE_TIME
