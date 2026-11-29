"""子任务分发器"""

import asyncio
from dataclasses import replace

from minideerflow.agents.context import AgentRunContext, ChildContext
from minideerflow.agents.subagents.config import (
    DOCUMENT_RESEARCH_INSTRUCTIONS,
    ONLINE_RESEARCH,
    SPECS,
)
from minideerflow.agents.subagents.executor import execute_child
from minideerflow.agents.subagents.models import TaskResult, TaskStatus
from minideerflow.core.logging import log_event
from minideerflow.knowledge.models import KNOWLEDGE_READ_TOOLS
from minideerflow.runtime.plan_repository import PlanError
from minideerflow.runtime.plan_service import safe_emit
from minideerflow.runtime.task_registry import TaskRegistry
from minideerflow.tools.registry import ToolPolicy, ToolRegistry, register_builtin_tools


class TaskDispatcher:
    """子任务分发器"""

    def __init__(
        self,
        repository,
        model_factory,
        registry=None,
        *,
        timeout=35,
        recursion_limit=14,
        tool_registry=None,
        settings=None,
    ):
        if tool_registry is None:
            tool_registry = ToolRegistry()
            register_builtin_tools(tool_registry)
            tool_registry.freeze()
        self.tool_registry = tool_registry
        self.settings = settings
        self.repository = repository
        self.model_factory = model_factory
        self.registry = registry or TaskRegistry()
        self.timeout = timeout
        self.recursion_limit = recursion_limit

    async def dispatch(
        self, context, agent_type: str, description: str, todo_id: str | None = None
    ) -> TaskResult:
        """委派子任务"""
        if not isinstance(context, AgentRunContext) or context.task_dispatcher is not self:
            raise PlanError("SUBTASK_CONTEXT_INVALID")
        if agent_type not in SPECS:
            raise PlanError("SUBTASK_ROLE_INVALID")
        if not 1 <= len(description.strip()) <= 1000:
            raise PlanError("SUBTASK_INVALID")
        await context.workspace_service.repository.check_run(context.thread_id, context.run_id)
        return await self.registry.run(
            context.run_id,
            lambda semaphore: self._execute(context, agent_type, description, todo_id, semaphore),
        )

    async def _execute(self, context, agent_type, description, todo_id, semaphore):
        """执行子任务"""
        # 1. 注册子任务
        registration = asyncio.create_task(
            self.repository.create_subtask(
                context.run_id, context.thread_id, agent_type, description, todo_id
            )
        )
        record = None
        phase = None
        try:
            # 2. 提交注册事件
            record = await asyncio.shield(registration)
            await safe_emit(
                context,
                "subtask_created",
                {
                    "task_id": record.id,
                    "agent_type": agent_type,
                    "description": description,
                    "todo_id": todo_id,
                    "status": "PENDING",
                },
            )
            # 3. 在并发信号量下执行子任务
            async with semaphore:
                # 4. 注册并提交启动事件
                phase = asyncio.create_task(
                    self.repository.transition_subtask(
                        record.id, context.run_id, context.thread_id, TaskStatus.RUNNING
                    )
                )
                await asyncio.shield(phase)
                await safe_emit(
                    context,
                    "subtask_started",
                    {"task_id": record.id, "agent_type": agent_type, "status": "RUNNING"},
                )
                # 5. 执行子任务
                # 联网角色还必须与父Registry快照/授权交集，Prompt不能自行提权。
                online = (
                    context.research_service is not None
                    and context.research_service.provider is not None
                )
                base = ONLINE_RESEARCH if agent_type == "research" and online else SPECS[agent_type]
                if (
                    agent_type == "research"
                    and context.knowledge_service is not None
                    and context.knowledge_service.search_available
                    and "search_knowledge" in context.allowed_tools
                    and "search_knowledge" in self.tool_registry.names
                ):
                    base = replace(
                        base,
                        system_prompt=base.system_prompt + DOCUMENT_RESEARCH_INSTRUCTIONS,
                        allowed_tools=(*base.allowed_tools, *KNOWLEDGE_READ_TOOLS),
                    )
                spec = replace(base, timeout=self.timeout, max_steps=self.recursion_limit)
                policy = ToolPolicy(
                    context.run_id,
                    context.thread_id,
                    frozenset(spec.allowed_tools)
                    & frozenset(context.allowed_tools)
                    & self.tool_registry.names,
                    frozenset({"read"}),
                )
                tools = self.tool_registry.list_allowed(policy)
                child = ChildContext(
                    context.thread_id,
                    context.run_id,
                    context.workspace_service,
                    research_service=context.research_service,
                    knowledge_service=context.knowledge_service,
                    tool_policy=policy,
                    tool_registry=self.tool_registry,
                    event_sink=context.event_sink,
                    budget_tracker=context.budget_tracker,
                    usage_recorder=context.usage_recorder,
                )
                result = await execute_child(
                    spec,
                    description,
                    child,
                    self.model_factory,
                    tools,
                    record.id,
                    settings=self.settings,
                )
                # 6. 提交终态事件
                phase = asyncio.create_task(self._finish(context, result))
                await asyncio.shield(phase)
                # 7. 返回任务结果
                return result
        # 8. 处理父任务取消时的异常
        except BaseException:
            try:
                record = record or await registration
                if phase is not None:
                    await phase
                records = await self.repository.list_subtasks(context.run_id)
                current = next(t for t in records if t.id == record.id)
                if current.status in (TaskStatus.PENDING, TaskStatus.RUNNING):
                    status = (
                        TaskStatus.FAILED
                        if current.status == TaskStatus.PENDING
                        else TaskStatus.CANCELLED
                        if asyncio.current_task().cancelling()
                        else TaskStatus.FAILED
                    )
                    result = TaskResult(
                        task_id=record.id,
                        status=status,
                        error_code="SUBTASK_CANCELLED"
                        if asyncio.current_task().cancelling()
                        else "SUBTASK_EXECUTION_FAILED",
                    )
                    cleanup = asyncio.create_task(self._finish(context, result))
                    await asyncio.shield(cleanup)
            except Exception:  # noqa: BLE001 - 边界统一脱敏，保持取消和既有失败语义
                import logging

                logging.getLogger("minideerflow").error("Subtask cleanup unavailable")
            raise

    async def _finish(self, context, result):
        """处理子任务终态"""
        await self.repository.transition_subtask(
            result.task_id, context.run_id, context.thread_id, result.status, result
        )
        payload = {"task_id": result.task_id, "status": result.status.value}
        if result.status == TaskStatus.COMPLETED:
            payload.update(
                summary=result.summary,
                source_file_ids=result.source_file_ids,
                truncated=result.truncated,
            )
            kind = "subtask_completed"
        else:
            payload["error_code"] = result.error_code
            kind = "subtask_failed"
        log_event(
            kind,
            run_id=context.run_id,
            thread_id=context.thread_id,
            task_id=result.task_id,
            status=result.status.value,
            error_code=result.error_code,
        )
        await safe_emit(context, kind, payload)
