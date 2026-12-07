/* 对话在当前资料会话中保留，定位完成时由服务端自动保存。 */
const POSITION_STARTERS = [
  '帮我从零梳理定位',
  '根据现有资料帮我调整定位',
];
let positionChat;

function positionDraftKey(state) {
  return 'lct-position-chat:' + state.owner + ':' + state.profileId;
}

function clearPositionChat() {
  if (positionChat) {
    try { sessionStorage.removeItem(positionDraftKey(positionChat)); } catch { /* 草稿可能不可写。 */ }
  }
  positionChat = null;
}

function syncPositionChat() {
  const profileId = PROF.cur?.id || 0;
  const owner = PROF.owner;
  if (positionChat?.profileId === profileId && positionChat.owner === owner) return;
  positionChat = { profileId, owner, history: [], fields: {}, revision: '', busy: false,
    options: POSITION_STARTERS, nextField: '', finished: false, turn: 0,
    editing: false };
  try {
    const draft = JSON.parse(sessionStorage.getItem(positionDraftKey(positionChat)));
    if (Array.isArray(draft?.history) && draft.history.length && !draft.finished) {
      const {history, fields, revision, options, nextField, turn, editing, restarting, fallbackOptions} = draft;
      Object.assign(positionChat, {history, fields, revision, options, nextField, turn, restarting, fallbackOptions, editing: editing ?? positionChat.editing});
    }
  } catch { /* 浏览器不可用时保留本次页面内会话。 */ }
  $('#positionInput').value = '';
  $('#positionStatus').textContent = positionChat.history.length ? '已恢复这轮定位对话。' : '';
  renderPositionChat();
}

function renderPositionChat() {
  const state = positionChat;
  const area = $('#positionConversation');
  const welcome = '你想拍什么、给谁看？也可以从你最擅长、最想分享的一件事说起。';
  area.innerHTML = [{ role: 'assistant', text: welcome }, ...state.history].map(item =>
    '<div class="position-message" data-role="' + item.role + '"><b>' +
    (item.role === 'user' ? '你' : 'AI 定位助手') + '</b><p>' + esc(item.text) + '</p></div>').join('');
  const choices = $('#positionStarters');
  choices.hidden = state.busy || !state.options.length;
  choices.innerHTML = choices.hidden ? '' : '<span class="position-options-label">' +
    (state.history.length ? (state.fallbackOptions ? '参考回答' : '推荐回答') : '快速开始') + '</span>' +
    state.options.map((option, index) => '<button type="button" class="ghost-btn" data-position-option="' +
      index + '">' + esc(option) + '</button>').join('');
  const viewport = $('#positionDialogue');
  viewport.scrollTop = viewport.scrollHeight;
  $('#positionSend').disabled = state.busy || !Number.isInteger(state.owner) || !$('#positionInput').value.trim();
  $('#positionSend').firstChild.textContent = state.busy ? '处理中 ' : '发送 ';
  $('#positionInput').disabled = state.busy;
  $('#positionInput').placeholder = state.finished ? '还想改哪里？例如：把目标受众改成品牌运营。' : '也可以输入自己的方向或目标…';
}

function positionError(error) {
  if (['WORKSPACE_CHANGED', 'PROFILE_CHANGED', 'PROFILE_NOT_FOUND'].includes(error)) {
    return '账号或资料已变更，请重新打开运营资料后再试。';
  }
  return error || '请求失败，请重试。';
}

function initPositionChat() {
  const input = $('#positionInput');
  input.oninput = () => {
    $('#positionSend').disabled = !positionChat || positionChat.busy ||
      !Number.isInteger(positionChat.owner) || !input.value.trim();
  };
  input.onkeydown = event => {
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.isComposing) {
      event.preventDefault();
      if (!$('#positionSend').disabled) $('#positionForm').requestSubmit();
    }
  };
  $('#positionStarters').onclick = event => {
    const option = event.target.closest('[data-position-option]');
    if (option) sendPositionMessage(positionChat?.options[Number(option.dataset.positionOption)], false);
  };
  $('#positionForm').onsubmit = event => {
    event.preventDefault();
    sendPositionMessage(input.value.trim(), true);
  };
}

