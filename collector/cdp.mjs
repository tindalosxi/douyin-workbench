/* Real collector: drives a local Chromium browser over CDP and captures the
 * platform's own XHR responses while the page is rendered by the real browser.
 * No signature reverse-engineering, no third-party API key, no npm packages.
 * Requires Node >= 22 (global WebSocket).
 *
 * Usage: node cdp.mjs '<json config>'
 */
import { spawn } from 'node:child_process';
import { readFileSync, unlinkSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';

const CFG = JSON.parse(process.argv[2] || '{}');
const {
  mode = 'account_posts', url = '', keyword = '', limit = 30, timeout = 90,
  browserPath = '', port = 9222, profile = '', headless = true,
  ingestUrl = 'http://127.0.0.1:8766/api/collector/ingest',
  accountName = '', platform = 'douyin', doIngest = true, extra = {}, assumeLogin = false,
} = CFG;

// 地址池：每次采集走一个指定出口。没有 proxy 就是本机直连，行为与以前一致。
const proxy = CFG.proxy && CFG.proxy.server ? CFG.proxy : null;
const reuseExisting = CFG.reuseExisting !== false;

const PORT = Number(port) || 9222;
const BASE = `http://127.0.0.1:${PORT}`;
const SELFTEST_URL = 'http://127.0.0.1:8766/api/collector/selftest-page';

function out(obj) { console.log('__RESULT__' + JSON.stringify(obj)); }
function log(msg) { console.error('[cdp] ' + msg); }

/** filled once the collection loop starts; ingest() needs profile/hot payloads too */
let bucketsRef = null;

const searchAllPages = extra.search_all_pages === true;
const stopAtSearchTarget = !searchAllPages || extra.stop_at_search_target === true;
// force_tab：把这一路分片锁死在「视频」或「综合」标签页。
// 同一个关键词在两个标签页下是不同的候选池，冲大数量时各扫一个比在一个页面死翻页划算。
const forcedTab = extra.force_tab === 'video' ? 'video' : extra.force_tab === 'general' ? 'general' : '';
const firstSearchTab = forcedTab || (extra.content_type === '只要视频' || (searchAllPages && extra.expand_tabs) ? 'video' : 'general');

function searchUrl(type = firstSearchTab) {
  const p = new URLSearchParams();
  p.set('type', type);
  const sortMap = { '最多点赞': '1', '最新发布': '2' };
  if (sortMap[extra.sort]) p.set('sort_type', sortMap[extra.sort]);
  const timeMap = { '最近一天': '1', '最近一周': '7', '最近一个月': '30',
    '最近三个月': '90', '最近半年': '180' };
  if (timeMap[extra.publish_time]) p.set('publish_time', timeMap[extra.publish_time]);
  const durMap = { '1分钟以内': '0-1', '1-5分钟': '1-5', '5分钟以上': '5-10000' };
  if (durMap[extra.duration]) p.set('filter_duration', durMap[extra.duration]);
  return `https://www.douyin.com/search/${encodeURIComponent(keyword)}?${p.toString()}`;
}

const SEARCH_ROUTE = /\/search\/(?:general|item|video)\/|\/general\/search\//;
const comparable = value => String(value || '').normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]/gu, '');
const keywordParts = keyword.normalize('NFKC').trim().split(/\s+/).map(comparable).filter(Boolean);

function searchRowMatches(row) {
  if (!row['作品ID']) return false;
  if (extra.music_id || extra.music_title) {
    const id = row['音乐ID'];
    const same = (a, b) => String(a || '').normalize('NFKC').trim().toLowerCase()
      === String(b || '').normalize('NFKC').trim().toLowerCase();
    if (extra.music_id && id !== extra.music_id) return false;
    if (!extra.music_id && (!same(row['音乐'], extra.music_title)
      || (extra.music_author && !same(row['音乐作者'], extra.music_author)))) return false;
  }
  const title = comparable(row['标题']);
  const matchesTitle = (!extra.match_title || keywordParts.every(term => title.includes(term))) &&
    (!extra.title_terms?.length || extra.title_terms.some(term => title.includes(term)));
  const type = row['内容类型'];
  const seconds = row['时长'];
  const ranges = { '1分钟以内': [0, 60], '1-5分钟': [60, 300], '5分钟以上': [300, Infinity] };
  const days = { '最近一天': 1, '最近一周': 7, '最近一个月': 30, '最近三个月': 90, '最近半年': 180 };
  const range = ranges[extra.duration];
  const maxDays = extra.max_age_days || days[extra.publish_time];
  const minSeconds = Number(extra.min_duration_seconds) || 0;
  const maxSeconds = Number(extra.max_duration_seconds) || 0;
  const timestamp = Number(row['发布时间戳']) * 1000;
  const publishDay = timestamp > 0 && timestamp <= Date.now()
    ? new Date(timestamp + 8 * 3600000).toISOString().slice(0, 10) : '';
  return matchesTitle && row['点赞数'] >= (extra.min_likes || 0) &&
    (extra.content_type !== '只要图文' || type === 'image') &&
    (extra.content_type !== '只要视频' || type === 'video') &&
    (!range || (type === 'video' && seconds > 0 && seconds > range[0] && seconds <= range[1])) &&
    (!(minSeconds || maxSeconds) || (type === 'video' && seconds > 0 && seconds >= minSeconds &&
      (!maxSeconds || seconds <= maxSeconds))) &&
    (!extra.publish_day || publishDay === extra.publish_day) &&
    (!maxDays || ((extra.stop_at_search_target || extra.require_publish_time === false) && !extra.require_publish_time && !timestamp) ||
      (publishDay && Date.now() - timestamp <= maxDays * 86400000));
}

function targetUrl() {
  if (mode === 'selftest') return SELFTEST_URL;
  if (mode === 'keyword_search') return searchUrl();
  if (mode === 'hot_search') return 'https://www.douyin.com/hot';
  return url || 'https://www.douyin.com/';
}

async function devtoolsReady() {
  try {
    const r = await fetch(`${BASE}/json/version`, { signal: AbortSignal.timeout(1200) });
    return r.ok;
  } catch { return false; }
}

async function waitDevtools(ms) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    if (await devtoolsReady()) return true;
    await sleep(350);
  }
  return false;
}

