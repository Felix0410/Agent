import asyncio
import json

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from test_knowledge_tools import ask
from test_memory_api import MemoryModel, candidate, configure_memory, new_thread, wait_job

from minideerflow.main import create_app
from minideerflow.runtime import runner


class SemanticEmbedding:
    profile_key = "memory-test"

    def profile(self, dim):
        return f"{self.profile_key}-{dim}"

    async def embed_query(self, text):
        if any(word in text.lower() for word in ("algorithm", "java", "python", "jvm", "sorting")):
            return [1.0, 0.0]
        return [0.0, 1.0]

    async def embed_documents(self, texts):
        return [await self.embed_query(text) for text in texts]


class RecallModel(MemoryModel):
    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        system = str(messages[0].content)
        if system.startswith("Decide whether"):
            existing = json.loads(messages[-1].content)["existing"]
            response = json.dumps(
                {
                    "action": "MERGE",
                    "target_id": existing["id"],
                    "expected_revision": existing["revision"],
                    "reason": "Same choice",
                }
            )
        elif "JVM examples" in str(messages[-1].content) and system.startswith("Extract durable"):
            statement = json.loads(messages[-1].content)["user_statement"]
            response = json.dumps({"candidates": [candidate(statement, content="JVM examples")]})
        elif "<prior_memory_json>" in system and not system.startswith("Extract durable"):
            start = system.split("<prior_memory_json>", 1)[1].split("</prior_memory_json>", 1)[0]
            response = "Using " + json.loads(start)[0]["content"]
        else:
            return super()._generate(messages, stop, run_manager, **kwargs)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=response))])


def configure_recall(monkeypatch):
    configure_memory(monkeypatch)
    monkeypatch.setenv("EMBEDDING_MODEL", "synthetic")
    monkeypatch.setenv("EMBEDDING_API_KEY", "synthetic")
    monkeypatch.setenv("EMBEDDING_BASE_URL", "http://127.0.0.1:9000/v1")
    monkeypatch.setattr("minideerflow.main.EmbeddingProvider", lambda _: SemanticEmbedding())
    monkeypatch.setattr(runner, "build_chat_model", lambda _: RecallModel(responses=[]))


def test_cross_thread_recall_merge_revision_forget_and_timeout(monkeypatch):
    configure_recall(monkeypatch)
    monkeypatch.setenv("MEMORY_RECALL_TIMEOUT_SECONDS", "0.15")
    app = create_app()
    with TestClient(app) as client:
        first, second = new_thread(client), new_thread(client)
        original = ask(client, app, first, "I prefer Java examples for algorithms")
        assert wait_job(client, original["id"])["status"] == "DONE"
        equivalent = ask(client, app, second, "I prefer JVM examples for algorithms")
        wait_job(client, equivalent["id"])
        (entry,) = client.get("/api/memory/entries").json()
        assert entry["content"] == "Java examples" and len(entry["sources"]) == 2
        assert entry["index_status"] == "READY"
        used = ask(client, app, second, "Teach sorting")
        assert used["answer"] == "Using Java examples"
        snapshot = client.get(f"/api/runs/{used['id']}/memory").json()
        assert snapshot["status"] == "available" and snapshot["references"][0]["revision"] == 1
        assert ask(client, app, second, "What's the weather?")["answer"] == "ok"

        corrected = ask(client, app, new_thread(client), "Correction: use Python examples instead")
        wait_job(client, corrected["id"])
        new = ask(client, app, new_thread(client), "Teach sorting")
        assert new["answer"] == "Using Python examples"
        previous = client.get(f"/api/runs/{used['id']}/memory").json()
        assert not previous["references"][0]["current"]
        assert client.delete(f"/api/memory/entries/{entry['id']}").status_code == 204
        assert ask(client, app, new_thread(client), "Teach sorting")["answer"] == "ok"

        async def hang(text):
            await asyncio.Event().wait()

        monkeypatch.setattr(app.state.memory.index, "query", hang)
        degraded = ask(client, app, second, "Teach sorting")
        assert degraded["status"] == "SUCCEEDED"
        assert client.get(f"/api/runs/{degraded['id']}/memory").json()["status"] == "degraded"


def test_remote_embedding_is_opt_in_and_service_failure_is_isolated(monkeypatch):
    configure_recall(monkeypatch)
    monkeypatch.setenv("EMBEDDING_BASE_URL", "https://remote.example/v1")
    app = create_app()
    with TestClient(app) as client:
        assert app.state.memory.index is None

        async def fail(run):
            raise RuntimeError("synthetic failure")

        monkeypatch.setattr(app.state.memory, "recall", fail)
        assert ask(client, app, new_thread(client), "hello")["answer"] == "ok"
