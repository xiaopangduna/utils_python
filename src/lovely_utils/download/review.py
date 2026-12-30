"""Local workbench for collecting, reviewing, and downloading series videos."""

from __future__ import annotations

import json
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from pypinyin import lazy_pinyin

from .catalog import SEARCH_SPLIT, VideoRow
from .covers import cover_file_for
from .jobs import JobBusyError, JobRunner, session_status
from .store import (
    catalog_summary,
    fail_interrupted_collect_runs,
    load_catalog,
    load_collect_runs,
    update_video_review,
    update_videos_download,
)
from .task import cover_dir_for, prepare_task, resolve_task_dir

SEARCH_STATUS_LABELS = {
    "done": "完成",
    "partial": "未完成",
    "truncated": "截断",
    "failed": "失败",
}
COLLECT_RUN_STATUS_LABELS = {
    "running": "进行中",
    "done": "完成",
    "failed": "失败",
}
PLATFORM_LABELS = {
    "bilibili": "B站",
}

REVIEW_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>系列下载工作台</title>
  <style>
    :root { color-scheme: dark; }
    body { margin: 0; font-family: sans-serif; background: #111; color: #eee; }
    .chrome { position: sticky; top: 0; z-index: 2; background: #1b1b1b; }
    header, .view-bar { background: #1b1b1b; padding: 12px 16px;
             display: flex; gap: 12px; flex-wrap: wrap; align-items: center;
             border-bottom: 1px solid #333; }
    @media (max-width: 800px) {
      .chrome { position: static; }
    }
    header strong { font-size: 18px; }
    input, select, button { background: #222; color: #eee; border: 1px solid #444;
                            border-radius: 6px; padding: 6px 8px; }
    button { cursor: pointer; }
    button:disabled { opacity: 0.5; cursor: default; }
    button.tab.active { border-color: #4ea1ff; color: #d7ebff; }
    .panel { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
    .job-log { width: min(720px, 100%); height: 92px; overflow: auto; background: #161616;
              border: 1px solid #333; border-radius: 6px; padding: 8px; color: #bbb;
              font-size: 12px; white-space: pre-wrap; }
    #searchLogBar { width: 100%; }
    #searchLogBar > div { width: 100%; }
    #searchJobLog { width: 100%; min-height: 180px; height: 240px; max-height: 60vh;
                    resize: vertical; }
    .notice { margin: 12px 16px 0; padding: 10px 12px; border: 1px solid #5a4a22;
              background: #241e12; color: #e6d3a3; font-size: 13px; line-height: 1.5;
              border-radius: 6px; }
    #qrBox { display: none; align-items: center; gap: 8px; }
    #qrBox img { width: 120px; height: 120px; background: #fff; }
    #grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
            gap: 12px; padding: 16px; }
    .card { position: relative; background: #1c1c1c; border: 2px solid #333; border-radius: 10px;
            overflow: hidden; cursor: pointer; }
    .card.active { border-color: #4ea1ff; }
    .card.yes { border-color: #3d9a5f; }
    .card.no { border-color: #b55252; }
    .card img { width: 100%; aspect-ratio: 16/9; object-fit: cover; background: #000; display: block; }
    .card.picked { outline: 2px solid #4ea1ff; outline-offset: -2px; }
    .pick-bar { position: absolute; top: 0; left: 0; right: 0; z-index: 1;
                display: flex; align-items: center; gap: 8px; height: 32px; padding: 0 10px;
                background: rgba(17, 17, 17, 0.72); cursor: pointer; user-select: none;
                opacity: 0; pointer-events: none; transition: opacity 0.12s ease; }
    .card:hover .pick-bar, .card.picked .pick-bar { opacity: 1; pointer-events: auto; }
    .card.picked .pick-bar { background: rgba(30, 58, 95, 0.86); }
    .pick-bar .pick { width: 18px; height: 18px; margin: 0; pointer-events: none; }
    .pick-bar span { color: #ccc; font-size: 12px; }
    .meta { padding: 8px 10px 10px; }
    .title { font-size: 14px; line-height: 1.35; height: 2.7em; overflow: hidden; }
    .sub { color: #aaa; font-size: 12px; margin-top: 4px; }
    .meta, .title, .sub, td, th { user-select: text; }
    .title, .sub, td { cursor: text; }
    .help { color: #aaa; font-size: 12px; }
    #empty, #searchEmpty, #runEmpty { padding: 40px; text-align: center; color: #aaa; }
    #searchJobStatus, #reviewJobStatus { color: #8cbcff; }
    #searchView { overflow-x: auto; }
    .table-title { margin: 16px 16px 0; color: #ccc; font-size: 14px; font-weight: 500; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td { padding: 8px 16px; border-bottom: 1px solid #2a2a2a; text-align: left; }
    th, td:nth-child(n+2) { white-space: nowrap; }
    th { color: #aaa; font-weight: 500; }
    .num { text-align: right; font-variant-numeric: tabular-nums; }
    tfoot td { color: #ccc; }
  </style>
</head>
<body>
  <div class="chrome">
  <header>
    <strong>系列下载工作台</strong>
    <span id="taskName"></span>
    <span id="summary"></span>
    <span id="loginState" class="help"></span>
    <button id="tabSearch" class="tab" type="button">检索</button>
    <button id="tabReview" class="tab" type="button">审核</button>
  </header>
  </div>
  <section id="searchView">
    <div class="view-bar">
      <span class="help">平台</span>
      <span id="collectPlatform">B站</span>
      <input id="collectKeywords" placeholder="关键词，逗号分隔" size="22">
      <input id="collectUploaders" placeholder="UP主名字，逗号分隔" size="22">
      <input id="collectFrom" type="date">
      <input id="collectTo" type="date">
      <button id="collectBtn">收集</button>
    </div>
    <div class="view-bar" id="uploaderPickBar" hidden>
      <div>
        <div class="help">有重名或未精确匹配的 UP 主，请点选一个账号后再收集。</div>
        <div id="uploaderCandidates"></div>
      </div>
    </div>
    <div class="notice">
      注意：B站检索结果不稳定。同一日期窗口的接口条数可能前后变化，也可能误报接近 1000 条；日期过滤偶尔会漏出窗口外的视频。接口条数是最近一次探测值，入库条数是本地已保存数量，两者不必相等。再次收集仍可能补到新视频。当前只支持 B 站。按 UP 主收集时，名字如果重名或没有精确匹配，需要先点选账号。UP 主收集可以不填日期，不填就收全部公开投稿。
    </div>
    <div class="view-bar" id="searchLogBar">
      <div>
        <div id="searchJobStatus">空闲</div>
        <div id="searchJobLog" class="job-log"></div>
      </div>
    </div>
    <h2 class="table-title">检索记录</h2>
    <table>
      <thead>
        <tr>
          <th>开始时间</th>
          <th>结束时间</th>
          <th>平台</th>
          <th>关键词</th>
          <th>日期范围</th>
          <th>状态</th>
          <th class="num">新入库</th>
          <th class="num">总入库</th>
          <th class="num">搜索</th>
          <th class="num">跳过</th>
          <th class="num">失败</th>
        </tr>
      </thead>
      <tbody id="runRows"></tbody>
    </table>
    <div id="runEmpty" hidden>还没有检索记录</div>
    <h2 class="table-title">当前窗口</h2>
    <table>
      <thead>
        <tr>
          <th>平台</th>
          <th>关键词</th>
          <th>日期窗口</th>
          <th>状态</th>
          <th class="num">接口条数</th>
          <th class="num">入库条数</th>
        </tr>
      </thead>
      <tbody id="searchRows"></tbody>
      <tfoot id="searchTotal"></tfoot>
    </table>
    <div id="searchEmpty" hidden>还没有完成的检索窗口</div>
  </section>
  <section id="reviewView" hidden>
    <div class="view-bar">
      <select id="downloadFilter">
        <option value="pending">待审核</option>
        <option value="1">要下载</option>
        <option value="0">不下载</option>
        <option value="">全部</option>
      </select>
      <select id="monthFilter"><option value="">全部月份</option></select>
      <select id="keywordFilter"><option value="">全部关键词</option></select>
      <select id="sortFilter">
        <option value="author" selected>排序：UP主</option>
        <option value="pubdate">排序：发布时间</option>
      </select>
      <select id="cardSize">
        <option value="240">小卡片</option>
        <option value="320" selected>中卡片</option>
        <option value="420">大卡片</option>
      </select>
      <input id="query" placeholder="搜索标题 / BV号 / 作者">
      <button id="prevPage">上一页</button>
      <button id="nextPage">下一页</button>
      <button id="downloadBtn">下载已标记</button>
      <button id="loginBtn">登录</button>
      <button id="selectPageBtn" type="button">全选本页</button>
      <button id="selectFilteredBtn" type="button">全选当前筛选</button>
      <button id="clearSelectBtn" type="button">取消选择</button>
      <button id="batchYesBtn" type="button">下载</button>
      <button id="batchNoBtn" type="button">不下</button>
      <span id="selectedCount" class="help">已选 0 条</span>
      <span class="help">点卡片高亮 · 点选中栏勾选 · Shift 连选 · Ctrl 跨图选择 · Y 下载 · N 不下 · 1-5 相关分 · ←/→ 切换 · Enter 打开视频</span>
    </div>
    <div class="view-bar">
      <div>
        <div id="reviewJobStatus">空闲</div>
        <div id="reviewJobLog" class="job-log"></div>
      </div>
      <div id="qrBox">
        <img id="qrImage" alt="登录二维码">
        <span class="help">用手机 B 站 App 扫码</span>
      </div>
    </div>
    <div id="grid"></div>
    <div id="empty" hidden>没有符合条件的视频</div>
  </section>
  <script>
    const state = { items: [], index: 0, offset: 0, limit: 60, total: 0, jobStatus: "idle", coverStatus: "idle", jobError: "", view: "search", selected: new Set(), selectAnchorId: "" };
    const grid = document.getElementById("grid");
    const empty = document.getElementById("empty");
    const jobButtons = ["collectBtn", "downloadBtn", "loginBtn"];

    function showView(name) {
      state.view = name;
      document.getElementById("searchView").hidden = name !== "search";
      document.getElementById("reviewView").hidden = name !== "review";
      document.getElementById("tabSearch").classList.toggle("active", name === "search");
      document.getElementById("tabReview").classList.toggle("active", name === "review");
      if (name === "review") ensureCovers();
    }

    async function loadSummary() {
      const data = await fetch("/api/summary").then(r => r.json());
      document.getElementById("summary").textContent =
        `共 ${data.videos_total} · 待审 ${data.download_pending} · 下载 ${data.download_yes} · 排除 ${data.download_no} · 已有文件 ${data.has_download}`;
    }

    async function loadWorkbench() {
      const data = await fetch("/api/workbench").then(r => r.json());
      document.getElementById("taskName").textContent = data.task;
      document.getElementById("loginState").textContent = data.logged_in ? "已登录" : "未登录";
      renderJob(data.job);
    }

    async function loadCollectRuns() {
      const data = await fetch("/api/collect-runs").then(r => r.json());
      const body = document.getElementById("runRows");
      const emptyRuns = document.getElementById("runEmpty");
      body.innerHTML = "";
      emptyRuns.hidden = data.items.length > 0;
      data.items.forEach(item => {
        const row = document.createElement("tr");
        const rangeText = formatCollectRange(item.date_from, item.date_to);
        row.innerHTML = `
          <td>${escapeHtml(item.started_at || "")}</td>
          <td>${escapeHtml(item.finished_at || "")}</td>
          <td>${escapeHtml(item.platform_label || item.platform || "")}</td>
          <td>${escapeHtml(item.keywords || "")}</td>
          <td>${escapeHtml(rangeText)}</td>
          <td>${escapeHtml(item.status_label || item.status || "")}</td>
          <td class="num">${item.new_count}</td>
          <td class="num">${item.videos_total}</td>
          <td class="num">${item.searched}</td>
          <td class="num">${item.skipped}</td>
          <td class="num">${item.failed}</td>`;
        body.appendChild(row);
      });
    }

    async function loadSearches() {
      const data = await fetch("/api/searches").then(r => r.json());
      const body = document.getElementById("searchRows");
      const total = document.getElementById("searchTotal");
      const emptySearch = document.getElementById("searchEmpty");
      body.innerHTML = "";
      emptySearch.hidden = data.items.length > 0;
      data.items.forEach(item => {
        const row = document.createElement("tr");
        const windowText = formatCollectRange(item.date_from, item.date_to);
        row.innerHTML = `
          <td>${escapeHtml(item.platform_label || item.platform || "")}</td>
          <td>${escapeHtml(item.keyword)}</td>
          <td>${escapeHtml(windowText)}</td>
          <td>${escapeHtml(item.status_label)}</td>
          <td class="num">${escapeHtml(item.hit_count || "")}</td>
          <td class="num">${item.stored_count}</td>`;
        body.appendChild(row);
      });
      total.innerHTML = data.items.length
        ? `<tr><td colspan="4">合计</td><td class="num">${data.hit_total}</td><td class="num">${data.stored_total}</td></tr>`
        : "";
    }

    function jobText(job, visible) {
      if (!visible) {
        if (job.status === "running") return "其他任务进行中";
        return state.jobError || "空闲";
      }
      if (job.status === "idle") return state.jobError || "空闲";
      return `${job.kind} · ${job.status} · ${job.message || ""}`;
    }

    function renderJob(job) {
      const covers = job.covers || {};
      state.jobStatus = job.status;
      state.coverStatus = covers.status || "idle";
      const busy = job.status === "running" || covers.status === "running";
      jobButtons.forEach(id => { document.getElementById(id).disabled = busy; });
      if (job.status !== "idle") state.jobError = "";
      const searchVisible = job.kind === "collect";
      const reviewVisible = job.kind === "download" || job.kind === "login";
      document.getElementById("searchJobStatus").textContent = jobText(job, searchVisible);
      document.getElementById("reviewJobStatus").textContent = reviewStatusText(job, covers, reviewVisible);
      const searchLog = document.getElementById("searchJobLog");
      const nextSearchLogs = searchVisible ? (job.logs || []).join("\\n") : "";
      if (searchLog.textContent !== nextSearchLogs) {
        searchLog.textContent = nextSearchLogs;
        searchLog.scrollTop = searchLog.scrollHeight;
      }
      const reviewLog = document.getElementById("reviewJobLog");
      reviewLog.hidden = !reviewVisible;
      reviewLog.textContent = reviewVisible ? (job.logs || []).join("\\n") : "";
      updateBatchBar();
      const qrBox = document.getElementById("qrBox");
      if (job.kind === "login" && job.qr_ready && job.status === "running") {
        qrBox.style.display = "flex";
        document.getElementById("qrImage").src = "/login-qr.png?t=" + Date.now();
      } else {
        qrBox.style.display = "none";
      }
    }

    function reviewStatusText(job, covers, reviewVisible) {
      if (covers.status === "running") return covers.message || "正在补封面";
      if (covers.status === "failed") return covers.error || covers.message || "补封面失败";
      if (reviewVisible) return jobText(job, true);
      if (covers.message) return covers.message;
      return state.jobError || "空闲";
    }

    async function ensureCovers() {
      await fetch("/api/covers/ensure", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}"
      });
    }

    async function loadFilters() {
      const data = await fetch("/api/filters").then(r => r.json());
      const monthFilter = document.getElementById("monthFilter");
      const keywordFilter = document.getElementById("keywordFilter");
      const monthValue = monthFilter.value;
      const keywordValue = keywordFilter.value;
      monthFilter.innerHTML = '<option value="">全部月份</option>';
      keywordFilter.innerHTML = '<option value="">全部关键词</option>';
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
      if (monthValue && [...monthFilter.options].some(option => option.value === monthValue)) {
        monthFilter.value = monthValue;
      } else if (data.default_month) {
        monthFilter.value = data.default_month;
      }
      if ([...keywordFilter.options].some(option => option.value === keywordValue)) {
        keywordFilter.value = keywordValue;
      }
    }

    function applyCardSize() {
      const size = document.getElementById("cardSize").value;
      grid.style.gridTemplateColumns = `repeat(auto-fill, minmax(${size}px, 1fr))`;
    }

    function currentFilterParams(extra) {
      return new URLSearchParams({
        is_download: document.getElementById("downloadFilter").value,
        month: document.getElementById("monthFilter").value,
        keyword: document.getElementById("keywordFilter").value,
        sort: document.getElementById("sortFilter").value,
        q: document.getElementById("query").value.trim(),
        ...extra
      });
    }

    function clearSelection() {
      state.selected = new Set();
      state.selectAnchorId = "";
      updateBatchBar();
    }

    function toggleSelected(videoId) {
      if (state.selected.has(videoId)) state.selected.delete(videoId);
      else state.selected.add(videoId);
    }

    function applyPick(index, event) {
      const item = state.items[index];
      if (!item) return;
      if (event.shiftKey) {
        const anchorIndex = state.items.findIndex(row => row.video_id === state.selectAnchorId);
        const start = anchorIndex >= 0 ? anchorIndex : index;
        const from = Math.min(start, index);
        const to = Math.max(start, index);
        for (let current = from; current <= to; current += 1) {
          state.selected.add(state.items[current].video_id);
        }
      } else {
        toggleSelected(item.video_id);
        state.selectAnchorId = item.video_id;
      }
      setActive(index);
      render();
    }

    function updateBatchBar() {
      const count = state.selected.size;
      document.getElementById("selectedCount").textContent = `已选 ${count} 条`;
      document.getElementById("clearSelectBtn").disabled = count === 0;
      const blocked = state.jobStatus === "running";
      document.getElementById("batchYesBtn").disabled = count === 0 || blocked;
      document.getElementById("batchNoBtn").disabled = count === 0 || blocked;
      document.getElementById("selectPageBtn").disabled = blocked;
      document.getElementById("selectFilteredBtn").disabled = blocked;
    }

    async function loadPage(keepSelection) {
      const params = currentFilterParams({
        offset: String(state.offset), limit: String(state.limit)
      });
      const data = await fetch("/api/videos?" + params.toString()).then(r => r.json());
      const previousId = keepSelection && state.items[state.index]
        ? state.items[state.index].video_id
        : "";
      state.items = data.items;
      state.total = data.total;
      const nextIndex = previousId
        ? state.items.findIndex(item => item.video_id === previousId)
        : -1;
      state.index = nextIndex >= 0 ? nextIndex : 0;
      if (!keepSelection) clearSelection();
      render();
      await loadSummary();
    }

    function setActive(index) {
      state.index = index;
      [...grid.children].forEach((card, current) => {
        card.classList.toggle("active", current === index);
      });
      const active = grid.children[index];
      if (active) active.scrollIntoView({ block: "nearest" });
    }

    function render() {
      grid.innerHTML = "";
      empty.hidden = state.items.length > 0;
      state.items.forEach((item, index) => {
        const card = document.createElement("article");
        const picked = state.selected.has(item.video_id);
        card.className = "card" + (index === state.index ? " active" : "") +
          (picked ? " picked" : "") +
          (item.is_download === "1" ? " yes" : item.is_download === "0" ? " no" : "");
        card.innerHTML = `
          <div class="pick-bar">
            <input class="pick" type="checkbox" tabindex="-1" ${picked ? "checked" : ""}>
            <span>选择</span>
          </div>
          <img src="${item.cover_src}" alt="">
          <div class="meta">
            <div class="title">${escapeHtml(item.title || item.video_id)}</div>
            <div class="sub">${escapeHtml(item.video_id)} · ${escapeHtml(item.author || "")}
              · ${escapeHtml(item.is_download || "pending")}${item.relevance ? " · " + item.relevance : ""}
              ${item.has_download === "1" ? " · 已下载" : ""}</div>
          </div>`;
        const pickBar = card.querySelector(".pick-bar");
        pickBar.onmousedown = event => {
          if (event.shiftKey) event.preventDefault();
        };
        pickBar.onclick = event => {
          event.preventDefault();
          event.stopPropagation();
          applyPick(index, event);
        };
        card.onclick = () => {
          const selectedText = window.getSelection();
          if (selectedText && selectedText.toString()) return;
          setActive(index);
        };
        grid.appendChild(card);
      });
      updateBatchBar();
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
      if (!response.ok) {
        state.jobError = updated.error || "审核失败";
        document.getElementById("reviewJobStatus").textContent = state.jobError;
        return;
      }
      state.items[state.index] = { ...item, ...updated };
      if (document.getElementById("downloadFilter").value === "pending" && updated.is_download) {
        state.items.splice(state.index, 1);
        if (state.index >= state.items.length) state.index = Math.max(0, state.items.length - 1);
        if (!state.items.length) await loadPage();
        else render();
      } else {
        render();
      }
      await loadSummary();
    }

    async function batchReview(isDownload) {
      if (!state.selected.size) {
        document.getElementById("reviewJobStatus").textContent = "先勾选再按 Y 下载或 N 不下";
        return;
      }
      if (state.jobStatus === "running") {
        document.getElementById("reviewJobStatus").textContent = "当前任务还在运行，完成后再审核";
        return;
      }
      const response = await fetch("/api/review/batch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          video_ids: [...state.selected],
          is_download: isDownload
        })
      });
      const data = await response.json();
      if (!response.ok) {
        state.jobError = data.error || "批量审核失败";
        document.getElementById("reviewJobStatus").textContent = state.jobError;
        return;
      }
      clearSelection();
      await loadPage();
    }

    async function startJob(path, payload) {
      const response = await fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload || {})
      });
      const data = await response.json();
      if (!response.ok) {
        state.jobError = data.error || "无法开始任务";
        const statusId = state.view === "search" ? "searchJobStatus" : "reviewJobStatus";
        document.getElementById(statusId).textContent = state.jobError;
        return;
      }
      state.jobError = "";
      renderJob(data);
    }

    function escapeHtml(value) {
      return String(value).replace(/[&<>"']/g, ch => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
      }[ch]));
    }

    function formatCollectRange(dateFrom, dateTo) {
      if (!dateFrom && !dateTo) return "全部";
      if (!dateFrom || dateFrom === dateTo) return dateTo || dateFrom || "全部";
      return `${dateFrom} .. ${dateTo}`;
    }

    function splitCollectValues(value) {
      return value.split(/[,，]/).map(item => item.trim()).filter(Boolean);
    }

    function renderUploaderCandidates(groups) {
      const bar = document.getElementById("uploaderPickBar");
      const box = document.getElementById("uploaderCandidates");
      box.innerHTML = "";
      if (!groups.length) {
        bar.hidden = true;
        return;
      }
      bar.hidden = false;
      groups.forEach(group => {
        const wrap = document.createElement("div");
        wrap.style.marginTop = "8px";
        const title = document.createElement("div");
        title.className = "help";
        title.textContent = group.candidates.length
          ? `「${group.query}」请选择账号`
          : `「${group.query}」没有找到 UP 主`;
        wrap.appendChild(title);
        group.candidates.forEach(candidate => {
          const button = document.createElement("button");
          button.type = "button";
          button.style.margin = "6px 8px 0 0";
          button.textContent =
            `${candidate.uname} · mid ${candidate.mid} · 粉丝 ${candidate.fans} · 投稿 ${candidate.videos}`;
          button.onclick = () => chooseUploader(group.query, candidate.mid);
          wrap.appendChild(button);
        });
        box.appendChild(wrap);
      });
    }

    function chooseUploader(query, mid) {
      const input = document.getElementById("collectUploaders");
      const values = splitCollectValues(input.value).map(item => item === query ? mid : item);
      input.value = values.join("，");
      renderUploaderCandidates([]);
      document.getElementById("collectBtn").click();
    }

    async function startCollect() {
      const keywords = splitCollectValues(document.getElementById("collectKeywords").value);
      const uploaders = splitCollectValues(document.getElementById("collectUploaders").value);
      const dateFrom = document.getElementById("collectFrom").value;
      const dateTo = document.getElementById("collectTo").value;
      if (!keywords.length && !uploaders.length) {
        state.jobError = "请填写关键词或 UP 主";
        document.getElementById("searchJobStatus").textContent = state.jobError;
        return;
      }
      if (keywords.length && (!dateFrom || !dateTo)) {
        state.jobError = "关键词收集需要填写开始和结束日期";
        document.getElementById("searchJobStatus").textContent = state.jobError;
        return;
      }
      if ((dateFrom && !dateTo) || (!dateFrom && dateTo)) {
        state.jobError = "开始和结束日期要一起填，或都不填";
        document.getElementById("searchJobStatus").textContent = state.jobError;
        return;
      }
      if (uploaders.length) {
        const response = await fetch("/api/uploaders/resolve", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ uploaders })
        });
        const data = await response.json();
        if (!response.ok) {
          state.jobError = data.error || "无法识别 UP 主";
          document.getElementById("searchJobStatus").textContent = state.jobError;
          return;
        }
        if ((data.ambiguous || []).length) {
          renderUploaderCandidates(data.ambiguous);
          state.jobError = "请先选择要收集的 UP 主";
          document.getElementById("searchJobStatus").textContent = state.jobError;
          return;
        }
        renderUploaderCandidates([]);
        const resolved = (data.resolved || []).map(item => item.mid);
        startJob("/api/jobs/collect", {
          keywords,
          uploaders: resolved,
          date_from: dateFrom,
          date_to: dateTo
        });
        return;
      }
      renderUploaderCandidates([]);
      startJob("/api/jobs/collect", {
        keywords,
        uploaders: [],
        date_from: dateFrom,
        date_to: dateTo
      });
    }

    document.getElementById("tabSearch").onclick = () => showView("search");
    document.getElementById("tabReview").onclick = () => showView("review");
    document.getElementById("downloadFilter").onchange = () => { state.offset = 0; loadPage(); };
    document.getElementById("monthFilter").onchange = () => { state.offset = 0; loadPage(); };
    document.getElementById("keywordFilter").onchange = () => { state.offset = 0; loadPage(); };
    document.getElementById("sortFilter").onchange = () => { state.offset = 0; loadPage(); };
    document.getElementById("cardSize").onchange = applyCardSize;
    document.getElementById("query").onchange = () => { state.offset = 0; loadPage(); };
    document.getElementById("prevPage").onclick = () => {
      state.offset = Math.max(0, state.offset - state.limit); loadPage();
    };
    document.getElementById("nextPage").onclick = () => {
      if (state.offset + state.limit < state.total) { state.offset += state.limit; loadPage(); }
    };
    document.getElementById("selectPageBtn").onclick = () => {
      state.items.forEach(item => state.selected.add(item.video_id));
      if (state.items[0]) state.selectAnchorId = state.items[0].video_id;
      render();
    };
    document.getElementById("selectFilteredBtn").onclick = async () => {
      const params = currentFilterParams({ ids: "1" });
      const data = await fetch("/api/videos?" + params.toString()).then(r => r.json());
      (data.ids || []).forEach(videoId => state.selected.add(videoId));
      render();
    };
    document.getElementById("clearSelectBtn").onclick = () => {
      clearSelection();
      render();
    };
    document.getElementById("batchYesBtn").onclick = () => batchReview("1");
    document.getElementById("batchNoBtn").onclick = () => batchReview("0");
    document.getElementById("collectBtn").onclick = () => { startCollect(); };
    document.getElementById("downloadBtn").onclick = () => startJob("/api/jobs/download", {});
    document.getElementById("loginBtn").onclick = () => startJob("/api/jobs/login", {});
    document.addEventListener("keydown", event => {
      if (state.view !== "review") return;
      if (event.target.matches("input, select, textarea")) return;
      if (event.key === "ArrowRight" || event.key === "j") {
        setActive(Math.min(state.items.length - 1, state.index + 1));
      } else if (event.key === "ArrowLeft" || event.key === "k") {
        setActive(Math.max(0, state.index - 1));
      } else if (event.key === "y" || event.key === "Y") {
        batchReview("1");
      } else if (event.key === "n" || event.key === "N") {
        batchReview("0");
      } else if ("12345".includes(event.key)) {
        review({ relevance: event.key });
      } else if (event.key === "Enter" && state.items[state.index]) {
        window.open(state.items[state.index].url, "_blank");
      }
    });
    showView("search");
    applyCardSize();
    loadWorkbench();
    loadCollectRuns();
    loadSearches();
    loadFilters().then(loadPage);
    setInterval(async () => {
      const previous = state.jobStatus;
      const previousCovers = state.coverStatus;
      const job = await fetch("/api/job").then(r => r.json());
      renderJob(job);
      if (job.status === "running" && job.kind === "collect") {
        await loadCollectRuns();
        await loadSearches();
      }
      if ((job.covers || {}).status === "running" && state.view === "review") {
        const selectedText = window.getSelection();
        if (!(selectedText && selectedText.toString())) {
          await loadPage(true);
        }
      }
      if (previous === "running" && job.status !== "running") {
        await loadWorkbench();
        await loadCollectRuns();
        await loadSearches();
        await loadFilters();
        await loadPage();
      }
      if (previousCovers === "running" && (job.covers || {}).status !== "running") {
        await loadFilters();
        await loadPage();
      }
    }, 1000);
  </script>
</body>
</html>
"""


def serve_review(
    task_path: Path,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    create: bool = False,
    auto_covers: bool = True,
) -> ThreadingHTTPServer:
    """Start the local workbench server and optionally open a browser."""
    task_dir = prepare_task(task_path, create=create)
    fail_interrupted_collect_runs(task_dir)
    runner = JobRunner(task_dir)
    if auto_covers:
        runner.ensure_covers()
    server = ThreadingHTTPServer((host, port), _handler_for(task_dir, runner))
    url = f"http://{host}:{server.server_address[1]}/"
    if open_browser:
        webbrowser.open(url)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    server.review_url = url  # type: ignore[attr-defined]
    server.job_runner = runner  # type: ignore[attr-defined]
    return server


def run_review(
    task_path: Path,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    create: bool = False,
) -> None:
    """Serve the workbench until interrupted."""
    server = serve_review(
        task_path,
        host=host,
        port=port,
        open_browser=open_browser,
        create=create,
    )
    print(f"workbench: {server.review_url}")  # type: ignore[attr-defined]
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()


def _handler_for(task_path: Path, runner: JobRunner) -> type[BaseHTTPRequestHandler]:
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
            if parsed.path == "/api/workbench":
                payload = session_status()
                payload["task"] = str(resolve_task_dir(task_path))
                payload["job"] = runner.public_state()
                self._json(200, payload)
                return
            if parsed.path == "/api/job":
                self._json(200, runner.public_state())
                return
            if parsed.path == "/api/filters":
                self._json(200, _catalog_filters(task_path))
                return
            if parsed.path == "/api/videos":
                self._json(200, _list_videos(task_path, parse_qs(parsed.query)))
                return
            if parsed.path == "/api/searches":
                self._json(200, _list_searches(task_path))
                return
            if parsed.path == "/api/collect-runs":
                self._json(200, _list_collect_runs(task_path))
                return
            if parsed.path == "/login-qr.png":
                qr_path = runner.qr_path
                if not qr_path.is_file():
                    self._json(404, {"error": "qr not found"})
                    return
                self._send(200, qr_path.read_bytes(), "image/png")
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
            try:
                payload = _read_json(self)
            except (json.JSONDecodeError, ValueError) as exc:
                self._json(400, {"error": str(exc)})
                return
            if parsed.path == "/api/review":
                if runner.is_running() and runner.snapshot().kind != "login":
                    self._json(409, {"error": "当前任务还在运行，完成后再审核"})
                    return
                try:
                    video = update_video_review(
                        task_path,
                        str(payload.get("video_id") or ""),
                        is_download=payload.get("is_download"),
                        relevance=payload.get("relevance"),
                        note=payload.get("note"),
                    )
                except ValueError as exc:
                    self._json(400, {"error": str(exc)})
                    return
                self._json(200, _video_payload(video))
                return
            if parsed.path == "/api/review/batch":
                if runner.is_running() and runner.snapshot().kind != "login":
                    self._json(409, {"error": "当前任务还在运行，完成后再审核"})
                    return
                video_ids = payload.get("video_ids") or []
                if not isinstance(video_ids, list):
                    self._json(400, {"error": "video_ids must be a list"})
                    return
                is_download = str(payload.get("is_download") or "")
                if is_download not in {"0", "1"}:
                    self._json(400, {"error": "is_download must be 0 or 1"})
                    return
                try:
                    updated = update_videos_download(
                        task_path,
                        [str(video_id) for video_id in video_ids],
                        is_download,
                    )
                except ValueError as exc:
                    self._json(400, {"error": str(exc)})
                    return
                self._json(200, {"updated": updated})
                return
            if parsed.path == "/api/covers/ensure":
                runner.ensure_covers()
                self._json(200, runner.public_state())
                return
            if parsed.path == "/api/uploaders/resolve":
                uploaders = payload.get("uploaders") or []
                if isinstance(uploaders, str):
                    uploaders = [
                        part.strip() for part in uploaders.split(",") if part.strip()
                    ]
                try:
                    self._json(200, runner.resolve_uploaders(list(uploaders)))
                except (FileNotFoundError, RuntimeError, ValueError) as exc:
                    self._json(400, {"error": str(exc)})
                return
            try:
                snapshot = _start_job(runner, parsed.path, payload)
            except JobBusyError as exc:
                self._json(409, {"error": str(exc)})
                return
            except (FileNotFoundError, RuntimeError, ValueError) as exc:
                self._json(400, {"error": str(exc)})
                return
            if snapshot is None:
                self._json(404, {"error": "not found"})
                return
            self._json(200, runner.public_state())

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


def _start_job(runner: JobRunner, path: str, payload: dict) -> object:
    if path == "/api/jobs/collect":
        keywords = payload.get("keywords") or []
        if isinstance(keywords, str):
            keywords = [part.strip() for part in keywords.split(",") if part.strip()]
        uploaders = payload.get("uploaders") or []
        if isinstance(uploaders, str):
            uploaders = [part.strip() for part in uploaders.split(",") if part.strip()]
        return runner.start_collect(
            list(keywords),
            str(payload.get("date_from") or ""),
            str(payload.get("date_to") or ""),
            uploaders=list(uploaders),
        )
    if path == "/api/jobs/covers":
        return runner.start_covers(month=str(payload.get("month") or ""))
    if path == "/api/jobs/download":
        return runner.start_download()
    if path == "/api/jobs/login":
        return runner.start_login(relogin=bool(payload.get("relogin")))
    return None


def _read_json(handler: BaseHTTPRequestHandler) -> dict:
    length = int(handler.headers.get("Content-Length", "0"))
    raw = handler.rfile.read(length) if length else b"{}"
    if not raw:
        return {}
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("JSON body must be an object")
    return payload


def _list_collect_runs(task_path: Path) -> dict[str, object]:
    items = [
        {
            "id": row.id,
            "started_at": row.started_at,
            "finished_at": row.finished_at,
            "platform": row.platform,
            "platform_label": PLATFORM_LABELS.get(row.platform, row.platform),
            "keywords": row.keywords,
            "date_from": row.date_from,
            "date_to": row.date_to,
            "status": row.status,
            "status_label": COLLECT_RUN_STATUS_LABELS.get(row.status, row.status),
            "new_count": row.new_count,
            "videos_total": row.videos_total,
            "searched": row.searched,
            "skipped": row.skipped,
            "split": row.split,
            "truncated": row.truncated,
            "failed": row.failed,
            "error": row.error,
        }
        for row in load_collect_runs(task_path)
    ]
    return {"total": len(items), "items": items}


def _list_searches(task_path: Path) -> dict[str, object]:
    videos, searches = load_catalog(task_path)
    items = []
    hit_total = 0
    stored_total = 0
    for search in searches:
        if search.status == SEARCH_SPLIT:
            continue
        date_to = search.date_to or search.date_from
        stored_count = sum(
            1
            for video in videos
            if search.keyword
            in {part.strip() for part in video.keywords.split(",") if part.strip()}
            and _video_in_search_window(video.pubdate, search.date_from, date_to)
        )
        hit_count = _parse_count(search.hit_count)
        hit_total += hit_count
        stored_total += stored_count
        items.append(
            {
                "platform": search.platform,
                "platform_label": PLATFORM_LABELS.get(search.platform, search.platform),
                "keyword": search.keyword,
                "date_from": search.date_from,
                "date_to": date_to,
                "status": search.status,
                "status_label": SEARCH_STATUS_LABELS.get(search.status, search.status),
                "hit_count": search.hit_count,
                "stored_count": stored_count,
                "error": search.error,
            }
        )
    items.sort(key=lambda item: (item["keyword"], item["date_from"], item["date_to"]))
    return {
        "total": len(items),
        "hit_total": hit_total,
        "stored_total": stored_total,
        "items": items,
    }


def _parse_count(value: str) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


def _list_videos(task_path: Path, query: dict[str, list[str]]) -> dict[str, object]:
    videos, _ = load_catalog(task_path)
    is_download = _first(query, "is_download")
    month = _first(query, "month")
    keyword = _first(query, "keyword")
    text = _first(query, "q").lower()
    offset = int(_first(query, "offset") or 0)
    limit = int(_first(query, "limit") or 60)
    filtered = []
    for video in videos:
        if is_download == "pending" and video.is_download:
            continue
        if is_download in {"0", "1"} and video.is_download != is_download:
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
    _sort_videos(filtered, _first(query, "sort") or "author")
    if _first(query, "ids") == "1":
        return {
            "total": len(filtered),
            "ids": [video.video_id for video in filtered],
        }
    page = filtered[offset : offset + limit]
    return {
        "total": len(filtered),
        "offset": offset,
        "limit": limit,
        "items": [_video_payload(video) for video in page],
    }


def _sort_videos(videos: list[VideoRow], sort: str) -> None:
    """Sort review videos in place by publish time or by author."""
    if sort == "pubdate":
        videos.sort(key=lambda video: (video.pubdate, video.platform, video.video_id))
        return
    videos.sort(key=lambda video: (video.pubdate, video.video_id), reverse=True)
    videos.sort(key=_author_group_key)


def _author_group_key(video: VideoRow) -> tuple[int, str, str]:
    """Group videos by author, with blank names last and Chinese names in pinyin."""
    author = video.author.strip()
    pinyin = "".join(lazy_pinyin(author)).casefold()
    return (1 if not author else 0, pinyin, author.casefold())


def _video_payload(video) -> dict[str, str]:
    return {
        "video_id": video.video_id,
        "title": video.title,
        "author": video.author,
        "url": video.url,
        "is_download": video.is_download,
        "has_download": video.has_download,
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


def _video_in_search_window(pubdate: str, date_from: str, date_to: str) -> bool:
    """Return True when ``pubdate`` belongs to a search window.

    Empty dates mean an unbounded uploader collect.
    """
    if not date_from and not date_to:
        return True
    day = pubdate[:10]
    start = date_from or date_to
    end = date_to or date_from
    return start <= day <= end


def _first(query: dict[str, list[str]], key: str) -> str:
    values = query.get(key) or [""]
    return values[0]
