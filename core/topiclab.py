"""推荐选题：从已采集素材里推出「你下一条该拍什么」。

规则优先，不依赖大模型：适配分是五个可解释维度的加权和，每一维都能追到数据。
接了大模型后可以把文案部分交给模型，但打分口径保持不变，保证可比。
"""
import json
import hashlib
import re
import statistics

from . import analyzers, db, dashboard

DIMENSIONS = [
    ("positioning", "账号定位", 35),
    ("audience", "受众需求", 25),
    ("goal", "运营目标", 20),
    ("evidence", "材料依据", 10),
    ("feasibility", "可执行性", 10),
]

TITLE_TPL = [
    "「{kw}」：从 {n} 条对标里挑出你能拍的那一条",
    "同一件事，「{kw}」为什么有人爆有人沉？",
    "「{kw}」怎么做才有用？先看这 {n} 条的数据",
    "用「{kw}」起号，第一步到底该拍什么",
    "「{kw}」的 3 个可复用结构，照着拆就行",
]

QUESTION_WORDS = ("怎么", "如何", "为什么", "到底", "该不该", "有没有", "什么是")

PROFILE_ANGLES = (
    ("从哪一步开始？", "用自己的素材演示一次最短流程，边做边解释每一步的判断。"),
    ("怎么判断结果能不能用？", "展示两个真实结果，逐项对比使用条件和需要修改的地方。"),
    ("最容易在哪一步返工？", "演示一个真实问题，再给出修正前后的区别。"),
    ("开工前要准备什么？", "展示最少要准备的材料，并说明各自解决什么问题。"),
    ("新手和熟手的做法差在哪？", "用同一任务对照两种做法，指出什么时候值得增加步骤。"),
    ("怎么把单次操作变成固定流程？", "把一次真实执行整理成可重复的检查清单。"),
    ("遇到一个反例怎么办？", "展示一个常用方法失效的案例，并指出它的适用条件。"),
    ("能省掉哪一步，哪些步骤必须保留？", "实际跑两遍，对照结果并记录省略步骤后的差异。"),
    ("如何拆解一次真实案例？", "按输入、过程、结果和复盘四段展示一个可公开案例。"),
    ("怎样把需求问清楚？", "用一组模拟问答梳理目标、交付范围和验收条件。"),
    ("一周内能验证什么？", "选一个可观察结果，设计一轮小样本实验和反馈记录。"),
    ("第一次做完后怎么复盘？", "拿一份自己的初稿定位不足，再录下下一版的改法。"),
)

