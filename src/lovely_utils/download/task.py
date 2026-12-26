"""Resolve series task directories."""

from __future__ import annotations

from pathlib import Path

CATALOG_NAME = "catalog.sqlite"
COVERS_DIRNAME = "covers"
VIDEOS_DIRNAME = "videos"
INCOMING_DIRNAME = ".incoming"
LOGIN_QR_NAME = "login-qr.png"
_INITIALIZABLE_TASK_ENTRIES = frozenset(
    {
        COVERS_DIRNAME,
        VIDEOS_DIRNAME,
        LOGIN_QR_NAME,
        f"{CATALOG_NAME}-wal",
        f"{CATALOG_NAME}-shm",
    }
)


def resolve_task_dir(task_path: Path) -> Path:
    """Return the task directory.

    Raises:
        ValueError: ``task_path`` is an existing file, or looks like a
            workbook or sqlite file.
    """
    path = task_path.expanduser()
    if path.suffix.lower() in {".xlsx", ".sqlite"}:
        raise ValueError(f"Task must be a directory: {task_path}")
    if path.exists() and not path.is_dir():
        raise ValueError(f"Task must be a directory: {task_path}")
    return path


def catalog_db_path(task_path: Path) -> Path:
    """Return ``catalog.sqlite`` inside the resolved task directory."""
    return resolve_task_dir(task_path) / CATALOG_NAME


def cover_dir_for(task_path: Path) -> Path:
    """Return the cover cache directory for a series task."""
    return resolve_task_dir(task_path) / COVERS_DIRNAME


def video_dir_for(task_path: Path) -> Path:
    """Return the downloaded-video directory for a series task."""
    return resolve_task_dir(task_path) / VIDEOS_DIRNAME


def incoming_dir_for(task_path: Path) -> Path:
    """Return the temporary download directory for a series task."""
    return video_dir_for(task_path) / INCOMING_DIRNAME


def video_file_for(task_path: Path, file_hash: str) -> Path:
    """Return the hashed video path ``videos/{hash}.mp4``."""
    return video_dir_for(task_path) / f"{file_hash}.mp4"


def relative_video_path(file_hash: str) -> str:
    """Return the catalog path stored for a hashed video file."""
    return f"{VIDEOS_DIRNAME}/{file_hash}.mp4"


def ensure_task_dirs(task_path: Path) -> Path:
    """Create the task directory, covers folder, and videos folder."""
    task_dir = resolve_task_dir(task_path)
    task_dir.mkdir(parents=True, exist_ok=True)
    cover_dir_for(task_dir).mkdir(parents=True, exist_ok=True)
    video_dir_for(task_dir).mkdir(parents=True, exist_ok=True)
    incoming_dir_for(task_dir).mkdir(parents=True, exist_ok=True)
    return task_dir


def can_initialize_task_dir(task_path: Path) -> bool:
    """Return True when ``task_path`` can be opened as a new task folder."""
    task_dir = resolve_task_dir(task_path)
    if not task_dir.exists():
        return True
    if not task_dir.is_dir():
        return False
    names = {child.name for child in task_dir.iterdir()}
    if not names:
        return True
    return CATALOG_NAME not in names and names <= _INITIALIZABLE_TASK_ENTRIES


def prepare_task(task_path: Path, *, create: bool = False) -> Path:
    """Ensure the task directory and catalog exist.

    ``create=True`` accepts a missing path, an empty folder, a folder that
    only has task subdirectories, or an existing task folder with
    ``catalog.sqlite``. Other non-empty folders are rejected.

    Raises:
        ValueError: The path is not a usable task folder, the catalog schema
            is outdated, or the task is missing and ``create`` is false.
    """
    task_dir = resolve_task_dir(task_path)
    db_path = catalog_db_path(task_dir)
    if db_path.is_file():
        ensure_task_dirs(task_dir)
        from .store import validate_catalog

        validate_catalog(task_dir)
        return task_dir

    if create:
        if not can_initialize_task_dir(task_dir):
            raise ValueError(
                "Task must be an empty folder or an existing task folder "
                f"with {CATALOG_NAME}: {task_path}"
            )
        ensure_task_dirs(task_dir)
        from .store import init_catalog

        init_catalog(task_dir)
        return task_dir

    raise ValueError(f"Catalog task does not exist: {task_path}")
