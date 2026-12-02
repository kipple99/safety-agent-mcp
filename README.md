# 🛡️ Safety-Assistant MCP — 현장 맞춤형 AI 안전관리 비서

> **업종 불문, 우리 현장 안전수칙만 붙여넣으면 10초 만에 전용 안전 비서가 되는 범용 AI 에이전트 플랫폼**  
> *(대표 실증 모델: 1인 안전관리자가 현장을 도맡는 중소 제조업)*

---

## 1. 프로젝트 개요 및 기획 의도

### 1.1 해결하려는 문제
중소 제조업·물류·건설·매장 현장의 안전관리자는 법적 책임(중대재해처벌법·산업안전보건법)은 무겁지만 인력이 부족해 위험성평가, 재점검 관리, 법령 확인을 혼자 감당합니다. 기존 범용 AI 챗봇을 현장에 도입하려 해도 다음 3가지 한계 때문에 실무 적용이 어렵습니다.

1. **법령 환각(Hallucination) 위험:** 존재하지 않는 법령 조항을 지어내거나, 회전체 작업에 "면장갑 착용" 같은 치명적 오답을 제시할 수 있음.
2. **형식적 체크리스트(3초 컷 거짓 보고):** 현장이 바쁘면 체크리스트를 1분 만에 전부 "완료" 처리하고 넘어가 동일 사고가 재발함.
3. **높은 입력 피로도(Intervention):** 작업자에게 긴 타이핑과 반복 질문을 요구하면 현장에서 시스템을 외면함.

### 1.2 해결 전략 (Closed-Loop 안전관리)
**Safety-Assistant MCP**는 단순 질의응답 봇이 아니라, **사내 작업표준서(SOP) + 최근 30일 재발 이력 + 법제처 현행 법령**을 결합해 진단하고, **4중 거짓 보고 차단 검증**과 **3D 디지털 트윈 시각화**로 현장 안전 업무를 끝까지 완결하는 도메인 특화 AI 에이전트입니다.

---

## 2. 기술 스택 (Tech Stack)

| 영역 | 사용 기술 | 채택 이유 및 역할 |
| :--- | :--- | :--- |
| **MCP Server** | Python 3.11+, `FastMCP` (`mcp` SDK) | LLM(Claude·카카오 에이전트 빌더)과 현장 도구 9종을 표준 프로토콜로 연결 |
| **Database** | SQLite (`sqlite3` 내장) | 별도 DB 서버 없이 점검 일정(`inspections`)과 과거 사고 이력(`incident_history`) 영구 저장 |
| **Knowledge Base** | JSON (`kb.json`, `sop.json`) | 검증된 법령 원문과 사내 SOP를 구조화해 환각 차단 및 동적 SOP 학습 지원 |
| **External API** | 국가법령정보센터 OPEN API (`open.law.go.kr`) | `lawSearch.do`(JSON) + `lawService.do`(XML)로 현행 법령 원문 매일 자동 동기화 |
| **3D Visualization** | HTML5, Vanilla JS, `Three.js` (r128), `OrbitControls` | 별도 앱 설치 없이 브라우저에서 즉시 열리는 경량 3D 미니 디지털 트윈 뷰어 |
| **CI/CD & Hosting** | GitHub Actions, GitHub Pages | 매일 03:00 KST 법령 자동 동기화 커밋 + 3D 뷰어 HTTPS 정적 호스팅 |

---

## 3. 전체 시스템 아키텍처

```text
[사용자 / 현장 관리자 (Claude · 카카오 에이전트 빌더)]
                         │
                         ▼ (MCP Protocol / Stdio)
        [Safety-Assistant MCP Server (server.py)]
          ├── 1) SOP & 이력 조회 ──▶ sop.json / safety.db (SQLite)
          ├── 2) 동적 SOP 학습   ──▶ register_custom_sop ──▶ sop.json 영구 추가
          ├── 3) 법령 근거 검색  ──▶ kb.json ◀── [GitHub Actions 매일 03:00 KST]
          │                                            ▲ (open.law.go.kr API)
          ├── 4) KOSHA 5×4 평가  ──▶ calc_risk_assessment (빈도 1~5 × 강도 1~4)
          ├── 5) 4중 무결성 검증 ──▶ verify_and_close_inspection (반려 / 4-Eyes / 종결)
          └── 6) 시각화 & 전파   ──▶ 3D 디지털 트윈 (GitHub Pages) / 카카오 알림
```