PRODUCT_IMAGE_ANGLES = (
    ("一张白底图怎么变成场景图？", "录屏演示从上传白底图到换背景，逐步核对商品边缘。"),
    ("如何拍一张适合 AI 处理的原图？", "用同一商品对比居中白底、杂乱背景和反光三种输入。"),
    ("怎样保留包装文字和商品颜色？", "放大核对商标、标签和色差，展示哪些部分要用原图回贴。"),
    ("同一个商品怎么批量换场景？", "固定商品主体和构图，让三个场景分别变化，并对比一致性。"),
    ("批量做图怎么避免风格乱？", "固定光向、视角和色调，用同一模板做三款商品图。"),
    ("场景描述怎么写才有用？", "比较有无光线、背景和构图约束的两版描述及其输出。"),
    ("边缘发虚、比例变形怎么修？", "从一张真实失败图指出问题，演示局部修正与重做的区别。"),
    ("主图、详情图和活动图怎么分工？", "用同一款商品展示三种图的构图和验收重点。"),
    ("一批图出完怎么快速验收？", "用主体验真、边缘、文字和尺寸的四项清单筛选输出。"),
    ("人工拍摄和 AI 做图怎么选？", "现场对比两种方法的准备时间、返工和适用场景。"),
    ("接商品图订单前，要确认哪些需求？", "用模拟对话梳理原图、用途、数量、尺寸和修改范围。"),
    ("如何交付一批可用的商品图？", "展示命名、尺寸导出、原图对照和交付预览的整理过程。"),
    ("透明和反光商品怎么换背景？", "用玻璃瓶演示高光与透明边缘的处理，放大检查背景穿透。"),
    ("白色商品放在浅色背景上怎么拍清楚？", "对比无阴影和带侧光的版本，看轮廓在哪些位置消失。"),
    ("一张图怎么做出卖点特写？", "选择一个真实细节，演示局部裁切和放大，标出不可凭空补画的位置。"),
    ("怎么判断商品图里的阴影合不合理？", "标出主光方向，逐张核对接触阴影和悬浮问题。"),
    ("怎样让不同颜色款共用同一套图？", "用两个真实色号展示换背景和颜色核对的流程。"),
    ("怎样做一套统一的店铺背景？", "挑两款同系列商品，固定背景色和光向，再测试第三款能否沿用。"),
    ("同一款商品怎么做季节版场景？", "用同一原图制作换季前后两版，只替换季节道具和背景。"),
    ("模特场景图怎样检查尺寸和比例？", "用有尺寸依据的原图对照生成图，指出比例失真的位置。"),
    ("如何给套装做一张组合图？", "按真实清单逐件摆位，最后检查数量、顺序和配件有没有变化。"),
    ("商品主体和道具容易抢画面，怎么调整？", "用同个场景对照道具删减前后，逐项检查视觉重心。"),
    ("怎样让一张素材适配横竖两种版式？", "展示同一张图在宽屏和竖屏的裁切边界以及预留的位置。"),
    ("商品图怎样留出文案区？", "对照有无留白的构图，再放同一段文案检查可读性。"),
    ("单张出图好看，整批为什么不统一？", "做一张缩略图拼板，逐项查视角、高度和光线是否跑偏。"),
    ("两种做图工具怎么用同一套标准比较？", "固定原图和需求，记录完成时间、修改次数及是否能交付。"),
    ("出图放大才发现有问题，先查哪里？", "按手机预览、原尺寸、细节放大三个层级检查同一张图。"),
    ("商品图压缩上传后为什么变糊？", "对照两种导出参数与上传预览，检查文字、边缘和文件体积。"),
    ("老商品图如何在补拍和补修之间做决定？", "从手里的旧素材逐张判断缺项，区分可修和必须补拍的部分。"),
    ("生成图哪些细节必须跟实物核对？", "拿实物和图逐项核验颜色、尺寸、材质纹理及实际配件。"),
    ("怎样用表格管理一批商品的做图进度？", "从一张任务表演示商品编号、用途、验收状态和返工备注。"),
    ("客户说画面不够高级，怎么把反馈问具体？", "用谈话示例区分对光线、背景、道具和构图的反馈。"),
    ("怎么估算一批商品图实际需要多久？", "选三张不同难度的图计时，分开记录制作、审核和返工耗时。"),
    ("交付后收到修改意见，怎么快速找回对应版本？", "演示从客户标注定位到文件编号，再对比两个版本的改动。"),
    ("怎么把一次做图服务拍成案例视频？", "按客户需求、原图问题、处理步骤和最终验收四段剪一个示例。"),
    ("如何把验收做成客户看得懂的对照页？", "用原图、成图和局部放大做一页预览，标出客户需要复核的内容。"),
)

def _val(r, key):
    return float(r.get(key, 0) or 0)


def _rows(account_id=0, source_ids=None):
    owner = db.active_owner()
    if source_ids is not None and not source_ids:
        return [], "likes"
    sql = ("SELECT p.id,p.url,p.title,p.cover,p.publish_at,p.plays,p.likes,"
           "SUBSTR(p.transcript,1,2000) AS transcript FROM posts p JOIN batches b ON b.id=p.batch_id "
           "WHERE b.owner_account_id=?")
    args = (owner,)
    if account_id:
        sql += " AND p.account_id=?"
        args += (account_id,)
    if source_ids is not None:
        sql += " AND p.id IN (SELECT value FROM json_each(?))"
        args += (json.dumps(sorted(source_ids)),)
    rows = db.query(sql + " ORDER BY p.id DESC", args)
    unique = {}
    for row in rows:
        unique.setdefault(row.get("url") or row["id"], row)
    rows = list(unique.values())
    play_ok = any(_val(r, "plays") > 0 for r in rows)
    key = "plays" if play_ok else "likes"
    rows.sort(key=lambda r: _val(r, key), reverse=True)
    return rows, key


