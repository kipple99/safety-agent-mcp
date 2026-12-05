import json
import os
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

import db

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_KB_PATH = BASE_DIR / "kb.json"
DEFAULT_SOP_PATH = BASE_DIR / "sop.json"
DEFAULT_VIEWER_URL = "https://example.com/viewer"

mcp = FastMCP(
    "safety-assistant",
    host="0.0.0.0",
    port=int(os.environ.get("PORT", "8000")),
    stateless_http=True,
)


def _get_kb_path() -> Path:
    return Path(os.environ.get("KB_PATH", str(DEFAULT_KB_PATH)))


def _get_sop_path() -> Path:
    return Path(os.environ.get("SOP_PATH", str(DEFAULT_SOP_PATH)))


def _load_json_list(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig") as f:
        data = json.load(f)
    return data if isinstance(data, list) else []


def _save_json_list(path: Path, items: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)


def _match_sop(query: str, sops: list[dict[str, Any]]) -> list[dict[str, Any]]:
    q = query.strip().lower()
    if not q:
        return []
    tokens = [t for t in q.replace(",", " ").split() if len(t) >= 2]
    scored = []
    for sop in sops:
        score = 0
        sop_id = str(sop.get("sop_id", "")).lower()
        name = str(sop.get("facility_name", "")).lower()
        keywords = [str(k).lower() for k in sop.get("facility_keywords", [])]

        if q == sop_id:
            score += 50
        if q in name or name in q:
            score += 20
        for tok in tokens:
            if tok in name:
                score += 8
            for kw in keywords:
                if tok in kw or kw in tok:
                    score += 6
        if score > 0:
            scored.append((score, sop))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [item[1] for item in scored]


@mcp.tool()
def kb_search_law(keywords: list[str]) -> dict[str, Any] | str:
    """검증된 산업안전보건법·기준 규칙 지식베이스(kb.json)에서 관련 법령 근거를 검색합니다."""
    try:
        kb_items = _load_json_list(_get_kb_path())
    except Exception as e:
        return f"오류: 지식베이스를 불러오는 중 문제가 발생했습니다. ({e})"

    cleaned = [k.strip() for k in keywords if k and k.strip()]
    if not cleaned:
        return "관련 법령 근거: 내부 지식베이스 미등록(확인 필요)"

    scored: list[dict[str, Any]] = []
    for item in kb_items:
        haystack = " ".join(
            [
                str(item.get("hazard_type", "")),
                str(item.get("description", "")),
                str(item.get("accident_type", "")),
                str(item.get("source", "")),
                str(item.get("recommendation", "")),
            ]
        ).lower()
        score = 0
        for kw in cleaned:
            kw_low = kw.lower()
            if kw_low in str(item.get("hazard_type", "")).lower():
                score += 6
            if kw_low in str(item.get("description", "")).lower():
                score += 4
            if kw_low in haystack:
                score += 2
        if score > 0:
            entry = dict(item)
            entry["match_score"] = score
            scored.append(entry)

    if not scored:
        return "관련 법령 근거: 내부 지식베이스 미등록(확인 필요)"

    scored.sort(key=lambda x: x["match_score"], reverse=True)
    top = scored[:3]
    return {
        "query_keywords": cleaned,
        "count": len(top),
        "results": top,
    }


@mcp.tool()
def get_facility_context(facility_query: str) -> dict[str, Any]:
    """
    특정 설비·공정의 사내 작업표준서(SOP)와 최근 30일 과거 아차사고·지적 이력을 함께 조회합니다.
    미등록 설비인 경우 is_registered=False를 반환하며, 신규 SOP 초안 등록이 가능함을 안내합니다.
    """
    try:
        sops = _load_json_list(_get_sop_path())
    except Exception as e:
        return {"error": f"SOP 파일을 불러오는 중 오류가 발생했습니다: {e}"}

    matched_sops = _match_sop(facility_query, sops)
    history = db.get_incident_history(facility_query, days=30)

    formal_check_hits = sum(1 for h in history if h.get("was_formal_check"))
    recurrence_warning = len(history) >= 2 or formal_check_hits >= 1

    warning_note = None
    if recurrence_warning:
        warning_note = (
            f"최근 30일 내 유사 이력 {len(history)}건(형식적 종결 후 재발 {formal_check_hits}건)이 감지되었습니다. "
            "위험성평가 빈도(+1) 상향 및 단순 주의가 아닌 설비·관리적 근본 대책 수립이 필요합니다."
        )

    return {
        "query": facility_query,
        "is_registered": len(matched_sops) > 0,
        "matched_sops": matched_sops[:2],
        "recent_incidents_30d": history,
        "incident_count_30d": len(history),
        "recurrence_warning": recurrence_warning,
        "warning_note": warning_note,
        "unregistered_hint": (
            None
            if matched_sops
            else "사내 SOP 미등록 설비입니다. 공학적 임시 안전조치와 신규 SOP 초안을 작성해 관리자 승인 후 register_custom_sop 도구로 즉시 등록할 수 있습니다."
        ),
    }


@mcp.tool()
def register_custom_sop(
    facility_name: str,
    facility_keywords: list[str],
    normal_rule: str,
    quick_options: list[str],
    exception_condition: str,
    min_action_minutes: int,
    required_evidences: list[str],
    require_manager_approval_score: int = 16,
) -> dict[str, Any]:
    """
    공장 매뉴얼 텍스트에서 추출하거나 돌발 상황에서 새로 작성한 설비별 작업표준서(SOP)를
    sop.json에 영구 등록합니다. 등록 즉시 get_facility_context와 조치 검증에 반영됩니다.
    """
    if not facility_name.strip() or not normal_rule.strip():
        return {"error": "설비명(facility_name)과 정상 작업 기준(normal_rule)은 필수입니다."}
    if min_action_minutes < 1:
        min_action_minutes = 1

    sop_path = _get_sop_path()
    try:
        sops = _load_json_list(sop_path)
    except Exception as e:
        return {"error": f"기존 SOP 파일 로드 실패: {e}"}

    custom_count = sum(1 for s in sops if str(s.get("sop_id", "")).startswith("SOP-CUSTOM-"))
    new_sop_id = f"SOP-CUSTOM-{custom_count + 1:03d}"

    new_sop = {
        "sop_id": new_sop_id,
        "facility_keywords": [k.strip() for k in facility_keywords if k and k.strip()],
        "facility_name": facility_name.strip(),
        "normal_rule": normal_rule.strip(),
        "quick_options": [o.strip() for o in quick_options if o and o.strip()],
        "exception_condition": exception_condition.strip(),
        "min_action_minutes": int(min_action_minutes),
        "require_manager_approval_score": int(require_manager_approval_score),
        "required_evidences": [e.strip() for e in required_evidences if e and e.strip()],
        "registered_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }

    sops.append(new_sop)
    _save_json_list(sop_path, sops)

    return {
        "message": f"신규 사내 SOP({new_sop_id})가 성공적으로 등록되었습니다.",
        "sop": new_sop,
        "total_sop_count": len(sops),
    }


@mcp.tool()
def calc_risk_assessment(hazard: str, freq: int, severity: int) -> dict[str, Any] | str:
    """고용노동부·KOSHA 5×4 빈도·강도법 기준으로 위험성 점수와 등급을 산출합니다."""
    if not isinstance(freq, int) or not (1 <= freq <= 5):
        return f"오류: 빈도(freq)는 1 이상 5 이하의 정수여야 합니다. (입력값: {freq})"
    if not isinstance(severity, int) or not (1 <= severity <= 4):
        return f"오류: 강도(severity)는 1 이상 4 이하의 정수여야 합니다. (입력값: {severity})"

    score = freq * severity
    if score >= 16:
        grade = "매우 높음"
        action_guide = "즉시 작업 중지 및 긴급 방호·개선 조치 후 재가동"
    elif score >= 12:
        grade = "높음"
        action_guide = "당일 즉시 개선 조치 및 관리자 확인 필요"
    elif score >= 6:
        grade = "보통"
        action_guide = "개선 계획 수립 및 정기 점검 반영"
    else:
        grade = "낮음"
        action_guide = "현 안전상태 유지 및 일상 점검 지속"

    return {
        "hazard": hazard,
        "freq": freq,
        "severity": severity,
        "score": score,
        "max_score": 20,
        "grade": grade,
        "action_guide": action_guide,
        "alert_recommended": score >= 12,
    }


@mcp.tool()
def register_inspection_schedule(
    title: str,
    location: str,
    due_at: str,
    risk_score: int,
    sop_id: str | None = None,
) -> dict[str, Any] | str:
    """재점검 및 개선 확인 일정을 SQLite DB에 등록합니다. due_at은 'YYYY-MM-DD HH:MM' 형식입니다."""
    try:
        datetime.strptime(due_at, "%Y-%m-%d %H:%M")
    except ValueError:
        return f"오류: due_at은 'YYYY-MM-DD HH:MM' 형식이어야 합니다. (입력값: {due_at})"

    inspection = db.add_inspection(
        title=title,
        location=location,
        due_at=due_at,
        risk_score=risk_score,
        sop_id=sop_id,
    )
    return {
        "message": "점검 일정이 성공적으로 등록되었습니다.",
        "inspection": inspection,
    }


@mcp.tool()
def verify_and_close_inspection(
    inspection_id: str,
    action_taken: str,
    submitted_evidences: list[str],
    elapsed_minutes: float | None = None,
    actor_role: str = "worker",
    approver_name: str | None = None,
) -> dict[str, Any]:
    """
    조치 완료 보고를 4중 무결성 기준(최소 물리 소요 시간, SOP 필수 증빙, 16점 이상 관리자 2단계 승인,
    반복 반려 감사 플래그)으로 검증해 승인(완료), 관리자 승인 대기, 또는 반려 처리합니다.
    actor_role은 'worker' 또는 'manager'입니다.
    """
    db.init_db()
    conn = db.get_connection()
    cur = conn.cursor()
    cur.execute("SELECT sop_id, location FROM inspections WHERE id = ?", (inspection_id,))
    row = cur.fetchone()
    conn.close()

    if not row:
        return {"error": f"점검 ID '{inspection_id}'를 찾을 수 없습니다."}

    sops = _load_json_list(_get_sop_path())
    sop_rule = None
    if row["sop_id"]:
        for s in sops:
            if s.get("sop_id") == row["sop_id"]:
                sop_rule = s
                break
    if sop_rule is None:
        matched = _match_sop(row["location"], sops)
        if matched:
            sop_rule = matched[0]

    return db.verify_and_close_inspection(
        inspection_id=inspection_id,
        action_taken=action_taken,
        submitted_evidences=submitted_evidences,
        sop_rule=sop_rule,
        elapsed_minutes=elapsed_minutes,
        actor_role=actor_role,
        approver_name=approver_name,
    )


@mcp.tool()
def send_kakao_alert(recipient: str, message: str, risk_level: str) -> dict[str, Any]:
    """현장 담당자·관리자에게 안전 알림 메시지를 모의(MOCK) 발송하고 미리보기와 로그를 반환합니다."""
    sent_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    preview = (
        "━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "[카카오톡 안전알림 미리보기]\n"
        f"수신자: {recipient}\n"
        f"위험등급: {risk_level}\n"
        "────────────────────────\n"
        f"{message}\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━"
    )
    return {
        "preview": preview,
        "delivery_log": {
            "mode": "MOCK",
            "status": "SIMULATED_SENT",
            "recipient": recipient,
            "risk_level": risk_level,
            "sent_at": sent_at,
            "note": "모의 발송 모드입니다. 실제 카카오톡/카카오워크 전송은 빌더 연동 확인 후 활성화됩니다.",
        },
    }


@mcp.tool()
def find_nearby_emergency(
    location_query: str,
    category: str = "응급실",
    limit: int = 3,
) -> dict[str, Any]:
    """
    카카오맵 로컬 키워드 검색 API를 활용해 현장 인근 응급실·수지접합 병원·소방서 등을 조회합니다.
    KAKAO_REST_API_KEY가 없거나 호출 실패 시에도 카카오맵 검색 링크와 응급 대응 가이드를 반환합니다.
    """
    safe_limit = max(1, min(int(limit), 5))
    search_keyword = f"{location_query.strip()} {category.strip()}".strip()
    kakao_map_search_url = (
        "https://map.kakao.com/?q=" + urllib.parse.quote(search_keyword)
    )
    api_key = os.environ.get("KAKAO_REST_API_KEY", "").strip()

    if not api_key:
        return {
            "mode": "FALLBACK_NO_API_KEY",
            "query": search_keyword,
            "emergency_numbers": {"fire_rescue": "119", "medical_consult": "1339"},
            "kakao_map_search_url": kakao_map_search_url,
            "places": [],
            "guidance": (
                "KAKAO_REST_API_KEY가 미설정 상태입니다. 중대·응급 상황 시 즉시 119에 신고하고, "
                "제공된 카카오맵 검색 링크로 인근 응급실·수지접합 병원을 확인하세요."
            ),
        }

    endpoint = (
        "https://dapi.kakao.com/v2/local/search/keyword.json?query="
        + urllib.parse.quote(search_keyword)
        + f"&size={safe_limit}"
    )
    req = urllib.request.Request(
        endpoint,
        headers={"Authorization": f"KakaoAK {api_key}"},
        method="GET",
    )

    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        docs = payload.get("documents", [])
        places = [
            {
                "name": doc.get("place_name"),
                "category": doc.get("category_name"),
                "phone": doc.get("phone") or "정보 없음",
                "address": doc.get("road_address_name") or doc.get("address_name"),
                "place_url": doc.get("place_url"),
            }
            for doc in docs[:safe_limit]
        ]
        return {
            "mode": "KAKAO_LOCAL_API",
            "query": search_keyword,
            "emergency_numbers": {"fire_rescue": "119", "medical_consult": "1339"},
            "kakao_map_search_url": kakao_map_search_url,
            "count": len(places),
            "places": places,
        }
    except Exception as e:
        return {
            "mode": "FALLBACK_API_ERROR",
            "query": search_keyword,
            "emergency_numbers": {"fire_rescue": "119", "medical_consult": "1339"},
            "kakao_map_search_url": kakao_map_search_url,
            "places": [],
            "error": str(e),
            "guidance": "카카오 로컬 API 조회 중 오류가 발생했습니다. 119 신고 및 카카오맵 검색 링크를 바로 활용하세요.",
        }


@mcp.tool()
def get_3d_simulation_link(
    scenario_type: str,
    location: str | None = None,
    risk_score: int | None = None,
    action_summary: str | None = None,
) -> dict[str, Any] | str:
    """3D 사고 시나리오 시뮬레이션 뷰어 URL을 생성합니다. 설비명·위험점수·조치요약을 동적 파라미터로 전달합니다."""
    scenarios = {
        "robot_interlock": "자동화 로봇 셀 워크 끼임 시 인터록 우회 진입 협착 시나리오",
        "press_pinch": "프레스 방호장치 미작동 시 손 끼임·절단 사고 시나리오",
        "forklift_pedestrian": "출하장 지게차 후진 시 보행자 동선 충돌 사고 시나리오",
    }
    if scenario_type not in scenarios:
        return f"오류: 지원하지 않는 시나리오 유형입니다. ({list(scenarios.keys())})"

    base_url = os.environ.get("VIEWER_BASE_URL", DEFAULT_VIEWER_URL).rstrip("/")
    params: dict[str, Any] = {"scenario": scenario_type}
    if location:
        params["location"] = location
    if risk_score is not None:
        params["score"] = risk_score
    if action_summary:
        params["action"] = action_summary

    query_str = urllib.parse.urlencode(params, encoding="utf-8")
    return {
        "scenario_type": scenario_type,
        "title": scenarios[scenario_type],
        "url": f"{base_url}?{query_str}",
    }


@mcp.tool()
def list_pending_inspections(
    due_within_hours: int = 24, min_risk_score: int = 12
) -> dict[str, Any]:
    """기한 초과 및 임박한 고위험 미완료·반려 점검 항목을 조회합니다."""
    return db.list_pending_inspections(
        due_within_hours=due_within_hours,
        min_risk_score=min_risk_score,
    )


if __name__ == "__main__":
    db.init_db()  # 서버 재시작 시 SQLite DB 및 시드 데이터 자동 복구 보장
    transport = os.environ.get("MCP_TRANSPORT", "streamable-http")
    mcp.run(transport=transport)