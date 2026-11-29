"""通过官方 OpenAIEmbeddings 发送用户明确允许处理的片段。"""

import hashlib
import json
import math
from urllib.parse import urlsplit

from minideerflow.config import Settings
from minideerflow.knowledge.models import KnowledgeError

DEFAULT_BASE_URL = "https://api.openai.com/v1"


def embedding_configured(settings: Settings) -> bool:
    return bool(
        settings.embedding_model
        and settings.embedding_model.strip()
        and settings.embedding_api_key
        and settings.embedding_api_key.get_secret_value().strip()
    )


class EmbeddingProvider:
    def __init__(self, settings: Settings) -> None:
        from langchain_openai import OpenAIEmbeddings

        endpoint = (settings.embedding_base_url or DEFAULT_BASE_URL).strip().rstrip("/")
        url = urlsplit(endpoint)
        if url.scheme not in {"http", "https"} or not url.hostname:
            raise ValueError("Invalid embedding endpoint")
        model = (settings.embedding_model or "").strip()
        self.batch_size = settings.embedding_batch_size
        # 标识采用结构化端点和模型的哈希，忽略用户信息、query 和片段。
        base_identity = (url.scheme, url.hostname, url.port, url.path)
        self.profile_key = hashlib.sha256(
            json.dumps(("cosine-v1", base_identity, model)).encode()
        ).hexdigest()[:48]
        self.client = OpenAIEmbeddings(
            model=model,
            api_key=settings.embedding_api_key,
            base_url=endpoint,
            chunk_size=self.batch_size,
            timeout=settings.embedding_timeout_seconds,
            max_retries=0,
            check_embedding_ctx_length=False,
        )

    def profile(self, dimension: int) -> str:
        """同一模型端点在维度变化后进入独立 collection。"""
        return f"{self.profile_key}-{dimension}"

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """通过官方异步方法提交一个受限批次，输出按输入顺序验证。"""
        try:
            vectors = await self.client.aembed_documents(texts, chunk_size=self.batch_size)
        except Exception:  # noqa: BLE001 - Provider 异常可能包含文档或认证头。
            raise KnowledgeError("EMBEDDING_FAILED", "Document embedding failed", 502) from None
        return validate_vectors(vectors, len(texts))

    async def embed_query(self, query: str) -> list[float]:
        """同一模型和端点处理查询，不启用本地兜底向量。"""
        try:
            vector = await self.client.aembed_query(query)
        except Exception:  # noqa: BLE001 - Provider 异常可能包含用户内容。
            raise KnowledgeError("EMBEDDING_FAILED", "Query embedding failed", 502) from None
        return validate_vectors([vector], 1)[0]


def validate_vectors(vectors: list[list[float]], count: int) -> list[list[float]]:
    """校验数量、统一维度、可用于 Chroma f32 的有限非零值。"""
    if len(vectors) != count or not vectors or not vectors[0]:
        raise KnowledgeError("INVALID_EMBEDDING", "Embedding count or dimension is invalid", 502)
    dim = len(vectors[0])
    for vector in vectors:
        if (
            len(vector) != dim
            or any(not math.isfinite(value) or abs(value) > 3.4e38 for value in vector)
            or not any(abs(value) >= 1e-45 for value in vector)
        ):
            raise KnowledgeError("INVALID_EMBEDDING", "Embedding is invalid", 502)
    return vectors
