"""对外集成层：把工作台的素材、口播、分镜和分析结果，交接给别的系统。

面向两个下游：
  1) 视频工作站 —— 拿「制作包」直接开剪/生成
  2) 其他 AI —— 拿「交接包」（system/user + 输出契约）直接跑

原则：
  - 只读，不改库
  - 一切结构都带 schema 版本（lct.*.v1），字段增减走新版本
  - 鉴权：X-LCT-Token；没配置 integration_token 时只放行本机回环
  - 证据优先：拿不到的内容标「待核实」，不替下游编
"""

import hmac
import json

from . import batches, db, workspace_home

API_VERSION = "v1"
TOKEN_SETTING = "integration_token"
LOOPBACK = {"127.0.0.1", "::1", "localhost"}

GUARDRAILS = [
    "只把本包里的标题、口播、评论、分镜与指标当证据，不要编造数据、商品名、转化效果或平台指标。",
    "材料里没有的内容写「待核实」，不要补全成看起来合理的故事。",
    "引用原视频时保留 source.url，方便回查。",
]


def token_setting():
    return (db.get_setting(TOKEN_SETTING, "") or "").strip()


def authorized(headers, remote_addr):
    """没配 token 时只信任本机；配了就要求请求头带上一致的 token。"""
    token = token_setting()
    given = ""
    if headers is not None:
        for key in ("X-LCT-Token", "X-Lct-Token", "x-lct-token"):
            value = headers.get(key)
            if value:
                given = value.strip()
                break
    if not token:
        return (remote_addr or "") in LOOPBACK
    return bool(given) and hmac.compare_digest(given, token)


def manifest():
    return {
        "schema": "lct.integration.v1",
        "workbench": "工作台",
        "api_version": API_VERSION,
        "generated_at": db.now(),
        "auth": {"header": "X-LCT-Token",
                 "mode": "token" if token_setting() else "loopback-only"},
        "db": db.backend_info(),
        "schemas": {
            "production": "lct.production.v1",
            "storyboard": "lct.storyboard.v1",
            "ai_handoff": "lct.ai-handoff.v1",
        },
        "endpoints": [
            {"method": "GET", "path": "/api/integration/v1/manifest", "desc": "能力与契约清单"},
            {"method": "GET", "path": "/api/integration/v1/catalog",
             "desc": "可对接的批次清单（含作品数）",
             "params": {"kind": "批次类型，可选", "limit": "默认 50，最大 200", "offset": "默认 0"}},
            {"method": "GET", "path": "/api/integration/v1/posts",
             "desc": "某批次下的作品清单",
             "params": {"batch_id": "必填", "limit": "默认 50，最大 200", "offset": "默认 0"}},
            {"method": "GET", "path": "/api/integration/v1/production",
             "desc": "单个作品的制作包（给视频工作站）",
             "params": {"post_id": "必填"}},
            {"method": "GET", "path": "/api/integration/v1/storyboard",
             "desc": "分镜批次制作包（镜头表 + 代表帧 + 绘图提示词）",
             "params": {"batch_id": "必填"}},
            {"method": "GET", "path": "/api/integration/v1/ai-handoff",
             "desc": "给其他模型的交接包（标准 JSON Schema + 各家消息格式）",
             "params": {"post_id": "必填", "purpose": "script / rewrite / analysis / storyboard",
                        "format": "json（默认）/ openai / anthropic / gemini / prompt（Markdown 纯文本）"}},
            {"method": "GET", "path": "/api/integration/v1/health", "desc": "健康检查与后端信息"},
            {"method": "GET", "path": "/api/integration/v1/functions",
             "desc": "全部任务/功能参数定义，供外部项目按 key 直接接入"},
        ],
    }


def functions():
    """把工作台的任务规格整理成稳定的接入清单，外部项目不用猜字段。"""
    from . import tasks
    return {
        "schema": "lct.integration.functions.v1",
        "api_version": API_VERSION,
        "generated_at": db.now(),
        "auth": {"header": "X-LCT-Token",
                 "mode": "token" if token_setting() else "loopback-only"},
        "task_endpoints": {
            "list_specs": {"method": "GET", "path": "/api/bootstrap", "field": "specs"},
            "run_sync": {"method": "POST", "path": "/api/tasks/run",
                         "body": {"key": "task_key", "params": "任务参数对象"}},
            "enqueue": {"method": "POST", "path": "/api/tasks/enqueue",
                        "body": {"key": "task_key", "params": "任务参数对象"}},
            "runs": {"method": "GET", "path": "/api/task-runs",
                     "params": {"status": "可选", "limit": "默认 100"}},
            "run_detail": {"method": "GET", "path": "/api/task-runs/{id}"},
            "run_logs": {"method": "GET", "path": "/api/task-runs/{id}/logs"},
        },
        "functions": tasks.specs(),
    }


