"""受控文档索引的生命周期及唯一可见版本。"""

import asyncio
import logging
import re

from minideerflow.agents.context import AgentRunContext, ChildContext
from minideerflow.config import Settings
from minideerflow.knowledge.chunker import chunk_document
from minideerflow.knowledge.embedding import EmbeddingProvider, embedding_configured
from minideerflow.knowledge.models import (
    DOCUMENT_MIMES,
    ChunkRecord,
    DocumentRecord,
    KnowledgeError,
    KnowledgeHit,
    KnowledgeReferences,
    KnowledgeStatus,
)
from minideerflow.knowledge.parser import parse_document
from minideerflow.knowledge.repository import KnowledgeRepository
from minideerflow.knowledge.reranker import RERANK_CANDIDATES, RerankProvider
from minideerflow.knowledge.vector_store import ChromaIndex
from minideerflow.workspace.models import FileKind, WorkspaceError
from minideerflow.workspace.service import WorkspaceService

logger = logging.getLogger("minideerflow")
_CITATION = re.compile(r"\[K:([^\]\r\n]*)\]")


class KnowledgeService:
    def __init__(
        self,
        repository: KnowledgeRepository,
        workspace: WorkspaceService,
        settings: Settings,
        embedding: EmbeddingProvider | None = None,
        index: ChromaIndex | None = None,
        reranker: RerankProvider | None = None,
    ) -> None:
        self.repository = repository
        self.workspace = workspace
        self.settings = settings
        self.embedding = embedding
        self.index = index
        self.reranker = reranker
        self._profile: str | None = None
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._closing = False

    def status(self) -> KnowledgeStatus:
        """返回配置和本地初始化状态，启动阶段不探测外部网络。"""
        enabled = self.settings.knowledge_enabled
        configured = embedding_configured(self.settings)
        available = self.embedding is not None and self.index is not None and not self._closing
        error = None
        if enabled and not available:
            error = "KNOWLEDGE_UNAVAILABLE" if configured else "EMBEDDING_NOT_CONFIGURED"
        return KnowledgeStatus(
            enabled=enabled,
            configured=configured,
            available=available,
            model=self.settings.embedding_model if configured else None,
            error_code=error,
            rerank_model=(self.settings.rerank_model or "").strip() or None,
            rerank_available=available and self.reranker is not None,
        )

    def _require_index(self) -> tuple[EmbeddingProvider, ChromaIndex]:
        if self.embedding is None or self.index is None or self._closing:
            code = self.status().error_code or "KNOWLEDGE_UNAVAILABLE"
            raise KnowledgeError(code, "Document indexing is unavailable", 503)
        return self.embedding, self.index

    def _check_idle(self) -> None:
        if self._task is not None and not self._task.done():
            raise KnowledgeError("KNOWLEDGE_BUSY", "Another document is being processed", 409)

    def _check_processing(self) -> None:
        if self._closing:
            raise KnowledgeError("INTERRUPTED", "Document indexing was interrupted", 503)

    async def start_index(self, thread_id: str, file_id: str) -> dict[str, str]:
        """校验上传件归属后登记任务，处理结果通过 GET 查询。"""
        # 1. 在锁内预留唯一任务，快速重复点击得到明确的冲突。
        async with self._lock:
            embedding, index = self._require_index()
            record = await self.workspace.repository.get_file_for_thread(thread_id, file_id)
            if record.kind != FileKind.UPLOAD or record.mime not in DOCUMENT_MIMES:
                raise KnowledgeError(
                    "UNSUPPORTED_FILE_TYPE", "Expected an uploaded PDF, MD or TXT", 422
                )
            self._check_idle()
            # 2. SQL 登记成功后才启动受生命周期跟踪的任务。
            document_id, version_id = await self.repository.start_version(record)
            self._task = asyncio.create_task(
                self._process(thread_id, file_id, document_id, version_id, embedding, index)
            )
            return {"document_id": document_id, "version_id": version_id, "status": "PARSING"}

    async def _process(
        self,
        thread_id: str,
        file_id: str,
        document_id: str,
        version_id: str,
        embedding: EmbeddingProvider,
        index: ChromaIndex,
    ) -> None:
        try:
            # 1. Workspace 验证磁盘内容；Docling 和切片放到工作线程。
            record, data = await self.workspace.read_document_bytes(thread_id, file_id)
            self._check_processing()
            parsed = await asyncio.to_thread(
                parse_document, record.mime, data, self.settings.knowledge_max_pages
            )
            self._check_processing()
            chunks = await asyncio.to_thread(
                chunk_document, parsed, document_id, version_id, self.settings.knowledge_max_chunks
            )
            self._check_processing()
            await self.repository.save_parsed(version_id, parsed.parser_version, chunks, embed=True)
            # 2. 新版本先写 staging，通过逐批处理约束内存和每次请求大小。
            profile = await self._write_vectors(embedding, index, thread_id, version_id, chunks)
            # 3. 核验 ID 后才发布。查询和清理共用锁，确保只读到一个版本。
            async with self._lock:
                self._check_processing()
                expected = await self.repository.staged_chunk_ids(document_id, version_id)
                if expected != {chunk.id for chunk in chunks}:
                    raise KnowledgeError("INDEX_INCOMPLETE", "Incomplete SQL index", 503)
                await index.verify(profile, thread_id, version_id, expected)
                await self.repository.publish(document_id, version_id)
                await self._clean_obsolete(index, thread_id, document_id)
        except WorkspaceError as exc:
            await self._fail(index, thread_id, document_id, version_id, exc.code)
        except Exception:  # noqa: BLE001 - 脱敏并保留旧索引，绝不记录 Provider 详细错误。
            logger.error("Knowledge processing failed")
            await self._fail(
                index, thread_id, document_id, version_id, "DOCUMENT_PROCESSING_FAILED"
            )

    async def _write_vectors(
        self,
        embedding: EmbeddingProvider,
        index: ChromaIndex,
        thread_id: str,
        version_id: str,
        chunks: list[ChunkRecord],
    ) -> str:
        profile = ""
        for start in range(0, len(chunks), embedding.batch_size):
            # 关停不取消当前 I/O，但也不再发下一批收费请求。
            self._check_processing()
            batch = chunks[start : start + embedding.batch_size]
            vectors = await embedding.embed_documents([chunk.source_text for chunk in batch])
            self._check_processing()
            current = embedding.profile(len(vectors[0]))
            if not profile:
                profile = current
                self._profile = current
                await self.repository.set_profile(version_id, profile)
            elif current != profile:
                raise KnowledgeError(
                    "INVALID_EMBEDDING", "Embedding dimension changed during indexing", 502
                )
            await index.upsert(profile, thread_id, batch, vectors)
        return profile

    async def _fail(
        self, index: ChromaIndex, thread_id: str, document_id: str, version_id: str, code: str
    ) -> None:
        async with self._lock:
            await self.repository.fail(version_id, code)
            await self._clean_obsolete(index, thread_id, document_id)

    async def _clean_obsolete(self, index: ChromaIndex, thread_id: str, document_id: str) -> None:
        for version_id, profile in await self.repository.obsolete_vectors(thread_id, document_id):
            try:
                await index.delete_document(profile, thread_id, document_id, version_id)
            except KnowledgeError:
                # 指针已分离，旧向量不可见；保留版本元数据，下次显式操作可重试。
                logger.warning("An obsolete knowledge index version could not be cleaned")

    async def drop_index(self, thread_id: str, document_id: str) -> None:
        """撤回索引可见性后再删除向量，历史原文和文件仍保留。"""
        async with self._lock:
            if self._closing:
                raise KnowledgeError(
                    "KNOWLEDGE_UNAVAILABLE", "Document indexing is unavailable", 503
                )
            self._check_idle()
            await self.repository.unpublish(thread_id, document_id)
            if self.index is not None:
                await self._clean_obsolete(self.index, thread_id, document_id)

    async def list_documents(self, thread_id: str) -> list[DocumentRecord]:
        """展示最近尝试与仍可用的旧版本；模型端点变化提示重建。"""
        await self.workspace.repository.check_thread(thread_id)
        records = await self.repository.list_documents(thread_id)
        if self.embedding is not None:
            for record in records:
                if record.active:
                    profile = record.active.embedding_profile or ""
                    record.requires_rebuild = (
                        profile != self._profile
                        if self._profile
                        else not profile.startswith(self.embedding.profile_key + "-")
                    )
        return records

    async def search_chunks(
        self,
        thread_id: str,
        document_ids: list[str] | None,
        query: str,
        top_k: int,
        *,
        context: AgentRunContext | ChildContext | None = None,
    ) -> list[KnowledgeHit]:
        """只召回 Thread 内授权文档当前发布的原文。"""
        # 1. 在发送查询前先校验显式范围；空范围不消耗 Embedding。
        embedding, index = self._require_index()
        scope = await self._active_scope(thread_id, document_ids, embedding)
        if not scope:
            return []
        if (self.settings.rerank_model or "").strip() and self.reranker is None:
            raise KnowledgeError(
                "RERANK_UNAVAILABLE", "Local reranker configuration is invalid", 503
            )
        vector = await embedding.embed_query(query)
        profile = embedding.profile(len(vector))
        self._profile = profile
        # 2. 等向量返回后重新读取可见范围，避免检索刚移除或替换的版本。
        async with self._lock:
            scope = await self._active_scope(thread_id, document_ids, embedding)
            version_ids = [version.id for version in scope if version.embedding_profile == profile]
            if scope and not version_ids:
                raise KnowledgeError(
                    "INDEX_REBUILD_REQUIRED", "Index must be rebuilt for this embedding", 409
                )
            candidates = RERANK_CANDIDATES if self.reranker else top_k
            hits = await index.search(profile, thread_id, version_ids, vector, candidates)
            resolved = await self.repository.resolve_hits(thread_id, version_ids, hits)
            if self.reranker is None or len(resolved) < 2:
                return await self._finalize_search(context, resolved)

        # 3. 重排 I/O 不占用索引锁，返回后再次确认发布版本再截取 top_k 和登记证据。
        if context and context.budget_tracker:
            await context.budget_tracker.check()
        reranked = await self.reranker.rank(query, resolved)
        async with self._lock:
            active = await self._active_scope(thread_id, document_ids, embedding)
            current = {version.id for version in active if version.embedding_profile == profile}
            selected = [hit for hit in reranked if hit.chunk.version_id in current][:top_k]
            return await self._finalize_search(context, selected)

    async def _finalize_search(
        self, context: AgentRunContext | ChildContext | None, hits: list[KnowledgeHit]
    ) -> list[KnowledgeHit]:
        if context is None or not hits:
            return hits
        if context.budget_tracker:
            await context.budget_tracker.check()
        return await self.repository.record_hits(context.run_id, context.thread_id, hits)

    async def search(
        self,
        context: AgentRunContext | ChildContext,
        query: str,
        document_ids: list[str] | None = None,
        top_k: int = 5,
    ) -> list[KnowledgeHit]:
        """运行中的 Lead 或 Research Child 可检索并登记真实命中。"""
        if context.knowledge_service is not self or context.workspace_service is not self.workspace:
            raise KnowledgeError("KNOWLEDGE_NOT_ALLOWED", "Document search is not allowed", 403)
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 1000 or not 1 <= top_k <= 5:
            raise KnowledgeError("INVALID_KNOWLEDGE_QUERY", "Invalid document query", 422)
        if context.budget_tracker:
            await context.budget_tracker.check()
        await self.workspace.repository.check_run(context.thread_id, context.run_id)
        return await self.search_chunks(
            context.thread_id, document_ids, query.strip(), top_k, context=context
        )

    async def references(
        self, run_id: str, thread_id: str, answer: str | None
    ) -> KnowledgeReferences:
        """仅使用已持久的 Run 终态答案标记引用，不改写回答或历史。"""
        evidence = await self.repository.list_evidence(run_id, thread_id)
        markers = _CITATION.findall(answer or "")
        ids = {item.id for item in evidence}
        cited = set(markers) & ids
        return KnowledgeReferences(
            evidence=[item.model_copy(update={"cited": item.id in cited}) for item in evidence],
            invalid_reference_count=sum(marker not in ids for marker in markers),
        )

    async def _active_scope(
        self, thread_id: str, document_ids: list[str] | None, embedding: EmbeddingProvider
    ):
        records = await self.list_documents(thread_id)
        allowed = {record.id: record for record in records}
        if document_ids is not None and not set(document_ids).issubset(allowed):
            raise KnowledgeError("INVALID_DOCUMENT_SCOPE", "Unknown document in this thread", 422)
        selected = (
            records
            if document_ids is None
            else [allowed[id_] for id_ in dict.fromkeys(document_ids)]
        )
        active = [record.active for record in selected if record.active is not None]
        matching = [
            version
            for version in active
            if (version.embedding_profile or "").startswith(embedding.profile_key + "-")
        ]
        if active and not matching:
            raise KnowledgeError(
                "INDEX_REBUILD_REQUIRED", "Index must be rebuilt for this embedding", 409
            )
        return matching

    async def shutdown(self) -> None:
        """关闭接单，等待正在使用资源的任务完成再关闭 SQL。"""
        async with self._lock:
            self._closing = True
            task = self._task
        if task is None:
            return
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                # 退出请求已取消时，仍等底层线程和失败补偿完成再释放数据库。
                cancelled = True
        await task
        if cancelled:
            raise asyncio.CancelledError