async function pageTarget(background, reusePage = false) {
  if (reusePage && !background) {
    // 账号同步优先复用用户已经打开、已经通过验证的主页标签；
    // 再开新标签会被抖音当成新会话弹验证码。
    try {
      const list = await fetch(BASE + '/json/list', {signal: AbortSignal.timeout(3000)});
      const pages = (await list.json()).filter(item => item.type === 'page'
        && !/验证码中间页|安全验证|请完成下列验证/.test(item.title || ''));
      const target = pages.find(item => /douyin\.com\/user\//.test(item.url || ''))
        || pages.find(item => /douyin\.com/.test(item.url || ''));
      if (target) {
        target.__reusedPage = true;
        return target;
      }
    } catch {}
  }
  if (background) {
    const response = await fetch(BASE + '/json/version', {signal: AbortSignal.timeout(3000)});
    if (!response.ok) throw new Error('CDP_BACKGROUND_TAB_UNAVAILABLE');
    const browser = await CDP.connect((await response.json()).webSocketDebuggerUrl);
    try {
      const {targetId} = await browser.send('Target.createTarget', {url:'about:blank', background:true});
      const list = await fetch(BASE + '/json/list', {signal: AbortSignal.timeout(3000)});
      const target = (await list.json()).find(item => item.id === targetId);
      if (target) return target;
      await browser.send('Target.closeTarget', {targetId}).catch(() => {});
      throw new Error('CDP_BACKGROUND_TAB_UNAVAILABLE');
    } finally {
      browser.ws.close();
    }
  }
  // 采集使用独立标签，不能导航用户正在登录或浏览的标签页。
  const created = await fetch(`${BASE}/json/new?about:blank`, { method: 'PUT' });
  if (!created.ok) throw new Error('CDP_NEW_TAB_FAILED');
  return await created.json();
}

async function closeTarget(target) {
  try { await fetch(`${BASE}/json/close/${encodeURIComponent(target.id)}`, {signal: AbortSignal.timeout(3000)}); } catch {}
}

async function closeOwnedBrowser(cdp, browser) {
  if (!browser) return;
  try { await cdp.send('Browser.close'); }
  catch { try { browser.kill(); } catch {} }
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
  send(method, params = {}, timeoutMs = 15000) {
    return new Promise((resolve, reject) => {
      const id = ++this.seq;
      // clear the guard timer on settle, otherwise it keeps the process alive
      const timer = setTimeout(() => {
        if (this.pending.has(id)) { this.pending.delete(id); reject(new Error('CDP timeout: ' + method)); }
      }, timeoutMs);
      this.pending.set(id, {
        resolve: v => { clearTimeout(timer); resolve(v); },
        reject: e => { clearTimeout(timer); reject(e); },
      });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  static async connect(wsUrl) {
    const ws = new WebSocket(wsUrl);
    await new Promise((resolve, reject) => {
      ws.addEventListener('open', resolve, { once: true });
      ws.addEventListener('error', () => reject(new Error('WEBSOCKET_CONNECT_FAILED')), { once: true });
    });
    return new CDP(ws);
  }
}

const MATCH = [/aweme\/v1\/web\//, /selftest-data/, /\/aweme\/post/, /comment\/list/, /general\/search/];
const matches = u => MATCH.some(re => re.test(u || ''));

/* ---- account profile / hot search / creator dashboard ---- */
const isProfileOther = u => /\/aweme\/v1\/web\/user\/profile\/other\//.test(u);
const isProfileSelf = u => /\/aweme\/v1\/web\/user\/profile\/self\//.test(u);
const isHotSearch = u => /\/aweme\/v1\/web\/hot\/search\/list\//.test(u);
const isCreatorDash = u => /\/aweme\/v1\/web\/creator\/(overview|dashboard)/.test(u);

function pickAvatar(u) {
  const box = u.avatar_larger || u.avatar_300x300 || u.avatar_medium || u.avatar_thumb || {};
  const list = box.url_list || [];
  return list[0] || '';
}

/** The user page's own JSON -> the fields the workbench actually shows. */
function normalizeUser(u) {
  return {
    sec_uid: u.sec_uid || '',
    uid: u.uid || '',
    unique_id: u.unique_id || u.short_id || '',
    nickname: u.nickname || '',
    signature: u.signature || '',
    avatar: pickAvatar(u),
    followers: u.follower_count ?? 0,
    following: u.following_count ?? 0,
    total_likes: u.total_favorited ?? 0,
    aweme_count: u.aweme_count ?? 0,
    favoriting_count: u.favoriting_count ?? 0,
    city: u.city || '',
    ip_location: u.ip_location || '',
    verified: u.custom_verify || u.enterprise_verify_reason || '',
    live_status: u.live_status ?? 0,
  };
}

function normalizeHot(json) {
  const list = json.word_list || json.data?.word_list || json.data?.list || [];
  return (Array.isArray(list) ? list : []).map((w, i) => ({
    rank: Number(w.position || i + 1),
    word: w.word || w.sentence || '',
    hot_value: w.hot_value ?? w.hot_value_desc ?? 0,
    label: w.label ?? w.event_time ?? '',
    sentence_id: w.sentence_id || '',
  })).filter(x => x.word);
}

function ts(v) {
  if (!v) return '';
  if (typeof v === 'string' && /^\d{4}-\d{2}-\d{2}/.test(v)) return v.slice(0, 10);
  const n = Number(v);
  if (!Number.isFinite(n) || n <= 0) return String(v).slice(0, 10);
  const d = new Date(n > 1e12 ? n : n * 1000);
  return isNaN(d.getTime()) ? '' : d.toISOString().slice(0, 10);
}

function firstUrl(obj) {
  const list = (obj && obj.url_list) || [];
  return list.find(u => /^https?:/.test(u || '')) || '';
}

function normalizeAweme(a) {
  const st = a.statistics || {};
  const video = a.video || {};
  const cover = (video.cover || video.origin_cover || {}).url_list || [];
  const id = a.aweme_id || a.awemeId || '';
  const bitrates = Array.isArray(video.bit_rate) ? video.bit_rate.slice() : [];
  bitrates.sort((x, y) => (y.bit_rate || 0) - (x.bit_rate || 0));
  const videoUrls = [...new Set([video.play_addr_h264, video.play_addr, ...bitrates.slice(0, 3).map(x => x.play_addr),
      video.download_addr].flatMap(item => item?.url_list || []))].filter(url => /^https?:/.test(url || ''));
  const videoUrl = videoUrls[0] || '';
  const images = (a.images || []).map(im => firstUrl(im)).filter(Boolean);
  const cla = video.cla_info || a.cla_info || {};
  const captions = (cla.caption_infos || [])
    .map(c => c.url || c.caption_url || '')
    .filter(Boolean);
  return {
    '标题': a.desc || a.title || '',
    '作品ID': String(id),
    '发布时间戳': Number(a.create_time || 0),
    // 分享链接带 mid/region 等一次性参数，每次同步都不一样 -> 统一用作品 id 的稳定地址
    '链接': id ? `https://www.douyin.com/${images.length ? 'note' : 'video'}/${id}` : (a.share_url || ''),
    '封面': cover[0] || images[0] || '',
    '发布时间': mode === 'keyword_search' && Number(a.create_time) > 0
      ? new Date(Number(a.create_time) * 1000).toISOString() : ts(a.create_time),
    '点赞数': st.digg_count ?? null,
    '评论数': st.comment_count ?? null,
    '收藏数': st.collect_count ?? null,
    '分享数': st.share_count ?? null,
    '播放量': st.play_count ?? null,
    '时长': video.duration ? Number(video.duration) / 1000 : 0,
    // 视频简介和 OCR 不是音频转写，不能作为口播逐字稿。
    '口播文案': '',
    '博主': (a.author || {}).nickname || accountName || '',
    '粉丝数': (a.author || {}).follower_count ?? 0,
    // 搜索结果和主页作品都带 music 对象：音乐榜直接用这里的 BGM，不必逐条开详情页。
    '音乐': (a.music || {}).title || '',
    '音乐ID': String(a.music?.id_str || ''),
    '音乐作者': (a.music || {}).author || '',
    '作者sec_uid': (a.author || {}).sec_uid || '',
    '作者uid': String((a.author || {}).uid || ''),
    '视频地址': videoUrl,
    '视频候选地址': videoUrls.slice(0, 8),
    '图片地址': images.join(','),
    '内容类型': images.length ? 'image' : 'video',
    '字幕地址': captions[0] || '',
  };
}

function normalizeComment(c) {
  return {
    '评论ID': String(c.cid || c.comment_id || ''),
    '内容': c.text || c.content || '',
    '用户': (c.user || {}).nickname || '',
    '点赞': c.digg_count ?? null,
    '时间': ts(c.create_time),
    'IP': c.ip_label || '',
    '回复数': c.reply_comment_total ?? null,
  };
}

function extract(json, buckets) {
  const containers = [
    json.aweme_list, json.data, json.aweme_detail ? [json.aweme_detail] : null,
    json.comments, json.comment_list,
  ];
  for (const arr of containers) {
    if (!Array.isArray(arr)) continue;
    for (const item of arr) {
      if (!item || typeof item !== 'object') continue;
      if (item.text !== undefined || item.content !== undefined) {
        buckets.comments.push(normalizeComment(item));
      } else {
        const a = item.aweme_info || item.aweme || item;
        if (a.aweme_id || a.desc || a.statistics) buckets.rows.push(normalizeAweme(a));
      }
    }
  }
  // nested search payloads
  if (Array.isArray(json.data)) {
    for (const d of json.data) {
      const inner = d?.aweme_info || d?.aweme_mix_info?.mix_items;
      if (inner && !Array.isArray(inner) && inner.aweme_id) buckets.rows.push(normalizeAweme(inner));
      if (Array.isArray(inner)) inner.forEach(x => buckets.rows.push(normalizeAweme(x.aweme_info || x)));
    }
  }
}

async function probeAuthSettled(cdp, mode, url) {
  const first = await probeAuth(cdp);
  if (!first.captcha || mode !== 'account_profile' || !url) return first;
  // 抖音偶尔先落到「验证码中间页」再跳回主页；直接按验证失败会误报。
  // 账号主页场景下重新导航一次再探测，仍拦截才认定为真验证。
  try {
    await cdp.send('Page.navigate', { url }, 8000);
    await sleep(2500);
    const retry = await probeAuth(cdp);
    if (!retry.captcha) {
      log('captcha probe cleared after reload');
      return retry;
    }
  } catch {}
  return first;
}

async function probeAuth(cdp) {
  const auth = { logged_in: false, session_cookie: false, login_wall: false, captcha: false };
  try {
    // sessionid is HttpOnly -> document.cookie cannot see it, read the CDP cookie jar
    const jar = await cdp.send('Network.getAllCookies', {}, 3000);
    const ses = (jar?.cookies || []).find(
      c => c.name === 'sessionid' && /(^|\.)douyin\.com$/.test(c.domain || ''));
    auth.session_cookie = !!(ses && ses.value);
    const probe = await cdp.send('Runtime.evaluate', {
      expression: `(() => {
        const t = (document.body && document.body.innerText) || '';
        const title = document.title || '';
        const visibleChallenge = [...document.querySelectorAll(
          '#captcha_container, #captcha-verify-image, [id^="secsdk-captcha"], [class*="captcha_verify_container"]'
        )].some(el => {
          const style = getComputedStyle(el);
          return el.getClientRects().length > 0 && style.visibility === 'visible' && style.opacity !== '0';
        });
        const standaloneChallenge = /^(?:抖音\\s*[·|–—-]\\s*)?(?:验证码中间页|安全验证)(?:\\s*[·|–—-]\\s*抖音)?$/.test(title.trim())
          || /^\\s*请完成下列验证(?:\\s|[:：]|$)/.test(t);
        const strictCaptcha = standaloneChallenge || visibleChallenge;
        return {
          wall: /登录后即可搜索|登录后查看|登录后更多/.test(t),
          modal: !!document.querySelector('[data-e2e="login-modal"], .login-mask, #login-panel-new'),
          captcha: ${mode === 'account_profile'} ? strictCaptcha
            : /验证码中间页|请完成下列验证|拖动滑块|完成验证|安全验证/.test(title + ' ' + t),
          title,
        };
      })()`,
      returnByValue: true,
    }, 3000);
    const v = probe?.result?.value || {};
    auth.login_wall = !!(v.wall || v.modal);
    auth.captcha = !!v.captcha;
    auth.page_title = v.title || '';
    auth.logged_in = auth.session_cookie && !auth.login_wall && !auth.captcha;
  } catch (e) { log('auth probe failed: ' + e.message); }
  return auth;
}

async function ingest(rows, comments, meta) {
  if (!doIngest) return { ingested: 0, skipped: true };
  const body = JSON.stringify({
    source: 'cdp', mode,
    // 视频评论模式只入库评论；rows 里混着推荐流/收藏，不能当这条视频的作品
    rows: mode === 'video_comments' ? [] : rows,
    comments,
    account_name: accountName, platform,
    // 评论必须挂到这条视频的 url 上，否则 FULL CONTENT 按 url 查不到
    post_url: mode === 'video_comments' ? (url || '') : '',
    // 批次要记住关键词，否则「刷新数据」只能从批次名里猜
    keyword: keyword || '',
    source_url: url || '',
    user: bucketsRef?.user || null,
    hot: bucketsRef?.hot || [],
  });
  const r = await fetch(ingestUrl, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body,
    signal: AbortSignal.timeout(20000),
  });
  return await r.json();
}

async function main() {
  const started = Date.now();
  let browser = null;
  let reused = reuseExisting && await devtoolsReady();
  if (!reused) {
    if (!browserPath) throw new Error('BROWSER_NOT_FOUND');
    const args = [
      `--remote-debugging-port=${PORT}`,
      `--user-data-dir=${profile}`,
      '--no-first-run', '--no-default-browser-check', '--disable-features=Translate',
      '--disable-blink-features=AutomationControlled',
      ...(proxy ? [`--proxy-server=${proxy.server}`, '--proxy-bypass-list=localhost;127.0.0.1',
        '--disable-quic'] : []),
      ...(headless ? ['--headless=new', '--disable-gpu']
        : (CFG.offscreen ? ['--window-position=-32000,-32000', '--window-size=1280,900',
          '--disable-background-timer-throttling', '--disable-renderer-backgrounding'] : [])),
      'about:blank',
    ];
    browser = spawn(browserPath, args, { stdio: 'ignore', windowsHide: Boolean(headless) });
    browser.on('error', e => log('spawn error ' + e.message));
    if (!await waitDevtools(15000)) throw new Error('DEVTOOLS_NOT_READY');
    // 有头离屏：窗口马上隐藏，任务栏/Alt-Tab 里不出现，但内核仍是有头模式。
    if (!headless && CFG.offscreen && browser.pid && CFG.pythonPath && CFG.hideScript) {
      try {
        spawn(CFG.pythonPath, [CFG.hideScript, String(browser.pid)],
          { stdio: 'ignore', windowsHide: true }).unref();
      } catch {}
    }
  }

  const t = await pageTarget(reused && headless, Boolean(CFG.reusePage));
  const reusedPage = Boolean(t.__reusedPage);
  const cdp = await CDP.connect(t.webSocketDebuggerUrl);
  await cdp.send('Page.enable');
  await cdp.send('Network.enable');
  await cdp.send('Runtime.enable');

  // 统计这次采集实际走了多少流量（代理按 GB 计费时用来算成本），并按资源类型拆开，
  // 好判断「省流量」到底省在哪、有没有挡漏。
  let bytesIn = 0;
  const bytesByType = {};
  const reqTypes = new Map();
  cdp.on(m => {
    if (m.method === 'Network.requestWillBeSent') {
      reqTypes.set(m.params.requestId, (m.params.type || 'Other'));
    } else if (m.method === 'Network.loadingFinished') {
      const size = Number(m.params && m.params.encodedDataLength) || 0;
      bytesIn += size;
      const type = reqTypes.get(m.params.requestId) || 'Other';
      bytesByType[type] = (bytesByType[type] || 0) + size;
    }
  });

  // 住宅/移动代理按流量计费，而搜索页最费流量的是封面图和视频分片；
  // 作品数据本身在 JSON 里（封面地址是字段），所以挡掉媒体不影响采集结果。
  if (CFG.blockMedia) {
    try {
      await cdp.send('Network.setBlockedURLs', {
        urls: ['*.jpg*', '*.jpeg*', '*.png*', '*.webp*', '*.gif*', '*.avif*',
          '*.mp4*', '*.m4s*', '*.ts*', '*.webm*'],
      });
    } catch (e) { log('block media failed: ' + e.message); }
  }

  // 带账号密码的代理：Chrome 不认 --proxy-server 里内嵌的凭据，
  // 只能靠 Fetch 域接住 407 的 authRequired 再把用户名密码递回去。
  if (proxy && proxy.username) {
    try {
      await cdp.send('Fetch.enable', {
        handleAuthRequests: true,
        patterns: [{ urlPattern: '*', requestStage: 'Request' }],
      });
      cdp.on(m => {
        if (m.method === 'Fetch.requestPaused') {
          cdp.send('Fetch.continueRequest', { requestId: m.params.requestId }).catch(() => {});
        } else if (m.method === 'Fetch.authRequired') {
          cdp.send('Fetch.continueWithAuth', {
            requestId: m.params.requestId,
            authChallengeResponse: {
              response: 'ProvideCredentials',
              username: proxy.username || '',
              password: proxy.password || '',
            },
          }).catch(() => {});
        }
      });
    } catch (e) { log('proxy auth setup failed: ' + e.message); }
  }

  // 地址池的临时 profile 是干净的：登录态由 Python 从登录浏览器导出来（cookies.json），
  // 这里在第一次导航之前灌进去。灌完立刻删掉明文文件，别让它一直躺在磁盘上。
  let injectedCookies = 0;
  if (CFG.loginEpoch && !reused) {
    const marker = join(profile, 'lct-login-epoch');
    let previous = '';
    try { previous = readFileSync(marker, 'utf8'); } catch {}
    if (previous !== CFG.loginEpoch) {
      try {
        const {cookies} = await cdp.send('Network.getAllCookies');
        for (const cookie of cookies || []) {
          if (/(^|\.)(douyin\.com|iesdouyin\.com)$/.test(cookie.domain)) {
            await cdp.send('Network.deleteCookies', {
              name: cookie.name, domain: cookie.domain, path: cookie.path,
            });
          }
        }
        for (const origin of ['https://www.douyin.com', 'https://www.iesdouyin.com', 'https://creator.douyin.com']) {
          await cdp.send('Storage.clearDataForOrigin', {
            origin, storageTypes: 'local_storage,indexeddb,cache_storage,service_workers',
          });
        }
        writeFileSync(marker, CFG.loginEpoch);
      } catch (error) {
        if (CFG.cookiesFile) { try { unlinkSync(CFG.cookiesFile); } catch {} }
        await closeOwnedBrowser(cdp, browser);
        cdp.ws.close();
        throw error;
      }
    }
  }
  if (CFG.cookiesFile) {
    try {
      const payload = JSON.parse(readFileSync(CFG.cookiesFile, 'utf8'));
      const cookies = (payload && payload.cookies) || [];
      if (cookies.length) {
        await cdp.send('Network.setCookies', { cookies }, 10000);
        injectedCookies = cookies.length;
        log(`injected ${cookies.length} cookies`);
      }
    } catch (e) {
      log('cookie inject failed: ' + e.message);
    }
    try { unlinkSync(CFG.cookiesFile); } catch {}
  }

  // Headless is the norm for collection (no window popping up in the user's face),
  // but "HeadlessChrome/x" in the UA and a defined navigator.webdriver are the two
  // loudest bot signals. Mask both so headless behaves like a normal browser.
  if (headless) {    try {
      const v = await cdp.send('Browser.getVersion');
      const realUA = (v?.userAgent || '').replace(/HeadlessChrome/g, 'Chrome').replace(/HeadlessEdg/g, 'Edg');
      if (realUA) {
        await cdp.send('Network.setUserAgentOverride', {
          userAgent: realUA, acceptLanguage: 'zh-CN,zh;q=0.9', platform: 'Win32',
        });
      }
      await cdp.send('Page.addScriptToEvaluateOnNewDocument', {
        source: `(() => {
          Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
          Object.defineProperty(navigator, 'languages', { get: () => ['zh-CN','zh'] });
          Object.defineProperty(navigator, 'plugins', { get: () => [1,2,3,4,5] });
          window.chrome = window.chrome || { runtime: {} };
        })();`,
      });
    } catch (e) { log('headless mask failed: ' + e.message); }
  }

  const buckets = { rows: [], comments: [], user: null, self_user: null, hot: [], creator: null, postHasMore: null, commentHasMore: null };
  const profileUid = mode === 'account_profile' ? new URL(targetUrl()).pathname.split('/')[2] : '';
  const profilePostPages = new Map();
  let profilePause = null;
  const matchedProfile = () => profileUid === 'self'
    ? (buckets.self_user?.sec_uid ? buckets.self_user : null)
    : [buckets.user, buckets.self_user].find(user => profileUid && user?.sec_uid === profileUid);
  const profileHasMore = () => profilePostPages.get(matchedProfile()?.sec_uid) ?? null;
  const uniquePostCount = () => new Set(buckets.rows.map(row => row['链接'] || row['标题']).filter(Boolean)).size;
  const profileReady = total => Boolean(matchedProfile()) && (
    profileHasMore() === 0 || (total ?? (buckets.rows.length >= Number(limit) ? uniquePostCount() : 0)) >= Number(limit));
  bucketsRef = buckets;
  const seenRows = new Set(), seenComments = new Set();
  const captured = [];
  const requestUrls = new Map();
  let detailTarget = null;
  let riskResponse = false;
  let searchHttpStatus = null, searchAuthEvidence = '';
  const searchMatches = new Map(), searchPages = new Set(), seenSearchIds = new Set();
  const searchTabStops = {};
  const searchTabs = [firstSearchTab];
  let searchHasMore = null, searchStop = '', searchLastPageAt = 0;
  let searchTab = firstSearchTab;
  let searchTabStarted = Date.now();
  let searchGeneration = 0;
  let tabScrolls = 0;
  const allowVideoTab = !forcedTab && Boolean(extra.expand_tabs) && extra.content_type !== '只要图文';
  let searchSortConfirmed = false;
  let searchPause = null;
  const searchFinished = () => (stopAtSearchTarget && searchMatches.size >= Number(limit))
    || (searchHasMore === 0 && (!allowVideoTab || searchTabs.length > 1));
  const requestedQuery = keyword.normalize('NFKC').trim().replace(/\s+/g, ' ');
  const getSearchRequest = value => {
    if (!SEARCH_ROUTE.test(value)) return null;
    const request = new URL(value);
    if (!/(^|\.)douyin\.com$/i.test(request.hostname)) return null;
    const params = request.searchParams;
    const actual = (params.get('keyword') || params.get('query') || '').normalize('NFKC').trim().replace(/\s+/g, ' ');
    return actual === requestedQuery ? request : null;
  };

  const absorb = (u, json) => {
    // 作品列表的 has_more=0 表示"已经到底了"，可用于提前收工，别白等满 timeout
    if (mode !== 'account_profile' && /\/aweme\/post\//.test(u) && json.has_more !== undefined) {
      buckets.postHasMore = Number(json.has_more);
    }
    if (isProfileOther(u) && json.user) { buckets.user = normalizeUser(json.user); return true; }
    if (isProfileSelf(u) && json.user) { buckets.self_user = normalizeUser(json.user); return true; }
    if (isHotSearch(u)) {
      const h = normalizeHot(json);
      if (h.length) { buckets.hot = h; return true; }
      return false;
    }
    if (isCreatorDash(u)) { buckets.creator = json; return true; }
    return false;
  };

  cdp.on(m => {
    if (m.method === 'Network.responseReceived') {
      const u = m.params?.response?.url || '';
      if (mode === 'keyword_search' && [403, 429].includes(m.params?.response?.status) && getSearchRequest(u)) {
        riskResponse = true;
        searchHttpStatus = m.params.response.status;
      }
      if (matches(u)) requestUrls.set(m.params.requestId, {url: u, generation: searchGeneration});
    }
    if (m.method === 'Network.loadingFinished') {
      const id = m.params.requestId;
      const request = requestUrls.get(id);
      if (!request) return;
      const {url: u, generation} = request;
      requestUrls.delete(id);
      cdp.send('Network.getResponseBody', { requestId: id }).then(res => {
        let text = res?.body || '';
        if (res?.base64Encoded) text = Buffer.from(text, 'base64').toString('utf8');
        let json; try { json = JSON.parse(text); } catch { return; }
        captured.push({ url: u.slice(0, 140), status_code: json.status_code });
        if (mode === 'batch_details') {
          if (!detailTarget || !/\/aweme\/detail\//.test(u)) return;
          const item = json.aweme_detail;
          if (!item || !item.aweme_id) return;
          if (detailTarget.id && String(item.aweme_id) !== detailTarget.id) return;
          detailTarget.row = normalizeAweme(item);
          return;
        }
        if (absorb(u, json)) {
          if (mode === 'account_profile' && profileReady()) profilePause?.abort();
          return;
        }
        // 账号页面还会请求推荐流；只统计主页作品接口，避免推荐作品触发提前停止。
        if ((mode === 'account_profile' || mode === 'account_posts') && !/\/aweme\/post\//.test(u)) return;
        if (mode === 'account_profile') {
          if (Number(json.status_code ?? 0) !== 0) return;
          const actualUid = new URL(u).searchParams.get('sec_user_id');
          const expectedUid = profileUid === 'self' ? matchedProfile()?.sec_uid : profileUid;
          if (actualUid && expectedUid && actualUid !== expectedUid) return;
          const hasMore = String(json.has_more);
          if (actualUid && Array.isArray(json.aweme_list) && ['0', '1', 'false', 'true'].includes(hasMore)
              && profilePostPages.get(actualUid) !== 0) {
            profilePostPages.set(actualUid, Number(hasMore === '1' || hasMore === 'true'));
          }
        }
        if (mode === 'video_comments') {
          if (!/\/comment\/list\//.test(u) || Number(json.status_code ?? 0) !== 0) return;
          const expectedId = url.match(/\/(?:video|note)\/(\d+)/)?.[1];
          const actualId = new URL(u).searchParams.get('aweme_id');
          if (expectedId && actualId && actualId !== expectedId) return;
          const more = String(json.has_more);
          if (buckets.commentHasMore !== 0 && Object.hasOwn(json, 'comments')) {
            if (['0', 'false'].includes(more)) buckets.commentHasMore = 0;
            if (['1', 'true'].includes(more)) buckets.commentHasMore = 1;
          }
        }
        if (mode === 'hot_search' && !/\/channel\/hotspot/.test(u)) return;
        if (mode === 'keyword_search') {
          if (generation !== searchGeneration || Number(json.status_code || 0) !== 0) return;
          const siteRequest = getSearchRequest(u);
          if (!siteRequest) return;
          const {pathname, searchParams: params} = siteRequest;
          const routeTab = /\/search\/(?:item|video)\//.test(pathname) ? 'video' : 'general';
          if (searchAllPages && routeTab !== searchTab) return;
          const sort = { '最多点赞': '1', '最新发布': '2' }[extra.sort];
          const upstreamSort = params.get('sort_type');
          if (sort && upstreamSort === sort) searchSortConfirmed = true;
          if (sort && searchSortConfirmed && upstreamSort !== sort && upstreamSort !== null) return;
          const page = params.get('offset') ?? params.get('cursor') ?? json.cursor ?? searchPages.size;
          const pageKey = searchTab + ':' + page;
          if (!searchPages.has(pageKey)) searchLastPageAt = Date.now();
          searchPages.add(pageKey);
          const more = json.has_more ?? json.data?.has_more;
          if (more !== undefined && searchHasMore !== 0) searchHasMore = Number(more);
          const parsed = { rows: [], comments: [] };
          extract(json, parsed);
          for (const row of parsed.rows) {
            const id = row['作品ID'];
            if (id) seenSearchIds.add(id);
            if (searchRowMatches(row) && !searchMatches.has(id)) searchMatches.set(id, row);
          }
          if (searchFinished()) searchPause?.abort();
          return;
        }
        const before = buckets.rows.length + buckets.comments.length;
        extract(json, buckets);
        if (mode === 'account_profile' && profileReady()) profilePause?.abort();
        log(`captured ${u.split('?')[0].slice(-48)} +${buckets.rows.length + buckets.comments.length - before}`);
      }).catch(() => {});
    }
  });

  if (mode === 'batch_details') {
    const inputs = Array.isArray(extra.urls) ? extra.urls.slice(0, Number(limit)) : [];
    const failures = [];
    for (const input of inputs) {
      let parsed;
      try { parsed = new URL(input); } catch { failures.push({url: input, error: 'INVALID_URL'}); continue; }
      if (parsed.protocol !== 'https:' || !/(^|\.)douyin\.com$/i.test(parsed.hostname)) {
        failures.push({url: input, error: 'UNSUPPORTED_URL'}); continue;
      }
      const match = parsed.pathname.match(/\/(?:video|note)\/(\d+)/);
      detailTarget = {id: match?.[1] || parsed.searchParams.get('modal_id') || parsed.searchParams.get('vid') || '', row: null};
      try { await cdp.send('Page.navigate', {url: input}); }
      catch { failures.push({url: input, error: 'NAVIGATION_FAILED'}); continue; }
      const end = Date.now() + 12000;
      while (!detailTarget.row && Date.now() < end) await sleep(400);
      if (detailTarget.row) buckets.rows.push(detailTarget.row);
      else {
        const auth = await probeAuth(cdp);
        const landing = await cdp.send('Runtime.evaluate', {
          expression: '({hostname: location.hostname, path: location.pathname})',
          returnByValue: true,
        }, 3000).catch(() => null);
        const page = landing?.result?.value;
        const unresolved = parsed.hostname === 'v.douyin.com' &&
          page && (page.hostname === 'v.douyin.com' || page.path === '/');
        const error = auth.captcha ? 'CAPTCHA_REQUIRED' : unresolved ? 'UNRESOLVED_SHORT_LINK' :
          auth.login_wall ? 'LOGIN_REQUIRED' : 'NO_DETAIL';
        failures.push({url: input, error});
        if (auth.captcha || auth.login_wall) break;
      }
      detailTarget = null;
      await sleep(1200);
    }
    detailTarget = null;
    const unique = [...new Map(buckets.rows.map(r => [r['链接'], r])).values()];
    let saved = null, ingestError = '';
    try { saved = await ingest(unique, [], {}); } catch (e) { ingestError = String(e.message || e); }
    if (browser) await closeOwnedBrowser(cdp, browser);
    else if (!reusedPage) await closeTarget(t);
    try { cdp.ws.close(); } catch {}
    out({ok: !ingestError, mode, rows: unique.length, raw_rows: unique,
      requested: inputs.length, failures, captured_responses: captured.length,
      ingest: saved, ingest_error: ingestError, elapsed_ms: Date.now() - started,
      proxy: proxy ? {server: proxy.server, auth: Boolean(proxy.username)} : null});
    return;
  }

  await cdp.send('Page.navigate', { url: targetUrl() });
  const budgetMs = Number(timeout) * 1000;
  const effectiveLimit = mode === 'selftest' ? Math.min(Number(limit), 5) : Number(limit);
  let scrolls = 0;
  let authChecked = false, loginBlocked = false, captchaBlocked = false;
  let lastTotal = 0, lastGrowAt = Date.now(), lastRiskProbe = 0, searchLimited = false;
  while (Date.now() - started < budgetMs) {
    // 用去重后的数量判断是否达到目标，搜索响应可能包含同一作品多次。
    const total = mode === 'video_comments'
      ? new Set(buckets.comments.filter(c => c['内容']?.trim())
        .map(c => c['评论ID'] || JSON.stringify([c['内容'], c['用户'], c['时间']]))).size
      : mode === 'keyword_search' ? searchMatches.size
        : uniquePostCount();
    if (total > lastTotal) { lastTotal = total; lastGrowAt = Date.now(); }
    if (mode === 'keyword_search' && Date.now() - lastRiskProbe >= 3000) {
      lastRiskProbe = Date.now();
      const a = await probeAuth(cdp);
      if (a.captcha || riskResponse) {
        captchaBlocked = a.captcha;
        if (a.captcha) searchAuthEvidence = /验证码中间页/.test(a.page_title)
          ? 'captcha_title' : 'verification_text';
        break;
      }
    }
    if (mode === 'keyword_search') {
      if (stopAtSearchTarget && total >= effectiveLimit) { searchStop = 'target_reached'; break; }
      const nextTab = searchTabs.length === 1 && allowVideoTab
        ? (firstSearchTab === 'video' ? 'general' : 'video') : '';
      const stalled = tabScrolls >= 3 && Date.now() - (searchLastPageAt || searchTabStarted) > 16000;
      const stop = searchHasMore === 0 ? 'source_exhausted' :
        tabScrolls >= (searchAllPages ? 54 : 24) ? 'page_budget' :
          searchAllPages && nextTab && Date.now() - started >= budgetMs * 0.62 ? 'time_budget' :
            stalled ? (searchLastPageAt ? 'pagination_stalled' : 'no_search_response') : '';
      if (stop) {
        searchTabStops[searchTab] = stop;
        if (nextTab && budgetMs - (Date.now() - started) > 12000) {
          searchTab = nextTab;
          searchTabs.push(nextTab);
          searchGeneration++;
          searchHasMore = null;
          searchTabStarted = Date.now();
          searchLastPageAt = 0;
          tabScrolls = 0;
          await cdp.send('Page.navigate', {url: searchUrl(nextTab)});
          continue;
        }
        searchStop = Object.values(searchTabStops).some(value => value !== 'source_exhausted') &&
          stop === 'source_exhausted' ? 'partial_tabs' : stop;
        searchLimited = stop === 'page_budget';
        break;
      }
    }
    if (mode === 'video_comments' && (buckets.commentHasMore === 0 || riskResponse)) break;
    if (mode === 'account_profile') {
      if (profileReady(total) || (matchedProfile() && total > 0 && Date.now() - lastGrowAt > 9000)) break;
    } else if (mode === 'hot_search') {
      if (buckets.hot.length && Date.now() - started > 6000) break;
    } else if (mode !== 'keyword_search' && total >= effectiveLimit) break;
    // At 8s: if the profile is not logged in and nothing came back, stop early
    // instead of burning the whole timeout on a page that will never answer.
    if (!authChecked && !assumeLogin && mode !== 'selftest' && Date.now() - started > 8000) {
      authChecked = true;
      const a = await probeAuthSettled(cdp, mode, targetUrl());
      if (a.captcha) {
        log('slide captcha detected -> stop immediately');
        captchaBlocked = true;
        break;
      }
      if (!a.logged_in && total === 0) {
        log('not logged in + zero payload -> early exit (LOGIN_REQUIRED)');
        loginBlocked = true;
        break;
      }
    }
    if (captured.length === 0 && mode !== 'selftest' && Date.now() - started > 25000) {
      log('no target XHR after 25s -> early exit (login / risk control?)');
      break;
    }
    if (mode === 'keyword_search') {
      if (searchFinished()) continue;
      // 达标或确认已到最后一页即可收尾，正常翻页仍保持 3.5 秒间隔。
      searchPause = new AbortController();
      try {
        await sleep(3500, undefined, {signal: searchPause.signal});
      } catch (error) {
        if (error.name !== 'AbortError') throw error;
      } finally {
        searchPause = null;
      }
      if (riskResponse) break;
      if (searchFinished() || searchHasMore === 0) continue;
    } else if (mode === 'account_profile') {
      if (profileReady()) continue;
      profilePause = new AbortController();
      try {
        await sleep(1400, undefined, {signal: profilePause.signal});
      } catch (error) {
        if (error.name !== 'AbortError') throw error;
      } finally {
        profilePause = null;
      }
      if (profileReady()) continue;
    } else {
      await sleep(1400);
    }
    if (mode === 'keyword_search') {
      try {
        const point = await cdp.send('Runtime.evaluate', {
          expression: '({x: Math.floor(innerWidth * .62), y: Math.floor(innerHeight * .75), step: Math.max(400, innerHeight * 1.5)})',
          returnByValue: true,
        }, 3000);
        const { x, y, step } = point.result.value;
        await cdp.send('Input.dispatchMouseEvent', {type: 'mouseWheel', x, y, deltaX: 0, deltaY: step}, 3000);
        // 搜索结果页现在多半是一个内部滚动容器，只滚 window 会「到底了但没翻页」：
        // 收集页本身、内部滚动区都推一把，翻页才继续。
        await cdp.send('Runtime.evaluate', {
          expression: `(() => {
            const root = document.scrollingElement || document.documentElement;
            window.scrollTo(0, root.scrollHeight);
            let moved = 0;
            for (const el of document.querySelectorAll('div,main,section')) {
              if (el.clientHeight > 200 && el.scrollHeight > el.clientHeight + 50 &&
                  /(auto|scroll)/.test(getComputedStyle(el).overflowY)) {
                el.scrollTop = el.scrollHeight;
                moved++;
              }
            }
            return moved;
          })()`,
          returnByValue: true,
        }, 3000);
      } catch (error) { log('search pagination: ' + error.message); }
      tabScrolls++;
      scrolls++;
    } else if (mode !== 'video_comments' && mode !== 'hot_search' && scrolls < 200) {
      try {
        await cdp.send('Runtime.evaluate', {
          expression: `(() => {
            window.scrollTo(0, document.body.scrollHeight);
            for (const el of document.querySelectorAll('div,main,section')) {
              if (el.clientHeight > 200 && el.scrollHeight > el.clientHeight + 50 &&
                  /(auto|scroll)/.test(getComputedStyle(el).overflowY)) {
                el.scrollTop = el.scrollHeight;
              }
            }
          })()`,
          returnByValue: true,
        });
      } catch {}
      scrolls++;
    }
    // 评论区是独立滚动容器：先点「点击加载更多」，再滚评论面板
    if (mode === 'video_comments' && scrolls < 60) {
      try {
        await cdp.send('Runtime.evaluate', {
          expression: `(() => {
            const list = document.querySelector('[data-e2e="comment-list"]');
            let node = list;
            while (node && node !== document.body) {
              if (node.scrollHeight > node.clientHeight + 10) node.scrollTop = node.scrollHeight;
              node = node.parentElement;
            }
            if (list) for (const child of list.querySelectorAll('*')) {
              if (child.scrollHeight > child.clientHeight + 10 && /(auto|scroll)/.test(getComputedStyle(child).overflowY)) child.scrollTop = child.scrollHeight;
            }
            // 独立视频页的评论在主内容滚动区，隐藏的“加载更多”不能代替滚动。
            for (const el of document.querySelectorAll('div,main,section')) {
              if (el.clientHeight > 200 && el.clientWidth > 200 && el.scrollHeight > el.clientHeight + 50 &&
                  /(auto|scroll)/.test(getComputedStyle(el).overflowY)) el.scrollTop = el.scrollHeight;
            }
            const more = [...document.querySelectorAll('button')].find(b => {
              const rect = b.getBoundingClientRect();
              return rect.width > 0 && rect.height > 0 && /点击加载更多|加载更多/.test((b.textContent || '').trim());
            });
            if (more) more.click();
            window.scrollBy(0, 700);
            return 'scroll';
          })()`,
          returnByValue: true,
        });
      } catch {}
      scrolls++;
    }
  }

  // --- auth probe: distinguish "not logged in" from "risk control" ---------
  const auth = await probeAuthSettled(cdp, mode, targetUrl());

  const searchRows = [...searchMatches.values()];
  if (extra.sort === '最多播放') {
    searchRows.sort((a, b) => b['播放量'] - a['播放量']);
  }
  if (extra.sort === '综合互动热度') {
    const activity = row => ['点赞数', '评论数', '收藏数', '分享数']
      .reduce((sum, field) => sum + (Number(row[field]) || 0), 0);
    searchRows.sort((a, b) => activity(b) - activity(a));
  }
  if (extra.sort === '最多点赞') searchRows.sort((a, b) => b['点赞数'] - a['点赞数']);
  if (extra.sort === '最新发布') searchRows.sort((a, b) => b['发布时间戳'] - a['发布时间戳']);
  const rows = (mode === 'keyword_search' ? searchRows : buckets.rows).filter(r => {
    const k = r['链接'] || r['标题'];
    if (!k || seenRows.has('__seen__' + k)) return false;
    seenRows.add('__seen__' + k); return true;
  }).slice(0, Number(limit));
  const comments = buckets.comments.filter(c => {
    const k = c['评论ID'] || JSON.stringify([c['内容'], c['用户'], c['时间']]);
    if (!c['内容']?.trim() || seenComments.has(k)) return false;
    seenComments.add(k); return true;
  }).slice(0, Number(limit));

  let ingestResult = null, ingestError = '';
  try { ingestResult = await ingest(rows, comments, {}); }
  catch (e) { ingestError = String(e.message || e); }

  if (browser) await closeOwnedBrowser(cdp, browser);
  else await closeTarget(t);
  try { cdp.ws.close(); } catch {}

  const login_required = !auth.captcha && !auth.logged_in && rows.length === 0 && comments.length === 0 &&
    (mode !== 'video_comments' || buckets.commentHasMore !== 0 || auth.login_wall);
  const captcha_required = auth.captcha || captchaBlocked;
  const result = {
    ok: true, mode, reused_existing_browser: reused,
    auth: {captcha: auth.captcha, login_wall: auth.login_wall, logged_in: auth.logged_in,
           page_title: auth.page_title || ''},
    proxy: proxy ? {server: proxy.server, auth: Boolean(proxy.username)} : null,
    cookies_injected: injectedCookies,
    target: targetUrl(), captured_responses: captured.length,
    captured_sample: captured.slice(0, 8),
    rows: rows.length, comments: comments.length,
    user: buckets.user, self_user: buckets.self_user,
    hot: buckets.hot.slice(0, 50),
    creator: buckets.creator ? Object.keys(buckets.creator) : null,
    raw_rows: rows,
    ...(!doIngest && comments.length ? { raw_comments: comments } : {}),
    has_more: mode === 'account_profile' ? profileHasMore() : buckets.postHasMore,
    comments_has_more: buckets.commentHasMore,
    ...(mode === 'keyword_search' ? {search_pages: searchPages.size,
      search_seen: seenSearchIds.size, search_eligible: searchMatches.size, search_has_more: searchHasMore,
      search_tabs: searchTabs, search_tab_stops: searchTabStops,
      search_sort_confirmed: searchSortConfirmed, search_tab: searchTab,
      search_http_status: searchHttpStatus, search_auth_evidence: searchAuthEvidence ||
        (auth.login_wall ? 'login_wall' : auth.captcha ? 'verification_text' : ''),
      search_stop: searchStop || (captchaBlocked || riskResponse ? 'restricted' :
        loginBlocked ? 'login_required' : searchPages.size ? 'time_budget' : 'no_search_response')} : {}),
    scrolls, elapsed_ms: Date.now() - started,
    bytes_in: Math.round(bytesIn),
    bytes_by_type: Object.keys(bytesByType).sort((a, b) => bytesByType[b] - bytesByType[a])
      .reduce((acc, k) => { acc[k] = Math.round(bytesByType[k]); return acc; }, {}),
    risk_response: riskResponse, search_limited: searchLimited,
    ingest: ingestResult, ingest_error: ingestError,
    auth, login_required, captcha_required,
    ...(loginBlocked ? { early_exit: 'LOGIN_REQUIRED' } : {}),
    ...(captchaBlocked ? { early_exit: 'CAPTCHA_REQUIRED' } : {}),
    ...(captcha_required ? { error: 'CAPTCHA_REQUIRED' } : riskResponse ? { error: 'RISK_RESPONSE' } :
        login_required ? { error: 'LOGIN_REQUIRED' } : {}),
    note: rows.length || comments.length
      ? 'Captured from real browser XHR responses.'
      : captcha_required
        ? '抖音弹出滑块验证（页面标题「验证码中间页」）。这是风控，不是登录失效：'
          + '请在「打开登录浏览器」的窗口里手动拖一次滑块，之后短时间别连续采集。'
      : login_required
        ? (auth.login_wall
          ? '抖音已返回「登录后即可搜索」的登录墙，搜索接口根本没被触发。请先在「连接设置 → 采集」点「打开登录浏览器」扫码登录，再重试。'
          : '浏览器 profile 里没有抖音登录态（无 sessionid cookie）。请先在「连接设置 → 采集」点「打开登录浏览器」扫码登录，再重试。')
        : captured.length
          ? `Browser reached the site and intercepted ${captured.length} real API responses, but no post/comment list payload was returned. This is a risk-control gate (inspect status_code in captured_sample).`
          : proxy
            ? `经代理 ${proxy.server} 打开页面后没有任何接口响应：先回地址池点「检测」确认这个代理能访问抖音，再重试。`
            : 'No XHR captured at all. The page may not have loaded, the route changed, or the browser failed to start.',
  };
  out(result);
}

main().catch(e => {
  out({ ok: false, error: String(e.message || e), mode });
  process.exitCode = 0;
});