def _clean(t, n=30):
    t = re.sub(r"#\S+", "", (t or "")).strip()
    return t[:n]


def _ratio(v, base):
    if not base:
        return 0.0
    return max(0.0, min(1.0, v / base))


def _score(topic_kw, hits, rows, profile, key, median, plan=None):
    """五个维度各自归一化到 0-1，再乘权重。"""
    pos = (profile.get("my_position") or "").strip()
    aud = (profile.get("my_audience") or "").strip()

    # 账号定位：选题主题词是否落在定位里，或定位词是否出现在选题里
    pos_hit = 0.0
    if pos:
        pos_hit = 1.0 if (topic_kw in pos or any(w in topic_kw for w in pos.split())) else 0.45
    else:
        pos_hit = 0.5   # 没填定位，按中性分，不虚高

    # 受众需求：命中的作品里有多少是疑问句/痛点式标题
    q = sum(1 for r in hits if any(w in (r.get("title") or "") for w in QUESTION_WORDS))
    aud_hit = _ratio(q, max(1, len(hits))) if hits else 0.0
    if aud and any(w in aud for w in ("创作者", "运营", "新手", "小白")):
        aud_hit = min(1.0, aud_hit + 0.25)

    # 运营目标：这批作品的平均表现相对全局中位数
    avg = statistics.mean([_val(r, key) for r in hits]) if hits else 0
    goal_hit = _ratio(avg, median * 2.2) if median else 0.0

    # 材料依据：有没有可引用口播、有没有封面
    with_text = sum(1 for r in hits if (r.get("transcript") or "").strip())
    with_cover = sum(1 for r in hits if (r.get("cover") or "").strip())
    ev = (_ratio(with_text, max(1, len(hits))) * 0.6
          + _ratio(with_cover, max(1, len(hits))) * 0.4) if hits else 0.0

    # 可执行性：有参考作品就能照着拍，作品越多越好执行（上限 5 条）
    feas = _ratio(len(hits), 5) * 0.7 + (0.3 if hits else 0)

    got = {
        "positioning": pos_hit, "audience": aud_hit, "goal": goal_hit,
        "evidence": ev, "feasibility": feas,
    }
    reasons = {}
    if plan and plan.get("favorite"):
        fit = plan["fit"]
        text_share = with_text / len(hits)
        got.update(positioning=.95 if fit else .5 if not pos else .45,
                   audience=max(aud_hit, .85 if aud and fit else .6 if aud or q else .45),
                   goal=.85 if plan["goal"] and fit else .6 if fit else .45,
                   evidence=.5 + .35 * text_share + .15 * with_cover / len(hits),
                   feasibility=.8 + .2 * text_share)
        reasons = {
            "positioning": "主题与本次要求或账号常用方向匹配。" if fit else "来自收藏素材，和账号主线的匹配尚需确认。",
            "audience": "已结合运营资料里的受众。" if aud else "可从素材提炼观众问题，具体受众可再明确。",
            "goal": "方向匹配且已结合账号目标。" if plan["goal"] and fit else "可作为内容切入点，运营目标仍可细化。",
            "evidence": f"有 {len(hits)} 条可核对的收藏来源，其中 {with_text} 条有口播。",
            "feasibility": "已给出可用自有素材执行的拍摄动作。",
        }
    elif plan:
        if hits:
            got.update(positioning=1, audience=.9 if aud else .65,
                       goal=.9 if plan["goal"] else .65, feasibility=.9)
            reasons = {
                "positioning": "选题直接来自本次指定的内容方向。",
                "audience": "使用运营资料里的目标受众。" if aud else "已有明确的题材，具体受众仍可补充。",
                "goal": "已结合运营资料里的账号目标。" if plan["goal"] else "有明确的创作主题，运营目标仍可补充。",
                "feasibility": "已给出可直接准备素材并录制的拍摄步骤。",
            }
        else:
            # 没有参考素材时仍然产出选题，但不能按“有素材”高分：
            # 定位/受众/目标只能按资料结构估，可执行性也打折。这样默认排序
            # 会把有参考、分高的选题排在前面。
            got.update(positioning=.68, audience=.55 if aud else .45,
                       goal=.55 if plan["goal"] else .45, feasibility=.7)
            reasons = {
                "positioning": "按当前账号资料推断的方向，不是从参考作品命中。",
                "audience": "按运营资料推断，尚未用参考作品验证。" if aud else "暂无参考受众，需要先定义目标观众。",
                "goal": "按资料中的账号目标推断。" if plan["goal"] else "暂无明确运营目标，建议补充。",
                "evidence": "内容库暂无直接匹配素材，本项不计分；建议先采集同类作品。",
                "feasibility": "可以先按自己的真实案例拍，缺少可对照结构。",
            }
    breakdown, total = [], 0.0
    for k, label, weight in DIMENSIONS:
        got_v = round(weight * got[k])
        total += got_v
        breakdown.append({"key": k, "label": label, "score": got_v, "max": weight,
                          "note": reasons.get(k) or _dim_note(k, got[k], hits, pos, aud)})
    return int(round(total)), breakdown


