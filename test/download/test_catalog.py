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
    SearchHit,
    SearchRangeResult,
    collapse_daily_searches,
    day_bounds,
    iter_month_windows,
    merge_keywords,
    parse_iso_date,
    split_range,
)
from lovely_utils.download.collect import collect_videos
from lovely_utils.download.models import DownloadResult
from lovely_utils.download.store import load_catalog, save_catalog
from lovely_utils.download.table_download import download_from_table
from lovely_utils.download.workbook import load_catalog as load_workbook_catalog
from lovely_utils.download.workbook import save_catalog as save_workbook_catalog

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
}


class FakeSearcher:
    platform = "bilibili"

    def __init__(
        self,
        mapping: dict[tuple[str, ...], SearchRangeResult],
    ):
        self.mapping = mapping
        self.calls: list[tuple[str, str, str]] = []
        self.probes: list[tuple[str, str, str]] = []

    def probe_range(
        self, keyword: str, date_from: date, date_to: date
    ) -> SearchRangeResult:
        result = self._lookup(keyword, date_from, date_to)
        self.probes.append((keyword, date_from.isoformat(), date_to.isoformat()))
        return SearchRangeResult(
            hits=[],
            truncated=result.truncated,
            overflow=result.overflow,
            num_results=result.num_results or len(result.hits),
        )

    def search_range(
        self, keyword: str, date_from: date, date_to: date
    ) -> SearchRangeResult:
        key = (keyword, date_from.isoformat(), date_to.isoformat())
        self.calls.append(key)
        result = self._lookup(keyword, date_from, date_to)
        if result.num_results:
            return result
        return SearchRangeResult(
            hits=result.hits,
            truncated=result.truncated,
            overflow=result.overflow,
            num_results=len(result.hits),
        )

    def _lookup(
        self, keyword: str, date_from: date, date_to: date
    ) -> SearchRangeResult:
        key = (keyword, date_from.isoformat(), date_to.isoformat())
        if key in self.mapping:
            return self.mapping[key]
        day_key = (keyword, date_from.isoformat())
        if date_from == date_to and day_key in self.mapping:
            return self.mapping[day_key]
        raise KeyError(key)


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
    save_workbook_catalog(task, videos, searches)
    loaded_videos, loaded_searches = load_workbook_catalog(task)
    assert loaded_videos[0].relevance == "4"
    assert loaded_videos[0].keep == KEEP_YES
    assert loaded_videos[0].note == "ok"
    assert loaded_videos[0].url == "https://www.bilibili.com/video/BV1xx"
    assert loaded_searches[0].status == SEARCH_DONE
    assert not (tmp_path / ".婴儿.saving.xlsx").exists()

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


def test_load_catalog_rejects_truncated_workbook(tmp_path: Path):
    from zipfile import ZipFile

    task = tmp_path / "婴儿.xlsx"
    with ZipFile(task, "w") as archive:
        archive.writestr("xl/worksheets/sheet1.xml", "<worksheet />")
    try:
        load_workbook_catalog(task)
    except ValueError as exc:
        assert "unreadable" in str(exc)
    else:
        raise AssertionError("truncated workbook should be rejected")


def test_month_windows_and_split_range():
    windows = iter_month_windows(date(2026, 1, 15), date(2026, 3, 2))
    assert windows == [
        (date(2026, 1, 15), date(2026, 1, 31)),
        (date(2026, 2, 1), date(2026, 2, 28)),
        (date(2026, 3, 1), date(2026, 3, 2)),
    ]
    left, right = split_range(date(2026, 5, 1), date(2026, 5, 31))
    assert left == (date(2026, 5, 1), date(2026, 5, 15))
    assert right == (date(2026, 5, 16), date(2026, 5, 31))


def test_subtract_ranges_returns_uncovered_gaps():
    from lovely_utils.download.catalog import subtract_ranges

    gaps = subtract_ranges(
        date(2026, 6, 3),
        date(2026, 6, 20),
        [(date(2026, 6, 1), date(2026, 6, 18))],
    )
    assert gaps == [(date(2026, 6, 19), date(2026, 6, 20))]


