"""Search Bilibili videos by keyword and publish window."""

from __future__ import annotations

import html
import http.client
import json
import re
import urllib.error
import urllib.parse
from datetime import date
from http.cookiejar import CookieJar, MozillaCookieJar
from pathlib import Path
from urllib.request import HTTPCookieProcessor, Request, build_opener

from ..catalog import (
    SEARCH_ORDER_TOTALRANK,
    SEARCH_PAGE_CAP,
    SEARCH_RESULT_CAP,
    SearchHit,
    SearchRangeResult,
    format_pubdate,
    range_bounds,
)
from ..covers import normalize_cover_url
from ..pace import (
    PAGE_DELAY_SECONDS,
    Sleeper,
    StatusCallback,
    cooldown_after_limit,
    is_retryable_api_code,
    is_retryable_http,
    sleep_seconds,
    wait_for_retry,
)
from .browser import api_headers, document_headers

SEARCH_URL = "https://api.bilibili.com/x/web-interface/search/type"
HOME_URL = "https://www.bilibili.com/"
SEARCH_HOME_URL = "https://search.bilibili.com/"
SEARCH_REFERER = "https://search.bilibili.com/"
DATE_FILTER_RETRY_LIMIT = 5
_DOCUMENT_URLS = {HOME_URL, SEARCH_HOME_URL}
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
    return SearchHit(
        platform="bilibili",
        video_id=video_id,
        url=canonical_video_url(video_id),
        title=clean_search_text(str(item.get("title") or "")),
        author=clean_search_text(str(item.get("author") or "")),
        tags=clean_search_text(str(item.get("tag") or "")),
        pubdate=format_pubdate(pub_ts) if pub_ts else "",
        duration=str(item.get("duration") or "").strip(),
        cover_url=normalize_cover_url(str(item.get("pic") or "")),
    )


def page_has_out_of_range(payload: dict, begin: int, end: int) -> bool:
    """Return True when a search page contains publish times outside the window."""
    results = (payload.get("data") or {}).get("result") or []
    for item in results:
        if not isinstance(item, dict):
            continue
        try:
            pub_ts = int(item.get("pubdate") or 0)
        except (TypeError, ValueError):
            return True
        if pub_ts < begin or pub_ts > end:
            return True
    return False


