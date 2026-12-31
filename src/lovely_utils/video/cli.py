import sys
from pathlib import Path

import typer
from rich.console import Console
from rich.progress import BarColumn, Progress, TextColumn, TimeElapsedColumn

from .audio_extractor import ExtractMp3Result, allocate_mp3_names, extract_mp3
from .video_processor import (
    DedupResult,
    ExtractResult,
    VideoProcessor,
    allocate_output_dir_names,
    collect_video_files,
    deduplicate_frames,
)

app = typer.Typer(name="video")


@app.command("extract-frames")
def extract_frames(
    video: list[Path] = typer.Option(
        ...,
        "--video",
        help="Video file or directory. Repeat to pass more than one. A directory is scanned one level deep.",
    ),
    save_dir: Path = typer.Option(
        ...,
        "--save-dir",
        file_okay=False,
        help="Directory to save extracted frames. Each video is written to its own subdirectory.",
    ),
    freq: int = typer.Option(
        5,
        "--freq",
        min=1,
        help="Save one frame every N frames",
    ),
    prefix: str | None = typer.Option(
        None,
        "--prefix",
        help=(
            "Optional filename prefix. Default names are {video}_{frame}.jpg. "
            "With --prefix, names are {prefix}_{video}_{frame}.jpg."
        ),
    ),
    dedup: bool = typer.Option(
        True,
        "--dedup/--no-dedup",
        help="Remove duplicate frames after each video is extracted.",
    ),
    phash_threshold: int = typer.Option(
        0,
        "--phash-threshold",
        min=0,
        max=64,
        help="Drop a frame when its pHash distance to any already kept frame is at most this value.",
    ),
):
    """Extract frames from one or more videos at a fixed frame interval."""
    try:
        collected = collect_video_files(video)
    except (FileNotFoundError, ValueError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    for directory in collected.empty_directories:
        typer.secho(
            f"No video files in {directory}",
            fg=typer.colors.YELLOW,
        )

    names = allocate_output_dir_names(collected.videos)
    total = len(collected.videos)
    failed: list[tuple[Path, str]] = []
    succeeded = 0
    total_saved = 0
    for index, (video_path, dirname) in enumerate(
        zip(collected.videos, names), start=1
    ):
        target = save_dir / dirname
        try:
            result = _extract_with_progress(
                video_path, target, freq, prefix, show_progress=sys.stdout.isatty()
            )
        except (RuntimeError, ValueError) as exc:
            failed.append((video_path, str(exc)))
            typer.secho(
                f"[{index}/{total}] {video_path}: failed: {exc}",
                fg=typer.colors.RED,
            )
            continue
        dedup_result = None
        if dedup:
            try:
                dedup_result = deduplicate_frames(
                    target,
                    phash_threshold,
                    on_progress=lambda done, total_frames, kept, removed: typer.echo(
                        f"[{index}/{total}] dedup {done}/{total_frames}, "
                        f"kept {kept}, removed {removed}"
                    ),
                )
            except (RuntimeError, ValueError) as exc:
                failed.append((video_path, str(exc)))
                typer.secho(
                    f"[{index}/{total}] {video_path}: failed: {exc}",
                    fg=typer.colors.RED,
                )
                continue
        succeeded += 1
        total_saved += dedup_result.kept if dedup_result is not None else result.saved
        typer.secho(
            _saved_message(index, total, video_path, target, result, dedup_result),
            fg=typer.colors.GREEN,
        )

    typer.echo(
        f"done: {succeeded} succeeded, {len(failed)} failed, {total_saved} frame(s)"
    )
    if failed:
        raise typer.Exit(code=1)


def _saved_message(
    index: int,
    total: int,
    video_path: Path,
    target: Path,
    result: ExtractResult,
    dedup_result: DedupResult | None,
) -> str:
    message = (
        f"[{index}/{total}] {video_path}: saved {result.saved} frame(s) to {target}"
    )
    if result.undecodable:
        message += (
            f" (container {result.container_frames}, "
            f"{result.undecodable} not decodable)"
        )
    if dedup_result is not None:
        message += (
            f", kept {dedup_result.kept} after dedup, removed {dedup_result.removed}"
        )
    return message


def _frame_status(frames_read: int, total_frames: int, saved: int) -> str:
    if total_frames > 0:
        return f"{frames_read}/{total_frames} frames, saved {saved}"
    return f"saved {saved}"


def _extract_with_progress(
    video_path: Path,
    target: Path,
    freq: int,
    prefix: str | None,
    show_progress: bool,
) -> ExtractResult:
    """Extract frames, refreshing one progress line on an interactive terminal."""
    if not show_progress:
        return VideoProcessor.extract_frame_from_video(
            str(video_path), str(target), freq, prefix
        )

    progress = Progress(
        TextColumn("  {task.fields[status]}"),
        BarColumn(),
        TimeElapsedColumn(),
        console=Console(file=sys.stdout),
        transient=True,
    )
    with progress:
        task_id = progress.add_task("extract", total=None, status="saved 0")

        def on_progress(frames_read: int, total_frames: int, saved: int) -> None:
            status = _frame_status(frames_read, total_frames, saved)
            if total_frames > 0:
                progress.update(
                    task_id,
                    total=max(total_frames, frames_read),
                    completed=frames_read,
                    status=status,
                )
                return
            progress.update(task_id, completed=frames_read, status=status)

        return VideoProcessor.extract_frame_from_video(
            str(video_path),
            str(target),
            freq,
            prefix,
            on_progress=on_progress,
        )


@app.command("to-mp3")
def to_mp3(
    video: list[Path] = typer.Option(
        ...,
        "--video",
        help="Video file or directory. Repeat to pass more than one. A directory is scanned one level deep.",
    ),
    save_dir: Path = typer.Option(
        ...,
        "--save-dir",
        file_okay=False,
        help="Directory to save MP3 files.",
    ),
    quality: int = typer.Option(
        2,
        "--quality",
        min=0,
        max=9,
        help="LAME VBR quality. 0 is best, 9 is smallest.",
    ),
    overwrite: bool = typer.Option(
        False,
        "--overwrite/--no-overwrite",
        help="Replace an existing MP3 with the same name.",
    ),
):
    """Extract the audio track from one or more videos and save it as MP3."""
    try:
        collected = collect_video_files(video)
    except (FileNotFoundError, ValueError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    for directory in collected.empty_directories:
        typer.secho(
            f"No video files in {directory}",
            fg=typer.colors.YELLOW,
        )

    names = allocate_mp3_names(collected.videos)
    total = len(collected.videos)
    failed: list[tuple[Path, str]] = []
    succeeded = 0
    for index, (video_path, filename) in enumerate(
        zip(collected.videos, names), start=1
    ):
        target = save_dir / filename
        try:
            result = _convert_with_progress(
                video_path,
                target,
                quality,
                overwrite,
                show_progress=sys.stdout.isatty(),
            )
        except (FileExistsError, FileNotFoundError, RuntimeError, ValueError) as exc:
            failed.append((video_path, str(exc)))
            typer.secho(
                f"[{index}/{total}] {video_path}: failed: {exc}",
                fg=typer.colors.RED,
            )
            continue
        succeeded += 1
        typer.secho(
            _mp3_saved_message(index, total, video_path, result),
            fg=typer.colors.GREEN,
        )

    typer.echo(f"done: {succeeded} succeeded, {len(failed)} failed")
    if failed:
        raise typer.Exit(code=1)


def _mp3_saved_message(
    index: int,
    total: int,
    video_path: Path,
    result: ExtractMp3Result,
) -> str:
    if result.duration_seconds > 0:
        duration = f"{result.duration_seconds:.1f}s"
    else:
        duration = "unknown duration"
    size_kb = result.size_bytes / 1024
    return (
        f"[{index}/{total}] {video_path}: saved {result.path} "
        f"({duration}, {size_kb:.1f} KiB)"
    )


def _audio_status(elapsed_seconds: float, duration_seconds: float) -> str:
    if duration_seconds > 0:
        return f"{elapsed_seconds:.1f}/{duration_seconds:.1f}s"
    return f"{elapsed_seconds:.1f}s"


def _convert_with_progress(
    video_path: Path,
    target: Path,
    quality: int,
    overwrite: bool,
    show_progress: bool,
) -> ExtractMp3Result:
    """Convert one video, refreshing one progress line on an interactive terminal."""
    if not show_progress:
        return extract_mp3(video_path, target, quality, overwrite)

    progress = Progress(
        TextColumn("  {task.fields[status]}"),
        BarColumn(),
        TimeElapsedColumn(),
        console=Console(file=sys.stdout),
        transient=True,
    )
    with progress:
        task_id = progress.add_task("convert", total=None, status="0.0s")

        def on_progress(elapsed_seconds: float, duration_seconds: float) -> None:
            status = _audio_status(elapsed_seconds, duration_seconds)
            if duration_seconds > 0:
                progress.update(
                    task_id,
                    total=duration_seconds,
                    completed=min(elapsed_seconds, duration_seconds),
                    status=status,
                )
                return
            progress.update(task_id, completed=elapsed_seconds, status=status)

        return extract_mp3(
            video_path,
            target,
            quality,
            overwrite,
            on_progress=on_progress,
        )
