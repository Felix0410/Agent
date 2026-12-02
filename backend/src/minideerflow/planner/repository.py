"""个人管理表和事务内访问，业务实体沿用 Runtime SQLite。"""

import json
from uuid import uuid4

from minideerflow.personal.models import PersonalError
from minideerflow.personal.repository import active_run

SCHEMA = """
CREATE TABLE IF NOT EXISTS planner_goals (
 id TEXT PRIMARY KEY, title TEXT NOT NULL, category TEXT NOT NULL, description TEXT NOT NULL,
 start_date TEXT NOT NULL, target_date TEXT, timezone TEXT NOT NULL, tracking_type TEXT NOT NULL,
 tracking_json TEXT NOT NULL, status TEXT NOT NULL, revision INTEGER NOT NULL,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS planner_milestones (
 id TEXT PRIMARY KEY, goal_id TEXT NOT NULL REFERENCES planner_goals(id), title TEXT NOT NULL,
 target_date TEXT, weight INTEGER NOT NULL, status TEXT NOT NULL, completed_at TEXT,
 revision INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS planner_suggestions (
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, source_run_id TEXT NOT NULL REFERENCES runs(id),
 source_thread_id TEXT NOT NULL REFERENCES threads(id), source_quote TEXT NOT NULL,
 source_start INTEGER NOT NULL, source_end INTEGER NOT NULL, title TEXT NOT NULL,
 description TEXT NOT NULL, proposed_due TEXT, proposed_start TEXT, proposed_end TEXT,
 proposed_timezone TEXT, estimated_minutes INTEGER, priority TEXT NOT NULL,
 goal_id TEXT REFERENCES planner_goals(id), fingerprint TEXT NOT NULL, status TEXT NOT NULL,
 accepted_work_item_id TEXT REFERENCES planner_work_items(id),
 accepted_schedule_id TEXT REFERENCES schedule_events(id), revision INTEGER NOT NULL,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(source_run_id,fingerprint)
);
CREATE TABLE IF NOT EXISTS planner_work_items (
 id TEXT PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL,
 goal_id TEXT REFERENCES planner_goals(id), milestone_id TEXT REFERENCES planner_milestones(id),
 due_at TEXT, priority TEXT NOT NULL, estimated_minutes INTEGER, status TEXT NOT NULL,
 revision INTEGER NOT NULL, origin_suggestion_id TEXT UNIQUE REFERENCES planner_suggestions(id),
 origin_thread_id TEXT REFERENCES threads(id), origin_run_id TEXT REFERENCES runs(id),
 linked_event_id TEXT REFERENCES always_on_tasks(id), completed_at TEXT,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS planner_goal_logs (
 id TEXT PRIMARY KEY, goal_id TEXT NOT NULL REFERENCES planner_goals(id), kind TEXT NOT NULL,
 occurred_at TEXT NOT NULL, local_date TEXT NOT NULL, timezone_at_record TEXT NOT NULL,
 activity_count INTEGER, duration_minutes INTEGER, metric_value REAL, unit TEXT, notes TEXT NOT NULL,
 status TEXT NOT NULL, revision INTEGER NOT NULL, source TEXT NOT NULL,
 source_work_item_id TEXT UNIQUE REFERENCES planner_work_items(id),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS planner_schedule_links (
 schedule_id TEXT PRIMARY KEY REFERENCES schedule_events(id),
 work_item_id TEXT REFERENCES planner_work_items(id), goal_id TEXT REFERENCES planner_goals(id),
 flexibility TEXT NOT NULL, revision INTEGER NOT NULL, created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS planner_plan_drafts (
 id TEXT PRIMARY KEY, scope_from TEXT NOT NULL, scope_to TEXT NOT NULL, timezone TEXT NOT NULL,
 source_thread_id TEXT REFERENCES threads(id), source_run_id TEXT REFERENCES runs(id),
 snapshot_digest TEXT NOT NULL, operations_json TEXT NOT NULL, window_json TEXT NOT NULL,
 reason TEXT NOT NULL, status TEXT NOT NULL, revision INTEGER NOT NULL, expires_at TEXT NOT NULL,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, receipt_json TEXT
);
CREATE TABLE IF NOT EXISTS planner_mutations (
 actor TEXT NOT NULL, key TEXT NOT NULL, fingerprint TEXT NOT NULL, receipt_json TEXT NOT NULL,
 created_at TEXT NOT NULL, UNIQUE(actor,key)
);
CREATE TABLE IF NOT EXISTS planner_discovery_jobs (
 run_id TEXT PRIMARY KEY REFERENCES runs(id), status TEXT NOT NULL, attempts INTEGER NOT NULL,
 lease_until TEXT, created_at TEXT NOT NULL, finished_at TEXT, error_code TEXT
);
CREATE TABLE IF NOT EXISTS planner_preferences (
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), enabled INTEGER NOT NULL,
 revision INTEGER NOT NULL, enabled_at TEXT
);
CREATE INDEX IF NOT EXISTS planner_goal_logs_time ON planner_goal_logs(goal_id,status,occurred_at,id);
CREATE INDEX IF NOT EXISTS planner_work_goal ON planner_work_items(goal_id,status,due_at);
CREATE INDEX IF NOT EXISTS planner_milestones_goal ON planner_milestones(goal_id,status);
CREATE INDEX IF NOT EXISTS planner_suggestion_status ON planner_suggestions(status,created_at);
CREATE INDEX IF NOT EXISTS planner_job_status ON planner_discovery_jobs(status,created_at);
"""

