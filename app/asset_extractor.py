from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

try:
    import pdfplumber
    HAS_PDFPLUMBER = True
except ImportError:
    HAS_PDFPLUMBER = False


QUESTION_START_RE = re.compile(r"^\d{1,2}\s*\.")
SCAN_PAGE_IMAGE_RATIO = 0.75
LARGE_IMAGE_RATIO = 0.35
SPARSE_WORD_THRESHOLD = 20
SPARSE_CHAR_THRESHOLD = 80
SKIP_DIR_MARKERS = ("_assets", "legacy")


@dataclass
class FlowItem:
    text: str
    x0: float
    x1: float
    top: float
    bottom: float
    item_type: str = "word"  # word | image | table
    asset_id: str | None = None
    markdown_block: str | None = None

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2.0


@dataclass
class AssetEntry:
    asset_id: str
    kind: str  # image | table
    label: str
    page_no: int
    bbox: list[float]
    png_file: str | None = None
    csv_file: str | None = None
    md_file: str | None = None
    rows: int | None = None
    cols: int | None = None


def safe_path_part(value: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", value).strip(" .") or "output"


def should_skip_pdf(path: Path) -> bool:
    return any(any(marker in part for marker in SKIP_DIR_MARKERS) for part in path.parts)


def discover_pdfs(inputs: list[Path]) -> list[Path]:
    found: list[Path] = []
    seen: set[Path] = set()
    for raw in inputs:
        path = raw.expanduser()
        if not path.exists():
            continue
        if path.is_file():
            if path.suffix.lower() == ".pdf":
                resolved = path.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    found.append(path)
            continue
        for pdf in sorted(path.rglob("*.pdf"), key=lambda p: p.as_posix()):
            if not pdf.is_file() or should_skip_pdf(pdf):
                continue
            resolved = pdf.resolve()
            if resolved not in seen:
                seen.add(resolved)
                found.append(pdf)
    return found


def clamp_bbox(bbox: tuple[float, float, float, float], width: float, height: float, padding: float = 3.0) -> tuple[float, float, float, float]:
    x0, top, x1, bottom = bbox
    return (
        max(0.0, x0 - padding),
        max(0.0, top - padding),
        min(width, x1 + padding),
        min(height, bottom + padding),
    )


def largest_image_ratio(page: Any) -> float:
    page_area = max(float(page.width) * float(page.height), 1.0)
    ratios: list[float] = []
    for image in getattr(page, "images", []) or []:
        x0 = float(image.get("x0", 0))
        x1 = float(image.get("x1", 0))
        top = float(image.get("top", 0))
        bottom = float(image.get("bottom", top))
        ratios.append(max(x1 - x0, 0.0) * max(bottom - top, 0.0) / page_area)
    return max(ratios, default=0.0)


def check_page_extractable(page: Any, words: list[dict[str, Any]]) -> str | None:
    """Return unextractable reason code if page needs OCR, else None."""
    if not words:
        return "no_text_layer"
    total_chars = sum(len(str(w.get("text", ""))) for w in words)
    ratio = largest_image_ratio(page)
    if ratio > SCAN_PAGE_IMAGE_RATIO and total_chars < SPARSE_CHAR_THRESHOLD:
        return "page_scan_image"
    if ratio > LARGE_IMAGE_RATIO and (len(words) < SPARSE_WORD_THRESHOLD and total_chars < SPARSE_CHAR_THRESHOLD):
        return "sparse_text_scan"
    return None


def _bbox_overlaps(a: tuple[float, float, float, float], b: tuple[float, float, float, float], margin: float = 4.0) -> bool:
    ax0, atop, ax1, abot = a
    bx0, btop, bx1, bbot = b
    return not (ax1 + margin < bx0 or bx1 + margin < ax0 or abot + margin < btop or bbot + margin < atop)


def _merge_boxes(boxes: list[tuple[float, float, float, float]]) -> list[tuple[float, float, float, float]]:
    if not boxes:
        return []
    ordered = sorted(boxes, key=lambda b: (b[1], b[0]))
    merged: list[tuple[float, float, float, float]] = []
    for box in ordered:
        for idx, existing in enumerate(merged):
            if _bbox_overlaps(existing, box, margin=4.0):
                merged[idx] = (
                    min(existing[0], box[0]),
                    min(existing[1], box[1]),
                    max(existing[2], box[2]),
                    max(existing[3], box[3]),
                )
                break
        else:
            merged.append(box)
    return merged


def _save_crop_png(page: Any, bbox: tuple[float, float, float, float], out_path: Path) -> bool:
    x0, top, x1, bottom = clamp_bbox(bbox, float(page.width), float(page.height), padding=3.0)
    if x1 <= x0 + 1 or bottom <= top + 1:
        return False
    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        crop = page.crop((x0, top, x1, bottom))
        crop.to_image(resolution=180).save(out_path, format="PNG")
        return True
    except Exception:
        return False


def _clean_cell(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _normalize_table_matrix(raw_rows: list[list[Any]]) -> list[list[str]]:
    if not raw_rows:
        return []
    cleaned = [[_clean_cell(cell) for cell in row] for row in raw_rows]
    cleaned = [row for row in cleaned if any(cell != "" for cell in row)]
    if not cleaned:
        return []
    max_cols = max(len(row) for row in cleaned)
    return [row + [""] * (max_cols - len(row)) for row in cleaned]


def _matrix_to_markdown(matrix: list[list[str]]) -> str:
    if not matrix:
        return ""
    escaped = [[cell.replace("|", "\\|") for cell in row] for row in matrix]
    header = "| " + " | ".join(escaped[0]) + " |"
    sep = "| " + " | ".join(["---"] * len(escaped[0])) + " |"
    body = ["| " + " | ".join(row) + " |" for row in escaped[1:]]
    return "\n".join([header, sep, *body])


def _save_table_files(matrix: list[list[str]], csv_path: Path, md_path: Path, label: str) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerows(matrix)

    md_table = _matrix_to_markdown(matrix)
    md_path.write_text(f"## {label}\n\n{md_table}\n", encoding="utf-8")


def _detect_two_columns(words: list[FlowItem], page_width: float, page_height: float) -> bool:
    mid_x = page_width / 2.0
    body_words = [
        w for w in words
        if w.top >= page_height * 0.08 and w.bottom <= page_height * 0.93
    ]
    left = sum(1 for w in body_words if w.x1 < mid_x - 8.0)
    right = sum(1 for w in body_words if w.x0 > mid_x + 8.0)
    crossing = sum(1 for w in body_words if w.x0 < mid_x - 10.0 and w.x1 > mid_x + 10.0)
    return left >= 10 and right >= 10 and crossing < min(left, right) * 0.45


def _group_and_render_lines(items: list[FlowItem], line_tolerance: float = 3.0) -> list[str]:
    if not items:
        return []
    ordered = sorted(items, key=lambda item: (item.top, item.x0))
    lines_out: list[str] = []
    word_buffer: list[FlowItem] = []

    def flush_words() -> None:
        if not word_buffer:
            return
        line_groups: list[list[FlowItem]] = []
        for item in sorted(word_buffer, key=lambda w: (w.top, w.x0)):
            if not line_groups:
                line_groups.append([item])
                continue
            avg_top = sum(w.top for w in line_groups[-1]) / len(line_groups[-1])
            if abs(item.top - avg_top) <= line_tolerance:
                line_groups[-1].append(item)
            else:
                line_groups.append([item])

        for group in line_groups:
            group.sort(key=lambda w: w.x0)
            text = " ".join(w.text for w in group).strip()
            if not text:
                continue
            if QUESTION_START_RE.match(text) and lines_out and lines_out[-1] != "":
                lines_out.append("")
            lines_out.append(text)
        word_buffer.clear()

    for item in ordered:
        if item.item_type == "word":
            word_buffer.append(item)
        else:
            flush_words()
            if lines_out and lines_out[-1] != "":
                lines_out.append("")
            lines_out.append(item.markdown_block or item.text)
            lines_out.append("")

    flush_words()
    while lines_out and lines_out[-1] == "":
        lines_out.pop()
    return lines_out


def _split_and_render_page(
    word_items: list[FlowItem],
    asset_items: list[FlowItem],
    page_width: float,
    page_height: float,
    line_tolerance: float = 3.0,
) -> list[str]:
    all_items = word_items + asset_items
    if not _detect_two_columns(word_items, page_width, page_height):
        return _group_and_render_lines(all_items, line_tolerance)

    mid_x = page_width / 2.0
    header_limit = page_height * 0.085
    footer_limit = page_height * 0.925

    top_full: list[FlowItem] = []
    bottom_full: list[FlowItem] = []
    left_col: list[FlowItem] = []
    right_col: list[FlowItem] = []

    for item in all_items:
        spans_mid = item.x0 < mid_x - 15.0 and item.x1 > mid_x + 15.0 and (item.x1 - item.x0) > page_width * 0.38
        if item.top < header_limit and (spans_mid or item.item_type == "word"):
            top_full.append(item)
        elif item.bottom > footer_limit and (spans_mid or item.item_type == "word"):
            bottom_full.append(item)
        elif spans_mid:
            if item.top < page_height * 0.5:
                top_full.append(item)
            else:
                bottom_full.append(item)
        elif item.cx < mid_x:
            left_col.append(item)
        else:
            right_col.append(item)

    sections: list[str] = []
    for block in (
        _group_and_render_lines(top_full, line_tolerance),
        _group_and_render_lines(left_col, line_tolerance),
        _group_and_render_lines(right_col, line_tolerance),
        _group_and_render_lines(bottom_full, line_tolerance),
    ):
        if block:
            if sections:
                sections.append("")
            sections.extend(block)
    return sections


def extract_pdf_assets(pdf_path: Path, overwrite: bool = False) -> dict[str, Any]:
    """Extract text (.md), figures (images/*.png), and tables (tables/*.png, .csv, .md).

    If all pages are unextractable scans (requiring OCR), refuses to generate junk output
    and reports status 'unextractable_ocr_required'.
    """
    if not HAS_PDFPLUMBER:
        raise RuntimeError("pdfplumber가 설치되어 있지 않습니다. `pip install -r requirements.txt`를 실행해 주세요.")

    stem_safe = safe_path_part(pdf_path.stem)
    out_dir = pdf_path.parent / f"{stem_safe}_assets"
    md_out = out_dir / f"{stem_safe}.md"
    index_out = out_dir / "assets_index.json"

    if not overwrite and index_out.exists() and md_out.exists():
        return {
            "pdf": pdf_path.as_posix(),
            "output_dir": out_dir.as_posix(),
            "status": "skipped",
            "message": "이미 추출됨 (건너뜀)",
        }

    assets: list[AssetEntry] = []
    md_lines: list[str] = [
        f"# {pdf_path.stem}",
        "",
        f"> 원본 파일: `{pdf_path.name}`",
        "> 안내: 이 마크다운 파일과 images/tables 에셋을 AI에게 분석용으로 제공할 수 있습니다.",
        "",
    ]

    image_counter = 0
    table_counter = 0
    extractable_pages = 0
    unextractable_pages: list[dict[str, Any]] = []
    total_pages = 0

    with pdfplumber.open(pdf_path) as pdf:
        total_pages = len(pdf.pages)
        for page_no, page in enumerate(pdf.pages, start=1):
            words = page.extract_words(keep_blank_chars=False, use_text_flow=False) or []
            unextractable_reason = check_page_extractable(page, words)

            md_lines.append(f"## Page {page_no}")
            md_lines.append("")

            if unextractable_reason is not None:
                unextractable_pages.append({"page_no": page_no, "reason": unextractable_reason})
                md_lines.append("> [추출 불가] 이 페이지는 스캔본(OCR 필요)으로 텍스트 추출이 불가능합니다.")
                md_lines.append("")
                continue

            extractable_pages += 1
            page_width = float(page.width)
            page_height = float(page.height)
            page_area = max(page_width * page_height, 1.0)

            # 1) Tables (PNG + CSV + MD)
            table_boxes: list[tuple[float, float, float, float]] = []
            asset_items: list[FlowItem] = []

            for table in page.find_tables() or []:
                bbox = getattr(table, "bbox", None)
                if not bbox:
                    continue
                x0, top, x1, bottom = (float(v) for v in bbox)
                if (x1 - x0) < 20.0 or (bottom - top) < 10.0:
                    continue
                clean_bbox = (x0, top, x1, bottom)
                table_boxes.append(clean_bbox)
                table_counter += 1
                asset_id = f"table_{table_counter:03d}_p{page_no:02d}"
                label = f"표 {table_counter}"

                png_rel = f"tables/{asset_id}.png"
                csv_rel = f"tables/{asset_id}.csv"
                md_rel = f"tables/{asset_id}.md"

                png_ok = _save_crop_png(page, clean_bbox, out_dir / png_rel)
                matrix = _normalize_table_matrix(table.extract() or [])
                if matrix:
                    _save_table_files(matrix, out_dir / csv_rel, out_dir / md_rel, label)

                assets.append(
                    AssetEntry(
                        asset_id=asset_id,
                        kind="table",
                        label=label,
                        page_no=page_no,
                        bbox=[round(v, 2) for v in clean_bbox],
                        png_file=png_rel if png_ok else None,
                        csv_file=csv_rel if matrix else None,
                        md_file=md_rel if matrix else None,
                        rows=len(matrix) if matrix else None,
                        cols=len(matrix[0]) if matrix else None,
                    )
                )

                block_parts = [f"### [{label}]"]
                if png_ok:
                    block_parts.append(f"![{label}]({png_rel})")
                if matrix:
                    block_parts.append(f"- 표 파일: [{label} CSV]({csv_rel}) | [{label} MD]({md_rel})")
                    block_parts.append("")
                    block_parts.append(_matrix_to_markdown(matrix))
                asset_items.append(
                    FlowItem(
                        text=f"[{label}]",
                        x0=x0,
                        x1=x1,
                        top=top,
                        bottom=bottom,
                        item_type="table",
                        asset_id=asset_id,
                        markdown_block="\n".join(block_parts),
                    )
                )

            # 2) Figures (PNG)
            raw_img_boxes: list[tuple[float, float, float, float]] = []
            for img in getattr(page, "images", []) or []:
                x0 = float(img.get("x0", 0))
                x1 = float(img.get("x1", 0))
                top = float(img.get("top", 0))
                bottom = float(img.get("bottom", top))
                w = x1 - x0
                h = bottom - top
                if w < 15.0 or h < 15.0:
                    continue
                if (w * h) / page_area > SCAN_PAGE_IMAGE_RATIO:
                    continue
                box = (x0, top, x1, bottom)
                if any(_bbox_overlaps(box, tb, margin=2.0) for tb in table_boxes):
                    continue
                raw_img_boxes.append(box)

            for box in _merge_boxes(raw_img_boxes):
                image_counter += 1
                asset_id = f"image_{image_counter:03d}_p{page_no:02d}"
                label = f"그림 {image_counter}"
                png_rel = f"images/{asset_id}.png"
                png_ok = _save_crop_png(page, box, out_dir / png_rel)
                if not png_ok:
                    image_counter -= 1
                    continue
                assets.append(
                    AssetEntry(
                        asset_id=asset_id,
                        kind="image",
                        label=label,
                        page_no=page_no,
                        bbox=[round(v, 2) for v in box],
                        png_file=png_rel,
                    )
                )
                asset_items.append(
                    FlowItem(
                        text=f"[{label}]",
                        x0=box[0],
                        x1=box[2],
                        top=box[1],
                        bottom=box[3],
                        item_type="image",
                        asset_id=asset_id,
                        markdown_block=f"![{label}]({png_rel})",
                    )
                )

            # 3) Words excluding text inside extracted tables (to avoid duplicate messy text)
            word_items: list[FlowItem] = []
            for word in words:
                wx0 = float(word.get("x0", 0))
                wx1 = float(word.get("x1", 0))
                wtop = float(word.get("top", 0))
                wbot = float(word.get("bottom", wtop))
                cx = (wx0 + wx1) / 2.0
                cy = (wtop + wbot) / 2.0
                inside_table = any(tb[0] <= cx <= tb[2] and tb[1] <= cy <= tb[3] for tb in table_boxes)
                if inside_table:
                    continue
                word_items.append(
                    FlowItem(
                        text=str(word.get("text", "")),
                        x0=wx0,
                        x1=wx1,
                        top=wtop,
                        bottom=wbot,
                        item_type="word",
                    )
                )

            rendered = _split_and_render_page(word_items, asset_items, page_width, page_height)
            md_lines.extend(rendered)
            md_lines.append("")

    if extractable_pages == 0:
        if out_dir.exists():
            # Ensure no junk partial folder stays behind if all pages failed OCR check
            for p in sorted(out_dir.rglob("*"), reverse=True):
                if p.is_file():
                    p.unlink()
                elif p.is_dir():
                    p.rmdir()
            if out_dir.exists():
                out_dir.rmdir()
        return {
            "pdf": pdf_path.as_posix(),
            "output_dir": None,
            "status": "unextractable_ocr_required",
            "message": "추출 불가 (스캔본/OCR 필요)",
            "total_pages": total_pages,
            "extractable_pages": 0,
            "unextractable_pages": unextractable_pages,
        }

    out_dir.mkdir(parents=True, exist_ok=True)
    md_out.write_text("\n".join(md_lines).rstrip() + "\n", encoding="utf-8")

    result = {
        "pdf": pdf_path.as_posix(),
        "output_dir": out_dir.as_posix(),
        "markdown_file": md_out.as_posix(),
        "status": "ok",
        "message": f"추출 완료 (그림 {image_counter}개, 표 {table_counter}개)",
        "total_pages": total_pages,
        "extractable_pages": extractable_pages,
        "unextractable_pages": unextractable_pages,
        "image_count": image_counter,
        "table_count": table_counter,
        "assets": [asdict(a) for a in assets],
    }
    index_out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="PDF에서 마크다운(.md), 그림 에셋(images/), 표 에셋(tables/: PNG+CSV+MD)만 추출합니다. 스캔본은 추출 불가로 처리합니다."
    )
    parser.add_argument("--input", nargs="+", required=True, type=Path, help="PDF 파일 또는 폴더 경로")
    parser.add_argument("--overwrite", action="store_true", help="기존 추출 결과가 있어도 다시 생성")
    parser.add_argument("--report", type=Path, default=None, help="추출 결과 요약 JSON 저장 경로")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not HAS_PDFPLUMBER:
        print("오류: pdfplumber가 설치되어 있지 않습니다. `pip install -r requirements.txt`를 먼저 실행하세요.", file=sys.stderr)
        return 2

    pdfs = discover_pdfs(args.input)
    if not pdfs:
        print("추출할 PDF 파일을 찾지 못했습니다.")
        return 0

    print(f"에셋 추출 대상 PDF: {len(pdfs)}개")
    results: list[dict[str, Any]] = []
    ok_count = 0
    unextractable_count = 0
    skip_count = 0
    fail_count = 0

    for idx, pdf in enumerate(pdfs, start=1):
        try:
            res = extract_pdf_assets(pdf, overwrite=args.overwrite)
            results.append(res)
            st = res["status"]
            if st == "ok":
                ok_count += 1
                print(f"[{idx}/{len(pdfs)}] [완료] {pdf.name} -> {res['message']} ({res['output_dir']})")
            elif st == "unextractable_ocr_required":
                unextractable_count += 1
                print(f"[{idx}/{len(pdfs)}] [추출 불가 - OCR 필요] {pdf.name}: 스캔본이라 텍스트/에셋 추출이 불가능합니다.")
            else:
                skip_count += 1
                print(f"[{idx}/{len(pdfs)}] [건너뜀] {pdf.name}")
        except Exception as exc:
            fail_count += 1
            results.append({"pdf": pdf.as_posix(), "status": "error", "message": f"{type(exc).__name__}: {exc}"})
            print(f"[{idx}/{len(pdfs)}] [오류] {pdf.name}: {type(exc).__name__}: {exc}", file=sys.stderr)

    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n요약: 완료 {ok_count}개 | 추출 불가(OCR 필요) {unextractable_count}개 | 건너뜀 {skip_count}개 | 오류 {fail_count}개")
    return 0 if fail_count == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
