/* 把一个正在运行的浏览器里的抖音 Cookie 导出来（明文），给地址池的临时 profile 用。
 *
 * 为什么不用直接复制 Cookie 文件：Chromium 运行时会锁住那个 SQLite 文件，
 * 而且新版 Chrome/Edge 的 App-Bound 加密让「复制过去还能解密」变得不可靠。
 * 问浏览器要 Cookie 最稳：CDP 的 Network.getAllCookies 返回的就是明文。
 *
 * 用法：node cookie_export.mjs <port> <输出文件>
 * 输出：__COOKIES__{"ok":true,"count":N,"file":"..."}
 */
import { writeFileSync } from 'node:fs';

const PORT = Number(process.argv[2]) || 9222;
const OUT = process.argv[3] || '';
const BASE = `http://127.0.0.1:${PORT}`;
const WANT = /(^|\.)douyin\.com$/i;

function out(o) { console.log('__COOKIES__' + JSON.stringify(o)); }

async function main() {
  if (!OUT) return out({ ok: false, error: 'NO_OUTPUT_PATH' });
  let list;
  try {
    const r = await fetch(`${BASE}/json/list`, { signal: AbortSignal.timeout(2500) });
    list = await r.json();
  } catch (e) {
    return out({ ok: false, error: 'DEVTOOLS_UNREACHABLE: ' + e.message });
  }
  const target = list.find(x => x.type === 'page');
  if (!target) return out({ ok: false, error: 'NO_PAGE_TARGET' });

  const ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener('open', resolve, { once: true });
    ws.addEventListener('error', () => reject(new Error('WS_FAIL')), { once: true });
  });

  let seq = 0;
  const pending = new Map();
  ws.addEventListener('message', ev => {
    let m; try { m = JSON.parse(ev.data); } catch { return; }
    if (m.id && pending.has(m.id)) {
      const { resolve, reject } = pending.get(m.id);
      pending.delete(m.id);
      m.error ? reject(new Error(m.error.message)) : resolve(m.result);
    }
  });
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++seq;
    const timer = setTimeout(() => {
      if (pending.has(id)) { pending.delete(id); reject(new Error('timeout ' + method)); }
    }, 8000);
    pending.set(id, {
      resolve: v => { clearTimeout(timer); resolve(v); },
      reject: e => { clearTimeout(timer); reject(e); },
    });
    ws.send(JSON.stringify({ id, method, params }));
  });

  try {
    const jar = await send('Network.getAllCookies');
    const cookies = (jar?.cookies || [])
      .filter(c => WANT.test(c.domain || '') && c.name && c.domain)
      .map(c => {
        const item = {
          name: c.name, value: c.value, domain: c.domain, path: c.path || '/',
          secure: Boolean(c.secure), httpOnly: Boolean(c.httpOnly),
        };
        if (typeof c.expires === 'number' && c.expires > 0) item.expires = c.expires;
        const same = String(c.sameSite || '');
        if (/^(Strict|Lax|None)$/.test(same)) item.sameSite = same;
        return item;
      });
    if (!cookies.length) return out({ ok: false, error: 'NO_DOUYIN_COOKIE' });
    writeFileSync(OUT, JSON.stringify({ exported_at: new Date().toISOString(), cookies }));
    out({ ok: true, count: cookies.length, file: OUT });
  } catch (e) {
    out({ ok: false, error: String(e.message || e) });
  } finally {
    try { ws.close(); } catch {}
    setTimeout(() => process.exit(0), 30);
  }
}

main().catch(e => out({ ok: false, error: String(e.message || e) }));
