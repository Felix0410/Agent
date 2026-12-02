"""终态 Run 的单 worker，学习任务不进入会话执行状态。"""

import asyncio
import logging

from minideerflow.memory.models import MemoryError

logger = logging.getLogger("minideerflow")


class MemoryWorker:
    def __init__(self, service):
        self.service = service
        self.repository = service.repository
        self._wake = asyncio.Event()
        self._task = None
        self._closing = False

    async def start(self):
        """重启关闭旧任务，待用户显式重试。"""
        await self.repository.interrupt_jobs()
        if self.service.settings.memory_enabled:
            self._task = asyncio.create_task(self._run(), name="memory-worker")

    def wake(self):
        self._wake.set()

    async def enqueue_run(self, run_id):
        if self._task and not self._closing:
            await self.repository.enqueue(run_id)
            self._wake.set()

    async def retry(self, job_id):
        if self._task is None or self._closing:
            raise MemoryError("MEMORY_DISABLED", "Memory learning is disabled", 409)
        await self.repository.retry(job_id)
        self._wake.set()

    async def _run(self):
        if not self._closing:
            await self.service.reconcile_preference_reversals()
        while not self._closing:
            try:
                await asyncio.wait_for(
                    self._wake.wait(), timeout=30 if self.service.index else None
                )
            except TimeoutError:
                try:
                    await self.service.repair_index()
                except Exception:  # noqa: BLE001 - 保留 SQL 记录，下一次空闲时重试。
                    self.service.index_degraded = True
                    logger.warning("Memory index repair unavailable")
                continue
            self._wake.clear()
            while not self._closing:
                try:
                    job = await self.repository.next_job()
                    if not job:
                        break
                    await self._process(job)
                except Exception:  # noqa: BLE001 - SQL 或模型异常不传播至 Run worker。
                    logger.error("Memory worker operation failed")
                    break

    async def _process(self, job):
        try:
            if job["kind"] == "EXPERIENCE":
                changed = self.service.learning and await self.service.learning.process(
                    job["run_id"], job["event_version"]
                )
            elif job["kind"] == "FAILURE_LESSON":
                changed = self.service.learning and await self.service.learning.process_lesson(
                    job["run_id"], job["event_version"]
                )
            else:
                changed = await self.service.process_run(job["run_id"])
        except MemoryError as exc:
            await self.repository.finish_job(job["id"], "FAILED", exc.code)
        except TimeoutError:
            await self.repository.finish_job(job["id"], "FAILED", "MEMORY_TIMEOUT")
        except Exception:  # noqa: BLE001 - Provider 错误可能含原始内容或凭据。
            await self.repository.finish_job(job["id"], "FAILED", "MEMORY_PROCESSING_FAILED")
        else:
            await self.repository.finish_job(job["id"], "DONE" if changed else "SKIPPED")

    async def shutdown(self):
        """停止接单并等待正在执行且有时限的模型请求。"""
        self._closing = True
        self._wake.set()
        if self._task:
            await asyncio.shield(self._task)
            await self.repository.interrupt_jobs()
