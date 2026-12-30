"""Build anonymous Bilibili visitor cookies used by public web APIs."""

from __future__ import annotations

import hashlib
import hmac
import time
import uuid
from collections.abc import Callable
from http.cookiejar import Cookie, CookieJar

SPI_URL = "https://api.bilibili.com/x/frontend/finger/spi"
TICKET_URL = "https://api.bilibili.com/bapis/bilibili.api.ticket.v1.Ticket/GenWebTicket"
_TICKET_HMAC_KEY = b"XgwSnGZ1p"
_COOKIE_DOMAIN = ".bilibili.com"
_COOKIE_TTL_SECONDS = 365 * 24 * 3600

JsonGetter = Callable[[str, str], dict]
JsonPoster = Callable[[str, str], dict]


def jar_cookie_names(jar: CookieJar) -> set[str]:
    """Return cookie names currently stored in ``jar``."""
    return {cookie.name for cookie in jar}


def set_jar_cookie(jar: CookieJar, name: str, value: str) -> None:
    """Store one ``.bilibili.com`` cookie in ``jar``."""
    jar.set_cookie(
        Cookie(
            version=0,
            name=name,
            value=value,
            port=None,
            port_specified=False,
            domain=_COOKIE_DOMAIN,
            domain_specified=True,
            domain_initial_dot=True,
            path="/",
            path_specified=True,
            secure=False,
            expires=int(time.time()) + _COOKIE_TTL_SECONDS,
            discard=False,
            comment=None,
            comment_url=None,
            rest={},
            rfc2109=False,
        )
    )


def bili_ticket_hexsign(timestamp: int) -> str:
    """Return the HMAC hex signature for a GenWebTicket timestamp."""
    message = f"ts{timestamp}".encode()
    return hmac.new(_TICKET_HMAC_KEY, message, hashlib.sha256).hexdigest()


def ticket_url(timestamp: int) -> str:
    """Return the GenWebTicket URL for ``timestamp``."""
    hexsign = bili_ticket_hexsign(timestamp)
    return f"{TICKET_URL}?key_id=ec02&hexsign={hexsign}&context[ts]={timestamp}&csrf="


def make_uuid_cookie() -> str:
    """Return a browser-like ``_uuid`` cookie value."""
    stamp = str(int(time.time() * 1000) % 100000).zfill(5)
    return f"{uuid.uuid4()}{stamp}infoc"


def make_lsid_cookie() -> str:
    """Return a browser-like ``b_lsid`` cookie value."""
    return f"{uuid.uuid4().hex[:8].upper()}_{int(time.time() * 1000):X}"


def ensure_visitor_cookies(
    jar: CookieJar,
    get_json: JsonGetter,
    post_json: JsonPoster,
    *,
    now: int | None = None,
) -> None:
    """Fill missing visitor cookies that Bilibili risk control expects.

    Existing login or homepage cookies are kept. Fingerprint and ticket
    requests are best-effort: a failure leaves the rest of the session usable.
    """
    names = jar_cookie_names(jar)
    timestamp = int(time.time() if now is None else now)
    if "buvid3" not in names or "buvid4" not in names:
        _apply_fingerprint(jar, get_json)
        names = jar_cookie_names(jar)
    if "b_nut" not in names:
        set_jar_cookie(jar, "b_nut", str(timestamp))
    if "_uuid" not in names:
        set_jar_cookie(jar, "_uuid", make_uuid_cookie())
    if "b_lsid" not in names:
        set_jar_cookie(jar, "b_lsid", make_lsid_cookie())
    if "buvid_fp" not in names:
        set_jar_cookie(jar, "buvid_fp", uuid.uuid4().hex)
    if "bili_ticket" not in names:
        _apply_ticket(jar, post_json, timestamp)


def _apply_fingerprint(jar: CookieJar, get_json: JsonGetter) -> None:
    try:
        payload = get_json(SPI_URL, "bilibili fingerprint")
    except (RuntimeError, ValueError, OSError):
        return
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return
    buvid3 = str(data.get("b_3") or "").strip()
    buvid4 = str(data.get("b_4") or "").strip()
    names = jar_cookie_names(jar)
    if buvid3 and "buvid3" not in names:
        set_jar_cookie(jar, "buvid3", buvid3)
    if buvid4 and "buvid4" not in names:
        set_jar_cookie(jar, "buvid4", buvid4)


def _apply_ticket(jar: CookieJar, post_json: JsonPoster, timestamp: int) -> None:
    try:
        payload = post_json(ticket_url(timestamp), "bilibili web ticket")
    except (RuntimeError, ValueError, OSError):
        return
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return
    ticket = str(data.get("ticket") or "").strip()
    if not ticket:
        return
    created_at = _as_int(data.get("created_at"), timestamp)
    ttl = _as_int(data.get("ttl"), 3 * 24 * 3600)
    set_jar_cookie(jar, "bili_ticket", ticket)
    set_jar_cookie(jar, "bili_ticket_expires", str(created_at + ttl))


def _as_int(value: object, default: int) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
