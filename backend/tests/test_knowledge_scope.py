from functools import partial

from fastapi.testclient import TestClient
from test_knowledge_bases import attach, base, join, thread
from test_knowledge_tools import index_document

from minideerflow.main import create_app


def test_revoked_scope_during_rerank_discards_only_revoked_versions(fake_embeddings):
    app = create_app()
    with TestClient(app) as client:
        source, consumer = thread(client), thread(client)
        own = index_document(client, consumer, b"A copper lantern is in locker 6.")
        external = index_document(client, source, b"A violet compass is in cabinet 17.")
        library = base(client, "Equipment")
        join(client, library, external, source).raise_for_status()
        attach(client, consumer, library).raise_for_status()
        service = app.state.knowledge

        class ConcurrentRevocation:
            async def rank(self, query, hits):
                assert {row.chunk.document_id for row in hits} == {own["id"], external["id"]}
                async with service._lock:
                    await app.state.knowledge_bases.replace_attachments(consumer, [])
                return hits

        service.reranker = ConcurrentRevocation()
        result = client.portal.call(partial(service.retrieve, consumer, None, "compass", 2))
        assert [row.chunk.document_id for row in result.hits] == [own["id"]]


def test_assessment_rechecks_scope_after_model_returns(fake_embeddings):
    import asyncio
    import json
    from threading import Event

    from langchain_core.messages import AIMessage, ToolMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from test_knowledge_tools import call_tool
    from test_lead import ScriptedModel
    from test_runs_api import drain

    started, resume = Event(), Event()

    class Model(ScriptedModel):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            last = messages[-1]
            if not isinstance(last, ToolMessage):
                reply = call_tool("search_knowledge", {"query": "compass", "top_k": 1}, "search")
            elif last.name == "search_knowledge":
                item = json.loads(last.content)["hits"][0]
                reply = call_tool(
                    "assess_knowledge_evidence",
                    {"question": "Where is the compass?", "evidence_ids": [item["id"]]},
                    "grade",
                )
            else:
                reply = AIMessage(content=last.content)
            return ChatResult(generations=[ChatGeneration(message=reply)])

    class Grade:
        async def ainvoke(self, messages, config):
            entry = json.loads(messages[-1].content)["evidence"][0]
            started.set()
            assert await asyncio.to_thread(resume.wait, 8)
            return AIMessage(
                content=json.dumps(
                    {
                        "verdict": "SUFFICIENT",
                        "supported_ids": [entry["id"]],
                        "missing_points": [],
                        "suggested_queries": [],
                    }
                )
            )

    app = create_app()
    with TestClient(app) as client:
        source, consumer = thread(client), thread(client)
        external = index_document(client, source, b"The violet compass is in cabinet 17.")
        library = base(client, "Equipment")
        join(client, library, external, source).raise_for_status()
        attach(client, consumer, library).raise_for_status()
        app.state.runner.model_factory = lambda _: Model(responses=[])
        app.state.knowledge.assessment_model_factory = Grade
        rid = client.post(f"/api/threads/{consumer}/runs", json={"message": "where?"}).json()[
            "run_id"
        ]
        try:
            assert started.wait(6)
            attach(client, consumer).raise_for_status()
        finally:
            resume.set()
        drain(client, app)
        result = client.get(f"/api/runs/{rid}").json()
        assert result["status"] == "SUCCEEDED"
        assert "INVALID_KNOWLEDGE_EVIDENCE" in result["answer"]
        assert len(client.get(f"/api/runs/{rid}/knowledge/evidence").json()["evidence"]) == 1


def test_cached_receipt_cannot_be_served_after_scope_is_revoked(fake_embeddings, monkeypatch):
    import json

    from langchain_core.messages import AIMessage, ToolMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from test_knowledge_tools import ask, call_tool
    from test_lead import ScriptedModel

    class Model(ScriptedModel):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            last = messages[-1]
            if not isinstance(last, ToolMessage):
                reply = call_tool("search_knowledge", {"query": "compass"}, "first")
            elif last.tool_call_id == "first":
                reply = call_tool("search_knowledge", {"query": "compass"}, "second")
            else:
                assert not json.loads(last.content)["hits"]
                reply = AIMessage(content="当前无授权来源。")
            return ChatResult(generations=[ChatGeneration(message=reply)])

    app = create_app()
    with TestClient(app) as client:
        source, consumer = thread(client), thread(client)
        external = index_document(client, source, b"private fixture compass location")
        library = base(client, "Equipment")
        join(client, library, external, source).raise_for_status()
        attach(client, consumer, library).raise_for_status()
        original = app.state.knowledge.search
        invocations = 0

        async def revoke_before_repeat(*args, **kwargs):
            nonlocal invocations
            invocations += 1
            if invocations == 2:
                await app.state.knowledge_bases.replace_attachments(consumer, [])
            return await original(*args, **kwargs)

        monkeypatch.setattr(app.state.knowledge, "search", revoke_before_repeat)
        app.state.runner.model_factory = lambda _: Model(responses=[])
        run = ask(client, app, consumer)
        first, second = [json.loads(call["result"]) for call in run["tool_calls"]]
        assert first["hits"] and not second["hits"]
        assert not second["retrieval_feedback"]["cache_hit"]
        assert len(client.get(f"/api/runs/{run['id']}/knowledge/evidence").json()["evidence"]) == 1
