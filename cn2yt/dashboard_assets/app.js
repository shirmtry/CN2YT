const REFRESH_MS = __REFRESH_MS__;
const MAX_PASTE_CHARS = 200000;
const DEMO_EXCLUDED_IDS = new Set(['7714996039913160441', 'dQw4w9WgXcQ', 'NGpPTQlztBo']);

const ICONS = {
  play: '<svg class="icon" viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"></path></svg>',
  copy: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="12" height="12" rx="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>',
  info: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="16" x2="12" y2="12"></line><line x1="12" y1="8" x2="12.01" y2="8"></line></svg>',
  folder: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"></path></svg>',
  mic: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 1a3 3 0 0 0-3 3v8a3 3 0 0 0 6 0V4a3 3 0 0 0-3-3z"></path><path d="M19 10v2a7 7 0 0 1-14 0v-2"></path><line x1="12" y1="19" x2="12" y2="23"></line><line x1="8" y1="23" x2="16" y2="23"></line></svg>',
  globe: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"></circle><line x1="2" y1="12" x2="22" y2="12"></line><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"></path></svg>',
  check: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"></polyline></svg>',
  alert: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="8" x2="12" y2="12"></line><line x1="12" y1="16" x2="12.01" y2="16"></line></svg>',
  sun: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"></circle><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41"></path></svg>',
  moon: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"></path></svg>',
  film: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="2" width="20" height="20" rx="2.18"></rect><line x1="7" y1="2" x2="7" y2="22"></line><line x1="17" y1="2" x2="17" y2="22"></line><line x1="2" y1="12" x2="22" y2="12"></line><line x1="2" y1="7" x2="7" y2="7"></line><line x1="2" y1="17" x2="7" y2="17"></line><line x1="17" y1="17" x2="22" y2="17"></line><line x1="17" y1="7" x2="22" y2="7"></line></svg>',
  shield: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"></path></svg>'
};

const state = {
  videos: [],
  stats: {},
  status: 'all',
  q: '',
  sort: 'stt',
  view: 'table',
  activeRun: null,
  runTimer: null,
  loading: false,
  firstLoad: true,
  enqueueBusy: false,
  parseSeq: 0,
  lastParse: null,
  playerId: null,
  approveTarget: null,
  approveAllItems: [],
  actionCache: {},
  lastErrorMessage: ''
};

const $ = (id) => document.getElementById(id);
const ico = (name) => ICONS[name] || '';

