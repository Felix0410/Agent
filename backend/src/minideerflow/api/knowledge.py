"""文档操作只接收当前 Thread 所辖的登记 ID。"""

from fastapi import APIRouter, Request, Response

from minideerflow.api.files import workspace_http_error
from minideerflow.knowledge.models import DocumentRecord, KnowledgeStatus
from minideerflow.workspace.models import WorkspaceError

router = APIRouter()


@router.get("/api/knowledge/status")
async def knowledge_status(request: Request) -> KnowledgeStatus:
    return request.app.state.knowledge.status()


@router.post("/api/threads/{thread_id}/documents/{file_id}/index", status_code=202)
async def start_index(thread_id: str, file_id: str, request: Request) -> dict[str, str]:
    """202 仅表示登记成功，完成状态以查询为准。"""
    try:
        return await request.app.state.knowledge.start_index(thread_id, file_id)
    except WorkspaceError as exc:
        raise workspace_http_error(exc) from None


@router.get("/api/threads/{thread_id}/documents")
async def list_documents(thread_id: str, request: Request) -> list[DocumentRecord]:
    try:
        return await request.app.state.knowledge.list_documents(thread_id)
    except WorkspaceError as exc:
        raise workspace_http_error(exc) from None


@router.delete("/api/threads/{thread_id}/documents/{document_id}/index", status_code=204)
async def drop_index(thread_id: str, document_id: str, request: Request) -> Response:
    """只撤销所属文档的索引，保留上传件和历史证据。"""
    try:
        await request.app.state.knowledge.drop_index(thread_id, document_id)
    except WorkspaceError as exc:
        raise workspace_http_error(exc) from None
    return Response(status_code=204)
