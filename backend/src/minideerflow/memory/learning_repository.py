"""反馈、经验草稿和已发布 Skill 的事务边界。"""

import json
from uuid import uuid4

from minideerflow.memory.experience import workflow_text
from minideerflow.memory.lesson import eligible_feedback
from minideerflow.memory.lesson_repository import invalidate_lessons
from minideerflow.memory.models import MemoryError, digest
from minideerflow.memory.repository import one, rows
from minideerflow.runtime.models import utc_now_iso

_VALID_FEEDBACK = """f.revision=? AND f.rating='POSITIVE' AND f.confirmed=1
    AND r.status='SUCCEEDED' AND r.error_code IS NULL"""


class LearningRepository:
    def __init__(self, database):
        self.database = database

    async def feedback(self, run_id):
        async with self.database.transaction() as conn:
            return await one(
                conn, "SELECT * FROM run_feedback WHERE run_id=? AND rating!='WITHDRAWN'", (run_id,)
            )

    async def put_feedback(self, run, feedback, enabled, lessons_enabled):
        """反馈修订先撤销旧来源，当前事件与任务在同一事务登记。"""
        async with self.database.transaction() as conn:
            old = await one(conn, "SELECT * FROM run_feedback WHERE run_id=?", (run.id,))
            fields = (
                (feedback.rating, feedback.comment, int(feedback.confirmed))
                if feedback
                else ("WITHDRAWN", None, 0)
            )
            rating, comment, confirmed = fields
            if old and fields == (old["rating"], old["comment"], old["confirmed"]):
                return old, []
            if not feedback and not old:
                return None, []
            version = 1 if old is None else old["revision"] + 1
            now = utc_now_iso()
            await conn.execute(
                """INSERT INTO run_feedback VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(run_id) DO UPDATE SET revision=excluded.revision,rating=excluded.rating,
                comment=excluded.comment,confirmed=excluded.confirmed,updated_at=excluded.updated_at""",
                (run.id, version, *fields, old["created_at"] if old else now, now),
            )
            # 旧反馈版本不再可批准；旧发布保留审计并收回发现权限。
            await conn.execute(
                """UPDATE experience_skill_candidates SET state='STALE'
                WHERE run_id=? AND state='PENDING_REVIEW'""",
                (run.id,),
            )
            await conn.execute(
                """UPDATE learned_skill_versions SET status='NEEDS_REVIEW'
                WHERE run_id=? AND status='APPROVED'""",
                (run.id,),
            )
            if rating == "NEGATIVE" or (old and old["confirmed"] and not confirmed):
                await conn.execute(
                    """UPDATE learned_skill_versions SET status='NEEDS_REVIEW'
                    WHERE status='APPROVED' AND id IN (
                        SELECT skill_version_id FROM learned_skill_uses WHERE run_id=?
                    )""",
                    (run.id,),
                )
            await conn.execute(
                """UPDATE learned_skills SET status='NEEDS_REVIEW',updated_at=?
                WHERE active_version_id IN (SELECT id FROM learned_skill_versions WHERE status='NEEDS_REVIEW')""",
                (now,),
            )
            await conn.execute(
                """UPDATE memory_entries SET status='SUPERSEDED',updated_at=?
                WHERE kind='EXPERIENCE' AND status='ACTIVE' AND id IN (SELECT memory_id FROM memory_sources WHERE run_id=?)
                AND NOT EXISTS (SELECT 1 FROM memory_sources s JOIN run_feedback f
                    ON f.run_id=s.run_id AND f.revision=s.feedback_revision
                    WHERE s.memory_id=memory_entries.id AND f.rating='POSITIVE' AND f.confirmed=1)
                """,
                (now, run.id),
            )
            if enabled and run.status == "SUCCEEDED" and rating == "POSITIVE" and confirmed:
                await conn.execute(
                    "INSERT INTO memory_jobs VALUES(?,?,'EXPERIENCE',?,'PENDING',NULL,?,?)",
                    (str(uuid4()), run.id, version, now, now),
                )
            revoked = await invalidate_lessons(conn, run.id)
            if lessons_enabled and rating == "NEGATIVE" and eligible_feedback(run, comment):
                await conn.execute(
                    "INSERT INTO memory_jobs VALUES(?,?,'FAILURE_LESSON',?,'PENDING',NULL,?,?)",
                    (str(uuid4()), run.id, version, now, now),
                )
            return await one(conn, "SELECT * FROM run_feedback WHERE run_id=?", (run.id,)), revoked

    async def approved_source(self, conn, run_id, version):
        return await one(
            conn,
            """SELECT f.* FROM run_feedback f JOIN runs r ON r.id=f.run_id
            WHERE f.run_id=? AND """
            + _VALID_FEEDBACK,
            (run_id, version),
        )

    async def used_versions(self, run_id):
        async with self.database.transaction() as conn:
            return await rows(
                conn,
                """SELECT u.skill_version_id,v.name,s.active_version_id,v.status
                FROM learned_skill_uses u JOIN learned_skill_versions v ON v.id=u.skill_version_id
                JOIN learned_skills s ON s.name=v.name WHERE u.run_id=? ORDER BY u.loaded_at""",
                (run_id,),
            )

    async def create_candidate(
        self, run, version, draft, task_type, skill_name, target, equivalent=None
    ):
        """经验、真实反馈来源和草稿一起提交，重复来源保持幂等。"""
        value = draft.model_dump_json()
        content_hash = digest(value)
        slot = digest("experience", task_type, skill_name)
        content = workflow_text(draft)
        async with self.database.transaction() as conn:
            if not await self.approved_source(conn, run.id, version):
                return None
            if await one(
                conn,
                "SELECT id FROM experience_skill_candidates WHERE run_id=? AND feedback_revision=?",
                (run.id, version),
            ):
                return None
            if await one(
                conn,
                """SELECT 1 FROM memory_suppressions
                WHERE suppression_hash IN (?,?,?) AND forgotten_at>=?""",
                (slot, digest(run.id), digest(content), run.created_at),
            ):
                return None
            existing = await one(
                conn,
                """SELECT id,revision FROM memory_entries
                WHERE owner='local' AND slot_key=? AND content_hash=? AND status='ACTIVE'""",
                (slot, content_hash),
            )
            if not existing and equivalent:
                existing = await one(
                    conn,
                    """SELECT id,revision FROM memory_entries
                    WHERE id=? AND revision=? AND owner='local' AND slot_key=?
                    AND kind='EXPERIENCE' AND status='ACTIVE'""",
                    (*equivalent, slot),
                )
            now = utc_now_iso()
            if existing:
                memory_id, revision = existing["id"], existing["revision"]
            else:
                memory_id, revision = str(uuid4()), 1
                await conn.execute(
                    """INSERT INTO memory_entries
                    (id,owner,kind,subject,attribute,scope_key,slot_key,content_hash,revision,status,created_at,updated_at,source_order)
                    VALUES(?,'local','EXPERIENCE',?,?,?,?,?,1,'ACTIVE',?,?,?)""",
                    (
                        memory_id,
                        draft.title,
                        "workflow",
                        task_type,
                        slot,
                        content_hash,
                        now,
                        now,
                        run.created_at,
                    ),
                )
                await conn.execute(
                    "INSERT INTO memory_revisions VALUES(?,1,?,'ACTIVE',?)",
                    (memory_id, content, now),
                )
            await conn.execute(
                "INSERT INTO memory_sources VALUES(?,?,?,?,?,'FEEDBACK',?,?)",
                (
                    digest(memory_id, run.id, str(version)),
                    memory_id,
                    revision,
                    run.thread_id,
                    run.id,
                    version,
                    None,
                ),
            )
            await conn.execute(
                "INSERT INTO experience_skill_candidates VALUES(?,?,?,?,?,?,?,?,'PENDING_REVIEW',?)",
                (
                    str(uuid4()),
                    memory_id,
                    revision,
                    run.id,
                    version,
                    skill_name,
                    target,
                    value,
                    now,
                ),
            )
            return memory_id

    async def candidates(self):
        async with self.database.transaction() as conn:
            result = await rows(
                conn,
                """SELECT c.*,f.rating,f.comment FROM experience_skill_candidates c
                LEFT JOIN run_feedback f ON f.run_id=c.run_id AND f.revision=c.feedback_revision
                ORDER BY c.created_at DESC LIMIT 100""",
            )
        for row in result:
            row["draft"] = json.loads(row["draft"]) if row["draft"] else None
        return result

    async def pending(self, candidate_id):
        async with self.database.transaction() as conn:
            return await self._pending(conn, candidate_id)

    async def _pending(self, conn, candidate_id):
        candidate = await one(
            conn,
            """SELECT c.* FROM experience_skill_candidates c
            JOIN memory_entries m ON m.id=c.experience_id AND m.revision=c.experience_revision
            WHERE c.id=? AND c.state='PENDING_REVIEW' AND m.status='ACTIVE'""",
            (candidate_id,),
        )
        if not candidate or not await self.approved_source(
            conn, candidate["run_id"], candidate["feedback_revision"]
        ):
            raise MemoryError(
                "STALE_SKILL_CANDIDATE", "Skill candidate is unavailable or stale", 409
            )
        return candidate

    async def reject(self, candidate_id):
        async with self.database.transaction() as conn:
            await self._pending(conn, candidate_id)
            await conn.execute(
                "UPDATE experience_skill_candidates SET state='REJECTED' WHERE id=?",
                (candidate_id,),
            )

    async def publish(self, candidate_id, version_id, meta, sha):
        """文件已校验后，按当前 active 以 CAS 激活唯一版本。"""
        async with self.database.transaction() as conn:
            c = await self._pending(conn, candidate_id)
            now = utc_now_iso()
            target = await one(conn, "SELECT * FROM learned_skills WHERE name=?", (c["name"],))
            if (target and target["active_version_id"] != c["target_version"]) or (
                not target and c["target_version"]
            ):
                raise MemoryError("SKILL_VERSION_CONFLICT", "Published version has changed", 409)
            if target is None:
                await conn.execute(
                    "INSERT INTO learned_skills VALUES(?,NULL,'DISABLED',?)", (c["name"], now)
                )
            await conn.execute(
                """INSERT INTO learned_skill_versions VALUES(?,?,?,?,?,?,?,?,?,'APPROVED',?,?)""",
                (
                    version_id,
                    c["name"],
                    candidate_id,
                    c["experience_id"],
                    c["run_id"],
                    c["feedback_revision"],
                    meta.description,
                    json.dumps(meta.allowed_tools),
                    sha,
                    now,
                    now,
                ),
            )
            await conn.execute(
                "UPDATE learned_skills SET active_version_id=?,status='ACTIVE',updated_at=? WHERE name=?",
                (version_id, now, c["name"]),
            )
            await conn.execute(
                "UPDATE experience_skill_candidates SET state='APPROVED' WHERE id=?",
                (candidate_id,),
            )
            return version_id

    async def published(self, name=None):
        async with self.database.transaction() as conn:
            return await rows(
                conn,
                """SELECT v.* FROM learned_skills s JOIN learned_skill_versions v
                ON v.id=s.active_version_id JOIN memory_entries m ON m.id=v.experience_id
                JOIN run_feedback f ON f.run_id=v.run_id AND f.revision=v.feedback_revision
                WHERE s.status='ACTIVE' AND v.status='APPROVED' AND m.status='ACTIVE'
                AND f.rating='POSITIVE' AND f.confirmed=1 AND (? IS NULL OR s.name=?) ORDER BY s.name""",
                (name, name),
            )

    async def record_use(self, name, version_id, run_id, thread_id):
        async with self.database.transaction() as conn:
            result = await conn.execute(
                """INSERT OR IGNORE INTO learned_skill_uses
                SELECT r.id,v.id,? FROM runs r JOIN learned_skills s ON s.name=?
                JOIN learned_skill_versions v ON v.id=s.active_version_id AND v.id=?
                JOIN run_feedback f ON f.run_id=v.run_id AND f.revision=v.feedback_revision
                JOIN memory_entries m ON m.id=v.experience_id
                WHERE r.id=? AND r.thread_id=? AND r.status='RUNNING' AND r.cancel_requested_at IS NULL
                AND s.status='ACTIVE' AND v.status='APPROVED' AND m.status='ACTIVE'
                AND f.rating='POSITIVE' AND f.confirmed=1""",
                (utc_now_iso(), name, version_id, run_id, thread_id),
            )
            return result.rowcount == 1 or bool(
                await one(
                    conn,
                    """SELECT 1 FROM learned_skill_uses u
                JOIN learned_skills s ON s.name=? AND s.active_version_id=u.skill_version_id AND s.status='ACTIVE'
                JOIN runs r ON r.id=u.run_id AND r.status='RUNNING' AND r.cancel_requested_at IS NULL
                WHERE u.run_id=? AND r.thread_id=? AND u.skill_version_id=?""",
                    (name, run_id, thread_id, version_id),
                )
            )

    async def skills(self):
        async with self.database.transaction() as conn:
            result = await rows(
                conn, "SELECT * FROM learned_skills ORDER BY updated_at DESC LIMIT 100"
            )
            for s in result:
                s["versions"] = await rows(
                    conn,
                    """SELECT v.id,v.run_id,v.feedback_revision,v.description,v.status,v.approved_at,
                    (SELECT count(*) FROM learned_skill_uses u WHERE u.skill_version_id=v.id) AS uses,
                    (SELECT count(*) FROM learned_skill_uses u JOIN run_feedback f ON f.run_id=u.run_id
                     JOIN runs r ON r.id=u.run_id WHERE u.skill_version_id=v.id AND f.rating='POSITIVE'
                     AND f.confirmed=1 AND r.status='SUCCEEDED') AS confirmed_uses
                    FROM learned_skill_versions v WHERE v.name=? ORDER BY v.approved_at DESC""",
                    (s["name"],),
                )
            return result

    async def disable(self, name):
        async with self.database.transaction() as conn:
            result = await conn.execute(
                "UPDATE learned_skills SET status='DISABLED',updated_at=? WHERE name=? AND status!='DELETED'",
                (utc_now_iso(), name),
            )
            if result.rowcount != 1:
                raise MemoryError("LEARNED_SKILL_NOT_FOUND", "Learned skill not found", 404)

    async def rollback(self, name, version_id, expected):
        async with self.database.transaction() as conn:
            skill = await one(conn, "SELECT * FROM learned_skills WHERE name=?", (name,))
            version = await one(
                conn,
                """SELECT v.* FROM learned_skill_versions v JOIN memory_entries m
                ON m.id=v.experience_id AND m.status='ACTIVE'
                WHERE v.id=? AND v.name=? AND v.status IN ('APPROVED','NEEDS_REVIEW')""",
                (version_id, name),
            )
            if (
                not skill
                or skill["status"] == "DELETED"
                or skill["active_version_id"] != expected
                or not version
            ):
                raise MemoryError(
                    "SKILL_VERSION_CONFLICT", "Skill version cannot be activated", 409
                )
            if not await self.approved_source(
                conn, version["run_id"], version["feedback_revision"]
            ):
                raise MemoryError("STALE_SKILL_CANDIDATE", "Skill source feedback is stale", 409)
            await conn.execute(
                "UPDATE learned_skill_versions SET status='APPROVED' WHERE id=?", (version_id,)
            )
            await conn.execute(
                "UPDATE learned_skills SET active_version_id=?,status='ACTIVE',updated_at=? WHERE name=?",
                (version_id, utc_now_iso(), name),
            )

    async def redact(self, *, name):
        async with self.database.transaction() as conn:
            return await self.redact_in_transaction(conn, name=name)

    async def redact_in_transaction(self, conn, *, memory_id=None, name=None):
        """随忘记事务撤销派生正文，返回发布文件的确切标识。"""
        if memory_id:
            await conn.execute(
                "UPDATE failure_lesson_candidates SET state='STALE',draft=NULL WHERE memory_id=?",
                (memory_id,),
            )
        versions = await rows(
            conn,
            """SELECT * FROM learned_skill_versions
            WHERE (? IS NOT NULL AND experience_id=?) OR (? IS NOT NULL AND name=?)""",
            (memory_id, memory_id, name, name),
        )
        await conn.execute(
            """UPDATE experience_skill_candidates SET state='STALE',draft=NULL
            WHERE (? IS NOT NULL AND experience_id=?) OR (? IS NOT NULL AND name=?)""",
            (memory_id, memory_id, name, name),
        )
        for version in versions:
            await conn.execute(
                """UPDATE learned_skill_versions SET description=NULL,required_tools=NULL,
                sha256=NULL,status='DELETED' WHERE id=?""",
                (version["id"],),
            )
            await conn.execute(
                """UPDATE learned_skills SET active_version_id=NULL,status=?,updated_at=?
                WHERE active_version_id=?""",
                ("DELETED" if name else "NEEDS_REVIEW", utc_now_iso(), version["id"]),
            )
        if name:
            await conn.execute(
                "UPDATE learned_skills SET active_version_id=NULL,status='DELETED',updated_at=? WHERE name=?",
                (utc_now_iso(), name),
            )
        return versions

    async def version(self, name, version_id):
        async with self.database.transaction() as conn:
            return await one(
                conn,
                "SELECT * FROM learned_skill_versions WHERE name=? AND id=?",
                (name, version_id),
            )

    async def verified_evidence(self, run_id, thread_id):
        async with self.database.transaction() as conn:
            documents = await one(
                conn,
                "SELECT 1 FROM knowledge_evidence WHERE run_id=? AND thread_id=? LIMIT 1",
                (run_id, thread_id),
            )
            web = await one(
                conn,
                "SELECT 1 FROM research_evidence WHERE run_id=? AND thread_id=? LIMIT 1",
                (run_id, thread_id),
            )
            return bool(documents), bool(web)

    async def skill(self, name):
        async with self.database.transaction() as conn:
            return await one(conn, "SELECT * FROM learned_skills WHERE name=?", (name,))