def _limit(qs, name, default=50, cap=200):
    try:
        value = int(qs.get(name, [default])[0])
    except (TypeError, ValueError, IndexError):
        value = default
    return max(1, min(cap, value))


def catalog(owner, qs):
    kind = (qs.get("kind", [""])[0] or "").strip()
    limit = _limit(qs, "limit")
    try:
        offset = max(0, int(qs.get("offset", ["0"])[0]))
    except (TypeError, ValueError):
        offset = 0
    where, args = "b.owner_account_id=?", [owner]
    if kind:
        where += " AND b.kind=?"
        args.append(kind)
    rows = db.query(
        "SELECT b.id,b.name,b.kind,b.keyword,b.source,b.created_at,"
        "(SELECT COUNT(*) FROM posts p WHERE p.batch_id=b.id) AS post_count "
        "FROM batches b WHERE " + where + " ORDER BY b.id DESC LIMIT ? OFFSET ?",
        (*args, limit, offset))
    total = db.one("SELECT COUNT(*) AS n FROM batches b WHERE " + where, tuple(args)) or {}
    return {"schema": "lct.integration.v1", "kind": "catalog", "total": total.get("n", 0),
            "limit": limit, "offset": offset, "batches": rows}


def posts(owner, qs):
    try:
        bid = int(qs.get("batch_id", ["0"])[0])
    except (TypeError, ValueError):
        bid = 0
    if not bid:
        return None, "batch_id 必填"
    batch = db.one("SELECT id,name,kind FROM batches WHERE id=? AND owner_account_id=?", (bid, owner))
    if not batch:
        return None, "批次不存在"
    limit = _limit(qs, "limit")
    try:
        offset = max(0, int(qs.get("offset", ["0"])[0]))
    except (TypeError, ValueError):
        offset = 0
    rows = db.query(
        "SELECT id,title,url,likes,comments,collects,shares,plays,publish_at,transcript,"
        "CASE WHEN TRIM(COALESCE(transcript,''))<>'' THEN 1 ELSE 0 END AS has_transcript "
        "FROM posts WHERE batch_id=? ORDER BY (likes IS NULL), likes DESC, id DESC LIMIT ? OFFSET ?",
        (bid, limit, offset))
    total = db.one("SELECT COUNT(*) AS n FROM posts WHERE batch_id=?", (bid,)) or {}
    return {"schema": "lct.integration.v1", "kind": "posts", "batch": batch,
            "total": total.get("n", 0), "limit": limit, "offset": offset, "posts": rows}, None


def _own_post(pid, owner):
    row = db.one("SELECT * FROM posts WHERE id=?", (pid,))
    if not row:
        return None
    if row.get("batch_id"):
        batch = db.one("SELECT owner_account_id FROM batches WHERE id=?", (row["batch_id"],))
        if not batch or batch["owner_account_id"] != owner:
            return None
    elif row.get("account_id") not in (None, owner):
        return None
    return row


def _reports(pid, owner):
    rows = db.query(
        "SELECT id,kind,title,engine,created_at,payload FROM reports r WHERE r.ref_id=? "
        "AND r.kind IN ('copy_analysis','copy_rewrite','shot_report','shot_rewrite','music_analysis','batch_insight') "
        "AND " + db.REPORT_OWNER_SQL + "=? ORDER BY r.id DESC LIMIT 6", (pid, owner))
    out = []
    for row in rows:
        try:
            payload = json.loads(row.get("payload") or "{}")
        except (TypeError, ValueError):
            payload = {}
        payload = payload if isinstance(payload, dict) else {}
        out.append({"id": row["id"], "kind": row["kind"], "title": row.get("title") or "",
                    "engine": row.get("engine") or "", "created_at": row.get("created_at") or "",
                    "markdown": payload.get("markdown") or "",
                    "payload": payload})
    return out


