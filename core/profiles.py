"""运营资料：手动建档的账号档案。

和采集来的 `accounts` 分开：
  - accounts 是抖音抓回来的客观数据（昵称/粉丝/作品）
  - profiles 是本人填的「我是谁、给谁看、怎么说话、卖什么」，用来做定位、选题和改写基线

草案（draft）由已答问题拼出来，不调模型；接了大模型可以再润色，但字段口径不变。
"""
import json
import re
import time

from . import accounts as accounts_mod
from . import db

# 五步问答：每一步两个问题，字段名与前端一致
STEPS = [
    {"key": "why", "title": "1 为什么做", "questions": [
        {"k": "purpose", "label": "你为什么做这个号，想通过它得到什么",
         "ph": "例如：先靠内容积累精准粉丝，再给自己的工具产品导流；判断标准是私信咨询量。"},
        {"k": "pain", "label": "现在最卡的地方是什么",
         "ph": "例如：选题靠拍脑袋，有播放但不涨粉，不知道怎么把看的人变成客户。"},
    ]},
    {"key": "who", "title": "2 我是谁", "questions": [
        {"k": "who", "label": "用一句话说你是谁、做什么",
         "ph": "例如：打造「AI + 自媒体」个人 IP，以自己的运营经验为基础，分享 AI 在素材收集、选题、写稿里的用法。"},
        {"k": "difference", "label": "你和同类账号有什么真实差异",
         "ph": "例如：我运营两个自有产品，每个产品各有两个账号；这些经历属于我本人。"},
    ]},
    {"key": "goal", "title": "3 为谁与目标", "questions": [
        {"k": "audience", "label": "你的目标受众是谁",
         "ph": "例如：刚起号、还不知道怎么定内容方向的创作者；持续发布但选题难的运营小团队。"},
        {"k": "goals", "label": "现阶段目标",
         "ph": "例如：近期优先做好内容，增长粉丝和流量，建立个人 IP。"},
    ]},
    {"key": "voice", "title": "4 怎么表达", "questions": [
        {"k": "focus_categories", "label": "最有把握 / 最想做的品类或题材（选填）",
         "ph": "例如：卫衣、冲锋衣。用顿号或逗号分隔；找选题和写文案会优先按这里加权。"},
        {"k": "search_keywords", "label": "常用搜索关键词（可选）",
         "ph": "例如：AI教程、自媒体工具。用顿号或逗号分隔。"},
        {"k": "expression", "label": "你希望说话像什么样的人",
         "ph": "例如：以面对镜头讲观点的口播形式为主，需要展示时配合操作录屏。"},
        {"k": "cta", "label": "看完视频希望用户做什么",
         "ph": "例如：以引导关注为主；有具体需求的私信咨询。"},
        {"k": "style_ref", "label": "有没有想参考的表达风格",
         "ph": "例如：可填 2-3 个账号名与喜欢的原因，也可以填「无」。"},
    ]},
    {"key": "biz", "title": "5 商业与产品", "questions": [
        {"k": "has_product", "label": "目前有产品或服务吗",
         "ph": "例如：暂时只做内容 / 有自有产品 / 接咨询"},
        {"k": "product", "label": "产品名与卖点（选填）",
         "ph": "例如：产品名、目标用户、能解决什么问题；只做内容可留空。"},
    ]},
]
FIELDS = [q["k"] for st in STEPS for q in st["questions"]]

DRAFT_KEYS = [
    ("positioning", "账号定位"),
    ("business", "商业定位与成交路径"),
    ("audience", "目标受众"),
    ("stage", "现阶段目标"),
    ("style", "表达风格"),
    ("cta", "行动引导"),
]


def _payload(row):
    try:
        return json.loads(row.get("payload") or "{}")
    except (ValueError, TypeError):
        return {}


