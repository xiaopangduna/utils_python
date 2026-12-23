"""Read and write the series collection workbook."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from zipfile import BadZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.drawing.image import Image as ExcelImage
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.workbook.workbook import Workbook as WorkbookType
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.worksheet import Worksheet
from PIL import Image as PillowImage

from .catalog import (
    KEEP_NO,
    KEEP_PENDING,
    KEEP_YES,
    RELEVANCE_VALUES,
    SEARCH_FIELDS,
    SEARCH_SPLIT,
    SEARCH_TRUNCATED,
    STATUS_DOWNLOADED,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_SKIPPED,
    VIDEO_FIELDS,
    SearchRow,
    VideoRow,
    normalize_keep,
    normalize_relevance,
    normalize_status,
)

VIDEOS_SHEET = "videos"
SEARCHES_SHEET = "searches"
STATS_SHEET = "stats"

_HEADER_FILL = PatternFill("solid", fgColor="1F4E79")
_HEADER_FONT = Font(color="FFFFFF", bold=True)
_TRUNCATED_FILL = PatternFill("solid", fgColor="F4B183")
_FAILED_FILL = PatternFill("solid", fgColor="F8CBAD")
_YES_FILL = PatternFill("solid", fgColor="C6EFCE")
_COVER_ROW_HEIGHT = 62
_COVER_IMAGE_WIDTH = 96
_COVER_IMAGE_HEIGHT = 54
_COVER_THUMB_QUALITY = 70


def load_catalog(path: Path) -> tuple[list[VideoRow], list[SearchRow]]:
    """Load videos and searches from ``path``. Missing files yield empty lists.

    Raises:
        ValueError: A required sheet or column is missing, or the workbook
            cannot be read.
    """
    path = path.expanduser()
    if not path.exists():
        return [], []
    if not path.is_file():
        raise ValueError(f"Catalog path is not a file: {path}")

    try:
        workbook = load_workbook(path)
    except (BadZipFile, InvalidFileException, KeyError, OSError) as exc:
        raise ValueError(
            f"Catalog workbook is unreadable: {path}. "
            "The previous save looks incomplete."
        ) from exc
    videos = _read_videos(workbook)
    searches = _read_searches(workbook)
    workbook.close()
    return videos, searches


def save_catalog(
    path: Path,
    videos: list[VideoRow],
    searches: list[SearchRow],
    embed_covers: bool = True,
) -> Path:
    """Write videos, searches, and a stats sheet to ``path``."""
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)

    workbook = Workbook()
    default = workbook.active
    if default is not None:
        workbook.remove(default)

    videos_sheet = workbook.create_sheet(VIDEOS_SHEET)
    searches_sheet = workbook.create_sheet(SEARCHES_SHEET)
    stats_sheet = workbook.create_sheet(STATS_SHEET)

    _write_videos(videos_sheet, videos, embed_covers=embed_covers)
    _write_searches(searches_sheet, searches)
    _write_stats(stats_sheet)
    _order_sheets(workbook)
    tmp_path = path.with_name(f".{path.stem}.saving{path.suffix}")
    try:
        workbook.save(tmp_path)
        tmp_path.replace(path)
    finally:
        workbook.close()
        if tmp_path.exists():
            tmp_path.unlink()
    return path


def _order_sheets(workbook: WorkbookType) -> None:
    for index, name in enumerate((VIDEOS_SHEET, SEARCHES_SHEET, STATS_SHEET)):
        current = workbook.sheetnames.index(name)
        workbook.move_sheet(name, offset=index - current)


def _read_videos(workbook: WorkbookType) -> list[VideoRow]:
    if VIDEOS_SHEET not in workbook.sheetnames:
        if SEARCHES_SHEET in workbook.sheetnames:
            return []
        raise ValueError("Catalog is missing the videos sheet")
    rows = _read_table(workbook[VIDEOS_SHEET], VIDEO_FIELDS)
    videos: list[VideoRow] = []
    for raw in rows:
        video_id = raw["video_id"]
        platform = raw["platform"]
        if not video_id or not platform:
            continue
        videos.append(
            VideoRow(
                platform=platform,
                video_id=video_id,
                url=raw["url"],
                title=raw["title"],
                author=raw["author"],
                tags=raw["tags"],
                keywords=raw["keywords"],
                pubdate=raw["pubdate"],
                duration=raw["duration"],
                play=raw["play"],
                cover=raw["cover"],
                cover_url=raw["cover_url"],
                relevance=normalize_relevance(raw["relevance"]),
                keep=normalize_keep(raw["keep"]),
                status=normalize_status(raw["status"]),
                path=raw["path"],
                error=raw["error"],
                first_seen_at=raw["first_seen_at"],
                downloaded_at=raw["downloaded_at"],
                note=raw["note"],
            )
        )
    return videos


def _read_searches(workbook: WorkbookType) -> list[SearchRow]:
    if SEARCHES_SHEET not in workbook.sheetnames:
        return []
    rows = _read_table(workbook[SEARCHES_SHEET], SEARCH_FIELDS)
    searches: list[SearchRow] = []
    for raw in rows:
        if not raw["platform"] or not raw["keyword"] or not raw["date_from"]:
            continue
        searches.append(
            SearchRow(
                platform=raw["platform"],
                keyword=raw["keyword"],
                date_from=raw["date_from"],
                date_to=raw["date_to"] or raw["date_from"],
                status=raw["status"].strip().lower(),
                hit_count=raw["hit_count"],
                new_count=raw["new_count"],
                started_at=raw["started_at"],
                finished_at=raw["finished_at"],
                error=raw["error"],
            )
        )
    return searches


def _read_table(
    sheet: Worksheet,
    fields: tuple[str, ...],
    optional_fields: tuple[str, ...] = (),
) -> list[dict[str, str]]:
    header_cells = next(sheet.iter_rows(min_row=1, max_row=1, values_only=True), None)
    if header_cells is None:
        raise ValueError(f"Sheet {sheet.title} is empty")
    headers = [_cell_text(value) for value in header_cells]
    missing = [
        field
        for field in fields
        if field not in headers and field not in optional_fields
    ]
    if missing:
        raise ValueError(
            f"Sheet {sheet.title} is missing columns: {', '.join(missing)}"
        )
    index = {name: headers.index(name) if name in headers else None for name in fields}
    rows: list[dict[str, str]] = []
    for values in sheet.iter_rows(min_row=2, values_only=True):
        if values is None or all(
            value is None or str(value).strip() == "" for value in values
        ):
            continue
        rows.append(
            {
                field: (
                    ""
                    if index[field] is None
                    else _cell_text(_value_at(values, index[field]))
                )
                for field in fields
            }
        )
    return rows


def _value_at(values: tuple[object, ...], index: int) -> object:
    if index >= len(values):
        return ""
    return values[index]


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _write_videos(
    sheet: Worksheet,
    videos: list[VideoRow],
    embed_covers: bool = True,
) -> None:
    _write_header(sheet, VIDEO_FIELDS)
    for row_index, video in enumerate(videos, start=2):
        values = [
            video.platform,
            video.video_id,
            video.url,
            video.cover,
            _maybe_int(video.relevance),
            video.keep,
            video.status,
            video.title,
            video.author,
            video.tags,
            video.keywords,
            video.pubdate,
            video.duration,
            _maybe_int(video.play),
            video.path,
            video.error,
            video.first_seen_at,
            video.downloaded_at,
            video.note,
            video.cover_url,
        ]
        for column, value in enumerate(values, start=1):
            sheet.cell(row_index, column, value)
        _set_url_hyperlink(sheet, row_index, video.url)
        if embed_covers:
            _set_cover_image(sheet, row_index, video.cover)
        _set_path_hyperlink(sheet, row_index, video.path)
        if embed_covers and video.cover:
            sheet.row_dimensions[row_index].height = _COVER_ROW_HEIGHT
    _finish_table(sheet, VIDEO_FIELDS, len(videos))
    relevance_column = get_column_letter(VIDEO_FIELDS.index("relevance") + 1)
    keep_column = get_column_letter(VIDEO_FIELDS.index("keep") + 1)
    status_column = get_column_letter(VIDEO_FIELDS.index("status") + 1)
    last_row = max(len(videos) + 1, 2)
    edit_last_row = max(last_row, 5000)
    relevance_validation = DataValidation(
        type="list",
        formula1=f'"{",".join(RELEVANCE_VALUES)}"',
        allow_blank=True,
    )
    relevance_validation.add(f"{relevance_column}2:{relevance_column}{edit_last_row}")
    sheet.add_data_validation(relevance_validation)
    keep_validation = DataValidation(
        type="list",
        formula1=f'"{KEEP_PENDING},{KEEP_YES},{KEEP_NO}"',
        allow_blank=True,
    )
    keep_validation.add(f"{keep_column}2:{keep_column}{edit_last_row}")
    sheet.add_data_validation(keep_validation)
    sheet.conditional_formatting.add(
        f"{keep_column}2:{keep_column}{last_row}",
        FormulaRule(formula=[f'{keep_column}2="{KEEP_YES}"'], fill=_YES_FILL),
    )
    sheet.conditional_formatting.add(
        f"{status_column}2:{status_column}{last_row}",
        FormulaRule(formula=[f'{status_column}2="{STATUS_FAILED}"'], fill=_FAILED_FILL),
    )
    _set_widths(
        sheet,
        {
            "A": 12,
            "B": 16,
            "C": 46,
            "D": 16,
            "E": 12,
            "F": 10,
            "G": 12,
            "H": 42,
            "I": 18,
            "J": 28,
            "K": 18,
            "L": 20,
            "M": 10,
            "N": 10,
            "O": 36,
            "P": 28,
            "Q": 20,
            "R": 20,
            "S": 24,
            "T": 36,
        },
    )


def _write_searches(sheet: Worksheet, searches: list[SearchRow]) -> None:
    _write_header(sheet, SEARCH_FIELDS)
    for row_index, search in enumerate(searches, start=2):
        values = [
            search.platform,
            search.keyword,
            search.date_from,
            search.date_to,
            search.status,
            _maybe_int(search.hit_count),
            _maybe_int(search.new_count),
            search.started_at,
            search.finished_at,
            search.error,
        ]
        for column, value in enumerate(values, start=1):
            sheet.cell(row_index, column, value)
    _finish_table(sheet, SEARCH_FIELDS, len(searches))
    status_column = get_column_letter(SEARCH_FIELDS.index("status") + 1)
    last_row = max(len(searches) + 1, 2)
    sheet.conditional_formatting.add(
        f"{status_column}2:{status_column}{last_row}",
        FormulaRule(
            formula=[f'{status_column}2="{SEARCH_TRUNCATED}"'],
            fill=_TRUNCATED_FILL,
        ),
    )
    sheet.conditional_formatting.add(
        f"{status_column}2:{status_column}{last_row}",
        FormulaRule(formula=[f'{status_column}2="failed"'], fill=_FAILED_FILL),
    )
    sheet.conditional_formatting.add(
        f"{status_column}2:{status_column}{last_row}",
        FormulaRule(
            formula=[f'{status_column}2="{SEARCH_SPLIT}"'],
            fill=_TRUNCATED_FILL,
        ),
    )
    _set_widths(
        sheet,
        {
            "A": 12,
            "B": 16,
            "C": 14,
            "D": 14,
            "E": 12,
            "F": 12,
            "G": 12,
            "H": 20,
            "I": 20,
            "J": 36,
        },
    )


def _write_stats(sheet: Worksheet) -> None:
    sheet["A1"] = "metric"
    sheet["B1"] = "value"
    _style_header_row(sheet, 2)
    keep_column = get_column_letter(VIDEO_FIELDS.index("keep") + 1)
    status_column = get_column_letter(VIDEO_FIELDS.index("status") + 1)
    rows = [
        ("videos_total", f"=COUNTA({VIDEOS_SHEET}!B:B)-1"),
        (
            "keep_pending",
            f'=COUNTIF({VIDEOS_SHEET}!{keep_column}:{keep_column},"{KEEP_PENDING}")',
        ),
        (
            "keep_yes",
            f'=COUNTIF({VIDEOS_SHEET}!{keep_column}:{keep_column},"{KEEP_YES}")',
        ),
        (
            "keep_no",
            f'=COUNTIF({VIDEOS_SHEET}!{keep_column}:{keep_column},"{KEEP_NO}")',
        ),
        (
            "status_pending",
            f'=COUNTIF({VIDEOS_SHEET}!{status_column}:{status_column},"{STATUS_PENDING}")',
        ),
        (
            "status_downloaded",
            f'=COUNTIF({VIDEOS_SHEET}!{status_column}:{status_column},"{STATUS_DOWNLOADED}")',
        ),
        (
            "status_failed",
            f'=COUNTIF({VIDEOS_SHEET}!{status_column}:{status_column},"{STATUS_FAILED}")',
        ),
        (
            "status_skipped",
            f'=COUNTIF({VIDEOS_SHEET}!{status_column}:{status_column},"{STATUS_SKIPPED}")',
        ),
        ("searches_total", f"=COUNTA({SEARCHES_SHEET}!B:B)-1"),
        ("searches_done", f'=COUNTIF({SEARCHES_SHEET}!E:E,"done")'),
        ("searches_partial", f'=COUNTIF({SEARCHES_SHEET}!E:E,"partial")'),
        ("searches_truncated", f'=COUNTIF({SEARCHES_SHEET}!E:E,"truncated")'),
        ("searches_failed", f'=COUNTIF({SEARCHES_SHEET}!E:E,"failed")'),
        ("searches_split", f'=COUNTIF({SEARCHES_SHEET}!E:E,"{SEARCH_SPLIT}")'),
    ]
    for index, (metric, formula) in enumerate(rows, start=2):
        sheet.cell(index, 1, metric)
        sheet.cell(index, 2, formula)
    sheet.freeze_panes = "A2"
    sheet.column_dimensions["A"].width = 22
    sheet.column_dimensions["B"].width = 14


def _write_header(sheet: Worksheet, fields: tuple[str, ...]) -> None:
    for column, field in enumerate(fields, start=1):
        sheet.cell(1, column, field)
    _style_header_row(sheet, len(fields))


def _style_header_row(sheet: Worksheet, columns: int) -> None:
    for column in range(1, columns + 1):
        cell = sheet.cell(1, column)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="center")


def _finish_table(sheet: Worksheet, fields: tuple[str, ...], row_count: int) -> None:
    sheet.freeze_panes = "A2"
    last_column = get_column_letter(len(fields))
    last_row = max(row_count + 1, 1)
    sheet.auto_filter.ref = f"A1:{last_column}{last_row}"


def _set_widths(sheet: Worksheet, widths: dict[str, int]) -> None:
    for column, width in widths.items():
        sheet.column_dimensions[column].width = width


def _maybe_int(value: str) -> int | str:
    if value.isdigit():
        return int(value)
    return value


def _set_cover_image(sheet: Worksheet, row_index: int, cover_path: str) -> None:
    """Embed a local cover thumbnail in the cover column."""
    cleaned = cover_path.strip()
    if not cleaned:
        return
    path = Path(cleaned).expanduser()
    if not path.is_file():
        return
    thumb = _cover_thumbnail(path)
    if thumb is None:
        return
    try:
        image = ExcelImage(str(thumb))
    except OSError:
        return
    image.width = _COVER_IMAGE_WIDTH
    image.height = _COVER_IMAGE_HEIGHT
    cell = f"{get_column_letter(VIDEO_FIELDS.index('cover') + 1)}{row_index}"
    sheet.add_image(image, cell)


def _cover_thumbnail(path: Path) -> Path | None:
    """Return a small JPEG thumbnail for embedding, creating it when needed."""
    thumb_dir = path.parent / "thumbs"
    thumb_path = thumb_dir / f"{path.stem}.jpg"
    try:
        if (
            thumb_path.is_file()
            and thumb_path.stat().st_mtime >= path.stat().st_mtime
            and thumb_path.stat().st_size > 0
        ):
            return thumb_path
        thumb_dir.mkdir(parents=True, exist_ok=True)
        with PillowImage.open(path) as image:
            rgb = image.convert("RGB")
            rgb.thumbnail((_COVER_IMAGE_WIDTH, _COVER_IMAGE_HEIGHT))
            rgb.save(thumb_path, format="JPEG", quality=_COVER_THUMB_QUALITY)
        return thumb_path
    except OSError:
        return None


def _set_url_hyperlink(sheet: Worksheet, row_index: int, url: str) -> None:
    """Turn the url cell into a clickable video link."""
    cleaned = url.strip()
    if not cleaned:
        return
    cell = sheet.cell(row_index, VIDEO_FIELDS.index("url") + 1)
    cell.hyperlink = cleaned
    cell.style = "Hyperlink"


def _set_path_hyperlink(sheet: Worksheet, row_index: int, path_text: str) -> None:
    """Turn a downloaded local path into a clickable file link."""
    cleaned = path_text.strip()
    if not cleaned:
        return
    cell = sheet.cell(row_index, VIDEO_FIELDS.index("path") + 1)
    cell.hyperlink = Path(cleaned).expanduser().resolve().as_uri()
    cell.style = "Hyperlink"
