"""使用真实 LangChain ToolRuntime 和隔离 Chroma 检查工具范围。"""

import asyncio
import json
from threading import Event

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from test_knowledge_api import upload_document, wait_document
from test_lead import ScriptedModel
from test_runs_api import drain

from minideerflow.knowledge.models import ChunkRecord, KnowledgeHit
from minideerflow.main import create_app
from minideerflow.runtime import runner
from minideerflow.tools.knowledge_tools import _reply, search_knowledge


def call_tool(name, args, id_="lookup"):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": id_}])


def ask(client, app, thread, message="question"):
    response = client.post(f"/api/threads/{thread}/runs", json={"message": message})
    assert response.status_code == 202, response.text
    drain(client, app)
    result = client.get(f"/api/runs/{response.json()['run_id']}").json()
    assert result["status"] == "SUCCEEDED", result
    return result


def index_document(client, thread, data, name="test.txt"):
    file = upload_document(client, thread, data, name)
    response = client.post(f"/api/threads/{thread}/documents/{file}/index")
    assert response.status_code == 202, response.text
    return wait_document(client, thread, "READY", file_id=file)


class LookupModel(ScriptedModel):
    """只生成测试指定的调用，最终使用真实工具返回的 ID。"""

    arguments: dict
    append_answer: str = ""

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen.append(list(messages))
        last = messages[-1]
        if isinstance(last, ToolMessage):
            if last.content.startswith("ERROR["):
                answer = last.content
            else:
                hits = json.loads(last.content)["hits"]
                answer = " ".join(f"{hit['source_text']} [K:{hit['id']}]" for hit in hits)
                answer = answer or "资料不足"
            response = AIMessage(content=answer + self.append_answer)
        else:
            response = call_tool("search_knowledge", self.arguments)
        return ChatResult(generations=[ChatGeneration(message=response)])


def test_scoped_lookup_rejects_unknown_thread_and_runtime_parameters(monkeypatch, fake_embeddings):
    app = create_app()
    with TestClient(app) as client:
        thread = client.post("/api/threads", json={}).json()["id"]
        other = client.post("/api/threads", json={}).json()["id"]
        compass = index_document(client, thread, b"violet compass")
        lantern = index_document(client, thread, b"copper lantern", "other.txt")
        foreign = index_document(client, other, b"foreign compass")
        assert set(search_knowledge.tool_call_schema.model_json_schema()["properties"]) == {
            "query",
            "document_ids",
            "top_k",
            "keywords",
        }
        assert "search_web" not in app.state.tool_registry.names
        assert "document-analysis" in {skill["name"] for skill in client.get("/api/skills").json()}

        def execute(args):
            app.state.runner.model_factory = lambda _: LookupModel(responses=[], arguments=args)
            return ask(client, app, thread)

        run = execute({"query": "compass", "document_ids": [lantern["id"]]})
        assert "copper lantern" in run["answer"]
        assert "violet compass" not in run["answer"]
        assert run["tool_calls"][0]["ok"]
        assert (run["tool_calls"][0]["args"]["document_ids"]) == [lantern["id"]]
        run = execute({"query": "compass"})
        assert "violet compass" in run["answer"] and "copper lantern" in run["answer"]
        assert "foreign compass" not in run["answer"]
        assert (
            "INVALID_DOCUMENT_SCOPE"
            in execute(
                {
                    "query": "compass",
                    "document_ids": [compass["id"], foreign["id"]],
                }
            )["answer"]
        )
        assert "TOOL_INVALID_ARGS" in execute({"query": "compass", "thread_id": other})["answer"]
        assert "资料不足" == execute({"query": "compass", "document_ids": []})["answer"]


def test_serialized_previews_are_exact_and_bounded():
    hits = []
    for n in range(5):
        source = "\x01" * 1200
        chunk = ChunkRecord(
            id="c" * 64,
            document_id="d" * 36,
            version_id="v",
            ordinal=n,
            source_text=source,
            section="𠮷" * 500,
            page_numbers=tuple(range(1, 101)),
            source_ref="#/texts/0",
            source_offsets=(0, 1200),
            line_range=None,
        )
        hits.append(
            KnowledgeHit(
                chunk=chunk,
                filename="𠮷" * 116 + ".pdf",
                distance=0.0,
                evidence_id=str(n),
            )
        )
    reply = _reply(hits)
    assert len(reply.encode()) < 12288
    payload = json.loads(reply)["hits"]
    assert len(payload) == 5 and all(item["preview_only"] for item in payload)
    for n, item in enumerate(payload):
        assert item["id"] == str(n)
        assert item["page_numbers"] == list(range(1, 101))
        assert item["source_text"] and hits[n].chunk.source_text.startswith(item["source_text"])


