import json
import os
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "safety.db"
DEMO_SEED_INITIAL_STATUS = {
    "CHK-001": "미조치",
    "CHK-002": "점검 예정",
}
AUTO_RESET_MINUTES = 10
DEMO_ALLOW_TIME_OVERRIDE = os.getenv("DEMO_ALLOW_TIME_OVERRIDE", "true").lower() == "true"


def get_db_path() -> Path:
    return Path(os.environ.get("DB_PATH", str(DEFAULT_DB_PATH)))


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(get_db_path())
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_columns(cur: sqlite3.Cursor) -> None:
    """기존 DB 파일에도 신규 컬럼을 무중단으로 추가"""
    existing = {row[1] for row in cur.execute("PRAGMA table_info(inspections)").fetchall()}
    migrations = {
        "worker_name": "TEXT",
        "checklist_json": "TEXT",
        "photo_data": "TEXT",
        "submitted_at": "TEXT",
    }
    for col, col_type in migrations.items():
        if col not in existing:
            cur.execute(f"ALTER TABLE inspections ADD COLUMN {col} {col_type}")


def auto_reset_demo_inspections(conn: sqlite3.Connection) -> None:
    """데모용 시드 점검 항목(CHK-001, CHK-002)이 검증 후 10분 이상 지났으면 초기 상태로 자동 복원"""
    now = datetime.now()
    cur = conn.cursor()
    placeholders = ",".join("?" for _ in DEMO_SEED_INITIAL_STATUS)
    rows = cur.execute(
        f"SELECT id, status, verified_at FROM inspections WHERE id IN ({placeholders})",
        tuple(DEMO_SEED_INITIAL_STATUS.keys()),
    ).fetchall()

    updated = False
    for row in rows:
        insp_id = row["id"]
        initial_status = DEMO_SEED_INITIAL_STATUS[insp_id]
        verified_at = row["verified_at"]

        if row["status"] == initial_status or not verified_at:
            continue
        try:
            verified_dt = datetime.strptime(verified_at, "%Y-%m-%d %H:%M")
        except ValueError:
            continue

        if now - verified_dt >= timedelta(minutes=AUTO_RESET_MINUTES):
            cur.execute(
                """
                UPDATE inspections
                SET status = ?,
                    worker_name = NULL,
                    action_taken = NULL,
                    evidences_json = '[]',
                    checklist_json = '[]',
                    photo_data = NULL,
                    action_minutes = NULL,
                    approver_name = NULL,
                    reject_count = 0,
                    reject_reason = NULL,
                    audit_flag = NULL,
                    submitted_at = NULL,
                    verified_at = NULL
                WHERE id = ?
                """,
                (initial_status, insp_id),
            )
            updated = True

    if updated:
        conn.commit()


def resolve_elapsed_minutes(
    created_at: str | None, reported_minutes: float | None
) -> tuple[float, str | None]:
    """서버 기준 실제 경과 시간(분)을 계산하고, 보고 시간과 괴리가 크면 감사 경고 반환"""
    server_elapsed = None
    if created_at:
        try:
            created_dt = datetime.strptime(created_at, "%Y-%m-%d %H:%M")
            server_elapsed = max(0.0, round((datetime.now() - created_dt).total_seconds() / 60.0, 1))
        except ValueError:
            server_elapsed = None

    if reported_minutes is None:
        return (server_elapsed if server_elapsed is not None else 0.0), None

    reported_val = float(reported_minutes)
    if server_elapsed is not None and (reported_val - server_elapsed) > 5.0:
        warn_msg = f"시간 불일치 의심 (보고 {reported_val}분 vs 서버 경과 {server_elapsed}분)"
        if DEMO_ALLOW_TIME_OVERRIDE:
            return reported_val, warn_msg
        return server_elapsed, warn_msg

    return reported_val, None


