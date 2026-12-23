"""SQLite storage for series catalogs."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .catalog import (
    KEEP_PENDING,
    STATUS_PENDING,
    SearchRow,
    VideoRow,
    normalize_keep,
    normalize_relevance,
    normalize_status,
)
from .task import catalog_db_path, cover_dir_for, prepare_task, resolve_task_dir

_VIDEO_COLUMNS = (
    "platform",
    "video_id",
    "url",
    "title",
    "author",
    "tags",
    "keywords",
    "pubdate",
    "duration",
    "play",
    "cover_url",
    "relevance",
    "keep",
    "status",
    "path",
    "error",
    "first_seen_at",
    "downloaded_at",
    "note",
)
_SEARCH_COLUMNS = (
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


def init_catalog(task_path: Path) -> Path:
    """Create an empty catalog database for ``task_path``."""
    task_dir = resolve_task_dir(task_path)
    task_dir.mkdir(parents=True, exist_ok=True)
    db_path = catalog_db_path(task_dir)
    with _connect(db_path) as connection:
        _ensure_schema(connection)
    return db_path


def load_catalog(task_path: Path) -> tuple[list[VideoRow], list[SearchRow]]:
    """Load videos and searches from the task catalog.

    Missing tasks yield empty lists. Legacy workbooks are imported first.
    """
    expanded = task_path.expanduser()
    task_dir = resolve_task_dir(expanded)
    db_path = catalog_db_path(task_dir)
    if not db_path.is_file() and not _legacy_exists(expanded, task_dir):
        return [], []
    prepare_task(expanded, create=False)
    with _connect(catalog_db_path(task_dir)) as connection:
        _ensure_schema(connection)
        videos = [_video_from_row(row) for row in _fetch_videos(connection)]
        searches = [_search_from_row(row) for row in _fetch_searches(connection)]
    _attach_local_covers(videos, cover_dir_for(task_dir))
    return videos, searches


def save_catalog(
    task_path: Path,
    videos: list[VideoRow],
    searches: list[SearchRow],
) -> Path:
    """Replace the task catalog with ``videos`` and ``searches``."""
    task_dir = resolve_task_dir(task_path)
    task_dir.mkdir(parents=True, exist_ok=True)
    db_path = catalog_db_path(task_dir)
    with _connect(db_path) as connection:
        _ensure_schema(connection)
        connection.execute("DELETE FROM videos")
        connection.execute("DELETE FROM searches")
        connection.executemany(
            f"INSERT INTO videos ({', '.join(_VIDEO_COLUMNS)}) "
            f"VALUES ({', '.join('?' for _ in _VIDEO_COLUMNS)})",
            [_video_values(video) for video in videos],
        )
        connection.executemany(
            f"INSERT INTO searches ({', '.join(_SEARCH_COLUMNS)}) "
            f"VALUES ({', '.join('?' for _ in _SEARCH_COLUMNS)})",
            [_search_values(search) for search in searches],
        )
        connection.commit()
    return db_path


def update_video_review(
    task_path: Path,
    video_id: str,
    *,
    keep: str | None = None,
    relevance: str | None = None,
    note: str | None = None,
    platform: str = "bilibili",
) -> VideoRow:
    """Update review fields for one video and return the stored row.

    Raises:
        ValueError: The video is missing or a review value is invalid.
    """
    prepare_task(task_path, create=False)
    db_path = catalog_db_path(task_path)
    with _connect(db_path) as connection:
        _ensure_schema(connection)
        current = connection.execute(
            "SELECT * FROM videos WHERE platform = ? AND video_id = ?",
            (platform, video_id),
        ).fetchone()
        if current is None:
            raise ValueError(f"Video is not in the catalog: {video_id}")
        video = _video_from_row(current)
        if keep is not None:
            video.keep = normalize_keep(keep)
            if video.keep not in {"pending", "yes", "no"}:
                raise ValueError(f"keep must be pending, yes, or no: {keep}")
        if relevance is not None:
            cleaned = normalize_relevance(relevance)
            if cleaned and cleaned not in {"1", "2", "3", "4", "5"}:
                raise ValueError(f"relevance must be 1 to 5: {relevance}")
            video.relevance = cleaned
        if note is not None:
            video.note = note.strip()
        connection.execute(
            """
            UPDATE videos
            SET keep = ?, relevance = ?, note = ?
            WHERE platform = ? AND video_id = ?
            """,
            (video.keep, video.relevance, video.note, platform, video_id),
        )
        connection.commit()
    _attach_local_covers([video], cover_dir_for(task_path))
    return video


def catalog_summary(task_path: Path) -> dict[str, int]:
    """Return review and download counts for the task."""
    videos, _ = load_catalog(task_path)
    return {
        "videos_total": len(videos),
        "keep_pending": sum(1 for row in videos if row.keep == KEEP_PENDING),
        "keep_yes": sum(1 for row in videos if row.keep == "yes"),
        "keep_no": sum(1 for row in videos if row.keep == "no"),
        "covers_ready": sum(1 for row in videos if row.cover),
    }


def _legacy_exists(task_path: Path, task_dir: Path) -> bool:
    if task_path.suffix.lower() == ".xlsx" and task_path.is_file():
        return True
    return task_dir.with_suffix(".xlsx").is_file()


def _connect(db_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    return connection


def _ensure_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS videos (
            platform TEXT NOT NULL,
            video_id TEXT NOT NULL,
            url TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            author TEXT NOT NULL DEFAULT '',
            tags TEXT NOT NULL DEFAULT '',
            keywords TEXT NOT NULL DEFAULT '',
            pubdate TEXT NOT NULL DEFAULT '',
            duration TEXT NOT NULL DEFAULT '',
            play TEXT NOT NULL DEFAULT '',
            cover_url TEXT NOT NULL DEFAULT '',
            relevance TEXT NOT NULL DEFAULT '',
            keep TEXT NOT NULL DEFAULT 'pending',
            status TEXT NOT NULL DEFAULT 'pending',
            path TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            first_seen_at TEXT NOT NULL DEFAULT '',
            downloaded_at TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (platform, video_id)
        );
        CREATE TABLE IF NOT EXISTS searches (
            platform TEXT NOT NULL,
            keyword TEXT NOT NULL,
            date_from TEXT NOT NULL,
            date_to TEXT NOT NULL,
            status TEXT NOT NULL,
            hit_count TEXT NOT NULL DEFAULT '',
            new_count TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL DEFAULT '',
            finished_at TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (platform, keyword, date_from, date_to)
        );
        """
    )


