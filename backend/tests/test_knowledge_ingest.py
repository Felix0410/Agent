import sqlite3

import pytest
from fastapi.testclient import TestClient
from test_knowledge_api import upload_document, wait_document

from minideerflow.knowledge.models import KnowledgeError
from minideerflow.main import create_app


def test_rebuild_rollback_dimension_and_remove(fake_embeddings, monkeypatch, tmp_path):
    app = create_app()
    with TestClient(app) as client:
        thread = client.post("/api/threads", json={}).json()["id"]
        other = client.post("/api/threads", json={}).json()["id"]
        file_id = upload_document(client, thread, b"violet compass\n\ncopper lantern", "items.txt")
        other_file = upload_document(client, other, b"violet compass", "items.txt")
        path = f"/api/threads/{thread}/documents/{file_id}/index"
        assert client.post(path).status_code == 202
        first = wait_document(client, thread, "READY")
        assert client.post(f"/api/threads/{other}/documents/{other_file}/index").status_code == 202
        second = wait_document(client, other, "READY")
        service = app.state.knowledge

        def search(ids=None):
            return client.portal.call(service.search_chunks, thread, ids, "compass", 5)

        assert search()[0].chunk.source_text.startswith("violet compass")
        assert all(hit.chunk.document_id == first["id"] for hit in search())
        assert search([]) == []
        with pytest.raises(KnowledgeError) as forbidden:
            search([second["id"]])
        assert forbidden.value.code == "INVALID_DOCUMENT_SCOPE"

        real_upsert = service.index.upsert
        attempted = []

        async def fail_after_write(*args):
            await real_upsert(*args)
            attempted.append(args[2][0].id)
            raise KnowledgeError("TEST_VECTOR_FAILURE", "Synthetic error", 503)

        monkeypatch.setattr(service.index, "upsert", fail_after_write)
        assert client.post(path).status_code == 202
        failed = wait_document(client, thread, "FAILED")
        assert failed["latest"]["error_code"] == "TEST_VECTOR_FAILURE"
        assert failed["active_version_id"] == first["active_version_id"]
        assert search()[0].chunk.version_id == first["active_version_id"]
        profile = first["active"]["embedding_profile"]
        client.portal.call(service.index.verify, profile, thread, failed["latest"]["id"], set())
        assert attempted
        monkeypatch.setattr(service.index, "upsert", real_upsert)

        fake_embeddings.dimension = 3
        with pytest.raises(KnowledgeError) as incompatible:
            search()
        assert incompatible.value.code == "INDEX_REBUILD_REQUIRED"
        assert client.get(f"/api/threads/{thread}/documents").json()[0]["requires_rebuild"]
        assert client.post(path).status_code == 202
        rebuilt = wait_document(client, thread, "READY")
        assert rebuilt["active_version_id"] != first["active_version_id"]
        assert all(hit.chunk.version_id == rebuilt["active_version_id"] for hit in search())
        client.portal.call(service.index.verify, profile, thread, first["active_version_id"], set())

        delete = f"/api/threads/{thread}/documents/{first['id']}/index"
        assert (
            client.delete(f"/api/threads/{other}/documents/{first['id']}/index").status_code == 404
        )
        assert client.delete(delete).status_code == 204
        assert client.delete(delete).status_code == 204
        assert search() == []
        assert client.get(f"/api/threads/{thread}/files").json()[0]["id"] == file_id
        with sqlite3.connect(tmp_path / "runtime.sqlite3") as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM knowledge_chunks WHERE document_id=?", (first["id"],)
                ).fetchone()[0]
                == 4
            )
