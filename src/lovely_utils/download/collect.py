"""Collect keyword search hits into a series workbook by date window."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from .catalog import (
    CATALOG_TZ,
    SEARCH_COVER_STATUSES,
    SEARCH_DONE,
    SEARCH_FAILED,
    SEARCH_PARTIAL,
    SEARCH_RESULT_CAP,
    SEARCH_SKIP_STATUSES,
    SEARCH_SPLIT,
    SEARCH_TRUNCATED,
    SUPPORTED_COLLECT_PLATFORMS,
    RangeSearcher,
    SearchRangeResult,
    SearchRow,
    VideoRow,
    iter_month_windows,
    merge_video,
    now_text,
    ranges_overlap,
    split_range,
    subtract_ranges,
    video_from_hit,
    window_dates,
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


@dataclass
class CollectResult:
    """Summary of one collect run."""

    task_path: Path
    searched: int = 0
    skipped: int = 0
    new_videos: int = 0
    truncated: int = 0
    failed: int = 0
    split: int = 0


@dataclass
class _CollectState:
    task_path: Path
    searcher: RangeSearcher
    current_day: date
    video_index: dict[tuple[str, str], VideoRow]
    searches: list[SearchRow]
    search_index: dict[tuple[str, str, str, str], SearchRow]
    cover_dir: Path
    result: CollectResult
    search_delay: float
    cover_delay: float
    download_covers: bool
    sleeper: Sleeper | None
    on_status: StatusCallback | None
    searched_any: bool = False


def collect_videos(
    task_path: Path,
    keywords: list[str],
    date_from: date,
    date_to: date,
    searcher: RangeSearcher,
    today: date | None = None,
    on_status: StatusCallback | None = None,
    search_delay: float = SEARCH_DELAY_SECONDS,
    keyword_delay: float = KEYWORD_DELAY_SECONDS,
    cover_delay: float = COVER_DELAY_SECONDS,
    download_covers: bool = True,
    sleeper: Sleeper | None = None,
) -> CollectResult:
    """Search each keyword by month window and merge hits into ``task_path``.

    Windows that reach the 1000-result cap are split in half until they fit or
    become a single day. Existing coverage that intersects the request is
    probed on the original window; matching counts are skipped, and only
    uncovered gaps are searched. Search rows for one keyword stay
    non-overlapping. The workbook is saved after every window so an
    interrupted run can resume.

    Raises:
        ValueError: Keywords are empty, the platform is unsupported, or the
            date range is invalid.
    """
    cleaned_keywords = _clean_keywords(keywords)
    if searcher.platform not in SUPPORTED_COLLECT_PLATFORMS:
        raise ValueError(f"Collect is not supported for platform: {searcher.platform}")

    videos, searches = load_catalog(task_path)
    state = _CollectState(
        task_path=task_path,
        searcher=searcher,
        current_day=today or datetime.now(CATALOG_TZ).date(),
        video_index={row.key: row for row in videos},
        searches=searches,
        search_index={row.key: row for row in searches},
        cover_dir=cover_dir_for(task_path),
        result=CollectResult(task_path=task_path),
        search_delay=search_delay,
        cover_delay=cover_delay,
        download_covers=download_covers,
        sleeper=sleeper,
        on_status=on_status,
    )

    for keyword_index, keyword in enumerate(cleaned_keywords):
        if keyword_index > 0:
            sleep_seconds(keyword_delay, sleeper)
        _collect_keyword(state, keyword, date_from, date_to)

    if download_covers:
        _fill_covers(
            list(state.video_index.values()),
            state.cover_dir,
            cover_delay,
            on_status,
            sleeper,
        )
    save_catalog(task_path, _sorted_videos(state.video_index), state.searches)
    return state.result


def _collect_keyword(
    state: _CollectState,
    keyword: str,
    date_from: date,
    date_to: date,
) -> None:
    _resolve_overlapping_coverage(state, keyword)
    for row in _intersecting_coverage(state, keyword, date_from, date_to):
        start, end = window_dates(row.date_from, row.date_to)
        _collect_window(state, keyword, start, end)
    covered = [
        window_dates(row.date_from, row.date_to)
        for row in _coverage_rows(state, keyword)
    ]
    for gap_from, gap_to in subtract_ranges(date_from, date_to, covered):
        for window_from, window_to in iter_month_windows(gap_from, gap_to):
            _collect_window(state, keyword, window_from, window_to)
    _drop_redundant_searches(state, keyword)


def _coverage_rows(state: _CollectState, keyword: str) -> list[SearchRow]:
    rows = [
        row
        for row in state.searches
        if row.platform == state.searcher.platform
        and row.keyword == keyword
        and row.status in SEARCH_COVER_STATUSES
    ]
    return sorted(rows, key=lambda row: (row.date_from, row.date_to))


def _intersecting_coverage(
    state: _CollectState,
    keyword: str,
    date_from: date,
    date_to: date,
) -> list[SearchRow]:
    request = (date_from, date_to)
    return [
        row
        for row in _coverage_rows(state, keyword)
        if ranges_overlap(window_dates(row.date_from, row.date_to), request)
    ]


def _resolve_overlapping_coverage(state: _CollectState, keyword: str) -> None:
    rows = _coverage_rows(state, keyword)
    overlapping = [
        row
        for row in rows
        if any(
            other is not row
            and ranges_overlap(
                window_dates(row.date_from, row.date_to),
                window_dates(other.date_from, other.date_to),
            )
            for other in rows
        )
    ]
    if not overlapping:
        return

    verified: list[SearchRow] = []
    for row in overlapping:
        start, end = window_dates(row.date_from, row.date_to)
        if row.status == SEARCH_PARTIAL or end >= state.current_day:
            continue
        if _window_count_matches(state, keyword, start, end, row):
            verified.append(row)

    verified.sort(
        key=lambda row: (
            -(
                window_dates(row.date_from, row.date_to)[1]
                - window_dates(row.date_from, row.date_to)[0]
            ).days,
            row.date_from,
        )
    )
    selected: list[SearchRow] = []
    for row in verified:
        current = window_dates(row.date_from, row.date_to)
        if any(
            ranges_overlap(current, window_dates(item.date_from, item.date_to))
            for item in selected
        ):
            continue
        selected.append(row)

    selected_keys = {row.key for row in selected}
    for row in overlapping:
        if row.key in selected_keys:
            continue
        start, end = window_dates(row.date_from, row.date_to)
        keep_partial = (
            row.status == SEARCH_PARTIAL or end >= state.current_day
        ) and not any(
            ranges_overlap(
                (start, end),
                window_dates(item.date_from, item.date_to),
            )
            for item in selected
        )
        if keep_partial:
            selected.append(row)
            selected_keys.add(row.key)
            continue
        _drop_search(state, row)
        _emit(
            state.on_status,
            f"drop {_window_label(keyword, row.date_from, row.date_to)}: overlapping coverage",
        )
    save_catalog(state.task_path, _sorted_videos(state.video_index), state.searches)


def _drop_redundant_searches(state: _CollectState, keyword: str) -> None:
    coverage = _coverage_rows(state, keyword)
    drop: list[SearchRow] = []
    for row in state.searches:
        if row.platform != state.searcher.platform or row.keyword != keyword:
            continue
        if row.status in SEARCH_COVER_STATUSES or row.status == SEARCH_SPLIT:
            continue
        current = window_dates(row.date_from, row.date_to)
        if any(
            ranges_overlap(current, window_dates(item.date_from, item.date_to))
            for item in coverage
        ):
            drop.append(row)
    if not drop:
        return
    for row in drop:
        _drop_search(state, row)
    save_catalog(state.task_path, _sorted_videos(state.video_index), state.searches)


def _drop_search(state: _CollectState, row: SearchRow) -> None:
    state.searches[:] = [item for item in state.searches if item.key != row.key]
    state.search_index.pop(row.key, None)


def _window_count_matches(
    state: _CollectState,
    keyword: str,
    date_from: date,
    date_to: date,
    existing: SearchRow,
) -> bool:
    label = _window_label(keyword, date_from.isoformat(), date_to.isoformat())
    if state.searched_any:
        sleep_seconds(state.search_delay, state.sleeper)
    _emit(state.on_status, f"probe {label}")
    try:
        probe = state.searcher.probe_range(keyword, date_from, date_to)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        _emit(state.on_status, f"failed {label}: {exc}")
        state.searched_any = True
        return False
    state.searched_any = True
    stored = _parse_hit_count(existing.hit_count)
    live = probe.num_results
    overflow_window = live >= SEARCH_RESULT_CAP and date_from != date_to
    return stored is not None and stored == live and not overflow_window


def _collect_window(
    state: _CollectState,
    keyword: str,
    date_from: date,
    date_to: date,
) -> None:
    from_text = date_from.isoformat()
    to_text = date_to.isoformat()
    label = _window_label(keyword, from_text, to_text)
    key = (state.searcher.platform, keyword, from_text, to_text)
    existing = state.search_index.get(key)
    if existing is not None and existing.status == SEARCH_SPLIT:
        _emit(state.on_status, f"split {label}: resume child windows")
        left, right = split_range(date_from, date_to)
        _collect_window(state, keyword, left[0], left[1])
        _collect_window(state, keyword, right[0], right[1])
        return
    if (
        existing is not None
        and existing.status in SEARCH_SKIP_STATUSES
        and _should_skip_after_probe(state, keyword, date_from, date_to, existing)
    ):
        return

    if state.searched_any:
        sleep_seconds(state.search_delay, state.sleeper)
    started_at = now_text()
    _emit(state.on_status, f"search {label}")
    try:
        result = state.searcher.search_range(keyword, date_from, date_to)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        state.result.failed += 1
        row = SearchRow(
            platform=state.searcher.platform,
            keyword=keyword,
            date_from=from_text,
            date_to=to_text,
            status=SEARCH_FAILED,
            started_at=started_at,
            finished_at=now_text(),
            error=str(exc),
        )
        _upsert_search(state.searches, state.search_index, row)
        save_catalog(
            state.task_path,
            list(state.video_index.values()),
            state.searches,
        )
        _emit(state.on_status, f"failed {label}: {exc}")
        state.searched_any = True
        return

    state.searched_any = True
    if result.overflow and date_from != date_to:
        row = SearchRow(
            platform=state.searcher.platform,
            keyword=keyword,
            date_from=from_text,
            date_to=to_text,
            status=SEARCH_SPLIT,
            hit_count=str(result.num_results),
            new_count="0",
            started_at=started_at,
            finished_at=now_text(),
        )
        _upsert_search(state.searches, state.search_index, row)
        state.result.split += 1
        save_catalog(
            state.task_path,
            _sorted_videos(state.video_index),
            state.searches,
        )
        _emit(
            state.on_status,
            f"split {label}: hits {result.num_results}, divide window",
        )
        left, right = split_range(date_from, date_to)
        _collect_window(state, keyword, left[0], left[1])
        _collect_window(state, keyword, right[0], right[1])
        return

    added = 0
    seen_at = now_text()
    window_rows: list[VideoRow] = []
    for hit in result.hits:
        current = state.video_index.get((hit.platform, hit.video_id))
        if current is None:
            current = video_from_hit(hit, keyword, seen_at)
            state.video_index[(hit.platform, hit.video_id)] = current
            added += 1
        else:
            merge_video(current, hit, keyword)
        window_rows.append(current)

    if state.download_covers:
        _fill_covers(
            window_rows,
            state.cover_dir,
            state.cover_delay,
            state.on_status,
            state.sleeper,
        )

    if result.truncated or result.overflow:
        status = SEARCH_TRUNCATED
        state.result.truncated += 1
    elif date_to >= state.current_day:
        status = SEARCH_PARTIAL
    else:
        status = SEARCH_DONE

    row = SearchRow(
        platform=state.searcher.platform,
        keyword=keyword,
        date_from=from_text,
        date_to=to_text,
        status=status,
        hit_count=str(_reported_hit_count(result)),
        new_count=str(added),
        started_at=started_at,
        finished_at=now_text(),
    )
    _upsert_search(state.searches, state.search_index, row)
    state.result.searched += 1
    state.result.new_videos += added
    save_catalog(
        state.task_path,
        _sorted_videos(state.video_index),
        state.searches,
    )
    _emit(
        state.on_status,
        f"{status} {label}: hits {len(result.hits)}, new {added}",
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


def _should_skip_after_probe(
    state: _CollectState,
    keyword: str,
    date_from: date,
    date_to: date,
    existing: SearchRow,
) -> bool:
    from_text = date_from.isoformat()
    to_text = date_to.isoformat()
    label = _window_label(keyword, from_text, to_text)
    if state.searched_any:
        sleep_seconds(state.search_delay, state.sleeper)
    _emit(state.on_status, f"probe {label}")
    try:
        probe = state.searcher.probe_range(keyword, date_from, date_to)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        state.result.failed += 1
        row = SearchRow(
            platform=state.searcher.platform,
            keyword=keyword,
            date_from=from_text,
            date_to=to_text,
            status=SEARCH_FAILED,
            hit_count=existing.hit_count,
            new_count=existing.new_count,
            started_at=now_text(),
            finished_at=now_text(),
            error=str(exc),
        )
        _upsert_search(state.searches, state.search_index, row)
        save_catalog(
            state.task_path,
            list(state.video_index.values()),
            state.searches,
        )
        _emit(state.on_status, f"failed {label}: {exc}")
        state.searched_any = True
        return True

    state.searched_any = True
    stored = _parse_hit_count(existing.hit_count)
    live = probe.num_results
    overflow_window = live >= SEARCH_RESULT_CAP and date_from != date_to
    if stored is not None and stored == live and not overflow_window:
        state.result.skipped += 1
        _emit(state.on_status, f"skip {label}: count still {live}")
        return True
    _emit(
        state.on_status,
        f"recount {label}: stored {existing.hit_count or '?'}, live {live}",
    )
    return False


def _reported_hit_count(result: SearchRangeResult) -> int:
    if result.num_results:
        return result.num_results
    return len(result.hits)


def _parse_hit_count(value: str) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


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


def _window_label(keyword: str, date_from: str, date_to: str) -> str:
    if date_from == date_to:
        return f"{keyword} {date_from}"
    return f"{keyword} {date_from}~{date_to}"


def _emit(on_status: StatusCallback | None, message: str) -> None:
    if on_status is not None:
        on_status(message)
