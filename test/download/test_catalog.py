from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from lovely_utils.cli import app
from lovely_utils.download.bilibili.search import parse_search_hit
from lovely_utils.download.catalog import (
    KEEP_NO,
    KEEP_YES,
    SEARCH_DONE,
    SEARCH_PARTIAL,
    SEARCH_TRUNCATED,
    STATUS_DOWNLOADED,
    STATUS_SKIPPED,
    SearchDayResult,
    SearchHit,
    day_bounds,
    merge_keywords,
    parse_iso_date,
)
from lovely_utils.download.collect import collect_videos
from lovely_utils.download.models import DownloadResult
from lovely_utils.download.table_download import download_from_table
from lovely_utils.download.workbook import load_catalog, save_catalog

runner = CliRunner()


def _hit(video_id: str, title: str = "clip") -> SearchHit:
    return SearchHit(
        platform="bilibili",
        video_id=video_id,
        url=f"https://www.bilibili.com/video/{video_id}",
        title=title,
        author="up",
        tags="婴儿,日常",
        pubdate="2026-10-15 12:00:00",
        duration="1:23",
        play="10",
        cover_url="https://i0.hdslb.com/bfs/archive/cover.jpg",
    )


COLLECT_TEST_KWARGS = {
    "search_delay": 0,
    "keyword_delay": 0,
    "cover_delay": 0,
    "download_covers": False,
}


class FakeSearcher:
    platform = "bilibili"

    def __init__(self, mapping: dict[tuple[str, str], SearchDayResult]):
        self.mapping = mapping
        self.calls: list[tuple[str, str]] = []

    def search_day(self, keyword: str, day: date) -> SearchDayResult:
        key = (keyword, day.isoformat())
        self.calls.append(key)
        return self.mapping[key]


def test_merge_keywords_keeps_first_copy():
    assert merge_keywords("婴儿,宝宝", "宝宝,新生儿") == "婴儿,宝宝,新生儿"


def test_parse_iso_date_rejects_invalid_value():
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        parse_iso_date("2026/10/01")


def test_parse_search_hit_strips_highlight_and_filters_day():
    begin, end = day_bounds(date(2026, 10, 15))
    hit = parse_search_hit(
        {
            "bvid": "BV1xx",
            "title": '可爱<em class="keyword">婴儿</em>',
            "author": "妈妈",
            "tag": "婴儿,日常",
            "pubdate": begin + 10,
            "duration": "2:03",
            "play": 12,
            "pic": "//i0.hdslb.com/bfs/archive/cover.jpg",
        },
        begin,
        end,
    )
    assert hit is not None
    assert hit.title == "可爱婴儿"
    assert hit.url == "https://www.bilibili.com/video/BV1xx"
    assert hit.cover_url == "https://i0.hdslb.com/bfs/archive/cover.jpg"

    outside = parse_search_hit(
        {
            "bvid": "BV1yy",
            "title": "old",
            "pubdate": begin - 1,
        },
        begin,
        end,
    )
    assert outside is None


def test_workbook_roundtrip_preserves_review_fields(tmp_path: Path):
    from lovely_utils.download.catalog import SearchRow, VideoRow

    task = tmp_path / "婴儿.xlsx"
    videos = [
        VideoRow(
            platform="bilibili",
            video_id="BV1xx",
            url="https://www.bilibili.com/video/BV1xx",
            title="clip",
            author="up",
            tags="婴儿",
            keywords="婴儿",
            pubdate="2026-10-15 12:00:00",
            duration="1:00",
            play="8",
            relevance="4",
            keep=KEEP_YES,
            note="ok",
        )
    ]
    searches = [
        SearchRow(
            platform="bilibili",
            keyword="婴儿",
            date_from="2026-10-15",
            date_to="2026-10-15",
            status=SEARCH_DONE,
            hit_count="1",
            new_count="1",
        )
    ]
    save_catalog(task, videos, searches)
    loaded_videos, loaded_searches = load_catalog(task)
    assert loaded_videos[0].relevance == "4"
    assert loaded_videos[0].keep == KEEP_YES
    assert loaded_videos[0].note == "ok"
    assert loaded_videos[0].url == "https://www.bilibili.com/video/BV1xx"
    assert loaded_searches[0].status == SEARCH_DONE

    from openpyxl import load_workbook

    workbook = load_workbook(task)
    headers = [cell.value for cell in workbook["videos"][1]]
    assert headers[:7] == [
        "platform",
        "video_id",
        "url",
        "cover",
        "relevance",
        "keep",
        "status",
    ]
    url_cell = workbook["videos"]["C2"]
    assert url_cell.hyperlink is not None
    assert url_cell.hyperlink.target == "https://www.bilibili.com/video/BV1xx"
    assert workbook["videos"]["E2"].value == 4
    workbook.close()


