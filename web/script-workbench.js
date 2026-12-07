/* 选题写作与 Markdown 成稿在同一阅读窗口中流转。 */
const SCRIPT_WORKBENCH = { current: null, pending: new Map() };

function scriptDialog() {
  return $('#scriptWorkbench');
}

function scriptView(title, body, mode) {
  const dialog = scriptDialog();
  dialog.dataset.mode = mode;
  dialog.classList.remove('is-reading');
  $('#scriptDialogTitle').textContent = title;
  $('#scriptDialogContent').innerHTML = body;
  const pinned = $('#scriptDialogPinned');
  pinned.replaceChildren();
  if (mode === 'report') {
    for (const selector of ['.script-report-tools', '.script-report-sections']) {
      const control = $('#scriptDialogContent').querySelector(selector);
      if (control) pinned.append(control);
    }
  }
  pinned.hidden = !pinned.childElementCount;
  if (!dialog.open) dialog.showModal();
  $('#scriptDialogContent').scrollTop = 0;
}

function writeByTopic(id, title, options = {}) {
  closeTopicDetail();
  openWriteModal(Number(id) || 0, title || '', options);
}

function openWriteModal(topicId = 0, title = '', options = {}) {
  const state = { topicId, title, profileId: options.profileId || 0, angle: options.angle || '',
    referenceId: Number(options.referenceId) || 0, draft: options.requirements || '', tone: options.tone || '', seededRequirements: Boolean(options.requirements),
    rewrite: Boolean(options.rewrite), origin: options.origin || null, versionRequest: 0 };
  SCRIPT_WORKBENCH.current = state;
  scriptView('按选题写文案', '<form id="scriptWriteForm" class="script-write-form">' +
    (topicId ? '<h3 class="script-topic-title" id="scriptTopicTitle">' + esc(title) + '</h3>'
      : '<label for="scriptTopicInput">选题</label><input type="text" id="scriptTopicInput" maxlength="500" required placeholder="写下你想拍的主题" value="' + esc(title) + '">') +
    '<p class="script-angle" id="scriptTopicAngle"' + (state.angle ? '' : ' hidden') + '>' + esc(state.angle) + '</p>' +
    '<div class="script-account-line"><span>创作账号</span><strong id="scriptAccountName">正在读取…</strong></div>' +
    '<p class="script-context-line" id="scriptContextLine" aria-live="polite"></p>' +
    '<div id="scriptReferenceList"></div>' +
    '<label for="scriptRequirements">这篇文案的要求 <span>选填</span></label>' +
    '<div class="script-requirements-editor"><textarea id="scriptRequirements" maxlength="1500" rows="4" placeholder="例如：约 90 秒，开头先提出问题，用新人听得懂的说法。">' + esc(state.draft) + '</textarea>' +
    '<div class="script-requirements-tools"><button type="button" class="ghost-btn" id="scriptEnhance">增强提示词</button></div></div>' +
    '<label class="script-checkbox"><input type="checkbox" id="scriptRewrite"' + (state.rewrite ? ' checked' : '') +
    '> 再写一版，保留之前的文案</label>' +
    '<div class="script-write-actions"><button class="primary-btn" id="scriptWriteSubmit" type="submit" disabled>开始写文案</button>' +
    '<button class="ghost-btn" type="button" id="scriptCheckContext">核对资料与版本</button>' +
    (state.origin ? '<button class="ghost-btn" type="button" id="scriptBackReport">返回报告</button>' : '') + '</div>' +
    '<p class="script-feedback" id="scriptWriteFeedback" role="status"></p>' +
    '<div id="scriptVersions" class="script-versions"></div></form>', 'write');
  $('#scriptCheckContext').onclick = () => loadScriptContext(state);
  $('#scriptBackReport')?.addEventListener('click', () => showScriptReport(state.origin));
  $('#scriptTopicInput')?.addEventListener('input', () => {
    ++state.versionRequest;
    state.reviewedSources = '';
    $('#scriptWriteSubmit').disabled = true;
    $('#scriptContextLine').textContent = '正在核对参考素材…';
    $('#scriptReferenceList').replaceChildren();
    $('#scriptVersions').replaceChildren();
    clearTimeout(state.contextTimer);
    state.contextTimer = setTimeout(() => {
      if (SCRIPT_WORKBENCH.current === state && scriptDialog().open) loadScriptContext(state);
    }, 250);
  });
  $('#scriptRequirements').addEventListener('input', () => { state.seededRequirements = true; });
  $('#scriptEnhance').onclick = () => enhanceScriptRequirements(state);
  $('#scriptWriteForm').onsubmit = async event => {
    event.preventDefault();
    if (!state.title || !state.reviewedSources) return;
    state.draft = $('#scriptRequirements').value.trim();
    state.rewrite = $('#scriptRewrite').checked;
    runScriptDraft(state);
  };
  loadScriptContext(state);
}

