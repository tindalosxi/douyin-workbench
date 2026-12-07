"""SQLite persistence layer. Standard library only, one connection per thread.

设置 LCT_DB_URL=postgresql://... 时切换到 PostgreSQL；不设置时保持 SQLite。
"""
import json
import os
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.abspath(os.environ.get("LCT_DATA_DIR") or os.path.join(BASE_DIR, "data"))
DB_PATH = os.path.join(DATA_DIR, "workbench.db")
WORKSPACE_CONTENT_TABLES = ("topics", "scripts", "reviews")

_local = threading.local()


def _pg_url():
    return (os.environ.get("LCT_DB_URL", "") or "").strip()


def _is_pg():
    return _pg_url().lower().startswith(("postgres://", "postgresql://"))


def _translate(sql):
    """把 SQLite 方言的 SQL 转成 PostgreSQL 可执行形式。"""
    text = str(sql)
    text = re.sub(r"(?<!lct_)json_valid\(", "lct_json_valid(", text)
    text = re.sub(r"(?<!lct_)json_extract\(", "lct_json_extract(", text)
    text = re.sub(r"(?<!lct_)json_type\(", "lct_json_type(", text)
    text = re.sub(r"(?<!lct_)json_patch\(", "lct_json_patch(", text)
    text = re.sub(r"(?<!lct_)\bINSTR\(", "lct_instr(", text, flags=re.IGNORECASE)
    text = text.replace("last_insert_rowid()", "lastval()")
    text = re.sub(r"\browid\b", "ctid", text)
    text = text.replace("datetime('now')", "CURRENT_TIMESTAMP")
    text = re.sub(r"(\bkey\s+NOT\s+)GLOB\s+'([^']*)'",
                  lambda m: m.group(1) + "LIKE '" + m.group(2).replace("*", "%") + "'",
                  text)
    ignore = "INSERT OR IGNORE INTO" in text
    if ignore:
        text = text.replace("INSERT OR IGNORE INTO", "INSERT INTO")
    # psycopg 把 % 当占位符；SQL 里已有的 LIKE '%热%' 必须先转义。
    text = text.replace("%", "%%")
    # 参数占位符统一成 psycopg 的 %s。
    text = text.replace("?", "%s")
    if ignore and "ON CONFLICT" not in text.upper():
        text = text.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
    return text


def _pg_statements():
    path = os.path.join(BASE_DIR, "core", "schema_pg.sql")
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    parts, buffer, in_dollar = [], [], False
    i = 0
    while i < len(text):
        if text[i:i + 2] == "$$":
            in_dollar = not in_dollar
            buffer.append("$$")
            i += 2
            continue
        char = text[i]
        if char == ";" and not in_dollar:
            statement = "".join(buffer).strip()
            if statement:
                parts.append(statement)
            buffer = []
        else:
            buffer.append(char)
        i += 1
    tail = "".join(buffer).strip()
    if tail:
        parts.append(tail)
    return parts



def backend_info():
    """数据库后端与云端就绪度。只读配置，不参与业务逻辑。"""
    url = (os.environ.get("LCT_DB_URL", "") or "").strip()
    kind = "sqlite"
    if url:
        head = url.split(":", 1)[0].strip().lower()
        kind = "sqlite" if head in ("", "sqlite") else head
        if kind in ("postgres", "postgresql"):
            kind = "postgresql"
    aliyun_ready = bool(url) and kind in ("mysql", "postgresql")
    return {
        "engine": kind,
        "path": DB_PATH if kind == "sqlite" else "",
        "configured": bool(url),
        "sqlite_only": kind == "sqlite",
        "aliyun": {
            "rds_configured": aliyun_ready,
            "dialect": kind,
            "status": ("sqlite" if kind == "sqlite" else
                       "adapter-enabled" if kind == "postgresql" else "adapter-not-ready"),
            "note": ("SQLite 本地模式。" if kind == "sqlite" else
                     "PostgreSQL 运行时适配已启用；备份请使用 pg_dump/云数据库快照。"
                     if kind == "postgresql" else
                     "目标方言尚未实现适配层。"),
        },
        "runtime": "sqlite" if kind == "sqlite" else kind,
        "migration_tool": "tools/sqlite_to_pg.py" if kind == "postgresql" else "",
    }


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS accounts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT NOT NULL DEFAULT 'douyin',
  nickname TEXT NOT NULL DEFAULT '',
  homepage TEXT DEFAULT '',
  bio TEXT DEFAULT '',
  followers INTEGER DEFAULT 0,
  total_likes INTEGER DEFAULT 0,
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS posts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id INTEGER,
  platform TEXT DEFAULT 'douyin',
  title TEXT DEFAULT '',
  url TEXT DEFAULT '',
  cover TEXT DEFAULT '',
  publish_at TEXT DEFAULT '',
  duration REAL DEFAULT 0,
  likes INTEGER DEFAULT 0,
  comments INTEGER DEFAULT 0,
  comment_sample_exhausted INTEGER NOT NULL DEFAULT 0,
  collects INTEGER DEFAULT 0,
  shares INTEGER DEFAULT 0,
  plays INTEGER DEFAULT 0,
  transcript TEXT DEFAULT '',
  raw TEXT DEFAULT '',
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_posts_account ON posts(account_id);

