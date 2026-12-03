"""发现严格验证原话，后台只提交候选。"""

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from test_hitl import create_run
from test_planner_goals import BASE, enable, write
from test_runner import fake_factory

from minideerflow.main import create_app
from minideerflow.planner.discovery import prefilter, validate
from minideerflow.planner.models import Candidate

MESSAGE = "明天下午要整理实验结果。"
EXTRACTION = {
    "candidates": [
        {
            "kind": "WORK_ITEM",
            "title": "整理实验结果",
            "source_quote": MESSAGE,
            "source_start": 0,
            "source_end": len(MESSAGE),
        }
    ]
}


class Extractor:
    async def ainvoke(self, messages):
        request = json.loads(messages[-1].content)
        assert set(request) == {"message", "as_of", "timezone"}
        assert request["message"] == MESSAGE
        return SimpleNamespace(content=json.dumps(EXTRACTION, ensure_ascii=False))


def test_source_offsets_dates_and_noncommitments():
    now = datetime(2030, 4, 3, 10, tzinfo=UTC)
    local = ZoneInfo("Asia/Shanghai")
    assert prefilter(MESSAGE)
    for message in (
        "明天不需要整理实验结果。",
        "如何规划明天？",
        "请翻译「明天要开会」",
        "我已经完成了计划。",
    ):
        assert not prefilter(message)
    item = Candidate(**EXTRACTION["candidates"][0])
    assert validate(item, MESSAGE, now, local)["title"] == "整理实验结果"
    assert validate(item.model_copy(update={"source_start": 1}), MESSAGE, now, local) is None
    assert validate(item.model_copy(update={"title": "提交实验结果"}), MESSAGE, now, local) is None
    assert (
        validate(item.model_copy(update={"due_at": "2030-04-04T14:00+08:00"}), MESSAGE, now, local)[
            "proposed_due"
        ]
        is None
    )


def test_suggestion_is_durable_revocable_and_requires_acceptance(monkeypatch):
    enable(monkeypatch, discovery=True)
    monkeypatch.setattr("minideerflow.runtime.runner.build_chat_model", fake_factory)
    with TestClient(create_app()) as client:
        app = client.app
        app.state.planner.discovery_worker.factory = Extractor
        _, old = create_run(client, app, message=MESSAGE)
        assert client.get(BASE + "/discovery/jobs").json()["items"] == []
        write(
            client,
            BASE + "/discovery/preference",
            {"expected_revision": 0, "enabled": True},
            method="PATCH",
        ).raise_for_status()
        _, run_id = create_run(client, app, message=MESSAGE)

        async def wait():
            async with asyncio.timeout(3):
                while True:
                    result = await app.state.planner.discovery_jobs(0, 20)
                    if result["items"] and result["items"][0]["status"] == "DONE":
                        return
                    await asyncio.sleep(0.01)

        client.portal.call(wait)
        jobs = client.get(BASE + "/discovery/jobs").json()["items"]
        assert [job["run_id"] for job in jobs] == [run_id]
        assert jobs[0]["run_id"] != old
        candidate = client.get(BASE + "/suggestions?status=PENDING").json()["items"][0]
        assert candidate["source_quote"] == MESSAGE
        assert client.get(BASE + "/work-items").json()["items"] == []
    with TestClient(create_app()) as client:
        path = f"{BASE}/suggestions/{candidate['id']}/accept"
        body = {
            "expected_revision": 1,
            "target": "WORK_ITEM",
            "fields": {"title": "编辑后的虚拟事项"},
        }
        key = candidate["id"]
        first = write(client, path, body, key=key).raise_for_status().json()
        assert write(client, path, body, key=key).json() == first
        assert write(client, path, body).status_code == 409
        work = client.get(BASE + "/work-items").json()["items"]
        assert len(work) == 1 and work[0]["origin_suggestion_id"] == candidate["id"]
        write(
            client,
            BASE + "/discovery/preference",
            {"expected_revision": 1, "enabled": False},
            method="PATCH",
        ).raise_for_status()
        _, run = create_run(client, client.app, message=MESSAGE)
        assert all(
            job["run_id"] != run for job in client.get(BASE + "/discovery/jobs").json()["items"]
        )


def test_restarted_pending_lease_and_timeout_leave_no_formal_record(monkeypatch):
    enable(monkeypatch, discovery=True)
    monkeypatch.setattr("minideerflow.runtime.runner.build_chat_model", fake_factory)
    with TestClient(create_app()) as client:
        app = client.app
        worker = app.state.planner.discovery_worker
        # 模拟已持久领取而中断的处理，重启只允许一次恢复尝试。
        client.portal.call(worker.shutdown)
        write(
            client,
            BASE + "/discovery/preference",
            {"expected_revision": 0, "enabled": True},
            method="PATCH",
        ).raise_for_status()
        _, run_id = create_run(client, app, message=MESSAGE)

        async def mark_claimed():
            async with app.state.planner.database.transaction() as conn:
                await conn.execute(
                    """UPDATE planner_discovery_jobs SET status='RUNNING',
                    attempts=1,lease_until='2099-01-01T00:00:00Z' WHERE run_id=?""",
                    (run_id,),
                )

        client.portal.call(mark_claimed)

    class TimeoutExtractor:
        async def ainvoke(self, messages):
            raise TimeoutError

    monkeypatch.setattr(
        "minideerflow.runtime.runner.build_chat_model", lambda _: TimeoutExtractor()
    )
    with TestClient(create_app()) as client:
        app = client.app

        async def finished():
            async with asyncio.timeout(3):
                while True:
                    result = (await app.state.planner.discovery_jobs(0, 20))["items"][0]
                    if result["status"] == "FAILED":
                        return result
                    await asyncio.sleep(0.01)

        result = client.portal.call(finished)
        assert result["run_id"] == run_id
        assert result["error_code"] == "DISCOVERY_TIMEOUT" and result["attempts"] == 2
        assert write(client, f"{BASE}/discovery/jobs/{run_id}/retry", {}).status_code == 409
        assert client.get(BASE + "/suggestions").json()["items"] == []
        assert client.get(BASE + "/work-items").json()["items"] == []
