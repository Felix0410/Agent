"""个人资源只写入现有业务 SQLite，保留旧库数据。"""

SCHEDULE_SCHEMA = """
CREATE TABLE IF NOT EXISTS schedule_events (
 id TEXT PRIMARY KEY, title TEXT NOT NULL CHECK(length(title) BETWEEN 1 AND 120),
 description TEXT NOT NULL CHECK(length(description)<=1000),
 start_at TEXT NOT NULL, end_at TEXT CHECK(end_at IS NULL OR end_at>start_at),
 timezone TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>=1),
 status TEXT NOT NULL CHECK(status IN ('ACTIVE','CANCELLED')),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_schedule_active_times ON schedule_events(status,start_at,end_at,id);
CREATE TABLE IF NOT EXISTS personal_mutations (
 actor TEXT NOT NULL, action_key TEXT NOT NULL, fingerprint TEXT NOT NULL,
 receipt_json TEXT NOT NULL, PRIMARY KEY(actor,action_key)
);
"""

HISTORY_SCHEMA = """
CREATE TABLE IF NOT EXISTS personal_history_permissions (
 thread_id TEXT PRIMARY KEY REFERENCES threads(id), enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
 revision INTEGER NOT NULL CHECK(revision>=1), updated_at TEXT NOT NULL,
 dirty INTEGER NOT NULL DEFAULT 1 CHECK(dirty IN (0,1))
);
CREATE TABLE IF NOT EXISTS run_history_evidence (
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
 source_run_id TEXT NOT NULL REFERENCES runs(id), source_thread_id TEXT NOT NULL REFERENCES threads(id),
 source_title TEXT NOT NULL, quote TEXT NOT NULL, start_offset INTEGER NOT NULL, end_offset INTEGER NOT NULL,
 source_time TEXT NOT NULL, permission_revision INTEGER NOT NULL, truncated INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_personal_history_evidence ON run_history_evidence(run_id,id);
"""
