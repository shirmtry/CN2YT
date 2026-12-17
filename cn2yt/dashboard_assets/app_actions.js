function applyTheme(theme) {
  const value = theme === 'light' ? 'light' : 'dark';
  document.documentElement.setAttribute('data-theme', value);
  const btn = $('themeBtn');
  if (btn) {
    btn.innerHTML = ico(value === 'dark' ? 'sun' : 'moon');
    btn.title = value === 'dark' ? 'Chuyển sang Light mode' : 'Chuyển sang Dark mode';
  }
  try { localStorage.setItem('cn2yt-theme', value); } catch (e) {}
}

function initTheme() {
  let saved = '';
  try { saved = localStorage.getItem('cn2yt-theme') || ''; } catch (e) {}
  applyTheme(saved === 'light' ? 'light' : 'dark');
}

function setButtonBusy(btn, busy, label) {
  if (!btn) return;
  if (busy) {
    if (!btn.dataset.html) btn.dataset.html = btn.innerHTML;
    btn.innerHTML = '<span class="spinner"></span> ' + (label || 'Đang xử lý...');
    btn.disabled = true;
  } else {
    if (btn.dataset.html) {
      btn.innerHTML = btn.dataset.html;
      delete btn.dataset.html;
    }
  }
}

function syncActionButtons() {
  const locked = Boolean(state.activeRun) || state.enqueueBusy || state.parseBusy;
  ['quickRunBtn', 'parseBtn', 'enqueueRunBtn', 'enqueueOnlyBtn'].forEach((id) => {
    const el = $(id);
    if (el) el.disabled = locked;
  });
}

function fillStats(stats) {
  const data = stats || {};
  const total = Number(data.total || 0);
  const ready = Number(data.ready || 0);
  const partial = Number(data.partial || 0);
  const processing = Number(data.processing || 0);
  const blockedFailed = data.blocked_failed !== undefined
    ? Number(data.blocked_failed || 0)
    : Number(data.blocked || 0) + Number(data.failed || 0);
  $('stat-total').textContent = String(total);
  $('stat-ready').textContent = String(ready);
  $('stat-partial').textContent = String(partial);
  $('stat-processing').textContent = String(processing);
  $('stat-blocked-failed').textContent = String(blockedFailed);
}

async function loadStats() {
  try {
    const stats = await api('/api/stats');
    state.stats = stats || {};
    fillStats(state.stats);
    return true;
  } catch (e) {
    return false;
  }
}

async function loadVideos(options) {
  const opts = options || {};
  const params = new URLSearchParams();
  params.set('status', state.status || 'all');
  if (state.q) params.set('q', state.q);
  params.set('sort', state.sort || 'stt');
  try {
    const data = await api('/api/videos?' + params.toString());
    state.videos = Array.isArray(data) ? data : (data.videos || []);
    state.firstLoad = false;
    state.lastErrorMessage = '';
    setErrorBanner('');
    setServerStatus(true);
    renderVideos();
    return true;
  } catch (e) {
    const message = e && e.message ? e.message : 'Lỗi kết nối API.';
    state.lastErrorMessage = message;
    setServerStatus(false);
    setErrorBanner('Không tải được danh sách video: ' + message);
    if (state.firstLoad) renderLoadError(message);
    if (!opts.silent) toast('Lỗi tải danh sách video: ' + message, 'bad');
    return false;
  }
}

async function refreshAll(manual) {
  if (state.loading) return;
  state.loading = true;
  const refreshBtn = $('refreshBtn');
  refreshBtn.classList.add('loading');
  refreshBtn.disabled = true;
  if (state.firstLoad) renderSkeleton();
  const results = await Promise.all([loadVideos({ silent: !manual && !state.firstLoad }), loadStats()]);
  const videosOk = Boolean(results[0]);
  const statsOk = Boolean(results[1]);
  if (videosOk && statsOk && state.videos.length) {
    renderVideos();
  }
  setServerStatus(videosOk && statsOk, videosOk && statsOk ? 'Online' : 'Offline');
  if (!videosOk || !statsOk) {
    if (videosOk && state.serverOnline !== false) {
      setErrorBanner('Không tải được thống kê từ /api/stats.');
    }
  }
  state.loading = false;
  refreshBtn.classList.remove('loading');
  refreshBtn.disabled = false;
}

function updatePasteCount() {
  const el = $('pasteInput');
  const len = el ? el.value.length : 0;
  const over = len > MAX_PASTE_CHARS;
  $('pasteCount').textContent = len.toLocaleString('vi-VN') + ' ký tự' + (over ? ' (vượt giới hạn)' : '');
  $('pasteCount').style.color = over ? 'var(--bad-text)' : '';
}

function resetPreview() {
  state.lastParse = null;
  $('previewSummary').textContent = 'Preview kết quả parse';
  $('previewDup').textContent = '';
  $('previewEmpty').hidden = false;
  $('previewList').hidden = true;
  $('previewList').innerHTML = '';
  $('previewInvalid').hidden = true;
  $('previewInvalid').innerHTML = '';
}

function previewActionFor(entry) {
  if (entry.expected_action) return entry.expected_action;
  if (entry.needs_approval || entry.can_approve) return 'approve';
  if (entry.can_retry_download) return 'retry';
  if (entry.already_exists) return 'exists';
  return 'run';
}

function renderPreview(result) {
  const entries = Array.isArray(result && result.entries) ? result.entries : [];
  const invalid = Array.isArray(result && result.invalid) ? result.invalid : [];
  const duplicates = Number((result && result.duplicates) || 0);
  registerActionItems(entries);
  $('previewEmpty').hidden = true;
  $('previewSummary').textContent = entries.length + ' video hợp lệ' +
    (invalid.length ? ' · ' + invalid.length + ' dòng không nhận diện được' : '');
  $('previewDup').textContent = duplicates ? 'Đã bỏ ' + duplicates + ' dòng trùng' : '';
  $('previewList').hidden = entries.length === 0;
  $('previewList').innerHTML = entries.map((e) => {
    const sttText = e.already_exists ? '✓' : '#' + (e.stt_preview || '?');
    const titleHint = e.title_hint ? '<span class="preview-title" title="' + esc(e.title_hint) + '">' + esc(e.title_hint) + '</span>' : '';
    const action = previewActionFor(e);
    const stateMap = {
      approve: { cls: 'approve', tag: 'Cần approve' },
      retry: { cls: 'retry', tag: 'Chặn tải · Thử lại' },
      exists: { cls: 'exists', tag: 'Đã có' },
      run: { cls: 'run', tag: e.already_exists ? 'Sẵn sàng chạy lại' : 'Sẵn sàng chạy' }
    };
    const state = stateMap[action] || stateMap.run;
    const expected = e.expected_label || (action === 'approve'
      ? 'Video đã bị license gate — cần approve sau khi kiểm tra'
      : (action === 'retry'
        ? 'Video bị chặn tải/lỗi — cần Thử lại tải hoặc kiểm tra cookie'
        : (action === 'exists' ? 'Đã có trong danh sách' : 'Sẽ chạy dry-run')));
    return '<div class="preview-chip">' +
      '<span class="preview-stt">' + esc(sttText) + '</span>' +
      '<span class="preview-vid">' + esc(e.video_id) + '</span>' +
      titleHint +
      '<span class="preview-state ' + state.cls + '">' + esc(state.tag) + '</span>' +
      '<span class="source-tag">' + esc(sourceLabel(e.source)) + '</span>' +
      '<span class="preview-expected">' + esc(expected) + '</span>' +
      '</div>';
  }).join('');
  $('previewInvalid').hidden = invalid.length === 0;
  if (invalid.length) {
    const rows = invalid.slice(0, 8).map((item) => {
      const raw = String((item && item.raw) || '').slice(0, 160);
      const reason = String((item && item.reason) || 'invalid');
      return '<div class="invalid-line">• ' + esc(raw) + ' <i>(' + esc(reason) + ')</i></div>';
    }).join('');
    const more = invalid.length > 8 ? '<div class="invalid-line">… và ' + (invalid.length - 8) + ' dòng khác</div>' : '';
    $('previewInvalid').innerHTML = '<b>Không nhận diện được:</b>' + rows + more;
  } else {
    $('previewInvalid').innerHTML = '';
  }
}

