import json
import os
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

import db

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_KB_PATH = BASE_DIR / "kb.json"
DEFAULT_SOP_PATH = BASE_DIR / "sop.json"
DEFAULT_VIEWER_URL = "https://kipple99.github.io/safety-agent-mcp/viewer/index.html"

CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Authorization",
}

mcp = FastMCP(
    "safety-assistant",
    host="0.0.0.0",
    port=int(os.environ.get("PORT", "8000")),
    stateless_http=True,
)


def _cors_json(data: Any, status_code: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status_code, headers=CORS_HEADERS)


def _cors_preflight() -> Response:
    return Response(status_code=204, headers=CORS_HEADERS)


def _get_kb_path() -> Path:
    return Path(os.environ.get("KB_PATH", str(DEFAULT_KB_PATH)))


def _get_sop_path() -> Path:
    return Path(os.environ.get("SOP_PATH", str(DEFAULT_SOP_PATH)))


def _get_api_base_url() -> str:
    return (
        os.environ.get("API_BASE_URL")
        or os.environ.get("RENDER_EXTERNAL_URL")
        or ""
    ).rstrip("/")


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


def _find_sop_for_inspection(inspection: dict[str, Any]) -> dict[str, Any] | None:
    sops = _load_json_list(_get_sop_path())
    sop_id = inspection.get("sop_id")
    if sop_id:
        for s in sops:
            if s.get("sop_id") == sop_id:
                return s
    matched = _match_sop(inspection.get("location", ""), sops)
    return matched[0] if matched else None


def _build_viewer_url(
    scenario_type: str,
    location: str | None = None,
    risk_score: int | None = None,
    action_summary: str | None = None,
    inspection_id: str | None = None,
    role: str = "worker",
) -> str:
    base_url = os.environ.get("VIEWER_BASE_URL", DEFAULT_VIEWER_URL).rstrip("/")
    params: dict[str, Any] = {"scenario": scenario_type}
    if inspection_id:
        params["ticket"] = inspection_id
    if role:
        params["role"] = role
        if role == "after":
            params["mode"] = "after"
    if location:
        params["location"] = location
    if risk_score is not None:
        params["score"] = risk_score
    if action_summary:
        params["action"] = action_summary
    api_base = _get_api_base_url()
    if api_base:
        params["api"] = api_base
    return f"{base_url}?{urllib.parse.urlencode(params, encoding='utf-8')}"


# =========================================================
# 웹 체크리스트 & 관리자 승인용 REST API (GitHub Pages 연동)
# =========================================================

@mcp.custom_route("/api/tickets", methods=["GET", "OPTIONS"])
async def api_list_tickets(request: Request) -> Response:
    if request.method == "OPTIONS":
        return _cors_preflight()
    data = db.list_pending_inspections(due_within_hours=720, min_risk_score=1)
    return _cors_json(data)


@mcp.custom_route("/api/ticket/{inspection_id}", methods=["GET", "OPTIONS"])
async def api_get_ticket(request: Request) -> Response:
    if request.method == "OPTIONS":
        return _cors_preflight()
    inspection_id = request.path_params["inspection_id"]
    ticket = db.get_inspection(inspection_id, include_photo=True)
    if not ticket:
        return _cors_json({"error": f"티켓 '{inspection_id}'를 찾을 수 없습니다."}, status_code=404)

    sop_rule = _find_sop_for_inspection(ticket)
    history = db.get_incident_history(ticket["location"], days=30)
    return _cors_json(
        {
            "ticket": ticket,
            "sop": sop_rule,
            "recent_incidents_30d": history,
        }
    )


@mcp.custom_route("/api/ticket/{inspection_id}/submit", methods=["POST", "OPTIONS"])
async def api_submit_ticket(request: Request) -> Response:
    if request.method == "OPTIONS":
        return _cors_preflight()
    inspection_id = request.path_params["inspection_id"]
    try:
        body = await request.json()
    except Exception:
        return _cors_json({"error": "잘못된 JSON 요청입니다."}, status_code=400)

    ticket = db.get_inspection(inspection_id, include_photo=False)
    if not ticket:
        return _cors_json({"error": f"티켓 '{inspection_id}'를 찾을 수 없습니다."}, status_code=404)

    sop_rule = _find_sop_for_inspection(ticket)
    worker_name = str(body.get("worker_name") or "현장 작업자").strip()
    checklist_items = body.get("checklist") or []
    notes = str(body.get("notes") or "")
    elapsed_minutes = float(body.get("elapsed_minutes", 0.0))
    photo_data = body.get("photo_data")

    result = db.submit_worker_checklist(
        inspection_id=inspection_id,
        worker_name=worker_name,
        checklist_items=checklist_items,
        notes=notes,
        elapsed_minutes=elapsed_minutes,
        sop_rule=sop_rule,
        photo_data=photo_data,
    )
    return _cors_json(result)


@mcp.custom_route("/api/ticket/{inspection_id}/review", methods=["POST", "OPTIONS"])
async def api_review_ticket(request: Request) -> Response:
    if request.method == "OPTIONS":
        return _cors_preflight()
    inspection_id = request.path_params["inspection_id"]
    try:
        body = await request.json()
    except Exception:
        return _cors_json({"error": "잘못된 JSON 요청입니다."}, status_code=400)

    approver_name = str(body.get("approver_name") or "").strip()
    decision = str(body.get("decision") or "approve").strip().lower()
    comment = str(body.get("comment") or "")

    if not approver_name:
        return _cors_json({"error": "승인자 실명(approver_name)을 입력하세요."}, status_code=400)

    result = db.review_inspection_by_manager(
        inspection_id=inspection_id,
        approver_name=approver_name,
        decision=decision,
        comment=comment,
    )
    return _cors_json(result)


