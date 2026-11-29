"""使用 Embedding 同址的本地 oMLX 接口重排原文候选。"""

import asyncio
import math
from urllib.parse import urlsplit

import httpx

from minideerflow.config import Settings
from minideerflow.knowledge.models import KnowledgeError, KnowledgeHit

RERANK_CANDIDATES = 20


class RerankProvider:
    """按本地服务返回的索引映射原文，不接受服务返回的替代文本。"""

    def __init__(self, settings: Settings, *, transport=None) -> None:
        base = (settings.embedding_base_url or "").strip().rstrip("/")
        url = urlsplit(base)
        if (
            url.scheme not in {"http", "https"}
            or url.hostname not in {"127.0.0.1", "localhost", "::1"}
            or url.username is not None
            or url.query
            or url.fragment
            or not settings.embedding_api_key
        ):
            raise ValueError("Reranking requires an explicit loopback Embedding endpoint and key")
        self._endpoint = base + "/rerank"
        self._key = settings.embedding_api_key
        self._transport = transport
        self.model = (settings.rerank_model or "").strip()

    async def rank(self, query: str, hits: list[KnowledgeHit]) -> list[KnowledgeHit]:
        """验证所有候选各有一个有限分数，按分数降序排列，同分沿用召回顺序。"""
        # 1. 只发送查询和已核验的切片。请求有总时限，不重试，也不跟随重定向。
        try:
            async with (
                asyncio.timeout(12),
                httpx.AsyncClient(timeout=12, trust_env=False, transport=self._transport) as client,
            ):
                response = await client.post(
                    self._endpoint,
                    headers={"Authorization": "Bearer " + self._key.get_secret_value()},
                    json={
                        "model": self.model,
                        "query": query,
                        "documents": [hit.chunk.source_text for hit in hits],
                        "top_n": len(hits),
                        "return_documents": False,
                    },
                )
                response.raise_for_status()
                result = response.json()
        except (httpx.HTTPError, TimeoutError, ValueError):
            raise KnowledgeError("RERANK_FAILED", "Local reranking failed", 502) from None

        # 2. 检查模型、候选索引和分数。原文、文档及引用身份始终取自 SQLite。
        rows = result.get("results") if isinstance(result, dict) else None
        if (
            not isinstance(rows, list)
            or len(rows) != len(hits)
            or result.get("model") != self.model
        ):
            raise KnowledgeError("INVALID_RERANK_RESULT", "Invalid reranking response", 502)
        scores: dict[int, float] = {}
        for row in rows:
            position = row.get("index") if isinstance(row, dict) else None
            score = row.get("relevance_score") if isinstance(row, dict) else None
            if (
                type(position) is not int
                or not 0 <= position < len(hits)
                or position in scores
                or type(score) not in (float, int)
                or not -1e100 <= score <= 1e100
                or not math.isfinite(score)
            ):
                raise KnowledgeError("INVALID_RERANK_RESULT", "Invalid reranking response", 502)
            scores[position] = score
        return [
            hits[position].model_copy(update={"rerank_score": scores[position]})
            for position in sorted(scores, key=lambda item: (-scores[item], item))
        ]
