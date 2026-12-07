/* 创作首页、兴趣入口和集成状态 */
const HOME = { data: null, page: 0, request: 0, settingsSection: null, syncing: false, syncMessage: '', syncNeedsBrowser: false };
const WORKSPACE_API = '/api/workspace/v1';
const homeEmpty = text => '<p class="home-empty">' + esc(text) + '</p>';
const homeDialog = () => $('#homeDialog');

function externalWorkUrl(url) {
  return /^https?:\/\//i.test(url || '') ? url : '';
}

function homeWorkRow(item, canRemove = false) {
  const url = externalWorkUrl(item.url);
  const media = item.cover ? coverImg(item.cover, item.title, '', '', true, {width: 160}) : icon('film');
  const text = '<span class="home-row-media">' + media + '</span><span class="home-row-text"><b>' +
    esc(item.title) + '</b><small>' + esc([item.author, item.id ? fmtShort(item.likes) + ' 赞' : '原记录已移除'].filter(Boolean).join(' · ')) + '</small></span>';
  const open = item.id
    ? '<button type="button" class="home-row-main" data-home-work="' + Number(item.id) + '">' + text + '</button>'
    : (url ? '<a class="home-row-main" href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">' + text + '</a>'
      : '<div class="home-row-main">' + text + '</div>');
  return '<div class="home-row">' + open + (canRemove
    ? '<button class="ghost-btn" type="button" data-interest-remove="work" data-interest-key="' + esc(item.key) + '">取消收藏</button>' : '') + '</div>';
}

function homeCreatorRow(item, canRemove = false, extraAction = '') {
  return '<div class="home-row"><button class="home-row-main" type="button" data-home-creator="' + esc(item.key) +
    '"><span class="home-row-media is-avatar">' + (item.avatar ? coverImg(item.avatar, item.name, '', '', true, {width: 96}) : icon('user')) +
    '</span><span class="home-row-text"><b>' + esc(item.name) + '</b><small>' + (item.work_count || 0) + ' 条已入库作品</small></span></button>' +
    (canRemove ? '<button class="ghost-btn" type="button" data-interest-remove="creator" data-interest-key="' + esc(item.key) + '">取消关注</button>' : extraAction) + '</div>';
}

function renderHomeAccount(data) {
  const a = data.account, profile = data.profile || {};
  const name = a?.nickname || '绑定你的抖音账号';
  const meta = a ? [a.unique_id ? '抖音号 ' + a.unique_id : '', a.last_sync_at ? '同步于 ' + fmtTime(a.last_sync_at) : '待同步'].filter(Boolean).join(' · ')
    : '绑定后可在这里查看粉丝、获赞和作品表现。';
  $('#homeAccount').innerHTML = '<div class="home-profile-line"><span class="home-account-avatar">' +
    (a?.avatar ? coverImg(a.avatar, name, '', '', true, {width: 96}) : icon('user')) + '</span><div class="home-account-info">' +
    '<p class="home-account-label">当前抖音账号</p><h3>' + esc(name) +
    '<span class="home-sync-error" id="homeSyncBadge" hidden></span>' +
    '</h3><p>' + esc(meta) + '</p>' +
    (a ? '<div class="home-profile-context">' +
      (profile.position ? '<span title="' + esc(profile.position) + '">' + esc(profile.position) + '</span>' : '<span>待填写账号定位</span>') +
      (profile.audience ? '<span title="' + esc(profile.audience) + '">' + esc(profile.audience) + '</span>' : '') +
      (profile.preferences || []).slice(0, 3).map(item => '<span title="' + esc(item.sources.join('、')) + '">' +
        esc(item.topic) + '</span>').join('') + '</div>' : '') +
    '</div></div><div class="home-account-controls"><div class="home-actions home-account-actions">' +
    (a?.homepage ? '<button class="ghost-btn" type="button" id="homeSyncAccount"' +
      (HOME.syncing ? ' disabled aria-busy="true">同步中…' : '>同步账号') + '</button>' : '') +
    '<button class="' + (a ? 'ghost-btn' : 'primary-btn') + '" type="button" data-home-account-settings>' +
    (a ? '账号与运营资料' : '绑定账号') + '</button>' +
    '</div><div class="home-sync-feedback"><p class="home-sync-message" id="homeSyncMessage" role="status"></p>' +
    (a?.homepage ? '<button type="button" class="home-link" id="homeSyncOpen" hidden>打开已绑定主页</button>' : '') + '</div></div>';
  renderHomeSyncFeedback();
}

const HOME_TRENDS = { followers: '粉丝', total_likes: '主页获赞', aweme_count: '主页作品' };

function homeTrend(owner) {
  try {
    const key = localStorage.getItem('lct_home_trend_' + owner);
    if (Object.hasOwn(HOME_TRENDS, key)) return key;
  } catch {}
  return 'followers';
}

function renderHomeMetrics(account) {
  const metrics = [
    ['粉丝', 'followers'], ['主页获赞', 'total_likes'], ['主页作品', 'aweme_count'],
    ['近 30 天已同步发布', 'works_30d'], ['作品平均赞', 'avg_likes'],
  ];
  $('#homeMetrics').innerHTML = account ? metrics.map(([label, key]) => {
    const value = account[key];
    const delta = account.delta?.[key];
    const hasData = value != null && (key === 'works_30d' || key === 'avg_likes' || !!account.last_sync_at || value > 0);
    return '<div><span>' + label + '</span><strong' + (hasData ? ' title="' + esc(Number(value).toLocaleString('zh-CN')) + '"' : '') +
      '>' + (hasData ? esc(fmtShort(value)) : '—') + '</strong>' +
      (delta ? '<small class="home-metric-delta" data-direction="' + (delta > 0 ? 'up' : 'down') +
        '" title="较上次同步">' + (delta > 0 ? '+' : '') + esc(fmtShort(delta)) + ' 较上次</small>' : '') + '</div>';
  }).join('') : '';
  $('#homeMetrics').hidden = !account;
}

