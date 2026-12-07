"""抖音账号实时同步：把一个主页链接变成可持续更新的数据源。

一次同步做三件事：
  1. 打开该账号的抖音主页，拦截平台自己的 `/aweme/v1/web/user/profile/other/`
     （粉丝/获赞/作品数/昵称/头像/简介/属地）与 `/aweme/v1/web/aweme/post/`（作品列表）
  2. 账号资料写进 `accounts`，逐次写一条 `account_snapshots`（形成涨粉/涨赞时间线）
  3. 作品按 url 去重更新点赞/评论/收藏/分享，关联到该账号

原则：抓不到就是抓不到。没登录 / 弹滑块时返回明确原因，不拿旧数据冒充新数据。
"""
import datetime
import json
import re
import threading
import time
import traceback

from . import browser, collectors, db

# 政治类热搜不进内容选题面板：这个工作台是给内容创作者看"可拍什么"的
HOT_BLOCK = (
    "习近平", "主席", "总书记", "总理", "政治局", "国务院", "人大", "政协",
    "外交部", "国防部", "普京", "特朗普", "拜登", "选举", "两岸", "港澳",
    "台湾", "西藏", "新疆", "军演", "APEC", "联合国", "俄乌", "以色列",
)


def _sec_uid(text):
    text = (text or "").strip()
    m = re.search(r"/user/([A-Za-z0-9_\-]+)", text)
    if m:
        return m.group(1)
    m = re.search(r"sec_uid=([A-Za-z0-9_\-]+)", text)
    return m.group(1) if m else ""


def _homepage(url):
    """App 复制出来的整段分享文案 -> 干净的主页地址。"""
    sec = _sec_uid(url)
    return "https://www.douyin.com/user/%s" % sec if sec else ""


def short(n):
    n = float(n or 0)
    if n >= 100000000:
        return "%.2f 亿" % (n / 1e8)
    if n >= 10000:
        return "%.1f 万" % (n / 10000)
    return "{:,}".format(int(n))


