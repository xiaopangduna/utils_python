"""Read and write the song-name review table."""

from __future__ import annotations

import csv
from dataclasses import asdict, dataclass
from pathlib import Path

REVIEW_FIELDS = (
    "source",
    "artist",
    "title",
    "artists_raw",
    "artists_sorted",
    "album",
    "year",
    "normalized_name",
    "status",
    "note",
    "library_match",
    "dedup_status",
    "keep",
    "name_order_differs",
)

STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_NEED_FIX = "need_fix"
KEEP_YES = "yes"
KEEP_NO = "no"
KEEP_PENDING = "pending"


@dataclass
class ReviewRow:
    """One song in the human review table."""

    source: str
    artist: str
    title: str
    artists_raw: str
    artists_sorted: str
    album: str
    year: str
    normalized_name: str
    status: str
    note: str
    library_match: str = ""
    dedup_status: str = ""
    keep: str = ""
    name_order_differs: str = ""


def write_review(path: Path, rows: list[ReviewRow]) -> None:
    """Write the review table as UTF-8 CSV with a BOM for spreadsheet editors."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=REVIEW_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow(asdict(row))


def read_review(path: Path) -> list[ReviewRow]:
    """Read a review table written by ``write_review``."""
    if not path.is_file():
        raise FileNotFoundError(f"Review file does not exist: {path}")
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            raise ValueError(f"Review file is empty: {path}")
        missing = [field for field in REVIEW_FIELDS if field not in reader.fieldnames]
        if missing:
            raise ValueError(f"Review file is missing columns: {', '.join(missing)}")
        rows: list[ReviewRow] = []
        for raw in reader:
            rows.append(
                ReviewRow(
                    **{
                        field: (raw.get(field) or "").strip()
                        for field in REVIEW_FIELDS
                    }
                )
            )
        return rows


def require_all_reviewed(rows: list[ReviewRow]) -> None:
    """Reject the table while any row is still waiting for a human decision."""
    if not rows:
        raise ValueError("Review file has no rows")
    pending = [row.source for row in rows if row.status == STATUS_PENDING]
    need_fix = [row.source for row in rows if row.status == STATUS_NEED_FIX]
    unknown = [
        row.source
        for row in rows
        if row.status not in {STATUS_PENDING, STATUS_APPROVED, STATUS_NEED_FIX}
    ]
    if pending or need_fix or unknown:
        details = []
        if pending:
            details.append(f"{len(pending)} pending")
        if need_fix:
            details.append(f"{len(need_fix)} need_fix")
        if unknown:
            details.append(f"{len(unknown)} unknown status")
        raise ValueError(
            "Review is not finished: " + ", ".join(details) + ". "
            "Set every row to approved after checking artist and title."
        )