---

## 4. 데이터 모델 및 스키마 상세 (재구현 명세)

### 4.1 SQLite DB (`safety.db` — `db.py`에서 자동 생성)

#### ① `inspections` 테이블 (점검 일정 및 4중 검증 상태)
| 컬럼명 | 타입 | 설명 |
| :--- | :--- | :--- |
| `id` | `TEXT PK` | 점검 고유 ID (예: `CHK-001`, 자동 증가) |
| `title` | `TEXT` | 점검 제목 |
| `location` | `TEXT` | 설비명 / 위치 |
| `sop_id` | `TEXT` | 매칭된 사내 SOP ID (예: `SOP-ROBOT-01`) |
| `risk_score` | `INTEGER` | KOSHA 5×4 위험성 점수 (1~20) |
| `status` | `TEXT` | `미조치` / `점검 예정` / `반려(보완 필요)` / `관리자 승인 대기` / `완료` |
| `due_at` | `TEXT` | 점검 기한 (`YYYY-MM-DD HH:MM`) |
| `created_at` | `TEXT` | 등록 시각 (`YYYY-MM-DD HH:MM`) |
| `action_taken` | `TEXT` | 작업자가 보고한 조치 내용 |
| `evidences_json` | `TEXT` | 제출된 증빙 목록(JSON 배열 문자열) |
| `action_minutes` | `REAL` | 실제 조치 소요 시간(분) |
| `approver_name` | `TEXT` | 2단계 최종 승인자(반장·안전관리자) 실명 |
| `reject_count` | `INTEGER` | 형식적 보고 누적 반려 횟수 (2회 이상 시 불시 실사 플래그) |
| `reject_reason` | `TEXT` | 최근 반려 사유 |
| `audit_flag` | `TEXT` | 감사 경보 문구 (단시간 체크 의심 / 반복 반려 실사 필요) |
| `verified_at` | `TEXT` | 최근 검증 수행 시각 |

#### ② `incident_history` 테이블 (최근 30일 과거 사고·지적 이력)
| 컬럼명 | 타입 | 설명 |
| :--- | :--- | :--- |
| `id` | `TEXT PK` | 이력 ID (예: `HIST-001`) |
| `location` | `TEXT` | 설비명 / 위치 |
| `sop_id` | `TEXT` | 관련 SOP ID |
| `hazard_type` | `TEXT` | 위험 유형 |
| `occurred_at` | `TEXT` | 발생 일시 (`YYYY-MM-DD HH:MM`) |
| `summary` | `TEXT` | 사고·적발 상세 내용 |
| `was_formal_check` | `INTEGER` | 형식적 구두 종결 후 재발 여부 (`0` 또는 `1`) |

---

### 4.2 사내 작업표준서 (`sop.json`)
```json
{
  "sop_id": "SOP-ROBOT-01",
  "facility_keywords": ["로봇", "자동화", "셀", "인터록", "끼임"],
  "facility_name": "자동화 로봇 셀 1라인",
  "normal_rule": "자동 운전 중 끼임 발생 시 설비 정지 및 키 스위치 전환 후 진입. 마스터키 단독 사용 금지.",
  "quick_options": [
    "[1] 자동 일시정지(Pause) + 인터록 우회 진입",
    "[2] 수동 저속 티칭 모드 (데드맨 스위치 + 외부 감시자 배치)",
    "[3] 확인 불가 (보수적 작업중지 적용)"
  ],
  "exception_condition": "저속 티칭(250mm/s 이하) + 데드맨 스위치 + 외부 감시자 1인 이상 배치 시 예외 허용",
  "min_action_minutes": 5,
  "require_manager_approval_score": 16,
  "required_evidences": [
    "인터록 우회 키 회수 및 관리자 보관함 반납 번호",
    "안전문 도어 센서 정상 작동 테스트 결과",
    "조치 후 현장 사진 또는 점검자 실명 확인"
  ]
}
```