def production(owner, qs):
    try:
        pid = int(qs.get("post_id", ["0"])[0])
    except (TypeError, ValueError):
        pid = 0
    row = _own_post(pid, owner) if pid else None
    if not row:
        return None, "作品不存在"
    detail = batches.post_detail(pid) or {}
    batch = db.one("SELECT id,name,kind,source_url FROM batches WHERE id=?", (row.get("batch_id"),)) or {}
    pack = {
        "schema": "lct.production.v1",
        "generated_at": db.now(),
        "source": {"workbench": "工作台", "owner_id": owner,
                   "batch_id": batch.get("id", 0), "batch_name": batch.get("name") or "",
                   "batch_kind": batch.get("kind") or "", "post_id": pid,
                   "url": row.get("url") or "", "platform": row.get("platform") or ""},
        "media": {"cover": row.get("cover") or "", "video_url": row.get("video_url") or "",
                  "local_video": detail.get("video_url") or "",
                  "images": detail.get("images") or [],
                  "duration": row.get("duration") or 0,
                  "publish_at": row.get("publish_at") or ""},
        "signals": {"plays": row.get("plays") or 0,
                    "display_plays": detail.get("display_plays") or 0,
                    "play_estimated": bool(detail.get("play_estimated")),
                    "likes": row.get("likes") or 0, "comments": row.get("comments") or 0,
                    "collects": row.get("collects") or 0, "shares": row.get("shares") or 0},
        "copy": {"title": row.get("title") or "", "type": detail.get("type") or "",
                 "transcript": row.get("transcript") or "",
                 "transcript_source": row.get("transcript_source") or ""},
        "audience": {"comments": detail.get("comments") or [],
                     "note": "本地已保存的评论样本，按点赞排序，最多 20 条。"},
        "analysis": _reports(pid, owner),
        "storyboard": None,
        "guardrails": GUARDRAILS,
    }
    return pack, None


def storyboard(owner, qs):
    try:
        bid = int(qs.get("batch_id", ["0"])[0])
    except (TypeError, ValueError):
        bid = 0
    if not bid:
        return None, "batch_id 必填"
    try:
        pack = workspace_home.storyboard_export(owner, bid)
    except LookupError as e:
        return None, str(e)
    pack["generated_at"] = db.now()
    pack["guardrails"] = GUARDRAILS
    pack["handoff"] = {"drawing_prompts": [s.get("prompt") or "" for s in pack.get("shots") or []
                                           if s.get("prompt")],
                       "note": "prompt 是本地按镜头内容拼的绘图提示，交给图像/视频模型时按需改写。"}
    return pack, None


def _object_schema(properties, required):
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "required": list(required),
        "properties": properties,
    }


def _strings(description="", **extra):
    item = {"type": "string"}
    if description:
        item["description"] = description
    return {"type": "array", "items": item, **extra}


