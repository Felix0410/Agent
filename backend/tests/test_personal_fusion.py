"""组合场景的权限和学习边界，受控模型不代表真实效果。"""

import asyncio

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from test_hitl import call, create_run, run_details
from test_lead import ScriptedModel

from minideerflow.main import create_app
from minideerflow.memory.extractor import MemoryExtractor
from minideerflow.research.provider import TavilyProvider


def test_fusion_guard_blocks_same_batch_external_call(monkeypatch):
    monkeypatch.setenv("PERSONAL_ENABLED", "true")
    monkeypatch.setenv("TAVILY_API_KEY", "synthetic-no-network")

    async def must_not_request(self, query, max_results=5):
        raise AssertionError("external tool must not run in a personal batch")

    monkeypatch.setattr(TavilyProvider, "search", must_not_request)

    class Model(ScriptedModel):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            reply = (
                AIMessage(content="done")
                if isinstance(messages[-1], ToolMessage)
                else AIMessage(
                    content="",
                    tool_calls=[
                        call("list_schedules", "personal", {}),
                        call("search_web", "external", {"query": "synthetic"}),
                    ],
                )
            )
            return ChatResult(generations=[ChatGeneration(message=reply)])

    monkeypatch.setattr(
        "minideerflow.runtime.runner.build_chat_model", lambda _: Model(responses=[])
    )
    app = create_app()
    with TestClient(app) as client:
        _, run = create_run(client, app, "合成联合任务")
        tools = {row["name"]: row for row in run_details(client, run)["tool_calls"]}
        assert tools["list_schedules"]["ok"]
        assert "PERSONAL_EXTERNAL_TOOL_DENIED" in tools["search_web"]["result"]
        assert not client.get(f"/api/runs/{run}/usage").json()["research_attempts"]


def test_temporary_quotes_do_not_become_preferences():
    class Extractor(MemoryExtractor):
        async def request(self, instruction, payload):
            text = payload["user_statement"]
            return {
                "candidates": [
                    {
                        "kind": "PREFERENCE",
                        "subject": "user",
                        "attribute": attribute,
                        "scope_key": "algorithms",
                        "content": quote,
                        "source_quote": quote,
                    }
                    for attribute, quote in zip(
                        ("schedule", "example language"), text.split(" | "), strict=True
                    )
                ]
            }

    text = "明天14:00参加活动 | 我长期偏好 Java 示例"
    extractor = Extractor(None, 1, personal_enabled=True)
    assert [row.content for row in asyncio.run(extractor.extract(text))] == ["我长期偏好 Java 示例"]


def test_iso_date_only_removed_from_recall_preflight():
    from minideerflow.memory.models import suppressed_statement
    from minideerflow.memory.service import _personal_recall_query

    dated = "My algorithm preference for 2030-04-05"
    assert not suppressed_statement(_personal_recall_query(dated))
    assert not suppressed_statement(_personal_recall_query("整理2030-04-05的安排"))
    assert suppressed_statement(_personal_recall_query(dated + " 415-555-0142"))
    assert suppressed_statement(_personal_recall_query("invalid 2030-13-50"))


def test_typed_preference_stays_within_scope_and_ranks_active_values():
    from minideerflow.memory.recall_policy import select_typed_preference

    shared = {
        "kind": "PREFERENCE",
        "status": "ACTIVE",
        "content": "汇总活动信息和行动项时，我喜欢用表格",
        "updated_at": "2030-04-01",
    }
    matching = shared | {
        "id": "schedule",
        "scope_key": "activity and action item summaries",
        "attribute": "summary format",
    }
    pinned = shared | {
        "id": "pinned",
        "scope_key": "global",
        "attribute": "format",
        "updated_at": "2030-04-02",
    }
    coding = shared | {"id": "coding", "scope_key": "coding format", "attribute": "format"}
    stale = matching | {"id": "stale", "status": "SUPERSEDED", "updated_at": "2030-04-03"}
    lesson = matching | {"id": "lesson", "kind": "LESSON"}
    query = "整理我的日程和行程，按常用格式"
    assert (
        select_typed_preference(query, [matching, pinned, stale, coding, lesson], {"pinned"})
        == matching
    )
    assert select_typed_preference("Describe a sunrise", [matching], set()) is None
    extracted = matching | {"scope_key": "activity information and action items"}
    assert select_typed_preference(query, [extracted], set()) == extracted
    assert select_typed_preference("整理代码输出格式", [extracted], set()) is None
    assert select_typed_preference(query, [coding], set()) is None
