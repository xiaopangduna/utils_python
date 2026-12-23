"""Download and cache video cover images for catalog review."""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.request import Request

from .bilibili.browser import api_headers, image_headers
from .catalog import VideoRow
from .pace import (
    COVER_DELAY_SECONDS,
    Sleeper,
    StatusCallback,
    cooldown_after_limit,
    is_retryable_api_code,
    is_retryable_http,
    sleep_seconds,
    wait_for_retry,
)
from .workbook import load_catalog, save_catalog

VIEW_URL = "https://api.bilibili.com/x/web-interface/view"
COVER_SAVE_EVERY = 25
CoverFetcher = Callable[[str], str]


@dataclass
class CoverFillResult:
    """Summary of one cover-fill run."""

    task_path: Path
    filled: int = 0
    reused: int = 0
    missing: int = 0


def cover_dir_for(task_path: Path) -> Path:
    """Return the cover cache directory next to the series workbook."""
    return task_path.with_name(f"{task_path.stem}.covers")


def cover_file_for(cover_dir: Path, video_id: str) -> Path:
    """Return the local JPEG path for ``video_id``."""
    return cover_dir / f"{video_id}.jpg"


def normalize_cover_url(url: str) -> str:
    """Return an absolute HTTPS cover URL."""
    cleaned = url.strip()
    if cleaned.startswith("//"):
        return f"https:{cleaned}"
    if cleaned.startswith("http://"):
        return "https://" + cleaned[len("http://") :]
    return cleaned


def existing_cover_path(cover_dir: Path, video_id: str) -> Path | None:
    """Return a cached cover file when it already exists and is non-empty."""
    path = cover_file_for(cover_dir, video_id)
    if path.is_file() and path.stat().st_size > 0:
        return path
    return None


def attach_cached_cover(video: VideoRow, cover_dir: Path) -> bool:
    """Point ``video.cover`` at a local file when one already exists."""
    if video.cover and Path(video.cover).is_file():
        return True
    cached = existing_cover_path(cover_dir, video.video_id)
    if cached is None:
        return False
    video.cover = str(cached)
    return True


def fill_task_covers(
    task_path: Path,
    delay: float = COVER_DELAY_SECONDS,
    fetch_url: CoverFetcher | None = None,
    on_status: StatusCallback | None = None,
    sleeper: Sleeper | None = None,
) -> CoverFillResult:
    """Fill missing covers for a series workbook and rewrite the table.

    Raises:
        ValueError: ``task_path`` is missing or is not a catalog workbook.
    """
    task_path = task_path.expanduser()
    if not task_path.is_file():
        raise ValueError(f"Catalog path is not a file: {task_path}")
    videos, searches = load_catalog(task_path)
    cover_dir = cover_dir_for(task_path)
    result = CoverFillResult(task_path=task_path)
    pending_save = 0
    total = len(videos)
    for index, video in enumerate(videos, start=1):
        if attach_cached_cover(video, cover_dir):
            result.reused += 1
            continue
        if on_status is not None:
            on_status(f"cover {index}/{total} {video.video_id}")
        cover_url, cover_path = ensure_cover_file(
            video.video_id,
            cover_dir,
            cover_url=video.cover_url,
            delay=delay,
            fetch_url=fetch_url,
            on_status=on_status,
            sleeper=sleeper,
        )
        if cover_url:
            video.cover_url = cover_url
        if cover_path:
            video.cover = cover_path
            result.filled += 1
            pending_save += 1
        else:
            result.missing += 1
        if pending_save >= COVER_SAVE_EVERY:
            save_catalog(task_path, videos, searches)
            pending_save = 0
    save_catalog(task_path, videos, searches)
    return result


def fetch_cover_url(
    video_id: str,
    on_status: StatusCallback | None = None,
    sleeper: Sleeper | None = None,
) -> str:
    """Look up the cover URL for ``video_id`` from the Bilibili view API."""
    query = urllib.parse.urlencode({"bvid": video_id})
    payload = _request_json(
        f"{VIEW_URL}?{query}",
        label=f"cover url {video_id}",
        on_status=on_status,
        sleeper=sleeper,
    )
    data = payload.get("data") or {}
    pic = data.get("pic") if isinstance(data, dict) else ""
    return normalize_cover_url(str(pic or ""))


