"""事件箱与通知 API，自动运行仍由原 Run API 管理。"""

from functools import wraps
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request

from minideerflow.always_on.models import CreateEvent, EventRevision, PatchEvent
from minideerflow.personal.models import PersonalError
from minideerflow.personal.repository import uuid_text

router = APIRouter(prefix="/api/always-on")
Offset = Annotated[int, Query(ge=0)]
Limit = Annotated[int, Query(ge=1, le=50)]
Status = Literal["ACTIVE", "PAUSED", "CANCELLED", "COMPLETED", "FAILED", "EXPIRED"]


def errors(func):
    @wraps(func)
    async def handle(*args, **kwargs):
        try:
            return await func(*args, **kwargs)
        except PersonalError as exc:
            raise HTTPException(
                exc.status, detail={"code": exc.code, "message": exc.message}
            ) from None

    return handle


@router.get("/status")
async def status(request: Request):
    return await request.app.state.always_on.status()


@router.get("/events")
async def events(
    request: Request, status: Status | None = None, offset: Offset = 0, limit: Limit = 20
):
    return await request.app.state.always_on.repository.events(status, offset, limit)


@router.post("/events", status_code=201)
@errors
async def create(request: Request, event: CreateEvent):
    return await request.app.state.always_on.mutate("create", event)


@router.get("/events/{event_id}")
@errors
async def detail(request: Request, event_id: str):
    return await request.app.state.always_on.repository.detail(uuid_text(event_id))


@router.patch("/events/{event_id}")
@errors
async def update(request: Request, event_id: str, event: PatchEvent):
    return await request.app.state.always_on.mutate("update", event, event_id)


@router.post("/events/{event_id}/{operation}")
@errors
async def mutate(
    request: Request,
    event_id: str,
    operation: Literal["pause", "resume", "cancel"],
    event: EventRevision,
):
    return await request.app.state.always_on.mutate(operation, event, event_id)


@router.get("/events/{event_id}/executions")
@errors
async def executions(request: Request, event_id: str, offset: Offset = 0, limit: Limit = 20):
    return await request.app.state.always_on.repository.timeline(
        uuid_text(event_id), False, offset, limit
    )


@router.get("/events/{event_id}/checks")
@errors
async def checks(request: Request, event_id: str, offset: Offset = 0, limit: Limit = 20):
    return await request.app.state.always_on.repository.timeline(
        uuid_text(event_id), True, offset, limit
    )


@router.get("/notifications")
async def notifications(
    request: Request, unread: bool = False, offset: Offset = 0, limit: Limit = 20
):
    return await request.app.state.always_on.repository.notifications(unread, offset, limit)


@router.post("/notifications/read-all")
@errors
async def read_all(request: Request):
    service = request.app.state.always_on
    service.check_enabled()
    await service.repository.mark_read(None, service.clock())
    return {"read": True}


@router.post("/notifications/{notification_id}/read")
@errors
async def read(request: Request, notification_id: str):
    service = request.app.state.always_on
    service.check_enabled()
    await service.repository.mark_read(uuid_text(notification_id), service.clock())
    return {"read": True}
