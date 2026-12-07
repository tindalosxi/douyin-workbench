"""热搜词 → 真实作品：一个榜单 = 一次真实搜索采集 + 一个可回看的批次。

九个榜单功能共用这一层。热搜词来自平台公开热搜接口，作品来自对热词的真实
搜索（浏览器里平台自己返回的列表），不是官方视频榜，也不是播放量榜。
这里只做三件事：按热词搜索、按明确规则筛选排序、把用了哪个词/搜索时间/
匹配程度写进批次备注，便于以后核对。
"""
import json
import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from . import addresspool, batches, browser, collectors, db, hot_public

# 搜索结果在进程内复用：连着跑几个榜单时不会为了同一批热词反复触发风控。
_SEARCH_CACHE = {}
_SEARCH_TTL = 600

PER_WORD = 30          # 单个热词最多取多少条搜索结果
MAX_TERM_SPAN = 6      # 中文核心词最长切片
BEIJING_TZ = timezone(timedelta(hours=8))
RECENT_BOARD_KINDS = frozenset({
    'hot_rising_hot', 'hot_topic_rank', 'hot_trend_rank', 'hot_video_hot',
    'hot_low_fan', 'hot_high_like_rate', 'hot_high_follow_rate',
    'hot_music_rank', 'music_video_samples',
})
DATED_BOARD_KINDS = RECENT_BOARD_KINDS | {'hot_today_hot'}


def _comparable(value):
    value = unicodedata.normalize('NFKC', str(value or '')).casefold()
    return ''.join(ch for ch in value if ch.isalnum())


def title_matches(word, title):
    term = _comparable(word)
    return bool(len(term) >= 2 and term in _comparable(title))


def core_terms(word):
    """热词的核心检索片段：英文整段，长中文词至少取四字片段。

    像「2026年APEC工商领导人峰会开幕」这种长热词，要求标题完整包含它几乎
    匹配不到作品；用核心片段判断标题是否沾边更接近真实搜索的语义。
    """
    text = unicodedata.normalize('NFKC', str(word or '')).casefold()
    terms = []
    for chunk in re.findall(r'[a-z0-9]+|[\u4e00-\u9fff]+', text):
        if chunk.isascii():
            if len(chunk) >= 3 and not chunk.isdigit():
                terms.append(chunk)
            continue
        minimum = 4 if len(chunk) >= 6 else min(3, len(chunk))
        if minimum < 2:
            continue
        for size in range(min(MAX_TERM_SPAN, len(chunk)), minimum - 1, -1):
            for start in range(0, len(chunk) - size + 1):
                terms.append(chunk[start:start + size])
    return list(dict.fromkeys(terms))


def match_level(word, title):
    """2=标题完整包含热词，1=标题包含热词核心片段，0=只是该热词的搜索结果。"""
    if title_matches(word, title):
        return 2
    comp = _comparable(title)
    return 1 if any(term in comp for term in core_terms(word)) else 0


def _likes(row):
    try:
        return int(row.get('点赞数') or row.get('likes') or 0)
    except (TypeError, ValueError):
        return 0


def _fans(row):
    try:
        return int(row.get('粉丝数') or row.get('followers') or 0)
    except (TypeError, ValueError):
        return 0


def likes_of(row):
    return _likes(row)


def fans_of(row):
    return _fans(row)



def _gap_wait():
    try:
        gap = max(0, int(db.get_setting('cdp_min_gap', '20') or 20))
    except ValueError:
        gap = 20
    wait = gap - (time.time() - browser._LAST_COLLECT['at'])
    if wait > 0:
        time.sleep(wait + 0.3)


def _cache_ttl():
    try:
        return max(60, int(db.get_setting('cdp_search_cache_sec', str(_SEARCH_TTL)) or _SEARCH_TTL))
    except ValueError:
        return _SEARCH_TTL


def publish_date_in_window(value, at, days):
    """纯日期按北京时间的自然日口径处理，有时间戳的数据按滚动时间处理。"""
    from datetime import date

    cn = BEIJING_TZ
    try:
        anchor = datetime.fromisoformat(str(at)).astimezone(cn)
        value = str(value or "").strip()
        if len(value) == 10:
            day = date.fromisoformat(value)
            return anchor.date() - timedelta(days=days - 1) <= day <= anchor.date()
        published = datetime.fromisoformat(value) if not value.isdigit() else datetime.fromtimestamp(int(value), cn)
        if published.tzinfo is None:
            published = published.replace(tzinfo=cn)
        return anchor - timedelta(days=days) <= published <= anchor
    except (ValueError, OverflowError, OSError):
        return False


