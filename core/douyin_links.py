"""识别抖音作品、分享链接和播放器地址。"""

import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from html import unescape
from urllib.parse import parse_qs, urlsplit, urlunsplit


_WORK_DOMAINS = ("douyin.com", "iesdouyin.com")
_MEDIA_DOMAINS = (*_WORK_DOMAINS, "douyinvod.com", "zjcdn.com", "amemv.com")
_LINK_TEXT = re.compile(
    r"(?<![a-z0-9._@:/=-])(?:(?:https?|douyin|snssdk1128)://|//|"
    r"(?=(?:[a-z0-9-]+\.)*(?:douyin\.com|iesdouyin\.com|douyinvod\.com|zjcdn\.com|amemv\.com)/))"
    r"[a-z0-9][^\s<>\[\]()\"'\u3000-\u303f\uff00-\uffef\u4e00-\u9fff]*",
    re.I,
)
_ITEM_PATH = re.compile(r"/(?:share/)?(video|note|slides)/([0-9]+)/?")
_APP_PATH = re.compile(r"/(?:detail|video|note|slides)/([0-9]+)/?")
_PLAY_PATH = re.compile(r"/aweme/v[0-9]+/(?:play(?:wm)?|play/download)/?$", re.I)


@dataclass(frozen=True)
class WorkLink:
    url: str
    kind: str
    item_id: str = ""


def _host_matches(host, domains):
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def _web_parts(value):
    try:
        parts = urlsplit(value)
        if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
                or parts.port not in (None, 443 if parts.scheme == "https" else 80)
                or "\\" in value):
            return None
        return parts
    except ValueError:
        return None


def _item(item_id, kind="video"):
    return WorkLink("https://www.douyin.com/%s/%s" % (kind, item_id), kind, item_id)


def parse_url(value):
    """解析单个地址，作品保留类型，媒体直链保留签名。"""
    value = value.strip()
    if re.fullmatch(r"[0-9]{6,}", value):
        return _item(value)
    if value.lower().startswith(("douyin://", "snssdk1128://")):
        try:
            parts = urlsplit(value)
        except ValueError:
            return None
        match = _APP_PATH.fullmatch(parts.path)
        if parts.netloc == "aweme" and match:
            return _item(match[1], "note" if parts.path.startswith(("/note/", "/slides/")) else "video")
        return None
    if value.startswith("//"):
        value = "https:" + value
    elif "://" not in value:
        value = "https://" + value
    parts = _web_parts(value)
    if not parts:
        return None
    host = parts.hostname
    path = parts.path
    if _host_matches(host, _MEDIA_DOMAINS) and (
            _PLAY_PATH.search(path) or path.lower().endswith((".mp4", ".m4v", ".webm", ".mov"))
            or (not _host_matches(host, _WORK_DOMAINS) and "/video/" in path.lower())):
        return WorkLink(urlunsplit(("https", host, path, parts.query, "")), "media")
    if not _host_matches(host, _WORK_DOMAINS):
        return None
    match = _ITEM_PATH.fullmatch(path)
    if match:
        return _item(match[2], "note" if match[1] in ("note", "slides") else "video")
    if host == "v.douyin.com":
        if re.fullmatch(r"/[a-zA-Z0-9_-]+/?", path):
            return WorkLink("https://v.douyin.com/" + path.strip("/") + "/", "share")
        return None
    query = parse_qs(parts.query)
    for key in ("modal_id", "aweme_id", "item_id", "vid", "video_id"):
        item_id = query.get(key, [""])[0]
        if re.fullmatch(r"[0-9]{6,}", item_id):
            return _item(item_id)
    return None


def extract(value):
    """从多条链接、视频 ID 或 App 分享文案中提取作品。"""
    text = unescape(str(value or "")).replace(r"\&", "&")
    matches = list(_LINK_TEXT.finditer(text))
    candidates = [(match.start(), match[0].rstrip(",.;!?)]}…*")) for match in matches]
    candidates.extend((match.start(), match[1]) for match in re.finditer(
        r"(?m)^[ \t]*([0-9]{6,})[ \t\r]*$", text))
    links = []
    seen = set()
    for _, raw in sorted(candidates):
        link = parse_url(raw)
        if link and link.url not in seen:
            seen.add(link.url)
            links.append(link)
    return links


def first(value):
    return next(iter(extract(value)), None)


def lookup_urls(link):
    """旧素材库也可能用 /video/ 保存同一条图文作品。"""
    return (link.url, _item(link.item_id).url) if link.kind == "note" else (link.url, link.url)


def allowed_media_destination(value):
    parts = _web_parts(value)
    return bool(parts and parts.scheme == "https" and _host_matches(parts.hostname, _MEDIA_DOMAINS))


def allowed_image_destination(value):
    parts = _web_parts(value)
    return bool(parts and parts.scheme == "https" and _host_matches(
        parts.hostname, (*_MEDIA_DOMAINS, "douyinpic.com", "byteimg.com")))


class _WorkRedirect(Exception):
    def __init__(self, link):
        self.link = link


class _ShareRedirect(urllib.request.HTTPRedirectHandler):
    max_redirections = 4

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = _web_parts(newurl)
        if not parts or parts.scheme != "https" or not _host_matches(parts.hostname, _WORK_DOMAINS):
            raise urllib.error.URLError("UNSUPPORTED_SHARE_REDIRECT")
        link = parse_url(newurl)
        if link and link.item_id:
            raise _WorkRedirect(link)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def resolve_share(link):
    if not link or link.kind != "share":
        return link
    request = urllib.request.Request(link.url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.build_opener(_ShareRedirect()).open(request, timeout=4) as response:
            result = parse_url(response.url)
            return result if result and result.item_id else link
    except _WorkRedirect as resolved:
        return resolved.link
    except (OSError, ValueError):
        return link
