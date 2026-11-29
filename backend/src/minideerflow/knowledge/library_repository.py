"""知识库只记录文档与会话的显式授权关系。"""

from uuid import uuid4

from minideerflow.knowledge.models import KnowledgeError, ScopedDocument
from minideerflow.runtime.models import utc_now_iso
from minideerflow.workspace.models import validate_uuid


async def scoped_documents(conn, thread_id):
    """同一快照内去重，当前会话文档优先，外部文档选稳定的授权库。"""
    rows = await conn.execute_fetchall(
        """WITH attached AS (
        SELECT m.document_id,b.id,b.name,ROW_NUMBER() OVER (
            PARTITION BY m.document_id ORDER BY b.created_at,b.id
        ) AS priority
        FROM thread_knowledge_bases t JOIN knowledge_bases b ON b.id=t.base_id AND b.archived_at IS NULL
        JOIN knowledge_base_documents m ON m.base_id=b.id WHERE t.thread_id=?
    )
    SELECT d.id,d.thread_id,f.display_name,v.id AS version_id,v.embedding_profile,
           CASE WHEN d.thread_id<>? THEN a.id END AS base_id,
           CASE WHEN d.thread_id<>? THEN a.name END AS base_name
    FROM knowledge_documents d JOIN files f ON f.id=d.file_id AND f.thread_id=d.thread_id
    LEFT JOIN attached a ON a.document_id=d.id AND a.priority=1
    LEFT JOIN knowledge_index_versions v ON v.id=d.active_version_id AND v.document_id=d.id AND v.status='READY'
    WHERE d.thread_id=? OR a.id IS NOT NULL
    ORDER BY f.created_at,d.id""",
        (thread_id, thread_id, thread_id, thread_id),
    )
    return [
        ScopedDocument(
            row["id"],
            row["thread_id"],
            row["display_name"],
            row["version_id"],
            row["embedding_profile"],
            row["base_id"],
            row["base_name"],
        )
        for row in rows
    ]


class KnowledgeBaseRepository:
    def __init__(self, database):
        self.database = database

    async def _must_exist(self, conn, base_id):
        validate_uuid(base_id)
        rows = await conn.execute_fetchall(
            "SELECT * FROM knowledge_bases WHERE id=? AND archived_at IS NULL", (base_id,)
        )
        if not rows:
            raise KnowledgeError("KNOWLEDGE_BASE_NOT_FOUND", "Active knowledge base not found", 404)
        return dict(rows[0])

    async def list(self):
        async with self.database.transaction() as conn:
            return [
                dict(row)
                for row in await conn.execute_fetchall(
                    "SELECT * FROM knowledge_bases ORDER BY archived_at,created_at,id"
                )
            ]

    async def create(self, data):
        base_id = str(uuid4())
        async with self.database.transaction() as conn:
            await conn.execute(
                "INSERT INTO knowledge_bases(id,name,description,created_at) VALUES(?,?,?,?)",
                (base_id, data.name, data.description, utc_now_iso()),
            )
            return await self._must_exist(conn, base_id)

    async def rename(self, base_id, data):
        async with self.database.transaction() as conn:
            old = await self._must_exist(conn, base_id)
            await conn.execute(
                "UPDATE knowledge_bases SET name=?,description=? WHERE id=?",
                (
                    data.name,
                    data.description
                    if "description" in data.model_fields_set
                    else old["description"],
                    base_id,
                ),
            )
            return await self._must_exist(conn, base_id)

    async def archive(self, base_id):
        """撤回授权并保留文件、成员记录及历史引用快照。"""
        validate_uuid(base_id)
        async with self.database.transaction() as conn:
            result = await conn.execute(
                """UPDATE knowledge_bases SET archived_at=COALESCE(archived_at,?)
                WHERE id=?""",
                (utc_now_iso(), base_id),
            )
            if result.rowcount != 1:
                raise KnowledgeError("KNOWLEDGE_BASE_NOT_FOUND", "Knowledge base not found", 404)
            await conn.execute("DELETE FROM thread_knowledge_bases WHERE base_id=?", (base_id,))

    async def members(self, base_id):
        async with self.database.transaction() as conn:
            await self._must_exist(conn, base_id)
            return await self._members(conn, base_id)

    async def _members(self, conn, base_id):
        return [
            dict(row)
            for row in await conn.execute_fetchall(
                """
            SELECT d.id AS document_id,d.thread_id AS source_thread_id,f.display_name AS filename,
                   v.id AS active_version_id,m.added_at
            FROM knowledge_base_documents m JOIN knowledge_documents d ON d.id=m.document_id
            JOIN files f ON d.file_id=f.id AND d.thread_id=f.thread_id
            LEFT JOIN knowledge_index_versions v ON v.id=d.active_version_id AND v.status='READY'
            WHERE m.base_id=? ORDER BY m.added_at,d.id""",
                (base_id,),
            )
        ]

    async def add_member(self, base_id, document_id, source_thread_id):
        validate_uuid(document_id)
        validate_uuid(source_thread_id)
        async with self.database.transaction() as conn:
            await self._must_exist(conn, base_id)
            verified = await conn.execute_fetchall(
                """SELECT d.id FROM knowledge_documents d
                JOIN knowledge_index_versions v ON v.id=d.active_version_id AND v.document_id=d.id AND v.status='READY'
                WHERE d.id=? AND d.thread_id=?""",
                (document_id, source_thread_id),
            )
            if not verified:
                raise KnowledgeError("DOCUMENT_NOT_FOUND", "Ready source document not found", 404)
            await conn.execute(
                "INSERT OR IGNORE INTO knowledge_base_documents VALUES(?,?,?)",
                (base_id, document_id, utc_now_iso()),
            )
            return await self._members(conn, base_id)

    async def remove_member(self, base_id, document_id):
        validate_uuid(document_id)
        async with self.database.transaction() as conn:
            await self._must_exist(conn, base_id)
            await conn.execute(
                "DELETE FROM knowledge_base_documents WHERE base_id=? AND document_id=?",
                (base_id, document_id),
            )

    async def attached(self, thread_id):
        async with self.database.transaction() as conn:
            return [
                dict(row)
                for row in await conn.execute_fetchall(
                    """SELECT b.* FROM thread_knowledge_bases t
                JOIN knowledge_bases b ON b.id=t.base_id AND b.archived_at IS NULL
                WHERE t.thread_id=? ORDER BY b.created_at,b.id""",
                    (thread_id,),
                )
            ]

    async def replace_attachments(self, thread_id, base_ids):
        """完整列表校验成功后才切换关联。"""
        async with self.database.transaction() as conn:
            for base_id in base_ids:
                await self._must_exist(conn, base_id)
            await conn.execute("DELETE FROM thread_knowledge_bases WHERE thread_id=?", (thread_id,))
            await conn.executemany(
                "INSERT INTO thread_knowledge_bases VALUES(?,?,?)",
                [(thread_id, base_id, utc_now_iso()) for base_id in dict.fromkeys(base_ids)],
            )
