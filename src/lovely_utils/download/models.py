"""Shared request and result types for media downloads."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

Quality = Literal["best", "4k", "1080p", "720p", "480p"]
QUALITIES: tuple[Quality, ...] = ("best", "4k", "1080p", "720p", "480p")


@dataclass(frozen=True)
class DownloadRequest:
    """One media download requested by CLI or Python callers."""

    url: str
    save_dir: Path
    quality: Quality = "best"
    cookies: Path | None = None


@dataclass(frozen=True)
class DownloadResult:
    """File written by one successful download."""

    url: str
    platform: str
    path: Path
    title: str
    video_id: str