def _age_text(iso):
    if not iso:
        return ""
    try:
        t = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return ""
    delta = datetime.datetime.now(t.tzinfo) - t
    sec = int(delta.total_seconds())
    if sec < 60:
        return "刚刚"
    if sec < 3600:
        return "%d 分钟前" % (sec // 60)
    if sec < 86400:
        return "%d 小时前" % (sec // 3600)
    return "%d 天前" % (sec // 86400)


def _num_cn(n):
    return int(n or 0)


# ---------------------------------------------------------------- accounts

def get(account_id):
    row = db.one("SELECT * FROM accounts WHERE id=?", (account_id,))
    return shape(row) if row else None


def by_sec(sec_uid):
    row = db.one("SELECT * FROM accounts WHERE sec_uid=?", (sec_uid,))
    return shape(row) if row else None


def _prev_snapshot(account_id, before_id=0):
    if before_id:
        return db.one(
            "SELECT * FROM account_snapshots WHERE account_id=? AND id<? "
            "ORDER BY id DESC LIMIT 1", (account_id, before_id))
    return db.one(
        "SELECT * FROM account_snapshots WHERE account_id=? ORDER BY id DESC LIMIT 1",
        (account_id,))


def stats(account_id):
    """从已同步作品算出可核对的量（不做外推）。"""
    posts = db.query(
        "SELECT p.* FROM posts p LEFT JOIN batches b ON b.id=p.batch_id "
        "WHERE p.account_id=? AND COALESCE(b.owner_account_id,0) IN (?,0) ORDER BY p.id DESC",
        (account_id, account_id))
    # 同一作者的作品可能被不同工作区各自采集，账号统计按作品去重。
    seen, unique = set(), []
    for post in posts:
        key = post.get("url") or ("id:%s" % post["id"])
        if key not in seen:
            seen.add(key)
            unique.append(post)
    posts = unique
    n = len(posts)
    likes = [int(p.get("likes") or 0) for p in posts]
    comments = [int(p.get("comments") or 0) for p in posts]
    collects = [int(p.get("collects") or 0) for p in posts]
    shares = [int(p.get("shares") or 0) for p in posts]
    dates = [p.get("publish_at", "")[:10] for p in posts if p.get("publish_at")]
    cutoff = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()
    recent = [d for d in dates if d >= cutoff]
    dated = sorted([d for d in dates if d])
    return {
        "works_synced": n,
        "likes_sum": sum(likes),
        "comments_sum": sum(comments),
        "collects_sum": sum(collects),
        "shares_sum": sum(shares),
        "avg_likes": int(sum(likes) / n) if n else 0,
        "top_like": max(likes) if likes else 0,
        "works_30d": len(recent),
        "last_publish": dated[-1] if dated else "",
        "oldest_publish": dated[0] if dated else "",
    }


def shape(row, with_series=True):
    if not row:
        return None
    row = dict(row)
    a = dict(row)
    st = stats(row["id"])
    snaps = db.query(
        "SELECT * FROM account_snapshots WHERE account_id=? ORDER BY id DESC LIMIT 40",
        (row["id"],))
    prev = snaps[1] if len(snaps) > 1 else None
    cur = snaps[0] if snaps else None
    delta = {}
    if prev:
        delta = {
            "followers": _num_cn(cur["followers"]) - _num_cn(prev["followers"]),
            "total_likes": _num_cn(cur["total_likes"]) - _num_cn(prev["total_likes"]),
            "aweme_count": _num_cn(cur["aweme_count"]) - _num_cn(prev["aweme_count"]),
            "since": prev["at"],
        }
    syncs = len(snaps)
    a.update(st)
    a.update({
        "followers": _num_cn(row.get("followers")),
        "following": _num_cn(row.get("following")),
        "total_likes": _num_cn(row.get("total_likes")),
        "aweme_count": _num_cn(row.get("aweme_count")),
        "followers_text": short(row.get("followers")),
        "total_likes_text": short(row.get("total_likes")),
        "aweme_count_text": short(row.get("aweme_count")),
        "avg_likes_text": short(st["avg_likes"]),
        "top_like_text": short(st["top_like"]),
        "signature": row.get("signature") or row.get("bio") or "",
        "synced": bool(row.get("last_sync_at")),
        "sync_age": _age_text(row.get("last_sync_at") or ""),
        "sync_count": syncs,
        "delta": delta,
        "series": [{"at": s["at"], "followers": _num_cn(s["followers"]),
                    "total_likes": _num_cn(s["total_likes"]),
                    "aweme_count": _num_cn(s["aweme_count"])}
                   for s in reversed(snaps)] if with_series else [],
        "needs_sync": (not row.get("last_sync_at")) or
                      (_age_text(row.get("last_sync_at") or "").endswith("天前")),
    })
    return a


def list_live():
    rows = db.query("SELECT * FROM accounts WHERE sec_uid<>'' OR homepage<>'' ORDER BY id DESC")
    return [shape(r, with_series=False) for r in rows]


def upsert(user, homepage=""):
    """按 sec_uid 去重写账号；昵称变了就跟着变，粉丝拿这次的真实值。"""
    sec = user.get("sec_uid") or ""
    row = db.one("SELECT * FROM accounts WHERE sec_uid=?", (sec,)) if sec else None
    data = {
        "platform": "douyin",
        "nickname": user.get("nickname") or (row or {}).get("nickname") or "未命名账号",
        "homepage": homepage or (row or {}).get("homepage") or "",
        "bio": user.get("signature") or "",
        "signature": user.get("signature") or "",
        "avatar": user.get("avatar") or "",
        "uid": str(user.get("uid") or ""),
        "unique_id": str(user.get("unique_id") or ""),
        "city": user.get("city") or "",
        "ip_location": user.get("ip_location") or "",
        "following": _num_cn(user.get("following")),
        "followers": _num_cn(user.get("followers")),
        "total_likes": _num_cn(user.get("total_likes")),
        "aweme_count": _num_cn(user.get("aweme_count")),
        "sec_uid": sec,
        "source": "douyin-web",
        "raw": json.dumps(user, ensure_ascii=False),
        "last_sync_status": "ok",
        "last_sync_error": "",
        "last_sync_at": db.now(),
    }
    if row:
        db.update("accounts", row["id"], data)
        return row["id"]
    data["created_at"] = db.now()
    return db.insert("accounts", data)


def mark_error(account_id, err):
    if account_id:
        db.execute("UPDATE accounts SET last_sync_status=?,last_sync_error=?,updated_at=? WHERE id=?",
                   ("error", str(err)[:300], db.now(), account_id))


def ensure_batch(homepage, nickname):
    """一个账号只保留一个批次：反复同步不会堆出一堆同名批次，内容库直接看最新。"""
    owner = db.active_owner()
    row = db.one("SELECT id FROM batches WHERE source='douyin-web' AND source_url=? "
                 "AND owner_account_id=? ORDER BY id DESC LIMIT 1", (homepage, owner))
    if row:
        db.execute("UPDATE batches SET name=?, created_at=?, owner_account_id=? WHERE id=?",
                   ("账号作品 · %s" % nickname, db.now(), owner, row["id"]))
        return row["id"]
    return db.insert("batches", {
        "name": "账号作品 · %s" % nickname, "source": "douyin-web",
        "source_url": homepage, "keyword": "", "note": "抖音主页同步", "kind": "normal",
        "owner_account_id": owner,
    })


def canon_url(url):
    """抖音分享链接带 mid/region 等一次性参数，同一作品每次同步都不同。
    统一收敛成 /video/<id>，否则每同步一次就多一批重复作品。"""
    m = re.search(r"/(?:video|note)/(\d{6,})", url or "")
    return "https://www.douyin.com/video/%s" % m.group(1) if m else (url or "").strip()


def save_posts(account_id, rows, batch_id=0, *, saved_ids=None):
    """作品落库。按 url 去重更新：点赞/评论会涨，重采不应该插重复行。"""
    inserted = updated = 0
    acc = db.one("SELECT sec_uid FROM accounts WHERE id=?", (account_id,)) or {}
    want_sec = (acc.get("sec_uid") or "").strip()
    owner = db.active_owner() if not batch_id else int((db.one(
        "SELECT owner_account_id FROM batches WHERE id=?", (batch_id,)) or {}).get("owner_account_id") or 0)
    for raw in rows or []:
        d = collectors.normalize_row(raw)
        # 主页会带「相关推荐 / 猜你喜欢」的作品流；作者不是本账号就不能算进来，
        # 否则绑一个小号会把别人的作品搬进小号的批次。
        got_sec = str(raw.get("作者sec_uid") or d.get("author_sec_uid") or "").strip()
        if want_sec and got_sec and got_sec != want_sec:
            continue
        url = canon_url(d.get("url") or "")
        title = (d.get("title") or "").strip()
        if not (url or title):
            continue
        prev = db.one("SELECT p.id,p.account_id FROM posts p JOIN batches b ON b.id=p.batch_id "
                      "WHERE p.url=? AND b.owner_account_id=? AND (?=0 OR p.batch_id=?) LIMIT 1",
                      (url, owner, batch_id, batch_id)) if url else \
            db.one("SELECT p.id,p.account_id FROM posts p JOIN batches b ON b.id=p.batch_id "
                   "WHERE p.title=? AND p.platform='douyin' AND b.owner_account_id=? AND (?=0 OR p.batch_id=?) LIMIT 1",
                   (title, owner, batch_id, batch_id))
        if prev and prev.get("account_id") and prev["account_id"] != account_id:
            continue  # 已属于别的账号，不抢、不搬批次
        payload = {
            "title": title, "cover": d.get("cover", ""),
            **collectors.interaction_values(d, new=not prev),
            "duration": d.get("duration", 0),
            "content_type": d.get("content_type") or ("image" if d.get("images") else "video"),
            # 抖音的 desc / seo_info.ocr_content 是这条作品可见的文字内容，
            # 存进 transcript 后，FULL CONTENT 的「原始口播」与分析/改写才有素材。
            "raw": json.dumps(raw, ensure_ascii=False),
        }
        if d.get("transcript"):
            payload["transcript"] = d["transcript"]
        if (d.get("plays") or 0) > 0:
            payload["plays"] = d["plays"]
        if batch_id:
            payload["batch_id"] = batch_id
        if prev:
            # posts 没有 updated_at 列，db.update() 会自己补一列导致报错，这里写显式 SQL
            payload["publish_at"] = d.get("publish_at", "") or ""
            keys = list(payload)
            sets = ", ".join("%s=?" % k for k in keys)
            vals = [payload[k] for k in keys]
            db.execute("UPDATE posts SET %s, account_id=COALESCE(NULLIF(account_id,0),?) WHERE id=?"
                       % sets, vals + [account_id, prev["id"]])
            updated += 1
            if saved_ids is not None:
                saved_ids.append(prev["id"])
        else:
            payload.update({
                "account_id": account_id, "platform": "douyin", "url": url,
                "publish_at": d.get("publish_at", ""), "created_at": db.now(),
            })
            post_id = db.insert("posts", payload)
            if saved_ids is not None:
                saved_ids.append(post_id)
            inserted += 1
    if batch_id and inserted:
        from . import batchinsight
        batchinsight.schedule(batch_id)
    return inserted, updated


def add_snapshot(account_id, account_row, st):
    return db.insert("account_snapshots", {
        "account_id": account_id,
        "at": db.now(),
        "followers": _num_cn(account_row.get("followers")),
        "total_likes": _num_cn(account_row.get("total_likes")),
        "aweme_count": _num_cn(account_row.get("aweme_count")),
        "works_count": st["works_synced"],
        "likes_sum": st["likes_sum"],
        "comments_sum": st["comments_sum"],
        "collects_sum": st["collects_sum"],
        "shares_sum": st["shares_sum"],
        "avg_likes": st["avg_likes"],
        "top_like": st["top_like"],
        "source": "douyin-web",
    })


# ---------------------------------------------------------------- sync

ERROR_HINTS = {
    "CAPTCHA_REQUIRED": "同步被抖音验证拦截。点下面的「打开已绑定主页」会正面弹出浏览器，"
                        "完成验证或登录后再点同步；隐藏窗口只用于后台自动同步。",
    "LOGIN_REQUIRED": "浏览器里没有抖音登录态。先在「打开登录浏览器」扫码登录，再点同步。",
    "TOO_FREQUENT": "距上次采集太近，抖音会判定为高频请求。等冷却结束后再试。",
    "NO_URL": "先填抖音主页链接再同步。",
    "NO_PROFILE_PAYLOAD": "抖音未返回可确认的账号资料。请打开已绑定主页，确认可正常查看后再同步。",
    "ACCOUNT_MISMATCH": "抖音返回了其他账号的资料。请在登录浏览器中确认当前登录的是已绑定的账号。",
    "RISK_RESPONSE": "抖音暂时限制了本次请求。请稍后再同步，或按抖音页面提示完成验证。",
    "SYNC_BUSY": "正在同步中，完成后面板会自动刷新。",
    "LOGIN_WINDOW_OPEN": "登录/绑定窗口还开着，完成验证后手动点一次同步。",
}
SYNC_RETRYABLE = {"COLLECTOR_TIMEOUT", "COLLECTOR_NO_RESULT", "DEVTOOLS_NOT_READY",
                  "TOO_FREQUENT", "COLLECT_BUSY", "LOGIN_WINDOW_OPEN"}

# 同步状态：前端 5 秒轮询一次，看到「收集中」就显示进度，看到「ok」就刷新数字。
# 进程内状态，重启后回到 idle；历史数据仍以 account_snapshots 为准。
SYNC_STATE = {
    "phase": "idle",         # idle | collecting | ok | error
    "started_at": "",
    "finished_at": "",
    "last_ok_at": "",
    "account_id": 0,
    "inserted": 0,
    "updated": 0,
    "elapsed_ms": 0,
    "error": "",
    "note": "",
}
_SYNC_LOCK = threading.Lock()
_AUTO_STARTED = False


def sync_state():
    """给前端的一体化状态：是否在跑、上次结果、下次自动同步还有多久。"""
    st = dict(SYNC_STATE)
    due = auto_sync_due()
    st["busy"] = _SYNC_LOCK.locked()
    if due.get("enabled"):
        cooldown = min(1800, 120 * _AUTO_LAST["fails"])
        if cooldown:
            due["due_in"] = max(due.get("due_in") or 0, int(max(0, cooldown - (time.time() - _AUTO_LAST["fail_at"]))))
    st["auto"] = due
    st["due_in"] = due.get("due_in")
    st["interval_min"] = due.get("interval_min")
    st["enabled"] = due.get("enabled")
    return st


def _sync_impl(profile_id=0, url="", limit=None, mode="manual"):
    """同步一个账号。返回账号实时资料 + 本次写入的作品数 + 快照。"""
    from . import tikhub_search, workspace_home

    started = time.time()
    profile = db.one("SELECT * FROM profiles WHERE id=?", (profile_id,)) if profile_id else None
    src = url or (profile or {}).get("homepage") or ""
    if not src and (profile or {}).get("account_id"):
        acc = db.one("SELECT homepage FROM accounts WHERE id=?", (profile["account_id"],))
        src = (acc or {}).get("homepage") or ""
    home = _homepage(src)
    if not home:
        return {"ok": False, "error": "NO_URL", "hint": ERROR_HINTS["NO_URL"]}

    claimed_sec = _sec_uid(home)
    own_home = claimed_sec == "self"
    existing = None if own_home else by_sec(claimed_sec)
    limit = int(limit or db.get_setting("sync_posts_limit", "50") or 50)
    limit = max(1, min(500, limit))
    # headless 浏览器更容易被抖音判成自动化并弹「验证码中间页」；
    # 账号同步用有头离屏窗口，登录态不变，但页面表现和用户手动打开一致。
    options = dict(mode="account_profile", url=home, limit=limit, timeout=max(60, min(600, limit * 2)),
                   do_ingest=False, headless=False, offscreen=True, reuse_page=True,
                   account_name=(profile or {}).get("name", ""))
    if own_home:
        options["extra"] = {"assume_login": True}
    can_use_relay = not own_home and tikhub_search.enabled()
    res = {}
    source = "cdp"
    relay_error = ""
    # 公开账号优先走中转 API：不启动 Edge、不抢登录窗口，通常也更快。
    # 只有中转不可用/失败时才回退 CDP；不能因为账号作品少就先开浏览器。
    if can_use_relay:
        SYNC_STATE.update(note="正在通过 TikHub 读取账号资料和作品。")
        backup = tikhub_search.account_profile(claimed_sec, limit)
        if backup.get("ok"):
            res, source = backup, "tikhub"
        else:
            relay_error = "TikHub 同步未完成：" + tikhub_search.failure_text(backup.get("error"))
            SYNC_STATE.update(note="TikHub 未完成，正在切换浏览器采集。")
    if not res.get("ok"):
        browser.ensure_headed()
        SYNC_STATE.update(note="正在通过抖音网页版接口读取账号资料。")
        res = browser.collect(**options)
    wait_seconds = res.get("wait_seconds") or 0
    if source == "cdp" and res.get("error") == "TOO_FREQUENT" and 0 < wait_seconds <= 30:
        SYNC_STATE.update(phase="waiting", note="等待读取间隔，随后会自动同步。")
        time.sleep(wait_seconds)
        SYNC_STATE.update(phase="collecting", note="")
        res = browser.collect(**options)
    def failed(error, hint="", wait_seconds=0):
        if error not in SYNC_RETRYABLE:
            mark_error((existing or {}).get("id", 0), error)
        message = hint or ERROR_HINTS.get(error, "") or "抖音账号同步未完成（%s）。" % error
        if relay_error:
            message += " " + relay_error
        return {"ok": False, "error": error, "hint": message,
                "wait_seconds": wait_seconds}

    err = res.get("error")
    if res.get("captcha_required") or err == "CAPTCHA_REQUIRED":
        return failed("CAPTCHA_REQUIRED")
    if res.get("risk_response") or err == "RISK_RESPONSE":
        return failed("RISK_RESPONSE")
    if res.get("login_required") or err == "LOGIN_REQUIRED":
        return failed("LOGIN_REQUIRED")
    if not res.get("ok"):
        return failed(err or "COLLECT_FAILED", res.get("hint"), res.get("wait_seconds", 0))

    self_user = res.get("self_user") or {}
    if own_home:
        if not self_user.get("sec_uid") or self_user["sec_uid"] == "self":
            return failed("LOGIN_REQUIRED")
        user = self_user
        home = "https://www.douyin.com/user/" + user["sec_uid"]
    else:
        public = res.get("user") or {}
        # 普通主页也可能收到本人资料。必须按已绑定的账号标识核对，再使用该响应。
        if public.get("sec_uid") == claimed_sec:
            user = public
        elif self_user.get("sec_uid") == claimed_sec:
            user = self_user
        elif public.get("sec_uid") or self_user.get("sec_uid"):
            return failed("ACCOUNT_MISMATCH")
        else:
            return failed("NO_PROFILE_PAYLOAD")
    account_id = upsert(user, home)
    acc_row = db.one("SELECT * FROM accounts WHERE id=?", (account_id,))
    if (profile and mode != "auto") or own_home:
        previous = int((profile or {}).get("account_id") or 0)
        if profile and previous in (0, account_id):
            db.execute("UPDATE profiles SET account_id=?,homepage=?,"
                       "updated_at=CASE WHEN COALESCE(account_id,0)<>? THEN ? ELSE updated_at END "
                       "WHERE id=? AND COALESCE(account_id,0)=?",
                       (account_id, home, account_id, db.now(), profile_id, previous))
        db.set_settings({"self_account_id": account_id})
    bid = ensure_batch(home, acc_row.get("nickname") or "账号")
    saved_ids = []
    inserted, updated = save_posts(account_id, res.get("raw_rows") or [], bid, saved_ids=saved_ids)
    st = stats(account_id)
    snap_id = add_snapshot(account_id, acc_row, st)
    acc = shape(db.one("SELECT * FROM accounts WHERE id=?", (account_id,)))
    workspace_home.invalidate_summary(db.active_owner())
    return {
        "ok": True, "mode": mode, "source": source, "account": acc,
        "posts": {"inserted": inserted, "updated": updated, "synced": len(res.get("raw_rows") or [])},
        "post_ids": list(dict.fromkeys(saved_ids)),
        "batch_id": bid,
        "snapshot_id": snap_id,
        "elapsed_ms": int((time.time() - started) * 1000),
        "captured": res.get("captured_responses"),
        "has_more": res.get("has_more"),
        "self_user": res.get("self_user"),
        "note": "数据来自%s，同步时间 %s。%s" % (
            " TikHub" if source == "tikhub" else "抖音网页版接口",
            db.now().replace("T", " ")[:19],
            "平台显示还有更多作品，本次结果可能不完整。" if res.get("has_more") == 1 else ""),
    }


def sync(profile_id=0, url="", limit=None, mode="manual", *, expected_owner=None, close_window=False):
    """带互斥锁的同步入口：手动点同步和后台自动同步不会互相打架。

    同一时刻只允许一个 CDP 采集在跑，否则两个浏览器会抢同一个 profile。
    """
    if not _SYNC_LOCK.acquire(blocking=False):
        return {"ok": False, "busy": True, "error": "SYNC_BUSY",
                "hint": ERROR_HINTS["SYNC_BUSY"]}
    started = None
    try:
        if expected_owner is not None and db.active_owner() != expected_owner:
            return {"ok": False, "error": "WORKSPACE_CHANGED", "hint": "当前账号已变更，请刷新后重试。"}
        if mode == "auto" and browser.login_window_open():
            login = browser.login_state()
            if not (login.get("known") and login.get("logged_in")):
                return {"ok": False, "error": "LOGIN_WINDOW_OPEN",
                        "hint": "登录/绑定窗口还开着，完成验证后手动点一次同步。"}
        if expected_owner is not None and db.active_owner() != expected_owner:
            return {"ok": False, "error": "WORKSPACE_CHANGED"}
        started = time.time()
        SYNC_STATE.update({
            "phase": "collecting", "started_at": db.now(), "account_id": db.active_owner(), "error": "", "note": "",
            "inserted": 0, "updated": 0, "elapsed_ms": 0,
        })
        with db.advisory_lock(0x4C435459) as got_sync_lock:
            if not got_sync_lock:
                hint = "另一个 worker 正在同步，请稍后再试。"
                SYNC_STATE.update({"phase": "error", "error": "SYNC_BUSY", "note": hint})
                return {"ok": False, "busy": True, "error": "SYNC_BUSY", "hint": hint}
            r = _sync_impl(profile_id, url, limit, mode)
        if r.get("ok"):
            acc = r.get("account") or {}
            if mode != "auto":
                # 手动同步成功说明登录/验证已恢复，清掉自动同步的失败退避。
                _AUTO_LAST["fails"] = 0
            SYNC_STATE.update({
                "phase": "ok", "account_id": acc.get("id") or 0,
                "inserted": (r.get("posts") or {}).get("inserted", 0),
                "updated": (r.get("posts") or {}).get("updated", 0),
                "last_ok_at": db.now(), "note": r.get("note", ""),
            })
            if close_window and mode != "auto":
                r["login_window_closed"] = False
                r["login_window_close_attempted"] = False
                try:
                    if browser.login_window_open():
                        r["login_window_close_attempted"] = True
                        r["login_window_closed"] = browser.close_login_window()
                except Exception:  # noqa: BLE001 - 关窗口失败不影响同步结果
                    traceback.print_exc()
        else:
            phase = "waiting" if r.get("error") in SYNC_RETRYABLE else "error"
            error = r.get("error") or "SYNC_FAILED"
            SYNC_STATE.update({"phase": phase, "error": error,
                               "note": r.get("hint") or ""})
        return r
    except Exception as e:  # noqa: BLE001 - 状态必须落回可读错误，不能卡在 collecting
        traceback.print_exc()
        SYNC_STATE.update({"phase": "error", "error": "%s: %s" % (type(e).__name__, e)})
        return {"ok": False, "error": "SYNC_EXCEPTION", "hint": str(e)[:200]}
    finally:
        try:
            if started is not None:
                SYNC_STATE.update({
                    "finished_at": db.now(),
                    "elapsed_ms": int((time.time() - started) * 1000),
                })
        finally:
            _SYNC_LOCK.release()


def _auto_target():
    """自动同步的对象：优先 self_account_id，其次最近一次同步过的账号。"""
    aid = int(db.get_setting("self_account_id", "0") or 0)
    acc = db.one("SELECT * FROM accounts WHERE id=?", (aid,)) if aid else None
    return acc


_AUTO_LAST = {"fail_at": 0.0, "fails": 0}


def _auto_worker(profile_id, url, owner):
    try:
        r = sync(profile_id, url, mode="auto", expected_owner=owner)
        if r.get("error") in {"WORKSPACE_CHANGED", "SYNC_BUSY", "COLLECT_BUSY", "LOGIN_WINDOW_OPEN"}:
            return
        if r.get("ok"):
            _AUTO_LAST["fails"] = 0
        else:
            _AUTO_LAST["fails"] += 1
            _AUTO_LAST["fail_at"] = time.time()
        print("[auto-sync] %s" % ("ok" if r.get("ok") else (r.get("error") or "fail")))
    except Exception:
        _AUTO_LAST["fails"] += 1
        _AUTO_LAST["fail_at"] = time.time()
        traceback.print_exc()


def auto_tick():
    """由后台线程每 20 秒调用：到点就起一个同步线程，页面关着也会更新数据。"""
    if _SYNC_LOCK.locked():
        return {"ran": False, "reason": "busy"}
    # 上次失败就退避：2 分钟起、最长 30 分钟，别每 20 秒撞一次（会把采集队列饿死）
    if _AUTO_LAST["fails"]:
        cooldown = min(1800, 120 * _AUTO_LAST["fails"])
        waited = time.time() - _AUTO_LAST["fail_at"]
        if waited < cooldown:
            return {"ran": False, "reason": "backoff", "due_in": int(cooldown - waited)}
    due = auto_sync_due()
    if not due.get("enabled") or due.get("due_in") not in (0, None):
        return {"ran": False, "due_in": due.get("due_in")}
    from . import tasks
    if browser.busy() or tasks.foreground_collection_pending():
        return {"ran": False, "reason": "foreground_collection"}
    acc = _auto_target()
    if not acc:
        return {"ran": False, "reason": "no_account"}
    prof = db.one("SELECT id FROM profiles WHERE account_id=? ORDER BY id LIMIT 1", (acc["id"],))
    threading.Thread(target=_auto_worker, args=((prof or {}).get("id", 0),
                                                 acc.get("homepage") or "", acc["id"]),
                     daemon=True, name="lct-sync-once").start()
    return {"ran": True, "account_id": acc["id"]}


def start_auto_sync(interval_sec=20):
    """服务启动时拉起常驻同步线程：这是「实时同步」真正落地的地方。"""
    global _AUTO_STARTED
    if _AUTO_STARTED:
        return False
    _AUTO_STARTED = True

    def loop():
        while True:
            try:
                auto_tick()
            except Exception:
                traceback.print_exc()
            time.sleep(max(10, int(interval_sec)))

    threading.Thread(target=loop, daemon=True, name="lct-auto-sync").start()
    return True


def bind_self(profile_id=0, *, only_if_unbound=False):
    """同步并绑定浏览器中已登录的本人账号。"""
    login = browser.login_state()
    if not (login.get("known") and login.get("logged_in")):
        return {"ok": False, "error": "LOGIN_REQUIRED",
                "hint": "还没检测到抖音登录，先点「打开抖音登录」扫码，登录后才能绑定。"}
    pid = int(profile_id or 0)
    if not pid:
        prof = db.one("SELECT id FROM profiles WHERE account_id=0 ORDER BY id DESC LIMIT 1")
        pid = (prof or {}).get("id", 0)
    options = {"expected_owner": 0} if only_if_unbound else {}
    result = sync(pid, "https://www.douyin.com/user/self", 50, **options)
    if result.get("error") == "WORKSPACE_CHANGED":
        return {**result, "hint": "已有账号绑定，请刷新后查看。"}
    if result.get("ok"):
        acc = result["account"]
        result.update(profile_id=pid, message="已绑定当前登录账号：" + acc["nickname"])
    return result


def logout_current(expected_owner):
    """退出本地抖音会话并解除当前选择，保留工作区里的资料和作品。

    抖音会话已失效时，仍然可以解除当前工作区绑定。
    """
    from . import workspace_home

    if not _SYNC_LOCK.acquire(blocking=False):
        return {"ok": False, "error": "SYNC_BUSY", "hint": ERROR_HINTS["SYNC_BUSY"]}
    try:
        owner = db.active_owner()
        if type(expected_owner) is not int or expected_owner != owner or not owner:
            return {"ok": False, "error": "WORKSPACE_CHANGED", "hint": "当前账号已变更，请刷新后重试。"}
        login = browser.login_state()
        if not login.get("known") and login.get("reason") != "NO_COOKIE_JAR":
            return {"ok": False, "error": "LOGOUT_UNVERIFIED", "hint": "无法确认抖音已退出，请重试。"}
        if login.get("logged_in"):
            result = browser.switch_login(show_login=False)
            if not result.get("ok"):
                return result
            login = browser.login_state()
            if not login.get("known") or login.get("logged_in"):
                return {"ok": False, "error": "LOGOUT_UNVERIFIED", "hint": "无法确认抖音已退出，请重试。"}
        if db.active_owner() != owner:
            return {"ok": False, "error": "WORKSPACE_CHANGED", "hint": "当前账号已变更，请刷新后重试。"}
        db.set_settings({"self_account_id": 0, "my_position": "", "my_audience": "", "my_product": "",
                         "douyin_login_epoch": time.time_ns()})
        SYNC_STATE.update(phase="idle", started_at="", finished_at=db.now(), last_ok_at="", account_id=0,
                          inserted=0, updated=0, elapsed_ms=0, error="", note="")
        _AUTO_LAST.update(fail_at=0.0, fails=0)
        workspace_home.invalidate_summary()
        return {"ok": True}
    finally:
        _SYNC_LOCK.release()


def switch_account(account_id):
    """把已入库的某个账号切成「当前账号」，自动同步与运营资料一起跟着走。"""
    acc = db.one("SELECT * FROM accounts WHERE id=?", (int(account_id or 0),))
    if not acc:
        return {"ok": False, "error": "ACCOUNT_NOT_FOUND", "hint": "账号不存在"}
    if not (acc.get("sec_uid") or "").strip() or not (acc.get("homepage") or "").strip():
        return {"ok": False, "error": "ACCOUNT_NOT_BOUND",
                "hint": "这个账号没有主页链接，先用「绑定当前登录账号」或运营资料绑定"}
    db.set_settings({"self_account_id": acc["id"], "my_position": "",
                     "my_audience": "", "my_product": ""})
    SYNC_STATE.update({
        "phase": "ok", "finished_at": db.now(),
        "last_ok_at": acc.get("last_sync_at") or "",
        "account_id": acc["id"], "inserted": 0, "updated": 0,
        "elapsed_ms": 0, "error": "", "note": "切换当前账号",
    })
    return {"ok": True, "account": shape(acc),
            "message": "已切换到 %s（抖音号 %s）" % (
                acc.get("nickname") or "", acc.get("unique_id") or "—")}


def auto_sync_due():
    """给前端判断要不要自动跑：返回下次可同步的建议秒数。"""
    interval = int(db.get_setting("sync_interval_min", "10") or 10)
    aid = db.active_owner()
    if not aid or db.get_setting("sync_auto", "1") != "1":
        return {"enabled": False, "interval_min": interval, "due_in": None}
    last = db.one("SELECT at FROM account_snapshots WHERE account_id=? ORDER BY id DESC LIMIT 1", (aid,))
    if not last:
        return {"enabled": True, "interval_min": interval, "due_in": 0}
    try:
        t = datetime.datetime.fromisoformat(last["at"].replace("Z", "+00:00"))
        age = (datetime.datetime.now(t.tzinfo) - t).total_seconds()
    except ValueError:
        age = 1e9
    return {"enabled": True, "interval_min": interval,
            "due_in": max(0, int(interval * 60 - age))}


def timeline(account_id, limit=40):
    rows = db.query(
        "SELECT * FROM account_snapshots WHERE account_id=? ORDER BY id ASC LIMIT ?",
        (account_id, limit))
    return rows


def latest_sync():
    row = db.one("SELECT * FROM accounts WHERE last_sync_at<>'' ORDER BY last_sync_at DESC LIMIT 1")
    return shape(row, with_series=False) if row else None
