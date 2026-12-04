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
                    action_taken = NULL,
                    evidences_json = '[]',
                    action_minutes = NULL,
                    approver_name = NULL,
                    reject_count = 0,
                    reject_reason = NULL,
                    audit_flag = NULL,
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
            action_taken TEXT,
            evidences_json TEXT,
            action_minutes REAL,
            approver_name TEXT,
            reject_count INTEGER NOT NULL DEFAULT 0,
            reject_reason TEXT,
            audit_flag TEXT,
            verified_at TEXT
        )
        """
    )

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

    # 초기 시드 데이터 (비어 있을 때만 삽입)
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
        (new_id, title, location, sop_id, risk_score, "점검 예정", due_at, created_at),
    )
    conn.commit()
    conn.close()

    return {
        "id": new_id,
        "title": title,
        "location": location,
        "sop_id": sop_id,
        "risk_score": risk_score,
        "status": "점검 예정",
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
        ORDER BY due_at ASC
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
        if is_overdue or due_dt <= cutoff:
            if is_overdue:
                overdue_count += 1
            results.append(
                {
                    "id": row["id"],
                    "title": row["title"],
                    "location": row["location"],
                    "sop_id": row["sop_id"],
                    "risk_score": row["risk_score"],
                    "status": row["status"],
                    "due_at": row["due_at"],
                    "created_at": row["created_at"],
                    "reject_count": row["reject_count"],
                    "audit_flag": row["audit_flag"],
                    "is_overdue": is_overdue,
                }
            )

    return {
        "filter": {"due_within_hours": due_within_hours, "min_risk_score": min_risk_score},
        "total_count": len(results),
        "overdue_count": overdue_count,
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
    4중 거짓 보고 방지 검증:
    1) 물리적 최소 소요 시간 검증 (서버 경과 시간 자동 계산 + 불일치 감사)
    2) SOP 필수 증빙 게이트
    3) 16점 이상 고위험 2단계 승인 (4-Eyes)
    4) 형식적 체크 반복 패턴 감사 플래그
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

    now = datetime.now()
    now_str = now.strftime("%Y-%m-%d %H:%M")

    # 서버 경과 시간 계산 및 보고 시간 대조
    actual_minutes, time_audit_warn = resolve_elapsed_minutes(row["created_at"], elapsed_minutes)

    reasons: list[str] = []
    audit_flag = row["audit_flag"]
    if time_audit_warn:
        audit_flag = f"{audit_flag} | {time_audit_warn}" if audit_flag else time_audit_warn

    # [1중] 물리적 최소 소요 시간 검증
    min_minutes = sop_rule.get("min_action_minutes", 3) if sop_rule else 3
    if actual_minutes < min_minutes:
        reasons.append(
            f"물리적 최소 소요 시간 미달 (보고: {actual_minutes}분 / SOP 최소 기준: {min_minutes}분 → 형식적 체크 의심)"
        )
        audit_flag = "단시간 형식적 체크 의심 — 현장 불시 실사 권고"

    # [2중] 핵심 증빙 게이트
    vague_phrases = ["조심하겠습니다", "주의하겠습니다", "구두", "완료했습니다", "이상없음"]
    cleaned_evidences = [e.strip() for e in submitted_evidences if e and e.strip()]
    if any(p in action_taken for p in vague_phrases) and len(cleaned_evidences) == 0:
        reasons.append("구두 약속·단순 완료 문구만 제출됨 (객관적 조치 증빙 누락)")

    required_evidences = sop_rule.get("required_evidences", []) if sop_rule else []
    if required_evidences and len(cleaned_evidences) < len(required_evidences):
        reasons.append(
            f"SOP 필수 증빙 항목 부족 (제출 {len(cleaned_evidences)}건 / 필수 {len(required_evidences)}건: {', '.join(required_evidences)})"
        )

    # 반려 처리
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

    # [3중] 16점 이상 고위험 2단계 승인 (4-Eyes)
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
            "message": "1차 증빙 및 소요 시간 검증을 통과했습니다. 다만 16점 이상 중대 위험 건은 작업자 단독 종결이 불가하므로 관리자(반장/안전관리자) 실명 확인 후 최종 종결됩니다.",
        }

    # 최종 승인(종결)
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