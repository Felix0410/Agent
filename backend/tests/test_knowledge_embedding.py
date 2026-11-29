import asyncio

import httpx
import pytest
from langchain_openai import OpenAIEmbeddings
from pydantic import SecretStr

from minideerflow.config import Settings
from minideerflow.knowledge.embedding import EmbeddingProvider, validate_vectors
from minideerflow.knowledge.models import KnowledgeError


@pytest.mark.parametrize(
    "vectors,count",
    [([], 1), ([[0, 0]], 1), ([[float("nan")]], 1), ([[1], [1, 2]], 2), ([[1]], 2)],
)
def test_vector_validation(vectors, count):
    with pytest.raises(KnowledgeError, match="invalid"):
        validate_vectors(vectors, count)


def test_openai_embedding_adapter_uses_raw_text(monkeypatch):
    import json

    requests = []

    def response(request):
        body = json.loads(request.content)
        requests.append(body)
        inputs = body["input"]
        if isinstance(inputs, str):
            inputs = [inputs]
        return httpx.Response(
            200,
            json={
                "data": [
                    {"object": "embedding", "index": i, "embedding": [1.0, 0.0]}
                    for i in range(len(inputs))
                ],
                "model": "demo",
                "object": "list",
            },
        )

    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as transport:
            kwargs = {"http_async_client": transport}
            monkeypatch.setattr(
                "langchain_openai.OpenAIEmbeddings", lambda **kw: OpenAIEmbeddings(**kw, **kwargs)
            )
            provider = EmbeddingProvider(
                Settings(
                    embedding_model="demo",
                    embedding_api_key=SecretStr("synthetic"),
                    embedding_base_url="https://embedding.example/v1",
                )
            )
            assert await provider.embed_documents(["原文", "sample"]) == [[1, 0], [1, 0]]
            assert await provider.embed_query("query") == [1, 0]
            assert [body["input"] for body in requests] == [["原文", "sample"], ["query"]]

    asyncio.run(check())