async function enhanceScriptRequirements(state) {
  const field = $('#scriptRequirements');
  const button = $('#scriptEnhance');
  const topicValue = () => ($('#scriptTopicInput')?.value ?? state.title).trim();
  const original = field.value;
  const topic = topicValue();
  if (!topic && !original.trim()) {
    setScriptFeedback('scriptWriteFeedback', '请先填写选题或写作要求。', true);
    field.focus();
    return;
  }
  if (!Number.isInteger(state.ownerId)) {
    return setScriptFeedback('scriptWriteFeedback', '正在读取创作账号，请稍后再试。', true);
  }
  button.disabled = true;
  button.textContent = '正在增强…';
  setScriptFeedback('scriptWriteFeedback', '');
  const active = () => SCRIPT_WORKBENCH.current === state && scriptDialog().open && button.isConnected;
  try {
    const result = await post('/api/scripts/enhance-requirements', {owner_id: state.ownerId, topic, requirements: original});
    if (!active()) return;
    if (!result.ok) throw Error(result.error === 'WORKSPACE_CHANGED' ? '创作账号已切换，请重新打开写稿。' : result.error);
    if (field.value !== original || topicValue() !== topic) {
      setScriptFeedback('scriptWriteFeedback', '输入已修改，请按当前内容重新增强。');
      return;
    }
    field.value = result.requirements;
    state.draft = result.requirements;
    state.seededRequirements = true;
    setScriptFeedback('scriptWriteFeedback', '已增强提示词，可以继续编辑。');
  } catch (error) {
    if (active()) setScriptFeedback('scriptWriteFeedback', error.message || '增强失败，请重试。', true);
  } finally {
    if (active()) {
      button.disabled = false;
      button.textContent = '增强提示词';
    }
  }
}

function setScriptFeedback(id, message, error = false) {
  const output = document.getElementById(id);
  if (!output) return;
  output.textContent = message;
  output.classList.toggle('is-error', error);
}

function scriptReferenceList(refs, title, annotations = null) {
  if (!refs.length) return '';
  return '<details class="script-sources"' + (refs.length === 1 ? ' open' : '') +
    '><summary>' + esc(title) + '</summary><ul>' + refs.map(ref => {
      const label = esc(ref.title || '未命名作品');
      const url = externalWorkUrl(ref.url);
      const batch = Number(ref.batch_id);
      const id = Number(ref.id);
      const saved = batch > 0 && id > 0 ? '#library-section/' + batch + '/' + id : '';
      const link = (target, text) => '<a class="home-link" href="' + esc(target) +
        '" target="_blank" rel="noopener noreferrer">' + text + '</a>';
      const note = annotations?.get(String(ref.id));
      return '<li><div class="script-source-heading"><strong>' + label + '</strong>' +
        (ref.author ? '<span>' + esc(ref.author) + '</span>' : '') + '</div>' +
        (annotations ? '<p>' + esc(note?.use || (note?.limit ? '已附引用说明' : '已提供，未标注用法')) + '</p>' : '') +
        (note?.limit ? '<p>使用限制 · ' + esc(note.limit) + '</p>' : '') +
        (saved || url ? '<div class="script-source-links">' + (saved ? link(saved, '内容库详情') : '') +
          (url ? link(url, '打开原作品') : '') + '</div>' : '') + '</li>';
    }).join('') + '</ul></details>';
}

