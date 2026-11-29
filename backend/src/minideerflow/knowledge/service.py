"""受控上传文档的单任务处理，与 Run 生命周期分开。"""

import asyncio
import logging

from minideerflow.config import Settings
from minideerflow.knowledge.chunker import chunk_document
from minideerflow.knowledge.models import DOCUMENT_MIMES, DocumentRecord, KnowledgeError
from minideerflow.knowledge.parser import parse_document
from minideerflow.knowledge.repository import KnowledgeRepository
from minideerflow.workspace.models import FileKind, WorkspaceError
from minideerflow.workspace.service import WorkspaceService

logger = logging.getLogger("minideerflow")


class KnowledgeService:
    def __init__(
        self, repository: KnowledgeRepository, workspace: WorkspaceService, settings: Settings
    ) -> None:
        self.repository = repository
        self.workspace = workspace
        self.settings = settings
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._closing = False

    async def start_index(self, thread_id: str, file_id: str) -> dict[str, str]:
        """校验上传件归属后登记任务，实际处理结果通过 GET 查询。"""
        # 1. 在锁内预留唯一任务，快速重复点击得到明确的冲突。
        async with self._lock:
            if not self.settings.knowledge_enabled or self._closing:
                raise KnowledgeError(
                    "KNOWLEDGE_UNAVAILABLE", "Document processing is disabled", 503
                )
            record = await self.workspace.repository.get_file_for_thread(thread_id, file_id)
            if record.kind != FileKind.UPLOAD or record.mime not in DOCUMENT_MIMES:
                raise KnowledgeError(
                    "UNSUPPORTED_FILE_TYPE", "Expected an uploaded PDF, MD or TXT", 422
                )
            if self._task is not None and not self._task.done():
                raise KnowledgeError("KNOWLEDGE_BUSY", "Another document is being processed", 409)
            # 2. 只在 SQL 成功登记后启动受生命周期跟踪的任务。
            document_id, version_id = await self.repository.start_version(record)
            self._task = asyncio.create_task(
                self._process(thread_id, file_id, document_id, version_id)
            )
            return {"document_id": document_id, "version_id": version_id, "status": "PARSING"}

    async def _process(
        self, thread_id: str, file_id: str, document_id: str, version_id: str
    ) -> None:
        try:
            # 1. 磁盘内容必须通过 Workspace 校验，解析器不接触宿主机路径。
            record, data = await self.workspace.read_document_bytes(thread_id, file_id)
            # 2. Docling 和切片在工作线程执行，关停时等待该任务，不取消底层线程。
            parsed = await asyncio.to_thread(
                parse_document, record.mime, data, self.settings.knowledge_max_pages
            )
            chunks = await asyncio.to_thread(
                chunk_document, parsed, document_id, version_id, self.settings.knowledge_max_chunks
            )
            # 3. 在一个事务提交切片和解析结果。
            await self.repository.save_parsed(version_id, parsed.parser_version, chunks)
        except WorkspaceError as exc:
            await self.repository.fail(version_id, exc.code)
        except Exception:  # noqa: BLE001 - 第三方异常可能含路径或原文，统一脱敏。
            logger.error("Knowledge processing failed")
            await self.repository.fail(version_id, "DOCUMENT_PROCESSING_FAILED")

    async def list_documents(self, thread_id: str) -> list[DocumentRecord]:
        """复用 Workspace 会话校验，包括尚无文档的会话。"""
        await self.workspace.repository.check_thread(thread_id)
        return await self.repository.list_documents(thread_id)

    async def shutdown(self) -> None:
        """关闭接单，等待解析退出再释放 Workspace 和 SQLite。"""
        async with self._lock:
            self._closing = True
            task = self._task
        if task is not None:
            await asyncio.shield(task)
