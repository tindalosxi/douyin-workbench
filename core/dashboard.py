"""Account analytics dashboard aggregation (mirrors the reference UI)."""
import datetime
import statistics

from . import db, estimate

METRICS = [
    {"key": "plays", "label": "播放量"},
    {"key": "likes", "label": "点赞量"},
    {"key": "comments", "label": "评论量"},
    {"key": "collects", "label": "收藏量"},
    {"key": "shares", "label": "分享量"},
]
LABEL = {m["key"]: m["label"] for m in METRICS}


def wan(n):
    n = float(n or 0)
    if n >= 10000:
        return "%.2f 万" % (n / 10000)
    return "{:,}".format(int(n))


def short(n):
    n = float(n or 0)
    if n >= 100000000:
        return "%.2f 亿" % (n / 1e8)
    if n >= 10000:
        return "%.1f 万" % (n / 10000)
    return "{:,}".format(int(n))


def _recent(rows, days):
    if not days:
        return rows
    cutoff = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
    hit = [r for r in rows if (r.get("publish_at") or "")[:10] >= cutoff]
    return hit or rows


def build(metric="plays", account_id=0, days=30, topn=5):
    if metric not in LABEL:
        metric = "plays"
    sql = "SELECT p.* FROM posts p JOIN batches b ON b.id=p.batch_id WHERE b.owner_account_id=?"
    args = [db.active_owner()]
    if account_id:
        sql += " AND p.account_id=?"
        args.append(account_id)
    all_rows = db.query(sql, args)
    rows = _recent(all_rows, days)

    # 抖音网页版不公开播放量（play_count 恒为 0）。拿不到就别硬撑一个空榜，
    # 自动改用真实可得的点赞量，并如实告诉用户为什么换了指标。
    play_available = any(float(r.get("plays", 0) or 0) > 0 for r in all_rows)
    requested_metric = metric
    metric_note = ""
    play_estimated = False
    if not play_available:
        # 抖音网页版不返回 play_count：用互动量反推估算值，界面上标明「估算」，
        # 这样「播放量」这一栏仍然可用，但不会被误当成平台真实数据。
        play_estimated = estimate.apply(all_rows)
        if play_estimated:
            play_available = True
            metric_note = ("抖音网页版不公开真实播放量，这里的播放量＝点赞×%d 的估算值"
                           "（可在「连接设置 → 高级」校准系数）。" % estimate.ratio())
    if metric == "plays" and not play_available:
        metric = "likes"
        metric_note = "抖音网页版不返回播放量，已自动改用点赞量排序。"

    account = db.one("SELECT * FROM accounts WHERE id=?", (account_id,)) if account_id else None
    note = ""
    if days and rows and len(rows) == len(all_rows) and all_rows:
        dates = [r.get("publish_at", "") for r in all_rows if r.get("publish_at")]
        if dates and max(dates)[:10] < (datetime.date.today() - datetime.timedelta(days=days)).isoformat():
            note = "样本发布日期均早于近 %d 天窗口，已自动放宽为全量样本。" % days

    values = [float(r.get(metric, 0) or 0) for r in rows]
    median = statistics.median(values) if values else 0
    plays = [float(r.get("plays", 0) or 0) for r in rows]
    plays_median = statistics.median(plays) if plays else 0
    likes = [float(r.get("likes", 0) or 0) for r in rows]
    likes_median = statistics.median(likes) if likes else 0
    inter = [sum(float(r.get(k, 0) or 0) for k in
                 ("likes", "comments", "collects", "shares")) for r in rows]
    inter_median = statistics.median(inter) if inter else 0
    rates = []
    for r in rows:
        hit_sum = sum(float(r.get(k, 0) or 0) for k in ("likes", "comments", "collects", "shares"))
        base = float(r.get("plays", 0) or 0) or 1
        rates.append(hit_sum / base * 100)
    rate_median = statistics.median(rates) if rates else 0

    dated = [r for r in rows if (r.get("publish_at") or "")[:10]]
    recent_30 = len(dated)
    # 爆款线：有播放量就按播放算，没有就退回点赞（同样取中位数 3 倍）
    base_key = "plays" if play_available else "likes"
    base_median = plays_median if play_available else likes_median
    hit_threshold = base_median * 3
    hits = [r for r in rows
            if base_median > 0 and float(r.get(base_key, 0) or 0) >= hit_threshold]
    hits.sort(key=lambda r: float(r.get(base_key, 0) or 0), reverse=True)

    kpis = [
        {"label": "近 %d 天发布" % days, "value": str(len(rows)), "unit": "条",
         "sub": "有发布时间 %d 条" % recent_30},
        ({"label": "近 %d 天播放中位数" % days, "value": wan(plays_median), "unit": "",
          "sub": "按样本池 %d 条计算" % len(rows)} if play_available else
         {"label": "近 %d 天点赞中位数" % days, "value": wan(likes_median), "unit": "",
          "sub": "平台不公开播放量，改看点赞"}),
        {"label": "爆款条数", "value": str(len(hits)), "unit": "条",
         "sub": "%s ≥ 中位数 3 倍（%s）" % (LABEL[base_key],
                                       short(hit_threshold) if hit_threshold else "—")},
        ({"label": "互动率中位数", "value": "%.2f" % rate_median, "unit": "%",
          "sub": "赞+评+藏+分享 / 播放"} if play_available else
         {"label": "互动量中位数", "value": wan(inter_median), "unit": "",
          "sub": "赞+评+藏+分享（播放量缺失）"}),
    ]

    ranked = sorted(rows, key=lambda r: float(r.get(metric, 0) or 0), reverse=True)[:topn]
    maxv = max([float(r.get(metric, 0) or 0) for r in ranked] or [1]) or 1
    top = []
    for i, r in enumerate(ranked, 1):
        top.append({
            "rank": i, "id": r["id"], "title": r.get("title", ""),
            "cover": r.get("cover", ""), "url": r.get("url", ""),
            "publish_at": r.get("publish_at", "")[:10],
            "plays": r.get("plays", 0), "likes": r.get("likes", 0),
            "comments": r.get("comments", 0), "collects": r.get("collects", 0),
            "shares": r.get("shares", 0),
            "primary": float(r.get(metric, 0) or 0),
            "primary_text": short(r.get(metric, 0)),
            "duration_text": ("%02d:%02d" % (int(r.get("duration", 0) or 0) // 60,
                                             int(r.get("duration", 0) or 0) % 60)
                              if r.get("duration") else "—"),
            "percent": round(float(r.get(metric, 0) or 0) / maxv * 100, 1),
        })

    chart = []
    for r in sorted(rows, key=lambda x: (x.get("publish_at") or "")):
        if not (r.get("publish_at") or "")[:10]:
            continue
        chart.append({
            "date": r["publish_at"][:10],
            "value": float(r.get(metric, 0) or 0),
            "title": r.get("title", ""),
            "label": short(r.get(metric, 0)),
        })

    hit_list = [{
        "title": r.get("title", ""), "value": short(r.get(base_key, 0)),
        "raw": float(r.get(base_key, 0) or 0), "url": r.get("url", ""),
    } for r in hits[:10]]

    def rate_leaders(field, n=4):
        """有播放量时算比率；没有时退回绝对量（分母没了，比率没有意义）。"""
        out = []
        if play_available:
            for r in rows:
                plays_v = float(r.get("plays", 0) or 0)
                if plays_v <= 0:
                    continue
                out.append({
                    "title": r.get("title", ""),
                    "percent": round(float(r.get(field, 0) or 0) / plays_v * 100, 2),
                    "value": float(r.get(field, 0) or 0),
                })
            return sorted(out, key=lambda x: x["percent"], reverse=True)[:n]
        vals = [float(r.get(field, 0) or 0) for r in rows]
        top_v = max(vals or [0]) or 1
        for r in rows:
            v = float(r.get(field, 0) or 0)
            if v <= 0:
                continue
            out.append({
                "title": r.get("title", ""),
                "percent": round(v / top_v * 100, 1),
                "value": v,
            })
        return sorted(out, key=lambda x: x["value"], reverse=True)[:n]

    chart_max = max([c["value"] for c in chart] or [1]) or 1
    chart_meta = {
        "median": plays_median if play_available else likes_median,
        "hit_line": hit_threshold,
        "max": chart_max,
        "min_date": chart[0]["date"] if chart else "",
        "max_date": chart[-1]["date"] if chart else "",
        "note": ("纵轴按数量级显示（对数）。虚线为播放中位数 %s，点线为爆款线 %s。" % (
            short(plays_median), short(hit_threshold))) if play_available else
            ("纵轴为点赞量（对数）。虚线为点赞中位数 %s，点线为爆款线 %s。" % (
                short(likes_median), short(hit_threshold))),
    }

    return {
        "metric": metric, "metric_label": LABEL[metric], "tabs": METRICS,
        "requested_metric": requested_metric,
        "play_available": play_available, "play_estimated": play_estimated,
        "metric_note": metric_note,
        "kpis": kpis, "top": top, "chart": chart, "hits": hit_list,
        "collect_leaders": rate_leaders("collects"),
        "like_leaders": rate_leaders("likes"),
        "chart_meta": chart_meta,
        "hit_threshold": short(hit_threshold), "sample_size": len(rows),
        "account": account, "note": note,
        "median": median, "note_footer": "从%s数据，取近 %d 天窗口；%s中位数 %s。"
                                          % (LABEL[metric], days, LABEL[metric], short(median)),
        "comments": db.query("SELECT COUNT(*) c FROM comments")[0]["c"],
    }
