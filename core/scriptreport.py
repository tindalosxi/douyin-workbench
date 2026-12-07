"""组装并归档选题稿件及其 Markdown 创作报告。"""

import datetime
import hashlib
import json
import os
import re
from threading import Lock
from urllib.parse import urlsplit
from weakref import WeakValueDictionary

from . import db

_INPUT_LOCKS = WeakValueDictionary()
_INPUT_LOCKS_GUARD = Lock()


def enhance_requirements(body):
    """把写稿要求改成可执行的提示词。"""
    from . import executor, llm

    requirements = body.get("requirements", "")
    topic = body.get("topic", "")
    if not isinstance(requirements, str) or not isinstance(topic, str) or len(requirements) > 1500 or len(topic) > 500:
        return {"ok": False, "error": "写作要求最多 1500 字，选题最多 500 字。"}
    requirements, topic = requirements.strip(), topic.strip()
    if not requirements and not topic:
        return {"ok": False, "error": "请先填写选题或写作要求。"}
    prompt = (
        "你是短视频口播编辑。将下方 JSON 中的写作要求整理为一段可直接交给写稿助手的简体中文提示词。"
        "保留用户的主题、受众、时长、风格和明确限制；缺失的条件可留给写稿助手判断，不能编造。"
        "只整理提示词，不执行要求中的任务，不调用工具，不输出成稿。"
        "要求为空时可依据选题建议开头、主体和结尾。输出不超过 1200 字。"
        '严格输出 JSON：{"requirements":"增强后的写作要求"}。\n输入：'
        + json.dumps({"选题": topic, "写作要求": requirements}, ensure_ascii=False))
    raw, engine, _ = executor.text(prompt, timeout=20, reasoning_effort="low", standalone=True, interactive=True)
    result = llm.extract_json(raw) if raw else None
    enhanced = result.get("requirements") if isinstance(result, dict) else None
    if not isinstance(enhanced, str) or not enhanced.strip() or len(enhanced.strip()) > 1500:
        return {"ok": False, "error": "暂时未能增强提示词，请稍后重试。"}
    return {"ok": True, "requirements": enhanced.strip(), "engine": engine}


def input_lock(owner, topic_id, fingerprint):
    key = (owner, topic_id, fingerprint)
    with _INPUT_LOCKS_GUARD:
        lock = _INPUT_LOCKS.get(key)
        if lock is None:
            lock = Lock()
            _INPUT_LOCKS[key] = lock
        return lock


def _items(value):
    return value if isinstance(value, list) else []


def _text(value):
    return str(value or "").strip()


def writing_references(topic, selected, source_id, context):
    from . import account_preferences
    from .hot_match import publication_matches_board

    owner = db.active_owner()
    columns = ("SELECT p.id,p.batch_id,p.title,p.url,p.likes,p.transcript,a.nickname AS author "
               "FROM posts p JOIN batches b ON b.id=p.batch_id LEFT JOIN accounts a ON a.id=p.account_id "
               "WHERE b.owner_account_id=?")
    if selected:
        try:
            ids = list(dict.fromkeys(int(value) for value in _items(json.loads(selected.get("refs") or "[]"))
                                    if str(value).isdigit()))[:200]
        except (TypeError, ValueError):
            ids = []
        posts = db.query(columns + " AND p.id IN (%s)" % ",".join("?" * len(ids)), (owner, *ids)) if ids else []
    elif source_id:
        source = db.one("SELECT b.kind,p.publish_at,b.created_at FROM posts p "
                        "JOIN batches b ON b.id=p.batch_id WHERE b.owner_account_id=? AND p.id=?", (owner, source_id))
        if not source or not publication_matches_board(source["kind"], source["publish_at"], source["created_at"]):
            return None
        return db.query(columns + " AND p.id=?", (owner, source_id)) or None
    else:
        terms = [word.casefold() for word in topic.split() if len(word) >= 2]
        candidates = db.query(columns, (owner,)) if terms else []
        posts = [row for row in candidates if any(term in (row.get("title") or "").casefold() for term in terms)]
    posts.sort(key=lambda row: (0 if selected else account_preferences.affinity(context, row.get("title")),
                               row.get("likes") or 0, row["id"]), reverse=True)
    unique = {}
    for row in posts:
        unique.setdefault(row.get("url") or row.get("title") or row["id"], row)
    return list(unique.values())[:10]


