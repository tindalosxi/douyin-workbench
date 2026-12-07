const SYSTEM_SETTINGS = {
  contract: null, workspaceId: null, request: 0, taskRequest: 0,
  rows: [], selected: new Set(), busy: false,
  connectionRequest: 0, localAdmin: false,
};
const ADMIN_SURFACE = /^\/admin(?:\/|$)/.test(location.pathname);

async function initSystemSettings(identity) {
  if (!ADMIN_SURFACE) return;
  const localAdmin = identity?.mode === 'local-test' && identity?.full_workbench === true;
  if (!localAdmin && (identity?.mode !== 'host' || identity.role !== 'admin')) return;
  const contract = localAdmin
    ? {
        schema: 'lct.host-contract.v1', role: 'admin',
        operations: [
          { key: 'list_backups', status: 'available' },
          { key: 'create_backup', status: 'available' },
          { key: 'restore_backup', status: 'available' },
          { key: 'read_operations', status: 'available' },
          { key: 'list_operational_tasks', status: 'available' },
          { key: 'export_canvas_tasks', status: 'available' },
          { key: 'delete_task_records', status: 'available' },
          { key: 'read_connections', status: 'available' },
          { key: 'update_connections', status: 'available' },
          { key: 'test_model_connection', status: 'available' },
        ],
      }
    : await api('/api/workspace/v1/host-contract', {signal: AbortSignal.timeout(8000)});
  if (contract.schema !== 'lct.host-contract.v1' || contract.role !== 'admin') return;
  SYSTEM_SETTINGS.contract = contract;
  SYSTEM_SETTINGS.localAdmin = localAdmin;
  SYSTEM_SETTINGS.workspaceId = identity.workspace_id;
  $('#sideSystemSettings').hidden = false;
  const toggle = $('#toggleSettingsNav');
  toggle.onclick = () => {
    const nav = $('#systemSettingsNav');
    nav.hidden = !nav.hidden;
    toggle.setAttribute('aria-expanded', String(!nav.hidden));
    toggle.setAttribute('aria-label', nav.hidden ? '展开设置导航' : '收起设置导航');
  };
  $('#refreshSystemSettings').onclick = () => void loadSystemStatus();
  $('#systemBackupNow').onclick = () => void createSystemBackup();
  $('#systemBackupCopyForm').onsubmit = event => { event.preventDefault(); void saveSystemBackupCopy(); };
  $('#refreshSystemBackups').onclick = () => void loadSystemBackups();
  $('#refreshSystemUsers').onclick = () => void loadSystemUsers();
  $('#systemUserForm').onsubmit = event => { event.preventDefault(); void createSystemUser(event.currentTarget); };
  $('#systemBackupDrill').onclick = () => void runSystemDrill();
  $('#refreshSystemMonitor').onclick = () => void loadSystemMonitor();
  $('#systemAlertForm').onsubmit = event => { event.preventDefault(); void saveSystemAlertConfig(event.currentTarget); };
  $('#systemAlertTest').onclick = () => void testSystemAlert();
  $('#systemAlertCheck').onclick = () => void checkSystemAlerts();
  $('#systemCiRun').onclick = () => void runSystemCi();
  $('#systemRestartServer').onclick = () => void restartSystemServer();
  $('#refreshSystemCi').onclick = () => void loadSystemCi();
  if (hasSystemOperation('list_operational_tasks')) {
    $('#systemTaskControls').innerHTML = systemTaskControls();
    $('#refreshSystemTasks').onclick = () => void loadSystemTasks();
    $('#systemTaskFilter').onchange = () => {
      SYSTEM_SETTINGS.selected.clear();
      void loadSystemTasks();
    };
    $('#systemTaskImport').onclick = () => void importSystemTasks();
    $('#systemTaskDelete').onclick = () => void deleteSystemTasks();
    $('#systemUpstreamSearch').onsubmit = event => {
      event.preventDefault();
      SYSTEM_SETTINGS.selected.clear();
      if ($('#systemUpstreamId').value.trim()) $('#systemTaskFilter').value = 'all';
      void loadSystemTasks();
    };
  } else {
    $('#refreshSystemTasks').hidden = true;
    $('#systemTaskControls').textContent = '任务记录接口待接入。';
  }
}

function hasSystemOperation(key) {
  return SYSTEM_SETTINGS.contract.operations.some(item => item.key === key && item.status === 'available');
}

function loadSystemSettings(section) {
  if (!SYSTEM_SETTINGS.contract) return;
  const panels = [...$('#sec-system-settings').querySelectorAll('[data-system-content]')];
  const active = panels.some(panel => panel.dataset.systemContent === section) ? section
    : SYSTEM_SETTINGS.localAdmin ? 'backup' : 'tasks';
  for (const panel of panels) panel.hidden = panel.dataset.systemContent !== active;
  for (const link of $('#systemSettingsNav').querySelectorAll('[data-system-panel]')) {
    if (link.dataset.systemPanel === active) {
      link.setAttribute('aria-current', 'page');
      link.closest('details').open = true;
    }
    else link.removeAttribute('aria-current');
  }
  if (active !== 'tasks' && $('#compactModal').classList.contains('on')) closeCompactRead();
  if (active === 'backup') void loadSystemBackups();
  if (active === 'monitor') void loadSystemMonitor();
  if (active === 'deploy') { void loadSystemCi(); void loadSystemCloud(); }
  if (active === 'users') void loadSystemUsers();
  if (active === 'status') void loadSystemStatus();
  if (active === 'tasks' && hasSystemOperation('list_operational_tasks')) void loadSystemTasks();
  if (active === 'models' || active === 'relays') void loadSystemConnections(active);
}