async function loadScriptContext(state) {
  clearTimeout(state.contextTimer);
  const request = ++state.versionRequest;
  const current = () => SCRIPT_WORKBENCH.current === state && scriptDialog().open &&
    scriptDialog().dataset.mode === 'write' && state.versionRequest === request;
  const topic = ($('#scriptTopicInput')?.value ?? state.title).trim();
  $('#scriptCheckContext').disabled = true;
  $('#scriptWriteSubmit').disabled = true;
  setScriptFeedback('scriptWriteFeedback', '');
  try {
    const params = new URLSearchParams({ topic_id: state.topicId, topic, profile_id: state.profileId, angle: state.angle,
      reference_post_id: state.referenceId });
    const info = await api('/api/scripts/context?' + params);
    if (!current()) return;
    if (!info.ok) throw Error(info.error);
    state.ownerId = info.owner_id;
    state.profileId = info.profile_id;
    state.angle = info.angle;
    state.title = info.topic;
    state.reviewedSources = info.reviewed_sources;
    if (state.topicId) $('#scriptTopicTitle').textContent = state.title;
    $('#scriptAccountName').textContent = info.account;
    const angle = $('#scriptTopicAngle');
    angle.hidden = !state.angle;
    angle.textContent = state.angle ? '切入角度　' + state.angle : '';
    $('#scriptContextLine').textContent = state.title && !info.refs ? '本次没有匹配到参考作品，将基于选题和运营资料写稿。' : '';
    $('#scriptReferenceList').innerHTML = scriptReferenceList(info.references, '本次参考作品 · ' + info.refs + ' 条');
    if ((state.topicId || state.referenceId) && !state.seededRequirements &&
        typeof info.versions[0]?.requirements === 'string') {
      $('#scriptRequirements').value = info.versions[0].requirements;
      state.seededRequirements = true;
    }
    const versions = $('#scriptVersions');
    versions.innerHTML = info.versions.length ? '<h3>已保存版本</h3>' + info.versions.map(row =>
      '<div class="script-version-row"><div><b>' + esc(row.title) + '</b><small>' +
      esc((row.created_at || '').slice(0, 16).replace('T', ' ')) + '</small></div>' +
      '<button class="ghost-btn" type="button" data-script-report="' + Number(row.id) + '">查看成稿</button></div>').join('')
      : (state.title ? '<p>这个选题还没有成稿。</p>' : '');
    versions.querySelectorAll('[data-script-report]').forEach(button => {
      button.onclick = () => openArchivedScript(Number(button.dataset.scriptReport), state);
    });
    $('#scriptWriteSubmit').disabled = !state.title || !state.reviewedSources;
  } catch {
    if (current()) setScriptFeedback('scriptWriteFeedback', '资料读取失败，请重新核对。', true);
  } finally {
    if (current()) $('#scriptCheckContext').disabled = false;
  }
}

const SCRIPT_PHASES = [
  ['checking', '核对素材', '正在核对选题、运营资料和已有成稿。'],
  ['writing', '撰写口播', '正在按写作要求生成正文和拍摄建议。'],
  ['saving', '保存报告', '正在整理 Markdown 并保存到创作成果。'],
];