function renderHomeAnalytics(data) {
  const a = data.account;
  const series = a?.series?.slice(-12) || [];
  const field = homeTrend(data.owner_id), label = HOME_TRENDS[field];
  const first = series[0]?.[field], last = series.at(-1)?.[field];
  const high = Math.max(1, ...series.map(point => point[field]));
  const trendControl = a ? '<select class="home-trend-select" id="homeTrend" aria-label="趋势指标">' +
    Object.entries(HOME_TRENDS).map(([key, name]) => '<option value="' + key + '"' +
      (key === field ? ' selected' : '') + '>' + name + '趋势</option>').join('') + '</select>' : '<h3>粉丝趋势</h3>';
  const delta = last - first;
  const chart = series.length > 1 ? '<div class="home-chart" role="img" aria-label="' +
    esc('最近 ' + series.length + ' 次同步，' + label + '从 ' + fmtShort(first) + ' 变为 ' + fmtShort(last)) + '">' +
    series.map(point => '<div class="home-chart-bar" title="' + esc(fmtTime(point.at) + ' · ' + label + ' ' + fmtShort(point[field])) +
      '"><i style="height:' + (point[field] / high * 100).toFixed(2) + '%"></i></div>').join('') +
    '</div><div class="home-chart-axis"><span>' + esc(fmtTime(series[0].at).slice(5, 10)) + '</span><span>' +
    esc(fmtTime(series.at(-1).at).slice(5, 10)) + '</span></div>'
    : homeEmpty(a ? '完成两次同步后显示趋势。' : '绑定账号后显示粉丝趋势。');
  $('#homeAnalytics').innerHTML = '<div class="home-insight-grid"><div><div class="home-subhead">' + trendControl +
    (series.length > 1 ? '<span>' + esc((delta > 0 ? '+' : '') + fmtShort(delta)) + '</span>' : '') + '</div>' + chart +
    '</div><div><div class="home-subhead"><h3>高赞作品</h3></div><div class="home-ranked">' +
    (data.top_works.map(item => homeWorkRow(item)).join('') || homeEmpty('没有可展示的账号作品。')) + '</div></div></div>';
}

function renderHomeInterests(saved) {
  const blocks = [['creator', '关注的创作者', saved.creator_count, saved.creators, homeCreatorRow, '在作品详情中关注创作者，方便回看他的作品。'],
    ['work', '收藏的作品', saved.work_count, saved.works, homeWorkRow, '在作品详情中收藏，方便下次快速找到。']];
  $('#homeInterests').innerHTML = blocks.map(([kind, title, count, items, row, empty]) =>
    '<div class="home-interest-group"><div class="home-subhead"><h3>' + title + ' <span>' + count + '</span></h3>' +
    (count ? '<button class="home-link" type="button" data-home-list="' + kind + '">查看全部</button>' : '') +
    '</div><div class="home-rows">' + (items.map(item => row(item)).join('') || homeEmpty(empty)) + '</div></div>').join('');
}

function renderHomeTopics(data) {
  const r = data.recommendations;
  $('#homeTopicBasis').textContent = (r.mode === 'account_diagnosis' ? '按当前发布情况提供起步建议' : '结合账号定位、受众、目标和兴趣') +
    ' · ' + data.stats.analyzed_count + ' 条已分析作品';
  $('#homeTopicProfile').hidden = Boolean(data.profile.position && data.profile.audience);
  $('#homeRotate').textContent = r.pages > 1 ? '换一批 · 第 ' + (r.page + 1) + ' / ' + r.pages + ' 页' : '刷新推荐';
  $('#homeTopics').innerHTML = r.items.length ? '<div class="home-topic-grid">' + r.items.map((item, i) =>
    '<article class="home-topic"><div class="home-topic-label">' + esc(item.reasons[0] || item.source.author || '内容库参考') +
    '</div><h3>' + esc(item.title) + '</h3><p>' + esc(item.angle) + '</p><div class="home-topic-actions">' +
    '<button type="button" class="home-link" data-home-topic="' + i + '">查看依据</button>' +
    '<button type="button" class="ghost-btn" data-home-draft="' + i + '">写成口播稿</button></div></article>').join('') + '</div>'
    : homeEmpty(r.message) + '<a class="home-link" href="#create-section/copy_analysis/text">开始文案分析 ' + icon('arrow') + '</a>';
}

async function openHomeView(view) {
  if (view === 'works') {
    location.replace('#dashboard-section/works');
    return;
  }
  if (view !== 'topics' || !HOME.data?.recommendations) void loadHome(0);
  if (view === 'analytics') {
    $('#homeAnalyticsTitle').scrollIntoView({ block: 'start' });
  }
  if (view === 'topics') $('#homeTopicsTitle').scrollIntoView({ block: 'start' });
}

function renderHomeRecent(rows = []) {
  $('#homeRecent').innerHTML = rows.length ? rows.map(row =>
    '<button class="home-draft-row" type="button" data-script-archive="' + Number(row.id) + '">' +
    '<span class="home-draft-icon" aria-hidden="true">' + icon('doc') + '</span><span><b>' + esc(row.title) +
    '</b><small>' + esc(fmtTime(row.created_at)) + '</small></span></button>').join('')
    : homeEmpty('写完第一篇口播稿后，最近的版本会出现在这里。');
}

