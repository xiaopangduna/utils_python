"""Command line for platform video downloads."""

from pathlib import Path

import typer

from .bilibili.cookies import default_cookies_path
from .bilibili.login import ensure_bilibili_login
from .bilibili.search import BilibiliSearcher
from .catalog import parse_iso_date
from .collect import collect_videos
from .covers import fill_task_covers
from .dispatcher import download_video
from .inputs import collect_download_urls
from .models import QUALITIES, DownloadResult, Quality
from .pace import (
    COVER_DELAY_SECONDS,
    DOWNLOAD_DELAY_SECONDS,
    KEYWORD_DELAY_SECONDS,
    PAGE_DELAY_SECONDS,
    SEARCH_DELAY_SECONDS,
    call_with_retry,
    sleep_seconds,
)
from .table_download import download_from_table

app = typer.Typer(name="download")


@app.command("login")
def login(
    cookies: Path | None = typer.Option(
        None,
        "--cookies",
        exists=False,
        dir_okay=False,
        help="Where to save the Netscape cookies file.",
    ),
    relogin: bool = typer.Option(
        False,
        "--relogin",
        help="Ignore a saved session and scan a new QR code.",
    ),
):
    """Log in to Bilibili with a QR code and save the session."""
    try:
        path = ensure_bilibili_login(
            cookies,
            on_status=lambda message: typer.echo(message),
            relogin=relogin,
        )
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc
    typer.secho(f"logged in: {path}", fg=typer.colors.GREEN)


