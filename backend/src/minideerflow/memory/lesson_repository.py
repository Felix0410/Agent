"""失败教训与 P09 记忆共用事务、来源表、撤回及索引生命周期。"""

import json
from uuid import uuid4

from minideerflow.memory.lesson import validate_lesson
from minideerflow.memory.models import MemoryError, digest
from minideerflow.memory.repository import one, rows
from minideerflow.runtime.models import utc_now_iso


async def invalidate_lessons(conn, run_id):
    """反馈更改后立即撤掉旧草稿和失去最后一个有效来源的条目。"""
    now = utc_now_iso()
    await conn.execute(
        """UPDATE failure_lesson_candidates SET state='STALE',draft=NULL
           WHERE run_id=? AND state!='STALE'""",
        (run_id,),
    )
    await conn.execute(
        """UPDATE memory_sources SET quote=NULL WHERE run_id=? AND memory_id IN
           (SELECT id FROM memory_entries WHERE kind='LESSON')""",
        (run_id,),
    )
    revoked = await rows(
        conn,
        """SELECT m.id FROM memory_entries m WHERE m.kind='LESSON' AND m.status='ACTIVE'
           AND m.id IN (SELECT memory_id FROM failure_lesson_candidates WHERE run_id=?)
           AND NOT EXISTS (SELECT 1 FROM failure_lesson_candidates c JOIN run_feedback f
               ON f.run_id=c.run_id AND f.revision=c.feedback_revision
               WHERE c.memory_id=m.id AND c.state='APPROVED' AND f.rating='NEGATIVE')""",
        (run_id,),
    )
    for row in revoked:
        await conn.execute(
            """UPDATE memory_entries SET status='SUPERSEDED',updated_at=?,content_hash=NULL,
               index_status='DIRTY',index_profile=NULL,pinned=0 WHERE id=?""",
            (now, row["id"]),
        )
        await conn.execute(
            "UPDATE memory_revisions SET content=NULL,status='SUPERSEDED' WHERE memory_id=?",
            (row["id"],),
        )
    return [row["id"] for row in revoked]


