import shutil
import subprocess
from pathlib import Path

import cv2
import numpy as np
import pytest
from typer.testing import CliRunner

from lovely_utils.cli import app
from lovely_utils.video.audio_extractor import allocate_mp3_names, extract_mp3

runner = CliRunner()


def _require_ffmpeg() -> None:
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is required")


def _write_video_with_audio(path: Path, duration: float = 1.0) -> None:
    _require_ffmpeg()
    completed = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=duration={duration}:size=320x240:rate=10",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={duration}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip() or "failed to write sample video")


def _write_video_without_audio(path: Path, frame_count: int = 4) -> None:
    writer = cv2.VideoWriter(
        str(path),
        cv2.VideoWriter_fourcc(*"MJPG"),
        10.0,
        (64, 48),
    )
    assert writer.isOpened()
    for index in range(frame_count):
        frame = np.full((48, 64, 3), index * 20, dtype=np.uint8)
        writer.write(frame)
    writer.release()


def _ffmpeg_info(path: Path) -> str:
    completed = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.stderr


def test_allocate_mp3_names_suffixes_duplicate_stems():
    names = allocate_mp3_names(
        [Path("clip.mp4"), Path("other.mkv"), Path("clip.avi")]
    )
    assert names == ["clip.mp3", "other.mp3", "clip_2.mp3"]


def test_extract_mp3_writes_playable_audio(tmp_path: Path):
    video_path = tmp_path / "tone.mp4"
    output_path = tmp_path / "tone.mp3"
    _write_video_with_audio(video_path, duration=1.0)

    result = extract_mp3(video_path, output_path)

    assert result.path == output_path
    assert output_path.is_file()
    assert result.size_bytes == output_path.stat().st_size
    assert result.size_bytes > 0
    assert result.duration_seconds == pytest.approx(1.0, abs=0.2)
    info = _ffmpeg_info(output_path)
    assert "Audio: mp3" in info
    assert "Video:" not in info


def test_extract_mp3_reports_progress(tmp_path: Path):
    video_path = tmp_path / "tone.mp4"
    output_path = tmp_path / "tone.mp3"
    _write_video_with_audio(video_path, duration=1.0)
    updates: list[tuple[float, float]] = []

    extract_mp3(
        video_path,
        output_path,
        on_progress=lambda elapsed, duration: updates.append((elapsed, duration)),
    )

    assert updates
    assert updates[-1][1] == pytest.approx(1.0, abs=0.2)
    assert updates[-1][0] >= 0


def test_extract_mp3_rejects_video_without_audio(tmp_path: Path):
    _require_ffmpeg()
    video_path = tmp_path / "silent.avi"
    _write_video_without_audio(video_path)

    with pytest.raises(RuntimeError, match="No audio stream"):
        extract_mp3(video_path, tmp_path / "silent.mp3")


def test_extract_mp3_rejects_unreadable_file(tmp_path: Path):
    _require_ffmpeg()
    video_path = tmp_path / "broken.mp4"
    video_path.write_bytes(b"not a video")

    with pytest.raises(RuntimeError, match="Failed to open video"):
        extract_mp3(video_path, tmp_path / "broken.mp3")


def test_extract_mp3_rejects_existing_output(tmp_path: Path):
    video_path = tmp_path / "tone.mp4"
    output_path = tmp_path / "tone.mp3"
    _write_video_with_audio(video_path)
    output_path.write_bytes(b"old")

    with pytest.raises(FileExistsError, match="Output already exists"):
        extract_mp3(video_path, output_path)

    extract_mp3(video_path, output_path, overwrite=True)
    assert output_path.stat().st_size > 3


def test_extract_mp3_rejects_invalid_quality(tmp_path: Path):
    with pytest.raises(ValueError, match="quality must be between 0 and 9"):
        extract_mp3(tmp_path / "missing.mp4", tmp_path / "out.mp3", quality=10)


def test_to_mp3_cli_converts_file_and_folder(tmp_path: Path):
    first = tmp_path / "a.mp4"
    folder = tmp_path / "clips"
    nested = folder / "nested"
    folder.mkdir()
    nested.mkdir()
    second = folder / "b.mp4"
    skipped = nested / "c.mp4"
    _write_video_with_audio(first)
    _write_video_with_audio(second)
    _write_video_with_audio(skipped)
    save_dir = tmp_path / "mp3"

    result = runner.invoke(
        app,
        [
            "video",
            "to-mp3",
            "--video",
            str(first),
            "--video",
            str(folder),
            "--save-dir",
            str(save_dir),
        ],
    )

    assert result.exit_code == 0, result.stdout
    assert (save_dir / "a.mp3").is_file()
    assert (save_dir / "b.mp3").is_file()
    assert not (save_dir / "c.mp3").exists()
    assert "done: 2 succeeded, 0 failed" in result.stdout


def test_to_mp3_cli_renames_duplicate_stems(tmp_path: Path):
    first_dir = tmp_path / "one"
    second_dir = tmp_path / "two"
    first_dir.mkdir()
    second_dir.mkdir()
    first = first_dir / "clip.mp4"
    second = second_dir / "clip.mp4"
    _write_video_with_audio(first)
    _write_video_with_audio(second)
    save_dir = tmp_path / "mp3"

    result = runner.invoke(
        app,
        [
            "video",
            "to-mp3",
            "--video",
            str(first),
            "--video",
            str(second),
            "--save-dir",
            str(save_dir),
        ],
    )

    assert result.exit_code == 0, result.stdout
    assert (save_dir / "clip.mp3").is_file()
    assert (save_dir / "clip_2.mp3").is_file()


def test_to_mp3_cli_continues_after_silent_video(tmp_path: Path):
    silent = tmp_path / "silent.avi"
    good = tmp_path / "tone.mp4"
    _write_video_without_audio(silent)
    _write_video_with_audio(good)
    save_dir = tmp_path / "mp3"

    result = runner.invoke(
        app,
        [
            "video",
            "to-mp3",
            "--video",
            str(silent),
            "--video",
            str(good),
            "--save-dir",
            str(save_dir),
        ],
    )

    assert result.exit_code == 1
    assert "No audio stream" in result.stdout
    assert (save_dir / "tone.mp3").is_file()
    assert not (save_dir / "silent.mp3").exists()
    assert "done: 1 succeeded, 1 failed" in result.stdout