---

### 4.3 법령 지식베이스 (`kb.json`)
현장용 필드(`hazard_type`, `keywords`, `recommendation`)와 API 자동 동기화 필드(`law_text`, `effective_date`, `last_synced_at`)를 분리해 덮어쓰기 사고를 방지합니다.

```json
{
  "id": "KB-012",
  "hazard_type": "회전체(CNC·선반·드릴) 작업 시 면장갑 착용으로 인한 말림 위험",
  "description": "회전 중인 스핀들·척 주변 작업 시 말림 위험이 있는 면장갑을 착용한 상태",
  "accident_type": "말림·절단",
  "law_ref": {
    "law_name": "산업안전보건기준에 관한 규칙",
    "jo_codes": ["009500"],
    "expected_title_keyword": "장갑"
  },
  "source": "산업안전보건기준에 관한 규칙 제95조 (장갑의 사용 금지)",
  "law_text": "(sync_law_kb.py가 법제처 API에서 매일 자동 갱신하는 원문 영역)",
  "effective_date": "20260302",
  "last_synced_at": "2026-12-02 15:30 KST",
  "recommendation": "회전체 작업 시 면장갑 착용 금지, 0 RPM 정지 확인 후 전용 칩 갈고리 사용",
  "source_verified": true
}
```

---

## 5. 핵심 기능 및 비즈니스 로직 상세

### 5.1 원탭 UX & Fail-Safe 보수적 선조치 (`system_prompt.md`)
* 긴급 상황에서는 역질문으로 시간을 끌지 않고 **가장 위험한 상태 기준(Fail-Safe)**으로 즉시 작업 중지 및 1차 평가안을 먼저 제시합니다.
* 맥락 확인이 필요한 경우에도 자유 타이핑 대신 SOP의 `quick_options`를 **`[1] / [2] / [3]` 원탭 선택지**로 최대 1회만 제시합니다.

### 5.2 맥락 결합 추론 & KOSHA 5×4 위험성평가
* 고용노동부·KOSHA 공식 **빈도(1~5) × 강도(1~4) = 최대 20점** 기준을 적용합니다. (16점 이상: 매우 높음/작업중지, 12점 이상: 높음/당일 개선)
* `get_facility_context`에서 최근 30일 내 유사 이력이 2건 이상이거나 형식적 종결 후 재발 이력이 감지되면 `recurrence_warning: true`를 반환하고, 빈도(+1) 상향 및 설비·관리적 근본 대책(예: 피더 정렬 보전, 교대조 키 수량 인계)을 도출합니다.

### 5.3 4중 거짓 보고 방지 검증 (`db.py` → `verify_and_close_inspection`)
| 검증 계층 | 판정 조건 | 시스템 처리 결과 |
| :--- | :--- | :--- |
| **1. 물리적 최소 소요 시간** | `elapsed_minutes < sop.min_action_minutes` | `REJECTED` (단시간 형식적 체크 의심 플래그 기록) |
| **2. 핵심 증빙 게이트** | 구두 약속("조심하겠습니다")만 제출하거나 `len(evidences) < len(required_evidences)` | `REJECTED` (누락된 필수 증빙 목록 안내) |
| **3. 고위험 2단계 승인 (4-Eyes)** | `risk_score >= 16` 이면서 `actor_role != "manager"` 또는 `approver_name` 누락 | `PENDING_MANAGER_APPROVAL` (관리자 실명 확인 전까지 종결 잠금) |
| **4. 반복 반려 감사 로그** | `reject_count >= 2` 누적 | `audit_flag`에 **"공장장/안전관리자 현장 불시 실사 필요"** 경보 생성 |

### 5.4 동적 SOP 자동 학습 (`register_custom_sop`)
* 사내 SOP에 없는 설비나 타 업종(물류창고·건설·매장) 안전수칙 텍스트를 입력하면, 에이전트가 `normal_rule`, `quick_options`, `min_action_minutes`, `required_evidences`를 구조화해 `sop.json`에 `SOP-CUSTOM-001` 형태로 영구 저장합니다. 등록 즉시 위험 진단 및 4중 검증에 반영됩니다.

