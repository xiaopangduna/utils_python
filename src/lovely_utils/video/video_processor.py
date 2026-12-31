# -*- coding: utf-8 -*-
"""Tools for reading videos and writing image sequences.

Extracted frame names:

- Default: ``{video_stem}_{frame:05d}.jpg``
- With ``prefix``: ``{prefix}_{video_stem}_{frame:05d}.jpg``

The video identity in the filename is the source file stem. Extraction does
not hash the video. Download outputs already stored as ``{sha256}.mp4`` can
use ``prefix="video"`` to write ``video_{sha256}_{frame:05d}.jpg``, which
``data_management`` import treats as a video frame and stores as
``video_sha256``. A stem that is not 64 hex characters will not produce that
field. Two videos with the same stem still collide after the frames are
flattened into one directory.
"""

import functools
import hashlib
import io
import os
import re
import shutil
import subprocess
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import cv2
import imagehash
from PIL import Image

PHASH_BITS = 64
_PROBE_CHUNK = 256
_FFMPEG_VERSION_RE = re.compile(r"ffmpeg version (?:n)?(\d+)\.(\d+)")
# -fps_mode replaced -vsync in FFmpeg 5.1.
_FPS_MODE_MIN_VERSION = (5, 1)

# Directories are scanned one level deep by suffix. An explicit file is accepted as-is.
VIDEO_SUFFIXES = frozenset(
    {
        ".mp4",
        ".avi",
        ".mov",
        ".mkv",
        ".m4v",
        ".webm",
        ".wmv",
        ".flv",
        ".mpeg",
        ".mpg",
    }
)


@dataclass(frozen=True)
class VideoInputs:
    """Videos selected from files and directories, in input order."""

    videos: list[Path]
    empty_directories: list[Path]