const ADMIN_CONNECTIONS_API = '/api/workspace/v1/admin/connections';
const ENABLE_CHOICES = [['1', '开启'], ['0', '关闭']];
const RELAY_PORTALS = {
  'TikHub': ['https://user.tikhub.io/dashboard/add-credit', 'TikHub 充值 / 控制台'],
  'DataXAPI': ['https://dataxapi.com/zh/console/', 'DataXAPI 控制台 / 充值'],
  'OKData': ['https://okdata.online/console/', 'OKData 控制台 / 充值'],
  '数井 Wellbyte': ['https://www.wellbyte.net/console', 'Wellbyte 控制台 / 充值'],
};
function relayPortal(title) {
  const item = RELAY_PORTALS[title];
  if (!item) return '';
  return '<a class="link-btn" href="' + esc(item[0]) + '" target="_blank" rel="noopener noreferrer">' + esc(item[1]) + ' ↗</a>';
}
const CONNECTION_SECTIONS = {
  models: [
    ['执行引擎', [
      ['executor_mode', '执行方式', [['auto', '自动选择'], ['codex', '优先 Codex'], ['llm', '优先自定义模型'], ['local', '本地规则']]],
    ]],
    ['文本模型', [
      ['llm_base_url', 'API 地址（HTTPS）'],
      ['llm_model', '文本模型 ID'],
      ['llm_api_key', 'API Key', 'model'],
    ]],
    ['视觉模型', [
      ['llm_vision_base_url', '视觉 API 地址（选填）'],
      ['llm_vision_model', '视觉模型 ID（选填）'],
      ['llm_vision_api_key', '视觉 API Key', 'vision'],
    ], '地址留空时沿用文本模型连接。填写独立地址时，请配置对应密钥。模型 ID 留空时沿用文本模型 ID。'],
    ['语音转写', [
      ['asr_provider', '转写方式', [['auto', '沿用现有转写'], ['aliyun', '阿里云百炼']]],
      ['asr_aliyun_base_url', '百炼 API 地址（以 /compatible-mode/v1 结尾）'],
      ['asr_aliyun_api_key', '百炼 API Key', 'asr_aliyun'],
    ], '用于多条提取和缺口播补提。选择阿里云百炼后使用 Qwen3-ASR-Flash。'],
  ],
  relays: [
    ['默认数据来源', [
      ['keyword_search_source', '关键词搜索优先使用', [['auto', '自动（TikHub 优先）'], ['cdp', '浏览器'], ['tikhub', 'TikHub'], ['dataxapi', 'DataXAPI'], ['okdata', 'OKData']]],
      ['media_provider', '评论与播放量优先使用', [['dataxapi', 'DataXAPI'], ['okdata', 'OKData']]],
    ], '关键词搜索默认优先 TikHub；TikHub 未启用或额度不足时，再按 DataXAPI / OKData / CDP 回退。评论与播放量暂不支持 TikHub，仍使用 DataXAPI 或 OKData。'],
    ['TikHub', [
      ['relay_base', '数据接口', [['', '未选用'], ['https://api.tikhub.io', 'TikHub 官方接口']]],
      ['relay_key', 'API Key', 'tikhub'],
      ['relay_search_fallback', '启用 TikHub 搜索', ENABLE_CHOICES],
      ['relay_enabled', '启用通用详情补量', ENABLE_CHOICES],
    ]],
    ['DataXAPI', [['dataxapi_enabled', '启用 DataXAPI', ENABLE_CHOICES], ['dataxapi_api_key', 'API Key', 'dataxapi']]],
    ['OKData', [['okdata_enabled', '启用 OKData', ENABLE_CHOICES], ['okdata_api_key', 'API Key', 'okdata']]],
    ['数井 Wellbyte', [['wellbyte_enabled', '启用 Wellbyte', ENABLE_CHOICES], ['wellbyte_api_key', 'API Key', 'wellbyte']],
      '用于采集音乐榜和关联视频。'],
  ],
};

function connectionField([key, label, kind], data) {
  const id = 'systemConnection-' + key;
  const value = data.values[key] || '';
  let control;
  if (Array.isArray(kind)) {
    let options = key === 'relay_base' && value === 'legacy' ? [...kind, ['legacy', '原有自定义线路']] : kind;
    if (key === 'relay_base' && value && !options.some(([valueId]) => valueId === value)) {
      let host = value;
      try { host = new URL(value).host || value; } catch (error) { /* 保留原值 */ }
      options = [...options, [value, '当前自定义地址（' + host + '）']];
    }
    control = '<select id="' + id + '" name="' + key + '">' + options.map(([valueId, name]) =>
      '<option value="' + esc(valueId) + '"' + (value === valueId ? ' selected' : '') + '>' + esc(name) + '</option>'
    ).join('') + '</select>';
  } else if (kind) {
    const saved = data.configured[kind];
    const inherited = kind === 'wellbyte' && data.wellbyte_environment_key;
    const state = saved ? '已配置，留空保留' : inherited ? '使用服务环境密钥' : '未配置';
    control = '<input type="password" autocomplete="new-password" maxlength="2048" data-connection-secret id="' + id
      + '" name="' + key + '" placeholder="' + state + '">'
      + (saved ? '<label class="system-connection-clear"><input type="checkbox" data-clear-connection-key="' + key
        + '">清除已保存的密钥</label>' : '');
  } else {
    const isUrl = key.endsWith('_base_url');
    control = '<input type="' + (isUrl ? 'url' : 'text') + '" id="' + id + '" name="' + key
      + '" maxlength="' + (isUrl ? 2048 : 160) + '" value="' + esc(value) + '">';
  }
  return '<div class="system-connection-field"><label for="' + id + '">' + label + '</label>' + control + '</div>';
}

function connectionForm(target, section, data, feedback = '') {
  const canSave = hasSystemOperation('update_connections');
  const canTest = section === 'models' && hasSystemOperation('test_model_connection');
  const groups = CONNECTION_SECTIONS[section].map(([title, fields, description], index) => {
    const portal = section === 'relays' ? relayPortal(title) : '';
    const note = [description, portal].filter(Boolean).join(' · ');
    return '<fieldset' + (note ? ' aria-describedby="connection-note-' + section + index + '"' : '') + '><legend>' + esc(title) + '</legend>'
      + (section === 'models' && index === 0 ? '<p class="system-connection-note" data-engine-note></p>' : '')
      + (note ? '<p class="system-connection-note" id="connection-note-' + section + index + '">' + note + '</p>' : '')
      + '<div class="system-connections-grid">'
      + fields.map(field => connectionField(field, data)).join('') + '</div></fieldset>';
  });
  const fields = section === 'models'
    ? groups[0] + (data.values.codex_model ? '<details class="system-model-options" data-codex-override>'
      + '<summary>现有 Codex 模型覆盖</summary><p class="system-connection-note">清空并保存后恢复 CLI 默认模型。</p>'
      + connectionField(['codex_model', '当前模型覆盖'], data) + '</details>' : '')
      + '<details class="system-model-options" data-custom-models><summary>自定义备用模型</summary>'
      + groups.slice(1, 3).join('') + '</details>' + groups[3]
    : groups.join('');
  target.innerHTML = '<form method="post" novalidate class="system-connections">'
    + fields
    + '<div class="system-connection-actions">'
    + (canSave ? '<button type="submit" class="primary-btn">保存设置</button>' : '')
    + (canTest ? '<button type="button" class="ghost-btn" data-test-model>测试文本连接</button>' : '')
    + '<span role="status" class="muted">' + esc(feedback) + '</span></div></form>';
  const form = target.querySelector('form');
  const status = form.querySelector('[role=status]');
  const save = form.querySelector('[type=submit]');
  const test = form.querySelector('[data-test-model]');
  if (!canSave) form.querySelectorAll('input, select').forEach(field => { field.disabled = true; });
  if (section === 'models') {
    const engine = form.elements.executor_mode;
    const custom = form.querySelector('[data-custom-models]');
    const override = form.querySelector('[data-codex-override]');
    const notes = {
      auto: '优先使用运行工作台的机器上的 Codex CLI，失败后尝试已配置的备用模型。',
      codex: '使用运行工作台的机器上的 Codex CLI、现有登录和默认模型。',
      llm: '按下方地址和模型配置调用自定义 API。',
      local: '使用工作台内置规则，无需配置模型。',
    };
    const updateMode = () => {
      const mode = engine.value;
      form.querySelector('[data-engine-note]').textContent = notes[mode];
      custom.hidden = mode === 'local';
      custom.open = mode === 'llm';
      custom.querySelector('summary').textContent = mode === 'llm' ? '自定义 API 配置' : '自定义备用模型';
      custom.querySelectorAll('input,select').forEach(field => { field.disabled = !canSave || custom.hidden; });
      if (override) {
        override.hidden = !['auto', 'codex'].includes(mode);
        override.querySelector('input').disabled = !canSave || override.hidden;
      }
      if (test) test.hidden = mode !== 'llm';
    };
    engine.onchange = updateMode;
    updateMode();
  }
  form.onsubmit = async event => {
    event.preventDefault();
    if (!canSave || save.disabled) return;
    const changes = {};
    for (const field of form.querySelectorAll('[name]')) {
      if (field.disabled) continue;
      const value = field.value.trim();
      if (field.hasAttribute('data-connection-secret')) {
        if (value) changes[field.name] = value;
      } else if (value !== data.values[field.name]) changes[field.name] = value;
    }
    form.querySelectorAll('[data-clear-connection-key]:checked:not(:disabled)').forEach(input => {
      changes[input.dataset.clearConnectionKey] = '';
    });
    if (!Object.keys(changes).length) { status.textContent = '暂无修改。'; return; }
    save.disabled = true;
    if (test) test.disabled = true;
    status.textContent = '正在保存…';
    try {
      const saved = await post(ADMIN_CONNECTIONS_API, {changes});
      if (!saved.ok) {
        if (saved.error === 'INVALID_MODEL_URL' || saved.error === 'INVALID_VISION_URL') {
          form.querySelector('[data-custom-models]').open = true;
          form.elements[saved.error === 'INVALID_VISION_URL' ? 'llm_vision_base_url' : 'llm_base_url'].focus();
        }
        status.textContent = ({
          INVALID_MODEL_URL: '模型地址须为 HTTPS，且不能包含登录信息、查询参数或片段。',
          INVALID_VISION_URL: '视觉 API 地址须为 HTTPS，或留空沿用文本模型连接。',
          INVALID_ASR_URL: '请填写阿里云百炼的 HTTPS 兼容 API 地址。',
          ASR_CONNECTION_REQUIRED: '启用阿里云转写时，请同时配置 API 地址和密钥。',
          SELECT_TIKHUB_ENDPOINT: '先选择 TikHub 官方接口，再修改其密钥和开关。',
          INVALID_CONNECTION_SETTINGS: '请检查模型名称和各项配置。',
        })[saved.error] || '保存失败，请重试。';
        return;
      }
      if (form.isConnected) {
        const restoreFocus = document.activeElement === save || document.activeElement === document.body;
        connectionForm(target, section, saved, '设置已保存。');
        if (restoreFocus && !target.closest('[hidden]')) target.querySelector('[type=submit]')?.focus({preventScroll: true});
      }
    } catch {
      status.textContent = '保存失败，请重试。';
    } finally {
      save.disabled = false;
      if (test) test.disabled = false;
    }
  };
  if (test) test.onclick = async () => {
    test.disabled = true;
    if (save) save.disabled = true;
    status.textContent = '正在测试模型…';
    try {
      const result = await post(ADMIN_CONNECTIONS_API + '/test-model', {});
      status.textContent = result.ok ? '模型连接正常。'
        : result.error === 'MODEL_KEY_MISSING' ? '请先保存模型 API Key。' : '连接失败，请核对地址、密钥和模型 ID。';
    } catch {
      status.textContent = '连接失败，请稍后重试。';
    } finally {
      test.disabled = false;
      if (save) save.disabled = false;
    }
  };
}

