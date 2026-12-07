-- 工作台 PostgreSQL schema（由 tools/sqlite_to_pg.py 生成后补 JSON 兼容函数）
CREATE OR REPLACE FUNCTION lct_json_valid(value text) RETURNS boolean
LANGUAGE plpgsql IMMUTABLE AS $$
BEGIN
  IF value IS NULL OR btrim(value) = '' THEN RETURN false; END IF;
  PERFORM value::jsonb;
  RETURN true;
EXCEPTION WHEN others THEN
  RETURN false;
END;
$$;

CREATE OR REPLACE FUNCTION lct_json_extract(value text, path text) RETURNS text
LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
  parts text[];
BEGIN
  IF value IS NULL OR btrim(value) = '' THEN RETURN NULL; END IF;
  parts := string_to_array(btrim(ltrim(path, '$'), '.'), '.');
  RETURN value::jsonb #>> parts;
EXCEPTION WHEN others THEN
  RETURN NULL;
END;
$$;
CREATE TABLE IF NOT EXISTS "account_snapshots" (
  "id" BIGSERIAL PRIMARY KEY,
  "account_id" BIGINT,
  "at" TEXT,
  "followers" BIGINT DEFAULT 0,
  "total_likes" BIGINT DEFAULT 0,
  "aweme_count" BIGINT DEFAULT 0,
  "works_count" BIGINT DEFAULT 0,
  "likes_sum" BIGINT DEFAULT 0,
  "comments_sum" BIGINT DEFAULT 0,
  "collects_sum" BIGINT DEFAULT 0,
  "shares_sum" BIGINT DEFAULT 0,
  "avg_likes" BIGINT DEFAULT 0,
  "top_like" BIGINT DEFAULT 0,
  "source" TEXT DEFAULT '',
  "created_at" TEXT
);
CREATE TABLE IF NOT EXISTS "accounts" (
  "id" BIGSERIAL PRIMARY KEY,
  "platform" TEXT NOT NULL DEFAULT 'douyin',
  "nickname" TEXT NOT NULL DEFAULT '',
  "homepage" TEXT DEFAULT '',
  "bio" TEXT DEFAULT '',
  "followers" BIGINT DEFAULT 0,
  "total_likes" BIGINT DEFAULT 0,
  "created_at" TEXT,
  "updated_at" TEXT,
  "sec_uid" TEXT DEFAULT '',
  "uid" TEXT DEFAULT '',
  "unique_id" TEXT DEFAULT '',
  "avatar" TEXT DEFAULT '',
  "signature" TEXT DEFAULT '',
  "following" BIGINT DEFAULT 0,
  "aweme_count" BIGINT DEFAULT 0,
  "ip_location" TEXT DEFAULT '',
  "city" TEXT DEFAULT '',
  "profile_id" BIGINT DEFAULT 0,
  "last_sync_at" TEXT DEFAULT '',
  "last_sync_status" TEXT DEFAULT '',
  "last_sync_error" TEXT DEFAULT '',
  "source" TEXT DEFAULT '',
  "raw" TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS "addresses" (
  "id" BIGSERIAL PRIMARY KEY,
  "label" TEXT DEFAULT '',
  "protocol" TEXT DEFAULT 'http',
  "host" TEXT DEFAULT '',
  "port" BIGINT DEFAULT 0,
  "username" TEXT DEFAULT '',
  "password" TEXT DEFAULT '',
  "enabled" BIGINT DEFAULT 1,
  "weight" BIGINT DEFAULT 1,
  "note" TEXT DEFAULT '',
  "state" TEXT DEFAULT 'ready',
  "cooldown_until" DOUBLE PRECISION DEFAULT 0,
  "fails" BIGINT DEFAULT 0,
  "risk_hits" BIGINT DEFAULT 0,
  "ok_count" BIGINT DEFAULT 0,
  "fail_count" BIGINT DEFAULT 0,
  "latency_ms" BIGINT DEFAULT 0,
  "exit_ip" TEXT DEFAULT '',
  "last_used_at" TEXT DEFAULT '',
  "last_error" TEXT DEFAULT '',
  "created_at" TEXT,
  "updated_at" TEXT
);
CREATE TABLE IF NOT EXISTS "api_usage" (
  "day" TEXT NOT NULL,
  "kind" TEXT NOT NULL,
  "calls" BIGINT DEFAULT 0,
  "units" BIGINT DEFAULT 0,
  "cost" DOUBLE PRECISION DEFAULT 0,
  PRIMARY KEY ("day", "kind")
);
CREATE TABLE IF NOT EXISTS "backup_drills" (
  "id" BIGSERIAL PRIMARY KEY,
  "name" TEXT NOT NULL DEFAULT '',
  "at" TEXT,
  "ok" BIGINT NOT NULL DEFAULT 0,
  "detail" TEXT NOT NULL DEFAULT '',
  "created_at" TEXT
);
CREATE TABLE IF NOT EXISTS "batch_insight_jobs" (
  "batch_id" BIGSERIAL PRIMARY KEY,
  "revision" BIGINT NOT NULL DEFAULT 1,
  "due_at" BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS "batches" (
  "id" BIGSERIAL PRIMARY KEY,
  "name" TEXT NOT NULL DEFAULT '',
  "source" TEXT DEFAULT 'local',
  "source_url" TEXT DEFAULT '',
  "keyword" TEXT DEFAULT '',
  "note" TEXT DEFAULT '',
  "created_at" TEXT,
  "kind" TEXT DEFAULT 'normal',
  "owner_account_id" BIGINT DEFAULT 0
);
CREATE TABLE IF NOT EXISTS "comment_page_progress" (
  "owner_account_id" BIGINT NOT NULL,
  "post_url" TEXT NOT NULL,
  "provider" TEXT NOT NULL,
  "cursor" TEXT NOT NULL,
  PRIMARY KEY ("owner_account_id", "post_url", "provider")
);
CREATE TABLE IF NOT EXISTS "comments" (
  "id" BIGSERIAL PRIMARY KEY,
  "post_url" TEXT DEFAULT '',
  "content" TEXT DEFAULT '',
  "nickname" TEXT DEFAULT '',
  "likes" BIGINT DEFAULT 0,
  "publish_at" TEXT DEFAULT '',
  "ip" TEXT DEFAULT '',
  "replies" BIGINT DEFAULT 0,
  "created_at" TEXT,
  "comment_id" TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS "hot_items" (
  "id" BIGSERIAL PRIMARY KEY,
  "at" TEXT,
  "rank" BIGINT DEFAULT 0,
  "word" TEXT DEFAULT '',
  "hot_value" BIGINT DEFAULT 0,
  "label" TEXT DEFAULT '',
  "source" TEXT DEFAULT 'douyin',
  "created_at" TEXT
);
CREATE TABLE IF NOT EXISTS "nightly_runs" (
  "day" TEXT NOT NULL,
  "owner_account_id" BIGINT DEFAULT 0,
  "status" TEXT DEFAULT '',
  "detail" TEXT DEFAULT '',
  "created_at" TEXT,
  PRIMARY KEY ("day", "owner_account_id")
);
CREATE TABLE IF NOT EXISTS "plays_cache" (
  "platform" TEXT NOT NULL,
  "aweme_id" TEXT NOT NULL,
  "plays" BIGINT DEFAULT 0,
  "fetched_at" TEXT DEFAULT '',
  "source" TEXT DEFAULT '',
  PRIMARY KEY ("platform", "aweme_id")
);
CREATE TABLE IF NOT EXISTS "post_analysis_jobs" (
  "post_id" BIGSERIAL PRIMARY KEY,
  "status" TEXT NOT NULL,
  "detail" TEXT NOT NULL DEFAULT '',
  "retry_at" BIGINT NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS "posts" (
  "id" BIGSERIAL PRIMARY KEY,
  "account_id" BIGINT,
  "platform" TEXT DEFAULT 'douyin',
  "title" TEXT DEFAULT '',
  "url" TEXT DEFAULT '',
  "cover" TEXT DEFAULT '',
  "publish_at" TEXT DEFAULT '',
  "duration" DOUBLE PRECISION DEFAULT 0,
  "likes" BIGINT DEFAULT 0,
  "comments" BIGINT DEFAULT 0,
  "collects" BIGINT DEFAULT 0,
  "shares" BIGINT DEFAULT 0,
  "plays" BIGINT DEFAULT 0,
  "transcript" TEXT DEFAULT '',
  "raw" TEXT DEFAULT '',
  "created_at" TEXT,
  "batch_id" BIGINT DEFAULT 0,
  "content_type" TEXT DEFAULT '',
  "video_path" TEXT DEFAULT '',
  "transcript_source" TEXT DEFAULT '',
  "comment_sample_exhausted" BIGINT NOT NULL DEFAULT 0,
  "video_url" TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS "products" (
  "id" BIGSERIAL PRIMARY KEY,
  "owner_account_id" BIGINT DEFAULT 0,
  "name" TEXT DEFAULT '',
  "detail" TEXT DEFAULT '',
  "created_at" TEXT,
  "updated_at" TEXT
);
CREATE TABLE IF NOT EXISTS "profile_versions" (
  "id" BIGSERIAL PRIMARY KEY,
  "owner_account_id" BIGINT DEFAULT 0,
  "version" BIGINT DEFAULT 1,
  "answers" TEXT DEFAULT '{}',
  "draft" TEXT DEFAULT '{}',
  "source" TEXT DEFAULT 'manual',
  "created_at" TEXT
);
CREATE TABLE IF NOT EXISTS "profiles" (
  "id" BIGSERIAL PRIMARY KEY,
  "name" TEXT DEFAULT '',
  "homepage" TEXT DEFAULT '',
  "cookie" TEXT DEFAULT '',
  "payload" TEXT DEFAULT '{}',
  "created_at" TEXT,
  "updated_at" TEXT,
  "account_id" BIGINT DEFAULT 0
);
CREATE TABLE IF NOT EXISTS "reports" (
  "id" BIGSERIAL PRIMARY KEY,
  "kind" TEXT NOT NULL,
  "ref_id" BIGINT DEFAULT 0,
  "title" TEXT DEFAULT '',
  "payload" TEXT DEFAULT '{}',
  "engine" TEXT DEFAULT 'rule',
  "created_at" TEXT,
  "owner_account_id" BIGINT
);
CREATE TABLE IF NOT EXISTS "reviews" (
  "id" BIGSERIAL PRIMARY KEY,
  "platform" TEXT DEFAULT 'douyin',
  "publish_date" TEXT DEFAULT '',
  "title" TEXT DEFAULT '',
  "topic_tag" TEXT DEFAULT '',
  "plays" BIGINT DEFAULT 0,
  "likes" BIGINT DEFAULT 0,
  "comments" BIGINT DEFAULT 0,
  "collects" BIGINT DEFAULT 0,
  "shares" BIGINT DEFAULT 0,
  "follows" BIGINT DEFAULT 0,
  "note" TEXT DEFAULT '',
  "created_at" TEXT,
  "owner_account_id" BIGINT NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS "saved_topic_batches" (
  "owner_account_id" BIGINT NOT NULL,
  "batch_id" BIGINT NOT NULL,
  "saved_at" TEXT NOT NULL,
  PRIMARY KEY ("owner_account_id", "batch_id")
);
CREATE TABLE IF NOT EXISTS "scripts" (
  "id" BIGSERIAL PRIMARY KEY,
  "topic_id" BIGINT DEFAULT 0,
  "title" TEXT DEFAULT '',
  "body" TEXT DEFAULT '',
  "titles" TEXT DEFAULT '[]',
  "shot_card" TEXT DEFAULT '',
  "stage" TEXT DEFAULT 'draft',
  "scheduled_at" TEXT DEFAULT '',
  "created_at" TEXT,
  "updated_at" TEXT,
  "owner_account_id" BIGINT NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS "settings" (
  "key" TEXT PRIMARY KEY,
  "value" TEXT
);
CREATE TABLE IF NOT EXISTS "shots" (
  "id" BIGSERIAL PRIMARY KEY,
  "video_id" BIGINT,
  "idx" BIGINT,
  "start" DOUBLE PRECISION,
  "end" DOUBLE PRECISION,
  "duration" DOUBLE PRECISION,
  "framing" TEXT DEFAULT '',
  "motion" TEXT DEFAULT '',
  "subtitle" TEXT DEFAULT '',
  "description" TEXT DEFAULT '',
  "prompt" TEXT DEFAULT '',
  "frame" TEXT DEFAULT '',
  "created_at" TEXT,
  "ai_language" TEXT DEFAULT '',
  "ai_reshoot" TEXT DEFAULT '',
  "ai_text" TEXT DEFAULT '',
  "ai_visual" TEXT DEFAULT '',
  "ai_role" TEXT DEFAULT '',
  "brightness" DOUBLE PRECISION,
  "contrast" DOUBLE PRECISION,
  "motion_value" DOUBLE PRECISION,
  "delta" DOUBLE PRECISION,
  "boundary" TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS "system_alerts" (
  "id" BIGSERIAL PRIMARY KEY,
  "kind" TEXT NOT NULL DEFAULT '',
  "message" TEXT NOT NULL DEFAULT '',
  "created_at" TEXT,
  "sent" BIGINT NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS "task_events" (
  "id" BIGSERIAL PRIMARY KEY,
  "task_run_id" BIGINT NOT NULL,
  "phase" TEXT DEFAULT '',
  "detail" TEXT DEFAULT '',
  "created_at" TEXT
);
CREATE TABLE IF NOT EXISTS "task_runs" (
  "id" BIGSERIAL PRIMARY KEY,
  "task_key" TEXT DEFAULT '',
  "title" TEXT DEFAULT '',
  "status" TEXT DEFAULT 'done',
  "engine" TEXT DEFAULT '',
  "detail" TEXT DEFAULT '',
  "elapsed_ms" BIGINT DEFAULT 0,
  "created_at" TEXT,
  "params_json" TEXT DEFAULT '{}',
  "result_json" TEXT DEFAULT '',
  "background" BIGINT DEFAULT 0,
  "retry_at" BIGINT NOT NULL DEFAULT 0,
  "parent_run_id" BIGINT
);
CREATE TABLE IF NOT EXISTS "task_trace_events" (
  "id" BIGSERIAL PRIMARY KEY,
  "task_run_id" BIGINT NOT NULL,
  "event" TEXT NOT NULL,
  "metadata" TEXT NOT NULL,
  "created_at" TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS "tendency_snapshots" (
  "id" BIGSERIAL PRIMARY KEY,
  "owner_account_id" BIGINT DEFAULT 0,
  "day" TEXT DEFAULT '',
  "engine" TEXT DEFAULT '',
  "payload" TEXT DEFAULT '{}',
  "created_at" TEXT
);
CREATE TABLE IF NOT EXISTS "topics" (
  "id" BIGSERIAL PRIMARY KEY,
  "title" TEXT NOT NULL,
  "angle" TEXT DEFAULT '',
  "hook" TEXT DEFAULT '',
  "score" DOUBLE PRECISION DEFAULT 0,
  "source" TEXT DEFAULT '',
  "status" TEXT DEFAULT 'pending',
  "created_at" TEXT,
  "payload" TEXT DEFAULT '',
  "refs" TEXT DEFAULT '',
  "account_id" BIGINT DEFAULT 0,
  "owner_account_id" BIGINT NOT NULL DEFAULT 0,
  "saved_at" TEXT
);
CREATE TABLE IF NOT EXISTS "videos" (
  "id" BIGSERIAL PRIMARY KEY,
  "name" TEXT DEFAULT '',
  "path" TEXT DEFAULT '',
  "duration" DOUBLE PRECISION DEFAULT 0,
  "fps" DOUBLE PRECISION DEFAULT 0,
  "width" BIGINT DEFAULT 0,
  "height" BIGINT DEFAULT 0,
  "transcript" TEXT DEFAULT '',
  "created_at" TEXT,
  "batch_id" BIGINT DEFAULT 0
);
CREATE TABLE IF NOT EXISTS "workspace_interests" (
  "owner_account_id" BIGINT NOT NULL,
  "kind" TEXT NOT NULL,
  "target_key" TEXT NOT NULL,
  "payload" TEXT NOT NULL,
  "created_at" TEXT NOT NULL,
  PRIMARY KEY ("owner_account_id", "kind", "target_key")
);
CREATE TABLE IF NOT EXISTS "workspace_preference_ai" (
  "owner_account_id" BIGSERIAL PRIMARY KEY,
  "draft_id" TEXT NOT NULL DEFAULT '',
  "draft" TEXT NOT NULL DEFAULT '{}',
  "confirmed" TEXT
);
CREATE TABLE IF NOT EXISTS "workspace_preference_overrides" (
  "owner_account_id" BIGINT NOT NULL,
  "topic_key" TEXT NOT NULL,
  "replacement" TEXT NOT NULL DEFAULT '',
  PRIMARY KEY ("owner_account_id", "topic_key")
);
CREATE INDEX IF NOT EXISTS "idx_snap_account" ON "account_snapshots" ("account_id", "at");
CREATE INDEX IF NOT EXISTS "idx_addresses_state" ON "addresses" ("state");
CREATE INDEX IF NOT EXISTS "idx_batches_time" ON "batches" ("created_at");
CREATE INDEX IF NOT EXISTS "idx_comments_platform_id" ON "comments" ("post_url", "comment_id");
CREATE INDEX IF NOT EXISTS "idx_comments_url" ON "comments" ("post_url");
CREATE INDEX IF NOT EXISTS "idx_hot_at" ON "hot_items" ("at");
CREATE INDEX IF NOT EXISTS "idx_posts_batch_url" ON "posts" ("batch_id", "url");
CREATE INDEX IF NOT EXISTS "idx_posts_batch" ON "posts" ("batch_id");
CREATE INDEX IF NOT EXISTS "idx_posts_account" ON "posts" ("account_id");
CREATE INDEX IF NOT EXISTS "idx_products_owner" ON "products" ("owner_account_id");
CREATE INDEX IF NOT EXISTS "idx_profile_versions" ON "profile_versions" ("owner_account_id", "version");
CREATE INDEX IF NOT EXISTS "idx_reports_batch_lookup" ON "reports" ("ref_id", "kind", "id");
CREATE INDEX IF NOT EXISTS "idx_reports_kind" ON "reports" ("kind");
CREATE INDEX IF NOT EXISTS "idx_reviews_date" ON "reviews" ("publish_date");
CREATE INDEX IF NOT EXISTS "idx_shots_video" ON "shots" ("video_id");
CREATE INDEX IF NOT EXISTS "idx_system_alerts_time" ON "system_alerts" ("created_at");
CREATE INDEX IF NOT EXISTS "idx_task_events_run" ON "task_events" ("task_run_id", "id");
CREATE INDEX IF NOT EXISTS "idx_task_runs_parent" ON "task_runs" ("parent_run_id");
CREATE INDEX IF NOT EXISTS "idx_runs_time" ON "task_runs" ("created_at");
CREATE INDEX IF NOT EXISTS "idx_task_trace_events_run" ON "task_trace_events" ("task_run_id", "id");
CREATE INDEX IF NOT EXISTS "idx_tendency_owner" ON "tendency_snapshots" ("owner_account_id", "day");
CREATE INDEX IF NOT EXISTS "idx_topics_recommend_lookup" ON "topics" ("owner_account_id", "account_id", "title");
CREATE INDEX IF NOT EXISTS "idx_videos_batch" ON "videos" ("batch_id");

CREATE OR REPLACE FUNCTION lct_json_type(value text) RETURNS text
LANGUAGE plpgsql IMMUTABLE AS $$
BEGIN
  IF value IS NULL OR btrim(value) = '' THEN RETURN NULL; END IF;
  RETURN jsonb_typeof(value::jsonb);
EXCEPTION WHEN others THEN
  RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION lct_json_patch(value text, patch text) RETURNS text
LANGUAGE plpgsql IMMUTABLE AS $$
BEGIN
  RETURN ((COALESCE(NULLIF(btrim(value), '')::jsonb, '{}'::jsonb)
           || COALESCE(NULLIF(btrim(patch), '')::jsonb, '{}'::jsonb)))::text;
EXCEPTION WHEN others THEN
  RETURN value;
END;
$$;
CREATE OR REPLACE FUNCTION lct_task_event_insert() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO task_events(task_run_id, phase, detail, created_at)
  VALUES (NEW.id, NEW.status, COALESCE(NEW.detail, ''),
          to_char(clock_timestamp() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'));
  RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS task_events_on_insert ON task_runs;
CREATE TRIGGER task_events_on_insert AFTER INSERT ON task_runs
FOR EACH ROW EXECUTE FUNCTION lct_task_event_insert();

CREATE OR REPLACE FUNCTION lct_task_event_update() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.status IS DISTINCT FROM OLD.status OR NEW.detail IS DISTINCT FROM OLD.detail THEN
    INSERT INTO task_events(task_run_id, phase, detail, created_at)
    VALUES (NEW.id,
            CASE WHEN NEW.status = OLD.status AND NEW.status = 'running' THEN 'progress' ELSE NEW.status END,
            COALESCE(NEW.detail, ''),
            to_char(clock_timestamp() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'));
  END IF;
  RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS task_events_on_update ON task_runs;
CREATE TRIGGER task_events_on_update AFTER UPDATE OF status, detail ON task_runs
FOR EACH ROW EXECUTE FUNCTION lct_task_event_update();
CREATE OR REPLACE FUNCTION lct_instr(haystack text, needle text) RETURNS integer
LANGUAGE sql IMMUTABLE AS $$
  SELECT COALESCE(position(needle IN COALESCE(haystack, '')), 0);
$$;