async function parseInput() {
  const text = $('pasteInput').value;
  if (!text.trim()) {
    toast('Hãy dán URL, modal_id hoặc video ID trước.', 'warn');
    return null;
  }
  if (text.length > MAX_PASTE_CHARS) {
    toast('Nội dung vượt quá giới hạn ' + MAX_PASTE_CHARS.toLocaleString('vi-VN') + ' ký tự.', 'bad');
    return null;
  }
  state.parseSeq += 1;
  const seq = state.parseSeq;
  state.parseBusy = true;
  const btn = $('parseBtn');
  setButtonBusy(btn, true, 'Đang phân tích...');
  syncActionButtons();
  try {
    const result = await api('/api/parse-input', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text })
    });
    if (seq !== state.parseSeq) return null;
    state.lastParse = result;
    renderPreview(result);
    const count = Array.isArray(result.entries) ? result.entries.length : 0;
    const invalid = Array.isArray(result.invalid) ? result.invalid.length : 0;
    if (count) toast('Phân tích xong: ' + count + ' video hợp lệ' + (invalid ? ', ' + invalid + ' dòng lỗi.' : '.'), 'ok');
    else toast('Không tìm thấy video ID hợp lệ trong nội dung.', 'warn');
    return result;
  } catch (e) {
    if (seq !== state.parseSeq) return null;
    $('previewEmpty').hidden = true;
    $('previewList').hidden = true;
    $('previewInvalid').hidden = false;
    $('previewInvalid').innerHTML = '<span class="preview-error-text">Phân tích lỗi: ' + esc(e.message) + '</span>';
    $('previewSummary').textContent = 'Phân tích thất bại';
    toast('Phân tích lỗi: ' + e.message, 'bad');
    return null;
  } finally {
    if (seq === state.parseSeq) {
      state.parseBusy = false;
      setButtonBusy(btn, false);
      syncActionButtons();
    }
  }
}

function deferredItemFromEntry(entry) {
  const needsApproval = Boolean(entry.needs_approval || entry.can_approve || previewActionFor(entry) === 'approve');
  const canRetry = Boolean(entry.can_retry_download || previewActionFor(entry) === 'retry');
  return Object.assign({}, entry, {
    status: entry.status || entry.state_status || (needsApproval ? 'blocked_license' : (canRetry ? 'failed' : 'discovered')),
    error: entry.error || entry.reason_message || '',
    needs_approval: needsApproval,
    can_approve: needsApproval,
    can_retry_download: canRetry
  });
}

async function enqueue(run) {
  if (state.activeRun) {
    toast('Đang có batch chạy. Vui lòng chờ hoàn tất.', 'warn');
    return;
  }
  const text = $('pasteInput').value;
  if (!text.trim()) {
    toast('Hãy dán URL, modal_id hoặc video ID trước.', 'warn');
    return;
  }
  if (text.length > MAX_PASTE_CHARS) {
    toast('Nội dung vượt quá giới hạn ' + MAX_PASTE_CHARS.toLocaleString('vi-VN') + ' ký tự.', 'bad');
    return;
  }
  state.enqueueBusy = true;
  const btn = run ? $('enqueueRunBtn') : $('enqueueOnlyBtn');
  setButtonBusy(btn, true, run ? 'Đang thêm & chạy...' : 'Đang thêm...');
  syncActionButtons();
  try {
    const result = await api('/api/enqueue', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: text, run: Boolean(run) })
    });
    const items = Array.isArray(result.items) ? result.items : [];
    const deferred = Array.isArray(result.deferred) ? result.deferred : [];
    registerActionItems(items);
    if (run && result.run_id) {
      toast('Đã thêm ' + (result.queued || result.total || 0) + ' video và bắt đầu chạy batch.', 'ok');
      $('pasteInput').value = '';
      updatePasteCount();
      resetPreview();
      startRunPolling(result.run_id);
      const blockedCount = deferred.filter((item) => item.needs_approval || item.can_approve).length;
      if (blockedCount) {
        toast('Có ' + blockedCount + ' video bị license gate chặn — dùng nút Approve & Chạy tiếp sau khi batch xong.', 'warn', 6500);
      }
      await refreshAll(false);
    } else if (!run && result.run_id) {
      toast('Đã thêm ' + (result.added || result.total || 0) + ' video vào hàng đợi.', 'ok');
      $('runInfo').textContent = 'Batch ' + (result.run_id || '') + ': ' + (result.status || 'added');
      $('pasteInput').value = '';
      updatePasteCount();
      resetPreview();
      await refreshAll(false);
    } else if (items.length) {
      const needsCount = items.filter((item) => item.needs_approval || item.can_approve).length;
      const existsOnly = items.every((item) => item.expected_action === 'exists' || item.status === 'ready' || item.status === 'uploaded');
      if (needsCount) {
        toast('Video đã có trong danh sách và đang bị chặn bởi license gate. Dùng nút Approve & Chạy tiếp để xử lý.', 'warn', 7000);
      } else if (existsOnly) {
        toast('Video đã có trong danh sách. Không tạo batch mới.', 'info', 5500);
      } else {
        toast('Video đang bị chặn tải hoặc cần xử lý. Dùng nút Thử lại tải hoặc kiểm tra cookie.', 'warn', 7000);
      }
      if (!existsOnly) showDeferredBanner(items);
      await refreshAll(false);
    } else {
      await refreshAll(false);
    }
  } catch (e) {
    toast('Thêm video lỗi: ' + e.message, 'bad');
  } finally {
    state.enqueueBusy = false;
    setButtonBusy(btn, false);
    syncActionButtons();
  }
}

