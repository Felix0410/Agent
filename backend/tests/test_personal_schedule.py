"""隔离业务 SQLite、ToolNode 和 Saver 的日程回归。"""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from test_hitl import call, create_run, current_approval, decide, run_details
from test_lead import ScriptedModel
from test_runs_api import drain

from minideerflow.config import get_settings
from minideerflow.main import create_app

SCHEDULE = "/api/personal/schedules"
DRAFT = {
    "title": "虚构活动",
    "start_at": "2030-04-05T23:30+08:00",
    "end_at": "2030-04-06T01:00+08:00",
}


def key():
    return str(uuid4())


def events(client, day):
    return client.get(SCHEDULE, params={"from_date": day}).raise_for_status().json()["events"]


def test_schedule_keys_ranges_and_cas(monkeypatch):
    monkeypatch.setenv("PERSONAL_ENABLED", "true")
    with TestClient(create_app()) as client:
        body = {**DRAFT, "idempotency_key": key()}
        first = client.post(SCHEDULE, json=body).raise_for_status().json()
        assert client.post(SCHEDULE, json=body).json() == first
        assert client.post(SCHEDULE, json={**body, "title": "改写"}).status_code == 409
        record = first["event"]
        assert record["start_at"] == "2030-04-05T15:30:00Z"
        assert events(client, "2030-04-06") == [record]
        point = {**DRAFT, "title": "虚构点", "end_at": None, "idempotency_key": key()}
        created = client.post(SCHEDULE, json=point).raise_for_status().json()
        assert [row["id"] for row in created["conflicts"]] == [record["id"]]
        path = f"{SCHEDULE}/{record['id']}"

        def update(title):
            return client.patch(
                path, json={"title": title, "expected_revision": 1, "idempotency_key": key()}
            )

        with ThreadPoolExecutor() as pool:
            assert sorted(response.status_code for response in pool.map(update, ["甲", "乙"])) == [
                200,
                409,
            ]
        cancel = {"expected_revision": 2, "idempotency_key": key()}
        assert client.post(path + "/cancel", json=cancel).json()["event"]["status"] == "CANCELLED"
        assert client.post(path + "/cancel", json=cancel).json()["event"]["revision"] == 3
        assert events(client, "2030-04-06") == []
    with TestClient(create_app()) as client:
        assert events(client, "2030-04-05") == [created["event"]]


def test_disabled_and_invalid_dst(monkeypatch):
    with TestClient(create_app()) as client:
        assert client.get(SCHEDULE).status_code == 409
    monkeypatch.setenv("PERSONAL_ENABLED", "true")
    get_settings.cache_clear()
    with TestClient(create_app()) as client:
        for time in ("2030-03-10T02:30", "2030-03-10T02:30-05:00"):
            invalid = {
                "title": "虚构 DST",
                "start_at": time,
                "timezone": "America/New_York",
                "idempotency_key": key(),
            }
            assert (
                client.post(SCHEDULE, json=invalid).json()["detail"]["code"]
                == "SCHEDULE_INVALID_TIME"
            )
        assert client.get(SCHEDULE, params={"from_date": "20300405"}).status_code == 422
        assert (
            client.post(SCHEDULE, json={**DRAFT, "unexpected": "private"}).json()["detail"]["code"]
            == "PERSONAL_INVALID_INPUT"
        )


class ScheduleModel(ScriptedModel):
    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        last = messages[-1]
        response = (
            AIMessage(content="finished")
            if isinstance(last, ToolMessage)
            else AIMessage(
                content="", tool_calls=[call("create_schedule", "explicit-event", {"event": DRAFT})]
            )
        )
        return ChatResult(generations=[ChatGeneration(message=response)])


def test_schedule_native_approval_with_global_hitl_off(monkeypatch):
    monkeypatch.setenv("PERSONAL_ENABLED", "true")
    monkeypatch.setattr(
        "minideerflow.runtime.runner.build_chat_model", lambda _: ScheduleModel(responses=[])
    )
    app = create_app()
    with TestClient(app) as client:
        assert "write_text" not in app.state.runner.approval_tools
        _, run = create_run(client, app)
        assert run_details(client, run)["execution_phase"] == "WAITING_APPROVAL"
        assert events(client, "2030-04-05") == []
        pending = current_approval(client, run)
    with TestClient(create_app()) as client:
        app = client.app
        assert current_approval(client, run)["id"] == pending["id"]
        assert pending["actions"][0]["allowed_decisions"] == ["approve", "reject"]
        decide(client, run, pending, [{"type": "approve"}]).raise_for_status()
        drain(client, app)
        assert run_details(client, run)["status"] == "SUCCEEDED"
        assert len(events(client, "2030-04-05")) == 1
        assert not decide(client, run, pending, [{"type": "approve"}]).json()["queued"]
        _, blocked = create_run(client, app)
        decide(
            client, blocked, current_approval(client, blocked), [{"type": "reject"}]
        ).raise_for_status()
        drain(client, app)
        assert len(events(client, "2030-04-05")) == 1
