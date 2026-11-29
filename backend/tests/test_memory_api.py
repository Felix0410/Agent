import json
from time import monotonic, sleep

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from test_knowledge_tools import ask
from test_lead import ScriptedModel

from minideerflow.main import create_app
from minideerflow.memory.models import MemoryCandidate
from minideerflow.runtime import runner


def candidate(statement, *, content=None, scope="algorithm", kind="PREFERENCE"):
    return {
        "kind": kind,
        "subject": "user",
        "attribute": "example language",
        "scope_key": scope,
        "content": content or statement,
        "source_quote": statement,
    }


class MemoryModel(ScriptedModel):
    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if str(messages[0].content).startswith("Extract durable"):
            statement = json.loads(messages[-1].content)["user_statement"]
            if statement == "fail extraction":
                reply = "not JSON"
            elif statement.startswith("I prefer"):
                scope = "java backend" if "backend" in statement else "algorithm"
                reply = json.dumps(
                    {
                        "candidates": [
                            candidate(
                                statement,
                                scope=scope,
                                content=statement.split(" for ")[0].removeprefix("I prefer "),
                            )
                        ]
                    }
                )
            elif statement.startswith("Correction"):
                reply = json.dumps(
                    {
                        "candidates": [
                            candidate(statement, content="Python examples", kind="CORRECTION")
                        ]
                    }
                )
            else:
                reply = '{"candidates":[]}'
        else:
            reply = "ok"
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=reply))])


def configure_memory(monkeypatch):
    monkeypatch.setenv("MEMORY_ENABLED", "true")
    monkeypatch.setattr(runner, "build_chat_model", lambda _: MemoryModel(responses=[]))


def new_thread(client):
    return client.post("/api/threads", json={}).json()["id"]


def wait_job(client, run_id, kind="DECLARATION"):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        for job in client.get("/api/memory/jobs").json():
            if (
                job["run_id"] == run_id
                and job["kind"] == kind
                and job["status"] not in {"PENDING", "RUNNING"}
            ):
                return job
        sleep(0.02)
    raise AssertionError("Memory worker did not finish")


def test_cross_thread_sources_manual_revision_restart_and_forget(monkeypatch):
    configure_memory(monkeypatch)
    app = create_app()
    with TestClient(app) as client:
        first, second = new_thread(client), new_thread(client)
        java = "I prefer Java examples for algorithms"
        first_run = ask(client, app, first, java)
        assert wait_job(client, first_run["id"])["status"] == "DONE"
        duplicate = ask(client, app, second, java)
        wait_job(client, duplicate["id"])
        (item,) = client.get("/api/memory/entries").json()
        assert item["content"] == "Java examples"
        assert {source["thread_id"] for source in item["sources"]} == {first, second}

        separate = ask(client, app, second, "I prefer Go examples for backend development")
        wait_job(client, separate["id"])
        correction = ask(client, app, second, "Correction: use Python examples instead")
        wait_job(client, correction["id"])
        values = {row["scope_key"]: row for row in client.get("/api/memory/entries").json()}
        assert values["algorithm"]["content"] == "Python examples"
        assert values["java backend"]["content"] == "Go examples"
        late = client.portal.call(app.state.repository.get_run, first_run["id"])
        old = MemoryCandidate.model_validate(candidate(java, content="Java examples"))
        assert client.portal.call(app.state.memory.repository.apply, late, old) is None
        path = f"/api/memory/entries/{item['id']}"
        assert client.patch(path, json={"expected_revision": 1, "pinned": True}).status_code == 409
        assert (
            client.patch(
                path, json={"expected_revision": 2, "content": "Kotlin examples", "pinned": True}
            ).status_code
            == 200
        )

    app = create_app()
    with TestClient(app) as client:
        item = next(
            x for x in client.get("/api/memory/entries").json() if x["scope_key"] == "algorithm"
        )
        assert item["pinned"] and item["revision"] == 3 and item["content"] == "Kotlin examples"
        assert client.delete(path).status_code == 204
        (deleted,) = client.get("/api/memory/entries?status=DELETED").json()
        assert deleted["content"] is None and all(
            source["quote"] is None for source in deleted["sources"]
        )
        assert client.portal.call(app.state.memory.repository.apply, late, old) is None


def test_failed_job_does_not_change_run_and_can_retry(monkeypatch):
    configure_memory(monkeypatch)
    app = create_app()
    with TestClient(app) as client:
        run = ask(client, app, new_thread(client), "fail extraction")
        job = wait_job(client, run["id"])
        assert job["status"] == "FAILED" and job["error_code"] == "INVALID_MEMORY_RESPONSE"
        assert client.get(f"/api/runs/{run['id']}").json()["status"] == "SUCCEEDED"
        assert client.post(f"/api/memory/jobs/{job['id']}/retry").status_code == 202
        assert wait_job(client, run["id"])["status"] == "FAILED"
        assert client.get("/api/memory/entries").json() == []


def test_restart_marks_pending_job_interrupted(monkeypatch):
    app = create_app()
    with TestClient(app) as client:
        app.state.runner.model_factory = lambda _: MemoryModel(responses=[])
        run = ask(client, app, new_thread(client), "hello")
        client.portal.call(app.state.memory.repository.enqueue, run["id"])
    with TestClient(create_app()) as client:
        interrupted = wait_job(client, run["id"])
        assert interrupted["status"] == "FAILED" and interrupted["error_code"] == "INTERRUPTED"
