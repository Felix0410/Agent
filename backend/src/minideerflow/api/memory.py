"""单用户本机记忆管理入口。"""

from typing import Literal

from fastapi import APIRouter, Query, Request, Response

from minideerflow.api.files import workspace_http_error
from minideerflow.memory.models import Kind, MemoryError, MemoryPatch

router = APIRouter(prefix="/api/memory")


@router.get("/status")
async def status(request: Request):
    return request.app.state.memory.status()


@router.get("/entries")
async def entries(
    request: Request,
    kind: Kind | None = None,
    status: Literal["ACTIVE", "DELETED", "SUPERSEDED"] = "ACTIVE",
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    return await request.app.state.memory.repository.list_entries(kind, status, limit, offset)


@router.get("/jobs")
async def jobs(
    request: Request, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)
):
    return await request.app.state.memory.repository.list_jobs(limit, offset)


@router.patch("/entries/{memory_id}")
async def patch_entry(memory_id: str, patch: MemoryPatch, request: Request):
    try:
        return {"revision": await request.app.state.memory.patch(memory_id, patch)}
    except MemoryError as exc:
        raise workspace_http_error(exc) from None


@router.delete("/entries/{memory_id}", status_code=204)
async def forget(memory_id: str, request: Request):
    try:
        await request.app.state.memory.forget(memory_id)
    except MemoryError as exc:
        raise workspace_http_error(exc) from None
    return Response(status_code=204)


@router.post("/jobs/{job_id}/retry", status_code=202)
async def retry(job_id: str, request: Request):
    try:
        await request.app.state.memory_worker.retry(job_id)
    except MemoryError as exc:
        raise workspace_http_error(exc) from None
    return {"status": "PENDING"}


@router.post("/reindex")
async def reindex(request: Request):
    service = request.app.state.memory
    if not service.settings.memory_enabled:
        raise workspace_http_error(
            MemoryError("MEMORY_DISABLED", "Memory learning is disabled", 409)
        )
    return await service.reindex()


run_router = APIRouter()


@run_router.get("/api/runs/{run_id}/memory")
async def run_memory(run_id: str, request: Request):
    from minideerflow.runtime.repository import RepositoryError

    try:
        await request.app.state.repository.get_run(run_id)
    except RepositoryError:
        raise workspace_http_error(MemoryError("RUN_NOT_FOUND", "Run not found", 404)) from None
    return await request.app.state.memory.repository.read_recall(run_id)