async function loadHome(page = HOME.page) {
  const request = ++HOME.request;
  const status = $('#homeStatus'), rotate = $('#homeRotate');
  const statusText = $('#homeStatusText');
  let overviewLoaded = false, fullLoaded = false;
  status.hidden = true;
  const renderOverview = data => {
    renderHomeAccount(data);
    renderHomeMetrics(data.account);
    renderHomeAnalytics(data);
    renderHomeInterests(data.interests);
    renderHomeRecent(data.recent_scripts);
  };
  const overview = page === 0 ? api(WORKSPACE_API + '/home?part=overview', {
    signal: AbortSignal.timeout(6000),
  }).then(data => {
    if (request !== HOME.request || fullLoaded || !data.ok) return;
    const previous = HOME.data?.owner_id === data.owner_id ? HOME.data : null;
    HOME.data = {...previous, ...data};
    if (!previous) {
      HOME.page = 0;
      $('#homeTopicBasis').textContent = '正在读取选题依据…';
      $('#homeTopics').replaceChildren();
    }
    renderOverview(HOME.data);
    status.hidden = true;
    overviewLoaded = true;
  }).catch(() => {}) : Promise.resolve();
  rotate.disabled = true;
  rotate.textContent = HOME.data?.recommendations ? '正在更新…' : '加载中…';
  try {
    const data = await api(WORKSPACE_API + '/home?page=' + page, {
      signal: AbortSignal.timeout(10000),
    });
    if (request !== HOME.request) return;
    if (!data.ok) throw Error(data.error || 'WORKSPACE_UNAVAILABLE');
    if (HOME.data && HOME.data.owner_id !== data.owner_id && page) {
      return loadHome(0);
    }
    fullLoaded = true;
    HOME.data = data; HOME.page = data.recommendations.page;
    if (page === 0) renderOverview(data);
    renderHomeTopics(data);
    status.hidden = true;
  } catch (error) {
    await overview;
    if (request !== HOME.request) return;
    if (page === 0 && !overviewLoaded) {
      status.hidden = false;
      statusText.textContent = '首页数据暂时读取失败。';
      if (!HOME.data) $('#homeAccount').textContent = '账号信息暂时不可用。';
    }
    $('#homeTopicBasis').textContent = '推荐选题读取失败，可重试。';
  } finally {
    if (request === HOME.request) {
      rotate.disabled = false;
      const rec = HOME.data && HOME.data.recommendations;
      rotate.textContent = rec && rec.pages > 1
        ? '换一批 · ' + (rec.page + 1) + '/' + rec.pages
        : '刷新推荐';
    }
  }
}

function showHomeDialog(title, html, view = '') {
  const dialog = homeDialog();
  dialog.dataset.view = view;
  $('#homeDialogTitle').textContent = title;
  $('#homeDialogBody').innerHTML = html;
  if (!dialog.open) dialog.showModal();
  dialog.append($('#toast'));
  dialog.scrollTop = 0;
}

function restoreHomePanel(refresh = true) {
  if (!HOME.settingsSection) return;
  clearPositionChat();
  const { node, anchor } = HOME.settingsSection;
  HOME.settingsSection = null;
  node.classList.remove('home-dialog-section');
  anchor.replaceWith(node);
  if (refresh && $('#sec-home').classList.contains('active')) loadHome(0);
  if (refresh && $('#sec-dashboard.active #dashTabs [data-dtab="topics"].on')) initDashTopics();
}

function returnHomeAfterLogout() {
  ++homeLoginCheck;
  homeLoginToken = '';
  HOME.syncMessage = '';
  HOME.syncNeedsBrowser = false;
  HOME.page = 0;
  HOME.data = null;
  renderHomeAccount({account: null});
  renderHomeMetrics(null);
  renderHomeAnalytics({owner_id: 0, account: null, top_works: []});
  renderHomeRecent();
  renderHomeInterests({creator_count: 0, work_count: 0, creators: [], works: []});
  $('#homeTopics').replaceChildren();
  $('#homeTopicProfile').hidden = true;
  $('#homeTopicBasis').textContent = '正在读取选题依据…';
  $('#rtLive').classList.remove('on', 'err', 'syncing');
  $('#rtLiveText').textContent = '自动同步 · 待绑定';
  if (homeDialog().open) homeDialog().close();
  restoreHomePanel(false);
  history.replaceState(null, '', '#home-section');
  route();
}

async function showHomeAccountSettings(tab = 'bind') {
  // 已经开过一次就只切 tab：重复搬节点会在弹窗里留下多余的锚点，关掉时还原不回去
  if (HOME.settingsSection) {
    const btn = document.querySelector('#profileTabs [data-ptab="' + (tab || 'bind') + '"]');
    if (btn) btn.click();
    return;
  }
  const node = $('#sec-profile');
  const anchor = document.createComment('profile');
  node.before(anchor);
  const panel = { node, anchor };
  HOME.settingsSection = panel;
  showHomeDialog('账号与运营资料', '<p class="home-status">正在读取资料…</p>', 'account-settings');
  try {
    await loadHomeAccountProfile(tab);
    if (HOME.settingsSection !== panel) return;
    node.classList.add('home-dialog-section');
    $('#homeDialogBody').replaceChildren(node);
    maybeAutoSync();
    startLivePolling();
  } catch {
    if (HOME.settingsSection === panel) $('#homeDialogBody').textContent = '读取失败，请关闭后重试。';
  }
}

async function loadHomeAccountProfile(tab = 'bind') {
  const account = HOME.data?.account;
  const id = HOME.data?.profile_id;
  $('#pfSyncMsg').textContent = '';
  PROF.cur = id ? { id } : { id: 0, name: account?.nickname || '', homepage: account?.homepage || '', answers: {}, draft: {} };
  PROF.step = 0;
  await loadAccounts();
  void refreshLiveLogin(true);
  $('#profileTabs [data-ptab="' + tab + '"]').click();
}

let positionTagsRequest = 0;
let positionTagsSave = null;
let positionTagAI = {};

