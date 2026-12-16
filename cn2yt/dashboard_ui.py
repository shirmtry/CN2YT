from __future__ import annotations

PAGE_TEMPLATE = r"""<!doctype html>
<html lang="vi" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>cn2yt — Video Studio</title>
<style>
:root {
  --bg: #0b1020;
  --bg-soft: #11182b;
  --card: #151d33;
  --card-2: #1b2540;
  --border: rgba(148, 163, 184, 0.16);
  --text: #e6ecf8;
  --muted: #94a3b8;
  --accent: #6366f1;
  --accent-2: #8b5cf6;
  --ok: #22c55e;
  --warn: #f59e0b;
  --bad: #ef4444;
  --info: #38bdf8;
  --shadow: 0 18px 50px rgba(2, 6, 23, 0.45);
  --radius: 16px;
}
html[data-theme="light"] {
  --bg: #f3f5fb;
  --bg-soft: #ffffff;
  --card: #ffffff;
  --card-2: #f7f8fd;
  --border: rgba(15, 23, 42, 0.1);
  --text: #111827;
  --muted: #64748b;
  --accent: #4f46e5;
  --accent-2: #7c3aed;
  --shadow: 0 16px 40px rgba(15, 23, 42, 0.12);
}
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; }
body {
  background: radial-gradient(1200px 700px at 15% -10%, rgba(99, 102, 241, 0.22), transparent 60%),
              radial-gradient(900px 600px at 100% 0%, rgba(139, 92, 246, 0.16), transparent 55%),
              var(--bg);
  color: var(--text);
  font-family: "Segoe UI", system-ui, -apple-system, BlinkMacSystemFont, "Helvetica Neue", Arial, sans-serif;
  min-height: 100vh;
  line-height: 1.45;
}
button, input, select, textarea { font: inherit; color: inherit; }
button { cursor: pointer; }
a { color: var(--info); }
.topbar {
  position: sticky; top: 0; z-index: 30;
  display: flex; align-items: center; gap: 16px; flex-wrap: wrap;
  padding: 14px 22px;
  background: color-mix(in srgb, var(--bg-soft) 88%, transparent);
  backdrop-filter: blur(14px);
  border-bottom: 1px solid var(--border);
}
.brand { display: flex; align-items: center; gap: 10px; font-weight: 800; font-size: 20px; letter-spacing: 0.4px; }
.brand-mark {
  width: 34px; height: 34px; border-radius: 10px;
  display: grid; place-items: center; font-size: 15px; color: white;
  background: linear-gradient(135deg, var(--accent), var(--accent-2));
  box-shadow: 0 8px 20px rgba(99, 102, 241, 0.4);
}
.brand small { font-weight: 500; font-size: 12px; color: var(--muted); margin-left: 2px; }
.stats { display: flex; gap: 8px; flex-wrap: wrap; flex: 1 1 auto; }
.stat-chip {
  display: inline-flex; align-items: center; gap: 6px;
  padding: 5px 10px; border-radius: 999px;
  background: var(--card); border: 1px solid var(--border);
  font-size: 12px; color: var(--muted);
}
.stat-chip b { color: var(--text); font-size: 13px; }
.stat-chip .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--muted); }
.stat-chip.ok .dot { background: var(--ok); }
.stat-chip.warn .dot { background: var(--warn); }
.stat-chip.bad .dot { background: var(--bad); }
.stat-chip.info .dot { background: var(--info); }
.top-actions { display: flex; align-items: center; gap: 8px; }
.btn {
  display: inline-flex; align-items: center; justify-content: center; gap: 7px;
  border: 1px solid var(--border); background: var(--card); color: var(--text);
  padding: 8px 13px; border-radius: 10px; font-weight: 600; font-size: 13px;
  transition: transform 0.1s ease, background 0.15s ease, border 0.15s ease, opacity 0.15s ease;
}
.btn:hover { background: var(--card-2); border-color: color-mix(in srgb, var(--accent) 45%, var(--border)); }
.btn:active { transform: translateY(1px); }
.btn.primary {
  background: linear-gradient(135deg, var(--accent), var(--accent-2));
  border-color: transparent; color: #fff;
  box-shadow: 0 8px 22px rgba(99, 102, 241, 0.35);
}
.btn.ghost { background: transparent; }
.btn.danger { border-color: rgba(239, 68, 68, 0.45); color: #fca5a5; }
.btn.small { padding: 5px 9px; font-size: 12px; border-radius: 8px; }
.btn:disabled { opacity: 0.5; cursor: not-allowed; }
.icon-btn { width: 36px; height: 36px; padding: 0; border-radius: 10px; }
main { max-width: 1480px; margin: 0 auto; padding: 20px 22px 60px; }
.toolbar {
  display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
  margin-bottom: 14px;
}
.segmented {
  display: flex; flex-wrap: wrap; gap: 6px;
  padding: 5px; border-radius: 12px;
  background: var(--bg-soft); border: 1px solid var(--border);
}
.seg-btn {
  border: 0; background: transparent; color: var(--muted);
  padding: 6px 11px; border-radius: 8px; font-size: 12.5px; font-weight: 600;
}
.seg-btn.active { background: var(--accent); color: #fff; }
.search-wrap { position: relative; flex: 1 1 240px; min-width: 200px; }
.search-wrap input {
  width: 100%; padding: 9px 12px 9px 34px; border-radius: 10px;
  background: var(--bg-soft); border: 1px solid var(--border); outline: none;
}
.search-wrap input:focus { border-color: var(--accent); box-shadow: 0 0 0 3px rgba(99, 102, 241, 0.18); }
.search-wrap .icon { position: absolute; left: 11px; top: 50%; transform: translateY(-50%); color: var(--muted); }
select.control {
  padding: 9px 11px; border-radius: 10px;
  background: var(--bg-soft); border: 1px solid var(--border); outline: none;
}
.result-line { color: var(--muted); font-size: 13px; margin: 0 0 14px; display: flex; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.grid {
  display: grid; grid-template-columns: repeat(auto-fill, minmax(310px, 1fr));
  gap: 16px;
}
.card {
  background: var(--card); border: 1px solid var(--border); border-radius: var(--radius);
  overflow: hidden; display: flex; flex-direction: column; box-shadow: var(--shadow);
  transition: transform 0.15s ease, border-color 0.15s ease;
}
.card:hover { transform: translateY(-2px); border-color: color-mix(in srgb, var(--accent) 45%, var(--border)); }
.thumb {
  position: relative; aspect-ratio: 16 / 9; background:
    linear-gradient(135deg, rgba(99, 102, 241, 0.35), rgba(139, 92, 246, 0.2)),
    repeating-linear-gradient(45deg, rgba(255,255,255,0.04) 0 10px, transparent 10px 20px);
  cursor: pointer; overflow: hidden;
}
.thumb img { width: 100%; height: 100%; object-fit: cover; display: block; }
.thumb img.broken { display: none; }
.thumb-placeholder {
  position: absolute; inset: 0; display: grid; place-items: center;
  color: rgba(255,255,255,0.75); font-weight: 700; letter-spacing: 0.5px;
  background: linear-gradient(135deg, #312e81, #6d28d9);
}
.thumb img:not(.broken) + .thumb-placeholder { display: none; }
.stt-badge {
  position: absolute; top: 10px; left: 10px;
  background: rgba(2, 6, 23, 0.72); color: #fff; padding: 3px 8px;
  border-radius: 8px; font-size: 12px; font-weight: 700; backdrop-filter: blur(6px);
}
.duration-chip {
  position: absolute; bottom: 10px; right: 10px;
  background: rgba(2, 6, 23, 0.72); color: #fff; padding: 2px 7px;
  border-radius: 7px; font-size: 11.5px;
}
.play-circle {
  position: absolute; inset: 0; margin: auto; width: 48px; height: 48px;
  border-radius: 50%; border: 0; background: rgba(255,255,255,0.16);
  color: #fff; font-size: 19px; backdrop-filter: blur(6px);
  opacity: 0; transition: opacity 0.15s ease, transform 0.15s ease;
}
.thumb:hover .play-circle { opacity: 1; transform: scale(1.04); }
.card-body { padding: 13px 14px 14px; display: flex; flex-direction: column; gap: 9px; flex: 1; }
.title {
  font-weight: 700; font-size: 14.5px; line-height: 1.35;
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
  overflow: hidden; min-height: 39px;
}
.vid-id { color: var(--muted); font-size: 12px; font-family: ui-monospace, SFMono-Regular, Consolas, monospace; word-break: break-all; }
.badges { display: flex; flex-wrap: wrap; gap: 6px; }
.badge {
  display: inline-flex; align-items: center; gap: 5px;
  padding: 3px 9px; border-radius: 999px; font-size: 11.5px; font-weight: 700;
  text-transform: lowercase; letter-spacing: 0.2px;
}
.badge::before { content: ""; width: 6px; height: 6px; border-radius: 50%; background: currentColor; }
.badge.ok { color: #4ade80; background: rgba(34, 197, 94, 0.14); }
.badge.warn { color: #fbbf24; background: rgba(245, 158, 11, 0.16); }
.badge.bad { color: #f87171; background: rgba(239, 68, 68, 0.16); }
.badge.info { color: #38bdf8; background: rgba(56, 189, 248, 0.14); }
.badge.muted { color: var(--muted); background: rgba(148, 163, 184, 0.14); }
html[data-theme="light"] .badge.ok { color: #15803d; }
html[data-theme="light"] .badge.warn { color: #b45309; }
html[data-theme="light"] .badge.bad { color: #b91c1c; }
html[data-theme="light"] .badge.info { color: #0369a1; }
.chip {
  display: inline-flex; align-items: center; gap: 4px;
  padding: 2px 8px; border-radius: 999px; font-size: 11px;
  background: var(--card-2); border: 1px solid var(--border); color: var(--muted);
}
.info-grid {
  display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px 10px;
  font-size: 12px;
}
.info-grid .item { display: flex; flex-direction: column; gap: 1px; min-width: 0; }
.info-grid .label { color: var(--muted); font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.35px; }
.info-grid .value { font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.note { color: var(--muted); font-size: 12px; min-height: 17px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.actions { display: flex; gap: 7px; margin-top: auto; padding-top: 4px; flex-wrap: wrap; }
.actions .btn { flex: 1 1 auto; }
.empty {
  border: 1px dashed var(--border); border-radius: var(--radius);
  padding: 54px 22px; text-align: center; background: var(--bg-soft);
}
.empty h2 { margin: 0 0 8px; }
.empty p { color: var(--muted); margin: 6px 0; }
.progress-panel {
  display: none; margin-bottom: 16px; padding: 13px 15px; border-radius: 14px;
  background: var(--card); border: 1px solid var(--border); box-shadow: var(--shadow);
}
.progress-panel.active { display: block; }
.progress-head { display: flex; justify-content: space-between; gap: 10px; flex-wrap: wrap; font-size: 13px; margin-bottom: 8px; }
.progress-head b { font-size: 13.5px; }
.progress-bar { height: 9px; border-radius: 999px; background: var(--card-2); overflow: hidden; border: 1px solid var(--border); }
.progress-fill {
  height: 100%; width: 0%; border-radius: 999px;
  background: linear-gradient(90deg, var(--accent), var(--accent-2));
  transition: width 0.35s ease;
}
.progress-items { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 9px; }
.progress-item {
  display: inline-flex; align-items: center; gap: 6px; font-size: 11.5px;
  padding: 3px 8px; border-radius: 8px; background: var(--card-2); border: 1px solid var(--border);
}
.modal-backdrop {
  position: fixed; inset: 0; z-index: 60; display: none;
  align-items: center; justify-content: center; padding: 18px;
  background: rgba(2, 6, 23, 0.72); backdrop-filter: blur(5px);
}
.modal-backdrop.open { display: flex; }
.modal {
  width: min(980px, 100%); max-height: 92vh; overflow: auto;
  background: var(--bg-soft); border: 1px solid var(--border);
  border-radius: 18px; box-shadow: var(--shadow);
}
.modal.narrow { width: min(720px, 100%); }
.modal-head {
  display: flex; align-items: center; justify-content: space-between; gap: 10px;
  padding: 15px 18px; border-bottom: 1px solid var(--border);
  position: sticky; top: 0; background: var(--bg-soft); z-index: 2;
}
.modal-head h3 { margin: 0; font-size: 17px; }
.modal-body { padding: 18px; }
.player-layout { display: grid; grid-template-columns: minmax(0, 1.65fr) minmax(230px, 0.85fr); gap: 18px; }
.player-video { width: 100%; max-height: 70vh; border-radius: 12px; background: #000; display: block; }
.meta-panel { display: flex; flex-direction: column; gap: 10px; font-size: 13px; }
.meta-row { display: flex; flex-direction: column; gap: 2px; padding: 8px 10px; border-radius: 10px; background: var(--card); border: 1px solid var(--border); }
.meta-row .label { color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: 0.4px; }
.meta-row .value { word-break: break-word; }
textarea.paste-box {
  width: 100%; min-height: 190px; resize: vertical; padding: 12px;
  border-radius: 12px; background: var(--card); border: 1px solid var(--border);
  outline: none; line-height: 1.5; font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 12.5px;
}
textarea.paste-box:focus { border-color: var(--accent); box-shadow: 0 0 0 3px rgba(99, 102, 241, 0.16); }
.hint { color: var(--muted); font-size: 12px; margin: 8px 0 0; }
.preview {
  margin-top: 14px; border: 1px solid var(--border); border-radius: 12px;
  background: var(--card); overflow: hidden; display: none;
}
.preview.active { display: block; }
.preview-head { padding: 9px 12px; border-bottom: 1px solid var(--border); font-size: 12.5px; font-weight: 700; display: flex; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
.preview-list { max-height: 220px; overflow: auto; }
.preview-row { display: flex; align-items: center; gap: 9px; padding: 8px 12px; border-bottom: 1px solid var(--border); font-size: 12.5px; flex-wrap: wrap; }
.preview-row:last-child { border-bottom: 0; }
.preview-row .stt { min-width: 32px; font-weight: 800; color: var(--info); }
.preview-row .vid { font-family: ui-monospace, SFMono-Regular, Consolas, monospace; word-break: break-all; }
.preview-row .src { margin-left: auto; font-size: 11px; color: var(--muted); }
.preview-row .warn-text { color: var(--warn); font-size: 11.5px; }
.preview-invalid { padding: 8px 12px; border-top: 1px solid var(--border); color: var(--warn); font-size: 12px; background: rgba(245, 158, 11, 0.08); }
.modal-actions { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 14px; }
.toast {
  position: fixed; right: 18px; bottom: 18px; z-index: 90;
  display: flex; flex-direction: column; gap: 8px; max-width: min(360px, calc(100vw - 36px));
}
.toast-item {
  padding: 10px 13px; border-radius: 11px; border: 1px solid var(--border);
  background: var(--card); box-shadow: var(--shadow); font-size: 13px;
  animation: slide-in 0.2s ease;
}
.toast-item.bad { border-color: rgba(239, 68, 68, 0.5); }
.toast-item.ok { border-color: rgba(34, 197, 94, 0.45); }
@keyframes slide-in { from { opacity: 0; transform: translateY(8px); } to { opacity: 1; transform: translateY(0); } }
.spinner {
  width: 15px; height: 15px; border-radius: 50%;
  border: 2px solid rgba(148, 163, 184, 0.35); border-top-color: var(--accent);
  display: inline-block; animation: spin 0.8s linear infinite; vertical-align: -2px;
}
@keyframes spin { to { transform: rotate(360deg); } }
.detail-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.detail-grid .meta-row { min-width: 0; }
.file-list { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
pre.json-box {
  margin: 10px 0 0; padding: 11px; border-radius: 10px; max-height: 220px; overflow: auto;
  background: var(--card); border: 1px solid var(--border); font-size: 11.5px;
}
@media (max-width: 860px) {
  .player-layout { grid-template-columns: 1fr; }
  .detail-grid { grid-template-columns: 1fr; }
  main { padding: 16px 14px 50px; }
  .topbar { padding: 12px 14px; }
}
@media (max-width: 520px) {
  .grid { grid-template-columns: 1fr; }
  .brand small { display: none; }
  .top-actions { width: 100%; justify-content: flex-end; }
}
</style>
</head>
<body>
<header class="topbar">
  <div class="brand">
    <div class="brand-mark">cn</div>
    <span>cn2yt</span><small>video studio</small>
  </div>
  <div class="stats" id="stats">
    <span class="stat-chip"><span class="dot"></span>Tổng <b id="stat-total">0</b></span>
    <span class="stat-chip ok"><span class="dot"></span>Ready <b id="stat-ready">0</b></span>
    <span class="stat-chip warn"><span class="dot"></span>Partial <b id="stat-partial">0</b></span>
    <span class="stat-chip bad"><span class="dot"></span>Blocked <b id="stat-blocked">0</b></span>
    <span class="stat-chip bad"><span class="dot"></span>Failed <b id="stat-failed">0</b></span>
  </div>
  <div class="top-actions">
    <button class="btn icon-btn" id="themeBtn" title="Dark / Light" aria-label="Đổi giao diện">🌙</button>
    <button class="btn" id="refreshBtn" title="Tải lại">⟳ <span>Refresh</span></button>
    <button class="btn primary" id="addBtn">+ Thêm video</button>
  </div>
</header>
<main>
  <div class="progress-panel" id="progressPanel">
    <div class="progress-head">
      <span>Batch <b id="progressTitle">—</b> <span id="progressText" class="muted"></span></span>
      <span><span id="progressPct">0%</span></span>
    </div>
    <div class="progress-bar"><div class="progress-fill" id="progressFill"></div></div>
    <div class="progress-items" id="progressItems"></div>
  </div>
  <div class="toolbar">
    <div class="segmented" id="statusFilter">
      <button class="seg-btn active" data-status="all">Tất cả</button>
      <button class="seg-btn" data-status="ready">Ready</button>
      <button class="seg-btn" data-status="partial">Partial</button>
      <button class="seg-btn" data-status="blocked">Blocked</button>
      <button class="seg-btn" data-status="failed">Failed</button>
      <button class="seg-btn" data-status="processing">Processing</button>
    </div>
    <div class="search-wrap">
      <span class="icon">🔎</span>
      <input id="searchInput" type="search" placeholder="Tìm theo tiêu đề, video ID, STT, provider, voice...">
    </div>
    <select class="control" id="sortSelect" title="Sắp xếp">
      <option value="stt">Sắp xếp: STT</option>
      <option value="time">Mới cập nhật</option>
      <option value="title">Tiêu đề A→Z</option>
      <option value="duration">Thời lượng</option>
    </select>
  </div>
  <p class="result-line"><span id="resultInfo">Đang tải...</span><span id="runInfo"></span></p>
  <div id="videoGrid" class="grid"></div>
</main>

<div class="modal-backdrop" id="playerModal">
  <div class="modal">
    <div class="modal-head">
      <h3 id="playerTitle">Video</h3>
      <button class="btn small" data-close="playerModal">✕ Đóng</button>
    </div>
    <div class="modal-body">
      <div class="player-layout">
        <video id="playerVideo" class="player-video" controls playsinline preload="metadata"></video>
        <div class="meta-panel" id="playerMeta"></div>
      </div>
    </div>
  </div>
</div>

<div class="modal-backdrop" id="detailModal">
  <div class="modal">
    <div class="modal-head">
      <h3 id="detailTitle">Chi tiết video</h3>
      <button class="btn small" data-close="detailModal">✕ Đóng</button>
    </div>
    <div class="modal-body" id="detailBody"></div>
  </div>
</div>

<div class="modal-backdrop" id="addModal">
  <div class="modal narrow">
    <div class="modal-head">
      <h3>Thêm video</h3>
      <button class="btn small" data-close="addModal">✕ Đóng</button>
    </div>
    <div class="modal-body">
      <textarea id="pasteInput" class="paste-box" placeholder="Dán BẤT KỲ: URL Douyin đầy đủ (jingxuan?modal_id=...), link ngắn v.douyin.com, modal_id, ID thuần 19 chữ số, hoặc cả dòng tab-separated/CSV từ log...&#10;&#10;Ví dụ:&#10;https://www.douyin.com/jingxuan?modal_id=7686439532220255488&#10;7716634663485757689&#9;士兵突击|...&#9;0s&#9;blocked_license"></textarea>
      <p class="hint">Hỗ trợ nhiều dòng lẫn lộn, comment (# ...), dòng trống, text thừa. Hệ thống tự trích video ID, chuẩn hóa URL và bỏ trùng.</p>
      <div class="preview" id="parsePreview">
        <div class="preview-head"><span id="previewSummary">—</span><span id="previewDup" class="muted"></span></div>
        <div class="preview-list" id="previewList"></div>
        <div id="previewInvalid"></div>
      </div>
      <div class="modal-actions">
        <button class="btn" id="parseBtn">Phân tích</button>
        <button class="btn primary" id="enqueueRunBtn">Thêm và chạy</button>
        <button class="btn" id="enqueueOnlyBtn">Thêm không chạy</button>
      </div>
    </div>
  </div>
</div>

<div class="toast" id="toast"></div>
<script>
const REFRESH_MS = __REFRESH_MS__;
const state = {
  videos: [],
  stats: {},
  status: 0,
  q: '',
  sort: 'stt',
  activeRun: null,
  runTimer: null,
  parseSeq: 0,
};
const $ = (id) => document.getElementById(id);
const esc = (value) => String(value === null || value === undefined ? '' : value)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
const fmtDur = (seconds) => {
  const n = Number(seconds || 0);
  if (!n) return '—';
  const m = Math.floor(n / 60);
  const s = Math.round(n % 60);
  return m > 0 ? `${m}p ${String(s).padStart(2,'0')}s` : `${s}s`;
};
const statusGroup = (status) => {
  const s = String(status || '').toLowerCase();
  if (s === 'ready' || s === 'uploaded' || s.startsWith('ready')) return 'ok';
  if (s.includes('partial')) return 'warn';
  if (s.includes('failed') || s === 'error') return 'bad';
  if (s.startsWith('blocked')) return 'bad';
  if (s.includes('processing') || s === 'queued' || s === 'discovered' || s === 'downloaded' || s === 'edited') return 'info';
  return 'muted';
};
const statusLabel = (status) => {
  const map = {
    ready: 'ready', uploaded: 'uploaded', partial: 'partial', failed: 'failed',
    failed_dubbing: 'failed dubbing', blocked_license: 'blocked license',
    blocked_other: 'blocked', processing: 'processing', queued: 'queued',
    discovered: 'queued', downloaded: 'downloaded', edited: 'edited',
  };
  return map[String(status || '').toLowerCase()] || String(status || 'unknown');
};
function toast(message, kind) {
  const el = document.createElement('div');
  el.className = 'toast-item ' + (kind || '');
  el.textContent = message;
  $('toast').appendChild(el);
  setTimeout(() => { el.remove(); }, 4200);
}
async function api(url, options) {
  const res = await fetch(url, options || {});
  let data = null;
  try { data = await res.json(); } catch (e) { data = null; }
  if (!res.ok) {
    const detail = data && (data.detail || data.error) ? (data.detail || data.error) : `HTTP ${res.status}`;
    throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
  }
  return data;
}
function applyTheme(theme) {
  document.documentElement.setAttribute('data-theme', theme);
  $('themeBtn').textContent = theme === 'dark' ? '☀️' : '🌙';
  try { localStorage.setItem('cn2yt-theme', theme); } catch (e) {}
}
function initTheme() {
  let saved = '';
  try { saved = localStorage.getItem('cn2yt-theme') || ''; } catch (e) {}
  if (!saved) {
    saved = window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  }
  applyTheme(saved);
}
async function loadStats() {
  try {
    const stats = await api('/api/stats');
    state.stats = stats;
    $('stat-total').textContent = stats.total || 0;
    $('stat-ready').textContent = stats.ready || 0;
    $('stat-partial').textContent = stats.partial || 0;
    $('stat-blocked').textContent = stats.blocked || 0;
    $('stat-failed').textContent = stats.failed || 0;
  } catch (e) { /* ignore header errors */ }
}
async function loadVideos() {
  const params = new URLSearchParams();
  const statusNames = ['all', 'ready', 'partial', 'blocked', 'failed', 'processing'];
  params.set('status', statusNames[state.status] || 'all');
  if (state.q) params.set('q', state.q);
  params.set('sort', state.sort);
  try {
    const data = await api('/api/videos?' + params.toString());
    state.videos = Array.isArray(data) ? data : (data.videos || []);
    renderVideos();
  } catch (e) {
    $('resultInfo').textContent = 'Lỗi tải dữ liệu: ' + e.message;
  }
}
function metaItem(label, value) {
  return `<div class="item"><span class="label">${esc(label)}</span><span class="value" title="${esc(value)}">${esc(value || '—')}</span></div>`;
}
function renderVideos() {
  const grid = $('videoGrid');
  const vids = state.videos;
  $('resultInfo').textContent = `${vids.length} video hiển thị`;
  if (!vids.length) {
    const isFiltered = state.q || state.status !== 0;
    grid.innerHTML = `<div class="empty" style="grid-column:1/-1">
      <h2>${isFiltered ? 'Không có video khớp bộ lọc' : 'Chưa có video nào'}</h2>
      <p>${isFiltered ? 'Thử đổi từ khóa tìm kiếm hoặc chọn trạng thái khác.' : 'Bấm nút "+ Thêm video" ở góc phải, dán URL hoặc video ID Douyin (hoặc cả bảng log tab-separated), rồi chọn "Thêm và chạy".'}</p>
      ${isFiltered ? '' : '<p>Hỗ trợ: URL đầy đủ, link ngắn v.douyin.com, modal_id, ID thuần, nhiều dòng lẫn tab/CSV/text thừa.</p>'}
    </div>`;
    return;
  }
  grid.innerHTML = vids.map((v) => {
    const stCls = statusGroup(v.status);
    const title = v.title || v.video_id;
    const thumbBase = v.thumbnail_url || ('/media/' + encodeURIComponent(v.video_id) + '/thumbnail.jpg');
    const thumbUrl = thumbBase + (thumbBase.includes('?') ? '&' : '?') + 'v=' + encodeURIComponent(v.updated_at || v.created_at || '1');
    const placeholder = `<div class="thumb-placeholder">${esc(v.stt ? '#' + v.stt : 'VIDEO')}</div>`;
    const img = v.has_video ? `<img loading="lazy" src="${esc(thumbUrl)}" alt="" onerror="this.classList.add('broken')">` : '';
    const note = v.reason || (v.mask_mode ? 'Mask: ' + v.mask_mode : '');
    return `<article class="card" data-id="${esc(v.video_id)}">
      <div class="thumb" onclick="openPlayer('${esc(v.video_id)}')">
        ${img}${placeholder}
        <span class="stt-badge">#${esc(v.stt || '—')}</span>
        <span class="duration-chip">${esc(fmtDur(v.duration))}</span>
        ${v.has_video ? '<button class="play-circle" title="Xem video">▶</button>' : ''}
      </div>
      <div class="card-body">
        <div class="title" title="${esc(title)}">${esc(title)}</div>
        <div class="vid-id">${esc(v.video_id)}${v.source ? ' · ' + esc(v.source) : ''}</div>
        <div class="badges">
          <span class="badge ${stCls}">${esc(statusLabel(v.status))}</span>
          ${v.voice_used ? `<span class="chip">🎙 ${esc(v.voice_used)}</span>` : ''}
          ${v.translation_provider ? `<span class="chip">🌐 ${esc(v.translation_provider)}</span>` : ''}
          ${v.source_gender ? `<span class="chip">${v.source_gender === 'male' ? '♂' : (v.source_gender === 'female' ? '♀' : '⚪')} ${esc(v.source_gender)}</span>` : ''}
        </div>
        <div class="info-grid">
          ${metaItem('Thời lượng', fmtDur(v.duration))}
          ${metaItem('Ngôn ngữ đích', v.target_language || (v.subtitles && v.subtitles.target_language) || 'vi')}
          ${metaItem('Số phrase', v.phrases_count !== undefined && v.phrases_count !== null ? String(v.phrases_count) : '—')}
          ${metaItem('Trim / Cut', v.trimmed_count ? String(v.trimmed_count) : '0')}
        </div>
        <div class="note" title="${esc(note)}">${esc(note || '—')}</div>
        <div class="actions">
          <button class="btn small primary" onclick="openPlayer('${esc(v.video_id)}')" ${v.has_video ? '' : 'disabled'}>▶ Play</button>
          <button class="btn small" onclick="openDetails('${esc(v.video_id)}')">Chi tiết</button>
          <button class="btn small" onclick="openFolder('${esc(v.video_id)}')">📂 Folder</button>
        </div>
      </div>
    </article>`;
  }).join('');
}
function findVideo(id) {
  return state.videos.find((v) => String(v.video_id) === String(id)) || null;
}
function openPlayer(id) {
  const v = findVideo(id);
  if (!v) return;
  $('playerTitle').textContent = (v.stt ? '#' + v.stt + ' · ' : '') + (v.title || v.video_id);
  $('playerVideo').src = '/media/' + encodeURIComponent(v.video_id) + '/edited.mp4?t=' + Date.now();
  $('playerVideo').poster = '/media/' + encodeURIComponent(v.video_id) + '/thumbnail.jpg';
  $('playerMeta').innerHTML = [
    ['Video ID', v.video_id],
    ['Trạng thái', statusLabel(v.status)],
    ['Thời lượng', fmtDur(v.duration)],
    ['Giọng đọc', v.voice_used || '—'],
    ['Provider dịch', v.translation_provider || '—'],
    ['Giới tính nguồn', v.source_gender || '—'],
    ['Số phrase', v.phrases_count ?? '—'],
    ['Mask', v.mask_mode || '—'],
    ['Ghi chú', v.reason || '—'],
  ].map(([label, value]) => `<div class="meta-row"><span class="label">${esc(label)}</span><span class="value">${esc(value)}</span></div>`).join('');
  $('playerModal').classList.add('open');
  setTimeout(() => { try { $('playerVideo').play().catch(() => {}); } catch (e) {} }, 60);
}
function closeModal(id) {
  $(id).classList.remove('open');
  if (id === 'playerModal') {
    const vid = $('playerVideo');
    try { vid.pause(); } catch (e) {}
    vid.removeAttribute('src'); vid.load();
  }
}
function openDetails(id) {
  const v = findVideo(id);
  if (!v) return;
  $('detailTitle').textContent = (v.stt ? '#' + v.stt + ' · ' : '') + (v.title || v.video_id);
  const files = (v.files || []).map((f) => `<span class="chip">${esc(f)}</span>`).join('') || '<span class="muted">—</span>';
  $('detailBody').innerHTML = `
    <div class="detail-grid">
      <div class="meta-row"><span class="label">Video ID</span><span class="value">${esc(v.video_id)}</span></div>
      <div class="meta-row"><span class="label">Nguồn</span><span class="value">${esc(v.source || '—')}</span></div>
      <div class="meta-row"><span class="label">Trạng thái</span><span class="value"><span class="badge ${statusGroup(v.status)}">${esc(statusLabel(v.status))}</span></span></div>
      <div class="meta-row"><span class="label">Thời lượng</span><span class="value">${esc(fmtDur(v.duration))}</span></div>
      <div class="meta-row"><span class="label">Tiêu đề</span><span class="value">${esc(v.title || '—')}</span></div>
      <div class="meta-row"><span class="label">URL nguồn</span><span class="value">${esc(v.url || '—')}</span></div>
      <div class="meta-row"><span class="label">Giọng / Provider / Gender</span><span class="value">${esc([v.voice_used, v.translation_provider, v.source_gender].filter(Boolean).join(' · ') || '—')}</span></div>
      <div class="meta-row"><span class="label">Phrase / Trim</span><span class="value">${esc((v.phrases_count ?? '—') + ' phrase · trim ' + (v.trimmed_count || 0))}</span></div>
      <div class="meta-row"><span class="label">Mask / OCR mode</span><span class="value">${esc((v.mask_mode || '—') + ' · ' + (v.ocr_mode || '—'))}</span></div>
      <div class="meta-row"><span class="label">Cập nhật</span><span class="value">${esc(v.updated_at || v.created_at || '—')}</span></div>
    </div>
    <div class="meta-row" style="margin-top:10px"><span class="label">Ghi chú / lỗi</span><span class="value">${esc(v.reason || '—')}</span></div>
    <div class="meta-row" style="margin-top:10px"><span class="label">Files trong thư mục final</span><div class="file-list">${files}</div></div>
    <div class="modal-actions">
      ${v.has_video ? `<button class="btn small primary" onclick="closeModal('detailModal');openPlayer('${esc(v.video_id)}')">▶ Play</button>` : ''}
      <button class="btn small" onclick="openFolder('${esc(v.video_id)}')">📂 Mở folder</button>
      <button class="btn small" onclick="rerunMask('${esc(v.video_id)}', this)">🩹 Rerun mask</button>
    </div>
    <pre class="json-box">${esc(JSON.stringify(v, null, 2))}</pre>`;
  $('detailModal').classList.add('open');
}
async function openFolder(id) {
  try {
    await api('/api/videos/' + encodeURIComponent(id) + '/open-folder', { method: 'POST' });
  } catch (e) { toast('Không mở được folder: ' + e.message, 'bad'); }
}
async function rerunMask(id, btn) {
  if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> Đang rerun...'; }
  try {
    const res = await api('/api/videos/' + encodeURIComponent(id) + '/rerun-mask', {
      method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({})
    });
    toast('Rerun mask xong: ' + (res.mask_mode || 'ok') + (res.post_burn_check && res.post_burn_check.ok === false ? ' (còn chữ Trung!)' : ''), 'ok');
    await refreshAll();
    if ($('detailModal').classList.contains('open')) openDetails(id);
  } catch (e) {
    toast('Rerun mask lỗi: ' + e.message, 'bad');
    if (btn) { btn.disabled = false; btn.textContent = '🩹 Rerun mask'; }
  }
}
function onFilterClick(event) {
  const target = event.target.closest('.seg-btn');
  if (!target) return;
  document.querySelectorAll('#statusFilter .seg-btn').forEach((b) => b.classList.remove('active'));
  target.classList.add('active');
  const status = target.dataset.status;
  const order = { all: 0, ready: 1, partial: 2, blocked: 3, failed: 4, processing: 5 };
  state.status = order[status] || 0;
  loadVideos();
}
let searchTimer = null;
function onSearchInput() {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => { state.q = $('searchInput').value.trim(); loadVideos(); }, 260);
}
function openAddModal() {
  $('addModal').classList.add('open');
  setTimeout(() => $('pasteInput').focus(), 60);
}
async function parseInput() {
  const text = $('pasteInput').value;
  if (!text.trim()) { toast('Hãy dán URL, modal_id hoặc video ID trước.', 'bad'); return null; }
  const btn = $('parseBtn');
  btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> Đang phân tích...';
  try {
    const result = await api('/api/parse-input', {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ text })
    });
    renderPreview(result);
    return result;
  } catch (e) {
    toast('Phân tích lỗi: ' + e.message, 'bad');
    return null;
  } finally {
    btn.disabled = false; btn.textContent = 'Phân tích';
  }
}
function renderPreview(result) {
  const entries = result.entries || [];
  const invalid = result.invalid || [];
  const box = $('parsePreview');
  box.classList.add('active');
  $('previewSummary').textContent = `${entries.length} video hợp lệ` + (invalid.length ? ` · ${invalid.length} dòng không nhận diện được` : '');
  $('previewDup').textContent = result.duplicates ? `Đã bỏ ${result.duplicates} dòng trùng` : '';
  $('previewList').innerHTML = entries.map((e) => `
    <div class="preview-row">
      <span class="stt">${e.already_exists ? '✓' : '#' + esc(e.stt_preview || '?')}</span>
      <span class="vid">${esc(e.video_id)}</span>
      ${e.title_hint ? `<span class="chip">${esc(e.title_hint)}</span>` : ''}
      ${e.already_exists ? '<span class="warn-text">đã có trong hệ thống</span>' : ''}
      <span class="src">${esc(e.source || 'url')} · ${esc(e.platform || 'douyin')}</span>
    </div>`).join('') || '<div class="preview-row muted">Không có video hợp lệ.</div>';
  $('previewInvalid').innerHTML = invalid.length
    ? `<div class="preview-invalid"><b>Không nhận diện được:</b> ` + invalid.slice(0, 8).map((item) =>
        `<div>• ${esc(String(item.raw || '').slice(0, 140))} <i>(${esc(item.reason || 'invalid')})</i></div>`).join('') +
      (invalid.length > 8 ? `<div>… và ${invalid.length - 8} dòng khác</div>` : '') + '</div>'
    : '';
}
async function enqueue(run) {
  const text = $('pasteInput').value;
  if (!text.trim()) { toast('Hãy dán URL, modal_id hoặc video ID trước.', 'bad'); return; }
  const btnRun = $('enqueueRunBtn'); const btnOnly = $('enqueueOnlyBtn');
  const activeBtn = run ? btnRun : btnOnly;
  const oldHtml = activeBtn.innerHTML;
  activeBtn.disabled = true; activeBtn.innerHTML = '<span class="spinner"></span> Đang thêm...';
  try {
    const result = await api('/api/enqueue', {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ text, run })
    });
    toast(run ? `Đã thêm ${result.total || 0} video và bắt đầu chạy batch.` : `Đã thêm ${result.total || 0} video vào hàng đợi.`, 'ok');
    closeModal('addModal');
    $('pasteInput').value = '';
    $('parsePreview').classList.remove('active');
    if (run && result.run_id) startRunPolling(result.run_id);
    await refreshAll();
  } catch (e) {
    toast('Thêm video lỗi: ' + e.message, 'bad');
  } finally {
    activeBtn.disabled = false; activeBtn.innerHTML = oldHtml;
  }
}
function startRunPolling(runId) {
  state.activeRun = runId;
  $('progressPanel').classList.add('active');
  $('progressTitle').textContent = runId;
  $('progressText').textContent = 'đang chuẩn bị...';
  $('progressFill').style.width = '0%';
  $('progressPct').textContent = '0%';
  $('progressItems').innerHTML = '';
  if (state.runTimer) clearInterval(state.runTimer);
  pollRun();
  state.runTimer = setInterval(pollRun, 1200);
}
async function pollRun() {
  const runId = state.activeRun;
  if (!runId) return;
  try {
    const job = await api('/api/status/' + encodeURIComponent(runId));
    const total = Number(job.total || 0);
    const completed = Number(job.completed || 0);
    const done = job.status === 'done' || job.status === 'failed' || job.status === 'added';
    const pct = total > 0 ? Math.round((completed / total) * 100) : (done ? 100 : 0);
    $('progressFill').style.width = pct + '%';
    $('progressPct').textContent = pct + '%';
    const statusText = job.status === 'running' ? `đang chạy ${completed}/${total}` : `${job.status} · ${completed}/${total}`;
    $('progressText').textContent = statusText + (job.current ? ` · ${job.current}` : '');
    const items = job.items || [];
    $('progressItems').innerHTML = items.map((item) => {
      const cls = item.status === 'ready' || item.status === 'uploaded' ? 'ok'
        : (item.status === 'processing' || item.status === 'queued' ? 'warn'
        : (String(item.status).includes('failed') || String(item.status).startsWith('blocked') ? 'bad' : 'muted'));
      return `<span class="progress-item"><span class="badge ${cls}">${esc(statusLabel(item.status))}</span>${esc(item.video_id || '')}</span>`;
    }).join('');
    if (done) {
      clearInterval(state.runTimer); state.runTimer = null;
      const wasActive = state.activeRun;
      state.activeRun = null;
      $('runInfo').textContent = `Batch ${wasActive}: ${job.status}` + (job.detail && typeof job.detail === 'string' ? ' — ' + job.detail : '');
      await refreshAll();
      if (job.status === 'failed') toast('Batch lỗi: ' + (job.detail || 'unknown'), 'bad');
      else if (job.status !== 'added') toast('Batch hoàn tất: ' + completed + '/' + total + ' video.', 'ok');
      setTimeout(() => { if (!state.activeRun) $('progressPanel').classList.remove('active'); }, 5000);
    }
  } catch (e) {
    clearInterval(state.runTimer); state.runTimer = null;
    state.activeRun = null;
    toast('Mất kết nối tiến độ batch: ' + e.message, 'bad');
  }
}
async function refreshAll() {
  await Promise.all([loadVideos(), loadStats()]);
}
function bindEvents() {
  $('statusFilter').addEventListener('click', onFilterClick);
  $('searchInput').addEventListener('input', onSearchInput);
  $('sortSelect').addEventListener('change', (e) => { state.sort = e.target.value; loadVideos(); });
  $('refreshBtn').addEventListener('click', refreshAll);
  $('addBtn').addEventListener('click', openAddModal);
  $('themeBtn').addEventListener('click', () => {
    const current = document.documentElement.getAttribute('data-theme');
    applyTheme(current === 'dark' ? 'light' : 'dark');
  });
  $('parseBtn').addEventListener('click', parseInput);
  $('enqueueRunBtn').addEventListener('click', () => enqueue(true));
  $('enqueueOnlyBtn').addEventListener('click', () => enqueue(false));
  document.querySelectorAll('[data-close]').forEach((btn) => {
    btn.addEventListener('click', () => closeModal(btn.dataset.close));
  });
  document.querySelectorAll('.modal-backdrop').forEach((backdrop) => {
    backdrop.addEventListener('click', (event) => {
      if (event.target === backdrop) closeModal(backdrop.id);
    });
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      document.querySelectorAll('.modal-backdrop.open').forEach((el) => closeModal(el.id));
    }
  });
}
initTheme();
bindEvents();
refreshAll();
setInterval(() => { if (!state.activeRun) refreshAll(); }, REFRESH_MS);
window.openPlayer = openPlayer;
window.openDetails = openDetails;
window.openFolder = openFolder;
window.rerunMask = rerunMask;
window.closeModal = closeModal;
</script>
</body>
</html>
"""


def render_page(refresh_seconds: int = 5) -> str:
    refresh_ms = max(1000, int(refresh_seconds) * 1000)
    return PAGE_TEMPLATE.replace("__REFRESH_MS__", str(refresh_ms))
