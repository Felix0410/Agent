"""真实 PDF、FTS、Chroma 和运行图验证知识库的检索与取消。"""

import asyncio
import json
from pathlib import Path
from threading import Event

from fastapi.testclient import TestClient
from test_agentic_rag import AgenticModel
from test_knowledge_bases import attach, base, join, thread
from test_knowledge_parser import sample_pdf
from test_knowledge_tools import LookupModel, ask, index_document
from test_runs_api import drain

from minideerflow.main import create_app


def test_pdf_cross_thread_retrieval_restart_and_history(fake_embeddings):
    gold = Path(__file__).parent / "fixtures/knowledge_p10"
    fixed = json.loads((gold / "gold.json").read_text(encoding="utf-8"))
    assert len(fixed["questions"]) == 24
    assert len(list(gold.glob("*.md"))) + len(list(gold.glob("*.pdf"))) == 10
    app = create_app()
    with TestClient(app) as client:
        source, consumer = thread(client), thread(client)
        pdf = index_document(
            client, source, sample_pdf("The violet compass is in cabinet 17."), "compass.pdf"
        )
        md = index_document(client, source, b"The copper lantern is in locker 6.", "lantern.md")
        library = base(client, "Equipment")
        for doc in (pdf, md):
            join(client, library, doc, source).raise_for_status()
        attach(client, consumer, library).raise_for_status()

    app = create_app()
    with TestClient(app) as client:
        app.state.runner.model_factory = lambda _: AgenticModel(responses=[])
        run = ask(client, app, consumer, "compare")
        assert [t["name"] for t in run["tool_calls"]] == [
            "search_knowledge",
            "assess_knowledge_evidence",
            "search_knowledge",
        ]
        path = f"/api/runs/{run['id']}/knowledge/evidence"
        refs = client.get(path).json()
        assert len(refs["evidence"]) == 2 and not refs["invalid_reference_count"]
        hit = next(row for row in refs["evidence"] if row["filename"] == "compass.pdf")
        assert hit["source_thread_id"] == source and hit["thread_id"] == consumer
        assert hit["chunk"]["page_numbers"] == [1] and hit["cited"]
        registered = app.state.learning.repository.verified_evidence
        assert client.portal.call(registered, run["id"], consumer) == (True, False)
        assert client.portal.call(registered, run["id"], source) == (False, False)

        dropped = client.delete(f"/api/threads/{source}/documents/{pdf['id']}/index")
        assert dropped.status_code == 204
        scope = client.get(f"/api/threads/{consumer}/knowledge-scope").json()
        assert (
            next(row for row in scope if row["document_id"] == pdf["id"])["active_version_id"]
            is None
        )
        assert client.get(path).json() == refs


def test_cancel_during_shared_rerank_creates_no_evidence(fake_embeddings):
    entered = Event()

    class Blocking:
        async def rank(self, query, hits):
            entered.set()
            await asyncio.Future()

    app = create_app()
    with TestClient(app) as client:
        source, consumer = thread(client), thread(client)
        library = base(client, "Equipment")
        for name, data in (
            ("compass.txt", b"The compass is in cabinet 17."),
            ("lantern.txt", b"The lantern is in locker 6."),
        ):
            doc = index_document(client, source, data, name)
            join(client, library, doc, source).raise_for_status()
        attach(client, consumer, library).raise_for_status()
        app.state.knowledge.reranker = Blocking()
        app.state.runner.model_factory = lambda _: LookupModel(
            responses=[], arguments={"query": "compass"}
        )
        accepted = (
            client.post(f"/api/threads/{consumer}/runs", json={"message": "where?"})
            .raise_for_status()
            .json()
        )
        run_id = accepted["run_id"]
        assert entered.wait(6)
        client.post(f"/api/runs/{run_id}/cancel").raise_for_status()
        drain(client, app)
        assert client.get(f"/api/runs/{run_id}").json()["status"] == "CANCELLED"
        assert client.get(f"/api/runs/{run_id}/knowledge/evidence").json()["evidence"] == []