### 5.5 법제처 OPEN API 자동 동기화 (`sync_law_kb.py` + GitHub Actions)
* **API 호출 규격:**
  * 목록 조회: `https://www.law.go.kr/DRF/lawSearch.do` (`target=eflaw`, `type=JSON`, `Referer: https://kipple99.github.io`) → 최신 `MST`(법령일련번호) 및 `efYd`(시행일자) 확보
  * 본문 조회: `https://www.law.go.kr/DRF/lawService.do` (`target=eflaw`, `type=XML`, `MST`, `efYd`, `JO`) → 파이썬 내장 `xml.etree.ElementTree`로 조문·항·호·목 파싱
* **안전장치:**
  * 조문 개정·삭제로 `expected_title_keyword`가 누락되면 `source_verified: false`로 자동 전환 및 경고 기록
  * API 장애 시 파일 손상을 막기 위해 임시 파일에 쓴 뒤 교체(**Atomic Write**)
* **스케줄러:** `.github/workflows/sync-law-kb.yml`이 매일 03:00 KST 자동 실행되며, `kb.json`에 실제 변경이 있을 때만 자동 커밋·푸시합니다.

### 5.6 3D 미니 디지털 트윈 뷰어 (`viewer/index.html`)
* **지원 씬 3종:** `robot_interlock`(자동화 로봇 셀 인터록 우회), `press_pinch`(유압 프레스 끼임), `forklift_pedestrian`(출하장 지게차 통로)
* **동적 URL 파라미터 연동:** `?scenario=robot_interlock&location=설비명&score=20&action=조치요약`을 읽어 좌상단 HUD, 위험도 배지, 3D 경광등 색상에 실시간 반영합니다.
* **개선 전/후 토글:** 하단 버튼 클릭 시 안전문 개폐, 로봇 정지, LOTO 자물쇠·안전블록·보행자 통로 설치 상태를 3D로 즉시 비교합니다.

---

## 6. MCP 도구(Tools) API 명세 (v3 · 총 9종)

| 도구명 | 주요 입력 파라미터 | 반환값 및 동작 |
| :--- | :--- | :--- |
| `get_facility_context` | `facility_query: str` | 매칭된 SOP, 30일 재발 이력, `recurrence_warning`, 미등록 안내 반환 |
| `register_custom_sop` | `facility_name`, `facility_keywords`, `normal_rule`, `quick_options`, `exception_condition`, `min_action_minutes`, `required_evidences` | `sop.json`에 신규 SOP(`SOP-CUSTOM-XXX`) 영구 저장 |
| `kb_search_law` | `keywords: list[str]` | `kb.json`에서 가중치 매칭 상위 3건 반환 (미등록 시 고정 문구 반환) |
| `calc_risk_assessment` | `hazard: str`, `freq: int(1~5)`, `severity: int(1~4)` | KOSHA 5×4 점수, 등급, 권고 조치, 알림 추천 여부 반환 |
| `register_inspection_schedule` | `title`, `location`, `due_at(YYYY-MM-DD HH:MM)`, `risk_score`, `sop_id` | `safety.db`에 `CHK-XXX` 점검 일정 등록 |
| `verify_and_close_inspection` | `inspection_id`, `action_taken`, `submitted_evidences`, `elapsed_minutes`, `actor_role`, `approver_name` | 4중 검증 수행 후 `REJECTED` / `PENDING_MANAGER_APPROVAL` / `APPROVED` 반환 |
| `list_pending_inspections` | `due_within_hours: int = 24`, `min_risk_score: int = 12` | 기한 초과, 반려 누적, 감사 플래그가 걸린 미완료 점검 브리핑 |
| `get_3d_simulation_link` | `scenario_type`, `location`, `risk_score`, `action_summary` | `VIEWER_BASE_URL` 기반 동적 쿼리 파라미터 3D 뷰어 URL 생성 |
| `send_kakao_alert` | `recipient`, `message`, `risk_level` | 카카오톡 안전 알림 미리보기 및 모의(MOCK) 발송 로그 반환 |

---

