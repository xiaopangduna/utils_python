"""Resolve Bilibili uploaders and list their public uploads."""

from __future__ import annotations

import http.client
import json
import re
import urllib.error
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from http.cookiejar import CookieJar, MozillaCookieJar
from pathlib import Path
from urllib.request import HTTPCookieProcessor, Request, build_opener

from ..catalog import SearchHit, format_pubdate, range_bounds
from ..covers import normalize_cover_url
from ..pace import (
    PAGE_DELAY_SECONDS,
    UP_ARCHIVE_PAGE_DELAY_SECONDS,
    Sleeper,
    StatusCallback,
    cooldown_after_limit,
    is_retryable_api_code,
    is_retryable_http,
    sleep_seconds,
    wait_for_retry,
)
from .browser import api_headers, document_headers
from .search import canonical_video_url, clean_search_text
from .visitor import ensure_visitor_cookies

HOME_URL = "https://www.bilibili.com/"
SEARCH_HOME_URL = "https://search.bilibili.com/"
SEARCH_URL = "https://api.bilibili.com/x/web-interface/search/type"
CARD_URL = "https://api.bilibili.com/x/web-interface/card"
ARCHIVE_URL = "https://api.bilibili.com/x/series/recArchivesByKeywords"
ARCHIVE_PAGE_SIZE = 30
USER_SEARCH_PAGE_LIMIT = 3
_SPACE_URL_RE = re.compile(
    r"(?:https?://)?space\.bilibili\.com/(?P<mid>\d+)",
    re.IGNORECASE,
)
_MID_RE = re.compile(r"^\d+$")
ArchivePageCallback = Callable[[list[SearchHit], int, int], None]


@dataclass(frozen=True)
class Uploader:
    """One resolved Bilibili uploader."""

    mid: str
    uname: str
    fans: int = 0
    videos: int = 0

    @property
    def keyword(self) -> str:
        """Return the catalog keyword used for this uploader."""
        return uploader_keyword(self.uname, self.mid)

    def as_dict(self) -> dict[str, object]:
        """Return a JSON-ready candidate payload."""
        return {
            "mid": self.mid,
            "uname": self.uname,
            "fans": self.fans,
            "videos": self.videos,
            "keyword": self.keyword,
        }


class AmbiguousUploaderError(ValueError):
    """Raised when an uploader name matches zero or several accounts."""

    def __init__(self, query: str, candidates: list[Uploader]):
        self.query = query
        self.candidates = candidates
        if candidates:
            detail = "; ".join(
                f"{item.uname} mid={item.mid} fans={item.fans} videos={item.videos}"
                for item in candidates
            )
            message = (
                f"Uploader name {query!r} is ambiguous. "
                f"Pick one mid and retry: {detail}"
            )
        else:
            message = f"No Bilibili uploader matched {query!r}"
        super().__init__(message)


def uploader_keyword(uname: str, mid: str) -> str:
    """Return the stable catalog keyword for one uploader."""
    cleaned_name = uname.strip() or mid
    return f"UP {cleaned_name} #{mid}"


def parse_uploader_query(value: str) -> tuple[str, str]:
    """Return ``(kind, token)`` for a mid, space URL, or name.

    ``kind`` is ``mid`` or ``name``.
    """
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("Uploader query is empty")
    space_match = _SPACE_URL_RE.search(cleaned)
    if space_match:
        return "mid", space_match.group("mid")
    if _MID_RE.fullmatch(cleaned):
        return "mid", cleaned
    return "name", cleaned