def test_load_catalog_accepts_workbook_without_relevance(tmp_path: Path):
    from openpyxl import Workbook

    task = tmp_path / "旧表.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "videos"
    sheet.append(
        [
            "platform",
            "video_id",
            "url",
            "title",
            "author",
            "tags",
            "keywords",
            "pubdate",
            "duration",
            "play",
            "keep",
            "status",
            "path",
            "error",
            "first_seen_at",
            "downloaded_at",
            "note",
        ]
    )
    sheet.append(
        [
            "bilibili",
            "BV1old",
            "https://www.bilibili.com/video/BV1old",
            "old clip",
            "up",
            "婴儿",
            "婴儿",
            "2026-10-15 12:00:00",
            "1:00",
            "8",
            "yes",
            "pending",
            "",
            "",
            "",
            "",
            "legacy",
        ]
    )
    workbook.save(task)
    workbook.close()

    videos, searches = load_catalog(task)
    assert searches == []
    assert videos[0].video_id == "BV1old"
    assert videos[0].relevance == ""
    assert videos[0].keep == KEEP_YES
    assert videos[0].note == "legacy"


def test_collect_writes_daily_rows_and_deduplicates(tmp_path: Path):
    task = tmp_path / "婴儿.xlsx"
    searcher = FakeSearcher(
        {
            ("婴儿", "2026-10-15"): SearchDayResult(
                hits=[_hit("BV1aa"), _hit("BV1bb")]
            ),
            ("宝宝", "2026-10-15"): SearchDayResult(hits=[_hit("BV1aa", "same")]),
        }
    )
    result = collect_videos(
        task,
        ["婴儿", "宝宝"],
        date(2026, 10, 15),
        date(2026, 10, 15),
        searcher,
        today=date(2026, 10, 16),
        **COLLECT_TEST_KWARGS,
    )
    videos, searches = load_catalog(task)
    assert result.new_videos == 2
    assert len(videos) == 2
    shared = next(row for row in videos if row.video_id == "BV1aa")
    assert shared.keywords == "婴儿,宝宝"
    assert shared.keep == "pending"
    assert [row.keyword for row in searches] == ["婴儿", "宝宝"]
    assert all(row.status == SEARCH_DONE for row in searches)


def test_collect_skips_done_search_and_keeps_review(tmp_path: Path):
    task = tmp_path / "婴儿.xlsx"
    first = FakeSearcher(
        {("婴儿", "2026-10-15"): SearchDayResult(hits=[_hit("BV1aa")])}
    )
    collect_videos(
        task,
        ["婴儿"],
        date(2026, 10, 15),
        date(2026, 10, 15),
        first,
        today=date(2026, 10, 16),
        **COLLECT_TEST_KWARGS,
    )
    videos, searches = load_catalog(task)
    videos[0].relevance = "5"
    videos[0].keep = KEEP_YES
    videos[0].note = "keep this"
    save_catalog(task, videos, searches)

    second = FakeSearcher(
        {("婴儿", "2026-10-15"): SearchDayResult(hits=[_hit("BV1zz")])}
    )
    result = collect_videos(
        task,
        ["婴儿"],
        date(2026, 10, 15),
        date(2026, 10, 15),
        second,
        today=date(2026, 10, 16),
        **COLLECT_TEST_KWARGS,
    )
    loaded, _ = load_catalog(task)
    assert result.skipped == 1
    assert second.calls == []
    assert loaded[0].video_id == "BV1aa"
    assert loaded[0].relevance == "5"
    assert loaded[0].keep == KEEP_YES
    assert loaded[0].note == "keep this"


