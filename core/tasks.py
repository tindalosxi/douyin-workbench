"""Task registry: the 21 launchpad cards and their executable handlers.

Every card in the original UI maps to one spec. Fields drive the generic task
drawer on the frontend; handlers return a normalised {view, ...} payload.
"""
import json
import logging
import math
import os
import re
import sqlite3

from . import analyzers, chinese_text, collectors, copyreport, db, douyin_links, llm, storyboard, trace

G_COMMON = "常用"
G_HOT = "榜单热点"
G_COLLECT = "采集工具"

F = lambda key, label, type="text", **kw: dict(key=key, label=label, type=type, **kw)
COUNT_OPTIONS = [
    {"value": 10, "label": "10 条 · 简略"},
    {"value": 20, "label": "20 条 · 普通"},
    {"value": 30, "label": "30 条 · 较全"},
    {"value": 50, "label": "50 条 · 详细"},
]
LIMIT_FIELD = lambda default=20: F(
    "limit", "采集数量", "select", options=COUNT_OPTIONS, default=default,
    hint="10 简略 · 20 普通 · 30 较全 · 50 详细；数量越多耗时越长。")

ACCOUNT_BREAKDOWN_COUNTS = (10, 20, 30, 50)
ACCOUNT_BREAKDOWN_DEFAULT = 20

SPECS = [
    dict(key="write_by_topic", group=G_COMMON, tab="常用", icon="doc",
         title="按选题写文案", desc="从库存选题选择方向，结合账号资料生成完整口播稿，保留历次版本",
         fields=[F("topic_id", "选题 ID", "hidden", default=""),
                 F("topic", "选题 / 主题", "text", placeholder="输入主题，或从选题结果发起", default=""),
                 F("requirements", "写作要求（选填）", "textarea", default=""),
                 F("tone", "语气", "select", options=["口语专业", "犀利", "温和", "干货密集"], default="口语专业"),
                F("rewrite", "再写一版（保留之前的文案）", "checkbox", default=False)]),
    dict(key="find_topic", group=G_COMMON, tab="常用", icon="search",
         title="一键生成选题", desc="优先从内容库生成选题；内容库为空时按本次方向生成低置信度选题",
         fields=[F("keyword", "赛道关键词", "text", placeholder="例如：AI工具 / 职场", default=""),
                 F("count", "生成条数", "number", default=10),
                 F("account", "对标账号", "account", default=0),
                 F("with_ai", "用 AI 生成受众与理由（慢，约 1-2 分钟）", "checkbox", default=False)]),
    dict(key="self_review", group=G_COMMON, tab="常用", icon="user",
         title="自己的账号复盘", desc="按明确时间与数量盘点本人近期作品，结合保存的账号资料给出下一步",
         fields=[F("days", "统计最近 N 天", "number", default=30),
                 F("review_source", "复盘数据", "select",
                   options=["我的抖音账号", "手工发布记录"], default="我的抖音账号"),
                 F("refresh_account", "复盘前同步最新作品", "checkbox", default=False)]),
    dict(key="account_breakdown", group=G_COMMON, tab="常用", icon="target",
         title="对标账号拆解", desc="采集账号和作品，自动形成 AI 对标成品报告",
         fields=[
             F("profile_ref", "使用账号定位", "select",
               options=["不使用运营资料", "仅使用账号定位", "结合产品"], default="仅使用账号定位"),
             F("product", "结合产品（选填）", "text", placeholder="留空则读取运营资料中的结合产品", default=""),
             F("homepage", "抖音账号主页 / ID / 账号名", "textarea",
               placeholder="粘贴账号主页链接、账号 ID，或输入账号名", default=""),
             F("depth", "作品数量", "select",
               options=[f"{count} 条作品" for count in ACCOUNT_BREAKDOWN_COUNTS],
               default=f"{ACCOUNT_BREAKDOWN_DEFAULT} 条作品"),
             F("download", "是否下载视频到电脑？（图文作品保存图片）", "checkbox", default=False),
             F("transcribe", "转写本次全部视频口播", "checkbox", default=True),
             F("concurrency", "口播转写并发数（1–10）", "number", default=10),
             F("requirements", "处理要求 · 选填", "textarea",
               placeholder="受众 / 账号定位：…；目标：…；表达风格：…；目标时长：… 也可以直接写自然语言要求",
               default=""),
             F("with_frames", "结合视频画面（抽取最多 3 个作品的代表帧）", "checkbox", default=False),
             F("with_comments", "结合视频评论中的反馈和需求", "checkbox", default=True),
             F("update_comments", "分析前更新评论样本（最多 50 个作品）", "checkbox", default=False),
             F("account", "或选择本工作区已入库账号（主页留空时生效）", "account", default=0),
         ]),
    dict(key="copy_analysis", group=G_COMMON, tab="常用", icon="list",
         title="文案分析", desc="逐段拆解钩子、结构节奏、情绪曲线、金句与可迁移动作",
         fields=[F("post_id", "来源作品", "hidden", default=""),
                 F("text", "待分析文案 / 逐字稿", "textarea", placeholder="粘贴全文，越完整拆解越准", default=""),
                 F("with_comments", "参考作品评论", "checkbox", default=False),
                 F("refresh_comments", "分析前更新评论样本", "checkbox", default=False)]),
    dict(key="copy_rewrite", group=G_COMMON, tab="常用", icon="edit",
         title="文案改写", desc="保留原视频主题，优化开头、表达和节奏",
         fields=[F("shot_id", "原镜头", "hidden", default=""),
                 F("post_id", "来源作品", "hidden", default=""),
                 F("text", "原文案 / 画面参考", "textarea", default=""),
                 F("instruction", "改写要求", "text", placeholder="例如：保留演示步骤，开头更直接、讲解更口语", default=""),
                 F("with_comments", "参考作品评论", "checkbox", default=False),
                 F("refresh_comments", "改写前更新评论样本", "checkbox", default=False)]),
    dict(key="shot_analysis", group=G_COMMON, tab="常用", icon="film",
         title="分镜分析", desc="解读已选真实镜头，或贴视频链接提取后分析",
         fields=[
             F("mode", "输入方式", "select",
               options=["直接贴视频链接", "使用已有批次"], default="直接贴视频链接"),
             F("profile_ref", "使用账号定位", "select",
               options=["不使用运营资料", "仅使用账号定位", "结合产品"], default="仅使用账号定位"),
             F("product", "结合产品（选填）", "text", placeholder="留空读取运营资料", default=""),
             F("source_batch", "来源批次", "number", default=0),
             F("source_post", "选择视频", "number", default=0),
             F("url", "抖音视频链接 / ID", "textarea",
               placeholder="粘贴抖音分享文案、作品链接、视频 ID 或播放直链", default=""),
             F("video_path", "本地视频文件（用于真实 FFmpeg 切镜）", "path",
               placeholder=r"C:\path\to\video.mp4", default=""),
             F("transcript", "逐字稿（可选，用于对齐字幕）", "textarea", default=""),
             F("do_asr", "缺少现成逐字稿时自动转写", "checkbox", default=True),
             F("requirements", "处理要求 · 选填", "textarea",
               placeholder="受众 / 账号定位：…；目标：…；表达风格：…；目标时长：… 也可以直接写自然语言要求",
               default=""),
             F("with_comments", "结合视频评论中的反馈和需求", "checkbox", default=True),
             F("with_vision", "使用已配置的视觉模型逐镜分析", "checkbox", default=True),
             F("update_comments", "更新评论样本后分析 / 改写", "checkbox", default=False),
         ]),

    dict(key="low_fan", group=G_HOT, tab="榜单热点", icon="list",
         title="低粉爆款", desc="读取低粉爆款专榜，显示播放量与作者粉丝数",
         fields=[LIMIT_FIELD(),
                 F("min_likes", "首选最低点赞", "number", default=1000),
                 F("max_fans", "作者粉丝上限", "number", default=50000),
                 F("topic_count", "搜索热词数量（最多 6）", "number", default=5),
                 F("strict_likes", "只收达到首选点赞门槛的作品", "checkbox", default=True)]),
    dict(key="today_hot", group=G_HOT, tab="榜单热点", icon="fire",
         title="今日热搜", desc="更新热词榜，只收录北京时间当天发布的关联视频",
         fields=[LIMIT_FIELD(),
                 F("topic_count", "搜索热词数量（最多 5）", "number", default=2),
                 F("min_likes", "最低点赞（0=不限制）", "number", default=0)]),
    dict(key="video_hot", group=G_HOT, tab="榜单热点", icon="trend",
         title="视频热榜", desc="搜索近 7 天的热词关联视频，达到点赞门槛后按点赞排序",
         fields=[LIMIT_FIELD(),
                 F("topic_count", "搜索热词数量（最多 5）", "number", default=3),
                 F("min_likes", "最低点赞", "number", default=1000)]),
    dict(key="topic_rank", group=G_HOT, tab="榜单热点", icon="list",
         title="话题榜", desc="读取抖音话题专榜，并采集近 7 天的关联视频",
         fields=[LIMIT_FIELD(),
                 F("topic_count", "搜索热词数量（最多 5）", "number", default=2),
                 F("min_likes", "最低点赞（0=不限制）", "number", default=0)]),
    dict(key="rising_hot", group=G_HOT, tab="榜单热点", icon="trend",
         title="上升热点", desc="比较近期热搜快照，优先收录近 2 天视频，最多扩到近 7 天",
         fields=[LIMIT_FIELD(),
                 F("topic_count", "搜索热词数量（最多 5）", "number", default=2),
                 F("min_likes", "最低点赞（0=不限制）", "number", default=0)]),
    dict(key="high_like_rate", group=G_HOT, tab="榜单热点", icon="star",
         title="高点赞率", desc="读取高点赞率专榜，按点赞数和播放量计算点赞率",
         fields=[LIMIT_FIELD(),
                 F("topic_count", "搜索热词数量（最多 5）", "number", default=3),
                 F("min_likes", "最低点赞", "number", default=3000)]),
    dict(key="high_follow_rate", group=G_HOT, tab="榜单热点", icon="chart",
         title="高涨粉率", desc="读取高涨粉率专榜，按作品新增粉丝和播放量计算涨粉率",
         fields=[LIMIT_FIELD(),
                 F("topic_count", "搜索热词数量（最多 5）", "number", default=4),
                 F("min_likes", "最低点赞", "number", default=1000),
                 F("max_fans", "作者粉丝上限（0=不限制）", "number", default=0)]),
    dict(key="trend_rank", group=G_HOT, tab="榜单热点", icon="chart",
         title="趋势榜", desc="热词按热度排序，关联视频限制为近 7 天并按发布时间排序",
         fields=[LIMIT_FIELD(),
                 F("topic_count", "搜索热词数量（最多 5）", "number", default=2),
                 F("min_likes", "最低点赞（0=不限制）", "number", default=0)]),

    dict(key="multi_extract", group=G_COLLECT, tab="采集工具", icon="layers",
         title="多条提取", desc="批量导入抖音作品，可同时转写口播和保存媒体",
         fields=[F("text", "粘贴分享文本 / 链接列表 / CSV / JSON", "textarea",
                   placeholder="每行一个链接，或直接粘贴表格、Coze/影刀导出的 JSON", default=""),
                 F("mode", "处理内容", "select",
                   options=["采集数据 + 转写口播", "只采集数据"], default="采集数据 + 转写口播"),
                 F("transcribe_workers", "转写并发数（1–10）", "number", default=10),
                 F("save_video", "是否下载视频到电脑？", "select",
                   options=["不下载视频", "下载并保存视频"], default="不下载视频"),
                 F("limit", "最多条数（地址池开启时会切分并发）", "number", default=20)]),
    dict(key="account_posts", group=G_COLLECT, tab="采集工具", icon="user",
         title="账号作品", desc="按数量或全部采集账号作品，上限 1000 条",
         fields=[F("homepage", "抖音账号主页 / ID", "textarea", placeholder="留空采集当前绑定账号，或填写其他账号主页链接", default=""),
                 F("account_name", "账号名称", "text", default=""),
                 F("mode", "处理内容", "select",
                   options=["采集数据 + 转写口播（本地 Whisper）", "只采集数据"], default="只采集数据"),
                 F("save_video", "是否下载视频到电脑？", "select",
                   options=["不下载视频", "下载并保存视频"], default="不下载视频"),
                 F("scope", "账号作品范围", "select",
                   options=["指定条数", "全部作品"], default="指定条数"),
                 F("limit", "采集条数（上限 1000）", "number", default=50),
                 F("use_cookie", "尝试 Cookie 直连", "checkbox", default=False)]),
    dict(key="keyword_search", group=G_COLLECT, tab="采集工具", icon="search",
         title="关键词搜索", desc="",
         fields=[F("keyword", "搜索关键词", "text", placeholder="例如：自媒体运营", default=""),
                 F("keywords", "批量关键词（选填，换行或逗号分隔，每个词单独搜）", "textarea",
                   placeholder="例如：AI工具、通勤穿搭。各词分别查询，结果合并去重。", default=""),
                 F("sort", "优先排序", "select",
                   options=["综合排序", "综合互动热度", "最多播放", "最多点赞", "最新发布"], default="综合排序"),
                 F("match_title", "标题须命中当前搜索词中的全部词组", "checkbox", default=False),
                 F("min_likes", "最低点赞数", "number", default=0),
                 F("publish_time", "发布时间", "select",
                   options=["不限时间", "最近一天", "最近一周", "最近一个月", "最近三个月", "最近半年"],
                   default="最近一个月"),
                 F("content_type", "内容类型", "select",
                   options=["只要视频", "视频和图文都要", "只要图文"], default="只要视频"),
                 F("duration", "视频时长", "select",
                   options=["不限时长", "1分钟以内", "1-5分钟", "5分钟以上"], default="不限时长"),
                 F("min_duration_seconds", "最短时长（秒，选填）", "number", default=""),
                 F("max_duration_seconds", "最长时长（秒，选填）", "number", default=""),
                 F("use_pool", "用出口地址池并发采集（先在连接设置里配地址）", "checkbox", default=True),
                 F("workers", "并发分片数", "number", default=2),
                 F("mode", "处理内容", "select",
                   options=["采集数据 + 转写口播（本地 Whisper）", "只采集数据"], default="只采集数据"),
                 F("save_video", "是否下载视频到电脑？", "select",
                   options=["不下载视频", "下载并保存视频"], default="不下载视频"),
                 LIMIT_FIELD()]),
    dict(key="video_comments", group=G_COLLECT, tab="采集工具", icon="comment",
         title="视频评论", desc="提取指定视频评论和互动数据",
         fields=[F("url", "视频链接", "text", default=""),
                 F("limit", "最多采集评论数", "number", default=100),
                 F("endpoint", "评论数据源端点（可选）", "text", default="")]),
    dict(key="find_creator", group=G_COLLECT, tab="采集工具", icon="user",
         title="找博主", desc="按关键词查找账号和博主",
         fields=[F("keyword", "关键词", "text", default="")]),
    dict(key="content_category", group=G_COLLECT, tab="采集工具", icon="grid",
         title="内容垂类查询", desc="查询真实可用的内容垂类目录",
         fields=[F("keyword", "限定关键词（选填）", "text", default=""),
                 LIMIT_FIELD(default=30)]),
    dict(key="library_query", group=G_COLLECT, tab="采集工具", icon="grid",
         title="内容库查询", desc="查看真实可用的内容库条目与采集覆盖度",
         fields=[]),
    dict(key="shot_material", group=G_COLLECT, tab="采集工具", icon="film",
         title="分镜素材", desc="保存视频并配置真正镜头数据，输出逐镜时长、帧差、代表帧与绘图提示词",
         fields=[F("path", "本地视频绝对路径", "path", placeholder=r"C:\path\to\video.mp4", default=""),
                 F("transcript", "逐字稿（可选，用于对齐字幕）", "textarea", default=""),
                 F("threshold", "切镜阈值（越小越敏感）", "number", default=28),
                 F("do_asr", "尝试云端语音转写", "checkbox", default=False)]),
    dict(key="refill_transcript", group=G_COLLECT, tab="采集工具", icon="mic",
         title="补提口播", desc="将选中视频的数据和口播补齐到已采集批次",
         fields=[F("shot_batch_id", "分镜批次", "hidden", default=""),
                 F("path", "本地视频绝对路径（留空则直接粘贴）", "path", default=""),
                 F("transcript", "口播逐字稿", "textarea", default=""),
                 F("url", "关联作品链接（可选）", "text", default="")]),
]


def specs():
    # accounts 表本身没有租户字段：这里用「该账号在本工作区有入库作品」反查，
    # 多租户部署时下拉才不会列出别的用户采过的账号。
    accounts = db.query(
        "SELECT a.id,a.nickname,a.platform,a.followers FROM accounts a "
        "WHERE EXISTS (SELECT 1 FROM posts p JOIN batches b ON b.id=p.batch_id "
        "              WHERE p.account_id=a.id AND b.owner_account_id=?) "
        "ORDER BY a.id DESC", (db.active_owner(),))
    out = []
    for s in SPECS:
        item = {k: v for k, v in s.items()}
        item["fields"] = [dict(f) for f in s["fields"]]
        for f in item["fields"]:
            if f["type"] == "account":
                f["options"] = [{"id": 0, "label": "全部样本池"}] + [
                    {"id": a["id"], "label": "%s（%d 粉）" % (a["nickname"], a["followers"])}
                    for a in accounts]
        out.append(item)
    return out


def _posts_for(account_id):
    owner = db.active_owner()
    sql = "SELECT p.* FROM posts p JOIN batches b ON b.id=p.batch_id WHERE b.owner_account_id=?"
    return db.query(sql + (" AND p.account_id=?" if account_id else ""),
                    (owner, account_id) if account_id else (owner,))


def _account(account_id):
    return db.one("SELECT * FROM accounts WHERE id=?", (account_id,)) if account_id else None


def _table(columns, rows, title=""):
    return {"view": "table", "title": title, "columns": columns, "rows": rows}


def _cards(items, title=""):
    return {"view": "cards", "title": title, "items": items}


def _text(title, body, extra=None):
    d = {"view": "text", "title": title, "body": body}
    if extra:
        d.update(extra)
    return d


def _json(title, payload):
    return {"view": "json", "title": title, "payload": payload}


def _task_stage(params, detail, phase=None):
    run_id = params.get("_run_id")
    if run_id:
        db.execute("UPDATE task_runs SET detail=? WHERE id=? AND status='running'", (detail, run_id))
    if phase and params.get("_progress"):
        params["_progress"](phase)


_RECOVERY_DELAYS = (30, 120)


def _recoverable_work_error(key, error):
    if trace.is_transient_error(error):
        return True
    return key == "batch_media" and error in (
        "MEDIA_HTTP_403", "MEDIA_HTTP_408", "MEDIA_HTTP_429", "MEDIA_HTTP_500",
        "MEDIA_HTTP_502", "MEDIA_HTTP_503", "MEDIA_HTTP_504", "MEDIA_URL_UNAVAILABLE",
        "ASR_TEXT_CORRUPT",
    )


def _verified_batch_work_ids(batch_id, field, work_ids):
    ids = _transcription_post_ids([int(pid) for pid in work_ids])
    if not ids:
        return set()
    rows = db.query(
        "SELECT p.id,p.plays,p.transcript,p.transcript_source,p.title,p.video_path,p.content_type,p.raw "
        "FROM posts p JOIN batches b ON b.id=p.batch_id WHERE b.id=? AND b.owner_account_id=? "
        "AND p.id IN (" + ",".join("?" for _ in ids) + ")",
        (batch_id, db.active_owner(), *ids))
    def valid(row):
        if field == "relay":
            return (row.get("plays") or 0) > 0
        if field == "download":
            if row.get("content_type") != "image":
                return bool(row.get("video_path") and os.path.isfile(row["video_path"]))
            from pathlib import Path
            from hashlib import sha256
            from . import media
            try:
                raw = json.loads(row.get("raw") or "{}")
            except (TypeError, ValueError):
                return False
            urls = raw.get("images") or raw.get("图片地址") or []
            urls = urls.split(",") if isinstance(urls, str) else urls
            urls = list(dict.fromkeys(url.strip() for url in urls if isinstance(url, str) and url.strip()))[:20] if isinstance(urls, list) else []
            folder = Path(media.VIDEO_DIR) / "albums" / str(row["id"])
            return bool(urls) and all(
                any(item.suffix != ".part" and item.stat().st_size > 0 for item in folder.glob(
                    "%02d-%s.*" % (index, sha256(url.encode()).hexdigest()[:12])))
                for index, url in enumerate(urls, 1))
        text = (row.get("transcript") or "").strip()
        return bool(text and row.get("transcript_source") and "�" not in text and text != (row.get("title") or "").strip())
    return {str(row["id"]) for row in rows if valid(row)}


def _batch_recovery_progress(key, params, data, note):
    fields = ("relay",) if key == "fill_plays" else ("transcription", "download")
    prior = params.get("_recovery_progress") or {}
    progress = {}
    for field in fields:
        summary = data.get(field)
        previous = prior.get(field)
        if not isinstance(summary, dict) or "work_errors" not in summary:
            if previous:
                data[field] = progress[field] = previous
            continue
        errors = dict(summary["work_errors"])
        if previous:
            target_name = "_recovery_download_targets" if field == "download" else "_recovery_targets"
            targets = {str(pid) for pid in params.get(target_name, [])}
            for pid in targets - errors.keys():
                if pid not in _verified_batch_work_ids(data["batch_id"], field, [pid]):
                    errors[pid] = "POST_NOT_READY"
            errors = {**{pid: err for pid, err in previous["work_errors"].items() if pid not in targets}, **errors}
        recovered = _verified_batch_work_ids(data["batch_id"], field, errors)
        errors = {pid: err for pid, err in errors.items() if pid not in recovered}
        summary["work_errors"] = errors
        if field == "relay":
            summary["updated"] += (previous or {}).get("updated", 0) + len(recovered)
            summary["covers"] = summary.get("covers", 0) + (previous or {}).get("covers", 0)
            summary["queried"] = (previous or {}).get("queried", summary["queried"])
            summary["failed"] = len(errors)
            summary["errors"] = list(dict.fromkeys(errors.values()))[:3]
            note = "播放量已补齐 %d 条，仍待处理 %d 条。" % (summary["updated"], summary["failed"])
        else:
            summary["total"] = (previous or {}).get("total", summary["total"])
            summary["fail"] = len(errors)
            summary["ok"] = summary["total"] - summary["fail"]
            if field == "transcription":
                summary["reused"] = summary.get("reused", 0) + (previous or {}).get("reused", 0)
                summary["failed_work_ids"] = [int(pid) for pid in errors]
                summary["note"] = "口播已保存 %d / %d 条。" % (summary["ok"], summary["total"])
            else:
                summary["errors"] = list(dict.fromkeys(errors.values()))[:3]
                summary["paths"] = list(dict.fromkeys((previous or {}).get("paths", []) + summary.get("paths", [])))
        data[field] = progress[field] = summary
    if key == "batch_media":
        if "download" in progress:
            data["download_failed"] = bool(progress["download"]["fail"])
        parts = []
        for field, title in (("download", "媒体"), ("transcription", "口播")):
            if field in progress:
                item = progress[field]
                parts.append("%s已保存 %d / %d 条" % (title, item["ok"], item["total"]))
        if parts:
            note = "。".join(parts) + "。"
            pending = sum(item["fail"] for item in progress.values())
            if pending:
                note += "还有 %d 项待处理。" % pending
            data["body"] = note
        progress["download_failed"] = bool(data.get("download_failed"))
    if progress:
        failures = any(item.get("work_errors") for item in progress.values() if isinstance(item, dict))
        data["task_failed"] = bool(failures or data.get("download_failed"))
    return progress or None, note



def _report_retry_delay(key, params, engine, note, now):
    # 只续跑报告生成，不重新采集或补媒体。
    if (key != "account_breakdown" or params.get("reuse_sample_batch") is not True or
            engine not in ("local", "rule") or params.get("_recovery_attempt") or
            any(params.get(name) for name in ("refresh_plays", "download", "transcribe", "update_comments", "with_frames"))):
        return 0
    if not (note or "").startswith("执行引擎降级到本地规则：") or not re.search(r"CODEX_TIMEOUT_[0-9]+s", note):
        return 0
    try:
        cooldown = int(float(db.get_setting("codex_blocked_until", "0") or 0))
    except (TypeError, ValueError, OverflowError):
        cooldown = 0
    return max(60, cooldown - now + 1)


def run(key, p, run_id=None, progress=None):
    owner = db.active_owner()
    if run_id is None:
        p = {name: value for name, value in (p or {}).items() if not name.startswith("_recovery_")}
    with db.task_workspace(owner):
        return _run(key, p, run_id, owner, progress)


def _run(key, p, run_id, owner, progress=None):
    import time
    p = p or {}
    fn = HANDLERS.get(key)
    if not fn:
        result = {"ok": False, "error": "UNKNOWN_TASK: " + str(key)}
        if run_id is not None:
            result['run_id'] = run_id
            db.execute("UPDATE task_runs SET status='error',detail=?,result_json=? WHERE id=?",
                       (result['error'], json.dumps(result, ensure_ascii=False), run_id))
        return result
    spec = next((s for s in SPECS if s["key"] == key), {})
    t0 = time.time()
    queued_at = None
    # 先落一条 running 记录：任务进度页每 3 秒轮询，能看到「进行中」而不是只有完成态
    if run_id is None:
        run_id = db.insert("task_runs", {
            "task_key": key, "title": spec.get("title", key), "status": "running",
            "engine": "", "detail": "已接收 · 正在执行", "elapsed_ms": 0,
            "params_json": json.dumps({**p, "_queued_account_id": owner}, ensure_ascii=False),
        })
    else:
        if key == "keyword_search":
            queued = db.one("SELECT created_at FROM task_runs WHERE id=? AND background=1", (run_id,))
            if queued and queued.get("created_at"):
                from datetime import datetime
                try:
                    queued_at = datetime.fromisoformat(queued["created_at"]).timestamp()
                except (TypeError, ValueError):
                    pass
        description = "正在自动恢复 · 继续处理未完成的作品" if p.get("_recovery_attempt") else "正在后台执行"
        db.execute("UPDATE task_runs SET status='running',detail=?,retry_at=0 WHERE id=?", (description, run_id))
    try:
        with trace.task(run_id):
            if queued_at is not None:
                trace.event("queue_wait", seconds=round(max(0, t0 - queued_at), 1))
            data, engine, note = fn({**p, "_run_id": run_id, "_progress": progress})
        if queued_at is not None and isinstance(data, dict) and isinstance(data.get("stats"), dict):
            data["stats"]["排队等待"] = "%.1f 秒" % max(0, t0 - queued_at)
        if engine == "cdp" and isinstance(data, dict) and data.get("batch_id") and data.get("topic_batches"):
            recorded = db.one("SELECT source FROM batches WHERE id=? AND owner_account_id=?", (data["batch_id"], owner))
            if recorded and recorded["source"] in ("tikhub", "dataxapi", "okdata", "relay", "mixed"):
                engine = recorded["source"]
        recovery = None
        if key in ("fill_plays", "batch_media") and isinstance(data, dict):
            recovery, note = _batch_recovery_progress(key, p, data, note)
        failed = bool(isinstance(data, dict) and data.get("task_failed")) or note in {"COLLECT_FAILED", "NO_LIVE_DATA", "NO_SOURCE", "NO_SAMPLE", "EMPTY", "UNSUPPORTED_PLATFORM", "LIVE_FAILED",
                  "NO_SOURCE_POST", "INVALID_VIDEO_URL", "NO_LOCAL_VIDEO", "VIDEO_FETCH_FAILED",
                  "FILE_NOT_FOUND"}
        # 对标报告引用已有批次，但报告样本只是其中一部分。评论由报告任务按选项先采集。
        if not failed and isinstance(data, dict) and data.get("batch_id") and key not in (
                "fill_plays", "batch_comments", "batch_media", "account_breakdown"):
            try:
                from . import dataxapi, relay, tikhub_search
                if (relay.plays_enabled() or dataxapi.enabled() or dataxapi.enabled("okdata")) and db.one(
                        "SELECT 1 FROM posts WHERE batch_id=? AND platform='douyin' "
                        "AND (COALESCE(plays,0)<=0 OR (?=1 AND COALESCE(cover,'')='')) LIMIT 1",
                        (int(data["batch_id"]), int(key in BOARD_LABEL))):
                    enqueue("fill_plays", {"batch_id": int(data["batch_id"])}, parent_run_id=run_id)
                    note = (note + " " if note else "") + "播放量已排队补齐。"
                if relay.enabled():
                    if (key == "keyword_search" and not tikhub_search.enabled()
                            and db.get_setting("relay_search_path", "") and relay.should_fallback(data)):
                        enqueue("relay_search", {"keyword": p.get("keyword") or "",
                                                 "limit": max(50, int(data.get("batch_count") or 0) or 100)},
                                parent_run_id=run_id)
                        note += " 浏览器这次没取到数据，已排中转站兜底。"
            except Exception:
                pass
        auto_comments = db.get_setting('auto_comment_after_collect', '1') == '1'
        if (auto_comments and not failed and key in _AUTO_COMMENT_TASKS
                and isinstance(data, dict) and data.get('batch_id')):
            # 评论补齐单独排一个后台任务：主任务立刻返回，评论在队列里慢慢补。
            # 以前是在这里同步跑，100 条要从 2 分钟变成 9 分钟，还容易撞限制。
            try:
                enqueue("batch_comments", {"batch_id": int(data["batch_id"])}, parent_run_id=run_id)
                note = (note + " " if note else "") + "评论样本已排入后台补齐。"
            except Exception:
                note = (note + " " if note else "") + "评论样本未能排入后台，作品已保存。"
        if not failed and isinstance(data, dict) and data.get("batch_id") and key in ("keyword_search", "account_posts", "multi_extract"):
            download = p.get("save_video") == "下载并保存视频"
            transcribe = str(p.get("mode") or "").startswith("采集数据")
            if download or transcribe:
                limit = _int_param(p, "limit", 20 if key != "account_posts" else 50, 1, 1000)
                if key == "account_posts" and p.get("scope") == "全部作品":
                    limit = 1000
                download_limit = limit if key == "multi_extract" else min(limit, 10)
                transcribe_limit = limit if key == "multi_extract" else min(limit, 5)
                try:
                    media_params = {"batch_id": data["batch_id"],
                        "download_limit": download_limit if download else 0,
                        "transcribe_limit": transcribe_limit if transcribe else 0}
                    if key == "multi_extract":
                        media_params["transcribe_workers"] = _int_param(p, "transcribe_workers", 10, 1, 10)
                        media_params["include_images"] = True
                    media_run = enqueue("batch_media", media_params, parent_run_id=run_id)
                except sqlite3.Error:
                    media_run = {}
                data["media_run_id"] = media_run.get("run_id")
                note = (note + " " if note else "") + ("视频处理已在后台排队，可在「任务进度」查看。"
                    if media_run.get("ok") else "作品已保存，视频处理未能排队。")
        try:
            from . import workspace_home
            workspace_home.invalidate_summary()
        except Exception:
            pass
        if key == "keyword_search" and isinstance(data, dict):
            _display_search_plays(data)
        result = {"ok": True, "key": key, "data": data, "engine": engine,
                  "note": note or "", "run_id": run_id, "status": "error" if failed else "done"}
        if key == "batch_comments" and p.get("_comment_queue") and failed and data.get("comments", {}).get("retryable"):
            attempt = int(p.get("_comment_retry", 0))
            if attempt < 2:
                delay = (20, 60)[attempt]
                params = {"batch_id": p["batch_id"], "_queued_account_id": owner, "_comment_retry": attempt + 1}
                result.update(status="queued", note=note + " %d 秒后自动补采。" % delay)
                db.execute("UPDATE task_runs SET status='queued',detail=?,retry_at=?,params_json=?,result_json=? WHERE id=?",
                           (result["note"][:200], int(time.time()) + delay, json.dumps(params),
                            json.dumps(result, ensure_ascii=False), run_id))
                return result
        attempt = _int_param(p, "_recovery_attempt", 0, 0, len(_RECOVERY_DELAYS))
        now = int(time.time())
        delay = _report_retry_delay(key, p, engine, note, now)
        next_params = None
        if recovery and failed and attempt < len(_RECOVERY_DELAYS):
            field = "relay" if key == "fill_plays" else "transcription"
            targets = [int(pid) for pid, error in recovery.get(field, {}).get("work_errors", {}).items()
                       if _recoverable_work_error(key, error)][:500]
            downloads = [int(pid) for pid, error in recovery.get("download", {}).get("work_errors", {}).items()
                         if _recoverable_work_error(key, error)][:500]
            if targets or downloads:
                delay = _RECOVERY_DELAYS[attempt]
                next_params = {**p, "_recovery_targets": targets, "_recovery_download_targets": downloads,
                               "_recovery_progress": recovery}
        elif delay:
            next_params = p
        if next_params is not None and db.one("SELECT 1 FROM task_runs WHERE id=? AND background=1", (run_id,)):
            next_params = {**next_params, "_recovery_attempt": attempt + 1, "_queued_account_id": str(owner)}
            status_note = f"正在自动恢复 · 第 {attempt + 1} 次，约 {delay} 秒后继续，已完成的结果已保存。"
            result.update(status="queued", note=(note + " " if note else "") + status_note)
            db.execute("UPDATE task_runs SET status='queued',engine=?,detail=?,retry_at=?,params_json=?,result_json=? WHERE id=?",
                       (engine, status_note, now + delay, json.dumps(next_params, ensure_ascii=False),
                        json.dumps(result, ensure_ascii=False), run_id))
            return result
        if failed and attempt and not (note or "").endswith("请查看任务结果。"):
            note = (note + " " if note else "") + "自动续跑结束，请查看任务结果。"
            result["note"] = note
        detail = (data or {}).get("title", "") if isinstance(data, dict) else ""
        db.execute(
            "UPDATE task_runs SET status=?,engine=?,detail=?,elapsed_ms=?,result_json=?,retry_at=0 WHERE id=?",
            ("error" if failed else "done", engine, str(note if failed else (detail or note or "执行完成"))[:200],
             int((time.time() - t0) * 1000), json.dumps(result, ensure_ascii=False), run_id))
        return result
    except Exception as e:
        import traceback
        result = {"ok": False, "run_id": run_id,
                "error": "%s: %s" % (type(e).__name__, str(e)),
                "trace": traceback.format_exc()[-1500:]}
        db.execute(
            "UPDATE task_runs SET status=?,engine=?,detail=?,elapsed_ms=?,result_json=? WHERE id=?",
            ("error", "", str(e)[:200], int((time.time() - t0) * 1000), json.dumps(result, ensure_ascii=False), run_id))
        return result


_QUEUE_EVENT = __import__('threading').Event()
_QUEUE_STARTED = False
RETIRED_TASKS = ("music_rank", "music_videos")
_COLLECT_TASKS = {'relay_search', 'multi_extract', 'account_posts', 'keyword_search', 'video_comments', 'account_breakdown', 'shot_analysis', 'self_review',
                  'today_hot', 'topic_rank', 'trend_rank', 'rising_hot', 'video_hot', 'low_fan',
                  'high_like_rate', 'high_follow_rate', 'music_rank', 'music_videos', 'music_analysis'}


