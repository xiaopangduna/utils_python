"""Download videos from supported platforms."""

from .bilibili.login import ensure_bilibili_login
from .collect import collect_videos
from .dispatcher import download_video, resolve_downloader
from .inputs import collect_download_urls
from .models import DownloadRequest, DownloadResult
from .table_download import download_from_table

__all__ = [
    "DownloadRequest",
    "DownloadResult",
    "collect_download_urls",
    "collect_videos",
    "download_from_table",
    "download_video",
    "ensure_bilibili_login",
    "resolve_downloader",
]
