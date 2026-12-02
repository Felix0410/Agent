"""使用固定时钟、SQLite、原 RunService 及 Fake 模型验证后台契约。"""

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_runner import fake_factory
from test_runs_api import drain

from minideerflow.always_on.models import TRIGGER_NOTICE
from minideerflow.core.model import ModelNotConfigured
from minideerflow.main import create_app
from minideerflow.personal.models import PersonalError
from minideerflow.runtime.models import RunStatus

EVENTS = "/api/always-on/events"


@pytest.fixture
def setup(monkeypatch, tmp_path):
    data = tmp_path / "data"
    root = tmp_path.resolve() / "status"
    root.mkdir()
    for name, value in {
        "RUNTIME_DB_PATH": data / "runtime.sqlite3",
        "CHECKPOINT_DB_PATH": data / "checkpoints.sqlite3",
        "WORKSPACE_ROOT_PATH": data / "workspaces",
        "ALWAYS_ON_STATUS_ROOT": root,
        "PERSONAL_ENABLED": "true",
        "PERSONAL_HISTORY_ENABLED": "true",
        "ALWAYS_ON_ENABLED": "true",
    }.items():
        monkeypatch.setenv(name, str(value))
    return root, [datetime(2030, 1, 1, 0, 0, tzinfo=UTC)]


def boot(client, app, now):
    service = app.state.always_on
    client.portal.call(service.scheduler.shutdown)
    service.clock = lambda: now[0]
    return lambda: client.portal.call(service.scheduler.tick)


def get(client, path):
    return client.get(path).raise_for_status().json()


def create(client, trigger, action=None):
    payload = {
        "title": "虚构委托",
        "trigger": trigger,
        "action": action or {"type": "NOTIFY", "text": "到期"},
        "idempotency_key": str(uuid4()),
    }
    event = client.post(EVENTS, json=payload).raise_for_status().json()
    assert client.post(EVENTS, json=payload).json() == event
    assert client.post(EVENTS, json=payload | {"title": "冲突"}).status_code == 409
    return f"{EVENTS}/{event['id']}"


def transition(client, path, operation):
    args = {
        "expected_revision": get(client, path)["revision"],
        "idempotency_key": str(uuid4()),
    }
    endpoint = f"{path}/{operation}"
    result = client.post(endpoint, json=args).raise_for_status().json()
    assert client.post(endpoint, json=args).json() == result
    return result


def agent(thread):
    return {"type": "AGENT_RUN", "target_thread_id": thread, "instruction": "分析实验"}


def test_wait_after_restart_and_only_one_dispatch(setup):
    root, now = setup
    constructions = []

    def model(settings):
        constructions.append(settings)
        return fake_factory(settings)

    # 1. 创建条件并等两次，模型都未构造。
    app = create_app()
    with TestClient(app) as client:
        tick = boot(client, app, now)
        app.state.runner.model_factory = model
        thread = client.post("/api/threads", json={}).raise_for_status().json()["id"]
        path = create(
            client, {"type": "JOB_STATUS", "job_id": "job", "poll_seconds": 10}, agent(thread)
        )
        status = {"job_id": "job", "status": "RUNNING", "updated_at": now[0].isoformat()}
        (root / "job.json").write_text(json.dumps(status))
        tick()
        now[0] += timedelta(seconds=11)
        tick()
        assert len(get(client, path + "/checks")) == 2
        assert get(client, f"/api/threads/{thread}/runs") == []
        assert not constructions

    # 2. 在完全相同的 SQLite 中重启，更新后仅派发一次。
    app = create_app()
    with TestClient(app) as client:
        tick = boot(client, app, now)
        app.state.runner.model_factory = model
        now[0] += timedelta(seconds=11)
        (root / "job.json").write_text(
            json.dumps(status | {"status": "SUCCEEDED", "updated_at": now[0].isoformat()})
        )
        tick()
        drain(client, app)
        tick()
        tick()
        (run,) = get(client, f"/api/threads/{thread}/runs")
        assert run["origin"] == "ALWAYS_ON" and run["status"] == "SUCCEEDED"
        assert get(client, path)["status"] == "COMPLETED"
        (execution,) = get(client, path + "/executions")
        assert execution["run_id"] == run["id"]
        assert execution["dispatch_attempts"] == 1 and execution["next_attempt_at"] is None
        assert constructions
        notice = get(client, "/api/always-on/notifications")["notifications"]
        assert {row["kind"] for row in notice} == {"TRIGGERED", "COMPLETED"}
        completed = next(row for row in notice if row["kind"] == "COMPLETED")
        client.post(f"/api/always-on/notifications/{completed['id']}/read").raise_for_status()

    with TestClient(create_app()) as client:
        assert len(get(client, path + "/executions")) == 1
        assert len(get(client, "/api/always-on/notifications?unread=true")["notifications"]) == 1


