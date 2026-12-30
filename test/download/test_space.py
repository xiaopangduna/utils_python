"""Tests for Bilibili uploader lookup and upload listing."""

from datetime import date
from http.cookiejar import CookieJar
from pathlib import Path

import pytest

from lovely_utils.download.bilibili.space import (
    AmbiguousUploaderError,
    BilibiliUploaderClient,
    Uploader,
    format_duration_seconds,
    parse_archive_hit,
    parse_uploader_query,
    uploader_keyword,
)
from lovely_utils.download.bilibili.visitor import (
    bili_ticket_hexsign,
    ensure_visitor_cookies,
    jar_cookie_names,
)
from lovely_utils.download.catalog import SEARCH_PARTIAL, SearchHit
from lovely_utils.download.collect import collect_uploaders
from lovely_utils.download.store import load_catalog


def test_parse_uploader_query_accepts_name_mid_and_space_url():
    assert parse_uploader_query("洛天依") == ("name", "洛天依")
    assert parse_uploader_query("36081646") == ("mid", "36081646")
    assert parse_uploader_query("https://space.bilibili.com/36081646/video") == (
        "mid",
        "36081646",
    )


def test_uploader_keyword_and_duration_format():
    assert uploader_keyword("洛天依", "36081646") == "UP 洛天依 #36081646"
    assert format_duration_seconds(201) == "3:21"
    assert format_duration_seconds(3723) == "1:02:03"


def test_parse_archive_hit_filters_publish_window():
    item = {
        "bvid": "BV1aa",
        "title": "跨年",
        "pubdate": 1798624800,
        "duration": 201,
        "pic": "http://i0.hdslb.com/bfs/archive/cover.jpg",
    }
    hit = parse_archive_hit(item, author="洛天依")
    assert hit is not None
    assert hit.video_id == "BV1aa"
    assert hit.author == "洛天依"
    assert hit.duration == "3:21"
    assert hit.cover_url.startswith("https://")
    assert parse_archive_hit(item, author="洛天依", begin=1798624801) is None


def test_resolve_name_uses_unique_exact_match():
    client = BilibiliUploaderClient(page_delay=0, sleeper=lambda _seconds: None)
    client.search_users = lambda _name: [  # type: ignore[method-assign]
        Uploader(mid="1", uname="洛天依", fans=10, videos=2),
        Uploader(mid="2", uname="洛天依___", fans=3, videos=1),
    ]
    resolved = client.resolve_name("洛天依")
    assert resolved.mid == "1"
    assert resolved.keyword == "UP 洛天依 #1"


def test_resolve_name_lists_candidates_when_not_unique():
    client = BilibiliUploaderClient(page_delay=0, sleeper=lambda _seconds: None)
    client.search_users = lambda _name: [  # type: ignore[method-assign]
        Uploader(mid="1", uname="洛天依", fans=10, videos=2),
        Uploader(mid="2", uname="洛天依", fans=3, videos=1),
    ]
    with pytest.raises(AmbiguousUploaderError, match="ambiguous") as exc:
        client.resolve_name("洛天依")
    assert [item.mid for item in exc.value.candidates] == ["1", "2"]


def test_list_uploads_stops_after_leaving_date_window():
    client = BilibiliUploaderClient(page_delay=0, sleeper=lambda _seconds: None)
    pages = {
        1: {
            "code": 0,
            "data": {
                "page": {"num": 1, "size": 2, "total": 3},
                "archives": [
                    {
                        "bvid": "BV1new",
                        "title": "new",
                        "pubdate": 1798675200,
                        "duration": 10,
                        "pic": "",
                    },
                    {
                        "bvid": "BV1mid",
                        "title": "mid",
                        "pubdate": 1798502400,
                        "duration": 10,
                        "pic": "",
                    },
                ],
            },
        },
        2: {
            "code": 0,
            "data": {
                "page": {"num": 2, "size": 2, "total": 3},
                "archives": [
                    {
                        "bvid": "BV1old",
                        "title": "old",
                        "pubdate": 1700000000,
                        "duration": 10,
                        "pic": "",
                    }
                ],
            },
        },
    }
    requested: list[int] = []

    def fake_page(mid: str, page: int) -> dict:
        requested.append(page)
        return pages[page]

    client._archive_page = fake_page  # type: ignore[method-assign]
    hits, total = client.list_uploads(
        Uploader(mid="1", uname="up"),
        date_from=date(2026, 12, 1),
        date_to=date(2026, 12, 31),
    )
    assert total == 3
    assert [hit.video_id for hit in hits] == ["BV1new", "BV1mid"]
    assert requested == [1, 2]