async function loadSystemConnections(section) {
  const target = $(section === 'models' ? '#systemModelConnections' : '#systemRelayConnections');
  const request = ++SYSTEM_SETTINGS.connectionRequest;
  if (!hasSystemOperation('read_connections')) {
    target.textContent = '连接设置待接入。';
    return;
  }
  target.textContent = '正在读取连接设置…';
  try {
    const data = await api(ADMIN_CONNECTIONS_API);
    if (request !== SYSTEM_SETTINGS.connectionRequest) return;
    if (!data.ok) throw Error();
    connectionForm(target, section, data);
  } catch {
    if (request === SYSTEM_SETTINGS.connectionRequest) target.textContent = '连接设置读取失败，请重新打开面板。';
  }
}

async function loadSystemStatus() {
  const status = $('#systemSettingsStatus');
  const refresh = $('#refreshSystemSettings');
  const request = ++SYSTEM_SETTINGS.request;
  if (!hasSystemOperation('read_operations')) {
    status.textContent = '运维状态接口待接入。';
    refresh.hidden = true;
    return;
  }
  refresh.disabled = true;
  status.textContent = '正在读取运行状态…';
  try {
    const info = await api('/api/workspace/v1/admin/status');
    if (request !== SYSTEM_SETTINGS.request) return;
    if (info.schema !== 'lct.admin-status.v1') throw Error();
    const queue = info.queue || {};
    const counts = info.task_counts || {};
    const worker = queue.alive ? '工作线程正常' : queue.started ? '工作线程异常' : '工作线程未启动';
    const metrics = [['排队', counts.queued], ['运行中', counts.running], ['已完成', counts.done], ['失败', counts.error]];
    $('#systemQueue').innerHTML = '<div class="system-worker-state' + (queue.alive ? ' is-healthy' : '') + '">'
      + '<strong>' + worker + '</strong><a href="#system-settings-section/tasks">查看任务</a></div>'
      + '<dl class="system-status-metrics">' + metrics.map(([label, count]) =>
        '<div><dt>' + label + '</dt><dd>' + esc(Number.isInteger(count) ? count.toLocaleString('zh-CN') : '—') + '</dd></div>'
      ).join('') + '</dl>';
    status.textContent = '';
  } catch {
    if (request === SYSTEM_SETTINGS.request) status.textContent = '暂时无法读取运行状态，请刷新重试。';
  } finally {
    if (request === SYSTEM_SETTINGS.request) refresh.disabled = false;
  }
}

function systemTaskControls() {
  return '<div class="system-task-toolbar"><div class="system-task-query"><div class="system-task-actions">'
    + '<label for="systemTaskFilter">任务状态</label><select id="systemTaskFilter">'
    + '<option value="active">排队和运行中</option><option value="done">已完成</option>'
    + '<option value="error">失败</option><option value="all">全部</option></select></div>'
    + '<form id="systemUpstreamSearch" class="system-task-actions"><label for="systemUpstreamId">上游 ID</label>'
    + '<input type="search" id="systemUpstreamId" maxlength="80" placeholder="请求 ID 或任务 ID">'
    + '<button type="submit" class="ghost-btn">查询任务</button></form></div>'
    + '<div class="system-task-actions"><label><input id="systemTaskSelectAll" type="checkbox"> 全选当前页</label>'
    + '<button type="button" id="systemTaskImport" class="primary-btn" disabled>导入画布</button>'
    + '<button type="button" id="systemTaskDelete" class="danger-btn" disabled>删除</button></div></div>'
    + '<p id="systemTaskActionStatus" class="muted" role="status"></p>'
    + '<p id="systemTaskStatus" class="muted" role="status"></p>'
    + '<div id="systemTaskList" class="system-task-list" role="region" aria-label="任务记录" tabindex="0"></div>';
}

