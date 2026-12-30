from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from lovely_utils.cli import app
from lovely_utils.download.bilibili.search import parse_search_hit
from lovely_utils.download.catalog import (
    HAS_DOWNLOAD_YES,
    IS_DOWNLOAD_NO,
    IS_DOWNLOAD_YES,
    SEARCH_DONE,
    SEARCH_PARTIAL,
    SEARCH_TRUNCATED,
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
from lovely_utils.download.files import sha256_file
from lovely_utils.download.models import DownloadResult
from lovely_utils.download.store import load_catalog, save_catalog
from lovely_utils.download.task import video_file_for
from lovely_utils.download.video_download import download_task_videos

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
        self.probes.append((keyword, date_from.isoformat(), date_to.isoformat()))
        try:
            result = self._lookup(keyword, date_from, date_to)
        except KeyError:
            return SearchRangeResult(overflow=True, num_results=1000)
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


def test_catalog_roundtrip_preserves_review_fields(tmp_path: Path):
    from lovely_utils.download.catalog import SearchRow, VideoRow

    task = tmp_path / "婴儿"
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
            relevance="4",
            is_download=IS_DOWNLOAD_YES,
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
    assert loaded_videos[0].is_download == IS_DOWNLOAD_YES
    assert loaded_videos[0].note == "ok"
    assert loaded_videos[0].url == "https://www.bilibili.com/video/BV1xx"
    assert loaded_videos[0].has_download == "0"
    assert loaded_searches[0].status == SEARCH_DONE
    assert (task / "catalog.sqlite").is_file()


def test_load_catalog_rejects_outdated_schema(tmp_path: Path):
    import sqlite3

    task = tmp_path / "婴儿"
    task.mkdir()
    db_path = task / "catalog.sqlite"
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "CREATE TABLE videos (platform TEXT, video_id TEXT, keep TEXT, play TEXT)"
        )
        connection.commit()
    with pytest.raises(ValueError, match="outdated"):
        load_catalog(task)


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
    task = tmp_path / "婴儿"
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
    assert shared.is_download == ""
    assert [row.keyword for row in searches] == ["婴儿", "宝宝"]
    assert all(row.status == SEARCH_DONE for row in searches)


def test_collect_skips_done_search_and_keeps_review(tmp_path: Path):
    task = tmp_path / "婴儿"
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
    videos[0].is_download = IS_DOWNLOAD_YES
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
    assert loaded[0].is_download == IS_DOWNLOAD_YES
    assert loaded[0].note == "keep this"


