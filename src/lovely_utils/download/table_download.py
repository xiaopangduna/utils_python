"""Download reviewed catalog rows and write the result back to the workbook."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .catalog import (
    KEEP_NO,
    KEEP_PENDING,
    KEEP_YES,
    STATUS_DOWNLOADED,
    STATUS_FAILED,
    STATUS_SKIPPED,
    VideoRow,
    now_text,
)
from .dispatcher import download_video
from .models import QUALITIES, DownloadResult, Quality
from .pace import DOWNLOAD_DELAY_SECONDS, Sleeper, call_with_retry, sleep_seconds
from .store import load_catalog, save_catalog
from .task import prepare_task

ProgressCallback = Callable[[str], None]
DownloadFunc = Callable[..., object]


@dataclass(frozen=True)
class TableDownloadResult:
    """Summary of one catalog download run."""

    succeeded: int
    failed: int
    skipped: int
    pending_review: int


def download_from_table(
    task_path: Path,
    save_dir: Path,
    quality: Quality = "best",
    cookies: Path | None = None,
    download: DownloadFunc = download_video,
    on_progress: ProgressCallback | None = None,
    on_status: ProgressCallback | None = None,
    download_delay: float = DOWNLOAD_DELAY_SECONDS,
    sleeper: Sleeper | None = None,
) -> TableDownloadResult:
    """Download ``keep=yes`` rows that are not already downloaded.

    ``keep=no`` rows that are still pending become ``skipped``. Rows still
    waiting for review are left unchanged. The workbook is saved after every
    row.

    Raises:
        FileNotFoundError: ``task_path`` does not exist.
        ValueError: ``quality`` is unknown, or the catalog cannot be read.
    """
    task_path = task_path.expanduser()
    try:
        task_path = prepare_task(task_path, create=False)
    except ValueError as exc:
        raise FileNotFoundError(f"Catalog task does not exist: {task_path}") from exc
    if quality not in QUALITIES:
        allowed = ", ".join(QUALITIES)
        raise ValueError(f"quality must be one of {allowed}, got {quality}")

    videos, searches = load_catalog(task_path)
    pending_review = sum(1 for row in videos if row.keep == KEEP_PENDING)
    skipped = 0
    succeeded = 0
    failed = 0

    for row in videos:
        if row.keep == KEEP_NO and row.status != STATUS_DOWNLOADED:
            if row.status != STATUS_SKIPPED:
                row.status = STATUS_SKIPPED
                row.error = ""
            skipped += 1

    save_catalog(task_path, videos, searches)

    targets = pending_download_rows(videos)
    total = len(targets)
    for index, row in enumerate(targets, start=1):
        if index > 1:
            sleep_seconds(download_delay, sleeper)
        label = f"[{index}/{total}] {row.video_id} {row.url}"
        if on_status is not None:
            on_status(label)
        try:
            result = call_with_retry(
                lambda current=row: download(
                    current.url,
                    save_dir,
                    quality=quality,
                    cookies=cookies,
                    login=False,
                    on_progress=on_progress,
                ),
                label=f"{row.video_id} {row.url}",
                on_status=on_status,
                sleeper=sleeper,
            )
        except (FileNotFoundError, RuntimeError, ValueError) as exc:
            row.status = STATUS_FAILED
            row.error = str(exc)
            failed += 1
            save_catalog(task_path, videos, searches)
            if on_status is not None:
                on_status(f"{label} failed: {exc}")
            continue

        if not isinstance(result, DownloadResult):
            raise RuntimeError(f"Download returned an unexpected result for {row.url}")

        row.status = STATUS_DOWNLOADED
        row.path = str(result.path)
        row.error = ""
        row.downloaded_at = now_text()
        if result.title and not row.title:
            row.title = result.title
        succeeded += 1
        save_catalog(task_path, videos, searches)
        if on_status is not None:
            on_status(f"{label} saved {result.path}")

    return TableDownloadResult(
        succeeded=succeeded,
        failed=failed,
        skipped=skipped,
        pending_review=pending_review,
    )


def pending_download_rows(videos: list[VideoRow]) -> list[VideoRow]:
    """Return reviewed rows that still need a download."""
    return [
        row
        for row in videos
        if row.keep == KEEP_YES and row.status != STATUS_DOWNLOADED
    ]
