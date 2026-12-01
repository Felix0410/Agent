"""本机用户的个人资源接口，使用与 Agent 相同的服务。"""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from minideerflow.personal.models import (
    CancelSchedule,
    CreateSchedule,
    HistoryPermission,
    PatchSchedule,
    PersonalError,
    Revision,
)


class PersonalRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def wrapped(request):
            try:
                return await handler(request)
            except PersonalError as exc:
                raise HTTPException(
                    exc.status, detail={"code": exc.code, "message": exc.message}
                ) from None
            except RequestValidationError:
                raise HTTPException(
                    422,
                    detail={
                        "code": "PERSONAL_INVALID_INPUT",
                        "message": "个人管理请求字段或格式不正确。",
                    },
                ) from None

        return wrapped


router = APIRouter(prefix="/api/personal", route_class=PersonalRoute)
run_router = APIRouter(prefix="/api/runs", route_class=PersonalRoute)


@router.get("/status")
async def status(request: Request):
    return request.app.state.personal.status()


@router.get("/schedules")
async def schedules(
    request: Request,
    from_date: Annotated[str | None, Query(max_length=10)] = None,
    to_date: Annotated[str | None, Query(max_length=10)] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
):
    return await request.app.state.personal.list_schedules(from_date, to_date, offset, limit)


@router.post("/schedules", status_code=201)
async def create_schedule(body: CreateSchedule, request: Request):
    return await request.app.state.personal.write("create", body)


@router.patch("/schedules/{event_id}")
async def update_schedule(event_id: str, body: PatchSchedule, request: Request):
    return await request.app.state.personal.write("update", body, event_id=event_id)


@router.post("/schedules/{event_id}/cancel")
async def cancel_schedule(event_id: str, body: CancelSchedule, request: Request):
    return await request.app.state.personal.write("cancel", body, event_id=event_id)


@router.get("/history/threads/{thread_id}")
async def history_permission(thread_id: str, request: Request):
    return await request.app.state.personal.history.permission(thread_id)


@router.patch("/history/threads/{thread_id}")
async def set_history_permission(thread_id: str, body: HistoryPermission, request: Request):
    return await request.app.state.personal.history.set_permission(
        thread_id,
        body.expected_revision,
        body.enabled,
    )


@router.post("/history/threads/{thread_id}/rebuild")
async def rebuild_history(thread_id: str, body: Revision, request: Request):
    return await request.app.state.personal.history.set_permission(
        thread_id, body.expected_revision
    )


@run_router.get("/{run_id}/history-evidence")
async def history_evidence(run_id: str, request: Request):
    return await request.app.state.personal.history.evidence(run_id)
