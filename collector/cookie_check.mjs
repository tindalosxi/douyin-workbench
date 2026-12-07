/* Ask a running Chromium for its cookie jar over CDP.
 * Used when the profile file is locked by the browser process.
 * Usage: node cookie_check.mjs <port>
 * Prints __AUTH__{"logged_in":bool,...}
 */
const PORT = Number(process.argv[2]) || 9222;
const BASE = `http://127.0.0.1:${PORT}`;

function out(o) { console.log('__AUTH__' + JSON.stringify(o)); }

async function main() {
  let list;
  try {
    const r = await fetch(`${BASE}/json/list`, { signal: AbortSignal.timeout(2500) });
    list = await r.json();
  } catch (e) {
    return out({ ok: false, error: 'DEVTOOLS_UNREACHABLE: ' + e.message });
  }
  const t = list.find(x => x.type === 'page');
  if (!t) return out({ ok: false, error: 'NO_PAGE_TARGET' });

  const ws = new WebSocket(t.webSocketDebuggerUrl);
  await new Promise((res, rej) => {
    ws.addEventListener('open', res, { once: true });
    ws.addEventListener('error', () => rej(new Error('WS_FAIL')), { once: true });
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
    // clear the guard timer on settle, otherwise it keeps the event loop alive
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
    const cks = jar?.cookies || [];
    const ses = cks.find(c => c.name === 'sessionid' && /(^|\.)douyin\.com$/.test(c.domain || ''));
    const now = Date.now() / 1000;
    const valid = !!(ses && ses.value && (!ses.expires || ses.expires === -1 || ses.expires > now));
    out({
      ok: true, logged_in: valid, reason: valid ? 'OK' : (ses ? 'SESSION_EXPIRED' : 'NO_SESSION_COOKIE'),
      cookie_count: cks.filter(c => /douyin/.test(c.domain || '')).length,
      via: 'cdp',
    });
  } catch (e) {
    out({ ok: false, error: String(e.message || e) });
  } finally {
    try { ws.close(); } catch {}
    setTimeout(() => process.exit(0), 30);
  }
}

main().catch(e => out({ ok: false, error: String(e.message || e) }));
