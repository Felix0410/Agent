"""重启后复用经审批的实际 Skill 文件，并验证删除经验撤销后续发现。"""

from fastapi.testclient import TestClient
from test_memory_feedback import enable_learning, feedback, get_candidate, names, start_task

from minideerflow.main import create_app


def test_published_skill_survives_restart_then_forgetting_removes_workflow(monkeypatch, tmp_path):
    enable_learning(monkeypatch)
    app = create_app()
    with TestClient(app) as client:
        first, source = start_task(client, app)
        assert feedback(client, source).status_code == 200
        staged = get_candidate(client, source)
        name = staged["name"]
        response = client.post(f"/api/memory/skill-candidates/{staged['id']}/approve")
        assert response.status_code == 200, response.text
        version = response.json()["version_id"]
    app = create_app()
    with TestClient(app) as client:
        assert name in names(client)
        thread, reuse = start_task(client, app, "reuse report")
        assert thread != first
        assert any(tool["name"] == "read_skill" and tool["ok"] for tool in reuse["tool_calls"])
        (artifact,) = client.get(f"/api/threads/{thread}/artifacts").json()
        assert (
            client.get(
                f"/api/artifacts/{artifact['artifact_id']}", params={"thread_id": thread}
            ).text
            == "Verified total: 42"
        )
        assert feedback(client, reuse).status_code == 200
        revision = get_candidate(client, reuse)
        assert revision["target_version"] == version and revision["name"] == name
        assert client.delete(f"/api/memory/entries/{staged['experience_id']}").status_code == 204
        assert not (tmp_path / "learned-skills" / version / name / "SKILL.md").exists()
        assert name not in names(client)
        redacted = next(
            row
            for row in client.get("/api/memory/skill-candidates").json()
            if row["id"] == staged["id"]
        )
        assert redacted["draft"] is None and redacted["state"] == "STALE"
    with TestClient(create_app()) as client:
        assert staged["name"] not in names(client)


def test_learned_storage_cannot_overlap_workspace(monkeypatch, tmp_path):
    enable_learning(monkeypatch)
    monkeypatch.setenv("WORKSPACE_ROOT_PATH", str(tmp_path / "learned-skills"))
    app = create_app()
    with TestClient(app) as client:
        status = client.get("/api/memory/status").json()
        assert status["enabled"] and not status["experience_enabled"]
        _, run = start_task(client, app)
        assert run["status"] == "SUCCEEDED"
        assert feedback(client, run).status_code == 200
        assert client.get("/api/memory/skill-candidates").json() == []
