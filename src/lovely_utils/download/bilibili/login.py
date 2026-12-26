"""Bilibili QR-code login for the authenticated download path."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from http.cookiejar import Cookie, CookieJar, MozillaCookieJar
from pathlib import Path
from urllib.request import HTTPCookieProcessor, Request, build_opener

import qrcode

from .browser import api_headers, document_headers
from .cookies import (
    cookies_look_logged_in,
    default_cookies_path,
    save_netscape_cookies,
)

GENERATE_URL = "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
POLL_URL = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
NAV_URL = "https://api.bilibili.com/x/web-interface/nav"
HOME_URL = "https://www.bilibili.com/"
QR_TTL_SECONDS = 180
POLL_INTERVAL_SECONDS = 2
POLL_SUCCESS = 0
POLL_EXPIRED = 86038
POLL_SCANNED = 86090
POLL_WAITING = 86101

StatusCallback = Callable[[str], None]


def _headers() -> dict[str, str]:
    return api_headers("https://www.bilibili.com/", origin="https://www.bilibili.com")


def _browser_opener(cookie_jar: CookieJar | None = None):
    """Open a cookie-backed session and visit the homepage first."""
    jar = cookie_jar if cookie_jar is not None else CookieJar()
    opener = build_opener(HTTPCookieProcessor(jar))
    request = Request(HOME_URL, headers=document_headers())
    try:
        with opener.open(request, timeout=15) as response:
            response.read()
    except (urllib.error.URLError, TimeoutError, OSError):
        pass
    return opener, jar


def _open_json(opener, url: str) -> tuple[dict, CookieJar]:
    request = Request(url, headers=_headers())
    try:
        with opener.open(request, timeout=15) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Bilibili login request failed: {url}: {exc}") from exc
    cookie_jar = CookieJar()
    for handler in opener.handlers:
        if isinstance(handler, HTTPCookieProcessor):
            cookie_jar = handler.cookiejar
            break
    return payload, cookie_jar


def generate_qr_login() -> tuple[str, str]:
    """Return ``(login_url, qrcode_key)`` for a new Bilibili QR login."""
    opener, _ = _browser_opener()
    payload, _ = _open_json(opener, GENERATE_URL)
    if payload.get("code") != 0:
        raise RuntimeError(
            f"Failed to create Bilibili login QR: {payload.get('message') or payload}"
        )
    data = payload.get("data") or {}
    login_url = str(data.get("url") or "")
    qrcode_key = str(data.get("qrcode_key") or "")
    if not login_url or not qrcode_key:
        raise RuntimeError("Bilibili login QR response is missing url or qrcode_key")
    return login_url, qrcode_key


def render_qr_ascii(login_url: str) -> str:
    """Return a terminal QR code for ``login_url``."""
    qr = qrcode.QRCode(border=1)
    qr.add_data(login_url)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    lines = ["".join("██" if cell else "  " for cell in row) for row in matrix]
    return "\n".join(lines)


def save_qr_png(login_url: str, path: Path) -> Path:
    """Write a PNG QR code for ``login_url``."""
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    image = qrcode.make(login_url)
    image.save(path)
    return path


def poll_qr_login(qrcode_key: str) -> tuple[int, str, list[Cookie]]:
    """Poll one QR login state.

    Returns:
        Status code, status message, and cookies received on success.
    """
    query = urllib.parse.urlencode({"qrcode_key": qrcode_key})
    opener, cookie_jar = _browser_opener()
    payload, cookie_jar = _open_json(opener, f"{POLL_URL}?{query}")
    data = payload.get("data") or {}
    status = int(
        data.get("code") if data.get("code") is not None else payload.get("code") or -1
    )
    message = str(data.get("message") or payload.get("message") or "")
    cookies = list(cookie_jar)
    if status == POLL_SUCCESS and not cookies:
        cookies = _cookies_from_login_url(str(data.get("url") or ""))
    return status, message, cookies


def _cookies_from_login_url(login_url: str) -> list[Cookie]:
    """Build cookies from the cross-domain login URL when Set-Cookie is empty."""
    if not login_url:
        return []
    query = urllib.parse.parse_qs(urllib.parse.urlparse(login_url).query)
    cookies: list[Cookie] = []
    for name in ("SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5"):
        values = query.get(name)
        if not values:
            continue
        cookies.append(
            Cookie(
                version=0,
                name=name,
                value=values[0],
                port=None,
                port_specified=False,
                domain=".bilibili.com",
                domain_specified=True,
                domain_initial_dot=True,
                path="/",
                path_specified=True,
                secure=True,
                expires=None,
                discard=False,
                comment=None,
                comment_url=None,
                rest={},
            )
        )
    return cookies


def cookies_are_valid(cookies_path: Path) -> bool:
    """Return True when ``cookies_path`` still represents a logged-in session."""
    cookies_path = cookies_path.expanduser()
    if not cookies_path.is_file() or not cookies_look_logged_in(cookies_path):
        return False
    jar = CookieJar()
    mozilla_jar = MozillaCookieJar(str(cookies_path))
    try:
        mozilla_jar.load(ignore_discard=True, ignore_expires=True)
    except OSError:
        return False
    for cookie in mozilla_jar:
        jar.set_cookie(cookie)
    opener, _ = _browser_opener(jar)
    try:
        payload, _ = _open_json(opener, NAV_URL)
    except RuntimeError:
        return False
    data = payload.get("data") or {}
    return bool(data.get("isLogin"))


def login_with_qr(
    cookies_path: Path | None = None,
    qr_png_path: Path | None = None,
    on_status: StatusCallback | None = None,
    timeout_seconds: int = QR_TTL_SECONDS,
) -> Path:
    """Log in by QR code and save cookies.

    Raises:
        RuntimeError: The QR code expires, login fails, or the request fails.
    """
    target = (cookies_path or default_cookies_path()).expanduser()
    login_url, qrcode_key = generate_qr_login()
    png_path = qr_png_path or (Path.cwd() / "tmp" / "bilibili-login-qr.png")
    save_qr_png(login_url, png_path)
    if on_status is not None:
        on_status(f"Scan the QR code with the Bilibili app. Image: {png_path}")
        if qr_png_path is None:
            on_status(render_qr_ascii(login_url))

    deadline = time.monotonic() + timeout_seconds
    last_message = ""
    while time.monotonic() < deadline:
        status, message, cookies = poll_qr_login(qrcode_key)
        if message and message != last_message and on_status is not None:
            on_status(message)
            last_message = message
        if status == POLL_SUCCESS:
            if not cookies:
                raise RuntimeError("Bilibili login succeeded but returned no cookies")
            save_netscape_cookies(cookies, target)
            if on_status is not None:
                on_status(f"Login saved to {target}")
            return target
        if status == POLL_EXPIRED:
            raise RuntimeError("Bilibili login QR code expired")
        if status not in {POLL_WAITING, POLL_SCANNED, POLL_SUCCESS}:
            raise RuntimeError(f"Bilibili login failed: {message or status}")
        time.sleep(POLL_INTERVAL_SECONDS)
    raise RuntimeError("Bilibili login timed out")


def ensure_bilibili_login(
    cookies_path: Path | None = None,
    on_status: StatusCallback | None = None,
    relogin: bool = False,
    qr_png_path: Path | None = None,
) -> Path:
    """Return a logged-in cookies file, running QR login when needed."""
    target = (cookies_path or default_cookies_path()).expanduser()
    if not relogin and target.is_file() and cookies_are_valid(target):
        if on_status is not None:
            on_status(f"Using saved Bilibili login: {target}")
        return target
    return login_with_qr(
        target,
        qr_png_path=qr_png_path,
        on_status=on_status,
    )
