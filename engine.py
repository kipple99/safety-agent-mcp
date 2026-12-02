# ./engine.py
from typing import Any


def calc_risk_assessment(hazard: str, freq: int, severity: int) -> dict[str, Any]:
    """
    5x4 위험성평가 매트릭스(빈도 1~5 x 강도 1~4, 최대 20점)로 위험성 점수와 등급을 산출한다.
    - 16~20점: 매우 높음 (작업중지 권고)
    - 12~15점: 높음 (즉시 개선 필요)
    - 6~11점: 보통 (계획적 개선)
    - 1~5점: 낮음 (현 상태 유지 및 관리)
    """
    if not isinstance(hazard, str) or not hazard.strip():
        raise ValueError("위험요소 설명(hazard)은 비어 있을 수 없습니다.")

    if isinstance(freq, bool) or not isinstance(freq, int) or not (1 <= freq <= 5):
        raise ValueError(f"빈도(freq)는 1 이상 5 이하의 정수여야 합니다. (입력값: {freq})")

    if isinstance(severity, bool) or not isinstance(severity, int) or not (1 <= severity <= 4):
        raise ValueError(f"강도(severity)는 1 이상 4 이하의 정수여야 합니다. (입력값: {severity})")

    score = freq * severity

    if score >= 16:
        grade = "매우 높음"
        action_guide = "즉시 작업 중지 및 긴급 방호·개선 조치 후 재가동"
        alert_recommended = True
    elif score >= 12:
        grade = "높음"
        action_guide = "즉시 개선 조치 수립 및 단기 내 재점검 실시"
        alert_recommended = True
    elif score >= 6:
        grade = "보통"
        action_guide = "개선 대책 수립 후 정기 점검 일정에 반영"
        alert_recommended = False
    else:
        grade = "낮음"
        action_guide = "현 안전관리 상태 유지 및 일상 점검 지속"
        alert_recommended = False

    return {
        "hazard": hazard.strip(),
        "freq": freq,
        "severity": severity,
        "score": score,
        "max_score": 20,
        "grade": grade,
        "action_guide": action_guide,
        "alert_recommended": alert_recommended,
    }