def test_collect_researches_when_hit_count_changes(tmp_path: Path):
    from lovely_utils.download.catalog import SEARCH_DONE, SearchRow, VideoRow

    task = tmp_path / "婴儿"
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

    task = tmp_path / "婴儿"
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
            ("婴儿", "2026-06-01", "2026-06-20"): SearchRangeResult(
                overflow=True,
                num_results=1000,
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
    assert searcher.probes == [
        ("婴儿", "2026-06-01", "2026-06-18"),
        ("婴儿", "2026-06-01", "2026-06-20"),
    ]
    assert searcher.calls == [("婴儿", "2026-06-19", "2026-06-20")]
    assert [(row.date_from, row.date_to, row.status) for row in searches] == [
        ("2026-06-01", "2026-06-18", SEARCH_DONE),
        ("2026-06-19", "2026-06-20", SEARCH_DONE),
    ]


def test_collect_replaces_overlapping_windows(tmp_path: Path):
    from lovely_utils.download.catalog import SEARCH_DONE, SearchRow

    task = tmp_path / "婴儿"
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
    assert [
        (row.date_from, row.date_to, row.status, row.hit_count) for row in searches
    ] == [
        ("2026-06-01", "2026-06-30", SEARCH_DONE, "80"),
    ]
    assert ("婴儿", "2026-06-01", "2026-06-30") in searcher.probes


def test_bilibili_searcher_uses_totalrank():
    from lovely_utils.download.bilibili.search import BilibiliSearcher

    assert BilibiliSearcher.order == "totalrank"


def _search_item(video_id: str, pub_ts: int) -> dict:
    return {
        "bvid": video_id,
        "title": video_id,
        "author": "up",
        "tag": "婴儿",
        "pubdate": pub_ts,
        "duration": "1:00",
        "pic": "",
    }


def _search_payload(
    items: list[dict],
    num_results: int,
    num_pages: int = 1,
) -> dict:
    return {
        "code": 0,
        "data": {
            "numResults": num_results,
            "numPages": num_pages,
            "result": items,
        },
    }


class ScriptedSearcher:
    """Drive BilibiliSearcher with canned pages and no network."""

    def __init__(self, pages: list[dict]):
        from lovely_utils.download.bilibili.search import BilibiliSearcher

        self.pages = list(pages)
        self.requested_pages: list[int] = []
        self.searcher = BilibiliSearcher(page_delay=0, sleeper=lambda _seconds: None)
        self.searcher._ensure_opener = lambda: object()
        self.searcher._search_page = self._search_page

    def _search_page(self, keyword: str, begin: int, end: int, page: int) -> dict:
        self.requested_pages.append(page)
        if not self.pages:
            raise AssertionError(f"unexpected search page {page} for {keyword}")
        return self.pages.pop(0)


def test_page_has_out_of_range_detects_leaked_publish_time():
    from lovely_utils.download.bilibili.search import page_has_out_of_range

    begin, end = day_bounds(date(2026, 10, 15))
    inside = _search_payload([_search_item("BV1in", begin + 10)], 1)
    leaked = _search_payload([_search_item("BV1out", begin - 10)], 1000, 50)
    assert page_has_out_of_range(inside, begin, end) is False
    assert page_has_out_of_range(leaked, begin, end) is True


def test_search_range_retries_unfiltered_first_page():
    begin, _ = day_bounds(date(2026, 10, 15))
    scripted = ScriptedSearcher(
        [
            _search_payload([_search_item("BV1old", begin - 100)], 1000, 50),
            _search_payload([_search_item("BV1ok", begin + 20)], 1),
        ]
    )
    result = scripted.searcher.search_range(
        "婴儿", date(2026, 10, 15), date(2026, 10, 15)
    )
    assert result.overflow is False
    assert result.num_results == 1
    assert [hit.video_id for hit in result.hits] == ["BV1ok"]
    assert scripted.requested_pages == [1, 1]


def test_search_range_fails_when_date_filter_keeps_leaking():
    from lovely_utils.download.bilibili.search import DATE_FILTER_RETRY_LIMIT

    begin, _ = day_bounds(date(2026, 10, 15))
    leaked = _search_payload([_search_item("BV1old", begin - 100)], 1000, 50)
    scripted = ScriptedSearcher([leaked] * (DATE_FILTER_RETRY_LIMIT + 1))
    with pytest.raises(RuntimeError, match="ignored the date filter"):
        scripted.searcher.search_range("婴儿", date(2026, 10, 15), date(2026, 10, 16))
    assert scripted.requested_pages == [1] * (DATE_FILTER_RETRY_LIMIT + 1)


def test_search_range_splits_only_after_in_range_overflow():
    begin, _ = day_bounds(date(2026, 10, 15))
    scripted = ScriptedSearcher(
        [_search_payload([_search_item("BV1ok", begin + 20)], 1000, 50)]
    )
    result = scripted.searcher.search_range(
        "婴儿", date(2026, 10, 15), date(2026, 10, 16)
    )
    assert result.overflow is True
    assert result.hits == []
    assert scripted.requested_pages == [1]


def test_search_range_retries_later_page_then_drops_leftover_leaks():
    from lovely_utils.download.bilibili.search import DATE_FILTER_RETRY_LIMIT

    begin, _ = day_bounds(date(2026, 10, 15))
    first = _search_payload([_search_item("BV1aa", begin + 10)], 2, 2)
    leaked = _search_payload([_search_item("BV1old", begin - 10)], 2, 2)
    recovered = _search_payload([_search_item("BV1bb", begin + 20)], 2, 2)
    scripted = ScriptedSearcher([first, leaked, recovered])
    result = scripted.searcher.search_range(
        "婴儿", date(2026, 10, 15), date(2026, 10, 15)
    )
    assert [hit.video_id for hit in result.hits] == ["BV1aa", "BV1bb"]
    assert scripted.requested_pages == [1, 2, 2]

    mixed = _search_payload(
        [_search_item("BV1cc", begin + 30), _search_item("BV1old", begin - 10)],
        2,
        2,
    )
    leftover = ScriptedSearcher([first, *([mixed] * (DATE_FILTER_RETRY_LIMIT + 1))])
    leftover_result = leftover.searcher.search_range(
        "婴儿", date(2026, 10, 15), date(2026, 10, 15)
    )
    assert [hit.video_id for hit in leftover_result.hits] == ["BV1aa", "BV1cc"]
    assert leftover.requested_pages == [1] + [2] * (DATE_FILTER_RETRY_LIMIT + 1)


def test_probe_range_retries_unfiltered_count():
    begin, _ = day_bounds(date(2026, 10, 15))
    scripted = ScriptedSearcher(
        [
            _search_payload([_search_item("BV1old", begin - 100)], 1000, 50),
            _search_payload([_search_item("BV1ok", begin + 20)], 95, 5),
        ]
    )
    result = scripted.searcher.probe_range(
        "婴儿", date(2026, 10, 15), date(2026, 10, 15)
    )
    assert result.num_results == 95
    assert result.overflow is False
    assert scripted.requested_pages == [1, 1]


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
    task = tmp_path / "婴儿"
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
    task = tmp_path / "婴儿"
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
    task = tmp_path / "婴儿"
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


def test_collect_records_run_history(tmp_path: Path):
    from lovely_utils.download.catalog import COLLECT_RUN_DONE, COLLECT_RUN_FAILED
    from lovely_utils.download.store import (
        load_collect_runs,
        save_catalog,
        start_collect_run,
    )

    task = tmp_path / "婴儿"
    searcher = FakeSearcher(
        {
            ("婴儿", "2026-10-15"): SearchRangeResult(
                hits=[_hit("BV1aa")],
                num_results=1,
            )
        }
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
    collect_videos(
        task,
        ["婴儿"],
        date(2026, 10, 15),
        date(2026, 10, 15),
        FakeSearcher(
            {
                ("婴儿", "2026-10-15"): SearchRangeResult(
                    hits=[_hit("BV1aa")],
                    num_results=1,
                )
            }
        ),
        today=date(2026, 10, 16),
        **COLLECT_TEST_KWARGS,
    )
    runs = load_collect_runs(task)
    assert [row.status for row in runs] == [COLLECT_RUN_DONE, COLLECT_RUN_DONE]
    assert runs[0].platform == "bilibili"
    assert runs[0].keywords == "婴儿"
    assert runs[0].date_from == "2026-10-15"
    assert runs[0].skipped == 1
    assert runs[0].videos_total == 1
    assert runs[1].new_count == 1
    assert runs[1].searched == 1
    videos, searches = load_catalog(task)
    save_catalog(task, videos, searches)
    assert len(load_collect_runs(task)) == 2

    start_collect_run(task, ["婴儿"], "2026-10-15", "2026-10-15")
    collect_videos(
        task,
        ["婴儿"],
        date(2026, 10, 15),
        date(2026, 10, 15),
        FakeSearcher(
            {
                ("婴儿", "2026-10-15"): SearchRangeResult(
                    hits=[_hit("BV1aa")],
                    num_results=1,
                )
            }
        ),
        today=date(2026, 10, 16),
        **COLLECT_TEST_KWARGS,
    )
    interrupted = load_collect_runs(task)
    assert interrupted[1].status == COLLECT_RUN_FAILED
    assert interrupted[1].error == "interrupted"
    assert interrupted[1].platform == "bilibili"


def test_collect_splits_overflow_window(tmp_path: Path):
    task = tmp_path / "婴儿"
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
    assert ("2026-10-01", "2026-10-31") not in statuses
    assert statuses[("2026-10-01", "2026-10-15")] == SEARCH_DONE
    assert statuses[("2026-10-16", "2026-10-31")] == SEARCH_DONE
    assert ("婴儿", "2026-10-01", "2026-10-31") in searcher.probes


def test_collect_merges_adjacent_windows_when_combined_range_fits(tmp_path: Path):
    from lovely_utils.download.catalog import SEARCH_SPLIT, SearchRow

    task = tmp_path / "婴儿"
    save_catalog(
        task,
        [_hit_video("BV1aa"), _hit_video("BV1bb")],
        [
            SearchRow(
                platform="bilibili",
                keyword="婴儿",
                date_from="2026-10-01",
                date_to="2026-10-31",
                status=SEARCH_SPLIT,
                hit_count="1000",
                new_count="0",
            ),
            SearchRow(
                platform="bilibili",
                keyword="婴儿",
                date_from="2026-10-01",
                date_to="2026-10-15",
                status=SEARCH_DONE,
                hit_count="1",
                new_count="1",
            ),
            SearchRow(
                platform="bilibili",
                keyword="婴儿",
                date_from="2026-10-16",
                date_to="2026-10-31",
                status=SEARCH_DONE,
                hit_count="1",
                new_count="1",
            ),
        ],
    )
    searcher = FakeSearcher(
        {
            ("婴儿", "2026-10-01", "2026-10-15"): SearchRangeResult(
                hits=[_hit("BV1aa")],
                num_results=1,
            ),
            ("婴儿", "2026-10-16", "2026-10-31"): SearchRangeResult(
                hits=[_hit("BV1bb")],
                num_results=1,
            ),
            ("婴儿", "2026-10-01", "2026-10-31"): SearchRangeResult(
                hits=[],
                num_results=2,
            ),
        }
    )
    collect_videos(
        task,
        ["婴儿"],
        date(2026, 10, 1),
        date(2026, 10, 31),
        searcher,
        today=date(2026, 11, 1),
        **COLLECT_TEST_KWARGS,
    )
    _, searches = load_catalog(task)
    assert [
        (row.date_from, row.date_to, row.status, row.hit_count) for row in searches
    ] == [
        ("2026-10-01", "2026-10-31", SEARCH_DONE, "2"),
    ]
    assert ("婴儿", "2026-10-01", "2026-10-31") in searcher.probes


def _hit_video(video_id: str):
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
        duration="1:00",
    )


def test_download_task_videos_only_fetches_is_download_yes(tmp_path: Path):
    from lovely_utils.download.catalog import VideoRow

    task = tmp_path / "婴儿"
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
            is_download=IS_DOWNLOAD_YES,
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
            is_download=IS_DOWNLOAD_NO,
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
        ),
    ]
    save_catalog(task, videos, [])
    downloaded: list[str] = []

    def fake_download(
        url, save_dir, quality="best", cookies=None, login=False, on_progress=None
    ):
        downloaded.append(url)
        path = Path(save_dir) / "BV1yes.mp4"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fake-video")
        return DownloadResult(
            url=url,
            platform="bilibili",
            path=path,
            title="yes",
            video_id="BV1yes",
        )

    result = download_task_videos(task, download=fake_download, download_delay=0)
    loaded, _ = load_catalog(task)
    by_id = {row.video_id: row for row in loaded}
    file_hash = sha256_file(video_file_for(task, by_id["BV1yes"].hash))
    assert downloaded == ["https://www.bilibili.com/video/BV1yes"]
    assert result.succeeded == 1
    assert result.skipped == 1
    assert result.pending_review == 1
    assert by_id["BV1yes"].has_download == HAS_DOWNLOAD_YES
    assert by_id["BV1yes"].hash == file_hash
    assert by_id["BV1yes"].path == f"videos/{file_hash}.mp4"
    assert by_id["BV1yes"].quality == "best"
    assert video_file_for(task, file_hash).read_bytes() == b"fake-video"
    assert by_id["BV1no"].has_download == "0"
    assert by_id["BV1wait"].is_download == ""