def download_cover(
    cover_url: str,
    dest: Path,
    on_status: StatusCallback | None = None,
    sleeper: Sleeper | None = None,
) -> Path:
    """Download ``cover_url`` into ``dest``.

    Raises:
        RuntimeError: The cover request failed with a non-retryable error.
        ValueError: ``cover_url`` is empty.
    """
    url = normalize_cover_url(cover_url)
    if not url:
        raise ValueError("Cover URL is empty")
    dest.parent.mkdir(parents=True, exist_ok=True)
    body = _request_bytes(
        url,
        label=f"cover {dest.stem}",
        headers=image_headers("https://www.bilibili.com/"),
        on_status=on_status,
        sleeper=sleeper,
    )
    dest.write_bytes(body)
    return dest


def ensure_cover_file(
    video_id: str,
    cover_dir: Path,
    cover_url: str = "",
    delay: float = COVER_DELAY_SECONDS,
    fetch_url: CoverFetcher | None = None,
    on_status: StatusCallback | None = None,
    sleeper: Sleeper | None = None,
) -> tuple[str, str]:
    """Return ``(cover_url, cover_path)``, downloading the image when needed.

    Cover failures leave the path empty so the next covers run can retry.
    """
    cached = existing_cover_path(cover_dir, video_id)
    url = normalize_cover_url(cover_url)
    if cached is not None:
        return url, str(cached)

    try:
        if not url:
            getter = fetch_url or (
                lambda video: fetch_cover_url(
                    video, on_status=on_status, sleeper=sleeper
                )
            )
            url = normalize_cover_url(getter(video_id))
        if not url:
            return "", ""
        path = download_cover(
            url,
            cover_file_for(cover_dir, video_id),
            on_status=on_status,
            sleeper=sleeper,
        )
        sleep_seconds(delay, sleeper)
        return url, str(path)
    except (RuntimeError, ValueError, OSError, http.client.HTTPException) as exc:
        if on_status is not None:
            on_status(f"cover {video_id} skipped: {exc}")
        return url, ""


def _request_json(
    url: str,
    label: str,
    on_status: StatusCallback | None,
    sleeper: Sleeper | None,
) -> dict:
    attempt = 0
    recovered = False
    while True:
        body = _request_bytes(
            url,
            label=label,
            headers=api_headers(
                "https://www.bilibili.com/",
                origin="https://www.bilibili.com",
            ),
            on_status=on_status,
            sleeper=sleeper,
        )
        try:
            payload = json.loads(body.decode("utf-8"))
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict) and payload.get("code") == 0:
            if recovered:
                cooldown_after_limit(on_status=on_status, sleeper=sleeper)
            return payload
        if isinstance(payload, dict) and not is_retryable_api_code(payload.get("code")):
            raise RuntimeError(
                "Bilibili cover API failed for "
                f"{url}: {payload.get('message') or payload}"
            )
        recovered = True
        attempt += 1
        wait_for_retry(attempt, label, on_status=on_status, sleeper=sleeper)


def _request_bytes(
    url: str,
    label: str,
    headers: dict[str, str],
    on_status: StatusCallback | None,
    sleeper: Sleeper | None,
) -> bytes:
    request = Request(url, headers=headers)
    attempt = 0
    recovered = False
    while True:
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                body = response.read()
            if recovered:
                cooldown_after_limit(on_status=on_status, sleeper=sleeper)
            return body
        except urllib.error.HTTPError as exc:
            if not is_retryable_http(exc.code):
                raise RuntimeError(f"Cover HTTP {exc.code} for {url}") from exc
        except (
            urllib.error.URLError,
            TimeoutError,
            http.client.HTTPException,
            OSError,
        ):
            pass
        recovered = True
        attempt += 1
        wait_for_retry(attempt, label, on_status=on_status, sleeper=sleeper)
