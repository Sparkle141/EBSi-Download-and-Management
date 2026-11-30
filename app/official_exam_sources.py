from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from archive_config import APP_DIR, PROJECT_ROOT, load_routes
from kice_homepage_source import build_kice_homepage_rows


EBSI_PREVIOUS_PAPER_PAGE = "https://www.ebsi.co.kr/ebs/xip/xipc/previousPaperList.ebs?targetCd=D300"
EBSI_PREVIOUS_PAPER_AJAX = "https://www.ebsi.co.kr/ebs/xip/xipc/previousPaperListAjax.ajax"
EBSI_DOWNLOAD_BASE = "https://wdown.ebsi.co.kr/W61001/01exam"

SUBJECT_ID = "63002"
SUBJECT_NAME = "생활과 윤리"
AREA_ORD = "5"
TARGET_CD = "D300"

SESSION_TO_MONTH = {
    "3월": "03",
    "4월": "04",
    "5월": "05",
    "6월": "06",
    "7월": "07",
    "8월": "08",
    "9월": "09",
    "10월": "10",
    "11월": "11",
    "12월": "12",
    "수능": "11",
}

KICE_DEFAULT_SESSIONS = ["6월", "9월", "수능"]
OFFICE_DEFAULT_SESSIONS = ["3월", "4월", "5월", "7월", "10월"]

SPECIAL_EXECUTION_MONTHS = {
    ("2021", "수능"): "12",
    ("2023", "9월"): "08",
}

SESSION_LABEL = {
    "3월": "3월-학력평가",
    "4월": "4월-학력평가",
    "5월": "5월-학력평가",
    "6월": "6월-모의평가",
    "7월": "7월-학력평가",
    "8월": "8월",
    "9월": "9월-모의평가",
    "10월": "10월-학력평가",
    "11월": "11월-학력평가",
    "12월": "12월",
    "수능": "대학수학능력시험",
}

OFFICE_TITLE_PATTERN = re.compile(r"(학력평가|학평)")
OFFICE_SESSION_TITLE_PATTERN = re.compile(r"(?P<month>1[0-2]|[1-9])월")

AREA_ORD_TO_FULLSERVICE = {
    "1": "국어",
    "2": "수학",
    "3": "영어",
    "4": "한국사",
    "5": "사회",
    "6": "과학",
    "7": "직업",
    "8": "제2외/한문",
}

AREA_ORD_TO_KICE = {
    "1": "국어",
    "2": "수학",
    "3": "영어",
    "4": "한국사",
    "5": "사회탐구",
    "6": "과학탐구",
    "7": "직업탐구",
    "8": "제2외국어/한문",
}

EBS_DOCS = {
    "문제": {
        "function": "goDownLoadP",
        "fs_function": "goDownMainP",
        "kind": "problem_pdf",
        "extension": ".pdf",
    },
    "정답": {
        "function": "goDownLoadJ",
        "fs_function": "goDownMainJ",
        "kind": "answer_image",
        "extension": ".png",
    },
    "해설": {
        "function": "goDownLoadH",
        "fs_function": "goDownMainH",
        "kind": "solution_pdf",
        "extension": ".pdf",
    },
    "듣기": {
        "function": "goDownLoadR",
        "fs_function": "goDownMainR",
        "kind": "listening_audio",
        "extension": ".mp3",
        "english_only": True,
    },
    "대본": {
        "function": "goDownLoadD",
        "fs_function": "goDownMainD",
        "kind": "listening_script",
        "extension": ".pdf",
        "english_only": True,
    },
}

RETRYABLE_HTTP_STATUS = {429, 500, 502, 503, 504}


@dataclass
class SourceRow:
    academic_year: str
    execution_year: str
    session: str
    execution_month: str
    subject: str
    doc_group: str
    source_org: str
    source_route: str
    title: str
    url: str
    recommended_filename: str
    reachable: str
    http_status: str
    content_type: str
    content_length: str
    sha256: str
    local_path: str
    note: str


