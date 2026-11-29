"""兼容旧知识引用的可空检索评分迁移。"""

SCORE_COLUMNS = (
    "dense_rank",
    "lexical_rank",
    "lexical_score",
    "lexical_method",
    "rrf_score",
    "rerank_score",
    "retrieval_mode",
)

EVIDENCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS knowledge_evidence (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
    thread_id TEXT NOT NULL REFERENCES threads(id),
    document_id TEXT NOT NULL REFERENCES knowledge_documents(id),
    version_id TEXT NOT NULL REFERENCES knowledge_index_versions(id),
    chunk_id TEXT NOT NULL REFERENCES knowledge_chunks(id),
    distance REAL, retrieved_at TEXT NOT NULL,
    dense_rank INTEGER, lexical_rank INTEGER, lexical_score REAL, lexical_method TEXT,
    rrf_score REAL, rerank_score REAL, retrieval_mode TEXT,
    UNIQUE(run_id,chunk_id)
)
"""
EVIDENCE_INDEX = """CREATE INDEX IF NOT EXISTS ix_knowledge_evidence_run
    ON knowledge_evidence(run_id,retrieved_at,id)"""


async def migrate_evidence(conn):
    """在调用方事务中交换旧表，保留原 ID、分数、外键和时间。"""
    columns = await conn.execute_fetchall("PRAGMA table_info(knowledge_evidence)")
    if not any(row["name"] == "distance" and row["notnull"] for row in columns):
        return
    inbound = await conn.execute_fetchall(
        """SELECT 1 FROM sqlite_schema t, pragma_foreign_key_list(t.name) f
           WHERE t.type='table' AND f."table"='knowledge_evidence'"""
    )
    if inbound:
        raise RuntimeError("Unexpected incoming knowledge evidence foreign key")
    await conn.execute(
        EVIDENCE_SCHEMA.replace("knowledge_evidence (", "knowledge_evidence_new (", 1)
    )
    old_columns = "id,run_id,thread_id,document_id,version_id,chunk_id,distance,retrieved_at"
    await conn.execute(f"""INSERT INTO knowledge_evidence_new({old_columns})
        SELECT {old_columns} FROM knowledge_evidence""")
    if await conn.execute_fetchall("PRAGMA foreign_key_check(knowledge_evidence_new)"):
        raise RuntimeError("Knowledge evidence migration foreign key mismatch")
    await conn.execute("DROP TABLE knowledge_evidence")
    await conn.execute("ALTER TABLE knowledge_evidence_new RENAME TO knowledge_evidence")
    await conn.execute(EVIDENCE_INDEX)


LIBRARY_SCHEMA = """
CREATE TABLE IF NOT EXISTS knowledge_bases(
    id TEXT PRIMARY KEY, name TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 1 AND 100),
    description TEXT, created_at TEXT NOT NULL, archived_at TEXT
);
CREATE TABLE IF NOT EXISTS knowledge_base_documents(
    base_id TEXT NOT NULL REFERENCES knowledge_bases(id),
    document_id TEXT NOT NULL REFERENCES knowledge_documents(id),
    added_at TEXT NOT NULL, PRIMARY KEY(base_id,document_id)
);
CREATE INDEX IF NOT EXISTS ix_knowledge_base_documents_source ON knowledge_base_documents(document_id);
CREATE TABLE IF NOT EXISTS thread_knowledge_bases(
    thread_id TEXT NOT NULL REFERENCES threads(id), base_id TEXT NOT NULL REFERENCES knowledge_bases(id),
    attached_at TEXT NOT NULL, PRIMARY KEY(thread_id,base_id)
);
"""


async def migrate_library_evidence(conn):
    """旧引用沿用自己的源 Thread，不生成虚构库来源。"""
    columns = {
        row["name"] for row in await conn.execute_fetchall("PRAGMA table_info(knowledge_evidence)")
    }
    if "source_thread_id" not in columns:
        await conn.execute(
            "ALTER TABLE knowledge_evidence ADD COLUMN source_thread_id TEXT REFERENCES threads(id)"
        )
        await conn.execute("""UPDATE knowledge_evidence SET source_thread_id=(
            SELECT thread_id FROM knowledge_documents WHERE id=knowledge_evidence.document_id
        )""")
        await conn.execute(
            "ALTER TABLE knowledge_evidence ADD COLUMN base_id TEXT REFERENCES knowledge_bases(id)"
        )
        await conn.execute("ALTER TABLE knowledge_evidence ADD COLUMN base_name TEXT")
        if await conn.execute_fetchall(
            "PRAGMA foreign_key_check(knowledge_evidence)"
        ) or await conn.execute_fetchall(
            "SELECT 1 FROM knowledge_evidence WHERE source_thread_id IS NULL LIMIT 1"
        ):
            raise RuntimeError("Knowledge evidence source migration failed")
