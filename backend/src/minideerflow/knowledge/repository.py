"""索引版本和原文切片复用业务 SQLite 事务。"""

import json
from collections.abc import Sequence
from uuid import uuid4

from minideerflow.knowledge.chunker import CHUNKER_VERSION
from minideerflow.knowledge.models import (
    ChunkRecord,
    DocumentRecord,
    IndexVersion,
    KnowledgeError,
    KnowledgeHit,
    VectorHit,
)
from minideerflow.runtime.db import RuntimeDatabase
from minideerflow.runtime.models import utc_now_iso
from minideerflow.workspace.models import FileRecord


class KnowledgeRepository:
    def __init__(self, database: RuntimeDatabase) -> None:
        self.database = database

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

    async def unpublish(self, thread_id: str, document_id: str) -> None:
        """移除发布指针，保留文档和历史切片。"""
        async with self.database.transaction() as conn:
            cursor = await conn.execute(
                """UPDATE knowledge_documents SET active_version_id=NULL
                   WHERE thread_id=? AND id=?""",
                (thread_id, document_id),
            )
            if cursor.rowcount != 1:
                raise KnowledgeError("DOCUMENT_NOT_FOUND", "Document not found", 404)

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
        self, thread_id: str, version_ids: Sequence[str], hits: list[VectorHit]
    ) -> list[KnowledgeHit]:
        """从 SQLite 复核唯一可见版本和 chunk 归属，保持实际召回顺序。"""
        if not hits:
            return []
        placeholders = ",".join("?" for _ in hits)
        async with (
            self.database.transaction() as conn,
            conn.execute(
                f"""SELECT c.*,f.display_name FROM knowledge_chunks c
                    JOIN knowledge_documents d ON d.id=c.document_id AND d.active_version_id=c.version_id
                    JOIN knowledge_index_versions v ON v.id=c.version_id AND v.document_id=d.id
                    JOIN files f ON f.id=d.file_id AND f.thread_id=d.thread_id
                    WHERE d.thread_id=? AND v.status='READY' AND c.id IN ({placeholders})""",
                (thread_id, *(h.chunk_id for h in hits)),
            ) as cursor,
        ):
            rows = {row["id"]: dict(row) for row in await cursor.fetchall()}
        result = []
        for hit in hits:
            row = rows.get(hit.chunk_id)
            if row is None or row["version_id"] not in version_ids:
                raise KnowledgeError("INDEX_INCONSISTENT", "Index references an invalid chunk", 503)
            for key in ("page_numbers", "source_offsets", "line_range"):
                row[key] = json.loads(row[key])
            result.append(
                KnowledgeHit(
                    chunk=ChunkRecord.model_validate(row),
                    filename=row["display_name"],
                    distance=hit.distance,
                )
            )
        return result
