"""Command line for platform video downloads."""

from pathlib import Path

import typer

from .bilibili.cookies import default_cookies_path
from .bilibili.login import ensure_bilibili_login
from .bilibili.search import BilibiliSearcher
from .bilibili.space import BilibiliUploaderClient
from .catalog import parse_iso_date
from .collect import CollectResult, collect_uploaders, collect_videos
from .covers import fill_task_covers
from .pace import (
    COVER_DELAY_SECONDS,
    COVER_WORKERS,
    DOWNLOAD_DELAY_SECONDS,
    KEYWORD_DELAY_SECONDS,
    PAGE_DELAY_SECONDS,
    SEARCH_DELAY_SECONDS,
    UP_ARCHIVE_PAGE_DELAY_SECONDS,
)
from .review import run_review
from .task import resolve_task_dir
from .video_download import download_task_videos

app = typer.Typer(name="download")


def _merge_collect_results(
    first: CollectResult, second: CollectResult
) -> CollectResult:
    """Combine two collect summaries from one CLI invocation."""
    return CollectResult(
        task_path=second.task_path,
        searched=first.searched + second.searched,
        skipped=first.skipped + second.skipped,
        new_videos=first.new_videos + second.new_videos,
        truncated=first.truncated + second.truncated,
        failed=first.failed + second.failed,
        split=first.split + second.split,
    )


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
        help="Series task directory, for example 婴儿.",
    ),
    keyword: list[str] | None = typer.Option(
        None,
        "--keyword",
        help="Search keyword. Repeat to collect more than one word.",
    ),
    uploader: list[str] | None = typer.Option(
        None,
        "--up",
        help=(
            "Uploader name, mid, or space URL. Repeat to collect more than one. "
            "A duplicated name stops and lists candidate mids."
        ),
    ),
    date_from: str | None = typer.Option(
        None,
        "--from",
        help=(
            "Start date, YYYY-MM-DD. Required for keyword collect. "
            "Optional for uploader collect."
        ),
    ),
    date_to: str | None = typer.Option(
        None,
        "--to",
        help=(
            "End date, YYYY-MM-DD, inclusive. Required for keyword collect. "
            "Optional for uploader collect."
        ),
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
    """Search videos by keyword, uploader, and optional date window."""
    if platform != "bilibili":
        typer.secho(
            f"collect currently supports bilibili, got {platform}",
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=1)
    keywords = [item.strip() for item in (keyword or []) if item.strip()]
    uploaders = [item.strip() for item in (uploader or []) if item.strip()]
    if not keywords and not uploaders:
        typer.secho("collect needs --keyword, --up, or both", fg=typer.colors.RED)
        raise typer.Exit(code=1)
    if keywords and (not date_from or not date_to):
        typer.secho(
            "keyword collect needs both --from and --to",
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=1)
    if (date_from is None) != (date_to is None):
        typer.secho("pass both --from and --to, or neither", fg=typer.colors.RED)
        raise typer.Exit(code=1)
    try:
        start = parse_iso_date(date_from) if date_from else None
        end = parse_iso_date(date_to) if date_to else None
        search_cookies = _resolve_search_cookies(cookies, login)
        result = None
        if uploaders:
            result = collect_uploaders(
                task,
                uploaders,
                BilibiliUploaderClient(
                    search_cookies,
                    page_delay=PAGE_DELAY_SECONDS,
                    archive_delay=UP_ARCHIVE_PAGE_DELAY_SECONDS,
                    on_status=lambda message: typer.echo(message),
                ),
                date_from=start,
                date_to=end,
                on_status=lambda message: typer.echo(message),
                search_delay=search_delay,
                keyword_delay=max(KEYWORD_DELAY_SECONDS, search_delay),
            )
        if keywords:
            if start is None or end is None:
                raise ValueError("keyword collect needs both --from and --to")
            keyword_result = collect_videos(
                task,
                keywords,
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
            result = (
                keyword_result
                if result is None
                else _merge_collect_results(result, keyword_result)
            )
        if result is None:
            raise ValueError("collect needs --keyword, --up, or both")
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
        f"Open the workbench with: lovely_utils download app --task {result.task_path}"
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
        help="Series task directory, for example 婴儿.",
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


@app.command("video")
def video(
    task: Path = typer.Option(
        ...,
        "--task",
        exists=False,
        help="Series task with reviewed is_download values.",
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
    """Download is_download=1 rows into the series videos folder."""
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
        result = download_task_videos(
            task,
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
        f"{result.already_downloaded} already downloaded, "
        f"{result.skipped} skipped, {result.pending_review} pending review"
    )
    if result.failed:
        raise typer.Exit(code=1)


@app.command("app")
def workbench(
    task: Path = typer.Option(
        ...,
        "--task",
        help=(
            "Series task folder, for example 婴儿. Empty folders are "
            "initialized; existing task folders are opened."
        ),
    ),
    host: str = typer.Option("127.0.0.1", "--host", help="Workbench server host."),
    port: int = typer.Option(8765, "--port", help="Workbench server port."),
    open_browser: bool = typer.Option(
        True,
        "--open/--no-open",
        help="Open the workbench in a browser.",
    ),
):
    """Open the local workbench for collect, review, covers, and download."""
    try:
        resolve_task_dir(task)
        run_review(
            task,
            host=host,
            port=port,
            open_browser=open_browser,
            create=True,
        )
    except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc


@app.command("review")
def review(
    task: Path = typer.Option(
        ...,
        "--task",
        help=(
            "Series task folder, for example 婴儿. Empty folders are "
            "initialized; existing task folders are opened."
        ),
    ),
    host: str = typer.Option("127.0.0.1", "--host", help="Workbench server host."),
    port: int = typer.Option(8765, "--port", help="Workbench server port."),
    open_browser: bool = typer.Option(
        True,
        "--open/--no-open",
        help="Open the workbench in a browser.",
    ),
):
    """Open the local workbench. Same page as download app."""
    workbench(task=task, host=host, port=port, open_browser=open_browser)
