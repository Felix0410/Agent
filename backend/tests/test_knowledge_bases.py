from uuid import uuid4

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from test_knowledge_tools import LookupModel, ask, call_tool, index_document
from test_lead import ScriptedModel

from minideerflow.main import create_app


def thread(client):
    return client.post("/api/threads", json={}).raise_for_status().json()["id"]


def base(client, name):
    return client.post("/api/knowledge-bases", json={"name": name}).raise_for_status().json()["id"]


def join(client, base_id, document, source):
    return client.post(
        f"/api/knowledge-bases/{base_id}/documents",
        json={
            "document_id": document["id"],
            "source_thread_id": source,
        },
    )


def attach(client, thread_id, *bases):
    return client.put(f"/api/threads/{thread_id}/knowledge-bases", json={"base_ids": bases})


def test_persistent_base_authorization_without_workspace_extension(fake_embeddings):
    app = create_app()
    with TestClient(app) as client:
        source, consumer = thread(client), thread(client)
        doc = index_document(client, source, b"The violet compass is stored in cabinet 17.")
        library, second = base(client, "Equipment"), base(client, "Backup")
        assert join(client, library, doc, consumer).status_code == 404
        for key in (library, second):
            assert join(client, key, doc, source).status_code == 200
        assert client.get(f"/api/threads/{consumer}/knowledge-scope").json() == []
        app.state.runner.model_factory = lambda _: LookupModel(
            responses=[],
            arguments={"query": "compass", "document_ids": [doc["id"]]},
        )
        assert "INVALID_DOCUMENT_SCOPE" in ask(client, app, consumer)["answer"]
        assert attach(client, consumer, library, second).status_code == 204
        assert attach(client, consumer, library, str(uuid4())).status_code == 404
        assert len(client.get(f"/api/threads/{consumer}/knowledge-bases").json()) == 2
        scope = client.get(f"/api/threads/{consumer}/knowledge-scope").json()
        assert len(scope) == 1 and scope[0]["source_thread_id"] == source

        run = ask(client, app, consumer)
        url = f"/api/runs/{run['id']}/knowledge/evidence"
        (evidence,) = client.get(url).json()["evidence"]
        assert evidence["cited"] and evidence["thread_id"] == consumer
        assert evidence["source_thread_id"] == source and evidence["base_name"] == "Equipment"
        assert client.get(f"/api/threads/{consumer}/documents").json() == []
        assert client.get(f"/api/threads/{consumer}/files").json() == []
        app.state.runner.model_factory = lambda _: ScriptedModel(
            responses=[
                call_tool("read_text", {"file_id": doc["file_id"]}, "raw-file"),
                AIMessage(content="read attempt completed"),
            ]
        )
        raw = ask(client, app, consumer)
        assert not raw["tool_calls"][0]["ok"]
        assert "cabinet 17" not in raw["tool_calls"][0]["result"]

        assert (
            client.portal.call(app.state.knowledge.repository.list_evidence, run["id"], source)
            == []
        )

    app = create_app()
    with TestClient(app) as client:
        assert len(client.get(f"/api/threads/{consumer}/knowledge-scope").json()) == 1
        assert client.delete(f"/api/knowledge-bases/{library}").status_code == 204
        assert (
            client.delete(f"/api/knowledge-bases/{second}/documents/{doc['id']}").status_code == 204
        )
        assert client.get(f"/api/threads/{consumer}/knowledge-scope").json() == []
        assert client.get(url).json()["evidence"] == [evidence]
        assert client.get(f"/api/threads/{source}/files").json()[0]["id"] == doc["file_id"]