_AUTO_COMMENT_TASKS = {"multi_extract", "account_posts", "keyword_search",
                       "today_hot", "topic_rank", "trend_rank", "rising_hot", "video_hot",
                       "low_fan", "high_like_rate", "high_follow_rate", "music_videos"}


def _collect_batch_comments(batch_id, owner, run_id):
    import time
    from concurrent.futures import ThreadPoolExecutor
    from . import dataxapi, media, tikhub_search

    mode = db.get_setting("collector_mode", "cdp")
    gateway_only = not tikhub_search.enabled() and any(dataxapi.enabled(name) for name in ("dataxapi", "okdata"))
    if mode == "off" or (mode != "cdp" and not tikhub_search.enabled() and not gateway_only):
        return None
    limit = 20
    urls = db.query(
        "SELECT p.url, MAX(p.comment_sample_exhausted) AS exhausted, "
        "(SELECT COUNT(*) FROM comments c WHERE c.post_url=p.url AND TRIM(c.content)<>'') AS saved_count "
        "FROM posts p JOIN batches b ON p.batch_id=b.id "
        "WHERE b.id=? AND b.owner_account_id=? AND p.platform='douyin' "
        "AND COALESCE(p.content_type,'') IN ('video','') AND p.url LIKE 'https://www.douyin.com/video/%' "
        "GROUP BY p.url ORDER BY MIN(p.id)", (batch_id, owner))
    if not urls:
        return None
    summary = {"targets": len(urls), "attempted": 0, "works_with_samples": 0,
               "full": 0, "exhausted": 0, "received": 0, "error": "", "paused": False}
    blocking_errors = {"CAPTCHA_REQUIRED", "LOGIN_REQUIRED", "RISK_RESPONSE", "TOO_FREQUENT",
                       "COLLECT_BUSY", "COLLECTOR_DISABLED", "NO_ENDPOINT", "BROWSER_NOT_FOUND",
                       "NODE_NOT_FOUND", "DEVTOOLS_NOT_READY"}
    results = {row["url"]: {"total": row["saved_count"], "exhausted": bool(row["exhausted"]), "ok": True}
               for row in urls if row["saved_count"] >= limit or row["exhausted"]}
    pending = [row["url"] for row in urls if row["url"] not in results]

    def progress():
        complete = sum(result.get("total", 0) >= limit or bool(result.get("exhausted")) for result in results.values())
        _task_stage({"_run_id": run_id}, "正在收集评论样本 · 已补齐 %d/%d 个作品" % (complete, len(urls)))

    def via_relay(url):
        try:
            with db.task_workspace(owner):
                source = "gateway" if gateway_only else "auto" if len(pending) == 1 and mode == "cdp" else "tikhub"
                return media.sample_comments(url, limit=limit, source=source)
        finally:
            db.close_connection()

    relay_halt = ""
    if pending and (tikhub_search.enabled() or gateway_only):
        progress()
        with ThreadPoolExecutor(max_workers=3) as pool:
            for offset in range(0, len(pending), 3):
                wave = pending[offset:offset + 3]
                requests = [trace.submit(pool, via_relay, url) for url in wave]
                for url, future in zip(wave, requests):
                    result = future.result()
                    results[url] = result
                    summary["received"] += result.get("received", 0)
                    code = result.get("error_code")
                    if code in ("HTTP_401", "HTTP_402", "HTTP_403", "HTTP_429"):
                        relay_halt = code
                progress()
                if relay_halt:
                    break

    for url in pending if mode == "cdp" and not gateway_only else ():
        previous = results.get(url, {})
        if previous.get("total", 0) >= limit or previous.get("exhausted"):
            continue
        progress()
        result = media.sample_comments(url, limit=limit, source="cdp")
        # 按采集器给出的间隔等待一次。
        wait = result.get("wait_seconds") or 0
        if result.get("error") == "TOO_FREQUENT" and wait > 0:
            time.sleep(wait)
            result = media.sample_comments(url, limit=limit, source="cdp")
        results[url] = result
        summary["received"] += result.get("received", 0)
        if result.get("error") in blocking_errors:
            summary["paused"] = True
            break
    summary["attempted"] = len(results)
    for result in results.values():
        summary["works_with_samples"] += bool(result.get("total"))
        if result.get("total", 0) >= limit:
            summary["full"] += 1
        elif result.get("exhausted"):
            summary["exhausted"] += 1
        elif not result.get("ok"):
            summary["error"] = summary["error"] or result.get("error") or "评论暂不可用"
            if result.get("error_code") not in ("CAPTCHA_REQUIRED", "LOGIN_REQUIRED", "RISK_RESPONSE",
                                                 "HTTP_401", "HTTP_402", "HTTP_403", "COLLECTOR_DISABLED"):
                summary["retryable"] = True
    if len(results) < len(urls) and relay_halt == "HTTP_429":
        summary["retryable"] = True
    return summary


def _default_transcribe_workers():
    """本地 Whisper 受内存限制最多两路并发；云端引擎可以开更多路。"""
    from . import storyboard

    return 2 if storyboard.asr_status() == "local" else 10


def _transcription_post_ids(value):
    if not isinstance(value, list):
        return None
    return tuple(sorted({pid for pid in value[:500] if type(pid) is int and 0 < pid < 2**63}))


def _batch_job_signature(key, params):
    if key == "fill_plays":
        return _int_param(params, "limit", 0, 0, 5000)
    if key == "batch_media":
        return (_int_param(params, "download_limit", 0, 0, 500),
                _int_param(params, "transcribe_limit", 0, 0, 500),
                params.get("include_images") is True, params.get("refresh_links") is True,
                _transcription_post_ids(params.get("transcribe_post_ids")))
    return {key: value for key, value in params.items() if not key.startswith("_")}


def enqueue(key, params, owner=None, *, parent_run_id=None):
    if key in RETIRED_TASKS or key not in HANDLERS:
        return {"ok": False, "error": "UNKNOWN_TASK: " + str(key)}
    spec = next((s for s in SPECS if s['key'] == key), {})
    owner = db.active_owner() if owner is None else owner
    params = {name: value for name, value in (params or {}).items() if not name.startswith("_recovery_")}
    params["_queued_account_id"] = str(owner)
    if key in ("fill_plays", "batch_media") or (key == "account_breakdown" and params.get("reuse_sample_batch") is True):
        batch_field = "sample_batch_id" if key == "account_breakdown" else "batch_id"
        batch_id = _int_param(params, batch_field, 0, 0, 10**9)
        raw_batch = params.get(batch_field)
        if raw_batch not in (None, "", 0, "0") and not batch_id:
            return {"ok": False, "error": "批次参数无效。"}
        if batch_id:
            params[batch_field] = batch_id
            when = db.now()
            with db.conn() as connection:
                db.begin(connection)
                batch = db.connection_execute(connection, "SELECT kind FROM batches WHERE id=? AND owner_account_id=?",
                                           (batch_id, owner)).fetchone()
                if not batch or (key == "account_breakdown" and batch["kind"] != "account_breakdown"):
                    return {"ok": False, "error": "批次不存在或不属于当前工作区。"}
                active = db.connection_execute(connection,
                    "SELECT id,status,params_json FROM task_runs WHERE task_key=? AND status IN ('queued','running') "
                    "AND json_valid(params_json) AND CAST(json_extract(params_json,?) AS INTEGER)=? "
                    "AND CAST(json_extract(params_json,'$._queued_account_id') AS INTEGER)=? ORDER BY id",
                    (key, "$." + batch_field, batch_id, owner))
                for row in active:
                    prior = json.loads(row["params_json"])
                    if _batch_job_signature(key, prior) == _batch_job_signature(key, params):
                        return {"ok": True, "run_id": row["id"], "status": row["status"]}
                run_id = db.connection_insert(
                    connection,
                    "INSERT INTO task_runs(task_key,title,status,detail,background,params_json,created_at,parent_run_id) "
                    "VALUES (?,?,'queued','已加入后台队列',1,?,?,?)",
                    (key, spec.get("title") or {"fill_plays": "补齐播放量", "batch_media": "视频保存与转写"}[key],
                     json.dumps(params, ensure_ascii=False), when, parent_run_id))
            _QUEUE_EVENT.set()
            return {"ok": True, "run_id": run_id, "status": "queued"}
    if key == "batch_comments":
        with db.conn() as conn:
            inserted = db.connection_execute(conn, "INSERT INTO task_runs(task_key,title,status,detail,background,params_json,created_at,parent_run_id) "
                                    "SELECT 'batch_comments','评论补齐','queued','已加入评论队列',1,?,?,? WHERE NOT EXISTS ("
                                    "SELECT 1 FROM task_runs WHERE task_key='batch_comments' AND status IN ('queued','running') "
                                    "AND json_valid(params_json) AND CAST(json_extract(params_json,'$.batch_id') AS INTEGER)=?) RETURNING id",
                                    (json.dumps(params, ensure_ascii=False), db.now(), parent_run_id, params.get("batch_id"))).fetchone()
            if not inserted:
                existing = db.one("SELECT id,status FROM task_runs WHERE task_key='batch_comments' "
                                  "AND status IN ('queued','running') AND json_valid(params_json) "
                                  "AND CAST(json_extract(params_json,'$.batch_id') AS INTEGER)=?", (params.get("batch_id"),))
                return {"ok": True, "run_id": existing["id"], "status": existing["status"]}
        _QUEUE_EVENT.set()
        return {"ok": True, "run_id": inserted["id"], "status": "queued"}
    run_id = db.insert('task_runs', {'task_key': key, 'title': spec.get('title', {"music_videos": "同曲视频", "music_analysis": "音乐分析", "batch_media": "视频保存与转写", "copy_batch": "批量文案处理"}.get(key, key)),
        'status': 'queued', 'detail': '已加入后台队列', 'background': 1,
        'parent_run_id': parent_run_id,
        'params_json': json.dumps(params or {}, ensure_ascii=False)})
    _QUEUE_EVENT.set()
    return {"ok": True, "run_id": run_id, "status": "queued"}


def ensure_queue():
    """HTTP 层提交排队任务前调一下：线程万一死了（异常/重启）就把它拉起来。"""
    start_queue()


def queue_status():
    """给 /api/state 用：队列线程活没活、还有几条在排。"""
    try:
        queued = db.one("SELECT COUNT(*) c FROM task_runs WHERE background=1 AND status='queued'")["c"]
    except Exception:
        queued = -1
    thread = _QUEUE_THREAD
    return {"alive": bool(thread and thread.is_alive() and _TEXT_QUEUE_THREAD and _TEXT_QUEUE_THREAD.is_alive()), "queued": queued,
            "started": bool(_QUEUE_STARTED)}


def _transcription_recovered(task, data, params):
    if task["task_key"] != "batch_media" or task.get("status") != "error":
        return False
    download_failed = data.get("download_failed", _int_param(params, "download_limit", 0, 0, 500) > 0)
    if download_failed:
        return False
    summary = data.get("transcription") or {}
    failed_ids = _transcription_post_ids(summary.get("failed_work_ids"))
    batch_id = data.get("batch_id")
    if type(batch_id) is not int:
        return False
    filters = "WHERE b.id=? AND b.owner_account_id=? AND COALESCE(p.content_type,'')<>'image'"
    args = (batch_id, db.active_owner())
    if failed_ids:
        filters += " AND p.id IN (" + ",".join("?" for _ in failed_ids) + ")"
        args += failed_ids
    elif summary or not _int_param(params, "transcribe_limit", 0, 0, 500):
        return False
    # 旧任务未记录失败作品的 ID，只有整个批次的口播都齐了才能确认已恢复。
    verified = db.one(
        "SELECT COUNT(*) AS total, COUNT(CASE WHEN TRIM(COALESCE(p.transcript,''))<>'' "
        "AND TRIM(COALESCE(p.transcript_source,''))<>'' AND INSTR(p.transcript,'�')=0 "
        "AND TRIM(p.transcript)<>TRIM(COALESCE(p.title,'')) THEN 1 END) AS ready "
        "FROM posts p JOIN batches b ON b.id=p.batch_id " + filters,
        args)
    return (verified["total"] > 0 and verified["ready"] == verified["total"]
            and (not failed_ids or verified["total"] == len(failed_ids)))


def _task_recovery_state(row, params):
    retry_key = "_comment_retry" if row["task_key"] == "batch_comments" else "_recovery_attempt"
    attempt = _int_param(params, retry_key, 0, 0, len(_RECOVERY_DELAYS))
    if not attempt:
        return
    limit = 1 if row["task_key"] == "account_breakdown" else len(_RECOVERY_DELAYS)
    row["recovery"] = {
        "phase": {"queued": "waiting", "running": "running", "done": "completed"}.get(row["status"], "attention"),
        "attempt": attempt, "limit": limit, "retry_at": row.get("retry_at") or 0,
    }


def task_run_summary(row):
    raw_result = row.pop("result_json")
    raw_params = row.pop("params_json")
    try:
        result = json.loads(raw_result or "{}")
        params = json.loads(raw_params or "{}")
    except (TypeError, ValueError):
        return row
    if not isinstance(result, dict) or not isinstance(params, dict):
        return row
    _task_recovery_state(row, params)
    data = result.get("data") or {}
    if not isinstance(data, dict):
        return row
    row["batch_id"] = data.get("batch_id") or data.get("preview_batch_id") or params.get("batch_id")
    if _transcription_recovered(row, data, params):
        row["transcription_recovered"] = True
    topic_batches = data.get("topic_batches")
    row["batch_ids"] = [item["batch_id"] for item in topic_batches
                        if isinstance(item, dict) and item.get("batch_id")] if isinstance(topic_batches, list) else []
    stats = data.get("stats")
    if row["task_key"] == "keyword_search" and isinstance(stats, dict):
        target, received = stats.get("目标"), stats.get("实收")
        if type(target) is int and target > 0 and type(received) is int:
            row["collection"] = {"target": target, "received": received,
                                 "reason": stats.get("停页原因") or stats.get("TikHub 停页原因") or ""}
    if row["task_key"] == "multi_extract" and isinstance(stats, dict) and data.get("failed_links"):
        row["collection"] = {"target": stats["请求"], "received": stats["实收"], "reason": "部分链接未能提取"}
    comments = data.get("comments")
    if row["task_key"] == "batch_comments":
        row["skipped"] = bool(data.get("skipped"))
        if isinstance(comments, dict):
            row["comments"] = {key: comments.get(key, 0) for key in ("targets", "full", "exhausted")}
    return row


def admin_task_runs(status, upstream_id=None):
    filters = {"active": ("queued", "running"), "all": ("queued", "running", "done", "error")}
    states = filters.get(status, (status,))
    lookup = ""
    params = states
    if upstream_id:
        lookup = (
            " AND t.id IN (SELECT task_run_id FROM task_trace_events "
            "WHERE json_extract(metadata,'$.upstream_request_id')=? "
            "OR json_extract(metadata,'$.upstream_task_id')=? "
            "OR json_extract(metadata,'$.upstream_header_request_id')=?)")
        params += (upstream_id,) * 3
    rows = db.query(
        "SELECT t.id,t.task_key,t.status,t.elapsed_ms,t.created_at," + db.TASK_OWNER_SQL
        + " AS workspace_id" + db.TASK_OWNER_JOIN
        + " WHERE t.status IN (" + ",".join("?" for _ in states) + ")" + lookup + " ORDER BY t.id DESC LIMIT 50",
        params)
    titles = {spec["key"]: spec["title"] for spec in SPECS}
    for row in rows:
        row["title"] = titles.get(row["task_key"], "后台任务")
    return {"rows": rows}


def delete_admin_task_records(ids):
    """删除已结束的任务记录。任务关联及执行日志由外键处理。"""
    with db.conn() as connection:
        rows = db.connection_execute(connection,
            "DELETE FROM task_runs WHERE status IN ('done','error') AND id IN ("
            + ",".join("?" for _ in ids) + ") RETURNING id", ids).fetchall()
    deleted = sorted(row["id"] for row in rows)
    return {"deleted_ids": deleted, "skipped_ids": [run_id for run_id in ids if run_id not in deleted]}


def task_logs(run_id, *, admin=False):
    owner = db.active_owner()
    row = db.one(
        "SELECT t.id,t.status,t.detail,t.created_at," + db.TASK_OWNER_SQL + " AS workspace_id"
        + db.TASK_OWNER_JOIN + " WHERE t.id=?", (run_id,))
    if not row or (not admin and row["workspace_id"] != owner):
        return None
    events = db.query("SELECT id,phase,detail,created_at FROM task_events "
                      "WHERE task_run_id=? ORDER BY id DESC LIMIT 101", (run_id,))
    truncated = len(events) > 100
    events = list(reversed(events[:100]))
    if row["workspace_id"] != owner:
        for event in events:
            detail = event.pop("detail")
            # 仅跨工作区展示由采集流程生成、没有业务输入的来源耗时事件。
            if re.fullmatch(r"(?:抖音浏览器|TikHub|OKData|DataXAPI|红狐|地址池|自定义采集端点|浏览器采集间隔)"
                            r" · (?:开始取数|本次调用耗时 \d+\.\d 秒)", detail):
                event["detail"] = detail
    latest_detail = row["detail"] if not events and row["workspace_id"] == owner else ""
    return {"task_run_id": run_id, "status": row["status"], "events": events,
            "truncated": truncated, "latest_detail": latest_detail}


def task_trace(run_id):
    """返回已有明确关联的上下游任务，跨工作区沿用日志的展示范围。"""
    columns = ("SELECT t.id,t.parent_run_id,t.task_key,t.status,t.engine,t.elapsed_ms,t.created_at,"
               + db.TASK_OWNER_SQL + " AS workspace_id" + db.TASK_OWNER_JOIN)
    main = db.one(columns + " WHERE t.id=?", (run_id,))
    if not main:
        return None
    titles = {spec["key"]: spec["title"] for spec in SPECS}
    titles.update(fill_plays="补齐播放量", batch_comments="评论补齐",
                  batch_media="视频保存与转写", relay_search="中转站补采", copy_batch="批量文案处理")

    def named(row):
        return {**row, "title": titles.get(row["task_key"], "后台任务")}

    workspace_id = main["workspace_id"]
    parent = db.one(columns + " WHERE t.id=? AND " + db.TASK_OWNER_SQL + "=?",
                    (main["parent_run_id"], workspace_id)) if main["parent_run_id"] else None
    children = db.query(columns + " WHERE t.parent_run_id=? AND " + db.TASK_OWNER_SQL
                        + "=? ORDER BY t.id DESC LIMIT 21", (run_id, workspace_id))
    calls = db.query("SELECT id,event,metadata,created_at FROM task_trace_events "
                     "WHERE task_run_id=? ORDER BY id DESC LIMIT 201", (run_id,))
    return {
        "schema": "lct.task-trace.v1",
        "task": named(main),
        "parent": named(parent) if parent else None,
        "children": [named(row) for row in reversed(children[:20])],
        "children_truncated": len(children) > 20,
        "log": task_logs(run_id, admin=True),
        "calls": [{**item, "metadata": json.loads(item["metadata"])} for item in reversed(calls[:200])],
        "calls_truncated": len(calls) > 200,
    }


def lookup_task_upstream(run_id, span_id):
    """只按该任务已记录的 OKData 请求号查询官方回执。"""
    from . import dataxapi

    row = db.one(
        "SELECT metadata FROM task_trace_events WHERE task_run_id=? "
        "AND json_extract(metadata,'$.span_id')=? AND event IN ('response_processed','request_failed') "
        "ORDER BY id DESC LIMIT 1", (run_id, span_id))
    if not row:
        return {"ok": False, "error": "UPSTREAM_CALL_NOT_FOUND"}
    meta = json.loads(row["metadata"])
    request_id = trace.safe_request_id(meta.get("upstream_request_id"))
    if (not request_id or meta.get("provider") != "OKData" or meta.get("host") != "api.okdata.online"
            or meta.get("response_host")):
        return {"ok": False, "error": "UPSTREAM_LOOKUP_UNAVAILABLE"}
    return dataxapi.lookup_okdata_call(request_id)


def task_result(run_id):
    row = db.one("SELECT t.id,t.task_key,t.title,t.status,t.engine,t.detail,t.elapsed_ms,t.created_at,t.result_json,t.params_json,t.retry_at"
                 + db.TASK_OWNER_JOIN + " WHERE t.id=? AND " + db.TASK_OWNER_SQL + "=?",
                 (run_id, db.active_owner()))
    if not row:
        return {"ok": False, "error": "TASK_NOT_FOUND"}
    raw = row.pop('result_json', '')
    raw_params = row.pop('params_json', '')
    try:
        row['result'] = json.loads(raw) if raw else None
    except (ValueError, TypeError):
        row['result'] = None
    try:
        params = json.loads(raw_params or "{}")
    except (ValueError, TypeError):
        params = {}
    if not isinstance(params, dict):
        params = {}
    _task_recovery_state(row, params)
    data = (row['result'] or {}).get('data')
    if isinstance(data, dict):
        if _transcription_recovered(row, data, params):
            row["transcription_recovered"] = True
        _filter_saved_board_result(row['task_key'], data)
        if row['task_key'] == 'keyword_search':
            _display_search_plays(data)
    return {"ok": True, "task": row}


def _display_search_plays(data):
    from . import estimate, hot_match

    rows, batch_id = data.get("rows"), data.get("batch_id")
    if not rows or not batch_id or "播放" not in (data.get("columns") or []):
        return
    posts = db.query("SELECT p.url,p.plays,p.likes,p.comments FROM posts p JOIN batches b ON b.id=p.batch_id "
                     "WHERE b.id=? AND b.owner_account_id=?", (batch_id, db.active_owner()))
    by_url = {hot_match.douyin_work_url(post["url"]): post for post in posts}
    data["play_estimated"] = False
    factor = estimate.ratio()
    for row in rows:
        post = by_url.get(hot_match.douyin_work_url(row.get("链接")))
        if not post:
            continue
        value = estimate.estimate(post, factor)
        row["播放"] = value or "未提供"
        row["播放口径"] = "数据源提供" if post["plays"] else ("估算" if value else "未提供")
        if post["plays"] and row.get("原始播放量") != post["plays"]:
            # 后台播放量补齐有独立的数据来源，避免沿用旧的搜索来源。
            data.get("field_sources", {}).get(row.get("链接"), {}).pop("plays", None)
        if value and not post["plays"]:
            data["play_estimated"] = True


def _filter_saved_board_result(key, data):
    from . import batches, hot_match

    kind = 'music_video_samples' if key == 'music_videos' else 'hot_' + key
    if kind not in hot_match.DATED_BOARD_KINDS:
        return
    bid = data.get('batch_id')
    if not bid:
        return
    batch = db.one("SELECT id FROM batches WHERE id=? AND owner_account_id=?", (bid, db.active_owner()))
    posts = batches.batch_posts(bid, limit=5000) if batch else []
    ids = {post['id'] for post in posts}
    posts_by_url = {url: post['id'] for post in posts if (url := hot_match.douyin_work_url(post['url']))}
    data['batch_count'] = len(posts)
    if not posts:
        data['batch_id'] = None
    if data.get('rows') and '链接' in (data.get('columns') or []):
        data['rows'] = [row for row in data['rows'] if isinstance(row, dict)
                        and hot_match.douyin_work_url(row.get('链接')) in posts_by_url]
        data['work_ids'] = [posts_by_url[hot_match.douyin_work_url(row['链接'])] for row in data['rows']]
    if key != 'music_rank' and key != 'music_videos':
        data['saved_ranking'] = batches.saved_board_ranking(kind, posts)
        ranking = data['saved_ranking']
        if ranking:
            ranks = {item['id']: rank for rank, item in enumerate(ranking['rows'])}
            posts.sort(key=lambda post: ranks.get(post['id'], len(ranks)))
        data['hot_works'] = batches.board_work_cards(posts[:50])
    if 'hot_works' in data:
        data['hot_works'] = [work for work in data['hot_works'] if work.get('id') in ids]
    if data.get('preview_post_id') not in ids:
        for field in ('preview_post_id', 'preview_video', 'preview_comments'):
            data.pop(field, None)
    if key == 'music_rank':
        data['preview_works'] = batches.board_work_cards(posts[:50])
        for song in data.get('song_coverage') or []:
            if 'post_ids' in song:
                song['post_ids'] = [pid for pid in song['post_ids'] if pid in ids]


_COLLECTION_RETRY_LOCK = __import__('threading').Lock()
_COPY_RETRY_LOCK = __import__('threading').Lock()


def retry_copy_batch(run_id):
    owner = db.active_owner()
    with _COPY_RETRY_LOCK:
        task = task_result(run_id).get("task")
        while task and task["task_key"] == "copy_batch" and task["status"] == "error":
            failure_ids = ((task.get("result") or {}).get("data") or {}).get("failed_work_ids")
            if not isinstance(failure_ids, list) or not failure_ids:
                break
            child = db.one("SELECT t.id,t.status" + db.TASK_OWNER_JOIN +
                           " WHERE t.parent_run_id=? AND t.task_key='copy_batch' AND " +
                           db.TASK_OWNER_SQL + "=? ORDER BY t.id DESC LIMIT 1", (task["id"], owner))
            if child:
                if child["status"] != "error":
                    return {"ok": True, "run_id": child["id"], "status": child["status"]}
                task = task_result(child["id"]).get("task")
                continue
            original = db.one("SELECT params_json FROM task_runs WHERE id=?", (task["id"],))
            if not original:
                break
            try:
                params = json.loads(original["params_json"])
            except (TypeError, ValueError):
                break
            submitted = params.get("post_ids") if isinstance(params, dict) else None
            if not isinstance(submitted, list):
                break
            pending = [pid for pid in failure_ids if type(pid) is int and pid in submitted and db.one(
                "SELECT p.id FROM posts p JOIN batches b ON b.id=p.batch_id "
                "WHERE p.id=? AND b.owner_account_id=?", (pid, owner))]
            if not pending:
                return {"ok": False, "error": "失败作品已删除或不属于当前工作区。"}
            return enqueue("copy_batch", {**params, "post_ids": pending}, parent_run_id=task["id"])
    return {"ok": False, "error": "没有可重试的失败作品。"}


def retry_collection(run_id):
    from . import batches

    keys = {key for key, _ in batches.HOT_BOARD_KEYS} | {"keyword_search", "music_videos", "account_posts",
                                                          "multi_extract", "video_comments", "batch_comments",
                                                          "fill_plays", "batch_media"}
    row = db.one("SELECT t.task_key,t.status,t.params_json" + db.TASK_OWNER_JOIN
                 + " WHERE t.id=? AND " + db.TASK_OWNER_SQL + "=?", (run_id, db.active_owner()))
    if not row or row["task_key"] not in keys or row["status"] not in ("done", "error"):
        return {"ok": False, "error": "当前任务无法重新采集。"}
    try:
        params = json.loads(row["params_json"] or "{}")
    except (TypeError, ValueError):
        params = {}
    if not isinstance(params, dict) or "_queued_account_id" not in params:
        return {"ok": False, "error": "这条历史任务未保存表单，请从新建任务重新采集。"}
    if row["task_key"] == "keyword_search":
        original = task_result(run_id).get("task") or {}
        batch_id = (original.get("result") or {}).get("data", {}).get("batch_id")
        if type(batch_id) is int and batch_id > 0:
            if not db.one("SELECT id FROM batches WHERE id=? AND owner_account_id=? AND kind='keyword_search'",
                          (batch_id, db.active_owner())):
                return {"ok": False, "error": "原采集批次已删除，无法续采。"}
            with _COLLECTION_RETRY_LOCK:
                active = db.one(
                    "SELECT id,status FROM task_runs WHERE task_key='keyword_search' "
                    "AND status IN ('queued','running') AND json_valid(params_json) "
                    "AND CAST(json_extract(params_json,'$._resume_keyword_batch') AS INTEGER)=? "
                    "AND CAST(json_extract(params_json,'$._queued_account_id') AS INTEGER)=? ORDER BY id DESC",
                    (batch_id, db.active_owner()))
                if active:
                    return {"ok": True, "run_id": active["id"], "status": active["status"]}
                return enqueue("keyword_search", {**params, "_resume_keyword_batch": batch_id}, parent_run_id=run_id)
    if row["task_key"] == "multi_extract":
        original = task_result(run_id).get("task") or {}
        data = (original.get("result") or {}).get("data") or {}
        failed = data.get("failed_links")
        if isinstance(failed, list) and failed:
            batch_id = data.get("batch_id") or 0
            if batch_id and not db.one("SELECT id FROM batches WHERE id=? AND owner_account_id=? AND kind='normal'",
                                       (batch_id, db.active_owner())):
                return {"ok": False, "error": "原采集批次已删除，无法补采。"}
            with _COLLECTION_RETRY_LOCK:
                active = db.one("SELECT id,status FROM task_runs WHERE task_key='multi_extract' "
                                "AND parent_run_id=? AND status IN ('queued','running') AND json_valid(params_json) "
                                "AND CAST(json_extract(params_json,'$._queued_account_id') AS INTEGER)=?",
                                (run_id, db.active_owner()))
                if active:
                    return {"ok": True, "run_id": active["id"], "status": active["status"]}
                return enqueue("multi_extract", {**params, "text": "\n".join(failed), "_resume_multi_batch": batch_id},
                               parent_run_id=run_id)
    if row["task_key"] == "batch_comments":
        batch_id = _int_param(params, "batch_id", 0, 0, 10**9)
        if not db.one("SELECT id FROM batches WHERE id=? AND owner_account_id=?", (batch_id, db.active_owner())):
            return {"ok": False, "error": "批次已删除或不属于当前工作区。"}
        # 只续采未收足的作品，显式重试获得新的重试次数。
        params = {"batch_id": batch_id}
    if row["task_key"] in ("fill_plays", "batch_media"):
        task = task_result(run_id).get("task") or {}
        data = (task.get("result") or {}).get("data") or {}
        batch_id = _int_param(params, "batch_id", 0, 0, 10**9) or _int_param(data, "batch_id", 0, 0, 10**9)
        if not db.one("SELECT id FROM batches WHERE id=? AND owner_account_id=?", (batch_id, db.active_owner())):
            return {"ok": False, "error": "批次已删除或不属于当前工作区。"}
        active = db.one(
            "SELECT id,status FROM task_runs WHERE task_key=? AND status IN ('queued','running') "
            "AND json_valid(params_json) AND CAST(json_extract(params_json,'$.batch_id') AS INTEGER)=? "
            "AND CAST(json_extract(params_json,'$._queued_account_id') AS INTEGER)=? ORDER BY id DESC",
            (row["task_key"], batch_id, db.active_owner()))
        if active:
            return {"ok": True, "run_id": active["id"], "status": active["status"]}
        if row["task_key"] == "fill_plays":
            return enqueue("fill_plays", {"batch_id": batch_id}, parent_run_id=run_id)
        download_limit = _int_param(params, "download_limit", 0, 0, 500)
        transcribe_limit = _int_param(params, "transcribe_limit", 0, 0, 500)
        failure = _transcription_post_ids((data.get("transcription") or {}).get("failed_work_ids"))
        original_ids = _transcription_post_ids(params.get("transcribe_post_ids"))
        targets = failure if failure is not None else original_ids
        if transcribe_limit:
            pending = db.query(
                "SELECT id FROM posts WHERE batch_id=? AND COALESCE(content_type,'')<>'image' "
                "AND (TRIM(COALESCE(transcript,''))='' OR INSTR(transcript,'�')>0)", (batch_id,))
            pending_ids = {item["id"] for item in pending}
            if targets is not None:
                targets = sorted(pending_ids.intersection(targets))
                transcribe_limit = min(transcribe_limit, len(targets))
            else:
                transcribe_limit = min(transcribe_limit, len(pending_ids))
        if not (download_limit or transcribe_limit):
            return {"ok": False, "error": "本次任务已经没有待补口播的作品。"}
        retry_params = {
            "batch_id": batch_id, "download_limit": download_limit, "transcribe_limit": transcribe_limit,
            "include_images": params.get("include_images") is True,
            "transcribe_workers": _default_transcribe_workers(), "refresh_links": bool(transcribe_limit),
        }
        if targets is not None:
            retry_params["transcribe_post_ids"] = list(targets)
        return enqueue("batch_media", retry_params, parent_run_id=run_id)
    if row["task_key"] == "music_rank" and _saved_music_snapshot(run_id):
        params = {"resume_run_id": run_id}
    return enqueue(row["task_key"], params, parent_run_id=run_id)


_TEXT_TASKS_SQL = """(task_key IN ('copy_analysis','copy_rewrite')
    AND CASE WHEN json_valid(params_json) THEN
        COALESCE(json_extract(params_json,'$.source_mode'),'text')='text'
        AND TRIM(COALESCE(json_extract(params_json,'$.text'),''))<>'' ELSE false END)"""


def foreground_collection_pending():
    """定时同步让位于已排队或正在执行的采集任务。"""
    import time
    keys = sorted(_COLLECT_TASKS)
    return bool(db.one(
        "SELECT 1 FROM task_runs WHERE task_key IN (" + ",".join("?" for _ in keys) + ") "
        "AND (status='running' OR (background=1 AND status='queued' AND retry_at<=?)) LIMIT 1",
        (*keys, int(time.time()))))


def _queue_worker(task_key=None, *, text_only=False):
    import time
    from . import batches, browser, dataxapi, tikhub_search
    while True:
        # 外层兜底：取任务、看锁这些读操作也可能因为库被占/属性异常抛出来，
        # 一次异常不该让整条队列停摆（之前就出现过「任务一直 queued」）。
        try:
            args = (int(time.time()),)
            if task_key:
                selection = "task_key=?"
                args += (task_key,)
            elif text_only:
                selection = _TEXT_TASKS_SQL
            else:
                selection = "task_key NOT IN ('batch_comments','fill_plays','batch_media') AND NOT " + _TEXT_TASKS_SQL
            candidates = ("SELECT id,task_key,params_json FROM task_runs WHERE background=1 AND status='queued' "
                          "AND retry_at<=? AND " + selection + " AND task_key NOT IN (?,?)")
            row = db.one(candidates + " ORDER BY id LIMIT 1", (*args, *RETIRED_TASKS))
            if not row:
                _QUEUE_EVENT.wait(2)
                _QUEUE_EVENT.clear()
                continue
            fast_route = row["task_key"] in (
                "account_posts", "multi_extract", "video_comments", "keyword_search", "music_videos",
                *(key for key, _ in batches.HOT_BOARD_KEYS))
            gateway_available = tikhub_search.enabled() or (
                row["task_key"] in {*dict(batches.HOT_BOARD_KEYS), "keyword_search", "music_videos"}
                and any(dataxapi.enabled(name) for name in ("dataxapi", "okdata")))
            if row['task_key'] in _COLLECT_TASKS and not (fast_route and gateway_available):
                try:
                    gap = max(0, int(db.get_setting('cdp_min_gap', '20') or 20))
                except ValueError:
                    gap = 20
                # busy() 把地址池的并发采集也算进去，否则排队任务会和分片抢同一个出口地址
                if browser.busy() or time.time() - browser._LAST_COLLECT['at'] < gap:
                    # 浏览器没就绪时，队头的采集任务不应挡住可直接运行的任务。
                    keys = sorted(_COLLECT_TASKS)
                    row = db.one(candidates + " AND task_key NOT IN (" + ",".join("?" for _ in keys)
                                 + ") ORDER BY id LIMIT 1", (*args, *RETIRED_TASKS, *keys))
                    if not row:
                        _QUEUE_EVENT.wait(1)
                        _QUEUE_EVENT.clear()
                        continue
            try:
                params = json.loads(row.get('params_json') or '{}')
                queued_owner = params.get('_queued_account_id')
                if queued_owner is not None and str(queued_owner) != (db.get_setting('self_account_id', '0') or '0'):
                    message = "排队期间切换了绑定账号，请在目标账号下重新提交。"
                    result = {"ok": False, "error": message}
                    db.execute("UPDATE task_runs SET status='error',detail=?,result_json=? WHERE id=?",
                               (message, json.dumps(result, ensure_ascii=False), row['id']))
                    continue
                with db.task_workspace(int(queued_owner) if queued_owner is not None else db.active_owner()):
                    if task_key == "batch_comments":
                        params["_comment_queue"] = True
                    run(row['task_key'], params, row['id'])
            except Exception as e:
                db.execute("UPDATE task_runs SET status='error',detail=? WHERE id=?", (str(e)[:200], row['id']))
        except Exception:
            # 队列不能因为一次异常就静默卡死：打到 stderr（服务日志），再慢慢重试
            try:
                import sys as _sys
                import traceback as _tb
                _sys.stderr.write("[queue] " + _tb.format_exc(limit=2).replace("\n", " | ") + "\n")
                _sys.stderr.flush()
            except Exception:
                pass
            time.sleep(1.0)