def _shape(row):
    p = _payload(row)
    # 绑定的抖音号：优先按 account_id，其次按主页链接里的 sec_uid 反查
    acc = None
    if row.get("account_id"):
        acc = accounts_mod.get(row["account_id"])
    if not acc and row.get("homepage"):
        sec = accounts_mod._sec_uid(row["homepage"])
        if sec:
            acc = accounts_mod.by_sec(sec)
    return {
        "id": row["id"], "name": row.get("name") or "",
        "homepage": row.get("homepage") or "",
        "has_cookie": bool((row.get("cookie") or "").strip()),
        "created_at": row.get("created_at"), "updated_at": row.get("updated_at"),
        "answers": {k: p.get(k, "") for k in FIELDS},
        "draft": display_draft(p, row.get("name") or ""),
        "account_id": row.get("account_id") or 0,
        "account": acc,
        "live": bool(acc),
        "sync_age": (acc or {}).get("sync_age", ""),
        "synced_at": (acc or {}).get("last_sync_at", ""),
    }

def active_context(owner=None, evidence=None, profile_id=0, *, learn_preferences=True):
    """当前抖音账号的资料与本人作品话题。

    这里故意不做缓存：偏好/资料改完必须立刻生效（多个页面依赖它做判断）。
    首页那层的 60 秒缓存已经能挡住连续切页的开销。
    """
    owner = db.active_owner() if owner is None else owner
    account = db.one("SELECT nickname,signature FROM accounts WHERE id=?", (owner,)) if owner else None
    if not account:
        return {}
    if profile_id:
        row = db.one("SELECT payload FROM profiles WHERE id=? AND COALESCE(account_id,0)=?",
                     (profile_id, owner))
    else:
        row = db.one("SELECT payload FROM profiles WHERE account_id=? ORDER BY updated_at DESC,id DESC LIMIT 1", (owner,))
    payload = _payload(row or {})
    draft = payload.get("draft") or {}
    works = db.query("SELECT p.title,p.url FROM posts p LEFT JOIN batches b ON b.id=p.batch_id "
                     "WHERE p.account_id=? AND COALESCE(b.owner_account_id,0) IN (?,0) AND TRIM(p.title)<>'' "
                     "ORDER BY p.publish_at DESC,p.id DESC LIMIT 40", (owner, owner))
    distinct = {}
    for work in works:
        distinct.setdefault(work["url"] or work["title"], work["title"])
    unique = list(distinct.values())[:20]
    from collections import Counter

    tags = Counter(tag for title in unique for tag in re.findall(r"#([^\s#]+)", title or "")
                   if 2 <= len(tag) <= 24 and tag not in {"抖音", "上热门", "抖音小助手", "推荐"})
    def meaningful(value):
        return value.strip()[:500] if isinstance(value, str) and "未填写" not in value else ""

    explicit = [term.strip() for term in re.split(r"[,，、/\n]", meaningful(payload.get("search_keywords")))
                if 2 <= len(term.strip()) <= 24]
    # 手动填的优先品类排在最前，其次是常用搜索词、从作品学到的方向、作品标签
    focus = [term.strip() for term in re.split(r"[,，、/\n]", meaningful(payload.get("focus_categories")))
             if 2 <= len(term.strip()) <= 24]
    from . import account_preferences
    position = meaningful(payload.get("who") or draft.get("positioning"))
    overrides = account_preferences.preference_overrides(owner)
    preferences = (account_preferences.learn(owner, position, explicit + focus, unique, evidence, overrides=overrides)
                   if learn_preferences else [])
    focus = account_preferences.apply_keyword_overrides(focus, overrides)
    explicit = account_preferences.apply_keyword_overrides(explicit, overrides)
    work_tags = account_preferences.apply_keyword_overrides([term for term, _ in tags.most_common(6)], overrides)
    return {"account_id": owner, "nickname": account["nickname"],
            "position": position,
            "preferences": preferences,
            "search_focus": list(dict.fromkeys(focus + explicit + [item["topic"] for item in preferences]
                                               + work_tags))[:8],
            "audience": meaningful(payload.get("audience") or draft.get("audience")),
            "style": meaningful(payload.get("expression")), "goal": meaningful(payload.get("goals")),
            "purpose": meaningful(payload.get("purpose")), "pain": meaningful(payload.get("pain")),
            "focus_categories": focus,
            "cta": meaningful(payload.get("cta")),
            "product": meaningful(payload.get("product")), "bio": meaningful(account["signature"]),
            "keywords": list(dict.fromkeys(focus + explicit + work_tags))[:8],
            "sample_titles": [title[:150] for title in unique[:6] if title]}


