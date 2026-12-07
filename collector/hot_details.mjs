/* 逐个打开抖音视频页，抓 /aweme/detail/，取作者粉丝、BGM、互动数。
   用法: node hot_details.mjs 9222 '["https://www.douyin.com/video/xxx", ...]' */
import { spawn } from 'node:child_process';
const port = process.argv[2] || '9222';
const urls = JSON.parse(process.argv[3] || '[]').slice(0, 12);
const browserPath = process.argv[4] || '';
const profile = process.argv[5] || '';
const BASE = `http://127.0.0.1:${port}`;
const sleep = ms => new Promise(r => setTimeout(r, ms));
let browser = null;

async function ready() {
  try { return (await fetch(`${BASE}/json/version`, {signal: AbortSignal.timeout(1200)})).ok; }
  catch { return false; }
}

class CDP {
  constructor(ws) {
    this.ws = ws; this.seq = 0; this.pending = new Map(); this.listeners = [];
    ws.addEventListener('message', ev => {
      let m; try { m = JSON.parse(ev.data); } catch { return; }
      if (m.id && this.pending.has(m.id)) {
        const { resolve, reject } = this.pending.get(m.id);
        this.pending.delete(m.id);
        m.error ? reject(new Error(m.error.message)) : resolve(m.result);
      } else if (m.method) this.listeners.forEach(fn => fn(m));
    });
  }
  on(fn) { this.listeners.push(fn); }
  send(method, params = {}) {
    return new Promise((resolve, reject) => {
      const id = ++this.seq;
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
      setTimeout(() => {
        if (this.pending.has(id)) { this.pending.delete(id); reject(new Error('timeout ' + method)); }
      }, 20000);
    });
  }
  static async connect(url) {
    const ws = new WebSocket(url);
    await new Promise((res, rej) => {
      ws.addEventListener('open', res, { once: true });
      ws.addEventListener('error', () => rej(new Error('WS')), { once: true });
    });
    return new CDP(ws);
  }
}

const main = async () => {
  if (!await ready()) {
    if (!browserPath || !profile) throw new Error('BROWSER_NOT_FOUND');
    browser = spawn(browserPath, [`--remote-debugging-port=${port}`, `--user-data-dir=${profile}`,
      '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check', 'about:blank'],
      {stdio: 'ignore', windowsHide: true});
    for (let i = 0; i < 60 && !await ready(); i++) await sleep(250);
    if (!await ready()) throw new Error('DEVTOOLS_NOT_READY');
  }
  let list;
  for (let i = 0; i < 20; i++) {
    try {
      list = await (await fetch(`${BASE}/json/list`)).json();
      if (list.some(x => x.type === 'page')) break;
    } catch {}
    await sleep(400);
  }
  if (!list) throw new Error('CDP_OFF');
  const response = await fetch(`${BASE}/json/new?about:blank`, {method: 'PUT'});
  if (!response.ok) throw new Error('CDP_NEW_TAB_FAILED');
  const page = await response.json();
  const cdp = await CDP.connect(page.webSocketDebuggerUrl);
  await cdp.send('Network.enable');
  await cdp.send('Page.enable');

  let detailReq = null;
  cdp.on(m => {
    if (m.method === 'Network.responseReceived' && /\/aweme\/v1\/web\/aweme\/detail\//.test(m.params.response.url)) {
      detailReq = m.params.requestId;
    }
  });

  const out = [];
  for (const url of urls) {
    detailReq = null;
    try {
      await cdp.send('Page.navigate', { url });
      for (let i = 0; i < 30; i++) {
        if (detailReq) break;
        await sleep(250);
      }
      if (!detailReq) { out.push({ url, ok: false, error: 'NO_DETAIL' }); continue; }
      const body = await cdp.send('Network.getResponseBody', { requestId: detailReq });
      const j = JSON.parse(body.body);
      const a = j.aweme_detail || j.aweme || {};
      const au = a.author || {};
      const mu = a.music || {};
      const st = a.statistics || {};
      out.push({
        url, ok: true,
        nickname: au.nickname || '',
        sec_uid: au.sec_uid || '',
        followers: au.follower_count ?? 0,
        following: au.following_count ?? 0,
        digg: st.digg_count ?? 0,
        comment: st.comment_count ?? 0,
        collect: st.collect_count ?? 0,
        share: st.share_count ?? 0,
        play: st.play_count ?? 0,
        music: mu.title || '',
        music_author: mu.author || '',
        desc: a.desc || '',
        aweme_id: a.aweme_id || '',
      });
    } catch (e) {
      out.push({ url, ok: false, error: String(e.message || e) });
    }
    await sleep(500);
  }
  console.log('__DETAILS__' + JSON.stringify(out));
  if (browser) { try { await cdp.send('Browser.close'); } catch {} }
  try { cdp.ws.close(); } catch {}
  if (!browser) { try { await fetch(`${BASE}/json/close/${encodeURIComponent(page.id)}`); } catch {} }
};

main().catch(e => { console.log('__DETAILS__' + JSON.stringify({ error: String(e.message || e) }));
  if (browser) { try { browser.kill(); } catch {} } });