def _dim_note(k, v, hits, pos, aud):
    if k == "positioning":
        return ("直接对应已填的账号定位。" if v >= 0.9 else
                "与账号定位相关，但不是主线。" if v >= 0.4 else "与当前账号定位关联较弱。")
    if k == "audience":
        return ("命中受众高频疑问，适合正面回答。" if v >= 0.6
                else "受众需求没有明显体现在标题里，需要自己补提问。")
    if k == "goal":
        return ("参考作品表现高于本批中位数，可借势。" if v >= 0.6
                else "参考作品表现平庸，靠内容角度取胜。")
    if k == "evidence":
        return ("有口播原文与封面可引用。" if v >= 0.6 else "口播或封面缺失，引用时要标注待核实。")
    return ("有现成参考作品，照着结构就能拍。" if v >= 0.6 else "参考作品偏少，需要自己补素材。")


def _build(kw, hits, index, rows, key, median, profile, plan=None):
    n = len(hits)
    top = hits[0] if hits else {}
    tpl = TITLE_TPL[(index - 1) % len(TITLE_TPL)]
    title = tpl.format(kw=kw, n=max(2, n))
    pos = (profile.get("my_position") or "").strip()
    aud = (profile.get("my_audience") or "").strip()

    audience_txt = (f"关注「{aud}」的人，{kw}这类内容看了很多，轮到自己拍却不知道从哪一步开始。"
                    f"这条要回答的是：{kw}到底该先做哪一步。") if aud else (
                    f"对「{kw}」感兴趣但缺少可执行步骤的创作者；"
                    f"这条要回答的是：{kw}到底该先做哪一步。")
    with_text = sum(1 for r in hits if (r.get("transcript") or "").strip())
    _why = (f"落在定位「{pos[:22]}」上，本批 {n} 条同类可对照" if pos
            else f"与本批 {n} 条同类作品直接相关")
    if with_text:
        _why += f"（{with_text} 条有口播原文可引用）"
    _why += f"；最接近可参考「{_clean(top.get('title'), 16) or kw}」"
    why_fit = _why
    angle = (f"不要照抄单条爆款，而是把 {n} 条同类作品拆成"
             f"「{_clean(top.get('title'), 18) or kw}」这类可复用结构，"
             f"再说明自己账号该抄哪一段。")
    opening = (f"原创开头：{kw}我看了不下{n}条，真正能直接用的只有一两种。"
               f"今天把能拍的那条挑出来给你看。")
    structure = [
        f"1. 先放 {min(3, n)} 条可公开的对标作品，说明它们的共同结构。",
        "2. 逐条指出哪一段可复用、哪一段依赖对方独有资源、哪一段你拍不出来。",
        f"3. 给出你自己要拍的那一版：{kw} 的下一步动作，并邀请观众关注后续。",
    ]
    refs = [{"id": r["id"], "title": _clean(r.get("title"), 40),
             "cover": r.get("cover", ""), "likes": int(_val(r, "likes")),
             "plays": int(_val(r, "plays")),
             "url": r.get("url", ""),
             "publish_at": (r.get("publish_at") or "")[:10],
             "has_transcript": bool((r.get("transcript") or "").strip())}
            for r in hits[:4]]
    score, breakdown = _score(kw, hits, rows, profile, key, median, plan=plan)
    return {
        "title": title, "angle": angle, "audience": audience_txt,
        "why_fit": why_fit, "opening": opening, "structure": structure,
        "score": score, "breakdown": breakdown, "refs": refs,
        "keyword": kw, "sample": n,
        "scope": "账号内容 · 不带产品" if not (profile.get("my_product") or "").strip()
                 else "账号内容 · 可结合产品",
    }


