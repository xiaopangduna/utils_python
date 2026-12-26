"""Catalog rows and merge helpers for series video collection."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

CATALOG_TZ = ZoneInfo("Asia/Shanghai")

VIDEO_FIELDS = (
    "platform",
    "video_id",
    "url",
    "cover",
    "relevance",
    "is_download",
    "has_download",
    "title",
    "author",
    "tags",
    "keywords",
    "pubdate",
    "duration",
    "hash",
    "path",
    "quality",
    "error",
    "first_seen_at",
    "downloaded_at",
    "note",
    "cover_url",
)
SEARCH_FIELDS = (
    "platform",
    "keyword",
    "date_from",
    "date_to",
    "status",
    "hit_count",
    "new_count",
    "started_at",
    "finished_at",
    "error",
)
SEARCH_ORDER_TOTALRANK = "totalrank"

IS_DOWNLOAD_PENDING = ""
IS_DOWNLOAD_YES = "1"
IS_DOWNLOAD_NO = "0"
IS_DOWNLOAD_VALUES = frozenset({IS_DOWNLOAD_PENDING, IS_DOWNLOAD_YES, IS_DOWNLOAD_NO})

HAS_DOWNLOAD_NO = "0"
HAS_DOWNLOAD_YES = "1"

RELEVANCE_MIN = 1
RELEVANCE_MAX = 5
RELEVANCE_VALUES = tuple(
    str(score) for score in range(RELEVANCE_MIN, RELEVANCE_MAX + 1)
)

SEARCH_DONE = "done"
SEARCH_PARTIAL = "partial"
SEARCH_TRUNCATED = "truncated"
SEARCH_FAILED = "failed"
SEARCH_SPLIT = "split"
SEARCH_SKIP_STATUSES = frozenset({SEARCH_DONE, SEARCH_TRUNCATED})
SEARCH_COVER_STATUSES = frozenset({SEARCH_DONE, SEARCH_TRUNCATED, SEARCH_PARTIAL})

SUPPORTED_COLLECT_PLATFORMS = frozenset({"bilibili"})
SEARCH_RESULT_CAP = 1000
SEARCH_PAGE_CAP = 50
LOCKED_DOWNLOAD_QUALITY = "best"


@dataclass
class VideoRow:
    """One collected video in the series catalog."""

    platform: str
    video_id: str
    url: str
    title: str
    author: str
    tags: str
    keywords: str
    pubdate: str
    duration: str
    cover: str = ""
    cover_url: str = ""
    relevance: str = ""
    is_download: str = IS_DOWNLOAD_PENDING
    has_download: str = HAS_DOWNLOAD_NO
    hash: str = ""
    path: str = ""
    quality: str = ""
    error: str = ""
    first_seen_at: str = ""
    downloaded_at: str = ""
    note: str = ""

    @property
    def key(self) -> tuple[str, str]:
        """Return the dedup key ``(platform, video_id)``."""
        return (self.platform, self.video_id)


@dataclass
class SearchRow:
    """One finished or attempted search window."""

    platform: str
    keyword: str
    date_from: str
    date_to: str
    status: str
    hit_count: str = ""
    new_count: str = ""
    started_at: str = ""
    finished_at: str = ""
    error: str = ""

    @property
    def key(self) -> tuple[str, str, str, str]:
        """Return the search-task key."""
        return (self.platform, self.keyword, self.date_from, self.date_to)


COLLECT_RUN_RUNNING = "running"
COLLECT_RUN_DONE = "done"
COLLECT_RUN_FAILED = "failed"


@dataclass
class CollectRunRow:
    """One collect invocation recorded for the workbench history."""

    id: int = 0
    started_at: str = ""
    finished_at: str = ""
    platform: str = "bilibili"
    keywords: str = ""
    date_from: str = ""
    date_to: str = ""
    status: str = COLLECT_RUN_RUNNING
    new_count: int = 0
    videos_total: int = 0
    searched: int = 0
    skipped: int = 0
    split: int = 0
    truncated: int = 0
    failed: int = 0
    error: str = ""


@dataclass
class SearchHit:
    """One video returned by a platform search."""

    platform: str
    video_id: str
    url: str
    title: str
    author: str
    tags: str
    pubdate: str
    duration: str
    cover_url: str = ""


@dataclass
class SearchRangeResult:
    """Hits collected for one keyword in one date window."""

    hits: list[SearchHit] = field(default_factory=list)
    truncated: bool = False
    overflow: bool = False
    num_results: int = 0


class RangeSearcher(Protocol):
    """Search one platform for one keyword in one date window."""

    platform: str

    def probe_range(
        self, keyword: str, date_from: date, date_to: date
    ) -> SearchRangeResult:
        """Return the current result count for one keyword and date window."""

    def search_range(
        self, keyword: str, date_from: date, date_to: date
    ) -> SearchRangeResult:
        """Return videos published from ``date_from`` through ``date_to``."""


def now_text(moment: datetime | None = None) -> str:
    """Return a Shanghai-local timestamp for catalog fields."""
    current = moment or datetime.now(CATALOG_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=CATALOG_TZ)
    return current.astimezone(CATALOG_TZ).strftime("%Y-%m-%d %H:%M:%S")


def parse_iso_date(value: str) -> date:
    """Parse ``YYYY-MM-DD``.

    Raises:
        ValueError: ``value`` is not a calendar date.
    """
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise ValueError(f"Date must be YYYY-MM-DD, got {value!r}") from exc


def iter_days(date_from: date, date_to: date) -> list[date]:
    """Return every calendar day from ``date_from`` through ``date_to``.

    Raises:
        ValueError: ``date_from`` is after ``date_to``.
    """
    if date_from > date_to:
        raise ValueError(f"Start date {date_from} is after end date {date_to}")
    days: list[date] = []
    current = date_from
    while current <= date_to:
        days.append(current)
        current += timedelta(days=1)
    return days


def day_bounds(day: date) -> tuple[int, int]:
    """Return Unix start and end timestamps for ``day`` in Shanghai time."""
    return range_bounds(day, day)


def range_bounds(date_from: date, date_to: date) -> tuple[int, int]:
    """Return Unix start and end timestamps for an inclusive date window."""
    start = datetime(
        date_from.year, date_from.month, date_from.day, 0, 0, 0, tzinfo=CATALOG_TZ
    )
    end = datetime(
        date_to.year, date_to.month, date_to.day, 23, 59, 59, tzinfo=CATALOG_TZ
    )
    return int(start.timestamp()), int(end.timestamp())


def month_end(day: date) -> date:
    """Return the last calendar day of ``day``'s month."""
    if day.month == 12:
        return date(day.year, 12, 31)
    return date(day.year, day.month + 1, 1) - timedelta(days=1)


