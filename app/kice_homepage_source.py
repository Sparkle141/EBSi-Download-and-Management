from __future__ import annotations

import html
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Iterable

from archive_config import load_routes


SESSION_LABEL = {
    "6월": "6월-모의평가",
    "9월": "9월-모의평가",
    "수능": "대학수학능력시험",
}

RETRYABLE_HTTP_STATUS = {429, 500, 502, 503, 504}


def _safe_filename_part(value: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", value).strip()


def _request_bytes(url: str, data: bytes | None = None, timeout: int = 15, read_limit: int | None = None) -> tuple[int, dict[str, str], bytes]:
    headers = {
        "User-Agent": "Mozilla/5.0",
    }
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
    request = urllib.request.Request(url, data=data, headers=headers)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read(read_limit) if read_limit is not None else response.read()
                resp_headers = {k.lower(): v for k, v in response.headers.items()}
                return int(response.status), resp_headers, body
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
    raise RuntimeError("KICE 홈페이지 요청 재시도 횟수를 초과했습니다.")


def _fetch_html(url: str, params: dict[str, str] | None = None, timeout: int = 15) -> str:
    encoded = urllib.parse.urlencode(params).encode("utf-8") if params is not None else None
    _status, _headers, body = _request_bytes(url, data=encoded, timeout=timeout)
    return body.decode("utf-8", "replace")


def _probe_file_url(url: str, timeout: int = 12) -> dict[str, str]:
    try:
        status, headers, head = _request_bytes(url, timeout=timeout, read_limit=64)
        content_type = headers.get("content-type", "")
        if "text/html" in content_type.lower() or head.lstrip().startswith(b"<!DOCTYPE") or head.lstrip().startswith(b"<html"):
            return {
                "reachable": "no",
                "http_status": str(status),
                "content_type": content_type,
                "content_length": headers.get("content-length", ""),
                "note": "다운로드 응답이 HTML 오류 페이지입니다.",
            }
        return {
            "reachable": "yes",
            "http_status": str(status),
            "content_type": content_type,
            "content_length": headers.get("content-length", ""),
            "note": "",
        }
    except urllib.error.HTTPError as exc:
        return {
            "reachable": "no",
            "http_status": str(exc.code),
            "content_type": "",
            "content_length": "",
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


def _strip_tags(raw: str) -> str:
    text = re.sub(r"<[^>]+>", " ", raw)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _extract_attachments_from_tr(tr_html: str) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    pattern = re.compile(r"fn_fileDown\('([0-9a-fA-F]+)'\)[^>]*?(?:title=['\"]([^'\"]+)['\"])?", re.S)
    for match in pattern.finditer(tr_html):
        file_seq = match.group(1)
        title = html.unescape(match.group(2) or "").strip()
        if not title:
            alt = re.search(r"alt=['\"]([^'\"]+)['\"]", tr_html[match.end():match.end() + 180])
            if alt:
                title = html.unescape(alt.group(1)).strip()
        items.append((file_seq, title))
    return items


def _extract_attachments_from_view(view_html: str) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    pattern = re.compile(r"fileDown\.do\?fileSeq=([0-9a-fA-F]+)[^>]*>([^<]+)<", re.S)
    for match in pattern.finditer(view_html):
        items.append((match.group(1), html.unescape(match.group(2)).strip()))
    return items


def _classify_kice_attachments(attachments: list[tuple[str, str]]) -> list[tuple[str, str, str, str]]:
    """Return list of (file_seq, raw_filename, doc_group, note)."""
    if not attachments:
        return []

    has_explicit_problem = any("문제" in name for _seq, name in attachments)
    answer_pdf_indices = [
        idx for idx, (_seq, name) in enumerate(attachments)
        if "정답" in name and Path(name).suffix.lower() == ".pdf"
    ]
    duplicate_answer_quirk = (not has_explicit_problem) and len(answer_pdf_indices) >= 2
    first_quirk_idx = answer_pdf_indices[0] if duplicate_answer_quirk else -1

    results: list[tuple[str, str, str, str]] = []
    seen_groups: dict[str, int] = {}
    for idx, (file_seq, raw_name) in enumerate(attachments):
        lower = raw_name.lower()
        note = ""
        if idx == first_quirk_idx:
            base_group = "문제"
            note = "평가원 게시글 첨부파일명 중복 보정(1번째=문제지)"
        elif "대본" in raw_name:
            base_group = "대본"
        elif "듣기" in raw_name or "음원" in raw_name or lower.endswith(".mp3"):
            base_group = "듣기"
        elif "문제" in raw_name:
            base_group = "문제"
        elif "정답" in raw_name:
            base_group = "정답"
        else:
            base_group = "자료"

        variant = ""
        if "홀수" in raw_name:
            variant = "홀수형"
        elif "짝수" in raw_name:
            variant = "짝수형"

        doc_group = f"{base_group}({variant})" if variant else base_group
        count = seen_groups.get(doc_group, 0) + 1
        seen_groups[doc_group] = count
        if count > 1:
            doc_group = f"{doc_group}_{count}"

        results.append((file_seq, raw_name, doc_group, note))
    return results


def _iter_board_rows(
    base_url: str,
    list_path: str,
    view_path: str,
    board_cfg: dict[str, str],
    area_param_name: str,
    area_code: str,
    target_years: set[str],
    timeout: int,
    max_pages: int = 8,
) -> list[dict]:
    if not target_years:
        return []
    min_target_year = min(int(y) for y in target_years)
    collected: list[dict] = []
    seen_seqs: set[str] = set()

    for page in range(1, max_pages + 1):
        params = {
            "boardID": board_cfg["board_id"],
            "m": board_cfg["m"],
            "s": board_cfg["s"],
            area_param_name: area_code,
            "page": str(page),
        }
        page_html = _fetch_html(f"{base_url}{list_path}", params=params, timeout=timeout)
        tbody = re.search(r"<tbody[^>]*>(.*?)</tbody>", page_html, re.S)
        if not tbody:
            break
        trs = re.findall(r"<tr[^>]*>(.*?)</tr>", tbody.group(1), re.S)
        if not trs:
            break

        page_years: list[int] = []
        for tr in trs:
            tds = [_strip_tags(td) for td in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
            if len(tds) < 4:
                continue
            bseq_match = re.search(r"goView\('[^']*','([^']+)'", tr)
            board_seq = bseq_match.group(1) if bseq_match else tds[0]
            if not board_seq.isdigit() or board_seq in seen_seqs:
                continue
            year_str = tds[1]
            if not year_str.isdigit():
                continue
            page_years.append(int(year_str))
            if year_str not in target_years:
                continue

            seen_seqs.add(board_seq)
            if board_cfg["board_id"] == "1500236":
                session_val = tds[2]
                area_val = tds[3]
                title_val = tds[4] if len(tds) > 4 else ""
            else:
                session_val = "수능"
                area_val = tds[2]
                title_val = tds[3]

            expected_area = "제2외국어" if "제2외국어" in area_code else area_code
            if expected_area and expected_area not in area_val and area_val not in expected_area:
                continue

            attachments = _extract_attachments_from_tr(tr)
            view_url = (
                f"{base_url}{view_path}?boardID={board_cfg['board_id']}"
                f"&boardSeq={board_seq}&lev=0&m={board_cfg['m']}&s={board_cfg['s']}"
            )
            if not attachments:
                try:
                    view_html = _fetch_html(view_url, timeout=timeout)
                    attachments = _extract_attachments_from_view(view_html)
                except Exception:
                    attachments = []

            collected.append(
                {
                    "board_seq": board_seq,
                    "academic_year": year_str,
                    "session": session_val,
                    "area": area_val,
                    "post_title": title_val,
                    "view_url": view_url,
                    "attachments": attachments,
                }
            )

        if not page_years or max(page_years) < min_target_year:
            break
        next_marker = re.search(
            rf"(?:goPage|changeAccordionPage)\(['\"]?{page + 1}['\"]?\)|>{page + 1}<",
            page_html,
        )
        if not next_marker:
            break

    return collected


def build_kice_homepage_rows(
    academic_years: Iterable[str],
    sessions: Iterable[str],
    subject_name: str,
    kice_area: str,
    timeout: int = 15,
    routes: dict | None = None,
    probe: bool = True,
) -> list[dict[str, str]]:
    """Query KICE official homepage (www.suneung.re.kr) for 수능 and 모의평가 files."""
    routes = routes or load_routes()
    cfg = routes.get("kice_homepage", {})
    if not cfg.get("enabled", True) or not kice_area:
        return []

    base_url = cfg["base_url"].rstrip("/")
    list_path = cfg["list_path"]
    view_path = cfg["view_path"]
    file_down_path = cfg["file_down_path"]
    boards = cfg.get("boards", {})
    area_code = cfg.get("area_codes", {}).get(kice_area, kice_area)

    target_years = {str(y) for y in academic_years}
    target_sessions = set(sessions)
    area_part = _safe_filename_part(kice_area)

    posts: list[dict] = []
    if "수능" in target_sessions and "수능" in boards:
        posts.extend(
            _iter_board_rows(
                base_url,
                list_path,
                view_path,
                boards["수능"],
                "C02",
                area_code,
                target_years,
                timeout,
            )
        )

    mock_sessions = target_sessions & {"6월", "9월"}
    if mock_sessions and "모의평가" in boards:
        mock_posts = _iter_board_rows(
            base_url,
            list_path,
            view_path,
            boards["모의평가"],
            "C03",
            area_code,
            target_years,
            timeout,
        )
        posts.extend(post for post in mock_posts if post["session"] in mock_sessions)

    raw_candidates: list[dict[str, str]] = []
    for post in posts:
        year = post["academic_year"]
        session = post["session"]
        exec_year = str(int(year) - 1)
        exec_month = {"6월": "06", "9월": "09", "수능": "11"}.get(session, "11")
        session_lbl = SESSION_LABEL.get(session, session)

        for file_seq, raw_name, doc_group, quirk_note in _classify_kice_attachments(post["attachments"]):
            ext = Path(raw_name).suffix.lower() or ".pdf"
            doc_part = _safe_filename_part(doc_group)
            rec_name = f"{year}학년도-{session_lbl}-{area_part}-{doc_part}-평가원{ext}"
            url = f"{base_url}{file_down_path}?fileSeq={file_seq}"
            official_title = f"{year}학년도 {session_lbl.replace('-', ' ')} {post['area']} ({raw_name})"
            note_parts = [p for p in (quirk_note, f"원본첨부: {raw_name}") if p]
            if kice_area != subject_name and ext == ".zip":
                note_parts.append(f"영역 통합 ZIP ({subject_name} 포함)")

            raw_candidates.append(
                {
                    "academic_year": year,
                    "execution_year": exec_year,
                    "session": session,
                    "execution_month": exec_month,
                    "subject": subject_name,
                    "doc_group": doc_group,
                    "source_org": "평가원",
                    "source_route": post["view_url"],
                    "title": official_title,
                    "url": url,
                    "recommended_filename": rec_name,
                    "reachable": "yes",
                    "http_status": "200",
                    "content_type": "",
                    "content_length": "",
                    "sha256": "",
                    "local_path": "",
                    "note": "; ".join(note_parts),
                }
            )

    if probe and raw_candidates:
        with ThreadPoolExecutor(max_workers=6) as pool:
            probes = list(pool.map(lambda item: _probe_file_url(item["url"], timeout=timeout), raw_candidates))
        for item, result in zip(raw_candidates, probes):
            item["reachable"] = result["reachable"]
            item["http_status"] = result["http_status"]
            item["content_type"] = result["content_type"]
            item["content_length"] = result["content_length"]
            if result["note"]:
                item["note"] = f"{item['note']}; {result['note']}" if item["note"] else result["note"]

    return raw_candidates