def test_collapse_daily_searches_merges_month_windows():
    from lovely_utils.download.catalog import SearchRow

    searches = [
        SearchRow(
            platform="bilibili",
            keyword="婴儿",
            date_from="2026-01-30",
            date_to="2026-01-30",
            status=SEARCH_DONE,
            hit_count="2",
            new_count="2",
        ),
        SearchRow(
            platform="bilibili",
            keyword="婴儿",
            date_from="2026-01-31",
            date_to="2026-01-31",
            status=SEARCH_DONE,
            hit_count="3",
            new_count="1",
        ),
        SearchRow(
            platform="bilibili",
            keyword="婴儿",
            date_from="2026-02-01",
            date_to="2026-02-01",
            status=SEARCH_DONE,
            hit_count="4",
            new_count="4",
        ),
    ]
    collapsed = collapse_daily_searches(searches)
    assert [(row.date_from, row.date_to, row.hit_count) for row in collapsed] == [
        ("2026-01-30", "2026-01-31", "5"),
        ("2026-02-01", "2026-02-01", "4"),
    ]


def test_collect_writes_daily_rows_and_deduplicates(tmp_path: Path):
    task = tmp_path / "婴儿.xlsx"
    searcher = FakeSearcher(
        {
            ("婴儿", "2026-10-15"): SearchRangeResult(
                hits=[_hit("BV1aa"), _hit("BV1bb")]
            ),
            ("宝宝", "2026-10-15"): SearchRangeResult(hits=[_hit("BV1aa", "same")]),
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
        {("婴儿", "2026-10-15"): SearchRangeResult(hits=[_hit("BV1aa")])}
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
        {("婴儿", "2026-10-15"): SearchRangeResult(hits=[_hit("BV1aa")])}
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
    assert second.probes == [("婴儿", "2026-10-15", "2026-10-15")]
    assert second.calls == []
    assert loaded[0].video_id == "BV1aa"
    assert loaded[0].relevance == "5"
    assert loaded[0].keep == KEEP_YES
    assert loaded[0].note == "keep this"


def test_collect_researches_when_hit_count_changes(tmp_path: Path):
    from lovely_utils.download.catalog import SEARCH_DONE, SearchRow, VideoRow

    task = tmp_path / "婴儿.xlsx"
    save_catalog(
        task,
        [
            VideoRow(
                platform="bilibili",
                video_id="BV1aa",
                url="https://www.bilibili.com/video/BV1aa",
                title="clip",
                author="up",
                tags="婴儿",
                keywords="婴儿",
                pubdate="2026-10-15 12:00:00",
                duration="1:00",
                play="8",
            )
        ],
        [
            SearchRow(
                platform="bilibili",
                keyword="婴儿",
                date_from="2026-10-15",
                date_to="2026-10-15",
                status=SEARCH_DONE,
                hit_count="1",
                new_count="1",
            )
        ],
    )
    searcher = FakeSearcher(
        {("婴儿", "2026-10-15"): SearchRangeResult(hits=[_hit("BV1aa"), _hit("BV1bb")])}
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
    videos, searches = load_catalog(task)
    assert result.skipped == 0
    assert result.new_videos == 1
    assert {row.video_id for row in videos} == {"BV1aa", "BV1bb"}
    assert searches[0].status == SEARCH_DONE
    assert searches[0].hit_count == "2"


def test_collect_fills_only_uncovered_gap(tmp_path: Path):
    from lovely_utils.download.catalog import SEARCH_DONE, SearchRow, VideoRow

    task = tmp_path / "婴儿.xlsx"
    save_catalog(
        task,
        [
            VideoRow(
                platform="bilibili",
                video_id="BV1aa",
                url="https://www.bilibili.com/video/BV1aa",
                title="clip",
                author="up",
                tags="婴儿",
                keywords="婴儿",
                pubdate="2026-06-10 12:00:00",
                duration="1:00",
                play="8",
            )
        ],
        [
            SearchRow(
                platform="bilibili",
                keyword="婴儿",
                date_from="2026-06-01",
                date_to="2026-06-18",
                status=SEARCH_DONE,
                hit_count="2",
                new_count="2",
            )
        ],
    )
    searcher = FakeSearcher(
        {
            ("婴儿", "2026-06-01", "2026-06-18"): SearchRangeResult(
                hits=[_hit("BV1aa"), _hit("BV1bb")],
                num_results=2,
            ),
            ("婴儿", "2026-06-19", "2026-06-20"): SearchRangeResult(
                hits=[_hit("BV1cc")],
                num_results=1,
            ),
        }
    )
    result = collect_videos(
        task,
        ["婴儿"],
        date(2026, 6, 3),
        date(2026, 6, 20),
        searcher,
        today=date(2026, 6, 21),
        **COLLECT_TEST_KWARGS,
    )
    videos, searches = load_catalog(task)
    assert result.skipped == 1
    assert result.new_videos == 1
    assert {row.video_id for row in videos} == {"BV1aa", "BV1cc"}
    assert searcher.probes == [("婴儿", "2026-06-01", "2026-06-18")]
    assert searcher.calls == [("婴儿", "2026-06-19", "2026-06-20")]
    assert [(row.date_from, row.date_to, row.status) for row in searches] == [
        ("2026-06-01", "2026-06-18", SEARCH_DONE),
        ("2026-06-19", "2026-06-20", SEARCH_DONE),
    ]


def test_collect_replaces_overlapping_windows(tmp_path: Path):
    from lovely_utils.download.catalog import SEARCH_DONE, SearchRow

    task = tmp_path / "婴儿.xlsx"
    save_catalog(
        task,
        [],
        [
            SearchRow(
                platform="bilibili",
                keyword="婴儿",
                date_from="2026-06-01",
                date_to="2026-06-18",
                status=SEARCH_DONE,
                hit_count="127",
                new_count="127",
            ),
            SearchRow(
                platform="bilibili",
                keyword="婴儿",
                date_from="2026-06-01",
                date_to="2026-06-30",
                status=SEARCH_DONE,
                hit_count="5",
                new_count="4",
            ),
        ],
    )
    searcher = FakeSearcher(
        {
            ("婴儿", "2026-06-01", "2026-06-18"): SearchRangeResult(
                hits=[_hit("BV1aa")],
                num_results=127,
            ),
            ("婴儿", "2026-06-01", "2026-06-30"): SearchRangeResult(
                hits=[_hit("BV1zz")],
                num_results=80,
            ),
            ("婴儿", "2026-06-19", "2026-06-30"): SearchRangeResult(
                hits=[_hit("BV1bb")],
                num_results=1,
            ),
        }
    )
    result = collect_videos(
        task,
        ["婴儿"],
        date(2026, 6, 1),
        date(2026, 6, 30),
        searcher,
        today=date(2026, 7, 1),
        **COLLECT_TEST_KWARGS,
    )
    _, searches = load_catalog(task)
    assert result.skipped == 1
    assert [(row.date_from, row.date_to, row.hit_count) for row in searches] == [
        ("2026-06-01", "2026-06-18", "127"),
        ("2026-06-19", "2026-06-30", "1"),
    ]


def test_bilibili_searcher_uses_totalrank():
    from lovely_utils.download.bilibili.search import BilibiliSearcher

    assert BilibiliSearcher.order == "totalrank"


def test_browser_headers_look_like_chrome_requests():
    from lovely_utils.download.bilibili.browser import (
        api_headers,
        document_headers,
        image_headers,
    )

    page = document_headers()
    search_page = document_headers("https://www.bilibili.com/")
    api = api_headers("https://search.bilibili.com/")
    image = image_headers()
    assert "Chrome/131" in page["User-Agent"]
    assert page["Accept-Language"].startswith("zh-CN")
    assert page["Sec-Fetch-Dest"] == "document"
    assert page["Sec-Fetch-Site"] == "none"
    assert "Referer" not in page
    assert search_page["Referer"] == "https://www.bilibili.com/"
    assert search_page["Sec-Fetch-Site"] == "same-site"
    assert api["Origin"] == "https://search.bilibili.com"
    assert api["Accept"].startswith("application/json")
    assert api["sec-ch-ua-platform"] == '"Windows"'
    assert image["Sec-Fetch-Dest"] == "image"


def test_collect_marks_today_partial_and_retries(tmp_path: Path):
    task = tmp_path / "婴儿.xlsx"
    first = FakeSearcher(
        {("婴儿", "2026-10-16"): SearchRangeResult(hits=[_hit("BV1aa")])}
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
        {("婴儿", "2026-10-16"): SearchRangeResult(hits=[_hit("BV1aa"), _hit("BV1bb")])}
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
            ("婴儿", "2026-10-15"): SearchRangeResult(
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


def test_collect_searches_one_month_window(tmp_path: Path):
    task = tmp_path / "婴儿.xlsx"
    searcher = FakeSearcher(
        {
            ("婴儿", "2026-10-01", "2026-10-31"): SearchRangeResult(
                hits=[_hit("BV1aa"), _hit("BV1bb")],
                num_results=2,
            )
        }
    )
    result = collect_videos(
        task,
        ["婴儿"],
        date(2026, 10, 1),
        date(2026, 10, 31),
        searcher,
        today=date(2026, 11, 1),
        **COLLECT_TEST_KWARGS,
    )
    _, searches = load_catalog(task)
    assert result.searched == 1
    assert searcher.calls == [("婴儿", "2026-10-01", "2026-10-31")]
    assert searches[0].date_from == "2026-10-01"
    assert searches[0].date_to == "2026-10-31"
    assert searches[0].status == SEARCH_DONE


def test_collect_splits_overflow_window(tmp_path: Path):
    from lovely_utils.download.catalog import SEARCH_SPLIT

    task = tmp_path / "婴儿.xlsx"
    searcher = FakeSearcher(
        {
            ("婴儿", "2026-10-01", "2026-10-31"): SearchRangeResult(
                overflow=True,
                num_results=1200,
            ),
            ("婴儿", "2026-10-01", "2026-10-15"): SearchRangeResult(
                hits=[_hit("BV1aa")],
                num_results=1,
            ),
            ("婴儿", "2026-10-16", "2026-10-31"): SearchRangeResult(
                hits=[_hit("BV1bb")],
                num_results=1,
            ),
        }
    )
    result = collect_videos(
        task,
        ["婴儿"],
        date(2026, 10, 1),
        date(2026, 10, 31),
        searcher,
        today=date(2026, 11, 1),
        **COLLECT_TEST_KWARGS,
    )
    videos, searches = load_catalog(task)
    assert result.split == 1
    assert result.new_videos == 2
    assert len(videos) == 2
    statuses = {(row.date_from, row.date_to): row.status for row in searches}
    assert statuses[("2026-10-01", "2026-10-31")] == SEARCH_SPLIT
    assert statuses[("2026-10-01", "2026-10-15")] == SEARCH_DONE
    assert statuses[("2026-10-16", "2026-10-31")] == SEARCH_DONE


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
    assert "--cover-delay" not in collect_help.stdout
    covers_help = runner.invoke(app, ["download", "covers", "--help"])
    assert covers_help.exit_code == 0
    assert "--task" in covers_help.stdout
    assert "--cover-delay" in covers_help.stdout
    assert "--cover-workers" in covers_help.stdout
    assert "--month" in covers_help.stdout
    assert table_help.exit_code == 0
    assert "--task" in table_help.stdout
    assert "--download-delay" in table_help.stdout
    review_help = runner.invoke(app, ["download", "review", "--help"])
    export_help = runner.invoke(app, ["download", "export", "--help"])
    assert review_help.exit_code == 0
    assert "--task" in review_help.stdout
    assert export_help.exit_code == 0
    assert "--out" in export_help.stdout


def test_collect_cli_writes_workbook(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    task = tmp_path / "婴儿.xlsx"

    class FakeBilibiliSearcher:
        platform = "bilibili"

        def __init__(self, cookies=None, page_delay=0, on_status=None, sleeper=None):
            self.cookies = cookies
            self.page_delay = page_delay
            self.on_status = on_status
            self.sleeper = sleeper

        def probe_range(
            self, keyword: str, date_from: date, date_to: date
        ) -> SearchRangeResult:
            return SearchRangeResult(num_results=1)

        def search_range(
            self, keyword: str, date_from: date, date_to: date
        ) -> SearchRangeResult:
            return SearchRangeResult(hits=[_hit("BV1aa")], num_results=1)

    monkeypatch.setattr(
        "lovely_utils.download.cli.BilibiliSearcher",
        FakeBilibiliSearcher,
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
        ],
    )
    assert result.exit_code == 0, result.stdout
    videos, searches = load_catalog(task)
    assert videos[0].video_id == "BV1aa"
    assert searches[0].keyword == "婴儿"
    assert searches[0].hit_count == "1"
    assert "download review" in result.stdout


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


def test_request_bytes_retries_incomplete_read(monkeypatch: pytest.MonkeyPatch):
    from http.client import IncompleteRead

    from lovely_utils.download.covers import _request_bytes

    attempts = {"count": 0}
    waits: list[float] = []
    statuses: list[str] = []

    def fake_read(request, timeout=20):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise IncompleteRead(b"x" * 1048576, 915748)
        return b"full-cover"

    monkeypatch.setattr(
        "lovely_utils.download.covers._read_response_bytes",
        fake_read,
    )
    body = _request_bytes(
        "https://example.com/cover.jpg",
        "cover BV1xx",
        {},
        statuses.append,
        waits.append,
    )
    assert body == b"full-cover"
    assert attempts["count"] == 2
    assert waits == [2]
    assert any("temporary error" in message for message in statuses)
    assert any("retry cover BV1xx" in message for message in statuses)


def test_cover_download_candidates_prefer_resized_bilibili_url():
    from lovely_utils.download.covers import cover_download_candidates

    original = "https://i0.hdslb.com/bfs/archive/cover.jpg"
    assert cover_download_candidates(original) == [
        f"{original}@320w_180h_1c.jpg",
        original,
    ]
    already_resized = f"{original}@320w_180h_1c.jpg"
    assert cover_download_candidates(already_resized) == [already_resized]
    other = "https://example.com/cover.jpg"
    assert cover_download_candidates(other) == [other]


def test_download_cover_falls_back_to_original_url(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from lovely_utils.download.covers import download_cover

    requested: list[str] = []

    def fake_request(url, label, headers, on_status, sleeper):
        requested.append(url)
        if url.endswith("@320w_180h_1c.jpg"):
            raise RuntimeError(f"Cover HTTP 404 for {url}")
        return b"original-cover"

    monkeypatch.setattr(
        "lovely_utils.download.covers._request_bytes",
        fake_request,
    )
    dest = tmp_path / "BV1xx.jpg"
    download_cover("https://i0.hdslb.com/bfs/archive/cover.jpg", dest)
    assert dest.read_bytes() == b"original-cover"
    assert requested == [
        "https://i0.hdslb.com/bfs/archive/cover.jpg@320w_180h_1c.jpg",
        "https://i0.hdslb.com/bfs/archive/cover.jpg",
    ]


def test_ensure_cover_file_skips_incomplete_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from http.client import IncompleteRead

    from lovely_utils.download.covers import ensure_cover_file

    statuses: list[str] = []

    def fail_download(*args, **kwargs):
        raise IncompleteRead(b"partial", 10)

    monkeypatch.setattr(
        "lovely_utils.download.covers.download_cover",
        fail_download,
    )
    url, path = ensure_cover_file(
        "BV1xx",
        tmp_path / "covers",
        cover_url="https://example.com/cover.jpg",
        delay=0,
        on_status=statuses.append,
        sleeper=lambda seconds: None,
    )
    assert url == "https://example.com/cover.jpg"
    assert path == ""
    assert any("cover BV1xx skipped:" in message for message in statuses)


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


def test_collect_writes_links_without_downloading_covers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    task = tmp_path / "婴儿.xlsx"
    searcher = FakeSearcher(
        {("婴儿", "2026-10-15"): SearchRangeResult(hits=[_hit("BV1aa")])}
    )

    def fail_ensure(*args, **kwargs):
        raise AssertionError("collect should not download covers")

    monkeypatch.setattr(
        "lovely_utils.download.covers.ensure_cover_file",
        fail_ensure,
    )
    collect_videos(
        task,
        ["婴儿"],
        date(2026, 10, 15),
        date(2026, 10, 15),
        searcher,
        today=date(2026, 10, 16),
        **COLLECT_TEST_KWARGS,
    )
    videos, _ = load_catalog(task)
    assert videos[0].video_id == "BV1aa"
    assert videos[0].cover_url == "https://i0.hdslb.com/bfs/archive/cover.jpg"
    assert videos[0].cover == ""


def test_covers_command_downloads_cover_and_embeds_image(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from PIL import Image

    from lovely_utils.download.covers import cover_file_for, fill_task_covers

    task = tmp_path / "婴儿.xlsx"
    cover_dir = tmp_path / "婴儿" / "covers"

    def fake_ensure(video_id, cover_dir_arg, cover_url="", delay=0, **kwargs):
        path = cover_file_for(cover_dir_arg, video_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (32, 18), color=(20, 80, 160)).save(path, format="JPEG")
        return cover_url, str(path)

    searcher = FakeSearcher(
        {("婴儿", "2026-10-15"): SearchRangeResult(hits=[_hit("BV1aa")])}
    )
    collect_videos(
        task,
        ["婴儿"],
        date(2026, 10, 15),
        date(2026, 10, 15),
        searcher,
        today=date(2026, 10, 16),
        **COLLECT_TEST_KWARGS,
    )
    monkeypatch.setattr(
        "lovely_utils.download.covers.ensure_cover_file",
        fake_ensure,
    )
    result = fill_task_covers(task, delay=0, workers=1)
    videos, _ = load_catalog(task)
    assert result.filled == 1
    assert videos[0].cover == str(cover_file_for(cover_dir, "BV1aa"))
    assert cover_file_for(cover_dir, "BV1aa").is_file()


def _cover_video(video_id: str):
    from lovely_utils.download.catalog import VideoRow

    return VideoRow(
        platform="bilibili",
        video_id=video_id,
        url=f"https://www.bilibili.com/video/{video_id}",
        title="clip",
        author="up",
        tags="",
        keywords="婴儿",
        pubdate="2026-10-15 12:00:00",
        duration="1:23",
        play="10",
        cover_url=f"https://example.com/{video_id}.jpg",
    )


def test_fill_task_covers_can_limit_to_one_month(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from lovely_utils.download.covers import cover_file_for, fill_task_covers

    task = tmp_path / "婴儿"
    october = _cover_video("BV1aa")
    september = _cover_video("BV1bb")
    september.pubdate = "2026-09-02 08:00:00"
    save_catalog(task, [october, september], [])
    downloaded: list[str] = []

    def fake_ensure(video_id, cover_dir_arg, cover_url="", delay=0, **kwargs):
        downloaded.append(video_id)
        path = cover_file_for(cover_dir_arg, video_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"jpeg")
        return cover_url, str(path)

    monkeypatch.setattr("lovely_utils.download.covers.ensure_cover_file", fake_ensure)
    result = fill_task_covers(task, delay=0, workers=1, month="2026-10")
    assert result.filled == 1
    assert downloaded == ["BV1aa"]
    assert cover_file_for(tmp_path / "婴儿" / "covers", "BV1aa").is_file()
    assert not cover_file_for(tmp_path / "婴儿" / "covers", "BV1bb").is_file()


def test_prepare_task_does_not_copy_legacy_covers(tmp_path: Path):
    from lovely_utils.download.task import prepare_task

    task = tmp_path / "婴儿"
    save_catalog(task, [_cover_video("BV1aa")], [])
    legacy = tmp_path / "婴儿.covers"
    legacy.mkdir()
    (legacy / "BV1aa.jpg").write_bytes(b"legacy-cover")
    prepare_task(task, create=False)
    assert not (task / "covers" / "BV1aa.jpg").exists()


def test_fill_task_covers_writes_workbook_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from lovely_utils.download.covers import cover_file_for, fill_task_covers

    task = tmp_path / "婴儿.xlsx"
    videos = [_cover_video("BV1aa"), _cover_video("BV1bb")]
    save_catalog(task, videos, [])
    save_calls = {"count": 0}
    original_save = save_catalog

    def counting_save(path, videos_arg, searches_arg):
        save_calls["count"] += 1
        return original_save(path, videos_arg, searches_arg)

    def fake_ensure(video_id, cover_dir_arg, cover_url="", delay=0, **kwargs):
        path = cover_file_for(cover_dir_arg, video_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"jpeg")
        return cover_url, str(path)

    monkeypatch.setattr("lovely_utils.download.covers.save_catalog", counting_save)
    monkeypatch.setattr("lovely_utils.download.covers.ensure_cover_file", fake_ensure)
    result = fill_task_covers(task, delay=0, workers=2)
    loaded, _ = load_catalog(task)
    assert result.filled == 2
    assert save_calls["count"] == 1
    assert {row.video_id: row.cover for row in loaded} == {
        "BV1aa": str(cover_file_for(tmp_path / "婴儿" / "covers", "BV1aa")),
        "BV1bb": str(cover_file_for(tmp_path / "婴儿" / "covers", "BV1bb")),
    }


def test_fill_task_covers_downloads_in_parallel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    import threading
    import time

    from lovely_utils.download.covers import cover_file_for, fill_task_covers

    task = tmp_path / "婴儿.xlsx"
    videos = [_cover_video("BV1aa"), _cover_video("BV1bb")]
    save_catalog(task, videos, [])
    active = {"count": 0, "max": 0}
    lock = threading.Lock()

    def fake_ensure(video_id, cover_dir_arg, cover_url="", delay=0, **kwargs):
        with lock:
            active["count"] += 1
            active["max"] = max(active["max"], active["count"])
        time.sleep(0.05)
        path = cover_file_for(cover_dir_arg, video_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"jpeg")
        with lock:
            active["count"] -= 1
        return cover_url, str(path)

    monkeypatch.setattr("lovely_utils.download.covers.ensure_cover_file", fake_ensure)
    result = fill_task_covers(task, delay=0, workers=2)
    assert result.filled == 2
    assert active["max"] == 2


def test_store_imports_legacy_workbook(tmp_path: Path):
    from lovely_utils.download.catalog import VideoRow

    task = tmp_path / "婴儿.xlsx"
    save_workbook_catalog(
        task,
        [
            VideoRow(
                platform="bilibili",
                video_id="BV1aa",
                url="https://www.bilibili.com/video/BV1aa",
                title="clip",
                author="up",
                tags="",
                keywords="婴儿",
                pubdate="2026-10-15 12:00:00",
                duration="1:00",
                play="1",
                keep=KEEP_YES,
                relevance="5",
            )
        ],
        [],
    )
    videos, _ = load_catalog(task)
    assert (tmp_path / "婴儿" / "catalog.sqlite").is_file()
    assert videos[0].video_id == "BV1aa"
    assert videos[0].keep == KEEP_YES
    assert videos[0].relevance == "5"


def test_review_server_updates_keep(tmp_path: Path):
    import json
    from urllib.parse import quote
    from urllib.request import Request, urlopen

    from lovely_utils.download.covers import cover_file_for
    from lovely_utils.download.review import serve_review
    from lovely_utils.download.task import cover_dir_for

    task = tmp_path / "婴儿"
    videos = [_cover_video("BV1aa")]
    save_catalog(task, videos, [])
    cover_path = cover_file_for(cover_dir_for(task), "BV1aa")
    cover_path.parent.mkdir(parents=True, exist_ok=True)
    cover_path.write_bytes(b"jpeg")

    server = serve_review(task, port=0, open_browser=False)
    try:
        base = server.review_url.rstrip("/")
        listing = json.loads(urlopen(f"{base}/api/videos?keep=pending").read())
        assert listing["total"] == 1
        month_listing = json.loads(
            urlopen(f"{base}/api/videos?keep=pending&month=2026-10").read()
        )
        assert month_listing["total"] == 1
        other_month = json.loads(
            urlopen(f"{base}/api/videos?keep=pending&month=2026-09").read()
        )
        assert other_month["total"] == 0
        keyword_listing = json.loads(
            urlopen(f"{base}/api/videos?keep=pending&keyword={quote('婴儿')}").read()
        )
        assert keyword_listing["total"] == 1
        filters = json.loads(urlopen(f"{base}/api/filters").read())
        assert filters["months"] == ["2026-10"]
        assert filters["keywords"] == ["婴儿"]
        assert filters["default_month"] == "2026-10"
        request = Request(
            f"{base}/api/review",
            data=json.dumps({"video_id": "BV1aa", "keep": "yes"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        updated = json.loads(urlopen(request).read())
        assert updated["keep"] == "yes"
        loaded, _ = load_catalog(task)
        assert loaded[0].keep == KEEP_YES
    finally:
        server.shutdown()
        server.server_close()