function renderPositionTags(context) {
  const list = $('#positionTagsList');
  const tags = context.preferences || [];
  if (!tags.length) {
    list.innerHTML = homeEmpty(context.account_id ? '当前没有方向标签。' : '绑定抖音账号后可编辑方向标签。');
    return;
  }
  list.innerHTML = '<ul class="position-tag-list">' + tags.map((tag, index) =>
    '<li class="position-tag-item" data-tag-index="' + index + '">' +
    '<div class="position-tag-copy"><strong>' + esc(tag.topic) + '</strong>' +
    '<small>' + esc(tag.reason || (tag.sources || []).join('、')) + '</small></div>' +
    '<button type="button" class="ghost-btn" data-tag-rename aria-label="修改 ' + esc(tag.topic) + '">修改</button>' +
    '<button type="button" class="ghost-btn" data-tag-remove aria-label="移除 ' + esc(tag.topic) + '">移除</button></li>'
  ).join('') + '</ul>';

  list.querySelectorAll('.position-tag-item').forEach(row => {
    const tag = tags[Number(row.dataset.tagIndex)];
    row.querySelector('[data-tag-remove]').onclick = () => savePositionTag(context, tag, 'remove');
    row.querySelector('[data-tag-rename]').onclick = () => {
      row.innerHTML = '<form class="position-tag-form"><input aria-label="标签名称" minlength="2" maxlength="24" required>' +
        '<button type="submit" class="primary-btn">保存</button><button type="button" class="ghost-btn">取消</button></form>';
      const input = row.querySelector('input');
      input.value = tag.topic;
      input.focus();
      input.select();
      row.querySelector('button[type=button]').onclick = () => {
        renderPositionTags(context);
        list.querySelector('[data-tag-index="' + row.dataset.tagIndex + '"] [data-tag-rename]')?.focus();
      };
      row.querySelector('form').onsubmit = event => {
        event.preventDefault();
        input.setCustomValidity('');
        if (input.value.trim().length < 2) {
          input.setCustomValidity('请输入至少 2 个字符。');
          input.reportValidity();
          return;
        }
        void savePositionTag(context, tag, 'rename', input.value.trim());
      };
      input.oninput = () => input.setCustomValidity('');
    };
  });
}

async function loadPositionTags(owner) {
  if (positionTagAI.owner !== owner) {
    positionTagAI = { owner };
    $('#positionTagIntent').value = '';
  }
  renderPositionTagAI();
  if (positionTagsSave?.owner === owner) return;
  const request = ++positionTagsRequest;
  const list = $('#positionTagsList');
  if (!positionTagAI.busy) $('#positionTagsStatus').textContent = '';
  if (!owner) return renderPositionTags({});
  const known = HOME.data?.profile;
  if (known?.account_id === owner) return renderPositionTags(known);
  list.innerHTML = homeEmpty('正在读取标签…');
  const context = await api('/api/account-context').catch(() => null);
  if (request !== positionTagsRequest || owner !== PROF.owner) return;
  if (context?.account_id === owner) renderPositionTags(context);
  else list.innerHTML = homeEmpty('标签读取失败，可重新打开账号定位。');
}

async function savePositionTag(context, tag, action, name) {
  if (context.account_id !== PROF.owner || positionTagsSave?.owner === context.account_id || positionTagAI.busy === 'confirm') return;
  const request = ++positionTagsRequest;
  const save = { owner: context.account_id };
  positionTagsSave = save;
  const list = $('#positionTagsList');
  const status = $('#positionTagsStatus');
  list.querySelectorAll('button, input').forEach(control => { control.disabled = true; });
  status.textContent = '正在保存…';
  try {
    const result = await post('/api/profiles/preference-tags', {
      owner_id: context.account_id, tag_key: tag.tag_key, topic: tag.topic, action, name,
    });
    if (request !== positionTagsRequest || context.account_id !== PROF.owner) return;
    if (!result.ok) throw Error(result.error || '保存失败，请重试。');
    updatePositionTags(result.profile);
    status.textContent = action === 'remove' ? '已移除「' + tag.topic + '」。' : '已改为「' + name + '」。';
    const next = list.querySelector('[data-tag-index="' + (context.preferences.indexOf(tag)) + '"] [data-tag-rename]');
    (next || list.querySelector('[data-tag-rename]') || $('#profileTabs [data-ptab="position"]')).focus();
  } catch (error) {
    if (request === positionTagsRequest) status.textContent = error.message || '保存失败，请重试。';
  } finally {
    if (positionTagsSave === save) positionTagsSave = null;
    if (request === positionTagsRequest) list.querySelectorAll('button, input').forEach(control => { control.disabled = false; });
  }
}

function updatePositionTags(profile) {
  if (HOME.data?.owner_id === profile.account_id) {
    HOME.data.profile = profile;
    renderHomeAccount(HOME.data);
  }
  renderPositionTags(profile);
  if ($('#sec-home').classList.contains('active')) void loadHome(0);
}

