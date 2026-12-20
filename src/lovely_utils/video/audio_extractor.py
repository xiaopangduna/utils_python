"""Extract the audio track from a video and write it as MP3."""

from __future__ import annotations

import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

_DURATION_RE = re.compile(
    r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)",
)
_AUDIO_STREAM_RE = re.compile(r"Stream #.+: Audio:")
_OUT_TIME_RE = re.compile(
    r"^out_time=(\d+):(\d+):(\d+(?:\.\d+)?)$",
)
_QUALITY_MIN = 0
_QUALITY_MAX = 9


@dataclass(frozen=True)
class ExtractMp3Result:
    """MP3 written from one video."""

    path: Path
    duration_seconds: float
    size_bytes: int


def allocate_mp3_names(videos: list[Path]) -> list[str]:
    """Return one MP3 file name per video.

    The name is the video stem plus ``.mp3``. A later video with the same
    stem gets ``stem_2.mp3``, ``stem_3.mp3``, and so on.
    """
    used: set[str] = set()
    names: list[str] = []
    for video in videos:
        stem = video.stem or video.name
        name = stem
        index = 2
        while name in used:
            name = f"{stem}_{index}"
            index += 1
        used.add(name)
        names.append(f"{name}.mp3")
    return names


def extract_mp3(
    path_video: Path | str,
    path_save: Path | str,
    quality: int = 2,
    overwrite: bool = False,
    on_progress: Callable[[float, float], None] | None = None,
) -> ExtractMp3Result:
    """Convert the first audio stream of a video into an MP3 file.

    The video picture is discarded. Lyrics burned into the frames are not
    extracted. Output is written to a temporary file and renamed only after
    ffmpeg succeeds.

    Args:
        path_video: Path of the video file.
        path_save: Destination MP3 path.
        quality: LAME VBR quality. ``0`` is best, ``9`` is smallest. Defaults to 2.
        overwrite: Replace ``path_save`` when it already exists.
        on_progress: Optional callback ``(elapsed_seconds, duration_seconds)``.
            ``duration_seconds`` is 0 when the container does not report a length.
            Calls are throttled to about 10 Hz, with a final call after ffmpeg exits.

    Returns:
        Output path, duration in seconds, and file size in bytes.

    Raises:
        ValueError: ``quality`` is outside 0..9.
        FileExistsError: ``path_save`` exists and ``overwrite`` is false.
        FileNotFoundError: The video file does not exist.
        RuntimeError: ffmpeg is missing, the video has no audio, or conversion failed.
    """
    if quality < _QUALITY_MIN or quality > _QUALITY_MAX:
        raise ValueError(
            f"quality must be between {_QUALITY_MIN} and {_QUALITY_MAX}, got {quality}"
        )
    _require_ffmpeg()

    video_path = Path(path_video)
    output_path = Path(path_save)
    if not video_path.is_file():
        raise FileNotFoundError(f"Video file does not exist: {video_path}")
    if output_path.exists() and not overwrite:
        raise FileExistsError(f"Output already exists: {output_path}")

    duration_seconds, has_audio = _probe_video(video_path)
    if not has_audio:
        raise RuntimeError(f"No audio stream in video: {video_path}")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    # Keep the .mp3 suffix so ffmpeg can infer the output format.
    partial_path = output_path.with_name(f".{output_path.stem}.partial.mp3")
    if partial_path.exists():
        partial_path.unlink()

    command = [
        "ffmpeg",
        "-hide_banner",
        "-nostats",
        "-loglevel",
        "error",
        "-progress",
        "pipe:1",
        "-y",
        "-i",
        str(video_path),
        "-vn",
        "-map",
        "0:a:0",
        "-c:a",
        "libmp3lame",
        "-q:a",
        str(quality),
        "-f",
        "mp3",
        str(partial_path),
    ]
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    stderr_lines: list[str] = []
    stderr_thread = _start_reader(process.stderr, stderr_lines)
    last_emit = 0.0
    elapsed_seconds = 0.0
    try:
        assert process.stdout is not None
        for line in process.stdout:
            parsed = _progress_seconds(line)
            if parsed is None:
                continue
            elapsed_seconds = parsed
            now = time.monotonic()
            if on_progress is not None and now - last_emit >= 0.1:
                on_progress(elapsed_seconds, duration_seconds)
                last_emit = now
    finally:
        return_code = process.wait()
        stderr_thread.join()

    conversion_failed = (
        return_code != 0
        or not partial_path.is_file()
        or partial_path.stat().st_size == 0
    )
    if conversion_failed:
        if partial_path.exists():
            partial_path.unlink()
        detail = stderr_lines[-1].strip() if stderr_lines else "ffmpeg failed"
        raise RuntimeError(f"Failed to convert audio: {video_path}: {detail}")

    partial_path.replace(output_path)
    if on_progress is not None:
        final_elapsed = duration_seconds if duration_seconds > 0 else elapsed_seconds
        on_progress(final_elapsed, duration_seconds)
    return ExtractMp3Result(
        path=output_path,
        duration_seconds=duration_seconds,
        size_bytes=output_path.stat().st_size,
    )


def _require_ffmpeg() -> None:
    if shutil.which("ffmpeg") is None:
        raise RuntimeError("ffmpeg must be installed and on PATH")


def _probe_video(path_video: Path) -> tuple[float, bool]:
    """Return duration in seconds and whether the file has an audio stream."""
    completed = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(path_video)],
        capture_output=True,
        text=True,
        check=False,
    )
    text = completed.stderr
    duration_seconds = _parse_duration(text)
    has_audio = _AUDIO_STREAM_RE.search(text) is not None
    if duration_seconds <= 0 and not has_audio and "Stream #" not in text:
        detail = _last_nonempty_line(text) or "ffmpeg failed"
        raise RuntimeError(f"Failed to open video: {path_video}: {detail}")
    return duration_seconds, has_audio


def _parse_duration(text: str) -> float:
    match = _DURATION_RE.search(text)
    if match is None:
        return 0.0
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _progress_seconds(line: str) -> float | None:
    match = _OUT_TIME_RE.match(line.strip())
    if match is None:
        return None
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _last_nonempty_line(text: str) -> str:
    for line in reversed(text.splitlines()):
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def _start_reader(pipe, sink: list[str]) -> threading.Thread:
    def read() -> None:
        if pipe is None:
            return
        for line in pipe:
            sink.append(line)
        pipe.close()

    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    return thread