def publication_time(value):
    try:
        value = str(value or '').strip()
        parsed = datetime.fromtimestamp(int(value), BEIJING_TZ) if value.isdigit() else datetime.fromisoformat(value)
        return parsed.replace(tzinfo=BEIJING_TZ) if parsed.tzinfo is None else parsed.astimezone(BEIJING_TZ)
    except (ValueError, OverflowError, OSError):
        return None


def beijing_day(value):
    parsed = publication_time(value)
    return parsed.date().isoformat() if parsed else ''


def published_on_beijing_day(value, at):
    day = beijing_day(value)
    return bool(day and day == beijing_day(at) and publish_date_in_window(value, at, 1))


def publication_matches_board(kind, value, at):
    if kind == 'hot_today_hot':
        return published_on_beijing_day(value, at)
    return kind not in RECENT_BOARD_KINDS or publish_date_in_window(value, at, 7)


def saved_today_matches(words, at, limit, min_likes):
    rows = db.query(
        "SELECT p.* FROM posts p JOIN batches b ON b.id=p.batch_id "
        "WHERE b.owner_account_id=? AND p.content_type='video' AND COALESCE(p.likes,0)>=? "
        "ORDER BY p.likes DESC,p.id DESC", (db.active_owner(), min_likes))
    matches = {}
    for row in rows:
        if not published_on_beijing_day(row['publish_at'], at):
            continue
        url = douyin_work_url(row['url'])
        if not url or url in matches:
            continue
        word = next((word for word in words if title_matches(word, row['title'])), '')
        if not word:
            continue
        try:
            raw = json.loads(row.get('raw') or '{}')
        except (TypeError, ValueError):
            raw = {}
        matches[url] = {**(raw if isinstance(raw, dict) else {}), **row, '链接': url,
                        'url': url, '_hot_word': word}
        if len(matches) >= limit:
            break
    return list(matches.values())


def douyin_work_url(value):
    try:
        url = urlsplit(str(value or '').strip())
    except ValueError:
        return ''
    match = re.fullmatch(r'/(video|note)/(\d+)/?', url.path)
    if url.scheme not in ('http', 'https') or url.hostname not in ('www.douyin.com', 'douyin.com') or not match:
        return ''
    return 'https://www.douyin.com/' + match[1] + '/' + match[2]


def _primary_candidates(keyword, limit, timeout, options, *, fast=False):
    mode = db.get_setting('collector_mode', 'cdp')
    if mode == 'http':
        endpoint = db.get_setting('collector_endpoint', '').strip()
        rows, error = collectors.fetch_endpoint(
            endpoint, {'type': 'keyword_search', 'keyword': keyword, 'limit': limit, **options},
            timeout=timeout)
        candidates = []
        for row in rows or []:
            url = douyin_work_url(row.get('url'))
            if not url:
                continue
            content_type = row.get('content_type') or ('image' if '/note/' in url else 'video')
            if options.get('content_type') == '只要视频' and content_type != 'video':
                continue
            item = {aliases[1]: row[field] for field, aliases in collectors.FIELD_ALIASES.items() if field in row}
            item.update(链接=url, 内容类型=content_type)
            candidates.append(item)
        return {'ok': not error, 'raw_rows': candidates, 'error': error or '',
                'note': '关联作品来自配置的 HTTP 采集端点。'}
    if mode != 'cdp':
        return {'ok': False, 'raw_rows': [], 'error': 'COLLECTOR_DISABLED'}
    # 地址池开着就按地址轮换着搜：连着跑几个榜单时，每个热词落在不同出口上，
    # 比在同一个 IP 上连打十几个搜索页安全得多。
    if not fast and addresspool.enabled() and int(addresspool.stats()['counts']['usable']) > 0:
        return browser.collect_pooled(mode='keyword_search', keyword=keyword, limit=limit,
                                      timeout=timeout, headless=True, do_ingest=False,
                                      extra=dict(options), attempts=2)
    if not fast:
        _gap_wait()
    return browser.collect(mode='keyword_search', keyword=keyword, limit=limit,
                           timeout=timeout, headless=True, do_ingest=False, extra=options,
                           **({"fast": True} if fast else {}))


