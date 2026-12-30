"""Shared pacing and retry helpers for Bilibili search and download."""

from __future__ import annotations

import time
from collections.abc import Callable

StatusCallback = Callable[[str], None]
Sleeper = Callable[[float], None]

PAGE_DELAY_SECONDS = 3.0
UP_ARCHIVE_PAGE_DELAY_SECONDS = 15.0
SEARCH_DELAY_SECONDS = 5.0
KEYWORD_DELAY_SECONDS = 8.0
COVER_DELAY_SECONDS = 1.0
COVER_WORKERS = 2
DOWNLOAD_DELAY_SECONDS = 10.0
COOLDOWN_AFTER_LIMIT_SECONDS = 30.0
BACKOFF_SECONDS = (30.0, 60.0, 120.0, 300.0, 600.0)
NETWORK_BACKOFF_SECONDS = (2.0, 4.0, 8.0, 15.0, 30.0)

RETRYABLE_HTTP_CODES = frozenset({412, 429, 500, 502, 503, 504})
RETRYABLE_API_CODES = frozenset({-352, -412, -509, -799})
_RETRYABLE_MARKERS = (
    "http 412",
    "http error 412",
    "error 412",
    "status 412",
    "http 429",
    "http error 429",
    "error 429",
    "http 500",
    "http 502",
    "http 503",
    "http 504",
    "timed out",
    "timeout",
    "temporarily unavailable",
    "connection reset",
    "urlopen error",
    "remote end closed",
)


def sleep_seconds(seconds: float, sleeper: Sleeper | None = None) -> None:
    """Sleep for ``seconds`` when the delay is positive."""
    if seconds <= 0:
        return
    (sleeper or time.sleep)(seconds)


def backoff_seconds(attempt: int) -> float:
    """Return the wait time for retry ``attempt``, starting at 1."""
    if attempt <= 1:
        return BACKOFF_SECONDS[0]
    index = min(attempt - 1, len(BACKOFF_SECONDS) - 1)
    return BACKOFF_SECONDS[index]


def network_backoff_seconds(attempt: int) -> float:
    """Return a short wait for DNS, timeout, and connection errors."""
    if attempt <= 1:
        return NETWORK_BACKOFF_SECONDS[0]
    index = min(attempt - 1, len(NETWORK_BACKOFF_SECONDS) - 1)
    return NETWORK_BACKOFF_SECONDS[index]


def is_retryable_http(code: int) -> bool:
    """Return True when an HTTP status should be retried after waiting."""
    return code in RETRYABLE_HTTP_CODES or code >= 500


def is_retryable_api_code(code: object) -> bool:
    """Return True when a Bilibili JSON ``code`` is a temporary block."""
    try:
        return int(code) in RETRYABLE_API_CODES
    except (TypeError, ValueError):
        return False


def is_retryable_error(exc: BaseException) -> bool:
    """Return True when ``exc`` looks like a temporary network or rate-limit error."""
    text = str(exc).lower()
    return any(marker in text for marker in _RETRYABLE_MARKERS)


def wait_for_retry(
    attempt: int,
    label: str,
    on_status: StatusCallback | None = None,
    sleeper: Sleeper | None = None,
    *,
    rate_limited: bool = True,
    reason: str = "",
) -> float:
    """Wait with backoff and report the retry. Return the waited seconds."""
    delay = (
        backoff_seconds(attempt) if rate_limited else network_backoff_seconds(attempt)
    )
    if on_status is not None:
        prefix = "rate limited" if rate_limited else "temporary error"
        detail = f" ({reason})" if reason else ""
        on_status(f"{prefix}{detail}, wait {int(delay)}s, retry {label}")
    sleep_seconds(delay, sleeper)
    return delay


def cooldown_after_limit(
    on_status: StatusCallback | None = None,
    sleeper: Sleeper | None = None,
) -> None:
    """Pause briefly after a recovered rate-limit before continuing."""
    if on_status is not None:
        on_status(f"recovered, cooldown {int(COOLDOWN_AFTER_LIMIT_SECONDS)}s")
    sleep_seconds(COOLDOWN_AFTER_LIMIT_SECONDS, sleeper)


def call_with_retry(
    action: Callable[[], object],
    label: str,
    on_status: StatusCallback | None = None,
    sleeper: Sleeper | None = None,
) -> object:
    """Run ``action`` until it succeeds or raises a non-retryable error."""
    attempt = 0
    recovered = False
    while True:
        try:
            result = action()
        except (FileNotFoundError, ValueError):
            raise
        except RuntimeError as exc:
            if not is_retryable_error(exc):
                raise
            recovered = True
            attempt += 1
            wait_for_retry(attempt, label, on_status=on_status, sleeper=sleeper)
            continue
        if recovered:
            cooldown_after_limit(on_status=on_status, sleeper=sleeper)
        return result