class BilibiliSearcher:
    """Search Bilibili one keyword and one date window at a time."""

    platform = "bilibili"
    order = SEARCH_ORDER_TOTALRANK

    def __init__(
        self,
        cookies: Path | None = None,
        page_delay: float = PAGE_DELAY_SECONDS,
        on_status: StatusCallback | None = None,
        sleeper: Sleeper | None = None,
    ):
        self.cookies = cookies.expanduser() if cookies is not None else None
        self.page_delay = page_delay
        self.on_status = on_status
        self.sleeper = sleeper
        self._opener = None

    def probe_range(
        self, keyword: str, date_from: date, date_to: date
    ) -> SearchRangeResult:
        """Return the current Bilibili result count for one date window.

        A first page with publish times outside the window is retried. If the
        date filter is still ignored after those retries, the probe fails.

        Raises:
            RuntimeError: The search request failed with a non-retryable error.
            FileNotFoundError: A cookies path was given but the file is missing.
            ValueError: The keyword is empty or the date range is inverted.
        """
        _, _, num_results, overflow = self._first_page(keyword, date_from, date_to)
        return SearchRangeResult(
            hits=[],
            truncated=overflow and date_from == date_to,
            overflow=overflow,
            num_results=num_results,
        )

    def search_range(
        self, keyword: str, date_from: date, date_to: date
    ) -> SearchRangeResult:
        """Return Bilibili videos published in ``date_from``..``date_to``.

        Search uses Bilibili's default comprehensive ranking. The first page
        is used to detect the 1000-result cap. A page whose publish times fall
        outside the window is treated as a failed date filter and retried.
        Multi-day windows that overflow after a valid page are returned without
        further paging so the caller can split the range. Retryable blocks wait
        and retry the current page.

        Raises:
            RuntimeError: The search request failed with a non-retryable error.
            FileNotFoundError: A cookies path was given but the file is missing.
            ValueError: The keyword is empty or the date range is inverted.
        """
        cleaned, first, num_results, overflow = self._first_page(
            keyword, date_from, date_to
        )
        begin, end = range_bounds(date_from, date_to)
        if overflow and date_from != date_to:
            return SearchRangeResult(
                hits=[],
                truncated=False,
                overflow=True,
                num_results=num_results,
            )

        hits: list[SearchHit] = []
        seen: set[str] = set()
        page = 1
        payload = first
        data = first.get("data") or {}
        num_pages = int(data.get("numPages") or 1)
        while page <= num_pages and page <= SEARCH_PAGE_CAP:
            results = (payload.get("data") or {}).get("result") or []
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
            sleep_seconds(self.page_delay, self.sleeper)
            payload = self._filtered_search_page(cleaned, begin, end, page)

        return SearchRangeResult(
            hits=hits,
            truncated=overflow,
            overflow=overflow,
            num_results=num_results,
        )

    def _first_page(
        self, keyword: str, date_from: date, date_to: date
    ) -> tuple[str, dict, int, bool]:
        cleaned = keyword.strip()
        if not cleaned:
            raise ValueError("Search keyword is empty")
        if date_from > date_to:
            raise ValueError(f"Start date {date_from} is after end date {date_to}")
        begin, end = range_bounds(date_from, date_to)
        self._ensure_opener()
        first = self._filtered_search_page(cleaned, begin, end, 1)
        if page_has_out_of_range(first, begin, end):
            raise RuntimeError(
                "Bilibili search ignored the date filter for "
                f"{cleaned} {date_from.isoformat()}..{date_to.isoformat()}"
            )
        data = first.get("data") or {}
        num_results = int(data.get("numResults") or 0)
        num_pages = int(data.get("numPages") or 1)
        overflow = num_results >= SEARCH_RESULT_CAP or num_pages >= SEARCH_PAGE_CAP
        return cleaned, first, num_results, overflow

    def _filtered_search_page(
        self, keyword: str, begin: int, end: int, page: int
    ) -> dict:
        """Fetch one page and retry when Bilibili ignores the date window."""
        payload = self._search_page(keyword, begin, end, page)
        attempt = 0
        while page_has_out_of_range(payload, begin, end):
            if attempt >= DATE_FILTER_RETRY_LIMIT:
                return payload
            attempt += 1
            wait_for_retry(
                attempt,
                f"{keyword} page {page}",
                self.on_status,
                self.sleeper,
                rate_limited=False,
                reason="date filter ignored",
            )
            payload = self._search_page(keyword, begin, end, page)
        return payload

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
        self._request(opener, HOME_URL, label="bilibili home")
        self._request(opener, SEARCH_HOME_URL, label="bilibili search")
        self._opener = opener
        return opener

    def _search_page(self, keyword: str, begin: int, end: int, page: int) -> dict:
        params = {
            "search_type": "video",
            "keyword": keyword,
            "order": self.order,
            "page": str(page),
            "pubtime_begin_s": str(begin),
            "pubtime_end_s": str(end),
        }
        url = f"{SEARCH_URL}?{urllib.parse.urlencode(params)}"
        label = f"{keyword} page {page}"
        attempt = 0
        recovered = False
        while True:
            payload = self._request_json(url, label=label)
            code = payload.get("code")
            if code == 0:
                if recovered:
                    cooldown_after_limit(self.on_status, self.sleeper)
                return payload
            if not is_retryable_api_code(code):
                raise RuntimeError(
                    f"Bilibili search failed for {keyword} page {page}: "
                    f"{payload.get('message') or payload}"
                )
            recovered = True
            attempt += 1
            self._opener = None
            wait_for_retry(attempt, label, self.on_status, self.sleeper)

    def _request_json(self, url: str, label: str) -> dict:
        opener = self._ensure_opener()
        body = self._request(opener, url, label=label)
        try:
            payload = json.loads(body.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Bilibili search returned invalid JSON: {url}") from exc
        if not isinstance(payload, dict):
            raise RuntimeError(f"Bilibili search returned a non-object: {url}")
        return payload

    def _request(self, opener, url: str, label: str) -> bytes:
        if url == HOME_URL:
            headers = document_headers()
        elif url == SEARCH_HOME_URL:
            headers = document_headers(HOME_URL)
        else:
            headers = api_headers(SEARCH_REFERER, origin="https://search.bilibili.com")
        request = Request(url, headers=headers)
        attempt = 0
        recovered = False
        while True:
            try:
                with opener.open(request, timeout=20) as response:
                    body = response.read()
                if recovered:
                    cooldown_after_limit(self.on_status, self.sleeper)
                return body
            except urllib.error.HTTPError as exc:
                if not is_retryable_http(exc.code):
                    raise RuntimeError(
                        f"Bilibili search HTTP {exc.code} for {url}"
                    ) from exc
            except (
                urllib.error.URLError,
                TimeoutError,
                http.client.HTTPException,
                OSError,
            ):
                pass
            recovered = True
            attempt += 1
            wait_for_retry(attempt, label, self.on_status, self.sleeper)
            if url not in _DOCUMENT_URLS:
                self._opener = None
                opener = self._ensure_opener()
