import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage
from langgraph.constants import TAG_NOSTREAM

from minideerflow.knowledge.assessment import assess
from minideerflow.knowledge.models import KnowledgeError


def test_empty_assessment_does_not_invoke_and_rejects_model_invented_id():
    async def check():
        class Bad:
            async def ainvoke(self, messages, config):
                assert TAG_NOSTREAM in config["tags"]
                return AIMessage(
                    content='{"verdict":"SUFFICIENT","supported_ids":["invented"],"missing_points":[],"suggested_queries":[]}'
                )

        context = SimpleNamespace(budget_tracker=None)
        assert (await assess(None, context, "where?", [])).verdict == "INSUFFICIENT"
        sources = [
            SimpleNamespace(
                id=str(uuid4()), filename="a.txt", chunk=SimpleNamespace(source_text="A fact.")
            )
        ]
        with pytest.raises(KnowledgeError) as fault:
            await assess(Bad, context, "where?", sources)
        assert fault.value.code == "ASSESSMENT_UNAVAILABLE"

    asyncio.run(check())


def test_cancel_does_not_turn_into_unavailable():
    async def check():
        started = asyncio.Event()

        class Hanging:
            async def ainvoke(self, messages, config):
                started.set()
                await asyncio.Future()

        sources = [
            SimpleNamespace(
                id=str(uuid4()), filename="a.txt", chunk=SimpleNamespace(source_text="A fact.")
            )
        ]
        task = asyncio.create_task(
            assess(Hanging, SimpleNamespace(budget_tracker=None), "where?", sources)
        )
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(check())
