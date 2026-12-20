"""Look up lyrics from LRCLIB."""

from __future__ import annotations

from dataclasses import dataclass

from .http import get_json

_SEARCH_URL = "https://lrclib.net/api/search"


@dataclass(frozen=True)
class LyricMatch:
    """Lyrics found for one song."""

    lyrics: str
    synced: bool
    duration_seconds: float
    track_name: str
    artist_name: str


def search_lyrics(
    title: str,
    artist: str,
    duration_seconds: float = 0,
) -> LyricMatch | None:
    """Return synced lyrics when possible, otherwise plain lyrics."""
    payload = get_json(
        _SEARCH_URL,
        {"track_name": title, "artist_name": artist},
    )
    if not payload:
        return None
    best: LyricMatch | None = None
    best_score = -1.0
    for record in payload:
        match = _to_match(record)
        if match is None:
            continue
        score = 2.0 if match.synced else 1.0
        if duration_seconds > 0 and match.duration_seconds > 0:
            score -= abs(match.duration_seconds - duration_seconds) / 100
        if score > best_score:
            best = match
            best_score = score
    return best


def _to_match(record: dict) -> LyricMatch | None:
    synced = (record.get("syncedLyrics") or "").strip()
    plain = (record.get("plainLyrics") or "").strip()
    lyrics = synced or plain
    if not lyrics:
        return None
    duration = record.get("duration") or 0
    return LyricMatch(
        lyrics=lyrics,
        synced=bool(synced),
        duration_seconds=float(duration),
        track_name=str(record.get("trackName") or ""),
        artist_name=str(record.get("artistName") or ""),
    )