def window_dates(date_from: str, date_to: str) -> tuple[date, date]:
    """Parse an inclusive search window."""
    start = parse_iso_date(date_from)
    end = parse_iso_date(date_to or date_from)
    return start, end


def ranges_overlap(
    left: tuple[date, date],
    right: tuple[date, date],
) -> bool:
    """Return True when two inclusive date ranges share at least one day."""
    return left[0] <= right[1] and right[0] <= left[1]


def merge_ranges(ranges: list[tuple[date, date]]) -> list[tuple[date, date]]:
    """Merge overlapping or adjacent inclusive date ranges."""
    if not ranges:
        return []
    ordered = sorted(ranges)
    merged = [ordered[0]]
    for start, end in ordered[1:]:
        last_start, last_end = merged[-1]
        if start <= last_end + timedelta(days=1):
            merged[-1] = (last_start, max(last_end, end))
        else:
            merged.append((start, end))
    return merged


def subtract_ranges(
    date_from: date,
    date_to: date,
    covered: list[tuple[date, date]],
) -> list[tuple[date, date]]:
    """Return uncovered inclusive ranges inside ``date_from``..``date_to``.

    Raises:
        ValueError: ``date_from`` is after ``date_to``.
    """
    if date_from > date_to:
        raise ValueError(f"Start date {date_from} is after end date {date_to}")
    gaps: list[tuple[date, date]] = []
    cursor = date_from
    for cover_from, cover_to in merge_ranges(covered):
        if cover_to < cursor:
            continue
        if cover_from > date_to:
            break
        if cover_from > cursor:
            gaps.append((cursor, min(date_to, cover_from - timedelta(days=1))))
        cursor = max(cursor, cover_to + timedelta(days=1))
        if cursor > date_to:
            break
    if cursor <= date_to:
        gaps.append((cursor, date_to))
    return gaps


def iter_month_windows(date_from: date, date_to: date) -> list[tuple[date, date]]:
    """Split an inclusive date range into calendar-month windows.

    Raises:
        ValueError: ``date_from`` is after ``date_to``.
    """
    if date_from > date_to:
        raise ValueError(f"Start date {date_from} is after end date {date_to}")
    windows: list[tuple[date, date]] = []
    current = date_from
    while current <= date_to:
        window_end = min(month_end(current), date_to)
        windows.append((current, window_end))
        current = window_end + timedelta(days=1)
    return windows