def test_collect_marks_today_partial_and_retries(tmp_path: Path):
    task = tmp_path / "婴儿.xlsx"
    first = FakeSearcher(
        {("婴儿", "2026-10-16"): SearchDayResult(hits=[_hit("BV1aa")])}
    )
    collect_videos(
        task,
        ["婴儿"],
        date(2026, 10, 16),
        date(2026, 10, 16),
        first,
        today=date(2026, 10, 16),
        **COLLECT_TEST_KWARGS,
    )
    _, searches = load_catalog(task)
    assert searches[0].status == SEARCH_PARTIAL

    second = FakeSearcher(
        {("婴儿", "2026-10-16"): SearchDayResult(hits=[_hit("BV1aa"), _hit("BV1bb")])}
    )
    result = collect_videos(
        task,
        ["婴儿"],
        date(2026, 10, 16),
        date(2026, 10, 16),
        second,
        today=date(2026, 10, 16),
        **COLLECT_TEST_KWARGS,
    )
    videos, searches = load_catalog(task)
    assert result.skipped == 0
    assert result.new_videos == 1
    assert len(videos) == 2
    assert searches[0].status == SEARCH_PARTIAL


def test_collect_marks_truncated_day(tmp_path: Path):
    task = tmp_path / "婴儿.xlsx"
    searcher = FakeSearcher(
        {
            ("婴儿", "2026-10-15"): SearchDayResult(
                hits=[_hit("BV1aa")],
                truncated=True,
            )
        }
    )
    result = collect_videos(
        task,
        ["婴儿"],
        date(2026, 10, 15),
        date(2026, 10, 15),
        searcher,
        today=date(2026, 10, 16),
        **COLLECT_TEST_KWARGS,
    )
    _, searches = load_catalog(task)
    assert result.truncated == 1
    assert searches[0].status == SEARCH_TRUNCATED


def test_download_from_table_only_fetches_keep_yes(tmp_path: Path):
    from lovely_utils.download.catalog import VideoRow

    task = tmp_path / "婴儿.xlsx"
    save_dir = tmp_path / "out"
    saved = tmp_path / "clip.mp4"
    saved.write_bytes(b"fake")
    videos = [
        VideoRow(
            platform="bilibili",
            video_id="BV1yes",
            url="https://www.bilibili.com/video/BV1yes",
            title="yes",
            author="up",
            tags="",
            keywords="婴儿",
            pubdate="2026-10-15 12:00:00",
            duration="1:00",
            play="1",
            keep=KEEP_YES,
        ),
        VideoRow(
            platform="bilibili",
            video_id="BV1no",
            url="https://www.bilibili.com/video/BV1no",
            title="no",
            author="up",
            tags="",
            keywords="婴儿",
            pubdate="2026-10-15 12:00:00",
            duration="1:00",
            play="1",
            keep=KEEP_NO,
        ),
        VideoRow(
            platform="bilibili",
            video_id="BV1wait",
            url="https://www.bilibili.com/video/BV1wait",
            title="wait",
            author="up",
            tags="",
            keywords="婴儿",
            pubdate="2026-10-15 12:00:00",
            duration="1:00",
            play="1",
        ),
    ]
    save_catalog(task, videos, [])
    downloaded: list[str] = []

    def fake_download(
        url, save_dir, quality="best", cookies=None, login=False, on_progress=None
    ):
        downloaded.append(url)
        return DownloadResult(
            url=url,
            platform="bilibili",
            path=saved,
            title="yes",
            video_id="BV1yes",
        )

    result = download_from_table(
        task, save_dir, download=fake_download, download_delay=0
    )
    loaded, _ = load_catalog(task)
    by_id = {row.video_id: row for row in loaded}
    assert downloaded == ["https://www.bilibili.com/video/BV1yes"]
    assert result.succeeded == 1
    assert result.skipped == 1
    assert result.pending_review == 1
    assert by_id["BV1yes"].status == STATUS_DOWNLOADED
    assert by_id["BV1yes"].path == str(saved)
    assert by_id["BV1no"].status == STATUS_SKIPPED
    assert by_id["BV1wait"].keep == "pending"


def test_download_cli_exposes_collect_and_from_table():
    collect_help = runner.invoke(app, ["download", "collect", "--help"])
    table_help = runner.invoke(app, ["download", "from-table", "--help"])
    assert collect_help.exit_code == 0
    assert "--keyword" in collect_help.stdout
    assert "--from" in collect_help.stdout
    assert "--search-delay" in collect_help.stdout
    assert "--cover-delay" in collect_help.stdout
    assert table_help.exit_code == 0
    assert "--task" in table_help.stdout
    assert "--download-delay" in table_help.stdout


