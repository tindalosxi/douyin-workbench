"""读取抖音公开热搜词；不使用浏览器登录信息。"""
import json
import re
import urllib.request

from . import trace

URL = 'https://www.iesdouyin.com/web/api/v2/hotsearch/billboard/word/'


def fetch(timeout=12):
    req = urllib.request.Request(URL, headers={'User-Agent': 'Mozilla/5.0', 'Accept': 'application/json'})
    try:
        with trace.http("抖音公开接口", "读取热搜", req, timeout=timeout) as response:
            payload = json.loads(response.read(1024 * 1024).decode('utf-8'))
        if payload.get('status_code') != 0 or not isinstance(payload.get('word_list'), list):
            return [], 'INVALID_RESPONSE'
        rows = []
        for item in payload['word_list']:
            if not isinstance(item, dict) or not item.get('word'):
                continue
            rows.append({'rank': len(rows) + 1, 'word': str(item['word']),
                         'hot_value': item.get('hot_value') or 0})
        return rows, '' if rows else 'EMPTY'
    except Exception as exc:
        return [], type(exc).__name__


def fetch_specialty(board, timeout=12):
    """读取公开的音乐/话题专榜快照。保留上游名次与读取时间。"""
    heading = {'music': '今日抖音音乐榜', 'topics': '今日抖音话题热榜'}[board]
    source_url = f'https://dataxapi.com/zh/tools/hot-search/douyin/{board}.md'
    req = urllib.request.Request(source_url, headers={'User-Agent': 'Mozilla/5.0', 'Accept': 'text/markdown'})
    try:
        with trace.http("DataXAPI", "读取公开榜单", req, timeout=timeout) as response:
            body = response.read(512 * 1024).decode('utf-8-sig')
    except (OSError, UnicodeError) as exc:
        return [], '', type(exc).__name__
    if not body.startswith('# ' + heading):
        return [], '', 'INVALID_BOARD'
    stamp = re.search(r'读取于 (\d{4} 年 \d{1,2} 月 \d{1,2} 日 \d{2}:\d{2})（北京时间）', body)
    if not stamp:
        return [], '', 'MISSING_TIME'
    table = body.partition('\n## 榜单')[2].split('\n## ', 1)[0]
    rows = []
    for line in table.splitlines():
        fields = [cell.strip() for cell in line.strip('|').split('|')]
        if len(fields) != 4 or not fields[0].isdigit():
            continue
        match = re.fullmatch(r'\[([^\]]+)\]\((https://www\.douyin\.com/search/[^)\s]+)\)', fields[1])
        if not match:
            continue
        value = fields[2].replace(',', '')
        rows.append({'rank': int(fields[0]), 'word': match[1], 'url': match[2],
                     'hot_value': int(value) if value.isdigit() else None, 'change': fields[3]})
    return rows, stamp[1], '' if rows else 'EMPTY'


def fetch_music(timeout=12):
    """从抖音音乐榜取数据，拒绝无法确认近期更新的公开旧快照。"""
    import os
    from datetime import datetime, timedelta, timezone

    token = os.getenv('DOUYIN_MUSIC_ACCESS_TOKEN', '').strip()
    host = ('https://open.douyin.com/data/extern/billboard/music/hot/' if token else
            'https://www.iesdouyin.com/web/api/v2/hotsearch/billboard/music/')
    headers = {'User-Agent': 'Mozilla/5.0', 'Accept': 'application/json'}
    if token:
        headers['access-token'] = token
    try:
        request = urllib.request.Request(host, headers=headers)
        with trace.http("抖音公开接口", "读取音乐榜", request, timeout=timeout) as response:
            payload = json.loads(response.read(2 * 1024 * 1024))
    except (OSError, ValueError) as exc:
        return [], '', type(exc).__name__
    if not isinstance(payload, dict):
        return [], '', 'INVALID_RESPONSE'
    if token:
        data = payload.get('data') or {}
        if data.get('error_code') != 0:
            return [], '', 'OPEN_API_' + str(data.get('error_code', 'INVALID_RESPONSE'))
        source = data.get('list') or []
        stamp = ''
    else:
        if payload.get('status_code') != 0:
            return [], '', 'PUBLIC_CHART_UNAVAILABLE'
        stamp = str(payload.get('active_time') or '')
        match = re.fullmatch(r'(\d{1,2})月(\d{1,2})日\s+(\d{2}):(\d{2})', stamp)
        now = datetime.now(timezone(timedelta(hours=8)))
        if not match:
            return [], stamp, 'UPDATE_TIME_MISSING'
        try:
            month, day, hour, minute = map(int, match.groups())
            updated = datetime(now.year, month, day, hour, minute, tzinfo=now.tzinfo)
            if updated > now:
                updated = updated.replace(year=updated.year - 1)
        except ValueError:
            return [], stamp, 'INVALID_UPDATE_TIME'
        if now - updated > timedelta(hours=48):
            return [], stamp, 'STALE_OFFICIAL_CHART'
        stamp = updated.strftime('%Y-%m-%d %H:%M')
        source = payload.get('music_list') or []

    songs = []
    for rank, entry in enumerate(source, 1):
        if not isinstance(entry, dict):
            continue
        item = entry if token else entry.get('music_info') or {}
        title = str(item.get('title') or '').strip()
        if not title:
            continue
        # 大整数用字符串传到浏览器，避免截断曲目 ID。
        music_id = str(item.get('id_str') or '')
        url = str(item.get('share_url') or '')
        songs.append({'rank': item.get('rank') or rank, 'word': title, 'author': item.get('author') or '',
                      'music_id': music_id, 'url': url, 'hot_value': entry.get('hot_value'),
                      'use_count': item.get('use_count')})
    return songs, stamp, '' if songs else 'EMPTY_OFFICIAL_CHART'
