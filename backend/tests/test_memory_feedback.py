"""真实 Run 工具轨迹与已批准 SKILL.md 的局部闭环。"""

import json

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from test_knowledge_tools import ask, call_tool
from test_lead import ScriptedModel
from test_memory_api import new_thread, wait_job

from minideerflow.main import create_app
from minideerflow.runtime import runner

DRAFT = {
    "title": "Arithmetic report",
    "when_to_use": "When the user requests a text report with a checked arithmetic result.",
    "steps": [
        "Calculate the current expression.",
        "Write the checked result to the requested text report.",
    ],
    "required_tools": ["calculate", "write_text"],
    "verification": "Check the number and registered report.",
    "avoid": "Use new task inputs each time.",
}


class WorkflowModel(ScriptedModel):
    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        system = str(messages[0].content)
        last = messages[-1]
        if system.startswith("Extract durable"):
            reply = AIMessage(content='{"candidates":[]}')
        elif system.startswith("Extract a reusable workflow"):
            payload = json.loads(last.content)
            assert set(payload) == {
                "task_type",
                "verified_tool_order",
                "verification",
                "user_feedback",
                "revision_for_prior_skill",
            }
            assert payload["verified_tool_order"] == ["calculate", "write_text"]
            draft = (
                DRAFT | {"verification": "Check the arithmetic and report visibility."}
                if payload["revision_for_prior_skill"]
                else DRAFT
            )
            reply = AIMessage(content=json.dumps(draft))
        else:
            user = next(str(m.content) for m in reversed(messages) if isinstance(m, HumanMessage))
            if user not in {"make report", "reuse report", "failed calculation"}:
                reply = AIMessage(content="hello")
            elif isinstance(last, ToolMessage) and last.name == "list_skills":
                skill = next(
                    (
                        row["name"]
                        for row in json.loads(last.content)
                        if row["name"].startswith("learn-")
                    ),
                    None,
                )
                reply = (
                    call_tool("read_skill", {"name": skill}, "read")
                    if skill
                    else AIMessage(content="No learned skill")
                )
            elif isinstance(last, ToolMessage) and last.name == "read_skill":
                assert "Write the checked result" in json.loads(last.content)["content"]
                reply = call_tool("calculate", {"expression": "7*6"}, "calc")
            elif (
                isinstance(last, ToolMessage)
                and last.name == "calculate"
                and user != "failed calculation"
            ):
                reply = call_tool(
                    "write_text",
                    {"filename": "summary.txt", "content": f"Verified total: {last.content}"},
                    "write",
                )
            elif isinstance(last, ToolMessage):
                reply = AIMessage(content="done")
            elif user == "reuse report":
                reply = call_tool("list_skills", {}, "list")
            else:
                expression = "1/0" if user == "failed calculation" else "6*6"
                reply = call_tool("calculate", {"expression": expression}, "calc")
        return ChatResult(generations=[ChatGeneration(message=reply)])


def enable_learning(monkeypatch):
    monkeypatch.setenv("MEMORY_ENABLED", "true")
    monkeypatch.setenv("EXPERIENCE_LEARNING_ENABLED", "true")
    monkeypatch.setattr(runner, "build_chat_model", lambda _: WorkflowModel(responses=[]))


def feedback(client, run, *, rating="POSITIVE", confirmed=True, comment=None):
    path = f"/api/runs/{run['id']}/feedback"
    return client.put(path, json={"rating": rating, "confirmed": confirmed, "comment": comment})


def get_candidate(client, run):
    job = wait_job(client, run["id"], "EXPERIENCE")
    assert job["status"] == "DONE", job
    candidates = client.get("/api/memory/skill-candidates").json()
    return next(row for row in candidates if row["run_id"] == run["id"])


def names(client):
    return {
        entry["name"]
        for entry in client.get("/api/skills").json()
        if entry["availability"] == "available"
    }


def start_task(client, app, request="make report"):
    thread = new_thread(client)
    run = ask(client, app, thread, request)
    return thread, run


