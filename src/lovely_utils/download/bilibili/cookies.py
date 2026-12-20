"""Load and store Bilibili login cookies without printing secret values."""

from __future__ import annotations

import os
from http.cookiejar import Cookie, MozillaCookieJar
from pathlib import Path

COOKIES_ENV = "LOVELY_UTILS_BILIBILI_COOKIES"
DEFAULT_COOKIES_PATH = Path.home() / ".config" / "lovely_utils" / "bilibili-cookies.txt"
_LOGIN_COOKIE_NAMES = frozenset({"SESSDATA", "DedeUserID"})


def default_cookies_path() -> Path:
    """Return the cookies path from the environment, or the user config file."""
    env_value = os.environ.get(COOKIES_ENV)
    if env_value:
        return Path(env_value).expanduser()
    return DEFAULT_COOKIES_PATH


def resolve_cookies_path(cookies: Path | None) -> Path | None:
    """Return an explicit cookies path, or the environment fallback."""
    if cookies is not None:
        return cookies.expanduser()
    env_value = os.environ.get(COOKIES_ENV)
    if not env_value:
        return None
    return Path(env_value).expanduser()


def cookie_names(path: Path) -> set[str]:
    """Return cookie names stored in a Netscape cookies file."""
    names: set[str] = set()
    if not path.is_file():
        return names
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7:
            names.add(parts[5])
    return names


def cookies_look_logged_in(path: Path) -> bool:
    """Return True when the cookies file contains Bilibili login cookies."""
    return _LOGIN_COOKIE_NAMES.issubset(cookie_names(path))


def save_netscape_cookies(cookies: list[Cookie], path: Path) -> Path:
    """Write cookies to ``path`` in Netscape format for yt-dlp."""
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    jar = MozillaCookieJar(str(path))
    for cookie in cookies:
        jar.set_cookie(cookie)
    jar.save(ignore_discard=True, ignore_expires=True)
    path.chmod(0o600)
    return path


def require_cookies_file(cookies: Path | None) -> Path | None:
    """Return ``cookies`` when the file exists.

    Raises:
        FileNotFoundError: A cookies path was given but the file is missing.
    """
    if cookies is None:
        return None
    cookies = cookies.expanduser()
    if not cookies.is_file():
        raise FileNotFoundError(f"Cookies file does not exist: {cookies}")
    return cookies
