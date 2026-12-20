import csv
import shutil
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from lovely_utils.audio.filename import (
    dedup_key,
    library_filename,
    parse_filename,
    parse_song_name,
    sort_artists,
)
from lovely_utils.audio.library import scan_library
from lovely_utils.audio.lyric_search import LyricMatch
from lovely_utils.audio.metadata_search import MetadataMatch
from lovely_utils.audio.review import read_review, write_review
from lovely_utils.audio.tags import read_audio_tags, write_audio_tags
from lovely_utils.audio.workflow import dedup_songs, normalize_songs, tag_songs
from lovely_utils.cli import app

runner = CliRunner()


def _require_ffmpeg() -> None:
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is required")


def _write_tone(path: Path, duration: float = 1.0) -> None:
    _require_ffmpeg()
    suffix = path.suffix.lower()
    codec = "flac" if suffix == ".flac" else "libmp3lame"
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
            f"sine=frequency=440:duration={duration}",
            "-c:a",
            codec,
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip() or f"failed to write {path}")


def test_parse_bilibili_filename_extracts_artist_and_title():
    parsed = parse_filename(
        "【4K怀旧音乐】梅艳芳原唱《女人花》无损音质修复官方MV [BV1v841147Cb]"
    )
    assert parsed.artist == "梅艳芳"
    assert parsed.title == "女人花"


def test_sort_artists_uses_pinyin_and_ignores_input_order():
    assert sort_artists("田馥甄, 五月天") == "田馥甄, 五月天"
    assert sort_artists("五月天, 田馥甄") == "田馥甄, 五月天"
    assert sort_artists("周杰伦, 蔡依林") == "蔡依林, 周杰伦"
    assert sort_artists("伍佰, China Blue") == "China Blue, 伍佰"
    assert dedup_key(sort_artists("田馥甄 / 五月天"), "爱情的模样") == dedup_key(
        sort_artists("五月天, 田馥甄"), "爱情的模样"
    )


def test_parse_song_name_prefers_existing_tags(tmp_path: Path):
    path = tmp_path / "random.mp3"
    parsed = parse_song_name(path, tag_artist="梅艳芳", tag_title="女人花")
    assert parsed.artist == "梅艳芳"
    assert parsed.title == "女人花"
    assert parsed.note == "from tags"


def test_normalize_writes_pending_review_table(tmp_path: Path):
    source = tmp_path / "【4K】梅艳芳原唱《女人花》.mp3"
    _write_tone(source)
    review = tmp_path / "review.csv"

    rows = normalize_songs([source], review)

    assert len(rows) == 1
    assert rows[0].artist == "梅艳芳"
    assert rows[0].title == "女人花"
    assert rows[0].artists_sorted == "梅艳芳"
    assert rows[0].normalized_name == "梅艳芳 - 女人花.mp3"
    assert rows[0].status == "pending"
    loaded = read_review(review)
    assert loaded[0].source == str(source.resolve())


def test_dedup_requires_human_approval(tmp_path: Path):
    source = tmp_path / "梅艳芳 - 女人花.mp3"
    _write_tone(source)
    review = tmp_path / "review.csv"
    library = tmp_path / "songs"
    library.mkdir()
    normalize_songs([source], review)

    with pytest.raises(ValueError, match="pending"):
        dedup_songs(review, library)


def test_dedup_marks_library_and_swapped_artist_duplicates(tmp_path: Path):
    library = tmp_path / "songs"
    library.mkdir()
    existing = library / "蔡依林, 周杰伦 - 布拉格广场.mp3"
    _write_tone(existing)
    write_audio_tags(existing, "布拉格广场", "蔡依林, 周杰伦", "", "", "")

    incoming = tmp_path / "周杰伦, 蔡依林 - 布拉格广场.mp3"
    fresh = tmp_path / "梅艳芳 - 女人花.mp3"
    _write_tone(incoming)
    _write_tone(fresh)
    review = tmp_path / "review.csv"
    rows = normalize_songs([incoming, fresh], review)
    for row in rows:
        row.status = "approved"
    write_review(review, rows)

    dedup_songs(review, library)
    loaded = {row.title: row for row in read_review(review)}
    assert loaded["布拉格广场"].dedup_status == "duplicate"
    assert loaded["布拉格广场"].keep == "no"
    assert loaded["女人花"].dedup_status == "new"
    assert loaded["女人花"].keep == "yes"