def creative_context(include_product=False, context=None):
    context = active_context() if context is None else dict(context)
    if not include_product:
        context.pop("product", None)
    result = {key: value for key, value in context.items()
              if key not in {"account_id", "search_focus", "preferences"} and value}
    if context.get("preferences"):
        result["常用方向（可作为默认背景，任务的明确要求优先）"] = [
            item["topic"] for item in context["preferences"][:3]]
    return result



def list_all():
    rows = db.query("SELECT * FROM profiles WHERE COALESCE(account_id,0)=? ORDER BY id DESC",
                    (db.active_owner(),))
    return [_shape(r) for r in rows]


def get(pid):
    row = db.one("SELECT * FROM profiles WHERE id=? AND COALESCE(account_id,0)=?", (pid, db.active_owner()))
    return _shape(row) if row else None


def build_draft(answers, name=""):
    """只用已提供的内容整理运营资料。"""
    a = {k: (answers.get(k) or "").strip() for k in FIELDS}
    def line(label, key):
        value = a[key]
        return label + "：" + value if value and value != "无" else ""

    def join(*parts):
        return "\n".join(dict.fromkeys(part for part in parts if part))

    positioning = a["who"] or join(line("内容方向", "focus_categories"), line("面向", "audience"))
    product = line("产品或服务", "product") or line("经营方式", "has_product")
    return {
        "positioning": join(positioning, line("根本目的", "purpose"), line("内容特色", "difference")),
        "business": join(product, line("账号目标", "purpose"), line("承接动作", "cta")),
        "audience": a["audience"],
        "stage": join(a["goals"] or a["purpose"], line("当前痛点", "pain"), line("优先品类", "focus_categories")),
        "style": join(a["expression"], line("参考风格", "style_ref")), "cta": a["cta"],
        "name": name,
    }


def display_draft(payload, name=""):
    saved = payload.get("draft")
    saved = saved if isinstance(saved, dict) else {}
    generated = build_draft(payload, name)
    clean = {}
    for key, proposed in generated.items():
        value = saved.get(key)
        legacy = isinstance(value, str) and (
            "（未填写：" in value or "（未填写:" in value
            or (key == "business" and (value.startswith(("暂时只做内容，商业问题不作承诺", "已声明有产品或服务"))
                                       or "成交路径按现有方式承接，未填写渠道与价格的保持留空" in value)))
        clean[key] = value if isinstance(value, str) and value.strip() and not legacy else proposed
    return clean


def save(pid, name, homepage, cookie, answers, draft=None):
    payload = {k: (answers or {}).get(k, "") for k in FIELDS}
    payload["draft"] = draft or build_draft(answers or {}, name or "")
    now = db.now()
    pid = int(pid or 0)
    if pid:
        owner = db.active_owner()
        row = db.one("SELECT * FROM profiles WHERE id=? AND COALESCE(account_id,0)=?", (pid, owner))
        if not row:
            return {"ok": False, "error": "NOT_FOUND"}
        data = {"name": name, "homepage": homepage, "payload": json.dumps(payload, ensure_ascii=False),
                "updated_at": now}
        if cookie is not None and cookie != "":
            data["cookie"] = cookie
        sets = ", ".join("%s=?" % k for k in data)
        db.execute("UPDATE profiles SET %s WHERE id=? AND COALESCE(account_id,0)=?" % sets,
                   [*data.values(), pid, owner])
    else:
        owner = db.active_owner()
        bound = db.one("SELECT homepage,sec_uid FROM accounts WHERE id=?", (owner,)) if owner else None
        canonical = accounts_mod._homepage(homepage)
        if not (bound and bound["sec_uid"] and canonical == bound["homepage"]):
            owner = 0
        pid = db.insert("profiles", {
            "name": name or "未命名账号", "homepage": canonical if owner else homepage or "",
            "account_id": owner,
            "cookie": cookie or "", "payload": json.dumps(payload, ensure_ascii=False),
            "updated_at": now,
        })
    return {"ok": True, "profile": _shape(db.one("SELECT * FROM profiles WHERE id=?", (pid,)))}


def delete(pid):
    from . import workspace_home

    owner = db.active_owner()
    changed = db.execute_count("DELETE FROM profiles WHERE id=? AND COALESCE(account_id,0)=?",
                               (pid, owner))
    if changed:
        workspace_home.invalidate_summary(owner)
    return {"ok": True} if changed else {"ok": False, "error": "NOT_FOUND"}
