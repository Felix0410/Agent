"""上下文按同一个快照查询事实和待确认摘要。"""

import json

from fastapi.testclient import TestClient
from test_planner_goals import BASE, NOW, enable, goal, write

from minideerflow.main import create_app
from minideerflow.tools.planner_tools import bounded


def test_context_sections_snapshot_and_budget(monkeypatch):
    enable(monkeypatch)
    with TestClient(create_app()) as client:
        client.app.state.personal.clock = lambda: NOW
        target = goal(client, {"type": "WEEKLY_COUNT", "target_count": 3, "activity_label": "演示"})
        write(
            client,
            f"{BASE}/goals/{target['id']}/logs",
            {
                "kind": "ACTIVITY",
                "occurred_at": "2030-04-03T08:00+08:00",
                "activity_count": 2,
            },
        ).raise_for_status()
        write(
            client, BASE + "/work-items", {"title": "关联目标", "goal_id": target["id"]}
        ).raise_for_status()
        params = {"goal_id": target["id"], "sections": ["goals", "work_items"]}
        result = client.get(BASE + "/context", params=params).raise_for_status().json()
        assert set(result) == {"as_of", "timezone", "range", "goals", "work_items"}
        assert result["goals"]["items"][0]["progress"]["actual_count"] == 2
        assert result["work_items"]["total"] == 1
        assert (
            client.get(BASE + "/context?date_from=2030-04-03&date_to=2030-04-10").status_code == 422
        )
    large = {
        "work_items": {
            "total": 50,
            "has_more": False,
            "items": [{"title": "模拟" * 120, "description": "数据" * 600} for _ in range(50)],
        }
    }
    encoded = bounded(large)
    assert len(encoded.encode()) <= 16384
    assert json.loads(encoded)["work_items"]["truncated"]