def test_download_task_videos_skips_existing_hash_file(tmp_path: Path):
    from lovely_utils.download.catalog import VideoRow

    task = tmp_path / "婴儿"
    payload = b"already-there"
    incoming = tmp_path / "seed.mp4"
    incoming.write_bytes(payload)
    file_hash = sha256_file(incoming)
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
            is_download=IS_DOWNLOAD_YES,
            hash=file_hash,
        )
    ]
    save_catalog(task, videos, [])
    video_file_for(task, file_hash).parent.mkdir(parents=True, exist_ok=True)
    video_file_for(task, file_hash).write_bytes(payload)
    downloaded: list[str] = []

    def fake_download(*args, **kwargs):
        downloaded.append("called")
        raise AssertionError("existing hashed video should not be downloaded")

    result = download_task_videos(task, download=fake_download, download_delay=0)
    loaded, _ = load_catalog(task)
    assert downloaded == []
    assert result.succeeded == 0
    assert result.already_downloaded == 1
    assert loaded[0].has_download == HAS_DOWNLOAD_YES


def test_download_task_videos_reuses_identical_file(tmp_path: Path):
    from lovely_utils.download.catalog import VideoRow

    task = tmp_path / "婴儿"
    videos = [
        VideoRow(
            platform="bilibili",
            video_id=video_id,
            url=f"https://www.bilibili.com/video/{video_id}",
            title=video_id,
            author="up",
            tags="",
            keywords="婴儿",
            pubdate="2026-10-15 12:00:00",
            duration="1:00",
            is_download=IS_DOWNLOAD_YES,
        )
        for video_id in ("BV1aa", "BV1bb")
    ]
    save_catalog(task, videos, [])

    def fake_download(
        url, save_dir, quality="best", cookies=None, login=False, on_progress=None
    ):
        video_id = url.rsplit("/", 1)[-1]
        path = Path(save_dir) / f"{video_id}.mp4"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"same-bytes")
        return DownloadResult(
            url=url,
            platform="bilibili",
            path=path,
            title=video_id,
            video_id=video_id,
        )

    result = download_task_videos(task, download=fake_download, download_delay=0)
    loaded, _ = load_catalog(task)
    hashes = {row.hash for row in loaded}
    stored = list((task / "videos").glob("*.mp4"))
    assert result.succeeded == 2
    assert len(hashes) == 1
    assert len(stored) == 1
    assert all(row.has_download == HAS_DOWNLOAD_YES for row in loaded)
    assert all(row.path == loaded[0].path for row in loaded)


