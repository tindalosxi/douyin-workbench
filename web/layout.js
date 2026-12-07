/* 主侧栏折叠/展开；窄屏下改为抽屉，避免 48px 图标条占掉内容宽度。 */
(function () {
  const KEY = 'lct-sidebar-collapsed';
  const root = document.documentElement;
  const mobile = () => window.matchMedia('(max-width: 620px)').matches;
  try {
    if (localStorage.getItem(KEY) === '1') root.classList.add('sidebar-collapsed');
  } catch (error) { /* 隐私模式忽略 */ }

  function isOpen() {
    return mobile() ? root.classList.contains('sidebar-open') : !root.classList.contains('sidebar-collapsed');
  }

  function sync() {
    const button = document.getElementById('toggleSidebar');
    if (!button) return;
    const opened = isOpen();
    button.title = opened ? '收起导航栏' : '展开导航栏';
    button.setAttribute('aria-label', button.title);
    button.setAttribute('aria-expanded', String(opened));
  }

  function toggle() {
    if (mobile()) {
      root.classList.toggle('sidebar-open');
    } else {
      const collapsed = root.classList.toggle('sidebar-collapsed');
      try { localStorage.setItem(KEY, collapsed ? '1' : '0'); } catch (error) { /* ignore */ }
    }
    sync();
  }

  function closeMobile() {
    if (mobile()) root.classList.remove('sidebar-open');
    sync();
  }

  document.addEventListener('click', event => {
    if (event.target.closest('#toggleSidebar')) {
      toggle();
      return;
    }
    if (event.target.closest('#sideDrawerClose, #sideNav a, #sideNav .side-btn')) {
      closeMobile();
      return;
    }
    if (mobile() && root.classList.contains('sidebar-open') && !event.target.closest('.sidebar')) {
      closeMobile();
    }
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') closeMobile();
  });
  window.addEventListener('resize', sync);
  if (document.readyState !== 'loading') sync();
  else document.addEventListener('DOMContentLoaded', sync);
}());