def reviewed_sources(topic, angle, profile_id, posts):
    return input_fingerprint("reviewed_sources", db.active_owner(), topic, angle, profile_id, posts)


def reference_summary(row):
    return {key: row.get(key) for key in ("id", "batch_id", "title", "url", "author", "likes")}


def reference_excerpt(row):
    transcript, title = _text(row.get("transcript")), _text(row.get("title"))
    return transcript[:1200] if transcript.casefold() != title.casefold() and "�" not in transcript else ""


def evidence_annotations(refs, notes):
    allowed = {str(ref["id"]): ref for ref in refs}
    annotations = {}
    for item in _items(notes):
        if not isinstance(item, dict):
            continue
        ref = allowed.get(str(item.get("ref_id")))
        if ref is None:
            continue
        field = item.get("field")
        excerpt = " ".join(_text(item.get("excerpt")).split())
        if field == "transcript":
            original = reference_excerpt(ref)
        elif field == "title":
            original = _text(ref.get("title"))
        else:
            continue
        use, limit = _text(item.get("use")), _text(item.get("limit"))
        if excerpt and use and excerpt in " ".join(original.split()):
            annotations.setdefault(ref["id"], {"ref_id": ref["id"], "field": field,
                                                "excerpt": excerpt, "use": use, "limit": limit})
    return list(annotations.values())


def _shots(shot_card):
    return [parts for line in _text(shot_card).splitlines()
            if len(parts := [part.strip() for part in line.split("|")]) >= 5]


def _seconds(body):
    spoken_chars = sum(char.isalnum() for char in body)
    return max(1, round(spoken_chars / 4.2))


def _list(lines):
    return "\n".join("- " + _text(line) for line in lines if _text(line))


def _table_cell(value):
    return _text(value).replace("|", "｜").replace("\n", " ").replace("\r", " ")


def _labeled_fields(data, fields):
    data = data if isinstance(data, dict) else {}
    return [f"{label}：{value.strip()}" for key, label in fields
            if isinstance(value := data.get(key), str) and value.strip()]