def _fetch_videos(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(
        connection.execute(
            "SELECT * FROM videos ORDER BY pubdate, platform, video_id"
        )
    )


def _fetch_searches(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(
        connection.execute(
            "SELECT * FROM searches ORDER BY keyword, date_from, date_to"
        )
    )


def _video_from_row(row: sqlite3.Row) -> VideoRow:
    platform = str(row["platform"])
    video_id = str(row["video_id"])
    url = str(row["url"] or "")
    if not url and platform == "bilibili" and video_id:
        url = f"https://www.bilibili.com/video/{video_id}"
    return VideoRow(
        platform=platform,
        video_id=video_id,
        url=url,
        title=str(row["title"] or ""),
        author=str(row["author"] or ""),
        tags=str(row["tags"] or ""),
        keywords=str(row["keywords"] or ""),
        pubdate=str(row["pubdate"] or ""),
        duration=str(row["duration"] or ""),
        play=str(row["play"] or ""),
        cover_url=str(row["cover_url"] or ""),
        relevance=normalize_relevance(str(row["relevance"] or "")),
        keep=normalize_keep(str(row["keep"] or KEEP_PENDING)),
        status=normalize_status(str(row["status"] or STATUS_PENDING)),
        path=str(row["path"] or ""),
        error=str(row["error"] or ""),
        first_seen_at=str(row["first_seen_at"] or ""),
        downloaded_at=str(row["downloaded_at"] or ""),
        note=str(row["note"] or ""),
    )


def _search_from_row(row: sqlite3.Row) -> SearchRow:
    return SearchRow(
        platform=str(row["platform"]),
        keyword=str(row["keyword"]),
        date_from=str(row["date_from"]),
        date_to=str(row["date_to"] or row["date_from"]),
        status=str(row["status"] or "").strip().lower(),
        hit_count=str(row["hit_count"] or ""),
        new_count=str(row["new_count"] or ""),
        started_at=str(row["started_at"] or ""),
        finished_at=str(row["finished_at"] or ""),
        error=str(row["error"] or ""),
    )


def _video_values(video: VideoRow) -> tuple[str, ...]:
    url = video.url
    if not url and video.platform == "bilibili" and video.video_id:
        url = f"https://www.bilibili.com/video/{video.video_id}"
    return (
        video.platform,
        video.video_id,
        url,
        video.title,
        video.author,
        video.tags,
        video.keywords,
        video.pubdate,
        video.duration,
        video.play,
        video.cover_url,
        normalize_relevance(video.relevance),
        normalize_keep(video.keep),
        normalize_status(video.status),
        video.path,
        video.error,
        video.first_seen_at,
        video.downloaded_at,
        video.note,
    )


def _search_values(search: SearchRow) -> tuple[str, ...]:
    return (
        search.platform,
        search.keyword,
        search.date_from,
        search.date_to or search.date_from,
        search.status,
        search.hit_count,
        search.new_count,
        search.started_at,
        search.finished_at,
        search.error,
    )


def _attach_local_covers(videos: list[VideoRow], cover_dir: Path) -> None:
    for video in videos:
        path = cover_dir / f"{video.video_id}.jpg"
        if path.is_file() and path.stat().st_size > 0:
            video.cover = str(path)
        else:
            video.cover = ""