const esc = (value) => String(value === null || value === undefined ? '' : value)
  .replace(/&/g, '&amp;')
  .replace(/</g, '&lt;')
  .replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;')
  .replace(/'/g, '&#39;');

function fmtDur(seconds, text) {
  if (text) return text;
  const n = Number(seconds || 0);
  if (!Number.isFinite(n) || n <= 0) return '—';
  const total = Math.round(n);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return h + ':' + String(m).padStart(2, '0') + ':' + String(s).padStart(2, '0');
  return String(m).padStart(2, '0') + ':' + String(s).padStart(2, '0');
}

function shortText(value, limit) {
  const text = String(value || '').replace(/\s+/g, ' ').trim();
  const max = limit || 38;
  if (text.length <= max) return text;
  return text.slice(0, Math.max(1, max - 1)).trimEnd() + '…';
}

function actionHintLabel(hint) {
  const map = {
    approve: 'Approve & Chạy tiếp (sau khi xác minh quyền sử dụng)',
    configure_cookie: 'Cấu hình cookie Douyin (douyin.cookies_from_browser / douyin.cookies_file) rồi thử lại',
    check_url: 'Kiểm tra lại link/ID video',
    retry_later: 'Thử lại sau',
    rerun: 'Rerun xử lý video'
  };
  const key = String(hint || '').toLowerCase();
  return map[key] || hint || '—';
}

function statusInfo(status, video) {
  const v = video || {};
  const raw = String(status || 'unknown').toLowerCase();
  const code = String(v.reason_code || '').toLowerCase();
  const extraBadges = {
    blocked_cookie_decrypt_failed: { kind: 'blocked', label: 'Blocked · Cookie DPAPI lỗi' },
    blocked_douyin_rate_limited: { kind: 'blocked', label: 'Blocked · Rate limit' },
    blocked_douyin_access_challenge: { kind: 'blocked', label: 'Blocked · Cần xác minh truy cập' },
    blocked_region_restricted: { kind: 'blocked', label: 'Blocked · Giới hạn vùng' },
    blocked_douyin_private: { kind: 'blocked', label: 'Blocked · Video riêng tư' },
    download_timeout: { kind: 'failed', label: 'Failed · Timeout tải' },
    download_network_error: { kind: 'failed', label: 'Failed · Lỗi mạng' },
    download_http_error: { kind: 'failed', label: 'Failed · Lỗi HTTP' },
    download_media_url_missing: { kind: 'failed', label: 'Failed · Thiếu URL media' },
    download_media_invalid: { kind: 'failed', label: 'Failed · Media không hợp lệ' },
    extractor_bug: { kind: 'failed', label: 'Failed · Lỗi extractor' },
    failed_processing: { kind: 'failed', label: 'Failed · Xử lý lỗi' },
    upload_failed: { kind: 'failed', label: 'Failed · Upload lỗi' }
  };
  if (code && extraBadges[code]) return extraBadges[code];
  if (raw === 'ready') return { kind: 'ready', label: 'Ready' };
  if (raw === 'uploaded') return { kind: 'ready', label: 'Uploaded' };
  if (raw.startsWith('ready')) return { kind: 'ready', label: raw };
  if (raw.includes('partial')) return { kind: 'partial', label: 'Partial' };
  if (raw.startsWith('blocked_license') || code === 'blocked_license') {
    return { kind: 'blocked', label: 'Blocked · Chưa approve' };
  }
  if (raw.startsWith('blocked') || code.startsWith('blocked_')) {
    if (code === 'blocked_datacenter_ip') return { kind: 'blocked', label: 'Blocked · Douyin chặn IP / cần cookie' };
    if (code === 'blocked_cookies_needed') return { kind: 'blocked', label: 'Blocked · Cần cookie Douyin' };
    if (code === 'blocked_douyin_not_found') return { kind: 'blocked', label: 'Blocked · Không tìm thấy video' };
    if (code === 'blocked_douyin_all_strategies_failed' || raw.startsWith('blocked_douyin')) {
      return { kind: 'blocked', label: 'Blocked · Douyin chặn tải' };
    }
    if (v.reason_message) return { kind: 'blocked', label: 'Blocked · ' + shortText(v.reason_message, 34) };
    return { kind: 'blocked', label: 'Blocked · Cần xử lý' };
  }
  if (raw === 'failed_dubbing' || code === 'failed_dubbing') {
    return { kind: 'failed', label: 'Failed dubbing' };
  }
  if (raw.includes('failed') || raw === 'error') {
    if (v.reason_message) return { kind: 'failed', label: 'Failed · ' + shortText(v.reason_message, 30) };
    return { kind: 'failed', label: 'Failed' };
  }
  if (['processing', 'queued', 'discovered', 'downloaded', 'edited', 'pending', 'new'].includes(raw) || raw.includes('processing')) {
    return { kind: 'processing', label: raw === 'processing' ? 'Đang xử lý' : raw };
  }
  if (raw === 'skipped') return { kind: 'skipped', label: 'Skipped' };
  if (!raw || raw === 'unknown') return { kind: 'skipped', label: 'Unknown' };
  return { kind: 'skipped', label: raw };
}

function statusBadge(status, video) {
  const v = video || {};
  const info = statusInfo(status, v);
  const hasReason = Boolean(v.reason_code || v.reason_message || v.can_approve || v.can_retry_download);
  const titleParts = [];
  if (v.reason_code) titleParts.push(v.reason_code);
  if (v.reason_message) titleParts.push(v.reason_message);
  if (v.action_hint) titleParts.push('Gợi ý: ' + actionHintLabel(v.action_hint));
  const title = titleParts.join(' · ') || info.label;
  const cls = 'status-badge ' + info.kind + (hasReason ? ' reason-badge' : '');
  const inner = '<span class="status-dot"></span>' + esc(info.label);
  if (hasReason) {
    return '<button type="button" class="' + cls + '" data-action="reason" data-id="' + esc(v.video_id || '') + '" title="' + esc(title) + '">' + inner + '</button>';
  }
  return '<span class="' + cls + '" title="' + esc(title) + '">' + inner + '</span>';
}

function sourceLabel(source) {
  const map = { url: 'URL', modal_id: 'modal_id', raw_id: 'raw_id', table_row: 'table_row' };
  return map[String(source || '').toLowerCase()] || String(source || 'url');
}

function genderLabel(gender) {
  const g = String(gender || '').toLowerCase();
  if (g === 'male') return 'Nam';
  if (g === 'female') return 'Nữ';
  return '';
}

function voiceLabel(v) {
  const parts = [];
  const gender = genderLabel(v.source_gender);
  if (gender) parts.push(gender);
  const voice = v.voice_used || v.voice || '';
  if (voice) parts.push(voice);
  return parts.join(' · ');
}

function providerLabel(v) {
  return String(v.translation_provider || v.provider || '');
}

function notesFor(v) {
  const items = Array.isArray(v.notes) ? v.notes.filter(Boolean) : [];
  if (items.length) return items;
  if (v.reason) return [v.reason];
  return [];
}

function warningsFor(v) {
  const items = Array.isArray(v.warnings) ? v.warnings.filter(Boolean) : [];
  const notes = notesFor(v);
  return items.filter((item) => {
    if (notes.includes(item)) return false;
    const probe = String(item).slice(0, 60);
    return !notes.some((note) => String(note).includes(probe));
  });
}

function displayNote(v) {
  if (v.reason_message) return String(v.reason_message);
  const notes = notesFor(v);
  return notes.join(' · ');
}

function actionHintText(v) {
  const hint = String(v.action_hint || '').toLowerCase();
  const code = String(v.reason_code || '').toLowerCase();
  const cookieKnown = state.stats && typeof state.stats.douyin_cookie_configured === 'boolean';
  const cookieSource = state.stats && state.stats.douyin_cookie_source ? String(state.stats.douyin_cookie_source) : '';
  const cookieText = cookieKnown
    ? ' Cookie Douyin hiện tại: ' + (state.stats.douyin_cookie_configured
      ? 'đã cấu hình' + (cookieSource && cookieSource !== 'none' ? ' (' + cookieSource + ')' : '')
      : 'chưa cấu hình') + '.'
    : '';
  if (v.can_approve || hint === 'approve' || code === 'blocked_license') {
    return 'Video đang bị license gate chặn. Dùng nút Approve & Chạy tiếp sau khi tự xác minh quyền sử dụng.';
  }
  if (v.can_retry_download) {
    if (code === 'blocked_datacenter_ip') {
      return 'Douyin chặn IP datacenter: hãy thử mạng nhà hoặc cấu hình cookie trình duyệt (douyin.cookies_from_browser / douyin.cookies_file) rồi bấm Thử lại tải.' + cookieText;
    }
    if (code === 'blocked_cookies_needed') {
      return 'Cần cookie Douyin hợp lệ: export cookies.txt và đặt douyin.cookies_file (hoặc cấu hình douyin.cookies_from_browser) rồi bấm Thử lại tải.' + cookieText;
    }
    if (code === 'blocked_douyin_not_found') {
      return 'Không tìm thấy video Douyin — kiểm tra lại link/ID trước khi bấm Thử lại tải.';
    }
    if (code === 'blocked_cookie_decrypt_failed') {
      return 'Cookie trình duyệt không giải mã được (DPAPI/App-Bound Encryption). Hãy export cookies.txt và đặt douyin.cookies_file, không silently đổi browser profile.' + cookieText;
    }
    if (code === 'blocked_douyin_rate_limited') {
      return 'Douyin/YouTube đang giới hạn tần suất (429/rate limit). Hãy chờ theo retry-after rồi thử lại; không rotate IP/proxy để né giới hạn.';
    }
    if (code === 'blocked_douyin_access_challenge') {
      return 'Nguồn yêu cầu xác minh truy cập (captcha/security challenge). Không bypass; dùng phiên/mạng hợp lệ rồi thử lại.';
    }
    if (code === 'blocked_region_restricted') {
      return 'Video bị giới hạn theo vùng/khu vực.';
    }
    if (code === 'blocked_douyin_private') {
      return 'Video ở chế độ riêng tư hoặc bị hạn chế truy cập; cần quyền truy cập hợp lệ.';
    }
    if (code === 'download_timeout' || code === 'download_network_error' || code === 'download_http_error') {
      return 'Lỗi tải tạm thời (' + code + '). Kiểm tra mạng rồi bấm Thử lại tải.';
    }
    if (code === 'download_media_url_missing' || code === 'download_media_invalid' || code === 'extractor_bug') {
      return 'Extractor/media lỗi (' + code + '). Xem download_diagnostics.json rồi bấm Thử lại tải; không tự coi là lỗi license.';
    }
    if (hint === 'configure_cookie') {
      return 'Cần cookie hợp lệ (douyin.cookies_from_browser hoặc douyin.cookies_file) rồi bấm Thử lại tải.' + cookieText;
    }
    return 'Có thể thử lại tải sau khi kiểm tra mạng/cookie.' + cookieText;
  }
  return '';
}

function thumbUrl(v) {
  const base = v.thumbnail_url || ('/media/' + encodeURIComponent(v.video_id) + '/thumbnail.jpg');
  const stamp = encodeURIComponent(v.updated_at || v.created_at || '1');
  return base + (base.includes('?') ? '&' : '?') + 'v=' + stamp;
}

function hasVideoFile(v) {
  return Boolean(v.has_file !== undefined ? v.has_file : v.has_video);
}

function thumbMarkup(v, context) {
  const playable = hasVideoFile(v);
  const dur = fmtDur(v.duration_s !== undefined ? v.duration_s : v.duration, v.duration_text);
  const stt = v.stt ? '#' + v.stt : 'VIDEO';
  const img = playable ? '<img class="thumb-img" loading="lazy" src="' + esc(thumbUrl(v)) + '" alt="" onerror="this.classList.add(\'is-broken\')">' : '';
  const noFile = playable ? '' : '<span class="thumb-no-file">Chưa có file video</span>';
  const cls = context === 'card' ? 'card-thumb' : 'thumb-btn';
  const title = playable ? 'Xem video' : (notesFor(v)[0] || 'Chưa có file video');
  return '<button type="button" class="' + cls + '" data-action="play" data-id="' + esc(v.video_id) + '" ' + (playable ? '' : 'disabled ') + 'title="' + esc(title) + '">' +
    img +
    '<span class="thumb-placeholder">' + ico('film') + '</span>' +
    '<span class="thumb-stt">' + esc(stt) + '</span>' +
    (dur !== '—' ? '<span class="thumb-duration">' + esc(dur) + '</span>' : '') +
    (playable ? '<span class="thumb-play">' + ico('play') + '</span>' : '') +
    noFile +
    '</button>';
}

function idRow(v) {
  return '<div class="video-id-row">' +
    '<span class="video-id-text" title="' + esc(v.video_id) + '">' + esc(v.video_id) + '</span>' +
    '<button type="button" class="copy-btn" data-action="copy" data-id="' + esc(v.video_id) + '" title="Copy video ID" aria-label="Copy video ID">' + ico('copy') + '</button>' +
    '</div>';
}

function badgeRow(v, includeStatus) {
  const parts = [];
  if (includeStatus !== false) parts.push(statusBadge(v.status, v));
  const voice = voiceLabel(v);
  if (voice) parts.push('<span class="chip voice" title="Giọng đọc">' + ico('mic') + esc(voice) + '</span>');
  const provider = providerLabel(v);
  if (provider) parts.push('<span class="chip provider" title="Provider dịch">' + ico('globe') + esc(provider) + '</span>');
  if (v.mask_fixed) parts.push('<span class="chip mask-fixed" title="Đã fix mask">' + ico('shield') + 'Mask fixed</span>');
  return '<div class="badge-row">' + parts.join('') + '</div>';
}

function noteCell(v) {
  const notes = notesFor(v);
  const primary = displayNote(v);
  const full = [primary, ...notes.filter((n) => n !== primary)].filter(Boolean).join(' · ') || '—';
  const hint = actionHintText(v);
  const tags = [];
  if (v.mask_fixed) tags.push('<span class="mini-tag ok">' + ico('check') + 'Mask fixed</span>');
  if (statusInfo(v.status, v).kind === 'partial') tags.push('<span class="mini-tag warn">' + ico('alert') + 'Partial</span>');
  if (v.mask_mode) tags.push('<span class="mini-tag">' + esc(v.mask_mode) + '</span>');
  if (v.can_approve) tags.push('<span class="mini-tag warn">Cần approve</span>');
  if (v.can_retry_download) tags.push('<span class="mini-tag warn">Cần thử lại tải</span>');
  return '<div class="note-text" title="' + esc(full) + '">' + esc(primary || '—') + '</div>' +
    (hint ? '<div class="action-hint ' + (v.can_retry_download ? 'warn' : '') + '" title="' + esc(hint) + '">' + esc(hint) + '</div>' : '') +
    (tags.length ? '<div class="note-tags">' + tags.join('') + '</div>' : '');
}

function actionButtons(v) {
  const playable = hasVideoFile(v);
  const reason = displayNote(v) || notesFor(v)[0] || 'Chưa có file video';
  const parts = [];
  if (v.can_approve) {
    parts.push('<button type="button" class="btn small primary" data-action="approve" data-id="' + esc(v.video_id) + '" title="Xác nhận quyền sử dụng và chạy lại video">' + ico('shield') + 'Approve &amp; Chạy tiếp</button>');
  }
  if (v.can_retry_download) {
    parts.push('<button type="button" class="btn small warn-soft" data-action="retry" data-id="' + esc(v.video_id) + '" title="' + esc(actionHintText(v) || 'Thử lại tải') + '">' + ico('refresh') + 'Thử lại tải</button>');
  }
  parts.push('<button type="button" class="btn small primary-soft" data-action="play" data-id="' + esc(v.video_id) + '" ' + (playable ? '' : 'disabled ') + 'title="' + esc(playable ? 'Xem video' : reason) + '">' + ico('play') + 'Play</button>');
  parts.push('<button type="button" class="btn small" data-action="details" data-id="' + esc(v.video_id) + '" title="Chi tiết video">' + ico('info') + 'Chi tiết</button>');
  parts.push('<button type="button" class="btn small" data-action="folder" data-id="' + esc(v.video_id) + '" title="Mở thư mục final" aria-label="Mở thư mục">' + ico('folder') + '</button>');
  return '<div class="action-group">' + parts.join('') + '</div>';
}

function emptyStateMarkup(filtered) {
  if (filtered) {
    return '<div class="empty-state">' +
      '<div class="empty-icon">' + ico('info') + '</div>' +
      '<h3>Không có video khớp bộ lọc</h3>' +
      '<p>Thử đổi từ khóa tìm kiếm hoặc chọn trạng thái khác.</p>' +
      '</div>';
  }
  return '<div class="empty-state">' +
    '<div class="empty-icon">' + ico('film') + '</div>' +
    '<h3>Chưa có video nào</h3>' +
    '<p>Chưa có video nào. Dán link Douyin ở trên hoặc kéo thả file .txt để bắt đầu.</p>' +
    '</div>';
}

function renderSkeleton() {
  const rows = [];
  for (let i = 0; i < 5; i += 1) {
    rows.push('<tr class="skeleton-row"><td><div class="skeleton skeleton-thumb"></div></td>' +
      '<td><div class="skeleton skeleton-line w70"></div><div class="skeleton skeleton-line w45"></div><div class="skeleton skeleton-pill"></div></td>' +
      '<td><div class="skeleton skeleton-line" style="width:54px"></div></td>' +
      '<td><div class="skeleton skeleton-pill"></div></td>' +
      '<td><div class="skeleton skeleton-line"></div><div class="skeleton skeleton-line w70"></div></td>' +
      '<td><div class="skeleton skeleton-pill"></div></td></tr>');
  }
  const tbody = $('videoTableBody');
  if (tbody) tbody.innerHTML = rows.join('');
  const grid = $('gridView');
  if (grid) {
    grid.innerHTML = Array.from({ length: 6 }, () => '<div class="skeleton-card"><div class="skeleton skeleton-card-thumb"></div><div class="skeleton-card-body"><div class="skeleton skeleton-line w70"></div><div class="skeleton skeleton-line w45"></div><div class="skeleton skeleton-pill"></div></div></div>').join('');
  }
  $('resultInfo').textContent = 'Đang tải danh sách video...';
}

function renderEmpty(filtered) {
  const html = emptyStateMarkup(filtered);
  const tbody = $('videoTableBody');
  if (tbody) tbody.innerHTML = '<tr><td colspan="6" style="padding:0;border:0">' + html + '</td></tr>';
  const grid = $('gridView');
  if (grid) grid.innerHTML = html;
}

function renderVideos() {
  const vids = state.videos;
  const filtered = Boolean(state.q || state.status !== 'all');
  $('resultInfo').textContent = vids.length + ' video' + (filtered ? ' khớp bộ lọc' : '');
  const approvable = vids.filter((v) => v.can_approve && !v.license_override && !DEMO_EXCLUDED_IDS.has(String(v.video_id)));
  state.approveAllItems = approvable;
  const approveAllBtn = $('approveAllBtn');
  if (approveAllBtn) {
    approveAllBtn.hidden = approvable.length === 0;
    approveAllBtn.textContent = approvable.length > 1 ? ('Approve all waiting (' + approvable.length + ')') : 'Approve all waiting';
  }
  if (!vids.length) {
    renderEmpty(filtered);
    return;
  }
  const rows = vids.map((v) => {
    const title = v.title || v.video_id;
    const dur = fmtDur(v.duration_s !== undefined ? v.duration_s : v.duration, v.duration_text);
    return '<tr data-video-id="' + esc(v.video_id) + '">' +
      '<td class="col-thumb">' + thumbMarkup(v, 'table') + '</td>' +
      '<td><div class="video-main"><div class="video-title" title="' + esc(title) + '">' + esc(title) + '</div>' + idRow(v) + badgeRow(v, false) + '</div></td>' +
      '<td class="col-duration"><span class="duration-text">' + esc(dur) + '</span></td>' +
      '<td class="col-status">' + statusBadge(v.status, v) + '</td>' +
      '<td class="note-cell">' + noteCell(v) + '</td>' +
      '<td class="col-actions">' + actionButtons(v) + '</td>' +
      '</tr>';
  }).join('');
  $('videoTableBody').innerHTML = rows;
  const cards = vids.map((v) => {
    const title = v.title || v.video_id;
    const dur = fmtDur(v.duration_s !== undefined ? v.duration_s : v.duration, v.duration_text);
    const noteText = displayNote(v);
    const hint = actionHintText(v);
    return '<article class="video-card" data-video-id="' + esc(v.video_id) + '">' +
      thumbMarkup(v, 'card') +
      '<div class="card-body">' +
      '<div class="card-title" title="' + esc(title) + '">' + esc(title) + '</div>' +
      idRow(v) +
      badgeRow(v) +
      '<div class="card-meta-row"><span class="duration-text">' + esc(dur) + '</span>' + (v.mask_fixed ? '<span class="chip mask-fixed">' + ico('shield') + 'Mask fixed</span>' : '') + '</div>' +
      '<div class="card-note" title="' + esc(noteText || '—') + '">' + esc(noteText || '—') + '</div>' +
      (hint ? '<div class="action-hint ' + (v.can_retry_download ? 'warn' : '') + '" title="' + esc(hint) + '">' + esc(hint) + '</div>' : '') +
      actionButtons(v) +
      '</div></article>';
  }).join('');
  $('gridView').innerHTML = cards;
  applyViewVisibility();
}

function applyViewVisibility() {
  const isGrid = state.view === 'grid';
  $('tableView').hidden = isGrid;
  $('gridView').hidden = !isGrid;
  document.querySelectorAll('#viewToggle .view-btn').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.view === state.view);
  });
}

