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
    "keep",
    "status",
    "title",
    "author",
    "tags",
    "keywords",
    "pubdate",
    "duration",
    "play",
    "path",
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

KEEP_PENDING = "pending"
KEEP_YES = "yes"
KEEP_NO = "no"
KEEP_VALUES = frozenset({KEEP_PENDING, KEEP_YES, KEEP_NO})

RELEVANCE_MIN = 1
RELEVANCE_MAX = 5
RELEVANCE_VALUES = tuple(
    str(score) for score in range(RELEVANCE_MIN, RELEVANCE_MAX + 1)
)

STATUS_PENDING = "pending"
STATUS_DOWNLOADED = "downloaded"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"

SEARCH_DONE = "done"
SEARCH_PARTIAL = "partial"
SEARCH_TRUNCATED = "truncated"
SEARCH_FAILED = "failed"
SEARCH_SKIP_STATUSES = frozenset({SEARCH_DONE, SEARCH_TRUNCATED})

SUPPORTED_COLLECT_PLATFORMS = frozenset({"bilibili"})
SEARCH_RESULT_CAP = 1000
SEARCH_PAGE_CAP = 50


@dataclass
class VideoRow:
    """One collected video in the series workbook."""

    platform: str
    video_id: str
    url: str
    title: str
    author: str
    tags: str
    keywords: str
    pubdate: str
    duration: str
    play: str
    cover: str = ""
    cover_url: str = ""
    relevance: str = ""
    keep: str = KEEP_PENDING
    status: str = STATUS_PENDING
    path: str = ""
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
    """One finished or attempted daily search."""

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
    play: str
    cover_url: str = ""


@dataclass
class SearchDayResult:
    """Hits collected for one keyword on one calendar day."""

    hits: list[SearchHit] = field(default_factory=list)
    truncated: bool = False


class DaySearcher(Protocol):
    """Search one platform for one keyword on one day."""

    platform: str

    def search_day(self, keyword: str, day: date) -> SearchDayResult:
        """Return videos published on ``day`` for ``keyword``."""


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
    start = datetime(day.year, day.month, day.day, 0, 0, 0, tzinfo=CATALOG_TZ)
    end = datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=CATALOG_TZ)
    return int(start.timestamp()), int(end.timestamp())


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


def normalize_keep(value: str) -> str:
    """Return a lowercase keep value, defaulting empty cells to pending."""
    cleaned = value.strip().lower()
    return cleaned or KEEP_PENDING


def normalize_relevance(value: str) -> str:
    """Return a stripped relevance score, or empty when the cell is blank."""
    return value.strip()


def normalize_status(value: str) -> str:
    """Return a lowercase status value, defaulting empty cells to pending."""
    cleaned = value.strip().lower()
    return cleaned or STATUS_PENDING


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
        play=hit.play,
        cover_url=hit.cover_url,
        relevance="",
        keep=KEEP_PENDING,
        status=STATUS_PENDING,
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
    existing.play = hit.play or existing.play
    existing.url = hit.url or existing.url
    existing.cover_url = hit.cover_url or existing.cover_url
    existing.relevance = normalize_relevance(existing.relevance)
    existing.keep = normalize_keep(existing.keep)
    existing.status = normalize_status(existing.status)
    return existing