def _clean_value(v):
    """草案里的「（未填写：…）」是占位符，不能当受众写进推荐理由。"""
    v = (v or "").strip()
    return "" if (not v or "未填写" in v) else v


def _rotate(items, offset):
    shift = offset % len(items) if items else 0
    return items[shift:] + items[:shift]


def recommend(limit=8, account_id=0, refresh=True, need="", profile_id=0, product_scope="none", offset=0, source_ids=None):
    from . import profiles

    owner = db.active_owner()
    if profile_id and not db.one("SELECT id FROM profiles WHERE id=? AND COALESCE(account_id,0)=?", (profile_id, owner)):
        return {"ok": False, "error": "运营资料已变更，请重新选择。"}
    if not profile_id:
        current = db.one("SELECT id FROM profiles WHERE account_id=? ORDER BY updated_at DESC,id DESC LIMIT 1", (owner,))
        profile_id = current["id"] if current else 0
    active = profiles.active_context(profile_id=profile_id, learn_preferences=source_ids is not None)
    need = str(need or "").strip()[:200]
    products = []
    if product_scope == "all":
        products = db.query("SELECT id,name,detail FROM products WHERE owner_account_id=? ORDER BY id DESC LIMIT 12", (owner,))
    elif product_scope != "none":
        product = db.one("SELECT id,name,detail FROM products WHERE owner_account_id=? AND id=?", (owner, product_scope))
        if not product:
            return {"ok": False, "error": "产品已变更，请重新选择。"}
        products = [product]
    if product_scope == "none":
        active.pop("product", None)
    elif products:
        active["product"] = "、".join(item["name"] for item in products)
    elif active.get("product"):
        products = [{"name": active["product"], "detail": ""}]
    snapshot = {key: active.get(key) for key in ("position", "audience", "goal", "purpose", "pain",
                                                "focus_categories", "keywords", "style", "cta", "product")}
    inputs = [profile_id, product_scope, products, need, snapshot]
    if source_ids is not None:
        inputs.extend([sorted(source_ids), active.get("preferences") or []])
    fingerprint = hashlib.sha256(json.dumps(inputs,
                                            ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    # 优先用明确填写的品类，再用定位、产品与临时要求补足。
    fields = re.split(r"[\n；;]+", need) if need else (active.get("focus_categories") or
                                   ([active["position"]] if active.get("position") else active.get("keywords") or []))
    fields = list(dict.fromkeys(re.sub(r"\s+", " ", str(value)).strip(" ，。；！？?!")[:65]
                                for value in [*fields, *(item["name"] for item in products if not need)] if value.strip(" ，。；")))
    if source_ids is not None:
        return _recommend_favorites(limit, account_id, refresh, need, active, fingerprint, offset, source_ids, fields)
    rows, key = _rows(account_id, source_ids)
    if rows:
        # 选题创作默认从内容库找依据；有素材时不再生成没有参考的作品。
        return _recommend_from_library(limit, account_id, refresh, need, active, fingerprint, offset, source_ids)
    if not need:
        return {"ok": True, "topics": [], "reason": "NO_SOURCE",
                "message": "内容库还没有已采集的作品。先采集一批作品；如果确实要按特定方向生成，请填写「本次想解决什么问题」。"}
    # 只有内容库为空、且用户明确要求特定方向时，才生成无素材依据的低置信度选题。
    fields = fields or [need]
    profile = {"my_position": active.get("position") or fields[0], "my_audience": active.get("audience", ""),
               "my_product": active.get("product", "")}
    median = statistics.median([_val(row, key) for row in rows]) if rows else 0
    indexed_rows = [(row, re.sub(r"\s+", "", " ".join(
        (row.get("title") or "", (row.get("transcript") or "")[:2000]))).casefold()) for row in rows]
    plans = []
    for subject in fields[:limit]:
        needle = re.sub(r"\s+", "", subject).casefold()
        phrases = [value.casefold() for value in analyzers.keywords([subject], 8, ngram=(3, 4)) if len(value) >= 4]
        hits = [row for row, text in indexed_rows if needle and (needle in text or any(value in text for value in phrases))]
        angles = PRODUCT_IMAGE_ANGLES + PROFILE_ANGLES if any(term in needle for term in ("商品图", "场景图")) else PROFILE_ANGLES
        plans.append((subject, hits, _rotate(angles, offset)))
    topics = []
    audience = profile["my_audience"]
    goal = active.get("goal") or active.get("purpose") or ""
    for index in range(max(len(angles) for _, _, angles in plans)):
        for subject, hits, angles in plans:
            if len(topics) == limit:
                break
            if index >= len(angles):
                continue
            question, action = angles[index]
            topic = _build(subject, hits, 1, rows, key, median, profile, plan={"goal": goal})
            title = subject + "：" + question
            topic.update(title=title, angle=action, opening=question,
                         audience=audience, why_fit="围绕当前运营资料中的内容方向" +
                         (" · 面向" + audience if audience else "") + (" · 目标：" + goal if goal else ""),
                         structure=[subject + question, action, active.get("cta") or "用一句话说明观众下一步可以做什么。"])
            if need:
                topic["structure"].insert(1, "本次输入：" + need)
            if not hits:
                topic["why_fit"] += " · 内容库暂无直接匹配素材，可从自己的真实案例开始。"
            topics.append(topic)
        if len(topics) == limit:
            break
    # 有参考素材、分数高的优先；无参考的 AI/资料结构选题保留，但排在后面。
    topics.sort(key=lambda topic: (bool(topic.get("refs")), topic.get("score", 0)), reverse=True)
    return {**_save_recommendations(topics, rows, key, need, profile, refresh, account_id, fingerprint),
            "direction": {"ok": True, "filled": {key: active.get(key) for key in
                         ("position", "audience", "goal", "purpose", "product")}, "keywords": fields}}


def _recommend_favorites(limit, account_id, refresh, need, active, fingerprint, offset, source_ids, fields):
    from . import account_preferences

    rows, key = _rows(account_id, source_ids)
    profile = {"my_position": active.get("position", ""), "my_audience": active.get("audience", ""),
               "my_product": active.get("product", "")}
    goal = active.get("goal") or active.get("purpose") or ""
    indexed = [(row, re.sub(r"\s+", "", (row.get("title") or "") + " " + (row.get("transcript") or "")).casefold())
               for row in rows]
    subjects = {subject: tuple(dict.fromkeys([
        re.sub(r"\s+", "", subject).casefold(),
        *analyzers.keywords([subject], 8, ngram=(3, 4)),
    ])) for subject in fields}
    learned = [item["topic"] for item in (active.get("preferences") or [])[:8]]
    candidates = fields if need else list(dict.fromkeys([
        *fields, *learned, *analyzers.keywords([row.get("title") or "" for row in rows], 36),
    ]))
    topics = []
    for index, subject in enumerate(candidates):
        terms = subjects.get(subject, (re.sub(r"\s+", "", subject).casefold(),))
        hits = [row for row, content in indexed if any(term.casefold() in content for term in terms if term)]
        if not hits:
            continue
        fit = subject in subjects or account_preferences.affinity(active, subject) > 0
        angles = PRODUCT_IMAGE_ANGLES if any(term in subject for term in ("商品图", "场景图")) else PROFILE_ANGLES
        choices = angles[:4] if subject in subjects else (angles[index % len(angles)],)
        for question, action in choices:
            topic = _build(subject, hits, 1, rows, key, 0, profile, plan={"favorite": True, "fit": fit, "goal": goal})
            topic.update(title=f"{subject}：{question}", opening=f"{subject}，{question}", angle=action,
                         why_fit=f"来自收藏范围内 {len(hits)} 条相关作品"
                         + ("，结合本次输入方向。" if need else "，与账号方向匹配。" if fit else "。"),
                         structure=[action, "结合收藏作品梳理可借鉴的做法，再用自己的案例演示。",
                                    active.get("cta") or "给观众一个可以马上尝试的动作。"])
            topics.append(topic)
    topics.sort(key=lambda topic: (bool(topic.get("refs")), topic["score"]), reverse=True)
    result = _save_recommendations(_rotate(topics, offset)[:limit], rows, key, need, profile, refresh, account_id, fingerprint)
    if not topics:
        result["message"] = "收藏素材中没有找到匹配作品，可以缩短输入的主题，或补充相关收藏。" if need else "收藏素材中暂未提取到可用主题。"
    return {**result, "direction": {"ok": True, "filled": {name: active.get(name)
                                   for name in ("position", "audience", "goal", "purpose", "product")},
                                   "keywords": fields or learned}}


def _recommend_from_library(limit, account_id, refresh, need, active, fingerprint, offset, source_ids=None):
    rows, key = _rows(account_id, source_ids)
    if not rows:
        return {"ok": True, "topics": [], "reason": "EMPTY",
                "message": "还没有已采集的作品，先跑一次采集再推荐选题。"}
    from . import account_preferences
    profile = {"my_position": active.get("position", ""), "my_audience": active.get("audience", ""),
               "my_product": active.get("product", "")}
    kws = analyzers.keywords([r.get("title", "") for r in rows], 24)
    need_text = str(need or "").strip().casefold()

    def need_bonus(term):
        # 「这次想解决什么问题」里提到的方向，权重更高
        return 60 if need_text and term.casefold() in need_text else 0

    kws.sort(key=lambda term: account_preferences.affinity(active, term) + need_bonus(term), reverse=True)
    median = statistics.median([_val(r, key) for r in rows]) if rows else 0

    picked, seen = [], set()
    for kw in kws:
        if not kw or kw in seen or len(kw) < 2:
            continue
        hits = [r for r in rows if kw in (r.get("title") or "")]
        if len(hits) < 1:
            continue
        seen.add(kw)
        picked.append((kw, hits))
    if not picked:
        return {"ok": True, "topics": [], "reason": "NO_KEYWORD",
                "message": "作品标题里没有提取到可用主题，先多采一些作品。"}

    topics = [_build(kw, hits, i, rows, key, median, profile)
              for i, (kw, hits) in enumerate(picked, 1)]
    # 高分在前：推荐列表的顺序本身就是建议顺序
    topics.sort(key=lambda t: (bool(t.get("refs")), account_preferences.affinity(active, t["keyword"]), t["score"]), reverse=True)
    return _save_recommendations(_rotate(topics, offset)[:limit], rows, key, need, profile, refresh, account_id, fingerprint)


def _save_recommendations(topics, rows, key, need, profile, refresh, account_id, fingerprint):
    if refresh:
        with db.conn() as connection:
            db.begin(connection)
            for t in topics:
                payload = {k: t[k] for k in ("audience", "why_fit", "breakdown",
                                             "structure", "refs", "keyword", "sample", "scope")}
                payload["recommendation_context"] = fingerprint
                encoded = json.dumps(payload, ensure_ascii=False)
                refs = json.dumps([r["id"] for r in t["refs"]])
                existing = db.one("SELECT id FROM topics WHERE source='recommend' AND account_id=? "
                                  "AND owner_account_id=? AND title=? AND refs=? AND "
                                  "CASE WHEN json_valid(payload) THEN json_extract(payload,'$.recommendation_context') END=? "
                                  "ORDER BY id DESC LIMIT 1",
                                  (account_id or 0, db.active_owner(), t["title"], refs, fingerprint))
                if existing:
                    t["id"] = existing["id"]
                    db.connection_execute(connection, "UPDATE topics SET score=?,payload=? WHERE id=? AND (score<>? OR payload<>?)",
                                       (t["score"], encoded, t["id"], t["score"], encoded))
                    continue
                t["id"] = db.insert("topics", {
                    "title": t["title"], "angle": t["angle"], "hook": t["opening"],
                    "score": t["score"], "source": "recommend", "status": "new",
                    "payload": encoded,
                    "refs": refs,
                    "account_id": account_id or 0,
                }, connection=connection)
    return {
        "ok": True, "topics": topics, "sample": len(rows), "need": str(need or "")[:200],
        "metric": "播放量" if key == "plays" else "点赞量",
        "profile": profile,
        "note": "适配分由五项维度加权，参考作品表现仅作为其中一项依据。",
    }


def save(topic_id):
    owner = db.active_owner()
    with db.conn() as connection:
        row = db.connection_execute(connection,
            "UPDATE topics SET saved_at=COALESCE(saved_at,?) WHERE id=? AND owner_account_id=? "
            "RETURNING id,saved_at", (db.now(), topic_id, owner)).fetchone()
    return {"ok": True, **dict(row)} if row else {"ok": False, "error": "TOPIC_NOT_FOUND"}


def save_reference(post_id, *, save_to_library=True):
    owner = int(db.get_setting("self_account_id", "0") or 0)
    row = db.one("SELECT p.id,p.title,p.url FROM posts p LEFT JOIN batches b ON b.id=p.batch_id "
                 "WHERE p.id=? AND COALESCE(b.owner_account_id,0)=?", (post_id, owner))
    if not row:
        return {"ok": False, "error": "找不到当前工作区的来源作品"}
    refs = json.dumps([post_id])
    title = (row["title"] or "未命名作品").strip()[:120]
    with db.conn() as conn:
        db.begin(conn)
        existing = db.connection_execute(conn, "SELECT id,title FROM topics WHERE source='作品选题' AND owner_account_id=? AND refs=?",
                                (owner, refs)).fetchone()
        if existing:
            if save_to_library:
                db.connection_execute(conn, "UPDATE topics SET saved_at=COALESCE(saved_at,?) WHERE id=?",
                             (db.now(), existing["id"]))
            return {"ok": True, "id": existing["id"], "title": existing["title"]}
        now = db.now()
        new_id = db.connection_insert(conn, "INSERT INTO topics(title,source,status,refs,account_id,created_at,owner_account_id,saved_at) "
                              "VALUES(?,?,?,?,?,?,?,?)",
                              (title, "作品选题", "pending", refs, owner, now, owner, now if save_to_library else None))
        return {"ok": True, "id": new_id, "title": title}


def detail(topic_id):
    owner = db.active_owner()
    row = db.one("SELECT * FROM topics WHERE id=? AND owner_account_id=?", (topic_id, owner))
    if not row:
        return {"ok": False, "error": "NOT_FOUND"}
    try:
        payload = json.loads(row.get("payload") or "{}")
    except ValueError:
        payload = {}
    try:
        ref_ids = json.loads(row.get("refs") or "[]")
    except ValueError:
        ref_ids = []
    refs = []
    for pid in ref_ids:
        p = db.one("SELECT p.* FROM posts p JOIN batches b ON b.id=p.batch_id WHERE p.id=? AND b.owner_account_id=?",
                   (pid, owner))
        if p:
            refs.append({
                "id": p["id"], "title": p.get("title", ""), "cover": p.get("cover", ""),
                "url": p.get("url", ""), "likes": p.get("likes", 0), "plays": p.get("plays", 0),
                "comments": p.get("comments", 0), "collects": p.get("collects", 0),
                "shares": p.get("shares", 0),
                "duration": p.get("duration", 0),
                "publish_at": (p.get("publish_at") or "")[:10],
                "has_transcript": bool((p.get("transcript") or "").strip()),
            })
    return {"ok": True, "topic": {**row, **payload, "saved_at": row["saved_at"], "refs_detail": refs}}
