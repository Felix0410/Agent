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
