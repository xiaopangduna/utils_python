"""Download and cache video cover images for catalog review."""

from __future__ import annotations

import http.client
import json
import ssl
import threading
import urllib.error
import urllib.parse
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from urllib.request import Request

from .bilibili.browser import api_headers, image_headers
from .catalog import VideoRow
from .pace import (
    COVER_DELAY_SECONDS,
    COVER_WORKERS,
    Sleeper,
    StatusCallback,
    cooldown_after_limit,
    is_retryable_api_code,
    is_retryable_http,
    sleep_seconds,
    wait_for_retry,
)
from .store import load_catalog, save_catalog
from .task import cover_dir_for as task_cover_dir_for
from .task import prepare_task

VIEW_URL = "https://api.bilibili.com/x/web-interface/view"
COVER_RESIZE_SUFFIX = "@672w_378h_1c.jpg"
_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})
_MAX_REDIRECTS = 5
_RESIZABLE_COVER_HOSTS = (".hdslb.com", ".biliimg.com")
CoverFetcher = Callable[[str], str]


@dataclass
class CoverFillResult:
    """Summary of one cover-fill run."""

    task_path: Path
    filled: int = 0
    reused: int = 0
    missing: int = 0


class _KeepAlivePool:
    """Reuse HTTP connections per thread when downloading covers."""

    def __init__(self) -> None:
        self._local = threading.local()
        self._ssl_context = ssl.create_default_context()

    def read(self, request: Request, timeout: float) -> bytes:
        """GET ``request`` and return the response body, following redirects."""
        url = request.full_url
        headers = {key: value for key, value in request.header_items()}
        for _ in range(_MAX_REDIRECTS + 1):
            status, reason, response_headers, body = self._request_once(
                url, headers, timeout
            )
            if status in _REDIRECT_CODES:
                location = response_headers.get("Location")
                if not location:
                    raise RuntimeError(f"Cover redirect missing Location for {url}")
                url = urllib.parse.urljoin(url, location)
                continue
            if status >= 400:
                raise urllib.error.HTTPError(
                    url, status, reason, response_headers, None
                )
            return body
        raise RuntimeError(f"Cover redirected too many times for {request.full_url}")

    def _request_once(
        self,
        url: str,
        headers: dict[str, str],
        timeout: float,
    ) -> tuple[int, str, http.client.HTTPMessage, bytes]:
        parsed = urllib.parse.urlparse(url)
        host = parsed.hostname
        if not host:
            raise RuntimeError(f"Cover URL is missing a host: {url}")
        scheme = parsed.scheme or "https"
        port = parsed.port or (443 if scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        connection = self._connection(scheme, host, port, timeout)
        try:
            connection.request("GET", path, headers=headers)
            response = connection.getresponse()
            body = response.read()
            if response.getheader("Connection", "").lower() == "close":
                self._drop(scheme, host, port)
            return response.status, response.reason, response.headers, body
        except Exception:
            self._drop(scheme, host, port)
            raise

    def _connection(
        self,
        scheme: str,
        host: str,
        port: int,
        timeout: float,
    ) -> http.client.HTTPConnection:
        cache: dict[tuple[str, str, int], http.client.HTTPConnection] = getattr(
            self._local, "connections", None
        )
        if cache is None:
            cache = {}
            self._local.connections = cache
        key = (scheme, host, port)
        connection = cache.get(key)
        if connection is None:
            if scheme == "https":
                connection = http.client.HTTPSConnection(
                    host,
                    port,
                    timeout=timeout,
                    context=self._ssl_context,
                )
            else:
                connection = http.client.HTTPConnection(host, port, timeout=timeout)
            cache[key] = connection
        else:
            connection.timeout = timeout
        return connection

    def _drop(self, scheme: str, host: str, port: int) -> None:
        cache: dict[tuple[str, str, int], http.client.HTTPConnection] | None = getattr(
            self._local, "connections", None
        )
        if not cache:
            return
        connection = cache.pop((scheme, host, port), None)
        if connection is not None:
            connection.close()


_CONNECTION_POOL = _KeepAlivePool()


def cover_dir_for(task_path: Path) -> Path:
    """Return the cover cache directory for a series task."""
    return task_cover_dir_for(task_path)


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


def resized_cover_url(url: str) -> str:
    """Return a smaller Bilibili CDN cover URL when the host supports resizing."""
    cleaned = normalize_cover_url(url)
    parsed = urllib.parse.urlparse(cleaned)
    host = parsed.hostname or ""
    if not host.endswith(_RESIZABLE_COVER_HOSTS):
        return cleaned
    filename = parsed.path.rsplit("/", 1)[-1]
    if "@" in filename:
        return cleaned
    return f"{cleaned}{COVER_RESIZE_SUFFIX}"


def cover_download_candidates(cover_url: str) -> list[str]:
    """Return download URLs, preferring a resized Bilibili cover first."""
    url = normalize_cover_url(cover_url)
    if not url:
        return []
    resized = resized_cover_url(url)
    if resized != url:
        return [resized, url]
    return [url]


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
    workers: int = COVER_WORKERS,
) -> CoverFillResult:
    """Fill missing covers for a series task and write cover URLs back.

    Cover files are cached locally during download. The catalog is written
    once at the end.

    Raises:
        ValueError: ``task_path`` is missing or is not a catalog task.
    """
    if workers < 1:
        raise ValueError(f"Cover workers must be at least 1: {workers}")
    task_path = prepare_task(task_path, create=False)
    videos, searches = load_catalog(task_path)
    cover_dir = cover_dir_for(task_path)
    result = CoverFillResult(task_path=task_path)
    total = len(videos)
    pending: list[tuple[int, VideoRow]] = []
    status_lock = threading.Lock()

    def emit(message: str) -> None:
        if on_status is None:
            return
        with status_lock:
            on_status(message)

    try:
        for index, video in enumerate(videos, start=1):
            if attach_cached_cover(video, cover_dir):
                result.reused += 1
                continue
            pending.append((index, video))

        def download_one(item: tuple[int, VideoRow]) -> tuple[VideoRow, str, str]:
            index, video = item
            emit(f"cover {index}/{total} {video.video_id}")
            cover_url, cover_path = ensure_cover_file(
                video.video_id,
                cover_dir,
                cover_url=video.cover_url,
                delay=delay,
                fetch_url=fetch_url,
                on_status=emit,
                sleeper=sleeper,
            )
            return video, cover_url, cover_path

        if pending:
            worker_count = min(workers, len(pending))
            with ThreadPoolExecutor(max_workers=worker_count) as executor:
                futures = [executor.submit(download_one, item) for item in pending]
                for future in as_completed(futures):
                    video, cover_url, cover_path = future.result()
                    if cover_url:
                        video.cover_url = cover_url
                    if cover_path:
                        video.cover = cover_path
                        result.filled += 1
                    else:
                        result.missing += 1
    finally:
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
    candidates = cover_download_candidates(cover_url)
    if not candidates:
        raise ValueError("Cover URL is empty")
    dest.parent.mkdir(parents=True, exist_ok=True)
    last_error: RuntimeError | None = None
    for index, url in enumerate(candidates):
        try:
            body = _request_bytes(
                url,
                label=f"cover {dest.stem}",
                headers=image_headers("https://www.bilibili.com/"),
                on_status=on_status,
                sleeper=sleeper,
            )
        except RuntimeError as exc:
            last_error = exc
            if index == len(candidates) - 1:
                raise
            continue
        dest.write_bytes(body)
        return dest
    raise last_error or RuntimeError(f"Cover download failed for {cover_url}")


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


def _read_response_bytes(request: Request, timeout: float) -> bytes:
    """Read one HTTP response body, reusing a keep-alive connection."""
    return _CONNECTION_POOL.read(request, timeout)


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
            body = _read_response_bytes(request, timeout=20)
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