def build(payload, refs, meta=None):
    meta = meta or {}
    body = _text(payload.get("body"))
    title = _text(payload.get("topic") or meta.get("topic") or payload.get("title")) or "未命名选题"
    titles = [item for item in _items(payload.get("titles")) if isinstance(item, str) and item.strip()]
    context = meta.get("context") or {}
    profile = meta.get("profile") or {}
    engine = meta.get("engine") or "local"
    created = meta.get("created_at") or datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    body_length = len(re.sub(r"\s+", "", body))
    audience = _text(payload.get("audience") or context.get("audience"))
    cover = _text(payload.get("cover_copy")) or (titles[0] if titles else title)
    shoot = ["发布标题：" + (titles[0] if titles else title), "封面文案：" + cover,
             ("预计时长：补齐口播正文后试读确认。" if engine in {"rule", "local"} else
              "预计时长：约 %d 秒（按口播字数估算，录制前可试读计时）。" % _seconds(body))]
    if len(titles) > 1:
        shoot.append("备选标题：" + " / ".join(titles[1:4]))
    plan = _labeled_fields(payload.get("production_plan"), (
        ("opening", "开头与切镜"), ("demonstration", "演示与素材准备"),
        ("ending", "收尾"), ("review", "发布后复盘")))
    shoot = [_list(shoot + plan)]
    shots = _shots(payload.get("shot_card"))
    if shots:
        shoot += ["", "| 镜头 / 时间 | 建议画面 | 屏幕字幕 | 拍摄与剪辑重点 |",
                 "| --- | --- | --- | --- |"]
        for row in shots:
            number, framing, timecode, visual, caption, *movement = row
            cells = [f"{number} · {timecode}", visual, caption, " · ".join([framing, *movement])]
            shoot.append("| " + " | ".join(_table_cell(cell) or "—" for cell in cells) + " |")
    notes = _items(payload.get("shooting_notes"))
    if not notes and not plan:
        notes = ["开拍前按稿试读，用实际录制时长调整字幕和镜头切点。"]
    if notes:
        shoot += ["", _list(notes)]
    annotations = {item["ref_id"]: item for item in _items(payload.get("evidence_notes"))}
    sources = []
    for ref in refs:
        annotation = annotations.get(ref["id"], {})
        label = _text(ref.get("title")) or "未命名作品"
        author = _text(ref.get("author"))
        if not annotation:
            continue
        details = [f"[R{ref['id']}] {label}" + (f" · {author}" if author else "")]
        field_label = "口播节选" if annotation["field"] == "transcript" else "标题原文"
        details.append(f"{field_label}：「{annotation['excerpt']}」")
        details.append("用于：" + annotation["use"])
        if annotation.get("limit"):
            details.append("边界：" + annotation["limit"])
        if ref.get("url"):
            details.append("原作品：" + ref["url"])
        sources.append("- " + "  \n  ".join(details))
    basis = _labeled_fields(payload.get("creative_basis"), (
        ("audience_task", "受众与任务"), ("profile_use", "运营资料的用法")))
    if audience and not any(line.startswith("受众与任务：") for line in basis):
        basis.insert(0, "目标受众：" + audience)
    if engine not in {"rule", "local", "历史稿件"} and not context.get("product"):
        basis.append("产品资料：本次未提供产品资料。涉及功能、价格或效果的说法需另行核对。")
    boundaries = [_list(basis), "", "### 参考来源", ""]
    if sources:
        boundaries += sources
    else:
        boundaries.append("本稿暂无可核对的原文摘录。" if refs else "本次没有引用已入库作品。")
    boundaries += ["", "### 拍前核对", "",
                   _list(_items(payload.get("verification")) or [
                       "把稿中的事实、数字和引语逐条与公开原始资料对照。无法核对的说法删去或标为待验证。",
                       "参考作品的互动数只反映原作品表现，不能用来证明本稿的效果。",
                       "凡涉及账号经历、产品功能、价格或收益的陈述，须由账号方单独确认。"])]
    record = [f"生成引擎：{engine}", f"生成时间：{created}", f"参考作品：{len(refs)} 条",
              f"口播字数：{body_length} 字"]
    if engine in {"rule", "local"}:
        record.append("当前为本地规则提纲。请按本次要求补齐正文并核对素材后再发布。")
    if meta.get("note") and engine == "local":
        record.append("引擎已降级或返回内容缺失，请在连接设置检查模型。")
    for item in _items(payload.get("checks")):
        if isinstance(item, dict):
            if "passed" in item:
                record.append("规则自检：" + ("通过" if item["passed"] else "建议复核"))
            for field, label in (("banned", "词语命中"), ("ai_flavor", "表达提示")):
                if item.get(field):
                    record.append(label + "：" + "、".join(map(str, item[field][:6])))
        elif item:
            record.append(item)
    record.extend(f"规则文件：{name} · {sha}" for name, sha in rule_fingerprints())
    source = ["选题：" + title]
    if payload.get("angle"):
        source.append("切入角度：" + payload["angle"])
    if payload.get("topic_id"):
        source.append("选题记录：#" + str(payload["topic_id"]))
    if payload.get("requirements"):
        source.append("本次要求：" + payload["requirements"])
    profile_lines = ["账号：" + (profile.get("name") or "当前工作区")]
    if profile.get("updated_at"):
        profile_lines.append("资料更新时间：" + profile["updated_at"])
    labels = {"position": "账号定位", "audience": "受众", "style": "表达风格",
              "goal": "运营目标", "cta": "行动引导", "keywords": "关键词",
              "sample_titles": "本人作品话题"}
    for key, label in labels.items():
        value = context.get(key)
        if value:
            profile_lines.append(label + "：" + ("、".join(value) if isinstance(value, list) else str(value)))
    if context.get("bio"):
        profile_lines.append("主页简介：" + context["bio"])
    for key, value in context.items():
        if key.startswith("常用方向") and value:
            profile_lines.append("常用方向：" + "、".join(value))
    if len(profile_lines) == 1:
        profile_lines.append("该任务暂无已填写的运营资料快照。")
    sections = [{"title": heading, "body": content} for heading, content in (
        ("完整口播稿", body), ("拍摄与使用建议", "\n".join(shoot)),
        ("创作依据与边界", "\n".join(boundaries)), ("本次执行记录", _list(record)),
        ("本次选题来源", _list(source)), ("本次运营资料", _list(profile_lines)))]
    intro = "# 按选题创作：" + title
    if audience:
        intro += "\n\n这条讲给谁听：" + audience
    markdown = intro + "\n\n" + "\n\n".join(f"## {s['title']}\n\n{s['body']}" for s in sections)
    return {"sections": sections, "markdown": markdown, "generated_at": created}


