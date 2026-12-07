"""对已保存的热词榜快照做运营解读。"""
import statistics

from . import batchinsight, db, ranking_conclusions, tasks

BOARDS = {"today_hot", "topic_rank", "rising_hot", "trend_rank"}


def analyze(run_id, body=None):
    task = tasks.task_result(run_id).get("task") or {}
    data = (task.get("result") or {}).get("data") or {}
    if task.get("task_key") not in BOARDS or not isinstance(data, dict):
        return {"ok": False, "error": "SNAPSHOT_NOT_FOUND"}
    values = [row for row in data.get("rows", []) if isinstance(row, dict) and row.get("热词")]
    if not values:
        return {"ok": False, "error": "SNAPSHOT_NOT_FOUND"}
    if body is None:
        row = db.one("SELECT * FROM reports WHERE kind='hot_snapshot' AND ref_id=? AND owner_account_id=? "
                     "ORDER BY id DESC LIMIT 1", (run_id, db.active_owner()))
        return {"ok": True, "data": db.load_report(row)["payload"] if row else None}

    requirements = str(body.get("requirements") or "").strip()[:1500]
    context, error = batchinsight.analysis_context(body.get("use_profile") is True,
        tasks._int_param(body, "profile_id", 0, 0, 10**9), tasks._int_param(body, "product_id", 0, 0, 10**9))
    if error:
        return {"ok": False, "error": error}
    metric = "热度增量" if "热度增量" in data.get("columns", []) else "热度"
    refs = [{"ref": f"R{i}", "title": str(row["热词"])[:120], "value": row.get(metric), "metric": metric}
            for i, row in enumerate(values[:60], 1)]
    evidence = [{"ref": row["ref"], "title": row["title"], "snapshot_metric": row["metric"],
                 "snapshot_value": row["value"], "source": "榜单热词，未取得作品内容"} for row in refs]
    synthesis, engine = ranking_conclusions.synthesize(
        evidence, context, "只分析榜单热词，不推断作品内容。 " + requirements)
    cited = "、".join(f"「{batchinsight._sample_text(row['title'])}」[{row['ref']}]" for row in refs[:3])
    numbers = [row["value"] for row in refs if type(row["value"]) in (int, float)]
    stats = {"median": statistics.median(numbers) if numbers else None, "max": max(numbers) if numbers else None}
    title = "榜单运营解读 · " + task["title"]
    sections = [
        ("signals", "值得关注的信号", synthesis.get("overview") or f"本批收录 {len(refs)} 条热词，包括 {cited}。"),
        ("opportunities", "内容机会与适用性", synthesis.get("transfer") or
         f"从 {cited} 中选择与你的账号主题有交集的一条，用自己的案例解释一个具体问题。"),
        ("next", "验证与下一步", synthesis.get("evidence", "") +
         "\n\n先核对事件原始出处，再制作一条可核查的案例或问答。发布后在同一时间窗口记录完播、收藏和评论提问。"),
        ("limits", "范围与限制", "热词及热度反映保存时的榜单快照。热度增量采用两次快照共有热词的差值。"
         "标题可用于发现线索，不能据此判断作品表现、观众画像或成交。"),
        ("execution", "本次执行记录", f"任务 #{run_id} · {task['created_at']} · {len(refs)} 条热词 · {engine}"),
        ("sources", "可追溯样本记录", "\n".join(f"- [{row['ref']}] {batchinsight._sample_text(row['title'])} · "
         f"{metric} {row['value'] if row['value'] is not None else '未提供'}" for row in refs)),
        ("profile", "本次运营资料", "\n".join(f"- {label}：{batchinsight._sample_text(context[key], 350)}"
         for key, label in (("position", "账号定位"), ("audience", "受众"), ("goal", "运营目标"), ("product", "结合产品"))
         if context.get(key)) + (f"\n\n本次要求：{batchinsight._sample_text(requirements, 350)}" if requirements else "")),
    ]
    payload = {"title": title, "sample": len(refs), "metric": metric, "stats": stats, "engine": engine,
               "generated_at": db.now(), "profile_snapshot": context, "snapshot_references": refs,
               "sections": [{"key": key, "title": name, "body": text or "未提供。"} for key, name, text in sections]}
    payload["markdown"] = "# " + title + "\n\n" + "\n\n".join(
        f"## {section['title']}\n\n{section['body']}" for section in payload["sections"])
    db.save_report("hot_snapshot", run_id, title, payload, engine)
    return {"ok": True, "data": payload}