async function requestScript(state, onPhase) {
  const response = await fetch('/api/tasks/run', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'application/x-ndjson' },
    body: JSON.stringify({
      key: 'write_by_topic', owner_id: state.ownerId,
      params: { topic_id: state.topicId, expect_topic: Boolean(state.topicId), topic: state.title, profile_id: state.profileId,
        angle: state.angle, reference_post_id: state.referenceId, requirements: state.draft,
        tone: state.tone, rewrite: state.rewrite, reviewed_sources: state.reviewedSources },
    }),
  });
  if (!response.headers.get('Content-Type')?.includes('application/x-ndjson')) return response.json();
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let pending = '';
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) return null;
      pending += decoder.decode(value, { stream: true });
      const lines = pending.split('\n');
      pending = lines.pop();
      for (const line of lines) {
        if (!line.trim()) continue;
        const event = JSON.parse(line);
        if (event.result) return event.result;
        if (event.phase) onPhase(event.phase);
      }
    }
  } finally { reader.releaseLock(); }
}

function renderScriptPhase(phase) {
  const current = SCRIPT_PHASES.findIndex(([key]) => key === phase);
  if (current < 0) return;
  scriptDialog().querySelectorAll('[data-script-phase]').forEach((item, index) => {
    const state = index < current ? 'complete' : index === current ? 'active' : 'waiting';
    item.dataset.state = state;
    item.querySelector('small').textContent = { complete: '已完成', active: '进行中', waiting: '待处理' }[state];
    if (index === current) item.setAttribute('aria-current', 'step');
    else item.removeAttribute('aria-current');
  });
  $('#scriptProgressMessage').textContent = SCRIPT_PHASES[current][2];
}

async function runScriptDraft(state) {
  const active = () => SCRIPT_WORKBENCH.current === state && scriptDialog().open;
  const key = JSON.stringify([state.ownerId, state.topicId, state.title, state.profileId,
    state.draft, state.angle, state.tone, state.referenceId, state.rewrite, state.reviewedSources]);
  let job = SCRIPT_WORKBENCH.pending.get(key);
  if (!job) {
    job = { started: performance.now(), phase: 'checking' };
    SCRIPT_WORKBENCH.pending.set(key, job);
    job.task = requestScript(state, phase => { job.phase = phase; job.onPhase?.(phase); });
  }
  scriptView('文案生成中', '<section class="script-progress" aria-labelledby="scriptProgressTopic">' +
    '<div class="script-progress-heading"><h3 id="scriptProgressTopic">' + esc(state.title) + '</h3>' +
    '<span id="scriptElapsed" class="script-elapsed" aria-hidden="true"></span></div>' +
    '<ol class="script-stages" aria-label="生成步骤">' +
    SCRIPT_PHASES.map(([phase, label]) => '<li data-script-phase="' + phase + '"><b>' + label + '</b><small></small></li>').join('') +
    '</ol><p id="scriptProgressMessage" class="script-progress-message" role="status"></p>' +
    '<footer class="script-progress-footer"><p>完成后可在「创作成果」查看。</p>' +
    '<button class="ghost-btn" type="button" id="scriptContinueBackground">返回工作台</button></footer></section>', 'progress');
  $('#scriptDialogTitle').focus();
  $('#scriptContinueBackground').onclick = () => scriptDialog().close();
  job.onPhase = phase => { if (active()) renderScriptPhase(phase); };
  renderScriptPhase(job.phase);
  const showElapsed = () => {
    if (!active()) return;
    const seconds = Math.floor((performance.now() - job.started) / 1000);
    $('#scriptElapsed').textContent = seconds ? seconds + ' 秒' : '';
  };
  showElapsed();
  const interval = setInterval(showElapsed, 1000);
  try {
    const response = await job.task;
    if (!response?.ok || response.status === 'error' || !response.data?.report_document?.markdown) {
      throw Error(response?.error === 'WORKSPACE_CHANGED' ? '工作区已切换，请重新打开写稿窗口。'
        : response?.data?.body || '未能生成完整报告，请重试。');
    }
    if ($('#sec-home.active')) loadHome(0);
    if (active()) showScriptReport({ title: response.data.title || state.title, id: response.data.report_id,
      ref_id: state.topicId, payload: response.data, engine: response.engine }, state);
  } catch (error) {
    if (active()) {
      openWriteModal(state.topicId, state.title, { ...state, requirements: state.draft });
      setScriptFeedback('scriptWriteFeedback', error.message || '生成失败，请重试。', true);
    }
  } finally {
    clearInterval(interval);
    if (SCRIPT_WORKBENCH.pending.get(key) === job) SCRIPT_WORKBENCH.pending.delete(key);
  }
}

