/* 宿主模式登录；本机模式直接放行。 */
const AUTH = { mode: 'local-test', user: null, role: null };

function authShowLogin(message = '') {
  const overlay = document.getElementById('loginOverlay');
  if (!overlay) return;
  overlay.hidden = false;
  document.body.classList.add('login-open');
  const error = document.getElementById('loginError');
  if (error) error.textContent = message;
  setTimeout(() => document.getElementById('loginUser')?.focus(), 30);
}

function authBindLogin() {
  const form = document.getElementById('loginForm');
  if (!form || form.dataset.bound) return;
  form.dataset.bound = '1';
  form.onsubmit = async event => {
    event.preventDefault();
    const button = document.getElementById('loginSubmit');
    const error = document.getElementById('loginError');
    const username = document.getElementById('loginUser')?.value.trim() || '';
    const password = document.getElementById('loginPass')?.value || '';
    if (error) error.textContent = '';
    if (button) { button.disabled = true; button.textContent = '登录中…'; }
    try {
      const response = await fetch('/api/auth/login', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username, password }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) {
        if (error) error.textContent = data.error || '登录失败，请重试。';
        return;
      }
      location.reload();
    } catch (failure) {
      if (error) error.textContent = '无法连接工作台服务。';
    } finally {
      if (button) { button.disabled = false; button.textContent = '登录'; }
    }
  };
}

async function ensureHostSession() {
  authBindLogin();
  let response;
  try {
    response = await fetch('/api/auth/me', {
      headers: { 'Accept': 'application/json' },
      signal: AbortSignal.timeout(8000),
    });
  } catch (error) {
    throw Error('无法读取工作台登录状态，请重新加载。');
  }
  const data = await response.json().catch(() => null);
  if (response.status === 401) {
    authShowLogin('');
    return null;
  }
  if (!data?.ok) throw Error('无法读取工作台登录状态，请重新加载。');
  AUTH.mode = data.mode || 'local-test';
  AUTH.user = data.user || null;
  AUTH.role = data.role || null;
  if (AUTH.mode === 'host') {
    const logout = document.getElementById('logoutBtn');
    if (logout) {
      logout.hidden = false;
      logout.onclick = async () => {
        await fetch('/api/auth/logout', {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
        }).catch(() => {});
        location.reload();
      };
    }
    const viewer = AUTH.role === 'viewer';
    document.body.classList.toggle('role-viewer', viewer);
    if (AUTH.user?.username) document.body.dataset.hostUser = AUTH.user.username;
  }
  return data;
}
