from __future__ import annotations

import argparse
import importlib
import importlib.metadata
import json
import socket
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

from archive_config import APP_DIR, PROJECT_ROOT, load_config, load_routes, resolve_reports_dir


def ok_result(name: str, detail: str = "") -> dict[str, str]:
    return {"name": name, "status": "ok", "detail": detail}


def fail_result(name: str, detail: str) -> dict[str, str]:
    return {"name": name, "status": "fail", "detail": detail}


def warn_result(name: str, detail: str) -> dict[str, str]:
    return {"name": name, "status": "warn", "detail": detail}


def check_package(pkg_import: str, dist_name: str) -> dict[str, str]:
    try:
        importlib.import_module(pkg_import)
        ver = importlib.metadata.version(dist_name)
        return ok_result(f"패키지 {dist_name}", ver)
    except Exception as exc:
        return fail_result(f"패키지 {dist_name}", f"설치 필요 (`pip install -r requirements.txt`): {exc}")


def check_json_file(name: str, path: Path) -> dict[str, str]:
    if not path.exists():
        return fail_result(name, f"파일 없음: {path}")
    try:
        json.loads(path.read_text(encoding="utf-8-sig"))
        return ok_result(name, str(path))
    except Exception as exc:
        return fail_result(name, f"JSON 파싱 오류: {exc}")


def check_path_exists(name: str, path: Path) -> dict[str, str]:
    if path.exists():
        return ok_result(name, str(path))
    return fail_result(name, f"파일 없음: {path}")


def check_dns(host: str, timeout: int) -> dict[str, str]:
    old_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(timeout)
    try:
        addresses = socket.getaddrinfo(host, 443)
        unique = sorted({item[4][0] for item in addresses})
        return ok_result(f"DNS {host}", ", ".join(unique[:3]))
    except Exception as exc:
        return fail_result(f"DNS {host}", f"{type(exc).__name__}: {exc}")
    finally:
        socket.setdefaulttimeout(old_timeout)


def fetch_url(name: str, url: str, timeout: int, data: bytes | None = None, referer: str = "") -> dict[str, str]:
    headers = {"User-Agent": "Mozilla/5.0"}
    if referer:
        headers["Referer"] = referer
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
        headers["X-Requested-With"] = "XMLHttpRequest"
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        start = time.perf_counter()
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response.read(256)
            elapsed_ms = round((time.perf_counter() - start) * 1000)
            content_type = response.headers.get("content-type", "")
            return ok_result(name, f"HTTP {response.status}, {elapsed_ms} ms, {content_type}")
    except Exception as exc:
        return fail_result(name, f"{type(exc).__name__}: {exc}")


def run_checks(timeout: int) -> dict[str, object]:
    config = load_config()
    routes = load_routes()
    ebsi = routes.get("ebsi", {})
    kice = routes.get("kice_homepage", {})

    checks: list[dict[str, str]] = [
        ok_result("Python", sys.version.split()[0]),
        check_package("pdfplumber", "pdfplumber"),
        check_package("pypdfium2", "pypdfium2"),
        check_package("PIL", "pillow"),
        check_path_exists("필수 패키지 목록 (requirements.txt)", PROJECT_ROOT / "requirements.txt"),
        check_json_file("경로 레지스트리 (app/exam_routes.json)", APP_DIR / "exam_routes.json"),
        check_json_file("과목 목록 (app/subjects.json)", APP_DIR / "subjects.json"),
        check_dns("www.ebsi.co.kr", timeout),
        check_dns("wdown.ebsi.co.kr", timeout),
        check_dns("www.suneung.re.kr", timeout),
    ]

    ebsi_page = f"{ebsi.get('previous_paper_page', 'https://www.ebsi.co.kr/ebs/xip/xipc/previousPaperList.ebs')}?targetCd=D300"
    ebsi_ajax = ebsi.get("previous_paper_ajax", "https://www.ebsi.co.kr/ebs/xip/xipc/previousPaperListAjax.ajax")
    checks.append(fetch_url("EBSi 기출문제 페이지", ebsi_page, timeout=timeout))
    ajax_payload = urllib.parse.urlencode(
        {
            "targetCd": "D300",
            "yearList": "2025",
            "monthList": "06",
            "arOrd": "5",
            "subjIdList": "63002",
            "sort": "recent",
            "paperId": "",
            "paperNo": "",
            "lvl": "",
        }
    ).encode("utf-8")
    checks.append(fetch_url("EBSi 기출 AJAX", ebsi_ajax, timeout=timeout, data=ajax_payload, referer=ebsi_page))

    fs_exams = [e for e in routes.get("ebsi_fullservice_exams", []) if e.get("enabled", True)]
    if fs_exams:
        irec = fs_exams[0]["irecord"]
        fs_url = f"{ebsi.get('fullservice_top_ajax')}?irecord={irec}"
        checks.append(fetch_url("EBSi 풀서비스 AJAX", fs_url, timeout=timeout, referer=ebsi_page))

    if kice.get("enabled", True):
        suneung_board = kice.get("boards", {}).get("수능", {"board_id": "1500234", "m": "0403", "s": "suneung"})
        kice_url = f"{kice['base_url']}{kice['list_path']}?boardID={suneung_board['board_id']}&m={suneung_board['m']}&s={suneung_board['s']}"
        checks.append(fetch_url("평가원 홈페이지 (suneung.re.kr)", kice_url, timeout=timeout))

    return {
        "profile": config.profile_name,
        "year_range": f"{config.academic_year_start}-{config.academic_year_end}",
        "checks": checks,
    }


def write_reports(payload: dict[str, object], reports_dir: Path) -> tuple[Path, Path]:
    reports_dir.mkdir(parents=True, exist_ok=True)
    json_path = reports_dir / "environment_check.json"
    text_path = reports_dir / "environment_check.txt"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"Profile: {payload['profile']}",
        f"Year range: {payload['year_range']}",
        "",
    ]
    for item in payload["checks"]:
        lines.append(f"[{item['status'].upper()}] {item['name']} - {item['detail']}")
    text_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return json_path, text_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="EBS 딸깍 다운로더 2.0 환경 점검을 실행합니다.")
    parser.add_argument("--timeout", type=int, default=10)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = load_config()
    payload = run_checks(timeout=args.timeout)
    reports_dir = resolve_reports_dir(config)
    json_path, text_path = write_reports(payload, reports_dir)
    for item in payload["checks"]:
        print(f"[{item['status'].upper()}] {item['name']}: {item['detail']}")
    failed = [item for item in payload["checks"] if item["status"] == "fail"]
    print(f"\n환경 점검 완료: 실패 {len(failed)}개 (보고서: {text_path})")
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
