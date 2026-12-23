"""Resolve series task directories and import legacy Excel catalogs."""

from __future__ import annotations

import shutil
from pathlib import Path

CATALOG_NAME = "catalog.sqlite"
COVERS_DIRNAME = "covers"
LEGACY_COVERS_SUFFIX = ".covers"


def resolve_task_dir(task_path: Path) -> Path:
    """Return the task directory for a workbook, sqlite file, or folder."""
    path = task_path.expanduser()
    if path.suffix.lower() in {".xlsx", ".sqlite"}:
        return path.with_suffix("")
    return path


def catalog_db_path(task_path: Path) -> Path:
    """Return ``catalog.sqlite`` inside the resolved task directory."""
    return resolve_task_dir(task_path) / CATALOG_NAME


def cover_dir_for(task_path: Path) -> Path:
    """Return the cover cache directory for a series task."""
    return resolve_task_dir(task_path) / COVERS_DIRNAME


def legacy_workbook_path(task_path: Path) -> Path:
    """Return the legacy Excel path that sits beside the task directory."""
    return resolve_task_dir(task_path).with_suffix(".xlsx")


def legacy_cover_dir(task_path: Path) -> Path:
    """Return the legacy ``{task}.covers`` directory beside the workbook."""
    task_dir = resolve_task_dir(task_path)
    return task_dir.with_name(f"{task_dir.name}{LEGACY_COVERS_SUFFIX}")


def prepare_task(task_path: Path, *, create: bool = False) -> Path:
    """Ensure the task directory exists and import a legacy workbook if needed.

    Raises:
        ValueError: The task is missing and ``create`` is false.
    """
    task_dir = resolve_task_dir(task_path)
    db_path = catalog_db_path(task_dir)
    if db_path.is_file():
        _import_legacy_covers(task_dir)
        return task_dir

    workbook_path = _existing_workbook(task_path, task_dir)
    if workbook_path is not None:
        task_dir.mkdir(parents=True, exist_ok=True)
        from .store import save_catalog
        from .workbook import load_catalog as load_workbook_catalog

        videos, searches = load_workbook_catalog(workbook_path)
        save_catalog(task_dir, videos, searches)
        _import_legacy_covers(task_dir)
        return task_dir

    if create:
        task_dir.mkdir(parents=True, exist_ok=True)
        from .store import init_catalog

        init_catalog(task_dir)
        return task_dir

    raise ValueError(f"Catalog task does not exist: {task_path}")


def _existing_workbook(task_path: Path, task_dir: Path) -> Path | None:
    candidates = []
    expanded = task_path.expanduser()
    if expanded.suffix.lower() == ".xlsx":
        candidates.append(expanded)
    candidates.append(legacy_workbook_path(task_dir))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _import_legacy_covers(task_dir: Path) -> None:
    """Copy legacy cover files into the task directory when needed."""
    destination = task_dir / COVERS_DIRNAME
    destination.mkdir(parents=True, exist_ok=True)
    legacy = legacy_cover_dir(task_dir)
    if not legacy.is_dir():
        return
    thumbs = legacy / "thumbs"
    sources = []
    if thumbs.is_dir():
        sources.append(thumbs)
    sources.append(legacy)
    copied = 0
    for source_dir in sources:
        for source in source_dir.glob("*.jpg"):
            target = destination / source.name
            if target.is_file() and target.stat().st_size > 0:
                continue
            if source.stat().st_size <= 0:
                continue
            shutil.copy2(source, target)
            copied += 1
        if copied:
            break
