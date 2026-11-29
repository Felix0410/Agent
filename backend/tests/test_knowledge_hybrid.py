import sqlite3
from functools import partial

import pytest
from fastapi.testclient import TestClient
from test_knowledge_tools import LookupModel, ask, index_document

from minideerflow.knowledge.models import KnowledgeError
from minideerflow.main import create_app


def test_keyword_scoping_short_chinese_and_nullable_distance(fake_embeddings, monkeypatch):
    app = create_app()
    with TestClient(app) as client:
        thread = client.post("/api/threads", json={}).json()["id"]
        other = client.post("/api/threads", json={}).json()["id"]
        doc = index_document(
            client, thread, "算法使用退化感知和模糊滤光。WWE-UIE 的 PSNR=23.85。".encode()
        )
        index_document(client, other, b"Only elsewhere WWE-UIE PSNR=99.00.")
        service = app.state.knowledge

        async def failed(query):
            raise KnowledgeError("EMBEDDING_FAILED", "synthetic", 502)

        monkeypatch.setattr(fake_embeddings, "embed_query", failed)
        for query, method in (
            ("模糊", "exact_substring"),
            ("退化感知", "trigram"),
            ("WWE-UIE", "unicode61"),
        ):
            result = client.portal.call(service.retrieve, thread, [doc["id"]], query, 1)
            assert result.diagnostics.mode == "lexical"
            assert result.diagnostics.degraded_reasons == ["EMBEDDING_FAILED"]
            (hit,) = result.hits
            assert hit.distance is None and hit.lexical_rank == 1
            assert hit.lexical_method == method
        result = client.portal.call(
            partial(service.retrieve, thread, None, '" OR NEAR(*); --', 2, keywords=["PSNR=23.85"])
        )
        assert len(result.hits) == 1 and result.hits[0].chunk.document_id == doc["id"]
        assert client.post("/api/knowledge/lexical/reindex").status_code == 202


def test_old_evidence_is_preserved_and_backfill_does_not_embed(
    fake_embeddings, tmp_path, monkeypatch
):
    app = create_app()
    with TestClient(app) as client:
        thread = client.post("/api/threads", json={}).json()["id"]
        index_document(client, thread, b"violet compass")
        app.state.runner.model_factory = lambda _: LookupModel(
            responses=[], arguments={"query": "compass"}
        )
        run = ask(client, app, thread)
        path = f"/api/runs/{run['id']}/knowledge/evidence"
        original = client.get(path).json()["evidence"][0]
    with sqlite3.connect(tmp_path / "runtime.sqlite3") as conn:
        conn.executescript("""DROP INDEX ix_knowledge_evidence_run;
        ALTER TABLE knowledge_evidence RENAME TO new_rows;
        CREATE TABLE knowledge_evidence (
            id TEXT PRIMARY KEY,run_id TEXT NOT NULL REFERENCES runs(id),
            thread_id TEXT NOT NULL REFERENCES threads(id),document_id TEXT NOT NULL REFERENCES knowledge_documents(id),
            version_id TEXT NOT NULL REFERENCES knowledge_index_versions(id),chunk_id TEXT NOT NULL REFERENCES knowledge_chunks(id),
            distance REAL NOT NULL,retrieved_at TEXT NOT NULL,UNIQUE(run_id,chunk_id));
        INSERT INTO knowledge_evidence SELECT id,run_id,thread_id,document_id,version_id,chunk_id,distance,retrieved_at FROM new_rows;
        DROP TABLE new_rows;
        DELETE FROM knowledge_fts_words; DELETE FROM knowledge_fts_trigrams; DELETE FROM knowledge_fts_versions;""")

    async def forbidden(*args):
        pytest.fail("FTS backfill must not request vectors")

    monkeypatch.setattr(fake_embeddings, "embed_documents", forbidden)
    app = create_app()
    with TestClient(app) as client:
        # 等待现有生命周期中已排队的迁移回填。
        async def wait():
            if app.state.knowledge._task:
                await app.state.knowledge._task

        client.portal.call(wait)
        assert client.get("/api/knowledge/status").json()["lexical_status"] == "ready"
        (old,) = client.get(path).json()["evidence"]
        assert old["id"] == original["id"] and old["chunk"] == original["chunk"]
        assert old["distance"] == original["distance"] and old["rrf_score"] is None
    with TestClient(create_app()) as client:
        assert client.get(path).json()["evidence"][0]["id"] == original["id"]


def test_fts_unavailable_preserves_dense_and_dual_failure_is_explicit(fake_embeddings, monkeypatch):
    app = create_app()
    with TestClient(app) as client:
        thread = client.post("/api/threads", json={}).json()["id"]
        index_document(client, thread, b"violet compass")
        service = app.state.knowledge
        service.lexical.tables.clear()
        result = client.portal.call(service.retrieve, thread, None, "compass", 1)
        assert result.diagnostics.mode == "dense"
        assert result.diagnostics.degraded_reasons == ["FTS_UNAVAILABLE"]
        assert result.hits[0].distance == 0

        async def failed(query):
            raise KnowledgeError("EMBEDDING_FAILED", "synthetic", 502)

        monkeypatch.setattr(fake_embeddings, "embed_query", failed)
        with pytest.raises(KnowledgeError) as error:
            client.portal.call(service.retrieve, thread, None, "compass", 1)
        assert error.value.code == "RETRIEVAL_UNAVAILABLE"