async function loadSystemTasks() {
  const filter = $('#systemTaskFilter');
  const list = $('#systemTaskList');
  const status = $('#systemTaskStatus');
  const selection = filter.value;
  const upstreamId = $('#systemUpstreamId').value.trim();
  const request = ++SYSTEM_SETTINGS.taskRequest;
  $('#refreshSystemTasks').disabled = true;
  status.textContent = '正在读取任务…';
  SYSTEM_SETTINGS.rows = [];
  syncSystemTaskSelection();
  list.replaceChildren();
  try {
    const query = new URLSearchParams({status: selection});
    if (upstreamId) query.set('upstream_id', upstreamId);
    const data = await api('/api/workspace/v1/admin/tasks?' + query);
    if (request !== SYSTEM_SETTINGS.taskRequest) return;
    if (data.error === 'INVALID_UPSTREAM_ID') {
      status.textContent = '请输入完整的上游请求 ID 或任务 ID。';
      return;
    }
    if (!data.ok) throw Error();
    const rows = data.rows || [];
    SYSTEM_SETTINGS.rows = rows;
    const eligible = new Set(rows.filter(row => ['done', 'error'].includes(row.status)).map(row => row.id));
    SYSTEM_SETTINGS.selected = new Set([...SYSTEM_SETTINGS.selected].filter(id => eligible.has(id)));
    status.textContent = rows.length ? '显示最近 ' + rows.length + ' 条任务。'
      : upstreamId ? '未找到与这个上游 ID 对应的任务。' : '当前筛选下暂无任务。';
    if (!rows.length) return syncSystemTaskSelection();
    const headers = ['选择', '任务 ID', '任务', '状态', '工作区', '耗时', '创建时间', '查看'];
    const body = rows.map(row => '<tr><td><input type="checkbox" aria-label="选择任务 #' + Number(row.id)
      + '" data-system-select="' + Number(row.id) + '"' + (eligible.has(row.id) ? '' : ' disabled')
      + '></td><td>#' + Number(row.id) + '</td><td>' + esc(row.title)
      + '</td><td><span class="system-task-state" data-state="' + esc(row.status) + '">'
      + esc(TASK_LOG_PHASES[row.status] || row.status) + '</span></td><td>'
      + esc(row.workspace_id ?? '—') + '</td><td>'
      + (row.elapsed_ms > 0 ? esc(formatTaskDuration(row.elapsed_ms)) : '—') + '</td><td>'
      + esc(formatTaskDate(row.created_at) || '—') + '</td><td><button type="button" class="link-btn" data-system-log="'
      + Number(row.id) + '">执行日志</button> <button type="button" class="link-btn" data-system-trace="'
      + Number(row.id) + '">链路</button></td></tr>').join('');
    list.innerHTML = '<table><thead><tr>' + headers.map(label => '<th scope="col">' + label + '</th>').join('')
      + '</tr></thead><tbody>' + body + '</tbody></table>';
    list.querySelectorAll('[data-system-select]').forEach(box => {
      box.onchange = () => {
        const id = Number(box.dataset.systemSelect);
        if (box.checked) SYSTEM_SETTINGS.selected.add(id);
        else SYSTEM_SETTINGS.selected.delete(id);
        syncSystemTaskSelection();
      };
    });
    $('#systemTaskSelectAll').onchange = event => {
      SYSTEM_SETTINGS.selected = event.target.checked ? new Set(eligible) : new Set();
      syncSystemTaskSelection();
    };
    syncSystemTaskSelection();
    list.querySelectorAll('[data-system-log]').forEach(button => {
      button.onclick = () => void openSystemTaskLog(Number(button.dataset.systemLog));
    });
    list.querySelectorAll('[data-system-trace]').forEach(button => {
      button.onclick = () => void openSystemTaskLog(Number(button.dataset.systemTrace), 'trace');
    });
  } catch {
    if (request === SYSTEM_SETTINGS.taskRequest) status.textContent = '任务记录读取失败，请刷新重试。';
  } finally {
    if (request === SYSTEM_SETTINGS.taskRequest) $('#refreshSystemTasks').disabled = false;
  }
}

function selectedCanvasTasks() {
  return SYSTEM_SETTINGS.rows.filter(row => SYSTEM_SETTINGS.selected.has(row.id)
    && row.status === 'done' && row.workspace_id === SYSTEM_SETTINGS.workspaceId).map(row => row.id);
}

function syncSystemTaskSelection() {
  const all = $('#systemTaskSelectAll');
  const count = SYSTEM_SETTINGS.selected.size;
  const eligible = SYSTEM_SETTINGS.rows.filter(row => ['done', 'error'].includes(row.status));
  const importCount = selectedCanvasTasks().length;
  const importButton = $('#systemTaskImport');
  const deleteButton = $('#systemTaskDelete');
  all.disabled = SYSTEM_SETTINGS.busy || !eligible.length;
  all.checked = eligible.length > 0 && count === eligible.length;
  all.indeterminate = count > 0 && count < eligible.length;
  importButton.textContent = '导入画布' + (importCount ? '（' + importCount + '）' : '');
  deleteButton.textContent = '删除' + (count ? '（' + count + '）' : '');
  importButton.disabled = SYSTEM_SETTINGS.busy || !importCount || !hasSystemOperation('export_canvas_tasks');
  deleteButton.disabled = SYSTEM_SETTINGS.busy || !count || !hasSystemOperation('delete_task_records');
  $('#systemTaskList').querySelectorAll('[data-system-select]').forEach(box => {
    box.checked = SYSTEM_SETTINGS.selected.has(Number(box.dataset.systemSelect));
    box.closest('tr').classList.toggle('is-selected', box.checked);
  });
}

async function importSystemTasks() {
  const ids = selectedCanvasTasks();
  if (!ids.length || SYSTEM_SETTINGS.busy) return;
  const status = $('#systemTaskActionStatus');
  SYSTEM_SETTINGS.busy = true;
  syncSystemTaskSelection();
  status.textContent = '正在准备画布素材…';
  try {
    const bundle = await post('/api/workspace/v1/admin/tasks/canvas-export', {task_ids: ids});
    if (bundle.schema !== 'lct.canvas-import.v1') throw Error();
    if (!bundle.items.length) {
      status.textContent = '选中的任务暂无可导入的已保存成果。';
      return;
    }
    const canvas = window.mediaWorkbenchIntegrations?.canvas;
    if (typeof canvas?.importTasks === 'function') {
      await canvas.importTasks(bundle);
      status.textContent = '已导入 ' + bundle.items.length + ' 个任务的成果。';
    } else {
      downloadText('画布导入包.json', JSON.stringify(bundle, null, 2), 'application/json;charset=utf-8');
      status.textContent = '已下载画布导入包。连接画布后可直接导入。';
    }
    if (bundle.skipped_ids.length) status.textContent += ' ' + bundle.skipped_ids.length + ' 项暂无可导入成果。';
  } catch {
    status.textContent = '画布导入失败，请重试。';
  } finally {
    SYSTEM_SETTINGS.busy = false;
    syncSystemTaskSelection();
  }
}

async function deleteSystemTasks() {
  const ids = [...SYSTEM_SETTINGS.selected];
  if (!ids.length || SYSTEM_SETTINGS.busy) return;
  if (!await confirmResultDelete('删除选中的 ' + ids.length + ' 条任务记录？',
    '将删除任务记录、执行日志和链路信息。已入库的素材、稿件和报告会保留。')) return;
  const status = $('#systemTaskActionStatus');
  SYSTEM_SETTINGS.busy = true;
  syncSystemTaskSelection();
  status.textContent = '正在删除任务记录…';
  try {
    const result = await post('/api/workspace/v1/admin/tasks/bulk-delete', {task_ids: ids});
    if (!result.ok) throw Error();
    result.deleted_ids.forEach(id => SYSTEM_SETTINGS.selected.delete(id));
    await loadSystemTasks();
    status.textContent = '已删除 ' + result.deleted_ids.length + ' 条任务记录。'
      + (result.skipped_ids.length ? ' 跳过 ' + result.skipped_ids.length + ' 条未结束或已移除的任务。' : '');
  } catch {
    status.textContent = '删除失败，请重试。';
  } finally {
    SYSTEM_SETTINGS.busy = false;
    syncSystemTaskSelection();
  }
}

