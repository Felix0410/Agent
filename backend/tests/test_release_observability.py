"""仅用合成内容检查生命周期诊断与实时事件边界。"""

import json
import logging
from uuid import uuid4

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from test_hitl import call, create_run
from test_lead import ScriptedModel

from minideerflow.core.logging import log_event
from minideerflow.main import create_app

PRIVATE = "p12-private-body X-Test-Bearer /opt/local/p12-private ?secret=p12-sentinel"


def test_lifecycle_logs_are_authoritative_and_never_copy_private_content(monkeypatch, caplog):
    factory = lambda _: ScriptedModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    call(
                        "write_text",
                        "write",
                        {
                            "filename": "synthetic.txt",
                            "content": PRIVATE,
                        },
                    )
                ],
            ),
            AIMessage(content=PRIVATE),
        ]
    )
    monkeypatch.setattr("minideerflow.runtime.runner.build_chat_model", factory)
    with caplog.at_level(logging.INFO, logger="minideerflow"), TestClient(create_app()) as client:
        app = client.app
        thread, run = create_run(client, app, PRIVATE)
        dto = client.get(f"/api/runs/{run}").json()
        assert dto["answer"] == PRIVATE
        assert dto["tool_calls"][0]["args"]["content"] == PRIVATE
    assert all(value not in caplog.text for value in PRIVATE.split())
    rows = [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.name == "minideerflow" and record.getMessage().startswith("{")
    ]
    (ended,) = [entry for entry in rows if entry.get("event") == "run_finished"]
    assert (ended["run_id"], ended["thread_id"], ended["status"]) == (run, thread, "SUCCEEDED")
    assert ended["tool_count"] == 1 and ended["elapsed_ms"] >= 0


def test_structured_event_drops_raw_category_and_invalid_identifier(caplog):
    task = str(uuid4())
    log_event(
        "tool_boundary",
        level=logging.WARNING,
        task_id=task,
        thread_id=PRIVATE,
        status="FAILED",
        error_code=PRIVATE,
    )
    row = json.loads(caplog.records[-1].getMessage())
    assert row["task_id"] == task and row["status"] == "FAILED"
    assert "thread_id" not in row and "error_code" not in row


def test_run_failure_logs_stable_code_without_exception_body(monkeypatch, caplog):
    class BrokenModel(ScriptedModel):
        def _generate(self, *args, **kwargs):
            raise RuntimeError(PRIVATE)

    monkeypatch.setattr(
        "minideerflow.runtime.runner.build_chat_model",
        lambda _: BrokenModel(responses=[]),
    )
    with TestClient(create_app()) as client:
        _, run = create_run(client, client.app, PRIVATE)
        result = client.get(f"/api/runs/{run}").json()
    assert result["error_code"] == "AGENT_EXECUTION_FAILED"
    assert all(value not in caplog.text for value in PRIVATE.split())
    failures = [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.getMessage().startswith("{") and '"status":"FAILED"' in record.getMessage()
    ]
    assert failures[-1]["run_id"] == run and failures[-1]["error_code"] == result["error_code"]
