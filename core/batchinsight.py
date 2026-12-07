"""从已保存的榜单样本生成可追溯的解读报告。

Design rules, in line with this project's honesty boundary:
  * Every number comes from rows actually saved in that batch.
  * Anything the platform withholds (播放量 for douyin web, missing heat, missing cover)
    is reported as unavailable, never guessed or back-filled.
  * Every claim carries an [Rn] citation that maps back to a real post id, so the
    reader can always trace a sentence to the row it came from.
"""
import json
import re
import statistics
import threading
import time
from collections import defaultdict

from . import analyzers, batches, dashboard, db, ranking_conclusions, ranking_methods

_wake = threading.Event()
_worker = None


def schedule(batch_id):
    """素材写入后统一排队。连续写入同一批时合并处理。"""
    db.execute(
        "INSERT INTO batch_insight_jobs(batch_id,revision,due_at) "
        "SELECT id,?,? FROM batches WHERE id=? AND kind<>'storyboard' "
        "ON CONFLICT(batch_id) DO UPDATE SET revision=excluded.revision,due_at=excluded.due_at",
        (time.time_ns(), int(time.time()) + 8, batch_id))
    _wake.set()


def pending(batch_id, owner):
    return bool(db.one("SELECT 1 FROM batch_insight_jobs j JOIN batches b ON b.id=j.batch_id "
                       "WHERE b.id=? AND b.owner_account_id=?", (batch_id, owner)))


def process_pending(owner):
    with db.task_workspace(owner):
        job = db.one("SELECT j.* FROM batch_insight_jobs j JOIN batches b ON b.id=j.batch_id "
                     "WHERE b.owner_account_id=? AND j.due_at<=? ORDER BY j.due_at,j.batch_id LIMIT 1",
                     (owner, int(time.time())))
        if not job:
            return False
        bid, revision = job["batch_id"], job["revision"]
        saved = latest(bid).get("data") or {}
        rows, _ = _batch_rows(bid)
        current_ids = {row["id"] for row in rows}
        covered = {row.get("id") for row in saved.get("citations", [])}
        if current_ids and (current_ids != covered or len(saved.get("sections", [])) < 11):
            try:
                result = build(bid, use_profile=True, synthesize=True)
            except Exception:
                db.execute("UPDATE batch_insight_jobs SET due_at=? WHERE batch_id=? AND revision=?",
                           (int(time.time()) + 60, bid, revision))
                raise
            if not result.get("ok") and result.get("error") not in ("EMPTY_BATCH", "BATCH_NOT_FOUND"):
                db.execute("UPDATE batch_insight_jobs SET due_at=? WHERE batch_id=? AND revision=?",
                           (int(time.time()) + 60, bid, revision))
                return True
        db.execute("DELETE FROM batch_insight_jobs WHERE batch_id=? AND revision=?", (bid, revision))
        return True


def _run_pending():
    while True:
        try:
            if process_pending(db.active_owner()):
                continue
        except Exception:
            db.close_connection()
        _wake.wait(3)
        _wake.clear()


def start():
    global _worker
    if not _worker or not _worker.is_alive():
        _worker = threading.Thread(target=_run_pending, name="workbench-batch-insight", daemon=True)
        _worker.start()


def _val(r, key):
    return float(r.get(key, 0) or 0)


def _short(n):
    return dashboard.short(n)


def _refs(lst):
    """Render a citation list as [R1][R2], matching the reference product's style."""
    return "".join("[%s]" % x for x in (lst or []))


def _author(r):
    try:
        raw = json.loads(r.get("raw") or "{}")
    except (ValueError, TypeError):
        return ""
    return str(raw.get("nickname") or raw.get("博主") or raw.get("author") or "")[:24]


def _followers(r):
    try:
        raw = json.loads(r.get("raw") or "{}")
    except (ValueError, TypeError):
        return 0
    try:
        return int(raw.get("followers") or 0)
    except (ValueError, TypeError):
        return 0


def _clean(t, n=26):
    t = re.sub(r"#\S+", "", (t or "")).strip()
    return t[:n] or "未命名作品"


def _batch_rows(batch_id):
    rows = batches.batch_posts(batch_id, limit=5000)
    if not rows:
        return rows, "likes"
    play_ok = all(_val(r, "plays") > 0 for r in rows)
    key = "plays" if play_ok else "likes"
    rows.sort(key=lambda r: _val(r, key), reverse=True)
    return rows, key


def _sample_text(text, limit=100):
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit].translate(
        str.maketrans("[]|<>", "［］｜＜＞"))


