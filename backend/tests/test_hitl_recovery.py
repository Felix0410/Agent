"""重启使用持久化游标，已发生或结果未知的动作不重放。"""

import sqlite3
import time

import pytest
from fastapi.testclient import TestClient
from test_hitl import artifacts, create_run, current_approval, decide, run_details, setup
from test_runs_api import drain

CHOICES = [{"type": "approve"}, {"type": "reject"}]


def test_pending_wait_does_not_spend_active_timeout_and_resumes_after_restart(monkeypatch):
    monkeypatch.setenv("RUN_TIMEOUT_SECONDS", "0.7")
    app = setup(monkeypatch)
    with TestClient(app) as client:
        thread, run = create_run(client, app)
        approval = current_approval(client, run)
        assert approval["state"] == "PENDING"
        assert artifacts(client, thread) == []
    time.sleep(0.72)
    with TestClient(app) as client:
        assert run_details(client, run)["execution_phase"] == "WAITING_APPROVAL"
        assert current_approval(client, run)["id"] == approval["id"]
        assert decide(client, run, approval, CHOICES).status_code == 202
        drain(client, app)
        assert run_details(client, run)["status"] == "SUCCEEDED"
        assert len(artifacts(client, thread)) == 1
        usage = client.get(f"/api/runs/{run}/usage").json()
        assert usage["elapsed_ms"] < 700 and usage["tool_calls"] == 3


@pytest.mark.parametrize(
    "mode,code", [("mismatch", "APPROVAL_CHECKPOINT_MISMATCH"), ("started", "OUTCOME_UNKNOWN")]
)
def test_unsafe_recovery_never_runs_a_write(monkeypatch, mode, code):
    app = setup(monkeypatch)
    with TestClient(app) as client:
        thread, run = create_run(client, app)
        approval = current_approval(client, run)
        assert run_details(client, run)["execution_phase"] == "WAITING_APPROVAL"
    with sqlite3.connect(app.state.runner.settings.runtime_db_path) as conn:
        if mode == "mismatch":
            conn.execute(
                "UPDATE run_approvals SET checkpoint_id='stale' WHERE id=?", (approval["id"],)
            )
        else:
            conn.execute("UPDATE run_approvals SET state='RESUMING' WHERE id=?", (approval["id"],))
            conn.execute("UPDATE run_execution SET phase='RUNNING' WHERE run_id=?", (run,))
            conn.execute(
                "UPDATE run_approval_actions SET execution_state='STARTED' WHERE approval_id=? AND tool_call_id='write-one'",
                (approval["id"],),
            )
    with TestClient(app) as client:
        assert run_details(client, run)["error_code"] == code
        assert artifacts(client, thread) == []
        assert current_approval(client, run)["state"] == "STALE"
        assert decide(client, run, approval, CHOICES).status_code == 409
        assert client.get("/api/threads").json()[0]["needs_recovery"]


def test_decided_resume_is_explicit_after_restart(monkeypatch):
    app = setup(monkeypatch)
    with TestClient(app) as client:
        thread, run = create_run(client, app)
        approval = current_approval(client, run)
        repository = app.state.runner.approvals

        async def commit_without_dispatch():
            _, row, _ = await repository.read(run)
            return await repository.decide(run, row, CHOICES, queue_available=True)

        assert client.portal.call(commit_without_dispatch)
    with TestClient(app) as client:
        assert run_details(client, run)["execution_phase"] == "RESUME_QUEUED"
        assert artifacts(client, thread) == []
        assert decide(client, run, approval, CHOICES).json()["queued"]
        drain(client, app)
        assert run_details(client, run)["status"] == "SUCCEEDED"
        assert len(artifacts(client, thread)) == 1