def format_duration_seconds(value: object) -> str:
    """Format a duration in seconds as ``M:SS`` or ``H:MM:SS``."""
    try:
        total = int(value)
    except (TypeError, ValueError):
        return str(value or "").strip()
    if total < 0:
        return ""
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def parse_archive_hit(
    item: dict,
    *,
    author: str,
    begin: int | None = None,
    end: int | None = None,
) -> SearchHit | None:
    """Convert one archive payload item into a hit, or None if unusable."""
    video_id = str(item.get("bvid") or "").strip()
    if not video_id:
        return None
    try:
        pub_ts = int(item.get("pubdate") or 0)
    except (TypeError, ValueError):
        return None
    if begin is not None and pub_ts < begin:
        return None
    if end is not None and pub_ts > end:
        return None
    return SearchHit(
        platform="bilibili",
        video_id=video_id,
        url=canonical_video_url(video_id),
        title=clean_search_text(str(item.get("title") or "")),
        author=author,
        tags="",
        pubdate=format_pubdate(pub_ts) if pub_ts else "",
        duration=format_duration_seconds(item.get("duration")),
        cover_url=normalize_cover_url(str(item.get("pic") or "")),
    )


class BilibiliUploaderClient:
    """Look up Bilibili uploaders and page through their uploads."""

    platform = "bilibili"

    def __init__(
        self,
        cookies: Path | None = None,
        page_delay: float = PAGE_DELAY_SECONDS,
        archive_delay: float = UP_ARCHIVE_PAGE_DELAY_SECONDS,
        on_status: StatusCallback | None = None,
        sleeper: Sleeper | None = None,
    ):
        self.cookies = cookies.expanduser() if cookies is not None else None
        self.page_delay = page_delay
        self.archive_delay = archive_delay
        self.on_status = on_status
        self.sleeper = sleeper
        self._opener = None
        self._cookie_jar: CookieJar | None = None
        self._archive_cache: dict[tuple[str, int], dict] = {}

    def resolve(self, query: str) -> Uploader:
        """Resolve a name, mid, or space URL to one uploader.

        Raises:
            AmbiguousUploaderError: The name matched zero or several accounts.
            RuntimeError: The lookup request failed.
            ValueError: The query is empty.
        """
        kind, token = parse_uploader_query(query)
        if kind == "mid":
            return self.lookup_mid(token)
        return self.resolve_name(token)

    def resolve_name(self, name: str) -> Uploader:
        """Resolve an uploader name, requiring one exact account match."""
        candidates = self.search_users(name)
        exact = [
            item
            for item in candidates
            if item.uname.casefold() == name.strip().casefold()
        ]
        unique_exact = _unique_uploaders(exact)
        if len(unique_exact) == 1:
            return unique_exact[0]
        if unique_exact:
            raise AmbiguousUploaderError(name, unique_exact)
        raise AmbiguousUploaderError(name, candidates)

    def search_users(self, name: str) -> list[Uploader]:
        """Return uploader candidates for ``name`` from Bilibili user search."""
        cleaned = name.strip()
        if not cleaned:
            raise ValueError("Uploader name is empty")
        found: list[Uploader] = []
        seen: set[str] = set()
        for page in range(1, USER_SEARCH_PAGE_LIMIT + 1):
            payload = self._user_search_page(cleaned, page)
            results = (payload.get("data") or {}).get("result") or []
            if not results:
                break
            for item in results:
                if not isinstance(item, dict):
                    continue
                candidate = _uploader_from_search(item)
                if candidate is None or candidate.mid in seen:
                    continue
                seen.add(candidate.mid)
                found.append(candidate)
            num_pages = int((payload.get("data") or {}).get("numPages") or 1)
            if page >= num_pages:
                break
            sleep_seconds(self.page_delay, self.sleeper)
        return found

    def lookup_mid(self, mid: str) -> Uploader:
        """Return the public card for ``mid``."""
        cleaned = mid.strip()
        if not _MID_RE.fullmatch(cleaned):
            raise ValueError(f"Uploader mid must be numeric, got {mid!r}")
        params = urllib.parse.urlencode({"mid": cleaned})
        payload = self._api_json(
            f"{CARD_URL}?{params}",
            label=f"uploader {cleaned}",
            referer=f"https://space.bilibili.com/{cleaned}",
            origin="https://space.bilibili.com",
        )
        card = (payload.get("data") or {}).get("card") or {}
        uname = clean_search_text(str(card.get("name") or ""))
        if not uname:
            raise RuntimeError(f"Bilibili uploader {cleaned} has no public name")
        return Uploader(
            mid=cleaned,
            uname=uname,
            fans=_as_int(card.get("fans")),
            videos=_as_int((payload.get("data") or {}).get("archive_count")),
        )

    def probe_total(self, mid: str) -> int:
        """Return the current public upload count for ``mid``."""
        payload = self._archive_page(mid, 1)
        return int(((payload.get("data") or {}).get("page") or {}).get("total") or 0)

    def list_uploads(
        self,
        uploader: Uploader,
        date_from: date | None = None,
        date_to: date | None = None,
        on_page: ArchivePageCallback | None = None,
    ) -> tuple[list[SearchHit], int]:
        """Return uploads for ``uploader``, optionally limited by publish date.

        The archive list is newest first. Paging stops once a page is older
        than ``date_from``. The second value is the API total for all uploads.
        ``on_page`` is called after each page with the hits collected so far.
        """
        if date_from is not None and date_to is not None and date_from > date_to:
            raise ValueError(f"Start date {date_from} is after end date {date_to}")
        begin = end = None
        if date_from is not None or date_to is not None:
            start = date_from or date(1970, 1, 1)
            stop = date_to or date.today()
            begin, end = range_bounds(start, stop)

        hits: list[SearchHit] = []
        seen: set[str] = set()
        page = 1
        total = 0
        while True:
            payload = self._archive_page(uploader.mid, page)
            data = payload.get("data") or {}
            page_info = data.get("page") or {}
            total = int(page_info.get("total") or total)
            archives = data.get("archives") or []
            if not archives:
                break
            older_than_window = False
            for item in archives:
                if not isinstance(item, dict):
                    continue
                try:
                    pub_ts = int(item.get("pubdate") or 0)
                except (TypeError, ValueError):
                    continue
                if begin is not None and pub_ts < begin:
                    older_than_window = True
                    continue
                hit = parse_archive_hit(
                    item,
                    author=uploader.uname,
                    begin=begin,
                    end=end,
                )
                if hit is None or hit.video_id in seen:
                    continue
                seen.add(hit.video_id)
                hits.append(hit)
            if on_page is not None:
                on_page(list(hits), page, total)
            if older_than_window:
                break
            # Keep paging until an empty page: Bilibili may silently return
            # fewer items than the requested page size.
            page += 1
            if total and page > total + 1:
                break
            sleep_seconds(self.archive_delay, self.sleeper)
        return hits, total

    def _user_search_page(self, name: str, page: int) -> dict:
        params = {
            "search_type": "bili_user",
            "keyword": name,
            "page": str(page),
        }
        url = f"{SEARCH_URL}?{urllib.parse.urlencode(params)}"
        return self._api_json(
            url,
            label=f"uploader search {name} page {page}",
            referer="https://search.bilibili.com/",
            origin="https://search.bilibili.com",
        )

    def _archive_page(self, mid: str, page: int) -> dict:
        cache_key = (mid, page)
        cached = self._archive_cache.get(cache_key)
        if cached is not None:
            return cached
        params = {
            "mid": mid,
            "keywords": "",
            "ps": str(ARCHIVE_PAGE_SIZE),
            "pn": str(page),
            "orderby": "pubdate",
        }
        url = f"{ARCHIVE_URL}?{urllib.parse.urlencode(params)}"
        payload = self._api_json(
            url,
            label=f"uploader {mid} page {page}",
            referer=f"https://space.bilibili.com/{mid}",
            origin="https://space.bilibili.com",
        )
        self._archive_cache[cache_key] = payload
        return payload

    def _api_json(
        self,
        url: str,
        *,
        label: str,
        referer: str,
        origin: str,
    ) -> dict:
        attempt = 0
        recovered = False
        while True:
            payload = self._request_json(
                url, label=label, referer=referer, origin=origin
            )
            code = payload.get("code")
            if code == 0:
                if recovered:
                    cooldown_after_limit(self.on_status, self.sleeper)
                return payload
            if not is_retryable_api_code(code):
                raise RuntimeError(
                    f"Bilibili request failed for {label}: "
                    f"{payload.get('message') or payload}"
                )
            recovered = True
            attempt += 1
            wait_for_retry(attempt, label, self.on_status, self.sleeper)

    def _request_json(
        self,
        url: str,
        *,
        label: str,
        referer: str,
        origin: str,
    ) -> dict:
        opener = self._ensure_opener()
        body = self._request(opener, url, label=label, referer=referer, origin=origin)
        return self._decode_json(body, url)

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
        self._cookie_jar = jar
        self._request(opener, HOME_URL, label="bilibili home")
        self._request(opener, SEARCH_HOME_URL, label="bilibili search")
        self._ensure_visitor_cookies(opener)
        self._opener = opener
        return opener

    def _ensure_visitor_cookies(self, opener) -> None:
        """Add fingerprint and ticket cookies when the session is still anonymous."""
        jar = self._cookie_jar
        if jar is None:
            return

        def get_json(url: str, label: str) -> dict:
            return self._decode_json(
                self._request(
                    opener,
                    url,
                    label=label,
                    referer=HOME_URL,
                    origin="https://www.bilibili.com",
                    retry=False,
                ),
                url,
            )

        def post_json(url: str, label: str) -> dict:
            return self._decode_json(
                self._request(
                    opener,
                    url,
                    label=label,
                    referer=HOME_URL,
                    origin="https://www.bilibili.com",
                    data=b"",
                    retry=False,
                ),
                url,
            )

        ensure_visitor_cookies(jar, get_json, post_json)

    def _decode_json(self, body: bytes, url: str) -> dict:
        try:
            payload = json.loads(body.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Bilibili returned invalid JSON: {url}") from exc
        if not isinstance(payload, dict):
            raise RuntimeError(f"Bilibili returned a non-object: {url}")
        return payload

    def _request(
        self,
        opener,
        url: str,
        label: str,
        referer: str = "",
        origin: str = "",
        data: bytes | None = None,
        retry: bool = True,
    ) -> bytes:
        if url == HOME_URL:
            headers = document_headers()
        elif url == SEARCH_HOME_URL:
            headers = document_headers(HOME_URL)
        else:
            headers = api_headers(referer, origin=origin)
        request = Request(url, data=data, headers=headers)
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
                if not retry or not is_retryable_http(exc.code):
                    raise RuntimeError(f"Bilibili HTTP {exc.code} for {url}") from exc
            except (
                urllib.error.URLError,
                TimeoutError,
                http.client.HTTPException,
                OSError,
            ) as exc:
                if not retry:
                    raise RuntimeError(f"Bilibili request failed for {url}") from exc
            recovered = True
            attempt += 1
            wait_for_retry(attempt, label, self.on_status, self.sleeper)
            # Keep the same visitor cookies after a 412. Rebuilding the
            # session immediately looks like another anonymous burst.
            request = Request(url, data=data, headers=headers)


def _uploader_from_search(item: dict) -> Uploader | None:
    mid = str(item.get("mid") or "").strip()
    uname = clean_search_text(str(item.get("uname") or ""))
    if not mid or not uname:
        return None
    return Uploader(
        mid=mid,
        uname=uname,
        fans=_as_int(item.get("fans")),
        videos=_as_int(item.get("videos")),
    )


def _unique_uploaders(items: list[Uploader]) -> list[Uploader]:
    unique: list[Uploader] = []
    seen: set[str] = set()
    for item in items:
        if item.mid in seen:
            continue
        seen.add(item.mid)
        unique.append(item)
    return unique


def _as_int(value: object) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0
