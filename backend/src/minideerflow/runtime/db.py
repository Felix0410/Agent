"""业务 SQLite 的单连接与事务边界，不涉及 Graph 内部表。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

from minideerflow.knowledge.schema import (
    EVIDENCE_INDEX,
    EVIDENCE_SCHEMA,
    LIBRARY_SCHEMA,
    migrate_evidence,
    migrate_library_evidence,
)
from minideerflow.memory.schema import LEARNING_SCHEMA, LESSON_SCHEMA, MEMORY_SCHEMA
from minideerflow.personal.schema import HISTORY_SCHEMA, SCHEDULE_SCHEMA
from minideerflow.planner.repository import SCHEMA as PLANNER_SCHEMA

SCHEMA = """
CREATE TABLE IF NOT EXISTS threads (
    id TEXT PRIMARY KEY NOT NULL,
    title TEXT NOT NULL DEFAULT '新会话' CHECK(length(trim(title)) BETWEEN 1 AND 100),
    needs_recovery INTEGER NOT NULL DEFAULT 0 CHECK(needs_recovery IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY NOT NULL,
    thread_id TEXT NOT NULL REFERENCES threads(id),
    input_message TEXT NOT NULL CHECK(length(trim(input_message)) BETWEEN 1 AND 2000),
    status TEXT NOT NULL CHECK(status IN ('CREATED','RUNNING','SUCCEEDED','FAILED','CANCELLED')),
    answer TEXT,
    tool_trace_json TEXT NOT NULL DEFAULT '[]',
    error_code TEXT,
    partial_answer TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_runs_thread_history ON runs(thread_id, created_at, id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_runs_one_active_per_thread
    ON runs(thread_id) WHERE status IN ('CREATED', 'RUNNING');
CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY NOT NULL,
    thread_id TEXT NOT NULL REFERENCES threads(id),
    run_id TEXT REFERENCES runs(id),
    display_name TEXT NOT NULL CHECK(length(display_name) BETWEEN 1 AND 120),
    storage_key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK(kind IN ('UPLOAD','ARTIFACT')),
    mime TEXT NOT NULL,
    size_bytes INTEGER NOT NULL CHECK(size_bytes >= 0),
    sha256 TEXT NOT NULL CHECK(length(sha256)=64),
    created_at TEXT NOT NULL,
    CHECK((kind='UPLOAD' AND run_id IS NULL) OR (kind='ARTIFACT' AND run_id IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS ix_files_thread ON files(thread_id,created_at,id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_artifact_display_name
    ON files(thread_id,display_name) WHERE kind='ARTIFACT';
CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY NOT NULL,
    file_id TEXT UNIQUE NOT NULL REFERENCES files(id),
    thread_id TEXT NOT NULL REFERENCES threads(id),
    run_id TEXT NOT NULL REFERENCES runs(id),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_artifacts_thread ON artifacts(thread_id,created_at,id);

CREATE TABLE IF NOT EXISTS run_todos (
    run_id TEXT NOT NULL REFERENCES runs(id), todo_id TEXT NOT NULL,
    title TEXT NOT NULL CHECK(length(title) BETWEEN 1 AND 120),
    status TEXT NOT NULL CHECK(status IN ('pending','in_progress','completed')),
    position INTEGER NOT NULL CHECK(position BETWEEN 0 AND 7), updated_at TEXT NOT NULL,
    PRIMARY KEY(run_id,todo_id), UNIQUE(run_id,position)
);
CREATE TABLE IF NOT EXISTS subtasks (
    id TEXT PRIMARY KEY NOT NULL, run_id TEXT NOT NULL REFERENCES runs(id),
    thread_id TEXT NOT NULL REFERENCES threads(id),
    agent_type TEXT NOT NULL CHECK(agent_type IN ('general','research')),
    description TEXT NOT NULL CHECK(length(description) BETWEEN 1 AND 1000),
    todo_id TEXT, status TEXT NOT NULL CHECK(status IN ('PENDING','RUNNING','COMPLETED','FAILED','CANCELLED','TIMED_OUT')),
    result_summary TEXT, error_code TEXT, source_file_ids_json TEXT NOT NULL DEFAULT '[]',
    truncated INTEGER NOT NULL DEFAULT 0 CHECK(truncated IN (0,1)),
    created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_subtasks_run ON subtasks(run_id,created_at,id);
CREATE TABLE IF NOT EXISTS run_usage (
    run_id TEXT PRIMARY KEY REFERENCES runs(id), model_calls INTEGER NOT NULL DEFAULT 0,
    tool_calls INTEGER NOT NULL DEFAULT 0, provider_input_tokens INTEGER, provider_output_tokens INTEGER,
    usage_unknown_calls INTEGER NOT NULL DEFAULT 0, estimated_input_tokens INTEGER NOT NULL DEFAULT 0,
    elapsed_ms INTEGER NOT NULL DEFAULT 0, compaction_count INTEGER NOT NULL DEFAULT 0,
    output_externalized_count INTEGER NOT NULL DEFAULT 0, budget_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS usage_calls (
    invocation_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
    kind TEXT NOT NULL CHECK(kind IN ('model','tool')), source TEXT NOT NULL,
    usage_source TEXT NOT NULL DEFAULT 'unknown',
    estimated_input_tokens INTEGER NOT NULL DEFAULT 0, provider_input_tokens INTEGER,
    provider_output_tokens INTEGER, elapsed_ms INTEGER NOT NULL DEFAULT 0,status TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_usage_run ON usage_calls(run_id,invocation_id);
CREATE TABLE IF NOT EXISTS research_requests (
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
 kind TEXT NOT NULL CHECK(kind IN ('SEARCH','EXTRACT')), query TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('PENDING','SUCCEEDED','FAILED','UNKNOWN')),
 error_code TEXT, created_at TEXT NOT NULL, finished_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_research_requests ON research_requests(run_id,kind);
CREATE TABLE IF NOT EXISTS research_evidence (
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
 thread_id TEXT NOT NULL REFERENCES threads(id), canonical_url TEXT NOT NULL,
 title TEXT NOT NULL CHECK(length(title)<=200), snippet TEXT NOT NULL CHECK(length(snippet)<=500),
 extract_text TEXT CHECK(length(CAST(extract_text AS BLOB))<=20480),
 status TEXT NOT NULL CHECK(status IN ('SNIPPET_ONLY','EXTRACTED','EXTRACTION_FAILED')),
 searched_at TEXT NOT NULL, extracted_at TEXT, content_sha256 TEXT,
 UNIQUE(run_id,canonical_url)
);
CREATE INDEX IF NOT EXISTS ix_research_evidence ON research_evidence(run_id,searched_at,id);
CREATE TABLE IF NOT EXISTS research_reports (
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL UNIQUE REFERENCES runs(id),
 thread_id TEXT NOT NULL REFERENCES threads(id), artifact_id TEXT NOT NULL REFERENCES artifacts(id),
 title TEXT NOT NULL, limitations_json TEXT NOT NULL, evidence_ids_json TEXT NOT NULL,
 created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS knowledge_documents (
    id TEXT PRIMARY KEY, thread_id TEXT NOT NULL REFERENCES threads(id),
    file_id TEXT NOT NULL UNIQUE REFERENCES files(id),
    content_sha256 TEXT NOT NULL, active_version_id TEXT REFERENCES knowledge_index_versions(id),
    latest_version_id TEXT REFERENCES knowledge_index_versions(id)
);
CREATE INDEX IF NOT EXISTS ix_knowledge_documents_thread ON knowledge_documents(thread_id);
CREATE TABLE IF NOT EXISTS knowledge_index_versions (
    id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES knowledge_documents(id),
    parser_version TEXT, chunker_version TEXT NOT NULL, embedding_profile TEXT,
    status TEXT NOT NULL CHECK(status IN ('PARSING','PARSED','EMBEDDING','READY','FAILED')),
    error_code TEXT, chunk_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL, finished_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_knowledge_versions_document ON knowledge_index_versions(document_id);
CREATE TABLE IF NOT EXISTS knowledge_chunks (
    id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES knowledge_documents(id),
    version_id TEXT NOT NULL REFERENCES knowledge_index_versions(id),
    ordinal INTEGER NOT NULL, source_text TEXT NOT NULL, section TEXT, page_numbers TEXT,
    source_ref TEXT NOT NULL, source_offsets TEXT NOT NULL, line_range TEXT,
    UNIQUE(version_id, ordinal)
);


"""


class RuntimeDatabase:
    """用进程内锁串行化共享连接，关键写操作再由 SQLite 事务保护。"""

    def __init__(self, connection: aiosqlite.Connection) -> None:
        self.connection = connection
        self._lock = asyncio.Lock()
        self._closed = False

    @classmethod
    async def open(cls, path: Path) -> "RuntimeDatabase":
        """创建父目录并开启业务库；打开失败时不遗留工作线程。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = await aiosqlite.connect(path, isolation_level=None)
        try:
            connection.row_factory = aiosqlite.Row
            for pragma in (
                "PRAGMA foreign_keys=ON",
                "PRAGMA journal_mode=WAL",
                "PRAGMA busy_timeout=5000",
            ):
                async with connection.execute(pragma):
                    pass
            return cls(connection)
        except BaseException:
            await connection.close()
            raise

    async def init_schema(self) -> None:
        """仅初始化本项目业务表，不修改 Saver 的数据库结构。"""
        from minideerflow.always_on.repository import SCHEMA as ALWAYS_ON_SCHEMA
        from minideerflow.runtime.approval_repository import APPROVAL_SCHEMA

        async with self._lock:
            try:
                await self.connection.executescript(
                    "BEGIN IMMEDIATE;\n"
                    + SCHEMA
                    + EVIDENCE_SCHEMA
                    + ";\n"
                    + EVIDENCE_INDEX
                    + ";\n"
                    + LIBRARY_SCHEMA
                    + MEMORY_SCHEMA
                    + LEARNING_SCHEMA
                    + LESSON_SCHEMA
                    + APPROVAL_SCHEMA
                    + SCHEDULE_SCHEMA
                    + PLANNER_SCHEMA
                    + HISTORY_SCHEMA
                    + ALWAYS_ON_SCHEMA
                    + "\nCOMMIT;"
                )
                await self.connection.execute("BEGIN IMMEDIATE")
                # 旧库CREATE IF NOT EXISTS不会增列，必须实际检查后幂等迁移。
                async with self.connection.execute("PRAGMA table_info(runs)") as cursor:
                    columns = {row["name"] for row in await cursor.fetchall()}
                if "cancel_requested_at" not in columns:
                    await self.connection.execute(
                        "ALTER TABLE runs ADD COLUMN cancel_requested_at TEXT"
                    )
                if "partial_answer" not in columns:
                    await self.connection.execute("ALTER TABLE runs ADD COLUMN partial_answer TEXT")
                async with self.connection.execute(
                    "PRAGMA table_info(run_approval_actions)"
                ) as cursor:
                    action_columns = {row["name"] for row in await cursor.fetchall()}
                if "receipt_json" not in action_columns:
                    await self.connection.execute(
                        "ALTER TABLE run_approval_actions ADD COLUMN receipt_json TEXT"
                    )
                if "origin" not in columns:
                    await self.connection.execute(
                        "ALTER TABLE runs ADD COLUMN origin TEXT NOT NULL DEFAULT 'USER' CHECK(origin IN ('USER','ALWAYS_ON'))"
                    )
                # P06分项提交产生的旧usage表也可原地补齐统计来源。
                async with self.connection.execute("PRAGMA table_info(usage_calls)") as cursor:
                    usage_columns = {row["name"] for row in await cursor.fetchall()}
                if "usage_source" not in usage_columns:
                    await self.connection.execute(
                        "ALTER TABLE usage_calls ADD COLUMN usage_source TEXT NOT NULL DEFAULT 'unknown'"
                    )
                # v2只补nullable列，旧字节累计保持原值，不能反算成历史Token预估。
                for table in ("run_usage", "usage_calls"):
                    async with self.connection.execute(f"PRAGMA table_info({table})") as cursor:
                        columns = {row["name"] for row in await cursor.fetchall()}
                    additions = {
                        "estimated_input_tokens_v2": "INTEGER",
                        "estimator_version": "TEXT",
                    }
                    if table == "run_usage":
                        additions["estimated_v2_calls"] = "INTEGER NOT NULL DEFAULT 0"
                    for name, declaration in additions.items():
                        if name not in columns:
                            await self.connection.execute(
                                f"ALTER TABLE {table} ADD COLUMN {name} {declaration}"
                            )
                await migrate_evidence(self.connection)
                await migrate_library_evidence(self.connection)
                await self.connection.commit()
            except BaseException:
                await self.connection.rollback()
                raise

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """将检查和写入放在同一事务，异常或取消时显式回滚。"""
        async with self._lock:
            try:
                # 1. BEGIN 已提交给 aiosqlite 线程后也可能被取消；此时仍须排队回滚。
                await self.connection.execute("BEGIN IMMEDIATE")
                yield self.connection
                # 2. 只有所有检查和 SQL 都成功才提交。
                await self.connection.commit()
            except BaseException:
                # 3. 包括协程取消，均不留下半个事务。
                await self.connection.rollback()
                raise

    async def close(self) -> None:
        """在生命周期退出时释放连接；允许异常清理重复调用。"""
        async with self._lock:
            if not self._closed:
                await self.connection.close()
                self._closed = True
