"""Download videos from supported platforms."""

from .bilibili.login import ensure_bilibili_login
from .dispatcher import download_video, resolve_downloader
from .inputs import collect_download_urls
from .models import DownloadRequest, DownloadResult

__all__ = [
    "DownloadRequest",
    "DownloadResult",
    "collect_download_urls",
    "download_video",
    "ensure_bilibili_login",
    "resolve_downloader",
]
