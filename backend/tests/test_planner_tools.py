"""Planner 的真实 ToolNode、审批暂停、恢复与关闭约束。"""

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from test_hitl import call, create_run, current_approval, decide, run_details
from test_lead import ScriptedModel
from test_planner_goals import BASE, enable, write
from test_runs_api import drain

from minideerflow.config import get_settings
from minideerflow.main import create_app


class PlannerModel(ScriptedModel):
    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        last = messages[-1]
        if isinstance(last, ToolMessage) or last.text == "ordinary":
            response = AIMessage(content="finished")
        else:
            response = AIMessage(
                content="",
                tool_calls=[
                    call(
                        "create_work_item",
                        "work-approval",
                        {"changes": {"title": "虚拟安排"}},
                    )
                ],
            )
        return ChatResult(generations=[ChatGeneration(message=response)])


def test_planner_native_approval_reject_and_restart(monkeypatch):
    enable(monkeypatch)
    monkeypatch.setattr(
        "minideerflow.runtime.runner.build_chat_model", lambda _: PlannerModel(responses=[])
    )
    with TestClient(create_app()) as client:
        app = client.app
        assert "create_work_item" in app.state.runner.approval_tools
        _, simple = create_run(client, app, message="ordinary")
        assert run_details(client, simple)["tool_calls"] == []
        _, rejected = create_run(client, app)
        assert not client.get(BASE + "/work-items").json()["items"]
        decide(
            client, rejected, current_approval(client, rejected), [{"type": "reject"}]
        ).raise_for_status()
        drain(client, app)
        assert not client.get(BASE + "/work-items").json()["items"]
        _, approved = create_run(client, app)
        pending = current_approval(client, approved)
    with TestClient(create_app()) as client:
        assert run_details(client, approved)["execution_phase"] == "WAITING_APPROVAL"
        decide(client, approved, pending, [{"type": "approve"}]).raise_for_status()
        drain(client, client.app)
        result = run_details(client, approved)
        assert result["status"] == "SUCCEEDED"
        assert len(client.get(BASE + "/work-items").json()["items"]) == 1, result["tool_calls"]
    monkeypatch.setenv("PERSONAL_PLANNER_ENABLED", "false")
    get_settings.cache_clear()
    with TestClient(create_app()) as client:
        assert "create_work_item" not in client.app.state.tool_registry.names
        assert write(client, BASE + "/work-items", {"title": "关闭后"}).status_code == 409
        assert len(client.get(BASE + "/work-items").json()["items"]) == 1


def test_cancelled_approval_cannot_write_and_automatic_has_only_planner_reads(monkeypatch):
    from minideerflow.always_on.models import AUTO_READ
    from minideerflow.planner.models import PLANNER_READS, PLANNER_WRITES

    enable(monkeypatch)
    monkeypatch.setattr(
        "minideerflow.runtime.runner.build_chat_model", lambda _: PlannerModel(responses=[])
    )
    with TestClient(create_app()) as client:
        app = client.app
        assert PLANNER_READS <= AUTO_READ
        assert not PLANNER_WRITES & AUTO_READ
        _, run = create_run(client, app)
        approval = current_approval(client, run)
        client.post(f"/api/runs/{run}/cancel").raise_for_status()
        assert run_details(client, run)["status"] == "CANCELLED"
        assert decide(client, run, approval, [{"type": "approve"}]).status_code == 409
        assert client.get(BASE + "/work-items").json()["items"] == []
