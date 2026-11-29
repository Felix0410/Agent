"""Chroma 只保存向量和标识，原文与索引可见性由 SQLite 管理。"""

import asyncio
import math
from pathlib import Path

from minideerflow.knowledge.models import ChunkRecord, KnowledgeError, VectorHit


async def _chroma_call(method, *args):
    # 调用方取消时，先等同步请求退出，以免服务锁提前释放、清理与查询竞争。
    task = asyncio.create_task(asyncio.to_thread(method, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise
    except KnowledgeError:
        raise
    except Exception:  # noqa: BLE001 - 驱动错误不能将数据目录或底层参数带到调用方。
        raise KnowledgeError("VECTOR_STORE_FAILED", "Vector store operation failed", 503) from None


class ChromaIndex:
    def __init__(self, path: Path) -> None:
        import chromadb
        from chromadb.config import Settings

        self.client = chromadb.PersistentClient(
            path=str(path), settings=Settings(anonymized_telemetry=False)
        )

    def _collection(self, profile: str, *, create: bool = False):
        name = f"knowledge-{profile}"
        if create:
            return self.client.get_or_create_collection(
                name,
                embedding_function=None,
                configuration={"hnsw": {"space": "cosine"}},
            )
        return self.client.get_collection(name, embedding_function=None)

    def _upsert(
        self, profile: str, thread_id: str, chunks: list[ChunkRecord], vectors: list[list[float]]
    ) -> None:
        self._collection(profile, create=True).upsert(
            ids=[chunk.id for chunk in chunks],
            embeddings=vectors,
            metadatas=[
                {
                    "thread_id": thread_id,
                    "document_id": chunk.document_id,
                    "version_id": chunk.version_id,
                    "chunk_id": chunk.id,
                }
                for chunk in chunks
            ],
        )

    async def upsert(
        self, profile: str, thread_id: str, chunks: list[ChunkRecord], vectors: list[list[float]]
    ) -> None:
        """写入 staging 版本的一个批次，不把原文复制到向量库。"""
        await _chroma_call(self._upsert, profile, thread_id, chunks, vectors)

    def _version_ids(self, profile: str, thread_id: str, version_id: str) -> set[str]:
        result = self._collection(profile).get(
            where={"$and": [{"thread_id": thread_id}, {"version_id": version_id}]},
            include=[],
        )
        return set(result["ids"])

    async def verify(
        self, profile: str, thread_id: str, version_id: str, expected: set[str]
    ) -> None:
        """发布前校验完整版本的向量 ID 集合。"""
        if await _chroma_call(self._version_ids, profile, thread_id, version_id) != expected:
            raise KnowledgeError("INDEX_INCOMPLETE", "Incomplete vector index", 503)

    def _delete_document(self, profile: str, thread_id: str, document_id: str, version_id: str):
        from chromadb.errors import NotFoundError

        try:
            collection = self._collection(profile)
        except NotFoundError:
            return
        collection.delete(
            where={
                "$and": [
                    {"thread_id": thread_id},
                    {"document_id": document_id},
                    {"version_id": version_id},
                ]
            }
        )

    async def delete_document(
        self, profile: str, thread_id: str, document_id: str, version_id: str
    ) -> None:
        """删除特定文档的单个版本，可安全重复执行。"""
        await _chroma_call(self._delete_document, profile, thread_id, document_id, version_id)

    def _search(
        self,
        profile: str,
        thread_ids: list[str],
        version_ids: list[str],
        vector: list[float],
        top_k: int,
    ) -> list[VectorHit]:
        result = self._collection(profile).query(
            query_embeddings=[vector],
            n_results=top_k,
            where={
                "$and": [{"thread_id": {"$in": thread_ids}}, {"version_id": {"$in": version_ids}}]
            },
            include=["distances"],
        )
        return [
            VectorHit(chunk_id=chunk_id, distance=distance)
            for chunk_id, distance in zip(result["ids"][0], result["distances"][0], strict=True)
            if math.isfinite(distance)
        ]

    async def search(
        self, profile: str, thread_id: str, version_ids: list[str], vector: list[float], top_k: int
    ) -> list[VectorHit]:
        """强制带 Thread 和当前可见版本过滤，距离越小越接近。"""
        if not version_ids:
            return []
        return await self.search_scoped(
            profile, {version: thread_id for version in version_ids}, vector, top_k
        )

    async def search_scoped(self, profile, allowed_sources, vector, top_k) -> list[VectorHit]:
        """查询使用源 Thread 与版本过滤，授权 pair 由 SQLite 核对。"""
        if not allowed_sources:
            return []
        return await _chroma_call(
            self._search,
            profile,
            sorted(set(allowed_sources.values())),
            list(allowed_sources),
            vector,
            top_k,
        )