def test_recurring_and_failed_dependency_notify_without_model(setup):
    _, now = setup
    app = create_app()
    with TestClient(app) as client:
        tick = boot(client, app, now)
        thread = client.post("/api/threads", json={}).raise_for_status().json()["id"]
        run = client.portal.call(app.state.repository.create_run, thread, "前置运行")

        async def fail():
            await app.state.repository.complete_run(
                run.id, status=RunStatus.FAILED, error_code="MODEL_UPSTREAM_ERROR"
            )

        client.portal.call(fail)

        def unexpected(_):
            pytest.fail("通知和依赖检查不能构造模型")

        app.state.runner.model_factory = unexpected
        recurring = create(
            client,
            {"type": "RECURRING", "cadence": "DAILY", "local_time": "01:00", "timezone": "UTC"},
        )
        failed = create(
            client, {"type": "RUN_DEPENDENCY", "predecessor_run_id": run.id}, agent(thread)
        )
        tick()
        assert get(client, failed)["status"] == "FAILED"
        assert get(client, failed + "/executions") == []
        now[0] += timedelta(days=3, hours=2)
        tick()
        tick()
        assert len(get(client, recurring + "/executions")) == 1
        now[0] += timedelta(days=1)
        tick()
        assert len(get(client, recurring + "/executions")) == 2
        assert get(client, recurring)["status"] == "ACTIVE"


def test_pause_preserves_ready_and_transaction_rejects_expired_dispatch(setup):
    _, now = setup
    app = create_app()
    with TestClient(app) as client:
        tick = boot(client, app, now)
        thread = client.post("/api/threads", json={}).raise_for_status().json()["id"]

        def unconfigured(_):
            raise ModelNotConfigured()

        app.state.runner.model_factory = unconfigured
        path = create(
            client,
            {"type": "ONCE", "at": (now[0] + timedelta(seconds=1)).isoformat()},
            agent(thread),
        )
        now[0] += timedelta(seconds=2)
        tick()
        ready = get(client, path)["execution"]
        assert ready["status"] == "READY" and ready["last_error_code"] == "MODEL_NOT_CONFIGURED"
        transition(client, path, "pause")
        now[0] += timedelta(seconds=10)
        tick()
        assert get(client, path)["execution"]["id"] == ready["id"]
        transition(client, path, "resume")
        now[0] += timedelta(days=1)

        async def stale_dispatch():
            # 模拟调度器读到 READY 后，准入检查期间恰好超过时限。
            with pytest.raises(PersonalError, match="EVENT_NOT_DISPATCHABLE"):
                await app.state.repository.create_run(
                    thread, "分析实验" + TRIGGER_NOTICE, event_execution_id=ready["id"]
                )

        client.portal.call(stale_dispatch)
        tick()
        assert get(client, path)["status"] == "EXPIRED"
        assert get(client, f"/api/threads/{thread}/runs") == []


def test_claim_cas_and_cancel_discard_in_flight_probe(setup):
    _, now = setup
    app = create_app()
    with TestClient(app) as client:
        boot(client, app, now)
        path = create(client, {"type": "ONCE", "at": (now[0] + timedelta(seconds=1)).isoformat()})
        now[0] += timedelta(seconds=2)
        repo = app.state.always_on.repository

        async def concurrent_claim():
            import asyncio

            return await asyncio.gather(repo.claim(now[0], "first:"), repo.claim(now[0], "second:"))

        first, second = client.portal.call(concurrent_claim)
        (claimed,) = first + second
        transition(client, path, "cancel")

        async def late():
            from minideerflow.always_on.triggers import check

            result = await check(claimed, now[0], repo, None)
            await repo.record(claimed, result, now[0])

        client.portal.call(late)
        assert get(client, path)["status"] == "CANCELLED"
        assert get(client, path + "/executions") == []
        assert not get(client, "/api/always-on/notifications")["notifications"]