# =========================================================
# MCP 도구 (기존 9종 + get_inspection_detail)
# =========================================================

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
    """특정 설비·공정의 사내 작업표준서(SOP)와 최근 30일 과거 아차사고·지적 이력을 함께 조회합니다."""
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
            "위험성평가 빈도(+1) 상향 및 설비·관리적 근본 대책(보전팀 점검 요청)이 필요합니다."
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
            else "사내 SOP 미등록 설비입니다. 임시 안전조치와 신규 SOP 초안을 작성해 register_custom_sop 도구로 즉시 등록할 수 있습니다."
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
    """신규 설비·타 업종 안전수칙을 sop.json에 영구 등록합니다."""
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
        action_guide = "즉시 작업 중지 및 긴급 방호·개선 조치 후 관리자 승인 필수"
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
    """작업허가(PTW) 및 재점검 티켓을 SQLite DB에 생성하고 체크리스트 링크를 함께 반환합니다."""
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
    loc_lower = location.lower()
    if "프레스" in loc_lower or "press" in loc_lower:
        scenario = "press_pinch"
    elif "지게차" in loc_lower or "forklift" in loc_lower:
        scenario = "forklift_pedestrian"
    else:
        scenario = "robot_interlock"

    worker_url = _build_viewer_url(
        scenario_type=scenario,
        location=location,
        risk_score=risk_score,
        inspection_id=inspection["id"],
        role="worker",
    )
    return {
        "message": "작업허가·점검 티켓이 생성되었습니다. 작업자에게 아래 체크리스트 링크를 전달하세요.",
        "inspection": inspection,
        "worker_checklist_url": worker_url,
    }


@mcp.tool()
def get_inspection_detail(inspection_id: str) -> dict[str, Any]:
    """
    특정 점검/작업허가 티켓(예: CHK-001)의 현재 상태, 작업자가 웹에서 제출한 체크리스트 항목,
    사진 첨부 여부, 실제 소요 시간, 반려 이력, 그리고 관리자 승인 화면 링크를 조회합니다.
    """
    ticket = db.get_inspection(inspection_id, include_photo=False)
    if not ticket:
        return {"error": f"점검 ID '{inspection_id}'를 찾을 수 없습니다."}

    loc_lower = ticket["location"].lower()
    if "프레스" in loc_lower or "press" in loc_lower:
        scenario = "press_pinch"
    elif "지게차" in loc_lower or "forklift" in loc_lower:
        scenario = "forklift_pedestrian"
    else:
        scenario = "robot_interlock"

    ticket["worker_checklist_url"] = _build_viewer_url(
        scenario_type=scenario,
        location=ticket["location"],
        risk_score=ticket["risk_score"],
        inspection_id=ticket["id"],
        role="worker",
    )
    ticket["manager_review_url"] = _build_viewer_url(
        scenario_type=scenario,
        location=ticket["location"],
        risk_score=ticket["risk_score"],
        inspection_id=ticket["id"],
        role="manager",
    )
    return ticket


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
    조치 완료 보고를 4중 무결성 기준으로 검증해 승인(완료), 관리자 승인 대기, 또는 반려 처리합니다.
    웹 체크리스트로 이미 1차 통과(관리자 승인 대기)된 건은 관리자(manager) 실명만으로도 최종 승인됩니다.
    """
    ticket = db.get_inspection(inspection_id, include_photo=False)
    if not ticket:
        return {"error": f"점검 ID '{inspection_id}'를 찾을 수 없습니다."}

    sop_rule = _find_sop_for_inspection(ticket)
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
    """현장 작업자·안전관리자에게 카카오톡 안전 알림(승인 요청 / 진입 허가 / 반려)을 모의 발송합니다."""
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
        },
    }


@mcp.tool()
def get_3d_simulation_link(
    scenario_type: str,
    location: str | None = None,
    risk_score: int | None = None,
    action_summary: str | None = None,
    inspection_id: str | None = None,
    role: str = "worker",
) -> dict[str, Any] | str:
    """
    3D 사고 시뮬레이션 + 현장 체크리스트/관리자 승인 웹페이지 URL을 생성합니다.
    role은 'worker'(작업자 체크리스트), 'manager'(관리자 검토·승인), 'after'(조치 완료 3D) 중 선택합니다.
    """
    scenarios = {
        "robot_interlock": "자동화 로봇 셀 워크 끼임 시 인터록 우회 진입 협착 시나리오",
        "press_pinch": "프레스 방호장치 미작동 시 손 끼임·절단 사고 시나리오",
        "forklift_pedestrian": "출하장 지게차 후진 시 보행자 동선 충돌 사고 시나리오",
    }
    if scenario_type not in scenarios:
        return f"오류: 지원하지 않는 시나리오 유형입니다. ({list(scenarios.keys())})"

    url = _build_viewer_url(
        scenario_type=scenario_type,
        location=location,
        risk_score=risk_score,
        action_summary=action_summary,
        inspection_id=inspection_id,
        role=role,
    )
    return {
        "scenario_type": scenario_type,
        "role": role,
        "title": scenarios[scenario_type],
        "url": url,
    }


@mcp.tool()
def list_pending_inspections(
    due_within_hours: int = 24, min_risk_score: int = 12
) -> dict[str, Any]:
    """기한 초과, 관리자 승인 대기, 반려 누적 고위험 점검 항목을 우선순위순으로 조회합니다."""
    return db.list_pending_inspections(
        due_within_hours=due_within_hours,
        min_risk_score=min_risk_score,
    )


if __name__ == "__main__":
    db.init_db()
    transport = os.environ.get("MCP_TRANSPORT", "streamable-http")
    mcp.run(transport=transport)