def test_cancel_during_embedding_is_not_retried(monkeypatch, fake_embeddings):
    entered = Event()
    calls = []

    async def blocked(query):
        calls.append(query)
        entered.set()
        await asyncio.Future()

    monkeypatch.setattr(fake_embeddings, "embed_query", blocked)
    monkeypatch.setattr(
        runner,
        "build_chat_model",
        lambda _: LookupModel(responses=[], arguments={"query": "compass"}),
    )
    app = create_app()
    with TestClient(app) as client:
        thread = client.post("/api/threads", json={}).json()["id"]
        index_document(client, thread, b"violet compass")
        run_id = client.post(f"/api/threads/{thread}/runs", json={"message": "lookup"}).json()[
            "run_id"
        ]
        assert entered.wait(5)
        assert client.post(f"/api/runs/{run_id}/cancel").status_code in (200, 202)
        drain(client, app)
        assert calls == ["compass"]
        assert client.get(f"/api/runs/{run_id}").json()["status"] == "CANCELLED"
        assert client.get(f"/api/runs/{run_id}/knowledge/evidence").json()["evidence"] == []


def test_knowledge_followup_after_native_summary(monkeypatch, fake_embeddings):
    monkeypatch.setenv("SUMMARIZATION_TRIGGER_TOKENS", "256")
    monkeypatch.setenv("SUMMARIZATION_TRIGGER_MESSAGES", "5")
    monkeypatch.setenv("SUMMARIZATION_KEEP_MESSAGES", "3")

    class SummarizingLookup(LookupModel):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            if not any(message.type == "system" for message in messages):
                return ChatResult(
                    generations=[
                        ChatGeneration(
                            message=AIMessage(content="Synthetic summary of earlier turns.")
                        )
                    ]
                )
            return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)

    monkeypatch.setattr(
        runner,
        "build_chat_model",
        lambda _: SummarizingLookup(responses=[], arguments={"query": "compass"}),
    )
    app = create_app()
    with TestClient(app) as client:
        thread = client.post("/api/threads", json={}).json()["id"]
        index_document(client, thread, b"violet compass")
        ids = set()
        compactions = 0
        for turn in range(1, 5):
            run = ask(client, app, thread, f"Turn {turn}. " + "A detailed follow-up. " * 45)
            assert len(run["tool_calls"]) == 1 and run["tool_calls"][0]["ok"]
            ref = client.get(f"/api/runs/{run['id']}/knowledge/evidence").json()
            assert len(ref["evidence"]) == 1 and ref["evidence"][0]["cited"]
            ids.add(ref["evidence"][0]["id"])
            compactions += client.get(f"/api/runs/{run['id']}/usage").json()["compaction_count"]
        assert len(ids) == 4 and compactions >= 1


def test_concurrent_exact_retrieval_reuses_receipt_and_keeps_tool_counts(fake_embeddings):
    class ParallelLookup(ScriptedModel):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            last = messages[-1]
            if isinstance(last, ToolMessage):
                hit = json.loads(last.content)["hits"][0]
                reply = AIMessage(content=f"位置 [K:{hit['id']}]")
            else:
                reply = AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "search_knowledge", "args": {"query": query}, "id": f"query-{i}"}
                        for i, query in enumerate(("compass", " compass "))
                    ],
                )
            return ChatResult(generations=[ChatGeneration(message=reply)])

    app = create_app()
    with TestClient(app) as client:
        thread = client.post("/api/threads", json={}).json()["id"]
        index_document(client, thread, b"The compass is in the cabinet.")
        app.state.runner.model_factory = lambda _: ParallelLookup(responses=[])
        run = ask(client, app, thread)
        replies = [json.loads(call["result"]) for call in run["tool_calls"]]
        assert len(replies) == 2
        assert {row["hits"][0]["id"] for row in replies} == {replies[0]["hits"][0]["id"]}
        assert sorted(row["retrieval_feedback"]["cache_hit"] for row in replies) == [False, True]
        diagnostic = client.get(f"/api/runs/{run['id']}/usage").json()["retrieval_diagnostics"]
        assert diagnostic["search_tool_calls"] == 2
        assert diagnostic["recorded_retrievals"] == diagnostic["cache_hits"] == 1
        # 新 Run 仍产生自己的回执，不使用上轮状态。
        later = ask(client, app, thread)
        assert (
            json.loads(later["tool_calls"][0]["result"])["hits"][0]["id"]
            != replies[0]["hits"][0]["id"]
        )
