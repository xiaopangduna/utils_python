"""Background jobs for the local download workbench."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .bilibili.cookies import cookies_look_logged_in, default_cookies_path
from .bilibili.login import ensure_bilibili_login
from .bilibili.search import BilibiliSearcher
from .catalog import CATALOG_TZ, parse_iso_date
from .collect import collect_videos
from .covers import fill_task_covers
from .pace import (
    COVER_DELAY_SECONDS,
    COVER_WORKERS,
    DOWNLOAD_DELAY_SECONDS,
    KEYWORD_DELAY_SECONDS,
    PAGE_DELAY_SECONDS,
    SEARCH_DELAY_SECONDS,
)
from .task import prepare_task, resolve_task_dir
from .video_download import download_task_videos

StatusCallback = Callable[[str], None]
_LOG_LIMIT = 200
LOGIN_QR_NAME = "login-qr.png"


class JobBusyError(RuntimeError):
    """Raised when a workbench job is already running."""


@dataclass
class JobSnapshot:
    """Public status of the current or last workbench job."""

    kind: str = ""
    status: str = "idle"
    message: str = ""
    error: str = ""
    started_at: str = ""
    finished_at: str = ""
    logs: list[str] = field(default_factory=list)
    qr_ready: bool = False

    def as_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "status": self.status,
            "message": self.message,
            "error": self.error,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "logs": list(self.logs),
            "qr_ready": self.qr_ready,
        }


class JobRunner:
    """Run one collect, covers, download, or login job at a time."""

    def __init__(self, task_path: Path):
        self.task_path = resolve_task_dir(task_path)
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._snapshot = JobSnapshot()

    @property
    def qr_path(self) -> Path:
        return self.task_path / LOGIN_QR_NAME

    def snapshot(self) -> JobSnapshot:
        with self._lock:
            current = self._snapshot
            return JobSnapshot(
                kind=current.kind,
                status=current.status,
                message=current.message,
                error=current.error,
                started_at=current.started_at,
                finished_at=current.finished_at,
                logs=list(current.logs),
                qr_ready=self.qr_path.is_file(),
            )

    def is_running(self) -> bool:
        return self.snapshot().status == "running"

    def start_collect(
        self,
        keywords: list[str],
        date_from: str,
        date_to: str,
        search_delay: float = SEARCH_DELAY_SECONDS,
    ) -> JobSnapshot:
        cleaned = [item.strip() for item in keywords if item.strip()]
        if not cleaned:
            raise ValueError("At least one search keyword is required")
        start = parse_iso_date(date_from)
        end = parse_iso_date(date_to)
        if start > end:
            raise ValueError(f"Start date {date_from} is after end date {date_to}")

        def run() -> str:
            prepare_task(self.task_path, create=True)
            cookies = _existing_cookies()
            result = collect_videos(
                self.task_path,
                cleaned,
                start,
                end,
                BilibiliSearcher(
                    cookies,
                    page_delay=PAGE_DELAY_SECONDS,
                    on_status=self._log,
                ),
                on_status=self._log,
                search_delay=search_delay,
                keyword_delay=max(KEYWORD_DELAY_SECONDS, search_delay),
            )
            summary = (
                "collect done: "
                f"searched {result.searched}, skipped {result.skipped}, "
                f"new {result.new_videos}, split {result.split}, "
                f"truncated {result.truncated}, failed {result.failed}"
            )
            if result.failed:
                raise RuntimeError(summary)
            return summary

        return self._start("collect", run)

    def start_covers(
        self,
        month: str = "",
        cover_delay: float = COVER_DELAY_SECONDS,
        cover_workers: int = COVER_WORKERS,
    ) -> JobSnapshot:
        def run() -> str:
            result = fill_task_covers(
                self.task_path,
                delay=cover_delay,
                workers=cover_workers,
                month=month.strip(),
                on_status=self._log,
            )
            return (
                "covers done: "
                f"filled {result.filled}, reused {result.reused}, "
                f"missing {result.missing}"
            )

        return self._start("covers", run)

    def start_download(
        self,
        download_delay: float = DOWNLOAD_DELAY_SECONDS,
    ) -> JobSnapshot:
        def run() -> str:
            result = download_task_videos(
                self.task_path,
                cookies=_existing_cookies(),
                on_status=self._log,
                download_delay=download_delay,
            )
            summary = (
                "download done: "
                f"{result.succeeded} succeeded, {result.failed} failed, "
                f"{result.already_downloaded} already downloaded, "
                f"{result.skipped} skipped, {result.pending_review} pending review"
            )
            if result.failed:
                raise RuntimeError(summary)
            return summary

        return self._start("download", run)

    def start_login(self, relogin: bool = False) -> JobSnapshot:
        def run() -> str:
            if self.qr_path.exists():
                self.qr_path.unlink()
            path = ensure_bilibili_login(
                on_status=self._log,
                relogin=relogin,
                qr_png_path=self.qr_path,
            )
            return f"logged in: {path}"

        return self._start("login", run)

    def _start(self, kind: str, action: Callable[[], str]) -> JobSnapshot:
        with self._lock:
            if self._snapshot.status == "running":
                raise JobBusyError(
                    f"Job already running: {self._snapshot.kind or 'unknown'}"
                )
            self._snapshot = JobSnapshot(
                kind=kind,
                status="running",
                message=f"{kind} started",
                started_at=_now_text(),
            )
        thread = threading.Thread(
            target=self._run,
            args=(kind, action),
            daemon=True,
            name=f"download-job-{kind}",
        )
        self._thread = thread
        thread.start()
        return self.snapshot()

    def _run(self, kind: str, action: Callable[[], str]) -> None:
        try:
            message = action()
        except Exception as exc:  # noqa: BLE001 - job errors must surface to the page
            with self._lock:
                self._snapshot.status = "failed"
                self._snapshot.error = str(exc)
                self._snapshot.message = f"{kind} failed: {exc}"
                self._snapshot.finished_at = _now_text()
                self._append_log_locked(self._snapshot.message)
            return
        with self._lock:
            self._snapshot.status = "done"
            self._snapshot.message = message
            self._snapshot.finished_at = _now_text()
            self._append_log_locked(message)

    def _log(self, message: str) -> None:
        with self._lock:
            self._snapshot.message = message
            self._append_log_locked(message)

    def _append_log_locked(self, message: str) -> None:
        self._snapshot.logs.append(message)
        if len(self._snapshot.logs) > _LOG_LIMIT:
            self._snapshot.logs = self._snapshot.logs[-_LOG_LIMIT:]


def session_status() -> dict[str, object]:
    """Return whether a saved Bilibili login currently looks usable."""
    path = default_cookies_path()
    logged_in = path.is_file() and cookies_look_logged_in(path)
    return {
        "logged_in": logged_in,
        "cookies_path": str(path),
    }


def _existing_cookies() -> Path | None:
    path = default_cookies_path()
    if path.is_file():
        return path
    return None


def _now_text() -> str:
    return datetime.now(CATALOG_TZ).strftime("%Y-%m-%d %H:%M:%S")