## 7. 프로젝트 파일 구조

```text
safety-agent-mcp/
├── server.py                      # FastMCP 메인 서버 (9개 도구)
├── db.py                          # SQLite 스키마, 시드 데이터, 이력 조회, 4중 검증 로직
├── sync_law_kb.py                 # 법제처 OPEN API 연동 kb.json 자동 동기화 스크립트
├── kb.json                        # 산업안전보건법·기준 규칙 지식베이스
├── sop.json                       # 사내 설비별 작업표준서(SOP) 및 검증 기준
├── system_prompt.md               # 에이전트 행동 지침 (원탭 UX, 환각 방지, 폐루프)
├── requirements.txt               # Python 의존성 (mcp)
├── .gitignore                     # OS별 환경 파일(.venv, .mcp.json, safety.db) 제외
├── viewer/
│   └── index.html                 # Three.js 3D 미니 디지털 트윈 뷰어
└── .github/
    └── workflows/
        └── sync-law-kb.yml        # 매일 03:00 KST 법령 자동 동기화 Actions
```

---

## 8. 설치 및 실행 가이드 (Windows / macOS 공통)

### 8.1 환경 구축
```bash
git clone [https://github.com/kipple99/safety-agent-mcp.git](https://github.com/kipple99/safety-agent-mcp.git)
cd safety-agent-mcp

# 가상환경 생성 및 패키지 설치
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS:   source .venv/bin/activate
pip install -r requirements.txt
```

### 8.2 MCP 클라이언트 설정 (`.mcp.json` — 로컬 전용, Git 제외)
```json
{
  "mcpServers": {
    "safety-assistant": {
      "command": "<절대경로>/.venv/bin/python",
      "args": ["<절대경로>/server.py"],
      "env": {
        "DB_PATH": "<절대경로>/safety.db",
        "KB_PATH": "<절대경로>/kb.json",
        "SOP_PATH": "<절대경로>/sop.json",
        "VIEWER_BASE_URL": "[https://kipple99.github.io/safety-agent-mcp/viewer/index.html](https://kipple99.github.io/safety-agent-mcp/viewer/index.html)"
      }
    }
  }
}
```
*(Windows는 `command`를 `.venv/Scripts/python.exe`로 지정)*

### 8.3 법령 동기화 수동 실행
```bash
# Windows: $env:LAW_API_OC="(발급키)"
# macOS:   export LAW_API_OC="(발급키)"
python sync_law_kb.py
```

---

## 9. 앞으로 할 일 (Roadmap & TODO)

- [x] v3 MCP 서버(9개 도구) 및 SQLite 4중 거짓 보고 방지 검증 구현
- [x] Three.js 3D 미니 디지털 트윈 뷰어(로봇 셀·프레스·지게차) 및 URL 동적 HUD 연동
- [x] 국가법령정보센터 OPEN API(`eflaw` JSON/XML) 연동 및 `sync_law_kb.py` 검증 완료
- [ ] **GitHub 업로드 및 배포:** 저장소 푸시, `LAW_API_OC` Secret 등록, GitHub Actions 수동 실행 확인, GitHub Pages 3D 뷰어 HTTPS 활성화
- [ ] **범용 플랫폼 온보딩 프롬프트 고도화:** `system_prompt.md`에 심사위원용 첫 화면 원탭 체험 메뉴 3종(대표 제조 실증 / 거짓 보고 차단 / 타 업종 10초 SOP 세팅) 추가
- [ ] **기존 법령(`KB-001`~`KB-010`) `law_ref` 매핑 확장:** 전체 지식베이스 14건 모두 자동 동기화 대상으로 편입
- [ ] **카카오 서비스 연계 고도화:** 카카오맵 로컬 API 기반 인근 응급실·수지접합 병원 조회 도구(`find_nearby_emergency`) 추가 및 12/4 오픈 예정 카카오 에이전트 빌더 이식(카카오톡/톡캘린더 실연동)
- [ ] **공모전 최종 제출물 제작:** 기획서 작성 및 핵심 폐루프(발견→3D→반려→4-Eyes 승인→타 업종 10초 확장) 시연 영상 촬영