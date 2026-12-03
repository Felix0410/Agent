"""单用户本机记忆管理入口。"""

from typing import Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict

from minideerflow.api.files import workspace_http_error
from minideerflow.memory.experience import FeedbackInput
from minideerflow.memory.models import Kind, MemoryError, MemoryPatch
from minideerflow.runtime.repository import RepositoryError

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
    try:
        run = await request.app.state.repository.get_run(run_id)
    except RepositoryError:
        raise workspace_http_error(MemoryError("RUN_NOT_FOUND", "Run not found", 404)) from None
    service = request.app.state.memory
    result = await service.repository.read_recall(run_id, include_declaration=True)
    return {
        **result,
        "declaration_enabled": (
            service.settings.memory_enabled and run.origin == "USER" and run.status == "SUCCEEDED"
        ),
    }


@run_router.get("/api/runs/{run_id}/feedback")
async def get_feedback(run_id: str, request: Request):
    try:
        await request.app.state.repository.get_run(run_id)
    except RepositoryError:
        raise workspace_http_error(MemoryError("RUN_NOT_FOUND", "Run not found", 404)) from None
    return await request.app.state.learning.repository.feedback(run_id)


@run_router.post("/api/runs/{run_id}/feedback")
@run_router.put("/api/runs/{run_id}/feedback")
async def put_feedback(run_id: str, data: FeedbackInput, request: Request):
    try:
        run = await request.app.state.repository.get_run(run_id)
        return await request.app.state.learning.feedback(run, data)
    except RepositoryError:
        raise workspace_http_error(MemoryError("RUN_NOT_FOUND", "Run not found", 404)) from None
    except MemoryError as exc:
        raise workspace_http_error(exc) from None


@router.get("/experiences")
async def experiences(request: Request):
    return await request.app.state.memory.repository.list_entries(kind="EXPERIENCE")


@router.get("/skill-candidates")
async def skill_candidates(request: Request):
    return await request.app.state.learning.repository.candidates()


@router.post("/skill-candidates/{candidate_id}/approve")
async def approve(candidate_id: str, request: Request):
    try:
        return {"version_id": await request.app.state.learning.approve(candidate_id)}
    except MemoryError as exc:
        raise workspace_http_error(exc) from None


@router.post("/skill-candidates/{candidate_id}/reject", status_code=204)
async def reject(candidate_id: str, request: Request):
    try:
        await request.app.state.learning.repository.reject(candidate_id)
    except MemoryError as exc:
        raise workspace_http_error(exc) from None
    return Response(status_code=204)


@router.get("/learned-skills")
async def learned_skills(request: Request):
    return await request.app.state.learning.repository.skills()


class Rollback(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version_id: str
    expected_version_id: str | None


@router.post("/learned-skills/{name}/rollback", status_code=204)
async def rollback(name: str, data: Rollback, request: Request):
    try:
        await request.app.state.learning.rollback(name, data.version_id, data.expected_version_id)
    except MemoryError as exc:
        raise workspace_http_error(exc) from None
    return Response(status_code=204)


@router.post("/learned-skills/{name}/disable", status_code=204)
async def disable(name: str, request: Request):
    try:
        await request.app.state.learning.disable(name)
    except MemoryError as exc:
        raise workspace_http_error(exc) from None
    return Response(status_code=204)


@router.delete("/learned-skills/{name}", status_code=204)
async def delete_learned(name: str, request: Request):
    await request.app.state.learning.redact(name=name)
    return Response(status_code=204)


@run_router.delete("/api/runs/{run_id}/feedback", status_code=204)
async def withdraw_feedback(run_id: str, request: Request):
    """撤回保留版本单调性，同事务撤销派生教训的召回资格。"""
    try:
        run = await request.app.state.repository.get_run(run_id)
        await request.app.state.learning.feedback(run, None)
    except RepositoryError:
        raise workspace_http_error(MemoryError("RUN_NOT_FOUND", "Run not found", 404)) from None
    except MemoryError as exc:
        raise workspace_http_error(exc) from None
    return Response(status_code=204)


@router.get("/failure-lessons")
async def failure_lessons(request: Request):
    return await request.app.state.learning.lessons.list()


@router.post("/failure-lessons/{candidate_id}/approve")
async def approve_lesson(candidate_id: str, request: Request):
    try:
        return {"memory_id": await request.app.state.learning.approve_lesson(candidate_id)}
    except MemoryError as exc:
        raise workspace_http_error(exc) from None


@router.post("/failure-lessons/{candidate_id}/reject", status_code=204)
async def reject_lesson(candidate_id: str, request: Request):
    try:
        await request.app.state.learning.lessons.reject(candidate_id)
    except MemoryError as exc:
        raise workspace_http_error(exc) from None
    return Response(status_code=204)


@router.delete("/failure-lessons/{candidate_id}", status_code=204)
async def delete_lesson_draft(candidate_id: str, request: Request):
    """删除未发布的抽取正文；已发布条目沿用记忆删除入口。"""
    try:
        await request.app.state.learning.lessons.delete_draft(candidate_id)
    except MemoryError as exc:
        raise workspace_http_error(exc) from None
    return Response(status_code=204)
