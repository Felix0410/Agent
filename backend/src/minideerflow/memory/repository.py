"""在现有业务事务中维护记忆当前值、版本、来源与任务。"""

import json
from uuid import uuid4

from minideerflow.memory.models import (
    MemoryCandidate,
    MemoryEntry,
    MemoryError,
    MemoryOperation,
    MemoryPatch,
    confirms_literal_preference,
    digest,
    explicit_correction,
    literal_preference,
    normalized,
    same_preference_scope,
)
from minideerflow.runtime.db import RuntimeDatabase
from minideerflow.runtime.models import RunDto, utc_now_iso

SELECT_ENTRIES = """
SELECT e.*,v.content FROM memory_entries e
JOIN memory_revisions v ON v.memory_id=e.id AND v.revision=e.revision
WHERE e.owner='local'
"""


async def rows(conn, sql, params=()):
    async with conn.execute(sql, params) as cursor:
        return [dict(row) for row in await cursor.fetchall()]


async def one(conn, sql, params=()):
    result = await rows(conn, sql, params)
    return result[0] if result else None


class MemoryRepository:
    def __init__(self, database: RuntimeDatabase) -> None:
        self.database = database

    async def list_entries(self, kind=None, status="ACTIVE", limit=50, offset=0):
        """只读本地 owner 当前版本和其来源。"""
        async with self.database.transaction() as conn:
            entries = await rows(
                conn,
                SELECT_ENTRIES
                + """
                AND (? IS NULL OR e.kind=?) AND e.status=?
                ORDER BY e.pinned DESC,e.updated_at DESC,e.id LIMIT ? OFFSET ?
                """,
                (kind, kind, status, limit, offset),
            )
            for entry in entries:
                entry["sources"] = await rows(
                    conn,
                    """SELECT memory_id,revision,thread_id,run_id,source_type,feedback_revision,quote
                    FROM memory_sources WHERE memory_id=? ORDER BY rowid DESC LIMIT 25""",
                    (entry["id"],),
                )
            return [
                MemoryEntry.model_validate(entry).model_dump() | {"sources": entry["sources"]}
                for entry in entries
            ]

    async def _source(self, conn, memory_id, revision, run, quote):
        run_id = run.id if run else None
        key = digest(memory_id, run_id or "manual", str(revision))
        await conn.execute(
            """INSERT OR IGNORE INTO memory_sources VALUES(?,?,?,?,?,?,?,?)""",
            (
                key,
                memory_id,
                revision,
                run.thread_id if run else None,
                run_id,
                "USER" if run else "MANUAL",
                None,
                quote,
            ),
        )

    async def apply(
        self, run: RunDto, candidate: MemoryCandidate, operation: MemoryOperation | None = None
    ):
        """先检查抑制与时序，再按 exact、同槽和显式纠正处理。"""
        now = utc_now_iso()
        content_hash = digest(candidate.content)
        async with self.database.transaction() as conn:
            # 1. 删除后，仅晚于删除的新陈述可再次创建同槽位。
            suppression_keys = (candidate.slot, digest(run.id), content_hash)
            if await one(
                conn,
                """SELECT 1 FROM memory_suppressions
                WHERE suppression_hash IN (?,?,?) AND forgotten_at>=?""",
                (*suppression_keys, run.created_at),
            ):
                return None
            entries = await rows(
                conn, SELECT_ENTRIES + " AND e.slot_key=? AND e.status='ACTIVE'", (candidate.slot,)
            )
            exact = next(
                (entry for entry in entries if entry["content_hash"] == content_hash), None
            )
            if exact is not None:
                await self._source(
                    conn, exact["id"], exact["revision"], run, candidate.source_quote
                )
                # 重复陈述也能确立最新的来源顺序。
                await conn.execute(
                    "UPDATE memory_entries SET source_order=MAX(source_order,?) WHERE id=?",
                    (run.created_at, exact["id"]),
                )
                return exact["id"]
            # 2. 同槽冲突仅在显式纠正时替换；置顶项由人工管理。
            if len(entries) == 1:
                old = entries[0]
                if old["pinned"] or old["source_order"] >= run.created_at:
                    return None
                if operation and (
                    operation.target_id != old["id"]
                    or operation.expected_revision != old["revision"]
                ):
                    return None
                if operation and operation.action == "MERGE":
                    await self._source(
                        conn, old["id"], old["revision"], run, candidate.source_quote
                    )
                    await conn.execute(
                        "UPDATE memory_entries SET source_order=? WHERE id=?",
                        (run.created_at, old["id"]),
                    )
                    return old["id"]
                if candidate.kind != "CORRECTION" or (operation and operation.action != "REPLACE"):
                    return None
                revision = await self._revise(
                    conn, old, candidate.content, now, run.created_at, old["pinned"]
                )
                await self._source(conn, old["id"], revision, run, candidate.source_quote)
                return old["id"]
            if entries or (operation and operation.action != "ADD"):
                return None
            # 3. 写入版本与真实来源，与 ACTIVE 指针在同一事务提交。
            memory_id = str(uuid4())
            await conn.execute(
                """INSERT INTO memory_entries
                (id,owner,kind,subject,attribute,scope_key,slot_key,content_hash,revision,status,created_at,updated_at,source_order)
                VALUES(?,'local',?,?,?,?,?,?,1,'ACTIVE',?,?,?)""",
                (
                    memory_id,
                    candidate.kind,
                    candidate.subject,
                    candidate.attribute,
                    candidate.scope_key,
                    candidate.slot,
                    content_hash,
                    now,
                    now,
                    run.created_at,
                ),
            )
            await conn.execute(
                "INSERT INTO memory_revisions VALUES(?,1,?,'ACTIVE',?)",
                (memory_id, candidate.content, now),
            )
            await self._source(conn, memory_id, 1, run, candidate.source_quote)
            return memory_id

    async def _revise(self, conn, entry, content, now, order, pinned):
        revision = entry["revision"] + 1
        await conn.execute(
            "UPDATE memory_revisions SET status='SUPERSEDED' WHERE memory_id=? AND revision=?",
            (entry["id"], entry["revision"]),
        )
        await conn.execute(
            "INSERT INTO memory_revisions VALUES(?,?,?,'ACTIVE',?)",
            (entry["id"], revision, content, now),
        )
        await conn.execute(
            """UPDATE memory_entries SET revision=?,content_hash=?,pinned=?,updated_at=?,
            source_order=?,index_status='DIRTY',index_profile=NULL WHERE id=? AND revision=?""",
            (revision, digest(content), pinned, now, order, entry["id"], entry["revision"]),
        )
        return revision

    async def reconcile_preference_reversals(self):
        """让明确的新偏好覆盖同一对象的旧偏好，保留原版本和来源供核对。"""
        async with self.database.transaction() as conn:
            entries = await rows(
                conn,
                SELECT_ENTRIES
                + """ AND e.status='ACTIVE' AND e.kind IN ('PREFERENCE','CORRECTION')
                AND instr(v.content,'喜欢')>0 ORDER BY e.source_order DESC,e.id""",
            )
            # 1. 只比较同一用户对同一字面对象的相反偏好，具体项目范围保持隔离。
            newer = {}
            superseded = []
            now = utc_now_iso()
            for entry in entries:
                parsed = literal_preference(entry["content"] or "")
                if not parsed:
                    continue
                value, liked = parsed
                subject = normalized(entry["subject"])
                scope = entry["scope_key"]
                opposites = newer.get((subject, value, not liked), [])
                if not entry["pinned"] and any(
                    order > entry["source_order"] and same_preference_scope(scope, other_scope)
                    for order, other_scope in opposites
                ):
                    # 2. 事务内下线旧版，原话和版本记录继续保留。
                    await conn.execute(
                        """UPDATE memory_entries SET status='SUPERSEDED',updated_at=?,
                           index_status='DIRTY',index_profile=NULL WHERE id=? AND revision=?""",
                        (now, entry["id"], entry["revision"]),
                    )
                    await conn.execute(
                        "UPDATE memory_revisions SET status='SUPERSEDED' WHERE memory_id=? AND revision=?",
                        (entry["id"], entry["revision"]),
                    )
                    superseded.append(entry["id"])
                    continue
                # 只有支持当前版本的成功用户 Run 可取消另一条已有记忆。
                sources = await rows(
                    conn,
                    """SELECT s.quote FROM memory_sources s JOIN runs r ON r.id=s.run_id
                       WHERE s.memory_id=? AND s.revision=? AND s.source_type='USER'
                       AND r.status='SUCCEEDED' AND r.origin='USER' AND r.created_at=?
                       AND s.quote IS NOT NULL""",
                    (entry["id"], entry["revision"], entry["source_order"]),
                )
                if any(
                    confirms_literal_preference(source["quote"], parsed)
                    and (not liked or explicit_correction(source["quote"]))
                    for source in sources
                ):
                    newer.setdefault((subject, value, liked), []).append(
                        (entry["source_order"], scope)
                    )
            return superseded

    async def patch(self, memory_id: str, patch: MemoryPatch):
        """人工修改以预期版本为准，优先于早先尚未处理的陈述。"""
        async with self.database.transaction() as conn:
            entry = await self._active(conn, memory_id)
            if entry["revision"] != patch.expected_revision:
                raise MemoryError("MEMORY_REVISION_CONFLICT", "Memory has changed", 409)
            now = utc_now_iso()
            content = patch.content or entry["content"]
            pinned = entry["pinned"] if patch.pinned is None else patch.pinned
            if normalized(content) == normalized(entry["content"]) and pinned == entry["pinned"]:
                return entry["revision"]
            revision = await self._revise(conn, entry, content, now, now, pinned)
            await self._source(conn, memory_id, revision, None, None)
            return revision

    async def _active(self, conn, memory_id):
        entry = await one(conn, SELECT_ENTRIES + " AND e.id=? AND e.status='ACTIVE'", (memory_id,))
        if entry is None:
            raise MemoryError("MEMORY_NOT_FOUND", "Active memory not found", 404)
        return entry

    async def forget(self, memory_id: str, redact=None):
        """清空版本和来源正文，只保留审计标识与单向抑制键。"""
        async with self.database.transaction() as conn:
            old = await one(
                conn, "SELECT * FROM memory_entries WHERE owner='local' AND id=?", (memory_id,)
            )
            if not old:
                raise MemoryError("MEMORY_NOT_FOUND", "Memory not found", 404)
            if old["status"] == "DELETED":
                return await redact(conn, memory_id=memory_id) if redact else []
            now = utc_now_iso()
            source_runs = await rows(
                conn,
                "SELECT DISTINCT run_id FROM memory_sources WHERE memory_id=? AND run_id IS NOT NULL",
                (memory_id,),
            )
            versions = await rows(
                conn,
                "SELECT content FROM memory_revisions WHERE memory_id=? AND content IS NOT NULL",
                (memory_id,),
            )
            keys = {
                old["slot_key"],
                *(digest(row["run_id"]) for row in source_runs),
                *(digest(row["content"]) for row in versions),
            }
            await conn.executemany(
                "INSERT OR REPLACE INTO memory_suppressions VALUES(?,?)",
                [(key, now) for key in keys],
            )
            await conn.execute(
                "UPDATE memory_revisions SET content=NULL,status='DELETED' WHERE memory_id=?",
                (memory_id,),
            )
            await conn.execute(
                "UPDATE memory_sources SET quote=NULL WHERE memory_id=?", (memory_id,)
            )
            await conn.execute(
                """UPDATE memory_entries SET status='DELETED',subject='',attribute='',scope_key='',
                content_hash=NULL,pinned=0,updated_at=?,index_status='DIRTY',index_profile=NULL WHERE id=?""",
                (now, memory_id),
            )

            return await redact(conn, memory_id=memory_id) if redact else []

    async def enqueue(self, run_id, kind="DECLARATION", version=0):
        now = utc_now_iso()
        async with self.database.transaction() as conn:
            if kind == "DECLARATION" and await one(
                conn, "SELECT id FROM runs WHERE id=? AND origin='ALWAYS_ON'", (run_id,)
            ):
                return
            await conn.execute(
                "INSERT OR IGNORE INTO memory_jobs VALUES(?,?,?,?,'PENDING',NULL,?,?)",
                (str(uuid4()), run_id, kind, version, now, now),
            )

    async def next_job(self):
        async with self.database.transaction() as conn:
            job = await one(
                conn,
                "SELECT * FROM memory_jobs WHERE status='PENDING' ORDER BY created_at,id LIMIT 1",
            )
            if job:
                await conn.execute(
                    "UPDATE memory_jobs SET status='RUNNING',updated_at=? WHERE id=?",
                    (utc_now_iso(), job["id"]),
                )
            return job

    async def finish_job(self, job_id, status, error=None):
        async with self.database.transaction() as conn:
            await conn.execute(
                "UPDATE memory_jobs SET status=?,error_code=?,updated_at=? WHERE id=? AND status='RUNNING'",
                (status, error, utc_now_iso(), job_id),
            )

    async def interrupt_jobs(self):
        async with self.database.transaction() as conn:
            await conn.execute(
                """UPDATE memory_jobs SET status='FAILED',error_code='INTERRUPTED',updated_at=?
                WHERE status IN ('PENDING','RUNNING')""",
                (utc_now_iso(),),
            )

    async def list_jobs(self, limit, offset):
        async with self.database.transaction() as conn:
            return await rows(
                conn,
                "SELECT * FROM memory_jobs ORDER BY created_at DESC,id LIMIT ? OFFSET ?",
                (limit, offset),
            )

    async def retry(self, job_id):
        async with self.database.transaction() as conn:
            result = await conn.execute(
                """UPDATE memory_jobs SET status='PENDING',error_code=NULL,updated_at=?
                WHERE id=? AND status='FAILED' AND (
                    kind='DECLARATION' OR EXISTS (SELECT 1 FROM run_feedback f
                    WHERE f.run_id=memory_jobs.run_id AND f.revision=memory_jobs.event_version
                    AND ((memory_jobs.kind='EXPERIENCE' AND f.rating='POSITIVE' AND f.confirmed=1)
                    OR (memory_jobs.kind='FAILURE_LESSON' AND f.rating='NEGATIVE' AND f.comment IS NOT NULL))))
                AND NOT EXISTS (
                    SELECT 1 FROM memory_sources AS s JOIN memory_entries AS e ON e.id=s.memory_id
                    WHERE s.run_id=memory_jobs.run_id AND e.status='DELETED'
                )""",
                (utc_now_iso(), job_id),
            )
            if result.rowcount != 1:
                raise MemoryError("MEMORY_RETRY_UNAVAILABLE", "This job cannot be retried", 409)

    async def active_entries(self, memory_id=None):
        """召回始终以当前 SQL 值为准，不从向量库读取正文。"""
        async with self.database.transaction() as conn:
            return await rows(
                conn,
                SELECT_ENTRIES
                + """ AND e.status='ACTIVE' AND (? IS NULL OR e.id=?)
                ORDER BY e.pinned DESC,e.updated_at DESC,e.id""",
                (memory_id, memory_id),
            )

    async def indexed(self, memory_id, revision, profile):
        async with self.database.transaction() as conn:
            await conn.execute(
                """UPDATE memory_entries SET index_profile=?, index_status=?
                WHERE id=? AND revision=? AND status='ACTIVE'""",
                (profile, "READY" if profile else "DIRTY", memory_id, revision),
            )

    async def save_recall(self, run_id, status, refs):
        """只持久化实际装配给 Lead 的引用元数据。"""
        async with self.database.transaction() as conn:
            for ref in refs:
                if not await one(
                    conn,
                    "SELECT 1 FROM memory_entries WHERE id=? AND revision=? AND status='ACTIVE'",
                    (ref["id"], ref["revision"]),
                ):
                    return False
            await conn.execute(
                "INSERT OR REPLACE INTO memory_run_recall VALUES(?,?,?)",
                (run_id, status, json.dumps(refs)),
            )
        return True

    async def read_recall(self, run_id, *, include_declaration=False):
        async with self.database.transaction() as conn:
            record = await one(conn, "SELECT * FROM memory_run_recall WHERE run_id=?", (run_id,))
            refs = json.loads(record["refs_json"]) if record else []
            for ref in refs:
                entry = await one(
                    conn, "SELECT status,revision FROM memory_entries WHERE id=?", (ref["id"],)
                )
                ref["current"] = bool(
                    entry and entry["status"] == "ACTIVE" and entry["revision"] == ref["revision"]
                )
                if ref["current"]:
                    ref["sources"] = await rows(
                        conn,
                        """SELECT s.thread_id,s.run_id,t.title AS thread_title
                           FROM memory_sources s LEFT JOIN threads t ON t.id=s.thread_id
                           WHERE s.memory_id=? AND s.revision=? ORDER BY s.rowid LIMIT 5""",
                        (ref["id"], ref["revision"]),
                    )
            result = {"status": record["status"] if record else "unavailable", "references": refs}
            if include_declaration:
                # 保存状态来自独立的终态学习任务，与回答前的召回记录无关。
                result["declaration"] = await one(
                    conn,
                    """SELECT status,error_code FROM memory_jobs
                       WHERE run_id=? AND kind='DECLARATION' AND event_version=0""",
                    (run_id,),
                )
            return result
