from threading import Event, Timer
from time import monotonic, sleep

from fastapi.testclient import TestClient

from minideerflow.main import create_app


def upload_document(client, thread_id, contents=b"# Heading\nLiteral statement", name="demo.md"):
    result = client.post(f"/api/threads/{thread_id}/files", files={"file": (name, contents)})
    assert result.status_code == 201, result.text
    return result.json()["id"]


def wait_document(client, thread_id, status):
    deadline = monotonic() + 20
    while monotonic() < deadline:
        result = client.get(f"/api/threads/{thread_id}/documents")
        assert result.status_code == 200, result.text
        records = result.json()
        if records and records[0]["latest"]["status"] not in {"PARSING", "EMBEDDING"}:
            assert records[0]["latest"]["status"] == status, records
            return records[0]
        sleep(0.02)
    raise AssertionError("Timed out waiting for document")


def test_preview_scope_and_duplicate(monkeypatch):
    from minideerflow.knowledge import service

    monkeypatch.setenv("KNOWLEDGE_ENABLED", "true")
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
        record = wait_document(client, thread, "PARSED")
        assert record["latest"]["chunk_count"] == 1
        assert record["active_version_id"] is None


def test_disabled(monkeypatch):
    with TestClient(create_app()) as client:
        assert client.get("/api/knowledge/status").json() == {"enabled": False}
        thread = client.post("/api/threads", json={}).json()["id"]
        file_id = upload_document(client, thread)
        assert client.post(f"/api/threads/{thread}/documents/{file_id}/index").status_code == 503


def test_tampered_upload_and_invalid_id(monkeypatch, tmp_path):
    monkeypatch.setenv("KNOWLEDGE_ENABLED", "true")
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


def test_shutdown_waits_for_parser(monkeypatch):
    from minideerflow.knowledge import service

    monkeypatch.setenv("KNOWLEDGE_ENABLED", "true")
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
        wait_document(client, thread, "PARSED")
