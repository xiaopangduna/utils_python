"""SQLite storage for series catalogs."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .catalog import (
    COLLECT_RUN_FAILED,
    COLLECT_RUN_RUNNING,
    HAS_DOWNLOAD_NO,
    HAS_DOWNLOAD_YES,
    IS_DOWNLOAD_PENDING,
    IS_DOWNLOAD_VALUES,
    CollectRunRow,
    SearchRow,
    VideoRow,
    normalize_has_download,
    normalize_is_download,
    normalize_relevance,
    now_text,
)
from .files import hashed_video_ready
from .task import (
    catalog_db_path,
    cover_dir_for,
    prepare_task,
    relative_video_path,
    resolve_task_dir,
)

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
    "cover_url",
    "relevance",
    "is_download",
    "has_download",
    "hash",
    "path",
    "quality",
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
_REQUIRED_VIDEO_COLUMNS = frozenset(_VIDEO_COLUMNS)
_OUTDATED_VIDEO_COLUMNS = frozenset({"play", "keep", "status"})


def init_catalog(task_path: Path) -> Path:
    """Create an empty catalog database for ``task_path``."""
    task_dir = resolve_task_dir(task_path)
    task_dir.mkdir(parents=True, exist_ok=True)
    db_path = catalog_db_path(task_dir)
    with _connect(db_path) as connection:
        _ensure_schema(connection)
    return db_path


def validate_catalog(task_path: Path) -> None:
    """Open an existing catalog and reject an outdated schema.

    Raises:
        ValueError: The catalog file is missing or the schema is outdated.
    """
    db_path = catalog_db_path(task_path)
    if not db_path.is_file():
        raise ValueError(f"Catalog task does not exist: {task_path}")
    with _connect(db_path) as connection:
        _ensure_schema(connection)


def load_catalog(task_path: Path) -> tuple[list[VideoRow], list[SearchRow]]:
    """Load videos and searches from the task catalog.

    Missing tasks yield empty lists. ``has_download`` is recomputed from the
    videos folder.
    """
    expanded = task_path.expanduser()
    task_dir = resolve_task_dir(expanded)
    db_path = catalog_db_path(task_dir)
    if not db_path.is_file():
        return [], []
    prepare_task(expanded, create=False)
    with _connect(catalog_db_path(task_dir)) as connection:
        _ensure_schema(connection)
        videos = [_video_from_row(row) for row in _fetch_videos(connection)]
        searches = [_search_from_row(row) for row in _fetch_searches(connection)]
    _attach_local_covers(videos, cover_dir_for(task_dir))
    refresh_download_state(task_dir, videos)
    return videos, searches


def save_catalog(
    task_path: Path,
    videos: list[VideoRow],
    searches: list[SearchRow],
) -> Path:
    """Replace the task catalog with ``videos`` and ``searches``."""
    task_dir = resolve_task_dir(task_path)
    task_dir.mkdir(parents=True, exist_ok=True)
    refresh_download_state(task_dir, videos)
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
    is_download: str | None = None,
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
        if is_download is not None:
            video.is_download = normalize_is_download(is_download)
            if video.is_download not in IS_DOWNLOAD_VALUES:
                raise ValueError(f"is_download must be empty, 1, or 0: {is_download}")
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
            SET is_download = ?, relevance = ?, note = ?
            WHERE platform = ? AND video_id = ?
            """,
            (video.is_download, video.relevance, video.note, platform, video_id),
        )
        connection.commit()
    _attach_local_covers([video], cover_dir_for(task_path))
    refresh_download_state(task_path, [video])
    return video


def update_videos_download(
    task_path: Path,
    video_ids: list[str],
    is_download: str,
    *,
    platform: str = "bilibili",
) -> int:
    """Set ``is_download`` for each video id and return how many rows changed.

    Raises:
        ValueError: ``video_ids`` is empty or a review value is invalid.
    """
    cleaned = [video_id.strip() for video_id in video_ids if str(video_id).strip()]
    if not cleaned:
        raise ValueError("At least one video_id is required")
    updated = 0
    for video_id in cleaned:
        update_video_review(
            task_path,
            video_id,
            is_download=is_download,
            platform=platform,
        )
        updated += 1
    return updated