async function runQuickUrl() {
  if (state.activeRun) {
    toast('Đang có batch chạy. Vui lòng chờ hoàn tất.', 'warn');
    return;
  }
  const value = $('quickUrl').value.trim();
  if (!value) {
    toast('Hãy dán 1 link Douyin, modal_id hoặc ID vào ô chạy nhanh.', 'warn');
    return;
  }
  if (value.length > MAX_PASTE_CHARS) {
    toast('URL quá dài.', 'bad');
    return;
  }
  state.enqueueBusy = true;
  const btn = $('quickRunBtn');
  setButtonBusy(btn, true, 'Đang kiểm tra...');
  syncActionButtons();
  try {
    const parsed = await api('/api/parse-input', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: value })
    });
    renderPreview(parsed);
    const entries = Array.isArray(parsed.entries) ? parsed.entries : [];
    if (!entries.length) {
      toast('Không tìm thấy video ID hợp lệ trong nội dung đã dán.', 'bad');
      return;
    }
    const entry = entries[0];
    const action = previewActionFor(entry);
    if (action === 'approve' || entry.needs_approval || entry.can_approve) {
      toast('Video đã có trong danh sách và đang bị chặn bởi license gate. Dùng nút Approve & Chạy tiếp để xử lý.', 'warn', 7500);
      showDeferredBanner([deferredItemFromEntry(entry)]);
      await refreshAll(false);
      return;
    }
    if (action === 'retry' || entry.can_retry_download) {
      const hint = entry.reason_message || 'cần kiểm tra cookie hoặc mạng';
      toast('Video bị chặn tải/lỗi: ' + hint + ' Hãy bấm Thử lại tải trên video.', 'warn', 7000);
      showDeferredBanner([deferredItemFromEntry(entry)]);
      await refreshAll(false);
      return;
    }
    if (action === 'exists') {
      toast('Video đã có trong danh sách' + (entry.state_status ? ' (' + entry.state_status + ')' : '') + '. Không tạo batch mới.', 'info', 5500);
      await refreshAll(false);
      return;
    }
    setButtonBusy(btn, true, 'Đang chạy...');
    const result = await api('/api/enqueue', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: value, run: true })
    });
    const items = Array.isArray(result.items) ? result.items : [];
    registerActionItems(items);
    if (result.run_id) {
      toast('Đã thêm video và bắt đầu chạy batch.', 'ok');
      $('quickUrl').value = '';
      startRunPolling(result.run_id);
    } else if (items.length) {
      const needsCount = items.filter((item) => item.needs_approval || item.can_approve).length;
      const existsOnly = items.every((item) => item.expected_action === 'exists' || item.status === 'ready' || item.status === 'uploaded');
      if (needsCount) {
        toast('Video đã có trong danh sách và đang bị chặn bởi license gate. Dùng nút Approve & Chạy tiếp để xử lý.', 'warn', 7000);
      } else if (existsOnly) {
        toast('Video đã có trong danh sách. Không tạo batch mới.', 'info', 5500);
      } else {
        toast('Video đang bị chặn tải hoặc cần xử lý. Dùng nút Thử lại tải hoặc kiểm tra cookie.', 'warn', 7000);
      }
      if (!existsOnly) showDeferredBanner(items);
    }
    await refreshAll(false);
  } catch (e) {
    toast('Chạy URL lỗi: ' + e.message, 'bad');
  } finally {
    state.enqueueBusy = false;
    setButtonBusy(btn, false);
    syncActionButtons();
  }
}

function progressActionsHtml(item) {
  const id = item.video_id || '';
  if (!id) return '';
  const actions = [];
  if (item.can_approve || item.needs_approval) {
    actions.push('<button type="button" class="btn tiny primary" data-action="approve" data-id="' + esc(id) + '">' + ico('shield') + 'Approve</button>');
  }
  if (item.can_retry_download) {
    actions.push('<button type="button" class="btn tiny warn-soft" data-action="retry" data-id="' + esc(id) + '">' + ico('refresh') + 'Thử lại tải</button>');
  }
  return actions.length ? '<div class="action-group">' + actions.join('') + '</div>' : '';
}

function progressItemHtml(item) {
  const id = String(item.video_id || '');
  const reason = item.reason_message || item.error || (item.needs_approval ? 'Cần approve quyền sử dụng' : '');
  return '<div class="progress-item" data-video-id="' + esc(id) + '">' +
    '<span class="progress-main">' + statusBadge(item.status, item) +
    '<span class="mono">' + esc(id) + '</span>' + progressActionsHtml(item) + '</span>' +
    (reason ? '<span class="progress-reason">' + esc(reason) + '</span>' : '') +
    '</div>';
}

function renderProgressSummary(items) {
  const list = Array.isArray(items) ? items : [];
  const blocked = list.filter((item) =>
    item.can_approve || item.needs_approval || item.reason_code === 'blocked_license' ||
    String(item.status || '').startsWith('blocked_license')
  );
  const retry = list.filter((item) =>
    !blocked.includes(item) && (item.can_retry_download ||
      String(item.status || '').startsWith('blocked_') || String(item.status || '') === 'failed')
  );
  const el = $('progressSummary');
  if (!blocked.length && !retry.length) {
    el.hidden = true;
    el.innerHTML = '';
    el.className = 'progress-summary';
    return false;
  }
  let textHtml = '';
  const actions = [];
  if (blocked.length) {
    textHtml += '<div>Có ' + blocked.length + ' video bị chặn bởi license gate. Nhấn Approve để xác minh và chạy tiếp.</div>';
    blocked.forEach((item) => {
      actions.push('<button type="button" class="btn small primary" data-action="approve" data-id="' + esc(item.video_id) + '">' + ico('shield') + 'Approve ' + esc(item.video_id) + '</button>');
    });
  }
  if (retry.length) {
    textHtml += '<div>Có ' + retry.length + ' video bị chặn tải/lỗi. Kiểm tra cookie/mạng rồi bấm Thử lại tải.</div>';
    retry.forEach((item) => {
      actions.push('<button type="button" class="btn small warn-soft" data-action="retry" data-id="' + esc(item.video_id) + '">' + ico('refresh') + 'Thử lại tải ' + esc(item.video_id) + '</button>');
    });
  }
  el.className = 'progress-summary' + (blocked.length ? '' : ' bad');
  el.innerHTML = textHtml + '<div class="progress-summary-actions">' + actions.join('') + '</div>';
  el.hidden = false;
  return true;
}

function showDeferredBanner(items) {
  const list = Array.isArray(items) ? items : [];
  if (!list.length) return;
  registerActionItems(list);
  $('progressPanel').classList.add('active');
  $('progressTitle').textContent = 'Cần xử lý';
  $('progressText').textContent = list.length + ' video cần approve hoặc thử lại tải';
  $('progressPct').textContent = '!';
  $('progressFill').style.width = '100%';
  $('progressFill').style.background = 'linear-gradient(90deg, var(--warn), var(--bad))';
  $('progressItems').innerHTML = list.map(progressItemHtml).join('');
  renderProgressSummary(list);
}

function startRunPolling(runId) {
  state.activeRun = runId;
  state.runTimer = null;
  $('progressPanel').classList.add('active');
  $('progressTitle').textContent = runId;
  $('progressText').textContent = 'đang chuẩn bị...';
  $('progressFill').style.width = '0%';
  $('progressFill').style.background = '';
  $('progressPct').textContent = '0%';
  $('progressItems').innerHTML = '';
  $('progressSummary').hidden = true;
  $('progressSummary').innerHTML = '';
  $('runInfo').textContent = 'Batch ' + runId + ': đang chạy';
  syncActionButtons();
  if (state.runTimer) clearInterval(state.runTimer);
  pollRun();
  state.runTimer = setInterval(pollRun, 1500);
}

