from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path


APP_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIR.parent
CONFIG_PATH = APP_DIR / "archive_config.json"
ROUTES_PATH = APP_DIR / "exam_routes.json"


@dataclass
class ArchiveConfig:
    profile_name: str
    exam_family: str
    grade: str
    source_mode: str
    download_root: Path
    reports_dir: Path
    academic_year_start: int
    academic_year_end: int
    extract_zip_on_download: bool = True


def load_config(path: Path = CONFIG_PATH) -> ArchiveConfig:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    return ArchiveConfig(
        profile_name=str(data.get("profile_name", "생활과 윤리")),
        exam_family=str(data.get("exam_family", "평가원")),
        grade=str(data.get("grade", "고3")),
        source_mode=str(data.get("source_mode", "all")),
        download_root=Path(data.get("download_root", "downloads")),
        reports_dir=Path(data.get("reports_dir", "reports")),
        academic_year_start=int(data.get("academic_year_start", 2020)),
        academic_year_end=int(data.get("academic_year_end", 2028)),
        extract_zip_on_download=bool(data.get("extract_zip_on_download", True)),
    )


def save_config(config: ArchiveConfig, path: Path = CONFIG_PATH) -> None:
    data = {
        "profile_name": config.profile_name,
        "exam_family": config.exam_family,
        "grade": config.grade,
        "source_mode": config.source_mode,
        "download_root": config.download_root.as_posix(),
        "reports_dir": config.reports_dir.as_posix(),
        "academic_year_start": config.academic_year_start,
        "academic_year_end": config.academic_year_end,
        "extract_zip_on_download": config.extract_zip_on_download,
    }
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def resolve_download_root(config: ArchiveConfig) -> Path:
    return config.download_root if config.download_root.is_absolute() else (PROJECT_ROOT / config.download_root)


def resolve_reports_dir(config: ArchiveConfig) -> Path:
    return config.reports_dir if config.reports_dir.is_absolute() else (APP_DIR / config.reports_dir)


def load_routes(path: Path = ROUTES_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def academic_years(start: int, end: int) -> list[str]:
    lo = min(int(start), int(end))
    hi = max(int(start), int(end))
    return [str(year) for year in range(lo, hi + 1)]


def current_execution_year(today: date | None = None) -> int:
    today = today or date.today()
    return today.year
