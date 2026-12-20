"""Platform downloader protocol."""

from collections.abc import Callable
from typing import Protocol

from .models import DownloadRequest, DownloadResult

ProgressCallback = Callable[[str], None]


class BaseDownloader(Protocol):
    """Download media for one platform."""

    platform: str

    def supports(self, url: str) -> bool:
        """Return True when this downloader can handle ``url``."""

    def download(
        self,
        request: DownloadRequest,
        on_progress: ProgressCallback | None = None,
    ) -> DownloadResult:
        """Download one URL described by ``request``."""