_QUEUE_THREAD = None
_COMMENT_QUEUE_THREAD = None
_PLAY_QUEUE_THREAD = None
_MEDIA_QUEUE_THREAD = None
_TEXT_QUEUE_THREAD = None
_QUEUE_START_LOCK = __import__('threading').Lock()


def start_queue():
    with _QUEUE_START_LOCK:
        _start_queue_workers()


def _start_queue_workers():
    """确保队列线程活着；线程意外死掉时由 enqueue 重新拉起来。"""
    global _QUEUE_STARTED, _QUEUE_THREAD, _COMMENT_QUEUE_THREAD, _PLAY_QUEUE_THREAD, _MEDIA_QUEUE_THREAD, _TEXT_QUEUE_THREAD
    import threading
    if not _QUEUE_STARTED:
        db.execute("UPDATE task_runs SET status='queued',retry_at=0,detail='服务恢复，继续后台处理' "
                   "WHERE background=1 AND status='running' AND task_key IN ('batch_comments','fill_plays','batch_media')")
        db.execute("UPDATE task_runs SET status='error',detail='服务重启时任务中断，请重新提交' WHERE background=1 AND status='running'")
        _QUEUE_STARTED = True
    if _QUEUE_THREAD is None or not _QUEUE_THREAD.is_alive():
        _QUEUE_THREAD = threading.Thread(target=_queue_worker, name='workbench-task-queue', daemon=True)
        _QUEUE_THREAD.start()
    if _COMMENT_QUEUE_THREAD is None or not _COMMENT_QUEUE_THREAD.is_alive():
        _COMMENT_QUEUE_THREAD = threading.Thread(target=_queue_worker, args=("batch_comments",), name='workbench-comment-queue', daemon=True)
        _COMMENT_QUEUE_THREAD.start()
    if _PLAY_QUEUE_THREAD is None or not _PLAY_QUEUE_THREAD.is_alive():
        _PLAY_QUEUE_THREAD = threading.Thread(target=_queue_worker, args=("fill_plays",), name='workbench-plays-queue', daemon=True)
        _PLAY_QUEUE_THREAD.start()
    if _MEDIA_QUEUE_THREAD is None or not _MEDIA_QUEUE_THREAD.is_alive():
        _MEDIA_QUEUE_THREAD = threading.Thread(target=_queue_worker, args=("batch_media",), name='workbench-media-queue', daemon=True)
        _MEDIA_QUEUE_THREAD.start()
    if _TEXT_QUEUE_THREAD is None or not _TEXT_QUEUE_THREAD.is_alive():
        _TEXT_QUEUE_THREAD = threading.Thread(target=_queue_worker, kwargs={"text_only": True},
                                              name='workbench-text-queue', daemon=True)
        _TEXT_QUEUE_THREAD.start()


def h_write_by_topic(p):
    topic = (p.get("topic") or "").strip()
    tid = _int_param(p, "topic_id", 0, 0, 10**9)
    selected = db.one("SELECT * FROM topics WHERE id=? AND owner_account_id=?",
                      (tid, db.active_owner())) if tid else None
    if selected and (not topic or topic == selected["title"]):
        topic = selected["title"]
    else:
        selected = None
        tid = 0
    if tid == 0 and p.get("expect_topic"):
        return {"task_failed": True, "body": "选题已变更或不属于当前工作区，请重新选择。"}, "rule", "NO_SOURCE"
    if not topic:
        return _text("按选题写文案", "请从选题结果发起写作，或输入一个主题。"), "rule", "EMPTY"
    from . import executor, profiles, scriptreport
    owner = db.active_owner()
    profile_id = _int_param(p, "profile_id", 0, 0, 10**9)
    profile = profiles.get(profile_id) if profile_id else None
    if profile_id and not profile:
        return {"task_failed": True, "body": "运营资料已变更，请重新核对。"}, "rule", "NO_SOURCE"
    if not profile:
        row = db.one("SELECT id FROM profiles WHERE COALESCE(account_id,0)=? "
                     "ORDER BY updated_at DESC,id DESC LIMIT 1", (owner,))
        profile = profiles.get(row["id"]) if row else None
    context = profiles.active_context(profile_id=(profile or {}).get("id", 0))
    if not context and profile:
        answers = profile.get("answers") or {}
        fields = {"position": "who", "audience": "audience", "style": "expression", "goal": "goals", "cta": "cta"}
        context = {key: answers.get(field) for key, field in fields.items() if answers.get(field)}
    source_id = _int_param(p, "reference_post_id", 0, 0, 10**9)
    posts = scriptreport.writing_references(topic, selected, source_id, context)
    if posts is None:
        return {"task_failed": True, "body": "参考作品已变更，请重新选择。"}, "rule", "NO_SOURCE"
    direction = (selected or {}).get("angle") or str(p.get("angle") or "").strip()
    review = p.get("reviewed_sources")
    if review is not None and review != scriptreport.reviewed_sources(topic, direction, (profile or {}).get("id", 0), posts):
        return {"task_failed": True, "body": "选题或参考素材已更新。请核对更新后的资料，再开始写稿。"}, "rule", "SOURCE_CHANGED"
    requirements = str(p.get("requirements") or "").strip()[:1500]
    tone = str(p.get("tone") or "").strip()
    engine_mode = executor.mode()
    model_settings = [db.get_setting(name) for name in {
        "auto": ("codex_model", "codex_extra_args", "llm_model", "llm_base_url"),
        "codex": ("codex_model", "codex_extra_args"), "llm": ("llm_model", "llm_base_url"),
        "local": ()}.get(engine_mode, ())]
    profile_label = (profile or {}).get("name") or context.get("nickname") or "当前工作区"
    profile_version = {"name": profile_label, "updated_at": (profile or {}).get("updated_at", "")}
    effective_context = profiles.creative_context(context=context)
    key = scriptreport.input_fingerprint(topic, direction, requirements, tone, profile_version,
                                         effective_context, posts, engine_mode, model_settings)
    with scriptreport.input_lock(owner, tid, key):
        if not p.get("rewrite"):
            existing = scriptreport.find_cached(tid, key)
            if existing:
                return existing["payload"], existing["engine"], "已读取匹配的成稿"
        _task_stage(p, "正在生成口播、分镜和发布建议", "writing")
        payload, engine, note = analyzers.generate_script(topic, posts, tone, direction=direction,
                                                           requirements=requirements, **({"context": context} if context else {}))
        payload.setdefault("title", topic)
        payload.setdefault("shot_card", "")
        payload["checks"] = (payload["checks"] if isinstance(payload.get("checks"), list) else []) + [
            analyzers.compliance(payload["body"])]
        payload["references"] = [scriptreport.reference_summary(row) for row in posts]
        payload["evidence_notes"] = scriptreport.evidence_annotations(posts, payload.get("evidence_notes"))
        payload.update(view="script", title_label="按选题写文案 · 已入库", topic=topic, topic_id=tid,
                       profile_id=(profile or {}).get("id", 0), reference_post_id=source_id,
                       requirements=requirements, angle=direction, tone=tone)
        # 降级草稿不能覆盖相同输入下可用的模型结果。
        if engine != "local" or engine_mode == "local":
            payload["input_fingerprint"] = key
        payload["report_document"] = scriptreport.build(payload, payload["references"],
                                                        {"engine": engine, "note": note,
                                                         "context": effective_context, "profile": profile_version})
        _task_stage(p, "正在保存创作报告", "saving")
        payload["script_id"], payload["report_id"] = scriptreport.save(payload, engine)
        return payload, engine, note



def _ai_topic_reasons(payload, posts, keyword="", *, custom_need=""):
    """一次调用让模型给所有选题写「受众在意什么 / 为什么适合我」。失败就退回规则文案。"""
    from . import executor
    items = (payload.get("topics") or []) if isinstance(payload, dict) else []
    titles = [str(it.get("title") or "").strip() for it in items if str(it.get("title") or "").strip()]
    if not titles:
        return {}, ""
    sample = "\n".join("- " + (row.get("title") or "")[:40] for row in posts[:40])
    basis = ("优先用下面的本次要求；已有作品仅供参考，样本为空时只说明创作构思。\n本次要求：" + custom_need
             if custom_need else "说明必须有上面的作品标题作为依据。" + ("\n赛道关键词：" + keyword if keyword else ""))
    prompt = (
        "你在帮一个抖音创作者给选题补两句说明。下面是他内容库里的作品标题，以及候选选题。\n\n"
        "作品标题（节选）：\n%s\n\n候选选题：\n%s\n\n"
        "对每个选题输出两句。%s\n不要编造数据或效果。\n"
        '严格输出 JSON：{"items":[{"title":"和候选选题完全一致","audience":"受众在意什么，30 字内",'
        '"why_fit":"为什么适合这个账号，40 字内"}]}'
    ) % (sample[:3000], "\n".join("- " + title for title in titles), basis)
    text, engine, error = executor.text(prompt, json_hint=True)
    if error or not text:
        return {}, ""
    import re as _re
    raw = _re.sub(r"^```(?:json)?|```$", "", str(text).strip(), flags=_re.M).strip()
    data = None
    try:
        data = json.loads(raw)
    except ValueError:
        match = _re.search(r"\{.*\}", raw, _re.S)
        if match:
            try:
                data = json.loads(match.group(0))
            except ValueError:
                data = None
    if not isinstance(data, dict):
        return {}, ""
    out = {}
    for item in data.get("items") or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        out[title] = {"audience": str(item.get("audience") or "").strip()[:120],
                      "why_fit": str(item.get("why_fit") or "").strip()[:160]}
    return out, engine


def _topic_dimensions(item, by_id, refs, keyword, posts):
    """按固定五维给选题打分，并给出受众与适配原因（规则版，可追溯）。"""
    title = str(item.get("title") or "")
    angle = str(item.get("angle") or "")
    refs_rows = [by_id[pid] for pid in refs if pid in by_id]
    ref_texts = [(r.get("title") or "") for r in refs_rows]
    text = (title + " " + angle + " " + " ".join(ref_texts)).casefold()

    anchor = keyword.casefold() if keyword else ""
    hit_pos = 1.0 if (anchor and anchor in text) else (0.6 if refs_rows else 0.2)
    ref_depth = min(1.0, len(refs_rows) / 3.0)
    likes = [r.get("likes") or 0 for r in refs_rows]
    heat = 1.0 if (likes and max(likes) >= 10000) else (0.6 if likes else 0.2)
    has_hook = 1.0 if (item.get("hook") or "").strip() else 0.4
    dims = [
        {"key": "position", "label": "账号定位", "max": 35, "score": round(35 * hit_pos),
         "note": "选题关键词命中账号资料/样本主题" if hit_pos >= 0.6 else "与账号资料的直接关联较弱"},
        {"key": "audience", "label": "受众需求", "max": 25, "score": round(25 * max(0.5, ref_depth)),
         "note": "参考作品 %d 条，可对照观众关注点" % len(refs_rows)},
        {"key": "goal", "label": "运营目标", "max": 20, "score": round(20 * has_hook),
         "note": "有明确开场钩子" if has_hook >= 1 else "开场还需要补"},
        {"key": "material", "label": "材料依据", "max": 10, "score": round(10 * heat),
         "note": "参考作品互动较高，可复用结构" if heat >= 1 else "参考作品互动一般"},
        {"key": "feasible", "label": "可执行性", "max": 10, "score": 8 if posts else 4,
         "note": "本地样本 %d 条可直接开拍" % len(posts)},
    ]
    audience = ("在找「%s」相关内容的人" % keyword) if keyword else "按参考作品推断的受众"
    why = ("可对照 %s 的结构改写" % ref_texts[0][:18]) if ref_texts else "来自本地样本主题聚合"
    return dims, audience, why


def h_find_topic(p):
    aid = _int_param(p, "account", 0, 0, 10**9)
    need = str(p.get("custom_need") or "").strip()
    if need:
        from . import topiclab

        if len(need) > 200:
            return _text("一键生成选题", "请输入 1–200 字的自定义选题要求。", {"task_failed": True}), "rule", "EMPTY"
        count = _int_param(p, "count", 10, 1, 30)
        recommendation = topiclab.recommend(limit=count, account_id=aid, need=need)
        items = [{**item, "hook": item["opening"], "references": item["refs"]}
                 for item in recommendation.get("topics", [])]
        if not items:
            return _text("一键生成选题", recommendation.get("message") or "没有生成选题，请调整输入。",
                         {"task_failed": True}), "rule", "NO_SAMPLE"
        engine = "rule"
        if p.get("with_ai"):
            references = {row["id"]: row for item in items for row in item["references"]}
            reasons, reason_engine = _ai_topic_reasons({"topics": items}, list(references.values()), custom_need=need)
            with db.conn() as connection:
                for item in items:
                    extra = {key: value for key, value in reasons.get(item["title"], {}).items() if value}
                    if extra:
                        item.update(extra)
                        db.connection_execute(connection, "UPDATE topics SET payload=json_patch(payload,?) WHERE id=? AND owner_account_id=?",
                                           (json.dumps(extra, ensure_ascii=False), item["id"], db.active_owner()))
                        engine = reason_engine or engine
        return _cards(items, "已生成 %d 条选题" % len(items)), engine, "已按本次输入生成选题。"
    unique = {}
    for row in sorted(_posts_for(aid), key=lambda post: post["id"], reverse=True):
        unique.setdefault(row.get("url") or row["id"], row)
    posts = list(unique.values())
    keyword = (p.get("keyword") or "").strip()
    if keyword:
        terms = keyword.casefold().split()
        posts = [row for row in posts if all(term in (row.get("title") or "").casefold() for term in terms)]
    else:
        from . import account_preferences, profiles
        context = profiles.active_context()
        related = [row for row in posts if account_preferences.affinity(
            context, (row.get("title") or "") + " " + (row.get("transcript") or "")[:500])]
        if related:
            posts = related
            keyword = next(iter(context.get("search_focus", [])), "")
    if not posts and not keyword:
        msg = "先采集一批作品，再从素材生成选题。也可以填写赛道关键词，生成构思草稿。"
        return _text("一键生成选题", msg, {"task_failed": True}), "rule", "NO_SAMPLE"
    count = _int_param(p, "count", 10, 1, 30)
    payload, engine, note = analyzers.generate_topics(posts, count, keyword)
    ai_extra = {}
    if p.get("with_ai"):
        ai_extra, ai_engine = _ai_topic_reasons(payload, posts, keyword)
        if ai_extra:
            engine = ai_engine or engine
    items = (payload.get("topics") or [])[:count] if isinstance(payload, dict) else []
    by_id = {row["id"]: row for row in posts}
    by_title = {row.get("title"): row["id"] for row in posts}
    used = []
    for it in items:
        if not isinstance(it, dict) or not str(it.get("title") or "").strip():
            continue
        ref_ids = it.get("ref_ids")
        refs = list(dict.fromkeys(int(value) for value in (ref_ids if isinstance(ref_ids, list) else [])
                                  if str(value).isdigit() and int(value) in by_id))[:4]
        evidence = str(it.get("evidence") or "")
        if not refs and evidence in by_title:
            refs = [by_title[evidence]]
        it["references"] = [{"id": pid, "title": by_id[pid]["title"], "url": by_id[pid]["url"]} for pid in refs]
        # 五维打分：和「推荐选题」用同一套权重，避免两套分数对不上。
        # 没有参考素材时仍然保留选题，但分数必须按低置信度封顶。
        dims, audience, why = _topic_dimensions(it, by_id, refs, keyword, posts)
        score = collectors.to_int(it.get("score"))
        if not refs:
            score = min(score, 59)
            if dims:
                dims[0]["note"] += "；无参考素材，按低置信度展示"
        it["score"] = score
        extra = ai_extra.get(it["title"]) or {}
        if extra.get("audience"):
            audience = extra["audience"]
        if extra.get("why_fit"):
            why = extra["why_fit"]
        it["id"] = db.insert("topics", {
            "title": it["title"], "angle": it.get("angle", ""),
            "hook": it.get("hook", ""), "score": collectors.to_int(it.get("score")),
            "source": "选题任务", "status": "pending", "account_id": aid,
            "refs": json.dumps(refs), "payload": json.dumps(
                {"keyword": keyword, "sample": len(posts), "breakdown": dims,
                 "audience": audience, "why_fit": why,
                 "structure": it.get("structure") or []}, ensure_ascii=False),
        })
        used.append(it)
    title = "已生成 %d 条选题" % len(used) if posts else "已生成 %d 条选题构思" % len(used)
    result = _cards(used, title)
    if not used:
        result["task_failed"] = True
    return result, engine, ("基于 %d 条作品。%s" % (len(posts), note) if posts else
                            "关键词构思，当前素材没有匹配样本。")


def h_self_review(p):
    from datetime import datetime, timedelta
    from . import accounts

    days = _int_param(p, "days", 30, 1, 365)
    since = (datetime.now().astimezone().date() - timedelta(days=days - 1)).isoformat()
    owner = int(db.get_setting("self_account_id", "0") or 0)
    profile = _account(owner) or {}
    manual = p.get("review_source") == "手工发布记录" or (not owner and not p.get("review_source"))
    note = ""
    if manual:
        rows = db.query("SELECT * FROM reviews WHERE owner_account_id=? AND substr(publish_date,1,10)>=? "
                        "ORDER BY publish_date DESC LIMIT 500", (owner, since))
        scope = "手工发布记录"
    else:
        if not owner:
            return _text("自己的账号复盘", "请在首页点击「绑定账号」完成抖音绑定，或选择手工发布记录。"), "rule", "NO_SOURCE"
        if p.get("refresh_account"):
            sync = accounts.sync(0, profile.get("homepage", ""), 100)
            note = "账号同步已完成。" if sync.get("ok") else "同步未完成，使用已有样本。"
        rows = db.query(
            "SELECT p.* FROM posts p JOIN batches b ON b.id=p.batch_id "
            "WHERE b.owner_account_id=? AND p.account_id=? AND substr(p.publish_at,1,10)>=? "
            "ORDER BY p.id DESC", (owner, owner, since))
        unique = {}
        for row in rows:
            unique.setdefault(row.get("url") or row["id"], row)
        rows = []
        for row in list(unique.values())[:500]:
            tags = re.findall(r"#([^\s#]+)", row.get("title") or "")
            rows.append({**row, "publish_date": row["publish_at"][:10], "follows": None,
                         "topic_tag": tags[0] if tags else ""})
        scope = (profile.get("nickname") or "我的抖音账号") + " · 已同步作品"
    history = []
    if not manual:
        snapshots = db.query("SELECT at,followers,total_likes,aweme_count FROM account_snapshots "
                             "WHERE account_id=? AND substr(at,1,10)>=? ORDER BY at,id", (owner, since))
        history = list({row["at"][:10]: row for row in snapshots}.values())
    if not rows:
        message = "%s在 %s 以后没有可用于复盘的作品。%s" % (scope, since, note)
        if not history:
            return _text("自己的账号复盘", message, {"task_failed": True}), "rule", "NO_REVIEW_DATA"
        payload = {"view": "review", "scope": scope, "since": since, "count": 0,
                   "summary": message, "account_history": history,
                   "risks": ["当前仅能复盘账号快照，缺少近期发布样本。"]}
        if len(history) > 1:
            payload["account_follower_delta"] = history[-1]["followers"] - history[0]["followers"]
        payload["report_id"] = db.save_report("self_review", owner, "账号快照复盘 · " + scope, payload, "rule")
        return payload, "rule", "已保存账号快照复盘。"
    payload, engine, model_note = analyzers.generate_review(rows, scope=scope, public_metrics=not manual)
    base = analyzers.rule_review(rows)
    payload = payload if isinstance(payload, dict) else {}
    if not manual:
        totals = base["totals"]
        has_plays = any(row.get("plays") for row in rows)
        totals["plays"] = totals["plays"] if has_plays else "未提供"
        totals["follows"] = "未提供"
        for row in base["by_topic"]:
            row["follows"] = "未提供"
            if not has_plays:
                row["avg_plays"] = "未提供"
        payload["risks"] = list(payload.get("risks") or []) + ["账号公开作品数据未提供单条新增粉丝。"]
        if engine in ("rule", "local") or not payload.get("summary"):
            payload["summary"] = "近 %d 天采集范围内有 %d 条作品，累计点赞 %d。" % (days, len(rows), totals["likes"])
    payload.update(view="review", scope=scope, since=since, count=len(rows), trend=base["trend"],
                   by_topic=base["by_topic"], totals=base["totals"],
                   references=[{key: row.get(key) or "" for key in ("title","url","publish_date","likes")}
                               for row in sorted(rows, key=lambda x: x.get("likes") or 0, reverse=True)[:5]])
    payload.setdefault("summary", base["summary"])
    if history:
        payload["account_history"] = history
        if len(history) > 1:
            payload["account_follower_delta"] = history[-1]["followers"] - history[0]["followers"]
    payload["report_id"] = db.save_report("self_review", owner, "账号复盘 · " + scope, payload, engine)
    return payload, engine, " ".join(value for value in (note, model_note) if value)


def h_account_breakdown(p):
    from . import accounts as acc_mod, profiles

    aid = int(p.get("account") or 0)
    source_batch = _int_param(p, "sample_batch_id", 0, 0, 10**9)
    reuse_sample = p.get("reuse_sample_batch") is True
    sample_rows = []
    if reuse_sample:
        sample_rows = db.query(
            "SELECT p.* FROM posts p JOIN batches b ON b.id=p.batch_id "
            "WHERE b.id=? AND b.owner_account_id=? AND b.kind='account_breakdown' "
            "ORDER BY p.publish_at DESC,p.id ASC", (source_batch, db.active_owner()))
        authors = {row["account_id"] for row in sample_rows}
        if len(authors) != 1 or not next(iter(authors)):
            return _text("对标账号拆解", "找不到当前工作区可更新的对标批次。",
                         {"task_failed": True}), "rule", "NO_SAMPLE"
        aid = next(iter(authors))
    target = "" if reuse_sample else (p.get("homepage") or p.get("account_name") or "").strip()
    homepage = acc_mod._homepage(target) or target
    # 老任务保存的是完整档位描述。旧 100 条档在重新采集时按当前上限处理。
    requested = re.search(r"[0-9]+", str(p.get("depth") or ""))
    limit = ACCOUNT_BREAKDOWN_DEFAULT
    if requested:
        count = int(requested[0][:4])
        if len(requested[0]) > 4 or count > ACCOUNT_BREAKDOWN_COUNTS[-1]:
            limit = ACCOUNT_BREAKDOWN_COUNTS[-1]
        elif count in ACCOUNT_BREAKDOWN_COUNTS:
            limit = count
    if reuse_sample:
        limit = len(sample_rows)
    requirements = (p.get("requirements") or "").strip()
    profile_mode = p.get("profile_ref") or "仅使用账号定位"
    context = {} if profile_mode == "不使用运营资料" else profiles.creative_context(
        include_product=profile_mode == "结合产品")
    if profile_mode == "结合产品" and (p.get("product") or "").strip():
        context["product"] = p["product"].strip()[:1000]
    notes, live_engine = [], None
    bid = 0
    collected_ids = None
    if not homepage and not aid and not (p.get("account_name") or "").strip():
        return _text("对标账号拆解", "请填对标账号主页链接（或已入库账号名）。"
                                    "空表单会误把全部样本池当成一个账号来拆。"), "rule", "EMPTY"

    if homepage.startswith("http") and db.get_setting("collector_mode", "cdp") == "cdp":
        # 走账号同步：一次拿回主页资料（粉丝/获赞）+ 作品，再按 account_id 精确取样，
        # 不能再用 SELECT ... ORDER BY id DESC 猜账号，否则会拆错人。
        sr = acc_mod.sync(0, homepage, limit)
        if sr.get("ok"):
            aid = sr["account"]["id"]
            bid = sr.get("batch_id") or 0
            collected_ids = set(sr.get("post_ids") or [])
            live_engine = "cdp"
            notes.append("账号同步：%s · 粉丝 %s · 本次作品 新增 %d / 更新 %d" % (
                sr["account"]["nickname"], sr["account"]["followers_text"],
                sr["posts"]["inserted"], sr["posts"]["updated"]))
        else:
            notes.append("账号同步失败：%s（%s），改用本地已入库样本" % (
                sr.get("error", ""), sr.get("hint", "")))
            existing = acc_mod.by_sec(acc_mod._sec_uid(homepage))
            aid = (existing or {}).get("id") or 0
    elif homepage and not homepage.startswith("http"):
        matches = db.query("SELECT DISTINCT a.id FROM accounts a JOIN posts p ON p.account_id=a.id "
                           "JOIN batches b ON b.id=p.batch_id WHERE b.owner_account_id=? "
                           "AND (a.nickname=? OR a.unique_id=? OR a.sec_uid=? OR a.uid=?) LIMIT 2",
                           (db.active_owner(), homepage, homepage, homepage, homepage))
        if len(matches) == 1:
            aid = matches[0]["id"]
            notes.append("按账号名匹配到已入库账号 #%d" % aid)
        elif matches:
            return _text("对标账号拆解", "有多个已入库账号同名，请填写抖音号或主页链接。"), "rule", "AMBIGUOUS_ACCOUNT"
        else:
            notes.append("账号名未匹配到已入库账号")

    if not aid:
        return _text("对标账号拆解", "无法确认目标账号，未使用其他账号的样本。\n" + "；".join(notes)), "rule", "NO_SAMPLE"

    # 同一作品可能出现在多个历史批次；报告按作品链接去重，优先当前账号批次。
    candidates = sorted((row for row in (sample_rows if reuse_sample else _posts_for(aid))
                         if not source_batch or row["batch_id"] == source_batch), key=lambda x: (
        x.get('batch_id') == bid if bid else False,
        bool(x.get('transcript') and x.get('transcript_source')),
        x.get('id') or 0), reverse=True)
    unique = {}
    for item in candidates:
        if collected_ids is not None and item["id"] not in collected_ids:
            continue
        if p.get("videos_only") and item.get("content_type") == "image":
            continue
        unique.setdefault(item.get('url') or ('post:%s' % item.get('id')), item)
    posts = sorted(unique.values(), key=lambda x: x.get('publish_at') or '', reverse=True)[:limit]
    acc = _account(aid)
    if not posts:
        return _text("对标账号拆解", "样本池为空。先运行「多条提取」或「账号作品」导入作品数据。"), "rule", "NO_SAMPLE"
    if reuse_sample:
        bid = source_batch
        notes.append("使用当前批次已保存的 %d 条作品，报告保存在原批次。" % len(posts))
    else:
        # 报告、作品列表和导出共用本次样本批次，避免继承账号历史批次的作品。
        with db.conn() as connection:
            owner = db.active_owner()
            bid = db.connection_insert(connection,
                "INSERT INTO batches(name,source,source_url,note,kind,owner_account_id,created_at) VALUES(?,?,?,?,?,?,?)",
                ("对标拆解 · " + (acc or {}).get("nickname", "账号"), "account_breakdown", (acc or {}).get("homepage", ""),
                 "本次拆解样本 %d 条" % len(posts), "account_breakdown", owner, db.now()))
            snapshots = []
            for item in posts:
                row = {key: value for key, value in item.items() if key != "id"}
                row["batch_id"] = bid
                snapshots.append({**row, "id": db.insert("posts", row, connection=connection)})
            posts = snapshots
    if p.get("refresh_plays"):
        _task_stage(p, "正在补取本次样本的播放量")
        _, _, play_note = h_fill_plays({"batch_id": bid})
        refreshed = {row["id"]: row for row in db.query("SELECT * FROM posts WHERE batch_id=?", (bid,))}
        posts = [refreshed[row["id"]] for row in posts]
        notes.append(play_note if play_note != "COLLECT_FAILED" else "本次样本未补到播放量，请检查数据源。")
    videos = [item for item in posts if item.get("content_type") != "image"][:ACCOUNT_BREAKDOWN_COUNTS[-1]]
    if p.get('download'):
        from . import media
        _task_stage(p, "正在保存样本视频和图文")
        downloaded = media.download_works([*videos, *(post for post in posts if post.get("content_type") == "image")][:ACCOUNT_BREAKDOWN_COUNTS[-1]])
        notes.append('媒体保存：%d/%d；%s' % (downloaded['ok'], downloaded['total'], '；'.join(downloaded.get('errors', [])[:2])))
    if p.get('transcribe'):
        from . import media
        targets = [item for item in videos
                   if not (_copy_saved_transcript(item) and item.get("transcript_source"))]
        workers = _int_param(p, "concurrency", 10, 1, 10)
        _task_stage(p, "正在转写 %d 条样本口播" % len(targets))
        success, errors = 0, []
        options = {"save_video": bool(p.get("download")), "require_transcript_source": True,
                   "wait_for_collector": limit == 20, "refresh_media_address": True}
        results = media.transcription_map(lambda post: _copy_post_transcript(post, options), targets,
                                          1 if limit == 20 else workers)
        for post, (text, source, err) in zip(targets, results):
            if text:
                post['transcript'], post['transcript_source'] = text, source
                success += 1
            else:
                errors.append(str(err or '转写失败'))
        notes.append('口播转写新增 %d 条%s' % (success, '；错误：' + '；'.join(errors[:2]) if errors else ''))
    if p.get('update_comments'):
        import time
        from . import browser, dataxapi
        _task_stage(p, "正在更新评论证据")
        use_gateway = any(dataxapi.enabled(provider) for provider in ("dataxapi", "okdata"))
        targets = [post for post in posts if post.get('url')][:50]
        complete, added, blocked = 0, 0, ''
        for post in targets:
            if use_gateway:
                work = douyin_links.first(post['url'])
                if not work or not work.item_id:
                    continue
                provider = dataxapi.media_provider()
                for name in (provider, "okdata" if provider == "dataxapi" else "dataxapi"):
                    if not dataxapi.enabled(name):
                        continue
                    rows, _, issue = dataxapi.comments(work.item_id, limit=20, cursor="", provider=name)
                    if not issue:
                        added += collectors.import_comments(rows, post['url'])
                        complete += 1
                        break
                    blocked = issue
                continue
            try:
                gap = max(0, int(db.get_setting('cdp_min_gap', '20') or 20))
            except ValueError:
                gap = 20
            wait = max(0, gap - (time.time() - browser._LAST_COLLECT['at']))
            if wait:
                time.sleep(wait + 0.1)
            r = browser.collect(mode='video_comments', url=post['url'], limit=20, timeout=45)
            if not r.get('ok') or r.get('captcha_required') or r.get('login_required') or r.get('risk_response'):
                blocked = r.get('error') or 'COLLECT_BLOCKED'
                break
            complete += 1
            added += int((r.get('ingest') or {}).get('inserted_comments') or 0)
        notes.append('评论更新：完成 %d/%d 个作品，新增 %d 条%s' %
                     (complete, len(targets), added, '；遇到 %s，保留已采集结果' % blocked if blocked else ''))
    if p.get('with_comments') or p.get('update_comments'):
        comment_total = 0
        for post in posts[:50]:
            post['_comment_samples'] = collectors.comment_evidence_samples(post.get('url'))
            comment_total += len(post['_comment_samples'])
        notes.append('使用本地已保存评论样本 %d 条；评论不能代表全部观众' % comment_total)
        if not comment_total:
            notes.append('未找到评论样本，请先在作品详情采集评论')
    unverified = sum(1 for x in posts if x.get('transcript') and not x.get('transcript_source'))
    corrupt = sum(1 for x in posts if '\ufffd' in (x.get('transcript') or ''))
    for post in posts:
        if post.get('transcript') and (not post.get('transcript_source') or '\ufffd' in post['transcript']):
            post['transcript'] = ''
        elif post.get('transcript'):
            post['transcript'] = chinese_text.simplify(post['transcript'])
    if unverified:
        notes.append('%d 条旧文本来源未记录，未作为口播参与分析' % unverified)
    if corrupt:
        notes.append('%d 条转写存在编码损坏，未作为口播参与分析，请重新转写' % corrupt)
    if not any(x.get('transcript') for x in posts):
        notes.append('未取得口播转写，不能分析音频内容')
    elif any(str(x.get('transcript_source') or '').startswith('asr_local_whisper_') for x in posts):
        notes.append('本地 Whisper 为机器转写，可能漏字或误识别，引用原话前需对照原视频校对')
    frames, frame_notes = [], []
    import tempfile
    frame_dir = tempfile.TemporaryDirectory(prefix='workbench-account-frames-')
    try:
        if p.get('with_frames'):
            from . import media
            import os
            for post in sorted(posts, key=lambda x: int(x.get('likes') or 0), reverse=True)[:3]:
                downloaded = media.download_post(post['id'])
                if not downloaded.get('ok'):
                    frame_notes.append('作品 %s 下载失败：%s' % (post['id'], downloaded.get('error', '未知错误')))
                    continue
                dest = os.path.join(frame_dir.name, 'post_%s.jpg' % post['id'])
                try:
                    proc = storyboard._run([db.get_setting('ffmpeg_bin', 'ffmpeg'), '-v', 'error', '-ss', '1',
                                             '-i', downloaded['path'], '-frames:v', '1', '-y', dest], 60)
                    if proc.returncode == 0 and os.path.isfile(dest) and os.path.getsize(dest) > 0:
                        frames.append({'post_id': post['id'], 'path': dest})
                    else:
                        frame_notes.append('作品 %s 未能提取代表帧' % post['id'])
                except (OSError, __import__('subprocess').TimeoutExpired):
                    frame_notes.append('作品 %s 抽帧失败' % post['id'])
            notes.append('画面样本：已提取 %d 张代表帧，每条作品仅代表一个时刻' % len(frames))
            notes.extend(frame_notes)
        _task_stage(p, "正在生成对标报告和可录制口播")
        profile_snapshot = {"mode": profile_mode, "context": context, "requirements": requirements}
        options = {}
        if reuse_sample or len(posts) >= 40:
            from . import account_report
            options["saved_breakdowns"] = account_report.reusable_breakdowns(bid, aid, posts, profile_snapshot)
        payload, engine, note = analyzers.analyze_account(posts, acc, frames=frames, context=context,
                                                          requirements=requirements, **options)
        reused = [item for item in (payload.get("work_breakdowns") or []) if item.get("source_report_id")] if isinstance(payload, dict) else []
        if reused:
            sources = "、".join("#%d" % rid for rid in sorted({item["source_report_id"] for item in reused}))
            notes.append("复用 %d 条已核对的逐条拆解，来源报告 %s。" % (len(reused), sources))
        if frames and engine not in ('codex', 'llm'):
            notes.append('视觉模型未成功调用，报告未分析这些画面')
    finally:
        frame_dir.cleanup()
    if isinstance(payload, dict):
        from . import account_report
        payload["view"] = "report"
        payload["batch_id"] = bid
        payload["batch_count"] = len(posts)
        payload["title"] = "对标拆解 · " + (acc["nickname"] if acc else "全部样本池")
        payload.setdefault("warnings", [])
        payload["warnings"] = list(payload["warnings"]) + notes
        payload["profile_snapshot"] = profile_snapshot
        payload["execution"] = {"engine": engine, "created_at": db.now()}
        payload["reusable_actions"] = account_report.complete_actions(payload.get("reusable_actions"))
        payload["report_document"] = account_report.build(payload, posts, notes, acc)
    rid = db.save_report("account_batch" if bid else "account", bid or aid,
                         "对标拆解 · " + (acc["nickname"] if acc else "全部样本池"),
                         payload, engine)
    if isinstance(payload, dict):
        payload["report_id"] = rid
    combined = "；".join([x for x in [note] + notes if x])
    return payload, engine, combined