const TRACE_LABELS = {
  route_evaluated: '评估可用线路', route_selected: '选择线路', route_failed: '线路未能完成',
  route_skipped: '跳过线路', request_sent: '开始发送请求', response_received: '收到响应头',
  response_processed: '响应读取完成', request_failed: '请求失败', process_started: '启动本地进程',
  process_returned: '本地进程返回', process_failed: '本地进程失败', result_validated: '核对响应结果',
  result_rejected: '响应内容不可用', result_saved: '保存结果',
};
const TRACE_FIELDS = {
  operation: '操作', method: '请求方法', timeout_seconds: '超时上限（秒）',
  http_status: 'HTTP 状态', upstream_request_id: '上游请求 ID', upstream_task_id: '上游任务 ID',
  upstream_header_request_id: '响应头请求 ID', span_id: '本次调用 ID',
  parent_span_id: '上级调用 ID', elapsed_ms: '耗时（毫秒）', exit_code: '退出码',
  category: '原因类别', stage: '失败阶段', bytes: '字节数',
  has_output: '包含有效输出',
};
const TRACE_TIME = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', second: '2-digit',
  fractionalSecondDigits: 3, hourCycle: 'h23',
});

function traceTimelineHtml(trace) {
  const rows = [...(trace.log?.events || []), ...(trace.calls || [])]
    .sort((a, b) => Date.parse(a.created_at) - Date.parse(b.created_at));
  if (!rows.length) return '<p class="muted">暂无历史事件。</p>';
  return '<h3>事件时间线 <small class="muted">北京时间</small></h3>'
    + (!trace.calls?.length ? '<p class="muted">这次任务暂无请求级记录。</p>' : '')
    + (trace.calls_truncated || trace.log?.truncated ? '<p class="muted">仅显示最近的事件。</p>' : '')
    + '<ol class="trace-timeline">' + rows.map(row => {
      const fields = Object.entries(row.metadata || {}).filter(([key, value]) => TRACE_FIELDS[key] && value != null);
      const time = Date.parse(row.created_at);
      const failure = row.phase === 'error' || /(?:failed|rejected)$/.test(row.event || '');
      return '<li' + (failure ? ' class="trace-failure"' : '') + '><div class="trace-event-head"><strong>'
        + esc(TRACE_LABELS[row.event] || TASK_LOG_PHASES[row.phase] || '状态更新') + '</strong><time datetime="'
        + esc(row.created_at) + '">' + (Number.isFinite(time) ? TRACE_TIME.format(time) : '—') + '</time></div>'
        + (row.detail ? '<p>' + esc(reportSummary(row.detail)) + '</p>' : '') + (fields.length ? '<dl>' + fields.map(([key, value]) =>
          '<div><dt>' + TRACE_FIELDS[key] + '</dt><dd>' + reportEsc(Array.isArray(value) ? value.join(' → ')
            : typeof value === 'boolean' ? (value ? '是' : '否') : value) + '</dd></div>').join('') + '</dl>' : '') + '</li>';
    }).join('') + '</ol>';
}

function systemTraceHtml(trace, lookups) {
  const task = trace.task;
  const firstQueue = trace.log?.events?.find(event => event.phase === 'queued');
  const firstStart = trace.log?.events?.find(event => event.phase === 'running');
  const waited = Date.parse(firstStart?.created_at) - Date.parse(firstQueue?.created_at);
  const related = (rows, empty) => rows.length ? '<ul class="list">' + rows.map(row =>
    '<li><button type="button" class="link-btn" data-trace-run="' + Number(row.id) + '">#' + Number(row.id) + ' '
    + esc(row.title) + '</button> · ' + esc(TASK_LOG_PHASES[row.status] || row.status) + '</li>').join('') + '</ul>'
    : '<p class="muted">' + empty + '</p>';
  const info = [
    ['任务', task.title], ['状态', TASK_LOG_PHASES[task.status] || task.status],
    ['工作区', task.workspace_id ?? '—'],
    ['首次排队', formatTaskDuration(waited) || '—'],
    ['执行耗时', task.elapsed_ms > 0 ? formatTaskDuration(task.elapsed_ms) : '—'],
  ];
  return '<div class="kv trace-summary">' + info.map(([label, value]) =>
    '<div><div class="k">' + esc(label) + '</div><div class="v">' + esc(value) + '</div></div>').join('') + '</div>'
    + '<details class="trace-relations"><summary>上游任务（' + Number(Boolean(trace.parent)) + '）</summary>'
    + related(trace.parent ? [trace.parent] : [], '暂无上游关联记录。')
    + '</details><details class="trace-relations"><summary>下游任务（' + trace.children.length + '）</summary>'
    + related(trace.children, '暂无下游关联记录。')
    + (trace.children_truncated ? '<p class="muted">显示最近 20 条下游任务。</p>' : '') + '</details>'
    + upstreamCallsHtml(trace.calls || [], lookups)
    + traceTimelineHtml(trace);
}

function upstreamLookupText(receipt) {
  if (!receipt) return '';
  if (receipt.ok) {
    const status = ({in_progress: '处理中', settled: '已结算', released: '已释放预扣'})[receipt.status] || receipt.status;
    return [status, receipt.result_status, receipt.charged != null ? '扣费 ' + receipt.charged : '扣费待确认']
      .filter(value => value != null).join(' · ');
  }
  return ({
    UPSTREAM_KEY_MISSING: '工作台未配置查询密钥。',
    UPSTREAM_ACCESS_DENIED: '当前密钥没有查询权限。',
    UPSTREAM_RECORD_NOT_FOUND: '上游未找到记录，请核对调用账号或是否进入执行。',
    UPSTREAM_RATE_LIMIT: '上游查询限流，请稍后再试。',
  })[receipt.error] || '暂时无法读取上游记录，请稍后再试。';
}

function upstreamCallsHtml(calls, lookups) {
  const latest = new Map();
  for (const row of calls) {
    const meta = row.metadata || {};
    if (meta.span_id && ['request_sent', 'response_received', 'response_processed', 'request_failed'].includes(row.event)) {
      latest.set(meta.span_id, row);
    }
  }
  if (!latest.size) return '';
  const rows = [...latest.values()];
  const idCell = value => value
    ? '<code>' + esc(value) + '</code> <button type="button" class="link-btn" data-copy-upstream="'
      + esc(value) + '">复制</button>'
    : '未返回';
  const headers = ['时间（北京时间）', '操作', 'HTTP', '上游请求 ID', '上游任务 ID', '查询'];
  return '<details class="trace-relations" open><summary>上游调用（' + rows.length + '）</summary>'
    + '<div class="system-task-list"><table><thead><tr>'
    + headers.map(label => '<th scope="col">' + esc(label) + '</th>').join('')
    + '</tr></thead><tbody>' + rows.map(row => {
      const meta = row.metadata;
      const span = esc(meta.span_id);
      const lookup = lookups.get(meta.span_id);
      const canLookup = meta.provider === 'OKData' && meta.host === 'api.okdata.online'
        && !meta.response_host && meta.upstream_request_id && ['response_processed', 'request_failed'].includes(row.event);
      const action = canLookup ? '<button type="button" class="link-btn" data-upstream-lookup="' + span
        + '"' + (lookup?.pending ? ' disabled' : '') + '>' + (lookup?.pending ? '查询中…' : '查询此笔')
        + '</button><div class="muted" role="status">' + esc(upstreamLookupText(lookup?.receipt)) + '</div>' : '';
      return '<tr><td>' + esc(TRACE_TIME.format(Date.parse(row.created_at))) + '</td><td>'
        + reportEsc(meta.operation || '—') + '</td><td>'
        + esc(meta.http_status ?? '—') + '</td><td>' + idCell(meta.upstream_request_id)
        + '</td><td>' + idCell(meta.upstream_task_id) + '</td><td>' + (action || '—') + '</td></tr>';
    }).join('') + '</tbody></table></div></details>';
}

