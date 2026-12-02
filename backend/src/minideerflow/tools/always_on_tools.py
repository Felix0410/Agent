"""交互 Lead 的委托工具以及自动 Run 的本次触发回执。"""

from typing import Annotated

from langchain.tools import ToolRuntime, tool
from pydantic import Field

from minideerflow.always_on.models import WRITES, EventFields, EventPatch
from minideerflow.always_on.repository import dump
from minideerflow.personal.models import PersonalError, Revision
from minideerflow.tools.personal_tools import personal_context, reply_error
from minideerflow.tools.registry import ToolDefinition
from minideerflow.workspace.models import WorkspaceContext


async def access(runtime, name, permission):
    context, identity = await personal_context(runtime, name, permission)
    service = context.always_on_service
    if service is None:
        raise PersonalError("ALWAYS_ON_DISABLED", "后台委托未启用。", 503)
    service.check_enabled()
    return service, identity


@tool
async def list_events(
    runtime: ToolRuntime[WorkspaceContext],
    limit: Annotated[int, Field(ge=1, le=20)] = 10,
    offset: Annotated[int, Field(ge=0)] = 0,
) -> str:
    """List delegated events related to this thread, including exact IDs and revisions."""
    try:
        service, identity = await access(runtime, "list_events", "read")
        result = await service.repository.events(None, offset, limit, identity)
        return dump(
            {
                "events": [
                    {
                        key: row[key]
                        for key in (
                            "id",
                            "title",
                            "status",
                            "revision",
                            "trigger",
                            "next_check_at",
                            "target_thread_id",
                        )
                    }
                    for row in result["events"]
                ],
                "next_offset": result["next_offset"],
            }
        )
    except PersonalError as exc:
        return reply_error(exc)


async def write(runtime, operation, dto, event_id=None):
    name = f"{operation}_event"
    try:
        service, identity = await access(runtime, name, "write")
        row = await service.mutate(
            operation, dto, event_id, identity=identity, tool_call_id=runtime.tool_call_id
        )
        return dump(
            {
                key: row[key]
                for key in (
                    "id",
                    "title",
                    "status",
                    "revision",
                    "trigger",
                    "target_thread_id",
                    "next_check_at",
                )
            }
        )
    except PersonalError as exc:
        return reply_error(exc)


@tool
async def create_event(event: EventFields, runtime: ToolRuntime[WorkspaceContext]) -> str:
    """Propose a persistent task for human approval only after an explicit delegation. ONCE uses a future offset-aware time and 24-hour catch-up. RECURRING uses DAILY or WEEKLY wall time and an IANA zone. JOB_STATUS checks a unique job ID every 600 seconds by default; RUN_DEPENDENCY checks an existing ID every 10 seconds by default. Conditions default to a 7-day deadline. SCHEDULE_REMINDER defaults to a zero-minute offset and only supports NOTIFY. NOTIFY saves a message without an agent. AGENT_RUN requires approved instructions and defaults to the current thread. Clarify any ambiguous time, action, or condition."""
    return await write(runtime, "create", event)


@tool
async def update_event(
    event_id: str, changes: EventPatch, runtime: ToolRuntime[WorkspaceContext]
) -> str:
    """Propose replacing event fields using the exact event ID and revision from list_events."""
    return await write(runtime, "update", changes, event_id)


@tool
async def pause_event(
    event_id: str, revision: Revision, runtime: ToolRuntime[WorkspaceContext]
) -> str:
    """Propose pausing future checks and pending dispatch using the current revision."""
    return await write(runtime, "pause", revision, event_id)


@tool
async def resume_event(
    event_id: str, revision: Revision, runtime: ToolRuntime[WorkspaceContext]
) -> str:
    """Propose resuming a paused event using the current revision."""
    return await write(runtime, "resume", revision, event_id)


@tool
async def cancel_event(
    event_id: str, revision: Revision, runtime: ToolRuntime[WorkspaceContext]
) -> str:
    """Propose cancelling an event. This does not interrupt an already dispatched run."""
    return await write(runtime, "cancel", revision, event_id)


@tool
async def read_trigger_context(runtime: ToolRuntime[WorkspaceContext]) -> str:
    """Read the actual trigger time and untrusted trigger facts for this automatic run. No other event can be requested."""
    try:
        service, identity = await access(runtime, "read_trigger_context", "read")
        return dump(await service.read_trigger(identity))
    except PersonalError as exc:
        return reply_error(exc)


def register_always_on_tools(registry, enabled):
    if enabled:
        for item in (
            list_events,
            create_event,
            update_event,
            pause_event,
            resume_event,
            cancel_event,
            read_trigger_context,
        ):
            registry.register(
                ToolDefinition(
                    item.name,
                    item,
                    "builtin",
                    "write" if item.name in WRITES else "read",
                    5,
                    "always-on",
                    item.description,
                )
            )
