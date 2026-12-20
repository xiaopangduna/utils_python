"""Parse, normalize, and collect song file names."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from pypinyin import lazy_pinyin

AUDIO_SUFFIXES = frozenset({".mp3", ".flac"})
ARTIST_SEPARATOR = ", "
NAME_SEPARATOR = " - "
LANGUAGE_SUFFIXES = ("粤语", "国语", "日语")

_LIBRARY_NAME_RE = re.compile(r"^(?P<artist>.+?) - (?P<title>.+)$")
_BRACKET_PREFIX_RE = re.compile(r"【[^】]*】")
_SQUARE_BLOCK_RE = re.compile(r"\[[^\]]*\]")
_BOOK_TITLE_RE = re.compile(
    r"(?P<artist>.+?)(?:原唱|演唱|主唱|合唱)?《(?P<title>[^》]+)》"
)
_ALBUM_RE = re.compile(r"所属专辑《([^》]+)》")
_ARTIST_SPLIT_RE = re.compile(
    r"\s*(?:,|，|、|/|&| feat\.? | Feat\.? | FEAT\.? )\s*",
    re.IGNORECASE,
)
_INVALID_FILENAME_RE = re.compile(r'[\\/:*?"<>|]')
_SPACE_RE = re.compile(r"\s+")
_LIVE_NOTE_RE = re.compile(
    r"\s*[\(（\[]?(?:Live|LIVE|live|现场|演唱會|演唱会)[^\)）\]]*[\)）\]]?\s*$"
)


@dataclass(frozen=True)
class AudioInputs:
    """Audio files selected from files and directories, in input order."""

    files: list[Path]
    empty_directories: list[Path]


@dataclass(frozen=True)
class ParsedSongName:
    """Artist, title, and album guessed from tags or a file name."""

    artist: str
    title: str
    album: str
    note: str


def collect_audio_files(inputs: list[Path]) -> AudioInputs:
    """Resolve files and one-level directories into a deduplicated audio list."""
    files: list[Path] = []
    empty_directories: list[Path] = []
    seen: set[Path] = set()

    def add(path: Path) -> None:
        resolved = path.resolve()
        if resolved in seen:
            return
        seen.add(resolved)
        files.append(resolved)

    for raw in inputs:
        path = raw.expanduser()
        if not path.exists():
            raise FileNotFoundError(f"Path does not exist: {path}")
        if path.is_file():
            if path.suffix.lower() not in AUDIO_SUFFIXES:
                raise ValueError(f"Not an MP3 or FLAC file: {path}")
            add(path)
            continue
        if path.is_dir():
            children = sorted(
                (
                    child
                    for child in path.iterdir()
                    if child.is_file() and child.suffix.lower() in AUDIO_SUFFIXES
                ),
                key=lambda child: child.name,
            )
            if not children:
                empty_directories.append(path)
                continue
            for child in children:
                add(child)
            continue
        raise ValueError(f"Not a file or directory: {path}")

    if not files:
        raise FileNotFoundError("No MP3 or FLAC files found")
    return AudioInputs(files=files, empty_directories=empty_directories)


def parse_song_name(
    path: Path,
    tag_artist: str = "",
    tag_title: str = "",
    tag_album: str = "",
) -> ParsedSongName:
    """Prefer existing tags, then parse the file name."""
    artist = normalize_artist_text(tag_artist)
    title = normalize_title(tag_title)
    album = tag_album.strip()
    notes: list[str] = []
    if artist and title:
        notes.append("from tags")
        title = apply_language_suffix(title, path.stem)
        return ParsedSongName(artist, title, album, "; ".join(notes))

    parsed = parse_filename(path.stem)
    artist = artist or parsed.artist
    title = title or parsed.title
    album = album or parsed.album
    if parsed.note:
        notes.append(parsed.note)
    title = apply_language_suffix(title, path.stem)
    return ParsedSongName(artist, title, album, "; ".join(notes))


def parse_filename(stem: str) -> ParsedSongName:
    """Guess artist, title, and album from a raw file stem."""
    library_match = _LIBRARY_NAME_RE.match(stem.strip())
    if library_match:
        return ParsedSongName(
            artist=normalize_artist_text(library_match.group("artist")),
            title=normalize_title(library_match.group("title")),
            album="",
            note="from library file name",
        )

    album_match = _ALBUM_RE.search(stem)
    album = album_match.group(1).strip() if album_match else ""
    cleaned = _BRACKET_PREFIX_RE.sub("", stem)
    cleaned = _SQUARE_BLOCK_RE.sub("", cleaned).strip()
    book_match = _BOOK_TITLE_RE.search(cleaned)
    if book_match:
        artist = normalize_artist_text(book_match.group("artist"))
        title = normalize_title(book_match.group("title"))
        artist = _strip_artist_noise(artist)
        if artist and title:
            return ParsedSongName(artist, title, album, "from file name")
    return ParsedSongName("", "", album, "could not parse file name")


def normalize_artist_text(artist: str) -> str:
    """Split artists and join them with the library separator, without sorting."""
    names = split_artists(artist)
    return ARTIST_SEPARATOR.join(names)


def split_artists(artist: str) -> list[str]:
    """Split a raw artist field into unique names, keeping first-seen order."""
    names: list[str] = []
    seen: set[str] = set()
    for part in _ARTIST_SPLIT_RE.split(artist.replace("\u3000", " ")):
        name = _SPACE_RE.sub(" ", part).strip(" -_")
        if not name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        names.append(name)
    return names


def sort_artists(artist: str) -> str:
    """Return artists in a stable order so swapped credits still match."""
    names = split_artists(artist)
    names.sort(key=artist_sort_key)
    return ARTIST_SEPARATOR.join(names)


def artist_sort_key(name: str) -> tuple[str, str]:
    """Sort Chinese names by pinyin and Latin names by lowercase text."""
    pinyin = "".join(lazy_pinyin(name)).casefold()
    return (pinyin, name.casefold())


def normalize_title(title: str) -> str:
    """Keep the song title itself and drop common live-version notes."""
    text = _SPACE_RE.sub(" ", title.replace("\u3000", " ")).strip()
    text = _LIVE_NOTE_RE.sub("", text).strip()
    return text


def apply_language_suffix(title: str, stem: str) -> str:
    """Append a language suffix when the source name clearly marks one."""
    if not title:
        return title
    for language in LANGUAGE_SUFFIXES:
        marker = f"({language})"
        if marker in title:
            return title
        if language in stem or language in title:
            base = title.replace(f"（{language}）", "").replace(language, "").strip()
            return f"{base} {marker}".strip()
    return title


def library_filename(artists_sorted: str, title: str, suffix: str) -> str:
    """Build ``歌手 - 歌名.ext`` and replace characters illegal in file names."""
    stem = f"{artists_sorted}{NAME_SEPARATOR}{title}"
    safe = _INVALID_FILENAME_RE.sub("_", stem).strip(" .")
    return f"{safe}{suffix.lower()}"


def dedup_key(artists_sorted: str, title: str) -> str:
    """Return the identity used to compare songs across files and the library."""
    return f"{artists_sorted.casefold()}{NAME_SEPARATOR}{title.casefold()}"


def _strip_artist_noise(artist: str) -> str:
    text = artist
    for token in ("原唱", "演唱", "主唱", "合唱"):
        text = text.replace(token, "")
    return normalize_artist_text(text)
