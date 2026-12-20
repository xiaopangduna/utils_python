"""Recognize and normalize Bilibili video URLs."""

from urllib.parse import parse_qs, urlparse

_BILIBILI_HOSTS = frozenset(
    {
        "bilibili.com",
        "www.bilibili.com",
        "m.bilibili.com",
        "b23.tv",
        "www.b23.tv",
        "bili2233.cn",
        "www.bili2233.cn",
    }
)


def is_bilibili_url(url: str) -> bool:
    """Return True when ``url`` points at a Bilibili host."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower()
    return host in _BILIBILI_HOSTS or host.endswith(".bilibili.com")


def bilibili_page_index(url: str) -> int | None:
    """Return the 1-based part index from ``?p=``, if present."""
    values = parse_qs(urlparse(url.strip()).query).get("p")
    if not values:
        return None
    try:
        page = int(values[0])
    except ValueError as exc:
        raise ValueError(f"Invalid Bilibili part index in URL: {url}") from exc
    if page < 1:
        raise ValueError(f"Bilibili part index must be >= 1, got {page}: {url}")
    return page
