"""Search Bilibili videos by keyword and publish day."""

from __future__ import annotations

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from http.cookiejar import CookieJar, MozillaCookieJar
from pathlib import Path
from urllib.request import HTTPCookieProcessor, Request, build_opener

from ..catalog import (
    SEARCH_PAGE_CAP,
    SEARCH_RESULT_CAP,
    SearchDayResult,
    SearchHit,
    day_bounds,
    format_pubdate,
)

SEARCH_URL = "https://api.bilibili.com/x/web-interface/search/type"
HOME_URL = "https://www.bilibili.com"
PAGE_DELAY_SECONDS = 1.0
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_TAG_RE = re.compile(r"<[^>]+>")


def clean_search_text(value: str) -> str:
    """Strip highlight tags and unescape HTML entities."""
    return html.unescape(_TAG_RE.sub("", value or "")).strip()


def canonical_video_url(video_id: str) -> str:
    """Return the public Bilibili page URL for ``video_id``."""
    return f"https://www.bilibili.com/video/{video_id}"


def parse_search_hit(item: dict, begin: int, end: int) -> SearchHit | None:
    """Convert one search payload item into a hit, or None if it is unusable."""
    video_id = str(item.get("bvid") or "").strip()
    if not video_id:
        return None
    try:
        pub_ts = int(item.get("pubdate") or 0)
    except (TypeError, ValueError):
        return None
    if pub_ts < begin or pub_ts > end:
        return None
    play = item.get("play")
    return SearchHit(
        platform="bilibili",
        video_id=video_id,
        url=canonical_video_url(video_id),
        title=clean_search_text(str(item.get("title") or "")),
        author=clean_search_text(str(item.get("author") or "")),
        tags=clean_search_text(str(item.get("tag") or "")),
        pubdate=format_pubdate(pub_ts) if pub_ts else "",
        duration=str(item.get("duration") or "").strip(),
        play="" if play is None else str(play),
    )


class BilibiliSearcher:
    """Search Bilibili one keyword and one calendar day at a time."""

    platform = "bilibili"

    def __init__(
        self,
        cookies: Path | None = None,
        page_delay: float = PAGE_DELAY_SECONDS,
    ):
        self.cookies = cookies.expanduser() if cookies is not None else None
        self.page_delay = page_delay
        self._opener = None

    def search_day(self, keyword: str, day: date) -> SearchDayResult:
        """Return Bilibili videos published on ``day`` for ``keyword``.

        Raises:
            RuntimeError: The search request failed or was blocked.
            FileNotFoundError: A cookies path was given but the file is missing.
        """
        cleaned = keyword.strip()
        if not cleaned:
            raise ValueError("Search keyword is empty")
        begin, end = day_bounds(day)
        opener = self._ensure_opener()
        hits: list[SearchHit] = []
        seen: set[str] = set()
        truncated = False
        page = 1
        num_pages = 1

        while page <= num_pages and page <= SEARCH_PAGE_CAP:
            payload = self._search_page(opener, cleaned, begin, end, page)
            data = payload.get("data") or {}
            if page == 1:
                num_results = int(data.get("numResults") or 0)
                num_pages = int(data.get("numPages") or 1)
                truncated = (
                    num_results >= SEARCH_RESULT_CAP or num_pages >= SEARCH_PAGE_CAP
                )
            results = data.get("result") or []
            if not results:
                break
            for item in results:
                if not isinstance(item, dict):
                    continue
                hit = parse_search_hit(item, begin, end)
                if hit is None or hit.video_id in seen:
                    continue
                seen.add(hit.video_id)
                hits.append(hit)
            if page >= num_pages:
                break
            page += 1
            if self.page_delay > 0:
                time.sleep(self.page_delay)

        return SearchDayResult(hits=hits, truncated=truncated)

    def _ensure_opener(self):
        if self._opener is not None:
            return self._opener
        jar = CookieJar()
        if self.cookies is not None:
            if not self.cookies.is_file():
                raise FileNotFoundError(f"Cookies file does not exist: {self.cookies}")
            mozilla_jar = MozillaCookieJar(str(self.cookies))
            mozilla_jar.load(ignore_discard=True, ignore_expires=True)
            for cookie in mozilla_jar:
                jar.set_cookie(cookie)
        opener = build_opener(HTTPCookieProcessor(jar))
        self._request(opener, HOME_URL)
        self._opener = opener
        return opener

    def _search_page(
        self, opener, keyword: str, begin: int, end: int, page: int
    ) -> dict:
        params = {
            "search_type": "video",
            "keyword": keyword,
            "order": "pubdate",
            "page": str(page),
            "pubtime_begin_s": str(begin),
            "pubtime_end_s": str(end),
        }
        url = f"{SEARCH_URL}?{urllib.parse.urlencode(params)}"
        payload = self._request_json(opener, url)
        code = payload.get("code")
        if code != 0:
            raise RuntimeError(
                f"Bilibili search failed for {keyword} page {page}: "
                f"{payload.get('message') or payload}"
            )
        return payload

    def _request_json(self, opener, url: str) -> dict:
        body = self._request(opener, url)
        try:
            payload = json.loads(body.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Bilibili search returned invalid JSON: {url}") from exc
        if not isinstance(payload, dict):
            raise RuntimeError(f"Bilibili search returned a non-object: {url}")
        return payload

    def _request(self, opener, url: str) -> bytes:
        request = Request(
            url,
            headers={
                "User-Agent": _USER_AGENT,
                "Referer": "https://search.bilibili.com",
            },
        )
        try:
            with opener.open(request, timeout=20) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Bilibili search HTTP {exc.code} for {url}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise RuntimeError(f"Bilibili search request failed: {url}: {exc}") from exc
