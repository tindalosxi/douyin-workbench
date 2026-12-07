/* 刷新时先按 URL 切好内容区，避免先闪一下首页再跳到目标页。 */
(function () {
  const map = {
    'home-section': 'home',
    'dashboard-section': 'dashboard',
    'accounts-section': 'home',
    'profile-section': 'profile',
    'create-section': 'create',
    'tasks-section': 'tasks',
    'library-section': 'library',
    'results-section': 'results',
    'reports-section': 'results',
    'review-section': 'review',
    'topics-section': 'topics',
    'pipeline-section': 'pipeline',
    'shots-section': 'shots',
    'system-settings-section': 'system-settings',
  };
  const key = (location.hash || '').replace(/^#/, '').split('/')[0];
  const sec = map[key] || 'home';
  const sections = document.querySelectorAll('.section');
  sections.forEach(section => section.classList.toggle('active', section.id === 'sec-' + sec));
  document.querySelectorAll('#sideNav a').forEach(link => {
    const on = link.dataset.sec === sec
      || (link.dataset.sec === 'home' && ['accounts', 'profile'].includes(sec));
    link.classList.toggle('on', on);
    if (on) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  });
  const crumb = document.getElementById('crumb');
  if (crumb) {
    crumb.textContent = {
      home: '首页', dashboard: '选题创作', profile: '运营资料',
      create: '新建任务', tasks: '任务进度', library: '内容库', results: '创作成果',
      review: '发布复盘', topics: '选题库', pipeline: '创作流水线', shots: '分镜素材',
      'system-settings': '系统设置',
    }[sec] || '工作台';
  }
}());