function renderPositionTagAI() {
  const state = positionTagAI;
  $('#positionTagAIForm').hidden = !state.owner;
  const generate = $('#positionTagAIGenerate');
  generate.disabled = !!state.busy;
  generate.textContent = state.busy === 'suggest' ? '分析中…' : 'AI 分析方向';
  const results = $('#positionTagAIResults');
  results.hidden = !state.draft;
  if (!state.draft) {
    results.replaceChildren();
    return;
  }
  const { summary, tags } = state.draft;
  results.innerHTML = '<h3 tabindex="-1">AI 建议</h3>' +
    (summary ? '<p>' + esc(summary) + '</p>' : '') +
    '<form><ul class="position-tag-suggestions">' + tags.map((tag, index) =>
      '<li><label><input type="checkbox" value="' + index + '"' +
      (state.selected.has(index) ? ' checked' : '') + (state.busy ? ' disabled' : '') + '> ' + esc(tag.topic) +
      '</label><p>' + esc(tag.reason) + '</p><p><strong>可拍切入点</strong> ' + esc(tag.angle) + '</p>' +
      '<details><summary>查看素材依据</summary><ul class="position-tag-evidence">' +
      tag.evidence.map(item => '<li>' + esc(item.kind + ' · ' + item.text) + '</li>').join('') +
      '</ul></details></li>'
    ).join('') + '</ul><p class="muted">应用后，勾选的方向将替换原有自动标签。手动修改过的标签会保留。</p>' +
    '<button type="submit" class="primary-btn"' + (state.busy || !state.selected.size ? ' disabled' : '') +
    '>应用所选标签</button></form>';
  const form = results.querySelector('form');
  form.onchange = event => {
    const choice = event.target;
    if (choice.checked) state.selected.add(Number(choice.value));
    else state.selected.delete(Number(choice.value));
    form.querySelector('[type=submit]').disabled = !state.selected.size;
  };
  form.onsubmit = event => {
    event.preventDefault();
    if (state.selected.size) void requestPositionTagAI('confirm', {
      draft_id: state.draft.draft_id, selected: [...state.selected],
    });
  };
}

async function requestPositionTagAI(action, body) {
  const state = positionTagAI;
  if (!state.owner || state.owner !== PROF.owner || state.busy || positionTagsSave?.owner === state.owner) return;
  const status = $('#positionTagsStatus');
  const list = $('#positionTagsList');
  state.busy = action;
  let result = null;
  renderPositionTagAI();
  if (action === 'confirm') list.querySelectorAll('button, input').forEach(control => { control.disabled = true; });
  status.textContent = action === 'suggest' ? 'AI 正在核对账号资料和近期素材…' : '正在应用所选标签…';
  try {
    const response = await post('/api/profiles/preference-tags/' + action, { ...body, owner_id: state.owner });
    if (positionTagAI !== state || PROF.owner !== state.owner) return;
    if (!response.ok) {
      const message = response.error === 'WORKSPACE_CHANGED' ? '账号已切换，请重新打开运营资料。' : response.error;
      throw Error(message || '暂时无法完成，请重试。');
    }
    result = response;
    if (action === 'suggest') {
      state.draft = result;
      state.selected = new Set(result.tags.map((_, index) => index));
      status.textContent = '已生成 ' + result.tags.length + ' 条标签建议。';
    } else {
      state.draft = null;
      updatePositionTags(result.profile);
      status.textContent = '已应用所选标签。';
    }
  } catch (error) {
    if (positionTagAI === state && PROF.owner === state.owner) status.textContent = error.message || '暂时无法完成，请重试。';
  } finally {
    state.busy = '';
    if (positionTagAI === state && PROF.owner === state.owner) {
      if (action === 'confirm') list.querySelectorAll('button, input').forEach(control => { control.disabled = false; });
      renderPositionTagAI();
      if (result && action === 'suggest') $('#positionTagAIResults h3')?.focus();
      if (result && action === 'confirm') $('#positionTagAIGenerate').focus();
    }
  }
}

$('#positionTagAIForm').onsubmit = event => {
  event.preventDefault();
  void requestPositionTagAI('suggest', { intent: $('#positionTagIntent').value.trim() });
};

async function showInterestList(kind) {
  const title = kind === 'creator' ? '关注的创作者' : '收藏的作品';
  const result = await api(WORKSPACE_API + '/interests');
  if (!result.ok) throw Error(result.error);
  const html = kind === 'creator' ? result.creators.map(item => homeCreatorRow(item, true)).join('')
    : result.works.map(item => homeWorkRow(item, true)).join('');
  showHomeDialog(title, '<div class="home-rows" data-list-kind="' + kind + '">' + (html || homeEmpty('列表为空。')) + '</div>', 'interests');
}

async function showCreator(key) {
  const data = await api(WORKSPACE_API + '/creator?key=' + encodeURIComponent(key));
  if (!data.ok) throw Error(data.error);
  const url = externalWorkUrl(data.creator.url);
  showHomeDialog(data.creator.name, '<div class="home-card-head"><h3>已入库作品 · ' + data.works.length + '</h3>' +
    (url ? '<a class="home-link" href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">打开抖音主页 ↗</a>' : '') +
    '</div><div class="home-rows">' + (data.works.map(item => homeWorkRow(item)).join('') || homeEmpty('可通过主页继续查看创作者的作品。')) + '</div>', 'interests');
}

function showHomeTopic(index) {
  const item = HOME.data?.recommendations.items[index];
  if (!item) return;
  const labels = { copy_analysis: '文案分析', batch_insight: '批次解读', account_batch: '账号拆解', shot_report: '分镜分析' };
  showHomeDialog(item.title, '<div class="home-topic-detail"><h3>拍摄角度</h3><p>' + esc(item.angle) +
    '</p><h3>推荐依据</h3><ul>' + item.reasons.map(reason => '<li>' + esc(reason) + '</li>').join('') +
    '</ul><h3>参考作品</h3>' + homeWorkRow(item.source) +
    '<button type="button" class="ghost-btn" data-home-report="' + Number(item.report_id) + '">查看' +
    esc(labels[item.report_kind] || '分析报告') + '</button><button type="button" class="primary-btn" data-home-draft="' +
    index + '">用这个选题写稿</button></div>');
}

async function showHomeReport(id) {
  const r = await api('/api/reports/' + id);
  if (!r.report) throw Error('找不到分析报告');
  const report = r.report, payload = report.payload || {};
  showHomeDialog(report.title || '分析报告', payload.markdown
    ? '<pre class="home-report-text">' + esc(payload.markdown) + '</pre>'
    : renderResult({ ...payload, title: report.title, view: payload.view || (report.kind === 'copy_analysis' ? 'copy_analysis' : 'json') }));
}