TABLES = {
    "goals": "planner_goals",
    "milestones": "planner_milestones",
    "logs": "planner_goal_logs",
    "work-items": "planner_work_items",
    "suggestions": "planner_suggestions",
    "plans": "planner_plan_drafts",
    "schedule-links": "planner_schedule_links",
}


async def rows(conn, sql, params=()):
    return [dict(row) for row in await conn.execute_fetchall(sql, params)]


async def find(conn, table, key, *, required=True, column="id"):
    records = await rows(conn, f"SELECT * FROM {table} WHERE {column}=?", (key,))
    if records:
        return records[0]
    if required:
        raise PersonalError("PLANNER_NOT_FOUND", "未找到对应记录。", 404)
    return None


def check_revision(record, expected):
    if record["revision"] != expected:
        raise PersonalError("PLANNER_REVISION_CONFLICT", "记录已更新，请刷新后重新确认。", 409)


async def insert(conn, table, record):
    columns = ",".join(record)
    params = ",".join("?" for _ in record)
    await conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({params})", tuple(record.values()))
    return record


async def create(conn, table, values, stamp, *, key=None):
    return await insert(
        conn,
        table,
        {
            **(key or {"id": str(uuid4())}),
            **values,
            "revision": 1,
            "created_at": stamp,
            "updated_at": stamp,
        },
    )


async def update(conn, table, record, changes, stamp, *, column="id"):
    """调用方在相同事务校验 expected_revision，SQL 再保护原版本。"""
    data = {**changes, "revision": record["revision"] + 1, "updated_at": stamp}
    assignments = ",".join(f"{key}=?" for key in data)
    cursor = await conn.execute(
        f"UPDATE {table} SET {assignments} WHERE {column}=? AND revision=?",
        (*data.values(), record[column], record["revision"]),
    )
    if cursor.rowcount != 1:
        raise PersonalError("PLANNER_REVISION_CONFLICT", "记录已更新。", 409)
    return {**record, **data}


async def authorize(conn, identity, *, write=False):
    await active_run(conn, identity)
    if write and identity:
        run = await find(conn, "runs", identity[0])
        if run["origin"] != "USER":
            raise PersonalError("PLANNER_READ_ONLY", "自动运行仅可读取个人上下文。", 403)


def decode(record):
    return {
        (key.removesuffix("_json") if key.endswith("_json") else key): (
            json.loads(value) if key.endswith("_json") and value is not None else value
        )
        for key, value in record.items()
    }


async def preference(conn):
    return (await find(conn, "planner_preferences", 1, column="singleton", required=False)) or {
        "enabled": 0,
        "revision": 0,
        "enabled_at": None,
    }
