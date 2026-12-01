"""受控文档索引的生命周期及唯一可见版本。"""

import asyncio
import logging
import re
import sqlite3
from time import perf_counter

from minideerflow.agents.context import AgentRunContext
from minideerflow.config import Settings
from minideerflow.knowledge.assessment import assess
from minideerflow.knowledge.chunker import chunk_document
from minideerflow.knowledge.embedding import EmbeddingProvider, embedding_configured
from minideerflow.knowledge.fusion import reciprocal_rank_fusion
from minideerflow.knowledge.models import (
    DOCUMENT_MIMES,
    ChunkRecord,
    DocumentRecord,
    KnowledgeError,
    KnowledgeReferences,
    KnowledgeStatus,
    RetrievalCandidate,
    SearchResult,
)
from minideerflow.knowledge.parser import parse_document
from minideerflow.knowledge.repository import KnowledgeRepository
from minideerflow.knowledge.reranker import RerankProvider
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
        self.assessment_model_factory = None
        self.lexical = repository.lexical
        self._profile: str | None = None
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._closing = False
        self._generation = 0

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
            lexical_status=self.lexical.state if self.lexical else "unavailable",
            retrieval_mode="hybrid" if self.settings.knowledge_hybrid_enabled else "dense",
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
            self._generation += 1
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
            self._generation += 1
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

    @property
    def search_available(self) -> bool:
        return self.settings.knowledge_enabled and (
            self.embedding is not None
            and self.index is not None
            or bool(
                self.settings.knowledge_hybrid_enabled and self.lexical and self.lexical.has_data
            )
        )

    async def start_lexical_reindex(self, *, missing_only=False):
        """后台按 READY 版本分批回填，使用与文档建索引相同的任务生命周期。"""
        if not self.lexical or not self.lexical.tables or self._closing:
            raise KnowledgeError("FTS_UNAVAILABLE", "Keyword index is unavailable", 503)
        async with self._lock:
            self._check_idle()
            versions = await self.lexical.pending()
            if not missing_only:
                async with self.repository.database.transaction() as conn:
                    versions = [
                        row["active_version_id"]
                        for row in await conn.execute_fetchall(
                            "SELECT active_version_id FROM knowledge_documents WHERE active_version_id IS NOT NULL"
                        )
                    ]
            if versions:
                self.lexical.state = "rebuilding"
                self._generation += 1
                self._task = asyncio.create_task(self._backfill(versions))

    async def _backfill(self, versions):
        try:
            for version in versions:
                if self._closing:
                    break
                async with self.repository.database.transaction() as conn:
                    await self.lexical.populate(conn, version)
                await asyncio.sleep(0)
            self.lexical.state = "dirty" if await self.lexical.pending() else "ready"
        except sqlite3.Error:
            self.lexical.state = "dirty"
            logger.warning("Knowledge keyword backfill failed")

    async def search_chunks(self, thread_id, document_ids, query, top_k, *, context=None):
        """兼容现有评测和内部只读调用。"""
        return (await self.retrieve(thread_id, document_ids, query, top_k, context=context)).hits

    async def retrieve(
        self,
        thread_id,
        document_ids,
        query,
        top_k,
        *,
        keywords=None,
        context=None,
        strategy=None,
    ) -> SearchResult:
        """在固定授权快照内召回、融合和重排，再复核可见性。"""
        started = perf_counter()
        result = SearchResult()
        diag = result.diagnostics
        # 1. 在外部调用前核验授权和初始版本。之后只与这份范围取交集。
        if self._closing or not self.settings.knowledge_enabled:
            raise KnowledgeError("KNOWLEDGE_UNAVAILABLE", "Knowledge search is unavailable", 503)
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 1000 or not 1 <= top_k <= 5:
            raise KnowledgeError("INVALID_KNOWLEDGE_QUERY", "Invalid document query", 422)
        await self.workspace.repository.check_thread(thread_id)
        authorized = await self.repository.authorize_scope(thread_id, document_ids)
        initial = {item.active_version_id: item for item in authorized if item.active_version_id}
        if not initial:
            return result
        hybrid, enable_rerank = strategy or (self.settings.knowledge_hybrid_enabled, True)
        limit = self.settings.knowledge_retrieval_candidates
        dense = []
        sparse = []
        dense_ok = lexical_ok = False

        # 2. 两路各自保留原分，已知基础设施故障才允许降级。
        before = perf_counter()
        try:
            dense = await self._dense(
                initial,
                query,
                limit if hybrid or self.reranker and enable_rerank else top_k,
                diag,
            )
            dense_ok = True
        except (KnowledgeError, TimeoutError) as exc:
            code = "DENSE_TIMEOUT" if isinstance(exc, TimeoutError) else exc.code
            if code not in {
                "DENSE_TIMEOUT",
                "DENSE_UNAVAILABLE",
                "EMBEDDING_FAILED",
                "INVALID_EMBEDDING",
                "VECTOR_STORE_FAILED",
            }:
                raise
            diag.degraded_reasons.append(code)
        diag.elapsed_ms["dense"] = round((perf_counter() - before) * 1000, 3)
        if hybrid:
            before = perf_counter()
            try:
                if not self.lexical or not self.lexical.tables:
                    diag.degraded_reasons.append("FTS_UNAVAILABLE")
                else:
                    sparse, complete = await self.lexical.search(
                        list(initial), query, keywords or [], limit
                    )
                    lexical_ok = complete or bool(sparse)
                    if not complete:
                        diag.degraded_reasons.append("FTS_PARTIAL")
            except sqlite3.Error:
                diag.degraded_reasons.append("FTS_QUERY_FAILED")
            diag.elapsed_ms["lexical"] = round((perf_counter() - before) * 1000, 3)
        if not dense_ok and not lexical_ok:
            raise KnowledgeError(
                "RETRIEVAL_UNAVAILABLE", "No scoped retrieval branch is available", 503
            )

        diag.dense_candidates = len(dense)
        diag.lexical_candidates = len(sparse)
        diag.mode = "hybrid" if dense_ok and lexical_ok else "dense" if dense_ok else "lexical"
        candidates = {}
        for rank, hit in enumerate(dense, 1):
            candidates[hit.chunk_id] = RetrievalCandidate(
                chunk_id=hit.chunk_id, distance=hit.distance, dense_rank=rank
            )
        for rank, hit in enumerate(sparse, 1):
            row = candidates.setdefault(hit.chunk_id, RetrievalCandidate(chunk_id=hit.chunk_id))
            row.lexical_rank, row.lexical_score, row.lexical_method = rank, hit.score, hit.method
        fused = reciprocal_rank_fusion(
            [h.chunk_id for h in dense], [h.chunk_id for h in sparse], limit=limit
        )
        result.candidate_ids = [key for key, _ in fused]
        diag.fused_candidates = len(fused)
        for key, value in fused:
            candidates[key].rrf_score = value if hybrid else None
            candidates[key].retrieval_mode = diag.mode

        # 3. SQL 复核当前范围后才将原文发送给重排，重排返回再核验一次。
        async with self._lock:
            resolved = await self.repository.resolve_hits(
                thread_id, initial, [candidates[key] for key, _ in fused]
            )
        if context and context.budget_tracker:
            await context.budget_tracker.check()
        if enable_rerank and (self.settings.rerank_model or "").strip() and self.reranker is None:
            diag.degraded_reasons.append("RERANK_UNAVAILABLE")
        if enable_rerank and self.reranker and len(resolved) > 1:
            before = perf_counter()
            try:
                resolved = await self.reranker.rank(query, resolved)
                diag.reranked = True
            except KnowledgeError as exc:
                if exc.code not in {"RERANK_FAILED", "INVALID_RERANK_RESULT", "RERANK_UNAVAILABLE"}:
                    raise
                diag.degraded_reasons.append(exc.code)
            diag.elapsed_ms["rerank"] = round((perf_counter() - before) * 1000, 3)
        async with self._lock:
            current = await self._current_versions(thread_id, initial)
            selected = [hit for hit in resolved if hit.chunk.version_id in current][:top_k]
            if context and context.budget_tracker:
                await context.budget_tracker.check()
            result.hits = (
                await self.repository.record_hits(context.run_id, thread_id, selected)
                if context and selected
                else selected
            )
        diag.elapsed_ms["total"] = round((perf_counter() - started) * 1000, 3)
        return result

    async def _current_versions(self, thread_id, initial):
        items = await self.repository.authorize_scope(thread_id)
        return {item.active_version_id for item in items if item.active_version_id in initial}

    async def _dense(self, initial, query, limit, diag):
        if not self.embedding or not self.index:
            raise KnowledgeError("DENSE_UNAVAILABLE", "Dense retrieval is unavailable", 503)
        started = perf_counter()
        async with asyncio.timeout(18):
            vector = await self.embedding.embed_query(query)
        diag.elapsed_ms["embedding"] = round((perf_counter() - started) * 1000, 3)
        profile = self.embedding.profile(len(vector))
        self._profile = profile
        matching = [
            version for version, item in initial.items() if item.embedding_profile == profile
        ]
        if not matching:
            raise KnowledgeError(
                "INDEX_REBUILD_REQUIRED", "Index must be rebuilt for this embedding", 409
            )
        return await self.index.search_scoped(
            profile,
            {version: initial[version].source_thread_id for version in matching},
            vector,
            limit,
        )

    async def _check_run(self, context):
        if context.knowledge_service is not self or context.workspace_service is not self.workspace:
            raise KnowledgeError("KNOWLEDGE_NOT_ALLOWED", "Document search is not allowed", 403)
        if context.budget_tracker:
            await context.budget_tracker.check()
        await self.workspace.repository.check_run(context.thread_id, context.run_id)

    async def search(
        self, context, query, document_ids=None, top_k=5, keywords=None
    ) -> SearchResult:
        """Lead 的精确重复仅复用当前活动 Run 的合法回执。"""
        await self._check_run(context)
        query = query.strip()

        async def execute():
            return await self.retrieve(
                context.thread_id, document_ids, query, top_k, keywords=keywords, context=context
            )

        state = context.retrieval_state if isinstance(context, AgentRunContext) else None
        if state is None:
            return await execute()
        async with state.lock:
            # 1. 在不持有索引锁的情况下拍下授权与索引代际，冻结整个检索键。
            await self._check_run(context)
            before = await self._reuse_snapshot(context.thread_id, document_ids)
            if before is None:
                return await execute()
            key = (
                context.run_id,
                context.thread_id,
                query,
                tuple(document_ids) if document_ids is not None else None,
                tuple(keywords) if keywords is not None else None,
                top_k,
                before,
            )
            # 2. 命中仍核验真实回执、当前授权和取消状态。失效则交回原始检索链。
            cached = state.cache.get(key)
            if cached:
                try:
                    await self._assessment_sources(
                        context, [hit.evidence_id for hit in cached.hits]
                    )
                except KnowledgeError as exc:
                    if exc.code != "INVALID_KNOWLEDGE_EVIDENCE":
                        raise
                else:
                    if await self._reuse_snapshot(context.thread_id, document_ids) == before:
                        await self._check_run(context)
                        result = cached.model_copy(deep=True)
                        result.cache_hit = True
                        result.diagnostics.elapsed_ms = {}
                        return result
                state.cache.pop(key, None)
            # 3. 降级、空结果和跨越代际的请求从不进入缓存。
            result = await execute()
            if (
                result.hits
                and not result.diagnostics.degraded_reasons
                and all(hit.evidence_id for hit in result.hits)
                and await self._reuse_snapshot(context.thread_id, document_ids) == before
            ):
                await self._check_run(context)
                state.cache[key] = result.model_copy(deep=True)
            return result

    async def _reuse_snapshot(self, thread_id, document_ids):
        """只为连续两次可核验的 READY 状态建立缓存键。"""
        async with self._lock:
            if (
                self._closing
                or not self.settings.knowledge_enabled
                or self._task is not None
                and not self._task.done()
                or self.settings.knowledge_hybrid_enabled
                and (not self.lexical or self.lexical.state != "ready")
            ):
                return None
            documents = await self.repository.authorize_scope(thread_id, document_ids)
            return (
                self._generation,
                self.settings.knowledge_hybrid_enabled,
                self.settings.knowledge_retrieval_candidates,
                self.lexical.schema_key if self.lexical else None,
                self.embedding.profile_key if self.embedding else None,
                getattr(self.reranker, "model", None),
                tuple(
                    sorted(
                        (
                            doc.document_id,
                            doc.active_version_id,
                            doc.source_thread_id,
                            doc.embedding_profile,
                            doc.base_id,
                            doc.base_name,
                        )
                        for doc in documents
                    )
                ),
            )

    async def list_scope(self, context, offset, limit):
        """只列可用于当前 Run 的文档标识与状态。"""
        await self._check_run(context)
        rows = await self.repository.authorize_scope(context.thread_id)
        documents = []
        for row in rows[offset : offset + limit]:
            status = "UNINDEXED"
            if row.active_version_id:
                current = self._profile
                if current:
                    status = "READY" if row.embedding_profile == current else "REBUILD_REQUIRED"
                else:
                    status = (
                        "READY"
                        if not self.embedding
                        or (row.embedding_profile or "").startswith(
                            self.embedding.profile_key + "-"
                        )
                        else "REBUILD_REQUIRED"
                    )
            documents.append(
                {
                    "document_id": row.document_id,
                    "filename": row.filename,
                    "status": status,
                    "source_thread_id": row.source_thread_id,
                    "base_name": row.base_name,
                }
            )
        return {
            "documents": documents,
            "next_offset": offset + limit if offset + limit < len(rows) else None,
        }

    async def _assessment_sources(self, context, evidence_ids):
        await self._check_run(context)
        async with self._lock:
            evidence = await self.repository.list_evidence(
                context.run_id, context.thread_id, evidence_ids
            )
            visible = await self.repository.authorize_scope(context.thread_id)
            active = {(doc.document_id, doc.active_version_id) for doc in visible}
            if len(evidence) != len(evidence_ids) or any(
                (item.chunk.document_id, item.chunk.version_id) not in active for item in evidence
            ):
                raise KnowledgeError(
                    "INVALID_KNOWLEDGE_EVIDENCE",
                    "Evidence is unavailable for this run and scope",
                    422,
                )
            return evidence

    async def assess(self, context, question, evidence_ids):
        """评估前后核对活动 Run、当前授权与证据身份。"""
        requested = list(dict.fromkeys(evidence_ids))
        evidence = await self._assessment_sources(context, requested)
        if evidence and not self.assessment_model_factory:
            raise KnowledgeError(
                "ASSESSMENT_UNAVAILABLE", "Independent evidence assessment is unavailable", 503
            )
        result = await assess(self.assessment_model_factory, context, question, evidence)
        await self._assessment_sources(context, requested)
        return result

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
            citation_gap_candidate=bool(answer and evidence and not cited),
        )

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