async function showAssistant() {
  try {
    const r = await api(WORKSPACE_API + '/capabilities');
    if (r.version !== 1) throw Error();
    showHomeDialog('AI 助手', '<p class="home-report-text">宿主助手' + (r.assistant.connected ? '已连接' : '尚未连接') +
      '。你可以在工作台继续使用写稿、分析和改写。</p>' +
      '<a class="home-link" href="' + WORKSPACE_API + '/capabilities" target="_blank" rel="noopener">查看能力清单 ↗</a>');
  } catch {
    showHomeDialog('AI 助手', '<p class="home-report-text">暂时无法读取助手接入状态。</p>' +
      '<button type="button" class="ghost-btn" id="homeAssistantRetry">重新读取</button>');
    $('#homeAssistantRetry').onclick = showAssistant;
  }
}

let pendingBatchFollow = null;

function renderBatchCreatorFollow() {
  const button = $('#btnBatchCreatorFollow');
  const state = BAT.data?.creator_interest;
  if (!button || !state) return;
  const pending = pendingBatchFollow?.owner === BAT.data.owner_id && pendingBatchFollow?.key === state.creator.key;
  button.disabled = pending;
  button.setAttribute('aria-busy', String(pending));
  button.setAttribute('aria-pressed', String(state.following));
  button.textContent = (state.following ? '已关注 ' : '关注 ') + state.creator.name;
}

async function setBatchCreatorFollow() {
  const data = BAT.data, state = data?.creator_interest;
  if (!state || pendingBatchFollow) return;
  pendingBatchFollow = { owner: data.owner_id, key: state.creator.key };
  renderBatchCreatorFollow();
  try {
    const result = await post(WORKSPACE_API + '/interests', {
      owner_id: data.owner_id, kind: 'creator', enabled: !state.following, batch_id: data.batch.id
    });
    if (!result.ok) throw Error(result.error);
    const current = BAT.data?.creator_interest;
    if (BAT.data?.owner_id === data.owner_id && current?.creator.key === result.key) current.following = result.enabled;
    const detail = BAT.detail;
    if (detail?.owner_id === data.owner_id && detail.interest?.creator?.key === result.key) {
      detail.interest.following = result.enabled;
      renderPostInterest(detail);
    }
    if ($('#sec-home').classList.contains('active')) loadHome(0);
    toast(result.enabled ? '已关注创作者' : '已取消关注');
  } finally {
    pendingBatchFollow = null;
    renderBatchCreatorFollow();
  }
}

function renderPostInterest(det) {
  const host = $('#cmInterest');
  const canFollow = Boolean(det.interest?.creator);
  host.hidden = !det.interest;
  host.innerHTML = det.interest ? '<button type="button" class="ghost-btn" data-post-interest="work" aria-pressed="' +
    det.interest.saved + '">' + icon('star') + (det.interest.saved ? '已收藏' : '收藏作品') + '</button>' +
    (canFollow ? '<button type="button" class="ghost-btn" data-post-interest="creator" aria-pressed="' + det.interest.following +
      '">' + icon('user') + (det.interest.following ? '已关注 ' : '关注 ') + esc(det.interest.creator.name) + '</button>'
      : '<span class="muted">这条记录缺少创作者主页</span>') : '';
}

async function setPostInterest(button) {
  const det = BAT.detail, kind = button.dataset.postInterest;
  if (!det?.interest) return;
  const field = kind === 'work' ? 'saved' : 'following';
  button.disabled = true;
  try {
    const enabled = !det.interest[field];
    const r = await post(WORKSPACE_API + '/interests', { owner_id: det.owner_id, kind, enabled, post_id: det.post.id });
    if (!r.ok) throw Error(r.error);
    det.interest[field] = enabled;
    const batchState = BAT.data?.creator_interest;
    if (kind === 'creator' && BAT.data?.owner_id === det.owner_id && batchState?.creator.key === r.key) {
      batchState.following = enabled;
      renderBatchCreatorFollow();
    }
    if (BAT.detail === det) {
      renderPostInterest(det);
      $('#cmInterest [data-post-interest="' + kind + '"]')?.focus();
    }
    if ($('#sec-home').classList.contains('active')) loadHome(0);
    toast(kind === 'work' ? (enabled ? '已收藏到当前工作区' : '已取消收藏') : (enabled ? '已关注创作者' : '已取消关注'));
  } finally { button.disabled = false; }
}

function renderHomeSyncFeedback() {
  const badge = $('#homeSyncBadge');
  const account = HOME.data?.account;
  const current = typeof LIVE !== 'undefined' && LIVE.state?.account_id === account?.id ? LIVE.state : null;
  if (badge) {
    const error = current?.phase === 'error' ? current.error
      : !current?.phase && account?.last_sync_status === 'error' ? account.last_sync_error : '';
    badge.hidden = !error || HOME.syncing;
    if (!badge.hidden) badge.textContent = accountSyncLabel(error);
  }
  $('#homeSyncMessage').textContent = HOME.syncMessage;
  const open = $('#homeSyncOpen');
  if (open) {
    open.disabled = Boolean(recoveringHomeAccount);
    open.hidden = !HOME.syncNeedsBrowser && !['CAPTCHA_REQUIRED', 'LOGIN_REQUIRED', 'RISK_RESPONSE'].includes(current?.error);
  }
}