async function pollRun() {
  const runId = state.activeRun;
  if (!runId) return;
  try {
    const job = await api('/api/status/' + encodeURIComponent(runId));
    const total = Number(job.total || 0);
    const completed = Number(job.completed || 0);
    const done = job.status === 'done' || job.status === 'failed' || job.status === 'added';
    const pct = total > 0 ? Math.min(100, Math.round((completed / total) * 100)) : (done ? 100 : 0);
    $('progressFill').style.width = pct + '%';
    $('progressPct').textContent = pct + '%';
    const statusText = job.status === 'running'
      ? 'đang xử lý ' + completed + '/' + total
      : job.status + ' · ' + completed + '/' + total;
    $('progressText').textContent = statusText + (job.current ? ' · ' + job.current : '');
    const items = Array.isArray(job.items) ? job.items : [];
    registerActionItems(items);
    $('progressItems').innerHTML = items.map(progressItemHtml).join('');
    if (!done) {
      $('progressSummary').hidden = true;
    }
    if (done) {
      if (state.runTimer) clearInterval(state.runTimer);
      state.runTimer = null;
      const finishedRun = state.activeRun;
      state.activeRun = null;
      syncActionButtons();
      $('runInfo').textContent = 'Batch ' + finishedRun + ': ' + job.status +
        (job.detail && typeof job.detail === 'string' ? ' — ' + job.detail : '');
      const hasActionable = renderProgressSummary(items);
      await refreshAll(false);
      if (job.status === 'failed') toast('Batch lỗi: ' + (job.detail || 'unknown'), 'bad');
      else if (job.status !== 'added') toast('Batch hoàn tất: ' + completed + '/' + total + ' video.', 'ok');
      if (!hasActionable) {
        setTimeout(() => {
          if (!state.activeRun) $('progressPanel').classList.remove('active');
        }, 6000);
      }
    }
  } catch (e) {
    if (state.runTimer) clearInterval(state.runTimer);
    state.runTimer = null;
    state.activeRun = null;
    syncActionButtons();
    toast('Mất kết nối tiến độ batch: ' + e.message, 'bad');
  }
}

function readFileText(file) {
  if (file && typeof file.text === 'function') return file.text();
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(reader.error || new Error('Không đọc được file'));
    reader.readAsText(file, 'utf-8');
  });
}

async function loadDroppedFile(file) {
  if (!file) return;
  const name = String(file.name || 'file.txt');
  if (!/\.(txt|csv|log|md)$/i.test(name) && file.type && !file.type.startsWith('text/')) {
    toast('Chỉ hỗ trợ file văn bản .txt/.csv/.log.', 'warn');
    return;
  }
  if (Number(file.size || 0) > MAX_PASTE_CHARS * 4) {
    toast('File quá lớn.', 'bad');
    return;
  }
  try {
    const raw = await readFileText(file);
    const text = String(raw || '').replace(/^\ufeff/, '');
    if (!text.trim()) {
      toast('File rỗng: ' + name, 'warn');
      return;
    }
    if (text.length > MAX_PASTE_CHARS) {
      toast('Nội dung file vượt quá giới hạn ' + MAX_PASTE_CHARS.toLocaleString('vi-VN') + ' ký tự.', 'bad');
      return;
    }
    const area = $('pasteInput');
    const current = area.value.replace(/\s+$/, '');
    area.value = current ? current + '\n' + text : text;
    updatePasteCount();
    resetPreview();
    toast('Đã nạp file ' + name + ' (' + text.split(/\r?\n/).length + ' dòng).', 'ok');
    area.focus();
  } catch (e) {
    toast('Không đọc được file: ' + e.message, 'bad');
  }
}

function registerActionItems(items) {
  (Array.isArray(items) ? items : []).forEach((item) => {
    if (item && item.video_id) state.actionCache[String(item.video_id)] = Object.assign({}, state.actionCache[String(item.video_id)] || {}, item);
  });
}

function findVideo(id) {
  const key = String(id);
  return state.videos.find((v) => String(v.video_id) === key)
    || state.actionCache[key]
    || null;
}

function metaRow(label, valueHtml, cls) {
  return '<div class="meta-row"><span class="label">' + esc(label) + '</span><span class="value ' + (cls || '') + '">' + valueHtml + '</span></div>';
}

function notesBoxHtml(v, title) {
  const all = [];
  if (v.reason_message) all.push(v.reason_message);
  const hint = actionHintText(v);
  if (hint) all.push('Hướng dẫn: ' + hint);
  notesFor(v).forEach((item) => { if (!all.includes(item)) all.push(item); });
  warningsFor(v).forEach((item) => { if (!all.includes(item)) all.push(item); });
  if (!all.length) return '';
  const kind = statusInfo(v.status, v).kind === 'failed' || statusInfo(v.status, v).kind === 'blocked'
    ? 'bad'
    : (kindForNotes(v) || '');
  const list = all.map((item) => '<li>' + esc(item) + '</li>').join('');
  return '<div class="note-box ' + kind + '"><h4>' + esc(title || 'Ghi chú / cảnh báo') + '</h4><ul>' + list + '</ul></div>';
}

function kindForNotes(v) {
  if (statusInfo(v.status, v).kind === 'partial') return 'warn';
  if (v.mask_fixed) return '';
  return '';
}

function openPlayer(id) {
  const v = findVideo(id);
  if (!v) return;
  if (!hasVideoFile(v)) {
    toast('Chưa có file video: ' + (notesFor(v)[0] || 'video chưa xử lý xong.'), 'warn');
    return;
  }
  state.playerId = v.video_id;
  $('playerTitle').textContent = (v.stt ? '#' + v.stt + ' · ' : '') + (v.title || v.video_id);
  $('playerSub').innerHTML = statusBadge(v.status, v) +
    '<span>' + esc(fmtDur(v.duration_s !== undefined ? v.duration_s : v.duration, v.duration_text)) + '</span>' +
    (voiceLabel(v) ? '<span>' + esc(voiceLabel(v)) + '</span>' : '') +
    (providerLabel(v) ? '<span>' + esc(providerLabel(v)) + '</span>' : '');
  const video = $('playerVideo');
  video.pause();
  video.src = '/media/' + encodeURIComponent(v.video_id) + '/edited.mp4?t=' + Date.now();
  video.poster = thumbUrl(v);
  video.load();
  $('playerMeta').innerHTML = [
    metaRow('Video ID', esc(v.video_id), 'mono'),
    metaRow('Trạng thái', statusBadge(v.status, v)),
    metaRow('Thời lượng', esc(fmtDur(v.duration_s !== undefined ? v.duration_s : v.duration, v.duration_text))),
    metaRow('Giọng đọc', esc(voiceLabel(v) || '—')),
    metaRow('Provider dịch', esc(providerLabel(v) || '—')),
    metaRow('Giới tính nguồn', esc(genderLabel(v.source_gender) || '—')),
    metaRow('Mask / OCR', esc([v.mask_mode, v.ocr_mode].filter(Boolean).join(' · ') || '—')),
    metaRow('Thư mục', esc(v.folder || '—'), 'mono'),
    metaRow('Batch/Phrase', esc(String(v.phrases_count || 0) + ' phrase · ' + String(v.segments_count || 0) + ' segment')),
    ...(typeof v.speaker_count === 'number' && v.speaker_count > 0 ? [metaRow('Speakers', esc(String(v.speaker_count)))] : [])
  ].join('') + notesBoxHtml(v, 'Ghi chú video');
  $('playerUnder').innerHTML =
    '<div class="modal-actions" style="margin-top:0">' +
      '<button type="button" class="btn small primary-soft" data-action="details" data-id="' + esc(v.video_id) + '">' + ico('info') + 'Chi tiết đầy đủ</button>' +
      '<button type="button" class="btn small" data-action="copy" data-id="' + esc(v.video_id) + '">' + ico('copy') + 'Copy video ID</button>' +
      '<button type="button" class="btn small" data-action="folder" data-id="' + esc(v.video_id) + '">' + ico('folder') + 'Mở thư mục</button>' +
    '</div>';
  const idx = state.videos.findIndex((item) => String(item.video_id) === String(v.video_id));
  $('playerPrevBtn').disabled = idx <= 0;
  $('playerNextBtn').disabled = idx < 0 || idx >= state.videos.length - 1;
  $('playerModal').classList.add('open');
}

function stepPlayer(delta) {
  if (!state.playerId) return;
  const idx = state.videos.findIndex((item) => String(item.video_id) === String(state.playerId));
  if (idx < 0) return;
  const target = state.videos[idx + delta];
  if (target) openPlayer(target.video_id);
}

