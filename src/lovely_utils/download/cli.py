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
    COVER_WORKERS,
    DOWNLOAD_DELAY_SECONDS,
    KEYWORD_DELAY_SECONDS,
    PAGE_DELAY_SECONDS,
    SEARCH_DELAY_SECONDS,
    call_with_retry,
    sleep_seconds,
)
from .review import run_review
from .store import load_catalog
from .table_download import download_from_table
from .task import prepare_task, resolve_task_dir
from .workbook import save_catalog as export_workbook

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
        help="Series task path, for example 婴儿 or 婴儿.xlsx.",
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
    """Search videos by keyword and date window, then write the series catalog."""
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
        "Review covers with: "
        f"lovely_utils download review --task {result.task_path}"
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
        help="Series task path, for example 婴儿 or 婴儿.xlsx.",
    ),
    cover_delay: float = typer.Option(
        COVER_DELAY_SECONDS,
        "--cover-delay",
        help="Seconds each worker waits after a cover download.",
    ),
    cover_workers: int = typer.Option(
        COVER_WORKERS,
        "--cover-workers",
        min=1,
        help="Number of cover downloads to run at the same time.",
    ),
    month: str = typer.Option(
        "",
        "--month",
        help="Only download covers for one publish month, for example 2026-10.",
    ),
):
    """Download missing covers into the series task directory."""
    try:
        result = fill_task_covers(
            task,
            delay=cover_delay,
            workers=cover_workers,
            month=month,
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
        help="Series task with reviewed keep values.",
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
    """Download keep=yes rows from a series task and write status back."""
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


@app.command("review")
def review(
    task: Path = typer.Option(
        ...,
        "--task",
        help="Series task path, for example 婴儿 or 婴儿.xlsx.",
    ),
    host: str = typer.Option("127.0.0.1", "--host", help="Review server host."),
    port: int = typer.Option(8765, "--port", help="Review server port."),
    open_browser: bool = typer.Option(
        True,
        "--open/--no-open",
        help="Open the review page in a browser.",
    ),
):
    """Open a local page for reviewing covers and marking keep decisions."""
    try:
        run_review(task, host=host, port=port, open_browser=open_browser)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc


@app.command("export")
def export_catalog(
    task: Path = typer.Option(
        ...,
        "--task",
        help="Series task path, for example 婴儿 or 婴儿.xlsx.",
    ),
    output: Path | None = typer.Option(
        None,
        "--out",
        help="Excel path to write. Defaults to the task directory name plus .xlsx.",
    ),
):
    """Export the series catalog to Excel without embedding cover images."""
    try:
        task_dir = prepare_task(task, create=False)
        videos, searches = load_catalog(task_dir)
        destination = output or resolve_task_dir(task_dir).with_suffix(".xlsx")
        export_workbook(destination, videos, searches, embed_covers=False)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc
    typer.echo(f"wrote {destination}")
