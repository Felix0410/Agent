"""通过公开 API 验证真实数据库中的日志、权重和重开语义。"""

from datetime import UTC, datetime
from uuid import uuid4

from fastapi.testclient import TestClient

from minideerflow.main import create_app

BASE = "/api/planner"
NOW = datetime(2030, 4, 3, 10, tzinfo=UTC)


def enable(monkeypatch, *, discovery=False):
    for flag in ("PERSONAL_ENABLED", "ALWAYS_ON_ENABLED", "PERSONAL_PLANNER_ENABLED"):
        monkeypatch.setenv(flag, "true")
    monkeypatch.setenv("PERSONAL_DISCOVERY_ENABLED", str(discovery))


def write(client, path, body, *, method="POST", key=None):
    return client.request(method, path, json={**body, "idempotency_key": key or str(uuid4())})


def goal(client, tracking, **fields):
    return (
        write(
            client,
            BASE + "/goals",
            {
                "title": "虚拟目标",
                "category": "FITNESS",
                "start_date": "2030-03-01",
                "tracking": tracking,
                **fields,
            },
        )
        .raise_for_status()
        .json()
    )


def read_progress(client, target):
    return client.get(f"{BASE}/goals/{target['id']}/progress").raise_for_status().json()


def test_weekly_work_logs_reopen_and_restart(monkeypatch):
    enable(monkeypatch)
    with TestClient(create_app()) as client:
        client.app.state.personal.clock = lambda: NOW
        track = {"type": "WEEKLY_COUNT", "target_count": 3, "activity_label": "演示训练"}
        target = goal(client, track)
        path = f"{BASE}/goals/{target['id']}/logs"
        item = write(
            client, BASE + "/work-items", {"title": "虚构训练", "goal_id": target["id"]}
        ).json()
        body = {
            "kind": "ACTIVITY",
            "activity_count": 1,
            "duration_minutes": 45,
            "occurred_at": "2030-04-01T08:00+08:00",
            "source_work_item_id": item["id"],
        }
        assert write(client, path, body).status_code == 409
        assert read_progress(client, target)["actual_count"] == 0
        work_path = f"{BASE}/work-items/{item['id']}"
        complete = (
            write(client, work_path + "/complete", {"expected_revision": 1})
            .raise_for_status()
            .json()
        )
        assert complete["status"] == "DONE" and read_progress(client, target)["actual_count"] == 0
        first = write(client, path, body).raise_for_status().json()
        assert write(client, path, body).status_code == 409
        duplicate_key = str(uuid4())
        second_body = {**body, "source_work_item_id": None, "occurred_at": "2030-04-03T09:00+08:00"}
        second = write(client, path, second_body, key=duplicate_key).raise_for_status().json()
        assert write(client, path, second_body, key=duplicate_key).json() == second
        assert (
            write(client, path, {**second_body, "activity_count": 2}, key=duplicate_key).status_code
            == 409
        )
        previous = {**second_body, "occurred_at": "2030-03-31T15:59:59Z"}
        write(client, path, previous).raise_for_status()
        progress = read_progress(client, target)
        assert (progress["actual_count"], progress["target_count"]) == (2, 3)
        assert progress["weeks"][-2]["actual_count"] == 1
        assert (
            write(client, work_path + "/reopen", {"expected_revision": 2}).json()["status"]
            == "OPEN"
        )
        assert read_progress(client, target)["actual_count"] == 2
        void = write(client, f"{BASE}/logs/{first['id']}/void", {"expected_revision": 1})
        assert void.json()["status"] == "VOID"
        assert read_progress(client, target)["actual_count"] == 1
        changes = write(
            client,
            f"{BASE}/goals/{target['id']}",
            {
                "expected_revision": 1,
                "timezone": "UTC",
            },
            method="PATCH",
        )
        assert changes.status_code == 409
    with TestClient(create_app()) as client:
        client.app.state.personal.clock = lambda: NOW
        assert read_progress(client, target)["actual_count"] == 1
        client.app.state.personal.clock = lambda: datetime(2030, 4, 7, 16, tzinfo=UTC)
        assert read_progress(client, target)["actual_count"] == 0


def test_metric_unit_target_and_milestone_progress(monkeypatch):
    enable(monkeypatch)
    with TestClient(create_app()) as client:
        client.app.state.personal.clock = lambda: NOW
        tracking = {
            "type": "METRIC",
            "metric_name": "虚拟训练重量",
            "unit": "kg",
            "baseline": 30,
            "target": 40,
            "direction": "INCREASE",
        }
        target = goal(client, tracking)
        assert read_progress(client, target)["latest"] is None
        log_path = f"{BASE}/goals/{target['id']}/logs"
        data = {
            "kind": "METRIC",
            "occurred_at": "2030-04-03T08:00+08:00",
            "metric_value": 28,
            "unit": "kg",
        }
        assert write(client, log_path, {**data, "unit": "lb"}).status_code == 422
        write(client, log_path, data).raise_for_status()
        assert read_progress(client, target)["ratio"] == -20
        write(
            client, log_path, {**data, "metric_value": 35, "occurred_at": "2030-04-03T12:00+08:00"}
        ).raise_for_status()
        result = read_progress(client, target)
        assert len(result["trend"]) == 2 and result["latest"] == 35 and result["ratio"] == 50
        update = write(
            client,
            f"{BASE}/goals/{target['id']}",
            {
                "expected_revision": 1,
                "tracking": {**tracking, "target": 50},
            },
            method="PATCH",
        )
        update.raise_for_status()
        assert read_progress(client, target)["ratio"] == 25
        milestone_goal = goal(client, {"type": "MILESTONES"}, category="PROJECT")
        milestone_path = f"{BASE}/goals/{milestone_goal['id']}/milestones"
        first = (
            write(client, milestone_path, {"title": "设计", "weight": 2}).raise_for_status().json()
        )
        write(client, milestone_path, {"title": "构建", "weight": 3}).raise_for_status()
        write(
            client,
            f"{BASE}/milestones/{first['id']}",
            {
                "expected_revision": 1,
                "status": "DONE",
            },
            method="PATCH",
        ).raise_for_status()
        assert read_progress(client, milestone_goal)["ratio"] == 40
