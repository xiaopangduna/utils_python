"""Look up album and year from MusicBrainz."""

from __future__ import annotations

from dataclasses import dataclass

from .http import get_json

_SEARCH_URL = "https://musicbrainz.org/ws/2/recording/"


@dataclass(frozen=True)
class MetadataMatch:
    """Album and year guessed for one song."""

    album: str
    year: str
    duration_seconds: float


def search_metadata(
    title: str,
    artist: str,
    duration_seconds: float = 0,
) -> MetadataMatch | None:
    """Return the closest MusicBrainz recording for ``title`` and ``artist``."""
    query = f'recording:"{title}" AND artist:"{artist}"'
    payload = get_json(
        _SEARCH_URL,
        {"query": query, "fmt": "json", "limit": "8"},
    )
    if not payload:
        return None
    recordings = payload.get("recordings") or []
    best: MetadataMatch | None = None
    best_score = -1.0
    for recording in recordings:
        match = _to_match(recording)
        score = float(recording.get("score") or 0)
        if duration_seconds > 0 and match.duration_seconds > 0:
            score -= abs(match.duration_seconds - duration_seconds)
        if score > best_score:
            best = match
            best_score = score
    return best


def _to_match(recording: dict) -> MetadataMatch:
    releases = recording.get("releases") or []
    album = ""
    year = _year(str(recording.get("first-release-date") or ""))
    if releases:
        album = str(releases[0].get("title") or "")
        year = _year(str(releases[0].get("date") or "")) or year
    length_ms = recording.get("length") or 0
    duration = float(length_ms) / 1000 if length_ms else 0.0
    return MetadataMatch(album=album, year=year, duration_seconds=duration)


def _year(value: str) -> str:
    digits = "".join(char for char in value if char.isdigit())
    return digits[:4]