class LessonRepository:
    def __init__(self, database):
        self.database = database

    @staticmethod
    async def _source(conn, run_id, revision):
        return await one(
            conn,
            """SELECT * FROM run_feedback WHERE run_id=? AND revision=? AND rating='NEGATIVE'
               AND comment IS NOT NULL""",
            (run_id, revision),
        )

    @staticmethod
    async def _suppressed(conn, run, draft):
        return await one(
            conn,
            """SELECT 1 FROM memory_suppressions WHERE suppression_hash IN (?,?,?)
               AND forgotten_at>=?""",
            (draft.slot, digest(run.id), digest(draft.content), run.created_at),
        )

    async def save_candidate(self, run, revision, draft):
        """写入待审记录前复验反馈版本；异步抽取不能抢在较新的反馈之后发布。"""
        async with self.database.transaction() as conn:
            source = await self._source(conn, run.id, revision)
            if not source or await self._suppressed(conn, run, draft):
                return False
            draft = validate_lesson(draft, run, source["comment"])
            async with conn.execute(
                """INSERT OR IGNORE INTO failure_lesson_candidates VALUES(?,?,?,NULL,?,'PENDING_REVIEW',?)""",
                (str(uuid4()), run.id, revision, draft.model_dump_json(), utc_now_iso()),
            ) as cursor:
                return cursor.rowcount == 1

    async def list(self):
        async with self.database.transaction() as conn:
            result = await rows(
                conn,
                "SELECT * FROM failure_lesson_candidates ORDER BY created_at DESC,id LIMIT 100",
            )
        for row in result:
            row["draft"] = json.loads(row["draft"]) if row["draft"] else None
        return result

    async def _pending(self, conn, candidate_id):
        row = await one(
            conn,
            "SELECT * FROM failure_lesson_candidates WHERE id=? AND state='PENDING_REVIEW'",
            (candidate_id,),
        )
        if row:
            source = await self._source(conn, row["run_id"], row["feedback_revision"])
            if source:
                return row, source
        raise MemoryError("STALE_LESSON_CANDIDATE", "Lesson candidate is unavailable or stale", 409)

    async def pending(self, candidate_id):
        async with self.database.transaction() as conn:
            candidate, _ = await self._pending(conn, candidate_id)
            return candidate

    async def reject(self, candidate_id):
        async with self.database.transaction() as conn:
            await self._pending(conn, candidate_id)
            await conn.execute(
                "UPDATE failure_lesson_candidates SET state='REJECTED' WHERE id=?", (candidate_id,)
            )

    async def delete_draft(self, candidate_id):
        async with (
            self.database.transaction() as conn,
            conn.execute(
                """UPDATE failure_lesson_candidates SET state='STALE',draft=NULL
                   WHERE id=? AND state IN ('PENDING_REVIEW','REJECTED','STALE')""",
                (candidate_id,),
            ) as cursor,
        ):
            if cursor.rowcount != 1:
                raise MemoryError("STALE_LESSON_CANDIDATE", "Lesson draft is unavailable", 409)

    async def publish(self, candidate_id, run, draft, equivalent=None):
        """审核、当前反馈与同域 CAS 一起写入 memory_entries/revisions/sources。"""
        async with self.database.transaction() as conn:
            # 1. 重查权威反馈及抑制键，提炼过程中被撤回或删除的记录不能复活。
            row, source = await self._pending(conn, candidate_id)
            if row["run_id"] != run.id or await self._suppressed(conn, run, draft):
                raise MemoryError("STALE_LESSON_CANDIDATE", "Lesson source is unavailable", 409)
            draft = validate_lesson(draft, run, source["comment"])
            now = utc_now_iso()
            content_hash = digest(draft.content)
            # 2. 只允许相同任务域的 LESSON 去重，不能替换事实或其它类别。
            existing = await one(
                conn,
                """SELECT id,revision FROM memory_entries WHERE owner='local'
                   AND kind='LESSON' AND status='ACTIVE' AND slot_key=? AND content_hash=?""",
                (draft.slot, content_hash),
            )
            if not existing and equivalent:
                existing = await one(
                    conn,
                    """SELECT id,revision FROM memory_entries WHERE owner='local'
                       AND kind='LESSON' AND status='ACTIVE' AND slot_key=? AND id=? AND revision=?""",
                    (draft.slot, *equivalent),
                )
            if existing:
                memory_id, revision = existing["id"], existing["revision"]
            else:
                memory_id, revision = str(uuid4()), 1
                await conn.execute(
                    """INSERT INTO memory_entries
                       (id,owner,kind,subject,attribute,scope_key,slot_key,content_hash,
                       revision,status,created_at,updated_at,source_order)
                       VALUES(?,'local','LESSON',?,?,?,?,?,1,'ACTIVE',?,?,?)""",
                    (
                        memory_id,
                        draft.task_type,
                        "failure lesson",
                        draft.scope,
                        draft.slot,
                        content_hash,
                        now,
                        now,
                        run.created_at,
                    ),
                )
                await conn.execute(
                    "INSERT INTO memory_revisions VALUES(?,1,?,'ACTIVE',?)",
                    (memory_id, draft.content, now),
                )
            # 3. 保留每份独立已审核的来源，多个来源合并时可分别撤回。
            await conn.execute(
                "INSERT INTO memory_sources VALUES(?,?,?,?,?,'FEEDBACK',?,?)",
                (
                    digest("lesson", memory_id, run.id, str(source["revision"])),
                    memory_id,
                    revision,
                    run.thread_id,
                    run.id,
                    source["revision"],
                    draft.source_quote,
                ),
            )
            await conn.execute(
                "UPDATE failure_lesson_candidates SET state='APPROVED',memory_id=? WHERE id=?",
                (memory_id, candidate_id),
            )
            return memory_id
