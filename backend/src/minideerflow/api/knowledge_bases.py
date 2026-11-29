"""本机知识库授权仅由显式 HTTP 管理操作修改。"""

from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from minideerflow.api.files import workspace_http_error
from minideerflow.workspace.models import WorkspaceError

router = APIRouter(prefix="/api")


class BaseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = (
        None
    )


class MemberInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_id: str
    source_thread_id: str


class Attachments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_ids: list[str] = Field(max_length=50)


@router.get("/knowledge-bases")
async def list_bases(request: Request):
    return await request.app.state.knowledge_bases.list()


@router.post("/knowledge-bases", status_code=201)
async def create_base(data: BaseInput, request: Request):
    return await request.app.state.knowledge_bases.create(data)


@router.patch("/knowledge-bases/{base_id}")
async def rename_base(base_id: str, data: BaseInput, request: Request):
    try:
        async with request.app.state.knowledge._lock:
            return await request.app.state.knowledge_bases.rename(base_id, data)
    except WorkspaceError as exc:
        raise workspace_http_error(exc) from None


@router.delete("/knowledge-bases/{base_id}", status_code=204)
async def archive_base(base_id: str, request: Request):
    try:
        async with request.app.state.knowledge._lock:
            await request.app.state.knowledge_bases.archive(base_id)
    except WorkspaceError as exc:
        raise workspace_http_error(exc) from None
    return Response(status_code=204)


@router.get("/knowledge-bases/{base_id}/documents")
async def members(base_id: str, request: Request):
    try:
        return await request.app.state.knowledge_bases.members(base_id)
    except WorkspaceError as exc:
        raise workspace_http_error(exc) from None


@router.post("/knowledge-bases/{base_id}/documents")
async def add_member(base_id: str, data: MemberInput, request: Request):
    try:
        async with request.app.state.knowledge._lock:
            return await request.app.state.knowledge_bases.add_member(
                base_id, data.document_id, data.source_thread_id
            )
    except WorkspaceError as exc:
        raise workspace_http_error(exc) from None


@router.delete("/knowledge-bases/{base_id}/documents/{document_id}", status_code=204)
async def remove_member(base_id: str, document_id: str, request: Request):
    try:
        async with request.app.state.knowledge._lock:
            await request.app.state.knowledge_bases.remove_member(base_id, document_id)
    except WorkspaceError as exc:
        raise workspace_http_error(exc) from None
    return Response(status_code=204)


@router.get("/threads/{thread_id}/knowledge-bases")
async def get_attachment(thread_id: str, request: Request):
    try:
        await request.app.state.workspace.repository.check_thread(thread_id)
        return await request.app.state.knowledge_bases.attached(thread_id)
    except WorkspaceError as exc:
        raise workspace_http_error(exc) from None


@router.put("/threads/{thread_id}/knowledge-bases", status_code=204)
async def put_attachment(thread_id: str, data: Attachments, request: Request):
    try:
        async with request.app.state.knowledge._lock:
            await request.app.state.workspace.repository.check_thread(thread_id)
            await request.app.state.knowledge_bases.replace_attachments(thread_id, data.base_ids)
    except WorkspaceError as exc:
        raise workspace_http_error(exc) from None
    return Response(status_code=204)


@router.get("/threads/{thread_id}/knowledge-scope")
async def knowledge_scope(thread_id: str, request: Request):
    try:
        await request.app.state.workspace.repository.check_thread(thread_id)
        return [
            asdict(doc)
            for doc in await request.app.state.knowledge.repository.authorize_scope(thread_id)
        ]
    except WorkspaceError as exc:
        raise workspace_http_error(exc) from None
