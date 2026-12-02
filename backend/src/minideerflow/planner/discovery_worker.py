"""单 worker 消费持久发现队列，撤销同意后丢弃尚未提交的结果。"""

import asyncio
import logging
from datetime import datetime, timedelta

from minideerflow.core.model import ModelNotConfigured
from minideerflow.memory.models import normalized
from minideerflow.personal.models import utc_text
from minideerflow.planner.discovery import extract, prefilter, registered
from minideerflow.planner.repository import create, find, preference, rows

LOG = logging.getLogger("minideerflow")


class DiscoveryWorker:
    def __init__(self, planner, factory):
        self.planner = planner
        self.database = planner.database
        self.factory = factory
        self.timeout = planner.settings.discovery_timeout_seconds
        self.event = asyncio.Event()
        self.task = None
        self.stopping = False

    async def observe_success(self, conn, run):
        """在用户 Run 成功事务中过滤和去重，SAVEPOINT 由 Run 仓储管理。"""
        if run.origin != "USER" or not prefilter(run.input_message):
            return
        pref = await preference(conn)
        if not pref["enabled"] or datetime.fromisoformat(run.created_at) < datetime.fromisoformat(
            pref["enabled_at"]
        ):
            return
        stamp = utc_text(self.planner.personal.clock(), timespec="microseconds")
        await conn.execute(
            """INSERT OR IGNORE INTO planner_discovery_jobs
            (run_id,status,attempts,created_at) VALUES(?,'PENDING',0,?)""",
            (run.id, stamp),
        )
        self.wake()

    def wake(self):
        self.event.set()

    async def start(self):
        stamp = utc_text(self.planner.personal.clock())
        async with self.database.transaction() as conn:
            await conn.execute(
                """UPDATE planner_discovery_jobs SET
                status=CASE WHEN attempts<2 THEN 'PENDING' ELSE 'FAILED' END,
                error_code=CASE WHEN attempts<2 THEN NULL ELSE 'RESTART_LIMIT' END,
                finished_at=CASE WHEN attempts<2 THEN NULL ELSE ? END,
                lease_until=NULL WHERE status='RUNNING'""",
                (stamp,),
            )
        self.wake()
        self.task = asyncio.create_task(self._loop(), name="personal-discovery")

    async def shutdown(self):
        self.stopping = True
        self.wake()
        if self.task:
            await self.task

    async def _loop(self):
        while not self.stopping:
            await self.event.wait()
            self.event.clear()
            try:
                while not self.stopping and (job := await self._claim()):
                    await self._process(*job)
            except Exception:  # noqa: BLE001 - 隔离可选发现故障，仅记录稳定状态。
                LOG.warning("planner_discovery_worker_error")

    async def _claim(self):
        now = self.planner.personal.clock()
        async with self.database.transaction() as conn:
            pref = await preference(conn)
            if not pref["enabled"]:
                return None
            pending = await rows(
                conn,
                """SELECT j.run_id,j.attempts,r.* FROM planner_discovery_jobs j
                JOIN runs r ON r.id=j.run_id WHERE j.status='PENDING' AND j.attempts<2
                ORDER BY j.created_at,j.run_id LIMIT 1""",
            )
            if not pending:
                return None
            run = pending[0]
            if (
                run["origin"] != "USER"
                or run["status"] != "SUCCEEDED"
                or (
                    datetime.fromisoformat(run["created_at"])
                    < datetime.fromisoformat(pref["enabled_at"])
                )
            ):
                await self._finish(conn, run["id"], "SKIPPED", "NOT_ELIGIBLE", now)
                self.wake()
                return None
            await self.planner._expire(conn, now)
            count = await rows(
                conn, "SELECT COUNT(*) AS n FROM planner_suggestions WHERE status='PENDING'"
            )
            if count[0]["n"] >= 50:
                await self._finish(conn, run["id"], "SKIPPED", "SUGGESTION_LIMIT", now)
                self.wake()
                return None
            await conn.execute(
                """UPDATE planner_discovery_jobs SET status='RUNNING',
                attempts=attempts+1,lease_until=? WHERE run_id=?""",
                (utc_text(now + timedelta(seconds=self.timeout + 5)), run["id"]),
            )
            return run, pref["enabled_at"]

    async def _process(self, run, consent):
        try:
            candidates = await extract(
                self.factory,
                self.timeout,
                run["input_message"],
                datetime.fromisoformat(run["created_at"]),
                self.planner.personal.zone,
            )
            code = None
        except ModelNotConfigured:
            candidates, code = [], "MODEL_NOT_CONFIGURED"
        except TimeoutError:
            candidates, code = [], "DISCOVERY_TIMEOUT"
        except Exception:  # noqa: BLE001 - 隔离可选发现故障，仅记录稳定状态。
            candidates, code = [], "DISCOVERY_FAILED"
        now = self.planner.personal.clock()
        async with self.database.transaction() as conn:
            job = await find(conn, "planner_discovery_jobs", run["id"], column="run_id")
            pref = await preference(conn)
            if job["status"] != "RUNNING" or not pref["enabled"] or pref["enabled_at"] != consent:
                return
            if code:
                await self._finish(conn, run["id"], "FAILED", code, now)
                return
            await conn.execute("SAVEPOINT planner_candidates")
            try:
                outcome = await self._save(conn, run, candidates, now)
            except Exception:  # noqa: BLE001 - 隔离可选发现故障，仅记录稳定状态。
                await conn.execute("ROLLBACK TO planner_candidates")
                await self._finish(conn, run["id"], "FAILED", "DISCOVERY_PERSIST_FAILED", now)
            else:
                await self._finish(conn, run["id"], *outcome, now)
            finally:
                await conn.execute("RELEASE planner_candidates")

    async def _save(self, conn, run, candidates, now):
        stamp = utc_text(now)
        stored = await rows(
            conn,
            """SELECT status,created_at,fingerprint,source_run_id
            FROM planner_suggestions WHERE status='PENDING' OR source_run_id=?
            OR (status='DISMISSED' AND updated_at>?)""",
            (run["id"], utc_text(now - timedelta(days=7))),
        )
        seen = {item["fingerprint"] for item in stored}
        pending = sum(item["status"] == "PENDING" for item in stored)
        work = await rows(conn, "SELECT title,due_at FROM planner_work_items WHERE status='OPEN'")
        work_keys = {(normalized(item["title"]), item["due_at"]) for item in work}
        limit_hit = False
        for candidate in candidates:
            if pending >= 50:
                limit_hit = True
                break
            key = (
                normalized(candidate["title"]),
                candidate["proposed_due"] or candidate["proposed_start"],
            )
            if (
                candidate["fingerprint"] in seen
                or key in work_keys
                or await registered(conn, run, candidate)
            ):
                continue
            await create(
                conn,
                "planner_suggestions",
                {
                    **candidate,
                    "source_run_id": run["id"],
                    "source_thread_id": run["thread_id"],
                    "status": "PENDING",
                },
                stamp,
            )
            seen.add(candidate["fingerprint"])
            pending += 1
        return ("SKIPPED", "SUGGESTION_LIMIT") if limit_hit else ("DONE", None)

    @staticmethod
    async def _finish(conn, run_id, status, code, now):
        await conn.execute(
            """UPDATE planner_discovery_jobs SET status=?,lease_until=NULL,
            finished_at=?,error_code=? WHERE run_id=?""",
            (status, utc_text(now), code, run_id),
        )
