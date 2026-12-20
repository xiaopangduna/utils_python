"""Read and write MP3 and FLAC tags, including embedded lyrics."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from mutagen.flac import FLAC
from mutagen.id3 import ID3, TALB, TDRC, TIT2, TPE1, USLT, ID3NoHeaderError
from mutagen.mp3 import MP3


@dataclass(frozen=True)
class AudioTags:
    """Tags and duration read from one audio file."""

    title: str
    artist: str
    album: str
    year: str
    lyrics: str
    duration_seconds: float


def read_audio_tags(path: Path) -> AudioTags:
    """Read common tags from an MP3 or FLAC file."""
    suffix = path.suffix.lower()
    if suffix == ".flac":
        audio = FLAC(path)
        return AudioTags(
            title=_first(audio.get("title")),
            artist=_first(audio.get("artist")),
            album=_first(audio.get("album")),
            year=_year(_first(audio.get("date"))),
            lyrics=_first(audio.get("lyrics")),
            duration_seconds=float(audio.info.length or 0),
        )
    if suffix == ".mp3":
        audio = MP3(path)
        tags = audio.tags
        lyrics = ""
        year = ""
        title = ""
        artist = ""
        album = ""
        if tags is not None:
            title = _id3_text(tags.get("TIT2"))
            artist = _id3_text(tags.get("TPE1"))
            album = _id3_text(tags.get("TALB"))
            year = _year(_id3_text(tags.get("TDRC")))
            lyrics = _id3_lyrics(tags)
        return AudioTags(
            title=title,
            artist=artist,
            album=album,
            year=year,
            lyrics=lyrics,
            duration_seconds=float(audio.info.length or 0),
        )
    raise ValueError(f"Not an MP3 or FLAC file: {path}")


def write_audio_tags(
    path: Path,
    title: str,
    artist: str,
    album: str,
    year: str,
    lyrics: str,
) -> None:
    """Write library tags and embedded lyrics into an MP3 or FLAC file."""
    suffix = path.suffix.lower()
    if suffix == ".flac":
        audio = FLAC(path)
        audio["title"] = title
        audio["artist"] = artist
        if album:
            audio["album"] = album
        if year:
            audio["date"] = year
        if lyrics:
            audio["lyrics"] = lyrics
        audio.save()
        return
    if suffix == ".mp3":
        try:
            tags = ID3(path)
        except ID3NoHeaderError:
            tags = ID3()
        tags["TIT2"] = TIT2(encoding=3, text=title)
        tags["TPE1"] = TPE1(encoding=3, text=artist)
        if album:
            tags["TALB"] = TALB(encoding=3, text=album)
        if year:
            tags["TDRC"] = TDRC(encoding=3, text=year)
        if lyrics:
            tags.delall("USLT")
            tags.add(USLT(encoding=3, lang="XXX", desc="", text=lyrics))
        tags.save(path)
        return
    raise ValueError(f"Not an MP3 or FLAC file: {path}")


def _first(values: list[str] | None) -> str:
    if not values:
        return ""
    return str(values[0]).strip()


def _id3_text(frame: object | None) -> str:
    if frame is None:
        return ""
    text = getattr(frame, "text", None)
    if not text:
        return ""
    return str(text[0]).strip()


def _id3_lyrics(tags: ID3) -> str:
    for frame in tags.getall("USLT"):
        text = getattr(frame, "text", "")
        if text:
            return str(text)
    return ""


def _year(value: str) -> str:
    digits = "".join(char for char in value if char.isdigit())
    return digits[:4]