async function syncHomeAccount(button, account = HOME.data?.account) {
  if (!button || !account?.homepage || account.id !== HOME.data?.account?.id || HOME.syncing) return;
  HOME.syncing = true;
  HOME.syncMessage = '正在读取抖音账号和作品…';
  HOME.syncNeedsBrowser = false;
  button.disabled = true;
  button.setAttribute('aria-busy', 'true');
  button.textContent = '同步中…';
  renderHomeSyncFeedback();
  let synced = false;
  try {
    const response = await fetch('/api/accounts/sync', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({url: account.homepage, expected_owner: account.id, close_window: true}),
      signal: AbortSignal.timeout(240000),
    });
    const result = await response.json().catch(error => {
      if (error.name === 'TimeoutError' || error.name === 'AbortError') throw error;
      return null;
    });
    if (!result || typeof result.ok !== 'boolean') {
      HOME.syncMessage = response.ok ? '同步接口返回异常，请刷新页面后重试。'
        : '同步接口暂时不可用（HTTP ' + response.status + '）。';
      return;
    }
    if (account.id !== HOME.data?.account?.id) return;
    HOME.syncNeedsBrowser = ['NO_PROFILE_PAYLOAD', 'LOGIN_REQUIRED', 'CAPTCHA_REQUIRED', 'ACCOUNT_MISMATCH', 'RISK_RESPONSE'].includes(result.error);
    if (result.ok) {
      synced = true;
      const closeUnconfirmed = recoveringHomeAccount === account.id && result.login_window_closed !== true;
      HOME.syncMessage = (result.login_window_close_attempted || closeUnconfirmed) && !result.login_window_closed
        ? '账号数据已更新。如抖音窗口仍开着，可以手动关闭。' : '账号数据已更新。';
      HOME.syncNeedsBrowser = false;
      const badge = $('#homeSyncBadge');
      if (badge) badge.hidden = true;
      if (typeof LIVE !== 'undefined') {
        LIVE.state = {...(LIVE.state || {}), phase: 'ok', error: '', note: '', last_ok_at: new Date().toISOString()};
      }
    } else {
      HOME.syncMessage = result.error === 'CAPTCHA_REQUIRED'
        ? '上次读取被抖音拦截。打开已绑定主页后，工作台会在确认登录时自动重试。'
        : reportSummary(result.hint) || '同步未完成，请稍后重试。';
    }
    return result;
  } catch (error) {
    if (account.id === HOME.data?.account?.id) {
      HOME.syncMessage = error.name === 'TimeoutError' || error.name === 'AbortError'
        ? '等待同步结果超时，工作台会继续更新同步状态。' : '连接工作台失败，请重试。';
    }
  } finally {
    HOME.syncing = false;
    const current = $('#homeSyncAccount');
    if (current) {
      current.disabled = false;
      current.removeAttribute('aria-busy');
      current.textContent = '同步账号';
    }
    renderHomeSyncFeedback();
    void loadHome();
    if (synced && typeof pollLive === 'function') void pollLive();
    if (button === document.activeElement || document.activeElement === document.body) {
      if ($('#sec-home').classList.contains('active')) $('#homeSyncAccount')?.focus();
    }
  }
}

let homeLoginCheck = 0;
let homeLoginToken = '';

async function waitForHomeLogin(request) {
  const deadline = Date.now() + 4 * 60 * 1000;
  while (request === homeLoginCheck && Date.now() < deadline) {
    const login = await api('/api/accounts/login-state', {
      signal: AbortSignal.timeout(Math.max(1, Math.min(18000, deadline - Date.now()))),
    }).catch(() => null);
    if (request !== homeLoginCheck || PROF.owner > 0) return false;
    if (login?.known && login.logged_in) return true;
    await new Promise(resolve => setTimeout(resolve, 3000));
  }
  return false;
}

async function connectAndSyncDouyin(button) {
  if (button.disabled) return;
  const request = ++homeLoginCheck;
  const panel = HOME.settingsSection;
  const profileId = PROF.cur?.id || 0;
  const message = $('#pfSyncMsg');
  button.disabled = true;
  button.textContent = '正在检测登录…';
  message.textContent = '';
  try {
    const login = await refreshLiveLogin(true);
    if (request !== homeLoginCheck || PROF.owner > 0) return;
    if (!login?.logged_in) {
      const opened = await post('/api/accounts/open-login', {});
      if (!opened.ok) {
        if (opened.error === 'WORKSPACE_CHANGED') {
          await loadAccounts();
          void loadHome(0);
          message.textContent = '账号状态已更新。';
          return;
        }
        const readableError = typeof opened.error === 'string' && /[\u3400-\u9fff]/.test(opened.error) ? opened.error : '';
        message.textContent = opened.hint || readableError || '无法打开抖音登录页，请重试。';
        return;
      }
      homeLoginToken = opened.login_token || '';
      button.textContent = '等待扫码…';
      message.textContent = '请用抖音扫码，登录后会自动同步。';
      if (!await waitForHomeLogin(request)) {
        if (request === homeLoginCheck && PROF.owner <= 0) {
          message.textContent = '还未检测到扫码登录，可再次点击此按钮重试。';
        }
        return;
      }
    }
    button.disabled = false;
    message.textContent = '正在绑定并同步…';
    const success = await bindSelfAccount(button, profileId, true, homeLoginToken);
    if (success) {
      homeLoginToken = '';
      if (panel && HOME.settingsSection === panel) {
        homeDialog().close();
        restoreHomePanel(false);
      }
      window.focus();
    }
    message.textContent = success ? '已绑定并同步抖音账号。' : '同步未完成，可再次点击此按钮重试。';
  } catch {
    message.textContent = '抖音连接未完成，请重试。';
  } finally {
    button.disabled = false;
    applyLiveButtons();
    void refreshLiveLogin(true);
  }
}

const waitHome = delay => new Promise(resolve => setTimeout(resolve, delay));
let recoveringHomeAccount = 0;

async function waitForHomeSession(accountId) {
  const deadline = Date.now() + 60000;
  while (Date.now() < deadline && HOME.data?.account?.id === accountId) {
    const login = await api('/api/accounts/login-state', {
      signal: AbortSignal.timeout(Math.max(1, Math.min(18000, deadline - Date.now()))),
    }).catch(() => null);
    if (login?.known && login.logged_in) return true;
    await waitHome(2500);
  }
  return false;
}

