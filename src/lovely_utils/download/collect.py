"""Collect keyword search hits into a series catalog by date window."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from .catalog import (
    CATALOG_TZ,
    COLLECT_RUN_DONE,
    COLLECT_RUN_FAILED,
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
from .covers import attach_cached_cover
from .pace import (
    KEYWORD_DELAY_SECONDS,
    SEARCH_DELAY_SECONDS,
    Sleeper,
    sleep_seconds,
)
from .store import (
    fail_interrupted_collect_runs,
    finish_collect_run,
    load_catalog,
    save_catalog,
    start_collect_run,
)
from .task import cover_dir_for, prepare_task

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
    sleeper: Sleeper | None = None,
) -> CollectResult:
    """Search each keyword by month window and merge hits into ``task_path``.

    Windows that reach the 1000-result cap are split in half until they fit or
    become a single day. After a keyword finishes, adjacent completed windows
    in the same month are probed as one range and merged when that range is
    still under the cap. Existing coverage that intersects the request is
    probed on the original window; matching counts are skipped, and only
    uncovered gaps are searched. Search rows for one keyword stay
    non-overlapping. The catalog is saved after every window so an
    interrupted run can resume. Collect writes video links and cover URLs;
    local cover images are filled later by ``fill_task_covers``.

    Raises:
        ValueError: Keywords are empty, the platform is unsupported, or the
            date range is invalid.
    """
    cleaned_keywords = _clean_keywords(keywords)
    if searcher.platform not in SUPPORTED_COLLECT_PLATFORMS:
        raise ValueError(f"Collect is not supported for platform: {searcher.platform}")

    task_path = prepare_task(task_path, create=True)
    fail_interrupted_collect_runs(task_path)
    run_id = start_collect_run(
        task_path,
        cleaned_keywords,
        date_from.isoformat(),
        date_to.isoformat(),
        platform=searcher.platform,
    )
    try:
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
            sleeper=sleeper,
            on_status=on_status,
        )

        for keyword_index, keyword in enumerate(cleaned_keywords):
            if keyword_index > 0:
                sleep_seconds(keyword_delay, sleeper)
            _collect_keyword(state, keyword, date_from, date_to)

        save_catalog(task_path, _sorted_videos(state.video_index), state.searches)
        failed = state.result.failed
        finish_collect_run(
            task_path,
            run_id,
            status=COLLECT_RUN_FAILED if failed else COLLECT_RUN_DONE,
            new_count=state.result.new_videos,
            videos_total=len(state.video_index),
            searched=state.result.searched,
            skipped=state.result.skipped,
            split=state.result.split,
            truncated=state.result.truncated,
            failed=failed,
            error=f"{failed} windows failed" if failed else "",
        )
        return state.result
    except Exception as exc:
        videos, _ = load_catalog(task_path)
        finish_collect_run(
            task_path,
            run_id,
            status=COLLECT_RUN_FAILED,
            videos_total=len(videos),
            error=str(exc),
        )
        raise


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
    _merge_adjacent_done_windows(state, keyword)
    _drop_covered_split_rows(state, keyword)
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


def _merge_adjacent_done_windows(state: _CollectState, keyword: str) -> None:
    rows = [
        row
        for row in state.searches
        if row.platform == state.searcher.platform
        and row.keyword == keyword
        and row.status == SEARCH_DONE
        and window_dates(row.date_from, row.date_to)[1] < state.current_day
    ]
    rows.sort(key=lambda row: (row.date_from, row.date_to))
    if len(rows) < 2:
        return

    current = rows[0]
    merged_any = False
    for nxt in rows[1:]:
        current_from, current_to = window_dates(current.date_from, current.date_to)
        next_from, next_to = window_dates(nxt.date_from, nxt.date_to)
        contiguous = next_from == current_to + timedelta(days=1)
        same_month = current_from.strftime("%Y-%m") == next_to.strftime("%Y-%m")
        if not contiguous or not same_month:
            current = nxt
            continue
        probe = _probe_merge_window(state, keyword, current_from, next_to)
        if probe is None or probe.overflow or probe.num_results >= SEARCH_RESULT_CAP:
            current = nxt
            continue
        merged = SearchRow(
            platform=state.searcher.platform,
            keyword=keyword,
            date_from=current.date_from,
            date_to=nxt.date_to or nxt.date_from,
            status=SEARCH_DONE,
            hit_count=str(probe.num_results),
            new_count=str(
                (_parse_hit_count(current.new_count) or 0)
                + (_parse_hit_count(nxt.new_count) or 0)
            ),
            started_at=current.started_at,
            finished_at=now_text(),
        )
        _drop_search(state, current)
        _drop_search(state, nxt)
        _upsert_search(state.searches, state.search_index, merged)
        current = merged
        merged_any = True
        _emit(
            state.on_status,
            f"merge {_window_label(keyword, merged.date_from, merged.date_to)}: "
            f"hits {merged.hit_count}",
        )
    if merged_any:
        save_catalog(state.task_path, _sorted_videos(state.video_index), state.searches)


def _probe_merge_window(
    state: _CollectState,
    keyword: str,
    date_from: date,
    date_to: date,
) -> SearchRangeResult | None:
    label = _window_label(keyword, date_from.isoformat(), date_to.isoformat())
    if state.searched_any:
        sleep_seconds(state.search_delay, state.sleeper)
    _emit(state.on_status, f"probe merge {label}")
    try:
        probe = state.searcher.probe_range(keyword, date_from, date_to)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        _emit(state.on_status, f"keep split {label}: {exc}")
        state.searched_any = True
        return None
    state.searched_any = True
    if probe.overflow or probe.num_results >= SEARCH_RESULT_CAP:
        _emit(
            state.on_status,
            f"keep split {label}: live {probe.num_results}",
        )
    return probe


def _drop_covered_split_rows(state: _CollectState, keyword: str) -> None:
    covered = [
        window_dates(row.date_from, row.date_to)
        for row in _coverage_rows(state, keyword)
    ]
    drop = [
        row
        for row in state.searches
        if row.platform == state.searcher.platform
        and row.keyword == keyword
        and row.status == SEARCH_SPLIT
        and not subtract_ranges(*window_dates(row.date_from, row.date_to), covered)
    ]
    if not drop:
        return
    for row in drop:
        _drop_search(state, row)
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
    for hit in result.hits:
        current = state.video_index.get((hit.platform, hit.video_id))
        if current is None:
            current = video_from_hit(hit, keyword, seen_at)
            state.video_index[(hit.platform, hit.video_id)] = current
            added += 1
        else:
            merge_video(current, hit, keyword)
        attach_cached_cover(current, state.cover_dir)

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