async function openArchivedScript(id, back = null) {
  const dialog = scriptDialog();
  const wasOpen = dialog.open;
  const route = location.hash;
  try {
    const { report } = await api('/api/reports/' + id);
    if (back && (!dialog.open || SCRIPT_WORKBENCH.current !== back)) return;
    if ((wasOpen && !dialog.open) || location.hash !== route) return;
    if (report?.kind !== 'script') throw Error();
    showScriptReport(report, back);
  } catch {
    if (back && dialog.open) setScriptFeedback('scriptWriteFeedback', '成稿读取失败，请重试。', true);
    else toast('成稿读取失败，请重试。');
  }
}

function showScriptReport(report, back = null) {
  const payload = report.payload || {};
  const doc = payload.report_document;
  if (!doc?.markdown) return toast('这份历史成稿没有 Markdown 报告');
  const sections = doc.sections || [];
  const filename = '选题创作报告.md';
  const topic = payload.topic || report.title;
  const refs = payload.references || [];
  const notes = ['rule', 'local'].includes(report.engine) ? [] : (payload.evidence_notes || []);
  const annotations = new Map(notes.filter(note => note && (note.use || note.limit)).map(note => [String(note.ref_id), note]));
  const cited = refs.filter(ref => annotations.has(String(ref.id)));
  const supplied = refs.filter(ref => !annotations.has(String(ref.id)));
  SCRIPT_WORKBENCH.current = { report };
  scriptView(filename, '<div class="script-report">' +
    '<div class="script-report-tools"><button class="ghost-btn" type="button" id="scriptFocus" aria-pressed="false">专注阅读</button>' +
    '<button class="ghost-btn" type="button" id="scriptCopy">复制全文</button>' +
    '<button class="ghost-btn" type="button" id="scriptDownload">下载原文件</button>' +
    '<form id="scriptVideoForm" method="post" target="_blank" rel="noopener noreferrer">' +
    '<input type="hidden" name="payload"><button class="primary-btn" type="submit" id="scriptVideo" disabled>转到视频生成</button></form></div>' +
    '<p class="script-feedback" id="scriptReportFeedback" role="status"></p>' +
    '<div class="script-report-detail"><div class="script-report-summary"><h3>' + esc(topic) + '</h3>' +
    '<p>' + (payload.legacy ? '历史稿件 · 已保留原文' : ['rule', 'local'].includes(report.engine)
      ? '本地规则提纲 · 补齐正文并核对素材后可发布' : '已保存到创作成果') + '</p>' +
    (payload.angle ? '<p>切入角度 · ' + esc(payload.angle) + '</p>' : '') +
    scriptReferenceList(cited, '成稿引用 · ' + cited.length + ' 条', annotations) +
    scriptReferenceList(supplied, (cited.length ? '其他参考作品' : '参考作品') + ' · ' + supplied.length + ' 条', annotations) +
    '</div><div class="script-report-actions"><button class="ghost-btn" type="button" id="scriptNewVersion">再写一版</button>' +
    (report.ref_id ? '<button class="ghost-btn" type="button" id="scriptOriginalTopic">查看原选题</button>' : '') +
    (back ? '<button class="ghost-btn" type="button" id="scriptBackWrite">返回写稿</button>' : '') +
    '</div></div><nav class="script-report-sections" aria-label="报告章节">' +
    ['显示全文', ...sections.map(section => section.title)].map((label, i) =>
      '<button type="button" data-script-section="' + i + '" aria-pressed="' + (i === 0) + '">' + esc(label) + '</button>').join('') +
    '</nav><article class="report-readable script-report-paper" id="scriptReportPaper"></article></div>', 'report');
  const buttons = [...scriptDialog().querySelectorAll('[data-script-section]')];
  const render = index => {
    buttons.forEach((button, i) => button.setAttribute('aria-pressed', String(i === index)));
    const section = sections[index - 1];
    $('#scriptReportPaper').innerHTML = section ? reportSection(payload, section) : reportText(doc.markdown);
  };
  render(0);
  buttons.forEach((button, i) => button.onclick = () => render(i));
  $('#scriptDownload').onclick = () => downloadMarkdown(filename, doc.markdown);
  $('#scriptCopy').onclick = async () => {
    try {
      await navigator.clipboard.writeText(doc.markdown);
      setScriptFeedback('scriptReportFeedback', '已复制 Markdown 全文。');
    } catch { setScriptFeedback('scriptReportFeedback', '复制失败，可下载 Markdown 原文件。', true); }
  };
  $('#scriptFocus').onclick = event => {
    const focus = scriptDialog().classList.toggle('is-reading');
    event.currentTarget.setAttribute('aria-pressed', String(focus));
    event.currentTarget.textContent = focus ? '退出专注阅读' : '专注阅读';
  };
  $('#scriptNewVersion').onclick = () => openWriteModal(Number(report.ref_id) || 0, topic, {
    profileId: payload.profile_id, angle: payload.angle, requirements: payload.requirements, tone: payload.tone,
    referenceId: payload.reference_post_id, rewrite: true, origin: report,
  });
  $('#scriptBackWrite')?.addEventListener('click', () => openWriteModal(back.topicId, back.title, { ...back, requirements: back.draft }));
  $('#scriptOriginalTopic')?.addEventListener('click', () => {
    scriptDialog().close();
    openTopicDetail(Number(report.ref_id));
  });
  prepareVideoHandoff(report.id);
  $('#scriptDialogTitle').focus();
}