function closeModal(id) {
  const modal = $(id);
  if (!modal) return;
  modal.classList.remove('open');
  if (id === 'playerModal') {
    const video = $('playerVideo');
    try { video.pause(); } catch (e) {}
    video.removeAttribute('src');
    try { video.load(); } catch (e) {}
    state.playerId = null;
  }
  if (id === 'approveModal') {
    state.approveTarget = null;
  }
}

function openDetails(id) {
  const v = findVideo(id);
  if (!v) return;
  $('detailTitle').textContent = (v.stt ? '#' + v.stt + ' · ' : '') + (v.title || v.video_id);
  $('detailSub').innerHTML = statusBadge(v.status, v) + '<span class="mono">' + esc(v.video_id) + '</span>';
  const files = (v.files || []).map((f) => '<span class="chip">' + esc(f) + '</span>').join('') || '<span class="muted">—</span>';
  const notes = notesBoxHtml(v, 'Ghi chú / warnings');
  const pretty = JSON.stringify({
    source_info: v.source_info || {},
    youtube_metadata: v.youtube_metadata || {},
    summary: {
      stt: v.stt,
      video_id: v.video_id,
      title: v.title,
      status: v.status,
      state_status: v.state_status || v.status,
      reason_code: v.reason_code || '',
      reason_message: v.reason_message || '',
      action_hint: v.action_hint || '',
      can_approve: Boolean(v.can_approve),
      can_retry_download: Boolean(v.can_retry_download),
      license_override: Boolean(v.license_override),
      duration_s: v.duration_s !== undefined ? v.duration_s : v.duration,
      duration_text: v.duration_text,
      dubbing_status: v.dubbing_status,
      voice_used: v.voice_used,
      source_gender: v.source_gender,
      translation_provider: v.translation_provider,
      phrases_count: v.phrases_count,
      segments_count: v.segments_count,
      trimmed_count: v.trimmed_count,
      mask_mode: v.mask_mode,
      ocr_mode: v.ocr_mode,
      mask_fixed: v.mask_fixed,
      last_strategy: v.last_strategy || '',
      source_exists: Boolean(v.source_exists),
      final_exists: Boolean(v.final_exists),
      ocr_ran: Boolean(v.ocr_ran),
      translation_ran: Boolean(v.translation_ran),
      dubbing_ran: Boolean(v.dubbing_ran),
      manual_action_required: Boolean(v.manual_action_required),
      speaker_count: v.speaker_count || 0,
      voice_mapping: v.voice_mapping || {},
      notes: notesFor(v),
      warnings: warningsFor(v),
      folder: v.folder || '',
      files: v.files || []
    }
  }, null, 2);
  $('detailBody').innerHTML =
    '<div class="detail-grid">' +
      metaRow('STT', esc(v.stt || '—')) +
      metaRow('Video ID', esc(v.video_id), 'mono') +
      metaRow('Nguồn', esc(v.source || v.platform || '—')) +
      metaRow('Trạng thái', statusBadge(v.status, v)) +
      (v.reason_code ? metaRow('Reason code', esc(v.reason_code), 'mono') : '') +
      (v.reason_message ? metaRow('Lý do', esc(v.reason_message)) : '') +
      (v.action_hint ? metaRow('Hành động gợi ý', esc(actionHintLabel(v.action_hint))) : '') +
      metaRow('Thời lượng', esc(fmtDur(v.duration_s !== undefined ? v.duration_s : v.duration, v.duration_text))) +
      metaRow('Giọng', esc(voiceLabel(v) || '—')) +
      metaRow('Provider dịch', esc(providerLabel(v) || '—')) +
      metaRow('Gender nguồn', esc(genderLabel(v.source_gender) || '—')) +
      metaRow('Dubbing', esc(v.dubbing_status || '—')) +
      metaRow('Mask / OCR', esc([v.mask_mode, v.ocr_mode].filter(Boolean).join(' · ') || '—')) +
      metaRow('Segments / Phrases', esc(String(v.segments_count || 0) + ' segment · ' + String(v.phrases_count || 0) + ' phrase · trim ' + String(v.trimmed_count || 0))) +
      metaRow('Last strategy', esc(v.last_strategy || '—'), 'mono') +
      metaRow('Source / Final', esc((v.source_exists ? 'source OK' : 'source missing') + ' · ' + (v.final_exists ? 'final OK' : 'final missing'))) +
      metaRow('OCR / Dịch / Dubbing', esc((v.ocr_ran ? 'OCR ✓' : 'OCR —') + ' · ' + (v.translation_ran ? 'Dịch ✓' : 'Dịch —') + ' · ' + (v.dubbing_ran ? 'Dubbing ✓' : 'Dubbing —'))) +
      metaRow('Cần xử lý thủ công', esc(v.manual_action_required ? 'Có' : 'Không')) +
      metaRow('Speakers', esc(String(v.speaker_count || 0))) +
      metaRow('Cập nhật', esc(v.updated_at || v.created_at || '—')) +
    '</div>' +
    '<div class="detail-section">' + (notes || '<div class="meta-row"><span class="label">Ghi chú</span><span class="value">—</span></div>') + '</div>' +
    '<div class="detail-section"><h4>Thư mục final</h4><div class="meta-row"><span class="value mono">' + esc(v.folder || '—') + '</span></div></div>' +
    '<div class="detail-section"><h4>URL nguồn</h4><div class="meta-row"><span class="value mono">' + esc(v.url || '—') + '</span></div></div>' +
    '<div class="detail-section"><h4>Files trong thư mục final</h4><div class="file-chips">' + files + '</div></div>' +
    '<div class="detail-section"><h4>Speaker / Voice mapping</h4><pre class="json-box">' + esc(JSON.stringify(v.voice_mapping || {}, null, 2)) + '</pre></div>' +
    '<div class="detail-section"><h4>Metadata (source_info · youtube_metadata · summary)</h4><pre class="json-box">' + esc(pretty) + '</pre></div>' +
    '<div class="modal-actions">' +
      (v.can_approve ? '<button type="button" class="btn small primary" data-action="approve" data-id="' + esc(v.video_id) + '">' + ico('shield') + 'Approve &amp; Chạy tiếp</button>' : '') +
      (v.can_retry_download ? '<button type="button" class="btn small warn-soft" data-action="retry" data-id="' + esc(v.video_id) + '">' + ico('refresh') + 'Thử lại tải</button>' : '') +
      (hasVideoFile(v) ? '<button type="button" class="btn small primary-soft" data-action="play" data-id="' + esc(v.video_id) + '">' + ico('play') + 'Play</button>' : '') +
      '<button type="button" class="btn small" data-action="copy" data-id="' + esc(v.video_id) + '">' + ico('copy') + 'Copy ID</button>' +
      '<button type="button" class="btn small" data-action="folder" data-id="' + esc(v.video_id) + '">' + ico('folder') + 'Mở folder</button>' +
      '<button type="button" class="btn small" data-action="rerun" data-id="' + esc(v.video_id) + '">' + ico('shield') + 'Rerun mask</button>' +
    '</div>';
  $('detailModal').classList.add('open');
}

async function copyId(id) {
  const text = String(id || '');
  if (!text) return;
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
    } else {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
    }
    toast('Đã copy video ID: ' + text, 'ok', 2200);
  } catch (e) {
    toast('Không copy được video ID.', 'bad');
  }
}

