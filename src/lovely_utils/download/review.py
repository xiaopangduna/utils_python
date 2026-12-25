"""Local cover-review server for a series catalog."""

from __future__ import annotations

import json
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .covers import cover_file_for
from .store import catalog_summary, load_catalog, update_video_review
from .task import cover_dir_for, prepare_task

REVIEW_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>封面审核</title>
  <style>
    :root { color-scheme: dark; }
    body { margin: 0; font-family: sans-serif; background: #111; color: #eee; }
    header { position: sticky; top: 0; background: #1b1b1b; padding: 12px 16px;
             display: flex; gap: 12px; flex-wrap: wrap; align-items: center;
             border-bottom: 1px solid #333; }
    header strong { font-size: 18px; }
    input, select, button { background: #222; color: #eee; border: 1px solid #444;
                            border-radius: 6px; padding: 6px 8px; }
    #grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
            gap: 12px; padding: 16px; }
    .card { background: #1c1c1c; border: 2px solid #333; border-radius: 10px;
            overflow: hidden; cursor: pointer; }
    .card.active { border-color: #4ea1ff; }
    .card.yes { border-color: #3d9a5f; }
    .card.no { border-color: #b55252; }
    .card img { width: 100%; aspect-ratio: 16/9; object-fit: cover; background: #000; display: block; }
    .meta { padding: 8px 10px 10px; }
    .title { font-size: 14px; line-height: 1.35; height: 2.7em; overflow: hidden; }
    .sub { color: #aaa; font-size: 12px; margin-top: 4px; }
    .help { color: #aaa; font-size: 12px; }
    #empty { padding: 40px; text-align: center; color: #aaa; }
  </style>
</head>
<body>
  <header>
    <strong>封面审核</strong>
    <span id="summary"></span>
    <select id="keepFilter">
      <option value="pending">待审核</option>
      <option value="yes">已保留</option>
      <option value="no">已排除</option>
      <option value="">全部</option>
    </select>
    <select id="monthFilter"><option value="">全部月份</option></select>
    <select id="keywordFilter"><option value="">全部关键词</option></select>
    <select id="cardSize">
      <option value="240">小卡片</option>
      <option value="320" selected>中卡片</option>
      <option value="420">大卡片</option>
    </select>
    <input id="query" placeholder="搜索标题 / BV号 / 作者">
    <a href="/compare" style="color:#8cbcff">尺寸对照</a>
    <button id="prevPage">上一页</button>
    <button id="nextPage">下一页</button>
    <span class="help">Y 保留 · N 排除 · 1-5 相关分 · ←/→ 切换 · Enter 打开视频</span>
  </header>
  <div id="grid"></div>
  <div id="empty" hidden>没有符合条件的视频</div>
  <script>
    const state = { items: [], index: 0, offset: 0, limit: 60, total: 0 };
    const grid = document.getElementById("grid");
    const empty = document.getElementById("empty");

    async function loadSummary() {
      const data = await fetch("/api/summary").then(r => r.json());
      document.getElementById("summary").textContent =
        `共 ${data.videos_total} · 待审 ${data.keep_pending} · 保留 ${data.keep_yes} · 排除 ${data.keep_no}`;
    }

    async function loadFilters() {
      const data = await fetch("/api/filters").then(r => r.json());
      const monthFilter = document.getElementById("monthFilter");
      const keywordFilter = document.getElementById("keywordFilter");
      data.months.forEach(month => {
        const option = document.createElement("option");
        option.value = month;
        option.textContent = month;
        monthFilter.appendChild(option);
      });
      data.keywords.forEach(keyword => {
        const option = document.createElement("option");
        option.value = keyword;
        option.textContent = keyword;
        keywordFilter.appendChild(option);
      });
      if (data.default_month) monthFilter.value = data.default_month;
    }

    function applyCardSize() {
      const size = document.getElementById("cardSize").value;
      grid.style.gridTemplateColumns = `repeat(auto-fill, minmax(${size}px, 1fr))`;
    }

    async function loadPage() {
      const keep = document.getElementById("keepFilter").value;
      const month = document.getElementById("monthFilter").value;
      const keyword = document.getElementById("keywordFilter").value;
      const query = document.getElementById("query").value.trim();
      const params = new URLSearchParams({
        keep, month, keyword, q: query, offset: String(state.offset), limit: String(state.limit)
      });
      const data = await fetch("/api/videos?" + params.toString()).then(r => r.json());
      state.items = data.items;
      state.total = data.total;
      state.index = 0;
      render();
      await loadSummary();
    }

    function render() {
      grid.innerHTML = "";
      empty.hidden = state.items.length > 0;
      state.items.forEach((item, index) => {
        const card = document.createElement("article");
        card.className = "card" + (index === state.index ? " active" : "") +
          (item.keep === "yes" ? " yes" : item.keep === "no" ? " no" : "");
        card.innerHTML = `
          <img src="${item.cover_src}" alt="">
          <div class="meta">
            <div class="title">${escapeHtml(item.title || item.video_id)}</div>
            <div class="sub">${escapeHtml(item.video_id)} · ${escapeHtml(item.author || "")}
              · ${escapeHtml(item.keep)}${item.relevance ? " · " + item.relevance : ""}</div>
          </div>`;
        card.onclick = () => { state.index = index; render(); };
        grid.appendChild(card);
      });
      const active = grid.children[state.index];
      if (active) active.scrollIntoView({ block: "nearest" });
    }

    async function review(patch) {
      const item = state.items[state.index];
      if (!item) return;
      const response = await fetch("/api/review", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ video_id: item.video_id, ...patch })
      });
      const updated = await response.json();
      state.items[state.index] = { ...item, ...updated };
      if (document.getElementById("keepFilter").value === "pending" && updated.keep !== "pending") {
        state.items.splice(state.index, 1);
        if (state.index >= state.items.length) state.index = Math.max(0, state.items.length - 1);
        if (!state.items.length) await loadPage();
        else render();
      } else {
        render();
      }
      await loadSummary();
    }

    function escapeHtml(value) {
      return String(value).replace(/[&<>"']/g, ch => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
      }[ch]));
    }

    document.getElementById("keepFilter").onchange = () => { state.offset = 0; loadPage(); };
    document.getElementById("monthFilter").onchange = () => { state.offset = 0; loadPage(); };
    document.getElementById("keywordFilter").onchange = () => { state.offset = 0; loadPage(); };
    document.getElementById("cardSize").onchange = applyCardSize;
    document.getElementById("query").onchange = () => { state.offset = 0; loadPage(); };
    document.getElementById("prevPage").onclick = () => {
      state.offset = Math.max(0, state.offset - state.limit); loadPage();
    };
    document.getElementById("nextPage").onclick = () => {
      if (state.offset + state.limit < state.total) { state.offset += state.limit; loadPage(); }
    };
    document.addEventListener("keydown", event => {
      if (event.target.matches("input, select, textarea")) return;
      if (event.key === "ArrowRight" || event.key === "j") {
        state.index = Math.min(state.items.length - 1, state.index + 1); render();
      } else if (event.key === "ArrowLeft" || event.key === "k") {
        state.index = Math.max(0, state.index - 1); render();
      } else if (event.key === "y" || event.key === "Y") {
        review({ keep: "yes" });
      } else if (event.key === "n" || event.key === "N") {
        review({ keep: "no" });
      } else if ("12345".includes(event.key)) {
        review({ relevance: event.key });
      } else if (event.key === "Enter" && state.items[state.index]) {
        window.open(state.items[state.index].url, "_blank");
      }
    });
    applyCardSize();
    loadFilters().then(loadPage);
  </script>
</body>
</html>
"""

COMPARE_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <title>封面尺寸对照</title>
  <style>
    body { margin: 0; font-family: sans-serif; background: #111; color: #eee; }
    header { padding: 16px; border-bottom: 1px solid #333; }
    a { color: #8cbcff; }
    .row { padding: 16px; border-bottom: 1px solid #222; }
    .sizes { display: grid; grid-template-columns: repeat(3, minmax(240px, 1fr)); gap: 12px; }
    img { width: 100%; aspect-ratio: 16/9; object-fit: cover; background: #000; }
    .label { color: #aaa; font-size: 13px; margin: 6px 0 10px; }
  </style>
</head>
<body>
  <header>
    <a href="/">返回审核</a>
    <strong> 同一封面三种尺寸：320 / 672 / 1280</strong>
  </header>
  <div id="rows"></div>
  <script>
    fetch("/api/compare").then(r => r.json()).then(data => {
      const root = document.getElementById("rows");
      data.items.forEach(item => {
        const row = document.createElement("section");
        row.className = "row";
        row.innerHTML = `<div>${item.video_id} · ${item.title}</div>
          <div class="sizes">
            ${["320", "672", "1280"].map(size => `
              <div>
                <div class="label">${size}w · ${item.sizes[size].width}x${item.sizes[size].height} · ${item.sizes[size].kb} KB</div>
                <img src="${item.sizes[size].src}" alt="${size}">
              </div>`).join("")}
          </div>`;
        root.appendChild(row);
      });
    });
  </script>
</body>
</html>
"""


def serve_review(
    task_path: Path,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
) -> ThreadingHTTPServer:
    """Start the local review server and optionally open a browser."""
    prepare_task(task_path, create=False)
    server = ThreadingHTTPServer((host, port), _handler_for(task_path))
    url = f"http://{host}:{server.server_address[1]}/"
    if open_browser:
        webbrowser.open(url)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    server.review_url = url  # type: ignore[attr-defined]
    return server


def run_review(
    task_path: Path,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
) -> None:
    """Serve the review page until interrupted."""
    server = serve_review(task_path, host=host, port=port, open_browser=open_browser)
    print(f"review: {server.review_url}")  # type: ignore[attr-defined]
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()


def _handler_for(task_path: Path) -> type[BaseHTTPRequestHandler]:
    cover_dir = cover_dir_for(task_path)

    class ReviewHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/":
                self._send(200, REVIEW_PAGE.encode("utf-8"), "text/html; charset=utf-8")
                return
            if parsed.path == "/api/summary":
                self._json(200, catalog_summary(task_path))
                return
            if parsed.path == "/api/filters":
                self._json(200, _catalog_filters(task_path))
                return
            if parsed.path == "/api/videos":
                self._json(200, _list_videos(task_path, parse_qs(parsed.query)))
                return
            if parsed.path == "/compare":
                self._send(
                    200, COMPARE_PAGE.encode("utf-8"), "text/html; charset=utf-8"
                )
                return
            if parsed.path == "/api/compare":
                self._json(200, _compare_items(task_path))
                return
            if parsed.path.startswith("/compare-covers/"):
                self._send_compare_cover(parsed.path)
                return
            if parsed.path.startswith("/covers/"):
                video_id = Path(parsed.path).stem
                cover_path = cover_file_for(cover_dir, video_id)
                if not cover_path.is_file():
                    self._json(404, {"error": "cover not found"})
                    return
                self._send(200, cover_path.read_bytes(), "image/jpeg")
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path != "/api/review":
                self._json(404, {"error": "not found"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length) or b"{}")
            try:
                video = update_video_review(
                    task_path,
                    str(payload.get("video_id") or ""),
                    keep=payload.get("keep"),
                    relevance=payload.get("relevance"),
                    note=payload.get("note"),
                )
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
                return
            self._json(200, _video_payload(video))

        def _send_compare_cover(self, path: str) -> None:
            parts = Path(path).parts
            if len(parts) < 4:
                self._json(404, {"error": "cover not found"})
                return
            size, filename = parts[-2], parts[-1]
            cover_path = (
                cover_dir_for(task_path).parent / "cover-compare" / size / filename
            )
            if not cover_path.is_file():
                self._json(404, {"error": "cover not found"})
                return
            self._send(200, cover_path.read_bytes(), "image/jpeg")

        def log_message(self, format: str, *args: object) -> None:
            return

        def _json(self, status: int, payload: object) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send(status, body, "application/json; charset=utf-8")

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return ReviewHandler


def _list_videos(task_path: Path, query: dict[str, list[str]]) -> dict[str, object]:
    videos, _ = load_catalog(task_path)
    keep = _first(query, "keep")
    month = _first(query, "month")
    keyword = _first(query, "keyword")
    text = _first(query, "q").lower()
    offset = int(_first(query, "offset") or 0)
    limit = int(_first(query, "limit") or 60)
    filtered = []
    for video in videos:
        if keep and video.keep != keep:
            continue
        if month and not video.pubdate.startswith(month):
            continue
        if keyword and keyword not in {
            part.strip() for part in video.keywords.split(",") if part.strip()
        }:
            continue
        haystack = (
            f"{video.video_id} {video.title} {video.author} {video.keywords}".lower()
        )
        if text and text not in haystack:
            continue
        filtered.append(video)
    page = filtered[offset : offset + limit]
    return {
        "total": len(filtered),
        "offset": offset,
        "limit": limit,
        "items": [_video_payload(video) for video in page],
    }


def _video_payload(video) -> dict[str, str]:
    return {
        "video_id": video.video_id,
        "title": video.title,
        "author": video.author,
        "url": video.url,
        "keep": video.keep,
        "relevance": video.relevance,
        "note": video.note,
        "keywords": video.keywords,
        "cover_src": f"/covers/{video.video_id}.jpg" if video.cover else "",
    }


def _catalog_filters(task_path: Path) -> dict[str, object]:
    videos, _ = load_catalog(task_path)
    months = sorted({video.pubdate[:7] for video in videos if len(video.pubdate) >= 7})
    keywords = sorted(
        {
            part.strip()
            for video in videos
            for part in video.keywords.split(",")
            if part.strip()
        }
    )
    cover_ids = {
        path.stem for path in cover_dir_for(task_path).glob("*.jpg") if path.is_file()
    }
    covered_months = sorted(
        {
            video.pubdate[:7]
            for video in videos
            if video.video_id in cover_ids and len(video.pubdate) >= 7
        }
    )
    default_month = (
        covered_months[-1] if covered_months else (months[-1] if months else "")
    )
    return {
        "months": months,
        "keywords": keywords,
        "default_month": default_month,
    }


def _compare_items(task_path: Path) -> dict[str, object]:
    compare_dir = cover_dir_for(task_path).parent / "cover-compare"
    videos, _ = load_catalog(task_path)
    by_id = {video.video_id: video for video in videos}
    items = []
    sample_dir = compare_dir / "672"
    if not sample_dir.is_dir():
        return {"items": []}
    for cover_path in sorted(sample_dir.glob("*.jpg")):
        video = by_id.get(cover_path.stem)
        sizes = {}
        for size in ("320", "672", "1280"):
            path = compare_dir / size / cover_path.name
            width, height, kb = _image_info(path)
            sizes[size] = {
                "src": f"/compare-covers/{size}/{cover_path.name}",
                "width": width,
                "height": height,
                "kb": kb,
            }
        items.append(
            {
                "video_id": cover_path.stem,
                "title": video.title if video is not None else cover_path.stem,
                "sizes": sizes,
            }
        )
    return {"items": items}


def _image_info(path: Path) -> tuple[int, int, float]:
    if not path.is_file():
        return 0, 0, 0.0
    try:
        from PIL import Image

        with Image.open(path) as image:
            width, height = image.size
    except OSError:
        width, height = 0, 0
    return width, height, round(path.stat().st_size / 1024, 1)


def _first(query: dict[str, list[str]], key: str) -> str:
    values = query.get(key) or [""]
    return values[0]
