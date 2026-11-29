import asyncio
import json

import pytest
from langchain_core.messages import AIMessage

from minideerflow.memory.extractor import MemoryExtractor
from minideerflow.memory.models import MemoryError


def test_only_literal_safe_user_sources():
    async def scenario():
        user = "I prefer Java examples for algorithms."
        calls = []
        base = {
            "kind": "PREFERENCE",
            "subject": "user",
            "attribute": "example language",
            "scope_key": "algorithm",
            "content": "Java examples",
            "source_quote": user,
        }

        class Model:
            async def ainvoke(self, messages):
                calls.append(json.loads(messages[-1].content))
                return AIMessage(
                    content=json.dumps(
                        {
                            "candidates": [
                                base,
                                base | {"content": "Python"},
                                base | {"source_quote": "I prefer Python", "content": "Python"},
                                base | {"scope_key": "/Users/demo"},
                            ]
                        }
                    )
                )

        extractor = MemoryExtractor(Model, 1)
        assert [row.content for row in await extractor.extract(user)] == ["Java examples"]
        assert await extractor.extract("My API key is synthetic-not-a-credential") == []
        assert await extractor.extract("不要记住这个偏好") == []
        assert calls == [{"user_statement": user}]

    asyncio.run(scenario())


def test_malformed_json_is_failed():
    class Model:
        async def ainvoke(self, messages):
            return AIMessage(content="invalid")

    with pytest.raises(MemoryError) as error:
        asyncio.run(MemoryExtractor(Model, 1).extract("I prefer Java."))
    assert error.value.code == "INVALID_MEMORY_RESPONSE"


def test_now_prefer_is_a_literal_correction_even_without_leading_label():
    async def scenario():
        quoted = "For algorithm explanations, I now prefer Python."
        statement = "Correction: " + quoted

        class Model:
            async def ainvoke(self, messages):
                payload = json.loads(messages[-1].content)
                slot = payload["existing_slots"][0]
                return AIMessage(
                    content=json.dumps(
                        {
                            "candidates": [
                                {
                                    **slot,
                                    "kind": "CORRECTION",
                                    "content": "Python",
                                    "source_quote": quoted,
                                }
                            ]
                        }
                    )
                )

        slots = [
            {
                "subject": "user",
                "attribute": "example language",
                "scope_key": "algorithm explanations",
            }
        ]
        result = await MemoryExtractor(Model, 1).extract(statement, slots)
        assert [(r.kind, r.content, r.scope_key) for r in result] == [
            ("CORRECTION", "Python", "algorithm explanations"),
        ]

    asyncio.run(scenario())