async function sendPositionMessage(message, fromInput) {
  if (positionChat?.finished) {
    clearPositionChat();
    syncPositionChat();
  }
  const state = positionChat;
  const input = $('#positionInput');
  if (!state || state.busy || state.finished || !Number.isInteger(state.owner) || !message) return;
  const history = state.history.slice(-20);
  state.options = [];
  try {
    if (history.length) sessionStorage.setItem(positionDraftKey(state), JSON.stringify(state));
  } catch { /* 草稿可能不可写。 */ }
  state.history.push({ role: 'user', text: message });
  state.busy = true;
  if (fromInput) input.value = '';
  renderPositionChat();
  $('#positionStatus').textContent = 'AI 正在梳理你的创作方向…';
  try {
    const result = await post('/api/profiles/position-chat', { owner_id: state.owner,
      profile_id: state.profileId, message, history, draft: state.fields,
      next_field: state.nextField, from_choice: !fromInput, revision: state.revision, editing: state.editing,
      restarting: state.restarting });
    if (positionChat !== state) return;
    if (!result.ok) {
      if (['WORKSPACE_CHANGED', 'PROFILE_CHANGED', 'PROFILE_NOT_FOUND'].includes(result.error)) {
        try { sessionStorage.removeItem(positionDraftKey(state)); } catch { /* 草稿可能不可写。 */ }
        positionChat = null;
        syncPositionChat();
        if (fromInput) input.value = message;
        renderPositionChat();
        $('#positionStatus').textContent = positionError(result.error);
        return;
      }
      throw Error(positionError(result.error));
    }
    state.history.push({ role: 'assistant', text: result.reply });
    state.options = Array.isArray(result.options) ? result.options : [];
    state.fallbackOptions = result.fallback_options === true;
    state.nextField = result.next_field || '';
    state.editing = result.editing ?? state.editing;
    state.restarting = result.restarting ?? state.restarting;
    state.finished = Boolean(result.finished);
    state.turn = result.turn || 0;
    if (Object.keys(state.fields).length && state.revision !== result.revision) {
      state.history.push({ role: 'assistant', text: '资料在对话期间发生了变化。请重新打开当前资料，再确认要更新的内容。' });
    } else {
      state.fields = { ...state.fields, ...result.fields };
      state.revision = result.revision;
    }
    const status = $('#positionStatus');
    try {
      if (state.finished) sessionStorage.removeItem(positionDraftKey(state));
      else sessionStorage.setItem(positionDraftKey(state), JSON.stringify(state));
    } catch { /* 会话草稿不可写时，仍可完成并保存定位。 */ }
    if (result.profile) {
      state.profileId = result.profile.id;
      state.fields = {};
      state.revision = '';
      PROF.cur = result.profile;
      PROF.rows = [result.profile, ...(PROF.rows || []).filter(row => row.id !== result.profile.id)];
      const select = $('#profileSelect');
      if (![...select.options].some(option => Number(option.value) === result.profile.id)) {
        select.add(new Option(result.profile.name, result.profile.id));
      }
      select.value = result.profile.id;
      renderProfile();
      status.textContent = '定位已自动保存，可以继续补充或修改。';
      const view = document.createElement('button');
      view.type = 'button';
      view.className = 'home-link';
      view.textContent = '查看已填资料';
      view.onclick = () => {
        $('#qaDetails').open = true;
        const draft = $('#draftFields');
        const scroll = $('#profileScroll');
        scroll.scrollTop += draft.getBoundingClientRect().top - scroll.getBoundingClientRect().top - 16;
      };
      status.append(' ', view);
    } else {
      status.textContent = state.finished ? '对话已结束，暂无可保存的定位内容。' : '已确认 ' + state.turn + ' / 10 轮';
    }
  } catch (error) {
    if (positionChat === state) {
      state.history.pop();
      input.value = message;
      $('#positionStatus').textContent = error.message || '生成建议失败，请重试。';
    }
  } finally {
    state.busy = false;
    if (positionChat === state) renderPositionChat();
  }
}
