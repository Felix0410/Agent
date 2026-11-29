"""长期记忆业务表，随现有 SQLite 初始化增量安装。"""

MEMORY_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_entries (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL CHECK(owner='local'),
    kind TEXT NOT NULL, subject TEXT NOT NULL, attribute TEXT NOT NULL, scope_key TEXT NOT NULL,
    slot_key TEXT NOT NULL, content_hash TEXT, revision INTEGER NOT NULL, status TEXT NOT NULL,
    pinned INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    source_order TEXT NOT NULL, index_status TEXT NOT NULL DEFAULT 'DIRTY', index_profile TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_memory_active_value
    ON memory_entries(owner, slot_key, content_hash) WHERE status='ACTIVE';
CREATE TABLE IF NOT EXISTS memory_revisions (
    memory_id TEXT NOT NULL REFERENCES memory_entries(id), revision INTEGER NOT NULL,
    content TEXT, status TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY(memory_id,revision)
);
CREATE TABLE IF NOT EXISTS memory_sources (
    id TEXT PRIMARY KEY, memory_id TEXT NOT NULL, revision INTEGER NOT NULL,
    thread_id TEXT REFERENCES threads(id), run_id TEXT REFERENCES runs(id),
    source_type TEXT NOT NULL, feedback_revision INTEGER, quote TEXT,
    FOREIGN KEY(memory_id,revision) REFERENCES memory_revisions(memory_id,revision)
);
CREATE TABLE IF NOT EXISTS memory_jobs (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
    kind TEXT NOT NULL, event_version INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL,
    error_code TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    UNIQUE(run_id,kind,event_version)
);
CREATE TABLE IF NOT EXISTS memory_suppressions (
    suppression_hash TEXT PRIMARY KEY, forgotten_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_run_recall (
    run_id TEXT PRIMARY KEY REFERENCES runs(id), status TEXT NOT NULL, refs_json TEXT NOT NULL
);
"""

LEARNING_SCHEMA = """
CREATE TABLE IF NOT EXISTS run_feedback (
    run_id TEXT PRIMARY KEY REFERENCES runs(id), revision INTEGER NOT NULL, rating TEXT NOT NULL,
    comment TEXT, confirmed INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS experience_skill_candidates (
    id TEXT PRIMARY KEY, experience_id TEXT NOT NULL REFERENCES memory_entries(id),
    experience_revision INTEGER NOT NULL, run_id TEXT NOT NULL REFERENCES runs(id),
    feedback_revision INTEGER NOT NULL, name TEXT NOT NULL, target_version TEXT,
    draft TEXT, state TEXT NOT NULL, created_at TEXT NOT NULL,
    UNIQUE(run_id,feedback_revision)
);
CREATE TABLE IF NOT EXISTS learned_skills (
    name TEXT PRIMARY KEY, active_version_id TEXT, status TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS learned_skill_versions (
    id TEXT PRIMARY KEY, name TEXT NOT NULL REFERENCES learned_skills(name),
    candidate_id TEXT NOT NULL UNIQUE REFERENCES experience_skill_candidates(id),
    experience_id TEXT NOT NULL REFERENCES memory_entries(id),
    run_id TEXT NOT NULL REFERENCES runs(id), feedback_revision INTEGER NOT NULL,
    description TEXT, required_tools TEXT, sha256 TEXT, status TEXT NOT NULL,
    created_at TEXT NOT NULL, approved_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS learned_skill_uses (
    run_id TEXT NOT NULL REFERENCES runs(id), skill_version_id TEXT NOT NULL REFERENCES learned_skill_versions(id),
    loaded_at TEXT NOT NULL, PRIMARY KEY(run_id,skill_version_id)
);
"""

LESSON_SCHEMA = """
CREATE TABLE IF NOT EXISTS failure_lesson_candidates (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
    feedback_revision INTEGER NOT NULL, memory_id TEXT REFERENCES memory_entries(id),
    draft TEXT, state TEXT NOT NULL CHECK(state IN ('PENDING_REVIEW','APPROVED','REJECTED','STALE')),
    created_at TEXT NOT NULL, UNIQUE(run_id,feedback_revision)
);
"""
