"""计划快照、事务及 P14 提醒的真实 SQLite 局部验证。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from fastapi.testclient import TestClient
from test_planner_goals import BASE, NOW, enable, write

from minideerflow.main import create_app

SCHEDULE = "/api/personal/schedules"
WINDOW = {"from_date": "2030-04-04", "to_date": "2030-04-04"}


def create_event(client, title, start, end):
    return (
        write(
            client,
            SCHEDULE,
            {
                "title": title,
                "start_at": f"2030-04-04T{start}+08:00",
                "end_at": f"2030-04-04T{end}+08:00",
            },
        )
        .raise_for_status()
        .json()["event"]
    )


def schedule(client):
    return client.get(SCHEDULE, params=WINDOW).raise_for_status().json()["events"]


def block(title, first="15:00", last="16:00"):
    return {
        "type": "CREATE_BLOCK",
        "title": title,
        "start_at": f"2030-04-04T{first}+08:00",
        "end_at": f"2030-04-04T{last}+08:00",
    }


def move(event):
    return {
        "type": "MOVE_BLOCK",
        "schedule_id": event["id"],
        "expected_revision": event["revision"],
        "new_start": "2030-04-04T13:00+08:00",
        "new_end": "2030-04-04T14:00+08:00",
    }


def test_fixed_conflicts_atomic_apply_stale_cas_and_restart(monkeypatch):
    enable(monkeypatch)
    with TestClient(create_app()) as client:
        client.app.state.personal.clock = lambda: NOW
        fixed = create_event(client, "虚拟会议", "10:00", "11:00")
        adjustable = create_event(client, "虚拟整理", "10:00", "11:00")
        plans = BASE + "/plans"
        assert write(client, plans, {**WINDOW, "operations": [move(adjustable)]}).status_code == 409
        write(
            client,
            f"{BASE}/schedule-links/{adjustable['id']}",
            {
                "expected_revision": 0,
                "flexibility": "FLEXIBLE",
            },
            method="PATCH",
        ).raise_for_status()
        context = client.get(BASE + "/planning-context", params=WINDOW).raise_for_status().json()
        assert context["conflicts"]["total"] == 1
        assert (
            write(
                client, plans, {**WINDOW, "operations": [block("冲突", "10:15", "10:30")]}
            ).status_code
            == 409
        )
        body = {**WINDOW, "operations": [move(adjustable), block("新时段")]}
        draft = write(client, plans, body).raise_for_status().json()
        assert draft["status"] == "DRAFT" and len(schedule(client)) == 2
        updated = (
            write(
                client,
                f"{SCHEDULE}/{fixed['id']}",
                {
                    "expected_revision": 1,
                    "title": "虚拟会议更新",
                },
                method="PATCH",
            )
            .raise_for_status()
            .json()["event"]
        )
        stale_path = f"{plans}/{draft['id']}"
        assert write(client, stale_path + "/apply", {"expected_revision": 1}).status_code == 409
        assert client.get(stale_path).json()["status"] == "STALE"
        assert {event["id"]: event["revision"] for event in schedule(client)} == {
            adjustable["id"]: 1,
            updated["id"]: 2,
        }
        draft = write(client, plans, body).raise_for_status().json()
        path = f"{plans}/{draft['id']}/apply"
        with ThreadPoolExecutor() as pool:
            result = list(
                pool.map(lambda _: write(client, path, {"expected_revision": 1}), range(2))
            )
        assert sorted(response.status_code for response in result) == [200, 409]
        assert len(schedule(client)) == 3
    with TestClient(create_app()) as client:
        client.app.state.personal.clock = lambda: NOW
        assert client.get(f"{plans}/{draft['id']}").json()["status"] == "APPLIED"
        events = schedule(client)
        assert (
            next(event for event in events if event["id"] == adjustable["id"])["start_at"]
            == "2030-04-04T05:00:00Z"
        )


def test_rollback_on_late_insert_failure_and_expiry(monkeypatch):
    enable(monkeypatch)
    with TestClient(create_app(), raise_server_exceptions=False) as client:
        client.app.state.personal.clock = lambda: NOW
        plans = BASE + "/plans"
        body = {**WINDOW, "operations": [block("首项"), block("次项", "16:00", "17:00")]}
        draft = write(client, plans, body).raise_for_status().json()
        path = f"{plans}/{draft['id']}"

        async def sabotage():
            async with client.app.state.planner.database.transaction() as conn:
                await conn.execute("""CREATE TRIGGER synthetic_failure
                    BEFORE INSERT ON schedule_events WHEN NEW.title='次项'
                    BEGIN SELECT RAISE(ABORT,'synthetic'); END""")

        client.portal.call(sabotage)
        assert write(client, path + "/apply", {"expected_revision": 1}).status_code == 500
        assert schedule(client) == []
        assert client.get(path).json()["status"] == "DRAFT"
        client.app.state.personal.clock = lambda: datetime(2030, 4, 4, 11, tzinfo=UTC)
        expired = write(client, path + "/apply", {"expected_revision": 1})
        assert expired.status_code == 409 and expired.json()["detail"]["code"] == "PLANNER_EXPIRED"
        assert client.get(path).json()["status"] == "EXPIRED"


def test_dst_point_and_cross_midnight_free_window(monkeypatch):
    enable(monkeypatch)
    monkeypatch.setenv("PERSONAL_TIMEZONE", "America/New_York")
    with TestClient(create_app()) as client:
        client.app.state.personal.clock = lambda: datetime(2030, 3, 9, 10, tzinfo=UTC)
        for title, start, end in (
            ("跨夜时段", "2030-03-09T23:00-05:00", "2030-03-10T01:30-05:00"),
            ("点事件", "2030-03-10T03:00-04:00", None),
        ):
            write(
                client, SCHEDULE, {"title": title, "start_at": start, "end_at": end}
            ).raise_for_status()
        response = (
            client.get(
                BASE + "/planning-context",
                params={
                    "from_date": "2030-03-10",
                    "to_date": "2030-03-10",
                    "available_start": "01:00",
                    "available_end": "04:00",
                },
            )
            .raise_for_status()
            .json()
        )
        assert response["schedules"]["total"] == 2
        assert response["availability"]["items"] == [
            {"start_at": "2030-03-10T06:30:00Z", "end_at": "2030-03-10T07:00:00Z"},
            {"start_at": "2030-03-10T07:00:01Z", "end_at": "2030-03-10T08:00:00Z"},
        ]