def _copy_douyin_url(value):
    link = douyin_links.resolve_share(douyin_links.first(value))
    return link.url if link else ""


def _copy_comment_samples(url):
    return collectors.comment_evidence_samples(url)


def _copy_comments(p, row):
    from . import media

    refresh = None
    url = (row or {}).get("url")
    if p.get("refresh_comments") is True and p.get("with_comments"):
        link = douyin_links.first(url)
        if link and link.item_id and link.kind != "media" and db.get_setting("collector_mode", "cdp") != "off":
            _task_stage(p, "正在更新作品评论样本")
            result = media.sample_comments(url, limit=20, refresh=True)
            refresh = {"status": "updated" if result.get("refreshed") else "saved",
                       "checked_at": db.now()}
        else:
            refresh = {"status": "unavailable", "checked_at": db.now()}
    return (_copy_comment_samples(url) if p.get("with_comments") else []), refresh


def _copy_comment_evidence(payload, samples, refresh=None, *, local=False):
    if not isinstance(payload, dict):
        return
    refs = payload.pop("comment_refs", [])
    allowed = {row["id"] for row in samples}
    cited = list(dict.fromkeys(ref for ref in refs if type(ref) is int and ref in allowed)) if isinstance(refs, list) else []
    evidence = {"samples": samples, "cited_ids": cited, "refresh": refresh}
    feedback = copyreport.comment_feedback(payload, evidence)
    if local and not feedback:
        feedback = copyreport.local_comment_feedback(samples)
    evidence["cited_ids"] = list(dict.fromkeys([*cited, *(i for group in feedback for i in group["comment_ids"])]))
    evidence["feedback"] = feedback
    payload["comment_evidence"] = evidence


def _copy_transcript(path):
    text = storyboard.video_subtitles(path)
    if text:
        return text, "video_subtitles", ""
    text, _, error = storyboard.transcribe_details(path, prefer_local=True)
    return text, storyboard.asr_source(prefer_local=True), error


def _copy_saved_transcript(row):
    saved = (row.get("transcript") or "").strip()
    if saved and saved.casefold() != (row.get("title") or "").strip().casefold() and "�" not in saved:
        return saved
    return ""


def _copy_post_transcript(row, params):
    from tempfile import TemporaryDirectory
    from . import media

    saved = _copy_saved_transcript(row)
    if saved and (not params.get("require_transcript_source") or row.get("transcript_source")):
        return chinese_text.simplify(saved), row.get("transcript_source") or "saved_transcript", ""
    if row.get("content_type") == "image":
        return "", "", "这条作品是图文，请粘贴需要处理的原文。"
    _task_stage(params, "读取来源视频并补提口播")
    with TemporaryDirectory(prefix="lct-copy-") as temporary_dir:
        directory = None if params.get("save_video") is True else temporary_dir
        result = media.download_post(row["id"], temporary_dir=directory)
        if not result.get("ok") and params.get("refresh_media_address"):
            result = media.download_post(row["id"], temporary_dir=directory, refresh_gateway=True)
        path = result.get("path")
        if not path and douyin_links.first(row.get("url", "")):
            fetch_options = {"wait_for_collector": True} if params.get("wait_for_collector") else {}
            path, _, error = media.fetch_video_for_url(row["url"], temporary_dir=directory, **fetch_options)
        else:
            error = result.get("error")
        if not path:
            return "", "", error or "无法读取来源视频，请粘贴口播或上传视频。"
        text, source, error = _copy_transcript(path)
        if text and "\ufffd" in text:
            return "", "", "转写结果含乱码，请重新转写。"
        if not text:
            message = "当前没有可用的语音转写引擎。" if error == "ASR_LOCAL_UNAVAILABLE" else "未提取到口播，请检查视频是否有人声。"
            if (error or "").startswith("ASR_ALIYUN_"):
                message = "阿里云转写失败（%s），可重试或粘贴原文。" % error
            return "", "", message
        db.execute("UPDATE posts SET transcript=?,transcript_source=?,"
                   "video_path=CASE WHEN ? THEN ? ELSE video_path END WHERE id=? AND COALESCE(transcript,'')=?",
                   (text, source, directory is None, path, row["id"], row.get("transcript") or ""))
    return text, source, ""


def _copy_model_options(params, samples, context, row):
    options = {"comments": samples, "context": context, "metrics": _copy_report_source(row, "").get("metrics")}
    if params.get("profile_mode") in ("none", "position", "product"):
        options["profile_mode"] = params["profile_mode"]
    return options


def _copy_report_source(row, source):
    if not row:
        return {"type": source}
    return {"type": source, "post_id": row["id"], "title": row.get("title", ""),
            "url": row.get("url", ""), "author": row.get("author", ""),
            "metrics": {key: row.get(key) for key in ("plays", "likes", "comments", "collects", "shares", "duration")}}


def _copy_cached(kind, pid, fingerprint, p):
    if not pid or p.get("reuse_existing") is not True or p.get("refresh_comments") is True:
        return None
    report = copyreport.saved_version(kind, pid, fingerprint)
    if report:
        return {**report["payload"], "report_id": report["id"]}, report["engine"], "已复用相同输入的报告"
    return None


def _save_copy_report(kind, pid, title, payload, engine, note, fingerprint, p):
    from . import executor, scriptreport

    with scriptreport.input_lock(db.active_owner(), pid, fingerprint):
        cached = _copy_cached(kind, pid, fingerprint, p)
        if cached:
            return cached
        if engine != "local" or executor.mode() == "local":
            payload["copy_fingerprint"] = fingerprint
        payload["execution"] = {"engine": engine, "saved_at": db.now(), "note": note or ""}
        payload["report_id"] = db.save_report(kind, pid, title, payload, engine)
    return payload, engine, note


def h_copy_analysis(p):
    from . import media, workspace_home

    def fail(message, code):
        return _text("文案分析", message, {"task_failed": True}), "rule", code

    owner = int(p.get("_queued_account_id", db.active_owner()))
    pid = _int_param(p, "post_id", 0, 0, 10**9)
    mode = p.get("source_mode") or "text"
    text = str(p.get("text") or "").strip() if mode == "text" else ""
    url = _copy_douyin_url(str(p.get("url") or "")) if mode == "link" else ""
    source = "manual"
    title = ""
    row = None
    if pid:
        rows = workspace_home.workspace_rows(owner, pid)
        if not rows:
            return fail("当前工作区找不到来源作品。", "NO_SOURCE_POST")
        row = rows[0]
    elif url:
        lookup = douyin_links.lookup_urls(douyin_links.first(url))
        match = db.one("SELECT p.id FROM posts p JOIN batches b ON p.batch_id=b.id "
                       "WHERE p.url IN (?,?) AND b.owner_account_id=? ORDER BY p.url=? DESC,p.id DESC LIMIT 1",
                       (*lookup, owner, url))
        rows = workspace_home.workspace_rows(owner, match["id"]) if match else []
        row = rows[0] if rows else None
        pid = row["id"] if row else 0

    if row:
        title = row.get("title") or ""
        url = _copy_douyin_url(row.get("url") or "") or url
        if not text:
            text, source, error = _copy_post_transcript(row, p)
            if not text:
                return fail(error, "TRANSCRIPT_UNAVAILABLE")
            if p.get("transcript_only") is True:
                return _text("口播已保存", text, {"post_id": pid}), "local", ""

    if not text and (mode in {"video", "link", "upload"} or pid):
        path = ""
        if mode == "upload":
            path = media.copy_upload_path(owner, p.get("upload_id"))
            title = str(p.get("upload_name") or "上传视频")[:150]
            if not path or not os.path.isfile(path):
                return fail("视频上传已失效，请重新上传。", "NO_LOCAL_VIDEO")
        else:
            _task_stage(p, "读取来源视频")
            downloaded = media.download_post(pid) if row else {}
            path = downloaded.get("path") or ""
            if not path and url:
                path, detail, error = media.fetch_video_for_url(url)
                title = title or detail.get("标题") or ""
                url = detail.get("链接") or url
                if not path:
                    return fail(error or "暂时无法读取视频，可改用上传原视频。", "VIDEO_FETCH_FAILED")
            if not path:
                return fail("未能读取来源视频。请上传原视频，或检查抖音链接。", "VIDEO_FETCH_FAILED")
        _task_stage(p, "提取视频字幕与口播" + (" · " + title[:70] if title else ""))
        text = storyboard.video_subtitles(path)
        source = "video_subtitles"
        if not text:
            text, _, error = storyboard.transcribe_details(path, prefer_local=True)
            if not text:
                message = "未能识别视频口播，请确认视频含有清晰人声。"
                if error == "ASR_LOCAL_UNAVAILABLE":
                    message = "当前没有可用的语音转写引擎。请在连接设置中配置转写后重试。"
                return fail(message, "TRANSCRIPT_UNAVAILABLE")
            source = storyboard.asr_source(prefer_local=True)
        if pid:
            db.execute("UPDATE posts SET transcript=?,transcript_source=? WHERE id=? AND "
                       "COALESCE(transcript,'')=?", (text, source, pid, row.get("transcript") or ""))

    if not text:
        return fail("请粘贴待分析文案、上传视频或输入抖音作品链接。", "EMPTY")
    samples, refresh = _copy_comments(p, row)
    context = copyreport.profile_context(p.get("profile_mode"))
    instruction = str(p.get("instruction") or "")[:1000]
    fingerprint = copyreport.cache_key("copy_analysis", text, instruction, context, samples,
                                       [_copy_report_source(row, source), bool(p.get("with_comments"))])
    cached = _copy_cached("copy_analysis", pid, fingerprint, p)
    if cached:
        return cached
    _task_stage(p, "分析文案结构并保存结果")
    payload, engine, note = analyzers.rewrite_text(text, instruction, "analyze",
                                                  **_copy_model_options(p, samples, context, row))
    if p.get("_automatic_post_analysis") and (not isinstance(payload, dict) or not (
            payload.get("hook") or payload.get("structure") or payload.get("reusable"))):
        payload, engine = analyzers._rule_analyze(text), "local"
    if not isinstance(payload, dict):
        return fail("模型未返回可用的原文分析，请重试。", "INVALID_ANALYSIS")
    if p.get("with_comments"):
        _copy_comment_evidence(payload, samples, refresh, local=engine in ("rule", "local"))
    payload.update(view="copy_analysis", title="文案结构分析", transcript=text, instruction=instruction,
                   profile_context=context, analysis_points=copyreport.analysis_points(payload),
                   source={**_copy_report_source(row, source), "post_id": pid, "title": title, "url": url})
    if p.get("_automatic_post_analysis"):
        payload["automatic"] = True
    return _save_copy_report("copy_analysis", pid, "文案分析" + (" · " + title[:70] if title else ""),
                             payload, engine, note, fingerprint, p)


def h_copy_rewrite(p):
    shot_id = _int_param(p, "shot_id", 0, 0, 10**9)
    shot = None
    if shot_id:
        owner = int(db.get_setting("self_account_id", "0") or 0)
        shot = db.one("SELECT s.*, b.id batch_id FROM shots s JOIN videos v ON v.id=s.video_id "
                      "JOIN batches b ON b.id=v.batch_id WHERE s.id=? AND b.owner_account_id=?",
                      (shot_id, owner))
        if not shot:
            return _text("文案改写", "当前工作区没有此镜头。"), "rule", "NO_SOURCE"
    text = str(p.get("text") or "")
    source = "manual"
    pid = _int_param(p, "post_id", 0, 0, 10**9)
    row = None
    if pid:
        from . import workspace_home
        rows = workspace_home.workspace_rows(db.active_owner(), pid)
        if not rows:
            return _text("文案改写", "当前工作区没有此作品。"), "rule", "NO_SOURCE"
        row = rows[0]
        if not text.strip():
            text, source, error = _copy_post_transcript(row, p)
            if not text:
                return _text("文案改写", error, {"task_failed": True}), "rule", "TRANSCRIPT_UNAVAILABLE"
    if not text.strip():
        return _text("文案改写", "请粘贴原文案。"), "rule", "EMPTY"
    samples, refresh = _copy_comments(p, row)
    context = copyreport.profile_context(p.get("profile_mode") or "none")
    instruction = str(p.get("instruction") or "")[:1000]
    options = _copy_model_options(p, samples, context, row)
    basis = copyreport.prior_analysis(pid, text, context)
    fingerprint = copyreport.cache_key("copy_rewrite", text, instruction, context, samples,
                                       [_copy_report_source(row, source), bool(p.get("with_comments")),
                                        (basis or {}).get("report_id"), "source_preserving_v2"])
    if cached := _copy_cached("copy_rewrite", pid, fingerprint, p):
        return cached
    if not basis:
        _task_stage(p, "正在拆解原文，准备改写依据")
        basis_payload, basis_engine, _ = analyzers.rewrite_text(text, "", "analyze", **options)
        if not isinstance(basis_payload, dict) or not (
                basis_payload.get("hook") or basis_payload.get("structure") or basis_payload.get("reusable")):
            basis_payload, basis_engine = analyzers._rule_analyze(text), "local"
        basis = {"engine": basis_engine, "points": copyreport.analysis_points(basis_payload)}
    _task_stage(p, "正在改写口播并保存版本")
    payload, engine, note = analyzers.rewrite_text(text, instruction, "rewrite", analysis_basis=basis, **options)
    if p.get("_automatic_post_analysis") and (not isinstance(payload, dict)
            or not (payload.get("body") or payload.get("variants"))):
        payload, engine = analyzers.rule_rewrite(text, p.get("instruction", "")), "local"
    if not isinstance(payload, dict):
        return _text("文案改写", "未生成可用口播，请重试。", {"task_failed": True}), engine, "EMPTY"
    if p.get("with_comments"):
        _copy_comment_evidence(payload, samples, refresh, local=engine in ("rule", "local"))
    if isinstance(payload, dict):
        variants = copyreport.variants(payload)
        if len(variants) != 3:
            message = "本次只生成 %d 份有效改写稿。需要三份不同的稿件，请重试。" % len(variants)
            return _text("文案改写", message, {"task_failed": True}), engine, message
        payload["variants"] = variants
        payload["body"] = variants[0]["body"]
        payload["transcript"] = text
        payload["instruction"] = instruction
        payload["rewrite_mode"] = "preserve_source" if not any(word in instruction for word in ("仿写", "换主题", "改成我的业务")) else "adapt_topic"
        payload["analysis_basis"] = basis
        payload["profile_context"] = context
        payload["source"] = _copy_report_source(row, source)
        checks = payload.get("checks")
        payload["checks"] = (checks if isinstance(checks, list) else []) + [
            item["title"] + " · 本地合规自检：" + json.dumps(analyzers.compliance(item["body"]), ensure_ascii=False)
            for item in variants]
        payload["view"] = "script"
        payload["title_label"] = "文案改写结果"
        payload.setdefault("title", "改写稿")
        payload.setdefault("titles", [])
        payload.setdefault("shot_card", "")
        if p.get("_automatic_post_analysis"):
            payload["automatic"] = True
    if shot and isinstance(payload, dict):
        payload["batch_id"] = shot["batch_id"]
        db.save_report("shot_rewrite", shot_id, "镜头 %d · 改写文案" % shot["idx"], payload, engine)
    else:
        return _save_copy_report("copy_rewrite", pid, "文案改写", payload, engine, note, fingerprint, p)
    return payload, engine, note


def h_copy_batch(p):
    from . import media, workspace_home

    handlers = {"copy_analysis": h_copy_analysis, "copy_rewrite": h_copy_rewrite}
    method = p.get("method")
    ids = p.get("post_ids")
    if not isinstance(method, str) or method not in handlers or not isinstance(ids, list) or not 1 <= len(ids) <= 20:
        return _text("批量文案处理", "请选择 1–20 条作品。", {"task_failed": True}), "rule", "EMPTY"
    if any(type(pid) is not int or pid <= 0 for pid in ids):
        return _text("批量文案处理", "作品列表无效。", {"task_failed": True}), "rule", "NO_SOURCE"
    owner = db.active_owner()
    selected = [workspace_home.workspace_rows(owner, pid) for pid in dict.fromkeys(ids)]
    if any(not rows for rows in selected):
        return _text("批量文案处理", "有作品不存在或不属于当前工作区，请重新选择。",
                     {"task_failed": True}), "rule", "NO_SOURCE_POST"
    works = [rows[0] for rows in selected]
    batch_params = {key: p.get(key) for key in (
        "save_video", "with_comments", "refresh_comments", "profile_mode", "instruction", "reuse_existing")}
    missing = [row for row in works if not _copy_saved_transcript(row)]
    if missing:
        _task_stage(p, "正在为 %d 条作品补提口播" % len(missing))
    workers = _int_param(p, "transcribe_workers", 10, 1, 10)
    transcripts = media.transcription_map(lambda row: _copy_post_transcript(row, batch_params), missing, workers)
    failures = {row["id"]: problem or "未提取到口播" for row, (body, _, problem) in zip(missing, transcripts) if not body}
    results, failed_ids = [], []
    for index, row in enumerate(works, 1):
        _task_stage(p, "正在处理作品 %d/%d" % (index, len(works)))
        pid = row["id"]
        if pid in failures:
            results.append({"作品": row["title"], "结果": failures[pid], "报告 ID": ""})
            failed_ids.append(pid)
            continue
        try:
            data, _, note = handlers[method]({**batch_params, "post_id": pid})
        except Exception as exc:
            logging.getLogger(__name__).warning("批量文案处理失败，作品 ID %s，错误类型 %s", pid, type(exc).__name__)
            data, note = {}, "处理这条作品时出错，请重试。"
        success = bool(data.get("report_id"))
        if not success:
            failed_ids.append(pid)
        results.append({"作品": row["title"], "结果": (note or "已保存") if success else (data.get("body") or note),
                        "报告 ID": data.get("report_id", "")})
    label = "文案分析" if method == "copy_analysis" else "文案改写"
    note = "%s完成 %d/%d 条" % (label, len(works) - len(failed_ids), len(works))
    data = _table(["作品", "结果", "报告 ID"], results, note)
    data["work_ids"] = [row["id"] for row in works]
    data["failed_work_ids"] = failed_ids
    data["task_failed"] = bool(failed_ids)
    return data, "batch", note


# 榜单类任务：支持填自己的关键词（不填就走平台热榜）
_CUSTOM_KEYWORD_TASKS = ('today_hot', 'topic_rank', 'trend_rank', 'video_hot',
                         'low_fan', 'high_like_rate', 'high_follow_rate', 'rising_hot',
                         'music_rank')
for _spec in SPECS:
    if _spec["group"] == G_HOT:
        for field in _spec["fields"]:
            if field["key"] == "limit":
                field.update(min=20, max=50, label=field["label"] + "（20–50）")
    if _spec["key"] in _CUSTOM_KEYWORD_TASKS:
        if not any(field["key"] == "keywords" for field in _spec["fields"]):
            _spec["fields"].insert(0, F("keywords", "自定义关键词（选填，逗号分隔，最多 5 个）",
                                        "text", default="",
                                        placeholder="例如：AI工具,通勤穿搭。留空则使用平台热榜"))


HOT_KEYS = {
    "low_fan": "low_fan", "today_hot": "general", "video_hot": "general",
    "topic_rank": "trend", "rising_hot": "rising", "high_like_rate": "likes",
    "high_follow_rate": "general", "trend_rank": "trend",
}


_HOT_BUNDLE = {"at": 0.0, "data": None}
_HOT_TTL = 180


def _low_fan_baseline(item, recent, minimum_samples=5):
    """排除候选本身，按作者近期作品的点赞中位数判断相对表现。"""
    import statistics
    target = item.get('链接') or ''
    seen, values = set(), []
    for row in recent:
        url = row.get('链接') or ''
        if not url or url == target or url in seen:
            continue
        seen.add(url)
        value = row.get('点赞数')
        if isinstance(value, (int, float)) and value >= 0:
            values.append(value)
    if len(values) < minimum_samples:
        return {'samples': len(values), 'median': None, 'ratio': None, 'qualified': False}
    median = statistics.median(values)
    current = int(item.get('点赞数') or 0)
    ratio = current / median if median > 0 else None
    return {'samples': len(values), 'median': median, 'ratio': ratio,
            'qualified': ratio is not None and ratio >= 3 and current >= 1000}


def _live_hot_bundle(limit=50, with_details=True, need_videos=False):
    """一次抓齐：热搜词 + 热榜视频，再补齐前 12 条视频的作者粉丝/BGM。"""
    import time
    from . import browser
    data = _HOT_BUNDLE["data"] if _HOT_BUNDLE["data"] and time.time() - _HOT_BUNDLE["at"] < _HOT_TTL else None
    if data is None:
        from . import hot_public
        words, _ = hot_public.fetch()
        data = {"words": words, "rows": [], "at": db.now(), "words_source": "抖音公开热搜接口" if words else "",
                "video_loaded": False, "details_loaded": False}
        _HOT_BUNDLE.update({"at": time.time(), "data": data})
    if (need_videos and not data['video_loaded']) or not data['words']:
        r = browser.collect(mode="hot_search", limit=max(int(limit or 20), 50),
                            timeout=50, do_ingest=False)
        if not data['words'] and r.get('hot'):
            data['words'] = r['hot']
            data['words_source'] = '抖音网页热搜'
            data['at'] = db.now()
        if need_videos:
            data['rows'] = r.get('raw_rows') or []
            data['video_loaded'] = bool(data['rows'])
            data['video_at'] = db.now()
    if not data['words'] and not data['rows']:
        return None
    rows = data['rows']
    details = browser.hot_details([x.get("链接") for x in rows[:12]]) if with_details and not data['details_loaded'] and rows else {}
    for x in rows:
        d = details.get(x.get("链接")) or {}
        x["_followers"] = int(d.get("followers") or x.get("_followers") or x.get("粉丝数") or 0)
        x["作者sec_uid"] = d.get("sec_uid") or x.get("作者sec_uid") or ''
        x["_play"] = int(d.get("play") or x.get("_play") or x.get("播放量") or 0)
        x["_music"] = (d.get("music") or x.get("_music") or "").strip()
        x["_music_author"] = (d.get("music_author") or x.get("_music_author") or "").strip()
        if d.get("nickname"):
            x["博主"] = d["nickname"]
    if with_details and rows:
        data['details_loaded'] = True
        data['details_covered'] = len(details)
        data['details_attempted'] = min(12, len(rows))
    return data


WORD_BOARD_KEYS = ('today_hot', 'topic_rank', 'trend_rank', 'rising_hot')

BOARD_LABEL = {
    'low_fan': '低粉爆款', 'today_hot': '今日热搜', 'video_hot': '视频热榜',
    'topic_rank': '话题榜', 'rising_hot': '上升热点', 'high_like_rate': '高点赞率',
    'high_follow_rate': '高涨粉率', 'music_rank': '音乐榜', 'trend_rank': '趋势榜',
}

# 批次名和功能名一一对应：内容库卡片上看到的名字就是用户点的功能。
BOARD_BATCH_NAME = {
    'today_hot': '抖音实时热搜关联视频',
    'topic_rank': '热搜词 · 话题参考关联视频',
    'trend_rank': '热搜词 · 按当前热度排序关联视频',
    'rising_hot': '上升热点关联视频',
    'video_hot': '视频热榜作品',
    'low_fan': '低粉相对高表现作品',
    'high_like_rate': '高点赞率作品',
    'high_follow_rate': '高涨粉率作品',
    'music_rank': '音乐榜关联视频',
}


def _int_param(p, key, default, low, high):
    raw = (p or {}).get(key)
    if raw in (None, ''):
        raw = default
    try:
        value = int(float(raw))
    except (TypeError, ValueError):
        value = int(default)
    return max(int(low), min(value, int(high)))


def _provider_trends(board, limit=50):
    from datetime import datetime, timedelta, timezone
    from . import dataxapi

    errors = []
    for provider, label in (("dataxapi", "DataXAPI"), ("okdata", "OKData")):
        if dataxapi.enabled(provider):
            rows, at, error = dataxapi.trends(board, limit, provider=provider)
            if rows:
                if at:
                    try:
                        at = datetime.fromisoformat(at).astimezone(timezone(timedelta(hours=8))).strftime("%Y 年 %m 月 %d 日 %H:%M")
                    except ValueError:
                        pass
                return rows, label, at, error
            if error:
                errors.append(label + "：" + error)
    return [], "", "", "；".join(errors)


def _hot_words():
    """优先用配置的中转站，必要时再读取公开接口和浏览器热点页。"""
    from . import hot_public, tikhub_search
    words, label, captured_at, error = _provider_trends("hot_search")
    if words or error:
        return words, label + ' 热搜榜 · ' + captured_at if words else "", error
    if tikhub_search.enabled():
        words, backup_error = tikhub_search.hot_words()
        if words:
            return words, 'TikHub 抖音热搜', ''
        return [], '', tikhub_search.failure_text(backup_error)
    words, err = hot_public.fetch()
    if words:
        return words, '抖音公开热搜接口', ''
    bundle = _live_hot_bundle(with_details=False)
    if bundle and bundle.get('words'):
        return bundle['words'], bundle.get('words_source') or '抖音网页热搜', ''
    return [], '', err or 'NO_HOT_WORDS'


def _diverse_words(words, limit=0):
    """同一件事的多条热搜词只留第一条，避免九个榜都在搜同一批结果。

    热榜经常同时挂着「APEC峰会有哪些领导人参加」「APEC参会嘉宾陆续抵达深圳」
    这样同事件的多条词；不去重的话，每个榜单搜到的都是同一批视频。
    """
    from . import hot_match
    picked, seen_terms = [], set()
    for item in words or []:
        word = str((item or {}).get('word') or '').strip()
        if not word:
            continue
        terms = {t for t in hot_match.core_terms(word) if len(t) >= 3 or t.isascii()}
        if terms & seen_terms:
            continue
        picked.append(item)
        seen_terms |= terms
        if limit and len(picked) >= limit:
            break
    return picked or [w for w in (words or []) if str((w or {}).get('word') or '').strip()]

def _account_related_words(words):
    """热榜口径照旧，优先搜索与本人账号方向相符的热词。"""
    from . import account_preferences, profiles

    context = profiles.active_context()
    return sorted(words, key=lambda item: account_preferences.affinity(context, item.get("word")), reverse=True)



def _prior_hot_snapshot(now):
    """找一份 5 分钟至 24 小时前的热搜快照，用来算热度增量。

    数据源是 hot_items 快照表（今日热搜、趋势榜、首页热搜同步都会写它），
    不再依赖 task_runs —— 那条路只有在任务运行记录还留着时才有数据，
    会出现「明明有快照却报不可用」。
    """
    from datetime import datetime
    try:
        now_dt = datetime.fromisoformat(now)
    except ValueError:
        return None
    moments = db.query(
        "SELECT DISTINCT at FROM hot_items WHERE hot_value>0 "
        "AND unixepoch(at) BETWEEN unixepoch(?) - 86400 AND unixepoch(?) - 300 "
        "ORDER BY unixepoch(at) DESC", (now, now))
    for moment in moments:
        try:
            elapsed = (now_dt - datetime.fromisoformat(moment["at"])).total_seconds()
        except (TypeError, ValueError):
            continue
        if not (300 <= elapsed <= 86400):
            continue
        rows = db.query("SELECT word, hot_value FROM hot_items WHERE at=? ORDER BY rank", (moment["at"],))
        previous = {}
        for row in rows:
            word = str(row["word"] or "").strip()
            value = int(row["hot_value"] or 0)
            if word and value > 0:
                previous[word] = value
        if previous:
            return moment["at"], elapsed, previous
    return None

def _finish_board(out, key, rows, note, keyword='', name=None):
    """每个榜单都必须落一个作品批次：内容库点开就是作品概览，不是文字表格。"""
    from . import hot_match
    sources = list(dict.fromkeys(row.get('_data_source') or '原采集源' for row in rows))
    if sources and sources != ['原采集源']:
        out.setdefault('stats', {})['数据源'] = ' + '.join(sources)
    bid, count = hot_match.save_batch(
        name or BOARD_BATCH_NAME.get(key) or (BOARD_LABEL.get(key, key) + '作品'),
        rows, 'hot_' + key, note, keyword=keyword)
    out['batch_id'] = bid
    out['batch_count'] = count
    return bid, count


def _gather_note(prefix, gathered, label='作品'):
    note = prefix
    topics = gathered.get('topics') or []
    sources = list(dict.fromkeys(topic['source'] for topic in topics if topic.get('source')))
    if sources:
        note += ' 关联作品检索：' + '、'.join(sources) + '。'
    if gathered.get('blocked'):
        note += ' 采集在「%s」处受限：%s；已保留已取到的结果。' % (
            (topics[-1].get('word') if topics else '搜索'),
            gathered.get('error') or '验证或登录受阻')
    if gathered.get('error') and not gathered.get('blocked'):
        note += ' 部分热词采集失败：%s。' % gathered['error']
    if gathered.get('below_floor'):
        note += ' 其中 %d 条低于首选点赞门槛，已在表格标为补位。' % gathered['below_floor']
    if len(gathered.get('rows') or []) < (gathered.get('target') or 0):
        note += ' 目标 %d 条，符合条件 %d 条。' % (gathered['target'], len(gathered.get('rows') or []))
    if not gathered.get('rows'):
        note += ' 本次没有取到可用%s。' % label
    return note


def _fans_text(value):
    return ('%d 万' % round(value / 10000, 1)).replace('.0 万', ' 万') if value >= 10000 else str(value)


def _special_video_board(key, p, limit, min_likes, stamp):
    from . import dataxapi, hot_match

    board = {"low_fan": "low_fan", "high_like_rate": "high_like", "high_follow_rate": "high_follow"}.get(key)
    providers = [provider for provider in ('dataxapi', 'okdata') if dataxapi.enabled(provider)] if board else []
    if not providers:
        return None
    fans_cap = _int_param(p, "max_fans", 50000, 1000, 1000000)
    restrict_fans = board == "low_fan" or (board == "high_follow" and _int_param(p, "max_fans", 0, 0, 1000000) > 0)
    picks, sources, seen = [], [], set()
    for provider in providers:
        cursor, used_cursors = "", set()
        for _ in range(10 if board == "high_follow" else 6):
            rows, next_cursor, error = dataxapi.trending_videos(board, cursor, provider=provider)
            for row in rows:
                url = hot_match.douyin_work_url(row.get("链接"))
                if not url or url in seen or not hot_match.publication_matches_board("hot_" + key, row.get("发布时间"), stamp):
                    continue
                fans, likes = hot_match.fans_of(row), hot_match.likes_of(row)
                if restrict_fans and not 0 < fans <= fans_cap:
                    continue
                if likes < min_likes and (board != "low_fan" or p.get("strict_likes", True)):
                    continue
                seen.add(url)
                picks.append({**row, "链接": url})
                if provider not in sources:
                    sources.append(provider)
            if len(picks) >= limit or error or not next_cursor or next_cursor in used_cursors:
                break
            used_cursors.add(next_cursor)
            cursor = next_cursor
        if len(picks) >= limit:
            break
    if not picks:
        return None
    picks = picks[:limit]
    table = []
    metric = {"low_fan": "播放粉丝比", "high_like": "点赞率%", "high_follow": "涨粉率%"}[board]
    for row in picks:
        plays, fans, likes = row["播放量"], row["粉丝数"], row["点赞数"]
        follows = row["作品新增粉丝"]
        numerator, denominator = (plays, fans) if board == "low_fan" else (follows if board == "high_follow" else likes, plays)
        value = round(numerator / denominator * (1 if board == "low_fan" else 100), 2) if numerator is not None and denominator else "未提供"
        table.append({"视频": row["标题"], "博主": row["博主"], "粉丝": fans, "播放": plays, "点赞": likes,
                      "作品新增粉丝": follows, metric: value, "链接": row["链接"]})
    columns = ["视频", "博主", "粉丝", "播放", "点赞"]
    if board == "high_follow":
        columns.append("作品新增粉丝")
    out = _table([*columns, metric, "链接"], table, BOARD_LABEL[key])
    out["rows"].sort(key=lambda row: row[metric] if isinstance(row[metric], (int, float)) else -1, reverse=True)
    out.update(board_metric=board, live=True)
    labels = "、".join(dict.fromkeys(row["_data_source"] for row in picks))
    note = "%s 抖音专榜。目标 %d 条，按当前筛选收录 %d 条。" % (labels, limit, len(picks))
    if len(picks) < limit:
        note += "已检索可用分页并按作品去重，符合筛选条件的共有 %d 条。" % len(picks)
    _finish_board(out, key, picks, note)
    return out, "+".join(sources), note


