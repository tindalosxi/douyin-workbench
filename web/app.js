/* 工作台 - single page client, no build step */
const S = { specs: [], tabs: [], state: {}, llm: {}, executor: null, tab: '全部功能', q: '', current: null };

let dashTopicRequest = 0;
let dashTopicOffset = 0;
let dashTopicOptionsRequest = 0;
const dashUsesFavorites = () => location.hash === '#dashboard-section/favorites';

async function initDashTopics() {
  const selectedProfile = $('#dashProfileSel').value;
  const selectedScope = $('#dashScopeSel').value;
  bindDashRecommend();
  const recommendation = loadDashRecommendations();
  const request = ++dashTopicOptionsRequest;
  await Promise.all([
    recommendation,
    dashUsesFavorites() ? null : renderDashReadScope(),
    Promise.all([api('/api/profiles'), api('/api/products')]).then(([profiles, products]) => {
      if (request !== dashTopicOptionsRequest) return;
      const sel = $('#dashProfileSel');
      const rows = (profiles.rows || []).slice().sort((a, b) =>
        String(b.updated_at || '').localeCompare(String(a.updated_at || '')) || Number(b.id) - Number(a.id));
      sel.innerHTML = rows.length
        ? rows.map(row => '<option value="' + Number(row.id) + '">' + esc(row.name || '未命名资料') + '</option>').join('')
        : '<option value="0">还没有运营资料</option>';
      if (rows.some(row => String(row.id) === selectedProfile)) sel.value = selectedProfile;
      const psel = $('#dashScopeSel');
      psel.innerHTML = '<option value="all">全部已保存产品</option>' +
        (products.rows || []).map(row => '<option value="' + Number(row.id) + '">仅「' + esc(row.name) + '」</option>').join('') +
        '<option value="none">只围绕账号</option>';
      if ([...psel.options].some(option => option.value === selectedScope)) psel.value = selectedScope;
      else psel.value = 'none';
      if ((Number(selectedProfile) && sel.value !== selectedProfile) || psel.value !== selectedScope) {
        return loadDashRecommendations({reset: true});
      }
    }).catch(() => {
      if (request === dashTopicOptionsRequest) $('#dashProfileSel').innerHTML = '<option value="0">使用当前账号</option>';
    }),
  ]);
}

async function loadDashRecommendations({ advance = false, reset = false } = {}) {
  const request = ++dashTopicRequest;
  const favorites = dashUsesFavorites();
  const box = $('#dashTopics');
  const meta = $('#dashTopicsMeta');
  const prior = [...box.querySelectorAll('[data-topic-detail]')].map(button => Number(button.dataset.topicDetail));
  const step = favorites && prior.length <= DASH_VISIBLE ? 1 : DASH_VISIBLE;
  const offset = reset ? 0 : dashTopicOffset + (advance ? step : 0);
  const skeleton = prior.length ? null : setTimeout(() => {
    if (request === dashTopicRequest && !box.children.length) {
      box.innerHTML = '<div class="dash-topic-placeholder" aria-hidden="true"></div>'.repeat(4);
    }
  }, 150);
  meta.textContent = advance ? '正在刷新推荐选题…' : '';
  box.setAttribute('aria-busy', 'true');
  const params = new URLSearchParams({limit: 36, profile_id: $('#dashProfileSel').value || 0,
    product_scope: $('#dashScopeSel').value || 'none', need: $('#dashNeed').value.trim(), offset});
  try {
    const route = favorites ? WORKSPACE_API + '/topic-library/recommend' : '/api/topics/recommend';
    const result = await api(route + '?' + params);
    if (request !== dashTopicRequest || favorites !== dashUsesFavorites()) return;
    if (!result.ok) throw Error(result.error || '推荐读取失败');
    dashTopicOffset = offset;
    renderTendencyBar(result.direction || null);
    if (favorites) {
      const scope = '已读取 ' + (result.sample || 0) + ' 条收藏范围内的作品';
      $('#dashScopeLine').textContent = scope;
      $('#dashReadBody').textContent = scope + '，包含收藏的作品、整批收藏和关注创作者的已入库作品。';
    }
    const rows = (result.topics || []).map(topic => ({...topic, source: favorites ? '收藏素材推荐' : '当前资料推荐'}));
    renderTopicCards('#dashTopics', rows, result.message || '暂时没有匹配的选题。');
    collapseDashTopics();
    $('#dashSavedDesc').textContent = rows.length
      ? '本次推荐 ' + rows.length + ' 条，可在选题详情中保存到选题库。'
      : '暂无匹配选题，可以调整推荐条件后刷新。';
    const previousIds = new Set(prior);
    const added = rows.filter(row => !previousIds.has(Number(row.id))).length;
    const reordered = prior.some((id, index) => id !== Number(rows[index]?.id));
    meta.textContent = advance && rows.length ? (added ? '已刷新 · 换入 ' + added + ' 条选题'
      : reordered ? '已刷新 · 已调整展示顺序' : '已刷新 · 当前只有这组匹配结果')
      : rows.length ? (favorites ? '已按收藏素材匹配' : '已应用当前运营资料') : '';
    const anyEvidence = rows.some(t => {
      let refs = [];
      try { refs = Array.isArray(t.refs) ? t.refs : JSON.parse(t.refs || '[]'); } catch (e) { refs = []; }
      return refs.length > 0 || Number(t.sample) > 0;
    });
    if (rows.length && !anyEvidence) {
      meta.textContent = '按资料结构生成，暂无参考素材；分数按低置信度展示，可直接写稿，采集同类作品后更准。';
    }
  } catch (error) {
    if (request === dashTopicRequest) {
      const message = error.message || '推荐读取失败，请重试。';
      if (prior.length) meta.textContent = message;
      else box.textContent = message;
    }
  } finally {
    clearTimeout(skeleton);
    if (request === dashTopicRequest) box.removeAttribute('aria-busy');
  }
}

/* 推荐选题：首屏 4 张，其余收进折叠区，避免一屏铺满 */
const DASH_VISIBLE = 4;
function collapseDashTopics() {
  const box = document.querySelector('#dashTopics');
  if (!box) return;
  const cards = [...box.querySelectorAll('.tp-card')];
  if (box.querySelector('.dash-more') || cards.length <= DASH_VISIBLE) return;
  const rest = cards.slice(DASH_VISIBLE);
  const more = document.createElement('details');
  more.className = 'dash-more';
  more.innerHTML = '<summary>查看其余 ' + rest.length + ' 个选题</summary>';
  const grid = document.createElement('div');
  grid.className = 'topic-grid dash-more-grid';
  rest.forEach(c => grid.appendChild(c));
  more.appendChild(grid);
  box.appendChild(more);
}

/* 资料倾向条：用户填了的直接展示，没填的提示去补 */
async function renderTendencyBar(data = undefined) {
  const bar = document.querySelector('#dashTendency');
  if (!bar) return;
  if (data === undefined) data = await api('/api/tendency').catch(() => null);
  if (!data || !data.ok) { bar.hidden = true; return; }
  const filled = Object.entries(data.filled || {}).filter(([, v]) => v).map(([k, v]) => v);
  bar.hidden = false;
  bar.innerHTML = '<span class="tend-label">当前倾向</span>' +
    (filled.length ? '<span class="tend-text">' + filled.slice(0, 4).map(esc).join(' · ') + '</span>'
                   : '<span class="tend-text muted">还没有填写运营资料，推荐按内容库主题推断</span>') +
    (data.keywords && data.keywords.length
      ? '<span class="tend-keys">' + data.keywords.slice(0, 4).map(k => '<i>' + esc(k) + '</i>').join('') + '</span>'
      : '') +
    '<button class="tend-link home-link" type="button">查看或调整运营资料 →</button>';
  bar.querySelector('button').onclick = () => openAccountSettingsDialog('position');
}


/* 本次读取范围：把提示词实际读到的素材说清楚 */
async function renderDashReadScope() {
  const box = document.querySelector('#dashReadBody');
  if (!box) return;
  const scope = await api('/api/topics/scope').catch(() => null);
  if (dashUsesFavorites()) return;
  $('#dashScopeLine').textContent = scope?.ok
    ? scope.batches + ' 个本地批次 · ' + scope.posts + ' 条可用来源 · ' + scope.transcripts + ' 条口播'
    : '暂时读不到素材范围。';
  $('#dashScopeChips').innerHTML = (scope?.kinds || []).map(k =>
    '<span class="dash-chip">' + esc(k.label) + ' ' + k.value + '</span>').join('');
  if (!scope || !scope.ok) { box.innerHTML = '<p class="muted">暂时读不到素材范围。</p>'; return; }
  box.innerHTML =
    '<p class="dash-read-line">已读取 <b>' + scope.batches + '</b> 个本地批次 · <b>' + scope.posts +
    '</b> 条作品 · <b>' + scope.transcripts + '</b> 条口播稿</p>' +
    '<div class="dash-scope-chips">' + (scope.kinds || []).map(k =>
      '<span class="dash-chip">' + esc(k.label) + ' ' + k.value + '</span>').join('') + '</div>';
}

function bindDashRecommend() {
  const btn = document.querySelector('#btnDashRecommend');
  if (!btn || btn.dataset.bound) return;
  btn.dataset.bound = '1';
  const ai = document.querySelector('#btnDashAi');
  if (ai) ai.onclick = () => {
    TASK_PREFILL = { key: 'find_topic', vals: { with_ai: true } };
    openTask('find_topic');
  };
  $('#dashProfileSel').onchange = () => loadDashRecommendations({reset: true});
  $('#dashScopeSel').onchange = () => loadDashRecommendations({reset: true});
  btn.onclick = async () => {
    const label = btn.textContent;
    btn.disabled = true;
    btn.textContent = '正在匹配素材…';
    $('#dashTopicsMeta').textContent = '正在重算适配分…';
    try {
      await loadDashRecommendations({reset: true});
    } finally {
      btn.disabled = false;
      btn.textContent = label;
    }
  };
}

function bindDashTabs() {
  const tabs = [...document.querySelectorAll('#dashTabs [data-dtab]')];
  tabs.forEach(button => {
    button.onclick = () => {
      location.hash = '#dashboard-section' + (button.dataset.dtab === 'topics' ? '' : '/' + button.dataset.dtab);
    };
  });
  $('#btnDashSaved').onclick = () => { location.hash = '#topics-section'; };
  $('#btnDashProgress').onclick = () => { location.hash = '#tasks-section'; };
  const refresh = $('#btnDashCheck');
  refresh.onclick = async () => {
    refresh.disabled = true;
    refresh.textContent = '刷新中…';
    try {
      await Promise.all([loadDashRecommendations({advance: true}), dashUsesFavorites() ? null : renderDashReadScope()]);
    } finally {
      refresh.disabled = false;
      refresh.textContent = '刷新推荐选题';
    }
  };
}

function showDashTab(tab) {
  const selected = ['works', 'perf'].includes(tab) ? tab : 'topics';
  const favorites = tab === 'favorites';
  const source = $('#dashTopicSource');
  if (source.hidden === favorites) {
    ++dashTopicOptionsRequest;
    dashTopicOffset = 0;
    $('#dashTopics').replaceChildren();
    $('#dashScopeChips').replaceChildren();
    $('#dashScopeLine').textContent = '读取中…';
    $('#dashReadBody').textContent = '读取中…';
  }
  source.hidden = !favorites;
  $('#dashRecommendationTitle').textContent = favorites ? '收藏素材推荐' : '本次推荐选题';
  $('#dashTabs').querySelectorAll('[data-dtab]').forEach(button => {
    const on = button.dataset.dtab === selected;
    button.classList.toggle('on', on);
    button.setAttribute('aria-pressed', String(on));
  });
  $('#dashPaneTopics').hidden = selected !== 'topics';
  $('#dashPanePerf').hidden = selected !== 'perf';
  $('#dashPaneWorks').hidden = selected !== 'works';
  if (selected === 'topics') initDashTopics();
  else loadDashboard(selected);
}

const ICONS = {
  refresh: '<path d="M20 11a8 8 0 1 0-2.3 5.7M20 5v6h-6"/>',
  home: '<path d="m3 10 9-7 9 7v10H3z"/><path d="M9 20v-7h6v7"/>',
  board: '<rect x="3" y="4" width="18" height="16" rx="3"/><path d="M3 9h18M9 20V9"/>',
  panel: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/>',
  folder: '<path d="M3 6h7l2 2h9v12H3z"/>',
  plus: '<rect x="3" y="3" width="18" height="18" rx="4"/><path d="M12 8v8M8 12h8"/>',
  sliders: '<path d="M7 4v5m0 4v7M17 4v9m0 4v3M3 9h8m2 8h8"/>',
  plug: '<path d="M8 3v5m8-5v5M6 8h12v3a6 6 0 0 1-6 6 6 6 0 0 1-6-6V8zm6 9v4"/>',
  settings: '<path d="m10 3-.6 2.3-1.7 1-2.3-.6-2 3.5 1.7 1.7v2l-1.7 1.7 2 3.5 2.3-.6 1.7 1 .6 2.3h4l.6-2.3 1.7-1 2.3.6 2-3.5-1.7-1.7v-2l1.7-1.7-2-3.5-2.3.6-1.7-1L14 3z"/><circle cx="12" cy="12" r="2.8"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l2 2m10 10 2 2M5 19l2-2M17 7l2-2"/>',
  moon: '<path d="M20.5 15.3A8.6 8.6 0 0 1 8.7 3.5 8.7 8.7 0 1 0 20.5 15.3Z"/>',
  arrow: '<path d="M4 12h15m-6-6 6 6-6 6"/>',
  doc: '<path d="M6 2h8l4 4v16H6z"/><path d="M14 2v5h4"/><path d="M9 12h6M9 16h6"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="M16.5 16.5L21 21"/>',
  user: '<circle cx="12" cy="8" r="3.5"/><path d="M5 21c0-4 3-6 7-6s7 2 7 6"/>',
  target: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1.4"/>',
  list: '<path d="M8 6h12M8 12h12M8 18h12"/><circle cx="4" cy="6" r="1"/><circle cx="4" cy="12" r="1"/><circle cx="4" cy="18" r="1"/>',
  edit: '<path d="M4 20h16"/><path d="M6 16l10-10 3 3L9 19H6z"/>',
  trend: '<path d="M3 17l6-6 4 4 8-8"/><path d="M16 7h5v5"/>',
  star: '<path d="M12 3l2.7 5.6 6.1.9-4.4 4.3 1 6.1-5.4-2.9-5.4 2.9 1-6.1L3.2 9.5l6.1-.9z"/>',
  music: '<path d="M9 18V5l10-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="16" cy="16" r="3"/>',
  chart: '<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>',
  fire: '<path d="M12 22c4 0 7-3 7-7 0-4-3-6-4-9-1 3-3 3-3 3s1-5-2-7c0 4-5 6-5 13 0 4 3 7 7 7z"/>',
  comment: '<path d="M21 12a8 8 0 01-8 8H7l-4 3V12a8 8 0 018-8h2a8 8 0 018 8z"/>',
  layers: '<path d="M12 3l9 5-9 5-9-5z"/><path d="M3 13l9 5 9-5M3 17l9 5 9-5"/>',
  grid: '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
  film: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 4v16M17 4v16M3 9h4M3 15h4M17 9h4M17 15h4"/>',
  mic: '<rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 11a7 7 0 0014 0M12 18v4"/>'
};
const icon = n => `<svg viewBox="0 0 24 24" class="ico">${ICONS[n] || ICONS.grid}</svg>`;
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const $ = s => document.querySelector(s);
const api = async (path, opt) => {
  const r = await fetch(path, Object.assign({ headers: { 'Content-Type': 'application/json' } }, opt));
  return r.json();
};
const post = (path, body) => api(path, { method: 'POST', body: JSON.stringify(body) });
const patch = (path, body) => api(path, { method: 'PATCH', body: JSON.stringify(body) });
let toastTimer;
function toast(msg) {
  const t = $('#toast'); t.textContent = msg; t.classList.add('on');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove('on'), 2600);
}

/* ---------- 封面 / 图片查看器 ---------- */
const coverSrc = u => {
  const v = u || '';
  if (/^https?:/i.test(v)) return '/api/cover?url=' + encodeURIComponent(v);
  return '/' + v.replace(/^\/+/, '');   // 本地分镜帧：data/frames/xxx.jpg
};
function coverImg(u, title, url, cls, noZoom, options) {
  if (!u) return '';
  const full = coverSrc(u);
  // 列表里只显示小图：请求服务器缩略图，避免十几张 1080×1080 原图同时解码。
  const width = Number((options || {}).width) || 480;
  const small = full.startsWith('/api/cover?') ? full + '&w=' + width : full;
  const zoom = noZoom ? '' : ` data-zoom="${full}" data-zoom-title="${esc(title || '作品封面')}" data-zoom-url="${esc(url || '')}"`;
  return `<img class="${cls || ''}" src="${small}" alt="${esc(title || '作品封面')}" loading="lazy" decoding="async"
    referrerpolicy="no-referrer"${zoom} onerror="if(!this.dataset.coverRetry&&this.getAttribute('src')?.startsWith('/api/cover?')){this.dataset.coverRetry='1';this.src+='&retry=1';return}this.removeAttribute('src');this.alt='封面加载失败';this.classList.add('cover-error')">`;
}
function contentText(p) {
  const raw = (p.transcript || '').trim();
  const plain = raw.replace(/#\S+/g, '').replace(/\s+/g, ' ').trim();
  if (plain.length >= 8) return raw;
  return [p.title, raw].filter(Boolean).join('\n');
}
function openImg(src, title, url) {  if (!src) return;
  const big = $('#imgBig');
  big.src = src;
  $('#imgTitle').textContent = title || '作品封面';
  $('#imgMeta').textContent = '抖音网页版原始封面 · 3:4';
  const a = $('#imgOpen');
  if (url) { a.href = url; a.style.display = ''; } else { a.style.display = 'none'; a.removeAttribute('href'); }
  $('#imgModal').inert = false;
  $('#imgModal').classList.add('on'); $('#imgMask').classList.add('on');
}
function closeImg() {
  $('#imgModal').classList.remove('on'); $('#imgMask').classList.remove('on');
  $('#imgModal').inert = true;
}
document.addEventListener('click', e => {
  const z = e.target.closest('[data-zoom]');
  if (!z) return;
  e.preventDefault(); e.stopPropagation();
  openImg(z.dataset.zoom, z.dataset.zoomTitle, z.dataset.zoomUrl);
}, true);

/* ---------- 实时同步状态（服务端每 10 分钟自动采集） ---------- */
const LIVE = { timer: null, phase: '', lastOk: '', state: null, pending: null };
function liveAge(iso) {
  if (!iso) return '';
  const t = new Date(iso).getTime();
  if (!isFinite(t)) return '';
  const s = Math.max(0, Math.round((Date.now() - t) / 1000));
  if (s < 45) return '刚刚';
  if (s < 3600) return Math.round(s / 60) + ' 分钟前';
  if (s < 86400) return Math.round(s / 3600) + ' 小时前';
  return Math.round(s / 86400) + ' 天前';
}
function accountSyncLabel(error) {
  if (error === 'CAPTCHA_REQUIRED') return '同步被验证拦截';
  if (error === 'LOGIN_REQUIRED') return '待登录抖音';
  if (error === 'RISK_RESPONSE') return '抖音暂时限制同步';
  return '同步未完成';
}

async function pollLive() {
  if (LIVE.pending) return;
  LIVE.pending = api('/api/sync/status?view=compact', {signal: AbortSignal.timeout(8000)});
  let st;
  try { st = await LIVE.pending; } catch { return; }
  finally { LIVE.pending = null; }
  if (!st?.ok || !st.state) return;
  const state = st.state;
  LIVE.state = state;
  const chip = $('#rtLive'), txt = $('#rtLiveText');
  if (chip) {
    chip.classList.remove('on', 'err', 'syncing');
    if (state.phase === 'collecting') {
      chip.classList.add('syncing');
      const sec = state.started_at ? Math.max(0, Math.round((Date.now() - new Date(state.started_at)) / 1000)) : 0;
      txt.textContent = `同步中 · ${sec}s`;
    } else if (state.phase === 'waiting') {
      txt.textContent = state.enabled ? '等待下次同步' : '同步暂未完成';
    } else if (state.phase === 'error') {
      chip.classList.add('err');
      txt.textContent = accountSyncLabel(state.error);
    } else if (state.last_ok_at || (st.account && st.account.last_sync_at)) {
      chip.classList.add('on');
      txt.textContent = `自动同步 · ${liveAge(state.last_ok_at || st.account.last_sync_at)}`;
    } else {
      txt.textContent = '自动同步 · 待绑定';
    }
    chip.title = state.phase === 'collecting'
      ? '正在用本地浏览器读取抖音数据，完成后页面会自动刷新'
      : state.note && ['waiting', 'error'].includes(state.phase) ? reportSummary(state.note)
        : `自动同步：${state.enabled ? '已开启，每 ' + (state.interval_min || 10) + ' 分钟' : '已关闭'}`
        + (state.due_in != null ? ` · 下次约 ${Math.max(1, Math.ceil(state.due_in / 60))} 分钟后` : '');
  }
  // 同步进行中：把账号页的按钮切成进行时，避免重复点击
  const acctBtn = $('#btnSyncAccount');
  if (acctBtn && PROF.owner > 0 && !PROF.syncing) {
    if (state.phase === 'collecting') {
      acctBtn.disabled = true; acctBtn.textContent = '同步中…';
      const msg = $('#pfSyncMsg');
      if (msg && !msg.textContent.includes('读取')) msg.textContent = '正在读取抖音主页（约 30–90 秒），完成后自动刷新…';
    } else if (acctBtn.textContent === '同步中…') {
      acctBtn.disabled = false; acctBtn.textContent = '同步抖音数据';
    }
  }
  // 从「采集中」回到 idle：说明刚跑完，刷新当前页面的数字
  const finished = LIVE.phase === 'collecting' && state.phase !== 'collecting';
  LIVE.phase = state.phase;
  const home = HOME.data?.account;
  if ($('#sec-home').classList.contains('active') && !HOME.syncing && home) {
    renderHomeSyncFeedback();
    if (st.account?.last_sync_at && st.account.last_sync_at !== home.last_sync_at) {
      if (HOME.syncNeedsBrowser) HOME.syncMessage = '';
      HOME.syncNeedsBrowser = false;
      if (!finished) await loadHome();
    }
  }
  if (finished) {
    const hash = location.hash.replace('#', '');
    if (hash === 'profile-section') await loadAccounts();
    else if (hash === 'library-section' && state.phase === 'ok') await loadLibrary();
    else if ($('#sec-home').classList.contains('active')) await loadHome();
    else if (hash === 'create-section') refreshState().then(renderCreateQuick);
    if (state.phase === 'ok') {
      toast(`抖音数据已更新 · 新增 ${state.inserted || 0} / 更新 ${state.updated || 0} 条`);
    }
    // 失败不弹 toast（会每 5 秒打扰一次），顶栏胶囊与账号页横幅已经说明原因
  }
}
function startLiveWatch() {
  if (LIVE.timer) return;
  pollLive();
  LIVE.timer = setInterval(() => { if (!document.hidden) pollLive(); }, 5000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) pollLive(); });
}


/* ---------- launchpad ---------- */
const PAUSED_MUSIC_TASKS = new Set(['music_rank', 'music_videos']);
let collectorSettings = null;
let searchCooldownTimer;

function unavailableTaskReason(key, includeCooldown = false) {
  if (PAUSED_MUSIC_TASKS.has(key)) return '暂不可用';
  const needsSearch = key === 'keyword_search' || S.specs.some(s => s.key === key && s.tab === '榜单热点');
  if (!needsSearch || !collectorSettings) return '';
  const mode = collectorSettings.collector_mode;
  if (mode === 'off' && (key !== 'keyword_search' || !collectorSettings.collector_endpoint)) return '采集功能已关闭';
  if (mode === 'http' && !collectorSettings.collector_endpoint) return '尚未配置采集端点';
  if (includeCooldown && key !== 'today_hot' && searchCoolingDown()) {
    return '抖音搜索验证中，冷却结束后可重试';
  }
  return '';
}

function searchCoolingDown() {
  return collectorSettings?.collector_mode === 'cdp'
    && Number(collectorSettings.cdp_search_blocked_until) * 1000 > Date.now();
}

function updateCollectorSettings(settings) {
  if (!settings) return;
  collectorSettings = settings;
  clearTimeout(searchCooldownTimer);
  const remaining = Number(settings.cdp_search_blocked_until) * 1000 - Date.now();
  if (settings.collector_mode === 'cdp' && remaining > 0) {
    searchCooldownTimer = setTimeout(refreshTaskAvailability, remaining + 100);
  }
  refreshTaskAvailability();
}

function refreshTaskAvailability() {
  renderCards();
  renderCreateQuick();
  updateTaskRunAvailability();
  const taskKey = location.hash.split('/')[1];
  if (location.hash.startsWith('#create-section/') && unavailableTaskReason(taskKey)) {
    location.hash = '#create-section';
  }
}

function renderTabs() {
  $('#tabs').innerHTML = S.tabs.map(t =>
    `<button data-tab="${esc(t)}" class="${S.tab === t ? 'on' : ''}">${esc(t)}</button>`).join('');
  $('#tabs').querySelectorAll('button').forEach(b => b.onclick = () => { S.tab = b.dataset.tab; renderTabs(); renderCards(); });
}
function renderCards() {
  const groups = ['常用', '榜单热点', '采集工具'];
  const q = S.q.trim().toLowerCase();
  let html = '', shown = 0;
  for (const g of groups) {
    const items = S.specs.filter(s => s.group === g
      && (S.tab === '全部功能' || s.tab === S.tab)
      && (!q || (s.title + s.desc + s.key).toLowerCase().includes(q)));
    if (!items.length) continue;
    shown += items.length;
    html += `<div class="group"><div class="group-title ${g === '采集工具' ? 'tag' : ''}">${esc(g)}</div><div class="grid">`;
    html += items.map(s => {
      const reason = unavailableTaskReason(s.key);
      const description = reason || unavailableTaskReason(s.key, true) || s.desc;
      return `<div class="card" data-key="${s.key}" role="button" ${reason ? 'aria-disabled="true"' : 'tabindex="0"'}>
      <div class="card-top">${icon(s.icon)}<h3>${esc(s.title)}</h3></div>
      ${description ? `<p>${esc(description)}</p>` : ''}</div>`;
    }).join('');
    html += '</div></div>';
  }
  $('#cardGroups').innerHTML = html || `<div class="empty">没有匹配的功能，换个关键词试试。</div>`;
  $('#cardGroups').querySelectorAll('.card:not([aria-disabled="true"])').forEach(card => {
    card.onclick = () => openTask(card.dataset.key);
    card.onkeydown = event => {
      if (!['Enter', ' '].includes(event.key)) return;
      event.preventDefault();
      if (!event.repeat) card.click();
    };
  });
  $('#createFoot').innerHTML = `共 ${shown} 项功能 · 数据全部保存在本机 <code>data/workbench.db</code> · ` +
    `当前引擎：<b>${esc(({codex: "Codex", llm: "自定义模型", local: "本地规则"})[S.executor?.effective] || "正在读取")}</b>`;
}

/* ---------- 新建任务 · 能力速览（对齐参考视频里的六类工作流） ---------- */
const QUICK = [
  { t: '各类热点一键掌握', d: '实时热搜 + 上升话题', k: 'today_hot', icon: 'fire', metric: 'hot' },
  { t: '分镜分析', d: '按帧差切镜，逐镜给时长与代表帧', k: 'shot_analysis', icon: 'film', metric: 'shots' },
  { t: '解决选题荒', d: '五维适配分，直接给出下一条', k: 'find_topic', icon: 'search', metric: 'topics' },
  { t: '一键拆解博主', d: '账号资料 + 作品结构一次看清', k: 'account_breakdown', icon: 'target', metric: 'accounts' },
  { t: '账号全面复盘', d: '粉丝、获赞、作品节奏盘点', k: 'self_review', icon: 'user', metric: 'posts' },
  { t: '全链路轻松创作', d: '从选题到口播稿一路写下去', k: 'write_by_topic', icon: 'doc', metric: 'scripts' }
];
function quickCount(m) {
  const s = S.state || {};
  return { hot: (S.live && S.live.hot) || 0, shots: s.shots || 0, topics: s.topics || 0,
    accounts: s.real_accounts || 0, posts: s.posts || 0, scripts: s.scripts || 0 }[m] || 0;
}
function renderCreateQuick() {
  const box = $('#createQuick');
  if (!box) return;
  const labels = { hot: '条实时热搜', shots: '个镜头已拆', topics: '个选题待写',
    accounts: '个账号在跟', posts: '条作品可复盘', scripts: '篇稿件已存' };
  box.innerHTML = QUICK.map(q => {
    const n = quickCount(q.metric);
    const reason = unavailableTaskReason(q.k);
    return `<div class="qs-tile" data-open-task="${q.k}" ${reason ? 'role="button" aria-disabled="true"' : ''}>
      <div class="qs-top">${icon(q.icon)}<b>${esc(q.t)}</b></div>
      <span>${esc(reason || unavailableTaskReason(q.k, true) || q.d)}</span>
      <div class="qs-n ${n ? '' : 'off'}">${n ? n + ' ' + labels[q.metric] : '暂无数据'}</div>
    </div>`;
  }).join('');
  box.querySelectorAll('[data-open-task]:not([aria-disabled="true"])').forEach(b => b.onclick = () => openTask(b.dataset.openTask));
}

const SECS = { 'home-section': 'home',
  'dashboard-section': 'dashboard',
  'profile-section': 'profile', 'create-section': 'create', 'tasks-section': 'tasks',
  'library-section': 'library', 'results-section': 'results', 'review-section': 'review',
  'topics-section': 'topics', 'pipeline-section': 'pipeline', 'reports-section': 'results',
  'shots-section': 'shots', 'system-settings-section': 'system-settings' };
const CRUMBS = { home: '首页', dashboard: '选题创作',
  profile: '运营资料', create: '新建任务', tasks: '任务进度',
  library: '内容库', results: '创作成果', 'system-settings': '系统设置',
  review: '发布复盘 / 发布记录', topics: '选题库', pipeline: '创作流水线', shots: '分镜素材' };
const LOADERS = {
  profile: () => loadAccounts(),
  tasks: () => loadTaskRuns(), library: () => loadLibrary(), results: () => loadResults(),
  review: () => loadReview(), topics: () => loadTopics(), pipeline: () => loadPipeline(),
  shots: () => loadShots() };
let hostWorkspaceShell = false;
let hostWorkspaceIdentity = false;
let workspaceIdentityReady = false;
/* 运营资料只有一个入口：首页的「账号与运营资料」弹窗（home.js 把 #sec-profile 搬进弹窗） */
function openAccountSettingsDialog(tab) {
  if (typeof showHomeAccountSettings !== 'function') return false;
  const open = () => showHomeAccountSettings(tab || 'bind').catch(() => {});
  let ready = false;
  try { ready = Boolean(HOME && HOME.data); } catch (e) { ready = false; }
  // 直接从老链接进来时首页数据还没拉过，先拉一次再开，否则弹窗里会显示「还没有绑定抖音号」
  if (!ready && typeof loadHome === 'function') {
    loadHome(0).then(open).catch(open);
    return true;
  }
  open();
  return true;
}

function route() {
  if (!workspaceIdentityReady) return;
  const raw = location.hash.replace('#', '') || 'home-section';
  const parts = raw.split('/');
  // 选题创作已经是一级页面：老链接 #dashboard-section 不再跳回首页
  const hash = parts[0] || 'home-section';
  if (hash === 'accounts-section') {
    history.replaceState(null, '', '#home-section');
    route();
    return;
  }
  if (hash === 'settings-section') {
    const target = SYSTEM_SETTINGS.contract
      ? '#system-settings-section/' + (SYSTEM_SETTINGS.localAdmin ? 'backup' : 'models') : '#home-section';
    history.replaceState(null, '', target);
    route();
    return;
  }
  if (hash === 'system-settings-section' && !SYSTEM_SETTINGS.contract) {
    history.replaceState(null, '', '#home-section');
    route();
    return;
  }
  if (hostWorkspaceShell && !['home-section', 'system-settings-section'].includes(hash)) {
    history.replaceState(null, '', '#home-section');
    route();
    return;
  }
  if (hash !== 'system-settings-section' && $('#sec-system-settings').classList.contains('active')
      && $('#compactModal').classList.contains('on'))
    closeCompactRead();
  // 运营资料已经并进「账号与运营资料」弹窗：老链接一律改成回首页并打开弹窗，
  // 不再单独渲染一个和弹窗内容重复的页面。
  if (hash === 'profile-section') {
    const tab = parts[1] === 'onboarding' ? 'position' : 'bind';
    history.replaceState(null, '', '#home-section');
    route();
    openAccountSettingsDialog(tab);
    return;
  }
  if (homeDialog().open) { homeDialog().close(); restoreHomePanel(); }
  const sub = parts[1] || '';
  if (scriptDialog().open) scriptDialog().close();
  const sec = SECS[hash] || 'home';
  if ((sec !== 'library' || sub) && LIB.choosingDelete && !LIB.deleting) setLibraryDeleteMode(false);
  if (sec !== 'results' && RES.selecting && !RES.deleting) setResultBatchMode(false);
  document.querySelectorAll('.section').forEach(e => e.classList.remove('active'));
  const el = $('#sec-' + sec); if (el) el.classList.add('active');
  document.querySelectorAll('#sideNav a').forEach(a => a.classList.toggle('on', a.dataset.sec === sec));
  document.querySelectorAll('#sideNav a').forEach(a => {
    if (a.classList.contains('on')) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
  window.scrollTo(0, 0);
  if (sec === 'create') {
    if (sub) showTaskPage(sub, parts[2]); else showCreateHome();
  } else if (sec === 'library' && sub === 'hot-results') {
    hideTaskPage();
    if (parts[2]) openLibraryHotResults(parts[2]);
    else location.hash = '#library-section';
  } else if (sec === 'library' && /^\d+$/.test(sub) && Number(sub) > 0) {
    hideTaskPage();
    openBatch(Number(sub), /^\d+$/.test(parts[2] || "") ? Number(parts[2]) : 0);
  } else {
    hideTaskPage();
    if (sec === 'library') {
      BAT.id = 0;
      $('#libraryList').style.display = ''; $('#libraryBatch').style.display = 'none';
      const hotDetail = $('#libraryHotDetail'); if (hotDetail) hotDetail.style.display = 'none';
    }
    $('#crumb').textContent = CRUMBS[sec] || '工作台';
    if (sec === 'home') openHomeView(sub);
    else if (sec === 'profile' && sub === 'onboarding') {
      $('#profileTabs [data-ptab="position"]').click();
      loadAccounts();
    }
    else if (sec === 'dashboard') showDashTab(sub);
    else if (sec === 'library') {
      resetLibScopeToAll();
      setLibTab(['ai', 'tasks'].includes(sub) ? sub : 'batch');
      if (sub === 'tasks' && /^\d+$/.test(parts[2] || '')) openLibraryTaskResult(Number(parts[2]));
    }
    else if (sec === 'system-settings') loadSystemSettings(sub);
    else (LOADERS[sec] || (() => {}))();
  }
  if (sec === 'accounts' || sec === 'profile') startLivePolling();
  if (sec === 'tasks') ensureJobPoll();
}
function hideTaskPage() {
  const p = $('#taskPage');
  if (p) { p.style.display = 'none'; p.innerHTML = ''; p.classList.remove('copy-drop-active'); }
  const h = $('#createHome');
  if (h) h.style.display = '';
  TASKPAGE.key = '';
}
async function refreshState() {
  try {
    const s = await api('/api/state');
    S.state = s.state || s;
  } catch (e) { /* 后端未就绪时保留旧值 */ }
  return S.state;
}
window.addEventListener('hashchange', route);

/* ---------- task drawer ---------- */
function fieldHtml(f) {
  const v = f.default ?? '';
  const id = 'task-field-' + esc(f.key);
  let input;
  if (f.type === 'textarea') input = `<textarea name="${f.key}" placeholder="${esc(f.placeholder || '')}">${esc(v)}</textarea>`;
  else if (f.type === 'select') {
    const options = (f.options || []).map(o => (o && typeof o === 'object')
      ? { value: o.value, label: o.label ?? o.value, hint: o.hint || '' }
      : { value: o, label: String(o), hint: '' });
    input = `<select name="${f.key}">${options.map(o => {
      const selected = String(o.value) === String(v) ? ' selected' : '';
      const hint = o.hint ? ` title="${esc(o.hint)}"` : '';
      return `<option value="${esc(o.value)}"${selected}${hint}>${esc(o.label)}</option>`;
    }).join('')}</select>`;
  }
  else if (f.type === 'account') input = `<select name="${f.key}">${(f.options || []).map(o =>
    `<option value="${o.id}" ${o.id === v ? 'selected' : ''}>${esc(o.label)}</option>`).join('')}</select>`;
  else if (f.type === 'checkbox') input = `<input type="checkbox" name="${f.key}" ${v ? 'checked' : ''}>`;
  else input = `<input type="${f.type === 'number' ? 'number' : 'text'}" name="${f.key}" value="${esc(v)}" placeholder="${esc(f.placeholder || '')}"${
    ['min_duration_seconds', 'max_duration_seconds'].includes(f.key) ? ' min="0" max="86400" step="0.1"'
      : Number.isFinite(f.min) && Number.isFinite(f.max) ? ` min="${f.min}" max="${f.max}"` : ''}>`;
  input = input.replace(/^(<\w+)/, tag => `${tag} id="${id}"`);
  return f.type === 'checkbox'
    ? `<div class="field check">${input}<label for="${id}">${esc(f.label)}</label></div>`
    : `<div class="field"><label for="${id}">${esc(f.label)}</label>${input}${
      f.hint ? `<div class="hint">${esc(f.hint)}</div>` : ''}</div>`;
}
function openTask(key, postId = 0) {
  if (key === 'write_by_topic') { openWriteModal(); return; }
  if (unavailableTaskReason(key)) return;
  const s = S.specs.find(x => x.key === key);
  if (!s) { toast('没有找到这个功能'); return; }
  location.hash = '#create-section/' + key + (postId ? '/' + postId : '');
}

/* ---------- 全屏任务页（对齐参考产品：表单页而不是抽屉） ---------- */
const TASKPAGE = { key: '', spec: null, sourceId: 0, sourceState: '' };
let TASK_PREFILL = null;
const TASK_CTA = {
  keyword_search: '开始关键词搜索', shot_analysis: '开始分镜分析',
  account_breakdown: '开始账号拆解', account_posts: '开始采集账号作品',
  multi_extract: '开始多条提取', video_comments: '开始采集评论',
  find_topic: '开始找选题', write_by_topic: '开始写文案',
  copy_analysis: '开始文案分析', copy_rewrite: '开始文案改写',
  self_review: '开始账号复盘', shot_material: '开始分镜素材',
  refill_transcript: '开始补提口播', today_hot: '开始获取热搜',
  library_query: '开始查询'
};
const TASK_STEPS = {
  keyword_search: ['扫描站内结果', '筛选与排序', '保存作品'],
  account_posts: ['采集数据', '云端转写', '保存结果'],
  multi_extract: ['识别链接', '逐条提取', '保存结果'],
  account_breakdown: ['采集账号', '拆解作品', '生成报告'],
  shot_analysis: ['获取视频', '切分镜头', '生成报告'],
  shot_material: ['读取视频', '切分镜头', '保存分镜'],
  write_by_topic: ['读取资料', '生成文案', '保存成果'],
  find_topic: ['读取素材', '打分排序', '保存选题'],
  refill_transcript: ['读取视频', '转写口播', '回写批次']
};

function taskCta(key) {
  return TASK_CTA[key] || '开始执行';
}

function segField(f, hidden) {
  const opts = f.options || [];
  const val = f.default ?? opts[0];
  return `<div class="field seg-field" data-seg="${esc(f.key)}">
    <label>${esc(f.label)}</label>
    <div class="seg" role="group" aria-label="${esc(f.label)}">${opts.map(o =>
      `<button type="button" data-val="${esc(o)}" aria-pressed="${String(o) === String(val)}" class="${String(o) === String(val) ? 'on' : ''}">${esc(o)}</button>`).join('')}</div>
    <input type="hidden" name="${esc(f.key)}" value="${esc(val)}">
    ${f.hint ? `<div class="hint">${esc(f.hint)}</div>` : ''}
  </div>`;
}

function dlSegField(f) {
  return `<div class="field seg-field" data-seg="${esc(f.key)}">
    <label>${esc(f.label)}</label>
    <div class="seg">
      <button type="button" data-val="false" class="on">不下载视频</button>
      <button type="button" data-val="true">下载并保存视频</button>
    </div>
    <input type="hidden" name="${esc(f.key)}" value="false">
  </div>`;
}

function taskFieldHtml(f, taskKey) {
  if (taskKey === 'shot_analysis' && ['source_batch', 'source_post'].includes(f.key))
    return '<div class="field" hidden><label for="' + f.key + '">' + esc(f.label)
      + '</label><select id="' + f.key + '" name="' + f.key + '"></select></div>';
  if (f.type === 'hidden')
    return '<input type="hidden" name="' + f.key + '" value="' + esc(f.default || '') + '">';
  const wide = f.type === 'textarea' || f.type === 'path';
  if (f.key === 'download') return dlSegField(f);
  if (f.type === 'select' && (f.options || []).length <= 2 && f.key !== 'mode')
    return segField(f);
  if (f.type === 'select' && f.key === 'mode' && taskKey !== 'shot_analysis')
    return segField(f);
  const inner = fieldHtml(f);
  return inner.replace('class="field"', `class="field${wide ? ' wide' : ''}"`);
}

function copyAnalysisFields(sourceId) {
  const choices = [['link', '作品链接'], ['upload', '上传视频'], ['text', '手动输入']];
  if (sourceId) choices.unshift(['video', '关联作品']);
  return `<input type="hidden" name="post_id" value="">
    <div class="field wide"><label for="copySourceMode">分析来源</label>
      <select id="copySourceMode" name="source_mode">${choices.map(([value, text]) =>
        `<option value="${value}">${text}</option>`).join('')}</select></div>
    <label class="field check wide" id="copyCommentsOption"><input type="checkbox" name="with_comments">参考作品评论</label>
    <label class="field check wide" id="copyRefreshOption"><input type="checkbox" name="refresh_comments">分析前更新评论样本</label>
    <p id="copyDropHint" class="muted copy-drop-hint">也可将一个视频拖入页面，自动切换到上传视频。</p>
    <div class="field wide" data-copy-mode="link" hidden><label for="copyUrl">抖音视频链接</label>
      <input id="copyUrl" name="url" type="text" placeholder="粘贴分享文案、作品链接、视频 ID 或播放直链"></div>
    <div class="field wide" data-copy-mode="upload" hidden><label for="copyVideoFile">选择视频</label>
      <input id="copyVideoFile" type="file" accept=".mp4,.mov,.m4v,.webm,.mkv,.avi">
      <p class="muted">支持 MP4、MOV、M4V、WebM、MKV、AVI，最大 180 MB。</p>
      <p id="copyFileStatus" class="muted copy-file-status" role="status"></p></div>
    <div class="field wide" data-copy-mode="text" hidden><label for="copyText">待分析文案</label>
      <textarea id="copyText" name="text" placeholder="粘贴要单独分析的文案"></textarea></div>`;
}

const COPY_VIDEO_LIMIT = 180 * 1024 * 1024;

function copyVideoError(file) {
  const ext = '.' + file.name.split('.').pop().toLowerCase();
  if (!$('#copyVideoFile').accept.split(',').includes(ext)) return '请选择支持的视频格式';
  if (!file.size) return '视频文件为空';
  if (file.size > COPY_VIDEO_LIMIT) return '请选择 180 MB 以内的视频文件';
  return '';
}

function bindCopyVideoDrop() {
  const task = $('#taskPage');
  const acceptsFiles = event => TASKPAGE.key === 'copy_analysis' &&
    $('#sec-create').classList.contains('active') && task.style.display !== 'none' &&
    Array.from(event.dataTransfer?.types || []).includes('Files');
  document.addEventListener('dragover', event => {
    if (!acceptsFiles(event)) return;
    event.preventDefault();
    const submitting = Boolean($('#btnTaskRun')?.dataset.submitting);
    event.dataTransfer.dropEffect = submitting ? 'none' : 'copy';
    task.classList.toggle('copy-drop-active', !submitting);
  });
  document.addEventListener('dragleave', event => {
    if (!event.relatedTarget) task.classList.remove('copy-drop-active');
  });
  document.addEventListener('drop', event => {
    task.classList.remove('copy-drop-active');
    if (!acceptsFiles(event)) return;
    event.preventDefault();
    if ($('#btnTaskRun')?.dataset.submitting) return;
    const files = event.dataTransfer.files;
    if (files.length !== 1) return toast('请一次拖入一个视频');
    const file = files[0];
    const error = copyVideoError(file);
    if (error) return toast(error);
    const input = $('#copyVideoFile');
    input.files = files;
    $('#copySourceMode').value = 'upload';
    setCopyAnalysisMode();
    input.dispatchEvent(new Event('change', {bubbles: true}));
  });
}

function setCopyAnalysisMode() {
  const form = $('#taskFormPage');
  const mode = $('#copySourceMode').value;
  form.querySelectorAll('[data-copy-mode]').forEach(field => {
    field.hidden = field.dataset.copyMode !== mode;
    field.querySelector('input,textarea').disabled = field.hidden;
  });
  const comments = $('#copyCommentsOption');
  const refresh = $('#copyRefreshOption');
  comments.hidden = !['video', 'link'].includes(mode);
  comments.querySelector('input').disabled = comments.hidden;
  refresh.hidden = comments.hidden;
  refresh.querySelector('input').disabled = comments.hidden || !comments.querySelector('input').checked;
  const source = $('#taskSource');
  source.hidden = mode !== 'video';
  form.querySelector('[name="post_id"]').disabled = mode !== 'video';
  const context = $('#taskContext');
  context.hidden = source.hidden && context.querySelector('.task-account-context').hidden;
  updateTaskRunAvailability();
}


/* 首屏只放最关键的几项，其余折进「高级筛选」，避免一进页面就要往下找开始按钮 */
const PRIMARY_FIELDS = {
  keyword_search: ['keyword', 'keywords', 'limit'],
  account_posts: ['homepage', 'limit'],
  find_topic: ['count'],
  copy_analysis: ['text'],
  shot_analysis: ['url'],
};
const ADVANCED_LABEL = {
  keyword_search: '高级筛选（排序、发布时间、内容类型、时长、下载与并发）',
};

/* 高级筛选项按语义分组：筛选条件 / 采集方式 / 后续处理 */
const ADVANCED_GROUPS = {
  keyword_search: [
    ['筛选条件', ['sort', 'publish_time', 'min_likes', 'duration', 'min_duration_seconds', 'max_duration_seconds', 'content_type', 'match_title'],
      '指定发布时间时，只收录日期可核对的作品。填写秒数区间时优先使用秒数，包含两端。'],
    ['采集方式', ['use_pool', 'workers'],
      '多出口并发能提速，但会分散到多个 IP；不配地址池就留默认。'],
    ['后续处理', ['mode', 'save_video'],
      '决定入库后是否下载视频和转写口播。'],
  ],
  account_posts: [
    ['筛选条件', ['scope', 'publish_time', 'min_likes', 'content_type', 'match_title']],
    ['采集方式', ['use_pool', 'workers']],
    ['后续处理', ['mode', 'save_video']],
  ],
};

function taskFieldsHtml(spec) {
  const primaryKeys = PRIMARY_FIELDS[spec.key];
  if (!primaryKeys) return spec.fields.map(f => taskFieldHtml(f, spec.key)).join('');
  const primary = [];
  const advanced = [];
  spec.fields.forEach(field => {
    const html = taskFieldHtml(field, spec.key);
    (primaryKeys.includes(field.key) ? primary : advanced).push(html);
  });
  let html = primary.join('');
  if (!advanced.length) return html;

  const groups = ADVANCED_GROUPS[spec.key];
  const byKey = {};
  spec.fields.forEach(field => { byKey[field.key] = taskFieldHtml(field, spec.key); });

  if (groups) {
    const used = new Set();
    let body = '';
    groups.forEach(([title, keys, note]) => {
      const cells = keys.filter(key => byKey[key]).map(key => {
        used.add(key);
        return byKey[key];
      });
      if (!cells.length) return;
      body += '<section class="task-group"><div class="task-group-head"><h4>' + esc(title) + '</h4>' +
        (note ? '<p>' + esc(note) + '</p>' : '') + '</div>' +
        '<div class="task-group-body">' + cells.join('') + '</div></section>';
    });
    const rest = spec.fields.filter(field => !used.has(field.key) && !primaryKeys.includes(field.key));
    if (rest.length) {
      body += '<section class="task-group"><div class="task-group-head"><h4>其他</h4></div>' +
        '<div class="task-group-body">' + rest.map(f => taskFieldHtml(f, spec.key)).join('') + '</div></section>';
    }
    html += '<details class="task-advanced"><summary>' +
      esc(ADVANCED_LABEL[spec.key] || '更多设置') + '</summary>' + body + '</details>';
  } else {
    html += '<details class="task-advanced"><summary>' +
      esc(ADVANCED_LABEL[spec.key] || '更多设置') + '</summary>' +
      '<div class="task-advanced-body">' + advanced.join('') + '</div></details>';
  }
  return html;
}

function multiExtractFields(spec) {
  const fields = Object.fromEntries(spec.fields.map(field => [field.key, field]));
  const group = (key, label, defaultValue = fields[key].default) => segField({...fields[key], label, default: defaultValue});
  return '<div class="field extract-source"><label for="extractText">单条或多条作品链接</label>'
    + '<textarea id="extractText" name="text" rows="4" required aria-describedby="extractHelp" '
    + 'placeholder="粘贴抖音分享文案、作品链接或作品 ID，可一次粘贴多条"></textarea>'
    + '<div class="extract-source-meta"><p class="extract-hint" id="extractHelp">也可粘贴抖音作品的 CSV 或 JSON。</p>'
    + '<div class="field extract-limit"><label for="extractLimit">本次最多处理</label>'
    + '<input id="extractLimit" name="limit" type="number" min="1" max="500" step="1" required value="'
    + esc(fields.limit.default) + '"><span aria-hidden="true">条</span></div></div></div>'
    + '<div class="extract-options">' + group('mode', '处理内容')
    + '<div>' + group('save_video', '保存媒体到本机', fields.save_video.options[1])
    + '<p class="extract-hint">图文作品保存图片。</p></div>'
    + '<div id="extractWorkers" class="field"><label id="extractWorkerLabel" for="extractWorkerCount">转写并发数</label>'
    + '<input id="extractWorkerCount" name="transcribe_workers" type="number" min="1" max="10" step="1" required value="'
    + esc(fields.transcribe_workers.default) + '" aria-describedby="extractWorkerHint">'
    + '<p id="extractWorkerHint" class="extract-hint">可填 1–10，使用系统配置的转写服务。</p></div></div>';
}

function taskPageHtml(s) {
  const extract = s.key === 'multi_extract';
  const steps = TASK_STEPS[s.key] || ['提交参数', '执行任务', '保存结果'];
  const spec = s.key === 'find_topic' ? {...s, fields: s.fields.filter(field => field.key !== 'keyword')} : s;
  const fields = extract ? multiExtractFields(s) : s.key === 'copy_analysis' ? copyAnalysisFields(TASKPAGE.sourceId)
    : spec.fields.length ? taskFieldsHtml(spec)
    : '<div class="muted" style="padding:8px 0">此任务无需参数，直接执行即可。</div>';
  const custom = s.key === 'find_topic' ? '<div class="field wide"><label for="customTopicNeed">想拍的内容（选填）</label>' +
    '<textarea id="customTopicNeed" name="custom_need" maxlength="200" rows="3" ' +
    'aria-describedby="customTopicHelp" placeholder="例如：用 AI 批量制作商品场景图，为小店卖家节省拍摄时间"></textarea>' +
    '<p class="hint" id="customTopicHelp">可填写主题、受众或想解决的问题。多个主题分行填写，留空则按运营资料和内容库找选题。</p></div>' : '';
  const back = `<div class="task-head${extract ? ' extract-task-back' : ''}">
      <button class="back-link" id="taskBack">← 选择其他功能</button>
      ${extract ? '' : '<span>新任务清空本次输入；返回修改时保留。</span>'}
    </div>`;
  return `${extract ? '' : back}
    <div class="page-head task-title${extract ? ' extract-task-title' : ''}">
      <div>
        <h1>${esc(s.title)}</h1>
        <p class="subtitle">${extract ? '粘贴作品分享链接，批量保存数据、口播和媒体。'
          : '填写本次处理要求，开始后可在「任务进度」里查看。'}</p>
      </div>
    </div>
    ${extract ? back : ''}
    <div class="panel task-panel${extract ? ' extract-task-panel' : ''}">
      <div class="task-panel-head">
        <div class="tph-text">
          ${extract ? '' : '<div class="tph-group">' + esc(s.group || s.tab || '') + '</div>'}
          <h2>${esc(s.title)}</h2>
          ${s.desc && !extract ? `<p>${esc(s.desc)}</p>` : ''}
          ${extract ? '<p id="extractAccount" hidden></p>' : ''}
        </div>
        ${extract ? '<a class="ghost-btn" href="#library-section" target="_blank" rel="noopener">数据与素材</a>'
          : '<span class="tph-tag">' + esc(s.tab || '') + '</span>'}
      </div>
      <div id="taskContext" class="task-context" hidden>
        <p class="task-account-context" hidden></p>
        <div id="taskSource" class="task-source" hidden></div>
      </div>
      <div class="tp-fields" id="taskFormPage">${custom}${fields}</div>
      <div class="tp-runbar">
        <span id="taskRunAvailability" class="muted" role="status" hidden></span>
        <button class="primary-btn tp-run" id="btnTaskRun">${esc(taskCta(s.key))} ↗</button>
      </div>
      <div class="tp-steps">${steps.map((t, i) =>
        `<span class="tp-step"><i>${i + 1}</i>${esc(t)}</span>${i < steps.length - 1 ? '<em>›</em>' : ''}`).join('')}</div>
    </div>
    <div id="taskResult"></div>`;
}

function attachKeywordHelper(key) {
  if (key !== 'keyword_search') return;
  const box = document.querySelector('#taskFormPage [name="keyword"]');
  if (!box || document.querySelector('#btnSuggestKeywords')) return;
  const wrap = box.closest('.field') || box.parentElement;
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.id = 'btnSuggestKeywords';
  btn.className = 'ghost-btn';
  btn.style.marginTop = '8px';
  const batchSize = 5;
  let nextStart = 0;
  let lastKeywords = '';
  btn.textContent = '推荐搜索关键词';
  btn.onclick = async () => {
    const label = btn.textContent;
    btn.disabled = true;
    btn.textContent = '正在推荐…';
    try {
      const res = await api('/api/tendency/keywords?limit=24');
      if (!btn.isConnected) return;
      if (!res.ok) throw Error();
      const words = res.keywords || [];
      if (!words.length) { toast('还没有可推荐的关键词，可先补充运营资料或采集作品'); return; }
      const signature = JSON.stringify(words);
      if (signature !== lastKeywords) nextStart = 0;
      const batch = words.slice(nextStart, nextStart + batchSize);
      nextStart = nextStart + batchSize >= words.length ? 0 : nextStart + batchSize;
      lastKeywords = signature;
      box.value = batch.join(',');
      box.dispatchEvent(new Event('input', { bubbles: true }));
      toast('已替换搜索关键词，共 ' + batch.length + ' 个');
      btn.textContent = words.length > batchSize ? '再推荐一批' : '重新推荐';
    } catch {
      if (btn.isConnected) toast('关键词推荐失败，请重试');
    } finally {
      btn.disabled = false;
      if (btn.textContent === '正在推荐…') btn.textContent = label;
    }
  };
  wrap.appendChild(btn);
}

function showTaskPage(key, source = '') {
  if (unavailableTaskReason(key)) { location.hash = '#create-section'; return; }
  const s = S.specs.find(x => x.key === key);
  if (!s) { location.hash = '#create-section'; return; }
  const sourceId = key === 'copy_analysis' && /^\d+$/.test(source) ? Number(source) : 0;
  const same = TASKPAGE.key === key && TASKPAGE.sourceId === sourceId && $('#taskPage').style.display !== 'none';
  TASKPAGE.key = key; TASKPAGE.spec = s; TASKPAGE.sourceId = sourceId;
  $('#createHome').style.display = 'none';
  const page = $('#taskPage');
  page.style.display = '';
  if (!same || !page.innerHTML) {
    page.innerHTML = taskPageHtml(s);
    attachKeywordHelper(key);
    TASKPAGE.sourceState = sourceId ? 'loading' : '';
    bindTaskPage();
    if (key === 'copy_analysis') {
      $('#copySourceMode').onchange = setCopyAnalysisMode;
      $('#copyCommentsOption input').onchange = setCopyAnalysisMode;
      $('#copyVideoFile').onchange = event => {
        const file = event.target.files[0];
        $('#copyFileStatus').textContent = file ? '已选择 ' + file.name : '';
      };
      setCopyAnalysisMode();
    }
    if (sourceId) loadCopyAnalysisSource(page, sourceId);
  }
  if (TASK_PREFILL && TASK_PREFILL.key === key) {
    Object.entries(TASK_PREFILL.vals || {}).forEach(([name, val]) => {
      const el = page.querySelector(`[name="${name}"]`);
      if (!el) return;
      if (el.type === 'checkbox') el.checked = Boolean(val);
      else el.value = val;
      if (el.type === 'hidden') {
        const box = el.closest('[data-seg]');
        if (box) box.querySelectorAll('.seg button').forEach(b => {
          const active = b.dataset.val === String(val);
          b.classList.toggle('on', active);
          b.setAttribute('aria-pressed', String(active));
        });
      }
    });
    TASK_PREFILL = null;
    if (key === 'copy_analysis') setCopyAnalysisMode();
  }
  if (key === 'copy_analysis' && source === 'text' && !same) {
    $('#copySourceMode').value = 'text';
    setCopyAnalysisMode();
  }
  if (key === 'refill_transcript') {
    const current = page.querySelector('[name="shot_batch_id"]')?.value;
    for (const name of ['path', 'url']) {
      const field = page.querySelector('[name="' + name + '"]');
      if (field) field.closest('.field').hidden = Boolean(current);
    }
  }
  const form = page.querySelector('#taskFormPage');
  if (key === 'find_topic' && source === 'custom') $('#customTopicNeed').focus();
  if (key === 'multi_extract') {
    const mode = form.querySelector('[name="mode"]');
    const syncOptions = () => {
      const transcribe = mode.value.startsWith('采集数据');
      $('#extractWorkers').hidden = !transcribe;
      $('#extractWorkerCount').disabled = !transcribe;
    };
    mode.onchange = syncOptions;
    syncOptions();
    if (!same) api('/api/collector/status').then(status => {
      if (!form.isConnected) return;
      const service = {aliyun: '阿里云', local: '本地', remote: '接口'}[status.asr];
      if (service) $('#extractWorkerLabel').textContent = service + '转写并发数';
      $('#extractWorkerHint').textContent = status.asr === 'local'
        ? '当前使用本地 Whisper，同时最多处理 2 条。'
        : status.asr === 'unconfigured' ? '转写服务待管理员配置。' : '可填 1–10。';
    }).catch(() => {});
  }
  if (!same) api('/api/account-context').then(context => {
    if (!form.isConnected || !context.nickname) return;
    if (key === 'multi_extract') {
      const account = $('#extractAccount');
      account.textContent = '当前绑定账号：' + context.nickname;
      account.hidden = false;
      return;
    }
    const note = page.querySelector('.task-account-context');
    note.textContent = '当前绑定账号：' + context.nickname + (context.position ? ' · ' + context.position : '');
    note.hidden = false;
    $('#taskContext').hidden = false;
    const keyword = form.querySelector('[name="keyword"]');
    if (key === 'keyword_search' && keyword && !keyword.value && context.search_focus?.length) {
      keyword.placeholder = '留空优先搜索：' + context.search_focus[0];
    }
  }).catch(() => {});
  if (key === 'shot_analysis') page.querySelector('[name="mode"]')?.dispatchEvent(new Event('change'));
  updateTaskRunAvailability();
  $('#crumb').textContent = '新建任务 / ' + s.title;
  window.scrollTo(0, 0);
}

async function loadCopyAnalysisSource(page, id) {
  const source = page.querySelector('#taskSource');
  source.textContent = '正在读取来源作品…';
  try {
    const result = await api('/api/posts/' + id + '/detail');
    if (!source.isConnected || TASKPAGE.sourceId !== id) return;
    const work = result.detail?.post;
    if (!work || Number(work.id) !== id) throw Error('来源作品不可用');
    page.querySelector('[name="post_id"]').value = id;
    const canOpen = /^https?:\/\//i.test(work.url || '');
    source.innerHTML = `<span class="task-source-label">来源作品</span><div class="task-source-info">
      <strong>${esc(work.title || '未命名作品')}</strong>
      </div>${canOpen ? `<a class="home-link" href="${esc(work.url)}" target="_blank" rel="noopener noreferrer">打开原作品 ↗</a>` : ''}`;
    TASKPAGE.sourceState = 'ready';
  } catch {
    if (!source.isConnected || TASKPAGE.sourceId !== id) return;
    source.textContent = '无法读取来源作品，请返回内容库重新打开该作品。';
    TASKPAGE.sourceState = 'error';
  } finally {
    if (source.isConnected && TASKPAGE.sourceId === id) {
      updateTaskRunAvailability();
    }
  }
}

function updateTaskRunAvailability() {
  if (!TASKPAGE.key) return;
  const button = $('#btnTaskRun');
  const status = $('#taskRunAvailability');
  if (!button || !status) return;
  const sourceReason = TASKPAGE.key === 'copy_analysis' && $('#copySourceMode')?.value === 'video'
    ? ({ loading: '正在读取来源作品…', error: '来源作品不可用。' }[TASKPAGE.sourceState] || '') : '';
  const reason = sourceReason || unavailableTaskReason(TASKPAGE.key, true);
  const hint = reason || (TASKPAGE.key === 'today_hot' && searchCoolingDown()
    ? '可先更新热词榜。关联视频会在搜索冷却期间跳过。' : '');
  button.disabled = Boolean(reason || button.dataset.submitting);
  status.hidden = !hint;
  status.textContent = hint;
}

function showCreateHome() {
  TASKPAGE.key = '';
  $('#createHome').style.display = '';
  $('#taskPage').classList.remove('copy-drop-active');
  $('#taskPage').style.display = 'none';
  $('#crumb').textContent = '新建任务';
  refreshState().then(renderCreateQuick);
}

function bindTaskPage() {
  const page = $('#taskPage');
  page.querySelectorAll('[data-seg]').forEach(box => {
    const input = box.querySelector('input[type=hidden]');
    box.querySelectorAll('.seg button').forEach(b => b.onclick = () => {
      box.querySelectorAll('.seg button').forEach(x => {
        x.classList.toggle('on', x === b);
        x.setAttribute('aria-pressed', String(x === b));
      });
      input.value = b.dataset.val;
      input.dispatchEvent(new Event('change'));
    });
  });
  if (TASKPAGE.key === 'shot_analysis' && page.querySelector('[name="source_batch"]')) bindShotSources(page);
  if (TASKPAGE.key === 'account_breakdown') {
    const mode = page.querySelector('[name="profile_ref"]');
    const product = page.querySelector('[name="product"]');
    const transcribe = page.querySelector('[name="transcribe"]');
    const workers = page.querySelector('[name="concurrency"]');
    const sync = () => {
      product.disabled = mode.value !== '结合产品';
      workers.disabled = !transcribe.checked;
    };
    const profileLink = document.createElement('button');
    profileLink.type = 'button';
    profileLink.className = 'home-link';
    profileLink.textContent = '管理运营资料';
    profileLink.onclick = () => openAccountSettingsDialog('position');
    mode.closest('.field').append(profileLink);
    mode.addEventListener('change', sync);
    transcribe.addEventListener('change', sync);
    sync();
  }
  if (TASKPAGE.key === 'keyword_search') {
    const sort = page.querySelector('[name="sort"]');
    if (sort) {
      const hint = document.createElement('p');
      hint.className = 'muted';
      hint.setAttribute('aria-live', 'polite');
      sort.closest('.field').append(hint);
      const sortHints = {
        '综合排序': '沿用抖音站内搜索的相关性排序。',
        '综合互动热度': '在符合条件的站内候选中，按点赞、评论、收藏、分享之和排序。',
        '最多播放': '只收录有播放量的作品。可用数据不足时会显示实收数。',
        '最多点赞': '优先使用抖音的点赞排序，再核对已扫描候选的点赞数。',
        '最新发布': '优先使用抖音的发布时间排序，再核对已扫描候选的时间。',
      };
      const update = () => { hint.textContent = sortHints[sort.value] || ''; };
      sort.addEventListener('change', update);
      update();
    }
  }
  const back = $('#taskBack');
  if (back) back.onclick = () => { location.hash = '#create-section'; };
  const run = $('#btnTaskRun');
  if (run) run.onclick = runTaskPage;
}

function bindShotSources(page) {
  const field = name => page.querySelector('[name="' + name + '"]');
  const mode = field('mode'), batch = field('source_batch'), post = field('source_post');
  let libraryRequest;
  let sequence = 0;
  const placeholder = (select, label) => select.replaceChildren(new Option(label, ''));
  batch.onchange = async () => {
    const request = ++sequence;
    placeholder(post, batch.value ? '正在读取视频…' : '请先选择批次');
    if (!batch.value) return;
    try {
      const result = await api('/api/batches/' + Number(batch.value) + '/posts?type=video');
      if (request !== sequence) return;
      placeholder(post, result.rows?.length ? '选择一条视频' : '该批次没有视频');
      for (const item of result.rows || []) post.add(new Option(item.title || item.url || '未命名视频', item.id));
    } catch {
      if (request === sequence) placeholder(post, '读取视频失败，请重新选择批次');
    }
  };
  field('profile_ref').onchange = () => {
    field('product').closest('.field').hidden = field('profile_ref').value !== '结合产品';
  };
  field('profile_ref').onchange();
  mode.onchange = async () => {
    const useBatch = mode.value === '使用已有批次';
    for (const name of ['url', 'video_path']) field(name).closest('.field').hidden = useBatch;
    for (const name of ['source_batch', 'source_post']) field(name).closest('.field').hidden = !useBatch;
    if (!useBatch || libraryRequest) return;
    placeholder(batch, '正在读取内容库…');
    placeholder(post, '请先选择批次');
    libraryRequest = api('/api/library');
    try {
      const lib = await libraryRequest;
      const candidates = (lib.rows || []).filter(x => x.group !== "storyboard");
      const batches = new Map(candidates.filter(x => (x.post_count || x.item_count) > 0).map(x => [x.id, x]));
      placeholder(batch, batches.size ? '选择内容库批次' : '内容库暂无作品批次');
      for (const item of batches.values()) batch.add(new Option(item.name, item.id));
    } catch {
      libraryRequest = null;
      placeholder(batch, '读取内容库失败，请切换输入方式重试');
    }
  };
}

function collectTaskParams() {
  const out = {};
  $('#taskFormPage').querySelectorAll('input,textarea,select').forEach(el => {
    if (!el.name || (['copy_analysis', 'multi_extract', 'account_breakdown'].includes(TASKPAGE.key) && el.disabled)) return;
    if (el.type === 'checkbox') out[el.name] = el.checked;
    else if (el.type === 'number') out[el.name] = el.value === '' ? 0 : Number(el.value);
    else if (el.type === 'hidden') out[el.name] = el.value === 'true' ? true : el.value === 'false' ? false : el.value;
    else out[el.name] = el.value;
  });
  return out;
}

async function runTaskPage() {
  if (!TASKPAGE.spec) return;
  const unavailable = unavailableTaskReason(TASKPAGE.key, true);
  if (unavailable) { toast(unavailable); return; }
  const btn = $('#btnTaskRun');
  if (!btn || btn.disabled) return;
  if (TASKPAGE.key === 'multi_extract') {
    const input = $('#extractText');
    const invalid = [input, $('#extractWorkerCount'), $('#extractLimit')].find(field =>
      !field.disabled && (!field.validity.valid || (field === input && !field.value.trim())));
    if (invalid) {
      toast(invalid === input ? '请粘贴分享链接、作品 ID 或导入数据。'
        : invalid === $('#extractLimit') ? '处理条数请填写 1–500 的整数。' : '转写并发数请填写 1–10 的整数。');
      invalid.focus();
      return;
    }
  }
  const params = collectTaskParams();
  if (TASKPAGE.key === 'keyword_search') {
    const min = params.min_duration_seconds || 0;
    const max = params.max_duration_seconds || 0;
    if (min < 0 || max < 0 || min > 86400 || max > 86400 || (max && min > max))
      return toast('时长请填写 0 至 86400 秒，最短不能超过最长。');
    if ((min || max || (params.duration && params.duration !== '不限时长')) && params.content_type === '只要图文')
      return toast('图文没有视频时长，请改选视频或清除时长筛选。');
  }
  if (TASKPAGE.key === 'write_by_topic') {
    openWriteModal(Number(params.topic_id) || 0, params.topic, params);
    return;
  }
  const copy = TASKPAGE.key === 'copy_analysis';
  const file = copy && params.source_mode === 'upload' ? $('#copyVideoFile').files[0] : null;
  if (copy) {
    const missing = {text: !params.text?.trim(), link: !params.url?.trim(), upload: !file};
    if (missing[params.source_mode]) {
      const fields = {text: ['#copyText', '请填写待分析文案'], link: ['#copyUrl', '请填写抖音视频链接'], upload: ['#copyVideoFile', '请选择视频文件']};
      const [selector, message] = fields[params.source_mode];
      toast(message);
      $(selector).focus();
      return;
    }
    if (file) {
      const error = copyVideoError(file);
      if (error) return toast(error);
    }
  }
  btn.dataset.submitting = '1';
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner"></span>提交中';
  const box = $('#taskResult');
  const key = TASKPAGE.key;
  try {
    let ownerId;
    if (file) {
      btn.textContent = '正在上传视频…';
      const upload = await api('/api/copy-analysis/upload', {
        method: 'POST', body: file,
        headers: {'Content-Type': 'application/octet-stream', 'X-Video-Name': encodeURIComponent(file.name)}
      });
      if (!upload.ok) throw Error(upload.error || '视频上传失败');
      params.upload_id = upload.upload_id;
      params.upload_name = file.name;
      ownerId = upload.owner_id;
    }
    const r = await post('/api/tasks/enqueue', { key, params, owner_id: ownerId });
    if (!r.ok) {
      box.innerHTML = `<div class="panel"><div class="panel-head"><h2>执行结果</h2></div>
        <div class="result-note">提交失败：${esc(r.error || '')}</div></div>`;
      return;
    }
    showSubmittedTask(r.run_id);
  } catch (e) {
    box.innerHTML = `<div class="panel"><div class="panel-head"><h2>执行结果</h2></div>
      <div class="result-note">请求失败：${esc(e.message)}</div></div>`;
  } finally {
    delete btn.dataset.submitting;
    updateTaskRunAvailability();
    btn.textContent = taskCta(TASKPAGE.key) + ' ↗';
  }
}

function showSubmittedTask(id) {
  JOB.tab = 'all';
  location.hash = '#tasks-section';
  refreshLibraryAfterTask(id);
}

async function refreshLibraryAfterTask(id) {
  while (true) {
    await new Promise(resolve => setTimeout(resolve, 3000));
    let result;
    try { result = await api('/api/task-runs/' + id); } catch { return; }
    if (!result.task) return;
    if (['queued', 'running'].includes(result.task.status)) continue;
    if (result.task.status === 'error' || result.task.result?.data?.work_collection_error) loadRuntimeStatus();
    if (location.hash === '#library-section') await loadLibrary();
    return;
  }
}
function closeDrawer() { $('#drawer').classList.remove('on'); $('#drawerMask').classList.remove('on'); }
function collectForm() {
  const out = {};
  $('#taskForm').querySelectorAll('input,textarea,select').forEach(el => {
    if (el.type === 'checkbox') out[el.name] = el.checked;
    else if (el.type === 'number') out[el.name] = el.value === '' ? 0 : Number(el.value);
    else out[el.name] = el.value;
  });
  return out;
}
async function runTask() {
  if (!S.current) return;
  const unavailable = unavailableTaskReason(S.current.key, true);
  if (unavailable) { toast(unavailable); return; }
  const btn = $('#btnRun'); btn.disabled = true;
  btn.innerHTML = '<span class="spinner"></span>执行中';
  $('#drawerResult').innerHTML = '<div class="result-box">正在执行…</div>';
  try {
    const r = await post('/api/tasks/enqueue', { key: S.current.key, params: collectForm() });
    if (!r.ok) { $('#drawerResult').innerHTML = `<div class="result-note">执行失败：${esc(r.error || '')}</div>`; return; }
    closeDrawer();
    showSubmittedTask(r.run_id);
  } catch (e) { $('#drawerResult').innerHTML = `<div class="result-note">请求失败：${esc(e.message)}</div>`; }
  finally { btn.disabled = false; btn.textContent = '开始执行'; }
}

/* ---------- result renderers ---------- */
const collectionServicePattern = /(?:https?:\/\/)?(?:(?:api|user|www)\.)?(?:data[\s_-]*x[\s_-]*api|ok[\s_-]*data|tik[\s_-]*hub|well[\s_-]*byte|red[\s_-]*fox)(?:\.[a-z]{2,}|[_-]|(?=$|[^a-z0-9]))(?:\/[^\s，。；、）]*)?|数井|红狐/gi;
const collectionSourceField = /^(?:来源|数据来源|数据源|查询来源|采集来源|接口商|source|provider|data_source|search_source|field_sources|sources)$/i;
const collectionDisplayText = value => String(value ?? '').replace(collectionServicePattern, '采集服务')
  .replace(/采集服务(?:\s*[/+、，及和]\s*采集服务)+/g, '采集服务');
const reportEsc = value => esc(collectionDisplayText(value));

function reportSummary(value) {
  return String(value ?? '').split('；')
    .map(line => line.replace(/(^|[。！？]\s*)\s*(?:数据源|数据来源)\s*[:：].*$/, '$1'))
    .filter(line => line.trim()).map(collectionDisplayText).join('；').trim();
}

function reportViewData(value) {
  if (Array.isArray(value)) return value.map(reportViewData);
  if (typeof value === 'string') return collectionDisplayText(value);
  if (!value || typeof value !== 'object') return value;
  return Object.fromEntries(Object.entries(value)
    .filter(([key]) => !collectionSourceField.test(key) && collectionDisplayText(key) === key
      && !['raw', 'raw_json', 'search_field_sources'].includes(key))
    .map(([key, item]) => [key, reportViewData(item)]));
}

function statsHtml(stats) {
  const fields = Object.entries(stats || {}).flatMap(([label, value]) => {
    if (collectionSourceField.test(label) || collectionDisplayText(label) !== label) return [];
    if (label === '各来源取数耗时') {
      const durations = [...String(value).matchAll(/(\d+(?:\.\d+)?)\s*秒/g)];
      const total = durations.reduce((sum, entry) => sum + Number(entry[1]), 0);
      return durations.length ? [['取数耗时', total.toFixed(1) + ' 秒']] : [];
    }
    return [[label, value]];
  });
  if (!fields.length) return '';
  return box('统计', '<div class="kv">' + fields.map(([label, value]) =>
    `<div><div class="k">${esc(label)}</div><div class="v">${reportEsc(value)}</div></div>`).join('') + '</div>');
}

const box = (title, inner) => `<div class="result-box"><h4>${esc(title)}</h4>${inner}</div>`;
const pre = v => `<pre>${esc(typeof v === 'string' ? v : JSON.stringify(v, null, 2))}</pre>`;
const list = arr => `<ul class="list">${(arr || []).map(x => `<li>${esc(typeof x === 'string' ? x : JSON.stringify(x))}</li>`).join('')}</ul>`;
function tableHtml(columns, rows, workIds) {
  if (!rows || !rows.length) return '<div class="empty">暂无数据</div>';
  const keys = columns || Object.keys(rows[0]);
  const visible = keys.map((key, index) => ({key, index}))
    .filter(({key}) => !collectionSourceField.test(key) && collectionDisplayText(key) === key);
  const head = visible.map(({key}) => `<th>${esc(key)}</th>`).join('');
  const body = rows.map((r, rowIndex) => {
    const workId = Number(Array.isArray(workIds) ? workIds[rowIndex] : workIds?.[r['链接']]);
    return '<tr>' + visible.map(({key, index}) => {
      const value = Array.isArray(r) ? r[index] : r[key];
      const candidate = ['链接', '主页'].includes(key) ? externalWorkUrl(value) : '';
      const url = collectionDisplayText(candidate) === candidate ? candidate : '';
      const label = reportEsc(key === '播放口径' && value === '数据源提供' ? '已获取' : value);
      let content = label;
      if (['作品', '视频', '标题', '作品标题'].includes(key) && workId > 0) {
        content = `<button type="button" class="link-btn" data-open-post="${workId}">${label}</button>`;
      } else if (key === '报告 ID' && Array.isArray(workIds) && workId > 0 && Number(value) > 0) {
        content = `<button type="button" class="link-btn" data-open-post="${workId}" data-copy-report-id="${Number(value)}">查看报告</button>`;
      } else if (url) {
        content = `<a class="home-link" href="${esc(url)}" target="_blank" rel="noopener noreferrer">${key === '主页' ? '打开主页' : '打开原作品'} ↗</a>`;
      }
      return `<td title="${label}">${content}</td>`;
    }).join('') + '</tr>';
  }).join('');
  return `<div style="overflow:auto"><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}
function noticeBar(n) {
  if (!n) return '';
  const lvl = n.level === 'error' ? 'is-error' : n.level === 'warn' ? 'is-warn' : 'is-info';
  const act = n.action === 'login'
    ? `<button class="ghost-btn" data-notice-login="1">${esc(n.action_label || '打开登录浏览器')}</button>`
    : n.action === 'open' && collectionDisplayText(n.action_url) === String(n.action_url ?? '')
      ? `<button class="ghost-btn" data-notice-open="${esc(n.action_url || '')}">${reportEsc(n.action_label || '打开页面')}</button>`
      : '';
  return `<div class="notice ${lvl}"><div class="notice-body">
    <strong>${reportEsc(n.title)}</strong>${n.body ? `<p>${esc(reportSummary(n.body))}</p>` : ''}
  </div>${act}</div>`;
}
function renderResult(d) {
  if (!d) return '<div class="empty">无结果</div>';
  return noticeBar(d.notice) + renderResultBody(d);
}
function musicChartHtml(data, inBatch = false) {
  if (!['douyin','dataxapi','wellbyte'].includes(data.music_source)) {
    return '<p class="muted">这份历史榜单暂不可用。</p>';
  }
  const preview = !inBatch && hotWorksHtml(data.preview_works,
    data.preview_song ? data.preview_song + ' · 关联视频' : '榜单关联视频');
  const batchId = data.batch_id || data.preview_batch_id;
  const entry = !inBatch && batchId ? '<p><button class="primary-btn" data-gobatch="' + Number(batchId)
    + '">打开作品批次</button></p>' : '';
  return '<div class="panel"><h2>历史音乐榜</h2>'
    + '<p class="muted">' + reportEsc(data.note)
    + '</p>' + (data.preview_note ? '<p class="muted">' + reportEsc(data.preview_note) + '</p>' : '')
    + '<ol class="list">' + (data.rows || []).map(row => {
      const artist = row['歌手'] || '', id = row['音乐ID'] || '';
      const metric = row['榜单热度'] ?? row['使用量'];
      const record = (data.song_coverage || []).find(item => id ? item.music_id === id : item.song === row['歌曲']);
      const coverage = record ? ' · ' + (record.count ? record.count + ' 条匹配'
        : record.error === 'NOT_CHECKED' ? '待采集' : record.error ? '采集未完成' : '暂无近 7 天匹配') : ' · 待采集';
      const works = (record?.post_ids || []).map((pid, i) => ' <button class="ghost-btn" data-open-post="' + Number(pid) + '">查看视频 ' + (i + 1) + '</button>').join('');
      return '<li value="' + Number(row['排名']) + '"><strong>' + esc(row['歌曲']) + '</strong>'
        + (artist ? ' · ' + esc(artist) : '')
        + (metric == null ? '' : ' · ' + (row['榜单热度'] == null ? '使用量 ' : '热度 ') + fmt(metric))
        + coverage + works + '</li>';
    }).join('') + '</ol>' + (preview || '') + entry + '</div>';
}
function renderResultBody(d) {
  return renderResultMain(d) + (d?.comment_evidence ? commentSampleHtml(d.comment_evidence.samples, d.comment_evidence) : '');
}

const playEstimateNote = '部分播放量按互动数据估算，仅供参考。';

function renderResultMain(d) {
  if (d.music_chart) return musicChartHtml(d);
  switch (d.view) {
    case 'text': {
      let html = (d.batch_id ? '<p><button class="primary-btn" data-gobatch="' + Number(d.batch_id)
        + '">打开已保存批次</button></p>' : '') + '<div class="result-box">' + pre(reportSummary(d.body)) + '</div>';
      html += statsHtml(d.stats);
      return html;
    }
    case 'table': {
      let html = d.batch_id ? `<p><button class="primary-btn" data-gobatch="${Number(d.batch_id)}">打开内容库，查看封面和视频</button></p>` : '';
      if (d.topic_batches?.length) html += `<div class="hot-word-actions">${d.topic_batches.filter(x => x.batch_id).map(x => `<button class="ghost-btn" data-gobatch="${Number(x.batch_id)}">${esc(x.word)} · ${Number(x.matched)} 条作品</button>`).join('')}</div>`;
      const table = box(collectionDisplayText(d.title) || '结果', tableHtml(d.columns, d.rows, d.work_ids));
      html += table + hotWorksHtml(d.hot_works);
      if (d.keyword_coverage?.length) {
        const breakdown = d.keyword_coverage.map(row => ({
          '关键词': row.keyword, '合格候选': row.eligible, '最终收录': row.included,
          '状态': row.status
        }));
        html += box('各关键词查询结果', tableHtml(['关键词', '合格候选', '最终收录', '状态'], breakdown));
      }
      html += statsHtml(d.stats);
      if (d.keywords && d.keywords.length) html += box('高频语义', `<div class="muted">${d.keywords.map(k => `<span class="pill">${esc(k)}</span>`).join('')}</div>`);
      if (d.play_estimated) html += `<p class="muted play-estimate-note">${playEstimateNote}</p>`;
      return html;
    }
    case 'cards': return box(d.title || '选题', '<div class="topic-grid">' + (d.items || []).map(t =>
      '<div class="topic-card"><div class="row"><h3>' + esc(t.title) + '</h3><span class="score">' + esc(t.score ?? '')
      + '</span></div><div class="meta">' + esc(t.type || '') + '</div><p>' + esc(t.angle || '') + '</p>'
      + (t.hook ? '<p class="hook">' + esc(t.hook) + '</p>' : '')
      + (t.references?.length ? '<details><summary>参考作品 ' + t.references.length + ' 条</summary>'
        + tableHtml(['作品', '原链接'], t.references.map(row => [row.title, row.url])) + '</details>' : '')
      + (t.id ? '<button type="button" class="ghost-btn" data-open-topic="' + Number(t.id) + '">查看详情</button> '
        + '<button class="primary-btn" data-write-topic="' + Number(t.id)
        + '" data-topic-title="' + esc(t.title) + '">用此选题写文案</button>' : '')
      + '</div>').join('') + '</div>');
    case 'copy_analysis': {
      let html = box('开场钩子', pre([d.hook, d.hook_type].filter(Boolean).join(' · ')));
      if (d.analysis_points?.length) html += box('六点原文拆解', copyPointsHtml(d.analysis_points));
      if (d.transcript && d.source?.type !== 'manual') html += '<details><summary>查看分析使用的文案</summary>' + pre(d.transcript) + '</details>';
      if (Array.isArray(d.structure)) html += box('内容结构', tableHtml(['阶段', '作用', '原文'],
        d.structure.map(row => [row.phase, row.function, row.quote])));
      if (d.emotion_curve || d.info_density) html += box('节奏与信息密度', pre([d.emotion_curve, d.info_density].filter(Boolean).join('\n')));
      if (d.golden_lines?.length) html += box('值得参考的表达', list(d.golden_lines));
      if (d.reusable?.length) html += box('可复用的创作动作', list(d.reusable));
      if (d.risks?.length) html += box('需要核对的内容', list(d.risks));
      return html;
    }
    case 'script': {
      let h = Array.isArray(d.variants) && d.variants.length ? box('改写版本',
        '<div class="copy-variants">' + d.variants.map((item, index) =>
          '<details' + (index === 0 ? ' open' : '') + '><summary>' + esc(item.title) + '</summary>'
          + (item.use ? '<p class="muted">' + esc(item.use) + '</p>' : '')
          + '<button type="button" class="ghost-btn" data-copy-variant>复制此稿</button>'
          + pre(item.body) + '</details>').join('') + '</div>')
        : box(d.title_label || '成稿', `<h3 style="font-size:15px;margin-bottom:8px">${esc(d.title || '')}</h3><pre>${esc(d.body || '')}</pre>`);
      if (d.titles && d.titles.length) h += box('备选标题', list(d.titles));
      if (d.shot_card) h += box('逐镜拍摄卡', pre(d.shot_card));
      if (d.references?.length) h += box('参考作品', tableHtml(['作品', '原链接'], d.references.map(row => [row.title, row.url])));
      if (d.report_id && d.report_document?.markdown) h += '<p><button class="ghost-btn" data-script-archive="' +
        Number(d.report_id) + '">打开 Markdown 报告</button></p>';
      if (d.script_id) h += '<p><a class="ghost-btn" href="#pipeline-section">打开创作流水线</a></p>';
      if (d.batch_id) h += '<p><button class="ghost-btn" data-gobatch="' + Number(d.batch_id) + '">返回分镜批次</button></p>';
      if (d.changes && d.changes.length) h += box('改动说明', list(d.changes));
      if (d.checks && d.checks.length) h += box('自检', `<ul class="list small">${d.checks.map(c =>
        `<li>${esc(typeof c === 'string' ? c : JSON.stringify(c))}</li>`).join('')}</ul>`);
      return h;
    }
    case 'report': {
      const m = d.metrics || {};
      let h = d.batch_id ? `<p><button class="ghost-btn" data-gobatch="${Number(d.batch_id)}">查看批次与报告</button></p>` : '';
      h += box('综合结论', `<div class="kv" style="margin-bottom:12px">
        <div><div class="k">账号评分</div><div class="v">${esc(d.score ?? '—')}</div></div>
        <div><div class="k">样本数</div><div class="v">${esc(m.count ?? '—')}</div></div>
        <div><div class="k">平均点赞</div><div class="v">${esc(m.avg_likes ?? '—')}</div></div>
        <div><div class="k">互动率</div><div class="v">${m.avg_engagement_rate == null ? '—' : esc(m.avg_engagement_rate) + '%'}</div></div>
        <div><div class="k">稳定性</div><div class="v" style="font-size:13px">${esc(m.stability_label ?? '—')}</div></div></div>
        <p class="muted" style="font-size:12.5px;line-height:1.7">${esc(d.summary || '')}</p>`);
      if (d.positioning) h += box('定位与人群', pre(typeof d.positioning === 'object'
        ? Object.entries(d.positioning).map(([k, v]) => `${k}：${v}`).join('\n') : d.positioning));
      if (d.topic_structure) h += box('选题结构', Array.isArray(d.topic_structure)
        ? tableHtml(['方向', '权重', '依据'], d.topic_structure.map(x =>
          [x.direction || x.directionName || '', x.weight ?? '', x.evidence || x.sample_hint || '']))
        : pre(d.topic_structure));
      if (d.hooks) h += box('开场与标题线索', `<p class="muted">根据可用文本分析；缺少带时间戳的口播时，无法确认是否出现在前 3 秒。</p>` + tableHtml(['线索', '类型', '点赞', '说明'],
        (Array.isArray(d.hooks) ? d.hooks : []).map(x => [x.title || '', x.type || '', x.likes ?? '', x.why || ''])));
      if (d.content_skeleton) h += box('内容结构骨架', Array.isArray(d.content_skeleton)
        ? tableHtml(['阶段', '作用', '手法'], d.content_skeleton.map(x =>
          [x.phase || x.rank || '', x.function || x.title || '', x.technique || x.skeleton || x.hook || '']))
        : pre(d.content_skeleton));
      if (d.interaction) h += box('互动与转化', pre(typeof d.interaction === 'object'
        ? Object.entries(d.interaction).map(([k, v]) => `${k}：${v}`).join('\n') : d.interaction));
      if (d.monetization) h += box('变现路径', pre(d.monetization));
      if (d.reusable_actions) h += box('可复用动作', list(d.reusable_actions));
      if (d.top_posts) h += box('高赞样本', tableHtml(['作品', '点赞', '评论', '链接'],
        d.top_posts.map(x => [x.title, x.likes, x.comments, x.url]).slice(0, 8)));
      if (d.warnings && d.warnings.length) h += `<div class="result-note">${d.warnings.map(esc).join('<br>')}</div>`;
      return h;
    }
    case 'review': {
      let h = box('复盘结论', (d.scope ? '<p class="muted">' + esc(d.scope) + ' · ' + esc(d.since)
        + ' 起 · ' + Number(d.count || 0) + ' 条</p>' : '') + pre(d.summary || ''));
      const t = d.totals || {};
      if (Object.keys(t).length) h += box('总量', `<div class="kv">${Object.entries(t).map(([k, v]) =>
        `<div><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`).join('')}</div>`);
      if (d.by_topic && d.by_topic.length) h += box('按选题分组', tableHtml(
        ['分组', '条数', '均播放', '均互动', '涨粉'],
        d.by_topic.map(x => [x.tag, x.count, x.avg_plays, x.avg_engagement, x.follows])));
      if (d.account_history?.length) h += box('账号快照',
        (typeof d.account_follower_delta === 'number' ? '<p>快照期间粉丝变化 '
          + esc(d.account_follower_delta) + '</p>' : '')
        + tableHtml(['快照日期', '粉丝', '累计获赞', '公开作品数'],
          d.account_history.map(row => [row.at.slice(0, 10), row.followers, row.total_likes, row.aweme_count])));
      if (d.trend?.length) h += box('发布节奏', tableHtml(['日期', '作品数', '点赞'],
        d.trend.map(row => [row.date, row.count, row.likes])));
      if (d.references?.length) h += box('高赞作品', tableHtml(['作品', '日期', '点赞', '链接'],
        d.references.map(row => [row.title, row.publish_date, row.likes, row.url])));
      if (d.advice && d.advice.length) h += box('下一步行动', list(d.advice));
      if (d.risks && d.risks.length) h += `<div class="result-note">${d.risks.map(esc).join('<br>')}</div>`;
      return h;
    }
    case 'shotfilm': {
      const sh = d.shots || [], m = d.meta || {};
      let h = box('分镜分析完成', `<div class="kv">
        <div><div class="k">镜头数</div><div class="v">${sh.length}</div></div>
        <div><div class="k">时长</div><div class="v">${esc(m.duration)}s</div></div>
        <div><div class="k">切镜阈值</div><div class="v">${esc(m.cut_threshold)}</div></div>
        <div><div class="k">采样帧</div><div class="v">${esc(m.sampled_frames)}</div></div></div>
        <p class="muted" style="margin-top:12px;line-height:1.7">${esc(d.note || '')}</p>`);
      h += `<div class="filmstrip">${sh.map(s => `<div class="filmcard">
        <img src="/${esc(s.frame)}" onerror="this.style.opacity=.2" alt="">
        <div class="fb"><div class="ft">${shotTc(s.start)}–${shotTc(s.end)} · 第 ${s.idx} 镜 · ${s.duration}s</div>
        <div class="fd">${esc(shotVisual(s))}<br>${esc(s.subtitle || '这一镜没有口播')}</div>
        <div class="fs">${esc(shotRole(s, s.idx, sh.length))}</div></div></div>`).join('')}</div>`;
      h += box(`分镜报告 · ${(d.sections || []).length} 节`,
        `<pre>${esc((d.report || '').slice(0, 3000))}</pre>`);
      h += `<button class="primary-btn" data-gobatch="${d.batch_id}">打开分镜批次（胶片条 / 表格 / 全文报告）</button>`;
      return h;
    }
    case 'shots': {
      const m = d.meta || {};
      let h = box('视频元数据', `<div class="kv">
        <div><div class="k">时长</div><div class="v">${esc(m.duration)}s</div></div>
        <div><div class="k">分辨率</div><div class="v" style="font-size:13px">${esc(m.width)}×${esc(m.height)}</div></div>
        <div><div class="k">镜头数</div><div class="v">${esc((d.shots || []).length)}</div></div>
        <div><div class="k">切镜阈值</div><div class="v">${esc(m.cut_threshold)}</div></div>
        <div><div class="k">采样帧</div><div class="v">${esc(m.sampled_frames)}</div></div></div>
        <p class="muted" style="margin-top:11px">${esc(d.note || '')}</p>`);
      h += `<div class="shots-grid">${(d.shots || []).map(s => `<div class="shot">
        <img src="/${esc(s.frame)}" alt="镜 ${s.idx}" loading="lazy">
        <div class="body"><div class="n">镜 ${s.idx} · ${s.start}s – ${s.end}s · ${s.duration}s</div>
        <div class="d">${esc(s.motion)}<br>${esc(s.description)}<br>${esc(s.subtitle || '字幕：待补')}</div>
        <div class="p">${esc(s.prompt)}</div></div></div>`).join('')}</div>`;
      return h;
    }
    case 'json': {
      if (d.hook !== undefined || d.structure) {
        let h = box('前 3 秒钩子', `<div class="quote">${esc(d.hook || '')}</div>
          <div class="muted" style="margin-top:8px;font-size:11.5px">钩子类型：${esc(d.hook_type || '—')}
          · 情绪曲线：${esc(d.emotion_curve || '—')} · 信息密度：${esc(d.info_density || '—')}</div>`);
        if ((d.structure || []).length) h += box('结构拆解', tableHtml(
          ['阶段', '作用', '原文片段'],
          d.structure.map(x => [x.phase || '', x.function || '', x.quote || ''])));
        if ((d.golden_lines || []).length) h += box('可复用金句', list(d.golden_lines));
        if ((d.reusable || []).length) h += box('可迁移动作', list(d.reusable));
        if ((d.risks || []).length) h += `<div class="result-note">${d.risks.map(esc).join('<br>')}</div>`;
        return h;
      }
      const payload = reportViewData(d.payload ?? d);
      if (payload && typeof payload === 'object' && !Array.isArray(payload)) {
        return box(d.title || '结构化结果', `<div class="kv">${Object.entries(payload)
          .filter(([k]) => k !== 'view' && k !== 'title')
          .map(([k, v]) => `<div><div class="k">${esc(k)}</div>
            <div class="v" style="font-size:12px;word-break:break-word">${esc(typeof v === 'object' ? JSON.stringify(v, null, 1) : v)}</div></div>`)
          .join('')}</div>`);
      }
      return box(d.title || '结构化结果', pre(payload));
    }
    default: return box('结果', pre(reportViewData(d)));
  }
}
function bindResultActions(d) {
  if (!d) return;
  if (d.view === 'cards' && d.items && d.items.length) toast(`已入库 ${d.items.length} 条选题`);
}

function formatPlayRate(value, plays) {
  if (value == null || value === '' || !Number.isFinite(Number(value)) || value < 0
      || !Number.isFinite(Number(plays)) || !(plays > 0)) return null;
  return (value / plays * 100).toFixed(2) + '%';
}

function hotWorksHtml(works, title = '榜单关联视频') {
  if (!works?.length) return '';
  const count = value => value == null ? '—' : fmtShort(value);
  const rate = (value, plays) => formatPlayRate(value, plays) ?? '—';
  return '<section class="board-works"><div class="panel-head"><h3>' + esc(title) + '</h3><span class="muted">'
    + works.length + ' 条</span></div><div class="hot-work-strip">' + works.map(work => {
    const duration = Math.floor(Number(work.duration) || 0);
    const metrics = [['播放', count(work.plays || null)], ['点赞率', rate(work.likes, work.plays)], ['点赞', count(work.likes)],
      ['评论', count(work.comments)], ['收藏', count(work.collects)], ['分享', count(work.shares)],
      ['作者粉丝', count(work.followers)], ['时长', duration ? Math.floor(duration / 60) + ':' + String(duration % 60).padStart(2, '0') : '—']];
    if (typeof work.follows === 'number') metrics.push(['作品涨粉', count(work.follows)], ['涨粉率', rate(work.follows, work.plays)]);
    return '<button type="button" class="hot-work" data-open-post="' + Number(work.id) + '"><span class="board-work-cover">'
      + (work.cover ? coverImg(work.cover, '', work.url, '', true) : '<span>封面未提供</span>') + '</span>'
      + '<span class="board-work-info"><strong>' + esc(work.title || '抖音作品') + '</strong>'
      + (work.author || work.hot_word ? '<span class="board-work-context">' + esc([work.author, work.hot_word].filter(Boolean).join(' · ')) + '</span>' : '')
      + '<span class="board-work-metrics">' + metrics.map(([key, value]) =>
        '<span><span>' + esc(key) + '</span><b>' + esc(value) + '</b></span>').join('') + '</span></span></button>';
  }).join('') + '</div></section>';
}

/* ---------- data sections ---------- */
const stat = (k, v) => `<div class="stat"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`;
const fmt = n => Number(n || 0).toLocaleString('zh-CN');
const fmtMetric = n => n == null ? '未提供' : fmt(n);
const DASH = { metric: 'plays', request: 0 };

const homePostPath = (limit, owner = DASH.owner || HOME.data?.owner_id || 0) =>
  '/api/posts?account_id=' + owner + '&limit=' + limit;

async function loadDashboard(tab = 'perf') {
  const request = ++DASH.request;
  const works = tab === 'works';
  const status = $(works ? '#dashWorksStatus' : '#homeDashStatus');
  status.textContent = '正在读取作品数据…';
  if (works) $('#dashWorksTable').textContent = '';
  else $('#homeDashData').hidden = true;
  try {
    const identity = await api(WORKSPACE_API + '/identity');
    const owner = identity.workspace_id;
    if (request !== DASH.request) return;
    DASH.owner = owner;
    if (!owner) {
      status.textContent = '绑定抖音账号后可查看作品分析与明细。';
      return;
    }
    if (works) {
      const posts = await api(homePostPath(200, owner));
      if (request !== DASH.request) return;
      if (!posts.ok) throw Error();
      renderDashWorks(posts.rows || []);
    } else {
      const hot = api('/api/hot/search?limit=20').catch(() => null);
      const data = await api('/api/dashboard?metric=' + DASH.metric + '&account_id=' + owner);
      if (request !== DASH.request) return;
      if (!data.ok) throw Error();
      renderDash(data);
      $('#homeDashData').hidden = false;
      hot.then(result => { if (result?.ok && request === DASH.request) renderDashHot(result); });
    }
    status.textContent = '';
  } catch {
    if (request === DASH.request) status.textContent = '作品数据读取失败，点「刷新数据」重试。';
  }
}

function renderDashHot(hot) {
  const list = $('#dashHotList');
  if (!list) return;
  const rows = (hot && hot.rows) || [];
  $('#dashHotAt').textContent = rows.length ? [reportSummary(hot.note), hot.age].filter(Boolean).join(' · ') : '';
  $('#dashHotNote').textContent = rows.length
    ? '从 douyin.com/hot 同步的当前榜单，按热度排序；点条目可复制话题名。'
    : '还没同步过热搜。点右下「同步热搜」，会用本地浏览器打开抖音热搜页抓当前榜单。';
  list.innerHTML = rows.map(x => `<div class="hot-row" data-word="${esc(x.word)}">
      <span class="hot-rank ${x.rank <= 3 ? 'top' : ''}">${x.rank}</span>
      <span class="hot-word">${esc(x.word)}</span>
      <span class="hot-value">${x.hot_value ? fmtShort(x.hot_value) : ''}</span>
    </div>`).join('') || '<div class="empty">暂无热搜数据</div>';
  list.querySelectorAll('.hot-row').forEach(r => r.onclick = () => {
    navigator.clipboard.writeText('#' + r.dataset.word).then(() => toast('已复制话题：' + r.dataset.word));
  });
  const b = $('#btnSyncHot');
  if (b) b.onclick = async () => {
    b.disabled = true; b.textContent = '同步中…';
    const r = await post('/api/hot/search/sync', { limit: 30 });
    b.disabled = false; b.textContent = '同步热搜';
    if (r.ok) { toast(`热搜已更新 · ${r.count} 条`); renderDashHot({ rows: r.rows, at: r.at, age: '刚刚', note: '抖音网页版热搜榜' }); }
    else toast('热搜同步失败：' + (r.hint || r.error || ''));
  };
}

function renderDash(d) {
  $('#dashSub').textContent = d.play_estimated ? '' : (d.metric_note || '');
  $('#kpiRow').innerHTML = (d.kpis || []).map(k => `<div class="kpi">
    <div class="k">${esc(k.label)}</div><div class="v">${esc(k.value)}<span class="u">${esc(k.unit)}</span></div>
    <div class="s">${esc(k.sub)}</div></div>`).join('');
  const playOff = d.play_available === false;
  const playEst = d.play_estimated === true;
  $('#metricTabs').innerHTML = (d.tabs || []).map(t => {
    const off = playOff && t.key === 'plays';
    const est = playEst && t.key === 'plays';
    const tail = off ? '（不可用）' : '';
    return `<button data-m="${t.key}" class="${t.key === d.metric ? 'on' : ''}${off ? ' off' : ''}${est ? ' est' : ''}"
      ${off ? 'title="抖音网页版不返回播放量"' : (est ? 'title="抖音不公开播放量：点赞×系数 的估算值"' : '')}>${esc(t.label)}${tail}</button>`;
  }).join('');
  $('#metricTabs').querySelectorAll('button').forEach(b => b.onclick = () => {
    if (playOff && b.dataset.m === 'plays') {
      toast('抖音网页版不返回播放量，看点赞量更准');
      return;
    }
    DASH.metric = b.dataset.m; loadDashboard();
  });

  $('#topHeading').textContent = d.metric_label + ' · Top 5';
  $('#topDesc').textContent = `按${d.metric_label}降序排列：${d.sample_size} 条作品，点击卡片查看原始记录。`;
  $('#top5Grid').innerHTML = (d.top || []).length ? d.top.map(v => `<div class="vcard" data-post="${v.id}">
    ${v.cover ? coverImg(v.cover, v.title, v.url, 'thumb', true)
        : (v.video_url ? '<video class="thumb thumb-video" src="' + esc(v.video_url) + '#t=0.3" preload="metadata" muted playsinline></video>' : '<div class="thumb-ph">无封面</div>')}
    <div class="tag">视频 · ${esc(v.publish_at || '—')}</div>
    <div class="vt">${esc(v.title || '未命名作品')}</div>
    <div class="metrics">
      <div><span>播放</span><b>${playOff ? '—' : fmt(v.plays)}</b></div><div><span>赞</span><b>${fmtMetric(v.likes)}</b></div>
      <div><span>评论</span><b>${fmtMetric(v.comments)}</b></div><div><span>收藏</span><b>${fmtMetric(v.collects)}</b></div>
      <div><span>分享</span><b>${fmtMetric(v.shares)}</b></div><div><span>时长</span><b>${esc(v.duration_text)}</b></div>
    </div>
    <div class="primary">${esc(d.metric_label)} ${esc(v.primary_text)}</div>
    <div class="track"><i style="width:${v.percent}%"></i></div></div>`).join('')
    : '<div class="empty" style="grid-column:1/-1">暂无样本，先运行「账号作品」或「多条提取」。</div>';
  $('#topPlayNote').hidden = !d.play_estimated;
  $('#topPlayNote').textContent = playEstimateNote;
  $('#top5Grid').querySelectorAll('[data-post]').forEach(c => c.onclick = () => {
    openContent(Number(c.dataset.post));
  });

  const cm = d.chart_meta || {};
  const vals = (d.chart || []).map(c => c.value);
  const lg = Math.log10(Math.max(...vals, 1) + 1) || 1;
  const pct = v => Math.max(1, Math.log10((v || 0) + 1) / lg * 100);
  $('#chartHeading').textContent = `每条作品的${d.metric_label}（按发布时间）`;
  const bars = (d.chart || []).map(c => `<div class="bar ${c.value >= (cm.hit_line || Infinity) ? 'hit' : ''}"
    style="height:${pct(c.value)}%" title="${esc(c.title)} · ${esc(c.label)}"><span>${esc((c.date || '').slice(5))}</span></div>`).join('');
  const lines = `<div class="refline" style="bottom:${pct(cm.median)}%"><em>中位数</em></div>
    <div class="refline hitline" style="bottom:${pct(cm.hit_line)}%"><em>爆款线</em></div>`;
  $('#dashChart').innerHTML = (bars || '<div class="empty" style="width:100%">暂无带发布时间的样本</div>') + lines;
  $('#chartNote').textContent = cm.note || '';
  $('#hitHeading').textContent = `爆款 · ${(d.hits || []).length} 条`;
  $('#hitDesc').textContent = playOff
    ? `点赞量达到中位数 3 倍（${d.hit_threshold}）以上。`
    : `播放达到中位数 3 倍（${d.hit_threshold}）以上。`;
  $('#hitList').innerHTML = (d.hits || []).length ? d.hits.map(h =>
    `<div class="rank-row"><span class="t">${esc(h.title)}</span><span class="n">${esc(h.value)}</span></div>`).join('')
    : '<div class="empty">样本中未出现爆款</div>';
  // 没有播放量就没法算「率」，标题如实退回绝对量
  $('#collectLeadTitle').textContent = playOff ? '收藏最多' : '收藏率最高';
  $('#collectLeadDesc').textContent = playOff
    ? '收藏数越高，说明作品越值得留着以后看。'
    : '收藏 ÷ 播放，收藏多通常是观众留着以后看的干货。';
  $('#likeLeadTitle').textContent = playOff ? '点赞最多' : '点赞率最高';
  $('#likeLeadDesc').textContent = playOff
    ? '点赞数越高，说明看过的人越愿意表态。'
    : '点赞 ÷ 播放，点赞率高说明看过的人更愿意表态。';
  const leaders = (arr, unit) => (arr || []).length ? arr.map(x =>
    `<div class="rank-row"><span class="t">${esc(x.title)}</span><span class="n">${x.percent}${unit}</span></div>`).join('')
    : '<div class="empty">暂无可对比的作品</div>';
  $('#collectLeaders').innerHTML = leaders(d.collect_leaders, playOff ? '' : '%');
  $('#likeLeaders').innerHTML = leaders(d.like_leaders, playOff ? '' : '%');
  $('#dashNote').textContent = (d.note ? d.note + ' ' : '')
    + '图表只汇总本地已保存的记录，不推算未返回的播放、转化数据；切换指标只改变本地显示，不触发采集、转写或 AI。';
}

function renderDashWorks(posts) {
  $('#dashWorksTable').innerHTML = posts.length
    ? tableHtml(['ID', '标题', '播放', '点赞', '评论', '收藏', '发布时间'],
      posts.map(x => [x.id, x.title || '未命名作品', x.plays || '—', x.likes, x.comments, x.collects, x.publish_at]))
    : '<p class="muted">当前账号还没有作品记录。</p>';
}

/* ---------- 运营资料 ---------- */
const PROF = { rows: [], steps: [], cur: null, step: 0, tab: 'bind', syncing: false, auto: null, account: null, request: 0 };
let liveTimer = null;

const fmtShort = n => {
  n = Number(n || 0);
  if (n >= 1e8) return (n / 1e8).toFixed(2) + ' 亿';
  if (n >= 1e4) return (n / 1e4).toFixed(1) + ' 万';
  return n.toLocaleString('zh-CN');
};
const fmtTime = s => (s || '').replace('T', ' ').slice(0, 16);

async function loadAccounts() {
  const request = ++PROF.request;
  const [r, live] = await Promise.all([
    api('/api/profiles'),
    api('/api/accounts/live').catch(() => null),
  ]);
  if (request !== PROF.request) return;
  if (!r.ok) throw Error(r.error || '运营资料读取失败');
  if (Number.isInteger(PROF.owner) && PROF.owner !== r.owner_id) {
    PROF.cur = null;
    PROF.step = 0;
  }
  PROF.owner = r.owner_id;
  PROF.account = live?.account?.id === PROF.owner ? live.account : null;
  PROF.rows = r.rows || [];
  PROF.steps = r.steps || [];
  const sel = $('#profileSelect');
  sel.innerHTML = PROF.rows.length
    ? PROF.rows.map(x => `<option value="${x.id}">${esc(x.name || '未命名账号')}</option>`).join('')
    : '<option value="0">还没有账号资料，点右上「新增账号资料」</option>';
  if (!PROF.cur) {
    PROF.cur = PROF.rows.length ? PROF.rows[0]
      : { id: 0, name: '', homepage: liveAccount()?.homepage || '', has_cookie: false, answers: {}, draft: {} };
  }
  if (PROF.cur && PROF.rows.some(x => x.id === PROF.cur.id)) {
    PROF.cur = PROF.rows.find(x => x.id === PROF.cur.id);
    sel.value = String(PROF.cur.id);
  }
  renderProfile();
  maybeAutoSync();
}

function liveAccount() {
  if (!(PROF.owner > 0)) return null;
  return [PROF.account, PROF.cur?.account, HOME.data?.account].find(account => account?.id === PROF.owner) || null;
}

// 登录态查得比较重（要读 cookie jar / 走 CDP），所以缓存 30 秒，操作后强制刷新。
const LIVE_LOGIN = { at: 0, known: false, loggedIn: false, pending: null };

async function refreshLiveLogin(force = false) {
  if (!force && LIVE_LOGIN.pending) return LIVE_LOGIN.pending;
  if (!force && Date.now() - LIVE_LOGIN.at < 30000) { applyLiveButtons(); return LIVE_LOGIN; }
  LIVE_LOGIN.pending = api('/api/accounts/login-state')
    .then(s => {
      LIVE_LOGIN.known = Boolean(s && s.known);
      LIVE_LOGIN.loggedIn = Boolean(s && s.logged_in);
      LIVE_LOGIN.at = Date.now();
      applyLiveButtons();
      return s;
    })
    .catch(() => null)
    .finally(() => { LIVE_LOGIN.pending = null; });
  return LIVE_LOGIN.pending;
}

function applyLiveButtons() {
  const syncButton = $('#btnSyncAccount');
  const bound = PROF.owner > 0;
  const loggedIn = LIVE_LOGIN.loggedIn;
  $('#pfLogout').hidden = !bound;
  if (!syncButton.disabled) {
    syncButton.textContent = bound ? '同步抖音数据' : (loggedIn ? '绑定并同步' : '打开抖音并同步');
  }
}

function renderLiveAccount() {
  const a = liveAccount();
  void refreshLiveLogin();
  applyLiveButtons();
  const stats = $('#pfLiveStats'), trend = $('#pfLiveTrend');
  const av = $('#pfAvatar'), badge = $('#pfLiveBadge');
  if (!a) {
    av.innerHTML = '<span>抖音</span>';
    $('#pfLiveName').textContent = '还没有绑定抖音号';
    badge.className = 'live-badge off'; badge.textContent = '未同步';
    $('#pfLiveSub').textContent = '扫码登录后自动绑定并同步。';
    $('#pfLiveSig').textContent = '';
    stats.innerHTML = '<div class="live-empty">绑定后可查看粉丝、获赞和作品表现。</div>';
    trend.innerHTML = '';
    return;
  }
  av.innerHTML = a.avatar ? `<img src="${esc(a.avatar)}" alt="" referrerpolicy="no-referrer">` : '<span>抖音</span>';
  $('#pfLiveName').textContent = a.nickname || '未命名账号';
  const bad = a.last_sync_status === 'error';
  badge.className = 'live-badge' + (bad ? ' err' : '');
  badge.textContent = bad ? accountSyncLabel(a.last_sync_error) : '已同步';
  const idBits = [];
  if (a.unique_id) idBits.push('抖音号 ' + a.unique_id);
  if (a.ip_location) idBits.push(a.ip_location);
  else if (a.city) idBits.push(a.city);
  idBits.push('主页作品 ' + fmtShort(a.aweme_count) + ' 条');
  $('#pfLiveSub').textContent = idBits.join(' · ');
  $('#pfLiveSig').textContent = a.signature || '';
  $('#pfLiveSig').style.display = a.signature ? '' : 'none';

  const d = a.delta || {};
  // 没变化就不显示 0，避免每格都是噪音
  const delta = (v, label) => (!v ? '' :
    `<em class="${v < 0 ? 'down' : ''}">${v > 0 ? '+' : ''}${fmtShort(v)} ${label}</em>`);
  stats.innerHTML = [
    `<div class="live-stat"><b>${esc(a.followers_text || fmtShort(a.followers))}</b><span>粉丝</span>
       ${delta(d.followers, '较上次')}</div>`,
    `<div class="live-stat"><b>${esc(a.total_likes_text || fmtShort(a.total_likes))}</b><span>主页获赞</span>
       ${delta(d.total_likes, '较上次')}</div>`,
    `<div class="live-stat"><b>${esc(a.aweme_count_text || fmtShort(a.aweme_count))}</b><span>作品数</span>
       ${delta(d.aweme_count, '较上次')}</div>`,
    `<div class="live-stat"><b>${a.works_synced || 0}</b><span>已同步作品</span>
       <em>近 30 天发 ${a.works_30d || 0} 条</em></div>`,
    `<div class="live-stat"><b>${esc(a.avg_likes_text || fmtShort(a.avg_likes))}</b><span>作品平均赞</span>
       ${a.top_like_text ? '<em>最高 ' + esc(a.top_like_text) + '</em>' : ''}</div>`,
    `<div class="live-stat"><b>${esc(a.sync_age || '—')}</b><span>上次同步</span>
       <em>${esc(fmtTime(a.last_sync_at))}</em></div>`,
  ].join('');

  const series = (a.series || []).filter(x => x.followers > 0);
  if (series.length >= 2) {
    const vals = series.map(x => x.followers);
    const min = Math.min(...vals), max = Math.max(...vals);
    const flat = max === min;
    const span = Math.max(1, max - min);
    const W = 600, H = 64, pad = 6;
    const pts = series.map((x, i) => {
      const px = pad + i * (W - pad * 2) / (series.length - 1);
      const py = flat ? H / 2 : H - pad - (x.followers - min) / span * (H - pad * 2);
      return px.toFixed(1) + ',' + py.toFixed(1);
    });
    trend.innerHTML = `<div class="lt-head"><span>粉丝趋势 · 每次同步记一个点（共 ${series.length} 次）</span>
      <span>${fmtShort(min)} → ${fmtShort(max)}</span></div>
      <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">
        <polyline points="${pts.join(' ')}" fill="none" stroke="var(--green)" stroke-width="1.6"/>
        <polyline points="${pts.join(' ')}" fill="none" stroke="var(--green)" stroke-width="10"
          stroke-opacity=".08" stroke-linejoin="round"/>
      </svg>`;
  } else {
    trend.innerHTML = `<div class="lt-head"><span>粉丝趋势 · 已记 ${series.length} 次同步</span>
      <span>再同步一次就能看到变化</span></div>`;
  }
}

function updateProfileMeta() {
  const p = PROF.cur, account = liveAccount();
  $('#profileDialogAccount').textContent = p?.name || account?.nickname || '运营资料';
  $('#profileUpdated').textContent = p?.updated_at ? fmtTime(p.updated_at) : '尚未保存';
  $('#profileSynced').textContent = account?.last_sync_at ? fmtTime(account.last_sync_at) : '尚未同步';
}

function renderProfile() {
  const p = PROF.cur;
  $('#pfName').value = p ? p.name : '';
  $('#pfHome').value = p ? p.homepage : '';
  updateProfileMeta();
  renderLiveAccount();
  $('#pfHasProduct').value = (p && p.answers.has_product) || '暂时只做内容';
  $('#pfProduct').value = (p && p.answers.product) || '';
  $('#qaSteps').innerHTML = PROF.steps.map((st, i) =>
    `<button data-qstep="${i}" class="${i === PROF.step ? 'on' : ''}">${esc(st.title)}</button>`).join('');
  $('#qaSteps').querySelectorAll('[data-qstep]').forEach(b => b.onclick = () => {
    PROF.step = Number(b.dataset.qstep); renderProfile();
  });
  const st = PROF.steps[PROF.step];
  $('#qaFields').innerHTML = st ? st.questions.map(q => `<div class="field">
    <label>${esc(q.label)}</label>
    <textarea rows="4" data-qk="${esc(q.k)}" placeholder="${esc(q.ph || '')}">${esc((p && p.answers[q.k]) || '')}</textarea>
  </div>`).join('') : '';
  syncPositionChat();
  renderProfileVersions();
  renderProducts();
  // 未填写的字段只作为灰色占位提示显示，正文保持空，避免看起来像已经写进去的内容
  $('#draftFields').innerHTML = [
    ['positioning', '账号定位'], ['business', '商业定位与成交路径'],
    ['audience', '目标受众'], ['stage', '现阶段目标'],
    ['style', '表达风格'], ['cta', '行动引导'],
  ].map(([k, label]) => draftFieldHtml(k, label, (p && p.draft && p.draft[k]) || '')).join('');
  const saveP = document.querySelector('#btnSaveProduct2');
  if (saveP && !saveP.dataset.bound) { saveP.dataset.bound = '1'; saveP.onclick = saveProduct; }
  $('#btnQaPrev').disabled = PROF.step <= 0;
  $('#btnQaNext').disabled = !PROF.steps.length || PROF.step >= PROF.steps.length - 1;
}


/* 资料版本：让「不断迭代」看得见 */
async function renderProfileVersions() {
  const box = $('#profileVersionLine');
  const owner = PROF.owner;
  const res = await api('/api/profile-versions').catch(() => null);
  if (PROF.owner !== owner) return;
  const rows = res?.rows || [];
  box.hidden = !rows.length || !PROF.cur?.id;
  box.textContent = rows.length ? '版本 ' + rows[0].version : '';
  box.title = rows.map(r => '版本 ' + r.version + ' · ' + fmtTime(r.created_at)).join('\n');
}

/* 产品库：产品范围下拉、选题和写文案都能用 */
async function renderProducts() {
  const box = document.querySelector('#productList');
  if (!box) return;
  const res = await api('/api/products').catch(() => null);
  if (!res?.ok || !Array.isArray(res.rows)) {
    box.innerHTML = '<p class="muted" role="status">暂时无法读取产品。</p>'
      + '<button type="button" class="ghost-btn">重试</button>';
    box.querySelector('button').onclick = renderProducts;
    return;
  }
  const rows = res.rows;
  box.innerHTML = rows.length
    ? rows.map(p => '<div class="product-row"><div><b>' + esc(p.name) + '</b>' +
        (p.detail ? '<span>' + esc(p.detail) + '</span>' : '') + '</div>' +
        '<button type="button" class="ghost-btn" data-del-product="' + p.id + '">删除</button></div>').join('')
    : '<p class="muted">还没有产品。只做内容可以不填；有产品时填进来，选题会按产品单独匹配。</p>';
  box.querySelectorAll('[data-del-product]').forEach(b => {
    b.onclick = async () => {
      b.disabled = true;
      try {
        const result = await post('/api/products/delete', { id: Number(b.dataset.delProduct) });
        if (!result.ok) {
          toast(result.error === 'PRODUCT_NOT_FOUND' ? '产品已移除或当前账号无法删除。' : '删除产品失败，请重试。');
          return;
        }
        toast('已删除');
        await renderProducts();
      } catch {
        toast('无法确认产品删除结果，请刷新后查看。');
      } finally {
        b.disabled = false;
      }
    };
  });
}

async function saveProduct() {
  const name = document.querySelector('#productName');
  const detail = document.querySelector('#productDetail');
  if (!name || !name.value.trim()) { toast('先填产品名'); return; }
  let result;
  try {
    result = await post('/api/products/save', { name: name.value.trim(), detail: (detail?.value || '').trim() });
  } catch {
    toast('无法确认产品保存结果，请刷新后查看。');
    return;
  }
  if (!result.ok) { toast('保存产品失败，请重试。'); return; }
  name.value = ''; if (detail) detail.value = '';
  toast('产品已保存');
  renderProducts();
}

async function syncAccount(silent) {
  if (PROF.syncing) return;
  const url = ($('#pfHome').value || '').trim() || PROF.cur?.homepage || liveAccount()?.homepage || '';
  if (!url) { toast('先填抖音主页链接'); return; }
  PROF.syncing = true;
  const btn = $('#btnSyncAccount');
  btn.disabled = true; btn.textContent = '同步中…';
  $('#pfSyncMsg').textContent = '正在后台同步抖音资料。如遇采集间隔，系统会等待后重试…';
  $('#pfLiveBadge').className = 'live-badge off';
  $('#pfLiveBadge').textContent = '同步中';
  const body = { profile_id: (PROF.cur && PROF.cur.id) || 0, url, close_window: true };
  let r;
  try {
    r = await post('/api/accounts/sync', body);
  } catch (e) {
    r = { ok: false, error: '网络中断' };
  }
  PROF.syncing = false;
  btn.disabled = false; btn.textContent = '同步抖音数据';
  if (r.ok) {
    if (r.account?.id === PROF.owner) PROF.account = r.account;
    if (PROF.cur && PROF.cur.id) await loadAccounts();
    else renderProfile();
    $('#pfSyncMsg').textContent =
      `已同步 · 新增 ${r.posts.inserted} 条 / 更新 ${r.posts.updated} 条作品 · 用时 ${(r.elapsed_ms / 1000).toFixed(1)}s`
      + (r.login_window_close_attempted && !r.login_window_closed ? '。抖音窗口未能自动关闭，可手动关闭。' : '');
    if (!silent) toast('账号数据已同步');
    pollLive();
  } else {
    $('#pfSyncMsg').textContent = r.hint || ('同步失败：' + (r.error || ''));
    const waiting = ['TOO_FREQUENT', 'COLLECT_BUSY', 'SYNC_BUSY'].includes(r.error);
    $('#pfLiveBadge').className = waiting ? 'live-badge off' : 'live-badge err';
    $('#pfLiveBadge').textContent = waiting ? '稍后可同步' : '同步失败';
    if (!silent) toast(r.hint || ('同步失败：' + (r.error || '')));
  }
}

/* 服务端每 10 分钟自动同步；前端只负责把「下次同步」和「刚更新」显示出来 */
async function maybeAutoSync() {
  const sec = $('#sec-profile');
  if (!sec?.matches('.active, .home-dialog-section')) return;
  try {
    const st = await api('/api/sync/status');
    PROF.auto = st.auto || null;
    if (PROF.auto && PROF.auto.due_in != null && !PROF.syncing) {
      const msg = $('#pfSyncMsg');
      if (msg && !msg.textContent.includes('读取')) {
        msg.textContent = `自动同步已开启 · 约 ${Math.max(1, Math.ceil(PROF.auto.due_in / 60))} 分钟后再次采集`;
      }
    }
  } catch (e) { /* 后端未就绪时静默 */ }
}

function startLivePolling() {
  if (liveTimer) return;
  liveTimer = setInterval(async () => {
    if (document.hidden) return;
    const sec = $('#sec-profile');
    if (!sec?.matches('.active, .home-dialog-section')) return;
    if (PROF.syncing) return;
    const a = liveAccount();
    if (!a) return;
    const r = await api('/api/accounts/live?id=' + a.id);
    if (r.account && r.account.id === PROF.owner) {
      PROF.account = r.account;
      renderLiveAccount(); updateProfileMeta();
    }
  }, 10000);
}

function collectAnswers() {
  const a = {};
  $('#qaFields').querySelectorAll('[data-qk]').forEach(t => { a[t.dataset.qk] = t.value.trim(); });
  $('#qaFields').querySelectorAll('textarea').forEach(() => {});
  return a;
}

/* 定位草案：没填的字段只在 placeholder 里给一句示例灰字，正文留空，点上去就是空的 */
const DRAFT_MISSING = /（未填写[：:]([^）]*)）/g;
// build_draft 在没有产品信息时自动写的一句套话，也算「没填」
const DRAFT_BOILERPLATE = /^暂时只做内容，商业问题不作承诺/;
const DRAFT_EXAMPLES = {
  positioning: '例如：做 AI 工具测评，专挑免费又能落地的',
  business: '例如：自营小店，靠主页链接和私信成交',
  audience: '例如：25–35 岁上班族，想省时间又怕踩坑',
  stage: '例如：三个月做到 1 万粉，跑通私信咨询',
  style: '例如：口播为主，语速偏快，先给结论再解释',
  cta: '例如：评论区留下你的情况，我帮你判断',
};

// 「（未填写：目标受众） 现阶段对他们做的是：（未填写：现阶段目标）」这种拼出来的句子也算没填
function draftIsBlank(text) {
  const raw = String(text || '').trim();
  if (!raw) return true;
  if (DRAFT_BOILERPLATE.test(raw)) return true;
  const rest = raw.replace(DRAFT_MISSING, '').replace(/现阶段对他们做的是[：:]/g, '')
    .replace(/[\s，。、；：]/g, '');
  return !rest;
}

function draftPlaceholder(key) {
  return DRAFT_EXAMPLES[key] || '例如：一句话写下你的真实情况';
}

function draftFieldHtml(key, label, text) {
  const raw = (text || '').trim();
  const missing = draftIsBlank(raw);
  return `<div class="field"><label>${label}</label>
    <textarea rows="3" data-dk="${esc(key)}" data-orig="${esc(raw)}"
      placeholder="${esc(missing ? draftPlaceholder(key) : '')}">${esc(missing ? '' : (text || ''))}</textarea></div>`;
}

function setDraftField(textarea, text) {
  const raw = (text || '').trim();
  const missing = draftIsBlank(raw);
  textarea.dataset.orig = raw;
  textarea.placeholder = missing ? draftPlaceholder(textarea.dataset.dk) : '';
  textarea.value = missing ? '' : (text || '');
}

function collectDraft() {
  const d = {};
  $('#draftFields').querySelectorAll('[data-dk]').forEach(t => {
    // 空着就沿用原来的草案文字（含那句套话），避免保存后语义丢失
    d[t.dataset.dk] = t.value.trim() || t.dataset.orig || '';
  });
  return d;
}

async function saveProfile(silent) {
  const answers = collectAnswers();
  // 已保存但当前步没渲染的字段，用旧值补齐，避免保存时被清空
  const prev = (PROF.cur && PROF.cur.answers) || {};
  Object.keys(prev).forEach(k => { if (!(k in answers)) answers[k] = prev[k]; });
  const draft = collectDraft();
  const body = {
    id: (PROF.cur && PROF.cur.id) || 0,
    name: $('#pfName').value.trim() || '未命名账号',
    homepage: $('#pfHome').value.trim(),
    answers, draft: Object.keys(draft).length ? draft : null,
  };
  const r = await post('/api/profiles/save', body);
  if (r.ok) {
    PROF.cur = r.profile;
    await loadAccounts();
    if (!silent) toast('运营资料已保存');
    $('#profileMsg').textContent = '已保存。分析和改写会按这份资料来。';
  } else {
    toast('保存失败：' + (r.error || ''));
  }
  return r;
}
const JOB = { data: [], loaded: false, tab: 'all', query: '' };
const JOB_STAGES = ['已接收', '准备', '执行', '保存结果', '已完成'];

function jobGroupKey(row) {
  const date = new Date(row.created_at || '');
  if (Number.isNaN(date.getTime())) return 'older';
  const now = new Date();
  const start = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const day = new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  const diff = Math.round((start - day) / 86400000);
  return diff === 0 ? 'today' : diff === 1 ? 'yesterday' : 'older';
}

function jobGroupTitle(key) {
  return { today: '今天', yesterday: '昨天', older: '更早' }[key] || '更早';
}

function jobIsRecovering(row) {
  return ['queued', 'running'].includes(row.status) && ['waiting', 'running'].includes(row.recovery?.phase);
}

function jobRecoveryText(row) {
  if (!jobIsRecovering(row)) return '';
  const retry = row.recovery;
  const seconds = Math.max(0, Math.ceil((Number(retry.retry_at || 0) * 1000 - Date.now()) / 1000));
  return '自动恢复 ' + retry.attempt + '/' + retry.limit
    + (row.status === 'queued' && seconds ? ' · 约 ' + seconds + ' 秒后继续' : ' · 继续处理未完成的作品');
}

function jobStages(row, needsAttention) {
  const prepared = row.task_key === 'shot_analysis' && /读取视频来源|读取作品详情/.test(row.detail || '');
  const failure = /VIDEO_FETCH_FAILED|NO_LOCAL_VIDEO|INVALID_VIDEO_URL|NO_SOURCE_POST/.test(row.detail || '');
  const recovering = jobIsRecovering(row);
  const finished = row.status === 'done';
  const completed = finished && !needsAttention;
  const step = recovering ? 2 : row.status === 'queued' ? 0 : row.status === 'done' ? 4
    : prepared || failure ? 1 : 2;
  const blocked = needsAttention && row.status !== 'queued' && row.status !== 'running';
  return JOB_STAGES.map((label, i) =>
    '<span class="jc-stage ' + (i < step || completed ? 'on ' : '')
      + (i === step && !completed ? (blocked ? 'bad' : 'now') : '') + '"><i></i>'
      + (blocked && i === step ? '待处理' : recovering && i === step ? '自动恢复' : label) + '</span>').join('<em></em>');
}

function collectionIsPartial(row) {
  return row.status === 'done' && row.collection?.received < row.collection?.target;
}

function jobNeedsAttention(row) {
  return row.status === 'error' || collectionIsPartial(row)
    || (row.status === 'done' && !row.skipped && pendingCommentWorks(row.comments) > 0);
}

function pendingCommentWorks(summary) {
  return summary ? Math.max(0, summary.targets - summary.full - summary.exhausted) : 0;
}

const taskDateFormat = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});

function formatTaskDate(value) {
  const timestamp = Date.parse(value);
  return Number.isFinite(timestamp) ? taskDateFormat.format(timestamp) : '';
}

function formatTaskDuration(ms) {
  if (!Number.isFinite(ms) || ms < 0) return '';
  if (ms === 0) return '不足 1 毫秒';
  if (ms < 1000) return ms + ' 毫秒';
  return (ms / 1000).toFixed(1) + ' 秒';
}

function jobCard(row, children = []) {
  const done = row.status === 'done';
  const failed = row.status === 'error';
  const partial = collectionIsPartial(row);
  const running = row.status === 'running' || row.status === 'queued';
  const backgroundPending = children.some(jobNeedsAttention);
  const needsAttention = jobNeedsAttention(row) || backgroundPending;
  const completed = done && !needsAttention;
  let statusText = '已完成';
  if (jobIsRecovering(row)) statusText = '自动恢复中';
  else if (row.status === 'queued') statusText = '排队中';
  else if (running) statusText = '进行中';
  else if (partial) statusText = '已入库 · 未收足';
  else if (done && backgroundPending) statusText = '成果已保存 · 后台待处理';
  else if (needsAttention) statusText = '待处理';
  else if (row.recovery?.phase === 'completed') statusText = '已自动恢复';
  const when = formatTaskDate(row.created_at).slice(5);
  const submitted = Date.parse(row.created_at || '');
  const elapsed = running && Number.isFinite(submitted)
    ? '提交后 ' + formatTaskDuration(Math.max(0, Date.now() - submitted))
    : running ? '提交时间未知' : row.elapsed_ms > 0 ? '耗时 ' + formatTaskDuration(row.elapsed_ms) : '暂无耗时记录';
  return `<div class="job-card ${running ? 'running' : ''} ${needsAttention ? 'needs' : ''}">
    <div class="jc-top">
      <span aria-hidden="true" class="jc-check ${completed ? 'ok' : running ? 'run' : 'bad'}">${completed ? '✓' : running ? '…' : '!'}</span>
      <b>${esc(row.title || row.task_key || '任务')}</b>
      <span class="jc-time">${esc(when)}</span>
    </div>
    <div class="jc-body">
      <div class="jc-thumb">${icon(running ? 'layers' : done ? 'doc' : 'layers')}</div>
      <div class="jc-mid">
        ${row.collection ? `<div class="jc-detail"><strong>收录 ${row.collection.received} / ${row.collection.target} 条</strong>
          ${row.collection.reason ? ' · ' + reportEsc(row.collection.reason) : ''}</div>` : ''}
        <div class="jc-detail">${esc(reportSummary(jobRecoveryText(row) || row.detail || (running ? '已接收 · 正在执行' : '执行完成')).slice(0, 160))}</div>
        ${failed ? `<div class="jc-error" role="alert"><strong>失败原因</strong>${esc(reportSummary(row.detail || '任务执行失败，请查看执行日志。').slice(0, 300))}</div>` : ''}
        ${backgroundPending && !failed ? '<div class="jc-error" role="alert"><strong>后台补齐未完成</strong>点击下方对应的补齐任务查看原因。</div>' : ''}
        <div class="jc-stages">${jobStages(row, needsAttention)}</div>
        ${childChips(children)}
        <div class="jc-note">${statusText} · ${elapsed}</div>
      </div>
      <div class="jc-actions">
        ${done && row.task_key === 'multi_extract' && Number(row.batch_id) > 0
          ? '<a class="ghost-btn" href="#library-section/' + Number(row.batch_id) + '">查看已入库素材</a>' : ''}
        <button class="ghost-btn" data-run="${row.id}">${running ? '查看进度' : '查看结果'}</button>
        <button class="ghost-btn" data-folder="${row.id}">本地文件夹</button>
      </div>
    </div>
  </div>`;
}

const CHILD_RUN_KEYS = ['fill_plays', 'batch_comments', 'batch_media', 'download_videos', 'transcribe_videos'];
const CHILD_LABEL = {
  fill_plays: '补播放量', batch_comments: '评论采集', batch_media: '视频处理',
  download_videos: '下载视频', transcribe_videos: '转写口播',
};

function childChips(children) {
  const chips = children.map(child => {
    const running = child.status === 'running' || child.status === 'queued';
    const failed = jobNeedsAttention(child);
    const summary = child.comments;
    const pending = pendingCommentWorks(summary);
    const label = CHILD_LABEL[child.task_key] || '后台处理';
    const text = summary && !running && !child.skipped && (pending || !failed)
      ? (pending
        ? [`评论样本 ${summary.full}/${summary.targets} 部作品满 20 条`,
          summary.exhausted ? `${summary.exhausted} 部已读完` : '', `${pending} 部补采未完成`].filter(Boolean).join(' · ')
        : [`评论已处理 ${summary.targets}/${summary.targets} 部`,
          summary.full ? `${summary.full} 部满 20 条` : '',
          summary.exhausted ? `${summary.exhausted} 部已读完` : ''].filter(Boolean).join(' · '))
      : jobIsRecovering(child) ? label + ' · 自动恢复中'
        : child.transcription_recovered ? '口播已补齐'
          : label + (running ? '中' : failed ? '待处理' : child.skipped ? '未运行' : '已完成');
    return '<button type="button" class="run-chip' + (failed ? ' bad' : running ? ' live' : '')
      + '" data-run="' + Number(child.id) + '" aria-label="' + esc('查看' + label + '：' + text)
      + '">' + esc(text) + '</button>';
  });
  return chips.length ? '<div class="run-chips">' + chips.join('') + '</div>' : '';
}

function renderJobs() {
  const childGroups = {};
  const unlinked = [];
  JOB.data.forEach(row => {
    if (!CHILD_RUN_KEYS.includes(row.task_key)) return;
    const bid = Number(row.batch_id || 0);
    if (!bid) {
      // 没有批次号的子任务（例如失败后未落批次的转写）也必须出现在任务列表里，
      // 否则「需要处理」会显示 0，用户看不到失败原因。
      unlinked.push(row);
      return;
    }
    const group = childGroups[bid] ||= [];
    if (!group.some(child => child.task_key === row.task_key)) group.push(row);
  });
  const parents = JOB.data.filter(row => !CHILD_RUN_KEYS.includes(row.task_key));
  const latestCardByBatch = new Map();
  for (const row of parents) {
    const ids = [row.batch_id, ...(row.batch_ids || [])].map(Number).filter(Boolean);
    for (const id of ids) {
      if (!latestCardByBatch.has(id) || latestCardByBatch.get(id) < row.id) latestCardByBatch.set(id, row.id);
    }
  }
  const childrenByCard = new Map();
  for (const [id, group] of Object.entries(childGroups)) {
    const parentId = latestCardByBatch.get(Number(id));
    if (!parentId) {
      unlinked.push(...group);
      continue;
    }
    const children = childrenByCard.get(parentId) || [];
    children.push(...group);
    childrenByCard.set(parentId, children);
  }
  const parentProgress = parents.map(row => {
    const active = (childrenByCard.get(row.id) || []).filter(child => ['queued', 'running'].includes(child.status));
    if (row.status !== 'done' || !active.length) return row;
    const recovering = active.find(jobIsRecovering);
    return {...row, status: 'running', recovery: recovering?.recovery,
      detail: recovering ? jobRecoveryText(recovering) : '报告已保存，后台继续补齐作品资料'};
  });
  JOB.main = [...parentProgress, ...unlinked].sort((a, b) => b.id - a.id);
  JOB.needsAttention = row => jobNeedsAttention(row)
    || (childrenByCard.get(row.id) || []).some(jobNeedsAttention);
  const counts = {
    all: JOB.main.length,
    done: JOB.main.filter(x => x.status === 'done' && !JOB.needsAttention(x)).length,
    need: JOB.main.filter(JOB.needsAttention).length,
    running: JOB.main.filter(x => x.status === 'running' || x.status === 'queued').length
  };
  $('#runCount').textContent = counts.all;
  $('#jobTabs').innerHTML = [['all', '全部', counts.all], ['running', '进行中', counts.running],
    ['need', '需要处理', counts.need], ['done', '已完成', counts.done]].map(([k, l, n]) =>
    `<button data-jtab="${k}" class="${JOB.tab === k ? 'on' : ''}">${l} ${n}</button>`).join('');
  $('#jobTabs').querySelectorAll('[data-jtab]').forEach(b => b.onclick = () => {
    JOB.tab = b.dataset.jtab; renderJobs();
  });
  const q = String(JOB.query || '').trim().toLowerCase();
  const rows = JOB.main.filter(x => JOB.tab === 'all' ? true
    : JOB.tab === 'done' ? x.status === 'done' && !JOB.needsAttention(x)
      : JOB.tab === 'need' ? JOB.needsAttention(x)
        : JOB.tab === 'running' ? (x.status === 'running' || x.status === 'queued') : false)
    .filter(row => !q || [row.title, row.task_key, row.detail, row.batch_id, row.id]
      .filter(Boolean).join(' ').toLowerCase().includes(q));
  if (rows.length) {
    const groups = new Map();
    for (const row of rows) {
      const key = jobGroupKey(row);
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(row);
    }
    $('#jobList').innerHTML = [...groups.entries()].map(([key, items]) =>
      `<section class="job-group"><div class="job-group-head"><strong>${esc(jobGroupTitle(key))}</strong><span>${items.length} 条</span></div>`
      + items.map(row => jobCard(row, childrenByCard.get(row.id) || [])).join('') + '</section>').join('');
  } else {
    $('#jobList').innerHTML = JOB.loaded
      ? `<div class="empty">${q ? '没有匹配的任务，换个关键词试试。' : '这个分类下还没有任务记录。去「新建任务」跑一个。'}</div>`
      : '';
  }
  $('#jobList').querySelectorAll('[data-run]').forEach(button => button.onclick = () => {
    const row = JOB.data.find(x => String(x.id) === button.dataset.run);
    if (row) void showJobResult(row);
  });
  $('#jobList').querySelectorAll('[data-folder]').forEach(b => b.onclick = () => openDataFolder());
}

let jobResultRequest = 0;
let jobResultTimer = null;
const TASK_LOG_PHASES = {queued: '排队', running: '开始执行', progress: '进度更新', done: '已完成', error: '失败'};

function taskLogHtml(log) {
  if (!log) return '<p class="muted">暂时无法读取执行日志。</p>';
  if (!log.events?.length) return '<p class="muted">暂无阶段日志。'
    + (log.latest_detail ? '最近状态：' + esc(reportSummary(log.latest_detail)) : '') + '</p>';
  return '<section class="task-log" aria-label="任务执行日志"><h3>执行日志</h3>'
    + (log.truncated ? '<p class="muted">显示最近 100 条记录。</p>' : '') + '<ol>'
    + log.events.map(event => '<li><time datetime="' + esc(event.created_at || '') + '">'
      + esc(formatTaskDate(event.created_at) || '时间未知') + '</time><span class="task-log-phase">'
      + esc(TASK_LOG_PHASES[event.phase] || '状态更新') + '</span>'
      + (event.detail ? '<p>' + esc(reportSummary(event.detail)) + '</p>' : '') + '</li>').join('') + '</ol></section>';
}

async function showJobResult(row, refresh = false) {
  clearTimeout(jobResultTimer);
  const request = ++jobResultRequest;
  const route = location.hash;
  $('#compactTitle').textContent = reportSummary(row.title) || '执行结果';
  if (!refresh) {
    $('#compactBody').innerHTML = '<p class="muted" role="status">正在读取任务结果…</p>';
    showCompactRead();
  }
  const logRequest = api('/api/task-runs/' + row.id + '/logs', {
    signal: AbortSignal.timeout(5000),
  }).catch(() => null);
  const payload = await api('/api/task-runs/' + row.id, {
    signal: AbortSignal.timeout(10000),
  }).catch(() => null);
  const detail = payload?.task;
  if (request !== jobResultRequest || route !== location.hash) return;
  if (!detail) {
    const body = $('#compactBody');
    const previousError = $('#jobDetailReadError');
    const removed = payload?.error === 'TASK_NOT_FOUND';
    const blocked = ['WORKSPACE_AUTH_REQUIRED', 'HOST_ADMIN_REQUIRED', 'WORKSPACE_FORBIDDEN'].includes(payload?.error);
    if (!refresh || removed || blocked) body.textContent = '';
    else previousError?.remove();
    body.insertAdjacentHTML('afterbegin', '<div id="jobDetailReadError" class="job-log"><p role="status">'
      + (removed ? '这条任务已不可用，请返回任务列表刷新。'
        : blocked ? '当前会话无法查看任务详情，请重新登录或切换工作区。'
          : '暂时无法读取任务详情。')
      + '</p>' + (removed || blocked ? '' : '<button type="button" class="ghost-btn">重试</button>') + '</div>');
    const retryRead = $('#jobDetailReadError button');
    if (retryRead) retryRead.onclick = () => {
      retryRead.disabled = true;
      void showJobResult(row, true);
    };
    return;
  }
  const result = detail && detail.result;
  const recovered = detail?.transcription_recovered ?? row.transcription_recovered;
  const running = ['queued', 'running'].includes(detail?.status || row.status);
  const recoveryText = jobRecoveryText(detail || row);
  const previousScroll = $('#compactBody').scrollTop;
  const previousLog = refresh ? $('#jobResultLog')?.innerHTML : '';
  const retryKeys = [...S.specs.filter(s => s.tab === '榜单热点').map(s => s.key),
    'keyword_search','music_videos','account_posts','multi_extract','video_comments','batch_comments',
    'fill_plays','batch_media'];
  const partialMedia = row.task_key === 'fill_plays' && Number(result?.data?.relay?.failed || 0) > 0;
  const canRetry = retryKeys.includes(row.task_key) && !unavailableTaskReason(row.task_key)
    && !running && !recovered && (jobNeedsAttention(row) || partialMedia
      || (detail?.status === 'done' && result?.data?.snapshot_baseline));
  const retryLabel = row.task_key === 'fill_plays' ? '继续补播放量'
    : row.task_key === 'batch_media' ? '继续处理未完成的作品'
    : row.task_key === 'batch_comments' ? '继续补采本批评论'
    : row.task_key === 'keyword_search' && result?.data?.batch_id ? '按原条件续采本批次'
    : row.task_key === 'multi_extract' && result?.data?.failed_links?.length ? '仅补采失败链接'
      : result?.data?.snapshot_baseline ? '运行上升热点对比' : '按原条件新建采集';
  const retry = canRetry
    ? `<p><button class="ghost-btn" id="retryCollection">${retryLabel}</button>
      ${collectionIsPartial(row) ? '<span class="muted"> 保留已收录作品，合并新增结果。</span>' : ''}</p>` : '';
  const retryCopy = row.task_key === 'copy_batch' && detail?.status === 'error' && result?.data?.failed_work_ids?.length;
  $('#compactBody').innerHTML = `<div class="job-log"><p class="muted">${
    esc(formatTaskDate(row.created_at))}</p>`
    + (recoveryText ? '<p role="status">' + esc(recoveryText) + '。已完成的结果已保存。</p>' : '')
    + (recovered ? '<p>当时失败的作品后来已补齐口播。下方为原任务记录。</p>' : '')
    + '<div id="jobResultLog">' + (previousLog || '<p class="muted">正在读取执行日志…</p>') + '</div>'
    + (running ? '<p><button class="ghost-btn" id="refreshJobResult">刷新进度和候选</button></p>' : '')
    + (result?.data ? renderResult(result.data) + (result.note ? `<p>${esc(reportSummary(result.note))}</p>` : '')
      : `<pre>${esc(reportSummary(result?.error || detail?.detail || row.detail || '无详情'))}</pre>`) + retry
    + (retryCopy ? '<p><button type="button" class="ghost-btn" id="retryCopyBatch">仅重试失败作品（'
      + result.data.failed_work_ids.length + '）</button></p>' : '') + '</div>';
  const refreshButton = $('#refreshJobResult');
  if (refreshButton) refreshButton.onclick = () => {
    refreshButton.disabled = true;
    void showJobResult(row, true);
  };
  if (result && result.data) bindResultActions(result.data);
  if (detail?.status === 'done') {
    const sourceId = ['copy_analysis', 'copy_rewrite'].includes(row.task_key)
      ? Number(result?.data?.source?.post_id || result?.data?.post_id) : 0;
    if (sourceId > 0) {
      $('#compactBody').insertAdjacentHTML('afterbegin', '<p><button type="button" class="ghost-btn" id="jobCopySource">回到来源作品</button></p>');
      $('#jobCopySource').onclick = () => { closeCompactRead(); void openContent(sourceId); };
    }
    $('#compactBody').insertAdjacentHTML('afterbegin',
      '<p><a class="home-link" href="#library-section/tasks/' + Number(row.id) +
      '" data-library-from-task>在内容库查看成果 ↗</a></p>');
    $('#compactBody [data-library-from-task]').onclick = closeCompactRead;
  }
  const retryButton = $('#retryCollection');
  if (retryButton) retryButton.onclick = async () => {
    const unavailable = unavailableTaskReason(row.task_key, true);
    if (unavailable) return toast(unavailable);
    retryButton.disabled = true;
    try {
      const next = await post('/api/tasks/retry-collection', {run_id: row.id});
      if (!next.ok) return toast(next.error || '提交重新采集失败');
      closeCompactRead();
      showSubmittedTask(next.run_id);
      await loadTaskRuns();
      toast(['fill_plays','batch_media','batch_comments'].includes(row.task_key) ? '补齐任务已排队' : '采集任务已排队');
    } catch { toast('提交重新采集失败'); }
    finally { retryButton.disabled = false; }
  };
  const retryCopyButton = $('#retryCopyBatch');
  if (retryCopyButton) retryCopyButton.onclick = async () => {
    retryCopyButton.disabled = true;
    try {
      const next = await post('/api/tasks/retry-copy-batch', {run_id: row.id});
      if (!next.ok) return toast(next.error || '重试提交失败');
      closeCompactRead();
      showSubmittedTask(next.run_id);
      await loadTaskRuns();
    } catch { toast('重试提交失败，请再试一次'); }
    finally { retryCopyButton.disabled = false; }
  };
  if (refresh) $('#compactBody').scrollTop = previousScroll;
  void logRequest.then(log => {
    if (request !== jobResultRequest || route !== location.hash) return;
    const host = $('#jobResultLog');
    if (host) host.innerHTML = taskLogHtml(log?.ok === false ? null : log);
    if (running) {
      jobResultTimer = setTimeout(() => {
        if (route === location.hash && $('#compactModal').classList.contains('on')) void showJobResult(row, true);
      }, 1800);
    }
  });
}

async function openDataFolder(sub = '') {
  try {
    const r = await post('/api/open-folder', { sub });
    if (!r.ok) toast('打开文件夹失败：' + (r.error || '系统拒绝'));
  } catch (e) {
    toast('打开文件夹失败：' + e.message);
  }
}

function setTaskRunSummary(message) {
  const summary = $('#runSummary');
  if (summary.textContent !== message) summary.textContent = message;
}

async function refreshTaskRuns() {
  let rows;
  try {
    const response = await fetch('/api/task-runs', {signal: AbortSignal.timeout(15000)});
    if (response.status === 401 || response.status === 403) {
      JOB.loaded = false;
      JOB.data = [];
      renderJobs();
      setTaskRunSummary(response.status === 401 ? '登录已失效，请重新登录后刷新。' : '当前账号没有查看任务的权限。');
      return false;
    }
    if (!response.ok) throw Error('任务列表读取失败');
    rows = (await response.json())?.rows;
    if (!Array.isArray(rows)) throw Error('任务列表响应异常');
  } catch {
    setTaskRunSummary(JOB.loaded ? '暂时无法更新任务进度，正在重试。下方为上次加载的记录。'
      : '暂时无法读取任务进度，正在重试，也可以点击「刷新」。');
    return false;
  }
  JOB.loaded = true;
  JOB.data = rows.map(row => row.transcription_recovered
    ? {...row, status: 'done', detail: '口播已补齐'} : row);
  renderJobs();
  const n = JOB.main.length, bad = JOB.main.filter(JOB.needsAttention).length;
  const running = JOB.main.filter(x => x.status === 'running' || x.status === 'queued').length;
  setTaskRunSummary(`${n} 次执行 · `
    + (running ? `${running} 个进行中 · ` : '')
    + (bad ? `${bad} 个需要处理` : n ? '其余已完成' : '提交任务后可在这里查看进度')
    + ' · 进度每 3 秒刷新；点「查看结果」看当次输出。');
  return true;
}

let taskRunsRequest = null;
function loadTaskRuns() {
  if (!taskRunsRequest) {
    taskRunsRequest = refreshTaskRuns().finally(() => { taskRunsRequest = null; });
  }
  return taskRunsRequest;
}

let jobTimer = null;
// 记下已经处理过的子任务，完成时自动刷新内容库，避免「卡片 0 / 弹窗有值」
const seenChildDone = new Set();

function childRunsFor(batchId) {
  return (JOB.data || []).filter(row => CHILD_RUN_KEYS.includes(row.task_key)
    && Number(row.batch_id) === batchId);
}

async function refreshIfChildDone() {
  if (!BAT.id) return;
  if (BAT.lastFetch && Date.now() - BAT.lastFetch < 3000) return;
  let running = false, fresh = false;
  childRunsFor(BAT.id).forEach(row => {
    if (row.status === 'running' || row.status === 'queued') running = true;
    if (row.status === 'done' && !seenChildDone.has(row.id)) {
      seenChildDone.add(row.id);
      fresh = true;
    }
  });
  // 有子任务刚完成，或原本在跑现在全停了，就重新拉一次当前批次
  if (fresh || (BAT.hadChildRunning && !running)) {
    if (BAT.id && $('#libraryBatch') && $('#libraryBatch').style.display !== 'none') loadBatch();
  }
  BAT.hadChildRunning = running;
}

function ensureJobPoll() {
  if (jobTimer) return;
  jobTimer = setInterval(async () => {
    if (document.hidden) return;
    const tasksOpen = !!document.querySelector('#sec-tasks.active');
    const libraryOpen = !!(BAT.id && $('#libraryBatch')
      && $('#libraryBatch').style.display !== 'none');
    if (!tasksOpen && !libraryOpen) return;
    if (await loadTaskRuns() && !tasksOpen) await refreshIfChildDone();
  }, 3000);
}

/* ---------- batch content library ---------- */
const BAT = { id: 0, type: '', metric: 'plays', days: 0, data: null, postId: 0, detail: null,
  cmTab: '原始口播', aiMethod: '文案分析', selected: [] };
const CM_TABS = ['原始口播', '分析与建议', '改写文案', '完整报告 (0)', '原始数据'];
const AI_METHODS = [
  { key: '文案分析', task: 'copy_analysis', desc: '分析选中作品的受众、钩子、结构与可复用表达。每次最多 20 条。' },
  { key: '文案改写', task: 'copy_rewrite', desc: '保留结构骨架，替换主题与表达，自动过违禁词与 AI 腔自检。' },
  { key: '分镜分析', task: 'shot_material', desc: '按帧差切镜输出逐镜时长、代表帧与拍摄提示词（需要本地视频文件）。' },
  { key: '评论需求与痛点总结', task: 'comment_topics', desc: '汇总评论样本中的真实问题，反哺下一轮选题。' },
  { key: '榜单内容机会解读', task: 'hot_topics', desc: '按互动表现筛出值得跟进的内容方向。' },
];

function renderHotOverview(h) {
  $('#hotSource').textContent = `${h.sample_size || 0} 条样本`;
  $('#hotNote').textContent = '每天取最近一次已采集的榜单，只读已保存的数据，不会自动采集。';
  $('#hotGrid').innerHTML = (h.cards || []).map((c, i) => {
    const items = (h.data || {})[c.key] || [];
    return `<div class="hot-card">
      <div class="hc-head"><h3>${esc(c.title)}</h3><span class="hc-tag">${esc(c.tag)}</span></div>
      <div class="hc-note">${esc(reportSummary(h.note))}</div>
      <div class="hc-list">${items.length ? items.map((x, j) =>
        `<div class="hc-row ${i === 1 && j === 0 ? 'first' : ''}" data-hotpost="${x.id || 0}">
          <span class="t">${esc(x.text)}</span><span class="n">${esc(x.value)}</span></div>`).join('')
        : '<div class="empty">暂无样本</div>'}</div>
      <button class="ghost-btn" data-hotcta="${esc(c.action)}">${esc(c.cta)}</button>
    </div>`;
  }).join('') + `<div class="hot-disclaimer" style="grid-column:1/-1">${esc(h.disclaimer || '')}</div>`;
  $('#hotGrid').querySelectorAll('[data-hotpost]').forEach(el => el.onclick = () => {
    const id = Number(el.dataset.hotpost); if (id) openContent(id);
  });
}
function setLibTab(v) {
  LIB.tab = v;
  if (v === 'ai') loadLibraryReports();
  else if (v === 'tasks') loadLibraryTaskResults();
  else loadLibrary();
  $('#libTabs').querySelectorAll('button').forEach(b =>
    b.classList.toggle('on', b.dataset.libtab === v));
  $('#libBatchPane').style.display = v === 'batch' ? '' : 'none';
  $('#libAiPane').style.display = v === 'ai' ? '' : 'none';
  $('#libTaskPane').style.display = v === 'tasks' ? '' : 'none';
}

const LIB = { data: null, visible: 12, request: 0, tab: 'batch', reportRequest: 0, rows: [], groups: [], hotRuns: [], q: '', type: '', showEmpty: false,
  taskRequest: 0, taskOffset: 0, scope: 'all', choosingDelete: false, deleting: false, picked: new Set(), pickedRuns: new Set() };

function renderLibSummary(lib) {
  const s = lib.summary || {}, a = lib.account || {};
  const todo = s.empty || 0;
  const cells = [
    { k: '已绑定账号', v: s.accounts || 0, s: '个真实抖音号' },
    { k: '作品总数', v: s.posts || 0, s: '按作品链接去重' },
    { k: '有效批次', v: s.batches || 0, s: '共 ' + (s.all_batches || 0) + ' 个批次' },
    { k: '账号作品已同步', v: s.account_posts || 0, s: a.works_30d ? '近 30 天发布 ' + a.works_30d + ' 条' : '等待同步' },
    { k: '空批次', v: todo, s: '可在内容库整理', warn: todo > 0 }
  ];
  $('#libSummary').innerHTML = cells.map(c => `<div class="ls-item ${c.warn ? 'warn' : ''}">
    <div class="k">${esc(c.k)}</div><div class="v">${c.v}</div><div class="s">${esc(c.s)}</div></div>`).join('');
}

function renderLibHero(lib) {
  const box = $('#libHero');
  if (!box) return;
  const a = lib.account;
  if (!a) {
    box.innerHTML = `<div class="lh-head">
      <div class="lh-avatar">抖音</div>
      <div class="lh-meta"><h2>还没有绑定抖音号</h2>
        <div class="muted">去首页的「账号与运营资料」填一次主页链接，作品与粉丝会实时出现在这里。</div></div>
      <div class="lh-stats"><button class="primary-btn" id="libGoBind">去绑定抖音号</button></div>
    </div>`;
    const b = $('#libGoBind');
    if (b) b.onclick = () => { location.hash = '#home-section'; openAccountSettingsDialog('bind'); };
    return;
  }
  const works = (lib.works || []).slice(0, 6);
  const ab = (lib.rows || []).find(b => b.group === 'account');
  const err = a.last_sync_status === 'error';
  box.innerHTML = `<div class="lh-head">
      <div class="lh-avatar">${a.avatar ? coverImg(a.avatar, a.nickname, '', '', true) : '抖音'}</div>
      <div class="lh-meta">
        <h2>${esc(a.nickname)}<span class="live-badge ${err ? 'err' : ''}">${err ? '同步失败' : '自动同步'}</span></h2>
        <div class="muted">${a.unique_id ? '抖音号 ' + esc(a.unique_id) + ' · ' : ''}${esc(a.ip_location || a.city || '')}
          · 上次同步 ${esc(a.sync_age || '—')}（${esc(fmtTime(a.last_sync_at))}）</div>
      </div>
      <div class="lh-stats">
        <div class="lh-stat"><b>${esc(a.followers_text)}</b><span>粉丝</span></div>
        <div class="lh-stat"><b>${esc(a.total_likes_text)}</b><span>主页获赞</span></div>
        <div class="lh-stat"><b>${esc(a.aweme_count_text)}</b><span>主页作品</span></div>
        <div class="lh-stat"><b>${a.works_synced || 0}</b><span>已同步</span></div>
        ${ab ? `<button class="ghost-btn" data-open-batch="${ab.id}">查看全部作品 →</button>` : ''}
      </div>
    </div>
    <div class="lh-works">${works.length ? works.map(w => `<div class="lh-work" data-post="${w.id}">
        ${coverImg(w.cover, w.title, w.url, '', true)}
        <div class="m"><span>${esc((w.title || '').slice(0, 18))}</span><span>${fmt(w.likes)} 赞</span></div>
      </div>`).join('') : '<div class="lh-empty">这个账号还没有同步到作品。</div>'}</div>`;
  box.querySelectorAll('[data-open-batch]').forEach(b =>
    b.onclick = (e) => { e.stopPropagation(); openBatch(Number(b.dataset.openBatch)); });
  box.querySelectorAll('[data-post]').forEach(c =>
    c.onclick = () => openContent(Number(c.dataset.post)));
}

function libraryDeleteChoice(id, name, run = false) {
  if (!LIB.choosingDelete) return '';
  const picked = run ? LIB.pickedRuns : LIB.picked;
  return `<label class="bc-choice"><input class="bc-pick" type="checkbox"
    ${run ? 'data-pick-run' : 'data-pick'}="${id}" aria-label="选择删除 ${esc(name)}"
    ${picked.has(Number(id)) ? 'checked' : ''} ${LIB.deleting ? 'disabled' : ''}> 选择</label>`;
}

function batchCardDate(batch) {
  const date = value => Date.parse((value || '').replace(' ', 'T')) || 0;
  const reportDate = batch.latest_analysis?.created_at;
  const fromReport = Boolean(date(reportDate) && date(reportDate) >= date(batch.created_at));
  const value = fromReport ? reportDate : batch.created_at;
  return {value: value || '', at: date(value), label: fromReport ? '报告更新' : '批次建档'};
}

function batchCardHtml(b, cardDate) {
  const n = b.item_count != null ? b.item_count : b.post_count;
  const unit = b.unit || '条';
  const count = b.group === 'storyboard' ? `${n} ${unit}` : `${n} 条记录`;
  const cover = (b.covers || []).length
    ? b.covers.slice(0, 3).map(c => coverImg(c, b.name, '', '', true)).join('')
    : '<span class="bc-nothumb">暂无封面</span>';
  return `<div class="batch-card" data-batch="${b.id}" ${LIB.choosingDelete ? '' : 'role="button" tabindex="0"'}>
    <div class="bc-head"><span class="bc-kind">${esc(b.type_label || '批次')}</span>
      <span class="bc-count">${count}</span></div>
    <div class="bc-title">${esc(b.name)}</div>
    <div class="bc-thumbs">${cover}</div>
    <div class="bc-desc">${esc(reportSummary(b.desc))}</div>
    ${b.latest_analysis && !LIB.choosingDelete ? '<button class="home-link" type="button" data-lib-report="' +
      Number(b.latest_analysis.id) + '">' + (b.latest_analysis.kind === 'batch_insight' ? '查看最新榜单解读' : '查看最新拆解报告') + ' ↗</button>' : ''}
    <div class="bc-foot">${libraryDeleteChoice(b.id, b.name)}<span>${cardDate.label}：${esc(cardDate.value.slice(5, 16).replace('T', ' '))}${LIB.choosingDelete ? '' : ' · 打开查看'}</span></div>
  </div>`;
}

function renderLibSections() {
  const box = $('#batchGrid');
  if (!box) return;
  const q = (LIB.q || '').toLowerCase(), t = LIB.type || '';
  const scope = LIB.scope;
  const isHot = b => String(b.kind || '').startsWith('hot_');
  const inScope = b => scope === 'all' || b.scope === scope;
  // 九个榜单功能单独成卡（上面九张），普通批次列表不再重复展示它们的批次。
  const scoped = LIB.rows.filter(b => !isHot(b) && inScope(b));
  const list = scoped.filter(b =>
    (!q || ((b.name || '') + ' ' + (b.desc || '') + ' ' + (b.keyword || '')).toLowerCase().includes(q))
    && (!t || b.type_label === t)
    && (LIB.showEmpty || !b.empty));
  const isAccountBatch = b => String(b.kind || '').includes('account')
    || b.scope === 'self' || b.type_label === '账号作品';
  const hotGroups = scope === 'self' ? [] : LIB.hotRuns.map(r => ({key:r.task_key,name:r.hotName,runs:[r]}));
  // 榜单卡和详情使用服务端选定的同一条记录。
  const hotCards = hotGroups.filter(g => (!t || t === g.name) && (!q || g.name.toLowerCase().includes(q)));
  if (LIB.choosingDelete && !LIB.deleting) {
    const visibleBatches = new Set(list.map(b => Number(b.id)));
    const visibleRuns = new Set(hotCards.map(g => Number(g.runs[0].id)));
    LIB.picked = new Set([...LIB.picked].filter(id => visibleBatches.has(id)));
    LIB.pickedRuns = new Set([...LIB.pickedRuns].filter(id => visibleRuns.has(id)));
  }
  const count = $('#batchFilterCount');
  if (count) count.textContent = `${list.length + hotCards.length} / ${scoped.length + hotGroups.length} 项`;
  const badge = $('#libCount');
  if (badge) badge.textContent = scoped.filter(b => !b.empty).length;
  const emptyText = scope === 'self'
    ? '当前账号还没有素材。可在「新建任务 → 账号作品」同步当前绑定账号。'
    : scope === 'benchmark'
      ? '还没有采集数据。关键词搜索、热点、其他账号作品和导入素材会出现在这里。'
      : '没有匹配的批次。';
  const hotCard = g => {
    const run = g.runs[0] || {};
    const choice = libraryDeleteChoice(run.id, g.name, true);
    const cardMode = LIB.choosingDelete ? '' : 'role="button" tabindex="0"';
    if (g.key === 'today_hot' && run.hotWordCount && !run.batch) {
      const videoStatus = ['CAPTCHA_REQUIRED', 'LOGIN_REQUIRED', 'RISK_RESPONSE', 'SEARCH_COOLDOWN'].includes(run.workCollectionError)
        ? '抖音搜索受限' : '暂无符合条件的当天作品';
      return `<div class="batch-card hot-unavailable today-hot-summary" ${cardMode} data-hot-results="today_hot">
        <div class="today-hot-summary-head"><strong>今日热搜</strong><span>${run.hotWordCount} 个热词</span></div>
        <ol class="today-hot-terms">${run.hotWords.map(word => `<li>${esc(word)}</li>`).join('')}</ol>
        <span>关联视频 0 条 · ${videoStatus}</span>
        ${choice || '<span class="today-hot-open">查看完整热词榜 →</span>'}
      </div>`;
    }
    if (run.chartCount && !run.batch) return '<div class="batch-card hot-unavailable" ' + cardMode + ' data-hot-results="' + esc(g.key)
      + '"><strong>抖音音乐热搜</strong><span> · ' + run.chartCount + ' 首 · ' + esc(run.chartAt)
      + (run.videoTarget ? ' · 关联视频 0 / ' + run.videoTarget : '')
      + (run.latestRunId ? ' · 刷新失败，显示上次榜单' : '') + '</span>' + choice + '</div>';
    const b = run.batch || null;
    if (!b) return '<div class="batch-card hot-unavailable" ' + cardMode + ' data-hot-results="' + esc(g.key)
      + '"><strong>' + esc(g.name) + '</strong><span> · '
      + (run.status === 'error' ? '采集失败' : '暂无已保存作品') + '</span>' + choice + '</div>';
    const n = b.item_count;
    const covers = (b.covers || []).length
      ? b.covers.slice(0, 3).map(c => coverImg(c, b.name || g.name, b.url || '', '', true)).join('')
      : '<span class="bc-nothumb">暂无封面</span>';
    const desc = (run.latestRunId ? '本次刷新' + (run.latestStatus === 'error' ? '失败' : '没有保存新作品')
      + '，展示上次保存的作品。' : '') + (b.desc || b.note || '');
    const foot = `批次建档时间：${esc((b.created_at || '').slice(5, 16).replace('T', ' '))}${LIB.choosingDelete ? '' : ' · 打开查看'}`;
    const countLabel = run.chartCount ? run.chartCount + ' 首 · ' + n + ' 条视频' : n + ' 条记录';
    return `<div class="batch-card" data-hot-results="${esc(g.key)}" ${cardMode}>
      <div class="bc-head"><span class="bc-kind">${esc(g.name)}</span><span class="bc-count">${countLabel}</span></div>
      <div class="bc-title">${esc(b ? (b.name || g.name) : g.name)}</div>
      <div class="bc-thumbs">${covers}</div>
      <div class="bc-desc">${esc(reportSummary(desc))}</div>
      <div class="bc-foot">${choice}<span>${foot}</span></div>
    </div>`;
  };
  const time = value => Date.parse((value || '').replace(' ', 'T')) || 0;
  const cards = [
    ...list.map(b => {
      const cardDate = batchCardDate(b);
      return {at: cardDate.at, batchId: Number(b.id), runId: 0, pinned: isAccountBatch(b) && !b.latest_analysis,
        render: () => batchCardHtml(b, cardDate)};
    }),
    ...hotCards.map(group => {
      const run = group.runs[0];
      return {at: time(run.batch?.created_at || run.created_at),
        batchId: run._batchId, runId: run.id, pinned: false, render: () => hotCard(group)};
    })
  ];
  cards.sort((a, b) => b.at - a.at || b.batchId - a.batchId || b.runId - a.runId);
  // 尚无分析的账号作品保留在末尾。已有报告的批次按报告更新时间参与排序。
  const pinnedCards = cards.filter(card => card.pinned);
  const flowCards = cards.filter(card => !card.pinned);
  const limit = LIB.choosingDelete ? flowCards.length : LIB.visible;
  const shown = flowCards.slice(0, limit).concat(pinnedCards);
  box.innerHTML = shown.length ? shown.map(card => card.render()).join('')
    : `<div class="empty" style="grid-column:1/-1">${emptyText}</div>`;
  const more = $('#libLoadMore');
  more.hidden = flowCards.length <= limit;
  more.textContent = '加载更多批次（剩余 ' + Math.max(0, flowCards.length - limit) + '）';
  box.querySelectorAll('[data-batch], [data-hot-results]').forEach(card => {
    const checkbox = card.querySelector('.bc-pick');
    card.onclick = event => {
      const report = event.target.closest('[data-lib-report]');
      if (report) return openLibraryReport(Number(report.dataset.libReport));
      if (LIB.choosingDelete) {
        if (!event.target.closest('.bc-choice')) checkbox?.click();
        return;
      }
      if (card.dataset.batch) { openBatch(Number(card.dataset.batch)); return; }
      const key = card.dataset.hotResults;
      const run = LIB.hotRuns.find(r => r.task_key === key);
      if (run && run._batchId) { openBatch(Number(run._batchId)); return; }
      location.hash = '#library-section/hot-results/' + key;
    };
    card.onkeydown = e => {
      if (e.target === card && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); card.click(); }
    };
    if (checkbox) {
      const picked = checkbox.hasAttribute('data-pick-run') ? LIB.pickedRuns : LIB.picked;
      const id = Number(checkbox.dataset.pickRun || checkbox.dataset.pick);
      checkbox.onchange = () => {
        if (checkbox.checked) picked.add(id); else picked.delete(id);
        card.classList.toggle('delete-picked', checkbox.checked);
        updateLibPick();
      };
      card.classList.toggle('delete-picked', checkbox.checked);
    }
  });
  updateLibPick();
}

function updateLibPick() {
  const n = LIB.picked.size + LIB.pickedRuns.size;
  const btn = $('#btnDeleteSelected');
  if (btn) {
    btn.disabled = LIB.deleting || (LIB.choosingDelete && n === 0);
    btn.textContent = LIB.deleting ? '删除中…' : LIB.choosingDelete
      ? (n ? `删除选中 (${n})` : '请选择要删除的内容') : '选择删除';
  }
  const cancel = $('#btnCancelLibraryDelete');
  cancel.hidden = !LIB.choosingDelete;
  cancel.disabled = LIB.deleting;
}

function setLibraryDeleteMode(enabled) {
  LIB.choosingDelete = enabled;
  LIB.picked.clear();
  LIB.pickedRuns.clear();
  renderLibSections();
}

// 每次进入内容库都回到「全部」：不沿用上次的「当前账号内容/采集数据」
function resetLibScopeToAll() {
  LIB.scope = 'all';
  document.querySelectorAll('#libScope button').forEach(b =>
    b.classList.toggle('on', b.dataset.scope === 'all'));
}

function setLibScope(scope) {
  LIB.scope = scope || 'all';
  document.querySelectorAll('#libScope button').forEach(b =>
    b.classList.toggle('on', b.dataset.scope === LIB.scope));
  // 热点总览是全局样本池，会带出别的账号；素材页不再展示，避免串号
  const hot = $('#libHotPanel');
  if (hot) hot.style.display = 'none';
  renderLibSections();
}

async function loadLibraryTaskResults(append = false) {
  const request = ++LIB.taskRequest;
  const box = $('#libTaskList'), more = $('#libTaskMore');
  const offset = append ? LIB.taskOffset : 0;
  more.disabled = true;
  if (!append) box.textContent = '正在读取任务成果…';
  try {
    const data = await api('/api/library/task-results?offset=' + offset, {signal: AbortSignal.timeout(10000)});
    if (request !== LIB.taskRequest) return;
    if (!data.ok) throw Error('任务成果读取失败');
    const rows = data.rows || [];
    const html = rows.map(row => '<div class="home-row lib-report-row">' +
      '<a class="home-row-main" data-lib-task-result href="#library-section/tasks/' + Number(row.id) + '">' +
      '<span class="home-row-text"><b>' + esc(reportSummary(row.detail || row.title)) + '</b><small>' +
      reportEsc([row.title, fmtTime(row.created_at)].filter(Boolean).join(' · ')) + '</small></span></a>' +
      '<a class="ghost-btn" data-lib-task-result href="#library-section/tasks/' + Number(row.id) + '">查看结果</a></div>').join('');
    if (append) box.insertAdjacentHTML('beforeend', html);
    else box.innerHTML = html || '<p class="empty">暂时没有已保存的任务成果。</p>';
    LIB.taskOffset = offset + rows.length;
    more.hidden = !data.has_more;
    more.onclick = () => loadLibraryTaskResults(true);
  } catch {
    if (request === LIB.taskRequest && !append) box.textContent = '任务成果读取失败，请刷新预览重试。';
    else if (request === LIB.taskRequest) toast('任务成果读取失败，请重试');
  } finally {
    if (request === LIB.taskRequest) more.disabled = false;
  }
}

async function openLibraryTaskResult(id) {
  const hash = location.hash;
  try {
    const { task } = await api('/api/task-runs/' + id, {signal: AbortSignal.timeout(10000)});
    if (location.hash !== hash) return;
    if (!task || task.status !== 'done') return toast('找不到这条任务成果');
    const data = task.result?.data;
    $('#compactTitle').textContent = reportSummary(task.detail || task.title) || '任务成果';
    $('#compactBody').innerHTML = data ? renderResult(data) : pre(reportSummary(task.detail) || '这条历史任务没有保存详细结果。');
    if (data) bindResultActions(data);
    showCompactRead();
  } catch { if (location.hash === hash) toast('任务成果读取失败'); }
}

async function loadLibraryReports() {
  const request = ++LIB.reportRequest;
  const box = $('#libAiList');
  try {
    const result = await api('/api/reports');
    if (request !== LIB.reportRequest) return;
    if (!result.ok) throw Error(result.error || '读取失败');
    const labels = {account_batch: '对标账号拆解', account: '账号拆解', hot_snapshot: '热词榜单解读', copy_analysis: '文案分析',
      copy_rewrite: '文案改写', shot_report: '分镜分析', batch_insight: '批次解读', self_review: '账号复盘'};
    box.innerHTML = (result.rows || []).map(row => '<div class="home-row lib-report-row">' +
      '<button class="home-row-main" type="button" data-lib-open-report="' + Number(row.id) + '">' +
      '<span class="home-row-text"><b>' + esc(row.title) + '</b><small>' +
      esc([labels[row.kind] || row.kind, fmtTime(row.created_at)].join(' · ')) + '</small></span></button>' +
      '<button type="button" class="ghost-btn" data-lib-open-report="' + Number(row.id) + '">查看报告</button></div>').join('')
      || '<p class="empty">暂时没有已保存的分析成果。</p>';
    box.onclick = event => {
      const button = event.target.closest('[data-lib-open-report]');
      if (button) openLibraryReport(Number(button.dataset.libOpenReport));
    };
  } catch {
    if (request === LIB.reportRequest) box.textContent = '成果读取失败，请刷新预览重试。';
  }
}

async function openLibraryReport(id) {
  try {
    const result = await api('/api/reports/' + id);
    if (!result.report) throw Error('报告不存在');
    const { title, kind, payload = {} } = result.report;
    const doc = payload.report_document || payload;
    if (kind === 'account_batch' && doc.markdown) return openInsightModal({...payload, ...doc, title}, 0);
    if (kind === 'batch_insight' && doc.markdown) return openInsightModal({...doc, title}, id);
    if (kind === 'hot_snapshot' && doc.markdown) return openInsightModal({...doc, title}, 0);
    $('#compactTitle').textContent = title || 'AI 成果';
    $('#compactBody').innerHTML = doc.markdown ? reportText(doc.markdown)
      : renderResult({...payload, title, view: payload.view || (kind === 'copy_analysis' ? 'copy_analysis' : 'report')});
    showCompactRead();
  } catch (error) { toast(error.message || '报告读取失败'); }
}

async function loadLibrary() {
  const request = ++LIB.request;
  let lib;
  if (!LIB.data) $('#batchGrid').innerHTML = '<p class="empty">正在读取素材批次…</p>';
  if (LIB.tab === 'ai') return loadLibraryReports();
  if (LIB.tab === 'tasks') return loadLibraryTaskResults();
  try {
    lib = await api('/api/library?view=compact');
    if (request !== LIB.request) return;
    if (!lib.ok) throw Error(lib.error || '读取失败');
  } catch (e) {
    if (request === LIB.request) {
      if (!LIB.data) {
        $('#batchGrid').innerHTML = '<div class="empty"><p role="status">暂时无法读取素材批次。</p>'
          + '<button type="button" class="ghost-btn" id="retryLibrary">重试</button></div>';
        $('#retryLibrary').onclick = loadLibrary;
      } else toast('内容库读取失败：' + e.message);
    }
    return;
  }
  LIB.data = lib; LIB.rows = lib.rows || []; LIB.groups = lib.groups || [];
  LIB.hotBoards = lib.hot_boards || [];
  const hotLabels = {hot_topic_search:'热搜关联视频', hot_today_hot:'今日热搜', hot_topic_rank:'话题榜',
    hot_trend_rank:'趋势榜', hot_rising_hot:'上升热点', hot_high_like_rate:'高点赞率',
    hot_low_fan:'低粉爆款', hot_video_hot:'视频热榜', hot_high_follow_rate:'高涨粉率',
    hot_music_rank:'音乐榜'};
  LIB.rows.forEach(b => { if (hotLabels[b.kind]) b.type_label = hotLabels[b.kind]; });
  $('#libCount').textContent = LIB.rows.length;
  const hotPanel = $('#libHotPanel');
  if (hotPanel && hotPanel.getClientRects().length) {
    api('/api/hotboard').then(hot => {
      if (request === LIB.request && hot.ok) renderHotOverview(hot);
    }).catch(() => {});
  }
  const isHotKind = b => String(b.kind || '').startsWith('hot_');
  const kinds = [...new Set(LIB.rows.filter(b => !isHotKind(b)).map(x => x.type_label || '批次'))];
  const sel = $('#batchTypeFilter'), prev = sel.value;
  sel.innerHTML = '<option value="">全部类型</option>' +
    kinds.map(k => `<option value="${esc(k)}">${esc(k)}</option>`).join('');
  if (kinds.includes(prev)) sel.value = prev;
  $('#batchSearch').oninput = e => { LIB.q = e.target.value; LIB.visible = 12; renderLibSections(); };
  sel.onchange = e => { LIB.type = e.target.value; LIB.visible = 12; renderLibSections(); };
  $('#libLoadMore').onclick = () => { LIB.visible += 12; renderLibSections(); };
  document.querySelectorAll('#libScope button').forEach(b =>
    b.onclick = () => setLibScope(b.dataset.scope));
  LIB.q = $('#batchSearch').value || ''; LIB.type = sel.value || '';
  const alive = new Set(LIB.rows.map(b => Number(b.id)));
  LIB.picked = new Set([...LIB.picked].filter(id => alive.has(id)));
  loadLibraryHotTasks();
  setLibScope(LIB.scope);
  if (BAT.id && $('#libraryBatch').style.display !== 'none') loadBatch();
}

function loadLibraryHotTasks() {
  LIB.hotRuns = (LIB.hotBoards || []).filter(b => b.run_id).map(b => ({
    id: b.run_id, task_key: b.task_key, hotName: b.name,
    status: b.status || 'none', created_at: b.run_at || '',
    latestRunId: b.latest_run_id, latestStatus: b.latest_status, latestAt: b.latest_at,
    _batchId: Number(b.batch_id || 0), batch: b.batch || null,
    chartCount: Number(b.chart_count || 0), chartAt: b.chart_at || '', videoTarget: Number(b.music_videos_requested || 0),
    hotWordCount: Number(b.hot_word_count || 0), hotWords: b.hot_words || [],
    workCollectionError: b.work_collection_error || '',
    detail: b.detail || '', topicBatchIds: new Set(b.topic_batch_ids || [])
  }));
  const liveRuns = new Set(LIB.hotRuns.map(r => r.id));
  LIB.pickedRuns = new Set([...LIB.pickedRuns].filter(id => liveRuns.has(id)));
}

async function openLibraryHotResults(key = '') {
  BAT.id = 0;
  $('#libraryList').style.display = 'none'; $('#libraryBatch').style.display = 'none';
  let host = $('#libraryHotDetail');
  if (!host) { host = document.createElement('div'); host.id = 'libraryHotDetail'; $('#libraryBatch').before(host); }
  host.style.display = '';
  host.innerHTML = '<button class="link-btn" id="backHotResults">← 返回内容库</button><div class="panel"><h1>榜单热点 · 任务结果</h1><p class="muted">正在读取已保存的任务结果…</p></div>';
  $('#backHotResults').onclick = () => { location.hash = '#library-section'; };
  let history = [];
  try {
    const lib = await api('/api/library');
    if (key === 'today_hot') {
      const today = new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Shanghai'}).format(new Date());
      history = (lib.rows || []).filter(batch => batch.kind === 'hot_today_hot' &&
        batch.item_count && (batch.created_at || '').slice(0, 10) < today);
    }
    LIB.hotBoards = lib.hot_boards || [];
    loadLibraryHotTasks();
  } catch (error) {
    if (location.hash === '#library-section/hot-results/' + key) {
      host.querySelector('.muted').textContent = '读取榜单结果失败：' + error.message;
    }
    return;
  }
  const runs = LIB.hotRuns.filter(r => r.task_key === key);
  if (location.hash !== '#library-section/hot-results' + (key ? '/' + key : '')) return;
  const results = await Promise.all(runs.map(r => api('/api/task-runs/' + (r.latestRunId || r.id)).catch(() => null)));
  const savedResult = runs[0]?.latestRunId && (runs[0].chartCount || runs[0]._batchId)
    ? await api('/api/task-runs/' + runs[0].id).catch(() => null) : null;
  const historical = key === 'today_hot' && !runs[0]?._batchId && history.length
    ? await api('/api/batches/' + history[0].id + '/posts').catch(() => null) : null;
  if (location.hash !== '#library-section/hot-results/' + key) return;
  host.innerHTML = `<button class="link-btn" id="backHotResults">← 返回内容库</button><div class="panel"><h1>${esc(runs[0]?.hotName || '榜单结果')}</h1><p class="muted">${runs.length ? '显示该功能最近一次保存的任务结果。' : '当前工作区暂无该榜单的采集记录。'}</p></div>` +
    runs.map((run, i) => {
      const result = results[i]?.task?.result;
      const d = result?.data;
      const batchButton = run._batchId ? `<p><button class="ghost-btn" data-hot-batch="${run._batchId}">${run.latestRunId ? '查看上次保存的作品' : '查看本批作品'}</button></p>` : '';
      const videoSample = ['low_fan','video_hot','high_like_rate','high_follow_rate'].includes(run.task_key);
      const proxyMetric = (d?.columns || []).some(c => String(c).includes('赞粉比'));
      const legacyMetric = ['rising_hot','high_like_rate','high_follow_rate'].includes(run.task_key) && run.status === 'done'
        && !d?.board_metric && !proxyMetric && !(run.task_key === 'rising_hot' && d?.columns?.includes('热度增量'));
      const caveat = legacyMetric ? '<p class="muted">历史结果使用近似口径，不能当作真实涨幅、点赞率或涨粉率。重新运行会按新口径保存作品批次。</p>'
        : proxyMetric ? '<p class="muted">抖音网页不返回播放量/涨粉数，这批用 点赞÷粉丝（赞粉比）作代理指标，只表示相对粉丝规模的突出程度，不是平台真实点赞率或涨粉率榜。</p>'
        : videoSample && !d?.board_metric && d?.topic_batches?.length ? '<p class="muted">关联样本来自热词检索。</p>' : '';
      const topicButtons = (d?.topic_batches || []).filter(x => run.topicBatchIds.has(Number(x.batch_id))).map(x => `<button class="ghost-btn" data-hot-batch="${Number(x.batch_id)}">${esc(x.word)} · ${Number(x.matched)} 条作品</button>`).join('');
      const snapshot = ['today_hot','topic_rank','rising_hot','trend_rank'].includes(run.task_key)
        && d?.rows?.some(row => row['热词']);
      const savedData = savedResult?.task?.result?.data;
      const works = hotWorksHtml(d?.hot_works) || hotWorksHtml(savedData?.hot_works,
        '上次采集已保存的视频 · ' + fmtTime(run.created_at));
      const ranking = d?.saved_ranking;
      const summary = snapshot ? hotSnapshotHtml(d) : ranking?.rows.length ? savedBoardRankingHtml(ranking, ranking.rows, false)
        : d?.view === 'table' ? tableHtml(d.columns, d.rows, d.work_ids) : d?.body ? `<p>${esc(reportSummary(d.body))}</p>`
          : `<p class="muted">${esc(reportSummary(results[i]?.task?.detail || run.detail || '没有保存的榜单明细。'))}</p>`;
      const analysis = snapshot ? hotSnapshotAnalysisHtml(results[i].task.id)
        : run._batchId ? `<section class="hot-snapshot-analysis"><h3>榜单运营解读</h3><div data-ranking-highlights></div><form data-board-analysis="${run._batchId}">${rankingAnalysisFields('board' + run._batchId)}<button type="submit" class="primary-btn">AI 解读这批榜单</button> <span role="status"></span></form></section>` : '';
      const jump = works ? '<button type="button" class="ghost-btn" data-jump-board-works>查看关联视频</button>' : '';
      return `<section class="panel hot-result-section"><div class="panel-head"><h2>榜单概览</h2><div class="board-overview-meta"><span class="muted">${esc((run.latestAt || run.created_at || '').replace('T',' ').slice(0,16))} · 任务 ${run.latestRunId || run.id}</span>${jump}</div></div>${noticeBar(d?.notice)}${caveat}${summary}<p class="muted">${esc(reportSummary(result?.note))}</p>${topicButtons ? `<div class="hot-word-actions">${topicButtons}</div>` : ''}${works}${batchButton}${analysis}</section>`;
    }).join('') + (key === 'today_hot' ? `<section class="panel">
      <div class="panel-head"><h2>已保存的作品</h2><button class="ghost-btn" id="matchSavedToday">匹配当天已保存的作品</button></div>
      ${hotWorksHtml(historical?.rows?.slice(0, 6), '上次采集已保存的视频 · ' + fmtTime(history[0]?.created_at))}
      ${history.length ? `<h3>历史批次</h3><div class="hot-word-actions">${history.map(batch =>
        `<button class="ghost-btn" data-hot-batch="${batch.id}">${esc(batch.created_at.slice(0, 10))} · ${batch.item_count} 条</button>`).join('')}</div>` : ''}
    </section>` : '');
  $('#backHotResults').onclick = () => { location.hash = '#library-section'; };
  const matchSaved = $('#matchSavedToday');
  if (matchSaved) matchSaved.onclick = async () => {
    matchSaved.disabled = true;
    try {
      const result = await post('/api/tasks/enqueue', {key:'today_hot', params:{saved_today_only:true, limit:20}});
      if (result.ok) showSubmittedTask(result.run_id);
      else toast(result.error || '提交失败');
    } catch (error) { toast('提交失败：' + error.message); }
    finally { matchSaved.disabled = false; }
  };
  host.querySelectorAll('[data-hot-batch]').forEach(button => button.onclick = () => openBatch(Number(button.dataset.hotBatch)));
  host.querySelectorAll('[data-jump-board-works]').forEach(button => button.onclick = () => {
    const works = button.closest('.hot-result-section').querySelector('.board-works');
    works.scrollIntoView({block: 'start'});
    works.querySelector('.hot-work')?.focus({preventScroll: true});
  });
  host.querySelectorAll('[data-board-expand]').forEach(button => button.onclick = () => {
    const expanded = button.getAttribute('aria-expanded') === 'true';
    button.previousElementSibling.querySelectorAll('[data-board-extra]').forEach(row => { row.hidden = expanded; });
    button.setAttribute('aria-expanded', String(!expanded));
    button.textContent = expanded ? '查看全部 ' + button.dataset.boardExpand + ' 条' : '收起榜单';
  });
  host.querySelectorAll('[data-snapshot-analysis]').forEach(form => {
    bindRankingAnalysis(form, '/api/task-runs/' + Number(form.dataset.snapshotAnalysis) + '/snapshot-insight');
  });
  host.querySelectorAll('[data-board-analysis]').forEach(form => {
    bindRankingAnalysis(form, '/api/batches/' + Number(form.dataset.boardAnalysis) + '/insight');
  });
  host.querySelectorAll('[data-hot-topic]').forEach(button => button.onclick = () => {
    TASK_PREFILL = {key: 'find_topic', vals: {custom_need: button.dataset.hotTopic}};
    openTask('find_topic');
  });
  host.querySelectorAll('[data-search-hot-works]').forEach(button => button.onclick = () => {
    TASK_PREFILL = {key: 'keyword_search', vals: {keyword: button.dataset.searchHotWorks}};
    openTask('keyword_search');
  });
  host.querySelectorAll('[data-hot-result-word]').forEach(button => button.onclick = () => {
    const [i,j] = button.dataset.hotResultWord.split(':').map(Number);
    const word = results[i]?.task?.result?.data?.keywords?.[j];
    if (!word) return;
    TASK_PREFILL = {key:'keyword_search', vals:{keyword:word}};
    openTask('keyword_search');
  });
  window.scrollTo(0,0);
}

function hotSnapshotHtml(data) {
  const metric = data.columns.includes('热度增量') ? '热度增量' : '热度';
  const rows = data.rows.filter(row => row['热词']);
  const numbers = rows.map(row => row[metric]).filter(value => typeof value === 'number' && Number.isFinite(value));
  numbers.sort((a, b) => a - b);
  const max = numbers.at(-1);
  const median = numbers.length ? (numbers[Math.floor(numbers.length / 2)] + numbers[Math.floor((numbers.length - 1) / 2)]) / 2 : null;
  const display = value => value == null ? '未提供' : fmtShort(value);
  const cards = [['本次收录', rows.length + ' 条'], [metric + '中位数', display(median)], ['最高' + metric, display(max)]];
  const extra = data.columns.filter(key => !['排名', '热词', metric].includes(key)
    && !collectionSourceField.test(key) && collectionDisplayText(key) === key);
  const table = '<div class="hot-snapshot-table"><table><thead><tr>' + ['排名','热词',metric,...extra].map(key =>
    '<th scope="col">' + esc(key) + '</th>').join('') + '</tr></thead><tbody>' + rows.map((row, index) => {
      const value = typeof row[metric] === 'number' ? row[metric] : null;
      const width = max > 0 && value > 0 ? Math.min(100, value / max * 100) : 0;
      return (index >= 12 ? '<tr data-board-extra hidden>' : '<tr>') + '<td>' + (row['排名'] || index + 1) + '</td><td><span>' + esc(row['热词']) +
        '</span> <button type="button" class="link-btn" data-search-hot-works="' + esc(row['热词']) + '">搜视频</button>' +
        ' <button type="button" class="link-btn" data-hot-topic="' + esc(row['热词']) + '">找选题</button></td><td><div class="hot-snapshot-value">' +
        '<span class="hot-snapshot-meter" aria-hidden="true"><i style="width:' + width + '%"></i></span><b>' +
        esc(display(value)) + '</b></div></td>' + extra.map(key => '<td>' +
          reportEsc(typeof row[key] === 'number' && row[key] >= 1000 ? fmtShort(row[key]) : row[key] ?? '—') + '</td>').join('') + '</tr>';
    }).join('') + '</tbody></table></div>';
  return '<div class="hot-snapshot-kpis">' + cards.map(([label,value]) =>
    '<div class="kpi"><div class="k">' + esc(label) + '</div><div class="v">' + esc(value) + '</div></div>').join('') + '</div>' +
    table + boardExpandButton(rows.length);
}

function boardExpandButton(count) {
  return count > 12 ? '<button type="button" class="ghost-btn board-expand" aria-expanded="false" data-board-expand="' +
    count + '">查看全部 ' + count + ' 条</button>' : '';
}

function hotSnapshotAnalysisHtml(runId) {
  return '<section class="hot-snapshot-analysis"><h3>榜单运营解读</h3><div data-ranking-highlights></div>' +
    '<form data-snapshot-analysis="' + Number(runId) + '">' + rankingAnalysisFields('snapshot' + Number(runId)) +
    '<button type="submit" class="primary-btn">AI 解读这批榜单</button> <span role="status"></span></form></section>';
}
async function logoutDouyin(button) {
  const dialog = $('#accountLogoutDialog');
  const owner = PROF.owner;
  if (button.disabled || owner <= 0 || dialog.open) return;
  dialog.returnValue = '';
  dialog.showModal();
  await new Promise(resolve => dialog.addEventListener('close', resolve, { once: true }));
  if (dialog.returnValue !== 'logout' || PROF.owner !== owner) return;
  button.disabled = true;
  button.textContent = '正在退出…';
  $('#pfSyncMsg').textContent = '';
  try {
    const result = await post('/api/accounts/logout', {owner_id: owner});
    if (!result.ok) {
      $('#pfSyncMsg').textContent = result.hint || '退出失败，请重试。';
      return;
    }
    ++PROF.request;
    PROF.owner = 0;
    PROF.cur = null;
    PROF.account = null;
    void refreshLiveLogin(true);
    returnHomeAfterLogout();
    toast('已退出抖音登录');
  } catch {
    $('#pfSyncMsg').textContent = '暂时无法确认退出状态，请刷新后查看。';
  } finally {
    button.disabled = false;
    button.textContent = '退出抖音登录';
  }
}

async function bindSelfAccount(btn = $('#btnBindSelf'), profileId = 0, onlyIfUnbound = false, loginToken = '') {
  if (!btn || btn.disabled) return;
  btn.disabled = true; btn.textContent = '正在读取登录账号…';
  try {
    const r = await post('/api/accounts/bind-self', { profile_id: profileId, only_if_unbound: onlyIfUnbound,
      ...(loginToken ? { login_token: loginToken } : {}) });
    if (r.ok) {
      toast(r.message || '已绑定当前登录账号');
      if ($('#sec-home').classList.contains('active')) await loadHome(0);
      return true;
    } else {
      toast(r.hint || ('绑定失败：' + (r.error || '')));
    }
  } catch (e) {
    toast('绑定失败：' + e.message);
  } finally {
    btn.disabled = false;
    if (btn.id === 'btnSyncAccount') applyLiveButtons();
    else btn.textContent = '绑定当前登录账号';
  }
}

function openBatch(id, postId = 0) {
  const route = "#library-section/" + id + (postId ? "/" + postId : "");
  if (location.hash !== route) {
    location.hash = route;
    return;
  }
  BAT.id = id; BAT.type = ''; BAT.metric = 'plays'; BAT.days = 0; BAT.selected = []; BAT.dist = '';
  $('#batchWorkSearch').value = '';
  $('#batchWorkType').value = '';
  $('#batchWorkStatus').value = '';
  const hotDetail = $('#libraryHotDetail'); if (hotDetail) hotDetail.style.display = 'none';
  $('#libraryList').style.display = 'none'; $('#libraryBatch').style.display = 'none';
  $('#crumb').textContent = '内容库 / 批次内容';
  window.scrollTo(0, 0);
  loadBatch().then(() => {
    if (postId && location.hash === route && BAT.posts.some(row => row.id === postId)) return openContent(postId);
  }).catch(() => {
    if (location.hash !== route) return;
    toast('当前工作区无法打开这个批次');
    backLibrary();
  });
}
function backLibrary() {
  if (location.hash !== '#library-section') {
    location.hash = '#library-section';
  }
  BAT.id = 0; BAT.selected = [];
  $('#libraryList').style.display = ''; $('#libraryBatch').style.display = 'none';
  $('#crumb').textContent = '内容库';
  window.scrollTo(0, 0);
  loadLibrary();
}
function hasUsableBatchTranscript(row) {
  return Boolean(row.transcript?.trim() && !row.transcript.includes('�'));
}

function setBatchHeaderMode(storyboard) {
  $('#libraryBatch').classList.toggle('storyboard-batch', storyboard);
  $(storyboard ? '#shotBatchTabs' : '#standardBatchTabs').append($('#batchTabBar'));
  $('#shotBatchTabNote').hidden = !storyboard;
  $('#shotAttachments').hidden = !storyboard;
  $('#batchNote').hidden = storyboard;
  $('#batchDescription').hidden = storyboard;
  $('#batchAccount').hidden = storyboard;
  $('#btnStoryboardExport').hidden = !storyboard;
  const missing = BAT.posts.filter(row => row.content_type !== 'image' && !hasUsableBatchTranscript(row)).length;
  const refill = $('#btnBatchRefill');
  refill.hidden = !storyboard && !missing;
  refill.textContent = storyboard ? '补提口播' : '补提口播 · ' + missing + ' 条';
  const hotLink = $('#batchHotResultLink');
  if (hotLink) hotLink.hidden = storyboard;
}

let batchLoadSequence = 0;
async function loadBatchOverview() {
  const id = BAT.id;
  const request = ++batchLoadSequence;
  try {
    const result = await api(batchOverviewPath(id));
    if (request !== batchLoadSequence || BAT.id !== id) return;
    if (!result.batch) throw Error('未能读取排行榜');
    BAT.data = result;
    renderBatch(result);
  } catch {
    if (request !== batchLoadSequence || BAT.id !== id) return;
    BAT.days = BAT.data.days || 0;
    BAT.metric = BAT.data.requested_metric || BAT.data.metric;
    updateBatchDateTabs(BAT.days);
    toast('排行榜加载失败，请重试');
  }
}

function batchOverviewPath(id) {
  return '/api/batches/' + id + '?type=' + BAT.type + '&metric=' + BAT.metric + '&days=' + BAT.days;
}

function updateBatchDateTabs(days) {
  $('#batchDateTabs').querySelectorAll('button').forEach(button => {
    const selected = Number(button.dataset.days) === days;
    button.classList.toggle('on', selected);
    button.setAttribute('aria-pressed', String(selected));
  });
}

async function loadBatch() {
  BAT.lastFetch = Date.now();
  ensureJobPoll();
  const bid = BAT.id;
  if (!bid) return;
  const request = ++batchLoadSequence;
  const [d, p] = await Promise.all([
    api(batchOverviewPath(bid)),
    api('/api/batches/' + bid + '/posts?type=' + BAT.type),
  ]);
  if (request !== batchLoadSequence || BAT.id !== bid) return;
  if (!d.batch || !Array.isArray(p.rows)) throw new Error(d.error || p.error || 'BATCH_NOT_FOUND');
  BAT.data = d; BAT.posts = p.rows || [];
  if (d.batch && d.batch.kind === 'storyboard') {
    const s = await api(`/api/batches/${BAT.id}/shots`);
    if (request === batchLoadSequence && BAT.id === bid) {
      renderShotBatch(d, s);
      $('#libraryBatch').style.display = '';
    }
    return;
  }
  BAT.isShot = false;
  setBatchHeaderMode(false);
  $('#batchMusicChart').style.display = 'none';
  $('#batchMusicChart').textContent = '';
  $('#batchShots').style.display = 'none';
  ['batchOverview', 'batchWorks', 'batchReports', 'batchAI'].forEach(id => {
    const el = $('#' + id); if (el) el.style.display = '';
  });
  const activeSub = BAT.renderedId === bid
    ? ($('#batchSubtabs [data-bsub].on')?.dataset.bsub || 'overview') : 'overview';
  $('#batchSubtabs').innerHTML = `<button data-bsub="overview" class="on">概览</button>
    <button data-bsub="works">作品</button><button data-bsub="reports">报告与成果</button>`;
  setBatchSub(['overview', 'works', 'reports'].includes(activeSub) ? activeSub : 'overview');
  renderBatch(d); applyBatchWorkFilters();
  BAT.renderedId = bid;
  $('#libraryBatch').style.display = '';
  loadBatchReports(BAT.id);
  loadInsight(BAT.id);
  if (['hot_music_rank', 'music_video_samples'].includes(d.batch?.kind)) {
    const result = await api('/api/batches/' + bid + '/music-chart').catch(() => null);
    if (request !== batchLoadSequence || BAT.id !== bid || !result?.chart) return;
    $('#batchMusicChart').innerHTML = musicChartHtml(result.chart, true);
    $('#batchSubtabs').insertAdjacentHTML('beforeend', '<button data-bsub="music">歌曲榜</button>');
  }
}

async function loadBatchReports(bid) {
  const panel = $('#batchReports');
  if (!panel) return;
  let reports = [];
  try { reports = (await api(`/api/batches/${bid}/reports`)).reports || []; } catch {}
  if (BAT.id !== bid) return;
  panel.innerHTML = `<div class="panel"><div class="panel-head batch-report-head"><h2>已保存的成果</h2>
    <div class="batch-report-actions">
      <span class="muted batch-report-count">${reports.length} 份报告</span>
      ${BAT.data?.batch?.kind === 'account_breakdown' ? '<button class="ghost-btn" type="button" id="batchRebuildBreakdown">更新本批拆解报告</button>' : ''}
      <div id="batchReportToolbar" class="batch-report-toolbar" role="group" aria-label="当前报告操作" hidden>
        <button type="button" class="primary-btn" id="batchReportOpen">打开全文</button>
        <button type="button" class="ghost-btn" id="batchReportCopy">复制报告</button>
        <button type="button" class="ghost-btn" id="batchReportMarkdown">下载 Markdown</button>
        <a class="ghost-btn" id="batchReportSamples" hidden>下载报告样本表</a>
      </div>
      <div class="batch-report-manage">
      ${reports.length ? '<button type="button" class="ghost-btn" id="btnCancelReportDelete" hidden>取消</button><button type="button" class="ghost-btn" id="btnDeleteReports">删除</button>' : ''}
    </div></div></div><div id="savedBatchReports"></div></div>`;
  const box = $('#savedBatchReports');
  $('#batchRebuildBreakdown')?.addEventListener('click', async event => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const result = await post('/api/tasks/enqueue', {
        key: 'account_breakdown', owner_id: BAT.data?.owner_id,
        params: {sample_batch_id: bid, reuse_sample_batch: true, with_comments: true},
      });
      if (!result.ok) return toast(result.error || '报告任务提交失败');
      if (BAT.id === bid) showSubmittedTask(result.run_id);
    } catch {
      toast('报告任务提交失败，请重试');
    } finally {
      button.disabled = false;
    }
  });
  if (!reports.length) { box.innerHTML = '<div class="empty">这个批次还没有报告。可运行对标账号拆解或生成榜单解读。</div>'; return; }
  const documents = reports.map(r => {
    const payload = r.payload || {};
    const doc = payload.report_document;
    const markdown = doc?.markdown || payload.markdown || '';
    return {...doc, markdown, sections: doc?.sections || payload.sections || parseMdSections(markdown).slice(1)};
  });
  box.innerHTML = reports.map((r, i) => {
    const doc = documents[i];
    const tabs = '<div class="method-tabs">' + ['显示全文', ...doc.sections.map(section => section.title)]
      .map((title, j) => '<button data-report-tab="' + i + ':' + j + '" class="' + (j === 0 ? 'on' : '')
        + '">' + esc(title) + '</button>').join('') + '</div>';
    const body = doc.markdown
      ? tabs
        + '<div class="report-readable" id="savedReportText' + i + '">' + reportText(doc.markdown, doc.references) + '</div>'
      : renderResult({...r.payload, view: 'report'});
    return '<div class="batch-report-row"><label class="batch-report-pick" hidden><input type="checkbox" value="'
      + Number(r.id) + '" aria-label="选择报告 ' + esc(r.title) + '"></label>'
      + '<details class="saved-report" name="batch-report-preview" data-report-index="' + i + '"' + (i === 0 ? ' open' : '') + '><summary>'
      + esc(r.title) + ' <span class="muted">' + esc((r.created_at || '').replace('T', ' ').slice(0, 16))
      + ' · ' + esc(r.engine || '本地') + '</span></summary>'
      + '<div class="saved-report-body">' + body + '</div></details></div>';
  }).join('');
  const remove = $('#btnDeleteReports'), cancel = $('#btnCancelReportDelete');
  const picks = [...box.querySelectorAll('.batch-report-pick input')];
  let choosing = false, deleting = false;
  let expanded = [];
  const toolbar = $('#batchReportToolbar');
  const samples = $('#batchReportSamples');
  const currentIndex = () => Number(box.querySelector('.saved-report[open]')?.dataset.reportIndex);
  const updateReportToolbar = () => {
    const i = currentIndex();
    const doc = documents[i];
    toolbar.hidden = choosing || !doc?.markdown;
    if (toolbar.hidden) return;
    const report = reports[i];
    samples.hidden = report.kind !== 'account_batch' || doc.breakdown_count === undefined;
    if (!samples.hidden) samples.href = '/api/batches/' + Number(bid) + '/export.xlsx?report_id=' + Number(report.id);
  };
  box.addEventListener('toggle', updateReportToolbar, true);
  updateReportToolbar();
  const selected = () => picks.filter(input => input.checked);
  function updateDeleteControls() {
    updateReportToolbar();
    const count = selected().length;
    remove.disabled = deleting || (choosing && !count);
    remove.textContent = deleting ? '删除中…' : choosing ? `删除选中（${count}）` : '删除';
    remove.className = choosing ? 'danger-btn' : 'ghost-btn';
    cancel.hidden = !choosing;
    cancel.disabled = deleting;
    picks.forEach(input => {
      input.closest('label').hidden = !choosing;
      input.disabled = deleting;
    });
  }
  box.addEventListener('change', updateDeleteControls);
  cancel.onclick = () => {
    choosing = false;
    picks.forEach(input => { input.checked = false; });
    expanded.forEach(report => { report.open = true; });
    expanded = [];
    updateDeleteControls();
    remove.focus();
  };
  remove.onclick = async () => {
    if (!choosing) {
      choosing = true;
      expanded = [...box.querySelectorAll('.saved-report[open]')];
      expanded.forEach(report => { report.open = false; });
      updateDeleteControls();
      picks[0].focus();
      return;
    }
    const ids = selected().map(input => Number(input.value));
    if (deleting || !ids.length || BAT.id !== bid) return;
    deleting = true;
    updateDeleteControls();
    try {
      const r = await post(`/api/batches/${bid}/reports/delete`, {owner_id: BAT.data.owner_id, report_ids: ids});
      if (!r.ok) throw Error(r.error || '删除失败');
      toast(r.deleted ? `已删除 ${r.deleted} 份报告` : '选中的报告已不存在');
      if (BAT.id === bid && panel.contains(box)) {
        await Promise.all([loadBatchReports(bid), loadInsight(bid)]);
        if (BAT.id === bid) ($('#btnDeleteReports') || $('#batchSubtabs [data-bsub="reports"]'))?.focus();
      }
    } catch (error) {
      toast('删除失败：' + error.message);
    } finally {
      deleting = false;
      updateDeleteControls();
    }
  };
  box.querySelectorAll('[data-report-tab]').forEach(button => button.onclick = () => {
    const [i, j] = button.dataset.reportTab.split(':').map(Number);
    const doc = documents[i];
    const section = j ? doc.sections[j - 1] : null;
    $('#savedReportText' + i).innerHTML = section ? reportSection(reports[i].payload, section) : reportText(doc.markdown, doc.references);
    button.parentElement.querySelectorAll('button').forEach(x => x.classList.toggle('on', x === button));
  });
  $('#batchReportCopy').onclick = () => {
    const doc = documents[currentIndex()];
    if (choosing || !doc?.markdown) return;
    navigator.clipboard.writeText(doc.markdown)
      .then(() => toast('报告已复制')).catch(() => toast('复制失败'));
  };
  $('#batchReportMarkdown').onclick = () => {
    const i = currentIndex();
    if (!choosing && documents[i]?.markdown) downloadMarkdown(reports[i].title, documents[i].markdown);
  };
  $('#batchReportOpen').onclick = () => {
    const i = currentIndex();
    if (choosing || !documents[i]?.markdown) return;
    const report = reports[i];
    openInsightModal({...report.payload, ...documents[i], title: report.title, batch_name: BAT.data?.batch?.name},
      report.kind === 'batch_insight' ? report.id : 0);
  };
}

function reportText(text, references) {
  const html = mdToHtml(text);
  if (!references?.length) return html;
  const ids = new Map(references.filter(ref => Number(ref.id) > 0).map(ref => [ref.ref, Number(ref.id)]));
  const template = document.createElement('template');
  template.innerHTML = html;
  const walker = document.createTreeWalker(template.content, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) if (/\[R\d+\]/.test(walker.currentNode.data)) nodes.push(walker.currentNode);
  for (const node of nodes) {
    const parts = node.data.split(/(\[R\d+\])/);
    node.replaceWith(...parts.map(part => {
      const id = ids.get(part.slice(1, -1));
      if (!id || !/^\[R\d+\]$/.test(part)) return part;
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'link-btn report-inline-ref';
      button.dataset.openPost = id;
      button.textContent = part;
      return button;
    }));
  }
  return template.innerHTML;
}

function reportSection(payload, section) {
  const document = payload.report_document || payload;
  if (section.title === '内容结构与表达方法' && document.breakdown_count !== undefined) {
    return reportText('## ' + section.title + '\n\n' + section.body, document.references);
  }
  const rows = (items, fields) => Array.isArray(items) && items.length && typeof items[0] === 'object'
    ? tableHtml(fields.map(f => f[1]), items.map(item => fields.map(f => String(item[f[0]] ?? '—')))) : '';
  if (section.key === 'sources' && payload.citations?.length) {
    const cited = new Set(section.refs);
    return '<h3>作品引用</h3><ul class="report-references">' + payload.citations.filter(ref => cited.has(ref.ref))
      .map(ref => '<li><button type="button" class="link-btn" data-open-post="' + Number(ref.id) + '">'
        + esc(ref.ref + ' · ' + ref.title) + '</button><span>' + esc(payload.metric + ' ' + ref.value) + '</span></li>').join('') + '</ul>';
  }
  if (section.title === '原始作品与评论证据') {
    const references = payload.report_document?.references || payload.references || [];
    if (references.length) return '<h3>原始作品与评论证据</h3><ul class="report-references">'
      + references.map(ref => '<li><button class="link-btn" data-open-post="' + Number(ref.id)
        + '">' + esc(ref.ref + ' · ' + ref.title) + '</button><span>赞 ' + fmtMetric(ref.likes)
        + ' · 评论 ' + fmtMetric(ref.comments) + '</span></li>').join('') + '</ul>';
  }
  let tables = '';
  if (section.title === '内容结构与表达方法') {
    tables += rows(payload.topic_structure, [['direction','选题方向'],['evidence','作品依据'],['weight','权重估计']]);
    tables += rows(payload.hooks, [['title','开场线索'],['type','类型'],['why','依据与作用']]);
    tables += rows(payload.content_skeleton, [['phase','阶段'],['function','作用'],['technique','依据与方法']]);
  } else if (section.title === '下一步验证') {
    tables = rows(payload.next_validation, [['test','验证问题'],['method','做法'],['metrics','观察指标'],['stop','停止或调整条件']]);
  } else if (section.title === '可复用打法' && !payload.reusable_actions?.some(item => item?.script)) {
    tables = rows(payload.reusable_actions, [['title','打法'],['evidence','依据'],['steps','执行步骤'],['boundary','适用条件与限制']]);
  }
  return tables && document.breakdown_count === undefined ? `<h3>${esc(section.title)}</h3>${section.title === '下一步验证' ? '<p>以下为建议实验，尚未执行。</p>' : ''}${tables}` : reportText('## ' + section.title + '\n\n' + section.body, document.references);
}

/* ---------- 榜单解读（AI 要点 + 完整报告） ---------- */
const INSIGHT = { data: null, pending: false, reading: null, rankingReportId: 0, tab: '显示全文', parts: [] };
let insightLoadSequence = 0;

function rankingAnalysisFields(prefix) {
  return '<div class="ranking-analysis-fields"><div class="field"><label for="' + prefix + 'Requirements">补充要求（选填）</label>' +
    '<textarea id="' + prefix + 'Requirements" name="requirements" maxlength="1500" rows="3" placeholder="例如：哪些热点适合我的账号？给出可拍的切入点和验证方式。"></textarea></div>' +
    '<div class="ranking-analysis-picks"><div class="field"><label for="' + prefix + 'Profile">使用运营资料</label>' +
    '<select id="' + prefix + 'Profile" name="profile"><option value="current">当前运营资料</option><option value="none">不使用运营资料</option></select></div>' +
    '<div class="field"><label for="' + prefix + 'Product">结合产品</label>' +
    '<select id="' + prefix + 'Product" name="product"><option value="0">不结合产品</option></select></div></div></div>';
}

function rankingAnalysisParams(form) {
  const {requirements, profile, product} = form.elements;
  return {requirements: requirements.value.trim(), use_profile: profile.value !== 'none',
    profile_id: Number(profile.value) || 0, product_id: Number(product.value) || 0};
}

async function loadRankingAnalysisOptions(form) {
  const [profiles, products] = await Promise.all([api('/api/profiles'), api('/api/products')]);
  if (!form.isConnected) return;
  for (const row of profiles.rows || []) form.elements.profile.add(new Option(row.name, row.id));
  for (const row of products.rows || []) form.elements.product.add(new Option(row.name, row.id));
}

function renderRankingHighlights(host, report, open) {
  if (!report) return;
  const keys = ['signals', 'opportunities', 'next'];
  const names = ['关键线索', '内容机会', '下一步验证'];
  const sections = keys.map(key => report.sections?.find(part => part.key === key));
  host.innerHTML = '<div class="insight-cards">' + sections.map((section, index) => section ?
    '<div class="insight-card"><h4>' + names[index] + '</h4><p>' + esc(section.body.split('\n\n')[0].slice(0, 220)) + '</p></div>' : '').join('') +
    '</div><button type="button" class="ghost-btn" data-read-ranking>阅读完整报告</button>';
  host.querySelector('[data-read-ranking]').onclick = open;
}

function bindRankingAnalysis(form, endpoint) {
  const button = form.querySelector('[type="submit"]');
  const status = form.querySelector('[role="status"]');
  const host = form.parentElement.querySelector('[data-ranking-highlights]');
  loadRankingAnalysisOptions(form).catch(() => {});
  let requested = false;
  api(endpoint).then(result => {
    if (!requested && form.isConnected && result.data) renderRankingHighlights(host, result.data, () => openInsightModal(result.data, 0));
  }).catch(() => {});
  form.onsubmit = async event => {
    event.preventDefault();
    requested = true;
    button.disabled = true;
    status.textContent = '正在解读已保存榜单…';
    try {
      const result = await post(endpoint, rankingAnalysisParams(form));
      if (!form.isConnected) return;
      if (!result.ok || !result.data?.markdown) throw Error(result.error || '没有生成报告');
      renderRankingHighlights(host, result.data, () => openInsightModal(result.data, 0));
      status.textContent = '报告已保存。';
      openInsightModal(result.data, 0);
    } catch (error) {
      status.textContent = '解读失败：' + error.message;
    } finally { button.disabled = false; }
  };
}

async function loadInsight(bid, polling = false) {
  const panel = $('#insightPanel');
  if (!panel) return;
  const request = ++insightLoadSequence;
  try {
    const r = await api(`/api/batches/${bid}/insight`);
    if (BAT.id !== bid || request !== insightLoadSequence) return;
    const changed = INSIGHT.data?.report_id !== r.data?.report_id;
    INSIGHT.data = r.data || null;
    INSIGHT.pending = Boolean(r.pending);
    if (polling && changed && $('#btnCancelReportDelete')?.hidden !== false) loadBatchReports(bid);
    if (INSIGHT.pending) setTimeout(() => {
      if (BAT.id === bid && request === insightLoadSequence) loadInsight(bid, true);
    }, 3500);
  } catch {
    if (BAT.id !== bid || request !== insightLoadSequence) return;
    INSIGHT.data = null;
    INSIGHT.pending = false;
  }
  panel.style.display = '';
  renderInsight();
}

function renderInsight() {
  const d = INSIGHT.data;
  $('#btnReadInsight').disabled = !d;
  if (!d) {
    const n = (BAT.data && BAT.data.ranking_total) || 0;
    $('#insightMeta').textContent = INSIGHT.pending ? '正在后台生成这批作品的完整解读。'
      : '还没有解读过这批榜单。解读只读已保存记录，不重新采集、不转写。';
    $('#insightCards').innerHTML = `<div class="insight-empty">
      <b>${INSIGHT.pending ? '正在根据' : '点下方按钮，使用'}这 ${n} 条记录生成可核对的解读</b>
      <span>· 题材分布、表达结构和互动线索</span>
      <span>· 作品反例、评论证据和可复用打法</span>
      <span>· 下一步验证与本次样本限制</span>
    </div>`;
    return;
  }
  const when = (d.saved_at || d.generated_at || '').replace('T', ' ').slice(0, 16);
  const sections = d.sections || [];
  $('#insightMeta').textContent = `${when} 保存的报告 · ${d.sample} 条作品 · ${d.metric}口径 · ${sections.length} 个章节`;
  const summary = ['signals', 'opportunities', 'next']
    .map(key => sections.find(section => section.key === key)).filter(Boolean).slice(0, 3);
  $('#insightCards').innerHTML = (summary.length ? summary : sections.slice(0, 3)).map(s => {
    const paras = (s.body || '').split('\n\n').filter(p => p && !/^[#>|]/.test(p)).slice(0, 2);
    const headline = {signals: '关键线索', opportunities: '内容机会', next: '下一步验证'}[s.key] || s.title;
    return `<div class="insight-card"><h4>${esc(headline)}</h4>
      ${paras.map(p => `<p>${esc(p)}</p>`).join('')}
      ${s.refs?.length ? `<div class="refs">依据 ${s.refs.map(x => '[' + esc(x) + ']').join('、')}</div>` : ''}</div>`;
  }).join('');
}

function parseMdSections(md) {
  // 「显示全文」= 整份 markdown，其余 tab 各自对应一个 ## 小节
  const out = [{ title: '显示全文', body: md.trim() }];
  const lines = md.split('\n');
  let cur = null;
  for (const ln of lines) {
    const m = ln.match(/^##\s+(.+)$/);
    if (m) { cur = { title: m[1].trim(), lines: [] }; out.push(cur); }
    else if (cur) cur.lines.push(ln);
  }
  return out.map(s => ({ title: s.title, body: s.body !== undefined ? s.body : s.lines.join('\n').trim() }));
}

function openInsightModal(d = INSIGHT.data, rankingReportId = d?.report_id) {
  if (!d) { toast('先生成解读再阅读'); return; }
  INSIGHT.reading = d;
  INSIGHT.rankingReportId = rankingReportId || 0;
  $('#insightSendToVideo').hidden = !INSIGHT.rankingReportId;
  INSIGHT.parts = d.sections?.length
    ? [{title:'显示全文',body:d.markdown}, ...d.sections]
    : parseMdSections(d.markdown || '');
  INSIGHT.tab = '显示全文';
  $('#insightTitle').textContent = d.title || `榜单解读报告 · ${d.batch_name || ''}.md`;
  const cites = (d.citations || d.references || d.snapshot_references || []).slice(0, 6);
  const sourceWorks = d.references?.length && !d.citations?.length;
  const focus = $('#insightFocus');
  const modal = $('#insightModal');
  const scroll = $('#insightScroll');
  modal.classList.remove('is-focused');
  focus.setAttribute('aria-pressed', 'false');
  focus.textContent = '专注阅读';
  focus.onclick = () => {
    const enabled = modal.classList.toggle('is-focused');
    focus.setAttribute('aria-pressed', String(enabled));
    focus.textContent = enabled ? '退出专注阅读' : '专注阅读';
    scroll.scrollTop = 0;
  };
  scroll.setAttribute('aria-label', sourceWorks ? '对标拆解报告正文' : '榜单解读正文');
  $('#insightSource').innerHTML = `这份成果对应的${d.snapshot_references ? '热词' : '作品'} · 共 ${Number(d.sample ?? d.sample_count ?? 0)} 条
    ${d.snapshot_references ? '<ul>' + cites.slice(0, 2).map(c => '<li>' + esc(c.title) + '</li>').join('') + '</ul>' : ''}
    ${sourceWorks ? '<div class="report-references">' + cites.slice(0, 2).map(c =>
      '<button class="home-link" type="button" data-open-post="' + Number(c.id) + '">' + esc(c.title) + '</button>' +
      '<p class="muted">播放 ' + (c.plays ? fmt(c.plays) : '—') + ' · 赞 ' + fmtMetric(c.likes) + ' · 评论 ' + fmtMetric(c.comments) +
      ' · 收藏 ' + fmtMetric(c.collects) + ' · 分享 ' + fmtMetric(c.shares) + '</p>').join('') + '</div>' : ''}
    ${sourceWorks && d.batch_id ? '<a class="ghost-btn" data-insight-batch href="#library-section/' + Number(d.batch_id) + '">查看批次作品</a>' : ''}
    <div class="thumbs">${cites.map(c => c.cover
      ? `<img src="/api/cover?url=${encodeURIComponent(c.cover)}" alt="" title="${esc(c.title)}"
           onerror="this.style.display='none'">` : '').join('')}</div>`;
  $('#insightSource [data-insight-batch]')?.addEventListener('click', closeInsightModal);
  $('#insightTabs').innerHTML = INSIGHT.parts.map(p =>
    `<button data-itab="${esc(p.title)}" class="${p.title === INSIGHT.tab ? 'on' : ''}">${esc(p.title)}</button>`).join('');
  $('#insightTabs').querySelectorAll('[data-itab]').forEach(b => b.onclick = () => {
    INSIGHT.tab = b.dataset.itab;
    $('#insightTabs').querySelectorAll('[data-itab]').forEach(x =>
      x.classList.toggle('on', x.dataset.itab === INSIGHT.tab));
    renderInsightBody();
  });
  renderInsightBody();
  $('#insightModal').inert = false;
  $('#insightModal').classList.add('on'); $('#insightMask').classList.add('on');
  $('#insightClose').focus({preventScroll: true});
}

async function sendInsightToVideo(button) {
  const reportId = INSIGHT.rankingReportId;
  if (!reportId || button.disabled) return;
  const adapter = window.mediaWorkbenchIntegrations?.videoWorkbench;
  if (typeof adapter?.importRankingInsight !== 'function') {
    toast('视频工作台尚未接入，可先下载 .md 文件。');
    return;
  }
  button.disabled = true;
  button.textContent = '发送中…';
  try {
    const {ok, error, ...report} = await api(`/api/workspace/v1/ranking-insights/${reportId}/export`);
    if (!ok) throw Error(error || '读取报告失败');
    await adapter.importRankingInsight(report);
    toast('报告已发送到视频工作台');
  } catch (error) {
    toast('发送失败：' + (error.message || '请重试'));
  } finally {
    button.disabled = false;
    button.textContent = '发送到视频工作台';
  }
}

function renderInsightBody() {
  const p = INSIGHT.parts.find(x => x.title === INSIGHT.tab) || INSIGHT.parts[0];
  $('#insightBody').innerHTML = '<div class="report-readable">'
    + (p?.title === '显示全文' ? reportText(p.body, INSIGHT.reading.references) : p ? reportSection(INSIGHT.reading || {}, p) : '') + '</div>';
  $('#insightScroll').scrollTop = 0;
}

function closeInsightModal() {
  $('#insightModal').inert = true;
  $('#insightModal').classList.remove('on'); $('#insightMask').classList.remove('on');
}
let RANK_LIMIT = 12;


/* ---------- 紧凑阅读 / 筛选这批内容 ---------- */
function openCompactRead() {
  const rows = (BAT.data && BAT.data.ranking) || [];
  if (!rows.length) { toast('这批还没有作品'); return; }
  const off = BAT.data.play_available === false;
  $('#compactTitle').textContent = `全部内容 · ${rows.length} 条 · 按${BAT.data.metric_label}排序`;
  $('#compactBody').innerHTML = rows.map((r, i) => `<div class="compact-item">
    <span class="ci-n">${i + 1}</span>
    <div class="ci-t" data-post="${r.id}">${esc(r.title || '未命名作品')}
      <small>${[r.author, r.publish_at, r.duration_text !== '—' ? r.duration_text : '',
        r.like_rate != null ? '点赞率 ' + r.like_rate + '%' : '点赞率 未提供']
        .filter(Boolean).join(' · ')}</small></div>
    <span class="ci-v">${esc(r.value_text)}<br><small style="color:var(--faint);font-size:10.5px">赞 ${fmtMetric(r.likes)}${off ? '' : ' · 播放 ' + fmtMetric(r.plays)}</small></span>
  </div>`).join('');
  $('#compactBody').querySelectorAll('[data-post]').forEach(x =>
    x.onclick = () => openContent(Number(x.dataset.post)));
  showCompactRead();
}
let compactReturnFocus = null;
function showCompactRead() {
  const modal = $('#compactModal');
  if (!modal.classList.contains('on')) compactReturnFocus = document.activeElement;
  modal.inert = false;
  $('#compactModal').classList.add('on');
  $('#compactMask').classList.add('on');
  $('#compactBody').scrollTop = 0;
  $('#compactClose').focus({preventScroll: true});
}
function closeCompactRead() {
  $('#compactModal').classList.remove('task-trace-mode');
  clearTimeout(jobResultTimer);
  jobResultRequest++;
  $('#compactModal').inert = true;
  $('#compactModal').classList.remove('on'); $('#compactMask').classList.remove('on');
  compactReturnFocus?.focus({preventScroll: true});
  compactReturnFocus = null;
  if (/^#library-section\/tasks\/\d+$/.test(location.hash)) {
    history.replaceState(null, '', '#library-section/tasks');
  }
}

function renderRanking(d) {
  const rows = d.ranking || [];
  const off = d.play_available === false;
  const b = d.batch || {};
  const when = (b.created_at || '').slice(5, 16).replace('T', ' ');
  $('#rankTitle').textContent = d.account?.nickname ? d.account.nickname + ' · 作品概览' : '作品概览';
  $('#rankMeta').textContent = `已保存快照 · 批次建档时间：${when}`
    + ' · ' + (d.sample_size || 0) + ' / ' + (d.counts?.all || 0) + ' 条作品';
  const f = d.formula || {};
  $('#rankFormula').innerHTML = `<div>${esc(f.rule || '')}</div>`
    + (f.missing ? `<span class="miss">${esc(f.missing)}</span>` : '');

  const show = rows.slice(0, RANK_LIMIT);
  $('#rankTable').innerHTML = show.length ? show.map(r => {
    const meta = [
      r.author, r.followers ? '粉丝 ' + fmt(r.followers) : '',
      fmtMetric(r.likes) + ' 赞',
      r.like_rate != null ? '点赞率 ' + r.like_rate + '%' : '点赞率 未提供',
      r.duration_text !== '—' ? r.duration_text : '',
    ].filter(Boolean).join(' · ');
    return `<div class="rank-item">
      <span class="rk">${r.rank}</span>
      ${r.cover ? coverImg(r.cover, r.title, r.url, 'cov', true) : '<div class="cov-ph"></div>'}
      <div class="tt" data-post="${r.id}"><b>${esc(r.title || '未命名作品')}</b><small>${esc(meta)}</small></div>
      <div class="bar"><i style="width:${Math.max(1, r.percent)}%"></i></div>
      <span class="vv ${r.value ? '' : 'na'}">${esc(r.value_text)}</span>
    </div>`;
  }).join('') : '<div class="empty">这一批还没有作品，先采集。</div>';
  $('#rankTable').querySelectorAll('[data-post]').forEach(x =>
    x.onclick = () => openContent(Number(x.dataset.post)));

  const more = $('#btnRankMore');
  if (more) {
    more.style.display = rows.length > 12 ? '' : 'none';
    more.textContent = RANK_LIMIT >= rows.length ? '收起' : `查看当前全部 ${rows.length} 条`;
    more.onclick = () => {
      RANK_LIMIT = RANK_LIMIT >= rows.length ? 12 : rows.length;
      renderRanking(d);
    };
  }
  if ($('#rankCount')) {
    $('#rankCount').textContent = rows.length ? `共 ${rows.length} 条 · 当前显示 ${show.length} 条` : '';
  }
}

function renderBatchTimeline(d) {
  const metric = d.metric, rows = d.timeline || [];
  const dated = rows.filter(row => row.date && (metric !== 'plays' || row.value > 0))
    .sort((a, b) => a.date.localeCompare(b.date) || a.id - b.id);
  const positive = dated.map(row => row.value).sort((a, b) => a - b);
  const middle = Math.floor(positive.length / 2);
  const median = positive.length ? (positive[middle] + positive[Math.floor((positive.length - 1) / 2)]) / 2 : 0;
  const max = Math.max(1, ...positive);
  const threshold = median * 3;
  $('#batchDistHeading').textContent = '每条作品的' + d.metric_label + '（按发布时间）';
  $('#batchDistDesc').textContent = dated.length + ' / ' + rows.length + ' 条有可用数据'
    + (dated.length ? ' · 从较早到较新，点柱查看作品' : '');
  const host = $('#batchDist');
  if (!dated.length) {
    host.innerHTML = '<div class="empty">暂无可用于绘图的发布时间和指标。</div>';
    return;
  }
  host.innerHTML = '<div class="batch-timeline-scroll"><div class="batch-timeline" style="--bars:'
    + dated.length + '"><div class="batch-timeline-plot">'
    + (median > 0 ? '<i class="batch-timeline-line" style="bottom:' + (median / max * 100) + '%"></i>' : '')
    + dated.map(row => {
      const label = row.date + ' · ' + (row.title || '未命名作品') + ' · ' + d.metric_label + ' ' + fmt(row.value);
      return '<button class="batch-timeline-point' + (threshold > 0 && row.value >= threshold ? ' is-high' : '')
        + '" data-post="' + Number(row.id) + '" title="' + esc(label) + '" aria-label="' + esc(label)
        + '"><i style="--height:' + (row.value / max * 100) + '%"></i></button>';
    }).join('') + '</div><div class="batch-timeline-axis"><span>' + dated[0].date
    + '</span><span>' + dated[dated.length - 1].date + '</span></div></div></div>'
    + '<div class="batch-timeline-key"><span>虚线 · 本图中位数 ' + fmt(median)
    + '</span><span>强调色 · 达到本图中位数 3 倍</span></div>';
  host.querySelectorAll('[data-post]').forEach(button => button.onclick = () => openContent(Number(button.dataset.post)));
}

function renderBatch(d) {
  const b = d.batch || {}, c = d.counts || {};
  const saveBatch = $('#btnSaveTopicBatch');
  saveBatch.hidden = !b.id;
  saveBatch.disabled = false;
  saveBatch.textContent = d.topic_saved ? '取消整批收藏' : '收藏整批';
  saveBatch.setAttribute('aria-pressed', String(Boolean(d.topic_saved)));
  saveBatch.onclick = async () => {
    saveBatch.disabled = true;
    try {
      await post('/api/batches/' + Number(b.id) + '/topic-save', {owner_id: d.owner_id, enabled: !d.topic_saved});
      if (BAT.id === b.id) await loadBatchOverview();
      toast(d.topic_saved ? '已取消整批收藏' : '已收藏到选题库');
    } catch (error) { toast(error.message || '收藏操作失败'); }
    finally { saveBatch.disabled = false; }
  };
  $('#batchTitle').textContent = b.name || '批次内容';
  $('#batchCrumb').textContent = '批次内容';
  $('#btnExportBatchXlsx').title = `${b.name || '批次'}-样本表.xlsx`;
  $('#batchOtherFiles').textContent = c.transcript ? c.transcript + ' 条已有口播稿' : '';
  const batchNote = $('#batchNote');
  batchNote.hidden = b.kind === 'keyword_search';
  batchNote.textContent = batchNote.hidden ? '' :
    `建档于 ${(b.created_at || '').slice(5, 16).replace('T', ' ')} · ${d.sample_size} 条记录`;
  const hotResultLink = $('#batchHotResultLink');
  const sourceRun = LIB.hotRuns.find(r => r._batchId === b.id);
  const boardKey = sourceRun?.task_key || String(b.kind || '').replace(/^hot_/, '');
  const board = S.specs.find(s => s.key === boardKey && s.tab === '榜单热点');
  hotResultLink.hidden = !board;
  if (board) {
    hotResultLink.textContent = '查看榜单采集状态';
    hotResultLink.onclick = () => { location.hash = '#library-section/hot-results/' + boardKey; };
  }
  $('#btnRefreshBatch').hidden = b.kind === 'account_breakdown';
  const notes = [];
  if (b.kind === 'hot_rising_hot') notes.push('仅展示批次保存时近 7 天内发布的作品，优先采集近 2 天。');
  if (b.kind === 'hot_today_hot' && b.publish_day) {
    notes.push('仅展示北京时间 ' + b.publish_day + ' 发布的作品。');
  } else if (b.publish_window_days === 7 && b.kind !== 'hot_rising_hot') {
    notes.push('仅展示批次保存时近 7 天内发布的作品。');
  }
  if (b.kind === 'hot_topic_search') notes.push('热搜词逐项搜索，标题包含完整热词，结果不代表官方视频榜排名。', b.note);
  else if (!['hot_rising_hot','hot_music_rank'].includes(b.kind) && String(b.kind || '').startsWith('hot_')) {
    notes.push('作品来自热搜词的搜索结果，按点赞量排序。结果仅代表此批搜索样本。');
  }
  if (b.kind === 'hot_low_fan') {
    notes.push(b.note || '低粉作品按点赞排序，补位标记见榜单结果。',
      '赞粉比为点赞量除以粉丝数。作者中位数按本批样本计算，要求同一作者至少有 5 条其他作品。');
  }
  if (b.kind === 'hot_high_like_rate') {
    notes.push('缺少实采播放量时，使用赞粉比衡量互动表现。');
  }
  if (b.kind === 'hot_high_follow_rate') {
    notes.push('缺少作品新增粉丝数时，使用赞粉比作参考，仅在低粉账号之间比较。');
  }
  if (b.kind === 'hot_music_rank') {
    notes.push(b.note || '音乐榜关联视频');
  }
  const description = $('#batchDescription');
  description.textContent = notes.map(reportSummary).filter(Boolean).join(' ');
  description.hidden = !description.textContent;
  const acc = d.account;
  const accBar = $('#batchAccount');
  if (accBar) {
    if (acc) {
      accBar.className = 'batch-account on';
      accBar.innerHTML = `${acc.avatar ? coverImg(acc.avatar, acc.nickname, '', '', true) : ''}
        <b>${esc(acc.nickname)}</b>
        <span>${acc.unique_id ? '抖音号 ' + esc(acc.unique_id) : ''}</span>
        <span>粉丝 ${fmtShort(acc.followers)} · 主页获赞 ${fmtShort(acc.total_likes)} · 主页作品 ${fmtShort(acc.aweme_count)}</span>
        <span class="ba-sync">数据同步于 ${esc(fmtTime(acc.last_sync_at))}（${esc(liveAge(acc.last_sync_at))}）</span>
        ${d.creator_interest ? '<button type="button" class="ghost-btn" id="btnBatchCreatorFollow"></button>' : ''}`;
      renderBatchCreatorFollow();
    } else {
      accBar.className = 'batch-account';
      accBar.innerHTML = '';
    }
  }
  $('#typeChips').innerHTML = [['', `全部 ${c.all || 0}`], ['video', `视频 ${c.video || 0}`],
    ['image', `图文 ${c.image || 0}`]].map(([k, l]) =>
    `<button data-btype="${k}" class="${d.content_type === k ? 'on' : ''}">${esc(l)}</button>`).join('');
  $('#typeChips').querySelectorAll('button').forEach(x => x.onclick = () => {
    BAT.type = x.dataset.btype; loadBatch();
  });
  renderRanking(d);
  const snapshot = Date.parse(b.created_at || '');
  const windowDays = b.publish_window_days || 30;
  const from = Number.isFinite(snapshot) ? new Date(snapshot - (windowDays - 1) * 86400000).toISOString().slice(0, 10) : '';
  const through = Number.isFinite(snapshot) ? String(b.created_at).slice(0, 10) : '';
  const recent = from ? BAT.posts.filter(row => {
    const date = row.publish_day || String(row.publish_at || '').slice(0, 10);
    return date >= from && date <= through;
  }).length : '—';
  const publicationKpi = d.days
    ? {label:'所选时段发布', value:d.sample_size, unit:'条', sub:'按作品发布时间筛选'}
    : b.kind === 'hot_today_hot' && b.publish_day
    ? {label:'当天发布',value:d.sample_size,unit:'条',sub:b.publish_day + ' · 北京时间'}
    : {label:'近 ' + windowDays + ' 天发布',value:b.publish_window_days ? d.sample_size : recent,unit:from ? '条' : '',
      sub:from ? '以批次保存日为基准' : '缺少批次日期'};
  const kpis = !d.days && d.account_kpis?.length ? d.account_kpis : [publicationKpi, ...(d.kpis || []).slice(0, 3)];
  $('#batchKpis').innerHTML = kpis.map(k => `<div class="kpi"><div class="k">${esc(k.label)}</div>
    <div class="v">${esc(k.value)}<span class="u">${esc(k.unit)}</span></div><div class="s">${esc(k.sub)}</div></div>`).join('');
  renderSavedBoardRanking(d.saved_ranking);
  const emptyScope = d.sample_size === 0;
  const playOff0 = !emptyScope && d.play_available === false;
  const playEst0 = d.play_estimated === true;
  $('#batchMetricTabs').innerHTML = (d.tabs || []).map(t => {
    const off = playOff0 && t.key === 'plays';
    const est = playEst0 && t.key === 'plays';
    const tail = off ? '（不可用）' : '';
    return `<button data-m="${t.key}" class="${t.key === d.metric ? 'on' : ''}${off ? ' off' : ''}${est ? ' est' : ''}"
      ${off ? 'title="抖音网页版不返回播放量"' : (est ? 'title="抖音不公开播放量：点赞×系数 的估算值"' : '')}>${esc(t.label)}${tail}</button>`;
  }).join('');
  $('#batchMetricTabs').querySelectorAll('button').forEach(x => x.onclick = () => {
    if (playOff0 && x.dataset.m === 'plays') { toast('抖音网页版不返回播放量，看点赞量更准'); return; }
    BAT.metric = x.dataset.m; loadBatchOverview();
  });
  updateBatchDateTabs(d.days || 0);
  $('#batchDateTabs').querySelectorAll('button').forEach(button => button.onclick = () => {
    const days = Number(button.dataset.days);
    if (BAT.days === days) return;
    BAT.days = days;
    updateBatchDateTabs(days);
    loadBatchOverview();
  });
  $('#batchTopHeading').textContent = d.metric_label + ' · Top 5';
  $('#batchTopDesc').textContent = emptyScope ? '当前筛选暂无可排序的作品。'
    : `按${d.metric_label}降序排列：${d.sample_size} 条样本。点击封面卡查看视频与评论。`;
  $('#batchTop5').innerHTML = (d.top || []).length ? d.top.map(v => `<button type="button" class="vcard" data-post="${v.id}">
    ${v.cover ? coverImg(v.cover, v.title, v.url, 'thumb', true)
        : (v.video_url ? '<video class="thumb thumb-video" src="' + esc(v.video_url) + '#t=0.3" preload="metadata" muted playsinline></video>' : '<div class="thumb-ph">无封面</div>')}
    <div class="tag">${esc(v.type_label)} · ${esc(v.publish_at || '—')}</div>
    <div class="vt">${esc(v.title || '未命名作品')}</div>
    <div class="metrics"><div><span>播放</span><b>${v.plays > 0 ? fmt(v.plays) : '—'}</b></div><div><span>赞</span><b>${fmt(v.likes)}</b></div>
      <div><span>评论</span><b>${fmt(v.comments)}</b></div><div><span>收藏</span><b>${fmt(v.collects)}</b></div>
      <div><span>分享</span><b>${fmt(v.shares)}</b></div><div><span>时长</span><b>${esc(v.duration_text)}</b></div></div>
    <div class="primary">${esc(d.metric_label)} ${esc(v.primary_text)}</div>
    <div class="track"><i style="width:${v.percent}%"></i></div></button>`).join('')
    : `<div class="empty" style="grid-column:1/-1">${b.kind === 'hot_today_hot' ? '暂无当天发布的作品' : d.days ? '所选时间范围内暂无作品' : '该类型下暂无样本'}</div>`;
  $('#batchTopPlayNote').hidden = !d.play_estimated;
  $('#batchTopPlayNote').textContent = reportSummary(d.note) || playEstimateNote;
  $('#batchTop5').querySelectorAll('[data-post]').forEach(x => x.onclick = () => openContent(Number(x.dataset.post)));
  renderBatchTimeline(d);
  const playOff = d.play_available === false;
  $('#batchHitHeading').textContent = `${b.kind === 'hot_low_fan' ? '批次相对高赞' : '爆款'} · ${d.hit_count || 0} 条`;
  $('#batchHitDesc').textContent = emptyScope ? '当前筛选暂无作品，无法计算爆款线。' : playOff
    ? `点赞量达到中位数 3 倍（${d.hit_threshold}）以上。`
    : `播放达到中位数 3 倍（${d.hit_threshold}）以上。`;
  if (b.kind === 'hot_low_fan') $('#batchHitDesc').textContent += ' 仅与本批样本比较，不能证明作品是平台爆款。';
  $('#batchHits').innerHTML = (d.hits || []).length ? d.hits.map(h =>
    `<div class="rank-row"><span class="t linkish" data-post="${h.id}">${esc(h.title)}</span><span class="n">${esc(h.value)}</span></div>`).join('')
    : '<div class="empty">样本中未出现爆款</div>';
  if ($('#batchCollectTitle')) {
    $('#batchCollectTitle').textContent = playOff ? '收藏最多' : '收藏率最高';
    $('#batchCollectDesc').textContent = playOff
      ? '收藏数越高，说明作品越值得留着以后看。'
      : '收藏 ÷ 播放，收藏多通常是观众留着以后看的干货。';
    $('#batchLikeTitle').textContent = playOff ? '点赞最多' : '点赞率最高';
    $('#batchLikeDesc').textContent = playOff
      ? '点赞数越高，说明看过的人越愿意表态。'
      : '点赞 ÷ 播放，点赞率高说明看过的人更愿意表态。';
  }
  const leaders = arr => (arr || []).length ? arr.map(x =>
    `<div class="rank-row"><span class="t linkish" data-post="${x.id}">${esc(x.title)}</span><span class="n">${playOff ? fmt(x.raw) : x.percent + '%'}</span></div>`).join('')
    : '<div class="empty">暂无可对比的作品</div>';
  $('#batchCollect').innerHTML = leaders(d.collect_leaders);
  $('#batchLike').innerHTML = leaders(d.like_leaders);
  $('#batchFoot').textContent = reportSummary(d.note) + ' 切换类型或指标只改变本地显示，不触发采集、转写或 AI。';
  ['batchHits', 'batchCollect', 'batchLike'].forEach(id => {
    $('#' + id).querySelectorAll('[data-post]').forEach(x => x.onclick = () => openContent(Number(x.dataset.post)));
  });
}

function savedBoardRankingHtml(data, rows, showHeading = true) {
  const display = value => value == null ? '未提供' : data.unit ? value.toFixed(2) + data.unit : fmtShort(value);
  const cards = [['可计算作品', data.rows.length + ' / ' + data.total], [data.metric + '中位数', display(data.median)],
    ['最高' + data.metric, display(data.max)]];
  return (showHeading ? '<h3>已保存榜单快照</h3>' : '') + '<p class="muted">' + esc(data.method) + '</p>' +
      '<div class="hot-snapshot-kpis">' + cards.map(([label, value]) =>
        '<div class="kpi"><div class="k">' + esc(label) + '</div><div class="v">' + esc(value) + '</div></div>').join('') + '</div>' +
      (rows.length ? '<div class="hot-snapshot-table"><table><thead><tr>' +
        ['排名', '作品', data.metric, ...(data.metric === '播放量' ? [] : ['播放量']), '点赞量',
          ...(data.metric === '点赞率' ? [] : ['点赞率']), '评论', '时长',
          '作者粉丝', ...(data.metric === '涨粉率' ? ['作品新增粉丝'] : [])]
          .map(label => '<th scope="col">' + esc(label) + '</th>').join('') + '</tr></thead><tbody>' +
        rows.map((row, index) => (!showHeading && index >= 12 ? '<tr data-board-extra hidden>' : '<tr>') +
          '<td>' + (index + 1) + '</td><td><button type="button" class="link-btn saved-board-work" data-open-post="' +
          Number(row.id) + '">' + (showHeading && row.cover ? coverImg(row.cover, '', '', 'saved-board-cover', true) : '') +
          '<span>' + esc(row.title || '未命名作品') + '</span></button></td><td><div class="hot-snapshot-value">' +
          '<span class="hot-snapshot-meter" aria-hidden="true"><i style="width:' + (data.max > 0 ? row.value / data.max * 100 : 0) + '%"></i></span><b>' +
          esc(display(row.value)) + '</b></div></td>' + (data.metric === '播放量' ? '' : '<td>' + fmtShort(row.plays) + '</td>') +
          '<td>' + (row.likes == null ? '—' : fmtShort(row.likes)) +
          '</td>' + (data.metric === '点赞率' ? '' : '<td>' + (row.like_rate == null ? '—' : row.like_rate.toFixed(2) + '%') + '</td>') +
          '<td>' + (row.comments == null ? '—' : fmtShort(row.comments)) + '</td><td>' +
          (row.duration > 0 ? Math.floor(row.duration / 60) + ':' + String(Math.floor(row.duration % 60)).padStart(2, '0') : '—') + '</td>' +
          '<td>' + (row.followers == null ? '未提供' : fmtShort(row.followers)) + '</td>' +
          (data.metric === '涨粉率' ? '<td>' + fmtShort(row.follows) + '</td>' : '') + '</tr>').join('') + '</tbody></table></div>' +
        (showHeading ? '' : boardExpandButton(rows.length))
        : '<p class="empty">当前快照缺少计算此指标所需的原始数据。</p>');
}

function renderSavedBoardRanking(data) {
  const panel = $('#savedBoardRanking');
  panel.hidden = !data;
  if (!data) return;
  const render = all => {
    const rows = all ? data.rows : data.rows.slice(0, 20);
    panel.innerHTML = savedBoardRankingHtml(data, rows) +
      (!all && data.rows.length > rows.length ? '<button class="ghost-btn" type="button" data-show-all-ranked>查看全部 ' +
        data.rows.length + ' 条</button>' : '') +
      (data.total && data.rows.length < data.total && data.metric !== '涨粉率'
        ? '<button class="ghost-btn" type="button" data-fill-board-plays>补齐缺失播放量</button>' : '');
    panel.querySelector('[data-show-all-ranked]')?.addEventListener('click', () => render(true));
    const fill = panel.querySelector('[data-fill-board-plays]');
    if (fill) fill.onclick = async () => {
      const bid = BAT.id;
      fill.disabled = true;
      try {
        const result = await post('/api/tasks/enqueue', {key: 'fill_plays', params: {batch_id: bid},
          owner_id: BAT.data?.owner_id});
        if (!result.ok) throw Error(result.error || '提交失败');
        if (BAT.id === bid) showSubmittedTask(result.run_id);
      } catch (error) { toast(error.message || '补量提交失败'); }
      finally { fill.disabled = false; }
    };
  };
  render(false);
}
function applyBatchWorkFilters() {
  const query = $('#batchWorkSearch').value.trim().toLowerCase();
  const type = $('#batchWorkType').value;
  const status = $('#batchWorkStatus').value;
  const breakdownBatch = BAT.data?.batch?.kind === 'account_breakdown';
  $('#batchWorkStatus option[value="breakdown"]').hidden = !breakdownBatch;
  const videos = BAT.posts.filter(row => row.content_type !== 'image');
  const recorded = BAT.posts.filter(row => row.plays > 0).length;
  const transcribed = videos.filter(hasUsableBatchTranscript).length;
  const breakdowns = BAT.posts.filter(row => row.breakdown).length;
  const coverage = [
    '实采播放 ' + recorded + '/' + BAT.posts.length,
    videos.length ? '已有口播 ' + transcribed + '/' + videos.length : '',
    breakdownBatch ? '报告逐条拆解 ' + breakdowns + '/' + BAT.posts.length : '',
  ];
  $('#batchWorkCoverage').hidden = !BAT.posts.length;
  $('#batchWorkCoverage').textContent = coverage.filter(Boolean).join(' · ');
  const matches = BAT.posts.filter(row =>
    (!type || row.content_type === type)
    && (status !== 'plays' || !(row.plays > 0))
    && (status !== 'transcript' || (row.content_type !== 'image' && !hasUsableBatchTranscript(row)))
    && (status !== 'breakdown' || !row.breakdown)
    && (!query || [row.title, row.transcript].some(value => String(value || '').toLowerCase().includes(query))));
  $('#batchFilterNote').textContent = matches.length + ' / ' + BAT.posts.length + ' 条';
  renderBatchWorks(matches);
}
function renderBatchWorks(rows) {
  const showBreakdown = BAT.data?.batch?.kind === 'account_breakdown' || BAT.posts.some(row => row.breakdown);
  const head = '<thead><tr><th></th><th>封面</th><th>标题</th><th>类型</th><th>播放</th><th>点赞</th><th>评论</th><th>收藏</th><th>分享</th><th>发布时间</th><th>口播</th>'
    + (showBreakdown ? '<th>开场 / 脚本结构</th><th>AI 逐条拆解</th><th>复用建议</th>' : '') + '</tr></thead>';
  const body = (rows || []).map(r => `<tr>
    <td class="work-select"><input type="checkbox" data-sel="${r.id}" aria-label="选择 ${esc(r.title || '未命名作品')}" ${BAT.selected.includes(r.id) ? 'checked' : ''}></td>
    <td class="work-cover">${r.cover ? coverImg(r.cover, r.title, r.url, 'thumb-mini') : '—'}</td>
    <td class="work-title"><div class="pt-title"><button type="button" class="link-btn" data-post="${r.id}">${esc(r.title || '未命名作品')}</button></div></td>
    <td data-label="类型">${r.content_type === 'image' ? '图文' : '视频'}</td>
    <td data-label="播放">${r.display_plays > 0 ? fmt(r.display_plays) : '未提供'}${r.play_estimated ? ' <small class="muted">估算</small>' : ''}</td>
    <td data-label="点赞">${fmtMetric(r.likes)}</td>
    <td data-label="评论">${fmtMetric(r.comments)}</td>
    <td data-label="收藏">${fmtMetric(r.collects)}</td>
    <td data-label="分享">${fmtMetric(r.shares)}</td>
    <td data-label="发布">${esc(r.publish_day || (r.publish_at || '').slice(0, 10) || '—')}</td>
    <td data-label="口播">${showBreakdown && hasUsableBatchTranscript(r) ? `<details class="work-analysis-cell"><summary>${r.transcript.length} 字</summary><p>${esc(r.transcript)}</p></details>` : hasUsableBatchTranscript(r) ? r.transcript.length + ' 字' : r.content_type === 'image' ? '不适用' : r.transcript?.trim() ? '需重新转写' : '待补提'}</td>
    ${showBreakdown ? `<td class="work-detail-field" data-label="结构">${esc([r.breakdown?.hook, r.breakdown?.structure].filter(Boolean).join(' / ') || '—')}</td>
    <td class="work-detail-field" data-label="拆解">${r.breakdown ? `<details class="work-analysis-cell"><summary>查看拆解 · ${esc(r.breakdown.ref)}</summary><p>${esc(r.breakdown.analysis || '')}</p><blockquote>${esc(r.breakdown.quote)}</blockquote></details>` : '待拆解'}</td>
    <td class="work-detail-field" data-label="建议">${r.breakdown?.reuse ? `<details class="work-analysis-cell"><summary>查看建议</summary><p>${esc(r.breakdown.reuse)}</p></details>` : '—'}</td>` : ''}</tr>`).join('');
  const hiddenByBoard = Number(BAT.data?.hidden_by_board || 0);
  $('#postsTable').innerHTML = (rows || []).length
    ? `<div class="posts-wrap"><table class="posts-table" aria-label="批次作品">${head}<tbody>${body}</tbody></table></div>`
    : '<div class="empty">' + (BAT.posts.length ? '没有符合筛选条件的作品'
      : hiddenByBoard > 0 ? `该批次有 ${hiddenByBoard} 条作品，发布时间不在榜单日期内，已隐藏`
        : '该批次暂无作品') + '</div>';
  $('#postsTable').querySelectorAll('[data-sel]').forEach(c => c.onchange = () => {
    const id = Number(c.dataset.sel);
    BAT.selected = c.checked ? [...new Set([...BAT.selected, id])] : BAT.selected.filter(x => x !== id);
    $('#aiSelectedCount').textContent = BAT.selected.length;
  });
  $('#postsTable').querySelectorAll('[data-post]').forEach(x => x.onclick = () => openContent(Number(x.dataset.post)));
}
function setBatchSub(v) {
  $('#batchSubtabs').querySelectorAll('button').forEach(x => x.classList.toggle('on', x.dataset.bsub === v));
  const panes = { overview: 'batchOverview', works: 'batchWorks',
    reports: 'batchReports', ai: 'batchAI', music: 'batchMusicChart' };
  Object.entries(panes).forEach(([k, id]) => {
    const el = $('#' + id); if (el) el.style.display = k === v ? '' : 'none';
  });
  if (v === 'ai') renderAi();
  window.scrollTo(0, 0);
}
function renderAi() {
  $('#aiMethods').innerHTML = AI_METHODS.map(m =>
    `<button data-aim="${esc(m.key)}" class="${m.key === BAT.aiMethod ? 'on' : ''}">${esc(m.key)}</button>`).join('');
  $('#aiMethods').querySelectorAll('button').forEach(x => x.onclick = () => {
    BAT.aiMethod = x.dataset.aim; renderAi();
  });
  const m = AI_METHODS.find(x => x.key === BAT.aiMethod) || AI_METHODS[0];
  $('#aiMethodDesc').textContent = m.desc;
  $('#aiSelectedCount').textContent = Math.min(BAT.selected.length, 20) +
    (BAT.selected.length > 20 ? ' / ' + BAT.selected.length + '（本次最多 20 条）' : '');
  $('#aiCopyOptions').hidden = !['copy_analysis', 'copy_rewrite'].includes(m.task);
  $('#aiRefreshComments').disabled = !$('#aiWithComments').checked;
  $('#aiWithComments').onchange = () => { $('#aiRefreshComments').disabled = !$('#aiWithComments').checked; };
  $('#btnStartAI').textContent = '开始' + m.key;
}
async function startAI() {
  if (!BAT.selected.length) return toast('请先在「作品」页勾选要处理的记录');
  const m = AI_METHODS.find(x => x.key === BAT.aiMethod) || AI_METHODS[0];
  const button = $('#btnStartAI');
  if (button.disabled) return;
  const selected = BAT.selected.slice(0, 20);
  const copyParams = {
    instruction: $('#aiRequirements').value.trim(), profile_mode: $('#aiProfile').value,
    save_video: $('#aiSaveVideo').value === 'yes', with_comments: $('#aiWithComments').checked,
    refresh_comments: $('#aiWithComments').checked && $('#aiRefreshComments').checked,
    reuse_existing: !$('#aiNewVersion').checked,
    transcribe_workers: Math.min(10, Math.max(1, Math.trunc(Number($('#aiTranscribeWorkers').value) || 10))),
  };
  const status = $('#aiSubmitStatus');
  button.disabled = true;
  status.textContent = '正在提交…';
  let queued = 0, fail = 0;
  try {
    const owner = await api('/api/workspace/v1/identity');
    if (!owner.ok) throw Error();
    if (['copy_analysis', 'copy_rewrite'].includes(m.task)) {
      const result = await post('/api/tasks/enqueue', {key: 'copy_batch', owner_id: owner.workspace_id ?? 0,
        params: {method: m.task, post_ids: selected, ...copyParams}});
      if (!result.ok) {
        status.textContent = '批量任务提交失败，请重试。';
        return;
      }
      status.textContent = '已提交 ' + selected.length + ' 条作品。';
      const link = document.createElement('a');
      link.href = '#tasks-section';
      link.textContent = ' 查看任务进度';
      link.onclick = event => { event.preventDefault(); showSubmittedTask(result.run_id); };
      status.append(link);
      return;
    }
    for (const id of selected) {
      try {
        let params = {post_id: id};
        if (m.task === 'shot_material') {
          const {detail} = await api('/api/posts/' + id + '/detail');
          params = {path: detail?.post.video_path || '', threshold: 28};
        } else if (m.task === 'comment_topics' || m.task === 'hot_topics') params = {limit: 15};
        const out = await post('/api/tasks/enqueue', {key: m.task, params, owner_id: owner.workspace_id ?? 0});
        if (out.ok) queued++;
        else fail++;
      } catch { fail++; }
    }
    status.textContent = '已提交 ' + queued + ' 条任务' + (fail ? '，' + fail + ' 条提交失败' : '') + '。';
    if (queued) {
      const link = document.createElement('a');
      link.href = '#tasks-section';
      link.textContent = ' 查看任务进度';
      status.append(link);
    }
  } catch {
    status.textContent = '未能确认工作区，请刷新后重试。';
  } finally {
    button.disabled = false;
  }
}
const commentRequests = new Map();

function loadContentComments(id, refresh = false) {
  if (commentRequests.get(id)?.pending) return;
  commentRequests.set(id, {pending: true});
  const showingComments = () => BAT.detail?.post.id === id && $('#contentModal').classList.contains('on')
    && !$('#contentModal').classList.contains('shot-detail') && BAT.cmTab === '原始口播';
  if (showingComments()) renderCmBody();
  post('/api/posts/' + id + '/comments', {refresh}).then(result => {
    if (BAT.detail?.post.id === id && Array.isArray(result.rows)) {
      BAT.detail.comments = result.rows;
      if (result.exhausted || result.ok) BAT.detail.post.comment_sample_exhausted = result.exhausted ? 1 : 0;
    }
    const messages = {
      LOGIN_REQUIRED: '请在「账号与运营资料」中连接抖音后重试。',
      COLLECTOR_DISABLED: '当前未开放评论采集，仍显示已保存评论。',
      CAPTCHA_REQUIRED: '完成平台验证后可重试。',
      TOO_FREQUENT: '采集浏览器正在间隔等待，稍后可重试。',
      COLLECT_BUSY: '采集浏览器正在处理其他任务，稍后可重试。',
    };
    const refreshFailed = refresh && !result.refreshed;
    commentRequests.set(id, {message: refreshFailed ? (messages[result.error_code] || '更新未成功，仍显示已保存评论。')
      : result.exhausted || result.total >= 20 ? '' : (messages[result.error_code] || '本次未能采满 20 条，可点击「更新评论」重试。')});
  }).catch(() => commentRequests.set(id, {message: '评论读取失败，可重新尝试。'}))
    .finally(() => { if (showingComments()) renderCmBody(); });
}

let postPlaybackRequest;

function renderPostVideo(player, detail, signal) {
  const post = detail.post;
  const original = /^https?:\/\//i.test(post.url || '') ? post.url : '';
  const cover = post.cover ? coverImg(post.cover, post.title, original) : '';
  const openOriginal = original ? ` <a href="${esc(original)}" target="_blank" rel="noopener">打开原作品</a>` : '';
  const fallback = (message, retry) => {
    player.className = 'cm-video on poster';
    player.innerHTML = `${cover}<div class="cm-loading" role="status">${esc(message)}${openOriginal}
      ${retry ? '<button type="button" class="ghost-btn">重试播放</button>' : ''}</div>`;
    if (retry) player.querySelector('button').onclick = () => load(true);
  };

  const playSource = (urls, onFailure) => {
    if (signal.aborted) return;
    const [url, ...rest] = urls;
    if (!url) return onFailure();
    const video = document.createElement('video');
    video.controls = true;
    video.playsInline = true;
    video.preload = 'metadata';
    video.setAttribute('aria-label', post.title || '作品视频');
    if (post.cover) video.poster = coverSrc(post.cover);
    player.className = 'cm-video on';
    player.replaceChildren(video);
    const stop = () => {
      clearTimeout(timer);
      video.onerror = null;
      video.removeAttribute('src');
      video.load();
    };
    const advance = () => {
      signal.removeEventListener('abort', stop);
      stop();
      playSource(rest, onFailure);
    };
    const timer = setTimeout(advance, 8000);
    signal.addEventListener('abort', stop, {once: true});
    video.addEventListener('loadedmetadata', () => clearTimeout(timer), {once: true});
    video.onerror = advance;
    video.src = url;
  };

  async function load(refresh = false) {
    if (signal.aborted) return;
    fallback('正在连接播放器…', false);
    try {
      const query = refresh ? '?refresh=1' : '';
      const result = await api(`/api/posts/${post.id}/playback${query}`, {signal});
      if (signal.aborted) return;
      playSource(result.urls || [], () => {
        if (!refresh && result.can_refresh) return load(true);
        fallback('暂时无法在线播放。', !!original);
      });
    } catch {
      if (!signal.aborted) fallback('播放连接未完成。', !!original);
    }
  }

  if (detail.video_url) {
    playSource(['/api/video?path=' + encodeURIComponent(detail.video_url)], load);
  } else {
    load();
  }
}

async function openContent(id, { fromInterests = false, reportId = 0 } = {}) {
  postPlaybackRequest?.abort();
  postPlaybackRequest = new AbortController();
  const signal = postPlaybackRequest.signal;
  const r = await api('/api/posts/' + id + '/detail', {signal}).catch(() => ({}));
  if (signal.aborted) return;
  const det = r.detail; if (!det) return toast('未找到该作品');
  $('#contentModal').classList.remove('shot-detail');
  $('#contentModal').classList.toggle('from-interests', fromInterests);
  const music = ['hot_music_rank', 'music_video_samples'].includes(det.batch_kind);
  const analysisButton = $('#contentModal [data-cmact="shot_material"], #contentModal [data-cmact="music_analysis"]');
  analysisButton.dataset.cmact = music ? 'music_analysis' : 'shot_material';
  analysisButton.textContent = music ? '音乐分析' : '视频拆解';
  id = Number(id);
  BAT.postId = id; BAT.detail = det; BAT.cmTab = '原始口播';
  if (!reportId && det.post.url && (det.comments || []).length < 20 && !det.post.comment_sample_exhausted && !commentRequests.get(id)) {
    setTimeout(() => {
      if (BAT.detail === det && BAT.cmTab === '原始口播' && $('#contentModal').classList.contains('on')) loadContentComments(id);
    }, 300);
  }
  const p = det.post;
  renderPostInterest(det);
  $('#cmTitle').textContent = p.title || '未命名作品';
  const d = Math.floor(Number(p.duration || 0));
  const items = [['播放', det.display_plays > 0 ? det.display_plays : '未提供'], ['赞', p.likes], ['评', p.comments],
    ['藏', p.collects], ['分享', p.shares], ['时长', d ? `${String(Math.floor(d / 60)).padStart(2, '0')}:${String(d % 60).padStart(2, '0')}` : '—']];
  const likeRate = formatPlayRate(p.likes, p.plays);
  items.push(['点赞率', likeRate ?? (det.play_estimated ? '缺少实采播放量'
    : p.plays > 0 ? '缺少点赞数' : '缺少播放量')]);
  if (det.board_metrics) {
    const metrics = det.board_metrics;
    items.push(['作者粉丝', metrics.followers ?? '未提供']);
    if (typeof metrics.follows === 'number') items.push(['作品新增粉丝', metrics.follows],
      ['涨粉率', p.plays > 0 ? (metrics.follows / p.plays * 100).toFixed(2) + '%' : '未提供']);
  }
  $('#cmStats').innerHTML = `
    ${p.cover ? `<div class="cm-thumb">${coverImg(p.cover, p.title, p.url)}</div>` : ''}
    <div class="cm-type">${p.content_type === 'image' ? '图文' : '视频'}</div>
    <div class="cm-metrics">${items.map(([k, v]) =>
      `<div class="cm-metric"><span>${k}</span><b>${typeof v === 'number' || v == null ? fmtMetric(v) : esc(v)}</b></div>`).join('')}</div>`;
  const playNote = $('#cmPlayNote');
  playNote.hidden = !det.play_estimated;
  playNote.textContent = '播放量按互动数据估算，仅供参考。互动率使用实采播放量。';
  const vid = $('#cmVideo');
  if (det.type === 'video' && (det.video_url || p.url)) {
    renderPostVideo(vid, det, signal);
  } else if (det.type === 'image' && det.images?.length) {
    vid.className = 'cm-video on post-images';
    vid.innerHTML = det.images.map(url => coverImg(url, p.title, p.url)).join('');
  } else if (p.cover || p.url) {
    vid.className = 'cm-video on poster';
    vid.innerHTML = `${coverImg(p.cover, p.title, p.url)}
      <a class="cm-play" href="${esc(p.url || '#')}" target="_blank" rel="noopener" aria-label="打开原作品">
        <span>▶</span></a>`;
  } else {
    vid.className = 'cm-video';
    vid.innerHTML = '';
  }
  $('#cmTabs').innerHTML = (music ? [...CM_TABS, '音乐分析'] : CM_TABS).map(t =>
    `<button data-cmtab="${esc(t)}" class="${t === BAT.cmTab ? 'on' : ''}">${esc(t)}</button>`).join('');
  $('#cmTabs').querySelectorAll('button').forEach(x => x.onclick = () => {
    BAT.cmTab = x.dataset.cmtab;
    $('#cmTabs').querySelectorAll('button').forEach(y => y.classList.toggle('on', y === x));
    renderCmBody();
  });
  updateContentAnalysis(det);
  renderCmBody();
  $('#contentModal').inert = false;
  $('#contentModal').classList.add('on'); $('#contentMask').classList.add('on');
  $('#cmScroll').scrollTop = 0;
  if (reportId) {
    $('#cmTabs [data-cmtab="完整报告 (0)"]').click();
    await openContentReport(det, reportId);
  }
  if (['queued', 'running'].includes(det.automatic_analysis?.status)) pollContentAnalysis(det);
}

function updateContentAnalysis(det) {
  const analysis = det.copy_reports?.copy_analysis, rewrite = det.copy_reports?.copy_rewrite;
  const message = analysis && rewrite ? '已保存文案分析与改写。' : ({
    queued: '正在排队处理这条视频。',
    running: det.automatic_analysis?.detail || '正在生成文案成果…',
    failed: det.automatic_analysis?.detail || '未能完成自动处理。',
  }[det.automatic_analysis?.status] || '');
  $('#cmNotice').hidden = !message;
  $('#cmNotice').textContent = message;
  const count = copyReportHistory(det).length;
  $('#cmTabs [data-cmtab="完整报告 (0)"]').textContent = count ? '完整报告（' + count + '）' : '完整报告';
}

function copyReportHistory(detail) {
  return (detail.reports || []).filter(row => ['copy_analysis', 'copy_rewrite'].includes(row.kind));
}

function pollContentAnalysis(det) {
  setTimeout(async () => {
    if (BAT.detail !== det || !$('#contentModal').classList.contains('on') ||
        $('#contentModal').classList.contains('shot-detail')) return;
    try {
      const {detail} = await api('/api/posts/' + det.post.id + '/detail');
      if (BAT.detail !== det || !$('#contentModal').classList.contains('on') ||
          $('#contentModal').classList.contains('shot-detail')) return;
      if (!detail || detail.owner_id !== det.owner_id) return;
      const changed = det.transcript !== detail.transcript ||
        det.copy_reports?.copy_analysis?.id !== detail.copy_reports?.copy_analysis?.id ||
        det.copy_reports?.copy_rewrite?.id !== detail.copy_reports?.copy_rewrite?.id ||
        det.automatic_analysis?.status !== detail.automatic_analysis?.status;
      Object.assign(det, {transcript: detail.transcript, reports: detail.reports,
        copy_reports: detail.copy_reports, automatic_analysis: detail.automatic_analysis});
      updateContentAnalysis(det);
      if (changed && !$('#backCmReports')) renderCmBody();
      if (!['queued', 'running'].includes(det.automatic_analysis?.status)) return;
    } catch {}
    pollContentAnalysis(det);
  }, 4000);
}
function commentSampleHtml(rows, evidence = null, actions = '') {
  const samples = (rows || []).slice(0, 20);
  const cited = new Set(evidence?.cited_ids || []);
  const times = samples.map(row => row.created_at).filter(Boolean).sort();
  const last = times.at(-1);
  const summary = '视频评论样本 · ' + samples.length + ' 条' +
    (evidence ? ' · 报告引用 ' + samples.filter(row => cited.has(row.id)).length + ' 条' : '');
  const refresh = {updated: '执行前已更新评论。', saved: '更新未成功，本次使用已保存评论。', unavailable: '当前来源无法更新评论。'};
  const caption = (evidence ? (refresh[evidence.refresh?.status] || '本次选取的评论样本。')
    : '已保存的评论按点赞量排序，最多显示 20 条。') +
    (last ? ' 最近入库 ' + fmtTime(last) + '。' : '');
  const feedback = evidence?.feedback || [];
  return '<details class="content-comment-sample" open><summary>' + esc(summary) + '</summary>'
    + '<p class="muted">' + esc(caption) + '</p>'
    + (feedback.length ? tableHtml(['反馈与需求', '样本数', '采用建议'],
      feedback.map(group => [group.theme, group.comment_ids.length, group.takeaway || '—'])) : '')
    + (samples.length ? '<ol>' + samples.map(row => '<li><span>' + esc(row.content) + '</span>'
      + (cited.has(row.id) ? ' <span class="comment-cited">报告引用</span>' : '')
      + ' <span class="muted">赞 ' + fmt(row.likes) + (row.replies ? ' · 回复 ' + fmt(row.replies) : '') + '</span></li>').join('')
      + '</ol>' : '<p class="muted">暂无评论样本。</p>') + actions + '</details>';
}

function renderCmBody() {
  const det = BAT.detail; if (!det) return;
  $('#contentModal').classList.remove('copy-report-reading');
  const p = det.post, t = BAT.cmTab;
  const analysis = det.copy_reports?.copy_analysis, rewrite = det.copy_reports?.copy_rewrite;
  const status = det.automatic_analysis?.status;
  // 没有口播稿时，排队的分析任务永远推进不了：这种情况下别显示「正在提取」
  const waiting = ['queued', 'running'].includes(status)
    && (status === 'running' || !!det.transcript);
  const showReport = (report, view) => renderResult({...report.payload, view});
  let h = '';
  if (t === '原始口播') {
    const recent = commentRequests.get(p.id);
    h = '<section class="content-origin-text"><h3>原始口播</h3>'
      + (det.transcript
        ? '<div class="quote">' + esc(det.transcript) + '</div>' +
          '<p class="muted" style="margin-top:8px">来源：' + esc(det.transcript_source || '已提取') + '</p>'
        : '<div class="cm-empty"><p>' + esc(waiting ? '后台正在提口播…' : '这条还没有原始口播。') + '</p>' +
          '<p class="cm-why">可从保存的视频或原作品补提口播，结果会保存在这里。</p>' +
          '<div style="display:flex;gap:8px"><button type="button" class="ghost-btn" id="cmRefillTranscript">补提口播</button>' +
          '<button type="button" class="ghost-btn" id="cmOpenOriginal"' + (p.url ? '' : ' disabled') + '>打开原视频</button></div></div>')
      + '</section>';
    setTimeout(() => {
      const refill = document.querySelector('#cmRefillTranscript');
      if (refill) refill.onclick = async () => {
        refill.disabled = true;
        try {
          const result = await post('/api/tasks/enqueue', {key: 'copy_analysis',
            params: {post_id: p.id, transcript_only: true}, owner_id: det.owner_id});
          if (!result.ok) throw Error();
          if (BAT.detail === det) closeContent();
          showSubmittedTask(result.run_id);
        } catch { toast('提交口播补提失败，请重试。'); }
        finally { refill.disabled = false; }
      };
      const openBtn = document.querySelector('#cmOpenOriginal');
      if (openBtn && p.url) openBtn.onclick = () => window.open(p.url, '_blank', 'noopener');
    }, 0);
    const status = recent?.pending ? '正在采集评论，目标 20 条…' : recent?.message ||
      ((det.comments || []).length < 20 && p.comment_sample_exhausted ? '没有足够的评论。' : '');
    h += commentSampleHtml(det.comments, null, '<p class="muted" role="status" style="font-size:12px"' + (status ? '' : ' hidden') + '>' + esc(status) + '</p>'
      + '<button type="button" class="ghost-btn" id="cmCollectComments" style="margin-left:8px">采集这条的评论</button>'
      + (p.url ? '<button type="button" class="ghost-btn" id="btnFetchComments" data-post="' + Number(p.id)
        + '"' + (recent?.pending ? ' disabled' : '') + '>' +  '更新评论'  + '</button>' : ''));
  } else if (t === '分析与建议' || t === '改写文案') {
    const report = t === '分析与建议' ? analysis : rewrite;
    if (report) {
      h = showReport(report, t === '分析与建议' ? 'copy_analysis' : 'script');
    } else {
      h = '<div class="cm-empty"><p>' + esc(waiting ? '后台正在生成' + t + '…' : '这条还没做过' + t + '。') + '</p>' +
        '<button type="button" class="ghost-btn" id="cmRunTab">生成' + esc(t) + '</button></div>';
      setTimeout(() => {
        const btn = document.querySelector('#cmRunTab');
        if (btn) btn.onclick = () => {
          closeContent();
          const key = t === '分析与建议' ? 'copy_analysis' : 'copy_rewrite';
          TASK_PREFILL = {key, vals: {post_id: String(p.id), text: det.transcript || ''}};
          openTask(key, p.id);
        };
      }, 0);
    }
    if (t === '分析与建议' && String(det.batch_kind || '').startsWith('hot_')) {
      h += '<section class="hot-snapshot-analysis" id="cmRankingAdvice" hidden></section>';
      void loadWorkRankingAdvice(det);
    }
  } else if (t === '原始数据') {
    const raw = {
      作品: p.title || '', 链接: p.url || '', 作者: p.author || '',
      播放: p.plays || 0, 点赞: p.likes || 0, 评论: p.comments || 0,
      收藏: p.collects || 0, 分享: p.shares || 0, 时长: p.duration || 0,
      发布时间: p.publish_at || '', 采集批次: p.batch_id || 0, 作品ID: p.id,
      口播来源: det.transcript_source || (det.transcript ? '已提取' : ''),
    };
    h = '<section class="content-origin-text"><h3>原始数据</h3>'
      + '<p class="muted">这是本地保存的原始字段，未做任何换算（播放量如为估算会另行标注）。</p>'
      + '<pre class="raw-json">' + esc(JSON.stringify(raw, null, 2)) + '</pre></section>';
  } else if (t === '完整报告 (0)' || t.indexOf('完整报告') === 0) {
    const history = copyReportHistory(det);
    h = '<section class="content-origin-text"><h3>完整报告</h3>' +
      (history.length ? '<ul class="copy-report-history">' + history.map(row =>
        '<li><button type="button" class="ghost-btn" data-report-id="' + Number(row.id) + '"><strong>'
        + esc(row.title) + '</strong><small>' + esc(formatTaskDate(row.created_at)) + ' · #' + Number(row.id)
        + '</small></button></li>').join('') + '</ul>'
        : '<p class="muted">暂无保存的文案分析或改写报告。</p>') +
      '<div style="display:flex;gap:8px;margin-top:10px">' +
      '<button type="button" class="ghost-btn" id="cmRunAnalysis">生成文案分析</button>' +
      '<button type="button" class="ghost-btn" id="cmRunRewrite">生成改写与报告</button>' +
      '</div></section>';
    setTimeout(() => {
      const a = document.querySelector('#cmRunAnalysis');
      const r = document.querySelector('#cmRunRewrite');
      if (a) a.onclick = () => { closeContent(); TASK_PREFILL = {key: 'copy_analysis', vals: {post_id: String(p.id)}}; openTask('copy_analysis', p.id); };
      if (r) r.onclick = () => { closeContent(); TASK_PREFILL = {key: 'copy_rewrite', vals: {post_id: String(p.id), text: det.transcript || ''}}; openTask('copy_rewrite', p.id); };
    }, 0);
  } else if (t === '音乐分析') {
    const reports = det.reports.filter(row => row.kind === 'music_analysis');
    h = reports.length ? '<ul>' + reports.map(row => '<li><button class="link-btn" data-report-id="'
      + Number(row.id) + '">' + esc(row.title) + '</button></li>').join('') + '</ul>'
      : '<p class="muted">尚未分析。点击下方「音乐分析」可测量视频音轨。</p>';
  } else h = `<pre>${esc(JSON.stringify(p, null, 2))}</pre>`;
  $('#cmBody').innerHTML = h;
  const collectBtn = document.querySelector('#cmCollectComments');
  if (collectBtn) collectBtn.onclick = async () => {
    collectBtn.disabled = true;
    collectBtn.textContent = '正在排队…';
    try {
      const res = await post('/api/posts/' + Number(p.id) + '/collect-comments', {});
      toast((res && res.note) || '已排队采集评论');
      collectBtn.textContent = '已排队';
    } catch (error) {
      toast('排队失败，请稍后重试');
      collectBtn.disabled = false;
      collectBtn.textContent = '采集这条的评论';
    }
  };
  $('#cmBody').querySelectorAll('[data-report-id]').forEach(button => {
    button.onclick = () => openContentReport(det, Number(button.dataset.reportId), button);
  });
}

async function loadWorkRankingAdvice(detail) {
  const report = await api('/api/batches/' + Number(detail.post.batch_id) + '/insight').catch(() => null);
  const host = $('#cmRankingAdvice');
  if (!host || BAT.detail !== detail || BAT.cmTab !== '分析与建议' || !$('#contentModal').classList.contains('on')) return;
  const data = report?.data;
  const citation = data?.citations?.find(row => Number(row.id) === Number(detail.post.id));
  if (!citation) return;
  const keys = ['signals', 'opportunities', 'next'];
  const cards = data.sections?.filter(section => keys.includes(section.key)).map(section => {
    const excerpt = section.body.split('\n\n').find(paragraph => paragraph.includes('[' + citation.ref + ']'));
    return excerpt ? '<div class="insight-card"><h4>' + esc(section.title) + '</h4><p>' + esc(excerpt.slice(0, 350)) + '</p></div>' : '';
  }).filter(Boolean);
  host.innerHTML = '<h3>这条作品在榜单报告中的依据</h3><p class="muted">样本 [' + esc(citation.ref) + ']</p>' +
    (cards?.length ? '<div class="insight-cards">' + cards.join('') + '</div>' : '') +
    '<button type="button" class="ghost-btn" id="cmReadRanking">阅读本批榜单报告</button>';
  host.hidden = false;
  $('#cmReadRanking').onclick = () => { closeContent(); openInsightModal(data); };
}

async function openContentReport(det, id, button = null) {
    const tab = BAT.cmTab;
    const p = det.post;
    const result = await api('/api/reports/' + id).catch(() => null);
    if ((button && !button.isConnected) || BAT.detail !== det || BAT.cmTab !== tab ||
        !$('#contentModal').classList.contains('on')) return;
    const report = result?.report;
    if (!report || Number(report.ref_id) !== p.id) return toast('报告不存在或已删除');
    const payload = report.payload || {};
    const isCopy = ['copy_analysis', 'copy_rewrite'].includes(report.kind);
    $('#cmBody').innerHTML = '<div class="copy-report-actions"><button class="ghost-btn" id="backCmReports">返回成果列表</button>'
      + (isCopy ? '<button type="button" class="ghost-btn" id="cmFocusReport" aria-pressed="false">专注阅读</button>'
        + '<button type="button" class="ghost-btn" id="cmCopyReport">复制全文</button>'
        + '<button type="button" class="ghost-btn" id="cmDownloadReport">下载 Markdown</button>' : '') + '</div>'
      + (isCopy ? '<h3>' + esc(report.title) + '</h3>' + copyReportSourceHtml(payload, p)
        + '<nav class="script-report-sections" id="cmReportSections" aria-label="报告章节"></nav><div id="cmReportPaper"></div>'
        : renderResult({...payload, view: report.kind === 'music_analysis' ? 'text' : 'json', title: report.title}));
    $('#backCmReports').onclick = renderCmBody;
    if (!isCopy) return;
    const sections = copyReportSections(report);
    const nav = $('#cmReportSections');
    const paper = $('#cmReportPaper');
    const fullText = copyReportMarkdown(report, p, sections);
    const fullHtml = (report.kind === 'copy_rewrite' && payload.transcript
      ? '<details class="copy-report-source"><summary>查看改写使用的原文</summary>' + pre(payload.transcript) + '</details>' : '')
      + renderResult({...payload, view: report.kind === 'copy_rewrite' ? 'script' : 'copy_analysis'})
      + sections.filter(([title]) => (title === '六点原文拆解' && report.kind === 'copy_rewrite') ||
        ['版本使用建议', '本次改写依据', '本次运营资料', '本次执行记录'].includes(title))
        .map(([title, lines]) => '<h3>' + esc(title) + '</h3>' + pre(lines.join('\n'))).join('');
    nav.innerHTML = ['显示全文', ...sections.map(([title]) => title)].map((title, index) =>
      '<button type="button" aria-pressed="' + (index === 0) + '">' + esc(title) + '</button>').join('');
    const controls = [...nav.querySelectorAll('button')];
    const show = index => {
      controls.forEach((item, pos) => item.setAttribute('aria-pressed', String(index === pos)));
      const section = sections[index - 1];
      paper.innerHTML = !section ? fullHtml : '<h3>' + esc(section[0]) + '</h3>' + reportText(section[1].join('\n'));
    };
    controls.forEach((item, index) => item.onclick = () => show(index));
    show(0);
    $('#cmFocusReport').onclick = event => {
      const modal = $('#contentModal');
      const focused = modal.classList.toggle('copy-report-reading');
      event.currentTarget.setAttribute('aria-pressed', String(focused));
      event.currentTarget.textContent = focused ? '退出专注阅读' : '专注阅读';
      $('#cmScroll').scrollTop = 0;
    };
    $('#cmCopyReport').onclick = async () => {
      try { await navigator.clipboard.writeText(fullText); toast('已复制全文'); }
      catch { toast('复制失败，可下载 Markdown'); }
    };
    $('#cmDownloadReport').onclick = () => downloadMarkdown(report.title, fullText);
}

function copyPointsHtml(points) {
  return tableHtml(['拆解维度', '观察与依据'], points.map(point => [point.title, point.body || '证据不足，待核对。']));
}

function copyReportSourceHtml(data, post) {
  const source = data.source || {};
  const url = externalWorkUrl(source.url || post.url);
  return '<p class="muted">来源作品 · ' + esc(source.title || post.title || '未命名作品') +
    (url ? ' <a class="home-link" target="_blank" rel="noopener noreferrer" href="' +
      esc(url) + '">打开原作品</a>' : '') + '</p>';
}

function copyReportSections(report) {
  const data = report.payload || {};
  const source = data.source || {};
  const sections = [];
  const add = (title, items) => {
    if (!items?.length) return;
    sections.push([title, Array.isArray(items) ? items : [items]]);
  };
  if (source.metrics) {
    const labels = {plays: '播放', likes: '点赞', comments: '评论', collects: '收藏', shares: '分享', duration: '时长（秒）'};
    add('保存时的作品数据', Object.entries(labels).map(([key, label]) =>
      '- ' + label + '：' + (source.metrics[key] > 0 ? source.metrics[key] : '未记录或为 0')));
  }
  add('本次使用的原文', data.transcript);
  add('补充要求', data.instruction);
  const points = data.analysis_points || data.analysis_basis?.points;
  add('六点原文拆解', points?.map(point => '- ' + point.title + '：' + (point.body || '证据不足，待核对。')));
  add('开场与节奏', [data.hook, data.hook_type, data.emotion_curve, data.info_density].filter(Boolean));
  add('内容结构', (Array.isArray(data.structure) ? data.structure : []).map(row =>
    '- ' + [row.phase, row.function, row.quote].filter(Boolean).join(' · ')));
  add('可复用的创作动作', data.reusable);
  add('值得参考的表达', data.golden_lines);
  add('需要核对的内容', data.risks);
  const variants = data.variants?.length ? data.variants : data.body ? [{title: '口播稿', body: data.body}] : [];
  if (variants.length) add('多版完整口播', variants.flatMap(item => ['### ' + item.title, '', item.body, '']));
  add('版本使用建议', variants.filter(item => item.use).map(item => '- ' + item.title + '：' + item.use +
    (item.seconds ? '（约 ' + item.seconds + ' 秒，录制前以试读为准）' : '')));
  const evidence = data.comment_evidence;
  add('评论反馈与需求', evidence?.feedback?.map(group =>
    '- ' + group.theme + '（评论 ' + group.comment_ids.map(id => '#' + id).join('、') + '）：' + (group.takeaway || '待核对')));
  add('改动说明', data.changes);
  add('自检', data.checks);
  const cited = new Set(evidence?.cited_ids);
  const refreshText = {updated: '执行前已更新评论。', saved: '更新未成功，本次使用已保存评论。',
    unavailable: '当前来源无法更新评论。'}[evidence?.refresh?.status];
  if (evidence) add('评论证据范围', ['本次使用 ' + (evidence.samples?.length || 0) + ' 条评论样本。', refreshText, ...(evidence.samples || []).map(row =>
    '- #' + row.id + ' ' + (cited.has(row.id) ? '【报告引用】' : '') + row.content + '（赞 ' + (row.likes || 0) + '）')]
    .filter(Boolean));
  if (data.analysis_basis) add('本次改写依据', [data.analysis_basis.report_id
    ? '使用同一原文的分析报告 #' + data.analysis_basis.report_id : '本次按原文生成分析快照。',
    '分析引擎：' + data.analysis_basis.engine]);
  const context = data.profile_context;
  if (context) add('本次运营资料', Object.keys(context).length ? Object.entries(context).map(([key, value]) =>
    '- ' + ({nickname: '账号', position: '定位', audience: '受众', style: '表达', goal: '目标', product: '结合产品',
      cta: '行动引导', keywords: '关键词', bio: '主页简介', sample_titles: '本人作品', pain: '痛点',
      purpose: '用途', focus_categories: '重点方向'}[key] || key) + '：' + (Array.isArray(value) ? value.join('、') : value))
    : ['本次未使用运营资料。']);
  if (data.execution) add('本次执行记录', ['生成引擎：' + data.execution.engine,
    '保存时间：' + data.execution.saved_at, data.execution.note].filter(Boolean));
  return sections;
}

function copyReportMarkdown(report, post, sections = copyReportSections(report)) {
  const source = report.payload?.source || {};
  const lines = ['# ' + report.title, '', '来源作品：' + (source.title || post.title || '未命名作品'), source.url || post.url || '', ''];
  for (const [title, items] of sections) lines.push('## ' + title, '', ...items, '');
  return lines.join('\n');
}
function closeContent() {
  postPlaybackRequest?.abort();
  $('#contentModal').inert = true;
  $('#contentModal').classList.remove('on', 'shot-detail', 'shot-reading-mode', 'from-interests', 'copy-report-reading');
  $('#cmInterest').hidden = true;
  $('#cmFocus').hidden = true; $('#contentMask').classList.remove('on');
  $('#cmVideo').querySelector('video')?.pause();
  const detailRoute = /^#library-section\/(\d+)\/\d+$/.exec(location.hash);
  if (detailRoute) history.replaceState(null, '', '#library-section/' + detailRoute[1]);
}

/* ---- storyboard batch (分镜胶片条 / 分镜表格 / 分镜报告 / 镜头 FULL CONTENT) ---- */
const SHOT = { data: null, video: null, sub: 'film', tab: '分析与建议', field: '要点分区',
  current: null, view: 'table', reportMd: '', reportParts: [], reportTab: '显示全文' };
const SHOT_FIELDS = ['要点分区', '景别', '镜头语言', '翻拍建议', '画面文案', '画面描述', '本镜作用'];
function tc(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
}
function shotVisual(s) {
  if (s.brightness == null || s.contrast == null) return s.description || '未保存画面统计。';
  const b = s.brightness, c = s.contrast;
  return `${b > 180 ? '高亮' : b < 60 ? '偏暗' : '中等亮度'}、${c > 45 ? '层次丰富' : '画面简洁'}，${s.motion || ''}；亮度 ${b}/255，复杂度 ${c}。`;
}
function shotTc(value) {
  const centiseconds = Math.round(Math.max(0, Number(value) || 0) * 100);
  return tc(centiseconds / 100) + '.' + String(centiseconds % 100).padStart(2, '0');
}
function shotFields(s) {
  return {
    '景别': s.framing === '待视觉模型判定' ? '景别待确认' : s.framing || '景别待确认',
    '镜头语言': s.ai_language || `${shotVisual(s)} 连续运镜与景别需视觉模型确认。`,
    '翻拍建议': s.ai_reshoot || `保留 ${s.duration}s 时长与切点；具体动作需视觉模型给出。`,
    '画面文案': s.ai_text || '画面文字待视觉分析。',
    '画面描述': s.ai_visual || `第 ${s.idx} 镜代表帧，${shotVisual(s)} 主体与构图待视觉模型判定。`,
    '本镜作用': s.ai_role || '待视觉分析。',
  };
}
function setShotSub(v) {
  SHOT.sub = v;
  $('#batchSubtabs').querySelectorAll('button').forEach(b =>
    b.classList.toggle('on', b.dataset.ssub === v));
  const filters = $('#shotQuery').closest('.shot-search');
  if (v === 'film' || v === 'table') {
    $('#' + (v === 'film' ? 'shotOverviewFilters' : 'shotWorksFilters')).append(filters);
  }
  const panes = { film: 'shotFilmPane', table: 'shotTablePane', report: 'shotReportPane' };
  Object.entries(panes).forEach(([k, id]) => {
    const el = $('#' + id); if (el) el.style.display = k === v ? '' : 'none';
  });
}
function shotCardHtml(x) {
  const f = shotFields(x);
  return `<article class="filmcard" data-shot-item="${x.idx}">
    <button class="fw shot-open" data-shotopen="${x.idx}" aria-label="打开第 ${x.idx} 镜"><img src="/${esc(x.frame)}" onerror="this.style.opacity=.2" alt="">
      </button>
    <div class="fb">
      <div class="ft">${shotTc(x.start)}–${shotTc(x.end)} · 第 ${x.idx} 镜 · ${x.duration} 秒</div>
      <div class="fz">${esc(f['景别'])}</div>
      <div class="fq"><span>台词</span>${esc(x.subtitle || '无可对齐文本')}</div>
      <div class="fsec"><h5>这一镜的作用</h5><p>${esc(f['本镜作用'])}</p></div>
      <div class="fsec"><h5>可以怎么翻拍</h5><p>${esc(f['翻拍建议'])}</p></div>
      <button class="link-btn fmore" data-shotopen="${x.idx}">查看镜头</button>
    </div></article>`;
}

function renderShotAttachments(video, shots, markdown) {
  const list = $('#shotAttachmentList');
  const files = [];
  if (video?.path) {
    const source = document.createElement('a');
    source.href = '/api/video?path=' + encodeURIComponent(video.path);
    const basename = video.path.split(/[\\/]/).pop();
    source.download = basename;
    source.textContent = '源视频 · ' + basename;
    files.push(source);
  }
  if (markdown) {
    const report = document.createElement('button');
    report.type = 'button';
    report.textContent = '分镜分析报告.md';
    report.onclick = () => downloadText('分镜分析报告.md', markdown);
    files.push(report);
  }
  for (const shot of shots) {
    if (!shot.frame) continue;
    const frame = document.createElement('a');
    frame.href = '/' + shot.frame;
    frame.download = '镜头 ' + shot.idx + '.jpg';
    frame.textContent = frame.download;
    files.push(frame);
  }
  for (const file of files) file.className = 'file-chip';
  list.replaceChildren(...files);
  $('#shotAttachments').open = false;
  $('#shotAttachments').hidden = !files.length;
  $('#shotAttachmentsTitle').textContent = '其他文件（' + files.length + '）';
}

function renderShotBatch(d, s) {
  BAT.isShot = true;
  setBatchHeaderMode(true);
  $('#batchMusicChart').style.display = 'none';
  SHOT.data = s; SHOT.video = s.video; SHOT.current = null;
  const shots = s.shots || [], rep = (s.report || {}).payload || {};
  const n = shots.length;
  const aiCount = shots.filter(x => x.ai_role || x.ai_visual || x.ai_language).length;
  $('#batchTitle').textContent = d.batch.name;
  $('#batchCrumb').textContent = 'ffmpeg / 分镜批次';
  $('#batchNote').textContent = `已保存快照 · 批次建档时间：${(d.batch.created_at || '').slice(5, 16).replace('T', ' ')} · ${n} / ${n} 条记录`;
  $('#btnExportBatchXlsx').title = `${d.batch.name}.xlsx`;
  $('#batchOtherFiles').textContent = '';
  renderShotAttachments(s.video, shots, rep.markdown);
  $('#batchSubtabs').innerHTML = `<button data-ssub="film" class="on">概览</button>
    <button data-ssub="table">作品</button><button data-ssub="report">分镜报告</button>`;
  ['batchOverview', 'batchWorks', 'batchReports', 'batchAI'].forEach(id => {
    const el = $('#' + id); if (el) el.style.display = 'none';
  });
  $('#batchShots').style.display = '';

  const rows = shots.map(x => {
    const f = shotFields(x);
    return `<tr data-shot-item="${x.idx}"><td data-label="选择"><input aria-label="选择第 ${x.idx} 镜" type="checkbox" data-selshot="${x.idx}"></td><td data-label="序号">${x.idx}</td>
      <td data-label="镜号">S${String(x.idx).padStart(2, '0')}</td>
      <td data-label="时间戳">${shotTc(x.start)}–${shotTc(x.end)}</td>
      <td data-label="截图">${x.frame ? `<button type="button" class="shot-thumb-button" data-shotopen="${x.idx}" aria-label="查看第 ${x.idx} 镜">
        <img class="mini" loading="lazy" src="/${esc(x.frame)}" alt="第 ${x.idx} 镜截图">
      </button>` : '—'}</td>
      <td data-label="口播文案">${esc(x.subtitle || '—')}</td><td data-label="本镜作用">${esc(f['本镜作用'])}</td><td data-label="画面描述">${esc(f['画面描述'])}</td>
      <td data-label="画面文案">${esc(f['画面文案'])}</td><td data-label="翻拍建议">${esc(f['翻拍建议'])}</td><td data-label="镜头语言">${esc(f['镜头语言'])}</td>
      <td data-label="内容"><button class="ghost-btn" data-shotopen="${x.idx}">查看内容</button></td></tr>`;
  }).join('');

  const compact = shots.map(x => {
    const f = shotFields(x);
    return `<div class="shot-compact-row" data-shot-item="${x.idx}" data-shotopen="${x.idx}">
      <img class="mini" src="/${esc(x.frame)}" onerror="this.style.visibility='hidden'" alt="">
      <div class="sc-main"><b>第 ${x.idx} 镜</b><span>${shotTc(x.start)}–${shotTc(x.end)} · ${x.duration}秒</span>
        <em>${esc(x.framing || '—')}</em></div>
      <div class="sc-txt">${esc(f['本镜作用'])}</div>
    </div>`;
  }).join('');

  $('#batchShots').innerHTML = `
    <div class="shot-search">
      <input id="shotQuery" type="search" aria-label="筛选这批内容" placeholder="筛选这批内容">
      <span id="shotQueryStatus" class="muted" role="status"></span>
    </div>
    <div id="shotFilmPane">
      <div class="page-head shot-overview-head"><div><h2>分镜胶片条</h2>
        <p class="muted shot-snapshot">${esc($('#batchNote').textContent)}</p>
        <p class="subtitle">${n} 个镜头 · ${aiCount} 个已有 AI 分析。左右滑动看完整条视频，点画面打开这个镜头的完整记录。</p></div>
        <div class="head-actions shot-overview-actions"><button class="ghost-btn" id="btnReadAllShots">阅读全部镜头</button><div id="shotOverviewFilters"></div></div></div>
      <div class="filmstrip">${n ? shots.map(x => shotCardHtml(x)).join('') : '<div class="empty">暂无镜头</div>'}</div>
      <div class="footnote">切点由 FFmpeg 帧差估计。口播对齐方式见分镜报告。</div>
    </div>

    <div id="shotTablePane" style="display:none">
      <div class="page-head"><div><h1>作品</h1>
        <p class="subtitle">切换图卡、紧凑列表和表格，或导出选中的镜头。</p></div><div id="shotWorksFilters"></div></div>
      <div class="shot-subs" id="shotViewTabs">
        <button data-shotview="card">分镜图卡</button>
        <button data-shotview="compact">紧凑</button>
        <button data-shotview="table" class="on">表格与勾选</button>
      </div>
      <div class="shot-toolbar">
        <label><input type="checkbox" id="shotSelAll"> 全选当前筛选结果</label>
        <span class="muted">已选 <b id="shotSelCount">0</b> 条</span>
        <button class="link-btn" id="shotSelClear">清空选择</button>
        <span style="flex:1"></span>
        <button class="ghost-btn" id="shotExport" disabled>导出所选镜头</button>
      </div>
      <div id="shotViewCard" class="shot-view" style="display:none"><div class="shot-cards">
        ${n ? shots.map(x => shotCardHtml(x)).join('') : '<div class="empty">暂无镜头</div>'}</div></div>
      <div id="shotViewCompact" class="shot-view" style="display:none">${compact || '<div class="empty">暂无镜头</div>'}</div>
      <div id="shotViewTable" class="shot-view">
        <div class="shot-table" tabindex="0" role="region" aria-label="分镜作品表格"><table>
          <colgroup><col class="shot-col-select"><col class="shot-col-number"><col class="shot-col-code">
            <col class="shot-col-time"><col class="shot-col-image"><col class="shot-col-voice">
            <col span="5" class="shot-col-analysis"><col class="shot-col-actions"></colgroup><thead><tr>
          <th>选择</th><th>#</th><th>镜号</th><th>时间戳</th><th>截图</th><th>口播文案</th>
          <th>AI-本镜作用</th><th>AI-画面描述</th><th>AI-画面文案</th><th>AI-翻拍建议</th>
          <th>AI-镜头语言</th><th>内容</th>
          </tr></thead><tbody>${rows || '<tr><td colspan="12">暂无镜头</td></tr>'}</tbody></table></div>
      </div>
    </div>

    <section id="shotReportPane" style="display:none" class="panel shot-report">
      <div class="panel-head"><h2>已保存的 AI 成果</h2>
        <span class="muted">${rep.markdown ? esc(s.report.engine || '') + ' · ' + esc(fmtTime(s.report.created_at)) : '暂无报告'}</span></div>
      ${rep.markdown ? '<details class="saved-report" open><summary>分镜分析报告.md</summary>'
        + '<div class="saved-report-body"><div class="panel-actions">'
        + '<button class="primary-btn" id="btnOpenShotReportModal">打开全文</button>'
        + '<button class="ghost-btn" id="btnCopyShotReport">复制报告</button>'
        + '<button class="ghost-btn" id="btnDownloadShotReport">下载 Markdown</button></div>'
        + '<div class="method-tabs" id="savedShotReportTabs">'
        + ['显示全文', ...(rep.sections || []).map(section => section.title)].map((label, index) =>
          '<button data-shot-section="' + index + '"' + (index === 0 ? ' class="on"' : '') + '>' + esc(label) + '</button>').join('')
        + '</div><div class="report-readable" id="savedShotReportText">' + mdToHtml(rep.markdown) + '</div></div></details>'
        : '<div class="empty">此批次还没有保存的分镜报告。</div>'}
    </section>`;

  $('#batchShots').querySelectorAll('[data-shotopen]').forEach(el =>
    el.onclick = () => openShotContent(el.dataset.shotopen));

  // 作品三视图
  const setView = v => {
    SHOT.view = v;
    $('#shotViewTabs').querySelectorAll('[data-shotview]').forEach(b =>
      b.classList.toggle('on', b.dataset.shotview === v));
    ['card', 'compact', 'table'].forEach(k => {
      const el = $('#shotView' + k[0].toUpperCase() + k.slice(1));
      if (el) el.style.display = k === v ? '' : 'none';
    });
  };
  $('#shotViewTabs').querySelectorAll('[data-shotview]').forEach(b =>
    b.onclick = () => setView(b.dataset.shotview));
  setView(SHOT.view || 'table');

  // 勾选计数
  const syncSel = () => {
    const boxes = [...$('#batchShots').querySelectorAll('[data-selshot]')];
    const on = boxes.filter(b => b.checked);
    if ($('#shotSelCount')) $('#shotSelCount').textContent = on.length;
    const active = boxes.filter(b => !b.closest('[data-shot-item]').hidden);
    $('#shotSelAll').checked = active.length > 0 && active.every(b => b.checked);
    $('#shotExport').disabled = !on.length;
  };
  $('#batchShots').querySelectorAll('[data-selshot]').forEach(b => b.onchange = syncSel);
  if ($('#shotSelAll')) $('#shotSelAll').onchange = e => {
    $('#batchShots').querySelectorAll('[data-selshot]').forEach(b => { if (!b.closest('[data-shot-item]').hidden) b.checked = e.target.checked; });
    syncSel();
  };
  if ($('#shotSelClear')) $('#shotSelClear').onclick = () => {
    $('#batchShots').querySelectorAll('[data-selshot]').forEach(b => { b.checked = false; });
    syncSel();
  };
  $('#shotExport').onclick = () => {
    const ids = new Set([...$('#batchShots').querySelectorAll('[data-selshot]:checked')].map(b => Number(b.dataset.selshot)));
    const markdown = shots.filter(x => ids.has(x.idx)).map(x => {
      const fields = shotFields(x);
      return '## 镜头 ' + x.idx + ' · ' + shotTc(x.start) + '–' + shotTc(x.end) + '\n\n'
        + Object.entries(fields).map(([key, value]) => '- ' + key + '：' + value).join('\n')
        + '\n- 口播参考：' + (x.subtitle || '暂无文本');
    }).join('\n\n');
    downloadText('选中镜头.md', markdown);
  };

  $('#btnReadAllShots').onclick = () => {
    $('#compactTitle').textContent = '阅读全部镜头 · ' + n + ' 镜';
    $('#compactBody').innerHTML = shots.map(shot => {
      const fields = shotFields(shot);
      return '<article class="shot-reader-item">'
        + (shot.frame ? '<img loading="lazy" src="/' + esc(shot.frame) + '" alt="第 ' + shot.idx + ' 镜截图">' : '')
        + '<div><h3>第 ' + shot.idx + ' 镜 · ' + shotTc(shot.start) + '–' + shotTc(shot.end) + '</h3>'
        + '<dl><dt>口播</dt><dd>' + esc(shot.subtitle || '暂无文本') + '</dd>'
        + Object.entries(fields).map(([label, value]) => '<dt>' + esc(label) + '</dt><dd>' + esc(value) + '</dd>').join('')
        + '</dl><button class="ghost-btn" data-reader-shot="' + shot.idx + '">查看本镜片段</button></div></article>';
    }).join('');
    $('#compactBody').querySelectorAll('[data-reader-shot]').forEach(button => button.onclick = () => {
      closeCompactRead();
      openShotContent(button.dataset.readerShot);
    });
    showCompactRead();
    $('#compactClose').focus();
  };
  $('#shotQuery').oninput = e => {
    const query = e.target.value.trim().toLowerCase();
    const visible = new Set(shots.filter(x => [
      '第 ' + x.idx + ' 镜', 's' + String(x.idx).padStart(2, '0'), shotTc(x.start),
      x.subtitle, ...Object.values(shotFields(x)),
    ].join(' ').toLowerCase().includes(query)).map(x => x.idx));
    $('#batchShots').querySelectorAll('[data-shot-item]').forEach(item => {
      item.hidden = !visible.has(Number(item.dataset.shotItem));
    });
    $('#shotQueryStatus').textContent = visible.size ? visible.size + ' / ' + n + ' 镜' : '没有匹配的镜头';
    syncSel();
  };

  const md = rep.markdown || '';
  if (md) {
    $('#btnCopyShotReport').onclick = () => navigator.clipboard.writeText(md)
      .then(() => toast('已复制分镜报告')).catch(() => toast('复制失败'));
    $('#btnDownloadShotReport').onclick = () => downloadText('分镜分析报告.md', md);
    $('#btnOpenShotReportModal').onclick = openShotReportModal;
    $('#savedShotReportTabs').querySelectorAll('button').forEach(button => button.onclick = () => {
      const section = (rep.sections || [])[Number(button.dataset.shotSection) - 1];
      $('#savedShotReportText').innerHTML = mdToHtml(section ? '## ' + section.title + '\n\n' + section.body : md);
      button.parentElement.querySelectorAll('button').forEach(item => item.classList.toggle('on', item === button));
    });
  }

  setShotSub('film');
}
/* ---------- 分镜报告弹窗 ---------- */
function mdToHtml(md) {
  const lines = String(md || '').split('\n');
  let html = '', inTable = false, inList = false;
  const cell = c => c.trim();
  for (let i = 0; i < lines.length; i++) {
    const ln = lines[i];
    if (inList && !/^[-*]\s/.test(ln)) { html += '</ul>'; inList = false; }
    if (/^\|/.test(ln)) {
      const cells = ln.split('|').slice(1, -1).map(cell);
      if (cells.length && cells.every(c => /^:?-{2,}:?$/.test(c) || c === '')) continue;
      if (!inTable) {
        if (inList) { html += '</ul>'; inList = false; }
        html += '<table><thead><tr>' + cells.map(c => `<th>${esc(c)}</th>`).join('') + '</tr></thead><tbody>';
        inTable = true;
      } else {
        html += '<tr>' + cells.map(c => `<td>${esc(c)}</td>`).join('') + '</tr>';
      }
      continue;
    }
    if (inTable) { html += '</tbody></table>'; inTable = false; }
    if (/^####\s/.test(ln)) { html += `<h4>${esc(ln.slice(5))}</h4>`; continue; }
    if (/^###\s/.test(ln)) { html += `<h3>${esc(ln.slice(4))}</h3>`; continue; }
    if (/^##\s/.test(ln)) { html += `<h2 id="sec-${i}">${esc(ln.slice(3))}</h2>`; continue; }
    if (/^#\s/.test(ln)) { html += `<h1>${esc(ln.slice(2))}</h1>`; continue; }
    if (/^>\s?/.test(ln)) { html += `<blockquote>${esc(ln.replace(/^>\s?/, ''))}</blockquote>`; continue; }
    if (/^[-*]\s/.test(ln)) {
      if (!inList) { html += '<ul>'; inList = true; }
      html += `<li>${esc(ln.slice(2))}</li>`; continue;
    }
    if (!ln.trim()) { if (inList) { html += '</ul>'; inList = false; } continue; }
    html += `<p>${esc(ln)}</p>`;
  }
  if (inTable) html += '</tbody></table>';
  if (inList) html += '</ul>';
  return html;
}

function bindShotFocus(modal, button) {
  const set = enabled => {
    modal.classList.toggle('shot-reading-mode', enabled);
    button.setAttribute('aria-pressed', String(enabled));
    button.textContent = enabled ? '退出专注阅读' : '专注阅读';
    if (enabled) {
      modal.querySelector('video')?.pause();
      const scroll = modal.querySelector('#cmScroll, #shotReportScroll') || modal;
      scroll.scrollTop = 0;
    }
  };
  set(false);
  button.onclick = () => set(button.getAttribute('aria-pressed') !== 'true');
}

function openShotReportModal() {
  const rep = (SHOT.data.report || {}).payload || {};
  const md = rep.markdown || '';
  if (!md) { toast('还没有分镜报告'); return; }
  SHOT.reportMd = md;
  const shots = SHOT.data.shots || [];
  const first = shots.find(x => x.id === SHOT.current?.id) || shots[0];
  const vname = BAT.data?.batch?.name || (SHOT.data.video || {}).name || '分镜批次';
  $('#shotReportSource').innerHTML = '<h3>这份成果对应的作品</h3><div class="shot-report-source-line">'
    + (first?.frame ? '<img src="/' + esc(first.frame) + '" alt="来源镜头截图">' : '')
    + '<div><strong>' + esc(vname + (first ? ' · 镜头 ' + first.idx : '')) + '</strong>'
    + (first ? '<p class="muted">' + shotTc(first.start) + '–' + shotTc(first.end)
      + ' · 片段时长 ' + esc(first.duration) + ' 秒</p>' : '')
    + '</div></div>'
    + (first ? '<button type="button" class="ghost-btn" id="shotReportBackToShot">查看对应镜头</button>' : '');
  if (first) $('#shotReportBackToShot').onclick = () => {
    closeShotReportModal();
    openShotContent(first.idx);
  };
  const modal = $('#shotReportModal');
  bindShotFocus(modal, $('#shotReportFocus'));
  $('#shotReportOutline').open = false;

  const h1 = (md.match(/^#\s+(.+)$/m) || [])[1] || '分镜分析报告';
  const parts = parseMdSections(md);
  SHOT.reportParts = parts;
  SHOT.reportTab = '显示全文';
  $('#shotReportTabs').innerHTML = parts.length > 1
    ? parts.map(p => `<button data-srtab="${esc(p.title)}" class="${p.title === '显示全文' ? 'on' : ''}">${esc(p.title)}</button>`).join('')
    : `<button class="on">${esc(h1)}</button>`;

  const heads = md.split('\n').map((l, i) => ({ l, i }))
    .filter(x => /^##\s/.test(x.l));
  if (heads.length) {
    $('#shotReportOutline').style.display = '';
    $('#shotReportOutline').querySelector('summary').textContent = `按章节阅读 · ${heads.length} 节`;
    $('#shotReportOutlineBody').innerHTML = heads.map(x =>
      `<button type="button" class="link-btn outline-item" data-anchor="sec-${x.i}">${esc(x.l.replace(/^#+\s*/, ''))}</button>`).join('');
  } else {
    $('#shotReportOutline').style.display = 'none';
  }

  renderShotReportBody();
  $('#shotReportTabs').querySelectorAll('[data-srtab]').forEach(b => b.onclick = () => {
    SHOT.reportTab = b.dataset.srtab;
    $('#shotReportTabs').querySelectorAll('[data-srtab]').forEach(x =>
      x.classList.toggle('on', x.dataset.srtab === SHOT.reportTab));
    renderShotReportBody();
  });
  $('#shotReportOutlineBody').querySelectorAll('[data-anchor]').forEach(el => el.onclick = () => {
    SHOT.reportTab = '显示全文';
    renderShotReportBody();
    const heading = $('#shotReportBody').querySelector('#' + el.dataset.anchor);
    if (heading) {
      heading.tabIndex = -1;
      heading.focus({preventScroll:true});
      heading.scrollIntoView({block:'start'});
    }
  });
  modal.inert = false;
  modal.classList.add('on'); $('#shotReportMask').classList.add('on');
  $('#shotReportScroll').scrollTop = 0;
  $('#shotReportClose').focus({preventScroll:true});
}

function renderShotReportBody() {
  const md = SHOT.reportMd || '';
  let text = md;
  if (SHOT.reportTab && SHOT.reportTab !== '显示全文') {
    const p = (SHOT.reportParts || []).find(x => x.title === SHOT.reportTab);
    text = '## ' + SHOT.reportTab + '\n' + ((p && p.body) || '');
  }
  const body = $('#shotReportBody');
  body.innerHTML = mdToHtml(text);
  bindShotReportEvidence(body);
  $('#shotReportTabs').querySelectorAll('[data-srtab]').forEach(button =>
    button.classList.toggle('on', button.dataset.srtab === SHOT.reportTab));
  $('#shotReportBody').querySelectorAll('table').forEach(table => {
    const scroll = document.createElement('div');
    scroll.className = 'shot-report-table-scroll';
    scroll.tabIndex = 0;
    scroll.setAttribute('role', 'region');
    scroll.setAttribute('aria-label', '分镜报告表格');
    table.before(scroll);
    scroll.append(table);
  });
}

function bindShotReportEvidence(body) {
  const known = new Set((SHOT.data?.shots || []).map(shot => Number(shot.idx)));
  const comments = new Set([...SHOT.reportMd.matchAll(/^\s*-\s+(C\d{2,4})\s+「/gm)].map(match => match[1]));
  const isComment = code => code.startsWith('C');
  const jumpToComment = code => {
    if (SHOT.reportTab !== '显示全文') {
      SHOT.reportTab = '显示全文';
      renderShotReportBody();
    }
    const item = [...body.querySelectorAll('li')].find(li => li.textContent.trim().startsWith(code + ' 「'));
    if (!item) return;
    item.tabIndex = -1;
    item.focus({preventScroll: true});
    item.scrollIntoView({block: 'center'});
  };
  const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) nodes.push(walker.currentNode);
  for (const node of nodes) {
    if (node.parentElement?.closest('button,a,code,pre')) continue;
    const matches = [...node.data.matchAll(/\b[SC](\d{2,4})\b/g)].filter(match => isComment(match[0])
      ? comments.has(match[0]) && !node.parentElement?.closest('li')?.textContent.trim().startsWith(match[0] + ' 「')
      : known.has(Number(match[1])));
    if (!matches.length) continue;
    const fragment = document.createDocumentFragment();
    let offset = 0;
    for (const match of matches) {
      fragment.append(node.data.slice(offset, match.index));
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'home-link';
      button.textContent = match[0];
      if (isComment(match[0])) {
        button.setAttribute('aria-label', '核对评论 ' + match[0]);
        button.onclick = () => jumpToComment(match[0]);
      } else {
        button.setAttribute('aria-label', '查看第 ' + Number(match[1]) + ' 镜证据');
        button.onclick = () => {
          closeShotReportModal();
          openShotContent(Number(match[1]));
        };
      }
      fragment.append(button);
      offset = match.index + match[0].length;
    }
    fragment.append(node.data.slice(offset));
    node.replaceWith(fragment);
  }
}

function closeShotReportModal() {
  $('#shotReportModal').classList.remove('on'); $('#shotReportMask').classList.remove('on');
  $('#shotReportModal').inert = true;
}

function openShotContent(idx) {
  const s = (SHOT.data.shots || []).find(x => String(x.idx) === String(idx));
  if (!s) return;
  const modal = $('#contentModal');
  modal.classList.remove('from-interests');
  modal.classList.add('shot-detail');
  $('#cmInterest').hidden = true;
  const focus = $('#cmFocus');
  focus.hidden = false;
  bindShotFocus(modal, focus);
  $('#cmScroll').scrollTop = 0;
  $('#cmVideo').className = 'cm-video on shot-clip-container';
  SHOT.current = s; SHOT.tab = '分析与建议'; SHOT.field = '要点分区';
  $('#cmTitle').textContent = '镜头 ' + s.idx;
  $('#cmPlayNote').hidden = true;
  $('#cmStats').innerHTML = [['时间码', `${shotTc(s.start)}–${shotTc(s.end)}`], ['时长', s.duration + 's'],
    ['切分依据', s.boundary || '历史记录'], ['亮度', s.brightness], ['对比度', s.contrast], ['帧差', s.delta]]
    .map(([k, v]) => `<span class="cm-stat">${k} ${esc(v)}</span>`).join('');
  const vp = SHOT.video && SHOT.video.path;
  const clip = '/api/batches/' + Number(BAT.id) + '/shots/' + Number(s.id) + '/clip';
  const original = vp ? '/api/video?path=' + encodeURIComponent(vp) + '#t=' + s.start + ',' + s.end : '';
  const frame = s.frame ? '/' + esc(s.frame) : '';
  const poster = frame ? '<img src="' + frame + '" alt="第 ' + s.idx + ' 段代表帧">' : '';
  $('#cmVideo').innerHTML = '<div class="shot-detail-media">' + poster
    + (original ? '<figure><video controls playsinline preload="metadata" poster="' + frame + '" src="' + esc(s.id ? clip : original)
        + '"></video><figcaption>当前片段 · ' + shotTc(s.start) + '–' + shotTc(s.end)
        + '</figcaption></figure>' : '<p class="muted">原始视频文件不可用。</p>') + '</div>';
  const player = $('#cmVideo video');
  if (player) player.addEventListener('error', () => {
    if (s.id && !player.dataset.fallback) {
      player.dataset.fallback = 'true';
      player.src = original;
      return;
    }
    player.nextElementSibling.textContent = '片段暂不可播放，可查看上方代表帧。';
  });
  const hasReport = Boolean(SHOT.data.report?.payload?.markdown);
  const neighbors = SHOT.data.shots;
  const index = neighbors.indexOf(s);
  const previous = neighbors[index - 1], next = neighbors[index + 1];
  $('#cmNotice').hidden = false;
  $('#cmNotice').innerHTML = '<div class="shot-nav"><span>镜头 ' + (index + 1) + ' / ' + neighbors.length + '</span>'
    + '<button class="ghost-btn" data-neighbor="' + (previous?.idx || '') + '"' + (previous ? '' : ' disabled') + '>上一镜</button>'
    + '<button class="ghost-btn" data-neighbor="' + (next?.idx || '') + '"' + (next ? '' : ' disabled') + '>下一镜</button>'
    + (hasReport ? '<button class="ghost-btn" id="shotFullReport">完整分镜报告 · 1 个版本</button>' : '') + '</div>';
  $('#cmNotice').querySelectorAll('[data-neighbor]').forEach(button => button.onclick = () => openShotContent(button.dataset.neighbor));
  if ($('#shotFullReport')) $('#shotFullReport').onclick = () => { closeContent(); openShotReportModal(); };
  const tabs = ['原始口播', '分析与建议', '改写文案', ...(hasReport ? ['完整报告 (1)'] : []), '原始数据'];
  $('#cmTabs').innerHTML = tabs.map(t =>
    `<button data-shottab="${esc(t)}" class="${t === SHOT.tab ? 'on' : ''}">${esc(t)}</button>`).join('');
  $('#cmTabs').querySelectorAll('button').forEach(b => b.onclick = () => {
    SHOT.tab = b.dataset.shottab;
    $('#cmTabs').querySelectorAll('button').forEach(y => y.classList.toggle('on', y === b));
    renderShotCmBody();
  });
  renderShotCmBody();
  modal.inert = false;
  $('#contentModal').classList.add('on'); $('#contentMask').classList.add('on');
}
function renderShotCmBody() {
  const s = SHOT.current; if (!s) return;
  const f = shotFields(s), t = SHOT.tab;
  let h = '';
  if (t === '原始口播') {
    h = `<p><span class="pill">${s.subtitle ? (SHOT.data.report?.payload?.transcript_alignment === 'timestamp' ? '按语音时间戳对齐' : '逐字稿估算对齐') : '无可对齐文本' }</span></p>`
      + `<div class="quote">${esc(s.subtitle || '本镜暂无逐字稿。')}</div>`;
  } else if (t === '分析与建议') {
    h = `<p class="muted">查看本镜已保存的画面分析与翻拍建议。</p>
      <div class="mini-tabs">${SHOT_FIELDS.map(x =>
        `<button data-shotfield="${esc(x)}" class="${x === SHOT.field ? 'on' : ''}">${esc(x)}</button>`).join('')}</div>
      <div class="shot-field-grid ${SHOT.field === '要点分区' ? '' : 'shot-field-full'}">${(SHOT.field === '要点分区' ? ['镜头语言', '翻拍建议', '画面文案', '画面描述', '本镜作用', '景别']
        : [SHOT.field]).filter((v, i, a) => a.indexOf(v) === i).map(k =>
        `<div class="shot-field"><h4>${esc(k)}</h4><div class="sub">已保存字段</div>
         <p>${esc(f[k] || '')}</p>${SHOT.field === '要点分区'
           ? '<button class="ghost-btn" data-shotfield="' + esc(k) + '">阅读本项全文</button>' : ''}</div>`).join('')}</div>`;
    $('#cmBody').innerHTML = h;
    $('#cmBody').querySelectorAll('[data-shotfield]').forEach(button => button.onclick = () => {
      SHOT.field = button.dataset.shotfield;
      renderShotCmBody();
      $('#cmBody .mini-tabs .on')?.focus({preventScroll:true});
    });
    return;
  } else if (t === '改写文案') {
    const versions = SHOT.data.rewrites?.[s.id] || [];
    h = (s.subtitle || s.ai_visual ? '<button class="primary-btn" id="writeFromShot">根据这一镜写文案</button>'
      : '<p class="muted">先补提口播或完成画面分析，即可从这一镜写文案。</p>');
    h += versions.map(row => '<details><summary>' + esc(row.title) + ' · '
      + esc((row.created_at || '').slice(0, 16).replace('T', ' ')) + '</summary>'
      + pre(row.payload?.body || '') + '</details>').join('');
  } else if (t === '完整报告 (1)') {
    const md = ((SHOT.data.report || {}).payload || {}).markdown || '';
    h = `<div class="report-md">${mdToHtml(md)}</div>`;
  } else h = `<pre>${esc(JSON.stringify(s, null, 2))}</pre>`;
  $('#cmBody').innerHTML = h;
  if ($('#writeFromShot')) $('#writeFromShot').onclick = () => {
    TASK_PREFILL = { key: 'copy_rewrite', vals: {
      shot_id: s.id, text: s.subtitle || s.ai_visual,
      instruction: s.subtitle ? '保留镜头目的，写一版原创口播'
        : '参考画面写原创口播，画面描述仅供参考，不是原视频口播',
    }};
    closeContent();
    openTask('copy_rewrite');
  };
}
let topicLibraryRequest = 0;
async function loadTopics() {
  const request = ++topicLibraryRequest;
  const host = $('#topicLibrary');
  const refresh = $('#topicLibraryRefresh');
  refresh.onclick = loadTopics;
  refresh.disabled = true;
  host.innerHTML = '<p class="topic-library-empty">正在读取收藏…</p>';
  try {
    const data = await api(WORKSPACE_API + '/topic-library');
    if (request !== topicLibraryRequest) return;
    const {works, batches, topics, creators = [], owner_id: ownerId} = data;
    const cover = (row, cls) => row.cover ? coverImg(row.cover, '', row.url || '', cls, true) : '<span class="' + cls + ' topic-cover-empty">无封面</span>';
    const section = (name, count, content, empty, className, countId = '') => '<section class="panel topic-library-panel"><h2>' +
      name + ' <span' + (countId ? ' id="' + countId + '"' : '') + '>(' + count + ')</span></h2>' +
      (content ? '<div class="' + className + '">' + content + '</div>' : '<p class="topic-library-empty">' + esc(empty) + '</p>') +
      '</section>';
    const workRows = works.map((work, index) => {
      const metrics = [['播放', work.plays || null], ['点赞', work.likes], ['评论', work.comments], ['收藏', work.collects], ['分享', work.shares]]
        .map(([label, number]) => '<span>' + label + ' <b>' + (number == null ? '—' : fmtShort(number)) + '</b></span>');
      const seconds = Math.floor(Number(work.duration) || 0);
      if (seconds) metrics.push('<span>时长 <b>' + Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0') + '</b></span>');
      const url = externalWorkUrl(work.url);
      return '<article class="topic-library-row">' + cover(work, 'topic-work-cover') +
        '<div class="topic-library-copy"><h3>' + esc(work.title) + '</h3><div class="topic-library-metrics">' +
        metrics.join('') + '</div><p class="muted">' + esc([work.author, work.batch_name, '收藏于 ' + fmtTime(work.saved_at)].filter(Boolean).join(' · ')) +
        '</p></div><div class="topic-library-actions">' + (work.id ? '<button type="button" class="primary-btn" data-open-post="' + Number(work.id) + '">查看作品</button>' : '') +
        (url ? '<a class="ghost-btn" href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">打开原作品</a>' : '') +
        '<button type="button" class="ghost-btn" data-library-unwork="' + index + '">取消收藏</button></div></article>';
    }).join('');
    const batchCards = batches.map(batch => '<article class="topic-batch-card">' + cover(batch, 'topic-batch-cover') +
      '<h3>' + esc(batch.name) + '</h3><p class="muted">' + batch.count + ' 条作品 · 收藏于 ' + esc(fmtTime(batch.saved_at)) +
      '</p><div class="topic-library-actions"><a class="primary-btn" href="#library-section/' + Number(batch.id) +
      '">打开批次</a><button type="button" class="ghost-btn" data-library-unbatch="' + Number(batch.id) + '">取消收藏</button></div></article>').join('');
    host.innerHTML = section('收藏的作品', works.length, workRows, '在作品详情里点「收藏作品」，即可在这里查看。', 'topic-library-rows') +
      section('整批收藏', batches.length, batchCards, '在内容库打开一个批次，点击「收藏整批」。', 'topic-batch-grid') +
      section('关注的创作者', creators.length, creators.map((creator, index) => homeCreatorRow(creator, false,
        '<button type="button" class="ghost-btn" data-library-uncreator="' + index + '">取消关注</button>')).join(''),
      '在作品详情或账号批次中关注创作者，之后可以在这里查看。', 'topic-library-rows') +
      section('已保存选题', topics.length, '<div id="topicsList" class="topic-grid"></div>', '', '', 'topicLibrarySavedCount');
    renderTopicCards('#topicsList', topics, '还没有手动保存的选题。');
    const remove = async (button, path, body) => {
      button.disabled = true;
      try {
        const result = await post(path, {owner_id: ownerId, enabled: false, ...body});
        if (!result.ok) throw Error(result.error);
        await loadTopics();
      }
      catch (error) { toast(error.message || '取消收藏失败'); button.disabled = false; }
    };
    host.querySelectorAll('[data-library-unwork]').forEach(button => button.onclick = () =>
      remove(button, WORKSPACE_API + '/interests', {kind: 'work', key: works[Number(button.dataset.libraryUnwork)].key}));
    host.querySelectorAll('[data-library-unbatch]').forEach(button => button.onclick = () =>
      remove(button, '/api/batches/' + Number(button.dataset.libraryUnbatch) + '/topic-save', {}));
    host.querySelectorAll('[data-library-uncreator]').forEach(button => button.onclick = () =>
      remove(button, WORKSPACE_API + '/interests', {kind: 'creator', key: creators[Number(button.dataset.libraryUncreator)].key}));
  } catch (error) {
    if (request === topicLibraryRequest) host.textContent = error.message || '收藏读取失败，请刷新重试。';
  } finally {
    if (request === topicLibraryRequest) refresh.disabled = false;
  }
}

function renderTopicCards(selector, rows, message) {
  const box = $(selector);
  if (!box) return;
  if (!rows.length) {
    const inLibrary = Boolean(box.closest('#topicLibrary'));
    const empty = '<div class="' + (inLibrary ? 'topic-library-empty topic-empty-guidance' : 'empty') + '">' +
      (inLibrary ? '<p>' : '') + esc(message || '选题库为空。') + (inLibrary ? '</p><div class="topic-library-actions">' : ' ') +
      '<a class="link-btn" href="#create-section/find_topic">从素材找选题</a>' +
      '<button type="button" class="link-btn" data-empty-write>我有主题，直接写稿</button>' + (inLibrary ? '</div>' : '') + '</div>';
    box.innerHTML = empty;
    box.querySelector('[data-empty-write]').onclick = () => openTask('write_by_topic');
    return;
  }
  const html = rows.map((t, i) => {
    let refs = [];
    try { refs = Array.isArray(t.refs) ? t.refs : JSON.parse(t.refs || '[]'); } catch (e) { refs = []; }
    const score = Math.round(Number(t.score) || 0);
    const hasEvidence = refs.length > 0 || Number(t.sample) > 0;
    // 无参考素材时仍允许使用，但按低置信度封顶展示，避免把资料结构分当成实测依据。
    const displayScore = hasEvidence ? score : Math.min(score, 59);
    return '<article class="tp-card">' +
      '<div class="tp-card-top"><span class="tp-no">' + String(i + 1).padStart(2, '0') + '</span>' +
      '<span class="tp-src">' + esc(t.source || '选题') + '</span>' +
      '<span class="tp-score' + (hasEvidence ? '' : ' weak') + '">' + displayScore + '<i>/100</i></span></div>' +
      '<h3>' + esc(t.title) + '</h3>' +
      '<p class="tp-angle">' + esc(t.angle || t.hook || '') + '</p>' +
      '<div class="tp-card-foot"><span class="tp-refs' + (hasEvidence ? '' : ' weak') + '">' +
      (hasEvidence ? refs.length + ' 条参考来源' : '无参考素材 · 低置信度') + '</span>' +
      '<div class="tp-actions">' +
      '<button type="button" class="ghost-btn" data-topic-detail="' + t.id + '">查看详情</button>' +
      '<button type="button" class="primary-btn tp-use" data-topic-use="' + t.id + '" data-title="' + esc(t.title) + '">按选题写文案</button>' +
      (hasEvidence ? '' : '<a class="ghost-btn" href="#create-section/keyword_search">先去采集同类作品</a>') +
      '</div></div></article>';
  }).join('');
  box.innerHTML = html;
  box.querySelectorAll('[data-topic-detail]').forEach(b => {
    b.onclick = () => openTopicDetail(Number(b.dataset.topicDetail));
  });
  box.querySelectorAll('[data-topic-use]').forEach(b => {
    b.onclick = () => writeByTopic(b.dataset.topicUse, b.dataset.title || '', { profileId: b.closest('#dashTopics') ? Number($('#dashProfileSel').value) : 0 });
  });
}

function closeTopicDetail() {
  const m = $('#topicModal');
  if (m) m.hidden = true;
}

function topicModalEl() {
  let m = $('#topicModal');
  if (!m) {
    m = document.createElement('div');
    m.id = 'topicModal';
    m.className = 'tp-modal';
    m.hidden = true;
    m.innerHTML = '<div class="tp-modal-mask" data-topic-close></div>' +
      '<div class="tp-modal-body" role="dialog" aria-modal="true" aria-labelledby="tpModalTitle">' +
      '<div class="tp-modal-head"><div><div class="tp-modal-kicker" id="tpModalKicker"></div>' +
      '<h2 id="tpModalTitle"></h2></div><button type="button" class="tp-modal-x" data-topic-close aria-label="关闭">×</button></div>' +
      '<div class="tp-modal-scroll" id="tpModalContent"></div><div class="tp-modal-foot" id="tpModalActions" hidden></div></div>';
    document.body.appendChild(m);
    m.querySelectorAll('[data-topic-close]').forEach(el => { el.onclick = closeTopicDetail; });
    window.addEventListener('keydown', e => { if (e.key === 'Escape') closeTopicDetail(); });
  }
  return m;
}

let topicDetailRequest = 0;
async function openTopicDetail(id) {
  const modal = topicModalEl();
  const request = ++topicDetailRequest;
  const current = () => request === topicDetailRequest && !modal.hidden;
  $('#tpModalActions').hidden = true;
  $('#tpModalTitle').textContent = '加载中…';
  $('#tpModalKicker').textContent = '选题详情';
  $('#tpModalContent').innerHTML = '<div class="empty">正在读取…</div>';
  modal.hidden = false;
  let data;
  try {
    data = await api('/api/topics/' + id + '/detail');
  } catch (error) {
    if (current()) $('#tpModalContent').innerHTML = '<div class="empty">读取失败，请重试。</div>';
    return;
  }
  if (!current()) return;
  if (!data.ok) {
    $('#tpModalContent').innerHTML = '<div class="empty">这个选题已经不在当前工作区。</div>';
    return;
  }
  const t = data.topic || {};
  const score = Math.round(Number(t.score) || 0);
  $('#tpModalTitle').textContent = t.title || '未命名选题';
  $('#tpModalKicker').textContent = (t.source || '选题') + ' · 适配分 ' + score + ' / 100';

  const keyword = (t.keyword || '').trim();
  const refTitles = (Array.isArray(t.refs_detail) ? t.refs_detail : [])
    .map(r => (r.title || '').split('#')[0].trim()).filter(Boolean);
  const fallbackAudience = keyword
    ? '在找「' + keyword + '」这类内容的人；具体关注点按参考作品的高互动段落判断。'
    : '按参考作品的评论与互动推断的受众，尚未单独确认。';
  const fallbackWhy = refTitles.length
    ? '这条选题来自参考作品「' + refTitles[0].slice(0, 22) + '」的结构，账号现有素材可以照着拆。'
    : '选题来自本地素材的主题聚合，可直接用现有库存开拍。';
  const rows = [
    ['受众在意什么', t.audience || fallbackAudience],
    ['为什么适合我', t.why_fit || fallbackWhy],
    ['切入角度', t.angle || t.hook || '从参考作品的开场方式切入，先给结论再展开。'],
  ].filter(x => x[1]);

  const breakdown = Array.isArray(t.breakdown) ? t.breakdown : [];
  const structure = Array.isArray(t.structure) ? t.structure : [];
  const refs = Array.isArray(t.refs_detail) ? t.refs_detail : [];
  const hasEvidence = refs.length > 0 || Number(t.sample) > 0;
  const displayScore = hasEvidence ? score : Math.min(score, 59);
  $('#tpModalKicker').textContent = (t.source || '选题') + ' · 适配分 ' + displayScore + ' / 100'
    + (hasEvidence ? '' : ' · 低置信度');

  const fmt = n => {
    const v = Number(n) || 0;
    if (v >= 10000) return (v / 10000).toFixed(1).replace(/\.0$/, '') + ' 万';
    return String(v);
  };
  const dur = s => {
    const v = Number(s) || 0;
    if (!v) return '—';
    return Math.floor(v / 60) + ':' + String(Math.round(v % 60)).padStart(2, '0');
  };

  let html = '<div class="tp-detail">';
  if (rows.length) {
    html += '<dl class="tp-dl">' + rows.map(x =>
      '<div><dt>' + esc(x[0]) + '</dt><dd>' + esc(x[1]) + '</dd></div>').join('') + '</dl>';
  }
  if (breakdown.length) {
    const max = breakdown.reduce((sum, b) => sum + (Number(b.max) || 0), 0);
    html += '<section class="tp-sec"><h3>适配分是怎么来的</h3>' +
      '<p class="tp-note">总分 ' + displayScore + ' / ' + (max || 100) +
      (hasEvidence ? '。五维加权、每维可追溯；播放、点赞和榜单热度不参与打分。'
        : '。当前没有可引用的参考作品，分数按低置信度上限展示；建议先采集同类作品再看。') + '</p>' +
      breakdown.map(b => {
        const got = Number(b.score) || 0, full = Number(b.max) || 1;
        const pct = Math.max(0, Math.min(100, Math.round(got / full * 100)));
        return '<div class="tp-dim"><div class="tp-dim-head"><span>' + esc(b.label || b.key || '') +
          '</span><b>' + got + ' / ' + full + '</b></div>' +
          '<div class="tp-bar"><i style="width:' + pct + '%"></i></div>' +
          (b.note ? '<p class="tp-dim-note">' + esc(b.note) + '</p>' : '') + '</div>';
      }).join('') + '</section>';
  }
  if (!breakdown.length && score > 0) {
    // 选题任务生成的选题没有五维明细：按总分折算展示，并写明这是折算值
    const dims = [['账号定位', 35], ['受众需求', 25], ['运营目标', 20], ['材料依据', 10], ['可执行性', 10]];
    html += '<section class="tp-sec"><h3>适配分是怎么来的</h3>' +
      '<p class="tp-note">总分 ' + score + ' / 100。这条选题由「一键生成选题」生成，' +
      '下面按总分折算到五个维度（折算值，不是逐项实测）；需要逐项明细时，在选题创作用「推荐选题」重新生成一次。</p>' +
      dims.map(([label, max]) => {
        const got = Math.round(score / 100 * max);
        return '<div class="tp-dim"><div class="tp-dim-head"><span>' + label + '</span><b>' + got + ' / ' + max + '</b></div>' +
          '<div class="tp-bar"><i style="width:' + Math.round(got / max * 100) + '%"></i></div></div>';
      }).join('') + '</section>';
  }
  if (t.hook) {
    html += '<section class="tp-sec"><h3>开头示例</h3><blockquote class="tp-quote">' + esc(t.hook) + '</blockquote></section>';
  }
  const structLines = structure.length
    ? structure.map(x => (typeof x === 'string' ? x : (x.point || x.text || '')))
    : [t.hook ? '开场沿用原句：' + (t.hook || '').slice(0, 28) : '开场先给结论，再补一句为什么',
       '中段用 2-3 个具体例子支撑，参考作品里可复用的段落挑出来',
       '收尾回到这条选题的落点，给一个能立刻行动的建议'];
  if (structLines.length) {
    html += '<section class="tp-sec"><h3>内容结构</h3><ol class="tp-struct">' +
      structLines.map(x => '<li>' + esc(x) + '</li>').join('') + '</ol></section>';
  }
  if (refs.length) {
    html += '<section class="tp-sec"><h3>参考依据与继续操作</h3>' + refs.map(r =>
      '<div class="tp-ref"><div class="tp-ref-cover">' +
      (r.cover ? '<img src="' + esc(r.cover) + '" alt="" loading="lazy">' : '<span>无封面</span>') +
      '</div><div class="tp-ref-main"><button type="button" class="tp-ref-title" data-ref-open="' + r.id + '">' +
      esc(r.title || '未命名作品') + '</button>' +
      '<div class="tp-ref-metrics"><span>播放 ' + fmt(r.plays) + '</span><span>赞 ' + fmt(r.likes) + '</span>' +
      '<span>评 ' + fmt(r.comments) + '</span><span>藏 ' + fmt(r.collects) + '</span>' +
      '<span>分享 ' + fmt(r.shares) + '</span><span>时长 ' + dur(r.duration) + '</span></div>' +
      '<div class="tp-ref-actions">' +
      '<button type="button" class="ghost-btn" data-ref-open="' + r.id + '">查看原作品</button>' +
      '<button type="button" class="ghost-btn" data-ref-analyze="' + r.id + '">以此素材分析</button>' +
      '<button type="button" class="ghost-btn" data-ref-rewrite="' + r.id + '">以此素材改写</button>' +
      '</div></div></div>').join('') + '</section>';
  }
  html += '</div>';

  $('#tpModalContent').innerHTML = html;
  $('#tpModalContent').scrollTop = 0;
  const actions = $('#tpModalActions');
  actions.innerHTML = '<button type="button" class="ghost-btn" id="tpSaveBtn"' +
    (t.saved_at ? ' disabled>已入库' : '>保存到选题库') + '</button>' +
    '<button type="button" class="primary-btn" id="tpUseBtn">按选题写文案</button>';
  actions.hidden = false;
  const save = $('#tpSaveBtn');
  save.onclick = async () => {
    save.disabled = true;
    save.textContent = '正在保存…';
    try {
      const result = await post('/api/topics/' + Number(t.id) + '/save', {});
      if (!current()) return;
      if (!result.ok) throw Error('选题保存失败，请重试。');
      save.textContent = '已入库';
      if (location.hash === '#topics-section') {
        const response = await api(WORKSPACE_API + '/topic-library').catch(() => ({}));
        if (location.hash === '#topics-section' && Array.isArray(response.topics)) {
          $('#topicLibrarySavedCount').textContent = '(' + response.topics.length + ')';
          renderTopicCards('#topicsList', response.topics, '还没有手动保存的选题。');
        }
      }
      toast('已保存到选题库');
    } catch (error) {
      if (!current()) return;
      save.disabled = false;
      save.textContent = '保存到选题库';
      toast(error.message || '选题保存失败，请重试。');
    }
  };
  const useBtn = $('#tpUseBtn');
  if (useBtn) useBtn.onclick = () => writeByTopic(t.id, t.title, { profileId: $('#sec-dashboard.active') ? Number($('#dashProfileSel').value) : 0 });
  $('#tpModalContent').querySelectorAll('[data-ref-open]').forEach(b => {
    b.onclick = () => { closeTopicDetail(); openContent(Number(b.dataset.refOpen)); };
  });
  $('#tpModalContent').querySelectorAll('[data-ref-analyze]').forEach(b => {
    b.onclick = () => { closeTopicDetail(); openTask('copy_analysis', b.dataset.refAnalyze); };
  });
  $('#tpModalContent').querySelectorAll('[data-ref-rewrite]').forEach(b => {
    b.onclick = () => { closeTopicDetail(); openTask('copy_rewrite', b.dataset.refRewrite); };
  });
}

async function loadPipeline() {
  const r = await api('/api/scripts');
  $('#scriptsList').innerHTML = (r.rows || []).length ? r.rows.map(s => `<div class="script-card">
    <div class="row" style="display:flex;justify-content:space-between;align-items:center">
      <h3 style="margin:0;font-size:14px">${esc(s.title)}</h3><span class="stage">${esc(s.stage)}</span></div>
    <div class="body">${esc(s.body || '')}</div>
    ${s.shot_card ? `<details><summary class="muted" style="cursor:pointer">逐镜拍摄卡</summary><pre>${esc(s.shot_card)}</pre></details>` : ''}
    <div class="muted" style="margin-top:10px">${esc((s.created_at || '').slice(0, 16))} ·
      <button class="link-btn" data-stage="${s.id}" data-next="${s.stage === 'draft' ? 'scheduled' : s.stage === 'scheduled' ? 'published' : 'draft'}">推进状态 →</button></div>
    </div>`).join('') : '<div class="empty">暂无稿件，点「按选题写文案」生成。</div>';
  $('#scriptsList').querySelectorAll('[data-stage]').forEach(b => b.onclick = async () => {
    await patch('/api/scripts/' + b.dataset.stage, { stage: b.dataset.next }); loadPipeline();
  });
}
const REVIEW = { rows: [], summary: {}, query: '', topic: '' };
const reviewNum = n => Number(n || 0).toLocaleString('zh-CN');
function reviewToday() {
  const now = new Date();
  const pad = value => String(value).padStart(2, '0');
  return now.getFullYear() + '-' + pad(now.getMonth() + 1) + '-' + pad(now.getDate());
}
function reviewFillToday(force = false) {
  const input = document.querySelector('#reviewForm [name="publish_date"]');
  if (!input) return;
  if (!force && (input.value || input.dataset.autoDate === '0')) return;
  input.value = reviewToday();
  input.dataset.autoDate = '1';
}
function reviewKeepToday() {
  const input = document.querySelector('#reviewForm [name="publish_date"]');
  if (!input || input.dataset.autoDate !== '1') return;
  const today = reviewToday();
  if (input.value !== today) input.value = today;
}

function reviewKpi(label, value, hint) {
  return '<div class="review-kpi"><span>' + label + '</span><strong>' + value + '</strong>'
    + (hint ? '<small>' + hint + '</small>' : '') + '</div>';
}

function reviewRows() {
  const query = REVIEW.query.trim().toLowerCase();
  return REVIEW.rows.filter(row => {
    const topic = row.topic_tag || '未分类';
    if (REVIEW.topic && topic !== REVIEW.topic) return false;
    if (!query) return true;
    return (row.title || '').toLowerCase().includes(query) || topic.toLowerCase().includes(query);
  });
}

function fillReviewExample() {
  const form = $('#reviewForm');
  if (!form) return;
  const example = {
    publish_date: reviewToday(),
    title: '示例：一条视频的发布复盘',
    topic_tag: '选题方法',
    plays: '12000',
    likes: '860',
    comments: '42',
    collects: '310',
    shares: '58',
    follows: '25',
  };
  Object.entries(example).forEach(([name, value]) => {
    const input = form.querySelector('[name="' + name + '"]');
    if (input) input.value = value;
  });
  form.querySelector('[name="publish_date"]').dataset.autoDate = '1';
  const error = $('#reviewFormError');
  if (error) error.hidden = true;
  form.scrollIntoView({ block: 'center', behavior: 'smooth' });
  form.querySelector('[name="title"]').focus();
  toast('已填入示例，点「保存记录」看看效果');
}

function reviewTrendHtml(trend) {
  const items = (trend || []).slice(-14);
  if (!items.length) return '<div class="review-empty-inline">还没有可画的趋势数据</div>';
  const max = Math.max(...items.map(item => Number(item.plays || 0)), 1);
  return items.map(item => {
    const height = Math.max(4, Math.round((Number(item.plays || 0) / max) * 100));
    const label = String(item.date || '').slice(5) || '未标注';
    return '<div class="review-bar-wrap" title="' + esc(item.date || '') + '：播放 ' + reviewNum(item.plays)
      + '，发布 ' + reviewNum(item.count) + ' 条">'
      + '<span class="review-bar-value">' + (item.plays ? reviewNum(item.plays) : '') + '</span>'
      + '<span class="review-bar" style="height:' + height + '%"></span>'
      + '<span class="review-bar-label">' + esc(label) + '</span></div>';
  }).join('');
}

function reviewTopicsHtml(byTopic) {
  const items = (byTopic || []).slice(0, 6);
  if (!items.length) return '<div class="review-empty-inline">录入后自动按分组汇总</div>';
  const max = Math.max(...items.map(item => Number(item.avg_engagement || 0)), 1);
  return items.map(item => '<div class="review-topic">'
    + '<div class="review-topic-head"><strong>' + esc(item.tag || '未分类') + '</strong><span>'
    + reviewNum(item.avg_engagement) + ' 互动 / 条</span></div>'
    + '<div class="review-topic-track"><i style="width:' + Math.max(4, Math.round((Number(item.avg_engagement || 0) / max) * 100)) + '%"></i></div>'
    + '<small>' + reviewNum(item.count) + ' 条 · 平均播放 ' + reviewNum(item.avg_plays) + '</small></div>').join('');
}

function reviewTableHtml(rows) {
  if (!REVIEW.rows.length) {
    return '<div class="review-empty"><strong>还没有发布记录</strong>'
      + '<p>先补录一条，或导入 CSV。有了数据后，这里会自动生成趋势和选题对比。</p>'
      + '<div class="review-empty-actions"><button type="button" class="primary-btn" data-review-focus="1">记录第一条</button>'
      + '<button type="button" class="ghost-btn" data-review-example="1">填入示例</button>'
      + '<button type="button" class="ghost-btn" data-review-import="1">导入 CSV</button></div></div>';
  }
  if (!rows.length) return '<div class="review-empty"><strong>没有匹配记录</strong><p>换个关键词或清空分组筛选。</p></div>';
  return '<div class="review-table-wrap"><table class="review-table"><thead><tr>'
    + '<th scope="col">日期</th><th scope="col">作品</th><th scope="col">分组</th>'
    + '<th scope="col" class="num">播放</th><th scope="col" class="num">点赞</th>'
    + '<th scope="col" class="num">评论</th><th scope="col" class="num">收藏</th>'
    + '<th scope="col" class="num">分享</th><th scope="col" class="num">涨粉</th>'
    + '<th scope="col"><span class="review-sr">操作</span></th></tr></thead><tbody>'
    + rows.map(row => '<tr data-review-row="' + Number(row.id) + '">'
      + '<td class="review-date">' + esc(row.publish_date || '—') + '</td>'
      + '<td class="review-title"><strong>' + esc(row.title || '未命名作品') + '</strong>'
      + '<small>' + esc(row.platform || 'douyin') + '</small></td>'
      + '<td><span class="review-tag">' + esc(row.topic_tag || '未分类') + '</span></td>'
      + '<td class="num">' + reviewNum(row.plays) + '</td>'
      + '<td class="num">' + reviewNum(row.likes) + '</td>'
      + '<td class="num">' + reviewNum(row.comments) + '</td>'
      + '<td class="num">' + reviewNum(row.collects) + '</td>'
      + '<td class="num">' + reviewNum(row.shares) + '</td>'
      + '<td class="num">' + reviewNum(row.follows) + '</td>'
      + '<td class="review-actions"><button type="button" class="review-delete" data-review-delete="' + Number(row.id)
      + '" aria-label="删除 ' + esc(row.title || '这条记录') + '">删除</button></td>'
      + '</tr>').join('') + '</tbody></table></div>';
}

function renderReview() {
  const s = REVIEW.summary || {};
  const rows = reviewRows();
  const totals = s.totals || {};
  const interactions = REVIEW.rows.length
    ? REVIEW.rows.reduce((sum, row) => sum + Number(row.likes || 0) + Number(row.comments || 0)
      + Number(row.collects || 0) + Number(row.shares || 0), 0)
    : Number(totals.likes || 0) + Number(totals.comments || 0)
      + Number(totals.collects || 0) + Number(totals.shares || 0);
  $('#reviewStats').innerHTML = reviewKpi('发布记录', reviewNum(s.count || 0), '按发布时间倒序')
    + reviewKpi('累计播放', reviewNum(totals.plays), s.count ? '平均 ' + reviewNum(Math.round(Number(totals.plays || 0) / (s.count || 1))) + ' / 条' : '等待第一条数据')
    + reviewKpi('累计互动', reviewNum(interactions), '点赞 + 评论 + 收藏 + 分享')
    + reviewKpi('累计涨粉', reviewNum(totals.follows), '只统计手动补录');

  const insight = $('#reviewInsight');
  insight.hidden = !REVIEW.rows.length;
  if (REVIEW.rows.length) {
    $('#reviewSummary').textContent = s.summary || '';
    $('#reviewAdvice').innerHTML = (s.advice || []).slice(0, 3).map(item => '<li>' + esc(item) + '</li>').join('');
  }

  const trendPanel = $('#reviewTrendPanel');
  trendPanel.hidden = !REVIEW.rows.length;
  if (REVIEW.rows.length) {
    $('#reviewTrend').innerHTML = reviewTrendHtml(s.trend);
    $('#reviewTrendMeta').textContent = '最近 ' + Math.min(14, (s.trend || []).length) + ' 个发布日';
  }

  $('#reviewTopics').innerHTML = reviewTopicsHtml(s.by_topic);
  $('#reviewCount').textContent = REVIEW.rows.length ? rows.length + ' / ' + REVIEW.rows.length + ' 条' : '';
  $('#reviewTable').innerHTML = reviewTableHtml(rows);

  const filter = $('#reviewTopicFilter');
  const topics = [...new Set(REVIEW.rows.map(row => row.topic_tag || '未分类'))].sort();
  if (REVIEW.topic && !topics.includes(REVIEW.topic)) REVIEW.topic = '';
  filter.innerHTML = '<option value="">全部分组</option>'
    + topics.map(topic => '<option value="' + esc(topic) + '"' + (topic === REVIEW.topic ? ' selected' : '') + '>'
      + esc(topic) + '</option>').join('');
  filter.disabled = !topics.length;
}

async function loadReview() {
  reviewFillToday();
  const box = $('#reviewTable');
  if (box) box.setAttribute('aria-busy', 'true');
  try {
    const r = await api('/api/reviews');
    REVIEW.rows = r.rows || [];
    REVIEW.summary = r.summary || {};
    renderReview();
  } catch (error) {
    if (box) box.innerHTML = '<div class="review-empty"><strong>读取失败</strong><p>'
      + esc(error.message || '请稍后重试') + '</p></div>';
  } finally {
    if (box) box.removeAttribute('aria-busy');
  }
}
const RTABS = ['显示全文', '关键结论', '内容结构与表达方法', '证据与反例', '可复用打法',
  '下一步验证', '样本与限制', '本次执行记录', '评论证据范围'];
const RES = { rows: [], current: null, tab: '关键结论', selecting: false,
  selected: new Set(), deleting: false, progress: '' };

function resultRowHtml(row, label, slim = false, badge = '') {
  const id = Number(row.id);
  const title = esc(row.title || '未命名报告');
  return '<div class="result-select-row"><label class="result-pick">' +
    '<input type="checkbox" data-result-pick="' + id + '" aria-label="选择 ' + title + '，' + esc(label) + '"></label>' +
    '<button type="button" class="result-list-row' + (slim ? ' slim' : '') + '" data-result-id="' + id + '">' +
    '<strong>' + title + badge + '</strong><small>' + esc(label) + '</small></button></div>';
}

function updateResultSelection() {
  const toggle = $('#resultBatchDelete');
  toggle.disabled = RES.deleting || (!RES.selecting && !RES.rows.length);
  toggle.textContent = RES.selecting ? '取消选择' : '批量删除';
  toggle.setAttribute('aria-expanded', String(RES.selecting));
  $('#resultBatchTools').hidden = !RES.selecting;
  $('#resultPickedCount').textContent = RES.progress || '已选 ' + RES.selected.size + ' 份';
  $('#resultSelectAll').disabled = RES.deleting;
  $('#resultDeletePicked').disabled = RES.deleting || !RES.selected.size;
  const remove = $('#deleteSavedResult');
  if (remove) {
    remove.hidden = RES.selecting;
    remove.disabled = RES.deleting;
  }
  const list = $('#reportsTable');
  list.toggleAttribute('data-selecting', RES.selecting);
  for (const input of list.querySelectorAll('[data-result-pick]')) {
    input.checked = RES.selected.has(Number(input.dataset.resultPick));
    input.disabled = RES.deleting;
  }
}

function setResultBatchMode(enabled) {
  RES.selecting = enabled;
  RES.selected.clear();
  updateResultSelection();
}

function initResultBatchActions() {
  $('#resultBatchDelete').onclick = () => setResultBatchMode(!RES.selecting);
  $('#resultSelectAll').onclick = () => {
    const list = $('#reportsTable');
    for (const input of list.querySelectorAll('[data-result-pick]')) {
      RES.selected.add(Number(input.dataset.resultPick));
    }
    for (const history of list.querySelectorAll('.result-versions')) {
      history.open = true;
    }
    updateResultSelection();
  };
  $('#reportsTable').onchange = event => {
    const input = event.target.closest('[data-result-pick]');
    if (!input || !RES.selecting || RES.deleting) return;
    const id = Number(input.dataset.resultPick);
    if (input.checked) RES.selected.add(id);
    else RES.selected.delete(id);
    updateResultSelection();
  };
  $('#resultDeletePicked').onclick = () => void deletePickedResults();
}

async function loadResults() {
  const kinds = 'account,account_batch,batch_insight,hot_snapshot,shot_report,self_review,script';
  const r = await api('/api/reports?kinds=' + encodeURIComponent(kinds));
  RES.rows = r.rows || [];
  const labels = { account: '账号拆解', account_batch: '账号批次分析', batch_insight: '榜单解读',
    hot_snapshot: '热词榜单解读', shot_report: '分镜报告', self_review: '账号复盘', script: '选题文案' };
  const candidates = RES.rows.filter(row => Object.hasOwn(labels, row.kind));
  const available = new Set(candidates.map(row => row.id));
  RES.selected = new Set([...RES.selected].filter(id => available.has(id)));
  // 同一选题的文案只显示最新一版，旧版收进「历史版本」
  const groups = new Map();
  const ordered = [];
  candidates.forEach(row => {
    if (row.kind !== 'script') { ordered.push({row, versions: []}); return; }
    const key = row.ref_id ? 'topic:' + row.ref_id : 'title:' + (row.title || '').trim();
    const hit = groups.get(key);
    if (!hit) {
      const entry = {row, versions: []};
      groups.set(key, entry);
      ordered.push(entry);
    } else {
      hit.versions.push(row);
    }
  });
  $('#resultCount').textContent = ordered.length + ' 份' +
    (candidates.length > ordered.length ? '（另有 ' + (candidates.length - ordered.length) + ' 个历史版本）' : '');
  const list = $('#reportsTable');
  list.innerHTML = ordered.length ? ordered.map(entry => {
    const row = entry.row;
    const badge = entry.versions.length ? '<em class="result-vers">+' + entry.versions.length + ' 版</em>' : '';
    let html = resultRowHtml(row, labels[row.kind] + ' · ' + fmtTime(row.created_at), false, badge);
    if (entry.versions.length) {
      html += '<details class="result-versions"><summary>查看历史版本（' + entry.versions.length + '）</summary>' +
        entry.versions.map(old => resultRowHtml(old, fmtTime(old.created_at), true)).join('') + '</details>';
    }
    return html;
  }).join('') : '<p class="empty">暂无已保存的报告。</p>';
  list.onclick = event => {
    const button = event.target.closest('[data-result-id]');
    if (button) selectSavedResult(Number(button.dataset.resultId), true);
  };
  updateResultSelection();
  const first = ordered.find(entry => entry.row.id === RES.current?.id) || ordered[0];
  if (first) await selectSavedResult(first.row.id);
  else {
    RES.current = null;
    $('#reportFileBar').textContent = '';
    $('#reportTabs').textContent = '';
    renderReport();
  }
}

async function confirmResultDelete(title, description) {
  const dialog = $('#resultDeleteDialog');
  if (dialog.open) return false;
  $('#resultDeleteTitle').textContent = title;
  $('#resultDeleteDescription').textContent = description;
  dialog.returnValue = '';
  dialog.showModal();
  await new Promise(resolve => dialog.addEventListener('close', resolve, { once: true }));
  return dialog.returnValue === 'delete';
}

async function removeSavedResult(id) {
  try {
    const result = await api('/api/reports/' + id, { method: 'DELETE' });
    if (result.ok) return 'deleted';
    if (result.error === 'REPORT_NOT_FOUND') return 'missing';
  } catch {}
  return 'failed';
}

async function refreshDeletedResults(removed) {
  const current = RES.current;
  if (removed.has(current?.id)) {
    RES.request++;
    RES.current = current.kind === 'script' ? RES.rows.find(row => !removed.has(row.id) &&
      row.kind === 'script' && (current.ref_id ? row.ref_id === current.ref_id :
        !row.ref_id && (row.title || '').trim() === (current.title || '').trim())) || null : null;
    $('#reportFileBar').replaceChildren();
    $('#reportTabs').replaceChildren();
    $('#reportReader').replaceChildren();
  }
  if ($('#sec-results').classList.contains('active')) await loadResults();
  if ($('#sec-home').classList.contains('active')) void loadHome(0);
}

async function deleteSavedResult(report, button) {
  if (button.disabled || RES.deleting || RES.selecting) return;
  const { id, kind, title } = report;
  const isScript = kind === 'script';
  const name = title || '未命名报告';
  const description = '将删除《' + name + '》' + (isScript ? '的当前版本' : '') + '。删除后无法恢复。';
  if (!await confirmResultDelete(isScript ? '删除此版本？' : '删除这份报告？', description)) return;
  RES.deleting = true;
  button.disabled = true;
  updateResultSelection();
  try {
    const status = await removeSavedResult(id);
    if (status === 'failed') {
      toast('删除失败，请重试。');
      return;
    }
    toast(status === 'deleted' ? (isScript ? '已删除此版本' : '已删除这份报告') : '这份成果已不存在，列表已刷新。');
    await refreshDeletedResults(new Set([id]));
    if ($('#sec-results').classList.contains('active')) {
      ($('#reportsTable [aria-current="true"]') || $('#sec-results .page-head a'))?.focus();
    }
  } catch {
    toast('暂时无法更新创作成果，请刷新查看。');
  } finally {
    RES.deleting = false;
    button.disabled = false;
    updateResultSelection();
  }
}

async function deletePickedResults() {
  if (!RES.selecting || RES.deleting || !RES.selected.size) return;
  const ids = [...RES.selected];
  if (!await confirmResultDelete('删除选中的 ' + ids.length + ' 份成果？',
    '只会删除已勾选的成果或文案版本。删除后无法恢复。')) return;
  RES.deleting = true;
  const removed = new Set();
  let deleted = 0;
  try {
    const batchSize = 4;
    for (let offset = 0; offset < ids.length; offset += batchSize) {
      RES.progress = '正在处理 ' + offset + ' / ' + ids.length + ' 份';
      updateResultSelection();
      await Promise.all(ids.slice(offset, offset + batchSize).map(async id => {
        const status = await removeSavedResult(id);
        if (status !== 'failed') removed.add(id);
        if (status === 'deleted') deleted++;
      }));
    }
    const failed = ids.length - removed.size;
    RES.selected = new Set(ids.filter(id => !removed.has(id)));
    RES.selecting = failed > 0 && $('#sec-results').classList.contains('active');
    await refreshDeletedResults(removed);
    const missing = removed.size - deleted;
    toast('已删除 ' + deleted + ' 份' + (missing ? '，' + missing + ' 份已不存在' : '') +
      (failed ? '，' + failed + ' 份未删除，可重试。' : '。'));
  } catch {
    toast('暂时无法更新创作成果，请刷新查看。');
  } finally {
    RES.deleting = false;
    RES.progress = '';
    updateResultSelection();
    if ($('#sec-results').classList.contains('active')) {
      const retry = RES.selecting ? $('#resultDeletePicked:not([disabled])') : null;
      (retry || $('#resultBatchDelete:not([disabled])') || $('#sec-results .page-head a'))?.focus();
    }
  }
}

async function selectSavedResult(id, fromList = false) {
  RES.request = (RES.request || 0) + 1;
  const request = RES.request;
  try {
    const result = await api('/api/reports/' + id);
    if (RES.request !== request) return;
    if (!result.report) return toast('报告不存在');
    RES.current = result.report;
    $('#reportsTable').querySelectorAll('[data-result-id]').forEach(button => {
      if (Number(button.dataset.resultId) === id) button.setAttribute('aria-current', 'true');
      else button.removeAttribute('aria-current');
    });
    const {title, kind, payload = {}} = RES.current;
    const doc = payload.report_document || payload;
    const sections = doc.sections || [];
    const tabs = doc.markdown ? ['显示全文', ...sections.map(section => section.title)] : RTABS;
    RES.tab = tabs.includes('关键结论') ? '关键结论' : tabs[0];
    $('#reportTabs').innerHTML = tabs.map((label, index) =>
      '<button data-result-section="' + index + '">' + esc(label) + '</button>').join('');
    $('#reportTabs').querySelectorAll('button').forEach(button => button.onclick = () => {
      RES.tab = tabs[Number(button.dataset.resultSection)];
      renderReport();
    });
    $('#reportFileBar').innerHTML = '<span class="fname">' + esc(title) + '</span>'
      + (doc.markdown ? '<button class="ghost-btn" id="readSavedFull">打开全文</button>'
        + (kind !== 'script' ? '<button class="ghost-btn" id="focusSaved">专注阅读</button>' : '')
        + '<button class="ghost-btn" id="copySavedFull">复制全文</button>'
        + '<button class="ghost-btn" id="downloadSavedFull">下载原文件</button>' : '')
      + '<button type="button" class="danger-btn" id="deleteSavedResult">' +
        (kind === 'script' ? '删除此版本' : '删除这份报告') + '</button>';
    $('#deleteSavedResult').onclick = event => void deleteSavedResult(result.report, event.currentTarget);
    $('#deleteSavedResult').hidden = RES.selecting;
    $('#deleteSavedResult').disabled = RES.deleting;
    if (doc.markdown) {
      $('#readSavedFull').onclick = () => kind === 'script' ? showScriptReport(result.report)
        : openInsightModal({...payload, ...doc, title}, kind === 'batch_insight' ? id : 0);
      $('#copySavedFull').onclick = () => navigator.clipboard.writeText(doc.markdown)
        .then(() => toast('已复制报告')).catch(() => toast('复制失败'));
      $('#downloadSavedFull').onclick = () => downloadMarkdown(title, doc.markdown);
      const focus = $('#focusSaved');
      if (focus) {
        focus.textContent = $('#reportReader').classList.contains('focus-read') ? '退出专注阅读' : '专注阅读';
        focus.onclick = () => {
          const reader = $('#reportReader');
          const on = reader.classList.toggle('focus-read');
          focus.textContent = on ? '退出专注阅读' : '专注阅读';
          if (on) reader.scrollIntoView({ block: 'start' });
        };
      }
    }
    renderReport();
    if (fromList && matchMedia('(max-width: 900px)').matches) {
      $('#resultPreviewTitle').scrollIntoView({ block: 'start' });
    }
  } catch { if (RES.request === request) toast('报告读取失败'); }
}

function renderReport() {
  const rep = RES.current;
  if (!rep) { $('#reportReader').innerHTML = '<div class="empty">暂无已保存的创作成果。</div>'; return; }
  const p = rep.payload || {}, t = RES.tab;
  const doc = p.report_document || p;
  const labels = doc.markdown ? ['显示全文', ...(doc.sections || []).map(section => section.title)] : RTABS;
  $('#reportTabs').querySelectorAll('button').forEach(button =>
    button.classList.toggle('on', labels[Number(button.dataset.resultSection)] === t));
  if (doc.markdown) {
    const section = (doc.sections || []).find(item => item.title === t);
    $('#reportReader').innerHTML = '<div class="report-readable">'
      + (section ? reportSection(p, section) : reportText(doc.markdown, doc.references)) + '</div>';
    return;
  }
  if (p.view === 'review') {
    $('#reportReader').innerHTML = renderResult(p);
    return;
  }
  const ul = arr => (arr || []).length
    ? `<ul>${arr.map(x => `<li>${esc(typeof x === 'string' ? x : JSON.stringify(x))}</li>`).join('')}</ul>`
    : '<p class="muted">该分节暂无数据</p>';
  const kv = o => `<pre>${esc(Object.entries(o || {}).map(([k, v]) => `${k}：${typeof v === 'object' ? JSON.stringify(v) : v}`).join('\n'))}</pre>`;
  let h = `<h3>${esc(rep.title || '对标账号拆解')} · ${esc(t)}</h3>`;
  if (t === '显示全文') h += `<pre>${esc(JSON.stringify(p, null, 2))}</pre>`;
  else if (t === '关键结论') h += `<p>${esc(p.summary || p.body || '—')}</p>` + (p.positioning ? kv(p.positioning) : '')
    + (p.score !== undefined ? `<p>综合评分：${esc(p.score)} / 100</p>` : '');
  else if (t === '内容结构与表达方法') h += (p.hooks ? tableHtml(['钩子', '类型', '点赞'],
    (p.hooks || []).map(x => [x.title || '', x.type || '', x.likes ?? ''])) : '')
    + (p.content_skeleton ? `<p style="margin-top:14px"><b>结构骨架</b></p>` + ul(
      (p.content_skeleton || []).map(x => x.skeleton || x.technique || x.function || JSON.stringify(x))) : '')
    + (p.hook_distribution ? kv(p.hook_distribution) : '');
  else if (t === '证据与反例') h += (p.top_posts ? tableHtml(['作品', '点赞', '评论'],
    (p.top_posts || []).map(x => [x.title, x.likes, x.comments])) : '<p class="muted">无样本证据</p>');
  else if (t === '可复用打法') h += ul(p.reusable_actions || p.reusable);
  else if (t === '下一步验证') h += ul(p.warnings) + ul(p.advice);
  else if (t === '样本与限制') h += kv(p.metrics) + ul(p.warnings);
  else if (t === '本次执行记录') h += kv({ 报告ID: rep.id, 引擎: rep.engine, 生成时间: rep.created_at,
    类型: rep.kind, 样本数: (p.metrics || {}).count });
  else if (t === '评论证据范围') h += kv(p.interaction) + `<p>${esc(p.monetization || '')}</p>`;
  $('#reportReader').innerHTML = h;
}
function downloadMarkdown(title, markdown) {
  const name = String(title || '榜单解读').replace(/\.md$/i, '').replace(/[\\/:*?"<>|]/g, '-').trim() || '榜单解读';
  downloadText(name + '.md', collectionDisplayText(markdown), 'text/markdown;charset=utf-8');
}

function downloadText(name, text, type = 'text/plain;charset=utf-8') {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([text], { type }));
  a.download = name; a.click(); URL.revokeObjectURL(a.href);
}

async function loadReports() {
  const r = await api('/api/reports');
  $('#reportsTable').innerHTML = tableHtml(['ID', '类型', '标题', '引擎', '时间'],
    (r.rows || []).map(x => [x.id, x.kind, x.title, x.engine, (x.created_at || '').slice(0, 16)]));
  $('#reportsTable').querySelectorAll('tbody tr').forEach((tr, i) => {
    tr.style.cursor = 'pointer'; tr.onclick = async () => {
      const id = (r.rows[i] || {}).id; if (!id) return;
      const d = await api('/api/reports/' + id);
      if (d.report) { $('#drawerTitle').textContent = d.report.title || '历史报告';
        $('#drawerDesc').textContent = '归档报告 #' + id;
        $('#taskForm').innerHTML = ''; $('#drawerEngine').textContent = '只读';
        const p = d.report.payload || {}; p.view = p.view || (p.metrics ? 'report' : 'json');
        $('#drawerResult').innerHTML = renderResult(p);
        $('#drawer').classList.add('on'); $('#drawerMask').classList.add('on'); }
    };
  });
}
async function loadShots() {
  const library = await api('/api/library');
  const batches = (library.rows || []).filter(x => x.kind === 'storyboard' && x.item_count);
  $('#videosTable').innerHTML = tableHtml(['标题', '镜头数', '建档时间'],
    batches.map(x => [x.name, x.item_count, (x.created_at || '').slice(0, 16)]));
  $('#shotsArea').innerHTML = batches.length
    ? `<div class="hot-word-actions">${batches.map(x => `<button class="ghost-btn" data-gobatch="${x.id}">${esc(x.name)}</button>`).join('')}</div>`
    : '<div class="empty">还没有分镜批次。点「新建分镜分析」，填本地视频绝对路径即可。</div>';
}

/* ---------- settings ---------- */
const LLM_PRESETS = [
  { name: 'DeepSeek（默认）', base: 'https://api.deepseek.com/v1', model: 'deepseek-chat',
    keyUrl: 'https://platform.deepseek.com/api_keys',
    note: '注册 → 充值 → 左侧 API keys → Create new API key → 立即复制（只显示一次）。若提示模型不存在，去控制台看当前模型名。' },
  { name: '火山方舟 / 豆包', base: 'https://ark.cn-beijing.volces.com/api/v3',
    model: 'doubao-seed-2-1-pro-260915',
    keyUrl: 'https://console.volcengine.com/ark/region:cn-beijing/apikey',
    note: '开通模型 → 创建 API Key；model 填 Model ID 或推理接入点 ID（ep- 开头）。' },
  { name: '阿里云百炼 / 通义千问', base: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    model: 'qwen-plus', keyUrl: 'https://bailian.console.aliyun.com/',
    note: '密钥管理 → 创建 API-KEY，复制保存；北京地域用上面这个 Base URL。' },
  { name: '本地 Ollama（无需联网）', base: 'http://127.0.0.1:11434/v1', model: 'qwen2.5:7b',
    keyUrl: 'https://ollama.com/download',
    note: '本机安装 Ollama 并 ollama pull qwen2.5:7b；API Key 随便填如 ollama，不产生费用。' },
];
const KEY_LINKS = [
  ['DeepSeek 控制台 ↗', 'https://platform.deepseek.com/api_keys'],
  ['火山方舟 API Key ↗', 'https://console.volcengine.com/ark/region:cn-beijing/apikey'],
  ['阿里云百炼 ↗', 'https://bailian.console.aliyun.com/'],
];
const TAG_TEXT = { key: '唯一需申请', auto: '已自动', none: '无需填', self: '自己填', optional: '可选' };
const ENGINE_CARDS = [
  { key: 'auto', name: '自动（推荐）', desc: '先试本机 Codex；Codex 不可用或额度不足时自动改用下面的自定义模型；两者都没有才退到本地规则。' },
  { key: 'local', name: '本地规则引擎', desc: '离线、零依赖。统计 / 规则 / FFmpeg 实测全部可用，不产生任何费用。' },
  { key: 'llm', name: '自定义模型', desc: '填 OpenAI 兼容 Base URL / API Key / 模型名，按 token 走你自己的账户。' },
  { key: 'codex', name: 'Codex CLI · 自动执行', desc: '调用本机 codex exec，用你的 Codex 登录额度；支持 -i 读图生成分镜语义。' },
];
const SETTING_FIELDS = [
  { sec: '执行引擎（决定由谁来跑分析、改写与分镜理解）', preset: 'executor' },
  { sec: '模型连接（OpenAI 兼容，选择「自定义模型」时生效）', preset: 'llm' },
  { key: 'llm_base_url', label: 'AI 接口 · Base URL', tag: 'auto',
    hint: '选上方服务商会自动填好，一般不用手动改。' },
  { key: 'llm_api_key', label: 'AI 接口 · API Key（保存后脱敏显示）', ph: 'sk-...', tag: 'key',
    hint: '唯一需要去外部申请的值。创建后只完整显示一次，复制粘贴到这里；按 token 计费，费用走你自己的账户。',
    links: KEY_LINKS },
  { key: 'llm_model', label: 'AI 接口 · 模型名 / Model ID', tag: 'auto',
    hint: '与服务商控制台显示的模型 ID 保持一致；填错会报 model not found。' },
  { key: 'llm_vision_model', label: '视觉模型（读图用，选填）', tag: 'optional',
    hint: '分镜画面语义需要能读图的模型：qwen-vl-max / doubao-1.5-vision-pro / gpt-4o 等。'
      + '留空则用上面的模型（纯文本模型会拒绝图片）。' },
  { key: 'llm_vision_base_url', label: '视觉 API 地址（选填）', tag: 'optional',
    hint: '留空沿用文本模型的 API 地址与密钥。' },
  { key: 'llm_vision_api_key', label: '视觉 API Key', tag: 'secret',
    hint: '填写独立视觉地址时使用该地址对应的密钥。' },
  { key: 'llm_timeout', label: '超时（秒）', tag: 'none', hint: '默认 90 秒，网络慢可调到 180。' },
  { sec: '视频生成' },
  { key: 'video_import_url', label: '视频生成网站的导入地址', tag: 'optional',
    hint: '填写目标网站提供的 HTTPS 导入地址。导入端接收表单字段 payload，其中包含口播稿、封面文案和拍摄建议。' },
  { sec: '采集与本地工具', adv: true },
  { key: 'collector_endpoint', label: '采集端点（Coze / 影刀 / meabot 导出接口，POST JSON）', tag: 'optional',
    hint: '仅当你已有自己的导出服务时填；本机 CDP 真实采集不需要它，留空即可。' },
  { key: 'douyin_cookie', label: '抖音 Cookie', tag: 'optional',
    hint: '获取方式：Edge 登录 douyin.com → F12 → Network → 点任一 /aweme/ 请求 → Request Headers → 复制整行 Cookie。会过期，且风控严格；优先用下方「打开登录浏览器」，那个不用填 Cookie。' },
  { key: 'ffmpeg_bin', label: 'ffmpeg 可执行文件', tag: 'none', hint: '系统已安装，保持 ffmpeg 即可。' },
  { key: 'ffprobe_bin', label: 'ffprobe 可执行文件', tag: 'none', hint: '系统已安装，保持 ffprobe 即可。' },
  { key: 'scene_threshold', label: '分镜切镜阈值', tag: 'none', hint: '默认 28，数值越小切镜越敏感。' },
  { sec: '我的账号画像（用于选题与仿写）' },
  { key: 'my_position', label: '账号定位', tag: 'self', ph: '例如：AI 工具实操 / 中小企业数字化',
    hint: '自己写，不用去别处获取；填了 AI 生成的选题和文案会更贴你的号。' },
  { key: 'my_audience', label: '目标人群', tag: 'self', ph: '例如：自媒体运营、个体创业者',
    hint: '自己写，描述你内容给谁看。' },
  { key: 'my_product', label: '结合产品', tag: 'self', ph: '产品名与卖点',
    hint: '自己写，仿写时会把卖点融合进脚本。' },
  { sec: '真实采集（CDP 本机浏览器）', adv: true },
  { key: 'collector_mode', label: '采集模式', options: ['cdp', 'http', 'off'], tag: 'none',
    hint: 'cdp = 本机浏览器真实采集（默认）；http = 只用自定义端点；off = 暂时关闭自动采集。' },
  { key: 'browser_path', label: 'Edge / Chrome 路径', tag: 'auto',
    hint: '留空自动探测本机浏览器；只有探测失败才手动填 msedge.exe 的绝对路径。' },
  { key: 'cdp_port', label: '调试端口', tag: 'none', hint: '默认 9224，端口被占用时才改。' },
  { key: 'cdp_headless', label: '无头模式：0 = 有头，1 = 无头', tag: 'none',
    hint: '保持 0（有头）便于登录；服务器环境才用 1。' },
  { key: 'cdp_timeout', label: '单次采集超时（秒）', tag: 'none', hint: '默认 90；无目标响应时 25 秒会提前退出。' },
  { key: 'relay_search_fallback', label: 'TikHub 搜索备用数据源', tag: 'none',
    options: [{ value: '0', label: '关闭' }, { value: '1', label: '开启' }],
    hint: '搜索失败时按原条件查询 TikHub。找博主无本地结果时也可查询 TikHub，按接口计费。' },
  { key: 'relay_enabled', label: '数据接口 · 自动补播放量', tag: 'none',
    options: [{ value: '0', label: '关闭' }, { value: '1', label: '开启（需要填下面的地址和 Key）' }],
    hint: '开启后为入库视频补播放量，与搜索备用开关独立。' },
  { key: 'relay_base', label: '数据接口 · 根地址', tag: 'none',
    hint: '例如 https://api.tikhub.io，结尾不要带斜杠。' },
  { key: 'relay_key', label: '数据接口 · Key', tag: 'none',
    hint: '填进下面鉴权头的 {key} 位置，保存后界面只显示掩码。' },
  { key: 'relay_detail_path', label: '数据接口 · 视频详情路径（用 {id} 占位）', tag: 'none',
    hint: '默认 /api/v1/douyin/app/v3/fetch_one_video?aweme_id={id}；换成供应商给的路径即可。' },
  { key: 'relay_search_path', label: '数据接口 · 搜索路径（可选，用 {keyword} {limit} 占位）', tag: 'none',
    hint: '旧版通用中转站的搜索路径。使用 TikHub 时可留空。' },
  { key: 'relay_plays_path', label: '数据接口 · 播放量字段路径', tag: 'none',
    hint: '在返回 JSON 里的位置，例如 data.statistics.play_count；支持 a.b[0].c 这种写法。' },
  { key: 'keyword_search_source', label: '关键词搜索数据源', tag: 'none',
    options: [{ value: 'auto', label: '自动选择已配置的中转站' },
              { value: 'cdp', label: '旧版浏览器模式（未接入中转站时）' },
              { value: 'tikhub', label: 'TikHub（最便宜且覆盖全，约 $0.007/次）' },
              { value: 'dataxapi', label: 'DataXAPI（约 $0.02/7 条，较贵）' },
              { value: 'okdata', label: 'OKData（约 $0.02/7 条，测速用）' }],
    hint: '已配置 TikHub 时优先使用中转站，数据不足会尝试已启用的其他中转站。' },
  { key: 'okdata_api_key', label: 'OKData · API Key（搜索第三备选）', tag: 'secret',
    hint: 'okd_ 开头。和 DataXAPI 同形状，只在 TikHub、DataXAPI 都没凑够时使用。' },
  { key: 'okdata_enabled', label: 'OKData · 启用', tag: 'none',
    options: [{ value: '1', label: '开启' }, { value: '0', label: '关闭' }],
    hint: '关闭后填了 Key 也不会调用。' },
  { key: 'media_provider', label: '播放量/评论用哪家', tag: 'none',
    options: [{ value: 'dataxapi', label: 'DataXAPI' }, { value: 'okdata', label: 'OKData' }],
    hint: '两家接口同形状；单价都是 $0.002/次，切换只影响扣费账户。' },
  { key: 'dataxapi_api_key', label: 'DataXAPI · API Key（评论/播放量）', tag: 'secret',
    hint: 'dx_ 开头。用于获取评论明细和真实播放量。' },
  { key: 'dataxapi_enabled', label: 'DataXAPI · 启用', tag: 'none',
    options: [{ value: '1', label: '开启' }, { value: '0', label: '关闭' }],
    hint: '关闭后评论与播放量只走 TikHub / 浏览器。' },
  { key: 'tikhub_price_per_call', label: 'TikHub · 单次价格（元）', tag: 'none',
    hint: '默认 0.0072（$0.001 × 7.2）。按你实际档位改，对比才准。' },
  { key: 'data_price_per_1k_calls', label: '数据接口 · 单价（元 / 千次调用）', tag: 'none',
    hint: '用来估算数据接口花费；不知道就留 0，只统计次数不算钱。' },
  { key: 'ai_price_per_1k_tokens', label: 'AI 接口 · 单价（元 / 千 token）', tag: 'none',
    hint: '用来自定义模型的花费估算；本地 Codex 不产生 token 账单，留 0 即可。' },
  { key: 'relay_cache_ttl_hours', label: '数据接口 · 缓存有效期（小时）', tag: 'none',
    hint: '同一条视频在有效期内只查一次，避免重复计费。默认 168（7 天）。' },
  { key: 'relay_breaker_fails', label: '数据接口 · 熔断失败次数', tag: 'none',
    hint: '连续失败达到这个次数就暂停调用，默认 5 次。' },
  { key: 'relay_breaker_seconds', label: '数据接口 · 熔断冷却秒数', tag: 'none',
    hint: '跳闸后停多久再放一次试探调用，默认 300 秒。' },
  { key: 'auto_comment_after_collect', label: '采集后自动补评论（后台）', tag: 'none',
    options: [{ value: '1', label: '开启：采集完自动排队补评论（推荐）' }, { value: '0', label: '关闭' }],
    hint: '采集任务一结束就返回，评论由一个独立的后台任务逐条补（每作品最多 20 条），'
      + '不占用采集时间，也不会把一次 100 条从 2 分钟拖到 9 分钟。' },
  { key: 'play_ratio_likes', label: '播放量估算系数（点赞倍数）', tag: 'none',
    hint: '抖音网页版不公开播放量，界面上的播放量＝点赞×该系数。默认 30（点赞率约 3%）；'
      + '拿自己账号在创作者后台的真实播放量除以点赞，就能校准出你品类的系数。' },
  { key: 'search_max_age_days', label: '采集时效上限（天）', tag: 'none',
    hint: '默认 180 天（6 个月）。所有搜索类采集只收这个窗口内的作品；'
      + '榜单另有更严规则：今日热点＝当天，话题/上升热点/视频热榜/高点赞/高涨粉＝近 7 天。' },
  { key: 'cdp_profile', label: '浏览器 profile 目录', tag: 'none',
    hint: '留空用项目内 data/browser-profile；登录态就存在这里，别删。' },
  { sec: '出口地址池（换 IP 采集，降低风控）', adv: true, preset: 'pool' },
  { key: 'pool_enabled', label: '使用地址池', tag: 'none',
    options: [{ value: '0', label: '关闭：本机直连（默认）' },
              { value: '1', label: '开启：按地址轮换、可并发采集' }],
    hint: '开启后需要先在下面「地址池」里添加至少一个可用地址。地址全部冷却时会自动退回本机直连，'
      + '所以配错也不会把采集彻底卡死。' },
  { key: 'pool_strategy', label: '轮换策略', tag: 'none',
    options: [{ value: 'smart', label: 'smart：优先没被拦过、最久没用的地址' },
              { value: 'round_robin', label: 'round_robin：按列表顺序轮' },
              { value: 'random', label: 'random：随机' }],
    hint: '默认 smart。地址多、质量参差时用它最稳。' },
  { key: 'pool_concurrency', label: '并发分片数', tag: 'none',
    hint: '默认 2，可设 1–16。实际并发还会被「可用地址数」和本机内存压住（一台无头浏览器约 0.7G）。'
      + '冲 500 条这种量级时，调到「可用地址数的一半」通常最划算；同一个抖音账号同时从太多 IP 请求反而更像异常。' },
  { key: 'pool_gap_sec', label: '同一地址两次采集的间隔（秒）', tag: 'none',
    hint: '默认 6 秒，系统会在 0–2.5 秒之间加随机抖动，避免请求节奏过于机械。' },
  { key: 'pool_cool_sec', label: '被风控后的冷却基数（秒）', tag: 'none',
    hint: '默认 300。同一地址连续被拦会翻倍冷却，最长 1 小时。' },
  { key: 'pool_max_fails', label: '连续失败多少次下线', tag: 'none',
    hint: '默认 4 次。下线后在地址池列表里点「重置冷却」可以复活。' },
  { key: 'pool_block_media', label: '省流量：挡掉图片和视频', tag: 'none',
    options: [{ value: '1', label: '开启（推荐按流量计费的住宅/移动代理）' },
              { value: '0', label: '关闭（页面要完整加载时用）' }],
    hint: '采集作品数据靠接口 JSON，封面/视频只是展示用。按 GB 计费的代理开启后，一次搜索能省一大半流量。' },
  { sec: 'Codex CLI 配置（选择 Codex 时生效）', adv: true },
  { key: 'codex_bin', label: 'codex 命令路径', tag: 'auto',
    hint: '留空自动探测本机 codex；本机已检测到 codex-cli。只有探测失败才手填绝对路径。' },
  { key: 'codex_workdir', label: '工作目录', tag: 'none',
    hint: '留空用项目根目录；Codex 以 -C 在此目录运行，可读取分镜代表帧等本地文件。' },
  { key: 'codex_model', label: '模型（可选）', tag: 'none',
    hint: '留空用 Codex 默认模型；填了会以 -m 覆盖。' },
  { key: 'codex_timeout', label: '单次执行超时（秒）', tag: 'none',
    hint: '默认 180。带图片的分镜理解会慢一些，可调到 300。' },
  { key: 'codex_sandbox', label: '沙箱策略', options: ['read-only', 'workspace-write'], tag: 'none',
    hint: '默认 read-only（只读分析）。需要让 Codex 写文件时才改成 workspace-write。' },
  { key: 'codex_extra_args', label: '额外参数（可选）', tag: 'optional',
    hint: '例如 -c web_search="live"；多个参数用空格分隔。' },
];
let cachedSettings = {};
function bindEngineCards() {
  $('#settingsGrid').querySelectorAll('[data-engine]').forEach(c => c.onclick = () => {
    $('#settingsGrid').querySelectorAll('[data-engine]').forEach(x => x.classList.remove('on'));
    c.classList.add('on');
    const hidden = $('#settingsGrid [name="executor_mode"]');
    if (hidden) hidden.value = c.dataset.engine;
    toast('已选择 ' + ((ENGINE_CARDS.find(e => e.key === c.dataset.engine) || {}).name)
      + '，点「保存设置」生效');
  });
}
async function openSettings() {
  if (!workspaceIdentityReady || !SYSTEM_SETTINGS.contract) return;
  location.hash = '#system-settings-section/models';
}
function closeSettings() { $('#modal').classList.remove('on'); $('#modalMask').classList.remove('on'); }
async function saveSettings() {
  const out = {};
  $('#settingsGrid').querySelectorAll('input,select').forEach(i => {
    if (i.value !== cachedSettings[i.name]) out[i.name] = i.value;
  });
  const saved = await post('/api/settings', { settings: out });
  if (saved.error) {
    $('#settingsMsg').textContent = saved.error === 'INVALID_VIDEO_IMPORT_URL'
      ? '视频导入地址需要使用 HTTPS，本地测试可用 HTTP。' : '设置保存失败，请重试。';
    return;
  }
  const b = await api('/api/bootstrap');
  S.llm = b.llm; S.state = b.state;
  closeSettings(); toast('连接设置已保存'); renderCards(); loadRuntimeStatus();
}

/* ---- 出口地址池 ---- */
const POOL_STATE_TEXT = { ready: '可用', cooling: '冷却中', dead: '已下线', disabled: '已停用' };
async function renderAddressPool() {
  const list = $('#poolList'), msg = $('#poolMsg');
  if (!list) return;
  try {
    const r = await api('/api/address-pool');
    const cfg = (r.stats || {}).config || {};
    const counts = (r.stats || {}).counts || {};
    msg.textContent = `${r.summary || '地址池未启用'}`
      + `${cfg.enabled ? '' : ' · 想用就先在「高级」把「使用地址池」设为开启'}`;
    const toggle = $('#btnPoolToggle');
    if (toggle) {
      toggle.textContent = cfg.enabled ? '停用地址池（改回本机直连）' : '启用地址池';
      toggle.classList.toggle('primary-btn', !cfg.enabled && r.addresses.length > 0);
    }
    if (!r.addresses.length) {
      list.innerHTML = '<div class="empty">还没有地址。上面粘贴代理 → 添加地址 → 检测全部。</div>';
      return;
    }
    list.innerHTML = r.addresses.map(a => {
      const state = POOL_STATE_TEXT[a.state] || a.state;
      const extra = a.state === 'cooling' && a.cooling_seconds
        ? `（还有 ${Math.ceil(a.cooling_seconds / 60)} 分钟）` : '';
      const rate = a.success_rate === null ? '—' : Math.round(a.success_rate * 100) + '%';
      return `<div class="pool-row ${a.enabled ? '' : 'off'}">
        <div class="pool-main">
          <b>${esc(a.label)}</b>
          <span class="pool-badge ${a.state}">${esc(state)}${esc(extra)}</span>
          ${a.exit_ip ? `<span class="muted">出口 ${esc(a.exit_ip)}</span>` : ''}
          ${a.latency_ms ? `<span class="muted">${a.latency_ms}ms</span>` : ''}
        </div>
        <div class="muted pool-meta">成功 ${a.ok_count} · 失败 ${a.fail_count} · 风控 ${a.risk_hits} · 成功率 ${rate}`
          + `${a.last_used_at ? ' · 最近使用 ' + esc(a.last_used_at.slice(5, 16).replace('T', ' ')) : ''}`
          + `${a.last_error ? ' · ' + esc(a.last_error) : ''}</div>
        <div class="pool-btns">
          <button class="ghost-btn" data-poolcheck="${a.id}">检测</button>
          <button class="ghost-btn" data-poolenable="${a.id}" data-on="${a.enabled ? '0' : '1'}">${a.enabled ? '停用' : '启用'}</button>
          <button class="ghost-btn" data-pooldel="${a.id}">删除</button>
        </div></div>`;
    }).join('');
  } catch (e) {
    msg.textContent = '地址池读取失败：' + e.message;
  }
}
async function poolAct(path, payload) {
  const r = await post(path, payload).catch(e => ({ ok: false, error: e.message }));
  await renderAddressPool();
  return r;
}
function bindAddressPool() {
  const add = $('#btnPoolAdd');
  if (!add) return;
  add.onclick = async () => {
    const text = ($('#poolInput').value || '').trim();
    if (!text) { toast('先把代理地址粘进来'); return; }
    $('#poolMsg').textContent = '正在添加…';
    const r = await poolAct('/api/address-pool/add', { text });
    const parts = [`新增 ${r.added_count || 0} 个`];
    if ((r.skipped || []).length) parts.push(`重复跳过 ${r.skipped.length} 个`);
    if ((r.errors || []).length) parts.push(`格式错误 ${r.errors.length} 行`);
    $('#poolMsg').textContent = parts.join('，')
      + (r.errors || []).slice(0, 3).map(x => `\n第 ${x.line} 行：${x.error}`).join('');
    if (r.added_count) $('#poolInput').value = '';
    toast(r.added_count ? `已添加 ${r.added_count} 个地址` : '没有新增地址');
  };
  $('#btnPoolCheck').onclick = async () => {
    let ids = [];
    try {
      ids = ((await api('/api/address-pool')).addresses || []).map(a => a.id);
    } catch (e) { /* 读不到就按整批检测 */ }
    if (!ids.length) { $('#poolMsg').textContent = '没有可检测的地址'; return; }
    // 地址可能上百个：按 30 个一批，边测边报进度，别让用户对着「检测中」干等一两分钟
    let done = 0, ok = 0;
    const bad = [];
    for (let i = 0; i < ids.length; i += 30) {
      $('#poolMsg').textContent = `正在检测 ${done}/${ids.length}…`;
      const r = await post('/api/address-pool/check', { ids: ids.slice(i, i + 30) })
        .catch(() => ({ checked: 0, results: [] }));
      done += r.checked || 0;
      (r.results || []).forEach(x => { if (x.ok) ok += 1; else bad.push(x); });
    }
    // 先刷新列表，再把结果写回提示条：renderAddressPool 会重置提示文案，顺序反了就成了「什么都没说」
    await renderAddressPool();
    $('#poolMsg').textContent = `检测完成：${ok}/${done} 个可用`
      + (bad.length ? '；失败：' + bad.slice(0, 3).map(x => x.label).join('、')
        + (bad.length > 3 ? ` 等 ${bad.length} 个` : '') : '');
  };
  $('#btnPoolReset').onclick = async () => {
    await poolAct('/api/address-pool/reset', { ids: [] });
    toast('已重置冷却');
  };
  $('#btnPoolRefresh').onclick = () => renderAddressPool();
  const toggle = $('#btnPoolToggle');
  if (toggle) toggle.onclick = async () => {
    // 就地开关，省得在「高级」里翻上翻下找「使用地址池」那一项
    const current = (await api('/api/address-pool')).stats.config.enabled;
    await post('/api/settings', { settings: { pool_enabled: current ? '0' : '1' } });
    const now = (await api('/api/address-pool')).stats.config.enabled;
    await renderAddressPool();
    toast(now ? '地址池已启用：采集会按地址轮换' : '地址池已关闭：回到本机直连');
  };
  const list = $('#poolList');
  if (list) list.onclick = async ev => {
    const btn = ev.target.closest('button');
    if (!btn) return;
    if (btn.dataset.poolcheck) {
      btn.disabled = true;
      const id = Number(btn.dataset.poolcheck);
      const r = await post('/api/address-pool/check', { ids: [id] }).catch(() => null);
      btn.disabled = false;
      const one = r && (r.results || [])[0];
      toast(one ? (one.ok ? `可用 · ${one.latency_ms}ms${one.exit_ip ? ' · 出口 ' + one.exit_ip : ''}`
        : '检测失败：' + (one.error || '')) : '检测失败');
      renderAddressPool();
    } else if (btn.dataset.poolenable) {
      const on = btn.dataset.on === '1';
      await poolAct('/api/address-pool/enable', { ids: [Number(btn.dataset.poolenable)], enabled: on });
      toast(on ? '已启用这个地址' : '已停用这个地址');
    } else if (btn.dataset.pooldel) {
      if (!window.confirm('删除这个地址？')) return;
      await poolAct('/api/address-pool/delete', { ids: [Number(btn.dataset.pooldel)] });
      toast('已删除');
    }
  };
}

/* ---- runtime status bar / theme ---- */
function setTheme(t) {
  document.body.classList.toggle('dark', t === 'dark');
  $('#themeToggle').querySelectorAll('button').forEach(b => {
    const selected = b.dataset.theme === t;
    b.classList.toggle('on', selected);
    b.setAttribute('aria-pressed', String(selected));
  });
  try { localStorage.setItem('lct_theme', t); } catch (e) {}
}
async function loadRuntimeStatus() {
  try {
    const [cs, ex] = await Promise.all([
      api('/api/collector/status'), api('/api/executor/status')]);
    S.executor = ex;
    updateCollectorSettings({collector_mode: cs.mode, collector_endpoint: cs.collector_endpoint_configured,
      cdp_search_blocked_until: cs.search_blocked_until});
    const ok = cs.browser_found && cs.node_available;
    const el = $('#rtData');
    const collector = cs.mode === 'off' ? '采集已关闭'
      : cs.mode === 'cdp' ? (ok ? '浏览器可用，采集待验证' : '浏览器采集待配置') : '数据源待验证';
    const asr = ({local: '本地转写可用', remote: '转写接口待验证', aliyun: '阿里云转写已配置'})[cs.asr] || '转写待配置';
    el.textContent = `● ${collector} · ${asr}`;
    el.className = 'runtime-item ' + (ok && cs.mode !== 'off' ? 'ok' : 'warn');
    el.title = `浏览器 ${cs.browser_found ? '已找到' : '未找到'} · Node ${cs.node_available ? '可用' : '不可用'} · 采集模式 ${cs.mode}`;

    const engines = ex.engines || [];
    const codexOk = (engines.find(e => e.key === 'codex') || {}).available;
    const llmDetail = (engines.find(e => e.key === 'llm') || {}).detail || '';
    const prefix = $('#rtEnginePrefix'), chip = $('#engineChip');
    if (ex.mode === 'auto') {
      // 自动：说清楚这一轮实际是谁在跑，别让人以为 Codex 还活着
      prefix.textContent = '自动 · ';
      if (ex.effective === 'codex') chip.textContent = '本轮 Codex 优先';
      else if (ex.effective === 'llm') chip.textContent = '本轮走自定义模型';
      else chip.textContent = ex.codex?.blocked ? 'Codex 不可用 · 本轮走本地规则' : '本轮走本地规则';
      chip.title = ex.codex?.blocked_hint || (ex.llm?.configured ? '' : '自定义模型还没配 API Key');
      chip.className = 'runtime-item ' + (ex.effective === 'local' ? 'warn' : 'ok');
    } else if (ex.mode === 'codex') {
      prefix.textContent = 'Codex · ';
      chip.textContent = codexOk ? '自动执行已就绪' : '未就绪（检查登录）';
      chip.title = ex.codex?.blocked_hint || '';
    } else if (ex.mode === 'llm') {
      prefix.textContent = '自定义模型 · ';
      chip.textContent = ex.llm?.configured ? '已接入 ' + llmDetail : '未配置 API Key';
    } else {
      prefix.textContent = '本地执行引擎 · ';
      chip.textContent = '自动执行已就绪';
    }
  } catch (e) { /* status bar is decorative, never block the UI */ }
}

/* Delegated handlers: registered immediately, so they survive an init() failure. */
document.addEventListener('click', async e => {
  if (!e.target || !e.target.closest) return;
  const copyVariant = e.target.closest('[data-copy-variant]');
  if (copyVariant) {
    const text = copyVariant.closest('details').querySelector('pre').textContent;
    try { await navigator.clipboard.writeText(text); toast('已复制口播'); }
    catch { toast('复制失败，可选中文案手动复制'); }
    return;
  }
  const el = e.target.closest([
    '#sideSettings', '#btnSettings', '#modalClose', '#modalMask', '#drawerClose', '#drawerMask',
    '#contentClose', '#contentMask', '#cmCloseBtn', '#btnBackLibrary', '#btnOpenFolder', '#btnBatchRefill',
    '#btnStartAI', '#btnBackOverview', '#cmRefill', '#cmCopy',
    '#btnFetchComments', '#cmSaveTopic', '#cmWriteTopic',
    '#btnDeleteSelected', '#btnCancelLibraryDelete', '#btnClearAccount',
    '#btnCleanupLibrary', '#imgClose', '#imgMask', '#btnBatchAi',
    '#btnBackSource', '#btnDeleteBatch', '#btnExportBatchXlsx', '#btnZoomOverview',
    '#btnRefreshPreview', '#btnOpenContentFolder',
    '[data-theme]', '[data-bsub]', '[data-cmact]', '[data-libtab]', '[data-hotcta]',
    '[data-ssub]', '[data-open-post]', '[data-gobatch]', '[data-notice-login]', '[data-notice-open]', '[data-write-topic]', '[data-open-topic]',
  ].join(','));
  if (!el) return;
  const id = el.id;
  if (el.hasAttribute('data-notice-open')) {
    e.preventDefault();
    const url = el.getAttribute('data-notice-open');
    post('/api/collector/open-url', { url }).then(r =>
      toast(r.ok ? '已打开搜索页，完成验证后回来重试' : '打开失败：' + (r.error || '')));
    return;
  }
  if (el.hasAttribute('data-notice-login')) {
    e.preventDefault();
    post('/api/collector/login', {}).then(r => {
      toast(r.ok ? '浏览器已打开，请扫码登录抖音后重试' : '打开失败：' + (r.error || ''));
    });
    return;
  }
  if (id === 'sideSettings' || id === 'btnSettings') {
    e.preventDefault(); e.stopPropagation(); openSettings(); return;
  }
  if (id === 'modalClose' || id === 'modalMask') { closeSettings(); return; }
  if (id === 'drawerClose' || id === 'drawerMask') { closeDrawer(); return; }
  if (id === 'contentClose' || id === 'contentMask' || id === 'cmCloseBtn') { closeContent(); return; }
  if (id === 'imgClose' || id === 'imgMask') { closeImg(); return; }
  if (id === 'btnCancelLibraryDelete') {
    if (!LIB.deleting) {
      setLibraryDeleteMode(false);
      $('#btnDeleteSelected').focus();
    }
    return;
  }
  if (id === 'btnDeleteSelected') {
    if (!LIB.choosingDelete) { setLibraryDeleteMode(true); return; }
    if (LIB.deleting) return;
    const selected = new Set(LIB.picked);
    const taskIds = [...LIB.pickedRuns];
    for (const run of LIB.hotRuns) {
      if (run._batchId && LIB.pickedRuns.has(run.id)) selected.add(run._batchId);
    }
    if (!selected.size && !taskIds.length) return;
    LIB.deleting = true;
    renderLibSections();
    try {
      const r = await post('/api/library/delete', { batch_ids: [...selected], task_ids: taskIds });
      if (!r.ok) throw new Error(r.error || '删除失败');
      setLibraryDeleteMode(false);
      toast(`已删除 ${r.batches || 0} 个批次 / ${r.tasks || 0} 条榜单任务`);
      await loadLibrary();
    } catch (error) {
      toast('删除失败：' + error.message);
    } finally {
      LIB.deleting = false;
      renderLibSections();
      if (location.hash === '#library-section' && !el.disabled) el.focus();
    }
    return;
  }
  if (id === 'btnClearAccount') {
    const a = (LIB.data && LIB.data.account) || {};
    const name = a.nickname || '当前账号';
    if (!window.confirm(`清空「${name}」的全部素材？\n\n作品、评论、分镜和批次都会删除；账号绑定和运营资料保留。\n此操作不可恢复。`)) return;
    el.disabled = true; el.textContent = '清空中…';
    post('/api/library/clear', {}).then(r => {
      if (!r.ok) throw Error(r.error || '清空未完成');
      LIB.picked.clear();
      toast(`已清空 ${r.batches || 0} 个批次 / ${r.posts || 0} 条作品`);
      return loadLibrary();
    }).catch(e => toast('清空失败：' + e.message))
      .finally(() => { el.disabled = false; el.textContent = '清空当前账号数据'; });
    return;
  }
  if (id === 'btnCleanupLibrary') {
    if (!window.confirm('清理当前账号的空批次？')) return;
    el.disabled = true; el.textContent = '整理中…';
    post('/api/library/cleanup', { drop_empty: true })
      .then(r => {
        toast(r.message || '已整理');
        return loadLibrary();
      })
      .catch(e => toast('整理失败：' + e.message))
      .finally(() => { el.disabled = false; el.textContent = '整理内容库'; });
    return;
  }
  if (id === 'btnBackLibrary') { backLibrary(); return; }
  if (id === 'btnOpenFolder') { openDataFolder(BAT.isShot ? 'frames' : ''); return; }
  if (id === 'btnBatchAi') { setBatchSub('ai'); return; }
  if (id === 'btnBackOverview') { setBatchSub('overview'); return; }
  if (id === 'btnStartAI') { startAI(); return; }
  if (el.dataset.theme) { setTheme(el.dataset.theme); return; }
  if (el.dataset.libtab) {
    const target = '#library-section' + (el.dataset.libtab === 'batch' ? '' : '/' + el.dataset.libtab);
    if (location.hash === target) {
      // 已经停在内容库：再点一次「素材批次」也回到「全部」
      if (el.dataset.libtab === 'batch') { resetLibScopeToAll(); renderLibSections(); }
      return;
    }
    location.hash = target;
    return;
  }
  if (el.dataset.hotcta) { openTask(el.dataset.hotcta); return; }
  if (el.dataset.ssub) { setShotSub(el.dataset.ssub); return; }
  if (el.dataset.gobatch) {
    const bid = Number(el.dataset.gobatch);
    closeDrawer();
    location.hash = '#library-section';
    setTimeout(() => openBatch(bid), 160);
    return;
  }
  if (id === 'btnRefreshPreview') { loadLibrary().then(() => toast('预览已刷新')); return; }
  if (id === 'btnOpenContentFolder') { openDataFolder(); return; }
  if (id === 'btnBackSource') {
    if (BAT.isShot) {
      const url = BAT.data?.batch?.source_url || '';
      if (/^https:\/\/(?:www\.|v\.)douyin\.com\//i.test(url)) {
        window.open(url, '_blank', 'noopener,noreferrer');
        return;
      }
      openTask('shot_analysis');
    } else location.hash = '#create-section';
    return;
  }
  if (id === 'btnZoomOverview') {
    document.body.classList.toggle('zoom');
    toast(document.body.classList.contains('zoom') ? '已放大概览（再点一次还原）' : '已还原侧栏');
    return;
  }
  if (id === 'btnExportBatchXlsx') {
    if (BAT.id) { window.location.href = '/api/batches/' + BAT.id + '/export.xlsx'; toast('正在导出 XLSX'); }
    return;
  }
  if (id === 'btnDeleteBatch') {
    if (!BAT.id) return;
    if (!window.confirm('确定删除这个批次及其中的作品样本？此操作不可撤销。')) return;
    api('/api/batches/' + BAT.id, { method: 'DELETE' }).then(r => {
      if (!r.ok) throw Error(r.error || '删除未完成');
      toast('批次已删除'); backLibrary(); loadLibrary();
    }).catch(e => toast('删除失败：' + e.message));
    return;
  }
  if (el.dataset.scriptArchive) { openArchivedScript(Number(el.dataset.scriptArchive)); return; }
  if (el.dataset.openTopic) {
    if (el.closest('#compactModal')) closeCompactRead();
    openTopicDetail(Number(el.dataset.openTopic));
    return;
  }
  if (el.dataset.writeTopic) {
    writeByTopic(el.dataset.writeTopic, el.dataset.topicTitle);
    return;
  }
  if (id === 'btnBatchRefill' && !BAT.isShot) {
    const bid = BAT.id;
    const missing = BAT.posts.filter(row => row.content_type !== 'image' && !hasUsableBatchTranscript(row)).length;
    if (!bid || !missing || el.disabled) return;
    el.disabled = true;
    try {
      const result = await post('/api/tasks/enqueue', {
        key: 'batch_media', owner_id: BAT.data?.owner_id,
        params: {batch_id: bid, transcribe_limit: missing},
      });
      if (!result.ok) return toast(result.error || '口播任务提交失败');
      if (BAT.id === bid) showSubmittedTask(result.run_id);
    } catch {
      toast('口播任务提交失败，请重试');
    } finally {
      el.disabled = false;
    }
    return;
  }
  if (id === 'btnBatchRefill' || (id === 'cmRefill' && $('#contentModal').classList.contains('shot-detail'))) {
    TASK_PREFILL = { key: 'refill_transcript', vals: { shot_batch_id: BAT.isShot ? BAT.id : '' } };
    closeContent();
    openTask('refill_transcript');
    return;
  }
  if (id === 'cmRefill') {
    const p0 = BAT.detail?.post || {};
    TASK_PREFILL = { key: 'refill_transcript', vals: { url: p0.url || '', path: p0.video_path || '' } };
    closeContent(); openTask('refill_transcript');
    return;
  }
  if (id === 'cmSaveTopic' || id === 'cmWriteTopic') {
    const pid = BAT.detail?.post.id;
    if (!pid) return;
    el.disabled = true;
    try {
      const r = await post('/api/posts/' + pid + '/topic', {save_to_library: id === 'cmSaveTopic'});
      if (!r.ok) return toast(r.error || '选题保存失败');
      if (id === 'cmSaveTopic') return toast('选题已保存，保留原作品引用');
      closeContent();
      writeByTopic(r.id, r.title);
    } catch { toast('选题保存失败，请重试'); }
    finally { el.disabled = false; }
    return;
  }
  if (id === 'btnFetchComments') {
    const pid = Number(el.dataset.post || 0);
    if (pid) loadContentComments(pid, true);
    return;
  }
  if (el.dataset.openPost) {
    closeInsightModal();
    if (el.closest('#compactModal')) closeCompactRead();
    openContent(Number(el.dataset.openPost), {reportId: Number(el.dataset.copyReportId) || 0})
      .catch(() => toast('作品详情读取失败'));
    return;
  }

  if (id === 'cmCopy') {
    if ($('#contentModal').classList.contains('shot-detail')) {
      navigator.clipboard.writeText($('#cmBody').innerText).then(() => toast('已复制当前镜头内容'));
      return;
    }
    const t = (BAT.detail && (BAT.detail.transcript || BAT.detail.post.title)) || '';
    const done = () => toast('已复制全文');
    const fallback = () => {
      const ta = document.createElement('textarea');
      ta.value = t; ta.style.position = 'fixed'; ta.style.opacity = '0';
      document.body.appendChild(ta); ta.select();
      try { document.execCommand('copy'); done(); } catch (err) { toast('复制失败，请手动选中文本'); }
      ta.remove();
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(t).then(done, fallback);
    } else fallback();
    return;
  }
  if (el.dataset.bsub) { setBatchSub(el.dataset.bsub); return; }
  if (el.dataset.cmact) {
    const key = el.dataset.cmact;
    if (key === 'music_analysis') {
      el.disabled = true;
      try {
        const result = await post('/api/tasks/enqueue', {key, params:{post_id:BAT.detail?.post.id}});
        if (!result.ok) return toast('提交音乐分析失败');
        closeContent();
        showSubmittedTask(result.run_id);
      } catch { toast('提交音乐分析失败'); }
      finally { el.disabled = false; }
      return;
    }
    const p = BAT.detail?.post || {};
    if (key === 'copy_analysis') {
      if (!p.id) return toast('未找到来源作品');
      closeContent();
      openTask(key, Number(p.id));
      return;
    }
    if (key === 'shot_material') {
      TASK_PREFILL = { key: 'shot_analysis', vals: {
        mode: '直接贴视频链接', url: p.url || '', video_path: p.video_path || '',
        transcript: p.transcript || '',
      } };
      closeContent(); openTask('shot_analysis');
      return;
    }
    TASK_PREFILL = {
      key,
      vals: { text: key === 'copy_rewrite' ? BAT.detail?.transcript || '' : contentText(p), post_id: p.id || '' }
    };
    closeContent(); openTask(key);
    return;
  }
});

/* ---------- init ---------- */
async function init() {
  if (typeof ensureHostSession === 'function') {
    const session = await ensureHostSession();
    if (session === null) return;          // 登录页已显示，等用户登录后再刷新
  }
  const identity = await api('/api/workspace/v1/identity', {signal: AbortSignal.timeout(8000)});
  if (!identity?.ok) throw Error('无法读取工作台身份，请重新加载。');
  hostWorkspaceIdentity = identity?.mode === 'host';
  $('#modal').hidden = true;
  $('#modalMask').hidden = true;
  if (hostWorkspaceIdentity || (identity?.mode === 'local-test' && identity?.full_workbench)) {
    try { await initSystemSettings(identity); } catch {}
  }
  if (hostWorkspaceIdentity && !identity.full_workbench) {
    // 宿主模式只提供首页读取和已接入的系统设置，其余工作流由宿主页面承载。
    hostWorkspaceShell = true;
    $('#compactClose').onclick = closeCompactRead;
    $('#compactMask').onclick = closeCompactRead;
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && $('#compactModal').classList.contains('on')) closeCompactRead();
    });
    $('#sideNav').querySelectorAll('[data-sec]:not([data-sec="home"]):not([data-sec="system-settings"])')
      .forEach(item => { item.hidden = true; });
    $('.runtime-bar').hidden = true;
    setTheme('light');
    workspaceIdentityReady = true;
    initHome();
    route();
    return;
  }
  const b = await api('/api/bootstrap', {signal: AbortSignal.timeout(10000)});
  if (!b?.ok || !Array.isArray(b.specs) || !Array.isArray(b.tabs)) {
    throw Error('工作台配置读取失败，请重新加载。');
  }
  S.specs = b.specs; S.tabs = b.tabs; S.state = b.state; S.llm = b.llm;
  S.executor = b.executor || null;
  document.title = b.name;
  workspaceIdentityReady = true;
  try { setTheme(localStorage.getItem('lct_theme') || 'light'); } catch (e) { setTheme('light'); }
  callOptional('initHome');
  initResultBatchActions();
  callOptional('initScriptWorkbench');
  callOptional('initPositionChat');
  bindDashTabs();
  bindCopyVideoDrop();
  callOptional('renderTabs'); renderCards(); loadRuntimeStatus();
  renderCreateQuick();
  startLiveWatch();

  $('#searchInput').oninput = e => { S.q = e.target.value; renderCards(); };
  $('#btnRun').onclick = runTask;
  $('#btnSaveSettings').onclick = saveSettings;
  $('#btnTestLlm').onclick = async () => {
    $('#settingsMsg').textContent = '测试中…';
    const r = await post('/api/settings/test', {});
    $('#settingsMsg').textContent = r.ok ? '连接成功：' + r.detail : '连接失败：' + r.detail;
  };
  $('#btnTestCodex').onclick = async () => {
    $('#collectorMsg').textContent = '正在检测 Codex CLI（约 10–60 秒）…';
    try {
      const r = await post('/api/executor/test', { mode: 'codex' });
      $('#collectorMsg').textContent = r.ok
        ? `Codex 可用：${r.detail} · ${r.version}\n路径：${r.bin}`
        : `Codex 不可用：${r.detail}\n路径：${r.bin || '未找到'}。请先运行 codex login。`;
    } catch (e) { $('#collectorMsg').textContent = '检测失败：' + e.message; }
  };
  $('#btnCollectorStatus').onclick = async () => {
    const r = await api('/api/collector/status');
    const lg = r.login || {};
    const lgText = !lg.known ? `读取失败（${lg.reason || '未知'}），采集时会再次判定`
      : r.logged_in ? '已登录 ✅'
      : (lg.reason === 'NO_COOKIE_JAR' ? '未登录（还没打开过登录浏览器）'
        : lg.reason === 'SESSION_EXPIRED' ? '登录已过期'
        : '未登录 ❌（抖音搜索/作品列表需要登录）');
    $('#collectorMsg').textContent = `浏览器：${r.browser || '未找到'}\nNode：${r.node_available ? '可用' : '不可用'}`
      + `\n调试端口：${r.port}（${r.cdp_running ? '已运行' : '未运行'}）\n采集模式：${r.mode}`
      + `\n抖音登录态：${lgText}`
      + `\nProfile：${r.profile}`;
  };
  $('#btnLoginBrowser').onclick = async () => {
    $('#collectorMsg').textContent = '正在打开浏览器…';
    const r = await post('/api/collector/login', {});
    $('#collectorMsg').textContent = r.ok ? r.message : '失败：' + r.error;
  };
  $('#btnSelftest').onclick = async () => {
    $('#collectorMsg').textContent = '自检中：启动浏览器 → 拦截模拟 XHR → 归一化 → 入库…';
    const r = await post('/api/collector/cdp', { mode: 'selftest', limit: 5, timeout: 25, headless: true });
    $('#collectorMsg').textContent = r.ok
      ? `自检通过：捕获 ${r.captured_responses} 个响应 / 解析 ${r.rows} 条 / 入库 ${(r.ingest || {}).inserted_posts || 0} 条`
        + ` / 耗时 ${(r.elapsed_ms / 1000).toFixed(1)}s\n${r.note || ''}`
      : `自检失败：${r.error || ''}\n${r.stdout || ''}\n${r.stderr_tail || ''}`;
    toast(r.ok ? '采集链路自检完成' : '自检失败');
  };
  // 运营资料
  const setPTab = v => {
    PROF.tab = v;
    $('#profileTabs').querySelectorAll('[data-ptab]').forEach(b =>
      b.classList.toggle('on', b.dataset.ptab === v));
    $('#paneBind').style.display = v === 'bind' ? '' : 'none';
    $('#panePosition').style.display = v === 'position' ? '' : 'none';
    $('#paneBiz').style.display = v === 'biz' ? '' : 'none';
    $('#profileScroll').scrollTop = 0;
    if (v === 'position') void loadPositionTags(PROF.owner);
  };
  $('#profileTabs').querySelectorAll('[data-ptab]').forEach(b =>
    b.onclick = () => setPTab(b.dataset.ptab));
  $('#profileSelect').onchange = e => {
    PROF.cur = PROF.rows.find(x => String(x.id) === e.target.value) || null;
    PROF.step = 0; renderProfile();
  };
  $('#btnNewProfile').onclick = () => {
    PROF.cur = { id: 0, name: '', homepage: '', has_cookie: false, answers: {}, draft: {} };
    PROF.step = 0; renderProfile(); setPTab('bind');
    $('#profileBasicsDetails').open = true;
    $('#pfName').focus();
    toast('填好名称与主页链接后点保存');
  };
  $('#btnSaveProfile').onclick = async () => {
    const saved = await saveProfile(false);
    const p = PROF.cur;
    if (saved.ok && p?.homepage && !liveAccount()) {
      toast('资料已保存，正在从抖音同步账号数据…');
      await syncAccount(false);
    }
  };
  $('#btnSyncAccount').onclick = event => {
    if (PROF.owner > 0) void syncAccount(false);
    else void connectAndSyncDouyin(event.currentTarget);
  };
  $('#btnSaveBiz').onclick = async () => {
    const a = collectAnswers();
    const prev = (PROF.cur && PROF.cur.answers) || {};
    Object.keys(prev).forEach(k => { if (!(k in a)) a[k] = prev[k]; });
    a.has_product = $('#pfHasProduct').value;
    a.product = $('#pfProduct').value.trim();
    PROF.cur = { ...(PROF.cur || {}), answers: a };
    await saveProfile(false);
  };
  $('#btnDeleteProfile').onclick = async () => {
    if (!PROF.cur || !PROF.cur.id) return toast('还没有保存过的资料');
    if (!confirm('删除这份运营资料？抖音账号会保持登录。')) return;
    try {
      const result = await api('/api/profiles/' + PROF.cur.id, { method: 'DELETE' });
      if (!result.ok) return toast('运营资料删除失败，请重试。');
      PROF.cur = null;
      await loadAccounts();
      if ($('#sec-home').classList.contains('active')) void loadHome(0);
      toast('已删除运营资料');
    } catch {
      toast('运营资料删除失败，请重试。');
    }
  };
  const stashStep = () => {
    const a = collectAnswers();
    PROF.cur = PROF.cur || { id: 0, answers: {}, draft: {} };
    PROF.cur.answers = { ...(PROF.cur.answers || {}), ...a };
  };
  $('#positionManualSave').onclick = async event => {
    const button = event.currentTarget;
    button.disabled = true;
    try { await saveProfile(false); }
    catch { toast('资料保存失败，请重试'); }
    finally { button.disabled = false; }
  };
  $('#btnQaPrev').onclick = () => {
    stashStep();
    PROF.step = Math.max(0, PROF.step - 1); renderProfile();
  };
  $('#btnQaNext').onclick = () => {
    stashStep();
    PROF.step = Math.min(PROF.steps.length - 1, PROF.step + 1); renderProfile();
  };
  $('#btnMakeDraft').onclick = async () => {
    stashStep();
    const a = { ...((PROF.cur && PROF.cur.answers) || {}), ...collectAnswers() };
    const r = await post('/api/profiles/draft', { answers: a, name: $('#pfName').value.trim() });
    const d = (r && r.draft) || {};
    $('#draftFields').querySelectorAll('[data-dk]').forEach(t => {
      if (d[t.dataset.dk]) setDraftField(t, d[t.dataset.dk]);
    });
    if (PROF.cur) PROF.cur.answers = a;
    setPTab('position');
    $('#qaDetails').open = true;
    toast('草案已生成，核对后可保存');
  };
  $('#btnReloadProfile').onclick = async () => {
    await loadAccounts();
    const a = liveAccount();
    toast(a ? `已读取本机资料 · 账号数据 ${a.sync_age}同步` : '已重新读取本机资料');
  };
  $('#btnReviewAccount').onclick = () => openTask('self_review');


  if ($('#btnCompactRead')) $('#btnCompactRead').onclick = openCompactRead;
  if ($('#compactClose')) $('#compactClose').onclick = closeCompactRead;
  if ($('#compactMask')) $('#compactMask').onclick = closeCompactRead;
  $('#batchWorkSearch').oninput = applyBatchWorkFilters;
  $('#batchWorkType').onchange = applyBatchWorkFilters;
  $('#batchWorkStatus').onchange = applyBatchWorkFilters;
  if ($('#btnFilterBatch')) $('#btnFilterBatch').onclick = () => {
    setBatchSub('works');
    $('#batchWorkSearch').focus();
  };

  // 批次实时刷新：重新采集这个批次的关键词，更新入库数据而不是留一份死快照
  const refreshBtn = $('#btnRefreshBatch');
  if (refreshBtn) refreshBtn.onclick = async () => {
    if (!BAT.id) return;
    refreshBtn.disabled = true; refreshBtn.textContent = '刷新中…';
    try {
      const r = await post(`/api/batches/${BAT.id}/refresh`, {});
      if (r.ok) { toast(r.message || '已刷新'); await loadBatch(); }
      else toast(r.message || r.error || '刷新失败');
    } catch (e) { toast('刷新失败：' + e.message); }
    finally { refreshBtn.disabled = false; refreshBtn.textContent = '刷新数据'; }
  };

  // 按选题写文案弹窗

  // 分镜报告弹窗
  if ($('#shotReportClose')) $('#shotReportClose').onclick = closeShotReportModal;
  if ($('#shotReportMask')) $('#shotReportMask').onclick = closeShotReportModal;
  if ($('#shotReportCopy')) $('#shotReportCopy').onclick = () => {
    navigator.clipboard.writeText(SHOT.reportMd || '')
      .then(() => toast('已复制全文')).catch(() => toast('复制失败'));
  };
  if ($('#shotReportDownload')) $('#shotReportDownload').onclick = () =>
    downloadText('分镜分析报告.md', SHOT.reportMd || '');

  // 榜单解读
  const rerun = $('#btnRerunInsight');
  const batchInsightForm = $('#batchInsightForm');
  batchInsightForm.innerHTML = rankingAnalysisFields('batchInsight');
  batchInsightForm.onsubmit = event => { event.preventDefault(); rerun.click(); };
  batchInsightForm.addEventListener('focusin', () => {
    if (batchInsightForm.dataset.loaded) return;
    batchInsightForm.dataset.loaded = '1';
    loadRankingAnalysisOptions(batchInsightForm).catch(() => { delete batchInsightForm.dataset.loaded; });
  });
  if (rerun) rerun.onclick = async () => {
    const bid = BAT.id, hash = location.hash;
    if (!bid) return;
    rerun.disabled = true; rerun.textContent = '解读中…';
    try {
      const r = await post(`/api/batches/${bid}/insight`, rankingAnalysisParams($('#batchInsightForm')));
      if (BAT.id !== bid || location.hash !== hash) return;
      if (!r.ok || !r.data?.markdown) throw Error(r.message || r.error || '未生成完整报告');
      ++insightLoadSequence;
      INSIGHT.data = r.data;
      INSIGHT.pending = false;
      renderInsight();
      loadBatchReports(bid);
      openInsightModal(r.data);
    } catch (e) {
      if (BAT.id === bid && location.hash === hash) toast('解读失败：' + e.message);
    }
    finally { rerun.disabled = false; rerun.textContent = 'AI 解读这批榜单'; }
  };
  if ($('#btnReadInsight')) $('#btnReadInsight').onclick = () => openInsightModal();
  if ($('#insightClose')) $('#insightClose').onclick = closeInsightModal;
  if ($('#insightMask')) $('#insightMask').onclick = closeInsightModal;
  if ($('#insightCopy')) $('#insightCopy').onclick = () => {
    if (!INSIGHT.reading) return;
    navigator.clipboard.writeText(INSIGHT.reading.markdown || '')
      .then(() => toast('已复制全文')).catch(() => toast('复制失败'));
  };
  if ($('#insightDownload')) $('#insightDownload').onclick = () => {
    const doc = INSIGHT.reading;
    if (doc?.markdown) downloadMarkdown(doc.title || '榜单解读-' + (doc.batch_name || '批次'), doc.markdown);
  };
  $('#insightSendToVideo').onclick = event => sendInsightToVideo(event.currentTarget);
  $('#btnRefreshRuns').onclick = loadTaskRuns;
  const jobSearch = $('#jobSearch');
  if (jobSearch) {
    jobSearch.oninput = () => {
      JOB.query = jobSearch.value || '';
      const clear = $('#jobSearchClear');
      if (clear) clear.hidden = !JOB.query;
      if (JOB.main?.length) renderJobs();
    };
    $('#jobSearchClear').onclick = () => {
      jobSearch.value = '';
      JOB.query = '';
      $('#jobSearchClear').hidden = true;
      renderJobs();
      jobSearch.focus();
    };
  }
  route();
  $('#btnExportXlsx').onclick = async () => {
    const p = await api(homePostPath(2000)), rows = p.rows || [];
    const head = ['标题', '链接', '发布时间', '播放', '点赞', '评论', '收藏', '分享'];
    const csv = [head.join(',')].concat(rows.map(r => [r.title, r.url, r.publish_at, r.plays,
      r.likes, r.comments, r.collects, r.shares]
      .map(v => `"${String(v ?? '').replace(/"/g, '""')}"`).join(','))).join('\n');
    downloadText('账号作品明细.csv', '\ufeff' + csv);
    toast(`已导出 ${rows.length} 条`);
  };
  $('#btnExportCsv').onclick = async () => {
    const p = await api(homePostPath(2000));
    downloadText('账号作品明细.json', JSON.stringify(reportViewData(p.rows || []), null, 2));
    toast('已导出原始数据');
  };
  document.querySelectorAll('[data-open-task]').forEach(b => b.onclick = () => openTask(b.dataset.openTask));
  const addReview = async () => {
    const form = $('#reviewForm');
    const error = $('#reviewFormError');
    const button = $('#btnAddReview');
    const data = {};
    form.querySelectorAll('input').forEach(input => { data[input.name] = input.value.trim(); });
    if (!data.title) {
      error.textContent = '请填写作品标题，方便之后按作品回看。';
      error.hidden = false;
      const titleInput = form.querySelector('[name="title"]');
      titleInput.setAttribute('aria-invalid', 'true');
      titleInput.setAttribute('aria-describedby', 'reviewFormError');
      titleInput.focus();
      return;
    }
    form.querySelector('[name="title"]').removeAttribute('aria-invalid');
    const metrics = ['plays', 'likes', 'comments', 'collects', 'shares', 'follows'];
    if (metrics.some(key => data[key] && Number(data[key]) < 0)) {
      error.textContent = '数据不能是负数。';
      error.hidden = false;
      return;
    }
    error.hidden = true;
    button.disabled = true;
    button.textContent = '保存中…';
    try {
      await post('/api/reviews', data);
      form.querySelectorAll('input').forEach(input => { input.value = ''; });
      reviewFillToday(true);
      await loadReview();
      toast('已保存这条发布记录');
    } catch (e) {
      error.textContent = e.message || '保存失败，请稍后重试。';
      error.hidden = false;
    } finally {
      button.disabled = false;
      button.textContent = '保存记录';
    }
  };
  $('#btnAddReview').onclick = addReview;
  $('#btnReviewExample').onclick = fillReviewExample;
  $('#reviewForm').addEventListener('submit', event => { event.preventDefault(); void addReview(); });
  $('#reviewSearch').addEventListener('input', event => {
    REVIEW.query = event.target.value;
    renderReview();
  });
  $('#reviewTopicFilter').addEventListener('change', event => {
    REVIEW.topic = event.target.value;
    renderReview();
  });
  $('#btnToggleReviewImport').onclick = () => {
    const box = $('#reviewImportBox');
    box.open = true;
    box.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  };
  $('#reviewTable').addEventListener('click', async event => {
    const deleteButton = event.target.closest('[data-review-delete]');
    if (deleteButton) {
      if (!window.confirm('删除这条发布记录？删除后趋势和分组会重新计算。')) return;
      deleteButton.disabled = true;
      try {
        await api('/api/reviews/' + deleteButton.dataset.reviewDelete, { method: 'DELETE' });
        toast('已删除');
        await loadReview();
      } catch (e) {
        toast(e.message || '删除失败');
        deleteButton.disabled = false;
      }
      return;
    }
    if (event.target.closest('[data-review-focus]')) {
      reviewFillToday();
      $('#reviewForm [name="title"]').focus();
      return;
    }
    if (event.target.closest('[data-review-example]')) {
      fillReviewExample();
      return;
    }
    if (event.target.closest('[data-review-import]')) {
      const box = $('#reviewImportBox');
      box.open = true;
      box.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    }
  });
  $('#reviewCsvFile').addEventListener('change', async event => {
    const file = event.target.files && event.target.files[0];
    if (!file) return;
    $('#reviewCsv').value = await file.text();
    $('#reviewImportBox').open = true;
    toast('CSV 已读入，确认后点「导入 CSV」');
  });
  $('#btnImportReview').onclick = async () => {
    const text = $('#reviewCsv').value.trim();
    if (!text) return toast('请先粘贴 CSV 或选择文件');
    const button = $('#btnImportReview');
    button.disabled = true;
    button.textContent = '导入中…';
    try {
      const r = await post('/api/reviews/import', { text });
      $('#reviewCsv').value = '';
      $('#reviewCsvFile').value = '';
      await loadReview();
      toast('导入 ' + r.inserted + ' 条（' + r.format + '）');
    } catch (e) {
      toast(e.message || '导入失败');
    } finally {
      button.disabled = false;
      button.textContent = '导入 CSV';
    }
  };
  const reviewDate = $('#reviewForm [name="publish_date"]');
  if (reviewDate) {
    reviewDate.addEventListener('input', () => { reviewDate.dataset.autoDate = '0'; });
    reviewDate.addEventListener('change', () => { reviewDate.dataset.autoDate = '0'; });
  }
  window.setInterval(reviewKeepToday, 30000);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) reviewKeepToday();
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && LIB.choosingDelete && !LIB.deleting) {
      $('#btnCancelLibraryDelete').click();
      return;
    }
    if (e.key === 'Escape' && $('#compactModal').classList.contains('on') && !document.querySelector('dialog[open]')) {
      closeCompactRead();
      return;
    }
    if (e.key === 'Escape') { closeDrawer(); closeSettings(); closeContent(); closeImg(); closeShotReportModal(); closeInsightModal(); }
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter' && $('#drawer').classList.contains('on')) runTask();
  });
}
// 等页面尾部的 home.js / script-workbench.js / position-chat.js 都执行完再初始化，
// 否则冷启动时 initHome()/initPositionChat() 可能还没定义，整页会白屏“启动失败”。
function callOptional(name, ...args) {
  const fn = window[name];
  if (typeof fn === 'function') return fn(...args);
  console.warn('[boot] 可选模块未加载：' + name);
  return undefined;
}
function boot() {
  init().then(() => {
    try { sessionStorage.removeItem('lct-asset-retried'); } catch {}
  }).catch(e => {
    const box = document.createElement('div');
    box.style.cssText = 'padding:40px;font-family:sans-serif;line-height:1.7';
    const title = document.createElement('h2');
    title.textContent = '工作台启动失败';
    const detail = document.createElement('p');
    detail.textContent = e.name === 'TimeoutError'
      ? '工作台请求超时，请重新加载。' : reportSummary(e.message || String(e));
    const button = document.createElement('button');
    button.textContent = '重新加载';
    button.onclick = () => location.reload();
    box.append(title, detail, button);
    document.body.replaceChildren(box);
  });
}