# 每个用途都给一份标准 JSON Schema：任何支持 structured output 的模型/框架都能直接吃
PURPOSES = {
    "script": {
        "label": "按参考作品写口播稿",
        "name": "lct_script",
        "system": "你是短视频口播稿写手。只使用给定素材里的真实信息与结构，写一条可以直接照读的口播稿。"
                  "不要编造数据、商品、效果；素材里没有的写「待核实」，用一句话标出来。",
        "user": "参考作品：{title}\n原口播：{transcript}\n互动数据：赞 {likes} / 评 {comments} / 藏 {collects}\n"
                "已保存的分析结论：{analysis}\n\n按同样的节奏和结构，写一条 45–70 秒的口播稿，"
                "保留原结构的开场钩子和结尾引导，但换成我可以自己讲的内容。",
        "schema": _object_schema({
            "body": {"type": "string", "description": "口播正文，按自然段分句"},
            "hook": {"type": "string", "description": "开场 3 秒的钩子"},
            "titles": _strings("3 个发布标题", minItems=3, maxItems=3),
            "cta": {"type": "string", "description": "结尾引导语"},
            "assumptions": _strings("标为待核实的地方"),
        }, ["body", "hook", "titles", "cta", "assumptions"]),
    },
    "rewrite": {
        "label": "改写现有口播",
        "name": "lct_rewrite",
        "system": "你是口播稿编辑。保留原稿的结构骨架，只替换表达与用词，不要新增素材里没有的事实。",
        "user": "原口播：{transcript}\n标题：{title}\n改写要求：口语化、去掉 AI 腔、句子更短、保留数字与结论。",
        "schema": _object_schema({
            "body": {"type": "string", "description": "改写后的正文"},
            "changes": _strings("改了什么，一句话一条"),
        }, ["body", "changes"]),
    },
    "analysis": {
        "label": "拆解这条作品为什么有效",
        "name": "lct_analysis",
        "system": "你是短视频内容分析师。只依据给定素材下判断，结论要能落回具体句子或镜头。",
        "user": "标题：{title}\n口播：{transcript}\n互动：赞 {likes} / 评 {comments} / 藏 {collects}\n"
                "评论样本：{comments_sample}",
        "schema": _object_schema({
            "hook": {"type": "string", "description": "开场钩子类型与作用"},
            "structure": _strings("分段结构与节奏，按时间顺序"),
            "emotion_curve": {"type": "string", "description": "情绪曲线"},
            "golden_lines": _strings("金句，引用原句"),
            "transferable": _strings("可迁移到别的题材的动作"),
            "evidence": _strings("每条结论对应的原句"),
        }, ["hook", "structure", "emotion_curve", "golden_lines", "transferable", "evidence"]),
    },
    "storyboard": {
        "label": "按镜头表生成分镜脚本",
        "name": "lct_storyboard",
        "system": "你是分镜编剧。只使用给定镜头与口播，按时间顺序写可拍摄的分镜；不要发明素材里没有的镜头。",
        "user": "口播：{transcript}\n镜头表：{shots}\n",
        "schema": _object_schema({
            "shots": {
                "type": "array",
                "minItems": 1,
                "items": _object_schema({
                    "idx": {"type": "integer", "description": "镜号"},
                    "duration": {"type": "number", "description": "本镜时长，秒"},
                    "framing": {"type": "string", "description": "景别与主体"},
                    "action": {"type": "string", "description": "画面动作"},
                    "text": {"type": "string", "description": "画面文案，没有则写空字符串"},
                    "prompt": {"type": "string", "description": "绘图 / 生成提示词"},
                }, ["idx", "duration", "framing", "action", "text", "prompt"]),
            },
        }, ["shots"]),
    },
}

FORMATS = ("json", "openai", "anthropic", "gemini", "prompt")


def _handoff_context(owner, qs):
    purpose = (qs.get("purpose", ["script"])[0] or "script").strip()
    if purpose not in PURPOSES:
        return None, "purpose 只支持：" + " / ".join(PURPOSES)
    try:
        pid = int(qs.get("post_id", ["0"])[0])
    except (TypeError, ValueError):
        pid = 0
    row = _own_post(pid, owner) if pid else None
    if not row:
        return None, "作品不存在"
    spec = PURPOSES[purpose]
    detail = batches.post_detail(pid) or {}
    comments = [c.get("content") for c in (detail.get("comments") or [])[:8] if c.get("content")]
    reports = _reports(pid, owner)
    analysis = "；".join(filter(None, [
        ((item.get("markdown") or item.get("title") or "")[:400]) for item in reports[:3]])) or "（暂无已保存分析）"
    values = {"title": row.get("title") or "",
              "transcript": row.get("transcript") or "（这条作品还没做口播转写）",
              "likes": row.get("likes") or 0, "comments": row.get("comments") or 0,
              "collects": row.get("collects") or 0, "shares": row.get("shares") or 0,
              "analysis": analysis, "comments_sample": "；".join(comments) or "（无评论样本）",
              "shots": json.dumps([{"idx": s.get("idx"), "duration": s.get("duration"),
                                    "framing": s.get("framing"), "prompt": s.get("prompt")}
                                   for s in (detail.get("shots") or [])], ensure_ascii=False)}
    return {
        "purpose": purpose,
        "spec": spec,
        "post_id": pid,
        "url": row.get("url") or "",
        "batch_id": row.get("batch_id") or 0,
        "user_text": spec["user"].format(**values),
        "evidence": {
            "title": row.get("title") or "",
            "transcript": row.get("transcript") or "",
            "metrics": {"likes": row.get("likes") or 0, "comments": row.get("comments") or 0,
                        "collects": row.get("collects") or 0, "shares": row.get("shares") or 0},
            "comments_sample": comments,
            "analysis": [{"kind": item["kind"], "title": item["title"],
                          "engine": item["engine"], "markdown": item["markdown"][:1200]}
                         for item in reports],
        },
    }, None