def test_committed_run_orphan_is_not_dispatched_twice(setup):
    _, now = setup
    app = create_app()
    with TestClient(app) as client:
        tick = boot(client, app, now)
        thread = client.post("/api/threads", json={}).raise_for_status().json()["id"]

        def unconfigured(_):
            raise ModelNotConfigured()

        app.state.runner.model_factory = unconfigured
        path = create(
            client,
            {"type": "ONCE", "at": (now[0] + timedelta(seconds=1)).isoformat()},
            agent(thread),
        )
        now[0] += timedelta(seconds=2)
        tick()
        occurrence = get(client, path)["execution"]
        now[0] += timedelta(seconds=6)

        async def commit_without_enqueue():
            return await app.state.repository.create_run(
                thread, "分析实验" + TRIGGER_NOTICE, event_execution_id=occurrence["id"]
            )

        interrupted = client.portal.call(commit_without_enqueue)
        assert interrupted.status == "CREATED"

    app = create_app()
    with TestClient(app) as client:
        tick = boot(client, app, now)
        tick()
        tick()
        (record,) = get(client, f"/api/threads/{thread}/runs")
        assert record["id"] == interrupted.id and record["status"] == "FAILED"
        assert get(client, path)["status"] == "FAILED"


def test_bad_probe_pauses_then_manual_resume_recovers(setup):
    root, now = setup
    app = create_app()
    with TestClient(app) as client:
        tick = boot(client, app, now)
        path = create(client, {"type": "JOB_STATUS", "job_id": "job", "poll_seconds": 10})
        (root / "job.json").write_text("invalid")
        for _ in range(5):
            tick()
            now[0] += timedelta(hours=1)
        assert get(client, path)["status"] == "PAUSED"
        assert len(get(client, path + "/checks")) == 5
        transition(client, path, "resume")
        (root / "job.json").write_text(
            json.dumps({"job_id": "job", "status": "SUCCEEDED", "updated_at": now[0].isoformat()})
        )
        tick()
        assert get(client, path)["status"] == "COMPLETED"
        assert {
            row["kind"] for row in get(client, "/api/always-on/notifications")["notifications"]
        } == {
            "FAILED",
            "REMINDER",
        }


def test_automatic_origin_preserves_history_and_declaration_scope(setup):
    _, now = setup
    app = create_app()
    with TestClient(app) as client:
        tick = boot(client, app, now)
        app.state.runner.model_factory = fake_factory
        thread = client.post("/api/threads", json={}).raise_for_status().json()["id"]
        history = f"/api/personal/history/threads/{thread}"
        client.patch(history, json={"expected_revision": 0, "enabled": True}).raise_for_status()
        user = (
            client.post(f"/api/threads/{thread}/runs", json={"message": "用户亲自输入"})
            .raise_for_status()
            .json()["run_id"]
        )
        drain(client, app)
        path = create(
            client,
            {"type": "ONCE", "at": (now[0] + timedelta(seconds=1)).isoformat()},
            agent(thread),
        )
        now[0] += timedelta(seconds=2)
        tick()
        drain(client, app)
        tick()
        automatic = get(client, path)["execution"]["run_id"]

        async def verify():
            history_index = app.state.personal.history
            assert history_index.tables
            await app.state.memory.repository.enqueue(automatic)
            async with app.state.database.transaction() as conn:
                for table in history_index.tables.values():
                    rows = await conn.execute_fetchall(f"SELECT run_id FROM {table}")
                    assert [row["run_id"] for row in rows] == [user]
                rows = await conn.execute_fetchall(
                    "SELECT id FROM memory_jobs WHERE run_id=?", (automatic,)
                )
                assert rows == []

        client.portal.call(verify)
        client.post(history + "/rebuild", json={"expected_revision": 1}).raise_for_status()
        client.portal.call(verify)