async function openFolder(id) {
  try {
    await api('/api/videos/' + encodeURIComponent(id) + '/open-folder', { method: 'POST' });
  } catch (e) {
    toast('Không mở được folder: ' + e.message, 'bad');
  }
}

async function rerunMask(id, btn) {
  if (btn) {
    btn.disabled = true;
    if (!btn.dataset.html) btn.dataset.html = btn.innerHTML;
    btn.innerHTML = '<span class="spinner"></span> Đang rerun...';
  }
  try {
    const res = await api('/api/videos/' + encodeURIComponent(id) + '/rerun-mask', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({})
    });
    const check = res.post_burn_check && res.post_burn_check.ok === false ? ' (còn chữ Trung!)' : '';
    toast('Rerun mask xong: ' + (res.mask_mode || 'ok') + check, check ? 'warn' : 'ok');
    await refreshAll(true);
    if ($('detailModal').classList.contains('open')) {
      if (findVideo(id)) openDetails(id);
      else closeModal('detailModal');
    }
  } catch (e) {
    toast('Rerun mask lỗi: ' + e.message, 'bad');
    if (btn) {
      btn.disabled = false;
      if (btn.dataset.html) {
        btn.innerHTML = btn.dataset.html;
        delete btn.dataset.html;
      }
    }
  }
}

function openApproveModal(id) {
  const v = findVideo(id);
  if (!v) {
    toast('Không tìm thấy video để approve.', 'bad');
    return;
  }
  hideReasonPopover();
  state.approveTarget = String(v.video_id || id);
  $('approveSub').innerHTML = (v.stt ? '#' + esc(v.stt) + ' · ' : '') + 'License gate';
  const reasonLine = v.reason_message
    ? '<div class="approve-sub" style="font-family:var(--font)">' + esc(v.reason_message) + '</div>'
    : '';
  $('approveVideoInfo').innerHTML =
    '<div class="approve-title">' + esc(v.title || v.video_id) + '</div>' +
    '<div class="approve-sub">Video ID: ' + esc(v.video_id) + (v.url ? ' · ' + esc(v.url) : '') + '</div>' +
    reasonLine;
  $('approveConfirmCheck').checked = false;
  $('approveNoteInput').value = '';
  const btn = $('approveConfirmBtn');
  if (btn.dataset.html) {
    btn.innerHTML = btn.dataset.html;
    delete btn.dataset.html;
  }
  btn.disabled = true;
  $('approveModal').classList.add('open');
}

async function confirmApprove() {
  const id = state.approveTarget;
  if (!id) return;
  if (!$('approveConfirmCheck').checked) {
    toast('Hãy tick xác nhận "Tôi đã tự xác minh quyền sử dụng/tái bản" trước khi approve.', 'warn');
    return;
  }
  const btn = $('approveConfirmBtn');
  setButtonBusy(btn, true, 'Đang approve...');
  try {
    const result = await api('/api/videos/' + encodeURIComponent(id) + '/approve', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        confirm: true,
        note: $('approveNoteInput').value.trim(),
        run_after: true
      })
    });
    closeModal('approveModal');
    toast('Đã approve, đang chạy lại video', 'ok', 5000);
    if (result.run_id) startRunPolling(result.run_id);
    await refreshAll(false);
  } catch (e) {
    toast('Approve lỗi: ' + e.message, 'bad');
    setButtonBusy(btn, false);
    btn.disabled = !$('approveConfirmCheck').checked;
  }
}

async function retryDownload(id, btn) {
  if (state.activeRun) {
    toast('Đang có batch chạy. Vui lòng chờ hoàn tất.', 'warn');
    return;
  }
  hideReasonPopover();
  if (btn) {
    btn.disabled = true;
    if (!btn.dataset.html) btn.dataset.html = btn.innerHTML;
    btn.innerHTML = '<span class="spinner"></span> Đang thử lại...';
  }
  try {
    const result = await api('/api/videos/' + encodeURIComponent(id) + '/retry', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ force: true })
    });
    toast('Đã reset và bắt đầu thử lại tải video', 'ok', 5000);
    if (result.run_id) startRunPolling(result.run_id);
    await refreshAll(false);
  } catch (e) {
    toast('Thử lại tải lỗi: ' + e.message, 'bad');
    if (btn) {
      btn.disabled = false;
      if (btn.dataset.html) {
        btn.innerHTML = btn.dataset.html;
        delete btn.dataset.html;
      }
    }
  }
}

function hideReasonPopover() {
  const pop = $('reasonPopover');
  if (pop) {
    pop.hidden = true;
    pop.innerHTML = '';
    pop.dataset.videoId = '';
  }
}

function showReasonPopover(anchor, video) {
  const v = video || {};
  const pop = $('reasonPopover');
  if (!pop) return;
  if (!pop.hidden && pop.dataset.videoId === String(v.video_id || '')) {
    hideReasonPopover();
    return;
  }
  const id = String(v.video_id || '');
  const actions = [];
  if (v.can_approve) {
    actions.push('<button type="button" class="btn small primary" data-action="approve" data-id="' + esc(id) + '">' + ico('shield') + 'Approve &amp; Chạy tiếp</button>');
  }
  if (v.can_retry_download) {
    actions.push('<button type="button" class="btn small warn-soft" data-action="retry" data-id="' + esc(id) + '">' + ico('refresh') + 'Thử lại tải</button>');
  }
  const info = statusInfo(v.status, v);
  pop.dataset.videoId = id;
  pop.innerHTML =
    '<div class="reason-head">' + ico('alert') + ' ' + esc(info.label) + '</div>' +
    '<div class="reason-row"><span class="reason-label">reason_code</span><span class="reason-value mono">' + esc(v.reason_code || '—') + '</span></div>' +
    '<div class="reason-row"><span class="reason-label">reason_message</span><span class="reason-value">' + esc(v.reason_message || displayNote(v) || '—') + '</span></div>' +
    '<div class="reason-row"><span class="reason-label">action_hint</span><span class="reason-value mono">' + esc(v.action_hint || '—') + '</span></div>' +
    '<div class="reason-row"><span class="reason-label">Gợi ý xử lý</span><span class="reason-value">' + esc(actionHintLabel(v.action_hint)) + '</span></div>' +
    (actions.length ? '<div class="modal-actions" style="margin-top:10px">' + actions.join('') + '</div>' : '');
  pop.hidden = false;
  const rect = anchor && anchor.getBoundingClientRect ? anchor.getBoundingClientRect() : null;
  const width = pop.offsetWidth || 360;
  const height = pop.offsetHeight || 180;
  let left = rect ? rect.left : Math.max(12, (window.innerWidth - width) / 2);
  left = Math.max(12, Math.min(left, window.innerWidth - width - 12));
  let top = rect ? rect.bottom + 8 : Math.max(12, (window.innerHeight - height) / 2);
  if (top + height > window.innerHeight - 12 && rect) {
    top = Math.max(12, rect.top - height - 8);
  }
  pop.style.left = left + 'px';
  pop.style.top = top + 'px';
}

function openApproveAllModal() {
  const items = (state.approveAllItems || []).filter((v) => !DEMO_EXCLUDED_IDS.has(String(v.video_id)));
  if (!items.length) {
    toast('Không có video nào đang chờ approve.', 'info');
    return;
  }
  state.approveAllItems = items;
  $('approveAllSub').textContent = items.length + ' video đang chờ license approval';
  $('approveAllList').innerHTML = items.map((v) => (
    '<div class="approve-title" style="font-size:12px;font-weight:600">#' + esc(v.stt || '?') + ' · ' + esc(v.title || v.video_id) +
    '<span class="approve-sub" style="display:block">' + esc(v.video_id) + '</span></div>'
  )).join('');
  $('approveAllConfirmCheck').checked = false;
  $('approveAllNoteInput').value = '';
  const btn = $('approveAllConfirmBtn');
  if (btn.dataset.html) {
    btn.innerHTML = btn.dataset.html;
    delete btn.dataset.html;
  }
  btn.disabled = true;
  $('approveAllModal').classList.add('open');
}

