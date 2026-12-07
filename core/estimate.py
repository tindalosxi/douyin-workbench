"""播放量估算。

抖音网页版不返回 play_count（恒为 0），这是平台的产品策略，不是抓取问题。
在没有创作者后台授权的情况下，用互动量反推一个**估算值**，并在界面上明确标注「估算」。
系数可在「连接设置 → 高级 → 播放量估算系数」里按自己品类校准。
"""

from . import db

RATIO_KEY = "play_ratio_likes"
DEFAULT_RATIO = 30          # 行业经验：点赞率约 3% → 播放 ≈ 点赞 × 30
COMMENT_WEIGHT = 250        # 点赞为 0 时用评论兜底：评论率约 0.4%


def ratio():
    try:
        value = int(float(db.get_setting(RATIO_KEY, str(DEFAULT_RATIO)) or DEFAULT_RATIO))
    except (TypeError, ValueError):
        value = DEFAULT_RATIO
    return max(5, min(200, value))


def estimate(row, factor=None):
    """给一条作品算估算播放量；真实播放量存在时原样返回。"""
    plays = float(row.get("plays", 0) or 0)
    if plays > 0:
        return int(plays)
    likes = float(row.get("likes", 0) or 0)
    if likes > 0:
        return int(round(likes * (factor or ratio())))
    comments = float(row.get("comments", 0) or 0)
    if comments > 0:
        return int(round(comments * COMMENT_WEIGHT))
    return 0


def apply(rows, factor=None):
    """就地补上估算播放量（只补 plays<=0 的），返回是否动过。"""
    if not rows:
        return False
    factor = factor or ratio()
    changed = False
    for row in rows:
        if float(row.get("plays", 0) or 0) > 0:
            continue
        value = estimate(row, factor)
        if value:
            row["plays"] = value
            changed = True
    return changed


def display_fields(row, factor=None):
    """展示值单独返回，保留原始播放量供榜单、导出和后续补采使用。"""
    recorded = row.get("plays") or 0
    display = estimate(row, factor) if row.get("platform") == "douyin" else recorded
    return {"display_plays": display, "play_estimated": display > 0 and recorded <= 0}
