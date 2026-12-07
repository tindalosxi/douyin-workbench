"""文案拆解、改写及版本依据。"""

import re

from . import db, profiles, scriptreport

POINTS = (
    ("hook", "开场钩子"), ("structure", "结构与节奏"), ("value", "受众与内容价值"),
    ("conversion", "互动与转化"), ("metrics", "数据与验证"), ("formula", "可复用公式"),
)


def profile_context(mode):
    return {} if mode == "none" else profiles.creative_context(include_product=mode == "product")


def analysis_points(payload):
    provided = payload.get("six_points")
    provided = provided if isinstance(provided, dict) else {}
    structure = payload.get("structure")
    reusable = payload.get("reusable")
    observed = {
        "hook": " · ".join(str(payload[key]) for key in ("hook", "hook_type") if payload.get(key)),
        "structure": " → ".join(str(row.get("phase") or "") for row in structure if isinstance(row, dict))
        if isinstance(structure, list) else "",
        "metrics": payload.get("info_density"),
        "formula": "；".join(str(item) for item in reusable[:4]) if isinstance(reusable, list) else "",
    }
    return [{"key": key, "title": title, "body": str(provided.get(key) or observed.get(key) or "")[:1500]}
            for key, title in POINTS]


def comment_feedback(payload, evidence):
    raw = payload.pop("comment_feedback", [])
    allowed = {row["id"] for row in evidence["samples"]}
    feedback = []
    for group in raw[:8] if isinstance(raw, list) else ():
        if not isinstance(group, dict) or not isinstance(group.get("comment_ids"), list):
            continue
        ids = list(dict.fromkeys(i for i in group["comment_ids"] if type(i) is int and i in allowed))
        if ids and group.get("theme"):
            feedback.append({"theme": str(group["theme"])[:140], "comment_ids": ids,
                             "takeaway": str(group.get("takeaway") or "")[:400]})
    return feedback


def local_comment_feedback(samples):
    groups = []
    themes = (
        ("具体做法", ("怎么", "如何", "步骤", "方法"), "核对口播是否给出了能照做的动作。"),
        ("执行障碍", ("卡住", "太难", "不会", "失败"), "从评论提到的实际障碍出发解释下一步。"),
        ("结果与条件", ("效果", "多久", "有用", "条件"), "补充适用前提和可核对的验证办法。"),
    )
    for theme, terms, advice in themes:
        ids = [row["id"] for row in samples if any(term in row["content"] for term in terms)]
        if ids:
            groups.append({"theme": theme, "comment_ids": ids, "takeaway": advice})
    return groups


def variants(payload):
    result, seen = [], set()
    raw = payload.get("variants")
    suggestions = ("适合先讲结论，再用例子承接。", "适合从一个真实场景切入，给观众具体画面。",
                   "适合按步骤演示，每步对应一个动作。")
    for row in raw[:8] if isinstance(raw, list) else ():
        if not isinstance(row, dict) or not isinstance(row.get("body"), str):
            continue
        body = row["body"].strip()
        key = re.sub(r"[^\w]+", "", body).casefold()
        if not key or key in seen:
            continue
        seen.add(key)
        result.append({"title": str(row.get("title") or "版本 %d" % (len(result) + 1))[:60], "body": body,
                       "use": str(row.get("use") or suggestions[len(result)])[:240],
                       "seconds": max(1, round(len(re.sub(r"\s+", "", body)) / 4.2))})
        if len(result) == 3:
            break
    return result


def prior_analysis(post_id, transcript, context):
    if not post_id:
        return None
    rows = db.query("SELECT r.* FROM reports r WHERE r.ref_id=? AND r.kind='copy_analysis' AND "
                    + db.REPORT_OWNER_SQL + "=? ORDER BY r.id DESC", (post_id, db.active_owner()))
    for row in rows:
        payload = db.load_report(row)["payload"]
        if (not isinstance(payload, dict) or payload.get("transcript") != transcript
                or not (payload.get("hook") or payload.get("structure") or payload.get("reusable"))):
            continue
        # 资料选择改变时，以本次资料重新分析，避免把旧产品或定位带进改写。
        if payload.get("profile_context", {}) == context:
            return {"report_id": row["id"], "engine": row["engine"], "points": analysis_points(payload),
                    "created_at": row["created_at"]}
    return None


def saved_version(kind, post_id, fingerprint):
    row = db.one("SELECT r.* FROM reports r WHERE r.kind=? AND r.ref_id=? AND " + db.REPORT_OWNER_SQL
                 + "=? AND CASE WHEN json_valid(r.payload) THEN json_extract(r.payload,'$.copy_fingerprint') END=? "
                 "ORDER BY r.id DESC LIMIT 1", (kind, post_id, db.active_owner(), fingerprint))
    return db.load_report(row) if row else None


def cache_key(kind, text, instruction, context, samples, basis=None):
    from . import executor

    engine = executor.mode()
    settings = [db.get_setting(key) for key in ("codex_model", "llm_model", "llm_base_url")]
    return scriptreport.input_fingerprint("copy-workflow-v1", kind, text, instruction, context, samples, basis, engine, settings)
