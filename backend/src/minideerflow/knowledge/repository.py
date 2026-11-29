"""索引版本和原文切片复用业务 SQLite 事务。"""

import json
import sqlite3
from uuid import uuid4

from minideerflow.knowledge.chunker import CHUNKER_VERSION
from minideerflow.knowledge.library_repository import scoped_documents
from minideerflow.knowledge.models import (
    ChunkRecord,
    DocumentRecord,
    IndexVersion,
    KnowledgeError,
    KnowledgeEvidence,
    KnowledgeHit,
    RetrievalCandidate,
    ScopedDocument,
)
from minideerflow.knowledge.schema import SCORE_COLUMNS
from minideerflow.runtime.db import RuntimeDatabase
from minideerflow.runtime.models import utc_now_iso
from minideerflow.workspace.models import FileRecord


class KnowledgeRepository:
    def __init__(self, database: RuntimeDatabase) -> None:
        self.database = database
        self.lexical = None

    async def start_version(self, record: FileRecord) -> tuple[str, str]:
        """登记解析尝试，不提前发布新版本。"""
        version_id = str(uuid4())
        async with self.database.transaction() as conn:
            # 文件标识不可变，同一上传件的重建共用 document_id。
            async with conn.execute(
                """INSERT INTO knowledge_documents(id,thread_id,file_id,content_sha256)
                   VALUES(?,?,?,?) ON CONFLICT(file_id) DO UPDATE SET file_id=excluded.file_id
                   RETURNING id""",
                (str(uuid4()), record.thread_id, record.id, record.sha256),
            ) as cursor:
                document_id = (await cursor.fetchone())["id"]
            await conn.execute(
                """INSERT INTO knowledge_index_versions
                   (id,document_id,chunker_version,status,created_at) VALUES(?,?,?,'PARSING',?)""",
                (version_id, document_id, CHUNKER_VERSION, utc_now_iso()),
            )
            await conn.execute(
                "UPDATE knowledge_documents SET latest_version_id=? WHERE id=?",
                (version_id, document_id),
            )
        return document_id, version_id

    async def save_parsed(
        self,
        version_id: str,
        parser_version: str,
        chunks: list[ChunkRecord],
        *,
        embed: bool = False,
    ) -> None:
        """原文和下一阶段状态一起提交，重启可识别未完成的向量化。"""
        async with self.database.transaction() as conn:
            await conn.executemany(
                """INSERT INTO knowledge_chunks
                   (id,document_id,version_id,ordinal,source_text,section,page_numbers,source_ref,
                    source_offsets,line_range) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                [
                    (
                        chunk.id,
                        chunk.document_id,
                        chunk.version_id,
                        chunk.ordinal,
                        chunk.source_text,
                        chunk.section,
                        json.dumps(chunk.page_numbers),
                        chunk.source_ref,
                        json.dumps(chunk.source_offsets),
                        json.dumps(chunk.line_range),
                    )
                    for chunk in chunks
                ],
            )
            await conn.execute(
                """UPDATE knowledge_index_versions
                   SET status=?, parser_version=?, chunk_count=?, finished_at=?
                   WHERE id=? AND status='PARSING'""",
                (
                    "EMBEDDING" if embed else "PARSED",
                    parser_version,
                    len(chunks),
                    None if embed else utc_now_iso(),
                    version_id,
                ),
            )

    async def fail(self, version_id: str, error_code: str) -> None:
        """清理未发布切片，保留可追踪的失败版本。"""
        async with self.database.transaction() as conn:
            cursor = await conn.execute(
                """UPDATE knowledge_index_versions SET status='FAILED',error_code=?,
                   chunk_count=0,finished_at=? WHERE id=? AND status IN ('PARSING','PARSED','EMBEDDING')""",
                (error_code, utc_now_iso(), version_id),
            )
            if cursor.rowcount:
                await conn.execute("DELETE FROM knowledge_chunks WHERE version_id=?", (version_id,))

    async def reconcile_orphans(self) -> None:
        """仅关闭未完成的 staging，重启不重新解析或发起外部请求。"""
        async with self.database.transaction() as conn:
            await conn.execute(
                """DELETE FROM knowledge_chunks WHERE version_id IN
                   (SELECT id FROM knowledge_index_versions WHERE status IN ('PARSING','EMBEDDING'))"""
            )
            await conn.execute(
                """UPDATE knowledge_index_versions SET status='FAILED',error_code='INTERRUPTED',
                   chunk_count=0,finished_at=? WHERE status IN ('PARSING','EMBEDDING')""",
                (utc_now_iso(),),
            )

    async def list_documents(self, thread_id: str) -> list[DocumentRecord]:
        """列出当前 Thread 的最近尝试及其已发布版本指针。"""
        async with (
            self.database.transaction() as conn,
            conn.execute(
                """SELECT v.*, d.id AS doc_id,d.thread_id,d.file_id,d.content_sha256,
                          d.active_version_id,f.display_name,
                          json_object('id',a.id,'status',a.status,'parser_version',a.parser_version,
                            'chunker_version',a.chunker_version,'embedding_profile',a.embedding_profile,
                            'error_code',a.error_code,'chunk_count',a.chunk_count,'created_at',a.created_at,
                            'finished_at',a.finished_at) AS active_json
                   FROM knowledge_documents d JOIN files f ON f.id=d.file_id AND f.thread_id=d.thread_id
                   JOIN knowledge_index_versions v ON v.id=d.latest_version_id AND v.document_id=d.id
                   LEFT JOIN knowledge_index_versions a
                     ON a.id=d.active_version_id AND a.document_id=d.id AND a.status='READY'
                   WHERE d.thread_id=? ORDER BY f.created_at,f.id""",
                (thread_id,),
            ) as cursor,
        ):
            rows = await cursor.fetchall()
        return [
            DocumentRecord(
                id=row["doc_id"],
                thread_id=row["thread_id"],
                file_id=row["file_id"],
                filename=row["display_name"],
                content_sha256=row["content_sha256"],
                active_version_id=row["active_version_id"],
                active=IndexVersion.model_validate_json(row["active_json"])
                if row["active_version_id"]
                else None,
                latest=IndexVersion.model_validate(dict(row)),
            )
            for row in rows
        ]

    async def set_profile(self, version_id: str, profile: str) -> None:
        """先记下 staging 所属 collection，便于中断后精确清理。"""
        async with self.database.transaction() as conn:
            await conn.execute(
                """UPDATE knowledge_index_versions SET embedding_profile=?
                   WHERE id=? AND status='EMBEDDING'""",
                (profile, version_id),
            )

    async def staged_chunk_ids(self, document_id: str, version_id: str) -> set[str]:
        """核验本次待发布版本实际落在业务库中的切片标识。"""
        async with (
            self.database.transaction() as conn,
            conn.execute(
                """SELECT c.id FROM knowledge_chunks c JOIN knowledge_index_versions v
                     ON v.id=c.version_id AND v.document_id=c.document_id
                   WHERE c.document_id=? AND c.version_id=? AND v.status='EMBEDDING'""",
                (document_id, version_id),
            ) as cursor,
        ):
            return {row["id"] for row in await cursor.fetchall()}

    async def publish(self, document_id: str, version_id: str) -> None:
        """新版本已在 Chroma 核验，原子切换唯一可见版本。"""
        async with self.database.transaction() as conn:
            old = await conn.execute_fetchall(
                "SELECT active_version_id FROM knowledge_documents WHERE id=?", (document_id,)
            )
            cursor = await conn.execute(
                """UPDATE knowledge_index_versions SET status='READY',finished_at=?
                   WHERE id=? AND document_id=? AND status='EMBEDDING'
                   AND embedding_profile IS NOT NULL AND chunk_count>0""",
                (utc_now_iso(), version_id, document_id),
            )
            if cursor.rowcount != 1:
                raise KnowledgeError("INDEX_INCOMPLETE", "Index cannot be published", 409)
            cursor = await conn.execute(
                """UPDATE knowledge_documents SET active_version_id=?
                   WHERE id=? AND latest_version_id=?""",
                (version_id, document_id, version_id),
            )
            if cursor.rowcount != 1:
                raise KnowledgeError("INDEX_INCOMPLETE", "Index cannot be published", 409)
            if self.lexical:
                await self.lexical.populate(
                    conn, version_id, old[0]["active_version_id"] if old else None
                )

    async def unpublish(self, thread_id: str, document_id: str) -> None:
        """移除发布指针，保留文档和历史切片。"""
        async with self.database.transaction() as conn:
            old = await conn.execute_fetchall(
                "SELECT active_version_id FROM knowledge_documents WHERE thread_id=? AND id=?",
                (thread_id, document_id),
            )
            cursor = await conn.execute(
                """UPDATE knowledge_documents SET active_version_id=NULL
                   WHERE thread_id=? AND id=?""",
                (thread_id, document_id),
            )
            if cursor.rowcount != 1:
                raise KnowledgeError("DOCUMENT_NOT_FOUND", "Document not found", 404)
            if self.lexical and old:
                try:
                    await self.lexical.remove(conn, old[0]["active_version_id"])
                except sqlite3.Error:
                    # 可见性由 active 指针决定，派生项故障可重建。
                    self.lexical.state = "dirty"

    async def obsolete_vectors(self, thread_id: str, document_id: str) -> list[tuple[str, str]]:
        """列出该文档可清理的旧索引和未完成向量。"""
        async with (
            self.database.transaction() as conn,
            conn.execute(
                """SELECT v.id,v.embedding_profile FROM knowledge_index_versions v
                   JOIN knowledge_documents d ON d.id=v.document_id
                   WHERE d.thread_id=? AND d.id=? AND v.embedding_profile IS NOT NULL
                     AND v.status IN ('READY','FAILED') AND v.id IS NOT d.active_version_id""",
                (thread_id, document_id),
            ) as cursor,
        ):
            return [(row["id"], row["embedding_profile"]) for row in await cursor.fetchall()]

    async def resolve_hits(
        self, thread_id: str, initial: dict[str, ScopedDocument], hits: list[RetrievalCandidate]
    ) -> list[KnowledgeHit]:
        """核对原始授权 pair，只返回仍可见的真实 SQL 切片。"""
        if not hits:
            return []
        async with self.database.transaction() as conn:
            rows = await conn.execute_fetchall(
                """SELECT c.*,d.thread_id,f.display_name
                FROM knowledge_chunks c JOIN knowledge_documents d ON d.id=c.document_id
                JOIN knowledge_index_versions v ON v.id=c.version_id AND v.document_id=d.id
                JOIN files f ON f.id=d.file_id AND f.thread_id=d.thread_id
                WHERE v.status='READY' AND c.id IN (SELECT value FROM json_each(?))""",
                (json.dumps([h.chunk_id for h in hits]),),
            )
            by_id = {row["id"]: dict(row) for row in rows}
            now = {row.active_version_id: row for row in await scoped_documents(conn, thread_id)}
            result = []
            for hit in hits:
                row = by_id.get(hit.chunk_id)
                scope = initial.get(row["version_id"]) if row else None
                if not scope or (scope.document_id, scope.source_thread_id) != (
                    row["document_id"],
                    row["thread_id"],
                ):
                    raise KnowledgeError(
                        "INDEX_INCONSISTENT", "Index references an invalid chunk", 503
                    )
                visible = now.get(row["version_id"])
                if not visible:
                    continue
                for key in ("page_numbers", "source_offsets", "line_range"):
                    row[key] = json.loads(row[key])
                result.append(
                    KnowledgeHit(
                        chunk=ChunkRecord.model_validate(row),
                        filename=row["display_name"],
                        source_thread_id=visible.source_thread_id,
                        base_id=visible.base_id,
                        base_name=visible.base_name,
                        **hit.model_dump(exclude={"chunk_id"}),
                    )
                )
            return result

    async def record_hits(
        self, run_id: str, thread_id: str, hits: list[KnowledgeHit]
    ) -> list[KnowledgeHit]:
        """只登记活动且未取消的 Run 中属于当前发布版本的实际查询结果。"""
        async with self.database.transaction() as conn:
            async with conn.execute(
                """SELECT 1 FROM runs WHERE id=? AND thread_id=? AND status='RUNNING'
                   AND cancel_requested_at IS NULL""",
                (run_id, thread_id),
            ) as cursor:
                if await cursor.fetchone() is None:
                    raise KnowledgeError("INVALID_KNOWLEDGE_RUN", "Run is not active", 409)
            visible = {
                doc.active_version_id: doc for doc in await scoped_documents(conn, thread_id)
            }
            result = []
            for hit in hits:
                source = visible.get(hit.chunk.version_id)
                if (
                    not source
                    or source.document_id != hit.chunk.document_id
                    or source.source_thread_id != hit.source_thread_id
                ):
                    continue
                # FOREIGN KEY 保留历史；写入时再验证当前版本、切片和 Thread 的关系。
                async with conn.execute(
                    """INSERT INTO knowledge_evidence
                         (id,run_id,thread_id,document_id,version_id,chunk_id,distance,retrieved_at,
                          dense_rank,lexical_rank,lexical_score,lexical_method,rrf_score,rerank_score,retrieval_mode,
                          source_thread_id,base_id,base_name)
                       SELECT ?,?,?,d.id,c.version_id,c.id,?,?,?,?,?,?,?,?,?,d.thread_id,?,?
                       FROM knowledge_chunks c JOIN knowledge_documents d
                         ON d.id=c.document_id AND d.active_version_id=c.version_id
                       JOIN knowledge_index_versions v
                         ON v.id=c.version_id AND v.document_id=d.id AND v.status='READY'
                       WHERE d.thread_id=? AND c.id=? AND d.id=? AND v.id=?
                       ON CONFLICT(run_id,chunk_id) DO UPDATE SET id=knowledge_evidence.id
                       RETURNING id""",
                    (
                        str(uuid4()),
                        run_id,
                        thread_id,
                        hit.distance,
                        utc_now_iso(),
                        *(getattr(hit, key) for key in SCORE_COLUMNS),
                        source.base_id,
                        source.base_name,
                        source.source_thread_id,
                        hit.chunk.id,
                        hit.chunk.document_id,
                        hit.chunk.version_id,
                    ),
                ) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    raise KnowledgeError(
                        "INDEX_INCONSISTENT", "Index references an invalid chunk", 503
                    )
                result.append(
                    hit.model_copy(
                        update={
                            "evidence_id": row["id"],
                            "base_id": source.base_id,
                            "base_name": source.base_name,
                        }
                    )
                )
            return result

    async def list_evidence(
        self, run_id: str, thread_id: str, evidence_ids=None
    ) -> list[KnowledgeEvidence]:
        """历史证据按不可变切片查询，独立于当前 Chroma/索引状态。"""
        ids = json.dumps(evidence_ids) if evidence_ids is not None else None
        async with (
            self.database.transaction() as conn,
            conn.execute(
                """SELECT c.*,e.id AS evidence_id,e.run_id,e.thread_id,e.distance,e.retrieved_at,
                          f.display_name,f.id AS file_id,e.source_thread_id,e.base_id,e.base_name,e.dense_rank,e.lexical_rank,e.lexical_score,e.lexical_method,e.rrf_score,e.rerank_score,e.retrieval_mode
                   FROM knowledge_evidence e JOIN runs r ON r.id=e.run_id AND r.thread_id=e.thread_id
                   JOIN knowledge_chunks c ON c.id=e.chunk_id AND c.version_id=e.version_id
                      AND c.document_id=e.document_id
                   JOIN knowledge_documents d ON d.id=e.document_id AND d.thread_id=e.source_thread_id
                   JOIN files f ON f.id=d.file_id AND f.thread_id=d.thread_id
                   WHERE e.run_id=? AND e.thread_id=?
                   AND (? IS NULL OR e.id IN (SELECT value FROM json_each(?)))
                   ORDER BY e.retrieved_at,e.id""",
                (run_id, thread_id, ids, ids),
            ) as cursor,
        ):
            rows = await cursor.fetchall()
        evidence = []
        for row in rows:
            chunk = dict(row)
            for key in ("page_numbers", "source_offsets", "line_range"):
                chunk[key] = json.loads(chunk[key])
            evidence.append(
                KnowledgeEvidence(
                    id=row["evidence_id"],
                    run_id=run_id,
                    thread_id=thread_id,
                    filename=row["display_name"],
                    file_id=row["file_id"],
                    source_thread_id=row["source_thread_id"],
                    base_id=row["base_id"],
                    base_name=row["base_name"],
                    **{key: row[key] for key in ("distance", *SCORE_COLUMNS)},
                    retrieved_at=row["retrieved_at"],
                    chunk=ChunkRecord.model_validate(chunk),
                )
            )
        return evidence

    async def authorize_scope(self, thread_id, document_ids=None):
        """只允许自己的文档或当前关联的未归档库成员。"""
        async with self.database.transaction() as conn:
            records = await scoped_documents(conn, thread_id)
        if document_ids is None:
            return records
        by_id = {item.document_id: item for item in records}
        if not set(document_ids) <= by_id.keys():
            raise KnowledgeError("INVALID_DOCUMENT_SCOPE", "Unknown document in this scope", 422)
        return [by_id[key] for key in dict.fromkeys(document_ids)]
