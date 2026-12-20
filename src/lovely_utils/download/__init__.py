"""Download videos from supported platforms."""

from .dispatcher import download_video, resolve_downloader
from .models import DownloadRequest, DownloadResult

__all__ = [
    "DownloadRequest",
    "DownloadResult",
    "download_video",
    "resolve_downloader",
]
