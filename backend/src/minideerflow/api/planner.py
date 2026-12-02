"""本机工作台与 Lead 共享 PlannerService，HTTP 写入须有 UUID 幂等键。"""

from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from pydantic import create_model

from minideerflow.api.personal import PersonalRoute
from minideerflow.personal.models import MutationKey, Revision
from minideerflow.planner.models import (
    WRITES,
    DiscoveryPreference,
    Identifier,
    PlanningWindow,
    Section,
)

router = APIRouter(prefix="/api/planner", route_class=PersonalRoute)
Offset = Annotated[int, Query(ge=0)]
Limit = Annotated[int, Query(ge=1, le=50)]
FilterStatus = Annotated[str | None, Query(max_length=16)]


def planner(request):
    return request.app.state.planner


@router.get("/status")
async def status(request: Request):
    return await planner(request).status()


@router.get("/suggestions")
async def suggestions(
    request: Request, status: FilterStatus = None, offset: Offset = 0, limit: Limit = 20
):
    return await planner(request).list("suggestions", status=status, offset=offset, limit=limit)


@router.get("/work-items")
async def work_items(
    request: Request,
    goal_id: Identifier | None = None,
    status: FilterStatus = None,
    due_before: Annotated[str | None, Query(max_length=25)] = None,
    due_after: Annotated[str | None, Query(max_length=25)] = None,
    offset: Offset = 0,
    limit: Limit = 20,
):
    return await planner(request).list(
        "work-items",
        goal_id=goal_id,
        status=status,
        offset=offset,
        limit=limit,
        due_before=due_before,
        due_after=due_after,
    )


@router.get("/goals")
async def goals(
    request: Request, status: FilterStatus = None, offset: Offset = 0, limit: Limit = 20
):
    return await planner(request).list("goals", status=status, offset=offset, limit=limit)


@router.get("/goals/{id}")
async def goal(id: Identifier, request: Request):
    return await planner(request).get("goals", id)


@router.get("/goals/{id}/milestones")
async def milestones(
    id: Identifier,
    request: Request,
    status: FilterStatus = None,
    offset: Offset = 0,
    limit: Limit = 20,
):
    return await planner(request).list(
        "milestones", goal_id=id, status=status, offset=offset, limit=limit
    )


@router.get("/goals/{id}/logs")
async def logs(
    id: Identifier,
    request: Request,
    status: FilterStatus = None,
    offset: Offset = 0,
    limit: Limit = 20,
):
    return await planner(request).list(
        "logs", goal_id=id, status=status, offset=offset, limit=limit
    )


@router.get("/goals/{id}/progress")
async def progress(id: Identifier, request: Request, trend_days: Literal["30", "90"] = "30"):
    return await planner(request).progress(id, int(trend_days))


WindowQuery = Annotated[PlanningWindow, Query()]


@router.get("/planning-context")
async def planning_context(request: Request, window: WindowQuery):
    return await planner(request).context(window, planning_view=True)


@router.get("/context")
async def context(
    request: Request,
    date_from: Annotated[str | None, Query(pattern=r"^\d{4}-\d{2}-\d{2}$")] = None,
    date_to: Annotated[str | None, Query(pattern=r"^\d{4}-\d{2}-\d{2}$")] = None,
    sections: Annotated[list[Section] | None, Query(max_length=7)] = None,
    goal_id: Identifier | None = None,
):
    return await planner(request).context(
        PlanningWindow(from_date=date_from, to_date=date_to), sections, goal_id
    )


@router.get("/plans")
async def plans(
    request: Request,
    status: FilterStatus = None,
    offset: Offset = 0,
    limit: Limit = 20,
    goal_id: Identifier | None = None,
):
    return await planner(request).list(
        "plans", status=status, offset=offset, limit=limit, goal_id=goal_id
    )


@router.get("/plans/{id}")
async def plan(id: Identifier, request: Request):
    return await planner(request).get("plans", id)


@router.get("/discovery/jobs")
async def discovery_jobs(request: Request, offset: Offset = 0, limit: Limit = 20):
    return await planner(request).discovery_jobs(offset, limit)


def add_write(path, method, action, model=None):
    """复用写入声明生成强类型请求，资源 ID 始终来自路径。"""
    resource = (
        WRITES[action][0]
        if action in WRITES
        else ("work-items" if action.endswith("_work_item") else None)
    )
    inputs = model or WRITES[action][1]
    body_type = (
        inputs
        if inputs is MutationKey
        else create_model(
            "".join(part.title() for part in action.split("_")) + "Request",
            __base__=(inputs, MutationKey),
        )
    )
    if "{id}" in path:

        async def endpoint(id: Identifier, body: body_type, request: Request):
            return await planner(request).write(action, resource, body, target=id)
    else:

        async def endpoint(body: body_type, request: Request):
            return await planner(request).write(action, resource, body)

    router.add_api_route(path, endpoint, methods=[method], name=action)


for path, method, action in (
    ("/goals", "POST", "create_goal"),
    ("/goals/{id}", "PATCH", "update_goal"),
    ("/goals/{id}/status", "POST", "set_goal_status"),
    ("/goals/{id}/milestones", "POST", "create_milestone"),
    ("/milestones/{id}", "PATCH", "update_milestone"),
    ("/goals/{id}/logs", "POST", "record_goal_log"),
    ("/logs/{id}", "PATCH", "update_goal_log"),
    ("/logs/{id}/void", "POST", "void_goal_log"),
    ("/work-items", "POST", "create_work_item"),
    ("/work-items/{id}", "PATCH", "update_work_item"),
    ("/suggestions/{id}/accept", "POST", "accept_suggestion"),
    ("/suggestions/{id}/dismiss", "POST", "dismiss_suggestion"),
    ("/plans", "POST", "create_plan_draft"),
    ("/plans/{id}/apply", "POST", "apply_plan_draft"),
    ("/plans/{id}/dismiss", "POST", "dismiss_plan_draft"),
    ("/schedule-links/{id}", "PATCH", "set_schedule_flexibility"),
):
    add_write(path, method, action)


for transition in ("complete", "reopen", "cancel"):
    add_write(f"/work-items/{{id}}/{transition}", "POST", f"{transition}_work_item", Revision)
add_write("/discovery/preference", "PATCH", "discovery_preference", DiscoveryPreference)
add_write("/suggestions/clear", "POST", "clear_suggestions", MutationKey)
add_write("/discovery/jobs/{id}/retry", "POST", "retry_discovery", MutationKey)
