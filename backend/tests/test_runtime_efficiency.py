"""确定性回归：定位保存正文、未知外部尝试以及用量历史兼容。"""

import asyncio
import json
from types import SimpleNamespace

import pytest
from langgraph.constants import TAG_NOSTREAM
from test_research_repository import setup

from minideerflow.agents.summarization import summarization_middleware, summary_configuration
from minideerflow.config import Settings
from minideerflow.core.model import build_chat_model
from minideerflow.research.models import EvidenceRecord, ResearchError, SearchHit, SourceStatus
from minideerflow.research.service import ResearchService
from minideerflow.runtime.usage import UsageRepository
from minideerflow.tools.research_tools import _extract_preview


def test_summary_model_uses_same_endpoint():
    settings = Settings(
        model_name="test-main",
        summarization_model_name="test-summary",
        model_base_url="https://example.test/v1",
        model_api_key="test-only",
    )
    main = build_chat_model(settings)
    [middleware] = summarization_middleware(main, settings)
    config = summary_configuration(settings)
    # 锁版 LangChain 把 BaseChatModel 与通用 Runnable 分开保存。
    summary = middleware._summary_chat_model
    assert config["summary_mode"] == "separate_model"
    assert main.model_name == "test-main" and summary.model_name == "test-summary"
    assert summary.openai_api_base == main.openai_api_base
    assert summary.openai_api_key == main.openai_api_key
    assert TAG_NOSTREAM in summary.tags


def test_focus_matches_original_text_and_reports_misses():
    item = EvidenceRecord(
        id="evidence",
        title="Fixture",
        url="https://example.com/path",
        snippet="Preview",
        searched_at="now",
        source_status=SourceStatus.EXTRACTED,
        excerpt="",
    )
    raw = "介绍。" * 950 + "\nLineup: Alpha and BETA.\n" + "\x01" * 6000
    for focus in ("lineup", "Alpha beta", "不存在", None):
        result = _extract_preview(item, raw, True, focus)
        start, end = result["excerpt_start"], result["excerpt_end"]
        assert result["excerpt"] == raw[start:end]
        assert len(json.dumps(result, ensure_ascii=False).encode()) <= 6 * 1024
        assert result["cache_hit"] and result["truncated"]
        assert result["focus_matched"] == (focus in ("lineup", "Alpha beta"))
        if result["focus_matched"]:
            assert start > 1500 and "Lineup: Alpha and BETA" in result["excerpt"]
        else:
            assert start == 0


def test_cancelled_extraction_cannot_be_replayed_and_lock_is_released(tmp_path):
    async def scenario():
        db, _, repo, thread_id, run_id = await setup(tmp_path)
        try:
            started = asyncio.Event()

            class Provider:
                calls = 0

                async def extract(self, url):
                    self.calls += 1
                    started.set()
                    await asyncio.Event().wait()

            provider = Provider()
            service = ResearchService(repo, provider)
            context = SimpleNamespace(
                run_id=run_id,
                thread_id=thread_id,
                budget_tracker=None,
                research_service=service,
            )
            request = await repo.reserve(run_id, thread_id, "SEARCH", "fixture")
            [item] = await repo.add_search(
                run_id,
                thread_id,
                request,
                [
                    SearchHit(
                        url="https://example.com/fixture",
                        title="Fixture",
                        snippet="Preview",
                        searched_at="now",
                    )
                ],
            )
            # 1. 先确认 Provider 已开始，再加入竞争者并取消第一次执行。
            task = asyncio.create_task(service.fetch(context, item.id))
            await started.wait()
            other = asyncio.create_task(service.fetch(context, item.id))
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            # 2. 等待者和后续调用都只看到 UNKNOWN，不能重发已可能计费的请求。
            with pytest.raises(ResearchError, match="RESEARCH_REQUEST_UNKNOWN"):
                await other
            with pytest.raises(ResearchError, match="RESEARCH_REQUEST_UNKNOWN"):
                await service.fetch(context, item.id)
            assert not service._extract_locks and provider.calls == 1
        finally:
            await db.close()

    asyncio.run(scenario())


def test_summary_history_is_bounded_but_time_accumulates(tmp_path):
    async def scenario():
        db, _, _, _, run_id = await setup(tmp_path)
        try:
            usage = UsageRepository(db)
            await usage.start(run_id, {})
            assert (await usage.get(run_id)).summary_elapsed_ms is None
            # 模拟写入已有预算 JSON 的独立观察，初始化重入不能清空前一续段。
            for n in range(35):
                await usage.summary_observation(run_id, {"elapsed_ms": n + 1})
            await usage.start(run_id, {})
            result = await usage.get(run_id)
            assert result.summary_elapsed_ms == sum(range(1, 36))
            assert result.summary_diagnostic == {"elapsed_ms": 35}
            assert [row["elapsed_ms"] for row in result.summary_diagnostics] == list(range(4, 36))
            assert result.summary_diagnostics_truncated
        finally:
            await db.close()

    asyncio.run(scenario())
