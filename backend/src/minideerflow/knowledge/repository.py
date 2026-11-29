"""索引版本和原文切片复用业务 SQLite 事务。"""

import json
from uuid import uuid4

from minideerflow.knowledge.chunker import CHUNKER_VERSION
from minideerflow.knowledge.models import ChunkRecord, DocumentRecord, IndexVersion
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
        self, version_id: str, parser_version: str, chunks: list[ChunkRecord]
    ) -> None:
        """原文和 PARSED 状态一起提交。"""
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
                   SET status='PARSED', parser_version=?, chunk_count=?, finished_at=?
                   WHERE id=? AND status='PARSING'""",
                (parser_version, len(chunks), utc_now_iso(), version_id),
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
                          d.active_version_id,f.display_name
                   FROM knowledge_documents d JOIN files f ON f.id=d.file_id AND f.thread_id=d.thread_id
                   JOIN knowledge_index_versions v ON v.id=d.latest_version_id AND v.document_id=d.id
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
                latest=IndexVersion.model_validate(dict(row)),
            )
            for row in rows
        ]
