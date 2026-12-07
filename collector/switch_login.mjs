/* 清除工作台浏览器的抖音登录态。只有换号时才打开登录页。 */
const port = process.argv[2] || '9222';
const silent = process.argv.includes('--silent');
const closeBrowser = process.argv.includes('--close-browser');
const BASE = `http://127.0.0.1:${port}`;
const sleep = ms => new Promise(r => setTimeout(r, ms));

class CDP {
  constructor(ws) {
    this.ws = ws; this.seq = 0; this.pending = new Map();
    ws.addEventListener('message', ev => {
      let m; try { m = JSON.parse(ev.data); } catch { return; }
      if (m.id && this.pending.has(m.id)) {
        const { resolve, reject, timer } = this.pending.get(m.id);
        this.pending.delete(m.id);
        clearTimeout(timer);
        m.error ? reject(new Error(m.error.message)) : resolve(m.result);
      }
    });
    ws.addEventListener('close', () => {
      for (const {reject, timer} of this.pending.values()) {
        clearTimeout(timer);
        reject(new Error('CDP connection closed'));
      }
      this.pending.clear();
    });
  }
  send(method, params = {}) {
    return new Promise((resolve, reject) => {
      const id = ++this.seq;
      const timer = setTimeout(() => {
        if (this.pending.has(id)) { this.pending.delete(id); reject(new Error('timeout ' + method)); }
      }, 15000);
      this.pending.set(id, { resolve, reject, timer });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  static async connect(url) {
    const ws = new WebSocket(url);
    await new Promise((res, rej) => {
      ws.addEventListener('open', res, { once: true });
      ws.addEventListener('error', () => rej(new Error('WS connect failed')), { once: true });
    });
    return new CDP(ws);
  }
}

const main = async () => {
  for (let i = 0; i < 40; i++) {
    try {
      const r = await fetch(`${BASE}/json/version`, { signal: AbortSignal.timeout(800) });
      if (r.ok) break;
    } catch {}
    await sleep(300);
  }
  const list = await (await fetch(`${BASE}/json/list`)).json();
  const page = list.find(x => x.type === 'page');
  if (!page) throw new Error('NO_PAGE');
  const cdp = await CDP.connect(page.webSocketDebuggerUrl);
  try {
    await cdp.send('Network.enable');
    const {cookies} = await cdp.send('Network.getAllCookies');
    let removed = 0;
    for (const cookie of cookies || []) {
      if (!/(^|\.)(douyin\.com|iesdouyin\.com)$/i.test(cookie.domain || '')) continue;
      await cdp.send('Network.deleteCookies', {
        name: cookie.name, domain: cookie.domain, path: cookie.path,
        ...(cookie.partitionKey ? {partitionKey: cookie.partitionKey} : {}),
      });
      removed++;
    }
    for (const origin of ['https://www.douyin.com', 'https://www.iesdouyin.com',
                          'https://creator.douyin.com']) {
      await cdp.send('Storage.clearDataForOrigin', {
        origin,
        storageTypes: 'local_storage,indexeddb,cache_storage,websql,service_workers',
      });
    }
    let url = '';
    if (!silent) {
      await cdp.send('Page.navigate', { url: 'https://www.douyin.com/user/self' });
      await sleep(2500);
      const result = await cdp.send('Runtime.evaluate', {expression: 'location.href', returnByValue: true});
      url = result?.result?.value || '';
    }
    console.log('__SWITCH__' + JSON.stringify({ ok: true, removed, url }));
  } finally {
    if (closeBrowser) {
      try { await cdp.send('Browser.close'); } catch {}
    }
    cdp.ws.close();
  }
};

main().catch(e => {
  console.log('__SWITCH__' + JSON.stringify({ ok: false, error: String(e.message || e) }));
});