@app.command("video")
def video(
    url: list[str] | None = typer.Option(
        None,
        "--url",
        help="Video page URL. Repeat to download more than one.",
    ),
    url_file: list[Path] | None = typer.Option(
        None,
        "--url-file",
        exists=False,
        dir_okay=False,
        help="Text file with one URL per line. Repeat to load more than one file.",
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
        help="best, 4k, 1080p, 720p, or 480p.",
    ),
    login: bool = typer.Option(
        False,
        "--login/--no-login",
        help="Use the logged-in path. Scans a QR code when no valid session exists.",
    ),
    cookies: Path | None = typer.Option(
        None,
        "--cookies",
        exists=False,
        dir_okay=False,
        help="Netscape cookies file. On the login path this is also the save location.",
    ),
    download_delay: float = typer.Option(
        DOWNLOAD_DELAY_SECONDS,
        "--download-delay",
        help="Seconds to wait between video downloads.",
    ),
):
    """Download videos with or without a Bilibili login."""
    if quality not in QUALITIES:
        allowed = ", ".join(QUALITIES)
        typer.secho(
            f"quality must be one of {allowed}, got {quality}", fg=typer.colors.RED
        )
        raise typer.Exit(code=1)

    selected_quality: Quality = quality  # type: ignore[assignment]
    try:
        urls = collect_download_urls(url, url_file)
    except (FileNotFoundError, ValueError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    total = len(urls)
    failed: list[tuple[str, str]] = []
    succeeded = 0
    shared_cookies = cookies
    if login:
        try:
            shared_cookies = ensure_bilibili_login(
                cookies,
                on_status=lambda message: typer.echo(message),
            )
        except (FileNotFoundError, RuntimeError, ValueError) as exc:
            typer.secho(str(exc), fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc

    for index, item in enumerate(urls, start=1):
        if index > 1:
            sleep_seconds(download_delay)
        typer.echo(f"[{index}/{total}] {item}")
        last_status = ""

        def report(status: str, current: int = index, count: int = total) -> None:
            nonlocal last_status
            if status == last_status:
                return
            last_status = status
            typer.echo(f"  [{current}/{count}] {status}")

        try:
            result = call_with_retry(
                lambda url=item: download_video(
                    url,
                    save_dir,
                    quality=selected_quality,
                    cookies=shared_cookies,
                    login=False,
                    on_progress=report,
                ),
                label=item,
                on_status=lambda message: typer.echo(message),
            )
        except (FileNotFoundError, RuntimeError, ValueError) as exc:
            failed.append((item, str(exc)))
            typer.secho(f"[{index}/{total}] failed: {exc}", fg=typer.colors.RED)
            continue
        if not isinstance(result, DownloadResult):
            failed.append((item, "unexpected download result"))
            typer.secho(
                f"[{index}/{total}] failed: unexpected download result",
                fg=typer.colors.RED,
            )
            continue
        succeeded += 1
        typer.secho(
            f"[{index}/{total}] saved {result.path}",
            fg=typer.colors.GREEN,
        )

    typer.echo(f"done: {succeeded} succeeded, {len(failed)} failed")
    if failed:
        raise typer.Exit(code=1)


def _resolve_search_cookies(
    cookies: Path | None,
    login: bool,
) -> Path | None:
    if login:
        return ensure_bilibili_login(
            cookies,
            on_status=lambda message: typer.echo(message),
        )
    if cookies is not None:
        return cookies
    default_path = default_cookies_path()
    if default_path.is_file():
        return default_path
    return None


@app.command("collect")
def collect(
    task: Path = typer.Option(
        ...,
        "--task",
        help="Series workbook path, for example 婴儿.xlsx.",
    ),
    keyword: list[str] = typer.Option(
        ...,
        "--keyword",
        help="Search keyword. Repeat to collect more than one word.",
    ),
    date_from: str = typer.Option(
        ...,
        "--from",
        help="Start date, YYYY-MM-DD. The range is searched by month, then split if needed.",
    ),
    date_to: str = typer.Option(
        ...,
        "--to",
        help="End date, YYYY-MM-DD, inclusive.",
    ),
    platform: str = typer.Option(
        "bilibili",
        "--platform",
        help="Search platform. The first version supports bilibili.",
    ),
    login: bool = typer.Option(
        False,
        "--login/--no-login",
        help="Use a logged-in Bilibili session while searching.",
    ),
    cookies: Path | None = typer.Option(
        None,
        "--cookies",
        exists=False,
        dir_okay=False,
        help="Netscape cookies file used for search requests.",
    ),
    search_delay: float = typer.Option(
        SEARCH_DELAY_SECONDS,
        "--search-delay",
        help="Seconds to wait between search windows.",
    ),
):
    """Search videos by keyword and date window, then write the series workbook."""
    if platform != "bilibili":
        typer.secho(
            f"collect currently supports bilibili, got {platform}",
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=1)
    try:
        start = parse_iso_date(date_from)
        end = parse_iso_date(date_to)
        search_cookies = _resolve_search_cookies(cookies, login)
        result = collect_videos(
            task,
            keyword,
            start,
            end,
            BilibiliSearcher(
                search_cookies,
                page_delay=PAGE_DELAY_SECONDS,
                on_status=lambda message: typer.echo(message),
            ),
            on_status=lambda message: typer.echo(message),
            search_delay=search_delay,
            keyword_delay=max(KEYWORD_DELAY_SECONDS, search_delay),
        )
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    typer.echo(
        "collect done: "
        f"searched {result.searched}, skipped {result.skipped}, "
        f"new {result.new_videos}, split {result.split}, "
        f"truncated {result.truncated}, failed {result.failed}"
    )
    typer.echo(f"wrote {result.task_path}")
    typer.echo(
        "Review the videos sheet, score relevance from 1 to 5, and set keep to yes or no."
    )
    typer.echo(
        f"Fill missing covers with: lovely_utils download covers --task {result.task_path}"
    )
    if result.failed:
        raise typer.Exit(code=1)


@app.command("covers")
def covers(
    task: Path = typer.Option(
        ...,
        "--task",
        help="Series workbook path, for example 婴儿.xlsx.",
    ),
    cover_delay: float = typer.Option(
        COVER_DELAY_SECONDS,
        "--cover-delay",
        help="Seconds to wait between cover downloads.",
    ),
):
    """Download missing covers and embed thumbnails in the series workbook."""
    try:
        result = fill_task_covers(
            task,
            delay=cover_delay,
            on_status=lambda message: typer.echo(message),
        )
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    typer.echo(
        "covers done: "
        f"filled {result.filled}, reused {result.reused}, missing {result.missing}"
    )
    typer.echo(f"wrote {result.task_path}")


@app.command("from-table")
def from_table(
    task: Path = typer.Option(
        ...,
        "--task",
        exists=False,
        dir_okay=False,
        help="Series workbook with reviewed keep values.",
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
        help="best, 4k, 1080p, 720p, or 480p.",
    ),
    login: bool = typer.Option(
        False,
        "--login/--no-login",
        help="Use the logged-in path. Scans a QR code when no valid session exists.",
    ),
    cookies: Path | None = typer.Option(
        None,
        "--cookies",
        exists=False,
        dir_okay=False,
        help="Netscape cookies file. On the login path this is also the save location.",
    ),
    download_delay: float = typer.Option(
        DOWNLOAD_DELAY_SECONDS,
        "--download-delay",
        help="Seconds to wait between video downloads.",
    ),
):
    """Download keep=yes rows from a series workbook and write status back."""
    if quality not in QUALITIES:
        allowed = ", ".join(QUALITIES)
        typer.secho(
            f"quality must be one of {allowed}, got {quality}", fg=typer.colors.RED
        )
        raise typer.Exit(code=1)

    selected_quality: Quality = quality  # type: ignore[assignment]
    shared_cookies = cookies
    if login:
        try:
            shared_cookies = ensure_bilibili_login(
                cookies,
                on_status=lambda message: typer.echo(message),
            )
        except (FileNotFoundError, RuntimeError, ValueError) as exc:
            typer.secho(str(exc), fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc

    try:
        result = download_from_table(
            task,
            save_dir,
            quality=selected_quality,
            cookies=shared_cookies,
            on_status=lambda message: typer.echo(message),
            download_delay=download_delay,
        )
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    typer.echo(
        "done: "
        f"{result.succeeded} succeeded, {result.failed} failed, "
        f"{result.skipped} skipped, {result.pending_review} pending review"
    )
    if result.failed:
        raise typer.Exit(code=1)
