import json
import os
import sys
import tempfile
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

KST = timezone(timedelta(hours=9))
BASE_DIR = Path(__file__).resolve().parent
KB_PATH = Path(os.environ.get("KB_PATH", str(BASE_DIR / "kb.json")))
LAW_API_OC = os.environ.get("LAW_API_OC", "").strip()
LAW_API_REFERER = os.environ.get("LAW_API_REFERER", "https://kipple99.github.io").strip()

SEARCH_URL = "https://www.law.go.kr/DRF/lawSearch.do"
SERVICE_URL = "https://www.law.go.kr/DRF/lawService.do"


def _fetch_text(url: str, params: dict[str, str], timeout: int = 20) -> str:
    query = urllib.parse.urlencode(params, encoding="utf-8")
    req = urllib.request.Request(
        f"{url}?{query}",
        headers={
            "User-Agent": "safety-agent-kb-sync/1.0",
            "Referer": LAW_API_REFERER,
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8")


def _as_list(val: Any) -> list[Any]:
    if val is None:
        return []
    return val if isinstance(val, list) else [val]


def get_latest_law_mst(law_name: str, cache: dict[str, dict[str, str]]) -> dict[str, str]:
    if law_name in cache:
        return cache[law_name]

    raw = _fetch_text(
        SEARCH_URL,
        {
            "OC": LAW_API_OC,
            "target": "eflaw",
            "type": "JSON",
            "query": law_name,
        },
    )
    data = json.loads(raw)
    laws = _as_list(data.get("LawSearch", {}).get("law"))
    exact = [
        item
        for item in laws
        if str(item.get("법령명한글", "")).strip() == law_name
        and str(item.get("현행연혁코드", "")).strip() == "현행"
    ]
    picked = exact[0] if exact else (laws[0] if laws else None)
    if not picked or not picked.get("법령일련번호"):
        raise RuntimeError(f"현행 법령을 찾을 수 없음: {law_name}")

    result = {
        "mst": str(picked["법령일련번호"]),
        "effective_date": str(picked.get("시행일자", "")).strip(),
    }
    cache[law_name] = result
    return result


def _extract_unit_text(unit: ET.Element) -> tuple[str, str]:
    title = (unit.findtext("조문제목") or "").strip()
    lines: list[str] = []

    main_content = (unit.findtext("조문내용") or "").strip()
    if main_content:
        lines.append(main_content)

    for hang in unit.findall("항"):
        h_text = (hang.findtext("항내용") or "").strip()
        if h_text:
            lines.append(h_text)
        for ho in hang.findall("호"):
            ho_text = (ho.findtext("호내용") or "").strip()
            if ho_text:
                lines.append(f"  {ho_text}")
            for mok in ho.findall("목"):
                mok_text = (mok.findtext("목내용") or "").strip()
                if mok_text:
                    lines.append(f"    {mok_text}")

    return title, "\n".join(lines)


def _find_matching_unit(units: list[ET.Element], jo_code: str) -> ET.Element | None:
    target_num = str(int(jo_code[:4]))
    branch_int = int(jo_code[4:]) if len(jo_code) >= 6 else 0
    target_branch = str(branch_int) if branch_int > 0 else ""

    for u in units:
        jo_yn = (u.findtext("조문여부") or "조문").strip()
        if jo_yn == "전문":
            continue
        num = (u.findtext("조문번호") or "").strip()
        branch = (u.findtext("조문가지번호") or "").strip()
        if num == target_num and branch == target_branch:
            return u
    return None


def fetch_article_text(
    mst: str,
    jo_code: str,
    effective_date: str,
    xml_cache: dict[str, list[ET.Element]],
) -> tuple[str, str]:
    """XML 본문에서 특정 조문번호(예: '009500')의 (제목, 본문)을 추출합니다."""
    if mst in xml_cache:
        matched = _find_matching_unit(xml_cache[mst], jo_code)
        if matched is not None:
            return _extract_unit_text(matched)

    params = {
        "OC": LAW_API_OC,
        "target": "eflaw",
        "type": "XML",
        "MST": mst,
        "JO": jo_code,
    }
    if effective_date:
        params["efYd"] = effective_date

    raw_xml = _fetch_text(SERVICE_URL, params)
    root = ET.fromstring(raw_xml)
    units = root.findall(".//조문단위")

    # 전체 조문이 내려온 경우 캐싱해 다음 조문 조회 시 재요청 생략
    if len(units) > 5:
        xml_cache[mst] = units

    matched = _find_matching_unit(units, jo_code)
    if matched is None:
        return "", ""
    return _extract_unit_text(matched)


def sync_kb() -> int:
    if not LAW_API_OC:
        print("오류: 환경변수 LAW_API_OC가 설정되지 않았습니다.", file=sys.stderr)
        return 1
    if not KB_PATH.exists():
        print(f"오류: KB 파일을 찾을 수 없습니다: {KB_PATH}", file=sys.stderr)
        return 1

    with KB_PATH.open("r", encoding="utf-8-sig") as f:
        kb_items: list[dict[str, Any]] = json.load(f)

    mst_cache: dict[str, dict[str, str]] = {}
    xml_cache: dict[str, list[ET.Element]] = {}
    now_str = datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")
    updated_count = 0
    warning_count = 0

    for item in kb_items:
        law_ref = item.get("law_ref")
        if not isinstance(law_ref, dict):
            continue

        law_name = str(law_ref.get("law_name", "")).strip()
        jo_codes = _as_list(law_ref.get("jo_codes"))
        expected_kw = str(law_ref.get("expected_title_keyword", "")).strip()
        if not law_name or not jo_codes:
            continue

        try:
            meta = get_latest_law_mst(law_name, mst_cache)
            titles: list[str] = []
            texts: list[str] = []
            for jo in jo_codes:
                t, body = fetch_article_text(meta["mst"], str(jo), meta["effective_date"], xml_cache)
                if not body:
                    raise RuntimeError(f"조문({jo}) 원문이 비어 있음 (삭제·이동 의심)")
                if t:
                    titles.append(t)
                texts.append(body)

            combined_text = "\n\n".join(texts)
            combined_titles = " ".join(titles)

            # 조문 개정/이동 감지 방어 로직
            if expected_kw and expected_kw not in combined_titles and expected_kw not in combined_text:
                item["source_verified"] = False
                item["sync_warning"] = f"조문 개정 감지: '{expected_kw}' 키워드 누락 (수동 검토 필요)"
                warning_count += 1
            else:
                changed = (
                    item.get("law_text") != combined_text
                    or item.get("effective_date") != meta["effective_date"]
                    or item.get("source_verified") is not True
                )
                item["law_text"] = combined_text
                item["effective_date"] = meta["effective_date"]
                item["source_verified"] = True
                item.pop("sync_warning", None)
                if changed:
                    item["last_synced_at"] = now_str
                    updated_count += 1

        except Exception as e:
            item["sync_warning"] = f"동기화 오류 ({now_str}): {e}"
            warning_count += 1
            print(f"[경고] {item.get('id')}: {e}", file=sys.stderr)

    # Atomic Write (임시 파일 저장 후 교체)
    fd, tmp_path = tempfile.mkstemp(dir=str(KB_PATH.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_f:
            json.dump(kb_items, tmp_f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, KB_PATH)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise

    print(f"동기화 완료 — 변경: {updated_count}건, 경고: {warning_count}건")
    return 0


if __name__ == "__main__":
    raise SystemExit(sync_kb())