def test_dedup_marks_flac_upgrade_when_library_has_mp3(tmp_path: Path):
    library = tmp_path / "songs"
    library.mkdir()
    existing = library / "梅艳芳 - 女人花.mp3"
    _write_tone(existing)
    incoming = tmp_path / "梅艳芳 - 女人花.flac"
    _write_tone(incoming)
    review = tmp_path / "review.csv"
    rows = normalize_songs([incoming], review)
    rows[0].status = "approved"
    write_review(review, rows)

    dedup_songs(review, library)
    loaded = read_review(review)[0]
    assert loaded.dedup_status == "upgrade"
    assert loaded.keep == "pending"


def test_tag_writes_library_name_tags_and_lyrics(tmp_path: Path):
    source = tmp_path / "raw.mp3"
    _write_tone(source)
    review = tmp_path / "review.csv"
    rows = normalize_songs([source], review, title="女人花", artist="梅艳芳")
    rows[0].status = "approved"
    rows[0].keep = "yes"
    rows[0].dedup_status = "new"
    rows[0].artists_sorted = "梅艳芳"
    rows[0].normalized_name = library_filename("梅艳芳", "女人花", ".mp3")
    write_review(review, rows)
    save_dir = tmp_path / "ready"

    results = tag_songs(
        review,
        save_dir,
        metadata_lookup=lambda title, artist, duration: MetadataMatch(
            album="女人花", year="1997", duration_seconds=duration
        ),
        lyric_lookup=lambda title, artist, duration: LyricMatch(
            lyrics="[00:01.00]demo",
            synced=True,
            duration_seconds=duration,
            track_name=title,
            artist_name=artist,
        ),
    )

    output = save_dir / "梅艳芳 - 女人花.mp3"
    assert results[0].output == output
    tags = read_audio_tags(output)
    assert tags.title == "女人花"
    assert tags.artist == "梅艳芳"
    assert tags.album == "女人花"
    assert tags.year == "1997"
    assert "demo" in tags.lyrics
    assert not list(save_dir.glob("*.lrc"))


def test_tag_cli_rejects_pending_keep(tmp_path: Path):
    source = tmp_path / "梅艳芳 - 女人花.mp3"
    _write_tone(source)
    review = tmp_path / "review.csv"
    rows = normalize_songs([source], review)
    rows[0].status = "approved"
    rows[0].keep = "pending"
    write_review(review, rows)

    result = runner.invoke(
        app,
        ["audio", "tag", "--review", str(review), "--save-dir", str(tmp_path / "ready")],
    )
    assert result.exit_code == 1
    assert "keep decision" in result.stdout


def test_normalize_cli_writes_review(tmp_path: Path):
    source = tmp_path / "梅艳芳 - 女人花.mp3"
    _write_tone(source)
    review = tmp_path / "review.csv"
    result = runner.invoke(
        app,
        [
            "audio",
            "normalize",
            "--audio",
            str(source),
            "--review",
            str(review),
        ],
    )
    assert result.exit_code == 0, result.stdout
    with review.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows[0]["normalized_name"] == "梅艳芳 - 女人花.mp3"


def test_scan_library_matches_sorted_artists(tmp_path: Path):
    library = tmp_path / "songs"
    library.mkdir()
    path = library / "周杰伦, 蔡依林 - 布拉格广场.mp3"
    _write_tone(path)
    index = scan_library(library)
    key = dedup_key(sort_artists("蔡依林, 周杰伦"), "布拉格广场")
    assert key in index
