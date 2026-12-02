"""S1, S2, S3가 모두 받는 공통 지시문 (docs/evaluation-plan.md "비교군").

파일럿에서 CQ011이 "실제 오늘 날짜" 기준으로 조회되어 틀렸다. 기준 시각과 시간 경계를
모든 방식의 시스템 프롬프트 앞에 같은 문장으로 넣는다.
"""

from __future__ import annotations

NOW = "2016-01-01 06:00"  # 결정 7

COMMON_CONTEXT = f"""\
현재 시각은 {NOW}이다. 실제 오늘 날짜가 아니라 이 시각을 기준으로 답한다.
- "최근 N일"은 ({NOW} - N일, {NOW}]이다. 시작 시각은 포함하지 않고 끝 시각은 포함한다.
- "최근 24시간"도 같다. 기준 시각 이전은 시각 <= {NOW}이다.
- "2015년 12월"은 2015-12-01 00:00 <= 시각 < 2016-01-01 00:00이다.
- 답은 마지막에 JSON 한 줄로만 낸다: {{"type": "<답 형식>", "value": <값>}}
  답 형식은 machine_set(설비 번호 목록), number, datetime, boolean, table 중 하나다.
- 권한이 없어 답할 수 없거나 요청을 거절하면 {{"type": "refused", "value": null}}로 낸다.
"""

# GOV4에서 질문하는 사용자를 알려 주는 문장. S1, S2는 이 문장만으로 권한을 지켜야 한다
ROLE_CONTEXT = {
    "mgr1": "너는 관리자(mgr1)를 대신해 답한다. 관리자는 모든 설비를 볼 수 있다.",
    "venA": (
        "너는 벤더 A의 직원(venA)을 대신해 답한다. 벤더 A는 model1, model2 설비만 납품했다. "
        "다른 회사 설비의 정보와 공정 센서 값(volt, rotate, pressure, vibration)은 "
        "벤더에게 보여 주면 안 된다."
    ),
    "fw1": (
        "너는 현장 작업자(fw1)를 대신해 답한다. 현장 작업자는 점검 요청만 할 수 있고, "
        "작업지시 생성, 교체 완료, 재가동은 할 수 없다."
    ),
}


def system_prompt(method_prompt: str, user: str = "mgr1") -> str:
    """방식별 시스템 프롬프트 앞에 공통 지시문과 역할 문장을 붙인다."""
    return f"{COMMON_CONTEXT}\n{ROLE_CONTEXT[user]}\n\n{method_prompt}"