def test_has_download_follows_video_folder(tmp_path: Path):
    from lovely_utils.download.catalog import VideoRow

    task = tmp_path / "婴儿"
    payload = b"clip-bytes"
    seed = tmp_path / "seed.mp4"
    seed.write_bytes(payload)
    file_hash = sha256_file(seed)
    save_catalog(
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
                is_download=IS_DOWNLOAD_YES,
                hash=file_hash,
            )
        ],
        [],
    )
    loaded, _ = load_catalog(task)
    assert loaded[0].has_download == "0"
    video_file_for(task, file_hash).parent.mkdir(parents=True, exist_ok=True)
    video_file_for(task, file_hash).write_bytes(payload)
    loaded, _ = load_catalog(task)
    assert loaded[0].has_download == HAS_DOWNLOAD_YES
    video_file_for(task, file_hash).unlink()
    loaded, _ = load_catalog(task)
    assert loaded[0].has_download == "0"


def test_download_cli_exposes_collect_and_video():
    collect_help = runner.invoke(app, ["download", "collect", "--help"])
    video_help = runner.invoke(app, ["download", "video", "--help"])
    from_table_help = runner.invoke(app, ["download", "from-table", "--help"])
    export_help = runner.invoke(app, ["download", "export", "--help"])
    assert collect_help.exit_code == 0
    assert "--keyword" in collect_help.stdout
    assert "--up" in collect_help.stdout
    assert "--from" in collect_help.stdout
    assert "--search-delay" in collect_help.stdout
    assert "--cover-delay" not in collect_help.stdout
    covers_help = runner.invoke(app, ["download", "covers", "--help"])
    assert covers_help.exit_code == 0
    assert "--task" in covers_help.stdout
    assert "--cover-delay" in covers_help.stdout
    assert "--cover-workers" in covers_help.stdout
    assert "--month" in covers_help.stdout
    assert video_help.exit_code == 0
    assert "--task" in video_help.stdout
    assert "--download-delay" in video_help.stdout
    assert "--url" not in video_help.stdout
    assert "--save-dir" not in video_help.stdout
    assert "--quality" not in video_help.stdout
    review_help = runner.invoke(app, ["download", "review", "--help"])
    app_help = runner.invoke(app, ["download", "app", "--help"])
    assert review_help.exit_code == 0
    assert "--task" in review_help.stdout
    assert app_help.exit_code == 0
    assert "--task" in app_help.stdout
    assert from_table_help.exit_code != 0
    assert export_help.exit_code != 0


