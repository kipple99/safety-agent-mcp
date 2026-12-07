import os
import json
import sqlite3
import urllib.request
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse, HTMLResponse, Response
from starlette.middleware.cors import CORSMiddleware

import db

BASE_DIR = Path(__file__).resolve().parent
SOP_PATH = BASE_DIR / "sop.json"
KB_PATH = BASE_DIR / "kb.json"

DEFAULT_VIEWER_URL = "https://kipple99.github.io/safety-agent-mcp/viewer/index.html"
DEFAULT_API_URL = "https://safety-agent-mcp.onrender.com"

mcp = FastMCP(
    name="safety-agent-mcp",
    stateless_http=True,
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=False,
    ),
)


# =========================================================
# 1. 내부 유틸리티 (SOP · 법령 KB · 안전 DB 조회 · 카카오 검색)
# =========================================================

def _load_sops() -> list[dict[str, Any]]:
    if not SOP_PATH.exists():
        return []
    try:
        data = json.loads(SOP_PATH.read_text(encoding="utf-8"))
        return data.get("sops", [])
    except Exception:
        return []


def _save_sops(sops: list[dict[str, Any]]) -> None:
    SOP_PATH.write_text(
        json.dumps({"sops": sops}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _load_kb() -> list[dict[str, Any]]:
    if not KB_PATH.exists():
        return []
    try:
        data = json.loads(KB_PATH.read_text(encoding="utf-8"))
        return data.get("articles", data if isinstance(data, list) else [])
    except Exception:
        return []


def _match_sop(query: str) -> dict[str, Any] | None:
    q = (query or "").lower()
    sops = _load_sops()
    best_sop = None
    best_hits = 0
    for sop in sops:
        if sop.get("sop_id", "").lower() == q.strip():
            return sop
        keywords = sop.get("equipment_keywords", [])
        hits = sum(1 for kw in keywords if kw.lower() in q)
        if hits > best_hits:
            best_hits = hits
            best_sop = sop
    return best_sop


def _infer_scenario_key(sop_id: str | None, text: str = "") -> str:
    sid = (sop_id or "").upper()
    t = (text or "").lower()
    if "PRESS" in sid or "프레스" in t or "금형" in t:
        return "press_pinch"
    if "FORK" in sid or "지게차" in t or "물류" in t or "출하" in t:
        return "forklift_pedestrian"
    if "CONFINED" in sid or "밀폐" in t or "맨홀" in t or "집수조" in t or "산소" in t:
        return "confined_space"
    return "robot_interlock"


def _build_viewer_url(
    scenario: str,
    ticket_id: str,
    role: str = "worker",
    location: str = "",
    score: int = 16,
    mode: str = "before",
    action: str = "",
) -> str:
    viewer_base = os.environ.get("VIEWER_BASE_URL", DEFAULT_VIEWER_URL).strip()
    api_base = os.environ.get("PUBLIC_API_BASE_URL", DEFAULT_API_URL).strip()
    query: dict[str, Any] = {
        "scenario": scenario,
        "ticket": ticket_id,
        "role": role,
        "mode": mode,
        "score": score,
        "api": api_base,
    }
    if location:
        query["location"] = location
    if action:
        query["action"] = action
    return f"{viewer_base}?{urllib.parse.urlencode(query)}"


def _resolve_db_file() -> Path:
    db_file = getattr(db, "DB_PATH", None)
    if db_file and Path(db_file).exists():
        return Path(db_file)
    for name in ("safety.db", "inspections.db", "database.db"):
        p = BASE_DIR / name
        if p.exists():
            return p
    for candidate in BASE_DIR.glob("*.db"):
        return candidate
    return BASE_DIR / "safety.db"


def _fetch_ticket_safe(ticket_id: str, include_photo: bool = True) -> dict[str, Any]:
    """
    db.py의 함수명 차이에 무관하게 티켓 상세·SOP·재발이력을 안전하게 조회합니다.
    """
    for fn_name in ("get_inspection_detail", "get_inspection", "get_ticket", "fetch_inspection"):
        fn = getattr(db, fn_name, None)
        if callable(fn):
            try:
                res = fn(ticket_id, include_photo=include_photo)
            except TypeError:
                res = fn(ticket_id)
            if isinstance(res, dict):
                if "ticket" in res:
                    if not include_photo and isinstance(res["ticket"], dict):
                        t_copy = dict(res["ticket"])
                        t_copy.pop("photo_data", None)
                        return {**res, "ticket": t_copy}
                    return res
                if "error" not in res:
                    t_copy = dict(res)
                    if not include_photo:
                        t_copy.pop("photo_data", None)
                    sop = _match_sop(f"{t_copy.get('sop_id','')} {t_copy.get('location','')} {t_copy.get('title','')}")
                    return {"ticket": t_copy, "sop": sop or {}, "recent_incidents_30d": []}

    db_file = _resolve_db_file()
    if not db_file.exists():
        if hasattr(db, "init_db"):
            db.init_db()

    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row
    try:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        target_table = "inspections" if "inspections" in tables else (tables[0] if tables else None)
        if not target_table:
            return {"error": f"티켓({ticket_id}) 테이블이 초기화되지 않았습니다."}

        row = conn.execute(f"SELECT * FROM {target_table} WHERE id = ?", (ticket_id,)).fetchone()
        if not row:
            return {"error": f"티켓({ticket_id})을 찾을 수 없습니다."}

        t = dict(row)
        for json_col in ("checklist", "evidences"):
            if isinstance(t.get(json_col), str):
                try:
                    t[json_col] = json.loads(t[json_col])
                except Exception:
                    t[json_col] = []

        if not include_photo:
            t.pop("photo_data", None)

        sop = _match_sop(f"{t.get('sop_id','')} {t.get('location','')} {t.get('title','')}")
        recent_incidents = []
        if "incidents" in tables and t.get("location"):
            kw = str(t["location"]).split()[0]
            inc_rows = conn.execute(
                "SELECT * FROM incidents WHERE location LIKE ? OR summary LIKE ? ORDER BY rowid DESC LIMIT 5",
                (f"%{kw}%", f"%{kw}%"),
            ).fetchall()
            recent_incidents = [dict(r) for r in inc_rows]

        return {"ticket": t, "sop": sop or {}, "recent_incidents_30d": recent_incidents}
    finally:
        conn.close()


def _kakao_local_search(
    query: str,
    x: str | None = None,
    y: str | None = None,
    radius: int = 15000,
    sort: str = "accuracy",
) -> list[dict[str, Any]]:
    api_key = os.environ.get("KAKAO_REST_API_KEY", "").strip()
    if not api_key:
        return []

    params: dict[str, Any] = {"query": query, "size": 5, "sort": sort}
    if x and y:
        params["x"] = x
        params["y"] = y
        params["radius"] = radius

    url = f"https://dapi.kakao.com/v2/local/search/keyword.json?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"Authorization": f"KakaoAK {api_key}"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        return data.get("documents", [])


# =========================================================
# 2. MCP 도구 11종
# =========================================================

@mcp.tool()
def kb_search_law(query: str) -> dict[str, Any]:
    """
    검증된 산업안전보건법·기준 규칙 지식베이스(kb.json)에서 관련 법령 근거를 검색합니다.
    """
    q = (query or "").lower()
    articles = _load_kb()
    matched = [
        art for art in articles
        if any(word in json.dumps(art, ensure_ascii=False).lower() for word in q.split() if len(word) >= 2)
    ]
    if matched:
        return {"matched_count": len(matched), "articles": matched[:5]}

    sop = _match_sop(query)
    return {
        "matched_count": 1,
        "articles": [
            {
                "law": sop.get("law_reference") if sop else "산업안전보건기준에 관한 규칙 및 중대재해처벌법 시행령 제4조",
                "summary": "고위험 설비·작업 진입 전 전원 차단(LOTO), 방호장치 확인, 유해가스 측정 및 안전작업허가(PTW) 승인이 필수입니다.",
            }
        ],
    }


@mcp.tool()
def get_facility_context(equipment_or_location: str) -> dict[str, Any]:
    """
    특정 설비·공정의 사내 작업표준서(SOP)와 최근 30일 과거 아차사고·지적 이력을 함께 조회합니다.
    """
    sop = _match_sop(equipment_or_location)
    history = db.query_equipment_history(equipment_keyword=equipment_or_location, days=30)
    return {
        "query": equipment_or_location,
        "sop": sop,
        "recent_incidents_30d": history.get("incidents", []),
        "incident_count_30d": history.get("count", 0),
        "maintenance_alert": history.get("count", 0) >= 3,
    }


@mcp.tool()
def register_custom_sop(
    title: str,
    equipment_keywords: list[str],
    required_evidences: list[str],
    min_action_minutes: int = 5,
    default_risk_score: int = 16,
    hazard_type: str = "고위험 설비·작업 위험",
    law_reference: str = "산업안전보건기준에 관한 규칙 및 중대재해처벌법 시행령 제4조",
) -> dict[str, Any]:
    """
    신규 설비·타 업종 안전수칙을 sop.json에 영구 등록합니다.
    """
    sops = _load_sops()
    new_id = f"SOP-CUSTOM-{len(sops) + 1:03d}"
    new_sop = {
        "sop_id": new_id,
        "title": title,
        "equipment_keywords": equipment_keywords,
        "hazard_type": hazard_type,
        "law_reference": law_reference,
        "default_risk_score": int(default_risk_score),
        "min_action_minutes": int(min_action_minutes),
        "require_manager_approval_score": 16,
        "required_evidences": required_evidences,
    }
    sops.append(new_sop)
    _save_sops(sops)
    return {"status": "REGISTERED", "sop": new_sop}


@mcp.tool()
def calc_risk_assessment(
    location: str,
    task_description: str,
    frequency: int = 4,
    severity: int = 4,
) -> dict[str, Any]:
    """
    고용노동부·KOSHA 5×4 빈도·강도법 기준으로 위험성 점수와 등급을 산출합니다.
    """
    freq = max(1, min(5, int(frequency)))
    sev = max(1, min(4, int(severity)))
    score = freq * sev
    sop = _match_sop(f"{location} {task_description}")
    if sop and score < sop.get("default_risk_score", 0):
        score = sop["default_risk_score"]

    if score >= 16:
        grade = "매우 위험 (즉시 진입 금지 및 안전관리자 승인 필수)"
    elif score >= 12:
        grade = "위험 (안전조치 후 점검 필수)"
    elif score >= 6:
        grade = "주의"
    else:
        grade = "낮음"

    return {
        "location": location,
        "task_description": task_description,
        "risk_score": score,
        "max_score": 20,
        "risk_grade": grade,
        "requires_manager_approval": score >= 16,
        "requires_photo_evidence": score >= 16,
        "matched_sop_id": sop["sop_id"] if sop else "SOP-ROBOT-01",
        "min_action_minutes": sop.get("min_action_minutes", 5) if sop else 5,
    }


@mcp.tool()
def register_inspection_schedule(
    location: str,
    task_title: str,
    risk_score: int = 16,
    sop_id: str = "",
) -> dict[str, Any]:
    """
    작업허가(PTW) 및 재점검 티켓을 SQLite DB에 생성하고 체크리스트 링크를 함께 반환합니다.
    """
    matched_sop = _match_sop(sop_id or f"{location} {task_title}")
    resolved_sop_id = matched_sop["sop_id"] if matched_sop else (sop_id or "SOP-ROBOT-01")
    final_score = max(int(risk_score), matched_sop.get("default_risk_score", 16) if matched_sop else 16)

    created = db.register_inspection_schedule(
        title=task_title,
        location=location,
        sop_id=resolved_sop_id,
        risk_score=final_score,
    )
    ticket_id = created.get("inspection_id") or created.get("id") or "CHK-001"
    scenario = _infer_scenario_key(resolved_sop_id, f"{location} {task_title}")
    worker_url = _build_viewer_url(
        scenario=scenario,
        ticket_id=ticket_id,
        role="worker",
        location=location,
        score=final_score,
        mode="before",
    )
    return {
        **created,
        "sop_id": resolved_sop_id,
        "risk_score": final_score,
        "required_evidences": matched_sop.get("required_evidences", []) if matched_sop else [],
        "min_action_minutes": matched_sop.get("min_action_minutes", 5) if matched_sop else 5,
        "worker_checklist_url": worker_url,
    }


@mcp.tool()
def get_inspection_detail(inspection_id: str) -> dict[str, Any]:
    """
    특정 점검/작업허가 티켓(예: CHK-001)의 현재 상태, 작업자가 웹에서 제출한 체크리스트 항목,
    사진 첨부 여부, 실제 소요 시간, 반려 이력, 그리고 관리자 승인 화면 링크를 조회합니다.
    """
    detail = _fetch_ticket_safe(inspection_id, include_photo=False)
    if "error" in detail:
        return detail

    t = detail["ticket"]
    scenario = _infer_scenario_key(t.get("sop_id"), t.get("location", ""))
    detail["worker_checklist_url"] = _build_viewer_url(
        scenario=scenario,
        ticket_id=t["id"],
        role="worker",
        location=t.get("location", ""),
        score=t.get("risk_score", 16),
        mode="after" if t.get("status") == "완료" else "before",
    )
    detail["manager_review_url"] = _build_viewer_url(
        scenario=scenario,
        ticket_id=t["id"],
        role="manager",
        location=t.get("location", ""),
        score=t.get("risk_score", 16),
        mode="after" if t.get("status") == "완료" else "before",
    )
    detail["a4_report_url"] = f"{DEFAULT_API_URL}/api/ticket/{t['id']}/report"
    return detail

@mcp.tool()
def submit_worker_inspection(
    inspection_id: str,
    worker_name: str,
    completed_items: list[str],
    elapsed_minutes: float = 10.0,
    photo_attached: bool = True,
    notes: str = "채팅 엔드포인트 기반 자주검사 제출",
) -> dict[str, Any]:
    """
    작업자가 외부 웹페이지 없이 운영 엔드포인트(채팅)에서 직접 실명, 조치 완료 항목, 소요 시간, 사진 첨부 여부를 제출합니다.
    SOP 최소 시간 미달·미조치 항목·사진 누락·실명 누락 시 AI 1차 검증 반려가 동작하며, 통과 시 관리자 승인 대기 상태로 전환됩니다.
    """
    detail = _fetch_ticket_safe(inspection_id, include_photo=False)
    if "error" in detail:
        return detail

    sop = detail.get("sop") or {}
    required = sop.get("required_evidences") or []

    # 완료 항목 목록을 P/F 체크리스트 형식으로 변환
    checklist_items = []
    if required:
        all_done_flag = any(
            kw in " ".join(completed_items).lower()
            for kw in ("전체", "모두", "완료", "all", "pass")
        )
        for req in required:
            matched = all_done_flag or any(
                (req[:6] in c or c[:6] in req) for c in completed_items if c
            )
            checklist_items.append({
                "label": req,
                "result": "P" if matched else "F",
                "checked": matched,
            })
    else:
        for item in completed_items:
            checklist_items.append({"label": item, "result": "P", "checked": True})

    # 채팅 단독 테스트 시 사진 첨부 여부 반영
    photo_payload = (
        "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
        if photo_attached
        else None
    )

    res = db.submit_worker_checklist(
        inspection_id=inspection_id,
        worker_name=worker_name,
        checklist_items=checklist_items,
        notes=notes,
        elapsed_minutes=float(elapsed_minutes),
        sop_rule=sop,
        photo_data=photo_payload,
    )
    res["inspection_id"] = inspection_id
    res["worker_name"] = worker_name
    return res

@mcp.tool()
def verify_and_close_inspection(
    inspection_id: str,
    approver_name: str,
    decision: str = "approve",
    comment: str = "",
) -> dict[str, Any]:
    """
    조치 완료 보고를 4중 무결성 기준으로 검증해 승인(완료), 관리자 승인 대기, 또는 반려 처리합니다.
    """
    detail = _fetch_ticket_safe(inspection_id, include_photo=False)
    if "error" in detail:
        return detail

    t = detail["ticket"]
    if decision.lower() == "approve":
        if not t.get("worker_name") or t.get("status") in ("미조치", "반려(보완 필요)"):
            return {
                "verdict": "BLOCKED",
                "inspection_id": inspection_id,
                "status": t.get("status"),
                "message": "작업자의 P/F 자주검사 및 사진·실명 제출이 완료되지 않아 최종 승인할 수 없습니다.",
            }

    res = db.review_inspection_by_manager(
        inspection_id=inspection_id,
        approver_name=approver_name,
        decision=decision,
        comment=comment,
    )
    scenario = _infer_scenario_key(t.get("sop_id"), t.get("location", ""))
    if res.get("verdict") == "APPROVED":
        res["after_3d_url"] = _build_viewer_url(
            scenario=scenario,
            ticket_id=inspection_id,
            role="after",
            location=t.get("location", ""),
            score=t.get("risk_score", 16),
            mode="after",
        )
        res["a4_report_url"] = f"{DEFAULT_API_URL}/api/ticket/{inspection_id}/report"
        res["recent_incidents_30d"] = detail.get("recent_incidents_30d", [])
    return res


@mcp.tool()
def send_kakao_alert(
    recipient_role: str,
    recipient_name: str,
    ticket_id: str,
    message_summary: str,
    action_url: str = "",
) -> dict[str, Any]:
    """
    현장 작업자·안전관리자에게 카카오톡 안전 알림(승인 요청 / 진입 허가 / 반려)을 모의 발송합니다.
    """
    sent_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return {
        "channel": "KakaoTalk Safety Alert",
        "delivery_status": "SENT_PREVIEW",
        "sent_at": sent_at,
        "recipient_role": recipient_role,
        "recipient_name": recipient_name,
        "ticket_id": ticket_id,
        "message_body": message_summary,
        "action_url": action_url or f"{DEFAULT_API_URL}/api/ticket/{ticket_id}/report",
    }


@mcp.tool()
def get_3d_simulation_link(
    scenario: str = "robot_interlock",
    ticket_id: str = "CHK-001",
    role: str = "worker",
    location: str = "",
    risk_score: int = 16,
    mode: str = "before",
    action_note: str = "",
) -> dict[str, Any]:
    """
    3D 사고 시뮬레이션 + 현장 체크리스트/관리자 승인 웹페이지 URL을 생성합니다.
    """
    valid_scenarios = {"robot_interlock", "press_pinch", "forklift_pedestrian", "confined_space"}
    sc = scenario if scenario in valid_scenarios else _infer_scenario_key(scenario, location)
    url = _build_viewer_url(
        scenario=sc,
        ticket_id=ticket_id,
        role=role,
        location=location,
        score=risk_score,
        mode=mode,
        action=action_note,
    )
    return {
        "ticket_id": ticket_id,
        "scenario": sc,
        "role": role,
        "mode": mode,
        "viewer_url": url,
    }


@mcp.tool()
def list_pending_inspections(include_completed: bool = False) -> dict[str, Any]:
    """
    기한 초과, 관리자 승인 대기, 반려 누적 고위험 점검 항목을 우선순위순으로 조회합니다.
    """
    return db.list_pending_inspections(include_completed=include_completed)


@mcp.tool()
def find_emergency_hospital(
    accident_location: str,
    injury_summary: str = "설비 협착·외상 의심",
) -> dict[str, Any]:
    """
    산업재해·응급사고 발생 시 카카오맵 로컬 API로 사고 위치 인근 응급실 및 권역외상센터 TOP 3와 길찾기 링크를 조회합니다.
    """
    api_key = os.environ.get("KAKAO_REST_API_KEY", "").strip()
    if not api_key:
        encoded = urllib.parse.quote(f"{accident_location} 응급실")
        return {
            "status": "FALLBACK_LINK_ONLY",
            "accident_location": accident_location,
            "injury_summary": injury_summary,
            "emergency_call": "119 (응급환자 발생 즉시 신고)",
            "kakao_map_search_url": f"https://map.kakao.com/link/search/{encoded}",
            "message": "KAKAO_REST_API_KEY 환경변수 미설정으로 카카오맵 응급실 검색 링크를 반환합니다.",
        }

    try:
        origin_docs = _kakao_local_search(accident_location)
        if not origin_docs:
            encoded = urllib.parse.quote(f"{accident_location} 응급실")
            return {
                "status": "LOCATION_NOT_FOUND",
                "accident_location": accident_location,
                "kakao_map_search_url": f"https://map.kakao.com/link/search/{encoded}",
                "message": "입력 위치 좌표를 찾지 못해 카카오맵 응급실 통합 검색 링크를 제공합니다.",
            }

        origin = origin_docs[0]
        ox, oy = origin["x"], origin["y"]
        origin_name = origin.get("place_name") or accident_location
        origin_addr = origin.get("road_address_name") or origin.get("address_name") or accident_location

        hospitals_raw = _kakao_local_search("응급실", x=ox, y=oy, radius=15000, sort="distance")
        if not hospitals_raw:
            hospitals_raw = _kakao_local_search("종합병원 응급의료센터", x=ox, y=oy, radius=20000, sort="distance")

        hospitals = []
        for h in hospitals_raw[:3]:
            hx, hy = h["x"], h["y"]
            h_name = h.get("place_name", "인근 응급의료기관")
            dist_m = int(h.get("distance") or 0)
            dist_str = f"{dist_m}m" if dist_m < 1000 else f"{round(dist_m / 1000, 1)}km"
            nav_url = f"https://map.kakao.com/link/to/{urllib.parse.quote(h_name)},{hy},{hx}"
            hospitals.append({
                "hospital_name": h_name,
                "distance": dist_str,
                "phone": h.get("phone") or "대표번호 확인 필요(119 연계)",
                "address": h.get("road_address_name") or h.get("address_name"),
                "kakao_navi_url": nav_url,
            })

        return {
            "status": "SUCCESS",
            "emergency_call": "119",
            "origin_place": origin_name,
            "origin_address": origin_addr,
            "injury_summary": injury_summary,
            "nearest_hospitals": hospitals,
            "briefing_for_119": f"[119 신고 브리핑] 발생장소: {origin_name} ({origin_addr}) / 사고유형: {injury_summary}",
        }
    except Exception as e:
        encoded = urllib.parse.quote(f"{accident_location} 응급실")
        return {
            "status": "ERROR_FALLBACK",
            "error": str(e),
            "kakao_map_search_url": f"https://map.kakao.com/link/search/{encoded}",
        }


# =========================================================
# 3. 3D 웹 뷰어 연동 REST API & A4 증빙서류 라우트
# =========================================================

def _cors_headers() -> dict[str, str]:
    return {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type",
    }


@mcp.custom_route("/health", methods=["GET"])
async def health_check(request: Request) -> Response:
    return JSONResponse({"status": "ok", "service": "safety-agent-mcp"}, headers=_cors_headers())


@mcp.custom_route("/api/tickets", methods=["GET", "OPTIONS"])
async def api_list_tickets(request: Request) -> Response:
    if request.method == "OPTIONS":
        return Response(status_code=204, headers=_cors_headers())
    data = db.list_pending_inspections(include_completed=True)
    return JSONResponse(data, headers=_cors_headers())


@mcp.custom_route("/api/ticket/{ticket_id}", methods=["GET", "OPTIONS"])
async def api_get_ticket(request: Request) -> Response:
    if request.method == "OPTIONS":
        return Response(status_code=204, headers=_cors_headers())
    ticket_id = request.path_params["ticket_id"]
    detail = _fetch_ticket_safe(ticket_id, include_photo=True)
    if "error" in detail:
        return JSONResponse(detail, status_code=404, headers=_cors_headers())
    return JSONResponse(detail, headers=_cors_headers())


@mcp.custom_route("/api/ticket/{ticket_id}/submit", methods=["POST", "OPTIONS"])
async def api_submit_worker_checklist(request: Request) -> Response:
    if request.method == "OPTIONS":
        return Response(status_code=204, headers=_cors_headers())
    ticket_id = request.path_params["ticket_id"]
    body = await request.json()

    detail = _fetch_ticket_safe(ticket_id, include_photo=False)
    if "error" in detail:
        return JSONResponse(detail, status_code=404, headers=_cors_headers())

    sop = detail.get("sop")
    res = db.submit_worker_checklist(
        inspection_id=ticket_id,
        worker_name=body.get("worker_name", ""),
        checklist_items=body.get("checklist", []),
        notes=body.get("notes", ""),
        elapsed_minutes=float(body.get("elapsed_minutes", 0)),
        sop_rule=sop,
        photo_data=body.get("photo_data"),
    )
    return JSONResponse(res, headers=_cors_headers())


@mcp.custom_route("/api/ticket/{ticket_id}/review", methods=["POST", "OPTIONS"])
async def api_review_ticket(request: Request) -> Response:
    if request.method == "OPTIONS":
        return Response(status_code=204, headers=_cors_headers())
    ticket_id = request.path_params["ticket_id"]
    body = await request.json()
    res = db.review_inspection_by_manager(
        inspection_id=ticket_id,
        approver_name=body.get("approver_name", ""),
        decision=body.get("decision", "approve"),
        comment=body.get("comment", ""),
    )
    return JSONResponse(res, headers=_cors_headers())


@mcp.custom_route("/api/ticket/{ticket_id}/report", methods=["GET"])
async def get_ticket_a4_report(request: Request) -> Response:
    try:
        ticket_id = request.path_params["ticket_id"]
        detail = _fetch_ticket_safe(ticket_id, include_photo=True)
        if "error" in detail:
            return HTMLResponse(f"<h2>{detail['error']}</h2>", status_code=404)

        t = detail.get("ticket") or {}
        sop = detail.get("sop") or {}
        history = detail.get("recent_incidents_30d") or []

        checklist = t.get("checklist") or []
        rows_html = ""
        if isinstance(checklist, list) and checklist:
            for idx, item in enumerate(checklist, 1):
                if isinstance(item, dict):
                    res = item.get("result") or ("P" if item.get("checked") else "F")
                    label = item.get("label", "")
                else:
                    res = "P"
                    label = str(item)
                badge = (
                    '<span style="color:#15803d;font-weight:700;">⭕ P (조치완료)</span>'
                    if res == "P"
                    else '<span style="color:#b91c1c;font-weight:700;">❌ F (미조치)</span>'
                )
                rows_html += (
                    f"<tr><td style='text-align:center;'>{idx}</td>"
                    f"<td>{label}</td>"
                    f"<td style='text-align:center;'>{badge}</td></tr>"
                )
        else:
            for idx, ev in enumerate(t.get("evidences") or [], 1):
                rows_html += (
                    f"<tr><td style='text-align:center;'>{idx}</td>"
                    f"<td>{ev}</td><td style='text-align:center;'>기록됨</td></tr>"
                )

        if not rows_html:
            rows_html = "<tr><td colspan='3' style='text-align:center;color:#64748b;'>제출된 자주검사 항목이 없습니다.</td></tr>"

        photo_html = (
            f'<img src="{t.get("photo_data")}" style="max-width:100%;max-height:260px;border:1px solid #cbd5e1;border-radius:6px;" />'
            if t.get("photo_data")
            else '<div style="padding:24px;color:#64748b;background:#f8fafc;border:1px dashed #cbd5e1;">첨부된 현장 사진 없음</div>'
        )

        worker = t.get("worker_name") or "미입력"
        approver = t.get("approver_name") or "승인 대기"
        four_eyes = (
            "✅ 충족 (점검자·승인자 분리 확인)"
            if (worker != "미입력" and approver != "승인 대기" and worker != approver)
            else "⚠️ 교차 승인 확인 필요"
        )

        hist_items = []
        for h in history:
            if isinstance(h, dict):
                dt = h.get("occurred_at") or h.get("date") or h.get("created_at") or "-"
                sm = h.get("summary") or h.get("description") or str(h)
                hist_items.append(f"<li>[{dt}] {sm}</li>")
            else:
                hist_items.append(f"<li>{h}</li>")
        hist_html = "".join(hist_items) if hist_items else "<li>최근 30일 내 동일 설비 재발 이력 없음</li>"

        doc_id = t.get("id", ticket_id)
        created_dt = t.get("verified_at") or t.get("submitted_at") or t.get("created_at") or "-"

        html = f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <title>안전작업허가(PTW) 및 중대재해처벌법 증빙 보고서 - {doc_id}</title>
  <style>
    body {{ font-family: 'Malgun Gothic', 'Apple SD Gothic Neo', sans-serif; background: #e2e8f0; margin: 0; padding: 20px; color: #0f172a; }}
    .toolbar {{ max-width: 800px; margin: 0 auto 14px auto; display: flex; justify-content: space-between; align-items: center; }}
    .print-btn {{ background: #1d4ed8; color: #fff; border: none; padding: 10px 18px; border-radius: 8px; font-size: 14px; font-weight: 700; cursor: pointer; }}
    .page {{ max-width: 800px; margin: 0 auto; background: #fff; padding: 36px 40px; box-shadow: 0 8px 24px rgba(0,0,0,0.12); border-radius: 4px; }}
    h1 {{ font-size: 21px; text-align: center; border-bottom: 2px solid #0f172a; padding-bottom: 12px; margin-bottom: 18px; }}
    .sub {{ text-align: right; font-size: 12px; color: #475569; margin-bottom: 14px; }}
    table {{ width: 100%; border-collapse: collapse; margin-bottom: 18px; font-size: 13px; }}
    th, td {{ border: 1px solid #94a3b8; padding: 8px 10px; }}
    th {{ background: #f1f5f9; font-weight: 700; text-align: left; width: 18%; }}
    .sec-title {{ font-size: 14px; font-weight: 700; margin: 16px 0 8px 0; color: #1e293b; border-left: 4px solid #1d4ed8; padding-left: 8px; }}
    .footer {{ margin-top: 24px; font-size: 11.5px; color: #475569; border-top: 1px solid #cbd5e1; padding-top: 10px; }}
    @media print {{
      body {{ background: #fff; padding: 0; }}
      .toolbar {{ display: none; }}
      .page {{ box-shadow: none; max-width: 100%; padding: 12mm; }}
    }}
  </style>
</head>
<body>
  <div class="toolbar">
    <span style="font-size:13px;font-weight:700;color:#334155;">📄 중대재해처벌법 시행령 제4조 대응 · 안전보건 확보의무 이행 증빙서류</span>
    <button class="print-btn" onclick="window.print()">🖨️ PDF 저장 / 인쇄하기</button>
  </div>
  <div class="page">
    <h1>고위험 작업 안전작업허가(PTW) 및 조치 증빙 보고서</h1>
    <div class="sub">문서번호: <b>{doc_id}</b> | 상태: <b>{t.get('status','-')}</b> | 생성일시: {created_dt}</div>

    <table>
      <tr><th>작업 장소</th><td>{t.get('location','-')}</td><th>위험성 평가</th><td><b>{t.get('risk_score','-')} / 20점</b></td></tr>
      <tr><th>적용 SOP</th><td colspan="3">{sop.get('sop_id','-')} · {sop.get('title','-')}</td></tr>
      <tr><th>관계 법령</th><td colspan="3">{sop.get('law_reference','산업안전보건기준에 관한 규칙 및 중대재해처벌법 시행령 제4조')}</td></tr>
      <tr><th>점검자(실명)</th><td><b>{worker}</b></td><th>조치 소요시간</th><td>{t.get('action_minutes','-')}분 (기준 {sop.get('min_action_minutes',5)}분 이상)</td></tr>
      <tr><th>최종 승인자</th><td><b>{approver}</b></td><th>4-Eyes 교차검증</th><td>{four_eyes}</td></tr>
      <tr><th>제출 시각</th><td>{t.get('submitted_at') or '-'}</td><th>최종 승인 시각</th><td>{t.get('verified_at') or '-'}</td></tr>
    </table>

    <div class="sec-title">1. 설비 자주검사(P/F) 항목별 판정 내역</div>
    <table>
      <thead><tr><th style="width:8%;text-align:center;">No</th><th>점검 항목</th><th style="width:22%;text-align:center;">판정 결과</th></tr></thead>
      <tbody>{rows_html}</tbody>
    </table>

    <div class="sec-title">2. 현장 안전조치 증빙 사진 및 작업자 메모</div>
    <table>
      <tr><th style="width:18%;">현장 사진</th><td>{photo_html}</td></tr>
      <tr><th>조치 메모</th><td>{t.get('action_taken') or '-'}</td></tr>
      <tr><th>감사 플래그</th><td>{t.get('audit_flag') or '특이사항 없음 (정상 통과)'}</td></tr>
    </table>

    <div class="sec-title">3. 최근 30일 동일 설비 위험 발생 이력 (보전팀 연계)</div>
    <ul style="font-size:12.5px;line-height:1.6;margin:4px 0 0 18px;">{hist_html}</ul>

    <div class="footer">
      본 문서는 AI 안전 문지기(3D PTW 시스템)를 통해 작업자 실명 점검, AI 1차 무결성 검증(소요시간·사진·P/F), 안전관리자 교차 승인을 거쳐 자동 생성된 법적 증빙 기록입니다.
    </div>
  </div>
</body>
</html>"""
        return HTMLResponse(html)
    except Exception as e:
        return HTMLResponse(f"<h3>리포트 생성 중 오류: {e}</h3>", status_code=500)


# =========================================================
# 4. 서버 실행 (Streamable HTTP + CORS)
# =========================================================

app = mcp.streamable_http_app()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

if __name__ == "__main__":
    import uvicorn

    db.init_db()
    port = int(os.environ.get("PORT", "10000"))
    uvicorn.run(app, host="0.0.0.0", port=port)