async function openSystemTaskLog(id, view = 'logs', refresh = false, lookups = new Map()) {
  clearTimeout(jobResultTimer);
  const request = ++jobResultRequest;
  const data = await api('/api/workspace/v1/admin/tasks/' + id + '/' + view).catch(() => null);
  if (request !== jobResultRequest || !$('#sec-system-settings').classList.contains('active')
      || $('#systemPanel-tasks').hidden) return;
  const trace = view === 'trace' && data?.schema === 'lct.task-trace.v1' ? data : null;
  $('#compactTitle').textContent = '任务 #' + id + (view === 'trace' ? ' · 链路追踪' : ' · 执行日志');
  const body = $('#compactBody');
  const scroll = body.scrollTop;
  const expanded = [...body.querySelectorAll('.trace-relations')].map(item => item.open);
  $('#compactModal').classList.toggle('task-trace-mode', view === 'trace');
  body.innerHTML = trace ? systemTraceHtml(trace, lookups)
    : view === 'trace' ? '<p class="muted">暂时无法读取任务链路。</p>' : taskLogHtml(data?.ok ? data : null);
  body.querySelectorAll('[data-trace-run]').forEach(button => {
    button.onclick = () => void openSystemTaskLog(Number(button.dataset.traceRun), 'trace');
  });
  body.querySelectorAll('[data-copy-upstream]').forEach(button => {
    button.onclick = async () => {
      try {
        await navigator.clipboard.writeText(button.dataset.copyUpstream);
        if (button.isConnected) button.textContent = '已复制';
      } catch {
        if (button.isConnected) button.textContent = '复制失败';
      }
    };
  });
  body.querySelectorAll('[data-upstream-lookup]').forEach(button => {
    button.onclick = async () => {
      const span = button.dataset.upstreamLookup;
      lookups.set(span, {pending: true});
      button.disabled = true;
      button.textContent = '查询中…';
      button.nextElementSibling.textContent = '';
      const receipt = await api('/api/workspace/v1/admin/tasks/' + id + '/upstream/' + span)
        .catch(() => ({ok: false}));
      lookups.set(span, {receipt});
      const current = button.isConnected ? button : body.querySelector('[data-upstream-lookup="' + span + '"]:disabled');
      if (current) {
        current.disabled = false;
        current.textContent = '查询此笔';
        current.nextElementSibling.textContent = upstreamLookupText(receipt);
      }
    };
  });
  if (refresh) body.querySelectorAll('.trace-relations').forEach((item, i) => { item.open = expanded[i]; });
  if (refresh) body.scrollTop = scroll;
  else showCompactRead();
  if ([trace?.task || data, ...(trace?.children || [])].some(task => ['queued', 'running'].includes(task?.status))) {
    jobResultTimer = setTimeout(() => void openSystemTaskLog(id, view, true, lookups), 1800);
  }
}

const BACKUP_KIND_LABEL = { auto: '每日自动', manual: '手动备份', 'before-restore': '回退前安全备份' };

function formatBackupSize(bytes) {
  return bytes >= 1024 * 1024 ? (bytes / 1024 / 1024).toFixed(1) + ' MB'
    : Math.max(1, Math.round(bytes / 1024)) + ' KB';
}

function renderSystemBackupCopy(state) {
  const form = $('#systemBackupCopyForm');
  form.hidden = !state;
  if (!state) return;
  const input = $('#systemBackupCopyDirectory');
  if (document.activeElement !== input) input.value = state.directory || '';
  const last = state.copied_at ? '上次复制成功 ' + fmtTime(state.copied_at) + '。' : '';
  $('#systemBackupCopyStatus').textContent = state.directory
    ? (last || (state.error ? '' : '等待复制最新的自动备份。')) + (state.error || '')
    : '填写另一块物理磁盘上的文件夹路径。清空路径并保存可停止复制。';
}

async function saveSystemBackupCopy() {
  const button = $('#systemBackupCopySave');
  const input = $('#systemBackupCopyDirectory');
  if (button.disabled) return;
  button.disabled = true;
  button.textContent = '正在保存…';
  $('#systemBackupCopyStatus').textContent = '正在检查并复制最新的自动备份…';
  try {
    const result = await post('/api/system/backups/copy', {directory: input.value});
    if (!result.ok) throw Error(result.error || '无法保存副本设置。');
    renderSystemBackupCopy(result.copy);
  } catch (error) {
    $('#systemBackupCopyStatus').textContent = error.message || '副本设置未保存，请重试。';
  } finally {
    button.disabled = false;
    button.textContent = '保存并复制';
  }
}

async function loadSystemBackups() {
  const box = $('#systemBackupList');
  if (!box) return;
  box.innerHTML = '<p class="muted">正在读取备份…</p>';
  const data = await api('/api/system/backups').catch(() => null);
  if (!data || !data.ok) {
    box.innerHTML = '<p class="system-settings-empty">读取备份失败，请确认当前账号有管理员权限。</p>';
    return;
  }
  const rows = data.backups || [];
  renderSystemBackupCopy(data.copy);
  renderSystemDrills(data.drills || []);
  if (!rows.length) {
    box.innerHTML = '<p class="system-settings-empty">还没有备份。点“立即备份”生成第一份；之后每天会自动备份一次。</p>';
    return;
  }
  box.innerHTML = '<div class="system-backup-table"><table aria-label="数据库备份">'
    + '<thead><tr><th>时间</th><th>类型</th><th>大小</th><th>操作</th></tr></thead><tbody>'
    + rows.map(row => '<tr><td>' + esc(row.at) + '</td><td>' + esc(BACKUP_KIND_LABEL[row.kind] || row.kind)
      + '</td><td>' + formatBackupSize(Number(row.size) || 0) + '</td>'
      + '<td><button type="button" class="ghost-btn" data-backup-restore="' + esc(row.name)
      + '">回退到这份</button></td></tr>').join('')
    + '</tbody></table></div>';
  box.querySelectorAll('[data-backup-restore]').forEach(button => {
    button.onclick = () => void restoreSystemBackup(button.dataset.backupRestore, button);
  });
}

async function createSystemBackup() {
  const button = $('#systemBackupNow');
  if (button?.disabled) return;
  if (button) { button.disabled = true; button.textContent = '备份中…'; }
  try {
    const result = await post('/api/system/backups', {});
    if (!result.ok) throw new Error(result.error || '备份失败');
    toast('已备份：' + result.backup.name);
    await loadSystemBackups();
  } catch (error) {
    toast(error.message || '备份失败，请重试');
  } finally {
    if (button) { button.disabled = false; button.textContent = '立即备份'; }
  }
}

async function restoreSystemBackup(name, button) {
  if (!name || button?.disabled) return;
  if (!confirm('回退会把数据库恢复到：\n' + name + '\n\n回退前会先自动备份当前数据；回退完成后页面会自动刷新。确定继续？')) return;
  if (button) { button.disabled = true; button.textContent = '回退中…'; }
  try {
    const result = await post('/api/system/backups/restore', { name });
    if (!result.ok) throw new Error(result.error || '回退失败');
    toast('已回退到 ' + result.restored.at + '，正在刷新…');
    setTimeout(() => location.reload(), 900);
  } catch (error) {
    toast(error.message || '回退失败，请重试');
    if (button) { button.disabled = false; button.textContent = '回退到这份'; }
  }
}