async function confirmApproveAll() {
  const items = state.approveAllItems || [];
  if (!items.length) return;
  if (!$('approveAllConfirmCheck').checked) {
    toast('Hãy tick xác nhận quyền sử dụng/tái bản cho tất cả video trước khi approve.', 'warn');
    return;
  }
  const btn = $('approveAllConfirmBtn');
  setButtonBusy(btn, true, 'Đang approve...');
  try {
    const ids = items.map((v) => String(v.video_id));
    const note = $('approveAllNoteInput').value.trim() || 'user requested completion; rights confirmed by user';
    const result = await api('/api/videos/approve-all', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ confirm: true, note: note, run_after: true, ids: ids })
    });
    closeModal('approveAllModal');
    toast('Đã approve ' + (result.approved || ids.length) + ' video, đang chạy batch.', 'ok', 5500);
    if (result.run_id) startRunPolling(result.run_id);
    await refreshAll(false);
  } catch (e) {
    toast('Approve tất cả lỗi: ' + e.message, 'bad');
    setButtonBusy(btn, false);
    btn.disabled = !$('approveAllConfirmCheck').checked;
  }
}

function wmAssetUrl(path) {
  if (!path) return '';
  if (String(path).startsWith('http://') || String(path).startsWith('https://') || String(path).startsWith('/')) return path;
  const name = String(path).split(/[\\/]/).pop();
  return '/api/watermark/asset/' + encodeURIComponent(name);
}

function updateWatermarkPreview() {
  const enabled = $('wmEnabled').checked;
  const type = $('wmType').value;
  const opacity = Number($('wmOpacity').value || 0.75);
  const scale = Number($('wmScale').value || 0.12);
  const margin = Math.max(0, Math.min(45, Number($('wmMargin').value || 3)));
  const position = $('wmPosition').value || 'bottom_right';
  $('wmOpacityVal').textContent = Number(opacity).toFixed(2);
  $('wmScaleVal').textContent = Number(scale).toFixed(2);
  const bg = $('wmPreviewBg');
  const sampleVideo = state.videos.find((v) => hasVideoFile(v));
  bg.src = sampleVideo ? thumbUrl(sampleVideo) : '';
  bg.style.display = sampleVideo ? 'block' : 'none';
  const overlay = $('wmPreviewOverlay');
  overlay.className = 'wm-preview-overlay pos-' + position;
  overlay.style.padding = Math.min(20, margin) + '%';
  overlay.style.opacity = enabled ? String(opacity) : '0.25';
  if (type === 'text') {
    const text = $('wmText').value || 'cn2yt';
    overlay.innerHTML = '<div class="wm-text" style="font-size:' + Math.max(12, Math.round(scale * 190)) + 'px">' + esc(text) + '</div>';
    overlay.firstChild.style.width = 'auto';
  } else {
    let path = $('wmAsset').value || '';
    if ($('wmType').value === 'svg') {
      const svgOpt = Array.from($('wmAsset').options).find((o) => o.value.toLowerCase().endsWith('.svg'));
      if (svgOpt) path = svgOpt.value;
    }
    const url = wmAssetUrl(path);
    overlay.innerHTML = url
      ? '<img src="' + esc(url) + '" style="width:' + Math.max(2, Math.min(100, scale * 100)) + '%" alt="">'
      : '<div class="wm-text" style="font-size:18px">cn2yt</div>';
  }
}

async function loadWatermarkSettings() {
  try {
    const data = await api('/api/watermark');
    state.watermark = data;
    $('wmEnabled').checked = Boolean(data.enabled);
    $('wmType').value = data.type || 'image';
    $('wmPosition').value = data.position || 'bottom_right';
    $('wmOpacity').value = data.opacity !== undefined ? data.opacity : 0.75;
    $('wmScale').value = data.scale !== undefined ? data.scale : 0.12;
    $('wmMargin').value = data.margin_percent !== undefined ? data.margin_percent : 3;
    $('wmStart').value = data.start_seconds !== undefined ? data.start_seconds : 0;
    $('wmEnd').value = data.end_seconds !== null && data.end_seconds !== undefined ? data.end_seconds : '';
    $('wmText').value = data.text || 'cn2yt';
    const select = $('wmAsset');
    select.innerHTML = '';
    const assets = Array.isArray(data.assets) ? data.assets.slice() : [];
    if (data.image_path && !assets.some((a) => a.path === data.image_path)) {
      assets.unshift({ name: String(data.image_path).split('/').pop(), path: data.image_path, url: wmAssetUrl(data.image_path) });
    }
    assets.forEach((asset) => {
      const opt = document.createElement('option');
      opt.value = asset.path;
      opt.textContent = asset.path + ' (' + asset.name + ')';
      opt.dataset.url = asset.url;
      select.appendChild(opt);
    });
    if (data.image_path) select.value = data.image_path;
    updateWatermarkPreview();
  } catch (e) {
    toast('Không tải được cấu hình watermark: ' + e.message, 'bad');
  }
}

async function openWatermarkModal() {
  $('watermarkModal').classList.add('open');
  await loadWatermarkSettings();
}

async function saveWatermarkSettings() {
  const btn = $('wmSaveBtn');
  const payload = {
    enabled: $('wmEnabled').checked,
    type: $('wmType').value,
    image_path: $('wmAsset').value || '',
    position: $('wmPosition').value,
    opacity: Number($('wmOpacity').value),
    scale: Number($('wmScale').value),
    margin_percent: Number($('wmMargin').value),
    start_seconds: Number($('wmStart').value || 0),
    end_seconds: $('wmEnd').value === '' ? null : Number($('wmEnd').value),
    text: $('wmText').value || 'cn2yt'
  };
  setButtonBusy(btn, true, 'Đang lưu...');
  try {
    const data = await api('/api/watermark/settings', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
    });
    state.watermark = data.watermark || payload;
    toast('Đã lưu cấu hình watermark (áp dụng cho video render mới).', 'ok');
    closeModal('watermarkModal');
  } catch (e) {
    toast('Lưu watermark lỗi: ' + e.message, 'bad');
  } finally {
    setButtonBusy(btn, false);
  }
}

async function uploadWatermarkLogo() {
  const input = $('wmFileInput');
  const file = input.files && input.files[0];
  if (!file) { toast('Hãy chọn file logo trước.', 'warn'); return; }
  if (file.size > 3 * 1024 * 1024) { toast('Logo quá 3MB.', 'bad'); return; }
  const reader = new FileReader();
  reader.onload = async () => {
    try {
      const base64 = String(reader.result || '').split(',').pop();
      const data = await api('/api/watermark/upload', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filename: file.name, content_base64: base64 })
      });
      const select = $('wmAsset');
      const opt = document.createElement('option');
      opt.value = data.path; opt.textContent = data.path + ' (' + data.name + ')'; opt.dataset.url = data.url;
      select.appendChild(opt); select.value = data.path;
      $('wmType').value = String(file.name).toLowerCase().endsWith('.svg') ? 'svg' : 'image';
      updateWatermarkPreview();
      toast('Đã upload logo watermark: ' + data.path, 'ok');
    } catch (e) {
      toast('Upload logo lỗi: ' + e.message, 'bad');
    }
  };
  reader.readAsDataURL(file);
}