async function prepareVideoHandoff(reportId) {
  const expected = SCRIPT_WORKBENCH.current;
  const form = $('#scriptVideoForm');
  const button = $('#scriptVideo');
  let data;
  try {
    data = await api('/api/workspace/v1/scripts/' + Number(reportId) + '/video-import');
    if (!scriptDialog().open || SCRIPT_WORKBENCH.current !== expected) return;
    if (data.ok && data.url) {
      form.action = data.url;
      form.elements.payload.value = JSON.stringify(data.payload);
    }
  } catch { /* 交接入口保留重试提示。 */ }
  if (!scriptDialog().open || SCRIPT_WORKBENCH.current !== expected) return;
  button.disabled = false;
  form.onsubmit = async event => {
    const adapter = window.mediaWorkbenchIntegrations?.videoWorkbench;
    const useAdapter = typeof adapter?.importScript === 'function';
    if (data?.ok && data.payload?.script && data.url && !useAdapter) return;
    event.preventDefault();
    if (!data?.ok || !data.payload?.script) {
      setScriptFeedback('scriptReportFeedback', '转交数据读取失败，请重试。', true);
      button.disabled = true;
      prepareVideoHandoff(reportId);
      return;
    }
    if (!useAdapter) {
      setScriptFeedback('scriptReportFeedback', '请在「连接设置 → 视频生成」填写目标站点的导入地址。');
      return;
    }
    button.disabled = true;
    try {
      await adapter.importScript(data.payload);
      if (SCRIPT_WORKBENCH.current === expected) setScriptFeedback('scriptReportFeedback', '视频工作台已接收口播稿。');
    } catch {
      if (SCRIPT_WORKBENCH.current === expected) setScriptFeedback('scriptReportFeedback', '视频工作台接收失败，请重试。', true);
    } finally { button.disabled = false; }
  };
}

function initScriptWorkbench() {
  const dialog = scriptDialog();
  $('#scriptDialogClose').onclick = () => dialog.close();
  dialog.addEventListener('close', () => {
    if (!dialog.open) SCRIPT_WORKBENCH.current = null;
  });
}
