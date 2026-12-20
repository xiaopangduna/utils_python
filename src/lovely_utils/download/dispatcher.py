"""Select a platform downloader from a URL and run the download."""

from pathlib import Path

from .base import BaseDownloader, ProgressCallback
from .bilibili import BilibiliDownloader
from .bilibili.login import ensure_bilibili_login
from .bilibili.urls import is_bilibili_url
from .models import QUALITIES, DownloadRequest, DownloadResult, Quality

_DOWNLOADERS: tuple[BaseDownloader, ...] = (BilibiliDownloader(),)


def resolve_downloader(url: str) -> BaseDownloader:
    """Return the downloader that supports ``url``.

    Raises:
        ValueError: ``url`` is empty or no platform adapter supports it.
    """
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("URL is empty")
    for downloader in _DOWNLOADERS:
        if downloader.supports(cleaned):
            return downloader
    raise ValueError(f"Unsupported URL: {cleaned}")


def download_video(
    url: str,
    save_dir: str | Path,
    quality: Quality = "best",
    cookies: str | Path | None = None,
    login: bool = False,
    on_progress: ProgressCallback | None = None,
    on_status: ProgressCallback | None = None,
) -> DownloadResult:
    """Download one video URL into ``save_dir``.

    Args:
        url: Video page URL.
        save_dir: Directory that receives the downloaded file.
        quality: ``best``, ``4k``, ``1080p``, ``720p``, or ``480p``.
        cookies: Optional Netscape cookies file for a logged-in session.
        login: When True, use the Bilibili login path and QR-login if needed.
        on_progress: Optional callback that receives a short status string.
        on_status: Optional callback for login progress messages.

    Returns:
        Path and metadata of the downloaded file.

    Raises:
        ValueError: The URL is unsupported, ``quality`` is unknown, or login
            was requested for a platform that does not support it.
        FileNotFoundError: ``cookies`` was given but the file is missing.
        RuntimeError: Login failed, or the platform download failed.
    """
    if quality not in QUALITIES:
        allowed = ", ".join(QUALITIES)
        raise ValueError(f"quality must be one of {allowed}, got {quality}")

    cookies_path = Path(cookies) if cookies is not None else None
    if login:
        if not is_bilibili_url(url):
            raise ValueError(
                f"Login download is only supported for Bilibili URLs: {url}"
            )
        cookies_path = ensure_bilibili_login(cookies_path, on_status=on_status)

    request = DownloadRequest(
        url=url,
        save_dir=Path(save_dir),
        quality=quality,
        cookies=cookies_path,
    )
    downloader = resolve_downloader(request.url)
    return downloader.download(request, on_progress=on_progress)