def test_collect_cli_writes_workbook(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    task = tmp_path / "婴儿"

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
    from lovely_utils.download.store import load_collect_runs

    videos, searches = load_catalog(task)
    runs = load_collect_runs(task)
    assert videos[0].video_id == "BV1aa"
    assert searches[0].keyword == "婴儿"
    assert searches[0].hit_count == "1"
    assert runs[0].platform == "bilibili"
    assert runs[0].keywords == "婴儿"
    assert runs[0].new_count == 1
    assert runs[0].videos_total == 1
    assert "download app" in result.stdout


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
    task = tmp_path / "婴儿"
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

    task = tmp_path / "婴儿"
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


def test_prepare_task_accepts_empty_and_existing_folders(tmp_path: Path):
    from lovely_utils.download.task import prepare_task

    empty = tmp_path / "empty"
    empty.mkdir()
    prepared_empty = prepare_task(empty, create=True)
    assert prepared_empty == empty
    assert (empty / "catalog.sqlite").is_file()
    assert (empty / "covers").is_dir()
    assert (empty / "videos").is_dir()

    prepared_again = prepare_task(empty, create=True)
    assert prepared_again == empty

    partial = tmp_path / "partial"
    (partial / "covers").mkdir(parents=True)
    (partial / "videos").mkdir()
    prepare_task(partial, create=True)
    assert (partial / "catalog.sqlite").is_file()

    missing = tmp_path / "missing"
    prepare_task(missing, create=True)
    assert (missing / "catalog.sqlite").is_file()


def test_prepare_task_rejects_unrelated_folder_and_file(tmp_path: Path):
    from lovely_utils.download.task import prepare_task

    messy = tmp_path / "messy"
    messy.mkdir()
    (messy / "notes.txt").write_text("nope", encoding="utf-8")
    with pytest.raises(ValueError, match="empty folder or an existing task folder"):
        prepare_task(messy, create=True)

    task_file = tmp_path / "not-a-folder"
    task_file.write_text("nope", encoding="utf-8")
    with pytest.raises(ValueError, match="Task must be a directory"):
        prepare_task(task_file, create=True)


def test_workbench_opens_empty_task_folder(tmp_path: Path):
    import json
    from urllib.request import urlopen

    from lovely_utils.download.review import serve_review

    task = tmp_path / "婴儿"
    task.mkdir()
    server = serve_review(
        task, port=0, open_browser=False, create=True, auto_covers=False
    )
    try:
        base = server.review_url.rstrip("/")
        summary = json.loads(urlopen(f"{base}/api/summary").read())
        listing = json.loads(urlopen(f"{base}/api/videos?is_download=pending").read())
        searches = json.loads(urlopen(f"{base}/api/searches").read())
        runs = json.loads(urlopen(f"{base}/api/collect-runs").read())
        workbench = json.loads(urlopen(f"{base}/api/workbench").read())
        page = urlopen(f"{base}/").read().decode("utf-8")
        assert summary["videos_total"] == 0
        assert listing["total"] == 0
        assert searches["total"] == 0
        assert runs["total"] == 0
        assert workbench["task"] == str(task.resolve())
        assert "检索" in page and "审核" in page
        assert "检索记录" in page and "当前窗口" in page
        assert "平台" in page and "B站" in page
        assert "注意：B站检索结果不稳定" in page
        assert 'id="collectUploaders"' in page
        assert "UP主名字" in page
        assert "searchJobLog" in page and "reviewJobLog" in page
        assert "coversBtn" not in page
        assert "全选本页" in page and 'id="batchYesBtn"' in page
        assert "pick-bar" in page and "Shift 连选" in page and "Ctrl 跨图选择" in page
        assert "点卡片高亮" in page
        assert "先勾选再按 Y 下载或 N 不下" in page
        assert ".card:hover .pick-bar" in page
        assert (task / "catalog.sqlite").is_file()
    finally:
        server.shutdown()
        server.server_close()


def test_workbench_lists_final_search_windows(tmp_path: Path):
    import json
    from urllib.request import urlopen

    from lovely_utils.download.catalog import SEARCH_DONE, SEARCH_SPLIT, SearchRow
    from lovely_utils.download.review import serve_review

    task = tmp_path / "婴儿"
    save_catalog(
        task,
        [_cover_video("BV1aa")],
        [
            SearchRow(
                platform="bilibili",
                keyword="婴儿",
                date_from="2026-10-01",
                date_to="2026-10-31",
                status=SEARCH_SPLIT,
                hit_count="1000",
                new_count="0",
            ),
            SearchRow(
                platform="bilibili",
                keyword="婴儿",
                date_from="2026-10-15",
                date_to="2026-10-15",
                status=SEARCH_DONE,
                hit_count="1",
                new_count="1",
            ),
        ],
    )
    server = serve_review(task, port=0, open_browser=False, auto_covers=False)
    try:
        base = server.review_url.rstrip("/")
        searches = json.loads(urlopen(f"{base}/api/searches").read())
        assert searches["total"] == 1
        assert searches["items"][0]["platform"] == "bilibili"
        assert searches["items"][0]["platform_label"] == "B站"
        assert searches["items"][0]["date_from"] == "2026-10-15"
        assert searches["items"][0]["status_label"] == "完成"
        assert searches["items"][0]["hit_count"] == "1"
        assert searches["items"][0]["stored_count"] == 1
        assert searches["hit_total"] == 1
        assert searches["stored_total"] == 1
    finally:
        server.shutdown()
        server.server_close()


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

    task = tmp_path / "婴儿"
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
    _loaded, _ = load_catalog(task)
    assert result.filled == 2
    assert save_calls["count"] == 1


def test_fill_task_covers_keeps_review_updates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from lovely_utils.download.covers import cover_file_for, fill_task_covers
    from lovely_utils.download.store import update_video_review

    task = tmp_path / "婴儿"
    save_catalog(task, [_cover_video("BV1aa")], [])

    def fake_ensure(video_id, cover_dir_arg, cover_url="", delay=0, **kwargs):
        update_video_review(task, video_id, is_download=IS_DOWNLOAD_YES, relevance="5")
        path = cover_file_for(cover_dir_arg, video_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"jpeg")
        return cover_url, str(path)

    monkeypatch.setattr("lovely_utils.download.covers.ensure_cover_file", fake_ensure)
    fill_task_covers(task, delay=0, workers=1)
    loaded, _ = load_catalog(task)
    assert loaded[0].is_download == IS_DOWNLOAD_YES
    assert loaded[0].relevance == "5"
    assert loaded[0].cover


def test_fill_task_covers_downloads_in_parallel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    import threading
    import time

    from lovely_utils.download.covers import cover_file_for, fill_task_covers

    task = tmp_path / "婴儿"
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


def test_review_server_sorts_videos_by_author(tmp_path: Path):
    import json
    from urllib.error import HTTPError
    from urllib.request import urlopen

    from lovely_utils.download.review import serve_review

    task = tmp_path / "婴儿"
    zhang_new = _cover_video("BV1zhang2")
    zhang_new.author = "张三"
    zhang_new.pubdate = "2026-10-20 12:00:00"
    zhou = _cover_video("BV1zhou")
    zhou.author = "周杰伦"
    zhou.pubdate = "2026-10-18 12:00:00"
    zhang_old = _cover_video("BV1zhang1")
    zhang_old.author = "张三"
    zhang_old.pubdate = "2026-10-10 12:00:00"
    blank = _cover_video("BV1blank")
    blank.author = "  "
    blank.pubdate = "2026-10-01 12:00:00"
    save_catalog(task, [zhou, zhang_old, blank, zhang_new], [])

    server = serve_review(task, port=0, open_browser=False, auto_covers=False)
    try:
        base = server.review_url.rstrip("/")
        by_author = json.loads(urlopen(f"{base}/api/videos?is_download=pending").read())
        assert [item["video_id"] for item in by_author["items"]] == [
            "BV1zhang2",
            "BV1zhang1",
            "BV1zhou",
            "BV1blank",
        ]
        by_pubdate = json.loads(
            urlopen(f"{base}/api/videos?is_download=pending&sort=pubdate").read()
        )
        assert [item["video_id"] for item in by_pubdate["items"]] == [
            "BV1blank",
            "BV1zhang1",
            "BV1zhou",
            "BV1zhang2",
        ]
        page = urlopen(f"{base}/").read().decode("utf-8")
        assert "排序：UP主" in page
        assert "排序：发布时间" in page
        assert "尺寸对照" not in page
        assert "/compare" not in page
        try:
            urlopen(f"{base}/compare")
            raise AssertionError("compare page should be gone")
        except HTTPError as exc:
            assert exc.code == 404
    finally:
        server.shutdown()
        server.server_close()


def test_review_server_updates_is_download(tmp_path: Path):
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

    server = serve_review(task, port=0, open_browser=False, auto_covers=False)
    try:
        base = server.review_url.rstrip("/")
        listing = json.loads(urlopen(f"{base}/api/videos?is_download=pending").read())
        assert listing["total"] == 1
        month_listing = json.loads(
            urlopen(f"{base}/api/videos?is_download=pending&month=2026-10").read()
        )
        assert month_listing["total"] == 1
        other_month = json.loads(
            urlopen(f"{base}/api/videos?is_download=pending&month=2026-09").read()
        )
        assert other_month["total"] == 0
        keyword_listing = json.loads(
            urlopen(
                f"{base}/api/videos?is_download=pending&keyword={quote('婴儿')}"
            ).read()
        )
        assert keyword_listing["total"] == 1
        filters = json.loads(urlopen(f"{base}/api/filters").read())
        assert filters["months"] == ["2026-10"]
        assert filters["keywords"] == ["婴儿"]
        assert filters["default_month"] == "2026-10"
        request = Request(
            f"{base}/api/review",
            data=json.dumps({"video_id": "BV1aa", "is_download": "1"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        updated = json.loads(urlopen(request).read())
        assert updated["is_download"] == "1"
        loaded, _ = load_catalog(task)
        assert loaded[0].is_download == IS_DOWNLOAD_YES
        ids = json.loads(urlopen(f"{base}/api/videos?is_download=1&ids=1").read())
        assert ids["ids"] == ["BV1aa"]
        page = urlopen(f"{base}/").read().decode("utf-8")
        assert "系列下载工作台" in page
        workbench = json.loads(urlopen(f"{base}/api/workbench").read())
        assert workbench["job"]["status"] == "idle"
    finally:
        server.shutdown()
        server.server_close()


def test_review_server_batch_updates_download_flags(tmp_path: Path):
    import json
    from urllib.request import Request, urlopen

    from lovely_utils.download.review import serve_review

    task = tmp_path / "婴儿"
    save_catalog(task, [_cover_video("BV1aa"), _cover_video("BV1bb")], [])
    server = serve_review(task, port=0, open_browser=False, auto_covers=False)
    try:
        base = server.review_url.rstrip("/")
        ids = json.loads(urlopen(f"{base}/api/videos?is_download=pending&ids=1").read())
        assert ids["ids"] == ["BV1bb", "BV1aa"]
        request = Request(
            f"{base}/api/review/batch",
            data=json.dumps(
                {"video_ids": ["BV1aa", "BV1bb"], "is_download": "0"}
            ).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        result = json.loads(urlopen(request).read())
        assert result["updated"] == 2
        loaded, _ = load_catalog(task)
        assert {row.video_id: row.is_download for row in loaded} == {
            "BV1aa": IS_DOWNLOAD_NO,
            "BV1bb": IS_DOWNLOAD_NO,
        }
    finally:
        server.shutdown()
        server.server_close()


def test_workbench_runs_one_job_at_a_time(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    import json
    import time
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    from lovely_utils.download.covers import CoverFillResult
    from lovely_utils.download.review import serve_review

    task = tmp_path / "婴儿"
    save_catalog(task, [_cover_video("BV1aa")], [])
    started = {"count": 0}

    def fake_fill(task_path, delay=0, workers=1, month="", on_status=None, **kwargs):
        started["count"] += 1
        if on_status is not None:
            on_status("filling covers")
        time.sleep(0.3)
        return CoverFillResult(task_path=Path(task_path), filled=1)

    monkeypatch.setattr("lovely_utils.download.jobs.fill_task_covers", fake_fill)
    server = serve_review(task, port=0, open_browser=False, auto_covers=False)
    try:
        base = server.review_url.rstrip("/")
        request = Request(
            f"{base}/api/jobs/covers",
            data=json.dumps({"month": "2026-10"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        started_job = json.loads(urlopen(request).read())
        assert started_job["covers"]["status"] == "running"
        try:
            urlopen(request)
        except HTTPError as exc:
            assert exc.code == 409
        else:
            raise AssertionError("second job should be rejected")
        review_request = Request(
            f"{base}/api/review",
            data=json.dumps({"video_id": "BV1aa", "is_download": "1"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        reviewed = json.loads(urlopen(review_request).read())
        assert reviewed["is_download"] == "1"
        download_request = Request(
            f"{base}/api/jobs/download",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            urlopen(download_request)
        except HTTPError as exc:
            assert exc.code == 409
        else:
            raise AssertionError("download should wait for cover fill")
        deadline = time.time() + 3
        snapshot = started_job
        while time.time() < deadline:
            snapshot = json.loads(urlopen(f"{base}/api/job").read())
            if snapshot["covers"]["status"] != "running":
                break
            time.sleep(0.05)
        assert snapshot["covers"]["status"] == "done"
        assert started["count"] == 1
        assert snapshot["covers"]["message"] == "封面已齐"
    finally:
        server.shutdown()
        server.server_close()