def collect_candidates(keyword, limit, timeout, options):
    from . import dataxapi, relay, tikhub_search
    mode = db.get_setting('collector_mode', 'cdp')
    if mode == 'off':
        return _primary_candidates(keyword, limit, timeout, options)
    data_providers = [(provider, label) for provider, label in (('dataxapi', 'DataXAPI'), ('okdata', 'OKData'))
                      if dataxapi.enabled(provider)]
    api_sort = {'最多点赞': 'popular', '最新发布': 'latest'}.get(options.get('sort'), 'relevance')
    if data_providers:
        return _collect_gateway_candidates(keyword, limit, options, data_providers, api_sort)
    tikhub_enabled = tikhub_search.enabled()
    relay_enabled = relay.enabled() and bool(db.get_setting('relay_search_path', ''))
    error = ''
    if tikhub_enabled:
        relay_result = tikhub_search.videos(keyword, options, limit, page_budget=2)
        rows, error = relay_result['rows'], relay_result['error']
        if rows:
            return {'ok': True, 'raw_rows': rows, 'source': 'TikHub',
                    'note': tikhub_search.failure_text(error) if error else '关联作品由 TikHub 提供。'}
    if relay_enabled:
        result = relay.search(keyword, limit)
        if result.get('rows'):
            return {'ok': True, 'raw_rows': [{**row, '_data_source': '中转站'} for row in result['rows']],
                    'source': '中转站'}
        error = error or result.get('error')
    if tikhub_enabled or relay_enabled:
        return {'ok': False, 'error': tikhub_search.failure_text(error) if error else '中转站未返回作品', 'raw_rows': []}
    return _primary_candidates(keyword, limit, timeout, options)


def _collect_gateway_candidates(keyword, limit, options, providers, sort):
    from . import dataxapi

    wanted = min(limit, int(options.get('wanted') or limit))
    days = {'最近一天': 1, '最近一周': 7}.get(options.get('publish_time'))
    today = options.get('publish_day')
    now = db.now()
    found, errors, sources = {}, [], []

    def add(items, label):
        for item in items:
            row = collectors.normalize_row(item)
            url = douyin_work_url(row.get('url'))
            publish_at = row.get('publish_at')
            if not url or url in found:
                continue
            if options.get('content_type') == '只要视频' and '/video/' not in url:
                continue
            if today and not published_on_beijing_day(publish_at, now):
                continue
            if days == 7 and not publish_date_in_window(publish_at, now, days):
                continue
            if (row.get('likes') or 0) < (options.get('min_likes') or 0):
                continue
            if options.get('music_id') and str(row.get('music_id') or '') != options['music_id']:
                continue
            found[url] = {**row, '链接': url, '标题': row.get('title'), '发布时间': publish_at,
                          '点赞数': row.get('likes'), '粉丝数': row.get('followers'),
                          '内容类型': row.get('content_type'), '音乐ID': row.get('music_id'),
                          '音乐': row.get('music'), '音乐作者': row.get('music_author'), '_data_source': label}
            if label not in sources:
                sources.append(label)

    def pages(fetch, label, count):
        cursor, seen = '', set()
        for _ in range(count):
            rows, next_cursor, issue = fetch(cursor)
            add(rows, label)
            if issue:
                errors.append(label + '：' + issue)
            if len(found) >= wanted or issue or not next_cursor or next_cursor in seen:
                break
            seen.add(next_cursor)
            cursor = next_cursor

    if options.get('topic_id') and ('dataxapi', 'DataXAPI') in providers:
        pages(lambda cursor: dataxapi.hashtag_videos(options['topic_id'], sort, cursor), 'DataXAPI', 2)
    for provider, label in providers:
        if len(found) >= wanted:
            break
        window = {1: 'day', 7: 'week'}.get(days, '') if provider == 'dataxapi' else ''
        pages(lambda cursor: dataxapi.search(keyword, cursor=cursor, published_within=window, sort=sort, provider=provider),
              label, 3 if wanted >= 16 else 2)
    return {'ok': bool(found), 'raw_rows': list(found.values())[:limit], 'source': ' / '.join(sources),
            'error': '；'.join(dict.fromkeys(errors)) if not found else ''}


