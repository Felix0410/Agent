from threading import Event, Timer
from time import monotonic, sleep

from fastapi.testclient import TestClient

from minideerflow.main import create_app


def upload_document(client, thread_id, contents=b"# Heading\nLiteral statement", name="demo.md"):
    result = client.post(f"/api/threads/{thread_id}/files", files={"file": (name, contents)})
    assert result.status_code == 201, result.text
    return result.json()["id"]


def wait_document(client, thread_id, status, file_id=None):
    # 冷启动可能要加载 Docling 权重；等待终态，不能把暂时的解析中当作失败。
    deadline = monotonic() + 75
    records = []
    while monotonic() < deadline:
        result = client.get(f"/api/threads/{thread_id}/documents")
        assert result.status_code == 200, result.text
        records = [item for item in result.json() if file_id is None or item["file_id"] == file_id]
        if records and records[0]["latest"]["status"] not in {"PARSING", "EMBEDDING"}:
            assert records[0]["latest"]["status"] == status, records
            return records[0]
        sleep(0.05)
    raise AssertionError(f"Timed out waiting for document: {records}")


def test_index_scope_and_duplicate(monkeypatch, fake_embeddings):
    from minideerflow.knowledge import service

    started, resume = Event(), Event()
    original = service.parse_document

    def pause(*args):
        started.set()
        assert resume.wait(5)
        return original(*args)

    monkeypatch.setattr(service, "parse_document", pause)
    with TestClient(create_app()) as client:
        thread = client.post("/api/threads", json={}).json()["id"]
        other = client.post("/api/threads", json={}).json()["id"]
        file_id = upload_document(client, thread)
        path = f"/api/threads/{thread}/documents/{file_id}/index"
        assert client.post(f"/api/threads/{other}/documents/{file_id}/index").status_code == 404
        assert client.post(path).status_code == 202
        try:
            assert started.wait(3)
            assert client.post(path).status_code == 409
            assert client.get(f"/api/threads/{other}/documents").json() == []
        finally:
            resume.set()
        record = wait_document(client, thread, "READY")
        assert record["latest"]["chunk_count"] == 1
        assert record["active_version_id"] == record["latest"]["id"]


def test_disabled(monkeypatch):
    with TestClient(create_app()) as client:
        assert client.get("/api/knowledge/status").json()["enabled"] is False
        thread = client.post("/api/threads", json={}).json()["id"]
        file_id = upload_document(client, thread)
        assert client.post(f"/api/threads/{thread}/documents/{file_id}/index").status_code == 503


def test_tampered_upload_and_invalid_id(fake_embeddings, tmp_path):
    with TestClient(create_app()) as client:
        thread = client.post("/api/threads", json={}).json()["id"]
        file_id = upload_document(client, thread, b"intact", "data.txt")
        invalid = client.post(f"/api/threads/{thread}/documents/not-a-uuid/index")
        assert invalid.status_code == 404
        persisted = next(path for path in (tmp_path / "workspaces").rglob("*") if path.is_file())
        persisted.write_bytes(b"forged")  # 同样长度仍必须经过 SHA 校验。
        assert client.post(f"/api/threads/{thread}/documents/{file_id}/index").status_code == 202
        record = wait_document(client, thread, "FAILED")
        assert record["latest"]["error_code"] == "INVALID_FILE_CONTENT"


def test_shutdown_waits_for_parser(monkeypatch, fake_embeddings):
    from minideerflow.knowledge import service

    started, resume, finished = Event(), Event(), Event()
    original = service.parse_document

    def pause(*args):
        started.set()
        assert resume.wait(5)
        result = original(*args)
        finished.set()
        return result

    monkeypatch.setattr(service, "parse_document", pause)
    with TestClient(create_app()) as client:
        thread = client.post("/api/threads", json={}).json()["id"]
        file_id = upload_document(client, thread)
        assert client.post(f"/api/threads/{thread}/documents/{file_id}/index").status_code == 202
        assert started.wait(3)
        Timer(0.15, resume.set).start()
    assert finished.is_set()
    with TestClient(create_app()) as client:
        record = wait_document(client, thread, "FAILED")
        assert record["latest"]["error_code"] == "INTERRUPTED"
        assert record["active_version_id"] is None


def test_missing_embedding_configuration(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_ENABLED", "true")
    with TestClient(create_app()) as client:
        assert client.get("/health").status_code == 200
        assert "search_knowledge" not in {item["name"] for item in client.get("/api/tools").json()}
        assert "document-analysis" not in {
            item["name"]
            for item in client.get("/api/skills").json()
            if item["availability"] == "available"
        }
        assert client.get("/api/knowledge/status").json() == {
            "enabled": True,
            "configured": False,
            "available": False,
            "model": None,
            "error_code": "EMBEDDING_NOT_CONFIGURED",
            "rerank_model": None,
            "rerank_available": False,
            "lexical_status": "ready",
            "retrieval_mode": "hybrid",
        }
        thread = client.post("/api/threads", json={}).json()["id"]
        file = upload_document(client, thread)
        assert client.post(f"/api/threads/{thread}/documents/{file}/index").status_code == 503
