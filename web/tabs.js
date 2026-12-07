/* 顶部页面标签：像浏览器标签一样打开、切换、关闭。 */
(function () {
  const KEY = 'lct-open-tabs-v1';
  const HOME = 'home-section';
  const LABELS = {
    'home-section': '首页',
    'dashboard-section': '选题创作',
    'profile-section': '运营资料',
    'create-section': '新建任务',
    'tasks-section': '任务进度',
    'library-section': '内容库',
    'results-section': '创作成果',
    'review-section': '发布复盘',
    'topics-section': '选题库',
    'pipeline-section': '创作流水线',
    'shots-section': '分镜素材',
    'system-settings-section': '系统设置',
  };
  const ALIASES = {
    'accounts-section': 'home-section',
    'reports-section': 'results-section',
    'report-section': 'results-section',
  };

  function sectionOf(hash) {
    let raw = String(hash || '').replace(/^#/, '').split('/')[0];
    raw = ALIASES[raw] || raw;
    return LABELS[raw] ? raw : '';
  }

  function dedupe(keys) {
    const seen = new Set();
    return keys.filter(key => {
      if (!LABELS[key] || seen.has(LABELS[key])) return false;
      seen.add(LABELS[key]);
      return true;
    });
  }

  function load() {
    try {
      const saved = JSON.parse(localStorage.getItem(KEY) || '[]');
      return Array.isArray(saved) ? dedupe(saved.map(sectionOf).filter(Boolean)) : [];
    } catch (error) {
      return [];
    }
  }

  function save() {
    try {
      localStorage.setItem(KEY, JSON.stringify(openTabs));
    } catch (error) { /* 隐私模式下忽略 */ }
  }

  let openTabs = load();
  if (!openTabs.includes(HOME)) openTabs.unshift(HOME);
  const initial = sectionOf(location.hash);
  if (initial && !openTabs.includes(initial)) openTabs.push(initial);

  function render() {
    const nav = document.getElementById('appTabs');
    if (!nav) return;
    const current = sectionOf(location.hash);
    nav.innerHTML = openTabs.map(key => {
      const active = key === current;
      const close = key === HOME ? ''
        : '<button type="button" class="app-tab-close" data-close="' + key + '" aria-label="关闭' + LABELS[key] + '">×</button>';
      return '<span class="app-tab-wrap' + (active ? ' on' : '') + '">'
        + '<a class="app-tab" href="#' + key + '" data-tab="' + key + '"'
        + (active ? ' aria-current="page"' : '') + '><span>' + LABELS[key] + '</span></a>' + close + '</span>';
    }).join('');
    const active = nav.querySelector('.app-tab-wrap.on');
    if (active) {
      const left = active.offsetLeft;
      if (left < nav.scrollLeft) nav.scrollLeft = Math.max(0, left - 60);
      else if (left + active.offsetWidth > nav.scrollLeft + nav.clientWidth) {
        nav.scrollLeft = left + active.offsetWidth - nav.clientWidth + 60;
      }
    }
  }

  function ensureRouted() {
    const key = sectionOf(location.hash);
    if (!key) return;
    const expected = 'sec-' + (key === 'system-settings-section' ? 'system-settings'
      : key.replace(/-section$/, ''));
    const active = document.querySelector('.section.active');
    if (!active || active.id !== expected) {
      if (typeof window.route === 'function') window.route();
    }
  }

  function scheduleRouteCheck() {
    setTimeout(ensureRouted, 350);
  }

  function activate(hash) {
    const key = sectionOf(hash);
    if (!key) return;
    if (!openTabs.includes(key)) openTabs.push(key);
    save();
    render();
  }

  function close(key) {
    if (key === HOME) return;
    const index = openTabs.indexOf(key);
    if (index < 0) return;
    openTabs.splice(index, 1);
    save();
    if (sectionOf(location.hash) === key) {
      const next = openTabs[index] || openTabs[index - 1] || HOME;
      location.hash = '#' + next;
    } else {
      render();
    }
  }

  document.addEventListener('click', event => {
    const button = event.target.closest('[data-close]');
    if (button) {
      event.preventDefault();
      event.stopPropagation();
      close(button.dataset.close);
      return;
    }
    if (event.target.closest('.app-tab')) scheduleRouteCheck();
  });

  window.addEventListener('hashchange', () => {
    activate(location.hash);
    scheduleRouteCheck();
  });
  window.addEventListener('pageshow', () => setTimeout(ensureRouted, 0));
  document.addEventListener('DOMContentLoaded', () => {
    activate(location.hash);
    render();
    scheduleRouteCheck();
  });
  if (document.readyState !== 'loading') {
    activate(location.hash);
    render();
  }
}());