CREATE TABLE IF NOT EXISTS post_analysis_jobs (
  post_id INTEGER PRIMARY KEY REFERENCES posts(id) ON DELETE CASCADE,
  status TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '',
  retry_at INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS reports (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  ref_id INTEGER DEFAULT 0,
  title TEXT DEFAULT '',
  payload TEXT DEFAULT '{}',
  engine TEXT DEFAULT 'rule',
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_reports_kind ON reports(kind);

CREATE TABLE IF NOT EXISTS batch_insight_jobs (
  batch_id INTEGER PRIMARY KEY REFERENCES batches(id) ON DELETE CASCADE,
  revision INTEGER NOT NULL DEFAULT 1,
  due_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS saved_topic_batches (
  owner_account_id INTEGER NOT NULL,
  batch_id INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
  saved_at TEXT NOT NULL,
  PRIMARY KEY (owner_account_id,batch_id)
);

CREATE TABLE IF NOT EXISTS workspace_interests (
  owner_account_id INTEGER NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('work','creator')),
  target_key TEXT NOT NULL,
  payload TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (owner_account_id, kind, target_key)
);

CREATE TABLE IF NOT EXISTS workspace_preference_overrides (
  owner_account_id INTEGER NOT NULL,
  topic_key TEXT NOT NULL,
  replacement TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (owner_account_id, topic_key)
);

CREATE TABLE IF NOT EXISTS workspace_preference_ai (
  owner_account_id INTEGER PRIMARY KEY,
  draft_id TEXT NOT NULL DEFAULT '',
  draft TEXT NOT NULL DEFAULT '{}',
  confirmed TEXT
);

CREATE TABLE IF NOT EXISTS topics (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL,
  angle TEXT DEFAULT '',
  hook TEXT DEFAULT '',
  score REAL DEFAULT 0,
  source TEXT DEFAULT '',
  status TEXT DEFAULT 'pending',
  created_at TEXT
);

CREATE TABLE IF NOT EXISTS scripts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  topic_id INTEGER DEFAULT 0,
  title TEXT DEFAULT '',
  body TEXT DEFAULT '',
  titles TEXT DEFAULT '[]',
  shot_card TEXT DEFAULT '',
  stage TEXT DEFAULT 'draft',
  scheduled_at TEXT DEFAULT '',
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT DEFAULT 'douyin',
  publish_date TEXT DEFAULT '',
  title TEXT DEFAULT '',
  topic_tag TEXT DEFAULT '',
  plays INTEGER DEFAULT 0,
  likes INTEGER DEFAULT 0,
  comments INTEGER DEFAULT 0,
  collects INTEGER DEFAULT 0,
  shares INTEGER DEFAULT 0,
  follows INTEGER DEFAULT 0,
  note TEXT DEFAULT '',
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_reviews_date ON reviews(publish_date);

CREATE TABLE IF NOT EXISTS videos (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT DEFAULT '',
  path TEXT DEFAULT '',
  duration REAL DEFAULT 0,
  fps REAL DEFAULT 0,
  width INTEGER DEFAULT 0,
  height INTEGER DEFAULT 0,
  transcript TEXT DEFAULT '',
  created_at TEXT
);

CREATE TABLE IF NOT EXISTS shots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  video_id INTEGER,
  idx INTEGER,
  start REAL,
  end REAL,
  duration REAL,
  framing TEXT DEFAULT '',
  motion TEXT DEFAULT '',
  subtitle TEXT DEFAULT '',
  description TEXT DEFAULT '',
  prompt TEXT DEFAULT '',
  frame TEXT DEFAULT '',
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_shots_video ON shots(video_id);

CREATE TABLE IF NOT EXISTS batches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL DEFAULT '',
  source TEXT DEFAULT 'local',
  source_url TEXT DEFAULT '',
  keyword TEXT DEFAULT '',
  note TEXT DEFAULT '',
  owner_account_id INTEGER DEFAULT 0,
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_batches_time ON batches(created_at);

CREATE TABLE IF NOT EXISTS task_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_key TEXT DEFAULT '',
  title TEXT DEFAULT '',
  status TEXT DEFAULT 'done',
  engine TEXT DEFAULT '',
  detail TEXT DEFAULT '',
  elapsed_ms INTEGER DEFAULT 0,
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_time ON task_runs(created_at);
CREATE TABLE IF NOT EXISTS task_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_run_id INTEGER NOT NULL REFERENCES task_runs(id) ON DELETE CASCADE,
  phase TEXT DEFAULT '',
  detail TEXT DEFAULT '',
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_task_events_run ON task_events(task_run_id,id);
CREATE TABLE IF NOT EXISTS task_trace_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_run_id INTEGER NOT NULL REFERENCES task_runs(id) ON DELETE CASCADE,
  event TEXT NOT NULL,
  metadata TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_trace_events_run ON task_trace_events(task_run_id,id);
CREATE INDEX IF NOT EXISTS idx_trace_upstream_request ON task_trace_events(json_extract(metadata,'$.upstream_request_id'));
CREATE INDEX IF NOT EXISTS idx_trace_upstream_task ON task_trace_events(json_extract(metadata,'$.upstream_task_id'));
CREATE INDEX IF NOT EXISTS idx_trace_upstream_header ON task_trace_events(json_extract(metadata,'$.upstream_header_request_id'));
CREATE TRIGGER IF NOT EXISTS task_events_on_insert AFTER INSERT ON task_runs
BEGIN
  INSERT INTO task_events(task_run_id,phase,detail,created_at)
  VALUES(NEW.id,NEW.status,COALESCE(NEW.detail,''),strftime('%Y-%m-%dT%H:%M:%fZ','now'));
END;
CREATE TRIGGER IF NOT EXISTS task_events_on_update AFTER UPDATE OF status,detail ON task_runs
WHEN NEW.status IS NOT OLD.status OR NEW.detail IS NOT OLD.detail
BEGIN
  INSERT INTO task_events(task_run_id,phase,detail,created_at)
  VALUES(NEW.id,CASE WHEN NEW.status=OLD.status AND NEW.status='running' THEN 'progress' ELSE NEW.status END,
         COALESCE(NEW.detail,''),strftime('%Y-%m-%dT%H:%M:%fZ','now'));
END;

CREATE TABLE IF NOT EXISTS api_usage (
  day TEXT NOT NULL,
  kind TEXT NOT NULL,
  calls INTEGER DEFAULT 0,
  units INTEGER DEFAULT 0,
  cost REAL DEFAULT 0,
  PRIMARY KEY (day, kind)
);
CREATE TABLE IF NOT EXISTS plays_cache (
  platform TEXT NOT NULL,
  aweme_id TEXT NOT NULL,
  plays INTEGER DEFAULT 0,
  fetched_at TEXT DEFAULT '',
  source TEXT DEFAULT '',
  PRIMARY KEY (platform, aweme_id)
);
CREATE TABLE IF NOT EXISTS comment_page_progress (
  owner_account_id INTEGER NOT NULL,
  post_url TEXT NOT NULL,
  provider TEXT NOT NULL,
  cursor TEXT NOT NULL,
  PRIMARY KEY (owner_account_id, post_url, provider)
);

CREATE TABLE IF NOT EXISTS comments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  post_url TEXT DEFAULT '',
  content TEXT DEFAULT '',
  nickname TEXT DEFAULT '',
  likes INTEGER DEFAULT 0,
  publish_at TEXT DEFAULT '',
  ip TEXT DEFAULT '',
  replies INTEGER DEFAULT 0,
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_comments_url ON comments(post_url);

CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS system_alerts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL DEFAULT '',
  message TEXT NOT NULL DEFAULT '',
  created_at TEXT,
  sent INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_system_alerts_time ON system_alerts(created_at);

CREATE TABLE IF NOT EXISTS backup_drills (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL DEFAULT '',
  created_at TEXT,
  ok INTEGER NOT NULL DEFAULT 0,
  detail TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS account_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id INTEGER,
  at TEXT,
  followers INTEGER DEFAULT 0,
  total_likes INTEGER DEFAULT 0,
  aweme_count INTEGER DEFAULT 0,
  works_count INTEGER DEFAULT 0,
  likes_sum INTEGER DEFAULT 0,
  comments_sum INTEGER DEFAULT 0,
  collects_sum INTEGER DEFAULT 0,
  shares_sum INTEGER DEFAULT 0,
  avg_likes INTEGER DEFAULT 0,
  top_like INTEGER DEFAULT 0,
  source TEXT DEFAULT '',
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_snap_account ON account_snapshots(account_id, at);

CREATE TABLE IF NOT EXISTS hot_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT,
  rank INTEGER DEFAULT 0,
  word TEXT DEFAULT '',
  hot_value INTEGER DEFAULT 0,
  label TEXT DEFAULT '',
  source TEXT DEFAULT 'douyin',
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_hot_at ON hot_items(at);

CREATE TABLE IF NOT EXISTS addresses (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  label TEXT DEFAULT '',
  protocol TEXT DEFAULT 'http',
  host TEXT DEFAULT '',
  port INTEGER DEFAULT 0,
  username TEXT DEFAULT '',
  password TEXT DEFAULT '',
  enabled INTEGER DEFAULT 1,
  weight INTEGER DEFAULT 1,
  note TEXT DEFAULT '',
  state TEXT DEFAULT 'ready',
  cooldown_until REAL DEFAULT 0,
  fails INTEGER DEFAULT 0,
  risk_hits INTEGER DEFAULT 0,
  ok_count INTEGER DEFAULT 0,
  fail_count INTEGER DEFAULT 0,
  latency_ms INTEGER DEFAULT 0,
  exit_ip TEXT DEFAULT '',
  last_used_at TEXT DEFAULT '',
  last_error TEXT DEFAULT '',
  created_at TEXT,
  updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_addresses_state ON addresses(state);
"""

DEFAULTS = {
    "llm_base_url": "https://api.deepseek.com/v1",
    "llm_api_key": "",
    "llm_model": "deepseek-chat",
    "llm_vision_model": "",
    "llm_vision_base_url": "",
    "llm_vision_api_key": "",
    "asr_provider": "auto",
    "asr_aliyun_base_url": "",
    "asr_aliyun_api_key": "",
    "llm_timeout": "90",
    "integration_token": "",
    "alert_webhook": "",
    "alert_webhook_type": "generic",
    "alert_disk_gb": "10",
    "alert_backup_hours": "48",
    "video_import_url": "",
    "collector_endpoint": "",
    "douyin_cookie": "",
    "ffmpeg_bin": "ffmpeg",
    "ffprobe_bin": "ffprobe",
    "scene_threshold": "28",
    "my_position": "",
    "my_audience": "",
    "my_product": "",
    "collector_mode": "cdp",
    "keyword_search_source": "auto",
    "browser_path": "",
    "cdp_port": "9224",
    "cdp_profile": "",
    "cdp_headless": "1",
    "cdp_timeout": "90",
    "cdp_min_gap": "20",
    "cdp_search_blocked_until": "0",
    "cdp_search_cache_sec": "600",
    # 地址池（出口 IP 池）：默认关闭，配好地址并打开才会改变采集路线。
    "pool_enabled": "0",
    "pool_strategy": "smart",
    "pool_concurrency": "2",
    "pool_gap_sec": "6",
    "pool_cool_sec": "300",
    "pool_max_fails": "4",
    # 地址池按流量计费时挡掉图片/视频，省流量（作品数据在 JSON 里，不受影响）
    "pool_block_media": "1",
    # 所有搜索类采集的时效上限（天）：默认 6 个月，避免把几年前的爆款翻出来
    "search_max_age_days": "180",
    # 播放量估算系数：抖音不公开播放量，用 点赞×N 反推（按自己品类校准）
    "play_ratio_likes": "30",
    # 采集完成后是否自动补评论样本：默认关（会显著拉长单次采集，且容易触发平台限制）
    "auto_comment_after_collect": "1",
    # ---- 中转站（第三方数据 API）：只补播放量 + 被拦时兜底 ----
    "relay_enabled": "1",
    "relay_search_fallback": "1",
    "relay_base": "",
    "relay_key": "",
    "dataxapi_api_key": "",
    "dataxapi_enabled": "1",
    "okdata_api_key": "",
    "okdata_enabled": "1",
    "wellbyte_api_key": "",
    "wellbyte_enabled": "1",
    "media_provider": "dataxapi",
    "tikhub_price_per_call": "0.0072",
    "relay_auth_header": "Authorization",
    "relay_auth_format": "Bearer {key}",
    "relay_detail_path": "/api/v1/douyin/app/v3/fetch_one_video?aweme_id={id}",
    "relay_search_path": "",
    "relay_plays_path": "data.statistics.play_count",
    "relay_timeout": "8",
    "relay_cache_ttl_hours": "168",
    # 两类接口分开计价：data 按千次调用，ai 按千 token
    "data_price_per_1k_calls": "0",
    "ai_price_per_1k_tokens": "0",
    "relay_breaker_fails": "5",
    "relay_breaker_seconds": "300",
    "sync_auto": "1",
    "sync_interval_min": "10",
    "executor_mode": "auto",
    "codex_bin": "",
    "codex_workdir": "",
    "codex_model": "",
    "codex_timeout": "180",
    "codex_sandbox": "read-only",
    "codex_extra_args": "",
}


def now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def conn():
    c = getattr(_local, "conn", None)
    if c is not None and _is_pg() and getattr(c, "closed", False):
        _local.conn = None
        c = None
    if c is None:
        if _is_pg():
            import psycopg
            from psycopg.rows import dict_row
            c = psycopg.connect(_pg_url(), row_factory=dict_row, autocommit=True)
        else:
            os.makedirs(DATA_DIR, exist_ok=True)
            c = sqlite3.connect(DB_PATH, timeout=30)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA foreign_keys=ON")
        _local.conn = c
    return c


def init():
    if _is_pg():
        c = conn()
        with c.cursor() as cursor:
            for statement in _pg_statements():
                cursor.execute(statement)
        c.commit()
        return
    os.makedirs(DATA_DIR, exist_ok=True)
    c = conn()
    c.executescript(SCHEMA)
    # 老库升级：批次要能归属到「收集它时正在用的账号」，否则切号后会互相看见
    bcols = [r[1] for r in c.execute("PRAGMA table_info(batches)")]
    if "owner_account_id" not in bcols:
        c.execute("ALTER TABLE batches ADD COLUMN owner_account_id INTEGER DEFAULT 0")
        c.commit()
    dcols = [r[1] for r in c.execute("PRAGMA table_info(backup_drills)")]
    if dcols and "created_at" not in dcols:
        c.execute("ALTER TABLE backup_drills ADD COLUMN created_at TEXT")
        if "at" in dcols:
            c.execute("UPDATE backup_drills SET created_at=at WHERE created_at IS NULL")
        c.commit()
    if "owner_account_id" not in {r["name"] for r in c.execute("PRAGMA table_info(reports)")}:
        c.execute("ALTER TABLE reports ADD COLUMN owner_account_id INTEGER")
    # 运营资料：手动建档的账号档案（区别于采集来的 accounts）
    c.executescript("""
    CREATE TABLE IF NOT EXISTS profiles (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      name TEXT DEFAULT '',
      homepage TEXT DEFAULT '',
      cookie TEXT DEFAULT '',
      payload TEXT DEFAULT '{}',
      created_at TEXT,
      updated_at TEXT
    );
    """)
    # 产品库：一个账号可以有多个产品，选题/写文案时按产品单独匹配
    c.executescript("""
    CREATE TABLE IF NOT EXISTS products (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      owner_account_id INTEGER DEFAULT 0,
      name TEXT DEFAULT '',
      detail TEXT DEFAULT '',
      created_at TEXT,
      updated_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_products_owner ON products(owner_account_id);
    """)
    # 夜间 AI 建议 + 资料版本（迭代学习留痕）
    c.executescript("""
    CREATE TABLE IF NOT EXISTS tendency_snapshots (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      owner_account_id INTEGER DEFAULT 0,
      day TEXT DEFAULT '',
      engine TEXT DEFAULT '',
      payload TEXT DEFAULT '{}',
      created_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_tendency_owner ON tendency_snapshots(owner_account_id, day);
    CREATE TABLE IF NOT EXISTS profile_versions (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      owner_account_id INTEGER DEFAULT 0,
      version INTEGER DEFAULT 1,
      answers TEXT DEFAULT '{}',
      draft TEXT DEFAULT '{}',
      source TEXT DEFAULT 'manual',
      created_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_profile_versions ON profile_versions(owner_account_id, version);
    CREATE TABLE IF NOT EXISTS nightly_runs (
      day TEXT NOT NULL,
      owner_account_id INTEGER DEFAULT 0,
      status TEXT DEFAULT '',
      detail TEXT DEFAULT '',
      created_at TEXT,
      PRIMARY KEY (day, owner_account_id)
    );
    """)
    for table, column, ddl in (
            ("profiles", "account_id", "INTEGER DEFAULT 0"),):
        existing = {r["name"] for r in c.execute("PRAGMA table_info(%s)" % table)}
        if column not in existing:
            c.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, column, ddl))
    # Forward-compatible column migration for databases created by earlier builds.
    cols = {r["name"] for r in c.execute("PRAGMA table_info(posts)")}
    if "transcript_source" not in cols:
        c.execute("ALTER TABLE posts ADD COLUMN transcript_source TEXT DEFAULT ''")
    if "comment_sample_exhausted" not in cols:
        c.execute("ALTER TABLE posts ADD COLUMN comment_sample_exhausted INTEGER NOT NULL DEFAULT 0")
    if "video_url" not in cols:
        c.execute("ALTER TABLE posts ADD COLUMN video_url TEXT DEFAULT ''")
    comment_cols = {r["name"] for r in c.execute("PRAGMA table_info(comments)")}
    if "comment_id" not in comment_cols:
        c.execute("ALTER TABLE comments ADD COLUMN comment_id TEXT DEFAULT ''")
    c.execute("CREATE INDEX IF NOT EXISTS idx_comments_platform_id ON comments(post_url, comment_id)")
    run_cols = {r["name"] for r in c.execute("PRAGMA table_info(task_runs)")}
    for col, ddl in (("params_json", "TEXT DEFAULT '{}'"), ("result_json", "TEXT DEFAULT ''"),
                     ("background", "INTEGER DEFAULT 0"), ("retry_at", "INTEGER NOT NULL DEFAULT 0"),
                     ("parent_run_id", "INTEGER REFERENCES task_runs(id) ON DELETE SET NULL")):
        if col not in run_cols:
            c.execute("ALTER TABLE task_runs ADD COLUMN %s %s" % (col, ddl))
    c.execute("CREATE INDEX IF NOT EXISTS idx_task_runs_parent ON task_runs(parent_run_id)")
    if "batch_id" not in cols:
        c.execute("ALTER TABLE posts ADD COLUMN batch_id INTEGER DEFAULT 0")
    if "content_type" not in cols:
        c.execute("ALTER TABLE posts ADD COLUMN content_type TEXT DEFAULT ''")
    if "video_path" not in cols:
        c.execute("ALTER TABLE posts ADD COLUMN video_path TEXT DEFAULT ''")
    bcols = {r["name"] for r in c.execute("PRAGMA table_info(batches)")}
    if "kind" not in bcols:
        c.execute("ALTER TABLE batches ADD COLUMN kind TEXT DEFAULT 'normal'")
    vcols = {r["name"] for r in c.execute("PRAGMA table_info(videos)")}
    if "batch_id" not in vcols:
        c.execute("ALTER TABLE videos ADD COLUMN batch_id INTEGER DEFAULT 0")
    # 分镜的 AI 语义字段：之前只写在内存与报告里，刷新就丢失，这里落库
    tcols = {r["name"] for r in c.execute("PRAGMA table_info(topics)")}
    for col in ("payload", "refs", "account_id"):
        if col not in tcols:
            c.execute("ALTER TABLE topics ADD COLUMN %s TEXT DEFAULT ''" % col
                      if col != "account_id" else
                      "ALTER TABLE topics ADD COLUMN account_id INTEGER DEFAULT 0")
    if "saved_at" not in tcols:
        c.execute("ALTER TABLE topics ADD COLUMN saved_at TEXT")
        c.execute("UPDATE topics SET saved_at=COALESCE(NULLIF(created_at,''),?) "
                  "WHERE source IN ('手动新增','作品选题')", (now(),))
    new_owner_columns = set()
    for table in WORKSPACE_CONTENT_TABLES:
        if "owner_account_id" not in {r["name"] for r in c.execute("PRAGMA table_info(%s)" % table)}:
            c.execute("ALTER TABLE %s ADD COLUMN owner_account_id INTEGER NOT NULL DEFAULT 0" % table)
            new_owner_columns.add(table)
    if "topics" in new_owner_columns:
        valid_refs = ("CASE WHEN json_valid(t.refs) THEN CASE WHEN json_type(t.refs)='array' "
                      "THEN t.refs ELSE '[]' END ELSE '[]' END")
        c.execute("UPDATE topics AS t SET owner_account_id=COALESCE(("
                  "SELECT MIN(b.owner_account_id) FROM json_each(" + valid_refs + ") j "
                  "JOIN posts p ON p.id=j.value JOIN batches b ON b.id=p.batch_id "
                  "HAVING COUNT(DISTINCT b.owner_account_id)=1 AND COUNT(*)=json_array_length(" +
                  valid_refs + ")),0)")
    if "scripts" in new_owner_columns:
        c.execute("UPDATE scripts AS s SET owner_account_id=COALESCE("
                  "(SELECT owner_account_id FROM topics WHERE id=s.topic_id),0)")
    scols = {r["name"] for r in c.execute("PRAGMA table_info(shots)")}
    if "boundary" not in scols:
        c.execute("ALTER TABLE shots ADD COLUMN boundary TEXT DEFAULT ''")
    for col in ("ai_language", "ai_reshoot", "ai_text", "ai_visual", "ai_role"):
        if col not in scols:
            c.execute("ALTER TABLE shots ADD COLUMN %s TEXT DEFAULT ''" % col)
    for col in ("brightness", "contrast", "motion_value", "delta"):
        if col not in scols:
            c.execute("ALTER TABLE shots ADD COLUMN %s REAL" % col)
    # 抖音账号实时资料：主页接口 /user/profile/other/ 的字段逐列落库，
    # 这样「运营资料」和「素材仪表盘」读的是同一份同步结果，不是手填。
    acols = {r["name"] for r in c.execute("PRAGMA table_info(accounts)")}
    for col, ddl in (
        ("sec_uid", "TEXT DEFAULT ''"), ("uid", "TEXT DEFAULT ''"),
        ("unique_id", "TEXT DEFAULT ''"), ("avatar", "TEXT DEFAULT ''"),
        ("signature", "TEXT DEFAULT ''"), ("following", "INTEGER DEFAULT 0"),
        ("aweme_count", "INTEGER DEFAULT 0"), ("ip_location", "TEXT DEFAULT ''"),
        ("city", "TEXT DEFAULT ''"), ("profile_id", "INTEGER DEFAULT 0"),
        ("last_sync_at", "TEXT DEFAULT ''"), ("last_sync_status", "TEXT DEFAULT ''"),
        ("last_sync_error", "TEXT DEFAULT ''"), ("source", "TEXT DEFAULT ''"),
        ("raw", "TEXT DEFAULT ''"),
    ):
        if col not in acols:
            c.execute("ALTER TABLE accounts ADD COLUMN %s %s" % (col, ddl))
    pcols = {r["name"] for r in c.execute("PRAGMA table_info(profiles)")}
    if "account_id" not in pcols:
        c.execute("ALTER TABLE profiles ADD COLUMN account_id INTEGER DEFAULT 0")
    c.execute("CREATE INDEX IF NOT EXISTS idx_posts_batch ON posts(batch_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_posts_batch_url ON posts(batch_id,url)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_topics_recommend_lookup ON topics(owner_account_id,account_id,title) "
              "WHERE source='recommend'")
    c.execute("CREATE INDEX IF NOT EXISTS idx_videos_batch ON videos(batch_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_reports_batch_lookup ON reports(ref_id,kind,id)")
    for k, v in DEFAULTS.items():
        c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
    from . import scriptreport
    with c:
        scriptreport.archive_legacy(c)


def column_exists(table, column):
    if _is_pg():
        return bool(one(
            "SELECT 1 FROM information_schema.columns WHERE table_schema='public' "
            "AND table_name=? AND column_name=?", (table, column)))
    return bool(one("SELECT 1 FROM pragma_table_info(?) WHERE name=?", (table, column)))


def table_exists(table):
    if _is_pg():
        return bool(one(
            "SELECT 1 FROM information_schema.tables WHERE table_schema='public' "
            "AND table_name=?", (table,)))
    return bool(one("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)))


def get_setting(key, default=""):
    if key == "self_account_id" and hasattr(_local, "task_owner"):
        return str(_local.task_owner)
    row = conn().execute(_translate("SELECT value FROM settings WHERE key=?") if _is_pg()
                         else "SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def close_connection():
    """关掉当前线程的连接。

    采集分片跑在线程池里，线程结束就没了；连接留在那里会一直占着库文件
    （Windows 上会导致数据库文件删不掉/换库失败），所以短线程用完要主动关。
    """
    c = getattr(_local, "conn", None)
    if c is not None:
        try:
            c.close()
        finally:
            _local.conn = None


def active_owner():
    return int(get_setting("self_account_id", "0") or 0)


@contextmanager
def advisory_lock(key):
    """PostgreSQL 会话级 advisory lock；SQLite 模式直接放行。"""
    if not _is_pg():
        yield True
        return
    c = conn()
    row = c.execute("SELECT pg_try_advisory_lock(%s)", (int(key),)).fetchone()
    got = bool(next(iter(row.values())) if isinstance(row, dict) else row[0])
    try:
        yield got
    finally:
        if got:
            try:
                c.execute("SELECT pg_advisory_unlock(%s)", (int(key),))
            except Exception:
                pass


@contextmanager
def task_workspace(owner_id):
    previous = getattr(_local, "task_owner", None)
    _local.task_owner = owner_id
    try:
        yield
    finally:
        if previous is None:
            del _local.task_owner
        else:
            _local.task_owner = previous


# 旧任务依据实际保存的批次确定账号，新任务使用提交时记录的账号。
_TASK_PARAMS = "CASE WHEN json_valid(t.params_json) THEN t.params_json ELSE '{}' END"
_TASK_RESULT = "CASE WHEN json_valid(t.result_json) THEN t.result_json ELSE '{}' END"
TASK_OWNER_JOIN = (
    " FROM task_runs t LEFT JOIN batches tb ON tb.id=COALESCE("
    f"NULLIF(CAST(json_extract({_TASK_RESULT},'$.data.batch_id') AS BIGINT),0),"
    f"NULLIF(CAST(json_extract({_TASK_RESULT},'$.data.preview_batch_id') AS BIGINT),0))")
TASK_OWNER_SQL = (
    f"COALESCE(CAST(json_extract({_TASK_PARAMS},'$._queued_account_id') AS BIGINT),"
    "tb.owner_account_id)")

REPORT_OWNER_SQL = """COALESCE(r.owner_account_id, CASE
    WHEN r.kind IN ('account_batch','batch_insight','shot_report') THEN
        (SELECT owner_account_id FROM batches WHERE id=r.ref_id)
    WHEN r.kind IN ('copy_analysis','copy_rewrite','music_analysis') THEN
        (SELECT b.owner_account_id FROM posts p JOIN batches b ON b.id=p.batch_id WHERE p.id=r.ref_id)
    WHEN r.kind='storyboard' THEN
        (SELECT b.owner_account_id FROM videos v JOIN batches b ON b.id=v.batch_id WHERE v.id=r.ref_id)
    WHEN r.kind='shot_rewrite' THEN
        (SELECT b.owner_account_id FROM shots s JOIN videos v ON v.id=s.video_id
         JOIN batches b ON b.id=v.batch_id WHERE s.id=r.ref_id)
    WHEN r.kind='self_review' THEN r.ref_id
    END)"""


def set_settings(pairs):
    c = conn()
    sql = "INSERT INTO settings(key,value) VALUES(?,?) " \
          "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
    c.executemany(_translate(sql) if _is_pg() else sql,
                  [(k, str(v)) for k, v in pairs.items()])
    c.commit()


def all_settings():
    sql = "SELECT key,value FROM settings WHERE key NOT GLOB 'redfox_*'"
    return {r["key"]: r["value"] for r in conn().execute(
        _translate(sql) if _is_pg() else sql)}


def _jsonable(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, memoryview):
        return bytes(value).decode("utf-8", "replace")
    return value


def _row_dict(row):
    return {key: _jsonable(value) for key, value in dict(row).items()}


def query(sql, args=()):
    if _is_pg():
        c = conn()
        try:
            return [_row_dict(r) for r in c.execute(_translate(sql), args).fetchall()]
        except Exception:
            c.rollback()
            raise
    return [_row_dict(r) for r in conn().execute(sql, args).fetchall()]


def one(sql, args=()):
    if _is_pg():
        c = conn()
        try:
            r = c.execute(_translate(sql), args).fetchone()
        except Exception:
            c.rollback()
            raise
        return _row_dict(r) if r else None
    r = conn().execute(sql, args).fetchone()
    return _row_dict(r) if r else None


def execute(sql, args=()):
    c = conn()
    if not _is_pg():
        cur = c.execute(sql, args)
        c.commit()
        return cur.lastrowid
    statement = _translate(sql)
    is_insert = statement.lstrip().upper().startswith("INSERT")
    if is_insert and "RETURNING" not in statement.upper():
        try:
            cur = c.execute(statement + " RETURNING id", args)
            row = cur.fetchone()
            c.commit()
            return (row or {}).get("id") if isinstance(row, dict) else (row[0] if row else None)
        except Exception as error:
            # 复合主键/无 id 的表没有 RETURNING id，退回普通执行。
            c.rollback()
            if "does not exist" not in str(error) or "id" not in str(error):
                raise
            cur = c.execute(statement, args)
            c.commit()
            return cur.rowcount
    cur = c.execute(statement, args)
    c.commit()
    return cur.rowcount if _is_pg() else cur.lastrowid


def execute_count(sql, args=()):
    """For UPDATE/DELETE: return the number of affected rows."""
    c = conn()
    cur = c.execute(_translate(sql) if _is_pg() else sql, args)
    c.commit()
    return cur.rowcount


def begin(connection):
    """开启写事务；SQLite 用 BEGIN IMMEDIATE，PostgreSQL 用 BEGIN。"""
    if _is_pg():
        try:
            connection.execute("BEGIN")
        except Exception:
            pass
    else:
        connection.execute("BEGIN IMMEDIATE")


def connection_execute(connection, sql, args=()):
    return connection.execute(_translate(sql) if _is_pg() else sql, args)


def connection_insert(connection, sql, args=()):
    """在调用方事务里 INSERT 并返回自增 id。"""
    if _is_pg():
        row = connection.execute(_translate(sql) + " RETURNING id", args).fetchone()
        return _row_dict(row)["id"] if row else None
    return connection.execute(sql, args).lastrowid


def insert(table, data, *, connection=None):
    data = dict(data)
    data.setdefault("created_at", now())
    if table in WORKSPACE_CONTENT_TABLES:
        data.setdefault("owner_account_id", active_owner())
    keys = list(data)
    sql = "INSERT INTO %s (%s) VALUES (%s)" % (
        table,
        ",".join(keys),
        ",".join("?" for _ in keys),
    )
    args = [data[k] for k in keys]
    if connection is None:
        return execute(sql, args)
    if not _is_pg():
        return connection.execute(sql, args).lastrowid
    try:
        row = connection.execute(_translate(sql) + " RETURNING id", args).fetchone()
        return (row or {}).get("id") if isinstance(row, dict) else (row[0] if row else None)
    except Exception as error:
        connection.rollback()
        if "does not exist" not in str(error) or "id" not in str(error):
            raise
        return connection.execute(_translate(sql), args).rowcount


def update(table, row_id, data):
    data = dict(data)
    data["updated_at"] = now()
    keys = list(data)
    sql = "UPDATE %s SET %s WHERE id=?" % (
        table,
        ",".join("%s=?" % k for k in keys),
    )
    return execute(sql, [data[k] for k in keys] + [row_id])


def delete(table, row_id):
    return execute("DELETE FROM %s WHERE id=?" % table, (row_id,))


def save_report(kind, ref_id, title, payload, engine):
    from . import trace
    if not isinstance(payload, str):
        payload = json.dumps(payload, ensure_ascii=False)
    report_id = insert("reports", {
        "kind": kind,
        "ref_id": ref_id,
        "title": title,
        "payload": payload,
        "engine": engine,
        "owner_account_id": active_owner(),
    })
    trace.event("result_saved", provider="本地数据库", operation="保存报告")
    return report_id


def load_report(row):
    if isinstance(row, dict):
        row = dict(row)
        try:
            row["payload"] = json.loads(row.get("payload") or "{}")
        except (ValueError, TypeError):
            row["payload"] = {}
    return row
