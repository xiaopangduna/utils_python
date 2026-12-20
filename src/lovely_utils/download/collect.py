"""Collect daily keyword search hits into a series workbook."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from .catalog import (
    CATALOG_TZ,
    SEARCH_DONE,
    SEARCH_FAILED,
    SEARCH_PARTIAL,
    SEARCH_SKIP_STATUSES,
    SEARCH_TRUNCATED,
    SUPPORTED_COLLECT_PLATFORMS,
    DaySearcher,
    SearchRow,
    VideoRow,
    iter_days,
    merge_video,
    now_text,
    video_from_hit,
)
from .covers import cover_dir_for, ensure_cover_file
from .pace import (
    COVER_DELAY_SECONDS,
    KEYWORD_DELAY_SECONDS,
    SEARCH_DELAY_SECONDS,
    Sleeper,
    sleep_seconds,
)
from .workbook import load_catalog, save_catalog

StatusCallback = Callable[[str], None]


@dataclass(frozen=True)
class CollectResult:
    """Summary of one collect run."""

    task_path: Path
    searched: int
    skipped: int
    new_videos: int
    truncated: int
    failed: int


def collect_videos(
    task_path: Path,
    keywords: list[str],
    date_from: date,
    date_to: date,
    searcher: DaySearcher,
    today: date | None = None,
    on_status: StatusCallback | None = None,
    search_delay: float = SEARCH_DELAY_SECONDS,
    keyword_delay: float = KEYWORD_DELAY_SECONDS,
    cover_delay: float = COVER_DELAY_SECONDS,
    download_covers: bool = True,
    sleeper: Sleeper | None = None,
) -> CollectResult:
    """Search each keyword by day and merge hits into ``task_path``.

    Completed and truncated daily searches are skipped. The workbook is saved
    after every search so an interrupted run can resume. Search and cover
    requests wait and retry when Bilibili rate-limits the client.

    Raises:
        ValueError: Keywords are empty, the platform is unsupported, or the
            date range is invalid.
    """
    cleaned_keywords = _clean_keywords(keywords)
    if searcher.platform not in SUPPORTED_COLLECT_PLATFORMS:
        raise ValueError(f"Collect is not supported for platform: {searcher.platform}")

    days = iter_days(date_from, date_to)
    current_day = today or datetime.now(CATALOG_TZ).date()
    videos, searches = load_catalog(task_path)
    video_index = {row.key: row for row in videos}
    search_index = {row.key: row for row in searches}
    cover_dir = cover_dir_for(task_path)

    searched = 0
    skipped = 0
    new_videos = 0
    truncated = 0
    failed = 0
    searched_any = False

    for keyword_index, keyword in enumerate(cleaned_keywords):
        if keyword_index > 0:
            sleep_seconds(keyword_delay, sleeper)
        for day in days:
            day_text = day.isoformat()
            key = (searcher.platform, keyword, day_text, day_text)
            existing = search_index.get(key)
            if existing is not None and existing.status in SEARCH_SKIP_STATUSES:
                skipped += 1
                _emit(
                    on_status, f"skip {keyword} {day_text}: already {existing.status}"
                )
                continue

            if searched_any:
                sleep_seconds(search_delay, sleeper)
            started_at = now_text()
            _emit(on_status, f"search {keyword} {day_text}")
            try:
                result = searcher.search_day(keyword, day)
            except (FileNotFoundError, RuntimeError, ValueError) as exc:
                failed += 1
                row = SearchRow(
                    platform=searcher.platform,
                    keyword=keyword,
                    date_from=day_text,
                    date_to=day_text,
                    status=SEARCH_FAILED,
                    started_at=started_at,
                    finished_at=now_text(),
                    error=str(exc),
                )
                _upsert_search(searches, search_index, row)
                save_catalog(task_path, list(video_index.values()), searches)
                _emit(on_status, f"failed {keyword} {day_text}: {exc}")
                searched_any = True
                continue

            added = 0
            seen_at = now_text()
            day_rows: list[VideoRow] = []
            for hit in result.hits:
                current = video_index.get((hit.platform, hit.video_id))
                if current is None:
                    current = video_from_hit(hit, keyword, seen_at)
                    video_index[(hit.platform, hit.video_id)] = current
                    added += 1
                else:
                    merge_video(current, hit, keyword)
                day_rows.append(current)

            if download_covers:
                _fill_covers(
                    day_rows,
                    cover_dir,
                    cover_delay,
                    on_status,
                    sleeper,
                )

            if result.truncated:
                status = SEARCH_TRUNCATED
                truncated += 1
            elif day >= current_day:
                status = SEARCH_PARTIAL
            else:
                status = SEARCH_DONE

            row = SearchRow(
                platform=searcher.platform,
                keyword=keyword,
                date_from=day_text,
                date_to=day_text,
                status=status,
                hit_count=str(len(result.hits)),
                new_count=str(added),
                started_at=started_at,
                finished_at=now_text(),
            )
            _upsert_search(searches, search_index, row)
            searched += 1
            new_videos += added
            searched_any = True
            save_catalog(task_path, _sorted_videos(video_index), searches)
            _emit(
                on_status,
                f"{status} {keyword} {day_text}: hits {len(result.hits)}, new {added}",
            )

    if download_covers:
        _fill_covers(
            list(video_index.values()),
            cover_dir,
            cover_delay,
            on_status,
            sleeper,
        )
    save_catalog(task_path, _sorted_videos(video_index), searches)
    return CollectResult(
        task_path=task_path,
        searched=searched,
        skipped=skipped,
        new_videos=new_videos,
        truncated=truncated,
        failed=failed,
    )


def _fill_covers(
    videos: list[VideoRow],
    cover_dir: Path,
    cover_delay: float,
    on_status: StatusCallback | None,
    sleeper: Sleeper | None,
) -> None:
    for video in videos:
        if video.cover and Path(video.cover).is_file():
            continue
        cover_url, cover_path = ensure_cover_file(
            video.video_id,
            cover_dir,
            cover_url=video.cover_url,
            delay=cover_delay,
            on_status=on_status,
            sleeper=sleeper,
        )
        if cover_url:
            video.cover_url = cover_url
        if cover_path:
            video.cover = cover_path


def _clean_keywords(keywords: list[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in keywords:
        keyword = raw.strip()
        if not keyword or keyword in seen:
            continue
        seen.add(keyword)
        cleaned.append(keyword)
    if not cleaned:
        raise ValueError("At least one search keyword is required")
    return cleaned


def _upsert_search(
    searches: list[SearchRow],
    search_index: dict[tuple[str, str, str, str], SearchRow],
    row: SearchRow,
) -> None:
    current = search_index.get(row.key)
    if current is None:
        searches.append(row)
        search_index[row.key] = row
        return
    current.status = row.status
    current.hit_count = row.hit_count
    current.new_count = row.new_count
    current.started_at = row.started_at
    current.finished_at = row.finished_at
    current.error = row.error
    current.date_to = row.date_to


def _sorted_videos(video_index: dict[tuple[str, str], VideoRow]) -> list[VideoRow]:
    return sorted(
        video_index.values(),
        key=lambda row: (row.pubdate, row.platform, row.video_id),
    )


def _emit(on_status: StatusCallback | None, message: str) -> None:
    if on_status is not None:
        on_status(message)
