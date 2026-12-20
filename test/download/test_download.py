from pathlib import Path

import pytest
from typer.testing import CliRunner

from lovely_utils.cli import app
from lovely_utils.download.bilibili.downloader import format_for_quality
from lovely_utils.download.bilibili.urls import bilibili_page_index, is_bilibili_url
from lovely_utils.download.dispatcher import download_video, resolve_downloader
from lovely_utils.download.inputs import collect_download_urls, read_url_file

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
    assert "height<=2160" in format_for_quality("4k")
    assert "height<=720" in format_for_quality("720p")


def test_download_video_rejects_unknown_quality(tmp_path: Path):
    with pytest.raises(ValueError, match="quality must be one of"):
        download_video(
            "https://www.bilibili.com/video/BV1v841147Cb",
            tmp_path,
            quality="8k",  # type: ignore[arg-type]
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
            "8k",
        ],
    )
    assert result.exit_code == 1
    assert "quality must be one of" in result.stdout


def test_download_video_uses_bilibili_adapter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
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


def test_save_and_detect_login_cookies(tmp_path: Path):
    from http.cookiejar import Cookie

    from lovely_utils.download.bilibili.cookies import (
        cookies_look_logged_in,
        save_netscape_cookies,
    )

    cookies_path = tmp_path / "bilibili-cookies.txt"
    cookies = [
        Cookie(
            version=0,
            name=name,
            value="dummy",
            port=None,
            port_specified=False,
            domain=".bilibili.com",
            domain_specified=True,
            domain_initial_dot=True,
            path="/",
            path_specified=True,
            secure=True,
            expires=None,
            discard=False,
            comment=None,
            comment_url=None,
            rest={},
        )
        for name in ("SESSDATA", "DedeUserID")
    ]
    save_netscape_cookies(cookies, cookies_path)
    assert cookies_look_logged_in(cookies_path)
    assert oct(cookies_path.stat().st_mode & 0o777) == "0o600"


def test_download_video_login_path_uses_saved_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    saved = tmp_path / "clip.mp4"
    saved.write_bytes(b"fake")
    cookies_path = tmp_path / "session.txt"
    cookies_path.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    seen: dict[str, Path | None] = {}

    class FakeDownloader:
        platform = "bilibili"

        def supports(self, url: str) -> bool:
            return True

        def download(self, request, on_progress=None):
            from lovely_utils.download.models import DownloadResult

            seen["cookies"] = request.cookies
            return DownloadResult(
                url=request.url,
                platform=self.platform,
                path=saved,
                title="clip",
                video_id="BV1v841147Cb",
            )

    monkeypatch.setattr(
        "lovely_utils.download.dispatcher.ensure_bilibili_login",
        lambda cookies_path_arg, on_status=None: cookies_path,
    )
    monkeypatch.setattr(
        "lovely_utils.download.dispatcher.resolve_downloader",
        lambda url: FakeDownloader(),
    )
    result = download_video(
        "https://www.bilibili.com/video/BV1v841147Cb",
        tmp_path,
        login=True,
    )
    assert result.path == saved
    assert seen["cookies"] == cookies_path


def test_download_cli_exposes_login_option():
    result = runner.invoke(app, ["download", "video", "--help"])
    assert result.exit_code == 0
    assert "--login" in result.stdout
    assert "--no-login" in result.stdout
    assert "--url-file" in result.stdout


def test_read_url_file_skips_comments_and_blank_lines(tmp_path: Path):
    url_file = tmp_path / "urls.txt"
    url_file.write_text(
        "\n".join(
            [
                "# playlist",
                "",
                "  https://www.bilibili.com/video/BV1v841147Cb  ",
                "https://www.bilibili.com/video/BVxxxx",
                "# trailing comment",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    assert read_url_file(url_file) == [
        "https://www.bilibili.com/video/BV1v841147Cb",
        "https://www.bilibili.com/video/BVxxxx",
    ]


def test_collect_download_urls_merges_and_deduplicates(tmp_path: Path):
    url_file = tmp_path / "urls.txt"
    url_file.write_text(
        "https://www.bilibili.com/video/BVxxxx\n"
        "https://www.bilibili.com/video/BV1v841147Cb\n",
        encoding="utf-8",
    )
    urls = collect_download_urls(
        [
            "https://www.bilibili.com/video/BV1v841147Cb",
            "https://www.bilibili.com/video/BV1v841147Cb",
        ],
        [url_file],
    )
    assert urls == [
        "https://www.bilibili.com/video/BV1v841147Cb",
        "https://www.bilibili.com/video/BVxxxx",
    ]


def test_collect_download_urls_requires_at_least_one_url():
    with pytest.raises(FileNotFoundError, match="No download URLs found"):
        collect_download_urls([], [])


def test_download_cli_reads_url_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    saved = tmp_path / "clip.mp4"
    saved.write_bytes(b"fake")
    url_file = tmp_path / "urls.txt"
    url_file.write_text(
        "# two videos\n"
        "https://www.bilibili.com/video/BV1v841147Cb\n"
        "https://www.bilibili.com/video/BVxxxx\n",
        encoding="utf-8",
    )
    downloaded: list[str] = []

    def fake_download(
        url,
        save_dir,
        quality="best",
        cookies=None,
        login=False,
        on_progress=None,
        on_status=None,
    ):
        from lovely_utils.download.models import DownloadResult

        downloaded.append(url)
        return DownloadResult(
            url=url,
            platform="bilibili",
            path=saved,
            title="clip",
            video_id="BV1v841147Cb",
        )

    monkeypatch.setattr("lovely_utils.download.cli.download_video", fake_download)
    result = runner.invoke(
        app,
        [
            "download",
            "video",
            "--url-file",
            str(url_file),
            "--save-dir",
            str(tmp_path / "out"),
            "--download-delay",
            "0",
        ],
    )
    assert result.exit_code == 0
    assert downloaded == [
        "https://www.bilibili.com/video/BV1v841147Cb",
        "https://www.bilibili.com/video/BVxxxx",
    ]
    assert "done: 2 succeeded, 0 failed" in result.stdout


def test_download_cli_requires_url_or_url_file(tmp_path: Path):
    result = runner.invoke(
        app,
        ["download", "video", "--save-dir", str(tmp_path)],
    )
    assert result.exit_code == 1
    assert "No download URLs found" in result.stdout
