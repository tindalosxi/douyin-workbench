"""两类接口的用量分开记账。

- **ai**：分析、改写、选题建议、内容库自学习 —— 走本地 Codex 或自定义模型；
- **data**：抖音数据获取（中转站 / 第三方数据接口）。

两者单价、调用量、费用完全分开，互不混淆。费用按读取时的价格计算，
改价不会篡改历史记录。
"""

from . import db

KINDS = ("ai", "data", "data:tikhub", "data:redfox", "data:dataxapi", "data:okdata", "data:wellbyte")
LABELS = {"ai": "AI 接口", "data": "数据接口", "data:tikhub": "TikHub",
          "data:redfox": "红狐 RedFox", "data:dataxapi": "DataXAPI",
          "data:okdata": "OKData", "data:wellbyte": "数井"}


def record(kind, calls=1, units=0, cost=0.0):
    """记一次调用。units 对 AI 是 token 数，对数据接口是请求条数。"""
    kind = kind if kind in KINDS else "data"
    day = db.now()[:10]
    db.execute(
        "INSERT INTO api_usage(day, kind, calls, units, cost) VALUES(?,?,?,?,?) "
        "ON CONFLICT(day, kind) DO UPDATE SET calls=calls+excluded.calls, "
        "units=units+excluded.units, cost=cost+excluded.cost",
        (day, kind, int(calls), int(units or 0), float(cost or 0)))


def _price(kind):
    if kind == "ai":
        try:
            return float(db.get_setting("ai_price_per_1k_tokens", "0") or 0)
        except (TypeError, ValueError):
            return 0.0
    try:
        return float(db.get_setting("data_price_per_1k_calls", "0") or 0)
    except (TypeError, ValueError):
        return 0.0


def _cost(kind, calls, units):
    price = _price(kind)
    if not price:
        return 0.0
    base = units if (kind == "ai" and units) else calls
    return round(base / 1000.0 * price, 4)


def summary(days=30):
    """今日 / 本月 / 近 N 天，两个接口分别的调用量与估算费用。"""
    today = db.now()[:10]
    rows = db.query("SELECT day, kind, calls, units, cost FROM api_usage ORDER BY day DESC")
    buckets = {}
    for row in rows:
        kind = row["kind"] if row["kind"] in KINDS else "data"
        item = buckets.setdefault(kind, {"calls": 0, "units": 0, "today_calls": 0,
                                         "today_units": 0, "days": 0,
                                         "cost": 0.0, "today_cost": 0.0})
        item["calls"] += int(row["calls"] or 0)
        item["units"] += int(row["units"] or 0)
        item["cost"] += float(row["cost"] or 0)
        item["days"] += 1
        if row["day"] == today:
            item["today_calls"] += int(row["calls"] or 0)
            item["today_units"] += int(row["units"] or 0)
            item["today_cost"] += float(row["cost"] or 0)
    out = {"today": today, "kinds": {}}
    for kind in KINDS:
        item = buckets.get(kind, {"calls": 0, "units": 0, "today_calls": 0,
                                  "today_units": 0, "days": 0, "cost": 0.0, "today_cost": 0.0})
        # 调用方记了实际扣费就按实际算（第三方按次定价各不相同），否则按千次单价估算
        today_cost = item["today_cost"] or _cost(kind, item["today_calls"], item["today_units"])
        month_cost = item["cost"] or _cost(kind, item["calls"], item["units"])
        out["kinds"][kind] = {
            "label": LABELS[kind],
            "today_calls": item["today_calls"], "today_units": item["today_units"],
            "today_cost": round(today_cost, 4),
            "month_calls": item["calls"], "month_units": item["units"],
            "month_cost": round(month_cost, 4),
            "price": _price(kind),
        }
    # 中转站横向对比：同样取一次数据，谁便宜一目了然
    out["vendors"] = [
        {"kind": kind, "label": LABELS[kind], **out["kinds"][kind]}
        for kind in ("data:tikhub", "data:dataxapi", "data:wellbyte", "data")
        if out["kinds"][kind]["month_calls"]
    ]
    return out


def recent(limit=14):
    rows = db.query("SELECT day, kind, calls, units FROM api_usage ORDER BY day DESC LIMIT ?",
                    (int(limit),))
    return [dict(row) for row in rows]
