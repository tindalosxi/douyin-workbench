"""提供已确认的运营资料和内容库主题词。"""

import json
import re
from collections import Counter

from . import db

# 内容库关键词里不算倾向的词
NOISE = {"抖音", "热门", "上热门", "推荐", "日常", "分享", "视频", "自媒体", "干货", "教程",
         "新手", "记录", "生活", "原创", "vlog", "VLOG"}


def _answers(owner):
    row = db.one("SELECT payload FROM profiles WHERE COALESCE(account_id,0)=? ORDER BY updated_at DESC,id DESC LIMIT 1",
                 (owner,))
    if not row:
        return {}, None
    try:
        payload = json.loads(row.get("payload") or "{}")
    except (TypeError, ValueError):
        payload = {}
    return payload, row


def _posts(owner, limit=400):
    return db.query(
        "SELECT p.title, p.likes, p.comments, p.collects, p.shares, p.publish_at "
        "FROM posts p JOIN batches b ON b.id=p.batch_id "
        "WHERE b.owner_account_id=? AND TRIM(COALESCE(p.title,''))<>'' "
        "ORDER BY p.likes DESC LIMIT ?", (owner, limit))


def _keywords(titles, limit=8):
    counter = Counter()
    for title in titles:
        for tag in re.findall(r"#([^\s#]{2,12})", title or ""):
            if tag not in NOISE:
                counter[tag] += 2
        for word in re.findall(r"[\u4e00-\u9fa5]{2,6}", title or ""):
            if word not in NOISE:
                counter[word] += 1
    return [word for word, _ in counter.most_common(limit)]


def snapshot(owner=None):
    owner = db.active_owner() if owner is None else owner
    answers, _ = _answers(owner)
    posts = _posts(owner)
    titles = [p["title"] for p in posts]
    words = _keywords(titles)
    filled = {k: (answers.get(k) or "").strip() for k in
              ("who", "difference", "audience", "goals", "expression", "cta", "has_product", "product")}

    basis = []
    if posts:
        basis.append("内容库 %d 条作品" % len(posts))
        basis.append("主题词：%s" % "、".join(words[:3]) if words else "主题词不足")
    else:
        basis.append("内容库还没有作品，建议先采集")
    if answers:
        basis.append("运营资料填写 %d/%d 项" % (sum(1 for v in filled.values() if v), len(filled)))

    return {"ok": True, "owner": owner, "filled": filled,
            "keywords": words, "basis": basis, "posts": len(posts)}


def context_terms(owner=None):
    """给推荐/写作使用的一句话倾向摘要（只取已确认内容）。"""
    data = snapshot(owner)
    parts = [v for v in (data["filled"].get("who"), data["filled"].get("audience"),
                         data["filled"].get("product")) if v]
    return " · ".join(parts)

def keywords_for(owner=None, limit=6):
    """给采集任务用的推荐关键词：资料优先，其次内容库主题词。"""
    data = snapshot(owner)
    words = []
    answers, _ = _answers(data["owner"])
    for key in ("search_keywords", "who", "audience", "product", "goals"):
        value = answers.get(key) or ""
        for part in value.replace("，", ",").replace("、", ",").split(","):
            part = part.strip()
            if 2 <= len(part) <= (24 if key == "search_keywords" else 12):
                words.append(part)
    words += list(data.get("keywords") or [])
    seen, out = set(), []
    for word in words:
        if word in seen:
            continue
        seen.add(word)
        out.append(word)
        if len(out) >= limit:
            break
    return out