def start_collect_run(
    task_path: Path,
    keywords: list[str],
    date_from: str,
    date_to: str,
    platform: str = "bilibili",
) -> int:
    """Insert a running collect record and return its id."""
    task_dir = resolve_task_dir(task_path)
    prepare_task(task_dir, create=True)
    db_path = catalog_db_path(task_dir)
    with _connect(db_path) as connection:
        _ensure_schema(connection)
        cursor = connection.execute(
            """
            INSERT INTO collect_runs (
                started_at, platform, keywords, date_from, date_to, status
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                now_text(),
                platform,
                ",".join(keywords),
                date_from,
                date_to,
                COLLECT_RUN_RUNNING,
            ),
        )
        connection.commit()
        return int(cursor.lastrowid)


def finish_collect_run(
    task_path: Path,
    run_id: int,
    *,
    status: str,
    new_count: int = 0,
    videos_total: int = 0,
    searched: int = 0,
    skipped: int = 0,
    split: int = 0,
    truncated: int = 0,
    failed: int = 0,
    error: str = "",
) -> None:
    """Write the final counts for one collect record."""
    db_path = catalog_db_path(task_path)
    with _connect(db_path) as connection:
        _ensure_schema(connection)
        connection.execute(
            """
            UPDATE collect_runs
            SET finished_at = ?, status = ?, new_count = ?, videos_total = ?,
                searched = ?, skipped = ?, split = ?, truncated = ?,
                failed = ?, error = ?
            WHERE id = ?
            """,
            (
                now_text(),
                status,
                new_count,
                videos_total,
                searched,
                skipped,
                split,
                truncated,
                failed,
                error,
                run_id,
            ),
        )
        connection.commit()


def fail_interrupted_collect_runs(task_path: Path) -> None:
    """Mark leftover running collect records as failed."""
    db_path = catalog_db_path(task_path)
    if not db_path.is_file():
        return
    with _connect(db_path) as connection:
        _ensure_schema(connection)
        connection.execute(
            """
            UPDATE collect_runs
            SET status = ?, finished_at = ?, error = ?
            WHERE status = ?
            """,
            (COLLECT_RUN_FAILED, now_text(), "interrupted", COLLECT_RUN_RUNNING),
        )
        connection.commit()


def load_collect_runs(task_path: Path) -> list[CollectRunRow]:
    """Return collect history, newest first."""
    expanded = task_path.expanduser()
    task_dir = resolve_task_dir(expanded)
    db_path = catalog_db_path(task_dir)
    if not db_path.is_file():
        return []
    prepare_task(expanded, create=False)
    with _connect(db_path) as connection:
        _ensure_schema(connection)
        rows = connection.execute(
            "SELECT * FROM collect_runs ORDER BY id DESC"
        ).fetchall()
    return [_collect_run_from_row(row) for row in rows]


def catalog_summary(task_path: Path) -> dict[str, int]:
    """Return review and download counts for the task."""
    videos, _ = load_catalog(task_path)
    return {
        "videos_total": len(videos),
        "download_pending": sum(
            1 for row in videos if row.is_download == IS_DOWNLOAD_PENDING
        ),
        "download_yes": sum(1 for row in videos if row.is_download == "1"),
        "download_no": sum(1 for row in videos if row.is_download == "0"),
        "has_download": sum(
            1 for row in videos if row.has_download == HAS_DOWNLOAD_YES
        ),
        "covers_ready": sum(1 for row in videos if row.cover),
    }


def refresh_download_state(task_path: Path, videos: list[VideoRow]) -> None:
    """Set ``has_download`` and ``path`` from files in the videos folder."""
    task_dir = resolve_task_dir(task_path)
    for video in videos:
        file_hash = video.hash.strip()
        if hashed_video_ready(task_dir, file_hash):
            video.has_download = HAS_DOWNLOAD_YES
            video.path = relative_video_path(file_hash)
        else:
            video.has_download = HAS_DOWNLOAD_NO
            if file_hash:
                video.path = relative_video_path(file_hash)


def _connect(db_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    return connection


def _ensure_schema(connection: sqlite3.Connection) -> None:
    _reject_outdated_schema(connection)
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
            cover_url TEXT NOT NULL DEFAULT '',
            relevance TEXT NOT NULL DEFAULT '',
            is_download TEXT NOT NULL DEFAULT '',
            has_download TEXT NOT NULL DEFAULT '0',
            hash TEXT NOT NULL DEFAULT '',
            path TEXT NOT NULL DEFAULT '',
            quality TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            first_seen_at TEXT NOT NULL DEFAULT '',
            downloaded_at TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (platform, video_id)
        );
        CREATE INDEX IF NOT EXISTS idx_videos_hash ON videos(hash);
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
        CREATE TABLE IF NOT EXISTS collect_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL DEFAULT '',
            finished_at TEXT NOT NULL DEFAULT '',
            keywords TEXT NOT NULL DEFAULT '',
            date_from TEXT NOT NULL DEFAULT '',
            date_to TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT '',
            new_count INTEGER NOT NULL DEFAULT 0,
            videos_total INTEGER NOT NULL DEFAULT 0,
            searched INTEGER NOT NULL DEFAULT 0,
            skipped INTEGER NOT NULL DEFAULT 0,
            split INTEGER NOT NULL DEFAULT 0,
            truncated INTEGER NOT NULL DEFAULT 0,
            failed INTEGER NOT NULL DEFAULT 0,
            error TEXT NOT NULL DEFAULT '',
            platform TEXT NOT NULL DEFAULT 'bilibili'
        );
        """
    )
    _ensure_collect_run_platform(connection)