def split_range(
    date_from: date, date_to: date
) -> tuple[tuple[date, date], tuple[date, date]]:
    """Split a multi-day window into two contiguous halves.

    Raises:
        ValueError: The window is a single day or inverted.
    """
    if date_from >= date_to:
        raise ValueError(f"Cannot split a single-day window: {date_from}")
    span = (date_to - date_from).days + 1
    left_end = date_from + timedelta(days=span // 2 - 1)
    return (date_from, left_end), (left_end + timedelta(days=1), date_to)


def collapse_daily_searches(searches: list[SearchRow]) -> list[SearchRow]:
    """Merge contiguous completed daily rows into calendar-month windows."""
    grouped: dict[tuple[str, str], list[SearchRow]] = {}
    for row in searches:
        grouped.setdefault((row.platform, row.keyword), []).append(row)

    collapsed: list[SearchRow] = []
    for rows in grouped.values():
        rows = sorted(rows, key=lambda item: item.date_from)
        current: list[SearchRow] = []
        for row in rows:
            if (
                row.status == SEARCH_DONE
                and row.date_from == row.date_to
                and (
                    not current
                    or (
                        parse_iso_date(row.date_from)
                        == parse_iso_date(current[-1].date_to) + timedelta(days=1)
                        and row.date_from[:7] == current[0].date_from[:7]
                    )
                )
            ):
                current.append(row)
                continue
            if current:
                collapsed.append(_merge_search_window(current))
                current = []
            if row.status == SEARCH_DONE and row.date_from == row.date_to:
                current = [row]
            else:
                collapsed.append(row)
        if current:
            collapsed.append(_merge_search_window(current))
    return collapsed


def _merge_search_window(rows: list[SearchRow]) -> SearchRow:
    first = rows[0]
    last = rows[-1]
    hit_count = sum(int(row.hit_count or 0) for row in rows)
    new_count = sum(int(row.new_count or 0) for row in rows)
    return SearchRow(
        platform=first.platform,
        keyword=first.keyword,
        date_from=first.date_from,
        date_to=last.date_to,
        status=SEARCH_DONE,
        hit_count=str(hit_count),
        new_count=str(new_count),
        started_at=first.started_at,
        finished_at=last.finished_at,
    )


def format_pubdate(timestamp: int) -> str:
    """Format a Unix timestamp as Shanghai-local ``YYYY-MM-DD HH:MM:SS``."""
    return datetime.fromtimestamp(timestamp, CATALOG_TZ).strftime("%Y-%m-%d %H:%M:%S")


def merge_keywords(existing: str, incoming: str) -> str:
    """Join keyword lists, keeping the first copy of each word."""
    merged: list[str] = []
    seen: set[str] = set()
    for raw in f"{existing},{incoming}".split(","):
        keyword = raw.strip()
        if not keyword or keyword in seen:
            continue
        seen.add(keyword)
        merged.append(keyword)
    return ",".join(merged)


def normalize_is_download(value: str) -> str:
    """Return a canonical is_download value.

    Empty and ``pending`` mean unreviewed. ``1`` / ``yes`` mean download.
    ``0`` / ``no`` mean skip.
    """
    cleaned = value.strip().lower()
    if cleaned in {"", "pending"}:
        return IS_DOWNLOAD_PENDING
    if cleaned in {IS_DOWNLOAD_YES, "yes", "true"}:
        return IS_DOWNLOAD_YES
    if cleaned in {IS_DOWNLOAD_NO, "no", "false"}:
        return IS_DOWNLOAD_NO
    return cleaned


def normalize_has_download(value: str) -> str:
    """Return ``1`` when a video file is present, otherwise ``0``."""
    cleaned = value.strip().lower()
    if cleaned in {HAS_DOWNLOAD_YES, "yes", "true", "downloaded"}:
        return HAS_DOWNLOAD_YES
    return HAS_DOWNLOAD_NO


def normalize_relevance(value: str) -> str:
    """Return a stripped relevance score, or empty when the cell is blank."""
    return value.strip()


def video_from_hit(hit: SearchHit, keyword: str, seen_at: str) -> VideoRow:
    """Build a new catalog row from one search hit."""
    return VideoRow(
        platform=hit.platform,
        video_id=hit.video_id,
        url=hit.url,
        title=hit.title,
        author=hit.author,
        tags=hit.tags,
        keywords=keyword,
        pubdate=hit.pubdate,
        duration=hit.duration,
        cover_url=hit.cover_url,
        relevance="",
        is_download=IS_DOWNLOAD_PENDING,
        has_download=HAS_DOWNLOAD_NO,
        first_seen_at=seen_at,
    )


def merge_video(existing: VideoRow, hit: SearchHit, keyword: str) -> VideoRow:
    """Refresh searchable metadata and keep human decisions."""
    existing.title = hit.title or existing.title
    existing.author = hit.author or existing.author
    existing.tags = hit.tags or existing.tags
    existing.keywords = merge_keywords(existing.keywords, keyword)
    existing.pubdate = hit.pubdate or existing.pubdate
    existing.duration = hit.duration or existing.duration
    existing.url = hit.url or existing.url
    existing.cover_url = hit.cover_url or existing.cover_url
    existing.relevance = normalize_relevance(existing.relevance)
    existing.is_download = normalize_is_download(existing.is_download)
    existing.has_download = normalize_has_download(existing.has_download)
    return existing
