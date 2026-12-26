"""Download reviewed catalog rows into the series videos folder."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .catalog import (
    HAS_DOWNLOAD_NO,
    HAS_DOWNLOAD_YES,
    IS_DOWNLOAD_NO,
    IS_DOWNLOAD_PENDING,
    IS_DOWNLOAD_YES,
    LOCKED_DOWNLOAD_QUALITY,
    VideoRow,
    now_text,
)
from .dispatcher import download_video
from .files import place_downloaded_video
from .models import DownloadResult
from .pace import DOWNLOAD_DELAY_SECONDS, Sleeper, call_with_retry, sleep_seconds
from .store import load_catalog, refresh_download_state, save_catalog
from .task import incoming_dir_for, prepare_task

ProgressCallback = Callable[[str], None]
DownloadFunc = Callable[..., object]


@dataclass(frozen=True)
class TaskDownloadResult:
    """Summary of one catalog download run."""

    succeeded: int
    failed: int
    skipped: int
    pending_review: int
    already_downloaded: int


def download_task_videos(
    task_path: Path,
    cookies: Path | None = None,
    download: DownloadFunc = download_video,
    on_progress: ProgressCallback | None = None,
    on_status: ProgressCallback | None = None,
    download_delay: float = DOWNLOAD_DELAY_SECONDS,
    sleeper: Sleeper | None = None,
) -> TaskDownloadResult:
    """Download ``is_download=1`` rows whose hashed files are missing.

    ``is_download=0`` rows are skipped. Unreviewed rows are left unchanged.
    ``has_download`` is decided by the videos folder. The catalog is saved
    after every row.

    Raises:
        FileNotFoundError: ``task_path`` does not exist.
        ValueError: The catalog cannot be read.
    """
    task_path = task_path.expanduser()
    try:
        task_path = prepare_task(task_path, create=False)
    except ValueError as exc:
        raise FileNotFoundError(f"Catalog task does not exist: {task_path}") from exc

    videos, searches = load_catalog(task_path)
    refresh_download_state(task_path, videos)
    pending_review = sum(1 for row in videos if row.is_download == IS_DOWNLOAD_PENDING)
    skipped = sum(1 for row in videos if row.is_download == IS_DOWNLOAD_NO)
    already_downloaded = sum(
        1
        for row in videos
        if row.is_download == IS_DOWNLOAD_YES and row.has_download == HAS_DOWNLOAD_YES
    )
    succeeded = 0
    failed = 0

    targets = pending_download_rows(videos)
    incoming_dir = incoming_dir_for(task_path)
    incoming_dir.mkdir(parents=True, exist_ok=True)
    total = len(targets)
    for index, row in enumerate(targets, start=1):
        if index > 1:
            sleep_seconds(download_delay, sleeper)
        label = f"[{index}/{total}] {row.video_id} {row.url}"
        if on_status is not None:
            on_status(label)
        downloaded_path: Path | None = None
        try:
            result = call_with_retry(
                lambda current=row: download(
                    current.url,
                    incoming_dir,
                    quality=LOCKED_DOWNLOAD_QUALITY,
                    cookies=cookies,
                    login=False,
                    on_progress=on_progress,
                ),
                label=f"{row.video_id} {row.url}",
                on_status=on_status,
                sleeper=sleeper,
            )
            if not isinstance(result, DownloadResult):
                raise RuntimeError(
                    f"Download returned an unexpected result for {row.url}"
                )
            downloaded_path = result.path
            file_hash, relative_path = place_downloaded_video(task_path, result.path)
        except (FileNotFoundError, RuntimeError, ValueError, OSError) as exc:
            _cleanup_incoming(downloaded_path, incoming_dir)
            row.has_download = HAS_DOWNLOAD_NO
            row.error = str(exc)
            failed += 1
            save_catalog(task_path, videos, searches)
            if on_status is not None:
                on_status(f"{label} failed: {exc}")
            continue

        row.hash = file_hash
        row.path = relative_path
        row.quality = LOCKED_DOWNLOAD_QUALITY
        row.error = ""
        row.downloaded_at = now_text()
        if result.title and not row.title:
            row.title = result.title
        succeeded += 1
        save_catalog(task_path, videos, searches)
        if on_status is not None:
            on_status(f"{label} saved {row.path}")

    return TaskDownloadResult(
        succeeded=succeeded,
        failed=failed,
        skipped=skipped,
        pending_review=pending_review,
        already_downloaded=already_downloaded,
    )


def pending_download_rows(videos: list[VideoRow]) -> list[VideoRow]:
    """Return reviewed rows that still need a download."""
    return [
        row
        for row in videos
        if row.is_download == IS_DOWNLOAD_YES and row.has_download != HAS_DOWNLOAD_YES
    ]


def _cleanup_incoming(path: Path | None, incoming_dir: Path) -> None:
    if path is None:
        return
    try:
        resolved = path.expanduser().resolve()
        incoming = incoming_dir.expanduser().resolve()
    except OSError:
        return
    if incoming not in resolved.parents and resolved != incoming:
        return
    if resolved.is_file():
        resolved.unlink()