const USER_ROLE_LABEL = { admin: '管理员', editor: '编辑', viewer: '只读' };

async function loadSystemUsers() {
  const box = $('#systemUserList');
  if (!box) return;
  box.innerHTML = '<p class="muted">正在读取用户…</p>';
  const data = await api('/api/host/users').catch(() => null);
  if (!data || !data.ok) {
    box.innerHTML = '<p class="system-settings-empty">读取用户失败，请确认当前是管理员。</p>';
    return;
  }
  const rows = data.users || [];
  if (!rows.length) {
    box.innerHTML = '<p class="system-settings-empty">还没有宿主账号，先在上方创建一个。</p>';
    return;
  }
  box.innerHTML = '<div class="system-user-table"><table aria-label="宿主用户">'
    + '<thead><tr><th>用户名</th><th>显示名</th><th>角色</th><th>状态</th><th>创建时间</th><th>操作</th></tr></thead><tbody>'
    + rows.map(user => '<tr><td>' + esc(user.username) + '</td><td>' + esc(user.display_name)
      + '</td><td>' + esc(USER_ROLE_LABEL[user.role] || user.role) + '</td><td>'
      + (user.disabled ? '已停用' : '正常') + '</td><td>' + esc((user.created_at || '').replace('T', ' ').slice(0, 16))
      + '</td><td><button type="button" class="ghost-btn" data-user-toggle="' + esc(user.username)
      + '" data-user-disabled="' + (user.disabled ? '1' : '0') + '">' + (user.disabled ? '启用' : '停用')
      + '</button> <button type="button" class="ghost-btn" data-user-reset="' + esc(user.username)
      + '">重置密码</button></td></tr>').join('')
    + '</tbody></table></div>';
  box.querySelectorAll('[data-user-toggle]').forEach(button => {
    button.onclick = () => void toggleSystemUser(button.dataset.userToggle, button.dataset.userDisabled === '0');
  });
  box.querySelectorAll('[data-user-reset]').forEach(button => {
    button.onclick = () => void resetSystemUserPassword(button.dataset.userReset);
  });
}

async function createSystemUser(form) {
  const formData = new FormData(form);
  const payload = {
    username: String(formData.get('username') || '').trim(),
    display_name: String(formData.get('display_name') || '').trim(),
    password: String(formData.get('password') || ''),
    role: String(formData.get('role') || 'editor'),
  };
  const button = form.querySelector('button[type="submit"]');
  if (button) button.disabled = true;
  try {
    const result = await post('/api/host/users', payload);
    if (!result.ok) return toast(result.error || '创建用户失败');
    form.reset();
    toast('已创建用户：' + payload.username);
    await loadSystemUsers();
  } finally {
    if (button) button.disabled = false;
  }
}

async function toggleSystemUser(username, disabled) {
  const result = await post('/api/host/users/disabled', { username, disabled });
  if (!result.ok) return toast(result.error || '操作失败');
  toast(disabled ? '已停用：' + username : '已启用：' + username);
  await loadSystemUsers();
}

async function resetSystemUserPassword(username) {
  const password = prompt('给 ' + username + ' 设置新密码（至少 8 位）：');
  if (!password) return;
  const result = await post('/api/host/users/password', { username, password });
  if (!result.ok) return toast(result.error || '重置失败');
  toast('密码已重置：' + username);
}

function renderSystemDrills(rows) {
  const box = $('#systemBackupDrills');
  if (!box) return;
  if (!rows.length) {
    box.innerHTML = '<p class="system-settings-empty">还没有演练记录。自动备份每周会做一次恢复演练，也可以手动点“恢复演练”。</p>';
    return;
  }
  box.innerHTML = '<div class="system-backup-table"><table aria-label="恢复演练记录">'
    + '<thead><tr><th>时间</th><th>备份</th><th>结果</th><th>说明</th></tr></thead><tbody>'
    + rows.map(row => '<tr><td>' + esc((row.at || '').replace('T', ' ').slice(0, 16)) + '</td><td>'
      + esc(row.name) + '</td><td>' + (row.ok ? '通过' : '失败') + '</td><td>' + esc(row.detail) + '</td></tr>').join('')
    + '</tbody></table></div>';
}

async function runSystemDrill() {
  const button = $('#systemBackupDrill');
  if (button?.disabled) return;
  if (button) { button.disabled = true; button.textContent = '演练中…'; }
  try {
    const result = await post('/api/system/backups/drill', {});
    if (!result.ok) throw new Error(result.error || '演练失败');
    toast(result.drill.ok ? '演练通过：备份可正常打开' : '演练失败：' + result.drill.detail);
    await loadSystemBackups();
  } catch (error) {
    toast(error.message || '演练失败，请重试');
  } finally {
    if (button) { button.disabled = false; button.textContent = '恢复演练'; }
  }
}

function monitorCard(label, value, sub = '') {
  return '<div class="monitor-card"><span>' + esc(label) + '</span><b>' + esc(String(value)) + '</b>'
    + (sub ? '<small>' + esc(sub) + '</small>' : '') + '</div>';
}

function renderMonitorCards(health) {
  const box = $('#systemMonitorCards');
  if (!box) return;
  const ci = health.ci;
  const ciText = !ci ? '未运行' : (ci.ok ? '通过' : '失败');
  box.innerHTML = [
    monitorCard('磁盘可用', health.disk.free_gb + ' GB', '总 ' + health.disk.total_gb + ' GB'),
    monitorCard('数据库', health.database.size_mb + ' MB', 'WAL ' + health.database.wal_mb + ' MB'),
    monitorCard('备份', health.backups.count + ' 份', health.backups.newest_age_hours == null ? '没有备份' : '最新 ' + health.backups.newest_age_hours + ' 小时前'),
    monitorCard('任务队列', health.queue.queued + ' 排队 / ' + health.queue.running + ' 运行', health.queue.oldest_age_hours ? '最久 ' + health.queue.oldest_age_hours + ' 小时' : '空闲'),
    monitorCard('24 小时失败', health.errors_24h + ' 个', '任务记录'),
    monitorCard('运行时长', health.uptime_hours + ' 小时', health.mode === 'host' ? '宿主模式' : '本机模式'),
    monitorCard('版本', ci?.commit || '未知', ci?.branch || ''),
    monitorCard('CI 自检', ciText, ci?.at || '尚未运行'),
  ].join('');
}

function alertKindLabel(kind) {
  return ({ disk: '磁盘', backup: '备份', queue: '队列', errors: '任务失败' })[kind] || kind;
}

