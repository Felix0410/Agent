from uuid import uuid4

from fastapi.testclient import TestClient
from test_knowledge_tools import LookupModel, ask, index_document

from minideerflow.main import create_app


def test_only_actual_current_run_evidence_is_linked(fake_embeddings):
    app = create_app()
    with TestClient(app) as client:
        thread = client.post("/api/threads", json={}).json()["id"]
        doc = index_document(client, thread, b"# Aurora\nA violet compass.", "notes.md")
        app.state.runner.model_factory = lambda _: LookupModel(
            responses=[], arguments={"query": "compass"}
        )
        first = ask(client, app, thread)
        first_url = f"/api/runs/{first['id']}/knowledge/evidence"
        first_result = client.get(first_url).json()
        first_hit = first_result["evidence"][0]
        assert first_result["invalid_reference_count"] == 0
        assert first_hit["cited"] and f"[K:{first_hit['id']}]" in first["answer"]
        assert first_hit["chunk"]["line_range"] == [1, 2]
        assert first_hit["chunk"]["page_numbers"] is None
        assert first_hit["chunk"]["source_text"] == "# Aurora\nA violet compass."

        forged = str(uuid4())
        app.state.runner.model_factory = lambda _: LookupModel(
            responses=[],
            arguments={"query": "compass"},
            append_answer=f" [K:{first_hit['id']}] [K:{forged}] [K:invalid]",
        )
        followup = ask(client, app, thread, "look again")
        result = client.get(f"/api/runs/{followup['id']}/knowledge/evidence").json()
        assert result["invalid_reference_count"] == 3
        assert len(result["evidence"]) == 1
        assert result["evidence"][0]["cited"]
        assert result["evidence"][0]["id"] not in {first_hit["id"], forged}
        assert result["evidence"][0]["chunk"]["id"] == first_hit["chunk"]["id"]

        assert (
            client.delete(f"/api/threads/{thread}/documents/{doc['id']}/index").status_code == 204
        )
        assert client.get(first_url).json() == first_result
        assert client.get("/api/runs/missing/knowledge/evidence").status_code == 404
