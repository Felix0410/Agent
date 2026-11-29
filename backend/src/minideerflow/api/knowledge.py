"""文档操作只接收当前 Thread 所辖的登记 ID。"""

from fastapi import APIRouter, Request, Response

from minideerflow.api.files import workspace_http_error
from minideerflow.knowledge.models import DocumentRecord, KnowledgeReferences, KnowledgeStatus
from minideerflow.runtime.repository import RepositoryError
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


@router.get("/api/runs/{run_id}/knowledge/evidence")
async def knowledge_evidence(run_id: str, request: Request) -> KnowledgeReferences:
    """以持久化 Run 与已登记来源核验引用，浏览历史不产生新证据。"""
    try:
        run = await request.app.state.repository.get_run(run_id)
    except RepositoryError:
        raise workspace_http_error(WorkspaceError("RUN_NOT_FOUND", "Run not found", 404)) from None
    answer = run.answer if run.status == "SUCCEEDED" else None
    return await request.app.state.knowledge.references(run.id, run.thread_id, answer)


@router.post("/api/knowledge/lexical/reindex", status_code=202)
async def rebuild_lexical(request: Request):
    """只排队本地关键词重建，不触发 Embedding。"""
    try:
        await request.app.state.knowledge.start_lexical_reindex()
    except WorkspaceError as exc:
        raise workspace_http_error(exc) from None
    return request.app.state.knowledge.status()
