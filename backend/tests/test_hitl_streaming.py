"""SSE 只报告提议、审批与确认，不把暂停当终态。"""

from fastapi.testclient import TestClient
from test_hitl import create_run, current_approval, decide, setup
from test_hitl_recovery import CHOICES
from test_runs_api import drain


def test_one_start_and_one_terminal_event_for_two_execution_segments(monkeypatch):
    app = setup(monkeypatch)
    with TestClient(app) as client:
        _, run = create_run(client, app)
        approval = current_approval(client, run)
        assert decide(client, run, approval, CHOICES).status_code == 202
        drain(client, app)
        with client.stream("GET", f"/api/runs/{run}/events") as response:
            frames = list(response.iter_lines())
        names = [line.removeprefix("event: ") for line in frames if line.startswith("event: ")]
        for event in (
            "run_start",
            "approval_required",
            "approval_decided",
            "run_resumed",
            "run_end",
        ):
            assert names.count(event) == 1
        assert (
            names.index("approval_required") < names.index("run_resumed") < names.index("run_end")
        )
        assert names.count("tool_start") == 4 and names.count("tool_end") == 4
        assert any('"execution_state":"PROPOSED"' in line for line in frames)
        assert any('"execution_state":"REJECTED"' in line for line in frames)
