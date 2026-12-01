"""验证历史授权、可信来源、降级和重启，全部使用合成对话。"""

import json

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from test_hitl import call, create_run, run_details
from test_lead import ScriptedModel

from minideerflow.main import create_app
from minideerflow.runtime.models import RunStatus

PREFIX = "/api/personal/history/threads/"
FORGED = "00000000-0000-0000-0000-000000000000"


class HistoryModel(ScriptedModel):
    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        last = messages[-1]
        if isinstance(last, ToolMessage):
            hits = json.loads(last.content)["hits"]
            markers = " ".join(f"[H:{item['id']}]" for item in hits)
            reply = AIMessage(content=f"{markers} [H:{FORGED}]")
        elif last.content.startswith("find"):
            terms = last.content.removeprefix("find ")
            reply = AIMessage(
                content="",
                tool_calls=[
                    call(
                        "search_history",
                        "search",
                        {"query": terms, "keywords": [terms], "top_k": 5},
                    )
                ],
            )
        else:
            reply = AIMessage(content="assistant secret is never indexed")
        return ChatResult(generations=[ChatGeneration(message=reply)])


def app_for(monkeypatch):
    monkeypatch.setenv("PERSONAL_ENABLED", "true")
    monkeypatch.setenv("PERSONAL_HISTORY_ENABLED", "true")
    monkeypatch.setattr(
        "minideerflow.runtime.runner.build_chat_model",
        lambda _: HistoryModel(responses=[]),
    )
    return create_app()


def change(client, thread, rev, enabled):
    return client.patch(PREFIX + thread, json={"enabled": enabled, "expected_revision": rev})


def read(client, app, query):
    _, run = create_run(client, app, "find " + query)
    detail = run_details(client, run)
    assert detail["status"] == "SUCCEEDED", detail
    payload = json.loads(detail["tool_calls"][0]["result"])
    return run, payload


def test_history_grant_withdraw_restart_and_source_scope(monkeypatch):
    app = app_for(monkeypatch)
    with TestClient(app) as client:
        first, source = create_run(
            client, app, "虚构往事 苍穹罗盘存放在柜17，另有 violet-telescope。"
        )
        create_run(client, app, "未授权苍穹罗盘，不得召回")
        assert not read(client, app, "苍穹罗盘")[1]["hits"]
        assert change(client, first, 0, True).json()["index_state"] == "ready"
        assert change(client, first, 0, False).status_code == 409
        _, newer = create_run(client, app, "星核 是很短的合成关键词。", first)
        for search, target in (("苍穹罗盘", source), ("violet-telescope", source), ("星核", newer)):
            run, payload = read(client, app, search)
            assert [hit["source_run_id"] for hit in payload["hits"]] == [target]
        assert not read(client, app, 'assistant "OR" secret NEAR(8)')[1]["hits"]
        assert change(client, first, 1, False).json()["enabled"] is False
        assert not read(client, app, "星核")[1]["hits"]
        evidence = client.get(f"/api/runs/{run}/history-evidence").json()
        assert evidence["invalid_reference_count"] == 1 and evidence["evidence"][0]["cited"]
    app = app_for(monkeypatch)
    with TestClient(app) as client:
        assert not read(client, app, "星核")[1]["hits"]
        assert client.get(f"/api/runs/{run}/history-evidence").json() == evidence
        assert "星核" in evidence["evidence"][0]["quote"]


def test_history_index_degraded_and_failed_run_excluded(monkeypatch):
    app = app_for(monkeypatch)
    with TestClient(app) as client:
        thread, source = create_run(client, app, "光舟 密码是合成示例 671")
        change(client, thread, 0, True).raise_for_status()

        async def corrupt_fixture():
            repo = app.state.repository
            failed = await repo.create_run(thread, "未完成光舟不能查到")
            await repo.transition_run(failed.id, RunStatus.CREATED, RunStatus.RUNNING)
            await repo.complete_run(failed.id, status=RunStatus.FAILED, error_code="FIXTURE")
            async with repo.database.transaction() as conn:
                await conn.execute("DROP TABLE personal_fts_words")

        client.portal.call(corrupt_fixture)
        _, payload = read(client, app, "光舟")
        # 短词本来不需要 MATCH。重启重建空表后确认派生缺失可解释。
        assert [hit["source_run_id"] for hit in payload["hits"]] == [source]
    app = app_for(monkeypatch)
    with TestClient(app) as client:
        assert client.get(PREFIX + thread).json()["index_state"] == "degraded"
        assert read(client, app, "光舟")[1]["index_state"] == "degraded"
        path = PREFIX + thread + "/rebuild"
        assert client.post(path, json={"expected_revision": 1}).json()["index_state"] == "ready"