async function loadSystemMonitor() {
  const cards = $('#systemMonitorCards');
  if (cards) cards.innerHTML = '<p class="muted">正在读取指标…</p>';
  const data = await api('/api/system/health').catch(() => null);
  if (!data || !data.ok) {
    if (cards) cards.innerHTML = '<p class="system-settings-empty">读取监控失败，请确认当前账号有管理员权限。</p>';
    return;
  }
  renderMonitorCards(data.health);
  const form = $('#systemAlertForm');
  if (form && data.config) {
    form.elements.webhook.value = data.config.webhook || '';
    form.elements.type.value = data.config.type || 'generic';
    form.elements.disk_gb.value = data.config.disk_gb || '10';
    form.elements.backup_hours.value = data.config.backup_hours || '48';
  }
  const box = $('#systemAlertList');
  if (box) {
    const rows = data.alerts || [];
    box.innerHTML = rows.length
      ? '<div class="system-backup-table"><table aria-label="告警记录"><thead><tr><th>时间</th><th>类型</th><th>内容</th><th>推送</th></tr></thead><tbody>'
        + rows.map(row => '<tr><td>' + esc((row.created_at || '').replace('T', ' ').slice(0, 16)) + '</td><td>'
          + esc(alertKindLabel(row.kind)) + '</td><td>' + esc(row.message) + '</td><td>'
          + (row.sent ? '已推送' : '仅记录') + '</td></tr>').join('') + '</tbody></table></div>'
      : '<p class="system-settings-empty">还没有告警记录。</p>';
  }
}

async function saveSystemAlertConfig(form) {
  const formData = new FormData(form);
  const result = await post('/api/system/alerts/config', {
    webhook: String(formData.get('webhook') || '').trim(),
    type: String(formData.get('type') || 'generic'),
    disk_gb: String(formData.get('disk_gb') || '10'),
    backup_hours: String(formData.get('backup_hours') || '48'),
  });
  if (!result.ok) return toast(result.error || '保存失败');
  toast('告警配置已保存');
  await loadSystemMonitor();
}

async function testSystemAlert() {
  const result = await post('/api/system/alerts/test', {});
  if (!result.ok) return toast(result.error || '发送失败');
  const detail = result.result || {};
  toast(detail.skipped ? '未配置 Webhook，已跳过' : (detail.ok ? '测试消息已发送' : '发送失败：' + detail.detail));
}

async function checkSystemAlerts() {
  const result = await post('/api/system/alerts/check', {});
  if (!result.ok) return toast(result.error || '检查失败');
  toast('检查完成，新增 ' + (result.sent || []).length + ' 条告警');
  await loadSystemMonitor();
}

function renderCiResult(data) {
  const box = $('#systemCiResult');
  if (!box) return;
  const button = $('#systemCiRun');
  button.disabled = data.available === false || data.running;
  button.textContent = data.running ? '运行中…' : '运行自检';
  if (data.available === false) {
    box.innerHTML = '<p class="system-settings-empty" role="status">当前安装包未附带源码测试，请在源码环境运行自检。</p>';
    return;
  }
  if (data.error) {
    box.innerHTML = '<p class="system-settings-empty" role="status">' + esc(data.error) + '</p>';
    return;
  }
  const result = data.result;
  if (!result) {
    box.innerHTML = '<p class="system-settings-empty" role="status">'
      + (data.running ? '正在运行自检…' : '还没有自检记录。点「运行自检」开始。') + '</p>';
    return;
  }
  box.innerHTML = '<p class="muted">提交 ' + esc(result.commit || '未知') + ' · ' + esc(result.at)
    + ' · 用时 ' + esc(String(result.seconds || 0)) + ' 秒 · '
    + (result.ok ? '<b>通过</b>' : '<b>失败</b>') + (data.running ? ' · 正在重新运行…' : '') + '</p>'
    + '<div class="system-backup-table"><table aria-label="CI 步骤"><thead><tr><th>步骤</th><th>结果</th><th>用时</th></tr></thead><tbody>'
    + (result.steps || []).map(step => '<tr><td>' + esc(step.name) + '</td><td>'
      + (step.ok ? '通过' : '失败') + (step.skipped ? '（跳过）' : '') + '</td><td>'
      + esc(String(step.seconds || 0)) + ' 秒</td></tr>').join('')
    + '</tbody></table></div>'
    + (result.steps || []).filter(step => !step.ok && step.output)
      .map(step => '<pre class="ci-output">' + esc(step.output) + '</pre>').join('');
}

async function loadSystemCloud() {
  const box = $('#systemCloudStatus');
  if (!box) return;
  const data = await api('/api/system/cloud').catch(() => null);
  if (!data || !data.ok) {
    box.innerHTML = '<p>读取云端配置失败，请确认当前账号有管理员权限。</p>';
    return;
  }
  const storage = data.storage || {};
  const database = data.database || {};
  const runtime = data.runtime || {};
  const staticInfo = data.static || {};
  const cosLine = storage.configured
    ? '<p>COS 已配置：<code>' + esc(storage.bucket || '') + '</code> / 备份前缀 <code>'
      + esc(storage.prefix || '') + '</code> / 静态前缀 <code>'
      + esc(storage.web_prefix || '(桶根目录)') + '</code>。静态发布：<code>'
      + esc(staticInfo.publish_command || '') + '</code></p>'
    : '<p>COS 未配置，当前仍使用本地 <code>data/</code>。设置 <code>LCT_COS_SECRET_ID</code>、'
      + '<code>LCT_COS_SECRET_KEY</code>、<code>LCT_COS_BUCKET</code>、<code>LCT_COS_REGION</code> 后重启。</p>';
  box.innerHTML = cosLine
    + '<p>数据库：<code>' + esc(database.engine || 'sqlite') + '</code>；'
    + '多 worker：<code>' + (runtime.multi_worker_ready ? '就绪' : '未就绪') + '</code>；'
    + '当前进程：<code>' + (runtime.leader ? 'leader' : 'follower') + '</code>。'
    + esc(runtime.note || '') + '</p>';
}

let systemCiTimer = null;
async function loadSystemCi() {
  const data = await api('/api/system/ci').catch(() => null);
  if (!data || !data.ok) {
    const box = $('#systemCiResult');
    if (box) box.innerHTML = '<p class="system-settings-empty">读取自检结果失败。</p>';
    return;
  }
  renderCiResult(data);
  clearTimeout(systemCiTimer);
  if (data.running) {
    systemCiTimer = setTimeout(() => { if ($('#systemPanel-deploy')?.hidden === false) void loadSystemCi(); }, 3000);
  }
}

async function runSystemCi() {
  const button = $('#systemCiRun');
  if (button?.disabled) return;
  if (button) { button.disabled = true; button.textContent = '运行中…'; }
  try {
    const result = await post('/api/system/ci/run', {});
    if (!result.ok) throw new Error(result.error || '启动失败');
    toast(result.started ? '自检已启动，完成后自动刷新' : '自检正在运行');
  } catch (error) {
    toast(error.message || '启动失败');
  } finally {
    if (button) { button.disabled = false; button.textContent = '运行自检'; }
    await loadSystemCi();
  }
}

async function restartSystemServer() {
  if (!confirm('重启期间工作台会短暂断开（约 3–5 秒），正在跑的任务会中断。确定重启？')) return;
  try {
    const result = await post('/api/system/restart', {});
    if (!result.ok) return toast(result.error || '重启失败');
  } catch (error) {
    // 服务可能在响应返回前就退出，连接被重置属于重启过程的一部分。
    if (!(error instanceof TypeError)) return toast(error.message || '重启失败');
  }
  toast('正在重启，服务恢复后页面会自动刷新…');
  const deadline = Date.now() + 25000;
  const probe = async () => {
    try {
      const response = await fetch('/api/state', {cache: 'no-store'});
      if (response.ok) {
        location.reload();
        return;
      }
    } catch (error) { /* 还没起来，继续等 */ }
    if (Date.now() < deadline) setTimeout(probe, 700);
    else toast('重启时间比预期长，请手动刷新页面');
  };
  setTimeout(probe, 1200);
}