def _evidence_sample(rows):
    middle = max(0, len(rows) // 2 - 1)
    return list({row["id"]: row for row in rows[:3] + rows[middle:middle + 3] + rows[-3:]}.values())


def _comment_evidence(rows, cite_of):
    urls = {}
    for row in rows:
        if row.get("url"):
            urls.setdefault(row["url"], cite_of[row["id"]])
    comments = db.query(
        "SELECT post_url,content,likes FROM (SELECT post_url,content,likes, "
        "ROW_NUMBER() OVER (PARTITION BY post_url ORDER BY likes DESC,id DESC) AS position FROM comments "
        "WHERE post_url IN (SELECT value FROM json_each(?)) AND TRIM(content)<>'') WHERE position<=20 "
        "ORDER BY likes DESC,post_url", (json.dumps(list(urls)),))
    summary = "按作品链接去重后，本批 %d 条链接中有 %d 条留有评论。每条最多使用 20 条已保存样本，共 %d 条。" % (
        len(urls), len({item["post_url"] for item in comments}), len(comments))
    if not comments:
        return [summary, "本节没有观众反馈证据。"], [], []
    groups = [
        ("资源、工具或价格", r"链接|下载|模板|资料|教程在哪|收费|价格|多少钱|免费|怎么买",
         "拍资源获取或使用说明，写清版本、成本和适用条件"),
        ("操作卡点与疑问", r"[？?]|怎么|如何|哪里|有没有|能不能|为什么|可以吗|失败|报错|不会",
         "选可复现的问题，录出原始输入、操作和核对结果"),
        ("异议与适用条件", r"不适合|不一样|不对|不行|前提|因人而异|夸张|没用|不认同",
         "用两个使用情境验证差异，再说明适用边界"),
        ("经验反馈", r"我试了|我用过|我也是|亲测|试过|我遇到|我做了",
         "把经验当作待复核案例，保留条件和失败分支"),
    ]
    grouped = defaultdict(list)
    for item in comments:
        label = next((label for label, pattern, _ in groups if re.search(pattern, item["content"])), "其他或未归类")
        grouped[label].append(item)

    def quote(item):
        return "[%s]「%s」" % (urls[item["post_url"]], _sample_text(item["content"], 85))

    details, questions = [], []
    for label, _, action in groups:
        items = grouped[label]
        if items:
            quotes = " / ".join(dict.fromkeys(quote(item) for item in items[:2]))
            details.append((label, "%d/%d 条" % (len(items), len(comments)),
                            "%d 条作品" % len({item["post_url"] for item in items}), quotes, action))
        if label in ("资源、工具或价格", "操作卡点与疑问"):
            questions.extend(quote(item) for item in items[:3])
    remaining = len(grouped["其他或未归类"])
    notes = [summary, "按明确用词顺序归类，每条只计一次。其他或未归类 %d 条。高赞样本可能放大已有意见，"
             "类别比例只描述这里的留存评论。" % remaining]
    if details:
        notes += ["### 评论主题与可验证问题",
                  _table(["线索类别", "评论数", "作品覆盖", "评论摘录", "下一条怎么验证"], details)]
    return notes, questions, details


def _table(headers, rows):
    return "\n".join(["| " + " | ".join(headers) + " |",
                      "|" + "---|" * len(headers),
                      *("| " + " | ".join(cells) + " |" for cells in rows)])


def _opening_groups(transcripts, cite_of):
    groups = defaultdict(list)
    for post_id, text in transcripts.items():
        opening = re.split(r"(?<=[。！？!?])|\n", text, maxsplit=1)[0][:110] or text[:110]
        groups[analyzers.classify_hook(opening)].append((cite_of[post_id], opening))
    effects = {"悬念式": "先给出信息缺口，正文需及时回答", "否定式": "先指出常见做法的问题，再给修正条件",
               "数字式": "先让步骤或规模具体化，涉及效果的数字需核实", "清单式": "为观众建立观看顺序",
               "提问式": "帮观众对号入座，结尾应回到同一个问题", "身份共鸣": "先说明内容适合谁",
               "结果前置": "先交付价值预期，再展示实现过程", "对比式": "先建立比较对象和判断标准"}
    return [
        (label, "%d/%d（%.1f%%）" % (len(items), len(transcripts), len(items) / len(transcripts) * 100),
         _refs([ref for ref, _ in items[:3]]), "「%s」。%s" % (_sample_text(items[0][1]),
             effects.get(label, "适合直接交代对象或情境，仍需核对后续是否给出具体动作")))
        for label, items in sorted(groups.items(), key=lambda item: -len(item[1]))
    ]


def _interaction_details(rows, topic_rows, comment_groups, example):
    fields = (("likes", "点赞"), ("comments", "评论"), ("collects", "收藏"), ("shares", "分享"))
    distribution, comparisons, topic_patterns = [], [], []
    leaders = []
    n = len(rows)
    likes_median = statistics.median(_val(row, "likes") for row in rows)
    minimum_likes = max(10, likes_median)
    for field, label in fields:
        ranked = sorted(rows, key=lambda row: _val(row, field), reverse=True)
        values = [_val(row, field) for row in ranked]
        positive = sum(value > 0 for value in values)
        total = sum(values)
        top_count = min(5, positive)
        distribution.append((
            label, "%d/%d" % (positive, n), _short(statistics.median(values)), _short(total),
            "前 %d 条占 %.1f%%" % (top_count, sum(values[:top_count]) / total * 100) if total else "—",
        ))
        if not positive or field == "likes":
            continue
        leader = ranked[0]
        leaders.append((label, leader))
        examples = [example(row) + "（%s %s）" % (label, _short(_val(row, field))) for row in ranked[:min(3, positive)]]
        comparisons.append((label, " / ".join(examples)))

    paragraphs = [
        "### 互动分布与头部集中度",
        "按作品汇总已保存的互动计数。非零覆盖帮助判断有多少作品可用于对照。零值也可能来自缺报。"
        "中位数包含零值。各指标的前五条按本指标独立排序。",
        _table(["行为", "非零作品", "每条中位数", "样本合计", "头部贡献"], distribution),
    ]
    if comparisons:
        paragraphs += ["### 各行为的代表作品", _table(["行为", "该指标前三条非零作品"], comparisons)]
    if len(leaders) > 1 and len({item["id"] for _, item in leaders}) == 1:
        paragraphs.append("同一条作品同时领跑 %s。把它视为一个头部案例。判断共性前，先看表中其他作品是否也出现同类互动。" %
                          "、".join(label for label, _ in leaders))
    for field, label in fields[1:]:
        eligible = [row for row in rows if _val(row, "likes") >= minimum_likes and _val(row, field) >= 3]
        if eligible:
            best = max(eligible, key=lambda row: _val(row, field) / _val(row, "likes"))
            topic_patterns.append((label, "%d 条" % len(eligible), example(best),
                                   "%.1f 次" % (_val(best, field) / _val(best, "likes") * 100)))
    paragraphs += ["### 同等关注量下，哪些作品值得回看",
                   "在点赞至少 %s、对应行为至少 3 次的作品中，按每 100 个点赞对应的互动次数找候选。"
                   "这个口径用于发现偏重某类行为的作品，曝光和用户重叠无法从中推算。" % _short(minimum_likes)]
    if topic_patterns:
        paragraphs.append(_table(["行为", "符合分母条件", "观察候选", "每 100 赞对应"], topic_patterns))
    else:
        paragraphs.append("暂无满足分母条件的候选。后续可在同题样本积累后进行对照。")
    if topic_rows:
        topic_patterns = []
        for word, hits in list(topic_rows.items())[:5]:
            if len(hits) < 2:
                continue
            counts = [_short(statistics.median(_val(row, key) for row in hits)) for key, _ in fields[1:]]
            topic_patterns.append((_sample_text(word, 40), str(len(hits)), *counts, example(hits[0])))
        if topic_patterns:
            paragraphs += ["### 不同选题引发哪些行为",
                           "分组以标题词命中为准。作品可进入多个题材，分组结果适合提出拍摄假设。",
                           _table(["题材", "作品数", "评论中位数", "收藏中位数", "分享中位数", "榜内代表"], topic_patterns)]
    paragraphs += ["### 受众需求与待验证假设"]
    if comment_groups:
        paragraphs.append(_table(["线索", "样本数", "覆盖作品", "实际留言", "如何验证"], comment_groups))
    else:
        paragraphs.append("当前留存评论中没有足以归类的明确需求。可以先从代表作品建立假设，"
                          "分别验证观众是否需要步骤说明、可回看的材料或同题对照。")
    paragraphs.append("先区分观众说了什么和实际做了什么。收藏量可提示复看价值，评论可提示表达或操作障碍。"
                      "要判断付费意愿、成交或真实人群画像，仍需相应来源。")
    return paragraphs


def analysis_context(use_profile, profile_id=0, product_id=0):
    from . import profiles

    owner = db.active_owner()
    profile = profiles.get(profile_id) if profile_id else None
    if profile_id and (not use_profile or not profile):
        return None, "PROFILE_NOT_FOUND"
    context = profiles.active_context(profile_id=profile_id) if use_profile else {}
    context.pop("product", None)
    if profile:
        context["profile_name"] = profile["name"]
        context["profile_updated_at"] = profile["updated_at"]
    if product_id:
        product = db.one("SELECT name,detail FROM products WHERE id=? AND owner_account_id=?", (product_id, owner))
        if not product:
            return None, "PRODUCT_NOT_FOUND"
        context["product"] = " · ".join(value for value in (product["name"], product["detail"]) if value)
    return context, ""


def build(batch_id, requirements="", use_profile=False, synthesize=False, *, profile_id=0, product_id=0):
    batch = db.one("SELECT * FROM batches WHERE id=? AND owner_account_id=?", (batch_id, db.active_owner()))
    if not batch:
        return {"ok": False, "error": "BATCH_NOT_FOUND"}
    job = db.one("SELECT revision FROM batch_insight_jobs WHERE batch_id=?", (batch_id,))
    rows, key = _batch_rows(batch_id)
    if not rows:
        return {"ok": False, "error": "EMPTY_BATCH", "message": "这一批还没有作品，先采集再解读。"}

    metric = "播放量" if key == "plays" else "点赞量"
    n = len(rows)
    vals = [_val(row, key) for row in rows]
    median, top_v, min_v = statistics.median(vals), vals[0], vals[-1]
    p75 = sorted(vals)[max(0, (3 * n + 3) // 4 - 1)]
    top_ratio = top_v / median if median else 0
    citations, cite_of = [], {}
    for i, row in enumerate(rows, 1):
        ref = "R%d" % i
        cite_of[row["id"]] = ref
        citations.append({"ref": ref, "id": row["id"], "title": _clean(row.get("title", ""), 80),
                          "author": _author(row), "followers": _followers(row), "value": _short(_val(row, key)),
                          "likes": int(_val(row, "likes")), "url": row.get("url", ""), "cover": row.get("cover", "")})
    citation_index = {item["ref"]: item for item in citations}

    def ref(row):
        return _refs([cite_of[row["id"]]])

    def example(row):
        item = citation_index[cite_of[row["id"]]]
        return "%s「%s」（%s %s）" % (ref(row), _sample_text(item["title"]), metric, item["value"])

    sections = []

    def section(key, title, paragraphs):
        body = "\n\n".join(paragraphs)
        refs = dict.fromkeys(re.findall(r"\[(R\d+)\]", body))
        sections.append({"key": key, "title": title, "body": body, "refs": [r for r in refs if r in citation_index]})

    keywords = analyzers.keywords([row.get("title") or "" for row in rows], 10)
    topic_rows = {word: [row for row in rows if word in (row.get("title") or "")] for word in keywords if word}
    topics = [{"word": word, "count": len(hits), "share": round(len(hits) / n * 100, 1),
               "refs": [cite_of[row["id"]] for row in hits[:3]]}
              for word, hits in topic_rows.items() if hits]
    topics.sort(key=lambda item: item["count"], reverse=True)
    topic_rows = {topic["word"]: topic_rows[topic["word"]] for topic in topics}
    lead_topic = topics[0] if topics else None
    title_topic = _sample_text(lead_topic["word"], 40) if lead_topic else "一条作品所解决的问题"
    top = rows[0]
    middle = rows[n // 2]
    distribution = ["### 榜单基线", "本批 %d 条作品的%s中位数为 %s，75%% 分位值为 %s。最高作品为 %s。%s" % (
        n, metric, _short(median), _short(p75), example(top),
        "最高值为中位数的 %.1f 倍。" % top_ratio if median else "中位数为 0，倍数无法计算。")]
    if lead_topic:
        covered = {row["id"] for topic in topics[:3] for row in topic_rows[topic["word"]]}
        distribution.append("标题中「%s」出现于 %d/%d 条（%s%%）。前三个高频词去重后覆盖 %d/%d 条。%s" % (
            title_topic, lead_topic["count"], n, lead_topic["share"], len(covered), n,
            _refs(lead_topic["refs"])))
    if len(topics) > 1:
        distribution += ["### 高频题材和相对表现",
                         _table(["题材", "样本覆盖", "组内中位数", "核对样本"], [
                             (_sample_text(topic["word"], 40), "%d/%d" % (topic["count"], n),
                              _short(statistics.median(_val(row, key) for row in topic_rows[topic["word"]])),
                              _refs(topic["refs"])) for topic in topics[:5]
                         ])]

    transcripts = {row["id"]: (row.get("transcript") or "").strip() for row in rows
                   if (row.get("transcript") or "").strip() and "\ufffd" not in row["transcript"]
                   and row["transcript"].strip().casefold() != (row.get("title") or "").strip().casefold()}
    comment_notes, questions, comment_groups = _comment_evidence(rows, cite_of)
    structure = ["批次中 %d/%d 条有可读口播文本。以下节选展示原文顺序，部分旧逐字稿没有时间码。" % (
        len(transcripts), n)]
    if topics:
        theme_rows = []
        for topic in topics[:5]:
            hits = topic_rows[topic["word"]]
            boundary = "样本少，先补一条同题对照再判断" if len(hits) == 1 else "可对照同题作品的开头、演示和结尾"
            theme_rows.append((_sample_text(topic["word"], 40), "%d/%d（%s%%）" % (len(hits), n, topic["share"]),
                               " / ".join(example(row) for row in hits[:2]), boundary))
        structure.extend(["### 选题母题", "下表按标题命中归组，单条作品可以进入多个母题。可用较高和较低的同题作品核对可迁移边界。",
                          _table(["母题", "频次", "具体证据", "可迁移价值与边界"], theme_rows)])
    if transcripts:
        structure.extend(["### 开场钩子",
                          "用可读逐字稿的首句按规则单选归类，比例的分母是 %d 条可读逐字稿。"
                          "无时间码时仅讨论话语顺序，具体落点要回看原视频。" % len(transcripts),
                          _table(["开场类型", "频次与分母", "对应作品", "原句与作用"], _opening_groups(transcripts, cite_of)),
                          "### 前中后段对照"])
    text_sample = [row for row in {item["id"]: item for item in _evidence_sample(rows) + rows}.values()
                   if row["id"] in transcripts][:3]
    for row in text_sample:
        parts = [part.strip() for part in re.split(r"(?<=[。！？!?；])|\n", transcripts[row["id"]]) if part.strip()]
        positions = [(0, "开头"), (len(parts) // 2, "中段"), (len(parts) - 1, "结尾")]
        excerpts = {index: label for index, label in reversed(positions)}
        structure.append(example(row) + "。开头句式为%s。" % analyzers.classify_hook(parts[0])
                         + " ".join("%s「%s」" % (label, _sample_text(parts[index], 75))
                                    for index, label in sorted(excerpts.items())))
    if not transcripts:
        structure += ["%s 的标题表达为「%s」。这里只能判断标题用词，视频内的开场、转折和节奏待核对。" % (
            ref(row), _sample_text(row.get("title"))) for row in rows[:3]]
    section("structure", "内容结构与表达方法", structure)

    section("engagement", "互动与受众线索", [
        *distribution, *_interaction_details(rows, topic_rows, comment_groups, example)])

    comparable = {}
    seen_pairs = set()
    for topic in topics:
        hits = topic_rows[topic["word"]]
        pair = (hits[0]["id"], hits[-1]["id"])
        if pair not in seen_pairs and _val(hits[0], key) != _val(hits[-1], key):
            comparable[topic["word"]] = hits
            seen_pairs.add(pair)
    same_topic = next(iter(comparable.values()), [])
    comparisons = []
    if same_topic:
        comparisons.append("两条标题命中同一高频词的作品表现有差异。高值样本为 %s，较低值样本为 %s。"
                           "对照两条作品的发布时间、表达和受众情境后，再判断哪些方法值得试。" % (
                               example(same_topic[0]), example(same_topic[-1])))
        comparison_rows = []
        for word, hits in list(comparable.items())[:4]:
            comparison_rows.append((_sample_text(word, 40), example(hits[0]), example(hits[-1]),
                                    "%d 条 / 中位数 %s" % (len(hits), _short(statistics.median(
                                        _val(item, key) for item in hits)))))
        comparisons += ["### 同题高低样本", _table(["同题线索", "高值作品", "低值作品", "同题基线"], comparison_rows)]
        different = [row for row in (same_topic[0], same_topic[-1]) if row["id"] in transcripts]
        if different:
            comparisons += ["### 对照作品的文本证据",
                            _table(["对照作品", "开头原句", "优先核对"],
                                   [(example(row), _sample_text(analyzers.first_sentence(transcripts[row["id"]], 110)),
                                     "标题承诺是否兑现，演示是否足够具体") for row in different])]
    if n > 1:
        baseline = middle if middle["id"] != top["id"] else rows[-1]
        comparisons.append("用榜首 %s 和基线样本 %s 对照。此处的差异只说明榜单记录，不足以确认成因。" % (
            example(top), example(baseline)))
    else:
        comparisons.append("当前只有一个样本 %s，尚无同题作品可作为反例。" % example(top))
    comparisons.append("实际判断时先检查发布时间、作者量级、样本曝光和是否有可比口播，再确定能控制的表达变量。"
                       "数据相近的同题作品更适合复拍验证。")
    section("counterexamples", "证据与反例", comparisons)

    context, error = analysis_context(use_profile, profile_id, product_id)
    if error:
        return {"ok": False, "error": error}
    focus = [str(word).strip().casefold() for word in context.get("search_focus", []) if str(word).strip()]
    matched = next((topic for topic in topics if any(
        word in topic["word"].casefold() or topic["word"].casefold() in word for word in focus
    )), None)
    method_topic = _sample_text(matched["word"], 40) if matched else title_topic
    method_examples = topic_rows.get(matched["word"], []) if matched else topic_rows.get((lead_topic or {}).get("word"), [])
    comparison_set = comparable.get(matched["word"], same_topic) if matched else same_topic
    comparison = " 与 ".join(example(row) for row in (comparison_set[0], comparison_set[-1])) if comparison_set else example(middle)
    evidence_rows = {row["id"]: row for row in text_sample + rows[:4] + comparison_set[:1] + comparison_set[-1:]}
    refs_by_id = {cite_of[row_id]: row for row_id, row in evidence_rows.items()}
    for question in questions[:4]:
        match = re.match(r"\[(R\d+)\]", question)
        if match:
            item = citation_index[match[1]]
            refs_by_id[match[1]] = rows[int(item["ref"][1:]) - 1]
    evidence = [{
        "ref": ref_id, "title": _sample_text(row.get("title"), 130), "author": citation_index[ref_id]["author"],
        "transcript_excerpt": _sample_text(transcripts.get(row["id"]), 450),
        "comment_excerpts": [question.split("]", 1)[1] for question in questions if question.startswith("[%s]" % ref_id)][:2],
    } for ref_id, row in refs_by_id.items()]
    conclusion_engine = "rule"
    synthesis = {}
    if synthesize:
        synthesis, conclusion_engine = ranking_conclusions.synthesize(evidence, context, requirements)
    opening = [synthesis[key] for key in ("overview", "evidence", "transfer") if key in synthesis]
    titled = [row for row in evidence_rows.values() if (row.get("title") or "").strip()][:3]
    position = "作品标题给出的内容入口包括%s。可对照这些入口对应的具体任务和交付物。" % "、".join(
        "%s「%s」" % (ref(row), _sample_text(_clean(row["title"], 70))) for row in titled
    ) if titled else "当前缺少可用于判断内容定位的作品标题。"
    spoken = text_sample[0] if text_sample else None
    persona = (
        "%s 开头说「%s」。这能用来核对作者如何进入话题。作品中的经历或成绩属于作者自述。" % (
            ref(spoken), _sample_text(analyzers.first_sentence(transcripts[spoken["id"]], 100)))
        if spoken else "目前可核对的是标题中的表达，作者经历和视频里的交流方式需回看作品。")
    audience = ("留存评论提出 %s。先把它作为一种具体的使用障碍，拍清出现条件和解决步骤。" % questions[0]
                if questions else "目前适合从作品用词和使用场景提出受众假设，后续用实际提问核对观众卡在哪一步。")
    if not opening:
        opening = [position + " 优先验证观众能否按作品里的步骤完成一个实际任务。"]
        examples = ["%s 的口播从「%s」切入" % (
            ref(row), _sample_text(analyzers.first_sentence(transcripts[row["id"]], 100))) for row in text_sample[:2]]
        if examples:
            opening.append("。".join(examples) + "。回看这些作品时，可对照开场先交代的是问题、操作还是结果，再判断后续有没有兑现。")
        elif len(rows) > 1:
            opening.append("%s「%s」与 %s「%s」提供了两种标题入口。回看原片可以核对它们怎样展示任务和结果。" % (
                ref(top), _sample_text(top.get("title")), ref(middle), _sample_text(middle.get("title"))))
        opening.append(audience + " 首轮试拍用自己的素材和一次可复查的操作，保留起点、关键动作与验收画面。")
    fit = [
        "### 定位、受众与商业匹配",
        "- 内容定位。%s" % synthesis.get("positioning", position),
        "- 人物表达。%s" % synthesis.get("persona", persona),
        "- 受众线索。%s" % synthesis.get("audience", audience),
        "- 运营匹配。%s" % (
            "当前账号目标为「%s」。先用真实案例验证内容是否能推进这个目标。" % _sample_text(context["goal"])
            if context.get("goal") else "当前没有明确业务目标可用于匹配，可先验证观众是否看懂并能复做。"),
        "- 商业边界。%s" % synthesis.get("commercial", "涉及转化、收入或产品效果时，需要对应的成交记录、产品资料或实测证据。"),
    ]
    section("signals", "关键结论", [*opening, *fit])
    sections.insert(0, sections.pop())
    methods = ["下面是基于本批证据设计的原创试拍方案。示范口播用于创作，拍摄时以自己的案例和实测结果替换画面。"]
    if matched:
        methods.append("与你的账号方向有交集的主题是「%s」。先选一个自身案例，记录受众从问题到结果需要的步骤。%s" % (
            _sample_text(matched["word"], 40), _refs(matched["refs"])))
    methods.extend(ranking_methods.methods(method_topic, example(method_examples[0] if method_examples else top),
                                          comparison, _sample_text(context.get("audience")),
                                          questions[0] if questions else ""))
    section("opportunities", "可复用打法", methods)
    section("next", "下一步验证", [
        "先做一组同题对照：固定题材、受众和视频长度区间，分别用「先给结果」和「先提出问题」开场。"
        "参照 %s 设置一个可达到的基线。" % example(middle),
        "在同一个发布后观察窗口记录%s与评论中的实际问题。先看各自与基线的差异，"
        "同一变化连续出现后再扩大测试。" % metric,
        "### 可直接执行的复盘表",
        _table(["验证问题", "如何拍和发布", "记录和调整条件"], [
            ("先给结果是否更清楚", "两版共用主体素材，固定题材、长度与发布观察窗口", "发布后 24 和 72 小时记录" + metric + "、收藏和实际提问"),
            ("观众到底卡在哪里", "选一个可复现的问题拍诊断，结束时请观众说出卡住的步骤", "若评论仍集中问原步骤，下一条补拍该步骤的特写"),
            ("方法能否迁移", "在另一份真实材料上复做同一个动作并保留原始结果", "若适用条件不同，修改适用说明并展示失败分支"),
        ]),
    ])

    no_cover = sum(not (row.get("cover") or "").strip() for row in rows)
    no_date = sum(not (row.get("publish_at") or "").strip() for row in rows)
    play_count = sum(_val(row, "plays") > 0 for row in rows)
    section("limits", "样本与限制", [
        "样本来自当前批次的 %d 条已保存作品。封面缺失 %d 条、发布时间缺失 %d 条、可读口播 %d 条。" % (
            n, no_cover, no_date, len(transcripts)),
        "正值播放量覆盖 %d/%d 条。本报告采用%s口径。互动量用于样本间对照，"
        "标题中的事实和账号增长原因需另行验证。" % (play_count, n, metric),
        _table(["证据", "可以用来判断", "下一步补证"], [
            ("榜单互动", "样本间表现差异和相对集中度", "比较同一发布时间窗口，积累重复样本"),
            ("作品标题", "题材词与标题表达的重复情况", "回看原片，核对标题承诺与实际内容"),
            ("逐字稿", "可读文本的句式与表达顺序", "对照视频时间码，核实开场、画面与节奏"),
            ("留存评论", "可以被复现的疑问或异议", "记录更多作品的反馈，核对样本是否偏向头部"),
        ]),
    ])
    generated_at = db.now()
    section("execution", "本次执行记录", [
        "生成时间 %s。统计使用本地规则，关键结论引擎为 %s。读取批次 #%d 的已保存标题、互动量、逐字稿和评论。" % (
            generated_at.replace("T", " ")[:16], {"rule": "本地规则", "codex": "Codex", "llm": "已配置模型"}.get(
                conclusion_engine, conclusion_engine), batch_id),
        "按%s从高到低编号 [R1] 至 %s。评论按本批作品链接读取留存样本。表达部分节选 %d 条逐字稿。" % (
            metric, ref(rows[-1]), len(text_sample)),
    ])
    if questions:
        comment_notes += ["### 可继续验证的提问", *questions[:4],
                          "优先选一个能复现的问题作为答疑。群体画像和付费意愿仍需独立证据。"]
    section("comments", "评论证据范围", comment_notes)

    profile_notes = ["当前账号定位「%s」，目标受众「%s」。" % (
        _sample_text(context.get("position") or "未填写"), _sample_text(context.get("audience") or "未填写")
    )] if use_profile else ["本次使用榜单样本的通用口径，未选用绑定账号的运营资料。"]
    if context.get("search_focus"):
        profile_notes.append("账号当前关注的方向包括 " + "、".join(_sample_text(word, 35) for word in context["search_focus"]) + "。")
    if context.get("goal"):
        profile_notes.append("运营资料里记录的目标为「%s」。验证时优先记录最贴近该目标的实际反馈。" % _sample_text(context["goal"]))
    if context.get("style"):
        profile_notes.append("现有表达要求为「%s」。试拍时可先保留该表达风格，再单独更改开场顺序。" % _sample_text(context["style"]))
    if context.get("profile_name"):
        profile_notes.append("资料：%s · 更新于 %s。" % (_sample_text(context["profile_name"]), context.get("profile_updated_at") or "未记录"))
    if context.get("product"):
        profile_notes.append("结合产品：%s。" % _sample_text(context["product"], 350))
    if requirements.strip():
        profile_notes.append("本次记录的补充要求：「%s」。" % _sample_text(requirements, 300))
    section("profile", "本次运营资料", profile_notes)

    cited = set(ref_id for part in sections for ref_id in part["refs"])
    ref_table = ["| 引用 | 作品 | %s |" % metric, "|---|---|---|"]
    ref_table += ["| [%s] | %s | %s |" % (item["ref"], _sample_text(item["title"]), item["value"])
                  for item in citations if item["ref"] in cited]
    section("sources", "作品引用", ["\n".join(ref_table)])
    name = batch.get("name") or "未命名批次"
    md = "# 榜单解读报告 · %s\n\n> 批次 #%d · %d 条作品 · %s口径\n\n" % (_sample_text(name, 150), batch_id, n, metric)
    md += "\n\n".join("## %s\n\n%s" % (part["title"], part["body"]) for part in sections) + "\n"
    payload = {
        "batch_id": batch_id, "batch_name": name, "sample": n, "metric": metric, "engine": conclusion_engine,
        "sections": sections, "citations": citations, "topics": topics,
        "stats": {"median": median, "max": top_v, "min": min_v, "p75": p75, "top_ratio": round(top_ratio, 2)},
        "completeness": {"no_cover": no_cover, "no_date": no_date, "play_missing": key == "likes"},
        "markdown": md, "generated_at": generated_at, "requirements": requirements.strip(), "use_profile": bool(use_profile),
        "profile_snapshot": context,
    }
    rid = db.save_report("batch_insight", batch_id, "榜单解读 · %s" % name, payload, conclusion_engine)
    if job:
        db.execute("DELETE FROM batch_insight_jobs WHERE batch_id=? AND revision=?", (batch_id, job["revision"]))
    payload["report_id"] = rid
    return {"ok": True, "data": payload}



def latest(batch_id):
    row = db.one("SELECT * FROM reports r WHERE kind='batch_insight' AND ref_id=? AND "
                 + db.REPORT_OWNER_SQL + "=? ORDER BY id DESC LIMIT 1", (batch_id, db.active_owner()))
    if not row:
        return {"ok": True, "data": None}
    report = db.load_report(row)
    if not saved_report_matches_batch(report):
        return {"ok": True, "data": None}
    payload = report["payload"]
    payload["report_id"] = row["id"]
    payload["saved_at"] = row["created_at"]
    return {"ok": True, "data": payload}


def export_report(owner, report_id):
    row = db.one(
        "SELECT r.*, b.name AS batch_name FROM reports r JOIN batches b ON b.id=r.ref_id "
        "WHERE r.id=? AND r.kind='batch_insight' AND b.owner_account_id=? AND " + db.REPORT_OWNER_SQL + "=?",
        (report_id, owner, owner))
    report = db.load_report(row) if row else None
    if not report or not saved_report_matches_batch(report):
        raise LookupError("当前工作区找不到这份榜单解读。")
    payload = report["payload"]
    if not isinstance(payload, dict) or not isinstance(payload.get("markdown"), str) or not payload["markdown"].strip():
        raise LookupError("这份榜单解读没有可导出的 Markdown 正文。")
    return {
        "schema": "lct.ranking-insight.v1", "report_id": report["id"], "title": report["title"],
        "created_at": report["created_at"], "markdown": payload["markdown"],
        "source": {"batch_id": report["ref_id"], "batch_name": payload.get("batch_name") or report["batch_name"],
                   "sample": payload.get("sample"), "metric": payload.get("metric")},
        "citations": [{key: item.get(key) for key in ("ref", "title", "url", "value")}
                      for item in payload.get("citations") or [] if isinstance(item, dict)],
    }


def saved_report_matches_batch(report):
    from .hot_match import DATED_BOARD_KINDS

    if report.get('kind') != 'batch_insight':
        return True
    payload = report.get('payload')
    if not isinstance(payload, dict):
        return False
    batch = db.one("SELECT kind FROM batches WHERE id=?", (report['ref_id'],))
    if not batch or batch['kind'] not in DATED_BOARD_KINDS:
        return True
    allowed = {post['id'] for post in batches.batch_posts(report['ref_id'], limit=5000)}
    return bool(allowed and payload.get('sample') == len(allowed) and
                all(ref.get('id') in allowed for ref in payload.get('citations', [])))