def test_collect_cli_writes_workbook(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    task = tmp_path / "婴儿.xlsx"

    class FakeBilibiliSearcher:
        platform = "bilibili"

        def __init__(self, cookies=None, page_delay=0, on_status=None, sleeper=None):
            self.cookies = cookies
            self.page_delay = page_delay
            self.on_status = on_status
            self.sleeper = sleeper

        def search_day(self, keyword: str, day: date) -> SearchDayResult:
            return SearchDayResult(hits=[_hit("BV1aa")])

    monkeypatch.setattr(
        "lovely_utils.download.cli.BilibiliSearcher",
        FakeBilibiliSearcher,
    )
    monkeypatch.setattr(
        "lovely_utils.download.collect.ensure_cover_file",
        lambda *args, **kwargs: ("", ""),
    )
    result = runner.invoke(
        app,
        [
            "download",
            "collect",
            "--task",
            str(task),
            "--keyword",
            "婴儿",
            "--from",
            "2026-10-15",
            "--to",
            "2026-10-15",
            "--search-delay",
            "0",
            "--cover-delay",
            "0",
        ],
    )
    assert result.exit_code == 0, result.stdout
    videos, searches = load_catalog(task)
    assert videos[0].video_id == "BV1aa"
    assert searches[0].keyword == "婴儿"
    assert "Review the videos sheet" in result.stdout


def test_backoff_seconds_caps_at_ten_minutes():
    from lovely_utils.download.pace import backoff_seconds

    assert backoff_seconds(1) == 30
    assert backoff_seconds(2) == 60
    assert backoff_seconds(5) == 600
    assert backoff_seconds(9) == 600


def test_call_with_retry_waits_for_retryable_error():
    from lovely_utils.download.pace import call_with_retry

    attempts = {"count": 0}
    waits: list[float] = []

    def action():
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise RuntimeError("Bilibili search HTTP 412 for url")
        return "ok"

    result = call_with_retry(
        action,
        "demo",
        sleeper=waits.append,
    )
    assert result == "ok"
    assert attempts["count"] == 3
    assert waits[:2] == [30, 60]
    assert waits[-1] == 30


def test_ensure_cover_file_reuses_cache(tmp_path: Path):
    from lovely_utils.download.covers import cover_file_for, ensure_cover_file

    cover_dir = tmp_path / "covers"
    cover_dir.mkdir()
    cached = cover_file_for(cover_dir, "BV1xx")
    cached.write_bytes(b"jpeg")
    url, path = ensure_cover_file(
        "BV1xx",
        cover_dir,
        cover_url="https://example.com/cover.jpg",
        delay=0,
        fetch_url=lambda video_id: (_ for _ in ()).throw(AssertionError(video_id)),
    )
    assert url == "https://example.com/cover.jpg"
    assert path == str(cached)


def test_collect_downloads_cover_and_embeds_image(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from PIL import Image

    from lovely_utils.download.covers import cover_file_for

    task = tmp_path / "婴儿.xlsx"
    cover_dir = tmp_path / "婴儿.covers"

    def fake_ensure(video_id, cover_dir_arg, cover_url="", delay=0, **kwargs):
        path = cover_file_for(cover_dir_arg, video_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (32, 18), color=(20, 80, 160)).save(path, format="JPEG")
        return cover_url, str(path)

    searcher = FakeSearcher(
        {("婴儿", "2026-10-15"): SearchDayResult(hits=[_hit("BV1aa")])}
    )
    monkeypatch.setattr(
        "lovely_utils.download.collect.ensure_cover_file",
        fake_ensure,
    )
    collect_videos(
        task,
        ["婴儿"],
        date(2026, 10, 15),
        date(2026, 10, 15),
        searcher,
        today=date(2026, 10, 16),
        search_delay=0,
        keyword_delay=0,
        cover_delay=0,
        download_covers=True,
    )
    videos, _ = load_catalog(task)
    assert videos[0].cover == str(cover_file_for(cover_dir, "BV1aa"))

    from openpyxl import load_workbook

    workbook = load_workbook(task)
    assert workbook["videos"]["D2"].value == str(cover_file_for(cover_dir, "BV1aa"))
    assert workbook["videos"]._images
    workbook.close()