def safe_filename_part(value: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", value).strip()


def academic_to_execution_year(academic_year: str) -> str:
    return str(int(academic_year) - 1)


def display_to_execution_year(display_year: str, exam_family: str) -> str:
    if exam_family == "office":
        return str(int(display_year))
    return academic_to_execution_year(display_year)


def execution_month_for(academic_year: str, session: str, special_months: dict[tuple[str, str], str] | None = None) -> str:
    mapping = special_months or SPECIAL_EXECUTION_MONTHS
    return mapping.get((academic_year, session), SESSION_TO_MONTH[session])


def month_session_label(month: str) -> str:
    return f"{int(month)}월"


def classify_session_from_title(title: str, exam_family: str) -> str:
    """Identify exam session cleanly from official title (KICE 6/9/수능 or office 학평)."""
    normalized = re.sub(r"\s+", "", title or "")
    if not normalized:
        return ""
    if exam_family == "kice":
        if "학평" in normalized or "학력평가" in normalized:
            return ""
        if "대학수학능력시험" in normalized or ("수능" in normalized and "예시" not in normalized and "예비" not in normalized):
            return "수능"
        if "6월" in normalized and ("모평" in normalized or "모의평가" in normalized):
            return "6월"
        if "9월" in normalized and ("모평" in normalized or "모의평가" in normalized):
            return "9월"
        return ""
    if exam_family == "office":
        if "모평" in normalized or "모의평가" in normalized or "대학수학능력시험" in normalized:
            return ""
        if OFFICE_TITLE_PATTERN.search(normalized):
            match = OFFICE_SESSION_TITLE_PATTERN.search(normalized)
            if match:
                return month_session_label(match.group("month"))
        return ""
    return ""


def merge_note(*parts: str) -> str:
    return "; ".join(part for part in parts if part)


def row_rank(row: SourceRow) -> tuple[int, int, int]:
    return (
        1 if row.reachable == "yes" else 0,
        1 if row.url else 0,
        1 if row.title else 0,
    )


def dedupe_source_rows(rows: list[SourceRow]) -> list[SourceRow]:
    selected: dict[tuple[str, str, str, str, str], tuple[int, SourceRow]] = {}
    for index, row in enumerate(rows):
        key = (row.academic_year, row.session, row.subject, row.doc_group, row.source_org)
        current = selected.get(key)
        if current is None or row_rank(row) > row_rank(current[1]):
            selected[key] = (index, row)
    return [row for _index, row in sorted(selected.values(), key=lambda item: item[0])]


def listing_mismatch_note(title: str, exam_family: str) -> str:
    if not title:
        return ""
    classified = classify_session_from_title(title, exam_family)
    if classified:
        return ""
    if exam_family == "kice":
        return "평가원 정식 제목(6월/9월 모의평가, 대학수학능력시험)과 달라 제외함"
    return "교육청 학력평가 제목이 아니어서 제외함"


def request_bytes(url: str, data: bytes | None = None, headers: dict[str, str] | None = None, timeout: int = 20) -> bytes:
    merged_headers = {
        "User-Agent": "Mozilla/5.0",
        "Referer": EBSI_PREVIOUS_PAPER_PAGE,
    }
    if headers:
        merged_headers.update(headers)
    request = urllib.request.Request(url, data=data, headers=merged_headers)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            if exc.code in RETRYABLE_HTTP_STATUS and attempt < 2:
                time.sleep(1.2 * (attempt + 1))
                continue
            raise
        except urllib.error.URLError:
            if attempt < 2:
                time.sleep(1.2 * (attempt + 1))
                continue
            raise
    raise RuntimeError("요청 재시도 횟수를 초과했습니다.")


def fetch_ebsi_listing(
    execution_year: str,
    month: str,
    timeout: int,
    subject_id: str = SUBJECT_ID,
    area_ord: str = AREA_ORD,
    target_cd: str = TARGET_CD,
    ajax_url: str = EBSI_PREVIOUS_PAPER_AJAX,
    referer_url: str | None = None,
) -> str:
    payload = urllib.parse.urlencode(
        {
            "targetCd": target_cd,
            "yearList": execution_year,
            "monthList": month,
            "arOrd": area_ord,
            "subjIdList": subject_id,
            "sort": "recent",
            "paperId": "",
            "paperNo": "",
            "lvl": "",
        }
    ).encode("utf-8")
    data = request_bytes(
        ajax_url,
        data=payload,
        headers={
            "Referer": referer_url or f"https://www.ebsi.co.kr/ebs/xip/xipc/previousPaperList.ebs?targetCd={target_cd}",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "X-Requested-With": "XMLHttpRequest",
        },
        timeout=timeout,
    )
    return data.decode("utf-8", "replace")


def first_arg_for_function(listing_html: str, function_name: str) -> str:
    pattern = re.compile(rf"{re.escape(function_name)}\('([^']*)'", re.S)
    match = pattern.search(listing_html)
    return html.unescape(match.group(1)) if match else ""


def title_from_listing(listing_html: str) -> str:
    match = re.search(r'<div class="qus_tit">(.*?)</div>', listing_html, re.S)
    if not match:
        return ""
    title = re.sub(r"<.*?>", "", match.group(1))
    title = html.unescape(title)
    return re.sub(r"\s+", " ", title.replace("\xa0", " ")).strip()


def absolute_ebs_url(raw: str, download_base: str = EBSI_DOWNLOAD_BASE) -> str:
    if raw.startswith("http://") or raw.startswith("https://"):
        return raw
    return download_base + raw


def session_label_for(session: str, exam_family: str) -> str:
    if exam_family == "office":
        if session.endswith("월"):
            return f"{session}-학력평가"
        return SESSION_LABEL.get(session, session)
    return SESSION_LABEL.get(session, session)


def recommended_filename(
    academic_year: str,
    session: str,
    subject_name: str,
    doc_group: str,
    extension: str,
    exam_family: str = "kice",
    source_suffix: str = "",
) -> str:
    sess_lbl = session_label_for(session, exam_family)
    subj_part = safe_filename_part(subject_name)
    doc_part = safe_filename_part(doc_group)
    suffix_part = f"-{safe_filename_part(source_suffix)}" if source_suffix else ""
    if exam_family == "office":
        return f"{academic_year}년-{sess_lbl}-{subj_part}-{doc_part}{suffix_part}{extension}"
    return f"{academic_year}학년도-{sess_lbl}-{subj_part}-{doc_part}{suffix_part}{extension}"


def filename_extension(default_extension: str, url: str, content_type: str) -> str:
    suffix = Path(urllib.parse.urlparse(url).path).suffix.lower()
    if suffix in {".pdf", ".png", ".jpg", ".jpeg", ".zip", ".mp3", ".hwp"}:
        return suffix

    content_type = content_type.split(";", 1)[0].strip().lower()
    return {
        "application/pdf": ".pdf",
        "application/zip": ".zip",
        "application/x-zip-compressed": ".zip",
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "audio/mpeg": ".mp3",
    }.get(content_type, default_extension)


def probe_url(url: str, timeout: int, referer: str = EBSI_PREVIOUS_PAPER_PAGE) -> dict[str, str]:
    if not url:
        return {
            "reachable": "no",
            "http_status": "",
            "content_type": "",
            "content_length": "",
            "note": "URL 없음",
        }
    try:
        for attempt in range(3):
            try:
                request = urllib.request.Request(
                    url,
                    headers={
                        "User-Agent": "Mozilla/5.0",
                        "Referer": referer,
                        "Range": "bytes=0-63",
                    },
                )
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    response.read(1)
                    return {
                        "reachable": "yes",
                        "http_status": str(response.status),
                        "content_type": response.headers.get("content-type", ""),
                        "content_length": response.headers.get("content-length", ""),
                        "note": "",
                    }
            except urllib.error.HTTPError as exc:
                if exc.code in RETRYABLE_HTTP_STATUS and attempt < 2:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise
            except urllib.error.URLError:
                if attempt < 2:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise
    except urllib.error.HTTPError as exc:
        return {
            "reachable": "no",
            "http_status": str(exc.code),
            "content_type": exc.headers.get("content-type", "") if exc.headers else "",
            "content_length": exc.headers.get("content-length", "") if exc.headers else "",
            "note": str(exc),
        }
    except Exception as exc:
        return {
            "reachable": "unknown",
            "http_status": "",
            "content_type": "",
            "content_length": "",
            "note": f"{type(exc).__name__}: {exc}",
        }


def _special_months_from_routes(routes: dict) -> dict[tuple[str, str], str]:
    mapping = dict(SPECIAL_EXECUTION_MONTHS)
    for key, month in routes.get("special_execution_months", {}).items():
        if "|" in key:
            yr, sess = key.split("|", 1)
            mapping[(yr.strip(), sess.strip())] = str(month).strip()
    return mapping


def _is_english_subject(area_ord: str, subject_name: str) -> bool:
    return str(area_ord) == "3" or "영어" in subject_name


def build_ebsi_past_rows(
    academic_years: Iterable[str],
    sessions: Iterable[str],
    timeout: int,
    subject_id: str = SUBJECT_ID,
    subject_name: str = SUBJECT_NAME,
    area_ord: str = AREA_ORD,
    target_cd: str = TARGET_CD,
    exam_family: str = "kice",
    include_missing: bool = False,
    routes: dict | None = None,
) -> list[SourceRow]:
    if not subject_id:
        return []

    routes = routes or load_routes()
    ebsi_cfg = routes.get("ebsi", {})
    page_base = ebsi_cfg.get("previous_paper_page", "https://www.ebsi.co.kr/ebs/xip/xipc/previousPaperList.ebs")
    source_route = f"{page_base}?targetCd={target_cd}"
    ajax_url = ebsi_cfg.get("previous_paper_ajax", EBSI_PREVIOUS_PAPER_AJAX)
    download_base = ebsi_cfg.get("download_base", EBSI_DOWNLOAD_BASE)
    special_months = _special_months_from_routes(routes)
    is_english = _is_english_subject(area_ord, subject_name)

    requests_to_run: list[tuple[str, str, str, str]] = []
    seen_req: set[tuple[str, str]] = set()
    for academic_year in academic_years:
        execution_year = display_to_execution_year(academic_year, exam_family)
        for session in sessions:
            month = execution_month_for(academic_year, session, special_months)
            key = (execution_year, month)
            if key in seen_req:
                continue
            seen_req.add(key)
            requests_to_run.append((academic_year, execution_year, session, month))

    def _query_one(req_item: tuple[str, str, str, str]) -> list[SourceRow]:
        academic_year, execution_year, session, month = req_item
        try:
            listing = fetch_ebsi_listing(
                execution_year,
                month,
                timeout,
                subject_id=subject_id,
                area_ord=area_ord,
                target_cd=target_cd,
                ajax_url=ajax_url,
                referer_url=source_route,
            )
            title = title_from_listing(listing)
            fetch_note = ""
        except Exception as exc:
            listing = ""
            title = ""
            fetch_note = f"EBSi 목록 조회 실패: {type(exc).__name__}: {exc}"

        classified_session = classify_session_from_title(title, exam_family) if title else ""
        mismatch_note = listing_mismatch_note(title, exam_family)
        if not title and not include_missing:
            return []
        if mismatch_note and not include_missing:
            return []

        effective_session = classified_session or session
        listing_for_docs = "" if mismatch_note else listing

        doc_specs: list[tuple[str, dict, str]] = []
        for doc_group, config in EBS_DOCS.items():
            if config.get("english_only") and not is_english:
                continue
            raw_url = first_arg_for_function(listing_for_docs, config["function"])
            url = absolute_ebs_url(raw_url, download_base) if raw_url else ""
            doc_specs.append((doc_group, config, url))

        urls_to_probe = [url for _dg, _cfg, url in doc_specs]
        probes: list[dict[str, str]] = []
        for url in urls_to_probe:
            if url:
                probes.append(probe_url(url, timeout, referer=source_route))
            else:
                probes.append(
                    {
                        "reachable": "no",
                        "http_status": "",
                        "content_type": "",
                        "content_length": "",
                        "note": mismatch_note or "EBSi 목록에서 해당 파일 URL 없음",
                    }
                )

        local_rows: list[SourceRow] = []
        for (doc_group, config, url), probe in zip(doc_specs, probes):
            if probe["reachable"] != "yes" and not include_missing and not title:
                continue
            extension = filename_extension(config["extension"], url, probe["content_type"])
            local_rows.append(
                SourceRow(
                    academic_year=academic_year,
                    execution_year=execution_year,
                    session=effective_session,
                    execution_month=month,
                    subject=subject_name,
                    doc_group=doc_group,
                    source_org="EBSi 기출",
                    source_route=source_route,
                    title=title,
                    url=url,
                    recommended_filename=recommended_filename(
                        academic_year,
                        effective_session,
                        subject_name,
                        doc_group,
                        extension,
                        exam_family,
                    ),
                    reachable=probe["reachable"],
                    http_status=probe["http_status"],
                    content_type=probe["content_type"],
                    content_length=probe["content_length"],
                    sha256="",
                    local_path="",
                    note=merge_note(fetch_note, mismatch_note, probe["note"]),
                )
            )
        return local_rows

    all_rows: list[SourceRow] = []
    if requests_to_run:
        with ThreadPoolExecutor(max_workers=6) as pool:
            for chunk in pool.map(_query_one, requests_to_run):
                all_rows.extend(chunk)
    return all_rows


def _discover_active_fullservice_irecords(target_cd: str, ebsi_cfg: dict, timeout: int) -> list[dict]:
    page_base = ebsi_cfg.get("previous_paper_page", "https://www.ebsi.co.kr/ebs/xip/xipc/previousPaperList.ebs")
    url = f"{page_base}?targetCd={target_cd}"
    try:
        html_text = request_bytes(url, timeout=timeout).decode("utf-8", "replace")
    except Exception:
        return []

    found: list[dict] = []
    seen: set[str] = set()
    for irec in re.findall(r"retrieveSCVMainInfo\.ebs\?irecord=(\d+)", html_text):
        if irec in seen or len(irec) < 9:
            continue
        seen.add(irec)
        exec_year = irec[:4]
        month = irec[4:6]
        grade_digit = irec[8]
        inferred_target = {"1": "D100", "2": "D200", "3": "D300"}.get(grade_digit, target_cd)
        found.append(
            {
                "irecord": irec,
                "execution_year": exec_year,
                "execution_month": month,
                "target_cd": inferred_target,
                "enabled": True,
                "auto_discovered": True,
            }
        )
    return found


def build_ebsi_fullservice_rows(
    academic_years: Iterable[str],
    sessions: Iterable[str],
    timeout: int,
    subject_name: str,
    area_ord: str,
    target_cd: str,
    exam_family: str,
    fullservice_area: str = "",
    routes: dict | None = None,
) -> list[SourceRow]:
    routes = routes or load_routes()
    ebsi_cfg = routes.get("ebsi", {})
    top_ajax = ebsi_cfg.get("fullservice_top_ajax", "https://www.ebsi.co.kr/ebs/xip/xipt/RetrieveSCVMainTop.ajax")
    main_url = ebsi_cfg.get("fullservice_main_url", "https://www.ebsi.co.kr/ebs/xip/xipa/retrieveSCVMainInfo.ebs")
    target_area_label = fullservice_area or AREA_ORD_TO_FULLSERVICE.get(str(area_ord), "")
    if not target_area_label:
        return []

    entries_by_irec: dict[str, dict] = {}
    for entry in routes.get("ebsi_fullservice_exams", []):
        if entry.get("enabled", True) and entry.get("irecord"):
            entries_by_irec[str(entry["irecord"])] = dict(entry)

    if ebsi_cfg.get("auto_discover_active_fullservice", True):
        for disc in _discover_active_fullservice_irecords(target_cd, ebsi_cfg, timeout):
            irec = str(disc["irecord"])
            if irec not in entries_by_irec:
                entries_by_irec[irec] = disc

    target_years = {str(y) for y in academic_years}
    target_sessions = set(sessions)
    rows: list[SourceRow] = []

    for irec, entry in entries_by_irec.items():
        if entry.get("target_cd", target_cd) != target_cd:
            continue
        if entry.get("exam_family") and entry["exam_family"] != exam_family:
            continue

        referer = f"{main_url}?irecord={irec}&targetCd={target_cd}"
        try:
            top_html = request_bytes(
                f"{top_ajax}?irecord={irec}",
                headers={"Referer": referer, "X-Requested-With": "XMLHttpRequest"},
                timeout=timeout,
            ).decode("utf-8", "replace")
        except Exception:
            continue

        heading_match = re.search(r"<h[1-4][^>]*>(.*?)</h[1-4]>", top_html, re.S)
        heading_raw = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", heading_match.group(1)))).strip() if heading_match else ""
        heading_clean = heading_raw.split("총 ", 1)[0].strip()

        detected_session = classify_session_from_title(heading_clean, exam_family)
        session = entry.get("session") or detected_session
        if not session or session not in target_sessions:
            continue
        if entry.get("auto_discovered") and not detected_session:
            continue

        exec_year = str(entry.get("execution_year") or irec[:4])
        exec_month = str(entry.get("execution_month") or irec[4:6])
        academic_year = str(entry.get("academic_year") or (exec_year if exam_family == "office" else str(int(exec_year) + 1)))
        if academic_year not in target_years:
            continue

        title_text = entry.get("title") or f"{academic_year}{'년' if exam_family == 'office' else '학년도'} {heading_clean or session} (EBSi 풀서비스)"

        matched_links: list[tuple[str, dict, str]] = []
        for doc_group, cfg in EBS_DOCS.items():
            fs_fn = cfg.get("fs_function", "")
            if not fs_fn:
                continue
            pattern = re.compile(rf"{re.escape(fs_fn)}\('([^']*)'\)[^\"']*[\"'][^>]*>\s*([^<]+?)\s*<", re.S)
            for m in pattern.finditer(top_html):
                url_raw = html.unescape(m.group(1)).strip()
                label = re.sub(r"\s+", "", html.unescape(m.group(2)))
                if label == target_area_label and url_raw:
                    matched_links.append((doc_group, cfg, absolute_ebs_url(url_raw)))
                    break

        if not matched_links:
            continue

        with ThreadPoolExecutor(max_workers=4) as pool:
            probes = list(pool.map(lambda item: probe_url(item[2], timeout, referer=referer), matched_links))

        for (doc_group, cfg, url), probe in zip(matched_links, probes):
            ext = filename_extension(cfg["extension"], url, probe["content_type"])
            label_name = target_area_label if ext == ".zip" and target_area_label != subject_name else subject_name
            rec_name = recommended_filename(
                academic_year,
                session,
                label_name,
                doc_group,
                ext,
                exam_family,
                source_suffix="풀서비스",
            )
            note = entry.get("note", "")
            if ext == ".zip" and label_name != subject_name:
                note = merge_note(note, f"영역 통합 ZIP ({subject_name} 포함)")
            note = merge_note(note, probe["note"])
            rows.append(
                SourceRow(
                    academic_year=academic_year,
                    execution_year=exec_year,
                    session=session,
                    execution_month=exec_month,
                    subject=subject_name,
                    doc_group=doc_group,
                    source_org="EBSi 풀서비스",
                    source_route=referer,
                    title=title_text,
                    url=url,
                    recommended_filename=rec_name,
                    reachable=probe["reachable"],
                    http_status=probe["http_status"],
                    content_type=probe["content_type"],
                    content_length=probe["content_length"],
                    sha256="",
                    local_path="",
                    note=note,
                )
            )
    return rows


def build_all_sources(
    academic_years: Iterable[str],
    sessions: Iterable[str],
    timeout: int,
    subject_id: str = SUBJECT_ID,
    subject_name: str = SUBJECT_NAME,
    area_ord: str = AREA_ORD,
    target_cd: str = TARGET_CD,
    exam_family: str = "kice",
    kice_area: str = "",
    fullservice_area: str = "",
    source_mode: str = "all",
    include_missing: bool = False,
) -> list[SourceRow]:
    routes = load_routes()
    years_list = list(academic_years)
    sessions_list = list(sessions)
    rows: list[SourceRow] = []

    if source_mode in {"all", "ebsi"}:
        rows.extend(
            build_ebsi_past_rows(
                years_list,
                sessions_list,
                timeout,
                subject_id=subject_id,
                subject_name=subject_name,
                area_ord=area_ord,
                target_cd=target_cd,
                exam_family=exam_family,
                include_missing=include_missing,
                routes=routes,
            )
        )
        rows.extend(
            build_ebsi_fullservice_rows(
                years_list,
                sessions_list,
                timeout,
                subject_name=subject_name,
                area_ord=area_ord,
                target_cd=target_cd,
                exam_family=exam_family,
                fullservice_area=fullservice_area,
                routes=routes,
            )
        )

    if exam_family == "kice" and source_mode in {"all", "kice_home"}:
        resolved_kice_area = kice_area or AREA_ORD_TO_KICE.get(str(area_ord), "")
        kice_dicts = build_kice_homepage_rows(
            years_list,
            sessions_list,
            subject_name=subject_name,
            kice_area=resolved_kice_area,
            timeout=timeout,
            routes=routes,
            probe=True,
        )
        rows.extend(SourceRow(**item) for item in kice_dicts)

    return dedupe_source_rows(rows)


def write_sources(path: Path, rows: list[SourceRow]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = list(SourceRow.__dataclass_fields__)
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow(row.__dict__)


def filter_rows(rows: list[SourceRow], only_keys: Iterable[str]) -> list[SourceRow]:
    keys = {key.strip() for key in only_keys if key.strip()}
    if not keys:
        return rows
    selected: list[SourceRow] = []
    for row in rows:
        candidates = {
            f"{row.academic_year}|{row.session}|{row.doc_group}|{row.source_org}",
            f"{row.academic_year}|{row.session}|{row.doc_group}",
            f"{row.academic_year}/{row.session}/{row.doc_group}",
            f"{row.academic_year}:{row.session}:{row.doc_group}",
        }
        if candidates & keys:
            selected.append(row)
    return selected


def file_signature_ok(path: Path, doc_group: str) -> bool:
    head = path.read_bytes()[:16]
    if not head:
        return False
    ext = path.suffix.lower()
    if ext == ".zip":
        return head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06")
    if ext == ".pdf":
        return head.startswith(b"%PDF")
    if ext in {".png", ".jpg", ".jpeg"}:
        return head.startswith(b"\x89PNG\r\n\x1a\n") or head.startswith(b"\xff\xd8\xff")
    lower = head.lstrip().lower()
    if lower.startswith(b"<!doctype") or lower.startswith(b"<html"):
        return False
    return True


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def year_folder_name(row: SourceRow) -> str:
    if row.recommended_filename.startswith(f"{row.academic_year}년-"):
        return f"{row.academic_year}년"
    return f"{row.academic_year}학년도"


def _decode_zip_name(info: zipfile.ZipInfo) -> str:
    if info.flag_bits & 0x800:
        return info.filename
    raw = info.filename.encode("cp437", errors="replace")
    for enc in ("cp949", "euc-kr", "utf-8"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return info.filename


def safe_extract_zip(zip_path: Path, dest_dir: Path) -> list[str]:
    dest_root = dest_dir.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    extracted: list[str] = []

    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            member_name = _decode_zip_name(info).replace("\\", "/").lstrip("/")
            if not member_name:
                continue
            out_path = (dest_root / member_name).resolve()
            if not out_path.is_relative_to(dest_root):
                continue
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, out_path.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            extracted.append(out_path.as_posix())
    return extracted


def download_rows(
    rows: list[SourceRow],
    out_dir: Path,
    timeout: int,
    legacy_dir: Path | None = None,
    archive_existing: str = "changed",
    extract_zip: bool = True,
) -> dict[str, object]:
    downloaded: list[dict[str, object]] = []
    unchanged: list[dict[str, str]] = []
    archived: list[dict[str, str]] = []
    skipped: list[dict[str, str]] = []
    failed: list[dict[str, str]] = []
    run_id = time.strftime("%Y%m%d-%H%M%S")
    legacy_dir = legacy_dir or (out_dir.parent / "legacy")

    for row in rows:
        if row.reachable != "yes" or not row.url:
            skipped.append({"url": row.url, "reason": "접근 가능 후보가 아님"})
            continue

        session_dir = out_dir / year_folder_name(row) / row.session
        session_dir.mkdir(parents=True, exist_ok=True)
        target = session_dir / row.recommended_filename
        temp_target = target.with_name(target.name + ".download")

        try:
            referer = row.source_route or EBSI_PREVIOUS_PAPER_PAGE
            data = request_bytes(row.url, headers={"Referer": referer}, timeout=timeout)
            temp_target.write_bytes(data)
            if not file_signature_ok(temp_target, row.doc_group):
                raise ValueError("파일 서명이 예상 형식과 다름")

            new_sha256 = sha256_file(temp_target)
            if target.exists():
                old_sha256 = sha256_file(target)
                if old_sha256 == new_sha256 and archive_existing != "always":
                    temp_target.unlink()
                    row.sha256 = old_sha256
                    row.local_path = target.as_posix()
                    extracted_files: list[str] = []
                    if extract_zip and target.suffix.lower() == ".zip":
                        unzip_dir = target.with_suffix("")
                        if not unzip_dir.exists():
                            extracted_files = safe_extract_zip(target, unzip_dir)
                    unchanged.append({"url": row.url, "path": target.as_posix(), "sha256": old_sha256})
                    continue

                if archive_existing in {"changed", "always"}:
                    legacy_target = legacy_dir / run_id / target.relative_to(out_dir)
                    legacy_target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(target), str(legacy_target))
                    archived.append(
                        {
                            "url": row.url,
                            "from": target.as_posix(),
                            "to": legacy_target.as_posix(),
                            "sha256": old_sha256,
                        }
                    )
                else:
                    target.unlink()

            temp_target.replace(target)
            row.sha256 = new_sha256
            row.local_path = target.as_posix()

            extracted_files = []
            if extract_zip and target.suffix.lower() == ".zip":
                extracted_files = safe_extract_zip(target, target.with_suffix(""))

            downloaded.append(
                {
                    "url": row.url,
                    "path": target.as_posix(),
                    "sha256": row.sha256,
                    "extracted_files": extracted_files,
                }
            )
        except Exception as exc:
            if temp_target.exists():
                temp_target.unlink()
            failed.append({"url": row.url, "reason": f"{type(exc).__name__}: {exc}"})

    return {
        "downloaded": downloaded,
        "unchanged": unchanged,
        "archived": archived,
        "skipped": skipped,
        "failed": failed,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="EBSi 기출·풀서비스 및 평가원 공식 홈페이지에서 시험 자료를 조회·다운로드합니다."
    )
    parser.add_argument("--academic-years", nargs="+", default=["2027"], help="학년도(또는 교육청 시행연도) 목록")
    parser.add_argument("--sessions", nargs="+", default=KICE_DEFAULT_SESSIONS, choices=list(SESSION_TO_MONTH), help="시행 구분")
    parser.add_argument("--subject-id", nargs="?", const="", default="", help="EBSi 과목 ID (빈 값이면 EBSi 기출은 생략)")
    parser.add_argument("--subject-name", default=SUBJECT_NAME, help="표시 과목명")
    parser.add_argument("--area-ord", default=AREA_ORD, help="EBSi 영역 순번")
    parser.add_argument("--target-cd", default=TARGET_CD, help="EBSi 대상 코드 (D300/D200/D100)")
    parser.add_argument("--exam-family", choices=["kice", "office"], default="kice", help="평가원/교육청 연도 규칙")
    parser.add_argument("--kice-area", default="", help="평가원 홈페이지 영역명")
    parser.add_argument("--fullservice-area", default="", help="EBSi 풀서비스 영역명")
    parser.add_argument("--source-mode", choices=["all", "ebsi", "kice_home"], default="all", help="조회 출처 선택")
    parser.add_argument("--include-missing", action="store_true", help="미발견 항목도 보고서에 포함")
    parser.add_argument("--only-keys", nargs="*", default=[], help="선택 키: 학년도|회차|문서종류|출처")
    parser.add_argument("--out", default=str(APP_DIR / "reports" / "official_exam_sources.csv"), help="출처 보고서 CSV")
    parser.add_argument("--download", action="store_true", help="선택/조회된 파일 다운로드 실행")
    parser.add_argument("--download-dir", default=str(PROJECT_ROOT / "downloads"), help="다운로드 저장 폴더")
    parser.add_argument("--legacy-dir", default="", help="기존 파일 변경 시 백업 폴더")
    parser.add_argument("--no-extract-zip", action="store_true", help="ZIP 파일 자동 압축 해제 비활성화")
    parser.add_argument(
        "--archive-existing",
        choices=["changed", "always", "never"],
        default="changed",
        help="기존 파일 처리 방식",
    )
    parser.add_argument("--manifest", default=str(APP_DIR / "reports" / "official_download_manifest.json"), help="다운로드 결과 매니페스트")
    parser.add_argument("--timeout", type=int, default=20, help="요청 제한 시간")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    rows = build_all_sources(
        args.academic_years,
        args.sessions,
        args.timeout,
        subject_id=args.subject_id,
        subject_name=args.subject_name,
        area_ord=args.area_ord,
        target_cd=args.target_cd,
        exam_family=args.exam_family,
        kice_area=args.kice_area,
        fullservice_area=args.fullservice_area,
        source_mode=args.source_mode,
        include_missing=args.include_missing,
    )
    rows = filter_rows(rows, args.only_keys)

    manifest: dict[str, object] | None = None
    if args.download:
        manifest = download_rows(
            rows,
            Path(args.download_dir),
            args.timeout,
            legacy_dir=Path(args.legacy_dir) if args.legacy_dir else None,
            archive_existing=args.archive_existing,
            extract_zip=not args.no_extract_zip,
        )
        manifest_path = Path(args.manifest)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    write_sources(Path(args.out), rows)

    reachable = sum(1 for row in rows if row.reachable == "yes")
    print(f"공식 출처 후보 {len(rows)}개를 수집했습니다.")
    print(f"접근 가능 후보: {reachable}개")
    print(f"출처 보고서: {args.out}")
    if manifest is not None:
        print(f"다운로드/갱신: {len(manifest['downloaded'])}개")
        print(f"동일 파일 유지: {len(manifest.get('unchanged', []))}개")
        print(f"legacy 이관: {len(manifest.get('archived', []))}개")
        if manifest.get("failed"):
            print(f"실패: {len(manifest['failed'])}개")
        print(f"다운로드 매니페스트: {args.manifest}")


if __name__ == "__main__":
    main()