def search(word, per_word=PER_WORD, sort='最多点赞', timeout=60, video_only=False, publish_time='',
           publish_day='', exact_title=False, allow_related=False, topic_id='', wanted=0, min_likes=0):
    """真实搜索一个热词；同一热词在缓存期内不重复打平台。"""
    word = str(word or '').strip()
    if not word:
        return {'ok': False, 'rows': [], 'searched': 0, 'blocked': False,
                'error': 'EMPTY_WORD', 'at': db.now()}
    per_word = max(10, min(int(per_word or PER_WORD), 60))
    key = (db.active_owner(), db.get_setting('collector_mode', 'cdp'), db.get_setting('collector_endpoint', ''),
           word, sort, per_word, video_only, publish_time, publish_day, exact_title, allow_related, topic_id, wanted, min_likes)
    cached = _SEARCH_CACHE.get(key)
    if cached and time.time() - cached[0] < _cache_ttl():
        return dict(cached[1], cached=True)
    terms = list(filter(None, [_comparable(word), *core_terms(word)]))
    result = collect_candidates(word, per_word, timeout, {
        'sort': sort, 'publish_time': publish_time, 'publish_day': publish_day,
        'match_title': exact_title, 'title_terms': [] if exact_title else terms,
        'content_type': '只要视频' if video_only else '视频和图文都要', 'topic_id': topic_id,
        'wanted': wanted, 'min_likes': min_likes,
    })
    raw_rows = result.get('raw_rows') or []
    matches_title = title_matches if exact_title else match_level
    rows = [{**row, '_hot_word': word, '链接': url} for row in raw_rows
            if (url := douyin_work_url(row.get('链接'))) and (allow_related or matches_title(word, row.get('标题')))
            and (not video_only or (row.get('内容类型') or ('image' if '/note/' in url else 'video')) == 'video')]
    error = str(result.get('error') or '')
    blocked = bool(result.get('captcha_required') or result.get('risk_response') or
                   result.get('login_required') or error in ('SEARCH_COOLDOWN', 'TOO_FREQUENT', 'COLLECT_BUSY',
                                                            'NO_ENDPOINT', 'COLLECTOR_DISABLED'))
    out = {'ok': bool(result.get('ok')), 'rows': rows, 'searched': len(raw_rows),
           'blocked': blocked, 'error': error, 'at': db.now(), 'cached': False,
           'note': str(result.get('note') or ''), 'hint': str(result.get('hint') or ''),
           'source': result.get('source') or ('TikHub' if any(row.get('_data_source') == 'TikHub' for row in raw_rows) else '')}
    if rows and not blocked:
        _SEARCH_CACHE[key] = (time.time(), out)
    return out


def gather(words, target=20, max_words=3, per_word=PER_WORD, sort='最多点赞',
           min_likes=0, relax_likes=None, hard_min=0, accept=None, per_word_target=None, video_only=False,
           publish_time="", publish_day="", pick_key=None, exact_title=False, allow_related=False):
    """按热搜词顺序搜索，凑够 target 条真实作品。

    - min_likes: 首选门槛（点赞数），优先收录达标作品；
    - relax_likes: 达标作品不足 target 时，用它做补位门槛并标记「低于首选门槛」；
    - accept: 额外的行级筛选（例如低粉爆款只看 5 万粉以下作者）；
    - hard_min: 无论如何不收的点赞下限；
    - per_word_target: 每个热词最多贡献多少条（跨词凑榜时避免被第一个热词包场）。

    返回 rows（按点赞从高到低）、每个热词的采集状态、以及 blocked/error。
    """
    rank = pick_key or _likes
    target = max(1, int(target or 20))
    floor = max(0, int(hard_min or 0))
    preferred = max(floor, int(min_likes or 0))
    relax = None if relax_likes is None else max(floor, int(relax_likes))

    def ok_row(row, floor):
        if not (row.get('链接') or '').strip():
            return False
        if _likes(row) < floor:
            return False
        return accept(row) if accept else True

    rows, seen, candidates = [], set(), []
    per_topic = {}
    topics, blocked, error = [], False, ''
    cap = target if per_word_target is None else max(1, int(per_word_target))
    planned = max(1, int(max_words or 3))
    for index, entry in enumerate((words or [])[:planned]):
        word = str((entry or {}).get('word') or '').strip()
        if not word:
            continue
        res = search(word, per_word=per_word, sort=sort, video_only=video_only, publish_time=publish_time,
                     publish_day=publish_day, exact_title=exact_title, allow_related=allow_related, topic_id=entry.get('topic_id', ''),
                     wanted=max(1, min(cap, target - len(rows))), min_likes=preferred if relax is None else floor)
        kept = 0
        topic_seen = set()
        ordered = sorted(res.get('rows') or [], key=rank, reverse=True)
        for raw in ordered:
            row = {**raw, '_hot_word': word}
            url = (row.get('链接') or '').strip()
            if not url or url in topic_seen:
                continue
            topic_seen.add(url)
            if ok_row(row, floor):
                candidates.append(row)
            if kept < cap and url not in seen and ok_row(row, preferred):
                seen.add(url)
                rows.append(row)
                kept += 1
                if not pick_key and per_word_target is None and len(rows) >= target:
                    break
        per_topic[word] = kept
        topics.append({
            'rank': index + 1, 'word': word,
            'hot_value': (entry or {}).get('hot_value'),
            'searched': int(res.get('searched') or 0),
            'matched': kept, 'cached': bool(res.get('cached')), 'source': res.get('source', ''),
            'at': res.get('at'), 'status': (
                '受限：' + (res.get('error') or '验证或登录受阻') if res.get('blocked')
                else '已取 %d 条' % kept if kept
                else ('采集未完成：' + res.get('error') if res.get('error') else
                      '搜索结果里没有符合条件的作品' if res.get('searched')
                      else '未捕获作品响应，原因未确定')),
        })
        if res.get('blocked'):
            blocked = True
            error = res.get('error') or 'COLLECT_FAILED'
            break
        if not res.get('ok'):
            error = res.get('error') or 'COLLECT_FAILED'
        if not pick_key and per_word_target is None and len(rows) >= target:
            break
        if per_word_target is not None and len(rows) >= cap * planned:
            break

    # 首选门槛没凑够：用同一批搜索结果里次一级的作品补齐，并标记出来。
    below = 0
    if len(rows) < target and relax is not None:
        for row in sorted(candidates, key=rank, reverse=True):
            if len(rows) >= target:
                break
            word = row['_hot_word']
            if (row['链接'] in seen or not ok_row(row, relax)
                    or per_topic[word] >= cap):
                continue
            rows.append(dict(row, _below_floor=_likes(row) < preferred))
            seen.add(row['链接'])
            per_topic[word] += 1
            below += int(_likes(row) < preferred)
    rows.sort(key=rank, reverse=True)
    return {'ok': bool(rows), 'rows': rows[:target], 'topics': topics,
            'target': target, 'requested': len(topics), 'blocked': blocked,
            'error': error, 'below_floor': below, 'pool': candidates,
            'preferred_likes': preferred, 'relax_likes': relax}


