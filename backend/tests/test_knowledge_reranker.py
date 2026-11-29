"""验证 oMLX 响应映射与重排期间的索引竞态。"""

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from test_knowledge_tools import LookupModel, ask, index_document

from minideerflow.config import Settings
from minideerflow.knowledge.models import KnowledgeError
from minideerflow.knowledge.reranker import RerankProvider
from minideerflow.main import create_app


def provider(handler):
    return RerankProvider(
        Settings(
            embedding_base_url="http://127.0.0.1:8000/v1",
            embedding_api_key="synthetic",
            rerank_model="Qwen3-Reranker-0.6B-4bit",
        ),
        transport=httpx.MockTransport(handler),
    )


def rerank_response(*scores):
    return httpx.Response(
        200,
        json={
            "model": "Qwen3-Reranker-0.6B-4bit",
            "results": [
                {"index": index, "relevance_score": score, "document": {"text": "untrusted"}}
                for index, score in enumerate(scores)
            ],
        },
    )


def test_rerank_uses_scoped_candidates_before_top_k(fake_embeddings, monkeypatch):
    requests = []

    def rerank(request):
        assert request.url.path == "/v1/rerank"
        assert request.headers["Authorization"] == "Bearer synthetic"
        body = json.loads(request.content)
        requests.append(body)
        assert [text.strip() for text in body["documents"]] == ["violet compass", "copper lantern"]
        assert body["top_n"] == 2 and body["return_documents"] is False
        return rerank_response(0.1, 0.9)

    monkeypatch.setenv("RERANK_MODEL", "Qwen3-Reranker-0.6B-4bit")
    monkeypatch.setattr("minideerflow.main.RerankProvider", lambda _: provider(rerank))
    app = create_app()
    with TestClient(app) as client:
        assert client.get("/api/knowledge/status").json()["rerank_available"]
        thread = client.post("/api/threads", json={}).json()["id"]
        other = client.post("/api/threads", json={}).json()["id"]
        doc = index_document(client, thread, b"violet compass\n\ncopper lantern")
        index_document(client, other, b"another compass")
        app.state.runner.model_factory = lambda _: LookupModel(
            responses=[],
            arguments={"query": "compass", "top_k": 1},
        )
        result = ask(client, app, thread)
        assert len(requests) == 1
        payload = json.loads(result["tool_calls"][0]["result"])["hits"]
        assert len(payload) == 1
        assert payload[0]["source_text"] == "copper lantern"
        assert payload[0]["rerank_score"] == 0.9
        assert payload[0]["distance"] == 1.0
        evidence = client.get(f"/api/runs/{result['id']}/knowledge/evidence").json()["evidence"]
        assert len(evidence) == 1 and evidence[0]["cited"]
        assert evidence[0]["chunk"]["document_id"] == doc["id"]


def test_rerank_rechecks_version_after_removal(fake_embeddings):
    app = create_app()
    with TestClient(app) as client:
        thread = client.post("/api/threads", json={}).json()["id"]
        doc = index_document(client, thread, b"violet compass\n\ncopper lantern")
        service = app.state.knowledge

        async def remove_during_rerank(request):
            await asyncio.wait_for(service.drop_index(thread, doc["id"]), 2)
            return rerank_response(0.2, 0.9)

        service.reranker = provider(remove_during_rerank)
        assert client.portal.call(service.search_chunks, thread, None, "compass", 1) == []


def test_rerank_rejects_duplicate_indices_and_remote_url(fake_embeddings):
    with pytest.raises(ValueError, match="loopback"):
        RerankProvider(Settings(embedding_base_url="https://example.com/v1"))

    def malformed(request):
        response = rerank_response(0.2, 0.9).json()
        response["results"][1]["index"] = 0
        return httpx.Response(200, json=response)

    app = create_app()
    with TestClient(app) as client:
        thread = client.post("/api/threads", json={}).json()["id"]
        index_document(client, thread, b"violet compass\n\ncopper lantern")
        service = app.state.knowledge
        service.reranker = provider(malformed)
        with pytest.raises(KnowledgeError) as error:
            client.portal.call(service.search_chunks, thread, None, "compass", 1)
        assert error.value.code == "INVALID_RERANK_RESULT"