def _messages(spec, user_text):
    return [{"role": "system", "content": spec["system"]},
            {"role": "user", "content": user_text}]


def ai_handoff(owner, qs):
    """给其他模型的交接包。format=json/openai/anthropic/gemini 走结构化，prompt 走纯文本。"""
    fmt = (qs.get("format", ["json"])[0] or "json").strip().lower()
    if fmt in ("markdown", "text", "txt"):
        fmt = "prompt"
    if fmt not in FORMATS:
        return None, "format 只支持：" + " / ".join(FORMATS)
    ctx, err = _handoff_context(owner, qs)
    if err:
        return None, err
    spec = ctx["spec"]
    pack = {
        "schema": "lct.ai-handoff.v1",
        "format": fmt,
        "purpose": ctx["purpose"],
        "purpose_label": spec["label"],
        "generated_at": db.now(),
        "source": {"workbench": "工作台", "owner_id": owner, "post_id": ctx["post_id"],
                   "url": ctx["url"], "batch_id": ctx["batch_id"]},
        "evidence": ctx["evidence"],
        "messages": _messages(spec, ctx["user_text"]),
        "output_schema": spec["schema"],
        "guardrails": GUARDRAILS,
    }
    if fmt == "openai":
        pack["request"] = {
            "messages": pack["messages"],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": spec["name"], "strict": True,
                                                "schema": spec["schema"]}},
        }
    elif fmt == "anthropic":
        pack["request"] = {
            "system": spec["system"],
            "messages": [{"role": "user", "content": ctx["user_text"]}],
            "tools": [{"name": spec["name"], "description": spec["label"],
                       "input_schema": spec["schema"]}],
            "tool_choice": {"type": "tool", "name": spec["name"]},
        }
    elif fmt == "gemini":
        pack["request"] = {
            "system_instruction": {"parts": [{"text": spec["system"]}]},
            "contents": [{"role": "user", "parts": [{"text": ctx["user_text"]}]}],
            "generation_config": {"response_mime_type": "application/json",
                                  "response_schema": spec["schema"]},
        }
    return pack, None


def _schema_summary(schema):
    """把 JSON Schema 翻成人话字段表，弱一点的模型也能照着填。"""
    props = schema.get("properties") or {}
    required = set(schema.get("required") or [])
    lines = []
    for key, meta in props.items():
        kind = meta.get("type") or "string"
        if kind == "array":
            item = (meta.get("items") or {})
            kind = "数组<" + (item.get("type") or "object") + ">"
        elif kind == "object":
            kind = "对象"
        desc = meta.get("description") or ""
        lines.append("- `%s`（%s%s）%s" % (key, kind, "，必填" if key in required else "",
                                           ("：" + desc) if desc else ""))
    return lines


def ai_handoff_prompt(owner, qs):
    """拼成一段可直接粘贴到任意聊天模型的提示词（Markdown）。"""
    ctx, err = _handoff_context(owner, qs)
    if err:
        return None, err
    spec = ctx["spec"]
    lines = [
        "# 任务：" + spec["label"],
        "",
        "## 角色",
        spec["system"],
        "",
        "## 材料（只认下面这些，不许补充或编造）",
        ctx["user_text"],
        "",
        "## 输出格式",
        "只输出一个 JSON 对象，不要 markdown 代码块，不要任何解释。字段如下：",
    ]
    lines.extend(_schema_summary(spec["schema"]))
    lines.extend([
        "",
        "完整的 JSON Schema（可用来校验返回值）：",
        "```json",
        json.dumps(spec["schema"], ensure_ascii=False, indent=2),
        "```",
        "",
        "## 硬性约束",
    ])
    lines.extend("- " + item for item in GUARDRAILS)
    return "\n".join(lines) + "\n", None


def health():
    from . import executor
    return {"schema": "lct.integration.v1", "kind": "health", "ok": True,
            "api_version": API_VERSION, "generated_at": db.now(),
            "db": db.backend_info(),
            "engine": {"mode": executor.mode(), "label": executor.LABELS.get(executor.mode(), "")}}