def save_batch(name, rows, kind, note, keyword='', source='cdp'):
    """把一次榜单采集存成一个作品批次（内容库打开就是作品概览）。"""
    normalized, seen = [], set()
    for item in rows or []:
        row = collectors.normalize_row(item)
        url = (row.get('url') or '').strip()
        if not url or url in seen:
            continue
        seen.add(url)
        if not row.get('content_type'):
            row['content_type'] = 'video'
        if item.get('_hot_word'):
            row['_hot_word'] = item['_hot_word']
        provider = {'TikHub': 'tikhub', 'DataXAPI': 'dataxapi', 'OKData': 'okdata', '中转站': 'relay'}.get(item.get('_data_source'))
        if provider:
            row['search_source'] = provider
        normalized.append(row)
    if not normalized:
        return None, 0
    providers = {row.get('search_source') or source for row in normalized}
    source = next(iter(providers)) if len(providers) == 1 else 'mixed'
    if source == 'cdp' and db.get_setting('collector_mode', 'cdp') == 'http':
        source = 'endpoint'
    bid = batches.create_batch(name, source=source, kind=kind, keyword=keyword, note=note)
    _, inserted, updated = collectors.import_posts(normalized, batch_id=bid)
    if not inserted and not updated:
        db.delete('batches', bid)
        return None, 0
    count = db.one('SELECT COUNT(*) c FROM posts WHERE batch_id=?', (bid,))['c']
    return bid, count


def record_snapshot(words, at=None):
    """把这次热搜词写成一份本地快照，供「上升热点」以后比较涨幅。"""
    at = at or db.now()
    items = [w for w in (words or []) if str((w or {}).get('word') or '').strip()]
    if not items:
        return at
    for index, item in enumerate(items[:50], 1):
        try:
            value = int(item.get('hot_value') or 0)
        except (TypeError, ValueError):
            value = 0
        db.insert('hot_items', {
            'at': at, 'rank': index, 'word': str(item['word'])[:120],
            'hot_value': value,
            'label': str(item.get('label') or ''), 'source': 'douyin'})
    db.set_settings({'hot_synced_at': at})
    return at


def snapshots(limit=6):
    return [r['at'] for r in db.query(
        'SELECT DISTINCT at FROM hot_items ORDER BY at DESC LIMIT ?', (max(1, int(limit)),))]


def snapshot_map(at):
    return {r['word']: r['hot_value'] for r in db.query(
        'SELECT word,hot_value FROM hot_items WHERE at=?', (at,))}


def clear_cache():
    _SEARCH_CACHE.clear()