def _ensure_collect_run_platform(connection: sqlite3.Connection) -> None:
    tables = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    if "collect_runs" not in tables:
        return
    columns = {
        str(row[1]) for row in connection.execute("PRAGMA table_info(collect_runs)")
    }
    if "platform" not in columns:
        connection.execute(
            "ALTER TABLE collect_runs ADD COLUMN platform TEXT NOT NULL DEFAULT 'bilibili'"
        )


def _reject_outdated_schema(connection: sqlite3.Connection) -> None:
    tables = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    if "videos" not in tables:
        return
    columns = {str(row[1]) for row in connection.execute("PRAGMA table_info(videos)")}
    if columns & _OUTDATED_VIDEO_COLUMNS or not _REQUIRED_VIDEO_COLUMNS.issubset(
        columns
    ):
        raise ValueError(
            "Catalog schema is outdated. Recreate the task directory and collect again."
        )


def _fetch_videos(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(
        connection.execute("SELECT * FROM videos ORDER BY pubdate, platform, video_id")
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
        cover_url=str(row["cover_url"] or ""),
        relevance=normalize_relevance(str(row["relevance"] or "")),
        is_download=normalize_is_download(str(row["is_download"] or "")),
        has_download=normalize_has_download(
            str(row["has_download"] or HAS_DOWNLOAD_NO)
        ),
        hash=str(row["hash"] or ""),
        path=str(row["path"] or ""),
        quality=str(row["quality"] or ""),
        error=str(row["error"] or ""),
        first_seen_at=str(row["first_seen_at"] or ""),
        downloaded_at=str(row["downloaded_at"] or ""),
        note=str(row["note"] or ""),
    )


def _collect_run_from_row(row: sqlite3.Row) -> CollectRunRow:
    return CollectRunRow(
        id=int(row["id"]),
        started_at=str(row["started_at"] or ""),
        finished_at=str(row["finished_at"] or ""),
        platform=str(row["platform"] or "bilibili"),
        keywords=str(row["keywords"] or ""),
        date_from=str(row["date_from"] or ""),
        date_to=str(row["date_to"] or ""),
        status=str(row["status"] or "").strip().lower(),
        new_count=int(row["new_count"] or 0),
        videos_total=int(row["videos_total"] or 0),
        searched=int(row["searched"] or 0),
        skipped=int(row["skipped"] or 0),
        split=int(row["split"] or 0),
        truncated=int(row["truncated"] or 0),
        failed=int(row["failed"] or 0),
        error=str(row["error"] or ""),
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
        video.cover_url,
        normalize_relevance(video.relevance),
        normalize_is_download(video.is_download),
        normalize_has_download(video.has_download),
        video.hash,
        video.path,
        video.quality,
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
