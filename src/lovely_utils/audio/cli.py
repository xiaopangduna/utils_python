"""Command line for preparing songs for the local library."""

from pathlib import Path

import typer

from .library import resolve_library_dir
from .review import STATUS_NEED_FIX, STATUS_PENDING
from .workflow import dedup_songs, normalize_songs, tag_songs

app = typer.Typer(name="audio")


@app.command("normalize")
def normalize(
    audio: list[Path] = typer.Option(
        ...,
        "--audio",
        help="MP3/FLAC file or directory. Repeat to pass more than one. A directory is scanned one level deep.",
    ),
    review: Path = typer.Option(
        ...,
        "--review",
        help="CSV file to write for human review.",
    ),
    title: str | None = typer.Option(
        None,
        "--title",
        help="Override the song title. Only valid with a single input file.",
    ),
    artist: str | None = typer.Option(
        None,
        "--artist",
        help="Override the artist. Only valid with a single input file.",
    ),
):
    """Parse song names and write a review table. Does not change audio files."""
    try:
        rows = normalize_songs(audio, review, title=title, artist=artist)
    except (FileNotFoundError, ValueError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    pending = sum(1 for row in rows if row.status == STATUS_PENDING)
    need_fix = sum(1 for row in rows if row.status == STATUS_NEED_FIX)
    typer.echo(f"wrote {len(rows)} row(s) to {review}")
    typer.echo(f"pending: {pending}, need_fix: {need_fix}")
    typer.echo("Check artist and title, then set status to approved.")


@app.command("dedup")
def dedup(
    review: Path = typer.Option(
        ...,
        "--review",
        help="Reviewed CSV file. Every row must already be approved.",
    ),
    library: Path | None = typer.Option(
        None,
        "--library",
        help="Master library directory. Defaults to LOVELY_UTILS_MUSIC_LIBRARY or the local songs folder.",
    ),
):
    """Mark duplicates against the master library and this batch."""
    try:
        library_dir = resolve_library_dir(library)
        rows = dedup_songs(review, library_dir)
    except (FileNotFoundError, ValueError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    counts: dict[str, int] = {}
    for row in rows:
        counts[row.dedup_status] = counts.get(row.dedup_status, 0) + 1
    summary = ", ".join(f"{name} {count}" for name, count in sorted(counts.items()))
    typer.echo(f"library: {library_dir}")
    typer.echo(f"updated {review}: {summary}")
    typer.echo("Confirm the keep column before tagging.")


@app.command("tag")
def tag(
    review: Path = typer.Option(
        ...,
        "--review",
        help="Reviewed CSV file with keep=yes or keep=no on every row.",
    ),
    save_dir: Path = typer.Option(
        ...,
        "--save-dir",
        file_okay=False,
        help="Directory for tagged files ready to import.",
    ),
    overwrite: bool = typer.Option(
        False,
        "--overwrite/--no-overwrite",
        help="Replace files already in the save directory.",
    ),
):
    """Write tags and lyrics for songs marked keep=yes."""
    try:
        results = tag_songs(review, save_dir, overwrite=overwrite)
    except (FileExistsError, FileNotFoundError, RuntimeError, ValueError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    missing = 0
    for result in results:
        typer.secho(f"saved {result.output}", fg=typer.colors.GREEN)
        if not result.lyrics_found:
            missing += 1
            typer.secho(f"  {result.note}", fg=typer.colors.YELLOW)
    typer.echo(
        f"done: {len(results)} tagged, {missing} missing lyrics, save-dir {save_dir}"
    )
