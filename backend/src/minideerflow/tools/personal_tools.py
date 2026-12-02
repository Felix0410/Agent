"""个人工具只由可信 Lead ToolRuntime 注入身份。"""

import json
from datetime import datetime
from typing import Annotated

from langchain.tools import ToolRuntime, tool
from pydantic import Field

from minideerflow.agents.context import AgentRunContext
from minideerflow.personal.models import (
    PersonalError,
    Revision,
    ScheduleFields,
    SchedulePatch,
    zone,
)
from minideerflow.personal.service import PERSONAL_WRITES, PersonalService
from minideerflow.tools.registry import ToolDefinition, ToolPolicy
from minideerflow.workspace.models import WorkspaceContext


async def personal_context(runtime, name, permission):
    """除 ToolGuard 外校验 Lead 身份、当前权限、服务及取消。"""
    context = runtime.context
    if (
        not isinstance(context, AgentRunContext)
        or not isinstance(context.personal_service, PersonalService)
        or not isinstance(context.tool_policy, ToolPolicy)
        or name not in context.tool_policy.allowed_names
        or permission not in context.tool_policy.allowed_permissions
        or (context.run_id, context.thread_id)
        != (context.tool_policy.run_id, context.tool_policy.thread_id)
    ):
        raise PersonalError("PERSONAL_NOT_ALLOWED", "当前运行没有个人工具权限。", 403)
    if context.budget_tracker:
        await context.budget_tracker.check()
    if name != "search_history":
        context.personal_service.check_enabled()
    return context, (context.run_id, context.thread_id)


def reply_error(exc):
    return f"ERROR[{exc.code}]: {exc.message}"


def _dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


@tool
async def list_schedules(
    runtime: ToolRuntime[WorkspaceContext],
    from_date: Annotated[str | None, Field(max_length=10)] = None,
    to_date: Annotated[str | None, Field(max_length=10)] = None,
    offset: Annotated[int, Field(ge=0)] = 0,
    limit: Annotated[int, Field(ge=1, le=20)] = 10,
) -> str:
    """List active personal events within local YYYY-MM-DD dates (inclusive). Default is today. start_at/end_at are UTC; local_start/local_end are offset-aware event times for display. Returns stable event IDs and revisions."""
    try:
        context, identity = await personal_context(runtime, "list_schedules", "read")
        result = await context.personal_service.list_schedules(
            from_date, to_date, offset, limit, identity=identity
        )
        for key in ("enabled", "history_enabled", "available"):
            result.pop(key)
        for event in result["events"]:
            event_zone = zone(event["timezone"])
            for field, target in (("start_at", "local_start"), ("end_at", "local_end")):
                value = event[field]
                event[target] = (
                    datetime.fromisoformat(value).astimezone(event_zone).isoformat()
                    if value
                    else None
                )
            event["description"] = event["description"][:100]
        while len(_dump(result).encode()) > 10 * 1024:
            result["events"].pop()
            result.update(has_more=True, next_offset=offset + len(result["events"]))
        return _dump(result)
    except PersonalError as exc:
        return reply_error(exc)


async def write(runtime, action, dto, event_id=None):
    try:
        context, identity = await personal_context(runtime, f"{action}_schedule", "write")
        result = await context.personal_service.write(
            action,
            dto,
            event_id=event_id,
            identity=identity,
            tool_call_id=runtime.tool_call_id,
        )
        # 单回执只显示足量的实际冲突，全部记录仍可在日程面板查询。
        if len(result["conflicts"]) > 8:
            result["conflicts_truncated"] = True
            result["conflicts"] = result["conflicts"][:8]
        result["event"]["description"] = result["event"]["description"][:200]
        return _dump(result)
    except PersonalError as exc:
        return reply_error(exc)


@tool
async def create_schedule(event: ScheduleFields, runtime: ToolRuntime[WorkspaceContext]) -> str:
    """Propose one explicit schedule event for human approval. Use offset-aware RFC3339 times. Omit end_at for a point event. Clarify ambiguous intent or time before calling."""
    return await write(runtime, "create", event)


@tool
async def update_schedule(
    event_id: str, changes: SchedulePatch, runtime: ToolRuntime[WorkspaceContext]
) -> str:
    """Propose updating a specific event for human approval. Obtain its exact event ID and revision from list_schedules; do not match a title by guess."""
    return await write(runtime, "update", changes, event_id)


@tool
async def cancel_schedule(
    event_id: str, revision: Revision, runtime: ToolRuntime[WorkspaceContext]
) -> str:
    """Propose cancelling a specific event for human approval. Obtain its exact ID and current revision first."""
    return await write(runtime, "cancel", revision, event_id)


def register_schedule_tools(registry, enabled):
    if enabled:
        for scoped in (list_schedules, create_schedule, update_schedule, cancel_schedule):
            registry.register(
                ToolDefinition(
                    scoped.name,
                    scoped,
                    "builtin",
                    "write" if scoped.name in PERSONAL_WRITES else "read",
                    5,
                    "personal",
                    scoped.description,
                )
            )
