"""Browser-like HTTP headers for Bilibili requests."""

from __future__ import annotations

CHROME_VERSION = "131"
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    f"Chrome/{CHROME_VERSION}.0.0.0 Safari/537.36"
)
_SEC_CH_UA = (
    f'"Google Chrome";v="{CHROME_VERSION}", '
    f'"Chromium";v="{CHROME_VERSION}", '
    '"Not_A Brand";v="24"'
)


def document_headers(referer: str | None = None) -> dict[str, str]:
    """Return headers for a top-level HTML navigation."""
    first_visit = referer is None
    return _base_headers(
        accept=(
            "text/html,application/xhtml+xml,application/xml;q=0.9,"
            "image/avif,image/webp,image/apng,*/*;q=0.8"
        ),
        referer=referer,
        fetch_dest="document",
        fetch_mode="navigate",
        fetch_site="none" if first_visit else "same-site",
        upgrade_insecure=True,
    )


def api_headers(
    referer: str,
    origin: str | None = None,
) -> dict[str, str]:
    """Return headers for a same-site JSON API request."""
    headers = _base_headers(
        accept="application/json, text/plain, */*",
        referer=referer,
        fetch_dest="empty",
        fetch_mode="cors",
        fetch_site="same-site",
    )
    headers["Origin"] = origin or _origin_from_referer(referer)
    return headers


def image_headers(referer: str = "https://www.bilibili.com") -> dict[str, str]:
    """Return headers for a cover or thumbnail image request."""
    return _base_headers(
        accept="image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
        referer=referer,
        fetch_dest="image",
        fetch_mode="no-cors",
        fetch_site="cross-site",
    )


def _base_headers(
    *,
    accept: str,
    referer: str | None,
    fetch_dest: str,
    fetch_mode: str,
    fetch_site: str,
    upgrade_insecure: bool = False,
) -> dict[str, str]:
    headers = {
        "User-Agent": BROWSER_USER_AGENT,
        "Accept": accept,
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "sec-ch-ua": _SEC_CH_UA,
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
        "Sec-Fetch-Dest": fetch_dest,
        "Sec-Fetch-Mode": fetch_mode,
        "Sec-Fetch-Site": fetch_site,
    }
    if referer:
        headers["Referer"] = referer
    if upgrade_insecure:
        headers["Upgrade-Insecure-Requests"] = "1"
        headers["Sec-Fetch-User"] = "?1"
    return headers


def _origin_from_referer(referer: str) -> str:
    if referer.startswith("https://search.bilibili.com"):
        return "https://search.bilibili.com"
    return "https://www.bilibili.com"
