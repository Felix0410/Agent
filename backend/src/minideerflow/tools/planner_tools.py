"""只从 ToolRuntime 取得可信身份，与 UI 使用同一规划 DTO。"""

import json
from typing import Annotated, Literal

from langchain.tools import ToolRuntime, tool
from langchain_core.tools import StructuredTool
from pydantic import ConfigDict, Field, create_model

from minideerflow.personal.models import PersonalError, StrictInput
from minideerflow.planner.models import (
    PLANNER_WRITES,
    WRITES,
    Identifier,
    PlanningWindow,
    Section,
)
from minideerflow.tools.personal_tools import personal_context, reply_error
from minideerflow.tools.registry import ToolDefinition
from minideerflow.workspace.models import WorkspaceContext


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def bounded(result):
    """优先裁剪段落和列表尾部，保持 JSON 结构、进度摘要及分页标记。"""

    def trim_text(value):
        if isinstance(value, str):
            return value if len(value) <= 200 else value[:199] + "…"
        if isinstance(value, list):
            return [trim_text(item) for item in value]
        if isinstance(value, dict):
            return {key: trim_text(item) for key, item in value.items()}
        return value

    result = trim_text(result)
    lists = [
        section for section in result.values() if isinstance(section, dict) and "items" in section
    ]
    if "items" in result:
        lists.append(result)
    while len(encode(result).encode()) > 16 * 1024:
        populated = [section for section in lists if section["items"]]
        if populated:
            section = max(populated, key=lambda value: len(encode(value["items"])))
            section["items"].pop()
            if section.get("next_offset") is not None:
                section["next_offset"] -= 1
            elif "next_offset" in section:
                section["next_offset"] = len(section["items"])
            section.update(has_more=True, truncated=True)
        elif result.get("trend"):
            result["trend"].pop(0)
            result["trend_truncated"] = True
        else:
            # 写回执过大时返回真实状态和对象标识，完整内容由工作台读取。
            return encode(
                {
                    **{key: result[key] for key in ("id", "status", "revision") if key in result},
                    "truncated": True,
                }
            )
    return encode(result)


async def read(runtime, name, method, *args, **kwargs):
    try:
        context, identity = await personal_context(runtime, name, "read")
        return bounded(
            await getattr(context.planner_service, method)(*args, identity=identity, **kwargs)
        )
    except PersonalError as exc:
        return reply_error(exc)


@tool
async def get_personal_context(
    runtime: ToolRuntime[WorkspaceContext],
    window: PlanningWindow | None = None,
    sections: Annotated[list[Section] | None, Field(max_length=7)] = None,
    goal_id: Identifier | None = None,
) -> str:
    """Read the authoritative current personal snapshot for schedules, work, goals, automation and availability. Suggestions are unconfirmed. Use only for personal questions."""
    return await read(
        runtime, "get_personal_context", "context", window or PlanningWindow(), sections, goal_id
    )


@tool
async def get_planning_context(
    runtime: ToolRuntime[WorkspaceContext], window: PlanningWindow
) -> str:
    """Read actual schedule and flexibility revisions, conflicts, open work and available time for up to seven local days. Automation check times do not occupy user time."""
    return await read(runtime, "get_planning_context", "context", window, planning_view=True)


@tool
async def list_goals(
    runtime: ToolRuntime[WorkspaceContext], offset: Annotated[int, Field(ge=0)] = 0
) -> str:
    """List saved long-term goals and their current tracking configuration."""
    return await read(runtime, "list_goals", "list", "goals", offset=offset, limit=10)


@tool
async def get_goal_progress(
    runtime: ToolRuntime[WorkspaceContext],
    goal_id: Identifier,
    trend_days: Literal[30, 90] = 30,
) -> str:
    """Compute progress from actual active logs or milestones for this goal. Empty measurement history means unknown."""
    return await read(runtime, "get_goal_progress", "progress", goal_id, trend_days)


@tool
async def list_work_items(
    runtime: ToolRuntime[WorkspaceContext],
    goal_id: Identifier | None = None,
    status: Literal["OPEN", "DONE", "CANCELLED"] | None = None,
    offset: Annotated[int, Field(ge=0)] = 0,
) -> str:
    """List saved manual work items and their actual state. Automation execution does not complete manual work."""
    return await read(
        runtime,
        "list_work_items",
        "list",
        "work-items",
        goal_id=goal_id,
        status=status,
        offset=offset,
        limit=10,
    )


@tool
async def list_suggestions(
    runtime: ToolRuntime[WorkspaceContext],
    offset: Annotated[int, Field(ge=0)] = 0,
) -> str:
    """Read pending suggestion summaries. They are unconfirmed and cannot count as user commitments or work."""
    return await read(
        runtime,
        "list_suggestions",
        "list",
        "suggestions",
        status="PENDING",
        offset=offset,
        limit=10,
        omit_quotes=True,
    )


def make_write(name, resource, model, parameter, description):
    inputs = {"changes": (model, ...), "runtime": (ToolRuntime[WorkspaceContext], ...)}
    if parameter is not None:
        inputs[parameter] = (Identifier, ...)
    schema = create_model(
        name + "_input",
        __base__=StrictInput,
        __config__=ConfigDict(arbitrary_types_allowed=True),
        **inputs,
    )

    async def execute(changes, runtime, **ids):
        try:
            context, identity = await personal_context(runtime, name, "write")
            if not isinstance(changes, model):
                changes = model.model_validate(changes)
            result = await context.planner_service.write(
                name,
                resource,
                changes,
                target=ids.get(parameter),
                identity=identity,
                tool_call_id=runtime.tool_call_id,
            )
            return bounded(result)
        except PersonalError as exc:
            return reply_error(exc)

    return StructuredTool.from_function(
        coroutine=execute,
        name=name,
        description=description + " Requires human approval.",
        args_schema=schema,
    )


def register_planner_tools(registry, enabled):
    """启用时在 freeze 前注册，继续走 ToolGuard 和原生 HITL。"""
    if not enabled:
        return
    reads = (
        get_personal_context,
        get_planning_context,
        list_goals,
        get_goal_progress,
        list_work_items,
        list_suggestions,
    )
    writes = [make_write(name, *spec) for name, spec in WRITES.items()]
    for scoped in (*reads, *writes):
        registry.register(
            ToolDefinition(
                scoped.name,
                scoped,
                "builtin",
                "write" if scoped.name in PLANNER_WRITES else "read",
                5,
                "personal",
                scoped.description,
            )
        )