def test_list_uploads_reports_each_page():
    client = BilibiliUploaderClient(
        page_delay=0,
        archive_delay=0,
        sleeper=lambda _seconds: None,
    )
    pages = {
        1: {
            "code": 0,
            "data": {
                "page": {"num": 1, "size": 1, "total": 2},
                "archives": [
                    {
                        "bvid": "BV1new",
                        "title": "new",
                        "pubdate": 1798675200,
                        "duration": 10,
                        "pic": "",
                    }
                ],
            },
        },
        2: {
            "code": 0,
            "data": {
                "page": {"num": 2, "size": 1, "total": 2},
                "archives": [
                    {
                        "bvid": "BV1old",
                        "title": "old",
                        "pubdate": 1798502400,
                        "duration": 10,
                        "pic": "",
                    }
                ],
            },
        },
        3: {
            "code": 0,
            "data": {"page": {"num": 3, "size": 1, "total": 2}, "archives": []},
        },
    }
    seen_pages: list[tuple[int, list[str]]] = []

    def fake_page(mid: str, page: int) -> dict:
        return pages[page]

    def on_page(hits: list[SearchHit], page: int, total: int) -> None:
        seen_pages.append((page, [hit.video_id for hit in hits]))
        assert total == 2

    client._archive_page = fake_page  # type: ignore[method-assign]
    hits, total = client.list_uploads(Uploader(mid="1", uname="up"), on_page=on_page)
    assert total == 2
    assert [hit.video_id for hit in hits] == ["BV1new", "BV1old"]
    assert seen_pages == [(1, ["BV1new"]), (2, ["BV1new", "BV1old"])]


def test_ensure_visitor_cookies_fills_missing_fingerprint_and_ticket():
    jar = CookieJar()
    posted: list[str] = []

    def get_json(url: str, _label: str) -> dict:
        assert "finger/spi" in url
        return {"code": 0, "data": {"b_3": "buvid-3", "b_4": "buvid-4"}}

    def post_json(url: str, _label: str) -> dict:
        posted.append(url)
        return {
            "code": 0,
            "data": {"ticket": "ticket-1", "created_at": 100, "ttl": 50},
        }

    ensure_visitor_cookies(jar, get_json, post_json, now=100)
    names = jar_cookie_names(jar)
    assert {"buvid3", "buvid4", "bili_ticket", "bili_ticket_expires"} <= names
    assert posted and "hexsign=" in posted[0]
    values = {cookie.name: cookie.value for cookie in jar}
    assert values["buvid3"] == "buvid-3"
    assert values["bili_ticket"] == "ticket-1"
    assert values["bili_ticket_expires"] == "150"


def test_bili_ticket_hexsign_is_stable():
    first = bili_ticket_hexsign(1700000000)
    second = bili_ticket_hexsign(1700000000)
    assert first == second
    assert len(first) == 64
    assert first != bili_ticket_hexsign(1700000001)


class FakeUploaderClient:
    """Collect uploaders without calling Bilibili."""

    platform = "bilibili"

    def __init__(self, total: int = 1):
        self.total = total
        self.listed = 0

    def resolve(self, query: str) -> Uploader:
        return Uploader(mid="36081646", uname="洛天依")

    def probe_total(self, mid: str) -> int:
        return self.total

    def list_uploads(
        self,
        uploader: Uploader,
        date_from: date | None = None,
        date_to: date | None = None,
        on_page=None,
    ) -> tuple[list[SearchHit], int]:
        self.listed += 1
        hit = SearchHit(
            platform="bilibili",
            video_id="BV1aa",
            url="https://www.bilibili.com/video/BV1aa",
            title="clip",
            author=uploader.uname,
            tags="",
            pubdate="2026-10-15 12:00:00",
            duration="1:23",
        )
        hits = [hit]
        if on_page is not None:
            on_page(hits, 1, self.total)
        return hits, self.total


def test_collect_uploaders_writes_catalog_and_skips_unchanged_total(tmp_path: Path):
    task = tmp_path / "音乐"
    client = FakeUploaderClient(total=1)
    first = collect_uploaders(
        task,
        ["洛天依"],
        client,  # type: ignore[arg-type]
        today=date(2026, 12, 30),
        search_delay=0,
        keyword_delay=0,
        sleeper=lambda _seconds: None,
    )
    videos, searches = load_catalog(task)
    assert first.new_videos == 1
    assert videos[0].video_id == "BV1aa"
    assert videos[0].keywords == "UP 洛天依 #36081646"
    assert searches[0].keyword == "UP 洛天依 #36081646"
    assert searches[0].date_from == ""
    assert searches[0].status == SEARCH_PARTIAL
    assert searches[0].hit_count == "1"

    second = collect_uploaders(
        task,
        ["洛天依"],
        client,  # type: ignore[arg-type]
        today=date(2026, 12, 30),
        search_delay=0,
        keyword_delay=0,
        sleeper=lambda _seconds: None,
    )
    assert second.skipped == 1
    assert client.listed == 1


class PartialThenFailClient(FakeUploaderClient):
    """Yield one page, then fail the rest of the listing."""

    def list_uploads(
        self,
        uploader: Uploader,
        date_from: date | None = None,
        date_to: date | None = None,
        on_page=None,
    ) -> tuple[list[SearchHit], int]:
        super().list_uploads(uploader, date_from, date_to, on_page=on_page)
        raise RuntimeError("Bilibili HTTP 412 for archive page 2")


def test_collect_uploaders_keeps_saved_hits_when_listing_fails(tmp_path: Path):
    task = tmp_path / "音乐"
    result = collect_uploaders(
        task,
        ["洛天依"],
        PartialThenFailClient(total=2),  # type: ignore[arg-type]
        date_from=date(2026, 1, 1),
        date_to=date(2026, 12, 30),
        today=date(2026, 12, 30),
        search_delay=0,
        keyword_delay=0,
        sleeper=lambda _seconds: None,
    )
    videos, searches = load_catalog(task)
    assert result.failed == 1
    assert [video.video_id for video in videos] == ["BV1aa"]
    assert searches[0].status == "failed"
    assert searches[0].hit_count == "1"
