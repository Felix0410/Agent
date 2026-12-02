"""单进程后台调度，无模型轮询；符合条件才进入原 Run 队列。"""

import asyncio
import logging
from uuid import uuid4

from minideerflow.always_on.models import TRIGGER_NOTICE, utc
from minideerflow.always_on.triggers import ProbeResult, check
from minideerflow.core.model import ModelNotConfigured

logger = logging.getLogger("minideerflow")
RETRYABLE = {
    "THREAD_BUSY",
    "RUN_QUEUE_FULL",
    "RUN_SERVICE_STOPPING",
    "MODEL_NOT_CONFIGURED",
    "MODEL_UPSTREAM_ERROR",
}


class EventScheduler:
    def __init__(self, service, runner):
        self.service = service
        self.repo = service.repository
        self.runner = runner
        self._worker = None
        self._owner = str(uuid4()) + ":"
        self._tick = asyncio.Lock()
        self.last_tick = None

    @property
    def running(self):
        return self._worker is not None and not self._worker.done()

    def start(self):
        """同一应用实例重复启动时保留已有循环。"""
        if self.service.settings.always_on_enabled and not self.running:
            self._worker = asyncio.create_task(self._run(), name="always-on-scheduler")

    async def shutdown(self):
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
            self._worker = None
            await self.repo.release(self._owner)

    async def _run(self):
        while True:
            try:
                await self.tick()
            except Exception:  # noqa: BLE001 - 只记确定性错误，不记录任务内容。
                logger.warning("Always-on tick failed")
            await asyncio.sleep(self.service.settings.always_on_tick_seconds)

    async def tick(self):
        """先对账，再检查并派发。SQL 事务中不等待外部探测或模型。"""
        if not self.service.settings.always_on_enabled:
            return
        async with self._tick:
            now = self.service.clock()
            await self.repo.reconcile(now)
            await self.repo.sync_reminders(now)
            tasks = await self.repo.claim(now, self._owner)
            limiter = asyncio.Semaphore(self.service.settings.always_on_probe_concurrency)

            async def probe(task):
                async with limiter:
                    try:
                        result = await check(
                            task, self.service.clock(), self.repo, self.service.root
                        )
                    except Exception:  # noqa: BLE001 - 单个探测器异常不能吞掉同批任务。
                        result = ProbeResult("ERROR", "PROBE_FAILED")
                    await self.repo.record(task, result, self.service.clock())

            async with asyncio.TaskGroup() as group:
                for task in tasks:
                    group.create_task(probe(task))
            for execution in await self.repo.ready(self.service.clock()):
                await self._dispatch(execution)
            self.last_tick = utc(self.service.clock())

    async def _dispatch(self, execution):
        now = self.service.clock()
        if now >= self.repo.deadline(execution):
            await self.repo.dispatch_failed(execution, now, "DISPATCH_EXPIRED", False)
            return
        action = execution["action_snapshot"]
        try:
            await self.runner.start_run(
                action["target_thread_id"],
                action["instruction"] + TRIGGER_NOTICE,
                event_execution_id=execution["id"],
            )
        except Exception as exc:  # noqa: BLE001 - 已关联时不能重试，数据层会复查。
            known = getattr(exc, "code", None)
            code = (
                "MODEL_NOT_CONFIGURED"
                if isinstance(exc, ModelNotConfigured)
                else known or "DISPATCH_FAILED"
            )
            if code == "EVENT_NOT_DISPATCHABLE":
                return
            await self.repo.dispatch_failed(
                execution, self.service.clock(), code, code in RETRYABLE
            )