def init_db() -> None:
    conn = get_connection()
    cur = conn.cursor()

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS inspections (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            location TEXT NOT NULL,
            sop_id TEXT,
            risk_score INTEGER NOT NULL,
            status TEXT NOT NULL,
            due_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            worker_name TEXT,
            action_taken TEXT,
            evidences_json TEXT,
            checklist_json TEXT,
            photo_data TEXT,
            action_minutes REAL,
            approver_name TEXT,
            reject_count INTEGER NOT NULL DEFAULT 0,
            reject_reason TEXT,
            audit_flag TEXT,
            submitted_at TEXT,
            verified_at TEXT
        )
        """
    )
    _ensure_columns(cur)

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS incident_history (
            id TEXT PRIMARY KEY,
            location TEXT NOT NULL,
            sop_id TEXT,
            hazard_type TEXT NOT NULL,
            occurred_at TEXT NOT NULL,
            summary TEXT NOT NULL,
            was_formal_check INTEGER NOT NULL DEFAULT 0
        )
        """
    )

    cur.execute("SELECT COUNT(*) FROM inspections")
    if cur.fetchone()[0] == 0:
        now = datetime.now()
        yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d 09:00")
        today_pm = now.strftime("%Y-%m-%d 16:00")
        created_str = now.strftime("%Y-%m-%d %H:%M")

        seed_inspections = [
            (
                "CHK-001",
                "자동화 로봇 셀 1라인 인터록 우회 키 회수 및 도어 센서 점검",
                "자동화 로봇 셀 1라인",
                "SOP-ROBOT-01",
                16,
                "미조치",
                yesterday,
                created_str,
            ),
            (
                "CHK-002",
                "CNC 머시닝센터 3호기 전용 칩 갈고리 비치 및 면장갑 금지 교육",
                "CNC 머시닝센터 3호기",
                "SOP-CNC-03",
                12,
                "점검 예정",
                today_pm,
                created_str,
            ),
        ]
        cur.executemany(
            """
            INSERT INTO inspections (id, title, location, sop_id, risk_score, status, due_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            seed_inspections,
        )

    cur.execute("SELECT COUNT(*) FROM incident_history")
    if cur.fetchone()[0] == 0:
        now = datetime.now()
        seed_history = [
            (
                "HIST-001",
                "자동화 로봇 셀 1라인",
                "SOP-ROBOT-01",
                "인터록 우회 진입",
                (now - timedelta(days=22)).strftime("%Y-%m-%d 14:20"),
                "가공물 끼임(Jam) 해소를 위해 Auto-Pause 상태에서 마스터키로 안전문 개방 적발",
                0,
            ),
            (
                "HIST-002",
                "자동화 로봇 셀 1라인",
                "SOP-ROBOT-01",
                "인터록 우회 진입",
                (now - timedelta(days=11)).strftime("%Y-%m-%d 10:05"),
                "동일 피더 구간 워크 걸림 재발로 인터록 해제 진입. 구두 주의 후 종결했으나 11일 만에 재발",
                1,
            ),
            (
                "HIST-003",
                "자동화 로봇 셀 1라인",
                "SOP-ROBOT-01",
                "인터록 우회 진입",
                (now - timedelta(days=4)).strftime("%Y-%m-%d 16:40"),
                "야간 교대조 인터록 우회 키 미반납 적발",
                1,
            ),
            (
                "HIST-004",
                "2호기 유압 프레스",
                "SOP-PRESS-02",
                "금형 교체 LOTO 누락",
                (now - timedelta(days=18)).strftime("%Y-%m-%d 11:15"),
                "2인 1조 금형 교체 중 주전원만 차단하고 잔압 배기 및 개인 자물쇠 미체결 아차사고",
                0,
            ),
        ]
        cur.executemany(
            """
            INSERT INTO incident_history (id, location, sop_id, hazard_type, occurred_at, summary, was_formal_check)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            seed_history,
        )

    conn.commit()
    conn.close()


def _serialize_inspection(row: sqlite3.Row, include_photo: bool = False) -> dict[str, Any]:
    evidences = []
    if row["evidences_json"]:
        try:
            evidences = json.loads(row["evidences_json"])
        except json.JSONDecodeError:
            evidences = []

    checklist = []
    if row["checklist_json"]:
        try:
            checklist = json.loads(row["checklist_json"])
        except json.JSONDecodeError:
            checklist = []

    pass_cnt = sum(1 for c in checklist if c.get("result") == "P" or (c.get("result") is None and c.get("checked")))
    fail_cnt = sum(1 for c in checklist if c.get("result") == "F")

    data = {
        "id": row["id"],
        "title": row["title"],
        "location": row["location"],
        "sop_id": row["sop_id"],
        "risk_score": row["risk_score"],
        "status": row["status"],
        "due_at": row["due_at"],
        "created_at": row["created_at"],
        "worker_name": row["worker_name"],
        "action_taken": row["action_taken"],
        "evidences": evidences,
        "checklist": checklist,
        "pf_summary": {
            "pass": pass_cnt,
            "fail": fail_cnt,
            "total": len(checklist),
        },
        "has_photo": bool(row["photo_data"]),
        "action_minutes": row["action_minutes"],
        "approver_name": row["approver_name"],
        "reject_count": row["reject_count"],
        "reject_reason": row["reject_reason"],
        "audit_flag": row["audit_flag"],
        "submitted_at": row["submitted_at"],
        "verified_at": row["verified_at"],
    }
    if include_photo:
        data["photo_data"] = row["photo_data"]
    return data

