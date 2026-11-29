"""隔离 SQLite、真实 Chroma、Thread 与 Checkpoint 的长期记忆回归。"""

import json
from pathlib import Path

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from test_knowledge_tools import ask
from test_memory_api import new_thread, wait_job
from test_memory_multithread import RecallModel, configure_recall

from minideerflow.main import create_app
from minideerflow.runtime import runner
from minideerflow.runtime.checkpoints import thread_config

GOLD = json.loads((Path(__file__).parent / "fixtures/memory/gold.json").read_text(encoding="utf-8"))


class SummarizingRecallModel(RecallModel):
    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if not any(message.type == "system" for message in messages):
            reply = AIMessage(content="Synthetic summary of recent turns.")
            return ChatResult(generations=[ChatGeneration(message=reply)])
        return super()._generate(messages, stop, run_manager, **kwargs)


def test_persistent_recall_and_native_summary_keep_runtime_boundaries(monkeypatch):
    configure_recall(monkeypatch)
    monkeypatch.setenv("SUMMARIZATION_TRIGGER_TOKENS", "128")
    monkeypatch.setenv("SUMMARIZATION_TRIGGER_MESSAGES", "4")
    monkeypatch.setenv("SUMMARIZATION_KEEP_MESSAGES", "2")
    monkeypatch.setattr(runner, "build_chat_model", lambda _: SummarizingRecallModel(responses=[]))
    assert len(GOLD["memory"]) == 10
    app = create_app()
    with TestClient(app) as client:
        origin = new_thread(client)
        first = ask(client, app, origin, "I prefer Java examples for algorithms")
        assert wait_job(client, first["id"])["status"] == "DONE"
        second = new_thread(client)
        java = ask(client, app, second, "Teach sorting algorithms")
        assert java["answer"] == "Using Java examples"
        fixed = ask(client, app, new_thread(client), "Correction: use Python examples instead")
        wait_job(client, fixed["id"])

        fourth = new_thread(client)
        compactions = 0
        for n in range(5):
            result = ask(
                client, app, fourth, "Teach sorting again. " + f"Synthetic detail number {n}. " * 35
            )
            assert result["answer"] == "Using Python examples"
            compactions += client.get(f"/api/runs/{result['id']}/usage").json()["compaction_count"]
        assert compactions >= 1
        checkpoint = client.portal.call(app.state.checkpointer.aget_tuple, thread_config(fourth))
        assert all(
            "prior_memory_json" not in str(msg.content)
            for msg in checkpoint.checkpoint["channel_values"]["messages"]
        )

    app = create_app()
    with TestClient(app) as client:
        remembered = ask(client, app, new_thread(client), "Teach sorting algorithms")
        assert remembered["answer"] == "Using Python examples"
        (entry,) = client.get("/api/memory/entries").json()
        assert client.delete(f"/api/memory/entries/{entry['id']}").status_code == 204
        assert (
            client.get(f"/api/runs/{first['id']}")
            .json()["input_message"]
            .startswith("I prefer Java")
        )
    app = create_app()
    with TestClient(app) as client:
        forgotten = ask(client, app, new_thread(client), "Teach sorting algorithms")
        assert forgotten["answer"] == "ok"
        assert client.get(f"/api/runs/{forgotten['id']}/memory").json()["references"] == []
