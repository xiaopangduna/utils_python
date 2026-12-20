"""Download Bilibili videos through yt-dlp."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError, ExtractorError

from ..base import ProgressCallback
from ..models import QUALITIES, DownloadRequest, DownloadResult, Quality
from .urls import is_bilibili_url

COOKIES_ENV = "LOVELY_UTILS_BILIBILI_COOKIES"

# Prefer separate video+audio streams, then fall back to a combined file.
_QUALITY_FORMATS: dict[Quality, str] = {
    "best": "bv*+ba/b",
    "1080p": "bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b",
    "720p": "bv*[height<=720]+ba/b[height<=720]/bv*+ba/b",
    "480p": "bv*[height<=480]+ba/b[height<=480]/bv*+ba/b",
}


def resolve_cookies_path(cookies: Path | None) -> Path | None:
    """Return an explicit cookies path, or the environment fallback."""
    if cookies is not None:
        return cookies.expanduser()
    env_value = os.environ.get(COOKIES_ENV)
    if not env_value:
        return None
    return Path(env_value).expanduser()


def format_for_quality(quality: str) -> str:
    """Map a CLI quality name onto a yt-dlp format selector."""
    if quality not in _QUALITY_FORMATS:
        allowed = ", ".join(QUALITIES)
        raise ValueError(f"quality must be one of {allowed}, got {quality}")
    return _QUALITY_FORMATS[quality]  # type: ignore[index]


def _require_ffmpeg() -> None:
    if shutil.which("ffmpeg") is None:
        raise RuntimeError("ffmpeg must be installed and on PATH")


def _require_cookies_file(cookies: Path | None) -> Path | None:
    if cookies is None:
        return None
    if not cookies.is_file():
        raise FileNotFoundError(f"Cookies file does not exist: {cookies}")
    return cookies


def _output_path(info: dict) -> Path:
    requested = info.get("requested_downloads") or []
    if requested:
        filepath = requested[0].get("filepath") or requested[0].get("_filename")
        if filepath:
            return Path(filepath)
    filepath = info.get("filepath") or info.get("_filename")
    if filepath:
        return Path(filepath)
    raise RuntimeError("yt-dlp finished without reporting an output file")


def _progress_text(status: dict) -> str | None:
    state = status.get("status")
    if state == "downloading":
        percent = status.get("_percent_str", "").strip()
        speed = status.get("_speed_str", "").strip()
        eta = status.get("_eta_str", "").strip()
        parts = [part for part in (percent, speed, f"ETA {eta}" if eta else "") if part]
        return " ".join(parts) or "downloading"
    if state == "finished":
        return "merging"
    return None


class BilibiliDownloader:
    """Download one Bilibili video URL."""

    platform = "bilibili"

    def supports(self, url: str) -> bool:
        return is_bilibili_url(url)

    def download(
        self,
        request: DownloadRequest,
        on_progress: ProgressCallback | None = None,
    ) -> DownloadResult:
        """Download ``request.url`` into ``request.save_dir``.

        Raises:
            ValueError: The URL is not a Bilibili link, or quality is unknown.
            FileNotFoundError: A cookies path was given but the file is missing.
            RuntimeError: ffmpeg is missing, or yt-dlp failed to download.
        """
        url = request.url.strip()
        if not self.supports(url):
            raise ValueError(f"Not a Bilibili URL: {url}")
        _require_ffmpeg()
        cookies = _require_cookies_file(resolve_cookies_path(request.cookies))
        save_dir = request.save_dir.expanduser()
        save_dir.mkdir(parents=True, exist_ok=True)

        def progress_hook(status: dict) -> None:
            if on_progress is None:
                return
            text = _progress_text(status)
            if text:
                on_progress(text)

        options: dict = {
            "format": format_for_quality(request.quality),
            "outtmpl": str(save_dir / "%(title)s [%(id)s].%(ext)s"),
            "merge_output_format": "mp4",
            "noplaylist": True,
            "noprogress": True,
            "quiet": True,
            "no_warnings": True,
            "progress_hooks": [progress_hook],
            "overwrites": True,
        }
        if cookies is not None:
            options["cookiefile"] = str(cookies)

        try:
            with YoutubeDL(options) as ydl:
                info = ydl.extract_info(url, download=True)
        except (DownloadError, ExtractorError, OSError) as exc:
            raise RuntimeError(
                f"Failed to download {url} from {self.platform}: {exc}"
            ) from exc

        if not info:
            raise RuntimeError(f"Failed to download {url} from {self.platform}: empty metadata")
        if info.get("_type") == "playlist":
            entries = [entry for entry in info.get("entries") or [] if entry]
            if not entries:
                raise RuntimeError(
                    f"Failed to download {url} from {self.platform}: empty playlist"
                )
            info = entries[0]

        path = _output_path(info)
        if not path.is_file():
            raise RuntimeError(
                f"Failed to download {url} from {self.platform}: missing file {path}"
            )
        return DownloadResult(
            url=url,
            platform=self.platform,
            path=path,
            title=str(info.get("title") or path.stem),
            video_id=str(info.get("id") or ""),
        )
