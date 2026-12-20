from pathlib import Path

import pytest
from typer.testing import CliRunner

from lovely_utils.cli import app
from lovely_utils.download.bilibili.downloader import format_for_quality
from lovely_utils.download.bilibili.urls import bilibili_page_index, is_bilibili_url
from lovely_utils.download.dispatcher import download_video, resolve_downloader

runner = CliRunner()


@pytest.mark.parametrize(
    "url",
    [
        "https://www.bilibili.com/video/BV1v841147Cb",
        "https://www.bilibili.com/video/BV1v841147Cb?vd_source=abc",
        "https://bilibili.com/video/av170001",
        "https://m.bilibili.com/video/BV1v841147Cb?p=2",
        "https://b23.tv/abcdef",
    ],
)
def test_is_bilibili_url_accepts_known_hosts(url: str):
    assert is_bilibili_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/watch?v=abc",
        "BV1v841147Cb",
        "ftp://www.bilibili.com/video/BV1v841147Cb",
        "",
    ],
)
def test_is_bilibili_url_rejects_other_links(url: str):
    assert not is_bilibili_url(url)


def test_bilibili_page_index_reads_query():
    assert bilibili_page_index("https://www.bilibili.com/video/BV1xx?p=3") == 3
    assert bilibili_page_index("https://www.bilibili.com/video/BV1xx") is None


def test_bilibili_page_index_rejects_invalid_part():
    with pytest.raises(ValueError, match="part index"):
        bilibili_page_index("https://www.bilibili.com/video/BV1xx?p=0")


def test_resolve_downloader_selects_bilibili():
    downloader = resolve_downloader("https://www.bilibili.com/video/BV1v841147Cb")
    assert downloader.platform == "bilibili"


def test_resolve_downloader_rejects_unknown_platform():
    with pytest.raises(ValueError, match="Unsupported URL"):
        resolve_downloader("https://example.com/video/1")


def test_format_for_quality_maps_known_values():
    assert format_for_quality("best") == "bv*+ba/b"
    assert "height<=720" in format_for_quality("720p")


def test_download_video_rejects_unknown_quality(tmp_path: Path):
    with pytest.raises(ValueError, match="quality must be one of"):
        download_video(
            "https://www.bilibili.com/video/BV1v841147Cb",
            tmp_path,
            quality="4k",  # type: ignore[arg-type]
        )


def test_download_cli_rejects_unknown_quality(tmp_path: Path):
    result = runner.invoke(
        app,
        [
            "download",
            "video",
            "--url",
            "https://www.bilibili.com/video/BV1v841147Cb",
            "--save-dir",
            str(tmp_path),
            "--quality",
            "4k",
        ],
    )
    assert result.exit_code == 1
    assert "quality must be one of" in result.stdout


def test_download_video_uses_bilibili_adapter(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    saved = tmp_path / "clip.mp4"
    saved.write_bytes(b"fake")

    class FakeDownloader:
        platform = "bilibili"

        def supports(self, url: str) -> bool:
            return True

        def download(self, request, on_progress=None):
            from lovely_utils.download.models import DownloadResult

            if on_progress is not None:
                on_progress("done")
            return DownloadResult(
                url=request.url,
                platform=self.platform,
                path=saved,
                title="clip",
                video_id="BV1v841147Cb",
            )

    monkeypatch.setattr(
        "lovely_utils.download.dispatcher.resolve_downloader",
        lambda url: FakeDownloader(),
    )
    progress: list[str] = []
    result = download_video(
        "https://www.bilibili.com/video/BV1v841147Cb",
        tmp_path,
        on_progress=progress.append,
    )
    assert result.path == saved
    assert progress == ["done"]
