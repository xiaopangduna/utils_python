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
from .bilibili.space import AmbiguousUploaderError, BilibiliUploaderClient
from .catalog import CATALOG_TZ, parse_iso_date
from .collect import collect_uploaders, collect_videos
from .covers import fill_task_covers, missing_cover_count
from .pace import (
    COVER_DELAY_SECONDS,
    COVER_WORKERS,
    DOWNLOAD_DELAY_SECONDS,
    KEYWORD_DELAY_SECONDS,
    PAGE_DELAY_SECONDS,
    SEARCH_DELAY_SECONDS,
    UP_ARCHIVE_PAGE_DELAY_SECONDS,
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
    """Run collect, download, or login exclusively, and fill covers in the background."""

    def __init__(self, task_path: Path):
        self.task_path = resolve_task_dir(task_path)
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._snapshot = JobSnapshot()
        self._cover_thread: threading.Thread | None = None
        self._cover_snapshot = JobSnapshot()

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

    def covers_running(self) -> bool:
        return self.cover_snapshot().status == "running"

    def cover_snapshot(self) -> JobSnapshot:
        with self._lock:
            current = self._cover_snapshot
            return JobSnapshot(
                kind=current.kind,
                status=current.status,
                message=current.message,
                error=current.error,
                started_at=current.started_at,
                finished_at=current.finished_at,
                logs=list(current.logs),
            )

    def public_state(self) -> dict[str, object]:
        payload = self.snapshot().as_dict()
        payload["covers"] = self.cover_snapshot().as_dict()
        return payload

    def ensure_covers(self) -> JobSnapshot | None:
        """Start filling missing covers when no exclusive job is running."""
        if self.is_running() or self.covers_running():
            return None
        if missing_cover_count(self.task_path) == 0:
            with self._lock:
                if self._cover_snapshot.status == "idle":
                    self._cover_snapshot.message = "封面已齐"
            return None
        try:
            return self.start_covers()
        except JobBusyError:
            return None

    def resolve_uploaders(self, queries: list[str]) -> dict[str, object]:
        """Resolve uploader names before a collect job starts."""
        cleaned = [item.strip() for item in queries if item.strip()]
        if not cleaned:
            raise ValueError("At least one uploader is required")
        client = BilibiliUploaderClient(
            _existing_cookies(),
            page_delay=PAGE_DELAY_SECONDS,
        )
        resolved: list[dict[str, object]] = []
        ambiguous: list[dict[str, object]] = []
        for query in cleaned:
            try:
                uploader = client.resolve(query)
            except AmbiguousUploaderError as exc:
                ambiguous.append(
                    {
                        "query": exc.query,
                        "candidates": [item.as_dict() for item in exc.candidates],
                    }
                )
                continue
            resolved.append({"query": query, **uploader.as_dict()})
        return {"resolved": resolved, "ambiguous": ambiguous}

    def start_collect(
        self,
        keywords: list[str],
        date_from: str,
        date_to: str,
        search_delay: float = SEARCH_DELAY_SECONDS,
        uploaders: list[str] | None = None,
    ) -> JobSnapshot:
        cleaned = [item.strip() for item in keywords if item.strip()]
        cleaned_uploaders = [item.strip() for item in (uploaders or []) if item.strip()]
        if not cleaned and not cleaned_uploaders:
            raise ValueError("At least one search keyword or uploader is required")
        start = parse_iso_date(date_from) if date_from else None
        end = parse_iso_date(date_to) if date_to else None
        if cleaned and (start is None or end is None):
            raise ValueError("Keyword collect needs both start and end dates")
        if (start is None) != (end is None):
            raise ValueError("Pass both start and end dates, or neither")
        if start is not None and end is not None and start > end:
            raise ValueError(f"Start date {date_from} is after end date {date_to}")

        def run() -> str:
            prepare_task(self.task_path, create=True)
            cookies = _existing_cookies()
            summaries: list[str] = []
            failed = 0
            if cleaned_uploaders:
                uploader_result = collect_uploaders(
                    self.task_path,
                    cleaned_uploaders,
                    BilibiliUploaderClient(
                        cookies,
                        page_delay=PAGE_DELAY_SECONDS,
                        archive_delay=UP_ARCHIVE_PAGE_DELAY_SECONDS,
                        on_status=self._log,
                    ),
                    date_from=start,
                    date_to=end,
                    on_status=self._log,
                    search_delay=search_delay,
                    keyword_delay=max(KEYWORD_DELAY_SECONDS, search_delay),
                )
                failed += uploader_result.failed
                summaries.append(
                    "uploader collect done: "
                    f"searched {uploader_result.searched}, "
                    f"skipped {uploader_result.skipped}, "
                    f"new {uploader_result.new_videos}, "
                    f"failed {uploader_result.failed}"
                )
            if cleaned:
                if start is None or end is None:
                    raise ValueError("Keyword collect needs both start and end dates")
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
                failed += result.failed
                summaries.append(
                    "collect done: "
                    f"searched {result.searched}, skipped {result.skipped}, "
                    f"new {result.new_videos}, split {result.split}, "
                    f"truncated {result.truncated}, failed {result.failed}"
                )
            summary = " | ".join(summaries)
            if failed:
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
                on_status=self._cover_status,
            )
            if result.missing:
                return f"还缺 {result.missing} 张"
            return "封面已齐"

        return self._start_covers(run)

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
            if self._cover_snapshot.status == "running":
                raise JobBusyError("Cover fill is still running")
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

    def _start_covers(self, action: Callable[[], str]) -> JobSnapshot:
        with self._lock:
            if self._snapshot.status == "running":
                raise JobBusyError(
                    f"Job already running: {self._snapshot.kind or 'unknown'}"
                )
            if self._cover_snapshot.status == "running":
                raise JobBusyError("Cover fill is still running")
            self._cover_snapshot = JobSnapshot(
                kind="covers",
                status="running",
                message="正在补封面",
                started_at=_now_text(),
            )
        thread = threading.Thread(
            target=self._run_covers,
            args=(action,),
            daemon=True,
            name="download-job-covers",
        )
        self._cover_thread = thread
        thread.start()
        return self.cover_snapshot()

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
            if kind == "collect":
                self.ensure_covers()
            return
        with self._lock:
            self._snapshot.status = "done"
            self._snapshot.message = message
            self._snapshot.finished_at = _now_text()
            self._append_log_locked(message)
        if kind == "collect":
            self.ensure_covers()

    def _run_covers(self, action: Callable[[], str]) -> None:
        try:
            message = action()
        except Exception as exc:  # noqa: BLE001 - job errors must surface to the page
            with self._lock:
                self._cover_snapshot.status = "failed"
                self._cover_snapshot.error = str(exc)
                self._cover_snapshot.message = f"补封面失败: {exc}"
                self._cover_snapshot.finished_at = _now_text()
            return
        with self._lock:
            self._cover_snapshot.status = "done"
            self._cover_snapshot.message = message
            self._cover_snapshot.finished_at = _now_text()

    def _cover_status(self, message: str) -> None:
        text = message
        if message.startswith("cover "):
            parts = message.split()
            if len(parts) >= 2:
                text = f"正在补封面 {parts[1]}"
        with self._lock:
            self._cover_snapshot.message = text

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
