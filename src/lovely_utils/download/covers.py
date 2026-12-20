"""Download and cache video cover images for catalog review."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from urllib.request import Request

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

VIEW_URL = "https://api.bilibili.com/x/web-interface/view"
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
CoverFetcher = Callable[[str], str]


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
        referer="https://www.bilibili.com",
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

    Cover failures leave the path empty so the next collect can retry.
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
    except (RuntimeError, ValueError, OSError) as exc:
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
            referer="https://www.bilibili.com",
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
    referer: str,
    on_status: StatusCallback | None,
    sleeper: Sleeper | None,
) -> bytes:
    request = Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Referer": referer,
        },
    )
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
        except (urllib.error.URLError, TimeoutError):
            pass
        recovered = True
        attempt += 1
        wait_for_retry(attempt, label, on_status=on_status, sleeper=sleeper)