function renderLoadError(message) {
  $('resultInfo').textContent = 'Không tải được danh sách video';
  const approveAllBtn = $('approveAllBtn');
  if (approveAllBtn) approveAllBtn.hidden = true;
  const html = '<div class="empty-state"><div class="empty-icon" style="background:var(--bad-soft);color:var(--bad-text)">' + ico('alert') + '</div>' +
    '<h3>Không tải được dữ liệu</h3><p>' + esc(message || 'Lỗi kết nối API.') + '</p>' +
    '<button type="button" class="btn primary-soft" data-action="refreshAll">Thử lại</button></div>';
  const tbody = $('videoTableBody');
  if (tbody) tbody.innerHTML = '<tr><td colspan="6" style="padding:0;border:0">' + html + '</td></tr>';
  const grid = $('gridView');
  if (grid) grid.innerHTML = html;
}

function setServerStatus(ok, text) {
  const el = $('serverStatus');
  el.classList.toggle('offline', !ok);
  el.classList.toggle('online', ok);
  $('serverText').textContent = text || (ok ? 'Online' : 'Offline');
}

function setErrorBanner(message) {
  const banner = $('errorBanner');
  if (message) {
    $('errorText').textContent = message;
    banner.hidden = false;
  } else {
    banner.hidden = true;
  }
}

function toast(message, kind, timeout) {
  const container = $('toast');
  const el = document.createElement('div');
  el.className = 'toast-item ' + (kind || 'info');
  const iconName = kind === 'ok' ? 'check' : (kind === 'bad' || kind === 'warn' ? 'alert' : 'info');
  el.innerHTML = ico(iconName) + '<span></span>';
  el.lastChild.textContent = String(message || '');
  container.appendChild(el);
  setTimeout(() => { el.remove(); }, timeout || 4200);
}

async function api(url, options) {
  const res = await fetch(url, options || {});
  let data = null;
  try { data = await res.json(); } catch (e) { data = null; }
  if (!res.ok) {
    const detail = data && (data.detail || data.error) ? (data.detail || data.error) : 'HTTP ' + res.status;
    throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
  }
  return data;
}
