"""实际 Agent、Saver 与业务 SQLite 的审批局部验证。"""

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from test_lead import ScriptedModel
from test_native_summarization import assert_tool_pairs
from test_runs_api import drain

from minideerflow.main import create_app

WRITE = {"filename": "draft.txt", "content": "original"}


def call(name, identifier, args):
    return {"name": name, "id": identifier, "args": args}


class ApprovalModel(ScriptedModel):
    """从 Graph 的真实消息决定脚本位置，重启不依赖内存计数。"""

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        assert_tool_pairs(messages)
        last = messages[-1]
        if last.type != "tool":
            response = (
                AIMessage(content="other thread finished")
                if last.text == "ordinary"
                else AIMessage(
                    content="", tool_calls=[call("calculate", "prior-calc", {"expression": "2+3"})]
                )
            )
        elif last.tool_call_id == "prior-calc":
            response = AIMessage(
                content="",
                tool_calls=[
                    call("list_files", "read-mixed", {}),
                    call("write_text", "write-one", WRITE),
                    call(
                        "write_text", "write-two", {"filename": "second.txt", "content": "second"}
                    ),
                ],
            )
        else:
            assert {m.tool_call_id for m in messages if isinstance(m, ToolMessage)} == {
                "prior-calc",
                "read-mixed",
                "write-one",
                "write-two",
            }
            response = AIMessage(content="finished after review")
        return ChatResult(generations=[ChatGeneration(message=response)])


def setup(monkeypatch, *, workers=1):
    monkeypatch.setenv("HITL_ENABLED", "true")
    monkeypatch.setenv("RUN_MAX_CONCURRENCY", str(workers))
    monkeypatch.setattr(
        "minideerflow.runtime.runner.build_chat_model", lambda _: ApprovalModel(responses=[])
    )
    return create_app()


def create_run(client, app, message="write after calculation", thread=None):
    if thread is None:
        thread = client.post("/api/threads", json={}).json()["id"]
    response = client.post(f"/api/threads/{thread}/runs", json={"message": message})
    assert response.status_code == 202, response.text
    run = response.json()["run_id"]
    drain(client, app)
    return thread, run


def run_details(client, run):
    return client.get(f"/api/runs/{run}").json()


def current_approval(client, run):
    return client.get(f"/api/runs/{run}/approval").json()


def decide(client, run, approval, decisions, revision=None):
    return client.post(
        f"/api/runs/{run}/approval/{approval['id']}/decide",
        json={"expected_revision": revision or approval["revision"], "decisions": decisions},
    )


def artifacts(client, thread):
    return client.get(f"/api/threads/{thread}/artifacts").json()


def test_mixed_batch_waits_releases_worker_and_uses_actual_decisions(monkeypatch):
    app = setup(monkeypatch)
    with TestClient(app) as client:
        thread, run = create_run(client, app)
        pending = run_details(client, run)
        assert (
            pending["status"] == "RUNNING" and pending["execution_phase"] == "WAITING_APPROVAL"
        ), pending
        assert [(row["name"], row["result"]) for row in pending["tool_calls"]] == [
            ("calculate", "5")
        ]
        assert artifacts(client, thread) == []
        assert app.state.runner.cancellation.active == {}
        _, other = create_run(client, app, "ordinary")
        assert run_details(client, other)["status"] == "SUCCEEDED"
        assert (
            client.post(f"/api/threads/{thread}/runs", json={"message": "override"}).status_code
            == 409
        )

        approval = current_approval(client, run)
        assert [action["tool_call_id"] for action in approval["actions"]] == [
            "write-one",
            "write-two",
        ]
        assert approval["actions"][0]["args"] == WRITE
        assert decide(client, run, approval, [{"type": "approve"}]).status_code == 422
        assert (
            decide(
                client,
                run,
                approval,
                [
                    {"type": "edit", "args": {"filename": "../escape.txt", "content": "bad"}},
                    {"type": "approve"},
                ],
            ).status_code
            == 422
        )
        choices = [
            {"type": "edit", "args": {"filename": "reviewed.txt", "content": "reviewed body"}},
            {"type": "reject", "reason": "Keep a single artifact."},
        ]
        assert decide(client, run, approval, choices, revision=4).status_code == 409
        response = decide(client, run, approval, choices)
        assert response.status_code == 202 and response.json()["queued"]
        drain(client, app)
        final = run_details(client, run)
        assert final["status"] == "SUCCEEDED", final
        traces = {row["tool_call_id"]: row for row in final["tool_calls"]}
        assert len(traces) == 4 and traces["read-mixed"]["ok"]
        assert traces["write-one"]["execution_state"] == "EDITED" and traces["write-one"]["ok"]
        assert traces["write-one"]["args"] == choices[0]["args"]
        assert (
            traces["write-two"]["execution_state"] == "REJECTED" and not traces["write-two"]["ok"]
        )
        (artifact,) = artifacts(client, thread)
        assert artifact["display_name"] == "reviewed.txt"
        content = client.get(f"/api/artifacts/{artifact['artifact_id']}?thread_id={thread}")
        assert content.content == b"reviewed body"
        usage = client.get(f"/api/runs/{run}/usage").json()
        assert usage["model_calls"] == 3 and usage["tool_calls"] == 3