def test_feedback_approval_read_revision_rollback_and_revoke(monkeypatch, tmp_path):
    enable_learning(monkeypatch)
    app = create_app()
    with TestClient(app) as client:
        first, run = start_task(client, app)
        assert [record["name"] for record in run["tool_calls"]] == ["calculate", "write_text"]
        assert feedback(client, run, comment="The checked report is useful.").status_code == 200
        draft = get_candidate(client, run)
        assert draft["state"] == "PENDING_REVIEW" and draft["name"] not in names(client)
        assert (
            feedback(client, run, comment="The checked report is useful.").json()["revision"] == 1
        )
        path = f"/api/memory/skill-candidates/{draft['id']}"
        approved = client.post(path + "/approve")
        assert approved.status_code == 200, approved.text
        original = approved.json()["version_id"]
        file = tmp_path / "learned-skills" / original / draft["name"] / "SKILL.md"
        assert file.is_file() and draft["name"] in names(client)
        assert client.post(path + "/approve").status_code == 409

        second, reuse = start_task(client, app, "reuse report")
        assert first != second
        assert [row["name"] for row in reuse["tool_calls"]] == [
            "list_skills",
            "read_skill",
            "calculate",
            "write_text",
        ]
        (result,) = client.get(f"/api/threads/{second}/artifacts").json()
        output = client.get(f"/api/artifacts/{result['artifact_id']}", params={"thread_id": second})
        assert output.text == "Verified total: 42"
        assert feedback(client, reuse, comment="Keep the arithmetic check.").status_code == 200
        revision = get_candidate(client, reuse)
        assert revision["target_version"] == original and revision["name"] == draft["name"]
        published = client.post(f"/api/memory/skill-candidates/{revision['id']}/approve")
        assert published.status_code == 200, published.text
        current = published.json()["version_id"]
        (skill,) = client.get("/api/memory/learned-skills").json()
        assert skill["active_version_id"] == current
        prior = next(v for v in skill["versions"] if v["id"] == original)
        assert prior["uses"] == prior["confirmed_uses"] == 1
        route = f"/api/memory/learned-skills/{skill['name']}"
        assert (
            client.post(
                route + "/rollback", json={"version_id": original, "expected_version_id": current}
            ).status_code
            == 204
        )
        assert feedback(client, run, rating="NEGATIVE", confirmed=False).status_code == 200
        assert skill["name"] not in names(client)
        assert client.delete(route).status_code == 204
        assert not file.exists()


def test_no_tool_error_forged_fields_and_rejected_draft(monkeypatch):
    enable_learning(monkeypatch)
    app = create_app()
    with TestClient(app) as client:
        for text in ("hello", "failed calculation"):
            _, run = start_task(client, app, text)
            assert feedback(client, run).status_code == 200
            assert wait_job(client, run["id"], "EXPERIENCE")["status"] == "SKIPPED"
        _, run = start_task(client, app)
        illegal = client.post(
            f"/api/runs/{run['id']}/feedback",
            json={"rating": "POSITIVE", "confirmed": True, "tool_calls": []},
        )
        assert illegal.status_code == 422
        assert feedback(client, run, confirmed=False).status_code == 200
        assert client.get("/api/memory/skill-candidates").json() == []
        assert feedback(client, run).status_code == 200
        draft = get_candidate(client, run)
        route = f"/api/memory/skill-candidates/{draft['id']}"
        assert client.post(route + "/reject").status_code == 204
        assert client.post(route + "/approve").status_code == 409
        assert draft["name"] not in names(client)


def test_approved_file_digest_symlink_and_policy(monkeypatch, tmp_path):
    from minideerflow.tools.registry import ToolPolicy

    enable_learning(monkeypatch)
    app = create_app()
    with TestClient(app) as client:
        _, run = start_task(client, app)
        feedback(client, run)
        draft = get_candidate(client, run)
        approved = client.post(f"/api/memory/skill-candidates/{draft['id']}/approve").json()
        service = app.state.learning
        policy = ToolPolicy("", "", frozenset({"calculate"}), frozenset({"read"}))
        assert client.portal.call(service.available, policy) == []
        skill = tmp_path / "learned-skills" / approved["version_id"] / draft["name"] / "SKILL.md"
        original = tmp_path / "substitute.md"
        skill.rename(original)
        skill.symlink_to(original)
        assert draft["name"] not in names(client)
        skill.unlink()
        skill.write_bytes(original.read_bytes() + b"\nchanged")
        assert draft["name"] not in names(client)
        assert original.is_file()
