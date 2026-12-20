"""Select a platform downloader from a URL and run the download."""

from pathlib import Path

from .base import BaseDownloader, ProgressCallback
from .bilibili import BilibiliDownloader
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
    on_progress: ProgressCallback | None = None,
) -> DownloadResult:
    """Download one video URL into ``save_dir``.

    Args:
        url: Video page URL.
        save_dir: Directory that receives the downloaded file.
        quality: ``best``, ``1080p``, ``720p``, or ``480p``.
        cookies: Optional Netscape cookies file for a logged-in session.
        on_progress: Optional callback that receives a short status string.

    Returns:
        Path and metadata of the downloaded file.

    Raises:
        ValueError: The URL is unsupported, or ``quality`` is unknown.
        FileNotFoundError: ``cookies`` was given but the file is missing.
        RuntimeError: The platform download failed.
    """
    if quality not in QUALITIES:
        allowed = ", ".join(QUALITIES)
        raise ValueError(f"quality must be one of {allowed}, got {quality}")
    request = DownloadRequest(
        url=url,
        save_dir=Path(save_dir),
        quality=quality,
        cookies=Path(cookies) if cookies is not None else None,
    )
    downloader = resolve_downloader(request.url)
    return downloader.download(request, on_progress=on_progress)
