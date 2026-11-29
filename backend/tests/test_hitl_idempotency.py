"""并发决定、取消与守卫校验由 SQL 状态裁定。"""

from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
from test_hitl import artifacts, create_run, current_approval, decide, run_details, setup
from test_hitl_recovery import CHOICES
from test_runs_api import drain

from minideerflow.runtime.approval import ApprovalError


def test_concurrent_identical_decisions_and_conflict(monkeypatch):
    app = setup(monkeypatch)
    with TestClient(app) as client:
        thread, run = create_run(client, app)
        approval = current_approval(client, run)
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(decide, client, run, approval, CHOICES) for _ in range(2)]
            responses = [future.result(3) for future in futures]
        assert [reply.status_code for reply in responses] == [202, 202]
        assert sum(reply.json()["queued"] for reply in responses) == 1
        drain(client, app)
        conflict = decide(client, run, approval, [{"type": "reject"}, {"type": "reject"}])
        assert conflict.status_code == 409
        assert len(artifacts(client, thread)) == 1


def test_cancel_waiting_run_rejects_stale_decision(monkeypatch):
    app = setup(monkeypatch)
    with TestClient(app) as client:
        thread, run = create_run(client, app)
        approval = current_approval(client, run)
        assert client.post(f"/api/runs/{run}/cancel").json()["status"] == "CANCELLED"
        assert decide(client, run, approval, CHOICES).status_code == 409
        assert current_approval(client, run)["state"] == "CANCELLED"
        assert artifacts(client, thread) == []
        assert run_details(client, run)["tool_calls"][0]["result"] == "5"
        assert client.get("/api/threads").json()[0]["needs_recovery"]


def test_guard_rejects_changed_args_and_started_action(monkeypatch):
    app = setup(monkeypatch)
    with TestClient(app) as client:
        thread, run = create_run(client, app)
        repo = app.state.runner.approvals

        async def scenario():
            _, approval, _ = await repo.read(run)
            await repo.decide(run, approval, CHOICES, queue_available=True)
            await repo.claim(run, approval["id"])
            call = approval["actions"][0]
            tool = {"id": call["tool_call_id"], "name": call["name"], "args": call["args"]}
            for tampered in (
                dict(tool, name="save_research_report"),
                dict(tool, args={**tool["args"], "content": "tampered"}),
            ):
                try:
                    await repo.begin_action(run, tampered)
                except ApprovalError as exc:
                    assert exc.code == "APPROVAL_ACTION_DENIED"
                else:
                    raise AssertionError("modified action passed")
            assert await repo.begin_action(run, tool) == approval["id"]
            try:
                await repo.begin_action(run, tool)
            except ApprovalError as exc:
                assert exc.code == "OUTCOME_UNKNOWN"
            else:
                raise AssertionError("STARTED action can replay")

        client.portal.call(scenario)
        assert artifacts(client, thread) == []
