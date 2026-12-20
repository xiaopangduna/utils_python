"""Scan the master library and mark duplicate songs."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .filename import (
    AUDIO_SUFFIXES,
    dedup_key,
    library_filename,
    normalize_title,
    parse_filename,
    sort_artists,
)
from .review import KEEP_NO, KEEP_PENDING, KEEP_YES, ReviewRow
from .tags import read_audio_tags

DEDUP_NEW = "new"
DEDUP_DUPLICATE = "duplicate"
DEDUP_UPGRADE = "upgrade"
DEDUP_BATCH = "batch_duplicate"


@dataclass(frozen=True)
class LibrarySong:
    """One song already stored in the master library."""

    path: Path
    artist: str
    title: str
    artists_sorted: str
    key: str


def resolve_library_dir(library: Path | None) -> Path:
    """Return an explicit library path, or the default master library."""
    if library is not None:
        path = library.expanduser()
        if not path.is_dir():
            raise FileNotFoundError(f"Library directory does not exist: {path}")
        return path
    for candidate in default_library_candidates():
        if candidate.is_dir():
            return candidate
    raise FileNotFoundError(
        "Library directory does not exist. Pass --library or set "
        "LOVELY_UTILS_MUSIC_LIBRARY."
    )


def default_library_candidates() -> list[Path]:
    """Return known library locations, including the WSL mount of the E: drive."""
    import os

    candidates: list[Path] = []
    env_value = os.environ.get("LOVELY_UTILS_MUSIC_LIBRARY")
    if env_value:
        candidates.append(Path(env_value).expanduser())
    candidates.extend(
        [
            Path("/mnt/e/A_All-File/0-娱乐类文件/Music/songs"),
            Path(r"E:\A_All-File\0-娱乐类文件\Music\songs"),
        ]
    )
    return candidates


def scan_library(library_dir: Path) -> dict[str, list[LibrarySong]]:
    """Index library files by sorted artist plus title."""
    index: dict[str, list[LibrarySong]] = {}
    for path in sorted(library_dir.iterdir(), key=lambda item: item.name):
        if not path.is_file() or path.suffix.lower() not in AUDIO_SUFFIXES:
            continue
        song = _library_song(path)
        index.setdefault(song.key, []).append(song)
    return index


def apply_dedup(rows: list[ReviewRow], library_dir: Path) -> list[ReviewRow]:
    """Fill dedup columns using approved artist and title values."""
    library = scan_library(library_dir)
    seen_batch: dict[str, ReviewRow] = {}
    for row in rows:
        _refresh_normalized_fields(row)
        matches = library.get(dedup_key(row.artists_sorted, row.title), [])
        if matches:
            match = _preferred_library_match(matches)
            row.library_match = str(match.path)
            row.name_order_differs = (
                "yes" if match.artist != row.artists_sorted else "no"
            )
            if _is_upgrade(row, match):
                row.dedup_status = DEDUP_UPGRADE
                row.keep = KEEP_PENDING
                row.note = _append_note(row.note, "library has MP3, incoming is FLAC")
            else:
                row.dedup_status = DEDUP_DUPLICATE
                row.keep = KEEP_NO
            continue

        key = dedup_key(row.artists_sorted, row.title)
        previous = seen_batch.get(key)
        if previous is not None:
            row.library_match = previous.source
            row.name_order_differs = (
                "yes" if previous.artist != previous.artists_sorted else "no"
            )
            if _incoming_upgrade(previous, row):
                previous.dedup_status = DEDUP_BATCH
                previous.keep = KEEP_NO
                previous.note = _append_note(
                    previous.note, "same song in this batch, FLAC kept"
                )
                row.dedup_status = DEDUP_NEW
                row.keep = KEEP_YES
                seen_batch[key] = row
            else:
                row.dedup_status = DEDUP_BATCH
                row.keep = KEEP_NO
            continue

        row.library_match = ""
        row.dedup_status = DEDUP_NEW
        row.keep = KEEP_YES
        row.name_order_differs = "no"
        seen_batch[key] = row
    return rows


def require_keep_decided(rows: list[ReviewRow]) -> None:
    """Reject tagging while any kept decision is still pending."""
    pending = [row.source for row in rows if row.keep == KEEP_PENDING or not row.keep]
    if pending:
        raise ValueError(
            f"{len(pending)} row(s) still need a keep decision. "
            "Set keep to yes or no after reviewing duplicates."
        )


def _library_song(path: Path) -> LibrarySong:
    tags = read_audio_tags(path)
    parsed = parse_filename(path.stem)
    artist = tags.artist or parsed.artist
    title = tags.title or parsed.title
    artists_sorted = sort_artists(artist)
    return LibrarySong(
        path=path,
        artist=artist,
        title=title,
        artists_sorted=artists_sorted,
        key=dedup_key(artists_sorted, title),
    )


def _refresh_normalized_fields(row: ReviewRow) -> None:
    row.title = normalize_title(row.title)
    row.artists_raw = row.artist
    row.artists_sorted = sort_artists(row.artist)
    suffix = Path(row.source).suffix.lower() or ".mp3"
    row.normalized_name = library_filename(row.artists_sorted, row.title, suffix)
    if not row.artists_sorted or not row.title:
        raise ValueError(f"Approved row is missing artist or title: {row.source}")


def _preferred_library_match(matches: list[LibrarySong]) -> LibrarySong:
    flac = [song for song in matches if song.path.suffix.lower() == ".flac"]
    return flac[0] if flac else matches[0]


def _is_upgrade(row: ReviewRow, match: LibrarySong) -> bool:
    incoming = Path(row.source).suffix.lower()
    existing = match.path.suffix.lower()
    return incoming == ".flac" and existing == ".mp3"


def _incoming_upgrade(previous: ReviewRow, current: ReviewRow) -> bool:
    return (
        Path(previous.source).suffix.lower() == ".mp3"
        and Path(current.source).suffix.lower() == ".flac"
    )


def _append_note(note: str, extra: str) -> str:
    if not note:
        return extra
    if extra in note:
        return note
    return f"{note}; {extra}"
