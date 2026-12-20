"""Collect download URLs from CLI flags and URL list files."""

from pathlib import Path


def read_url_file(path: Path) -> list[str]:
    """Read one URL list file.

    Empty lines and lines starting with ``#`` are skipped. Surrounding
    whitespace is removed.

    Raises:
        FileNotFoundError: ``path`` does not exist.
        ValueError: ``path`` is not a file.
    """
    path = path.expanduser()
    if not path.exists():
        raise FileNotFoundError(f"URL file does not exist: {path}")
    if not path.is_file():
        raise ValueError(f"URL file is not a file: {path}")

    urls: list[str] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        urls.append(line)
    return urls


def collect_download_urls(
    urls: list[str] | None = None,
    url_files: list[Path] | None = None,
) -> list[str]:
    """Merge ``--url`` values and URL files, keeping the first copy of each URL.

    Raises:
        FileNotFoundError: A URL file does not exist, or no URL was collected.
        ValueError: A URL file path is not a file.
    """
    collected: list[str] = []
    seen: set[str] = set()

    def add(url: str) -> None:
        cleaned = url.strip()
        if not cleaned or cleaned in seen:
            return
        seen.add(cleaned)
        collected.append(cleaned)

    for url in urls or []:
        add(url)
    for url_file in url_files or []:
        for url in read_url_file(url_file):
            add(url)

    if not collected:
        raise FileNotFoundError("No download URLs found")
    return collected
