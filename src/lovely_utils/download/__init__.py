"""Download videos from supported platforms."""

from .bilibili.login import ensure_bilibili_login
from .collect import collect_videos
from .dispatcher import download_video, resolve_downloader
from .models import DownloadRequest, DownloadResult
from .video_download import download_task_videos

__all__ = [
    "DownloadRequest",
    "DownloadResult",
    "collect_videos",
    "download_task_videos",
    "download_video",
    "ensure_bilibili_login",
    "resolve_downloader",
]
