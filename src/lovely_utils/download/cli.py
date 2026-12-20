"""Command line for platform video downloads."""

from pathlib import Path

import typer

from .dispatcher import download_video
from .models import QUALITIES, Quality

app = typer.Typer(name="download")


@app.command("video")
def video(
    url: list[str] = typer.Option(
        ...,
        "--url",
        help="Video page URL. Repeat to download more than one.",
    ),
    save_dir: Path = typer.Option(
        ...,
        "--save-dir",
        file_okay=False,
        help="Directory to save downloaded videos.",
    ),
    quality: str = typer.Option(
        "best",
        "--quality",
        help="best, 1080p, 720p, or 480p.",
    ),
    cookies: Path | None = typer.Option(
        None,
        "--cookies",
        exists=False,
        dir_okay=False,
        help="Netscape cookies file. Falls back to LOVELY_UTILS_BILIBILI_COOKIES.",
    ),
):
    """Download one or more videos from a supported platform."""
    if quality not in QUALITIES:
        allowed = ", ".join(QUALITIES)
        typer.secho(f"quality must be one of {allowed}, got {quality}", fg=typer.colors.RED)
        raise typer.Exit(code=1)

    selected_quality: Quality = quality  # type: ignore[assignment]
    total = len(url)
    failed: list[tuple[str, str]] = []
    succeeded = 0
    for index, item in enumerate(url, start=1):
        typer.echo(f"[{index}/{total}] {item}")
        last_status = ""

        def report(status: str, current: int = index, count: int = total) -> None:
            nonlocal last_status
            if status == last_status:
                return
            last_status = status
            typer.echo(f"  [{current}/{count}] {status}")

        try:
            result = download_video(
                item,
                save_dir,
                quality=selected_quality,
                cookies=cookies,
                on_progress=report,
            )
        except (FileNotFoundError, RuntimeError, ValueError) as exc:
            failed.append((item, str(exc)))
            typer.secho(f"[{index}/{total}] failed: {exc}", fg=typer.colors.RED)
            continue
        succeeded += 1
        typer.secho(
            f"[{index}/{total}] saved {result.path}",
            fg=typer.colors.GREEN,
        )

    typer.echo(f"done: {succeeded} succeeded, {len(failed)} failed")
    if failed:
        raise typer.Exit(code=1)