def h_hot(p, key):
    from . import hot_match
    engine = 'endpoint' if db.get_setting('collector_mode', 'cdp') == 'http' else 'cdp'
    limit = _int_param(p, 'limit', 20, 1, 50)
    if p.get("_run_id") and key in BOARD_LABEL and not p.get("saved_today_only"):
        limit = max(20, limit)
    spec = next((item for item in SPECS if item["key"] == key), {})
    default_topics = next((field["default"] for field in spec.get("fields", [])
                           if field["key"] == "topic_count"), 2)
    words_per_board = _int_param(p, 'topic_count', default_topics, 1, 6 if key == "low_fan" else 5)
    if limit >= 20:
        words_per_board = max(words_per_board, min(12 if key == "today_hot" else 8,
                                                   (limit + 1) // 2 if key == "today_hot" else (limit + 3) // 4))
    default_likes = next((field["default"] for field in spec.get("fields", [])
                          if field["key"] == "min_likes"), 0)
    min_likes = _int_param(p, 'min_likes', default_likes, 0, 1000000)
    stamp = db.now()

    def within_window(row):
        return hot_match.publication_matches_board('hot_' + key, row.get('发布时间'), stamp)

    def likes_per_fan(row):
        return hot_match.likes_of(row) / max(1, hot_match.fans_of(row))

    def recorded_plays(row):
        return max(0, collectors.to_int(row.get("plays") or row.get("播放") or row.get("播放量") or 0))

    def like_rate_rank(row):
        plays = recorded_plays(row)
        return (bool(plays), hot_match.likes_of(row) / plays if plays else likes_per_fan(row))

    def follow_rate_rank(row):
        plays, follows = recorded_plays(row), collectors.work_follows_count(row)
        if plays and follows is not None:
            return True, follows / plays
        return False, likes_per_fan(row)

    # 自定义关键词：榜单类任务给出关键词时，按这个词定向采集，而不是只跟热榜
    custom_words = [w.strip() for w in str(p.get('keywords') or '').replace('，', ',')
                    .replace('、', ',').split(',') if w.strip()][:5]
    if custom_words and key in ('today_hot', 'topic_rank', 'trend_rank', 'video_hot',
                                'low_fan', 'high_like_rate', 'high_follow_rate'):
        entries = [{'word': word, 'hot_value': 0} for word in custom_words]
        # 排序跟随任务本身：点赞类按点赞、低粉类按互动效率、其余按最新
        custom_sort = {'high_like_rate': '最多点赞', 'low_fan': '最多点赞',
                       'high_follow_rate': '综合排序', 'trend_rank': '最新发布',
                       'today_hot': '最新发布', 'topic_rank': '最新发布',
                       'video_hot': '最多点赞'}.get(key, '最多点赞')
        gathered = hot_match.gather(entries, target=limit, max_words=len(custom_words), per_word=80,
                                    sort=custom_sort, min_likes=min_likes, video_only=True,
                                    publish_time='最近一周', allow_related=True,
                                    accept=lambda row: within_window(row))
        rows = gathered['rows']
        table = [{'排名': i + 1, '关键词': word,
                  '命中作品': sum(1 for row in rows if row.get('_hot_word') == word)}
                 for i, word in enumerate(custom_words)]
        out = _table(['排名', '关键词', '命中作品'], table,
                     '按自定义关键词定向采集（%d 条作品）' % len(rows))
        out['keywords'] = custom_words
        note = _gather_note('按你填的关键词定向采集：%s。包含中转站返回的语义相关作品。' % '、'.join(custom_words), gathered)
        bid, count = _finish_board(out, key, rows, note, keyword=custom_words[0])
        out['topic_batches'] = gathered.get('topics') or []
        if not count:
            out['task_failed'] = True
        return out, engine, note

    specialty = _special_video_board(key, p, limit, min_likes, stamp)
    if specialty:
        return specialty

    if key == 'rising_hot':
        chart, label, captured_at, _ = _provider_trends("rising", limit)
        if chart:
            scope = [word.strip() for word in str(p.get("keywords") or "").replace("，", ",").replace("、", ",").split(",") if word.strip()][:5]
            if scope:
                chart = [item for item in chart if any(hot_match.match_level(word, item["word"]) for word in scope)]
            if not chart:
                return _text("这个范围内没有上升热点", "中转站本次榜单未返回符合关键词的热词。",
                             {"task_failed": True}), "rule", "NO_MATCH_IN_SCOPE"
            rows = [{"排名": item["rank"], "热词": item["word"], "热度": item["hot_value"],
                     "相关视频数": item["videos"]} for item in chart]
            out = _table(["排名", "热词", "热度", "相关视频数"], rows, "抖音上升热点")
            out.update(board_metric="rising", live=True, keywords=[item["word"] for item in chart])
            gathered = hot_match.gather(chart, target=limit, max_words=words_per_board, sort="最新发布",
                                        min_likes=min_likes, video_only=True, publish_time="最近一周",
                                        allow_related=True, accept=within_window)
            note = _gather_note(label + " 上升热点专榜 · " + captured_at + "。", gathered)
            _finish_board(out, key, gathered["rows"], note, keyword=chart[0]["word"])
            out["topic_batches"] = gathered.get("topics") or []
            return out, label.lower(), note
        words, source, err = _hot_words()
        if not words:
            out = _text('上升热点暂不可计算', '这次没拿到抖音热搜词：' + (err or '无数据'))
            out['task_failed'] = True
            return out, 'public', 'LIVE_FAILED'
        now = db.now()
        current = {}
        for item in words:
            try:
                value = int(item.get('hot_value') or 0)
            except (TypeError, ValueError):
                value = 0
            if value > 0 and item.get('word'):
                current[str(item['word'])] = value
        if not current:
            return _text('上升热点暂不可计算', '已取得热搜词，但数据源未返回可比较的热度值。请稍后刷新。',
                         {'task_failed': True}), engine, 'METRIC_UNAVAILABLE'
        hot_match.record_snapshot(words, now)
        prior = _prior_hot_snapshot(now)
        if not prior:
            return _text('已保存上升热点基线',
                         '本次只记录热搜热度。至少间隔 5 分钟后，再运行一次即可比较热度变化。',
                         {'snapshot_baseline': True}), engine, '首次记录热搜基线'
        previous_at, elapsed, previous = prior
        scope_words = [w.strip() for w in str(p.get('keywords') or '').replace('，', ',')
                       .replace('、', ',').split(',') if w.strip()][:5]
        comparable = [(word, current[word] - previous[word]) for word in previous if word in current]
        if scope_words:
            # 只保留命中自定义关键词的热词，按子串匹配（「办公」「效率」都能命中「办公效率」）
            comparable = [item for item in comparable
                          if any(scope in item[0] for scope in scope_words)]
            if not comparable:
                out = _text('这个范围内没有上升热点',
                            '当前热搜里没有和「%s」相关的词（本次快照 %d 个词）。\n\n'
                            '可以换个更短的词再试，或留空看全站上升热点。'
                            % ('、'.join(scope_words), len(current)))
                out['task_failed'] = True
                return out, 'rule', 'NO_MATCH_IN_SCOPE'
        rising = sorted([x for x in comparable if x[1] > 0], key=lambda x: x[1], reverse=True)[:limit]
        if not rising:
            scope_text = ('在「%s」范围内，' % '、'.join(scope_words)) if scope_words else ''
            out = _text('暂无上升热点', scope_text + '本次与上次快照中有 %d 个共同热词，暂未发现热度增长。' % len(comparable))
            return out, 'rule', '本次未生成作品批次。'
        current_ranks = {str(item.get("word") or ""): rank for rank, item in enumerate(words[:50], 1)}
        previous_ranks = {row["word"]: row["rank"] for row in db.query(
            "SELECT word,rank FROM hot_items WHERE at=? AND rank>0", (previous_at,))}
        table = [{'热词': word, '当前热度': current[word], '此前热度': previous[word], '热度增量': delta,
                  '当前位次': current_ranks.get(word), '位次变化': previous_ranks[word] - current_ranks[word]
                  if word in previous_ranks and word in current_ranks else None} for word, delta in rising]
        title = ('热搜快照热度增量（非官方上升榜）· 范围：%s' % '、'.join(scope_words)) if scope_words \
            else '热搜快照热度增量（非官方上升榜）'
        out = _table(['热词', '当前热度', '此前热度', '热度增量', '当前位次', '位次变化'], table, title)
        out['keywords'] = [x[0] for x in rising]
        entries = [{'word': word, 'hot_value': current[word]} for word, _ in rising]
        def recent(row, days):
            return hot_match.publish_date_in_window(row.get('发布时间'), now, days)

        gathered = hot_match.gather(_diverse_words(_account_related_words(entries)), target=limit,
                                    max_words=words_per_board, per_word=60,
                                    sort='最新发布', min_likes=min_likes, video_only=True,
                                    publish_time='最近一周', accept=lambda row: recent(row, 7),
                                    pick_key=lambda row: (recent(row, 2), hot_match.likes_of(row)))
        gathered["rows"] = [row for row in gathered["rows"] if recent(row, 7)]
        fresh = sum(recent(row, 2) for row in gathered["rows"])
        note = _gather_note(
            ('在「%s」范围内，' % '、'.join(scope_words) if scope_words else '')
            + '对比 %s 与 %s 两次热搜快照，筛选热度有增长的词。'
            '视频优先近 2 天（%d 条），其余来自近 7 天（%d 条）。' % (
                previous_at.replace('T', ' ')[:16], now.replace('T', ' ')[:16],
                fresh, len(gathered["rows"]) - fresh),
            gathered)
        bid, count = _finish_board(out, key, gathered['rows'], note,
                                   keyword=entries[0]['word'] if entries else '')
        out['topic_batches'] = gathered.get('topics') or []
        if not count:
            out['task_failed'] = True
        return out, engine, note

    if key in ('today_hot', 'topic_rank', 'trend_rank'):
        if key == 'topic_rank':
            from . import hot_public
            words, provider, captured_at, err = _provider_trends("topics", max(20, limit))
            source = provider + ' 话题专榜 · ' + captured_at
            if not words and not err:
                words, captured_at, err = hot_public.fetch_specialty('topics')
                source = 'DataXAPI 话题专榜 · ' + captured_at + '（北京时间）'
            if not words:
                words, source, err = _hot_words()
        else:
            words, source, err = _hot_words()
        if not words:
            out = _text('抖音实时热搜', '这次没拿到抖音热搜词：' + (err or '无数据'))
            out['task_failed'] = True
            return out, 'public', 'LIVE_FAILED'
        stamp = db.now()
        if key != 'topic_rank':
            hot_match.record_snapshot(words, stamp)
        ordered = words if key != 'trend_rank' else sorted(
            words, key=lambda w: int(w.get('hot_value') or 0), reverse=True)
        label = {'today_hot': '抖音实时热搜', 'topic_rank': '热搜词 · 话题参考',
                 'trend_rank': '热搜词 · 按当前热度排序'}[key]
        table = [{'排名': i + 1, '热词': w.get('word', ''),
                  '热度': w.get('hot_value') or '—'} for i, w in enumerate(ordered[:limit])]
        columns = ['排名', '热词', '热度']
        if key == 'topic_rank' and any(word.get('views') is not None or word.get('videos') is not None for word in ordered[:limit]):
            columns += ['相关播放量', '相关视频数']
            for row, word in zip(table, ordered[:limit]):
                row.update({'相关播放量': word.get('views'), '相关视频数': word.get('videos')})
        out = _table(columns, table, label)
        out['live'] = True
        out['keywords'] = [w.get('word', '') for w in ordered[:limit]]
        # 三个热词榜不能都拿同一条热词、同一种排序，否则三张卡片打开是同一批作品：
        # 优先取最新候选，再用北京时间日界线筛选今日热搜作品。
        sort_name = {'today_hot': '最新发布', 'topic_rank': '最多点赞',
                     'trend_rank': '最新发布'}[key]
        pool = _diverse_words(_account_related_words(ordered))
        def recency(row):
            published = hot_match.publication_time(row.get('发布时间'))
            return published.timestamp() if published else float('-inf')
        _task_stage(p, "搜索热词对应的站内作品")
        from . import browser, dataxapi, tikhub_search
        cooling = key == 'today_hot' and engine == 'cdp' and browser.search_cooldown_remaining()
        gateway_available = tikhub_search.enabled() or any(dataxapi.enabled(provider) for provider in ('dataxapi', 'okdata'))
        saved_only = key == 'today_hot' and p.get('saved_today_only') is True
        gathered = ({'rows': [], 'topics': [], 'target': limit, 'blocked': bool(cooling),
                     'error': 'SEARCH_COOLDOWN' if cooling else ''}
                    if saved_only or (cooling and not gateway_available) else hot_match.gather(
            pool, target=limit, max_words=words_per_board, sort=sort_name,
            video_only=True, min_likes=min_likes,
            publish_time='最近一天' if key == 'today_hot' else '最近一周',
            publish_day=hot_match.beijing_day(stamp) if key == 'today_hot' else '',
            allow_related=True,
            accept=within_window, pick_key=recency if key == 'trend_rank' else None))
        used = [t.get('word') for t in (gathered.get('topics') or []) if t.get('word')]
        note = '热词来源：%s。仅从当前账号的已保存作品中匹配当天热词。' % source if saved_only else _gather_note(
            '热搜快照 %s · 热词来源：%s；关联作品用热词「%s」按「%s」真实搜索，'
            '筛选口径：%s。' % (
                stamp.replace('T', ' ')[:16], source, '」「'.join(used) or '—', sort_name,
                '近 7 天且由话题词检索返回' if key == 'topic_rank' else '近 7 天' if key == 'trend_rank' else '北京时间当天发布且与热词相关'),
            gathered)
        works = gathered['rows']
        reused = 0
        if key == 'today_hot' and len(works) < limit:
            seen = {hot_match.douyin_work_url(work.get('链接')) for work in works}
            # 已保存作品必须完整命中本次榜单上的热词。
            saved = hot_match.saved_today_matches(out['keywords'], stamp, limit, min_likes)
            additions = [work for work in saved if work['链接'] not in seen][:limit - len(works)]
            reused = len(additions)
            works = works + additions
            if reused:
                note += ' 补入当前账号已保存并核对的当天作品 %d 条，合计 %d 条。' % (reused, len(works))
        bid, count = _finish_board(out, key, works, note,
                                   keyword=pool[0].get('word', '') if pool else '')
        out['topic_batches'] = gathered.get('topics') or []
        if not count:
            out['task_failed'] = key != 'today_hot'
            if key == 'today_hot':
                code = gathered.get("error") or ""
                out["work_collection_error"] = code or "NO_MATCH"
                login = code in ("LOGIN_REQUIRED", "CAPTCHA_REQUIRED", "SEARCH_COOLDOWN", "RISK_RESPONSE")
                out["notice"] = {"level": "warn", "title": "热词榜已取得，关联作品未采到",
                                 "body": "作品搜索需要登录或验证。完成后重试「今日热搜」。" if login
                                 else "当前账号没有已保存、符合条件的当天作品。" if saved_only
                                 else "本次未采到当天发布且符合条件的作品。"}
                if login:
                    out["notice"].update(action="login", action_label="打开抖音登录浏览器")
        elif key == 'today_hot':
            from . import batchinsight, batches, media
            _task_stage(p, "保存批次解读与首条作品预览")
            sample = batches.batch_posts(bid, "video", 6)
            out["hot_works"] = [{field: row[field] for field in ("id", "title", "cover", "url", "likes", "comments")}
                                 for row in sample]
            if sample:
                lead = sample[0]
                out["preview_post_id"] = lead["id"]
                ready = media.download_post(lead["id"]) if not saved_only and not cooling else {}
                if (lead["comments"] or 0) > 0:
                    saved = db.one("SELECT COUNT(*) AS n FROM comments WHERE post_url=?", (lead["url"],))
                    if not saved["n"] and not gathered.get("blocked") and not saved_only:
                        if not gateway_available:
                            hot_match._gap_wait()
                        out["preview_comments"] = media.sample_comments(
                            lead["url"], 10, **({"source": "gateway"} if gateway_available else {}))["total"]
                    else:
                        out["preview_comments"] = min(saved["n"], 10)
                out["preview_video"] = bool(ready.get("ok"))
            insight = batchinsight.build(bid, use_profile=True, synthesize=True)
            out["insight_ready"] = bool(insight.get("ok"))
            if reused:
                out["notice"] = {"level": "info", "title": "已补入 %d 条当天作品" % reused,
                                 "body": "封面与分析来自当前账号中已保存、标题命中本批热词的作品。"}
        return out, 'public' if key == 'today_hot' and not count else engine, note

    if key == 'video_hot':
        words, source, err = _hot_words()
        if not words:
            out = _text('视频热榜', '这次没拿到抖音热搜词：' + (err or '无数据'))
            out['task_failed'] = True
            return out, 'public', 'LIVE_FAILED'
        spread = words_per_board
        gathered = hot_match.gather(
            _diverse_words(_account_related_words(words)), target=limit, max_words=spread,
            per_word_target=max(6, (limit + spread - 1) // spread + 2),
            sort='最多点赞', min_likes=min_likes, video_only=True,
            publish_time='最近一周', allow_related=True, accept=within_window)
        items = gathered['rows'][:limit]
        table = [{'来源热词': x.get('_hot_word', ''), '视频': (x.get('标题') or '')[:40],
                  '博主': x.get('博主', ''),
                  '粉丝': hot_match.fans_of(x) or '—', '点赞': hot_match.likes_of(x),
                  '评论': x.get('评论数', 0), '收藏': x.get('收藏数', 0),
                  '分享': x.get('分享数', 0), '链接': x.get('链接', '')} for x in items]
        out = _table(['来源热词', '视频', '博主', '粉丝', '点赞', '评论', '收藏', '分享', '链接'],
                     table, '视频热榜 · 热搜词关联作品（按点赞排序）')
        out['live'] = True
        used = [t.get('word') for t in (gathered.get('topics') or []) if t.get('word')]
        note = _gather_note(
            '跨 %d 个热词（%s）真实搜索后统一按点赞取前 %d 条；作品来自热搜词搜索结果，'
            '不是官方视频榜排名。' % (len(used), '、'.join(used) or '—', len(items)),
            gathered)
        bid, count = _finish_board(out, key, items, note,
                                   keyword=words[0].get('word', '') if words else '')
        out['topic_batches'] = gathered.get('topics') or []
        if not count:
            out['task_failed'] = True
        return out, engine, note

    if key == 'low_fan':
        words, source, err = _hot_words()
        if not words:
            out = _text('低粉爆款', '这次没拿到抖音热搜词：' + (err or '无数据'))
            out['task_failed'] = True
            return out, 'public', 'LIVE_FAILED'
        max_fans = _int_param(p, 'max_fans', 50000, 1000, 1000000)
        preferred = min_likes
        strict = bool(p.get("strict_likes", True))
        gathered = hot_match.gather(
            _diverse_words(_account_related_words(words)), target=limit, max_words=words_per_board,
            sort='最多点赞', min_likes=preferred, relax_likes=200 if not strict and preferred > 200 else None,
            per_word=60, video_only=True, publish_time='最近一周', pick_key=hot_match.likes_of,
            accept=lambda row: within_window(row) and 0 < hot_match.fans_of(row) <= max_fans)
        pool = gathered.get('pool') or []
        by_author = {}
        for row in pool:
            key_text = str(row.get('作者sec_uid') or row.get('博主') or '')
            if key_text:
                by_author.setdefault(key_text, []).append(row)
        items = sorted(gathered['rows'], key=hot_match.likes_of, reverse=True)[:limit]
        table = []
        for x in items:
            fans, likes = hot_match.fans_of(x), hot_match.likes_of(x)
            author_key = str(x.get('作者sec_uid') or x.get('博主') or '')
            base = _low_fan_baseline(x, by_author.get(author_key, [])) if likes else {
                'median': None, 'ratio': None, 'samples': 0}
            table.append({
                '视频': (x.get('标题') or '')[:40], '博主': x.get('博主', ''),
                '粉丝': fans, '点赞': likes,
                '赞粉比': round(likes / fans, 2) if fans else '—',
                '同批作者中位': base.get('median') if base.get('median') else '—',
                '突出倍数': round(base['ratio'], 1) if base.get('ratio') else '—',
                '门槛': '补位' if x.get('_below_floor') else '达标',
                '链接': x.get('链接', ''),
            })
        out = _table(['视频', '博主', '粉丝', '点赞', '赞粉比', '同批作者中位',
                      '突出倍数', '门槛', '链接'], table,
                     '低粉爆款 · 作者粉丝 ≤ %s（按点赞排序）' % _fans_text(max_fans))
        out['live'] = True
        note = _gather_note(
            '作者粉丝 ≤ %s，按点赞取 %d 条，首选点赞 ≥%d。%s'
            '赞粉比 = 点赞 ÷ 粉丝；同批作者中位数只在采到该作者至少 5 条其他作品时计算，'
            '不能证明播放爆款。' % (_fans_text(max_fans), len(items), preferred,
                '不足时可收至少 200 赞的候选，表格标「补位」。' if not strict and preferred > 200 else '本次只收达标作品。'),
            gathered, '低粉作品')
        bid, count = _finish_board(out, key, items, note,
                                   keyword=words[0].get('word', '') if words else '')
        out['topic_batches'] = gathered.get('topics') or []
        if not count:
            out['task_failed'] = True
        return out, engine, note

    if key == 'high_like_rate':
        words, source, err = _hot_words()
        if not words:
            out = _text('高点赞率', '这次没拿到抖音热搜词：' + (err or '无数据'))
            out['task_failed'] = True
            return out, 'public', 'LIVE_FAILED'
        gathered = hot_match.gather(
            _diverse_words(_account_related_words(words)), target=limit, max_words=words_per_board,
            sort='最多点赞', min_likes=min_likes, video_only=True,
            publish_time='最近一周', pick_key=like_rate_rank,
            accept=lambda row: within_window(row) and (recorded_plays(row) > 0 or hot_match.fans_of(row) > 0))
        items = gathered['rows'][:limit]
        if any(recorded_plays(row) > 0 for row in items):
            table = []
            for row in items:
                plays, likes = recorded_plays(row), hot_match.likes_of(row)
                table.append({"视频": (row.get("标题") or row.get("title") or "")[:80],
                              "博主": row.get("博主") or row.get("nickname") or "", "粉丝": hot_match.fans_of(row),
                              "播放": plays or "未提供", "点赞": likes,
                              "点赞率%": round(likes / plays * 100, 2) if plays else "未提供",
                              "链接": row.get("链接") or row.get("url") or ""})
            out = _table(["视频", "博主", "粉丝", "播放", "点赞", "点赞率%", "链接"], table, "高点赞率 · 已记录播放量")
            out.update(live=True, board_metric="like_rate", topic_batches=gathered.get("topics") or [])
            note = _gather_note("可计算行按点赞数 ÷ 播放量排序。缺少播放量的行保留为待补充样本。", gathered)
            _, count = _finish_board(out, key, items, note, keyword=words[0].get("word", ""))
            if not count:
                out["task_failed"] = True
            return out, engine, note
        table = []
        for x in items:
            fans, likes = hot_match.fans_of(x), hot_match.likes_of(x)
            table.append({'视频': (x.get('标题') or '')[:40], '博主': x.get('博主', ''),
                          '粉丝': fans, '点赞': likes,
                          '赞粉比%': round(likes / fans * 100, 2) if fans else '—',
                          '门槛': '补位' if x.get('_below_floor') else '达标',
                          '链接': x.get('链接', '')})
        out = _table(['视频', '博主', '粉丝', '点赞', '赞粉比%', '门槛', '链接'], table,
                     '高点赞率 · 赞粉比代理（非播放量点赞率）')
        out['live'] = True
        note = _gather_note(
            '抖音网页不返回播放量，无法计算真实的 点赞÷播放；这里用 点赞÷粉丝（赞粉比）'
            '作代理指标，只说明点赞相对粉丝规模突出，不等于播放转化率，也不是平台点赞率榜。'
            '共 %d 条，按赞粉比排序。' % len(items), gathered)
        bid, count = _finish_board(out, key, items, note,
                                   keyword=words[0].get('word', '') if words else '')
        out['topic_batches'] = gathered.get('topics') or []
        if not count:
            out['task_failed'] = True
        return out, engine, note

    if key == 'high_follow_rate':
        words, source, err = _hot_words()
        if not words:
            out = _text('高涨粉率', '这次没拿到抖音热搜词：' + (err or '无数据'))
            out['task_failed'] = True
            return out, 'public', 'LIVE_FAILED'
        max_fans = _int_param(p, 'max_fans', 50000, 1000, 1000000)
        gathered = hot_match.gather(
            _diverse_words(_account_related_words(words)), target=limit, max_words=words_per_board,
            sort='最多点赞', min_likes=min_likes, per_word=60, video_only=True,
            publish_time='最近一周', pick_key=follow_rate_rank,
            accept=lambda row: within_window(row) and 0 < hot_match.fans_of(row) <= max_fans)
        items = gathered['rows'][:limit]
        if any(follow_rate_rank(row)[0] for row in items):
            table = []
            for row in items:
                plays, follows = recorded_plays(row), collectors.work_follows_count(row)
                table.append({"视频": (row.get("标题") or row.get("title") or "")[:80],
                              "博主": row.get("博主") or row.get("nickname") or "",
                              "粉丝": hot_match.fans_of(row), "播放": plays or "未提供",
                              "作品新增粉丝": follows if follows is not None else "未提供",
                              "涨粉率%": round(follows / plays * 100, 2) if plays and follows is not None else "未提供",
                              "链接": row.get("链接") or row.get("url") or ""})
            columns = ["视频", "博主", "粉丝", "播放", "作品新增粉丝", "涨粉率%", "链接"]
            out = _table(columns, table, "高涨粉率 · 已记录作品新增粉丝")
            out.update(live=True, board_metric="follow_rate", topic_batches=gathered.get("topics") or [])
            note = _gather_note("可计算行按作品新增粉丝 ÷ 播放量排序。缺少分子或分母的行保留为待补充样本。", gathered)
            _, count = _finish_board(out, key, items, note, keyword=words[0].get("word", ""))
            if not count:
                out["task_failed"] = True
            return out, engine, note
        table = []
        for x in items:
            fans, likes = hot_match.fans_of(x), hot_match.likes_of(x)
            table.append({'视频': (x.get('标题') or '')[:40], '博主': x.get('博主', ''),
                          '粉丝': fans, '点赞': likes,
                          '赞粉比%': round(likes / fans * 100, 2) if fans else '—',
                          '门槛': '补位' if x.get('_below_floor') else '达标',
                          '链接': x.get('链接', '')})
        out = _table(['视频', '博主', '粉丝', '点赞', '赞粉比%', '门槛', '链接'], table,
                     '高涨粉率 · 小号赞粉比代理（非真实涨粉率）')
        out['live'] = True
        note = _gather_note(
            '抖音不公开单条作品的新增粉丝，无法计算真实涨粉率；这里只在粉丝 ≤ %s 的小号里'
            '用 点赞÷粉丝（赞粉比）作「涨粉效率」代理，不是平台涨粉榜。共 %d 条，按赞粉比排序。' % (
                _fans_text(max_fans), len(items)), gathered)
        bid, count = _finish_board(out, key, items, note,
                                   keyword=words[0].get('word', '') if words else '')
        out['topic_batches'] = gathered.get('topics') or []
        if not count:
            out['task_failed'] = True
        return out, engine, note

    if key == 'music_rank':
        return h_music_rank(p)

    return _text("抖音实时榜单", "未知榜单：%s" % key), "rule", "UNKNOWN"


def h_comment_topics(p):
    from . import account_preferences, profiles
    value = str(p.get("url") or "").strip()
    link = douyin_links.resolve_share(douyin_links.first(value)) if value else None
    if value and not (link and link.item_id):
        return _text("评论区选题", "请粘贴可定位到具体作品的抖音分享链接、网页链接或作品 ID。",
                     {"task_failed": True}), "rule", "INVALID_WORK_URL"
    url = link.url if link else ""
    posts = _posts_for(0)
    by_url = {row["url"]: row for row in posts if row.get("url")}
    if url:
        by_url = {candidate: by_url[candidate] for candidate in douyin_links.lookup_urls(link) if candidate in by_url}
    else:
        context = profiles.active_context()
        by_url = dict(sorted(by_url.items(), key=lambda item: account_preferences.affinity(
            context, item[1].get("title")), reverse=True))
    if not by_url:
        return _text("评论区选题", "请先采集作品评论，再根据评论里的具体问题找选题。"), "rule", "NO_SAMPLE"
    limit = _int_param(p, "limit", 15, 1, 50)
    urls = list(by_url)[:300]
    marks = ",".join("?" for _ in urls)
    samples = db.query("SELECT content, likes, post_url FROM comments WHERE post_url IN (" + marks +
                       ") AND TRIM(content)<>'' ORDER BY likes DESC,id DESC LIMIT 300", urls)
    if not samples:
        return _text("评论区选题", "当前范围没有已采集评论。可先在作品详情更新评论。"), "rule", "NO_SAMPLE"
    keywords = analyzers.keywords([row["content"] for row in samples], limit * 2)
    if not url:
        keywords.sort(key=lambda word: account_preferences.affinity(context, word), reverse=True)
    rows, seen = [], set()
    for word in keywords:
        hits = [row for row in samples if word.casefold() in row["content"].casefold()]
        if not hits:
            continue
        sample = max(hits, key=lambda row: row["likes"] or 0)
        identity = (sample["post_url"], sample["content"])
        if identity in seen:
            continue
        seen.add(identity)
        title = by_url.get(sample["post_url"], {}).get("title", "")
        rows.append({"方向": word, "建议钩子": "关于%s，先演示一个实际例子。" % word,
                     "命中评论": len(hits), "评论原文": sample["content"][:240],
                     "作品": title, "来源": sample["post_url"]})
        if len(rows) >= limit:
            break
    if not rows:
        return _text("评论区选题", "已读取 %d 条评论，未提取到可用关键词。" % len(samples)), "rule", "NO_SAMPLE"
    return _table(["方向", "建议钩子", "命中评论", "评论原文", "作品", "来源"], rows,
                  "评论区选题"), "rule", "基于 %d 条已保存评论样本。" % len(samples)


def h_hot_topics(p):
    """榜单内容机会：按同类样本的平均互动，挑出值得跟进的内容方向。"""
    limit = int(p.get("limit") or 10)
    from . import account_preferences, profiles
    context = profiles.active_context()
    posts = sorted(_posts_for(0), key=lambda row: (account_preferences.affinity(context, row.get("title")),
                                                   row.get("likes") or 0), reverse=True)[:300]
    if not posts:
        return _text("榜单内容机会", "还没有已采集的作品，先跑一次关键词搜索或账号作品。"), \
            "rule", "NO_SAMPLE"
    kws = analyzers.keywords([x.get("title", "") for x in posts], max(limit * 2, 12))
    kws.sort(key=lambda word: account_preferences.affinity(context, word), reverse=True)
    rows = []
    for kw in kws[:limit]:
        hits = [x for x in posts if kw in (x.get("title") or "")]
        if not hits:
            continue
        top = max(hits, key=lambda x: x.get("likes", 0) or 0)
        avg = int(sum(x.get("likes", 0) or 0 for x in hits) / len(hits))
        rows.append({
            "内容方向": kw, "同类样本": len(hits), "平均点赞": avg,
            "最高点赞": int(top.get("likes", 0) or 0),
            "可跟进角度": "把「%s」做成对比或清单，钩子用数字/反常识" % kw,
            "参考作品": (top.get("title") or "")[:26],
        })
    rows.sort(key=lambda r: (account_preferences.affinity(context, r["内容方向"] + " " + r["参考作品"]),
                            r["平均点赞"]), reverse=True)
    return _table(["内容方向", "同类样本", "平均点赞", "最高点赞", "可跟进角度", "参考作品"],
                  rows[:limit], "榜单内容机会 · 按同类平均点赞排序"), \
        "rule", "按本地已采集样本聚合；播放量缺失时用点赞衡量"




def _fill_plays_dataxapi(batch_id, limit=0, *, post_ids=None):
    """用 DataXAPI 的 metrics 端点补真实播放量（$0.002/条，失败不计费）。"""
    from . import dataxapi
    provider = dataxapi.media_provider()
    if not dataxapi.enabled(provider):
        provider = next((name for name in ("dataxapi", "okdata") if dataxapi.enabled(name)), provider)
    sql = ("SELECT id,url,cover,plays FROM posts WHERE batch_id=? AND platform='douyin' "
           "AND url<>'' AND (COALESCE(plays,0)<=0 OR COALESCE(cover,'')='')")
    args = (batch_id,)
    if post_ids is not None:
        if not post_ids:
            sql += " AND 0"
        else:
            sql += " AND id IN (" + ",".join("?" for _ in post_ids) + ")"
            args += tuple(post_ids)
    sql += " ORDER BY id DESC"
    rows = db.query(sql + (" LIMIT %d" % limit if limit else ""), args)
    if not rows:
        return {"ok": True, "updated": 0, "queried": 0, "failed": 0,
                "errors": [], "work_errors": {}, "source": provider}

    out_of_credit = {}

    def fetch(operation, work_id, name):
        if name in out_of_credit:
            return None, out_of_credit[name]
        data, error = operation(work_id, provider=name)
        if error and error.split(":", 1)[0] == "HTTP_402":
            out_of_credit[name] = "HTTP_402"
            trace.event("media_provider_out_of_credit", provider=name)
            return None, "HTTP_402"
        return data, error

    def fill_one(row):
        match = re.search(r"/video/(\d+)", row["url"] or "")
        if not match:
            return 0, 0, "NO_VIDEO_ID"
        work_id = match[1]
        metrics, error = None, ""
        if (row.get("plays") or 0) <= 0:
            metrics, error = fetch(dataxapi.metrics, work_id, provider)
            if not (metrics and metrics.get("plays")):
                other_provider = "okdata" if provider == "dataxapi" else "dataxapi"
                if dataxapi.enabled(other_provider):
                    other_metrics, other_error = fetch(dataxapi.metrics, work_id, other_provider)
                    if other_metrics and other_metrics.get("plays"):
                        metrics, error = other_metrics, ""
                    elif not error or trace.is_transient_error(other_error):
                        error = other_error
        covered = 0
        if not row.get("cover"):
            for detail_provider in ("dataxapi", "okdata"):
                if not dataxapi.enabled(detail_provider):
                    continue
                detail, _ = fetch(dataxapi.video, work_id, detail_provider)
                if not detail or detail.get("id") not in (None, work_id):
                    continue
                if detail.get("cover") or detail.get("video_url"):
                    db.execute("UPDATE posts SET cover=COALESCE(NULLIF(?,''),cover), "
                               "video_url=COALESCE(NULLIF(?,''),video_url), "
                               "duration=COALESCE(NULLIF(duration,0),?) WHERE id=?",
                               (detail.get("cover") or "", detail.get("video_url") or "",
                                detail.get("duration") or 0, row["id"]))
                if detail.get("cover"):
                    covered = 1
                    break
        if metrics and (metrics.get("plays") or 0) > 0:
            updated = db.execute_count("UPDATE posts SET plays=? WHERE id=? AND COALESCE(plays,0)<=0",
                                       (int(metrics["plays"]), row["id"]))
            return updated, covered, ""
        return 0, covered, (error or "NO_PLAY_FIELD") if (row.get("plays") or 0) <= 0 else ""

    if len(rows) >= 15:
        from concurrent.futures import ThreadPoolExecutor
        owner = db.active_owner()

        def scoped_fill(row):
            try:
                with db.task_workspace(owner):
                    return fill_one(row)
            finally:
                db.close_connection()

        # 限制同时向中转站发出的请求数，避免大批次挤占连接。
        with ThreadPoolExecutor(max_workers=3) as pool:
            jobs = [trace.submit(pool, scoped_fill, row) for row in rows]
            results = [job.result() for job in jobs]
    else:
        results = [fill_one(row) for row in rows]
    work_errors = {str(row["id"]): result[2] for row, result in zip(rows, results) if result[2]}
    return {"ok": True, "updated": sum(item[0] for item in results), "covers": sum(item[1] for item in results),
            "queried": len(rows), "failed": len(work_errors), "errors": list(dict.fromkeys(work_errors.values()))[:3],
            "work_errors": work_errors, "source": provider}


def h_fill_plays(p):
    """用中转站把某个批次缺的播放量补齐（一条视频一次调用）。"""
    from . import dataxapi, relay
    batch_id = _int_param(p, "batch_id", 0, 0, 10 ** 9)
    if not batch_id:
        return {"ok": False, "error": "MISSING_BATCH"}, "", "NO_SOURCE"
    summary = None
    # DataXAPI metrics 给的是真实播放量（$0.002/条），比中转站估算准
    if not db.one("SELECT id FROM batches WHERE id=? AND owner_account_id=?", (batch_id, db.active_owner())):
        return {"task_failed": True}, "", "批次不存在或不属于当前工作区。"
    limit = _int_param(p, "limit", 0, 0, 5000)
    fallback = any(dataxapi.enabled(name) for name in ("dataxapi", "okdata")) and db.get_setting("dataxapi_fill_plays", "1") == "1"
    targets = _transcription_post_ids(p.get("_recovery_targets"))
    if targets is not None and not fallback:
        return {"ok": False, "batch_id": batch_id, "error": "RELAY_DISABLED"}, "", "补采中转站已停用"
    summary = (_fill_plays_dataxapi(batch_id, limit, post_ids=targets) if fallback
               else relay.fill_batch_plays(batch_id, limit=limit))
    if not summary.get("ok"):
        return {"ok": False, "error": summary.get("error") or "RELAY_FAILED",
                "batch_id": batch_id}, "", "COLLECT_FAILED"
    note = "播放量与封面补齐：播放量 %d 条、封面 %d 条（共 %d 条检查）" % (
        summary["updated"], summary.get("covers") or 0, summary["queried"])
    if summary.get("failed"):
        error_note = "、".join(summary.get("errors") or [])[:60]
        note += "，%d 条未补齐%s" % (summary["failed"], ("（" + error_note + "）") if error_note else "")
    if summary.get("breaker_skipped"):
        note += "，有作品因中转站暂不可用而未处理"
    return {"ok": True, "batch_id": batch_id, "relay": summary,
            "task_failed": bool(summary.get("failed") or summary.get("breaker_skipped"))}, "", note


def h_relay_search(p):
    """浏览器被拦时，用中转站的搜索接口整批兜底。"""
    from . import relay
    keyword = (p.get("keyword") or "").strip()
    limit = _int_param(p, "limit", 100, 1, 500)
    if not keyword:
        return {"ok": False, "error": "MISSING_KEYWORD"}, "", "NO_SOURCE"
    found = relay.search(keyword, limit=limit)
    if not found.get("ok"):
        return {"ok": False, "error": found.get("error") or "RELAY_SEARCH_FAILED"}, "", "COLLECT_FAILED"
    rows = found.get("rows") or []
    if not rows:
        return {"ok": False, "error": "RELAY_EMPTY"}, "", "EMPTY"
    ing = collectors.ingest_capture(rows, [], source="relay", keyword=keyword,
                                    platform="douyin")
    note = "中转站兜底：%s · 入库 %d 条" % (keyword, ing.get("inserted_posts", 0))
    return {"ok": True, "batch_id": ing.get("batch_id"), "rows": len(rows),
            "columns": list(rows[0].keys())}, "relay", note


def h_batch_media(p):
    from . import media

    batch_id = _int_param(p, "batch_id", 0, 0, 10**9)
    if not db.one("SELECT id FROM batches WHERE id=? AND owner_account_id=?", (batch_id, db.active_owner())):
        return {"task_failed": True}, "", "批次不存在或不属于当前工作区。"
    download_limit = _int_param(p, "download_limit", 0, 0, 500)
    transcribe_limit = _int_param(p, "transcribe_limit", 0, 0, 500)
    notes, failed = [], False
    transcribe_result = {}
    download_failed = False
    retry_targets = _transcription_post_ids(p.get("_recovery_targets"))
    download_targets = _transcription_post_ids(p.get("_recovery_download_targets"))
    download_result = {}
    if download_limit and (retry_targets is None or download_targets):
        _task_stage(p, "正在恢复视频下载" if download_targets is not None else "正在保存视频文件")
        options = {"post_ids": download_targets, "refresh_links": True} if download_targets is not None else {}
        d = media.download_batch(batch_id, download_limit, include_images=p.get("include_images") is True, **options)
        download_result = d
        notes.append("本次保存媒体 %d/%d 条" % (d["ok"], d["total"]))
        if d["errors"]:
            notes.append("下载失败：" + "；".join(d["errors"][:2]))
        download_failed = failed = bool(d["fail"])
    if transcribe_limit and (retry_targets is None or retry_targets):
        _task_stage(p, "正在恢复口播转写" if retry_targets is not None else "正在转写口播")
        workers = _int_param(p, "transcribe_workers", _default_transcribe_workers(), 1, 10)
        targets = retry_targets if retry_targets is not None else _transcription_post_ids(p.get("transcribe_post_ids"))
        options = {"post_ids": targets} if targets is not None else {}
        t = media.transcribe_batch(batch_id, transcribe_limit, fetch_missing=True, workers=workers,
                                   refresh_links=retry_targets is not None or p.get("refresh_links") is True, **options)
        transcribe_result = t
        notes.append(t["note"])
        failed |= bool(t["fail"])
    note = "。".join(notes) or "没有待处理的视频。"
    return _text("视频保存与转写", note, {"batch_id": batch_id, "task_failed": failed,
                                        "transcription": transcribe_result, "download": download_result,
                                        "download_failed": download_failed}), "", note


def h_batch_comments(p):
    """后台补齐某个批次的评论样本（由采集任务自动排队，也可手动重跑）。"""
    batch_id = _int_param(p, "batch_id", 0, 0, 10 ** 9)
    if not batch_id:
        return {"ok": False, "error": "MISSING_BATCH"}, "", "NO_SOURCE"
    edge = db.one("SELECT id FROM batches WHERE id=? AND owner_account_id=?",
                  (batch_id, db.active_owner()))
    if not edge:
        return {"ok": False, "error": "批次不存在或不属于当前工作区"}, "", "NO_SOURCE"
    summary = _collect_batch_comments(batch_id, db.active_owner(), p.get("_run_id"))
    if not summary:
        message = "当前批次没有可采集的作品，或评论采集尚未启用。"
        return _text("未运行评论采集", message, {"batch_id": batch_id, "skipped": True}), "", message
    pending = summary["targets"] - summary["full"] - summary["exhausted"]
    note = "评论补齐：%d/%d 个作品已满 20 条，%d 个作品没有足够的评论。" % (
        summary["full"], summary["targets"], summary["exhausted"])
    if pending:
        note += " %d 个作品待补采。" % pending
    if summary.get("error"):
        note += " 已检查 %d 个作品，%s：%s。" % (
            summary["attempted"], "采集暂停" if summary.get("paused") else "部分失败",
            summary["error"])
    return {"ok": True, "batch_id": batch_id, "comments": summary, "task_failed": pending > 0}, "", note


def h_multi_extract(p):
    if p.get("platform") not in (None, "", "douyin"):
        return _text("多条提取", "仅支持导入抖音作品。", {"task_failed": True}), "rule", "UNSUPPORTED_PLATFORM"
    rows, fmt = collectors.parse_paste(p.get("text", ""), douyin_input=True)
    limit = max(1, min(int(p.get("limit") or 20), 500))
    resume_id = _int_param(p, "_resume_multi_batch", 0, 0, 10**9)
    owner = db.active_owner()
    if resume_id and not db.one("SELECT id FROM batches WHERE id=? AND owner_account_id=? AND kind='normal'",
                                (resume_id, owner)):
        return _text("多条提取", "原批次不存在或不属于当前工作区。", {"task_failed": True}), "rule", "NO_SOURCE"
    seen, unique = set(), []
    for r in rows:
        k = r.get("url") or r.get("title")
        if not k or k in seen:
            continue
        seen.add(k)
        unique.append(r)
        if len(unique) >= limit:
            break
    if fmt == "urls" and unique:
        from . import addresspool, browser, crawl_fleet, dataxapi, tikhub_search
        work_links, media_links, failures = {}, {}, []
        for item in unique:
            link = douyin_links.first(item["url"])
            if not link:
                failures.append({"url": item["url"], "error": "没有识别到抖音作品或播放地址"})
                continue
            if len(unique) <= 4:
                link = douyin_links.resolve_share(link)
            if link.kind == "media":
                media_links[link.url] = {"url": link.url, "title": "抖音视频直链",
                                         "video_url": link.url, "content_type": "video"}
            else:
                work_links.setdefault(link.url, link.item_id)
        urls = list(work_links)
        requested = len(urls) + len(media_links) + len(failures)
        # 中转站不只有 TikHub：DataXAPI / OKData 能按作品 ID 取详情时也应该直接走，
        # 否则浏览器一被滑块验证拦住，整批链接就全部导不进来。
        gateway_ready = any(dataxapi.enabled(name) for name in ("dataxapi", "okdata"))
        can_relay = (db.get_setting("collector_mode", "cdp") != "off"
                     and bool(urls) and all(work_links.values())
                     and (tikhub_search.enabled() or gateway_ready))
        pool_stats = addresspool.stats()
        pool_ready = bool(pool_stats["config"]["enabled"]) and int(pool_stats["counts"]["usable"]) >= 1
        def save_capture(rows, source):
            if not resume_id:
                return collectors.ingest_capture(rows, [], source=source, batch_name="多条视频采集")
            try:
                _, inserted, updated = collectors.import_posts(
                    [collectors.normalize_row(row) for row in rows], batch_id=resume_id,
                    existing_owner=owner, existing_kind="normal")
            except LookupError:
                return {}
            return {"batch_id": resume_id, "inserted_posts": inserted, "updated_posts": updated}

        if not urls:
            r = {"ok": bool(media_links), "rows": 0, "source": "paste",
                 "error": "没有识别到可导入的抖音作品"}
        elif can_relay:
            # 只要还有可用的中转站就全交给中转站：TikHub 优先，TikHub 不可用时
            # DataXAPI / OKData 直接接替。这里刻意不再先开浏览器，避免详情页滑块验证。
            rows = []
            sources = []
            for url, item_id in work_links.items():
                detail, error, provider = None, "", ""
                if tikhub_search.enabled():
                    detail, error = tikhub_search.video_detail(item_id)
                    provider = "tikhub"
                if error or not detail:
                    for provider in dict.fromkeys((dataxapi.media_provider(), "dataxapi", "okdata")):
                        if dataxapi.enabled(provider):
                            detail, error = dataxapi.video(item_id, provider=provider)
                            if detail and not error and detail.get("id") == item_id:
                                break
                            detail = None
                if detail and not error:
                    rows.append(detail)
                    sources.append(provider)
                else:
                    failures.append({"url": url, "error": "未取得作品详情"})
            source = "+".join(dict.fromkeys(sources))
            r = {"ok": bool(rows), "rows": len(rows), "source": source,
                 "error": "未取得作品详情", "ingest": save_capture(rows, source) if rows else {}}
        elif pool_ready and len(urls) > 2:
            # 地址池开着：链接切成几份、每份换一个出口地址同时跑，别让 100 条链接排一队。
            fleet = crawl_fleet.run_details(
                urls, workers=min(6, int(pool_stats["counts"]["usable"])),
                on_progress=lambda done, total, kept: _task_stage(
                    p, "地址池并发提取 · 分片 %d/%d 完成，已取得 %d/%d 条" % (done, total, kept, len(urls))))
            r = {"ok": fleet["ok"], "rows": len(fleet["rows"]), "raw_rows": fleet["rows"],
                 "failures": fleet["failures"], "requested": len(urls),
                 "pool_used": True, "pool_shards": len(fleet["shards"])}
            if r["ok"]:
                try:
                    r["ingest"] = save_capture(fleet["rows"], "cdp")
                except (ValueError, OSError, sqlite3.Error) as exc:
                    r.update(ok=False, ingest_error=str(exc))
        else:
            r = browser.collect(mode="batch_details", limit=len(urls),
                                timeout=max(30, len(urls) * 15 + 20),
                                batch_name="多条视频采集",
                                do_ingest=not resume_id,
                                extra={"urls": urls})
            if resume_id and r.get("raw_rows"):
                r["ingest"] = save_capture(r["raw_rows"], "cdp")
        failures.extend(r.get("failures") or [])
        if not r.get("ok") and urls and not r.get("rows") and not r.get("failures"):
            failures.extend({"url": url, "error": r.get("error") or "未取得作品详情"} for url in urls)
        if media_links:
            ing = r.get("ingest") or {}
            if ing.get("batch_id"):
                options = {"existing_owner": owner, "existing_kind": "normal"} if resume_id else {}
                try:
                    _, inserted, updated = collectors.import_posts(
                        list(media_links.values()), batch_id=ing["batch_id"], **options)
                    ing["inserted_posts"] = ing.get("inserted_posts", 0) + inserted
                    ing["updated_posts"] = ing.get("updated_posts", 0) + updated
                except LookupError:
                    ing = {}
            else:
                ing = save_capture(list(media_links.values()), "paste")
            r.update(ok=True, rows=(r.get("rows") or 0) + len(media_links), ingest=ing)
        failed_links = list(dict.fromkeys(link.url for failure in failures if isinstance(failure, dict)
                                         and (link := douyin_links.first(failure.get("url")))))
        stats = {"请求": requested, "实收": r.get("rows", 0), "失败": len(failures),
                 **({"分片": r.get("pool_shards")} if r.get("pool_used") else {})}
        if resume_id and r.get("rows") and not (r.get("ingest") or {}).get("batch_id"):
            return _text("多条提取", "补采期间原批次已删除，未保存本次结果。",
                         {"task_failed": True}), "rule", "NO_SOURCE"
        if not r.get("ok"):
            failure_codes = {item.get("error") for item in failures if isinstance(item, dict)}
            if failure_codes & {"CAPTCHA_REQUIRED", "LOGIN_REQUIRED"}:
                reason = ("抖音要求完成滑块验证，浏览器采集被暂停。请在「打开登录浏览器」里完成一次验证后重试，"
                          "或启用 TikHub / DataXAPI 作为数据源直接取详情")
            else:
                reason = "%s %s" % (r.get("error") or r.get("ingest_error") or "UNKNOWN", r.get("hint", ""))
            return _text("多条提取", "采集未完成：" + reason.strip(),
                         {"task_failed": True, "batch_id": resume_id or None, "failed_links": failed_links,
                          "stats": stats}), "cdp", "COLLECT_FAILED"
        ing = r.get("ingest") or {}
        msg = "请求 %d 条，导入 %d 条素材；新增 %d 条，更新 %d 条。" % (requested, r.get("rows", 0), ing.get("inserted_posts", 0), ing.get("updated_posts", 0))
        if media_links:
            msg += "\n含 %d 条播放直链。直链记录不含作品详情，加载时会读取视频。" % len(media_links)
        if failures:
            msg += "\n未取得：\n" + "\n".join("%s：%s" % (x.get("url", ""), x.get("error", "")) for x in failures)
        if r.get("pool_used"):
            msg += "\n地址池并发：%d 个分片同时提取（地址池 %s）。" % (
                r.get("pool_shards") or 0, addresspool.summary_text())
        return _text("多条提取", msg, {"batch_id": ing.get("batch_id"), "batch_count": r.get("rows", 0),
                                      "failed_links": failed_links, "stats": stats}), r.get("source", "cdp"), ("数据源：" + r.get("source", "抖音浏览器实时采集")) if r.get("rows") else "COLLECT_FAILED"
    if not unique:
        return _text("多条提取", "没有识别到可导入的作品，请检查链接或表格列。"), "rule", "EMPTY"
    accepted = []
    for row in unique:
        url = row.get("url") or row.get("video_url")
        link = douyin_links.first(url)
        if url and not link:
            continue
        if link:
            row["url"] = link.url
            if link.kind == "media":
                row["video_url"] = link.url
                row.setdefault("content_type", "video")
        accepted.append(row)
    skipped = len(unique) - len(accepted)
    if not accepted:
        return _text("多条提取", "表格或 JSON 中没有可导入的抖音作品。",
                     {"task_failed": True}), "rule", "UNSUPPORTED_PLATFORM"
    saved = collectors.ingest_capture(accepted, [], source="paste", batch_name="抖音素材导入")
    n, upd = saved["inserted_posts"], saved["updated_posts"]
    note = "识别格式：%s；去重后入库 %d 条作品。" % (fmt, n)
    if skipped:
        note += " 已跳过 %d 条非抖音链接。" % skipped
    return _text("多条提取", note,
        {"batch_id": saved["batch_id"], "batch_count": n,
         "stats": {"format": fmt, "parsed": len(rows), "inserted": n,
                   "updated": upd, "skipped": skipped}}), "rule", ""


def h_account_posts(p):
    from . import accounts as acc_mod
    from . import browser
    homepage = (p.get("homepage") or "").strip()
    if not homepage and not (p.get("account_name") or "").strip():
        current = acc_mod.get(db.active_owner()) or {}
        homepage = current.get("homepage") or ""
    limit = 1000 if p.get("scope") == "全部作品" else max(1, min(int(p.get("limit") or 50), 1000))
    name = (p.get("account_name") or "").strip() or "未命名账号"
    rows, err = [], ""
    diagnostics = []
    login_required = False
    if not homepage and not (p.get("account_name") or "").strip():
        return _text("账号作品", "请先绑定当前账号，或填写要采集的账号主页链接或账号名。"), "rule", "EMPTY"

    # 有主页 sec_uid 时走账号同步：一次拿回主页资料（粉丝/获赞/作品数）+ 作品 + 快照，
    # 这样任务结果和「运营资料」「仪表盘」用的是同一份真实数据。
    if db.get_setting("collector_mode", "cdp") == "cdp" and acc_mod._sec_uid(homepage):
        r = acc_mod.sync(0, homepage, limit)
        if r.get("ok"):
            a = r["account"]
            post = r["posts"]
            saved_count = post["inserted"] + post["updated"]
            return _text("账号作品",
                         "同步完成：%s（抖音号 %s）\n粉丝 %s · 主页获赞 %s · 主页作品 %s 条\n"
                         "本次目标 %d 条，入库 %d 条（新增 %d / 更新 %d）\n"
                         "数据同步于 %s，用时 %.1fs。" % (
                             a["nickname"], a.get("unique_id") or "—",
                             a["followers_text"], a["total_likes_text"], a["aweme_count_text"],
                             limit, saved_count, post["inserted"], post["updated"],
                             (a.get("last_sync_at") or "").replace("T", " ")[:19],
                             r.get("elapsed_ms", 0) / 1000.0),
                         {"batch_id": r.get("batch_id"), "batch_count": saved_count,
                          "stats": {"inserted": post["inserted"], "updated": post["updated"],
                                    "account_id": a["id"], "followers": a["followers"],
                                    "engine": "CDP + 主页接口"}}), "cdp", r.get("note", "")
        diagnostics.append("账号同步失败：%s %s" % (r.get("error", ""), r.get("hint", "")))

    if db.get_setting("collector_mode", "cdp") == "cdp":
        r = browser.collect(mode="account_posts", url=homepage, limit=limit,
                            account_name=name, platform="douyin")
        if r.get("ok"):
            ins = (r.get("ingest") or {}).get("inserted_posts", 0)
            diagnostics.append(
                "CDP：捕获 %d 个接口响应，解析 %d 条作品，入库 %d 条，耗时 %.1fs" % (
                    r.get("captured_responses", 0), r.get("rows", 0), ins,
                    r.get("elapsed_ms", 0) / 1000.0))
            if ins:
                return _text("账号作品",
                             "真实采集完成，入库 %d 条作品。\n%s\n\n明细可在「素材仪表盘」查看。"
                             % (ins, "；".join(diagnostics)),
                             {"batch_id": (r.get("ingest") or {}).get("batch_id"),
                              "stats": {"inserted": ins, "captured": r.get("captured_responses", 0),
                                        "engine": "CDP"}}), "cdp", r.get("note", "")
            if r.get("login_required"):
                login_required = True
                diagnostics.append("抖音未登录，作品列表接口未触发：%s" % r.get("note", ""))
        else:
            diagnostics.append("CDP 未启动：%s %s" % (r.get("error", ""), r.get("hint", "")))

    endpoint = db.get_setting("collector_endpoint", "").strip()
    if endpoint:
        rows, err = collectors.fetch_endpoint(endpoint, {
            "type": "account_posts", "url": homepage, "limit": limit})
        if err:
            diagnostics.append("HTTP 端点：%s" % err)
    if not rows and p.get("use_cookie"):
        rows, err = collectors.douyin_via_cookie(
            homepage, db.get_setting("douyin_cookie", ""), limit)
        if err:
            diagnostics.append("Cookie 直连：%s" % err)
    if rows:
        saved = collectors.ingest_capture(rows, [], source="endpoint" if endpoint else "douyin-cookie",
                                          source_url=homepage, account_name=name, kind="account_posts")
        aid, n, upd = saved["account_id"], saved["inserted_posts"], saved["updated_posts"]
        return _text("账号作品", "采集 %d 条作品（新增 %d / 更新 %d），账号 #%d。\n%s" % (
            n + upd, n, upd, aid, "；".join(diagnostics)),
            {"batch_id": saved["batch_id"], "stats": {"inserted": n, "updated": upd, "account_id": aid}}), "rule", ""

    out = _text("账号作品",
                "真实采集未拿到数据。\n\n诊断：\n- " + "\n- ".join(diagnostics or ["未配置任何数据源"])
                + "\n\n处理顺序：CDP 真实浏览器 → 自定义 HTTP 端点 → Cookie 直连。"
                  "\n若长期为 0，先在「连接设置 → 采集」点「打开登录浏览器」登录一次，再重试；"
                  "平台风控或路由变更时可用「多条提取」粘贴 CSV/JSON 兜底。",
                {"stats": {"inserted": 0}})
    if login_required:
        out["notice"] = {
            "level": "error",
            "title": "抖音未登录 · 作品列表取不到",
            "body": "抖音只在登录后下发账号作品列表。请先扫码登录，再重试采集。",
            "action": "login",
            "action_label": "打开抖音登录浏览器",
        }
    return out, "cdp", "NO_LIVE_DATA"


SOURCE_LABELS = {"cdp": "抖音站内搜索", "endpoint": "配置的数据源", "tikhub": "TikHub",
                 "redfox": "红狐 RedFox", "okdata": "OKData", "dataxapi": "DataXAPI",
                 "mixed": "多来源", "saved": "原批次"}


def h_keyword_search(p):
    """关键词搜索：一个或一批关键词、带筛选，可走出口地址池并发采集。"""
    import time as _time
    from datetime import datetime, timedelta, timezone
    from urllib.parse import quote
    from . import addresspool, batches, browser, crawl_fleet, dataxapi, hot_match, tikhub_search

    keyword = " ".join(str(p.get("keyword") or "").split())
    entered = [word.strip() for word in re.split(r"[,，;；\n]+", str(p.get("keywords") or "")) if word.strip()]
    if not keyword:
        if entered:
            keyword = entered.pop(0)
        else:
            from .profiles import active_context
            keyword = next(iter(active_context().get("search_focus", [])), "")
    if not hot_match._comparable(keyword):
        return _text("关键词搜索", "请输入包含文字或数字的关键词。"), "rule", "EMPTY"
    # 批量关键词：每个词单独搜，结果合并去重；每个词用自己的分词做标题命中判断，
    # 不能拿 A 的词去要求 B 的结果。
    extra_keywords = []
    for chunk in entered:
        chunk = " ".join(chunk.split())
        if chunk and chunk != keyword and chunk not in extra_keywords:
            extra_keywords.append(chunk)
    limit = _int_param(p, "limit", 20, 1, 500)
    options = {key: p.get(key) for key in ("publish_time", "content_type", "duration")}
    options["content_type"] = options["content_type"] or "只要视频"
    sort = p.get("sort") or "综合排序"
    options.update(sort=sort,
                   min_likes=_int_param(p, "min_likes", 0, 0, 10**9),
                   match_title=p.get("match_title", False))
    source_seconds = {}

    def timed(source, call, *args, **kwargs):
        _task_stage(p, source + " · 开始取数")
        trace.event("route_selected", provider=source, operation="关键词搜索")
        start = _time.monotonic()
        try:
            return call(*args, **kwargs)
        finally:
            elapsed = _time.monotonic() - start
            source_seconds[source] = source_seconds.get(source, 0) + elapsed
            _task_stage(p, "%s · 本次调用耗时 %.1f 秒" % (source, elapsed))

    def source_timing():
        return " · ".join("%s %.1f 秒" % (name, seconds) for name, seconds in source_seconds.items())

    def provider_failure(name, error, can_switch=False):
        code = str(error).split(":", 1)[0].strip()
        code = code if re.fullmatch(r"(?:HTTP_[1-5]\d{2}|DISABLED|NETWORK)", code) else "UPSTREAM_ERROR"
        reason = {"DISABLED": "未启用", "HTTP_401": "鉴权失败", "HTTP_402": "余额或可用额度不足",
                  "HTTP_403": "没有接口权限", "HTTP_404": "搜索接口不可用",
                  "HTTP_429": "请求受限", "NETWORK": "网络请求失败"}.get(code, "请求失败")
        trace.event("search_provider_error", provider=name, error=code)
        slow = can_switch and trace.is_transient_error(error)
        return ("%s（%s）" % (reason, code) + ("，切换到备用来源" if slow else "")), slow or code in {
            "DISABLED", "HTTP_401", "HTTP_402", "HTTP_403", "HTTP_404", "HTTP_429",
        }
    days = {"最近一天": 1, "最近一周": 7, "最近一个月": 30, "最近三个月": 90, "最近半年": 180}
    ranges = {"1分钟以内": (0, 60), "1-5分钟": (60, 300), "5分钟以上": (300, float("inf"))}
    # 采集时效上限：任何搜索类采集都不收超过 N 天的作品（默认 6 个月，可在连接设置里改）。
    # 这样「不限时间」也不会把两三年前的爆款翻出来，同时保留用户主动选更短窗口的自由。
    cap_days = _int_param({"cap": db.get_setting("search_max_age_days", "180")}, "cap", 180, 7, 3650)
    wanted_days = days.get(options["publish_time"])
    max_age = cap_days if not wanted_days else min(wanted_days, cap_days)
    if wanted_days != max_age or not wanted_days:
        # 反推一个平台支持的窗口标签给搜索页，实际精确边界仍由本地 max_age 判定
        label_windows = [(1, "最近一天"), (7, "最近一周"), (30, "最近一个月"),
                         (90, "最近三个月"), (180, "最近半年")]
        options["publish_time"] = next(
            (label for value, label in label_windows if value >= max_age),
            label_windows[-1][1])
    duration = ranges.get(options["duration"])
    try:
        lower, upper = (float(p.get(key) or 0) for key in ("min_duration_seconds", "max_duration_seconds"))
        if not (0 <= lower <= 86400 and 0 <= upper <= 86400) or (upper and lower > upper):
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        return _text("关键词搜索", "时长请填写 0 至 86400 秒，最短时长不能超过最长时长。",
                     {"task_failed": True}), "rule", "INVALID_DURATION"
    if (lower or upper or duration) and options["content_type"] == "只要图文":
        return _text("关键词搜索", "图文没有视频时长，请改选视频或清除时长筛选。",
                     {"task_failed": True}), "rule", "INVALID_DURATION_TYPE"
    if lower or upper:
        duration = None
        options.update(duration="不限时长", min_duration_seconds=lower, max_duration_seconds=upper)
    if duration or lower or upper:
        options["content_type"] = "只要视频"
    options["require_publish_time"] = bool(wanted_days)
    now = datetime.now(timezone.utc)
    earliest = now - timedelta(days=max_age)
    selected, sources, diagnostics = {}, [], []
    resume_id = _int_param(p, "_resume_keyword_batch", 0, 0, 10**9)
    resume_batch = db.one("SELECT created_at FROM batches WHERE id=? AND owner_account_id=? AND kind='keyword_search'",
                          (resume_id, db.active_owner())) if resume_id else None
    if resume_id and not resume_batch:
        return _text("关键词搜索", "原采集批次已删除或不属于当前工作区。",
                     {"task_failed": True}), "rule", "NO_SOURCE"
    candidates = {}
    saved_ids = set()
    saved_earliest = ((hot_match.publication_time(resume_batch["created_at"]) or now) - timedelta(days=max_age)
                      if resume_batch else earliest)
    by_keyword = {word: {"sources": [], "eligible": set(), "reasons": []} for word in [keyword, *extra_keywords]}
    missing_dates, missing_durations = set(), set()
    origins = {}
    first_result_seconds = None
    started = _time.monotonic()
    missing_play_counts = False
    metrics = ("likes", "comments", "collects", "shares")

    def heat(row):
        return sum(row.get(key) or 0 for key in metrics)

    def published(row):
        return hot_match.publication_time(row.get("publish_at"))

    def words_of(text):
        return [word for word in (hot_match._comparable(part) for part in str(text).split()) if word]

    def track(word, source, reason=""):
        entry = by_keyword[word]
        if source not in entry["sources"]:
            entry["sources"].append(source)
        if reason and reason not in entry["reasons"]:
            entry["reasons"].append(reason)

    def accept(raw, source, word, *, saved=False):
        nonlocal missing_play_counts, first_result_seconds
        terms = words_of(word)
        if not saved:
            track(word, source)
        before = len(selected)
        received_at = datetime.now(timezone.utc)
        for item in raw:
            if not isinstance(item, dict):
                continue
            row = collectors.normalize_row(item)
            url = hot_match.douyin_work_url(row.get("url"))
            if not url:
                continue
            identity = url.rsplit("/", 1)[1]
            title = hot_match._comparable(row.get("title"))
            kind = row.get("content_type") or ("image" if row.get("images") or "/note/" in url else "video")
            if options["match_title"] and not all(word in title for word in terms):
                continue
            if options["content_type"] == "只要视频" and kind != "video":
                continue
            if options["content_type"] == "只要图文" and kind != "image":
                continue
            row["content_type"] = kind
            row["url"] = url
            prior, evidence = candidates.setdefault(identity, ({}, {}))
            stored_evidence = item.get("search_field_sources", {}) if saved else {}
            if not isinstance(stored_evidence, dict):
                stored_evidence = {}
            for field, value in row.items():
                if field == "publish_at":
                    at = published(row)
                    if not at or at > received_at:
                        continue
                if field in {"plays", "duration"} and (not math.isfinite(value) or value <= 0):
                    continue
                if field in collectors.INTERACTION_FIELDS:
                    if field in prior:
                        continue
                elif not value or prior.get(field):
                    continue
                prior[field] = value
                if field in {"plays", "duration", "publish_at"}:
                    stored = stored_evidence.get(field)
                    evidence[field] = stored if isinstance(stored, dict) else {
                        "source": SOURCE_LABELS.get(source, source),
                        "at": "" if saved else received_at.isoformat(),
                    }
            row = {**prior, "search_field_sources": evidence}
            if (row.get("likes") or 0) < options["min_likes"]:
                continue
            seconds, at = row.get("duration") or 0, published(row)
            if duration or lower or upper:
                if seconds <= 0:
                    missing_durations.add(identity)
                    continue
                if duration and not duration[0] < seconds <= duration[1]:
                    continue
                if not lower <= seconds <= (upper or 86400):
                    continue
            if wanted_days and not at:
                missing_dates.add(identity)
                continue
            if at and (at > received_at or at < (saved_earliest if saved or identity in saved_ids else earliest)):
                continue
            if sort == "最多播放" and (row.get("plays") or 0) <= 0:
                missing_play_counts = True
                continue
            by_keyword[word]["eligible"].add(identity)
            if identity not in selected:
                origins[row["url"]] = (word, source)
            selected[identity] = row
            if saved:
                saved_ids.add(identity)
        if len(selected) > before:
            sources.append(source)
            if not saved and first_result_seconds is None:
                first_result_seconds = _time.monotonic() - started
            detail = "已找到 %d/%d 条合格作品，正在核对其余候选" % (min(len(selected), limit), limit)
            if not saved and p.get("_run_id"):
                preview = _table(
                    ["作品", "发布时间", "链接"],
                    [{"作品": row.get("title", ""), "发布时间": row.get("publish_at", ""), "链接": row["url"]}
                     for row in list(selected.values())[:min(8, limit)]],
                    "首批合格候选",
                )
                preview["notice"] = {"level": "info", "title": detail,
                                     "body": "可先打开原作品。最终排序和入库以任务完成后的结果为准。"}
                db.execute("UPDATE task_runs SET detail=?,result_json=? WHERE id=? AND status='running'",
                           (detail, json.dumps({"data": preview}, ensure_ascii=False), p["_run_id"]))
        return len(selected) - before

    if resume_id:
        for stored in batches.batch_posts(resume_id, limit=500):
            try:
                raw = json.loads(stored.get("raw") or "{}")
            except (TypeError, ValueError):
                raw = {}
            raw = raw if isinstance(raw, dict) else {}
            word = raw.get("search_keyword") or keyword
            accept([{**raw, **{key: value for key, value in stored.items() if value}}],
                   raw.get("search_source") or "saved", word if word in by_keyword else keyword, saved=True)
        diagnostics.append("保留原批次，补采前已核对 %d 条符合当前条件的作品" % len(selected))

    # 自动选择首个已配置的数据源。显式选择浏览器时先走站内搜索。
    search_source = (db.get_setting("keyword_search_source", "auto") or "auto").strip()
    adaptive_search = search_source == "auto"
    can_use_tikhub = tikhub_search.enabled()
    if can_use_tikhub and adaptive_search:
        search_source = "tikhub"
        diagnostics.append("抖音搜索优先使用已配置的 TikHub 中转站")
    elif adaptive_search:
        search_source = next((provider for provider in ("dataxapi", "okdata") if dataxapi.enabled(provider)), "cdp")
    gateway_search = search_source in ("tikhub", "okdata", "dataxapi")
    site_enabled = db.get_setting("collector_mode", "cdp") == "cdp"
    # 有备用来源时给每个请求较短的等候时间。单一来源沿用原来的请求上限。
    # 每家各自计时，避免上一个来源超时后吃掉所有备用来源的预算。
    quick_timeout = 18
    source_budget = max(36, min(120, 24 + limit * 2))

    def remaining_timeout(deadline, can_switch):
        remaining = deadline - _time.monotonic()
        if remaining < 1:
            return 0
        return min(quick_timeout if can_switch else dataxapi.TIMEOUT, remaining)

    def external_topup(words, exclude=""):
        api_sort = {"最多点赞": "popular", "最新发布": "latest"}.get(sort, "relevance")
        providers = [(provider, name) for provider, name in (("dataxapi", "DataXAPI"), ("okdata", "OKData"))
                     if provider != exclude and dataxapi.enabled(provider)]
        for index, (provider, name) in enumerate(providers):
            if len(selected) >= limit:
                break
            can_switch = index + 1 < len(providers) or (adaptive_search and site_enabled)
            deadline = _time.monotonic() + (source_budget if can_switch else 240)
            budget = _int_param({"n": db.get_setting(provider + "_max_calls", "4")}, "n", 4, 1, 4)
            before = len(selected)
            for word in words:
                if len(selected) >= limit or budget <= 0 or _time.monotonic() >= deadline:
                    break
                track(word, provider)
                cursor, visited = "", set()
                while len(selected) < limit and budget > 0:
                    call_timeout = remaining_timeout(deadline, can_switch)
                    if not call_timeout:
                        break
                    budget -= 1
                    got, next_cursor, error = timed(name, dataxapi.search, word, cursor=cursor, sort=api_sort,
                                                     provider=provider, timeout=call_timeout)
                    if error:
                        reason, unavailable = provider_failure(name, error, can_switch)
                        track(word, provider, reason)
                        diagnostics.append("%s「%s」：%s" % (name, word, reason))
                        if unavailable:
                            budget = 0
                        break
                    accept(got, provider, word)
                    if not next_cursor or next_cursor in visited:
                        break
                    visited.add(next_cursor)
                    cursor = next_cursor
            diagnostics.append("%s 补采新增 %d 条" % (name, len(selected) - before))
    dataxapi_budget_exhausted = False
    dataxapi_blocked = False
    # 用户选的时间窗要翻转成接口参数，否则综合排序会给出几个月前的老视频。
    # 接口只有 day / week / half_year 三档，所以按「最近的优先」排序后再本地精筛。
    WINDOW_PLANS = {
        "最近一天": ["day", "week"],
        "最近一周": ["week", "day"],
        "最近一个月": ["week", "half_year"],
        "最近三个月": ["half_year", "week"],
        "最近半年": ["half_year", "week"],
    }
    api_windows = WINDOW_PLANS.get(options["publish_time"], ["half_year", "week"])
    if search_source == "okdata" and len(selected) < limit:
        if not dataxapi.enabled("okdata"):
            return (_text("关键词搜索", "数据源设置成了 OKData，但连接设置里没有 OKData Key。"),
                    "rule", "NO_SOURCE")
        OK_SORTS = {"综合排序": "relevance", "最新发布": "latest", "最多点赞": "most_liked"}
        ok_sort = OK_SORTS.get(sort, "relevance")
        diagnostics.append("数据源：OKData（按次计费，约 $0.02/7 条；排序 %s）" % sort)
        can_switch = adaptive_search and site_enabled
        deadline = _time.monotonic() + (source_budget if can_switch else 240)
        budget = _int_param({"n": db.get_setting("okdata_max_calls", "8")}, "n", 8, 1, 30)
        for word in [keyword, *extra_keywords]:
            if len(selected) >= limit or budget <= 0 or _time.monotonic() >= deadline:
                break
            track(word, "okdata")
            cursor, visited = "", set()
            while (len(selected) < limit and budget > 0 and cursor not in visited
                   and _time.monotonic() < deadline):
                visited.add(cursor)
                call_timeout = remaining_timeout(deadline, can_switch)
                if not call_timeout:
                    break
                got, cursor, error = timed("OKData", dataxapi.search, word, cursor=cursor, sort=ok_sort,
                                                     provider="okdata", timeout=call_timeout)
                budget -= 1
                if error:
                    reason, unavailable = provider_failure("OKData", error, can_switch)
                    track(word, "okdata", reason)
                    diagnostics.append("OKData「%s」：%s" % (word, reason))
                    if unavailable:
                        budget = 0
                    break
                if not got:
                    break
                accept(got, "okdata", word)
                _task_stage(p, "OKData 搜索 · 已收录 %d/%d 条符合条件的作品"
                            % (min(len(selected), limit), limit))
                if not cursor:
                    break
            diagnostics.append("OKData「%s」累计 %d 条" % (word, len(selected)))

    if search_source == "tikhub" and len(selected) < limit:
        if not tikhub_search.enabled():
            return (_text("关键词搜索", "数据源设置成了 TikHub，但连接设置里没有可用的 TikHub Key。"), "rule", "NO_SOURCE")
        diagnostics.append("数据源：TikHub（按次计费，单次约 $0.0072）")
        result = {}
        can_switch = ((adaptive_search and site_enabled)
                      or any(dataxapi.enabled(name) for name in ("dataxapi", "okdata")))
        deadline = _time.monotonic() + (source_budget if can_switch else 240)
        for word in [keyword, *extra_keywords]:
            if len(selected) >= limit or _time.monotonic() >= deadline:
                break
            def accept_page(items, word=word):
                accept(items, "tikhub", word)
                _task_stage(p, "TikHub 搜索 · 已收录 %d/%d 条符合条件的作品"
                            % (min(len(selected), limit), limit))
                return len(selected) >= limit

            # 每个关键词最多 6 页，避免查询长时间没有结果。
            track(word, "tikhub")
            result = timed("TikHub", tikhub_search.videos, word, options, limit, page_budget=6,
                                          on_page=accept_page, deadline=deadline)
            diagnostics.append("TikHub「%s」读取 %d 页、%d 条候选%s"
                               % (word, result["pages"], result["seen"],
                                  "，" + tikhub_search.failure_text(result["error"])
                                  if result["error"] else ""))
            track(word, "tikhub", "数据源请求失败" if result["error"] else "")
            if result["error"]:
                break
        # 标题筛选在本地执行，重复向相同接口翻同一批页不会带来可靠的新候选。
        # TikHub 没收足时查询其他已配置中转站，每家都有独立的调用上限。
        external_topup([keyword, *extra_keywords])

    if search_source == "dataxapi" and len(selected) < limit:
        if not dataxapi.enabled():
            return (_text("关键词搜索", "数据源设置成了 DataXAPI，但还没填 DataXAPI Key。"
                                      "去「连接设置」补上，或把数据源改回浏览器采集。"), "rule", "NO_SOURCE")
        diagnostics.append("数据源：DataXAPI（按次计费、失败不计费；时间窗 %s）"
                           % (options["publish_time"] or "不限"))
        _budget = max(_int_param({"timeout": db.get_setting("cdp_timeout", "90")},
                                 "timeout", 90, 15, 300), 180)
        can_switch = adaptive_search and (site_enabled or dataxapi.enabled("okdata"))
        deadline = _time.monotonic() + (source_budget if can_switch else _budget)
        pages_done = 0
        requested_pages = set()
        call_budget = _int_param({"n": db.get_setting("dataxapi_max_calls", "6")}, "n", 6, 1, 30)
        narrow_window = options["publish_time"] in ("最近一天", "最近一周", "最近一个月")
        if narrow_window:
            call_budget = min(call_budget, 3)
        diagnostics.append("DataXAPI 单次最多 %d 次调用（约 $%.2f）"
                           % (call_budget, call_budget * 0.02))

        def fetch_dataxapi_word(word):
            nonlocal pages_done, call_budget, dataxapi_blocked
            track(word, "dataxapi")
            windows = list(dict.fromkeys(api_windows + [""]))
            plans = [(window, sort_key) for window in windows for sort_key in dataxapi.SORTS]
            empty_streak = 0
            no_add = 0
            for window, sort_key in plans:
                if (_time.monotonic() >= deadline or call_budget <= 0
                        or len(selected) >= limit or empty_streak >= 3 or no_add >= 4):
                    break
                cursor = ""
                while call_budget > 0:
                    call_timeout = remaining_timeout(deadline, can_switch)
                    if not call_timeout:
                        break
                    request = (word, window, sort_key, cursor)
                    if request in requested_pages:
                        break
                    requested_pages.add(request)
                    got, cursor, error = timed("DataXAPI", dataxapi.search, word, cursor=cursor, sort=sort_key,
                                                         published_within=window, timeout=call_timeout)
                    call_budget -= 1
                    pages_done += 1
                    if error:
                        reason, dataxapi_blocked = provider_failure("DataXAPI", error, can_switch)
                        track(word, "dataxapi", reason)
                        diagnostics.append("DataXAPI「%s/%s%s」：%s"
                                           % (word, sort_key,
                                              "/" + window if window else "", reason))
                        if dataxapi_blocked:
                            call_budget = 0
                        break
                    if not got:
                        empty_streak += 1
                        break
                    added = accept(got, "dataxapi", word) or 0
                    _task_stage(p, "DataXAPI 搜索 · 已收录 %d/%d 条符合条件的作品"
                                % (min(len(selected), limit), limit))
                    # 注意：added==0 只说明这一页被筛选条件挡掉了，
                    # 不代表没有下一页，必须继续翻，否则永远凑不满。
                    empty_streak = 0
                    no_add = 0 if added else no_add + 1
                    if not cursor or len(selected) >= limit or _time.monotonic() >= deadline:
                        break
            diagnostics.append("DataXAPI「%s」取 %d 页，本轮累计 %d 条"
                               % (word, pages_done, len(selected)))
        for word in [keyword, *extra_keywords]:
            if len(selected) >= limit or call_budget <= 0 or _time.monotonic() >= deadline:
                break
            fetch_dataxapi_word(word)

        dataxapi_budget_exhausted = call_budget == 0 and not dataxapi_blocked
        diagnostics.append("DataXAPI 共取 %d 条（%d 次调用，约 $%.3f）"
                           % (len(selected), pages_done, pages_done * 0.02))
        if len(selected) < limit and (adaptive_search or dataxapi_budget_exhausted):
            if dataxapi_budget_exhausted:
                diagnostics.append("DataXAPI 本轮调用预算已用尽")
            external_topup([keyword, *extra_keywords], exclude="dataxapi")

    use_site = (len(selected) < limit and site_enabled
                and (not gateway_search or adaptive_search or dataxapi_budget_exhausted))
    if use_site and gateway_search:
        diagnostics.append("中转站只收录 %d/%d 条，转抖音浏览器补采"
                           % (len(selected), limit))
    use_both_tabs = options["content_type"] not in ("只要视频", "只要图文")
    timeout = _int_param({"timeout": db.get_setting("cdp_timeout", "90")}, "timeout", 90, 15, 300)
    # 目标越大，每个分片要滚的页越多，等待时限也得跟着放长（单次最多 300 秒）。
    search_timeout = max(timeout, 180 if use_both_tabs else 150)
    if gateway_search:
        search_timeout = min(search_timeout, 90)
    if limit > 200:
        search_timeout = max(search_timeout, 300)
    elif limit > 100:
        search_timeout = max(search_timeout, 240)
    collect_extra = {**options, "expand_tabs": use_both_tabs, "search_all_pages": True,
                     "stop_at_search_target": sort == "综合排序" and not use_both_tabs and not extra_keywords,
                     "max_age_days": max_age}
    stop_reasons = {"target_reached": "达到目标", "source_exhausted": "平台结果已到底",
                    "pagination_stalled": "平台未继续返回下一页", "page_budget": "达到单次分页上限",
                    "time_budget": "达到等待时限", "partial_tabs": "部分标签页未扫到底",
                    "no_search_response": "未取得本词搜索响应", "queries_done": "分片跑完",
                    "restricted": "平台请求受限", "login_required": "需要登录"}
    r = {}
    reason = ""

    def direct_collect(word=keyword):
        if browser.search_cooldown_remaining():
            return {"ok": False, "error": "SEARCH_COOLDOWN"}, "抖音搜索处于冷却期"

        found = timed("抖音浏览器", browser.collect, mode="keyword_search", keyword=word, limit=limit,
                                do_ingest=False, timeout=search_timeout, extra=collect_extra)
        # 地址池刚跑完立刻退回直连时，可能撞上「距上次采集不到 20 秒」的全局间隔
        # （自动同步、别的任务也算）。这种等待很短，等掉比直接报失败体面。
        if found.get("error") == "TOO_FREQUENT" and 0 < (found.get("wait_seconds") or 0) <= 25:
            timed("浏览器采集间隔", _time.sleep, min(25, found["wait_seconds"]))
            found = timed("抖音浏览器", browser.collect, mode="keyword_search", keyword=word, limit=limit,
                                    do_ingest=False, timeout=search_timeout, extra=collect_extra)
        accept(found.get("raw_rows") or [], "cdp", word)
        tabs = "、".join({"video": "视频", "general": "综合"}.get(tab, tab)
                         for tab in (found.get("search_tabs") or []))
        why = found.get("hint") or stop_reasons.get(found.get("search_stop")) or found.get("error") or "采集结束"
        track(word, "cdp", why)
        diagnostics.append("抖音站内%s搜索扫描 %d 页，检查 %d 条去重候选，%s" % (
            "「" + tabs + "」" if tabs else "", found.get("search_pages", 0),
            found.get("search_seen", 0), why))
        if sort in ("最多点赞", "最新发布") and not found.get("search_sort_confirmed"):
            diagnostics.append("按已扫描候选重排，平台排序未确认")
        return found, why

    # 出口地址池：开着、且真有可用地址时才会改变采集路线。
    want_pool = p.get("use_pool", True)
    if isinstance(want_pool, str):
        want_pool = want_pool.strip().lower() not in ("0", "false", "off", "")
    pool_stats = addresspool.stats()
    pool_ready = bool(pool_stats["config"]["enabled"]) and int(pool_stats["counts"]["usable"]) > 0
    use_pool = bool(want_pool) and pool_ready and use_site and not (gateway_search and adaptive_search)
    if use_site and want_pool and pool_stats["config"]["enabled"] and not pool_ready:
        # 池开着但一个能用的地址都没有：说清楚为什么改走直连，别让人以为设置没生效
        counts = pool_stats["counts"]
        diagnostics.append("地址池没有可用地址（地址 %d、冷却 %d、下线 %d、停用 %d），本次改走本机直连" % (
            counts.get("total", 0), counts.get("cooling", 0), counts.get("dead", 0),
            counts.get("disabled", 0)))
    # 并发不能只看表单：还要看可用地址数、配置里的并发上限和这台机器的内存（一台无头浏览器约 0.7G）
    wanted_workers = _int_param(p, "workers", int(pool_stats["config"]["concurrency"] or 2), 1, 16)
    workers = max(1, min(wanted_workers, int(pool_stats["counts"]["usable"]) or 1,
                         int(pool_stats["config"]["concurrency"] or 1),
                         crawl_fleet.capacity(wanted_workers)))
    fleet = None
    if len(selected) >= limit:
        use_site = False
    elif use_pool:
        # 只有「综合排序 / 最多点赞 / 最新发布」在抖音侧是不同的查询；
        # 综合互动热度、最多播放是本机重排，拿去做分片只会把同一批结果再抓一遍。
        upstream = {"最多点赞": "likes", "最新发布": "newest"}
        shard_sorts = []
        for candidate in [sort, "最多点赞", "最新发布", "综合排序"]:
            key_name = upstream.get(candidate, "default")
            if key_name in [upstream.get(item, "default") for item in shard_sorts]:
                continue
            shard_sorts.append(candidate)
        # 一两个分片就够的小量采集，别为了凑并发多开浏览器；冲大数量才把排序都用上
        want_shards = max(1, min(len(shard_sorts), -(-limit // 60)))
        # 只按「抖音侧真的不同」的排序拆分片。视频/综合标签页虽然在 cdp.mjs 里支持
        # 强制指定（extra.force_tab），但综合页返回的候选要再被内容类型筛一遍，
        # 实测容易白跑还把好地址判成失败，所以默认不用它凑分片。
        queries = crawl_fleet.plan(keyword, shard_sorts[:want_shards], extra_queries=extra_keywords)
        if queries:
            # 每个分片分到的目标量：按 1.6 倍冗余，并假设「可能有一片被拦掉」，
            # 让剩下任何一片都能把目标兜住（实测 2 片里常有一片返回 0）。
            alive_shards = max(1, len(queries) - 1)
            per_shard = min(400, max(60, int(-(-limit * 1.6 // alive_shards))))
            fleet_started = _time.time()
            fleet = timed("地址池", crawl_fleet.run,
                queries, target=limit, workers=min(workers, len(queries)), attempts=2,
                timeout=search_timeout, limit_per_shard=per_shard,
                base_extra={key: value for key, value in options.items() if key != "sort"}
                | {"expand_tabs": use_both_tabs, "search_all_pages": True},
                on_progress=lambda done, total, kept: _task_stage(
                    p, "地址池并发采集 · 分片 %d/%d 完成，实收 %d/%d 条（已用 %.0f 秒）" % (
                        done, total, kept, limit, _time.time() - fleet_started)))
            grouped = {}
            for row in fleet.get("rows") or []:
                grouped.setdefault(row.get("_query") or keyword, []).append(row)
            for word, items in grouped.items():
                accept(items, "cdp", word)
            shards = fleet.get("shards") or []
            for shard in shards:
                word = shard.get("keyword")
                if word in by_keyword:
                    track(word, "cdp", "分片采集未完成" if shard.get("error") else "")
            shard_text = "、".join("%s·%s%s %d 条" % (
                shard.get("keyword", ""), shard.get("sort", ""),
                {"video": "·视频页", "general": "·综合页"}.get(shard.get("tab") or "", ""),
                shard.get("rows") or 0)
                for shard in shards if shard.get("keyword"))
            diagnostics.append("地址池并发：%d 个分片、%d 个出口并行，每片目标 %d 条（%s）；%s" % (
                len(shards), fleet.get("workers") or 0, per_shard, shard_text or "无分片",
                "已凑到目标条数" if fleet.get("stopped") == "target_reached" else "分片跑完"))
            diagnostics.extend(fleet.get("notes") or [])
            reason = "地址池并发采集结束"
            r = {"search_pages": sum(int(shard.get("pages") or 0) for shard in shards),
                 "search_seen": sum(int(shard.get("seen") or 0) for shard in shards),
                 "captcha_required": any(shard.get("error") == "CAPTCHA_REQUIRED" for shard in shards),
                 "login_required": any(shard.get("error") == "LOGIN_REQUIRED" for shard in shards),
                 "search_stop": fleet.get("stopped") or "", "pool_used": True}
            if not selected and not (tikhub_search.enabled() and r.get('captcha_required')):
                # 配了地址池反而一条没拿到：退回本机直连再试一次，别让兜底能力倒退。
                diagnostics.append("地址池这次没取到作品，改用本机直连重试一次")
                r, reason = direct_collect()
    elif use_site:
        r, reason = direct_collect()

    endpoint = "" if gateway_search else db.get_setting("collector_endpoint", "").strip()
    failed_words = []
    backup_error = ""
    if use_site:
        words = [keyword, *extra_keywords]
        if tikhub_search.browser_failed(r) or (fleet and any(shard.get("error") for shard in fleet.get("shards", []))):
            failed_words.extend(words)
        def browser_blocked(result):
            return (any(result.get(key) for key in ("captcha_required", "login_required", "risk_response"))
                    or result.get("error") in {"CAPTCHA_REQUIRED", "LOGIN_REQUIRED", "RISK_RESPONSE", "SEARCH_COOLDOWN"})

        if fleet is None and not browser_blocked(r):
            for word in extra_keywords:
                if len(selected) >= limit and sort == "综合排序":
                    break
                result, _ = direct_collect(word)
                if tikhub_search.browser_failed(result):
                    failed_words.append(word)
                if browser_blocked(result):
                    r = {**r, **{key: result[key] for key in
                                 ("captcha_required", "login_required", "risk_response", "error") if key in result}}
                    break
        if adaptive_search and len(selected) < limit:
            failed_words.extend(words)
        failed_words = list(dict.fromkeys(failed_words))
    elif endpoint and db.get_setting("collector_mode", "cdp") != "off":
        for word in [keyword, *extra_keywords]:
            if len(selected) >= limit:
                break
            got, error = timed("自定义采集端点", collectors.fetch_endpoint, endpoint, {
                "type": "keyword_search", "keyword": word, "limit": limit, **options})
            accept(got or [], "endpoint", word)
            diagnostics.append("配置的数据源%s" % ("返回 %d 条候选" % len(got) if got else "未取得结果"))
            if error:
                track(word, "endpoint", "数据源请求失败")
                failed_words.append(word)

    backup_pages = backup_seen = 0
    backup_stop = ""
    if (failed_words and not gateway_search and can_use_tikhub and len(selected) < limit):
        _task_stage(p, "原数据源未能完成搜索，正在查询 TikHub")
        deadline = _time.monotonic() + search_timeout
        for word in failed_words:
            def accept_page(items, word=word):
                accept(items, "tikhub", word)
                _task_stage(p, "TikHub 搜索 · 已收录 %d/%d 条符合条件的作品" % (min(len(selected), limit), limit))
                return len(selected) >= limit

            track(word, "tikhub")
            result = timed("TikHub", tikhub_search.videos, word, options, limit, page_budget=None,
                                         on_page=accept_page, deadline=deadline)
            backup_pages += result["pages"]
            backup_seen += result["seen"]
            backup_stop = stop_reasons.get(result["stop"], "")
            track(word, "tikhub", "数据源请求失败" if result["error"] else backup_stop)
            diagnostics.append("TikHub「%s」读取 %d 页、%d 条候选%s" % (
                word, result["pages"], result["seen"], "，" + backup_stop if backup_stop else ""))
            if result["error"]:
                backup_error = tikhub_search.failure_text(result["error"])
                diagnostics.append(backup_error)
                break
            if len(selected) >= limit:
                break

    rows = list(selected.values())
    if sort == "最多播放":
        rows.sort(key=lambda row: row["plays"], reverse=True)
        diagnostics.append("按已提供的播放量排序，播放量缺失的作品不参与")
    elif sort == "综合互动热度":
        rows.sort(key=heat, reverse=True)
        diagnostics.append("热度 = 点赞 + 评论 + 收藏 + 分享")
    elif sort == "最多点赞":
        rows.sort(key=lambda row: row.get("likes") or 0, reverse=True)
    elif options["sort"] == "最新发布":
        rows.sort(key=lambda row: published(row) or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    if saved_ids:
        remaining = max(0, limit - len(saved_ids))
        kept = []
        for row in rows:
            if row["url"].rsplit("/", 1)[1] in saved_ids:
                kept.append(row)
            elif remaining:
                kept.append(row)
                remaining -= 1
        rows = kept
    else:
        rows = rows[:limit]
    engine = "+".join(dict.fromkeys(sources)) or ("cdp" if r else "rule")
    label = " + ".join([keyword] + extra_keywords)
    summary = "按%s，目标 %d 条，收录 %d 条。" % (sort, limit, len(rows))
    bid = resume_id or None
    if rows:
        if not bid:
            bid = batches.create_batch("关键词搜索 · " + label, source=engine, keyword=keyword,
                                       note=summary + "；".join(diagnostics), kind="keyword_search")
        for row in rows:
            row["search_keyword"], row["search_source"] = origins[row["url"]]
        try:
            collectors.import_posts(rows, "douyin", batch_id=bid,
                                    existing_owner=db.active_owner() if resume_id else None)
        except LookupError as error:
            return _text("关键词搜索", str(error), {"task_failed": True}), "rule", "NO_SOURCE"
        if resume_id:
            db.execute("UPDATE batches SET note=? WHERE id=? AND owner_account_id=?",
                       (summary + "；".join(diagnostics), bid, db.active_owner()))
    summary += "；".join(diagnostics)
    columns = ["作品", "时长（秒）", "来源", "播放", "播放口径", "互动热度", "点赞", "评论", "收藏", "分享", "发布时间", "链接"]
    flat = [{"作品": x.get("title", ""), "时长（秒）": x.get("duration") or "未提供",
             "来源": SOURCE_LABELS.get(origins[x["url"]][1], origins[x["url"]][1]),
             "播放": x.get("plays") or "未提供",
             "播放口径": "数据源提供" if x.get("plays") else "未提供",
             "原始播放量": x.get("plays") or 0,
             "互动热度": heat(x), "点赞": x.get("likes", 0), "评论": x.get("comments", 0),
             "收藏": x.get("collects", 0), "分享": x.get("shares", 0),
             "发布时间": x.get("publish_at", ""), "链接": x["url"]} for x in rows]
    res = _table(columns, flat, "关键词搜索 · " + label + " · " + sort)
    res["field_sources"] = {row["url"]: row["search_field_sources"] for row in rows if row["search_field_sources"]}
    res["resumed_batch"] = bool(resume_id)
    if resume_id:
        stats_new = sum(row["url"].rsplit("/", 1)[1] not in saved_ids for row in rows)
    if bid:
        res["work_ids"] = {row["url"]: row["id"]
                           for row in db.query("SELECT id,url FROM posts WHERE batch_id=?", (bid,))}
    stats = {"排序": sort, "目标": limit, "已扫描页": r.get("search_pages", "—"),
             "去重候选": r.get("search_seen", "—"), "实收": len(rows),
             **({"停页原因": reason} if reason else {}),
             "数据源": " + ".join(SOURCE_LABELS.get(source, source)
                                  for source in dict.fromkeys(sources))
                        or ("抖音站内搜索" if use_site else "配置的数据源")}
    if resume_id:
        stats["保留原作品"] = len(saved_ids)
        stats["本轮新收录"] = stats_new
    if first_result_seconds is not None:
        stats["找到首条合格作品"] = "%.1f 秒" % first_result_seconds
    if missing_dates:
        stats["发布时间缺失，未纳入"] = len(missing_dates - selected.keys())
    if missing_durations:
        stats["时长缺失，未纳入"] = len(missing_durations - selected.keys())
    if source_seconds:
        stats["各来源取数耗时"] = source_timing()
    stats["排序范围"] = "保留的原批次作品和本轮新收录作品" if resume_id else "本次采集到的合格候选"
    res["keyword_coverage"] = [{
        "keyword": word, "eligible": len(entry["eligible"]),
        "included": sum(origins[row["url"]][0] == word for row in rows),
        "sources": [SOURCE_LABELS.get(source, source) for source in entry["sources"]],
        "status": "；".join(entry["reasons"]) or ("已查询" if entry["sources"] else
                  "已收足，未查询" if len(rows) >= limit else "未查询"),
    } for word, entry in by_keyword.items()]
    if backup_pages or backup_error:
        stats.update({"TikHub 已扫描页": backup_pages, "TikHub 去重候选": backup_seen,
                      "TikHub 停页原因": backup_error or backup_stop or "采集结束"})
    if fleet is not None:
        stats["地址池"] = addresspool.summary_text()
        stats["分片"] = len(fleet.get("shards") or [])
        stats["出口"] = "；".join(sorted({item.get("address") or ""
                                          for shard in fleet.get("shards") or []
                                          for item in shard.get("attempts") or []} - {""})) or "—"
    if r.get("search_http_status"):
        stats["抖音搜索 HTTP 状态"] = r["search_http_status"]
    evidence = {"captcha_title": "验证码中间页", "verification_text": "页面出现验证提示",
                "login_wall": "页面出现登录提示"}.get(r.get("search_auth_evidence"))
    if evidence:
        stats["页面诊断"] = evidence
    res.update(batch_id=bid, batch_count=len(rows), task_failed=not rows, stats=stats)
    if len(rows) < limit:
        notice = {"level": "warn", "title": "实收 %d / %d 条作品" % (len(rows), limit), "body": summary}
        if r.get("captcha_required"):
            notice.update(title="抖音要求滑块验证 · 搜索被拦下", action="open",
                          action_url="https://www.douyin.com/search/" + quote(keyword) + "?type=video",
                          action_label="打开抖音搜索页")
            if fleet is not None:
                notice["body"] = ("地址池里的出口地址被要求验证（已按地址冷却）。"
                                  "换新地址、等冷却结束，或在登录浏览器里手动过一次验证。\n" + summary)
        elif r.get("login_required"):
            notice.update(action="login", action_label="打开抖音登录浏览器")
            if fleet is not None:
                notice.update(title="地址池浏览器没有登录态",
                              body="地址池采集用的是主 profile 复制过去的 Cookie。先在登录浏览器里登录一次再采集。\n" + summary)
        elif sort == "最多播放" and missing_play_counts and not rows:
            notice.update(title="抖音本次未提供可排序的播放量",
                          body=summary + "。可选择「综合互动热度」或「最多点赞」重新采集。")
        if backup_error and not rows:
            notice["title"] = "原数据源搜索未完成，TikHub 也未取到结果"
        res["notice"] = notice
    return res, engine, summary


def h_video_comments(p):
    from . import browser, dataxapi, media, tikhub_search
    link = douyin_links.resolve_share(douyin_links.first(p.get("url")))
    if link and link.kind == "media":
        return _text("视频评论", "这条是视频播放地址。采评论请粘贴对应作品的分享链接、网页链接或作品 ID。",
                     {"task_failed": True}), "rule", "WORK_LINK_REQUIRED"
    if not link or not link.item_id:
        return _text("视频评论", "请粘贴可定位到具体作品的抖音分享链接、网页链接或作品 ID。",
                     {"task_failed": True}), "rule", "INVALID_WORK_URL"
    url = link.url
    notes = []
    engine = "rule"
    limit = max(1, min(int(p.get("limit") or 100), 1000))

    relay_comments = tikhub_search.enabled() or any(
        dataxapi.enabled(name) for name in ("dataxapi", "okdata"))
    if url and db.get_setting("collector_mode", "cdp") == "cdp" and relay_comments:
        # 有中转站就让中转站取评论，CDP 只在没有可用中转站时才用。
        source = "tikhub" if tikhub_search.enabled() else "gateway"
        result = media.sample_comments(url, limit=limit, source=source)
        notes.append("已读取 %d 条评论%s" % (result["total"], "。" if result["ok"] else "，" + result["error"]))
    elif url and db.get_setting("collector_mode", "cdp") == "cdp":
        r = browser.collect(mode="video_comments", url=url, limit=limit,
                            account_name="", platform="douyin")
        if r.get("ok") and r.get("comments"):
            notes.append("CDP 实时采集：捕获 %d 个响应，取得 %d 条评论，新入库 %d 条" % (
                r.get("captured_responses", 0),
                r.get("comments", 0),
                (r.get("ingest") or {}).get("inserted_comments", 0)))
            if r.get("comments_has_more") == 1:
                notes.append("平台显示还有更多评论，本次可能未采全")
            engine = "cdp"
        elif r.get("ok"):
            if r.get("login_required"):
                notes.append("抖音未登录，评论接口未触发：%s" % r.get("note", ""))
            else:
                notes.append("已登录但未捕获评论接口响应（疑似风控）")
        else:
            notes.append("CDP 不可用：%s" % r.get("error", ""))

    endpoint = (p.get("endpoint") or "").strip() or db.get_setting("collector_endpoint", "").strip()
    if endpoint and url:
        rows, err = collectors.fetch_endpoint(endpoint, {"type": "video_comments", "url": url})
        if rows:
            collectors.import_comments(rows, url)
            notes.append("HTTP 端点入库 %d 条" % len(rows))

    lookup = douyin_links.lookup_urls(link)
    stored = db.query("SELECT * FROM comments WHERE post_url IN (?,?) ORDER BY post_url=? DESC,likes DESC LIMIT ?",
                      (*lookup, url, limit))
    if stored:
        table = [{"评论": c["content"], "用户": c["nickname"], "点赞": c["likes"],
                  "时间": c["publish_at"], "IP": c["ip"]} for c in stored]
        return _table(["评论", "用户", "点赞", "时间", "IP"], table,
                      "视频评论 · %d 条" % len(stored)), engine, "；".join(notes)
    post = db.one("SELECT p.* FROM posts p JOIN batches b ON b.id=p.batch_id "
                  "WHERE p.url=? AND b.owner_account_id=? ORDER BY p.id DESC LIMIT 1",
                  (url, db.active_owner())) if url else None
    if post:
        return _json("视频互动数据", {"标题": post["title"], "点赞": post["likes"],
                                    "评论": post["comments"], "收藏": post["collects"],
                                    "分享": post["shares"], "播放": post["plays"]}), engine, (
            "无评论明细。" + "；".join(notes))
    return _text("视频评论", "未找到该作品，且未捕获评论数据。\n" + "；".join(notes)), engine, "NO_SOURCE"


def _workspace_creators(keyword):
    owner = db.active_owner()
    pattern = "%" + keyword.strip() + "%"
    creators = db.query(
        "SELECT a.*, COALESCE(s.works,0) AS workspace_works, s.avg_likes FROM accounts a "
        "LEFT JOIN (SELECT p.account_id, COUNT(DISTINCT p.url) works, AVG(p.likes) avg_likes "
        "FROM posts p JOIN batches b ON b.id=p.batch_id WHERE b.owner_account_id=? "
        "GROUP BY p.account_id) s ON s.account_id=a.id "
        "WHERE (s.works>0 OR a.id=?) AND (a.nickname LIKE ? OR a.bio LIKE ?) "
        "ORDER BY a.followers DESC, a.id", (owner, owner, pattern, pattern))
    if keyword.strip() or not creators:
        return creators
    from . import account_preferences, profiles
    context = profiles.active_context()
    samples = {}
    for post in db.query("SELECT p.account_id,p.title FROM posts p JOIN batches b ON b.id=p.batch_id "
                         "WHERE b.owner_account_id=? ORDER BY p.id DESC LIMIT 650", (owner,)):
        samples.setdefault(post["account_id"], []).append(post["title"] or "")
    return sorted(creators, key=lambda row: account_preferences.affinity(
        context, " ".join([row["nickname"], row.get("bio") or "", *samples.get(row["id"], [])[:12]])), reverse=True)


def h_find_creator(p):
    from . import dataxapi, profiles, tikhub_search
    keyword = str(p.get("keyword") or "").strip()
    accounts = _workspace_creators(keyword)
    rows = [{"账号": a["nickname"], "平台": a["platform"], "粉丝": a["followers"],
             "作品数": a["workspace_works"], "平均点赞": round(a["avg_likes"] or 0), "主页": a["homepage"]}
            for a in accounts]
    source, note, found = "rule", "范围：当前工作区已采集的博主。", []
    if tikhub_search.enabled():
        keyword = keyword or next(iter(profiles.active_context().get("search_focus", [])), "")
        if keyword:
            found, error = tikhub_search.creators(keyword)
            source = "tikhub"
            note = "数据源：TikHub 抖音用户搜索。" if not error else tikhub_search.failure_text(error)
            if found:
                rows = found
            elif rows:
                note += " 当前显示工作区已保存的匹配账号。"
    if keyword and not found:
        for provider, label in (("dataxapi", "DataXAPI"), ("okdata", "OKData")):
            if not dataxapi.enabled(provider):
                continue
            results, error = dataxapi.search_users(keyword, provider=provider)
            creators = [{"账号": item["name"], "平台": "douyin", "主页": item.get("url") or "",
                         "粉丝": (item.get("metrics") or {}).get("followers"), "平均点赞": "未提供",
                         "作品数": (item.get("metrics") or {}).get("posts")}
                        for item in results if isinstance(item, dict) and item.get("name")]
            if creators:
                rows = creators
                source, note = provider, "数据源：" + label + " 抖音用户搜索。"
                break
            if error:
                note += " " + label + "：" + error
    if keyword and not rows:
        return _text("找博主", note + " 未取得匹配账号。", {"task_failed": True}), source, note
    return _table(["账号", "平台", "粉丝", "作品数", "平均点赞", "主页"], rows, "找博主"), source, note


def h_library_query(p):
    owner = db.active_owner()
    workspace_posts = " FROM posts p JOIN batches b ON b.id=p.batch_id WHERE b.owner_account_id=?"
    counts = db.one("SELECT COUNT(*) posts, COUNT(DISTINCT NULLIF(p.account_id,0)) accounts,"
                    "COUNT(NULLIF(p.transcript,'')) with_text, COUNT(NULLIF(p.url,'')) with_url"
                    + workspace_posts, (owner,))
    reports = db.one("SELECT COUNT(*) c FROM reports r WHERE " + db.REPORT_OWNER_SQL + "=?", (owner,))["c"]
    from . import account_preferences, profiles
    context = profiles.active_context()
    recent = db.query("SELECT p.id,p.title,p.account_id,p.likes,p.comments"
                      + workspace_posts + " ORDER BY p.id DESC LIMIT 180", (owner,))
    recent = sorted(recent, key=lambda row: account_preferences.affinity(context, row["title"]), reverse=True)[:15]
    out = _table(["ID", "标题", "账号ID", "点赞", "评论"],
                 [[r["id"], r["title"], r["account_id"], r["likes"], r["comments"]] for r in recent],
                 "内容库查询")
    posts = counts["posts"]
    out["stats"] = {"作品": posts, "账号": counts["accounts"], "含口播稿": counts["with_text"],
                    "含链接": counts["with_url"], "历史报告": reports,
                    "口播覆盖率": ("%.1f%%" % (counts["with_text"] / posts * 100)) if posts else "0%"}
    return out, "rule", ""


def h_shot_material(p):
    path = (p.get("path") or "").strip().strip('"')
    if not path or not os.path.isfile(path):
        return _text("分镜素材", "视频文件不存在：%s\n\n请填写本地绝对路径（Windows 用反斜杠或正斜杠均可）。" % path), "rule", "FILE_NOT_FOUND"
    return h_shot_analysis({**p, "video_path": path, "with_vision": False,
                            "with_comments": False, "profile_ref": "不使用运营资料"})


def h_refill_transcript(p):
    from . import batches, shotreport

    bid = _int_param(p, "shot_batch_id", 0, 0, 10**9)
    owner = int(db.get_setting("self_account_id", "0") or 0)
    batch = db.one("SELECT id,source_url FROM batches WHERE id=? AND owner_account_id=? AND kind='storyboard'",
                   (bid, owner)) if bid else None
    item = batches.shot_batch(bid) if batch else None
    if bid and (not item or not item["video"]):
        return _text("补提口播", "当前工作区没有这个分镜批次。", {"task_failed": True}), "rule", "NO_SOURCE"
    manual = str(p.get("transcript") or "").strip()
    text, segments = manual, []
    path = (item["video"]["path"] if item else str(p.get("path") or "")).strip().strip('"')
    url = batch["source_url"] if batch else str(p.get("url") or "").strip()
    if not text and path:
        if not os.path.isfile(path):
            return _text("补提口播", "找不到本地视频。可粘贴逐字稿。", {"task_failed": True}), "rule", "FILE_NOT_FOUND"
        info, err = storyboard.probe(path)
        if err or not info.get("has_audio"):
            return _text("补提口播", "视频没有可读取的音轨。可粘贴逐字稿。",
                         {"task_failed": True}), "rule", err or "NO_AUDIO"
        text, segments, err = storyboard.transcribe_details(path)
        if err:
            return _text("补提口播", "语音转写未成功：%s。可粘贴逐字稿。" % err,
                         {"task_failed": True}), "rule", err
    if not text:
        return _text("补提口播", "请粘贴逐字稿或选择一条本地视频。"), "rule", "EMPTY"
    source = "manual" if manual else "asr" if db.get_setting("llm_api_key", "").strip() else storyboard.local_asr_source()
    alignment = "timestamp" if segments else "estimated"
    n = 0
    with db.conn() as conn:
        if item:
            video = item["video"]
            shots = storyboard.align_transcript(item["shots"], text, segments)
            db.connection_execute(conn, "UPDATE videos SET transcript=? WHERE id=?", (text, video["id"]))
            conn.executemany("UPDATE shots SET subtitle=? WHERE id=?",
                             [(shot["subtitle"], shot["id"]) for shot in shots])
            if item["report"]:
                report = item["report"]
                payload = shotreport.replace_transcript(report["payload"], text, alignment, manual=bool(manual))
                db.connection_execute(conn, "UPDATE reports SET payload=? WHERE id=?",
                             (json.dumps(payload, ensure_ascii=False), report["id"]))
        if url:
            n = db.connection_execute(conn,
                "UPDATE posts SET transcript=?,transcript_source=? WHERE url=? AND "
                "batch_id IN (SELECT id FROM batches WHERE owner_account_id=?)",
                (text, source, url, owner)).rowcount
    if item:
        title = "已更新分镜批次口播和报告"
        body = "已更新 %d 镜，关联作品 %d 条。\n\n%s" % (len(shots), n, text)
        return {"view": "text", "title": title, "body": body, "batch_id": bid}, source, ""
    return _text("补提口播", "已更新关联作品 %d 条。\n\n%s" % (n, text)), source, ""


def _persist_shot_ai(video_id, shots):
    """把 Codex 读图得到的 景别与语义字段写回 shots 表。

    之前只写在内存 result 和报告 markdown 里，一刷新批次就退回占位——
    这是 HANDOFF §9 P0 记的那个半成品，这里补上落库。
    """
    n = 0
    for sh in shots or []:
        if not any(sh.get(key) for key in ("ai_language", "ai_role", "ai_visual", "ai_reshoot", "ai_text", "vision_engine")):
            continue
        db.execute(
            "UPDATE shots SET framing=COALESCE(?,framing),ai_language=?,ai_reshoot=?,ai_text=?,ai_visual=?,ai_role=? "
            "WHERE video_id=? AND idx=?",
            (sh.get("framing") or None, sh.get("ai_language", ""), sh.get("ai_reshoot", ""), sh.get("ai_text", ""),
             sh.get("ai_visual", ""), sh.get("ai_role", ""), video_id, sh.get("idx")))
        n += 1
    return n


def h_shot_analysis(p):
    """分镜分析: paste link / local file -> FFmpeg shot segmentation -> batch + report."""
    from . import batches, browser, executor, hot_match, media, shotreport, shotvision
    _task_stage(p, "读取视频来源与保存的逐字稿")
    path = (p.get("video_path") or "").strip().strip('"')
    url = (p.get("url") or "").strip()
    owner = db.active_owner()
    post = None
    if p.get("mode") == "使用已有批次":
        source_id = _int_param(p, "source_post", 0, 0, 10**9)
        batch_id = _int_param(p, "source_batch", 0, 0, 10**9)
        post = db.one("SELECT p.* FROM posts p JOIN batches b ON b.id=p.batch_id "
                      "WHERE p.id=? AND p.batch_id=? AND b.owner_account_id=? AND p.content_type='video'",
                      (source_id, batch_id, owner))
        if not post:
            return _text("分镜分析", "请选择当前内容库批次中的一条视频。"), "rule", "NO_SOURCE_POST"
        url = post.get("url") or ""
        path = post.get("video_path") or ""
    if url:
        link = douyin_links.resolve_share(douyin_links.first(url))
        if not link and not path:
            return _text("分镜分析", "请输入抖音分享文案、作品链接、视频 ID 或播放直链。",
                         {"task_failed": True}), "rule", "INVALID_VIDEO_URL"
        url = link.url if link else ""
    if not post and url:
        post = db.one("SELECT p.* FROM posts p JOIN batches b ON b.id=p.batch_id "
                      "WHERE p.url=? AND b.owner_account_id=? ORDER BY p.video_path<>'' DESC,p.id DESC LIMIT 1",
                      (url, owner))
    if not path and post and os.path.isfile(post.get("video_path") or ""):
        path = post["video_path"]
    if post and p.get("mode") == "使用已有批次" and not os.path.isfile(path):
        path = ""
    if not path and url:
        identity = re.search(r"/video/(\d+)$", url)
        cached = os.path.join(media.VIDEO_DIR, identity[1] + ".mp4") if identity else ""
        if cached and os.path.isfile(cached) and os.path.getsize(cached):
            path = cached
    source_title = (post or {}).get("title") or ""
    needs_title = bool(url and path and re.fullmatch(r"\d{6,}", os.path.splitext(os.path.basename(path))[0])
                       and not source_title)
    if url and (not path or needs_title):
        _task_stage(p, "读取作品详情并保存视频")
        fetched, detail, derr = media.fetch_video_for_url(url, timeout=25 if path else 90)
        source_title = source_title or detail.get("标题") or ""
        if detail.get("链接"):
            url = detail["链接"]
        path = path or fetched
        if not path:
            return _text("分镜分析",
                         "未能取得视频。%s\n\n也可以从内容库选片，或填写本地视频文件路径。"
                         % (derr or "请核对来源链接。"),
                         {"task_failed": True}), \
                "rule", "VIDEO_FETCH_FAILED"
    if not path or not os.path.isfile(path):
        return _text("分镜分析",
                     "已收到输入，但本机没有可直接分析的视频文件。\n\n"
                     "请填「本地视频文件」的绝对路径，或在上面的「抖音视频链接 / ID」里贴链接，"
                     "由采集器先下载再切镜。",
                     {"stats": {"链接": url[:70] or "—", "引擎": "FFmpeg"}}), "rule", "NO_LOCAL_VIDEO"

    if url and "v.douyin.com/" in url and re.fullmatch(r"\d{6,}", os.path.splitext(os.path.basename(path))[0]):
        url = "https://www.douyin.com/video/" + os.path.splitext(os.path.basename(path))[0]
    path = os.path.realpath(path)
    if not os.path.normcase(path).startswith(os.path.normcase(os.path.realpath(db.DATA_DIR)) + os.sep):
        import shutil
        from uuid import uuid4
        os.makedirs(media.VIDEO_DIR, exist_ok=True)
        ext = os.path.splitext(path)[1].lower()
        dest = os.path.join(media.VIDEO_DIR, "local-" + uuid4().hex + ext)
        shutil.copyfile(path, dest)
        original_name = os.path.basename(path)
        path = dest
    else:
        original_name = os.path.basename(path)

    manual = str(p.get("transcript") or "").strip()
    saved = (post or {}).get("transcript") or ""
    _task_stage(p, "检测切点、保存代表帧与对齐口播")
    result, err = storyboard.analyze(
        path, transcript=manual or saved,
        threshold=float(p.get("threshold") or db.get_setting("scene_threshold", "28")),
        do_asr=bool(p.get("do_asr")), detailed=True)
    if err:
        return _text("分镜分析", "分镜处理失败：%s" % err, {"task_failed": True}), "rule", err
    result["transcript_status"] = ("手填逐字稿" if manual else "复用库内逐字稿" if saved else
                                   "机器转写" if result.get("transcript") else
                                   "转写暂无文本 · " + result["asr_note"] if result.get("asr_note") else "尚未转写")
    if result.get("transcript") and post and (manual or not saved):
        source = "manual" if manual else "asr" if db.get_setting("llm_api_key", "") else storyboard.local_asr_source()
        db.execute("UPDATE posts SET transcript=?,transcript_source=? WHERE id=?",
                   (result["transcript"], source, post["id"]))

    if not source_title:
        previous = db.one("SELECT b.name FROM videos v JOIN batches b ON b.id=v.batch_id "
                          "WHERE v.path=? AND b.owner_account_id=? AND b.kind='storyboard' "
                          "ORDER BY v.id DESC LIMIT 1", (path, owner))
        source_title = (previous or {}).get("name", "").removeprefix("分镜 · ")
    name = "分镜 · " + (source_title or os.path.splitext(original_name)[0]).strip()[:100]
    bid = batches.create_batch(name, source="ffmpeg", source_url=url,
                               note="分镜分析批次 · %d 镜" % len(result["shots"]), kind="storyboard")
    db.execute("UPDATE videos SET batch_id=? WHERE id=?", (bid, result["video_id"]))
    comment_note, comments = "", []
    if p.get("with_comments", True):
        _task_stage(p, "读取该作品的评论样本")
        link = douyin_links.first(url)
        if link and link.item_id and p.get("update_comments"):
            hot_match._gap_wait()
            refresh = browser.collect(mode="video_comments", url=url, limit=20, timeout=40, headless=True)
            error = refresh.get("error") or refresh.get("ingest_error")
            comment_note = ("更新受阻（%s），使用已有样本" % error if error else
                            "本次请求最多 20 条，返回 %d 条" % (refresh.get("comments") or 0))
        if url:
            comments = db.query("SELECT content, likes, created_at FROM comments "
                                "WHERE post_url=? ORDER BY likes DESC,id DESC LIMIT 20", (url,))
        if not comment_note:
            comment_note = "读取已保存评论" if link and link.item_id else "视频未关联抖音作品，无法定位评论"
    context = {"requirements": str(p.get("requirements") or "").strip()[:2000]}
    profile = p.get("profile_ref", "仅使用账号定位")
    if profile != "不使用运营资料":
        from .profiles import creative_context
        context.update(creative_context(include_product=profile == "结合产品"))
    if profile == "结合产品" and p.get("product"):
        context["product"] = str(p["product"]).strip()

    _task_stage(p, "逐镜分析代表帧")
    vision_context = {**context, "comment_samples": [c["content"][:300] for c in comments[:10]]}
    vision_mode = executor.mode()
    if p.get("with_vision", True) and vision_mode == "local" and executor.codex_version():
        vision_mode = "codex"
    vision = (shotvision.enrich(result["shots"], context=vision_context, selected_mode=vision_mode,
                               progress=lambda start, total: _task_stage(p, "逐段视觉分析 · %d / %d" % (start, total)))
              if p.get("with_vision", True) and vision_mode != "local" else None)
    applied = shotvision.apply(result, vision)
    if applied:
        _persist_shot_ai(result["video_id"], result["shots"])
    engines = set(row["vision_engine"] for row in (vision or {}).values() if row.get("vision_engine"))
    engine = "+".join(sorted(engines)) or ("vision" if applied else "ffmpeg")
    report_source = {**result, "path": original_name, "source_url": url,
                     "title": name, "comments": comments, "comment_note": comment_note, "context": context}
    _task_stage(p, "汇总开头、结构、评论与翻拍方案")
    synthesis = (shotreport.synthesize(report_source, vision, selected_mode=vision_mode)
                 if p.get("with_vision", True) else None)
    rep = shotreport.build(report_source, p, vision=vision, synthesis=synthesis)
    db.save_report("shot_report", bid, "分镜分析报告",
                   {**rep, "vision_engine": engine, "source_post": (post or {}).get("id"),
                    "transcript_status": result["transcript_status"],
                    "transcript_alignment": result["transcript_alignment"]}, engine)
    note = "已提取 %d 镜，其中 %d 镜有视觉分析。%s。" % (
        len(result["shots"]), applied, result["transcript_status"])
    if p.get("with_vision", True) and applied < len(result["shots"]):
        note += "视觉分析未覆盖全部片段，缺失项已标注。"
    return {"view": "shotfilm", "batch_id": bid, "title": name, "shots": result["shots"],
            "meta": result["meta"], "report": rep["markdown"], "sections": rep["sections"],
            "transcript": result.get("transcript", ""), "note": note}, engine, note



def _saved_music_snapshot(run_id):
    run = task_result(run_id).get("task") or {}
    data = (run.get("result") or {}).get("data") or {}
    if run.get("task_key") != "music_rank" or not data.get("music_chart") or not data.get("rows"):
        return {}
    return data if data.get("music_source") in ("dataxapi", "wellbyte") else {}


def h_music_rank(p):
    from . import batches, batchinsight, hot_match, hot_public, music_provider

    resume_id = _int_param(p, "resume_run_id", 0, 0, 10**9)
    previous = _saved_music_snapshot(resume_id) if resume_id else {}
    if resume_id and not previous:
        return _text("继续采集音乐榜", "当前工作区没有这份可继续采集的音乐榜。"), "rule", "NO_SOURCE"
    limit = len(previous["rows"]) if previous else _int_param(p, 'limit', 20, 20 if p.get("_run_id") else 1, 50)
    provider = (previous["music_source"] == "wellbyte" if previous else
                p.get('music_provider') == '数井 Wellbyte（消耗 API 点数）')
    if previous:
        songs = [{"rank": row["排名"], "word": row["歌曲"], "hot_value": row.get("榜单热度"),
                  "artist": row.get("歌手"), "music_id": row.get("音乐ID"),
                  "change": row.get("变化"), "url": row.get("链接")} for row in previous["rows"]]
        captured_at, error = previous.get("chart_at") or "", ""
    else:
        if provider:
            songs, captured_at, error = music_provider.chart(limit)
        else:
            songs, _, captured_at, error = _provider_trends("music", limit)
            if not songs and not error:
                songs, captured_at, error = hot_public.fetch_specialty('music')
    if not songs:
        reason = {
            'WELLBYTE_KEY_MISSING': '请联系管理员配置数井 Wellbyte 密钥。',
            'WELLBYTE_DISABLED': '管理员已停用数井 Wellbyte。',
        }.get(error, '榜单来源暂未返回可用快照（%s）。' % error)
        return _text('音乐榜暂不可用', reason,
                     {'task_failed': True}), 'public', 'LIVE_FAILED'
    table = [{'排名': row['rank'], '歌曲': row['word'], '榜单热度': row['hot_value'],
              '变化': row['change'], '链接': row['url'], '音乐ID': row.get('music_id', ''),
              '歌手': row.get('artist', '')} for row in songs[:limit]]
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone(timedelta(hours=8)))
    try:
        source_at = datetime.strptime(captured_at, '%Y 年 %m 月 %d 日 %H:%M').replace(tzinfo=now.tzinfo)
        source_age = max(0, int((now - source_at).total_seconds() / 60))
    except ValueError:
        source_age = None
    note = 'DataXAPI 上游快照 %s（北京时间）。榜单热度为来源原始指数。' % captured_at
    if provider:
        note = '数井 Wellbyte · 抖音热门音乐榜 · 上游榜单日期 %s。' % (captured_at or '未提供')
        if error:
            note += '榜单未取全（%s）。' % error
    if source_age is not None and source_age > 240:
        note += '距当前已 %d 小时 %d 分钟，上游尚未提供更新快照。' % divmod(source_age, 60)
    out = _table(['排名', '歌曲', '榜单热度', '变化'], table, '抖音音乐热搜')
    out.update(music_chart=True, music_source='wellbyte' if provider else 'dataxapi', chart_count=len(table), chart_at=captured_at,
               chart_age_minutes=source_age, note=note)
    video_target = (previous.get("music_videos_requested") or max(20, limit)) if previous else p.get("video_limit", 20)
    if str(video_target) != "0":
        limit_videos = _int_param({"video_limit": video_target}, 'video_limit', max(20, limit), 1, 50)
        requested = songs[:limit]
        keys = {song.get('music_id') or song['word']: song for song in requested}
        coverage, matches_by_song, seen = {}, {}, set()
        latest = db.query("SELECT p.* FROM posts p JOIN batches b ON b.id=p.batch_id "
                          "WHERE p.content_type='video' AND b.owner_account_id=? "
                          "ORDER BY p.likes DESC,p.id DESC", (db.active_owner(),))
        names = {}
        for key, song in keys.items():
            if not song.get("music_id"):
                names.setdefault(_music_text(song["word"]), []).append(key)
        for row in latest:
            try:
                raw = collectors.normalize_row(json.loads(row['raw'] or '{}'))
            except (TypeError, ValueError):
                continue
            identity = str(raw.get("music_id") or "")
            if identity not in keys:
                author = _music_text(raw.get("music_author"))
                candidates = [key for key in names.get(_music_text(raw.get("music")), [])
                              if not keys[key].get("artist") or _music_text(keys[key]["artist"]) == author]
                identity = candidates[0] if len(candidates) == 1 else ""
            if identity not in keys or identity in matches_by_song or not row['url'] or row['url'] in seen:
                continue
            if not hot_match.publish_date_in_window(row['publish_at'], now.isoformat(), 7):
                continue
            matches_by_song[identity] = [{**raw, '链接': row['url'], '点赞数': row['likes'],
                                          '发布时间': row['publish_at']}]
            seen.add(row['url'])
            coverage[identity] = {'song': keys[identity]['word'], 'music_id': keys[identity].get('music_id') or '',
                                  'count': 1, 'reused': True}
        collection_error = ''
        blocked_code = ''
        earlier_empty = {item.get("music_id") or item.get("song") for item in previous.get("song_coverage", [])
                         if not item.get("error") and not item.get("count")}
        order = sorted(keys, key=lambda identity: identity in earlier_empty)
        for identity in order:
            song = keys[identity]
            title = song['word']
            if identity in matches_by_song:
                continue
            _task_stage(p, '核对近 7 天的配乐视频 · ' + title)
            if provider:
                matches, result = music_provider.videos(identity, min(limit_videos, 3), now.isoformat())
                for match in matches:
                    match['音乐'] = match.get('音乐') or title
                    match['音乐作者'] = match.get('音乐作者') or song.get('artist', '')
            else:
                matches, result = _collect_music_videos(title, song.get("artist") or "",
                                                       song.get("music_id") or "", min(limit_videos, 3), timeout=30)
            fresh = [item for item in matches if item['链接'] not in seen]
            seen.update(item['链接'] for item in fresh)
            if fresh:
                matches_by_song[identity] = fresh
            error = result.get('error') or ''
            coverage[identity] = {'song': title, 'music_id': song.get('music_id') or '',
                                  'count': len(fresh), 'error': error}
            if error in ('WELLBYTE_DISABLED', 'WELLBYTE_KEY_MISSING', 'WELLBYTE_HTTP_401', 'WELLBYTE_HTTP_402',
                         'WELLBYTE_HTTP_403', 'WELLBYTE_HTTP_429', 'CAPTCHA_REQUIRED', 'LOGIN_REQUIRED', 'SEARCH_COOLDOWN', 'RISK_RESPONSE',
                         'TOO_FREQUENT', 'COLLECT_BUSY', 'NO_ENDPOINT', 'COLLECTOR_DISABLED'):
                blocked_code = error
                collection_error = result.get('hint') or {
                    'CAPTCHA_REQUIRED': '抖音要求验证，请在登录浏览器完成验证后继续。',
                    'LOGIN_REQUIRED': '抖音需要登录。', 'RISK_RESPONSE': '抖音暂时限制了搜索。',
                }.get(error, error)
                break
        groups = [matches_by_song[identity] for identity in keys if identity in matches_by_song]
        extras = [video for group in groups for video in group[1:]]
        videos = ([group[0] for group in groups] + sorted(extras, key=hot_match.likes_of, reverse=True))[:limit_videos]
        reached = (sum(not row.get('error') or row['count'] > 0 for row in coverage.values()) +
                   len(earlier_empty.intersection(keys).difference(coverage)))
        batch_note = note + '只收录近 7 天且%s匹配的视频。已核对 %d / %d 首，%d 首匹配，%d 首已核对但无匹配，%d 首未完成核对。实收 %d / %d 条。' % (
            '音乐 ID' if provider else '配乐名称', reached, len(requested), len(groups),
            reached - len(groups), len(requested) - reached, len(videos), limit_videos)
        if collection_error:
            batch_note += '采集状态：' + collection_error
        bid, count = hot_match.save_batch('音乐榜关联视频', videos, 'hot_music_rank', batch_note, source='wellbyte' if provider else 'cdp')
        if bid:
            batchinsight.build(bid, use_profile=True, synthesize=True)
            saved = {row["url"]: row["id"] for row in batches.batch_posts(bid)}
            for identity, matches in matches_by_song.items():
                coverage[identity]["post_ids"] = [saved[v["链接"]] for v in matches if v["链接"] in saved]
        coverage_rows = [coverage.get(identity) or {
            "song": song["word"], "music_id": song.get("music_id") or "", "count": 0,
            "error": "" if identity in earlier_empty else "NOT_CHECKED",
        } for identity, song in keys.items()]
        out.update(batch_id=bid, batch_count=count, preview_note=batch_note, song_coverage=coverage_rows,
                   music_videos_requested=limit_videos,
                   music_collect_error=blocked_code)
    out["music_run_id"] = p.get("_run_id")
    return out, 'public', out.get("preview_note") or note


def _music_text(value):
    import unicodedata

    return unicodedata.normalize('NFKC', str(value or '')).strip().casefold()


def _collect_music_videos(title, artist, music_id, limit, timeout=60):
    from . import hot_match, tikhub_search

    now = db.now()
    direct_error = ""
    if music_id and tikhub_search.enabled():
        candidates, direct_error = tikhub_search.music_videos(music_id)
        direct = [row for row in candidates if row.get('内容类型') == 'video'
                  and hot_match.publish_date_in_window(row.get('发布时间'), now, 7)]
        if direct:
            return sorted(direct, key=hot_match.likes_of, reverse=True)[:limit], {"ok": True, "source": "TikHub"}

    result = hot_match.collect_candidates(title, limit, timeout, {
        'sort': '最多点赞', 'content_type': '只要视频', 'publish_time': '最近一周',
        'music_id': music_id, 'music_title': title, 'music_author': artist,
    })
    def matches(row):
        return (str(row.get('音乐ID') or '') == music_id if music_id else
                _music_text(row.get('音乐')) == _music_text(title) and
                (not artist or _music_text(row.get('音乐作者')) == _music_text(artist)))

    videos = [row for row in result.get('raw_rows') or []
              if row.get('链接') and row.get('内容类型') == 'video' and matches(row)
              and hot_match.publish_date_in_window(row.get('发布时间'), now, 7)]
    if not videos and direct_error and not result.get("error"):
        result["error"] = tikhub_search.failure_text(direct_error)
        result["source"] = "TikHub"
    return videos, result


def h_music_videos(p):
    from . import batchinsight, batches, hot_match, music_provider

    title = str(p.get('title') or '').strip()[:150]
    artist = str(p.get('artist') or '').strip()[:150]
    music_id = str(p.get('music_id') or '').strip()
    if not title:
        return _text('同曲视频', '缺少核对曲目所需的配乐信息。', {'task_failed': True}), 'rule', 'EMPTY'
    music_id = music_id if music_id.isdigit() else ''
    limit = _int_param(p, 'limit', 20, 1, 40)
    provider = p.get('music_provider') == '数井 Wellbyte（消耗 API 点数）'
    engine = 'wellbyte' if provider else 'endpoint' if db.get_setting('collector_mode', 'cdp') == 'http' else 'cdp'
    videos, result = (music_provider.videos(music_id, limit, db.now()) if provider
                      else _collect_music_videos(title, artist, music_id, limit))
    engine = {"TikHub": "tikhub", "DataXAPI": "dataxapi", "OKData": "okdata"}.get(result.get("source"), engine)
    evidence = '音乐 ID' if music_id else '歌名与歌手' if artist else '配乐名称'
    note = '曲目：%s。仅收录近 7 天视频，站内候选按%s核对，按点赞排序。' % (title, evidence)
    if not (music_id or artist):
        note += '榜单未提供音乐 ID 或歌手，同名录音可能不同。'
    if not videos:
        detail = ('采集未完成（%s）。' % result['error'] if result.get('error') else
                  '本次抖音搜索未返回配乐可核对的视频。')
        return _text('同曲视频 · ' + title, detail, {'task_failed': True}), engine, 'NO_MATCH'
    if any(row.get('_data_source') == 'TikHub' for row in videos):
        engine = 'tikhub'
        note += ' 部分候选由 TikHub 返回。'
    bid, count = hot_match.save_batch('同曲视频 · ' + title, videos, 'music_video_samples', note, keyword=title,
                                      source=engine)
    if bid:
        batchinsight.build(bid, use_profile=True, synthesize=True)
    out = _table(['作品', '点赞', '播放', '配乐', '歌手', '链接'], [
        {'作品': row.get('标题'), '点赞': row.get('点赞数'), '播放': row.get('播放量') or '未提供',
         '配乐': row.get('音乐'), '歌手': row.get('音乐作者'), '链接': row.get('链接')}
        for row in videos], '同曲视频 · ' + title)
    works = batches.batch_posts(bid, 'video', 6) if bid else []
    out.update(batch_id=bid, batch_count=count, task_failed=not count,
               hot_works=[{field: row[field] for field in ('id','title','cover','url','likes','comments','plays')}
                          for row in works])
    return out, engine, note + '实收 %d 条。' % count


def h_music_analysis(p):
    from . import accounts, browser, collectors, media

    pid = _int_param(p, 'post_id', 0, 0, 10**9)
    owner = db.get_setting('self_account_id', '0') or '0'
    row = db.one("SELECT p.* FROM posts p JOIN batches b ON p.batch_id=b.id "
                 "WHERE p.id=? AND b.owner_account_id=CAST(? AS INTEGER) "
                 "AND b.kind IN ('hot_music_rank','music_video_samples')", (pid, owner))
    if not row:
        return _text('音乐分析', '请从当前工作区的音乐视频批次选择作品。', {'task_failed': True}), 'rule', 'EMPTY'
    _task_stage(p, '读取视频的音轨')
    media_file = media.download_post(pid)
    if not media_file.get('ok') and row.get('url'):
        _task_stage(p, '更新过期的作品视频地址')
        url = accounts.canon_url(row['url'])
        captured = browser.collect(mode='batch_details', limit=1, timeout=40, do_ingest=False,
                                   extra={'urls': [url]})
        for candidate in captured.get('raw_rows') or []:
            fresh = collectors.normalize_row(candidate)
            if accounts.canon_url(fresh.get('url')) == url and fresh.get('video_url'):
                fresh['url'] = row['url']
                collectors.import_posts([fresh], batch_id=row['batch_id'])
                row = db.one("SELECT * FROM posts WHERE id=?", (pid,))
                media_file = media.download_post(pid)
                break
    if not media_file.get('ok'):
        return _text('音乐分析', '未能下载音轨来源视频（%s）。' % (media_file.get('error') or '未知错误'),
                     {'task_failed': True}), 'ffmpeg', 'VIDEO_FETCH_FAILED'
    stats, error = media.measure_audio(media_file['path'])
    if error:
        return _text('音乐分析', '未能读取音频（%s）。' % error, {'task_failed': True}), 'ffmpeg', 'NO_AUDIO'
    raw = collectors.normalize_row(json.loads(row.get('raw') or '{}'))
    out = _text('音乐分析 · ' + (raw.get('music') or row.get('title') or '音轨'),
                '基于视频的混合音轨。较响片段可用于试听和剪辑选点；人声或环境声也会影响测量。',
                {'stats': {'配乐': raw.get('music') or '未提供', '配乐作者': raw.get('music_author') or '未提供',
                           **stats, '视频点赞': row.get('likes') or 0, '视频播放': row.get('plays') or '未提供'}})
    db.save_report('music_analysis', pid, out['title'], out, 'ffmpeg')
    return out, 'ffmpeg', ''


def h_content_category(p):
    """内容垂类：从本批作品标题聚类出可用的垂类目录，并标注非平台官方类目。"""
    from . import analyzers, dashboard
    limit = int(p.get("limit") or 30)
    kw = (p.get("keyword") or "").strip()
    from . import account_preferences, profiles
    context = {} if kw else profiles.active_context()
    rows = sorted(_posts_for(0), key=lambda row: (account_preferences.affinity(context, row.get("title")),
                                                  row.get("likes") or 0), reverse=True)[:600]
    if not rows:
        return _text("内容垂类查询", "还没有已采集的作品，先采集再查垂类。",
                     {"stats": {"作品": 0}}), "rule", "EMPTY"
    play_ok = any(float(r.get("plays", 0) or 0) > 0 for r in rows)
    key = "plays" if play_ok else "likes"
    explicit = [tag for row in rows for tag in re.findall(r"#([^\s#]+)", row.get("title") or "")]
    words = list(dict.fromkeys(explicit + analyzers.keywords([r.get("title", "") for r in rows], 40)))
    cats = []
    import re as _re
    for w in words:
        if kw and kw not in w:
            continue
        # 只要成词的中文主题，英文 n-gram 会被切碎成 Cod/gen/ini 这类碎片
        if not _re.match(r"^[\u4e00-\u9fff]{2,}$", w):
            continue
        hits = [r for r in rows if w in (r.get("title") or "")]
        if len(hits) < 2 and w not in explicit:
            continue
        hits.sort(key=lambda r: float(r.get(key, 0) or 0), reverse=True)
        avg = sum(float(r.get(key, 0) or 0) for r in hits) / len(hits)
        cats.append({
            "垂类": w, "作品数": len(hits), "平均表现": dashboard.short(avg),
            "代表作品": (hits[0].get("title") or "")[:30], "_v": avg,
        })
    cats.sort(key=lambda x: (account_preferences.affinity(context, x["垂类"] + " " + x["代表作品"]),
                             x["_v"]), reverse=True)
    cats = cats[:limit]
    for c in cats:
        c.pop("_v", None)
    if not cats:
        return _text("内容垂类查询", "本批作品标题里没有提取到稳定的垂类主题，换关键词或多采一些再看。",
                     {"stats": {"本批作品": len(rows)}}), "rule", "NO_CATEGORY"
    return _table(["垂类", "作品数", "平均表现", "代表作品"], cats,
                  "内容垂类 · %d 个" % len(cats)), "rule", (
        "口径：由本批 %d 条作品标题聚类得出，按平均%s排序；"
        "不是平台官方类目，也不能当作全站垂类分布。" % (
            len(rows), "播放量" if play_ok else "点赞量"))


HANDLERS = {
    "shot_analysis": h_shot_analysis,
    "write_by_topic": h_write_by_topic,
    "find_topic": h_find_topic,
    "self_review": h_self_review,
    "account_breakdown": h_account_breakdown,
    "copy_analysis": h_copy_analysis,
    "copy_rewrite": h_copy_rewrite,
    "multi_extract": h_multi_extract,
    "account_posts": h_account_posts,
    "keyword_search": h_keyword_search,
    "video_comments": h_video_comments,
    "find_creator": h_find_creator,
    "library_query": h_library_query,
    "shot_material": h_shot_material,
    "refill_transcript": h_refill_transcript,
    "music_rank": h_music_rank,
    "music_videos": h_music_videos,
    "music_analysis": h_music_analysis,
    "content_category": h_content_category,
}
for _k in HOT_KEYS.keys() - {"music_rank"}:
    HANDLERS[_k] = (lambda p, k=_k: h_hot(p, k))
HANDLERS["comment_topics"] = h_comment_topics
HANDLERS["batch_comments"] = h_batch_comments
HANDLERS["batch_media"] = h_batch_media
HANDLERS["copy_batch"] = h_copy_batch
HANDLERS["fill_plays"] = h_fill_plays
HANDLERS["relay_search"] = h_relay_search
HANDLERS["hot_topics"] = h_hot_topics

TABS = ["全部功能", "常用", "榜单热点", "采集工具"]
