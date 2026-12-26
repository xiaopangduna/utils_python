"""Hash and place downloaded video files inside a series task."""

from __future__ import annotations

import hashlib
from pathlib import Path

from .task import relative_video_path, video_file_for

_HASH_CHUNK_SIZE = 1024 * 1024


def sha256_file(path: Path) -> str:
    """Return the SHA-256 hex digest of ``path``."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_HASH_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def video_file_ready(path: Path) -> bool:
    """Return True when ``path`` exists and is non-empty."""
    return path.is_file() and path.stat().st_size > 0


def hashed_video_ready(task_path: Path, file_hash: str) -> bool:
    """Return True when ``videos/{hash}.mp4`` exists and is non-empty."""
    cleaned = file_hash.strip()
    if not cleaned:
        return False
    return video_file_ready(video_file_for(task_path, cleaned))


def place_downloaded_video(task_path: Path, source: Path) -> tuple[str, str]:
    """Move ``source`` to ``videos/{sha256}.mp4`` and return ``(hash, path)``.

    If a file with the same hash already exists, the source copy is deleted
    and the existing file is reused.

    Raises:
        FileNotFoundError: ``source`` is missing.
        RuntimeError: The placed file is missing after the move.
    """
    source = source.expanduser()
    if not source.is_file():
        raise FileNotFoundError(f"Downloaded video does not exist: {source}")
    file_hash = sha256_file(source)
    destination = video_file_for(task_path, file_hash)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if video_file_ready(destination):
        if source.resolve() != destination.resolve():
            source.unlink()
    else:
        source.replace(destination)
    if not video_file_ready(destination):
        raise RuntimeError(f"Hashed video file is missing: {destination}")
    return file_hash, relative_video_path(file_hash)