def collect_video_files(inputs: list[Path]) -> VideoInputs:
    """Resolve files and one-level directories into a deduplicated video list.

    A file is taken as-is. A directory contributes only regular files in that
    directory whose suffix is in ``VIDEO_SUFFIXES``. The same resolved path
    is kept once, at its first occurrence.

    Raises:
        FileNotFoundError: An input path does not exist, or no video was found.
        ValueError: An input exists but is neither a file nor a directory.
    """
    videos: list[Path] = []
    empty_directories: list[Path] = []
    seen: set[Path] = set()

    def add(path: Path) -> None:
        resolved = path.resolve()
        if resolved in seen:
            return
        seen.add(resolved)
        videos.append(resolved)

    for raw in inputs:
        path = raw.expanduser()
        if not path.exists():
            raise FileNotFoundError(f"Path does not exist: {path}")
        if path.is_file():
            add(path)
            continue
        if path.is_dir():
            children = sorted(
                (
                    child
                    for child in path.iterdir()
                    if child.is_file() and child.suffix.lower() in VIDEO_SUFFIXES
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

    if not videos:
        raise FileNotFoundError("No video files found")
    return VideoInputs(videos=videos, empty_directories=empty_directories)


@dataclass(frozen=True)
class ExtractResult:
    """Frames written by one video extraction."""

    saved: int
    container_frames: int
    undecodable: int


@dataclass(frozen=True)
class DedupResult:
    """Frames kept and removed while deduplicating one directory."""

    kept: int
    removed: int


def frame_filename_prefix(video_path: str | Path, prefix: str | None = None) -> str:
    """Return the filename prefix used in ``{prefix}_{frame:05d}.jpg``.

    Default is the video stem. When ``prefix`` is set, the result is
    ``{prefix}_{video_stem}``. An empty prefix is treated as unset.
    """
    path = Path(video_path)
    stem = path.stem or path.name
    if prefix:
        return f"{prefix}_{stem}"
    return stem


def allocate_output_dir_names(videos: list[Path]) -> list[str]:
    """Return one output directory name per video.

    The name is the video stem. A later video with the same stem gets
    ``stem_2``, ``stem_3``, and so on.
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
        names.append(name)
    return names


def _ffmpeg_version_numbers(version_text: str) -> tuple[int, int] | None:
    """Parse ``major.minor`` from ``ffmpeg -version`` output.

    Returns None for unnumbered builds such as git snapshots.
    """
    first_line = version_text.splitlines()[0] if version_text else ""
    match = _FFMPEG_VERSION_RE.search(first_line)
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def passthrough_frame_sync_args(version_text: str | None = None) -> list[str]:
    """Return ffmpeg arguments that keep every decoded frame.

    FFmpeg 5.1 introduced ``-fps_mode``. Older builds, including Ubuntu 22.04's
    4.4, only accept ``-vsync``. Unnumbered git snapshots are treated as current
    and use ``-fps_mode``.

    Args:
        version_text: Optional ``ffmpeg -version`` text. When omitted, the
            installed ffmpeg is queried once and the result is reused.
    """
    if version_text is None:
        return list(_installed_passthrough_frame_sync_args())
    version = _ffmpeg_version_numbers(version_text)
    if version is None or version >= _FPS_MODE_MIN_VERSION:
        return ["-fps_mode", "passthrough"]
    return ["-vsync", "0"]


@functools.lru_cache(maxsize=1)
def _installed_passthrough_frame_sync_args() -> tuple[str, ...]:
    completed = subprocess.run(
        ["ffmpeg", "-version"],
        capture_output=True,
        text=True,
        check=False,
    )
    version_text = completed.stdout or completed.stderr
    return tuple(passthrough_frame_sync_args(version_text))


def _container_frame_count(path_video: str) -> int:
    """Return the container's reported frame count, or 0 when it is absent."""
    completed = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=nb_frames",
            "-of",
            "default=nokey=1:nw=1",
            path_video,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    text = completed.stdout.strip()
    if not text or text == "N/A":
        return 0
    try:
        count = int(text)
    except ValueError:
        return 0
    return count if count > 0 else 0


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


def _progress_frame(line: str) -> int | None:
    key, separator, value = line.strip().partition("=")
    if separator != "=" or key != "frame":
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _frame_indexes(save_dir: Path, prefix: str) -> list[int]:
    pattern = re.compile(rf"^{re.escape(prefix)}_(\d{{5}})\.jpg$")
    indexes: list[int] = []
    for path in save_dir.iterdir():
        match = pattern.match(path.name)
        if match:
            indexes.append(int(match.group(1)))
    return sorted(indexes)


def deduplicate_frames(
    save_dir: Path,
    phash_threshold: int = 0,
    workers: int | None = None,
    on_progress: Callable[[int, int, int, int], None] | None = None,
) -> DedupResult:
    """Delete duplicate frames in one extracted directory.

    Each file is read once. SHA-256 and pHash run on ``workers`` threads, while
    keep-or-delete stays in filename order. A later file with the same bytes as
    an earlier one is removed. Otherwise it is removed when its pHash is within
    ``phash_threshold`` of any frame already kept. Kept files keep their names.

    ``on_progress`` receives ``(done, total, kept, removed)`` every 1000 files
    and once at the end.

    Raises:
        ValueError: ``phash_threshold`` is outside 0..64, or ``workers`` is below 1.
        RuntimeError: A frame image cannot be read.
    """
    if phash_threshold < 0 or phash_threshold > PHASH_BITS:
        raise ValueError(
            f"phash_threshold must be 0..{PHASH_BITS}, got {phash_threshold}"
        )
    worker_count = min(8, os.cpu_count() or 1) if workers is None else workers
    if worker_count < 1:
        raise ValueError(f"workers must be >= 1, got {worker_count}")

    frames = sorted(save_dir.glob("*.jpg"))
    total = len(frames)
    seen_digests: set[str] = set()
    kept_phashes = _KeptPhashIndex(phash_threshold)
    kept = 0
    removed = 0
    for done, probe in enumerate(
        _iter_frame_probes(frames, worker_count),
        start=1,
    ):
        if probe.error:
            raise RuntimeError(f"Failed to read image: {probe.path}: {probe.error}")
        if probe.sha256 in seen_digests or (
            probe.phash is not None and kept_phashes.matches(probe.phash)
        ):
            probe.path.unlink()
            removed += 1
        else:
            seen_digests.add(probe.sha256)
            if probe.phash is not None:
                kept_phashes.add(probe.phash)
            kept += 1
        if on_progress is not None and (done % 1000 == 0 or done == total):
            on_progress(done, total, kept, removed)
    return DedupResult(kept=kept, removed=removed)


@dataclass(frozen=True)
class _FrameProbe:
    path: Path
    sha256: str
    phash: int | None
    error: str


def _probe_frame(path: Path) -> _FrameProbe:
    """Read one JPEG once and return its SHA-256 and 64-bit pHash."""
    try:
        data = path.read_bytes()
    except OSError as exc:
        return _FrameProbe(path, "", None, str(exc))
    digest = hashlib.sha256(data).hexdigest()
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            phash = int(str(imagehash.phash(image)), 16)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        return _FrameProbe(path, digest, None, str(exc))
    return _FrameProbe(path, digest, phash, "")


def _iter_frame_probes(frames: list[Path], workers: int):
    """Yield probes in ``frames`` order. Workers only parallelize the probe."""
    if workers <= 1 or len(frames) <= 1:
        for path in frames:
            yield _probe_frame(path)
        return
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for start in range(0, len(frames), _PROBE_CHUNK):
            yield from pool.map(_probe_frame, frames[start : start + _PROBE_CHUNK])


def _phash_bit_blocks(hamming_max: int) -> list[tuple[int, int]]:
    """Split 64 bits into ``hamming_max + 1`` blocks.

    Two hashes within this distance share at least one identical block.
    """
    block_count = hamming_max + 1
    base, remainder = divmod(PHASH_BITS, block_count)
    blocks: list[tuple[int, int]] = []
    shift = 0
    for index in range(block_count):
        width = base + (1 if index < remainder else 0)
        if width <= 0:
            continue
        blocks.append((shift, (1 << width) - 1))
        shift += width
    return blocks


class _KeptPhashIndex:
    """Exact or radius lookup over pHash values already kept, in insertion order."""

    def __init__(self, hamming_max: int) -> None:
        self.hamming_max = hamming_max
        self._exact: set[int] = set()
        self._blocks = (
            _phash_bit_blocks(hamming_max) if 0 < hamming_max < PHASH_BITS else []
        )
        self._buckets: list[dict[int, list[int]]] = [
            defaultdict(list) for _ in self._blocks
        ]

    def add(self, phash: int) -> None:
        if self.hamming_max <= 0:
            self._exact.add(phash)
            return
        for (shift, mask), bucket in zip(self._blocks, self._buckets, strict=True):
            bucket[(phash >> shift) & mask].append(phash)

    def matches(self, phash: int) -> bool:
        if self.hamming_max <= 0:
            return phash in self._exact
        for (shift, mask), bucket in zip(self._blocks, self._buckets, strict=True):
            for kept in bucket.get((phash >> shift) & mask, []):
                if (phash ^ kept).bit_count() <= self.hamming_max:
                    return True
        return False


def _renumber_selected_frames(save_dir: Path, prefix: str, freq: int) -> None:
    """Map ffmpeg's output sequence onto decoded-frame indexes."""
    for index in reversed(_frame_indexes(save_dir, prefix)):
        source = save_dir / f"{prefix}_{index:05d}.jpg"
        target = save_dir / f"{prefix}_{index * freq:05d}.jpg"
        if source != target:
            source.rename(target)


class VideoProcessor(object):
    @staticmethod
    def extract_frame_from_video(
        path_video: str,
        path_save: str,
        freq: int = 5,
        prefix: str | None = None,
        on_progress: Callable[[int, int, int], None] | None = None,
    ) -> ExtractResult:
        """Extract frames from a video file at a fixed frame interval.

        Decoding uses ffmpeg so a corrupt packet is skipped and later frames are
        still written. Frame numbers count successfully decoded frames. With
        ``freq`` of 1, ``undecodable`` is the container frame count minus the
        number of frames written.

        Args:
            path_video: Path of the video file.
            path_save: Directory where extracted frames are saved.
            freq: Save one frame every ``freq`` decoded frames. Defaults to 5.
            prefix: Optional filename prefix. Defaults to the video stem.
                When set, saved names are ``{prefix}_{video_stem}_{frame:05d}.jpg``.
            on_progress: Optional callback ``(frames_read, total_frames, saved)``.
                ``total_frames`` is 0 when the container does not report a length.
                Calls are throttled to about 10 Hz, with a final call after ffmpeg exits.

        Returns:
            Saved frame count, container frame count, and undecodable frame count.

        Raises:
            ValueError: ``freq`` is less than 1.
            RuntimeError: ffmpeg is missing, or the video cannot be opened and no frame was written.
        """
        if freq < 1:
            raise ValueError(f"freq must be >= 1, got {freq}")
        if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
            raise RuntimeError("ffmpeg and ffprobe must be installed and on PATH")

        frame_prefix = frame_filename_prefix(path_video, prefix)
        save_dir = Path(path_save)
        save_dir.mkdir(parents=True, exist_ok=True)
        container_frames = _container_frame_count(path_video)
        pattern = str(save_dir / f"{frame_prefix.replace('%', '%%')}_%05d.jpg")
        command = [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-loglevel",
            "error",
            "-progress",
            "pipe:1",
            "-i",
            path_video,
            "-map",
            "0:v:0",
            *passthrough_frame_sync_args(),
            "-q:v",
            "2",
            "-start_number",
            "0",
        ]
        if freq > 1:
            command.extend(["-vf", f"select=not(mod(n\\,{freq}))"])
        command.append(pattern)

        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        stderr_lines: list[str] = []
        stderr_thread = _start_reader(process.stderr, stderr_lines)
        last_emit = 0.0
        try:
            assert process.stdout is not None
            for line in process.stdout:
                saved_now = _progress_frame(line)
                if saved_now is None:
                    continue
                now = time.monotonic()
                if on_progress is not None and now - last_emit >= 0.1:
                    on_progress(saved_now * freq, container_frames, saved_now)
                    last_emit = now
        finally:
            return_code = process.wait()
            stderr_thread.join()

        if freq > 1:
            _renumber_selected_frames(save_dir, frame_prefix, freq)
        saved = len(_frame_indexes(save_dir, frame_prefix))
        if on_progress is not None:
            on_progress(saved * freq, container_frames, saved)
        if return_code != 0 and saved == 0:
            detail = stderr_lines[-1].strip() if stderr_lines else "ffmpeg failed"
            raise RuntimeError(f"Failed to open video: {path_video}: {detail}")

        undecodable = 0
        if freq == 1 and container_frames > saved:
            undecodable = container_frames - saved
        return ExtractResult(
            saved=saved,
            container_frames=container_frames,
            undecodable=undecodable,
        )

    @staticmethod
    def merge_image_to_video(
        dir_image,
        path_video,
        img_size: tuple,
        fourcc=cv2.VideoWriter_fourcc(*"XVID"),
        frame_rate: int = 30,
        fn=lambda x: int(x.stem),
    ):
        """Merge images in a directory into a video.

        Args:
            dir_image: Directory of source images.
            path_video: Output video path.
            img_size: Video size as ``(width, height)``.
            fourcc: OpenCV fourcc code.
            frame_rate: Output frame rate.
            fn: Unused sort key kept for call-site compatibility.
        """
        print("-" * 70)
        print("Start merge image to video")
        out = cv2.VideoWriter(
            str(path_video), fourcc, frame_rate, img_size, True
        )
        count = 0
        path_images = [p for p in dir_image.iterdir()]
        path_images.sort()
        # path_images.sort(key=fn)
        for path_image in path_images:
            img = cv2.imread(str(path_image))
            out.write(img)
        if img.shape[0] != img_size[1] or img.shape[1] != img_size[0]:
            print(
                "Warn : Image sizes are inconsistent: image size {}*{} != video size {}*{}".format(
                    img.shape[1],
                    img.shape[0],
                    img_size[0],
                    img_size[1],
                )
            )
        print(
            "Extract {}/{} frame from {} to {}".format(
                count, len(path_images), dir_image, path_video
            )
        )
        print("End merge image to video")
        print("*" * 70)