def get_inspection(inspection_id: str, include_photo: bool = False) -> dict[str, Any] | None:
    init_db()
    conn = get_connection()
    auto_reset_demo_inspections(conn)
    cur = conn.cursor()
    row = cur.execute("SELECT * FROM inspections WHERE id = ?", (inspection_id,)).fetchone()
    conn.close()
    if not row:
        return None
    return _serialize_inspection(row, include_photo=include_photo)


def add_inspection(
    title: str,
    location: str,
    due_at: str,
    risk_score: int,
    sop_id: str | None = None,
) -> dict[str, Any]:
    init_db()
    conn = get_connection()
    cur = conn.cursor()

    cur.execute("SELECT COUNT(*) FROM inspections")
    next_num = cur.fetchone()[0] + 1
    new_id = f"CHK-{next_num:03d}"
    created_at = datetime.now().strftime("%Y-%m-%d %H:%M")

    cur.execute(
        """
        INSERT INTO inspections (id, title, location, sop_id, risk_score, status, due_at, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (new_id, title, location, sop_id, risk_score, "미조치", due_at, created_at),
    )
    conn.commit()
    conn.close()

    return {
        "id": new_id,
        "title": title,
        "location": location,
        "sop_id": sop_id,
        "risk_score": risk_score,
        "status": "미조치",
        "due_at": due_at,
        "created_at": created_at,
    }


def list_pending_inspections(
    due_within_hours: int = 24, min_risk_score: int = 12
) -> dict[str, Any]:
    init_db()
    conn = get_connection()
    auto_reset_demo_inspections(conn)
    cur = conn.cursor()

    cur.execute(
        """
        SELECT * FROM inspections
        WHERE status NOT IN ('완료') AND risk_score >= ?
        ORDER BY
            CASE status
                WHEN '관리자 승인 대기' THEN 0
                WHEN '반려(보완 필요)' THEN 1
                ELSE 2
            END,
            due_at ASC
        """,
        (min_risk_score,),
    )
    rows = cur.fetchall()
    conn.close()

    now = datetime.now()
    cutoff = now + timedelta(hours=due_within_hours)
    results = []
    overdue_count = 0

    for row in rows:
        try:
            due_dt = datetime.strptime(row["due_at"], "%Y-%m-%d %H:%M")
        except ValueError:
            due_dt = now
        is_overdue = due_dt < now
        # 관리자 승인 대기 건은 기한과 무관하게 항상 노출
        if row["status"] == "관리자 승인 대기" or is_overdue or due_dt <= cutoff:
            if is_overdue:
                overdue_count += 1
            item = _serialize_inspection(row, include_photo=False)
            item["is_overdue"] = is_overdue
            results.append(item)

    return {
        "filter": {"due_within_hours": due_within_hours, "min_risk_score": min_risk_score},
        "total_count": len(results),
        "overdue_count": overdue_count,
        "pending_approval_count": sum(1 for r in results if r["status"] == "관리자 승인 대기"),
        "inspections": results,
    }


def get_incident_history(location_keyword: str, days: int = 30) -> list[dict[str, Any]]:
    init_db()
    conn = get_connection()
    cur = conn.cursor()

    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d 00:00")
    cur.execute(
        """
        SELECT * FROM incident_history
        WHERE occurred_at >= ?
        ORDER BY occurred_at DESC
        """,
        (cutoff,),
    )
    rows = cur.fetchall()
    conn.close()

    kw = location_keyword.strip().lower()
    matched = []
    for r in rows:
        target = f"{r['location']} {r['hazard_type']} {r['summary']}".lower()
        if not kw or any(token in target for token in kw.split() if len(token) >= 2):
            matched.append(
                {
                    "id": r["id"],
                    "location": r["location"],
                    "sop_id": r["sop_id"],
                    "hazard_type": r["hazard_type"],
                    "occurred_at": r["occurred_at"],
                    "summary": r["summary"],
                    "was_formal_check": bool(r["was_formal_check"]),
                }
            )
    return matched


def submit_worker_checklist(
    inspection_id: str,
    worker_name: str,
    checklist_items: list[dict[str, Any]],
    notes: str,
    elapsed_minutes: float,
    sop_rule: dict[str, Any] | None,
    photo_data: str | None = None,
) -> dict[str, Any]:
    """
    작업자가 자주검사(P/F) 웹페이지에서 원탭 제출한 항목·사진·소요시간을 AI가 1차 자동 검증합니다.
    - 시간 미달 / F(미조치) 또는 미선택 항목 존재 / 16점 이상 사진 누락 시 즉시 REJECTED
    - 통과 시 중대재해처벌법 증빙용 P/F 기록을 저장하고 고위험은 관리자 승인 대기로 전환
    """
    init_db()
    conn = get_connection()
    auto_reset_demo_inspections(conn)
    cur = conn.cursor()

    row = cur.execute("SELECT * FROM inspections WHERE id = ?", (inspection_id,)).fetchone()
    if not row:
        conn.close()
        return {"error": f"점검 ID '{inspection_id}'를 찾을 수 없습니다."}

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    actual_minutes = round(max(0.0, float(elapsed_minutes)), 2)

    normalized_items: list[dict[str, Any]] = []
    evidences_log: list[str] = []
    failed_items: list[str] = []
    unselected_items: list[str] = []

    for item in checklist_items:
        label = str(item.get("label", "필수 항목")).strip()
        res = item.get("result")
        if res not in ("P", "F"):
            res = "P" if item.get("checked") is True else None

        normalized_items.append({"label": label, "result": res, "checked": res == "P"})
        if res == "P":
            evidences_log.append(f"[P 양호] {label}")
        elif res == "F":
            evidences_log.append(f"[F 미조치] {label}")
            failed_items.append(label)
        else:
            unselected_items.append(label)

    if photo_data:
        evidences_log.append("현장 안전조치 사진 첨부 완료")

    reasons: list[str] = []
    clean_worker = (worker_name or "").strip()
    if len(clean_worker) < 2 or clean_worker in ("현장 작업자", "현장 작업자 (라인 1)", "작업자"):
        reasons.append("중대재해처벌법 증빙을 위해 점검·진입 작업자 실명(2글자 이상) 입력이 필수입니다.")
    audit_flag = row["audit_flag"]

    # [1중] 물리적 최소 소요 시간 검증
    min_minutes = sop_rule.get("min_action_minutes", 5) if sop_rule else 5
    if actual_minutes < min_minutes:
        reasons.append(
            f"물리적 최소 소요 시간 미달 (측정: {actual_minutes}분 / SOP 최소 기준: {min_minutes}분 → 초단시간 형식적 체크 의심)"
        )
        audit_flag = "단시간 형식적 체크 의심 — 현장 불시 실사 권고"

    # [2중] 자주검사 P/F 판정 검증
    if not normalized_items:
        reasons.append("자주검사 항목이 제출되지 않았습니다.")
    if failed_items:
        reasons.append(f"미조치(F) 항목 존재 ({len(failed_items)}건: {', '.join(failed_items)})")
    if unselected_items:
        reasons.append(f"P/F 미선택 항목 존재 ({len(unselected_items)}건: {', '.join(unselected_items)})")

    # 고위험(16점 이상) 사진 필수 게이트
    approval_threshold = sop_rule.get("require_manager_approval_score", 16) if sop_rule else 16
    if row["risk_score"] >= approval_threshold and not photo_data:
        reasons.append("16점 이상 고위험 작업은 현장 조치 사진 1장 첨부가 필수입니다.")

    action_summary = notes.strip() if notes and notes.strip() else f"작업자({worker_name}) 자주검사 P/F 제출"

    if reasons:
        new_reject_count = (row["reject_count"] or 0) + 1
        if new_reject_count >= 2:
            audit_flag = f"형식적 보고 {new_reject_count}회 누적 — 공장장/안전관리자 현장 불시 실사 필요"

        reject_reason_text = " | ".join(reasons)
        cur.execute(
            """
            UPDATE inspections
            SET status = '반려(보완 필요)',
                worker_name = ?,
                action_taken = ?,
                evidences_json = ?,
                checklist_json = ?,
                photo_data = COALESCE(?, photo_data),
                action_minutes = ?,
                reject_count = ?,
                reject_reason = ?,
                audit_flag = ?,
                submitted_at = ?,
                verified_at = ?
            WHERE id = ?
            """,
            (
                worker_name,
                action_summary,
                json.dumps(evidences_log, ensure_ascii=False),
                json.dumps(normalized_items, ensure_ascii=False),
                photo_data,
                actual_minutes,
                new_reject_count,
                reject_reason_text,
                audit_flag,
                now_str,
                now_str,
                inspection_id,
            ),
        )
        conn.commit()
        conn.close()
        return {
            "verdict": "REJECTED",
            "status": "반려(보완 필요)",
            "inspection_id": inspection_id,
            "worker_name": worker_name,
            "elapsed_minutes": actual_minutes,
            "reject_count": new_reject_count,
            "reasons": reasons,
            "audit_flag": audit_flag,
            "message": "AI 1차 검증에서 반려되었습니다. 진입하지 말고 미흡한 안전조치를 완료한 뒤 다시 제출하세요.",
        }

    # 1차 통과 -> 고위험은 관리자 승인 대기, 일반은 즉시 완료
    if row["risk_score"] >= approval_threshold:
        cur.execute(
            """
            UPDATE inspections
            SET status = '관리자 승인 대기',
                worker_name = ?,
                action_taken = ?,
                evidences_json = ?,
                checklist_json = ?,
                photo_data = ?,
                action_minutes = ?,
                reject_reason = NULL,
                audit_flag = ?,
                submitted_at = ?,
                verified_at = ?
            WHERE id = ?
            """,
            (
                worker_name,
                action_summary,
                json.dumps(evidences_log, ensure_ascii=False),
                json.dumps(normalized_items, ensure_ascii=False),
                photo_data,
                actual_minutes,
                audit_flag,
                now_str,
                now_str,
                inspection_id,
            ),
        )
        conn.commit()
        conn.close()
        return {
            "verdict": "PENDING_MANAGER_APPROVAL",
            "status": "관리자 승인 대기",
            "inspection_id": inspection_id,
            "worker_name": worker_name,
            "location": row["location"],
            "risk_score": row["risk_score"],
            "elapsed_minutes": actual_minutes,
            "evidences": evidences_log,
            "has_photo": bool(photo_data),
            "message": "AI 1차 검증 통과! 안전관리자에게 최종 승인 요청이 전달되었습니다. 승인 완료 통보 전까지 설비에 진입하지 마세요.",
        }

    cur.execute(
        """
        UPDATE inspections
        SET status = '완료',
            worker_name = ?,
            action_taken = ?,
            evidences_json = ?,
            checklist_json = ?,
            photo_data = ?,
            action_minutes = ?,
            approver_name = 'AI 자동 승인(일반 위험)',
            reject_reason = NULL,
            submitted_at = ?,
            verified_at = ?
        WHERE id = ?
        """,
        (
            worker_name,
            action_summary,
            json.dumps(evidences_log, ensure_ascii=False),
            json.dumps(normalized_items, ensure_ascii=False),
            photo_data,
            actual_minutes,
            now_str,
            now_str,
            inspection_id,
        ),
    )
    conn.commit()
    conn.close()
    return {
        "verdict": "APPROVED",
        "status": "완료",
        "inspection_id": inspection_id,
        "worker_name": worker_name,
        "elapsed_minutes": actual_minutes,
        "message": "안전조치 확인이 완료되었습니다. 작업을 진행하세요.",
    }

def review_inspection_by_manager(
    inspection_id: str,
    approver_name: str,
    decision: str,
    comment: str = "",
) -> dict[str, Any]:
    """안전관리자가 웹 승인 화면 또는 에이전트에서 작업자 제출 건을 최종 승인하거나 반려합니다."""
    init_db()
    conn = get_connection()
    auto_reset_demo_inspections(conn)
    cur = conn.cursor()

    row = cur.execute("SELECT * FROM inspections WHERE id = ?", (inspection_id,)).fetchone()
    if not row:
        conn.close()
        return {"error": f"점검 ID '{inspection_id}'를 찾을 수 없습니다."}

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    if decision.lower() == "reject":
        new_reject_count = (row["reject_count"] or 0) + 1
        reason = comment.strip() or f"안전관리자({approver_name}) 현장 재확인 요청으로 반려"
        audit_flag = row["audit_flag"]
        if new_reject_count >= 2:
            audit_flag = f"반려 {new_reject_count}회 누적 — 공장장/안전관리자 현장 불시 실사 필요"

        cur.execute(
            """
            UPDATE inspections
            SET status = '반려(보완 필요)',
                approver_name = ?,
                reject_count = ?,
                reject_reason = ?,
                audit_flag = ?,
                verified_at = ?
            WHERE id = ?
            """,
            (approver_name, new_reject_count, reason, audit_flag, now_str, inspection_id),
        )
        conn.commit()
        conn.close()
        return {
            "verdict": "REJECTED",
            "status": "반려(보완 필요)",
            "inspection_id": inspection_id,
            "approver_name": approver_name,
            "reject_count": new_reject_count,
            "reasons": [reason],
            "audit_flag": audit_flag,
            "message": f"안전관리자({approver_name})가 반려 처리했습니다. 작업자에게 보완 조치 재제출을 안내하세요.",
        }

    # 승인 시 작업자가 사전 제출한 증빙 존재 여부 확인
    saved_evidences = []
    if row["evidences_json"]:
        try:
            saved_evidences = json.loads(row["evidences_json"])
        except json.JSONDecodeError:
            saved_evidences = []

    if not saved_evidences and not row["photo_data"]:
        conn.close()
        return {
            "verdict": "REJECTED",
            "status": row["status"],
            "inspection_id": inspection_id,
            "reasons": ["작업자가 제출한 체크리스트 또는 현장 사진 증빙이 없어 승인할 수 없습니다."],
            "message": "작업자의 체크리스트 제출이 먼저 필요합니다.",
        }

    cur.execute(
        """
        UPDATE inspections
        SET status = '완료',
            approver_name = ?,
            reject_reason = NULL,
            verified_at = ?
        WHERE id = ?
        """,
        (approver_name, now_str, inspection_id),
    )
    conn.commit()
    updated = cur.execute("SELECT * FROM inspections WHERE id = ?", (inspection_id,)).fetchone()
    conn.close()

    result = _serialize_inspection(updated, include_photo=False)
    result["verdict"] = "APPROVED"
    result["message"] = (
        f"안전관리자({approver_name}) 최종 승인 완료! 작업자에게 진입 허가 통보 및 중대재해처벌법 증빙 리포트를 발급합니다."
    )
    return result


def verify_and_close_inspection(
    inspection_id: str,
    action_taken: str,
    submitted_evidences: list[str],
    sop_rule: dict[str, Any] | None,
    elapsed_minutes: float | None = None,
    actor_role: str = "worker",
    approver_name: str | None = None,
) -> dict[str, Any]:
    """
    채팅 기반 4중 거짓 보고 방지 검증.
    관리자(manager)가 이미 '관리자 승인 대기' 상태인 건을 승인하면 웹에서 작업자가 제출한 증빙·시간을 자동 상속합니다.
    """
    init_db()
    conn = get_connection()
    auto_reset_demo_inspections(conn)
    cur = conn.cursor()

    cur.execute("SELECT * FROM inspections WHERE id = ?", (inspection_id,))
    row = cur.fetchone()
    if not row:
        conn.close()
        return {"error": f"점검 ID '{inspection_id}'를 찾을 수 없습니다."}

    # 작업자가 웹 체크리스트를 통해 이미 1차 통과해 둔 건을 관리자가 승인하는 경우 자동 상속
    if actor_role == "manager" and approver_name and row["status"] == "관리자 승인 대기":
        conn.close()
        return review_inspection_by_manager(
            inspection_id=inspection_id,
            approver_name=approver_name,
            decision="approve",
            comment=action_taken,
        )

    now = datetime.now()
    now_str = now.strftime("%Y-%m-%d %H:%M")

    actual_minutes, time_audit_warn = resolve_elapsed_minutes(row["created_at"], elapsed_minutes)

    reasons: list[str] = []
    audit_flag = row["audit_flag"]
    if time_audit_warn:
        audit_flag = f"{audit_flag} | {time_audit_warn}" if audit_flag else time_audit_warn

    min_minutes = sop_rule.get("min_action_minutes", 3) if sop_rule else 3
    if actual_minutes < min_minutes:
        reasons.append(
            f"물리적 최소 소요 시간 미달 (보고: {actual_minutes}분 / SOP 최소 기준: {min_minutes}분 → 형식적 체크 의심)"
        )
        audit_flag = "단시간 형식적 체크 의심 — 현장 불시 실사 권고"

    vague_phrases = ["조심하겠습니다", "주의하겠습니다", "구두", "완료했습니다", "이상없음"]
    cleaned_evidences = [e.strip() for e in submitted_evidences if e and e.strip()]
    if any(p in action_taken for p in vague_phrases) and len(cleaned_evidences) == 0:
        reasons.append("구두 약속·단순 완료 문구만 제출됨 (객관적 조치 증빙 누락)")

    required_evidences = sop_rule.get("required_evidences", []) if sop_rule else []
    if required_evidences and len(cleaned_evidences) < len(required_evidences):
        reasons.append(
            f"SOP 필수 증빙 항목 부족 (제출 {len(cleaned_evidences)}건 / 필수 {len(required_evidences)}건: {', '.join(required_evidences)})"
        )

    if reasons:
        new_reject_count = (row["reject_count"] or 0) + 1
        if new_reject_count >= 2:
            audit_flag = f"형식적 보고 {new_reject_count}회 누적 — 공장장/안전관리자 현장 불시 실사 필요"

        reject_reason_text = " | ".join(reasons)
        cur.execute(
            """
            UPDATE inspections
            SET status = '반려(보완 필요)',
                action_taken = ?,
                evidences_json = ?,
                action_minutes = ?,
                reject_count = ?,
                reject_reason = ?,
                audit_flag = ?,
                verified_at = ?
            WHERE id = ?
            """,
            (
                action_taken,
                json.dumps(cleaned_evidences, ensure_ascii=False),
                actual_minutes,
                new_reject_count,
                reject_reason_text,
                audit_flag,
                now_str,
                inspection_id,
            ),
        )
        conn.commit()
        conn.close()
        return {
            "verdict": "REJECTED",
            "status": "반려(보완 필요)",
            "inspection_id": inspection_id,
            "location": row["location"],
            "elapsed_minutes": actual_minutes,
            "reject_count": new_reject_count,
            "reasons": reasons,
            "audit_flag": audit_flag,
            "required_evidences": required_evidences,
        }

    approval_threshold = sop_rule.get("require_manager_approval_score", 16) if sop_rule else 16
    if row["risk_score"] >= approval_threshold and (actor_role != "manager" or not approver_name):
        cur.execute(
            """
            UPDATE inspections
            SET status = '관리자 승인 대기',
                action_taken = ?,
                evidences_json = ?,
                action_minutes = ?,
                reject_reason = NULL,
                audit_flag = ?,
                verified_at = ?
            WHERE id = ?
            """,
            (
                action_taken,
                json.dumps(cleaned_evidences, ensure_ascii=False),
                actual_minutes,
                audit_flag,
                now_str,
                inspection_id,
            ),
        )
        conn.commit()
        conn.close()
        return {
            "verdict": "PENDING_MANAGER_APPROVAL",
            "status": "관리자 승인 대기",
            "inspection_id": inspection_id,
            "location": row["location"],
            "risk_score": row["risk_score"],
            "elapsed_minutes": actual_minutes,
            "audit_flag": audit_flag,
            "message": "1차 증빙 및 소요 시간 검증을 통과했습니다. 16점 이상 중대 위험 건은 안전관리자 승인 후 진입할 수 있습니다.",
        }

    cur.execute(
        """
        UPDATE inspections
        SET status = '완료',
            action_taken = ?,
            evidences_json = ?,
            action_minutes = ?,
            approver_name = ?,
            reject_reason = NULL,
            audit_flag = ?,
            verified_at = ?
        WHERE id = ?
        """,
        (
            action_taken,
            json.dumps(cleaned_evidences, ensure_ascii=False),
            actual_minutes,
            approver_name or "현장 관리자",
            audit_flag,
            now_str,
            inspection_id,
        ),
    )
    conn.commit()
    conn.close()
    return {
        "verdict": "APPROVED",
        "status": "완료",
        "inspection_id": inspection_id,
        "location": row["location"],
        "risk_score": row["risk_score"],
        "elapsed_minutes": actual_minutes,
        "approver_name": approver_name or "현장 관리자",
        "audit_flag": audit_flag,
        "verified_at": now_str,
        "message": "SOP 필수 증빙, 물리적 소요 시간, 관리자 2단계 승인이 모두 확인되어 점검 건이 최종 종결되었습니다.",
    }