async function recoverHomeAccount(account) {
  if (!account?.homepage || recoveringHomeAccount) return;
  recoveringHomeAccount = account.id;
  renderHomeSyncFeedback();
  try {
    const result = await api('/api/collector/open-url', {
      method: 'POST', body: JSON.stringify({url: account.homepage}), signal: AbortSignal.timeout(45000),
    });
    if (!result.ok) throw Error('无法打开已绑定的抖音主页。');
    if (HOME.data?.account?.id !== account.id) return;
    HOME.syncMessage = '主页已打开。登录后会自动重试同步。';
    renderHomeSyncFeedback();
    if (!await waitForHomeSession(account.id)) {
      if (HOME.data?.account?.id === account.id) {
        HOME.syncMessage = '暂未确认登录。请在抖音完成登录后点击「同步账号」。';
        renderHomeSyncFeedback();
      }
      return;
    }
    // 自动同步可能刚好占用读取通道。等它让出通道，继续用户发起的同步。
    for (let attempt = 0; attempt < 4 && HOME.data?.account?.id === account.id; attempt++) {
      const retry = HOME.syncing ? {error: 'SYNC_BUSY'} : await syncHomeAccount($('#homeSyncAccount'), account);
      if (!['SYNC_BUSY', 'COLLECT_BUSY', 'TOO_FREQUENT'].includes(retry?.error)) return;
      const seconds = Math.max(2, Math.min(20, Number(retry.wait_seconds) || 5));
      HOME.syncMessage = '同步通道暂忙，稍后自动重试。';
      renderHomeSyncFeedback();
      await waitHome(seconds * 1000);
    }
    if (HOME.data?.account?.id === account.id) {
      HOME.syncMessage = '同步通道持续繁忙，请稍后点击「同步账号」。';
      renderHomeSyncFeedback();
    }
  } catch (error) {
    if (HOME.data?.account?.id === account.id) {
      HOME.syncMessage = error.name === 'TimeoutError' || error.name === 'AbortError'
        ? '等待抖音窗口响应超时。如果主页已打开，可以点击「同步账号」。'
        : '无法打开已绑定的抖音主页。';
    }
  } finally {
    recoveringHomeAccount = 0;
    renderHomeSyncFeedback();
  }
}

function initHome() {
  document.querySelectorAll('[data-shell-icon]').forEach(slot => {
    slot.innerHTML = icon(slot.dataset.shellIcon);
  });
  $('#homeAssistantIcon').innerHTML = icon('comment');
  $('#homeDialogClose').onclick = () => homeDialog().close();
  homeDialog().addEventListener('close', () => {
    if (homeDialog().open) return;
    document.body.append($('#toast'));
    restoreHomePanel();
  });
  $('#homeRotate').onclick = () => loadHome(HOME.data?.recommendations?.pages > 1 ? HOME.page + 1 : 0);
  $('#retryHomeLoad').onclick = () => loadHome(0);
  $('#homeAnalytics').addEventListener('change', e => {
    if (e.target.id !== 'homeTrend') return;
    try { localStorage.setItem('lct_home_trend_' + HOME.data.owner_id, e.target.value); } catch {}
    renderHomeAnalytics(HOME.data);
    $('#homeTrend')?.focus();
  });
  document.addEventListener('click', async e => {
    const button = e.target.closest('button');
    if (!button) return;
    const d = button.dataset;
    try {
      if (button.id === 'homeSyncOpen') {
        await recoverHomeAccount(HOME.data?.account);
      } else if (button.id === 'homeSyncAccount') await syncHomeAccount(button);
      else if (button.hasAttribute('data-home-account-settings')) await showHomeAccountSettings(d.homeTab);
      else if (button.id === 'pfLogout') await logoutDouyin(button);
      else if (d.homeList) await showInterestList(d.homeList);
      else if (d.homeCreator) await showCreator(d.homeCreator);
      else if (d.homeWork) {
        const fromInterests = Boolean(button.closest('#homeInterests, #homeDialog[data-view="interests"]'));
        if (homeDialog().open) homeDialog().close();
        await openContent(Number(d.homeWork), { fromInterests });
      } else if (d.homeTopic != null) showHomeTopic(Number(d.homeTopic));
      else if (d.homeReport) await showHomeReport(d.homeReport);
      else if (d.homeDraft != null) {
        const item = HOME.data?.recommendations.items[Number(d.homeDraft)];
        if (item) {
          if (homeDialog().open) homeDialog().close();
          openWriteModal(0, item.title, { angle: item.angle, referenceId: item.source.id });
        }
      } else if (d.interestRemove) {
        button.disabled = true;
        try {
          const result = await post(WORKSPACE_API + '/interests', {
            owner_id: HOME.data.owner_id, kind: d.interestRemove, key: d.interestKey, enabled: false
          });
          if (!result.ok) throw Error(result.error);
          if (homeDialog().open) await showInterestList(d.interestRemove);
          await loadHome(0);
        } finally { button.disabled = false; }
      } else if (d.postInterest) await setPostInterest(button);
      else if (button.id === 'btnBatchCreatorFollow') await setBatchCreatorFollow();
      else if (button.id === 'homeAssistant') await showAssistant();
      else if (button.id === 'btnStoryboardExport') {
        const result = await api('/api/batches/' + BAT.id + '/storyboard-export');
        if (!result.ok) throw Error(result.error);
        const { ok, ...payload } = result;
        const href = URL.createObjectURL(new Blob([JSON.stringify(payload, null, 2)], {type: 'application/json'}));
        const link = document.createElement('a'); link.href = href;
        link.download = 'storyboard-' + payload.batch_id + '.json'; link.click();
        setTimeout(() => URL.revokeObjectURL(href), 1000);
      }
    } catch (error) {
      toast(error.message || '操作未完成，请重试。');
    }
  });
}