async function openDataFolder() {
  try {
    const data = await api('/api/app/open-data-folder', { method: 'POST' });
    toast('Đã mở thư mục dữ liệu: ' + (data.path || ''), 'ok');
  } catch (e) {
    toast('Không mở được thư mục dữ liệu: ' + e.message, 'bad');
  }
}

async function shutdownApp() {
  if (!confirm('Tắt CN2YT? Các tác vụ đang chạy có thể bị dừng.')) return;
  try {
    await api('/api/app/shutdown', { method: 'POST' });
    toast('CN2YT đang tắt. Bạn có thể đóng tab này.', 'ok');
  } catch (e) {
    toast('Không tắt được ứng dụng: ' + e.message, 'bad');
  }
}

function bindEvents() {
  $('statusFilter').addEventListener('click', (event) => {
    const target = event.target.closest('.seg-btn');
    if (!target) return;
    document.querySelectorAll('#statusFilter .seg-btn').forEach((b) => b.classList.remove('active'));
    target.classList.add('active');
    state.status = target.dataset.status || 'all';
    loadVideos({ silent: false });
  });

  let searchTimer = null;
  $('searchInput').addEventListener('input', () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.q = $('searchInput').value.trim();
      loadVideos({ silent: false });
    }, 260);
  });

  $('sortSelect').addEventListener('change', (event) => {
    state.sort = event.target.value;
    loadVideos({ silent: false });
  });

  $('viewToggle').addEventListener('click', (event) => {
    const btn = event.target.closest('.view-btn');
    if (!btn) return;
    state.view = btn.dataset.view === 'grid' ? 'grid' : 'table';
    try { localStorage.setItem('cn2yt-view', state.view); } catch (e) {}
    applyViewVisibility();
  });

  $('refreshBtn').addEventListener('click', () => refreshAll(true));
  $('retryBtn').addEventListener('click', () => refreshAll(true));
  $('themeBtn').addEventListener('click', () => {
    const current = document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark';
    applyTheme(current === 'dark' ? 'light' : 'dark');
  });

  $('parseBtn').addEventListener('click', parseInput);
  $('enqueueRunBtn').addEventListener('click', () => enqueue(true));
  $('enqueueOnlyBtn').addEventListener('click', () => enqueue(false));
  $('quickRunBtn').addEventListener('click', runQuickUrl);
  $('quickUrl').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      runQuickUrl();
    }
  });
  $('pasteInput').addEventListener('input', updatePasteCount);

  $('chooseFileBtn').addEventListener('click', () => $('fileInput').click());
  $('fileInput').addEventListener('change', async (event) => {
    const file = event.target.files && event.target.files[0];
    await loadDroppedFile(file);
    event.target.value = '';
  });

  const dropzone = $('dropzone');
  let dragDepth = 0;
  dropzone.addEventListener('dragenter', (event) => {
    event.preventDefault();
    dragDepth += 1;
    dropzone.classList.add('dragging');
  });
  dropzone.addEventListener('dragover', (event) => {
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
    dropzone.classList.add('dragging');
  });
  dropzone.addEventListener('dragleave', (event) => {
    event.preventDefault();
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) dropzone.classList.remove('dragging');
  });
  dropzone.addEventListener('drop', async (event) => {
    event.preventDefault();
    dragDepth = 0;
    dropzone.classList.remove('dragging');
    const files = event.dataTransfer && event.dataTransfer.files;
    if (files && files.length) {
      await loadDroppedFile(files[0]);
      return;
    }
    const text = event.dataTransfer ? event.dataTransfer.getData('text/plain') : '';
    if (text) {
      const area = $('pasteInput');
      const current = area.value.replace(/\s+$/, '');
      area.value = current ? current + '\n' + text : text;
      updatePasteCount();
      resetPreview();
      toast('Đã nạp nội dung kéo thả.', 'ok');
    }
  });
  window.addEventListener('dragover', (event) => {
    if (event.dataTransfer && Array.from(event.dataTransfer.types || []).includes('Files')) event.preventDefault();
  });
  window.addEventListener('drop', (event) => {
    if (!event.target.closest || !event.target.closest('#dropzone')) event.preventDefault();
  });

  $('playerPrevBtn').addEventListener('click', () => stepPlayer(-1));
  $('playerNextBtn').addEventListener('click', () => stepPlayer(1));
  $('approveConfirmCheck').addEventListener('change', (event) => {
    $('approveConfirmBtn').disabled = !event.target.checked;
  });
  $('approveConfirmBtn').addEventListener('click', confirmApprove);
  $('approveAllBtn').addEventListener('click', openApproveAllModal);
  $('approveAllConfirmCheck').addEventListener('change', (event) => {
    $('approveAllConfirmBtn').disabled = !event.target.checked;
  });
  $('approveAllConfirmBtn').addEventListener('click', confirmApproveAll);
  $('watermarkBtn').addEventListener('click', openWatermarkModal);
  if ($('dataFolderBtn')) $('dataFolderBtn').addEventListener('click', openDataFolder);
  if ($('shutdownBtn')) $('shutdownBtn').addEventListener('click', shutdownApp);
  $('wmUploadBtn').addEventListener('click', () => $('wmFileInput').click());
  $('wmFileInput').addEventListener('change', uploadWatermarkLogo);
  $('wmSaveBtn').addEventListener('click', saveWatermarkSettings);
  ['wmEnabled','wmType','wmAsset','wmText','wmPosition','wmOpacity','wmScale','wmMargin','wmStart','wmEnd'].forEach((id) => {
    const el = $(id);
    if (el) { el.addEventListener('input', updateWatermarkPreview); el.addEventListener('change', updateWatermarkPreview); }
  });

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
      hideReasonPopover();
      document.querySelectorAll('.modal-backdrop.open').forEach((el) => closeModal(el.id));
    }
  });
  window.addEventListener('resize', hideReasonPopover);
  window.addEventListener('scroll', hideReasonPopover, true);

  document.addEventListener('click', (event) => {
    const pop = $('reasonPopover');
    const actionEl = event.target.closest('[data-action]');
    const action = actionEl ? actionEl.dataset.action : '';
    if (pop && !pop.hidden && action !== 'reason' && !event.target.closest('#reasonPopover')) {
      hideReasonPopover();
    }
    if (!actionEl) return;
    const id = actionEl.dataset.id || '';
    if (action === 'reason') {
      event.preventDefault();
      event.stopPropagation();
      showReasonPopover(actionEl, findVideo(id));
      return;
    }
    hideReasonPopover();
    if (action === 'play') openPlayer(id);
    else if (action === 'details') openDetails(id);
    else if (action === 'folder') openFolder(id);
    else if (action === 'copy') copyId(id);
    else if (action === 'rerun') rerunMask(id, actionEl);
    else if (action === 'approve') openApproveModal(id);
    else if (action === 'retry') {
      if (id) retryDownload(id, actionEl);
      else refreshAll(true);
    } else if (action === 'refreshAll') refreshAll(true);
  });
}

function init() {
  initTheme();
  try {
    const savedView = localStorage.getItem('cn2yt-view');
    if (savedView === 'grid') state.view = 'grid';
  } catch (e) {}
  applyViewVisibility();
  updatePasteCount();
  renderSkeleton();
  bindEvents();
  refreshAll(false);
  setInterval(() => {
    if (!state.activeRun && !document.hidden && !state.loading) refreshAll(false);
  }, Math.max(2000, REFRESH_MS));
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}