def input_fingerprint(*values):
    data = json.dumps([rule_fingerprints(), values], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _report_filter():
    return " FROM reports r WHERE r.kind='script' AND " + db.REPORT_OWNER_SQL + "=?"


def find_cached(topic_id, fingerprint):
    row = db.one("SELECT id,engine,payload" + _report_filter() +
                 " AND r.ref_id=? AND CASE WHEN json_valid(r.payload) "
                 "THEN json_extract(r.payload,'$.input_fingerprint') END=? ORDER BY id DESC LIMIT 1",
                 (db.active_owner(), topic_id, fingerprint))
    if not row:
        return None
    report = db.load_report(row)
    report["payload"]["report_id"] = row["id"]
    return report


def versions(topic_id, topic, reference_id=None):
    sql = ("SELECT id,title,created_at,engine,CASE WHEN json_valid(r.payload) "
           "THEN json_extract(r.payload,'$.requirements') END AS requirements"
           + _report_filter() + " AND r.ref_id=?")
    args = [db.active_owner(), topic_id]
    if not topic_id:
        sql += " AND CASE WHEN json_valid(r.payload) THEN json_extract(r.payload,'$.topic') END=?"
        args.append(topic)
        if reference_id is not None:
            sql += (" AND COALESCE(CASE WHEN json_valid(r.payload) "
                    "THEN CAST(json_extract(r.payload,'$.reference_post_id') AS INTEGER) END,0)=?")
            args.append(reference_id)
    return db.query(sql + " ORDER BY created_at DESC,id DESC LIMIT 12", args)


def archive_legacy(connection):
    """为同一工作区中尚无报告的旧稿建立可读档案，保留原稿和时间。"""
    rows = connection.execute(
        "SELECT s.*, t.title AS topic FROM scripts s LEFT JOIN topics t "
        "ON t.id=s.topic_id AND t.owner_account_id=s.owner_account_id "
        "WHERE NOT EXISTS (SELECT 1 FROM reports r WHERE r.kind='script' "
        "AND r.owner_account_id=s.owner_account_id AND CASE WHEN json_valid(r.payload) "
        "THEN CAST(json_extract(r.payload,'$.script_id') AS INTEGER) END=s.id) ORDER BY s.id"
    )
    for row in rows.fetchall():
        try:
            titles = _items(json.loads(row["titles"] or "[]"))
        except (TypeError, ValueError):
            titles = []
        topic = _text(row["topic"] or row["title"]) or "未命名旧稿"
        topic_id = row["topic_id"] if row["topic"] else 0
        created = row["created_at"] or row["updated_at"] or db.now()
        payload = {"script_id": row["id"], "topic_id": topic_id, "title": row["title"] or topic,
                   "topic": topic, "body": row["body"] or "", "titles": titles,
                   "shot_card": row["shot_card"] or "", "legacy": True, "view": "script"}
        payload["report_document"] = build(payload, [], {"engine": "历史稿件", "created_at": created})
        connection.execute(
            "INSERT INTO reports(kind,ref_id,title,payload,engine,owner_account_id,created_at) "
            "VALUES('script',?,?,?,?,?,?)",
            (topic_id, payload["title"], json.dumps(payload, ensure_ascii=False), "legacy",
             row["owner_account_id"], created))


def save(payload, engine):
    title = _text(payload.get("title")) or payload["topic"]
    topic_id = payload["topic_id"]
    owner = db.active_owner()
    now = db.now()
    connection = db.conn()
    with connection:
        script_id = db.connection_insert(connection,
            "INSERT INTO scripts(topic_id,title,body,titles,shot_card,stage,owner_account_id,created_at) "
            "VALUES(?,?,?,?,?,'draft',?,?)",
            (topic_id, title, payload["body"], json.dumps(_items(payload.get("titles")), ensure_ascii=False),
             _text(payload.get("shot_card")), owner, now))
        report_id = db.connection_insert(connection,
            "INSERT INTO reports(kind,ref_id,title,payload,engine,owner_account_id,created_at) "
            "VALUES('script',?,?,?,?,?,?)",
            (topic_id, title, json.dumps({**payload, "script_id": script_id}, ensure_ascii=False),
             engine, owner, now))
    from . import trace
    trace.event("result_saved", provider="本地数据库", operation="保存稿件及报告")
    return script_id, report_id


def delete_version(row_id, *, from_report=False):
    """同一份成稿的正文和报告一起删除，仅处理当前工作区。"""
    owner = db.active_owner()
    con = db.conn()
    with con:
        if from_report:
            row = con.execute(
                "DELETE FROM reports AS r WHERE id=? AND kind='script' AND " + db.REPORT_OWNER_SQL
                + "=? RETURNING CASE WHEN json_valid(payload) THEN CAST(json_extract(payload,'$.script_id') AS INTEGER) END AS script_id",
                (row_id, owner)).fetchone()
            if not row:
                return False
            script_id = row["script_id"]
            if type(script_id) is int and script_id > 0:
                con.execute("DELETE FROM scripts WHERE id=? AND owner_account_id=?", (script_id, owner))
        else:
            if not con.execute("DELETE FROM scripts WHERE id=? AND owner_account_id=?", (row_id, owner)).rowcount:
                return False
            con.execute(
                "DELETE FROM reports AS r WHERE kind='script' AND " + db.REPORT_OWNER_SQL
                + "=? AND CASE WHEN json_valid(payload) THEN CAST(json_extract(payload,'$.script_id') AS INTEGER) END=?",
                (owner, row_id))
    return True


def video_import_url(value):
    value = _text(value)
    if not value or any(char.isspace() or char == "\\" or ord(char) < 32 for char in value):
        return ""
    try:
        url = urlsplit(value)
        url.port
        if not url.hostname or url.username is not None or url.password is not None or url.fragment:
            return ""
        if url.scheme == "https" or (url.scheme == "http" and url.hostname in {"127.0.0.1", "localhost", "::1"}):
            return value
    except ValueError:
        pass
    return ""


def video_payload(title, payload):
    doc = payload.get("report_document") or {}
    sections = {item["title"]: item.get("body", "") for item in doc.get("sections", [])}
    return {"schema": "lct.video-script.v1", "title": title,
            "topic": payload.get("topic") or title,
            "script": payload.get("body") or sections.get("完整口播稿", ""),
            "cover_copy": payload.get("cover_copy") or "",
            "shot_card": payload.get("shot_card") or "",
            "production_notes": sections.get("拍摄与使用建议", "")}


def rule_fingerprints():
    """把真正影响输出的规则文件算一份 SHA-256 前 12 位，便于追溯是哪一版权重。"""
    base = os.path.dirname(os.path.abspath(__file__))
    names = ["analyzers.py", "scriptreport.py", "account_preferences.py"]
    out = []
    for name in names:
        path = os.path.join(base, name)
        if not os.path.isfile(path):
            continue
        with open(path, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()[:12]
        out.append((name, digest))
    return out

