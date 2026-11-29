"""用实际 LangChain 模型节点和 SQLite Saver 核对重复批次边界。"""

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
from test_lead import ScriptedModel
from test_runs_api import drain

from minideerflow.agents.loop_detection import WARNING, batch_fingerprint
from minideerflow.main import create_app
from minideerflow.runtime.checkpoints import thread_config


def test_batch_fingerprint_preserves_meaning():
    search = {"name": "search_knowledge", "args": {"document_ids": ["a", "b"], "query": "甲"}}
    write = {"name": "write_text", "args": {"filename": "note.txt", "content": "乙"}}
    equivalent = {**search, "args": '{"query":"甲","document_ids":["b","a"]}', "id": "other"}
    assert batch_fingerprint([search, write]) == batch_fingerprint([write, equivalent])
    assert batch_fingerprint([search, write, write]) != batch_fingerprint([search, write])
    for args in (
        {**search["args"], "query": "乙"},
        {**search["args"], "document_ids": ["a", "c"]},
        {**search["args"], "keywords": ["新词"]},
    ):
        assert batch_fingerprint([search]) != batch_fingerprint([{**search, "args": args}])
    assert batch_fingerprint([write]) != batch_fingerprint(
        [{**write, "args": {**write["args"], "content": "甲"}}]
    )
    assert batch_fingerprint([{**search, "args": "not json"}]) != batch_fingerprint([search])


def batch(index, expressions):
    return AIMessage(
        content="",
        tool_calls=[
            {"id": f"{index}-{i}", "name": "calculate", "args": {"expression": x}}
            for i, x in enumerate(expressions)
        ],
        usage_metadata={"input_tokens": 2, "output_tokens": 3, "total_tokens": 5},
    )


def test_reordered_loop_stops_before_tools_and_keeps_checkpoint():
    models = []

    def factory(settings):
        model = ScriptedModel(
            responses=[batch(i, ["1+1", "2+2"] if i % 2 else ["2+2", "1+1"]) for i in range(5)]
        )
        models.append(model)
        return model

    app = create_app()
    with TestClient(app) as client:
        app.state.runner.model_factory = factory
        thread = client.post("/api/threads", json={}).json()["id"]
        run = execute(client, app, thread, "calculate")
        assert run["status"] == "FAILED" and run["error_code"] == "LOOP_DETECTED"
        assert run["answer"] is None and run["partial_answer"]
        assert [trace["result"] for trace in run["tool_calls"]].count("2") == 4
        assert [trace["result"] for trace in run["tool_calls"]].count("4") == 4
        seen = models[-1].seen
        assert [i for i, messages in enumerate(seen) if WARNING in messages[0].text] == [3]
        assert len([m for m in seen[3] if isinstance(m, ToolMessage)]) == 6
        saved = client.portal.call(app.state.runner.checkpointer.aget, thread_config(thread))
        assert all(WARNING not in m.text for m in saved["channel_values"]["messages"])
        usage = client.get(f"/api/runs/{run['id']}/usage").json()
        assert usage["model_calls"] == 5 and usage["tool_calls"] == 8
        assert usage["provider_input_tokens"] == 10 and usage["provider_output_tokens"] == 15
        with client.stream("GET", f"/api/runs/{run['id']}/events") as stream:
            lines = list(stream.iter_lines())
        assert lines.count("event: loop_warning") == 1
        assert lines.count("event: loop_stopped") == 1
        assert lines.count("event: tool_start") == 8


def execute(client, app, thread, message):
    accepted = client.post(f"/api/threads/{thread}/runs", json={"message": message})
    assert accepted.status_code == 202, accepted.json()
    drain(client, app)
    return client.get(f"/api/runs/{accepted.json()['run_id']}").json()


class DistinctModel(ScriptedModel):
    """摘要应返回文本，且不能消耗正常任务的脚本位置。"""

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        from langchain_core.outputs import ChatGeneration, ChatResult

        if not any(m.type == "system" for m in messages):
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="summary"))])
        return super()._generate(messages, stop, run_manager, **kwargs)


def test_valid_batches_and_fifteen_runs_in_one_thread():
    app = create_app()
    with TestClient(app) as client:
        thread = client.post("/api/threads", json={}).json()["id"]
        app.state.runner.model_factory = lambda settings: DistinctModel(
            responses=[batch(i, [f"{i}+1"]) for i in range(8)] + [AIMessage(content="done")]
        )
        valid = execute(client, app, thread, "eight different inputs")
        assert valid["status"] == "SUCCEEDED" and len(valid["tool_calls"]) == 8
        app.state.runner.model_factory = lambda settings: DistinctModel(
            responses=[batch(0, ["1+1"]), AIMessage(content="done")]
        )
        for i in range(15):
            result = execute(client, app, thread, f"follow up {i}")
            assert result["status"] == "SUCCEEDED"
            assert len(result["tool_calls"]) == 1 and result["tool_calls"][0]["result"] == "2"
        assert client.get(f"/api/runs/{result['id']}/usage").json()["recorded"]
