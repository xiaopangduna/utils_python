"""Normalize, deduplicate, and tag songs for library import."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .filename import (
    collect_audio_files,
    library_filename,
    parse_song_name,
    sort_artists,
)
from .library import apply_dedup, require_keep_decided, resolve_library_dir
from .lyric_search import search_lyrics
from .metadata_search import search_metadata
from .review import (
    KEEP_YES,
    STATUS_APPROVED,
    STATUS_NEED_FIX,
    STATUS_PENDING,
    ReviewRow,
    read_review,
    require_all_reviewed,
    write_review,
)
from .tags import read_audio_tags, write_audio_tags

MetadataLookup = Callable[[str, str, float], object | None]
LyricLookup = Callable[[str, str, float], object | None]


@dataclass(frozen=True)
class TagResult:
    """One tagged file written to the ready-to-library directory."""

    source: Path
    output: Path
    lyrics_found: bool
    note: str


def normalize_songs(
    inputs: list[Path],
    review_path: Path,
    title: str | None = None,
    artist: str | None = None,
) -> list[ReviewRow]:
    """Parse incoming songs and write a review table for human checking."""
    collected = collect_audio_files(inputs)
    if (title or artist) and len(collected.files) != 1:
        raise ValueError("--title and --artist can only override a single file")

    rows: list[ReviewRow] = []
    for path in collected.files:
        tags = read_audio_tags(path)
        parsed = parse_song_name(path, tags.artist, tags.title, tags.album)
        row_artist = artist.strip() if artist else parsed.artist
        row_title = title.strip() if title else parsed.title
        artists_sorted = sort_artists(row_artist) if row_artist else ""
        suffix = path.suffix.lower()
        status = STATUS_PENDING if row_artist and row_title else STATUS_NEED_FIX
        note = parsed.note
        if status == STATUS_NEED_FIX:
            note = _append_note(note, "missing artist or title")
        rows.append(
            ReviewRow(
                source=str(path),
                artist=row_artist,
                title=row_title,
                artists_raw=row_artist,
                artists_sorted=artists_sorted,
                album=parsed.album or tags.album,
                year=tags.year,
                normalized_name=(
                    library_filename(artists_sorted, row_title, suffix)
                    if artists_sorted and row_title
                    else ""
                ),
                status=status,
                note=note,
            )
        )
    write_review(review_path, rows)
    return rows


def dedup_songs(review_path: Path, library: Path | None = None) -> list[ReviewRow]:
    """Compare approved review rows with the master library and this batch."""
    rows = read_review(review_path)
    require_all_reviewed(rows)
    approved = [row for row in rows if row.status == STATUS_APPROVED]
    apply_dedup(approved, resolve_library_dir(library))
    write_review(review_path, rows)
    return rows


def tag_songs(
    review_path: Path,
    save_dir: Path,
    overwrite: bool = False,
    metadata_lookup: MetadataLookup = search_metadata,
    lyric_lookup: LyricLookup = search_lyrics,
) -> list[TagResult]:
    """Copy kept songs, write tags and lyrics, and use library file names."""
    rows = read_review(review_path)
    require_all_reviewed(rows)
    require_keep_decided(rows)
    save_dir.mkdir(parents=True, exist_ok=True)

    results: list[TagResult] = []
    for row in rows:
        if row.status != STATUS_APPROVED or row.keep != KEEP_YES:
            continue
        source = Path(row.source)
        if not source.is_file():
            raise FileNotFoundError(f"Source file does not exist: {source}")
        output = save_dir / row.normalized_name
        if output.exists() and not overwrite:
            raise FileExistsError(f"Output already exists: {output}")
        tags = read_audio_tags(source)
        album = row.album
        year = row.year
        notes: list[str] = []
        try:
            metadata = metadata_lookup(
                row.title, row.artists_sorted, tags.duration_seconds
            )
        except RuntimeError as exc:
            metadata = None
            notes.append(f"metadata lookup failed: {exc}")
        if metadata is not None:
            album = album or getattr(metadata, "album", "")
            year = year or getattr(metadata, "year", "")
        lyrics = ""
        lyrics_found = False
        try:
            lyric_match = lyric_lookup(
                row.title, row.artists_sorted, tags.duration_seconds
            )
        except RuntimeError as exc:
            lyric_match = None
            notes.append(f"lyric lookup failed: {exc}")
        if lyric_match is not None and getattr(lyric_match, "lyrics", ""):
            lyrics = str(lyric_match.lyrics)
            lyrics_found = True
        else:
            notes.append("lyrics_missing")
        shutil.copy2(source, output)
        write_audio_tags(
            output,
            title=row.title,
            artist=row.artists_sorted,
            album=album,
            year=year,
            lyrics=lyrics,
        )
        results.append(
            TagResult(
                source=source,
                output=output,
                lyrics_found=lyrics_found,
                note="; ".join(notes),
            )
        )
    return results


def _append_note(note: str, extra: str) -> str:
    if not note:
        return extra
    if extra in note:
        return note
    return f"{note}; {extra}"
