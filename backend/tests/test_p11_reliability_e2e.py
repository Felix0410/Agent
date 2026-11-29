"""合成验收使用实际 Agent、SQLite Saver、Chroma 与 Workspace。"""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from test_failure_lessons import approve, enable_lessons, entries, make_draft, recall
from test_hitl import (
    ApprovalModel,
    artifacts,
    call,
    create_run,
    current_approval,
    decide,
    run_details,
)
from test_hitl_recovery import CHOICES
from test_knowledge_bases import attach, base, join
from test_knowledge_tools import index_document
from test_native_summarization import assert_tool_pairs
from test_runs_api import drain

from minideerflow.main import create_app
from minideerflow.runtime.checkpoints import thread_config


class KnowledgeReportModel(ApprovalModel):
    """根据真实 RAG 回执制作报告，恢复段沿用同一图历史。"""

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        assert_tool_pairs(messages)
        last = messages[-1]
        if isinstance(last, ToolMessage) and last.name == "write_text":
            previous = next(m for m in reversed(messages) if m.type == "ai" and m.tool_calls)
            result = AIMessage(content=previous.tool_calls[0]["args"]["content"])
        elif isinstance(last, ToolMessage) and last.name == "search_knowledge":
            payload = json.loads(last.content)
            (hit,) = payload["hits"]
            assert hit["filename"] == "compass.md"
            assert "cabinet 17" in last.content
            result = AIMessage(
                content="",
                tool_calls=[
                    call(
                        "write_text",
                        "materialize",
                        {
                            "filename": "compass-report.md",
                            "content": f"The violet compass is in cabinet 17. [K:{hit['id']}]",
                        },
                    )
                ],
            )
        else:
            result = AIMessage(
                content="",
                tool_calls=[
                    call("search_knowledge", "retrieve", {"query": "violet compass", "top_k": 1})
                ],
            )
        return ChatResult(generations=[ChatGeneration(message=result)])


def test_library_evidence_to_artifact_resume_after_restart(monkeypatch, fake_embeddings):
    monkeypatch.setenv("HITL_ENABLED", "true")
    monkeypatch.setattr(
        "minideerflow.runtime.runner.build_chat_model", lambda _: KnowledgeReportModel(responses=[])
    )
    app = create_app()
    with TestClient(app) as client:
        source = client.post("/api/threads", json={}).json()["id"]
        reader = client.post("/api/threads", json={}).json()["id"]
        document = index_document(
            client, source, b"The violet compass is in cabinet 17.", "compass.md"
        )
        library = base(client, "Equipment")
        join(client, library, document, source).raise_for_status()
        attach(client, reader, library).raise_for_status()
        _, run = create_run(client, app, "Use the knowledge base and write a cited report.", reader)
        pending = run_details(client, run)
        assert pending["execution_phase"] == "WAITING_APPROVAL", pending
        assert not artifacts(client, reader)
        assert client.get(f"/api/runs/{run}/events").status_code == 204
        approval = current_approval(client, run)
        evidence_path = f"/api/runs/{run}/knowledge/evidence"
        pending_refs = client.get(evidence_path).json()["evidence"]
        assert len(pending_refs) == 1 and pending_refs[0]["source_thread_id"] == source
        assert pending["tool_calls"][0]["tool_call_id"] == "retrieve"
    with TestClient(app) as client:
        assert current_approval(client, run)["id"] == approval["id"]
        decide(client, run, approval, [{"type": "approve"}]).raise_for_status()
        drain(client, app)
        result = run_details(client, run)
        assert result["status"] == "SUCCEEDED", result
        assert [t["tool_call_id"] for t in result["tool_calls"]] == ["retrieve", "materialize"]
        assert result["tool_calls"][0] == pending["tool_calls"][0]
        (artifact,) = artifacts(client, reader)
        res = client.get(f"/api/artifacts/{artifact['artifact_id']}?thread_id={reader}")
        assert res.text == result["answer"]
        assert res.text == f"The violet compass is in cabinet 17. [K:{pending_refs[0]['id']}]"
        evidence = client.get(evidence_path).json()
        assert evidence["invalid_reference_count"] == 0
        assert (
            evidence["evidence"][0]["cited"]
            and evidence["evidence"][0]["id"] == pending_refs[0]["id"]
        )
        saved = client.portal.call(app.state.checkpointer.aget, thread_config(reader))
        messages = saved["channel_values"]["messages"]
        assert_tool_pairs(messages)
        assert sum(m.type == "human" for m in messages) == 1
        usage = client.get(f"/api/runs/{run}/usage").json()
        assert usage["model_calls"] == 3 and usage["tool_calls"] == 2
        assert decide(client, run, approval, [{"type": "approve"}]).json()["queued"] is False
        with client.stream("GET", f"/api/runs/{run}/events") as stream:
            names = [line for line in stream.iter_lines() if line.startswith("event:")]
        assert names.count("event: run_resumed") == 1 and names.count("event: run_end") == 1
        assert "event: run_start" not in names and names.count("event: tool_end") == 1


def test_run_failure_feedback_recall_and_real_tool_check(monkeypatch, fake_embeddings):
    enable_lessons(monkeypatch)
    app = create_app()
    with TestClient(app) as client:
        failed, draft = make_draft(client, app)
        assert failed["error_code"] == "LOOP_DETECTED"
        assert [t["ok"] for t in failed["tool_calls"]] == [False] * 4
        assert not entries(client)
        assert [
            j["kind"] for j in client.get("/api/memory/jobs").json() if j["run_id"] == failed["id"]
        ] == ["FAILURE_LESSON"]
        memory_id = approve(client, draft).raise_for_status().json()["memory_id"]
    with TestClient(app) as client:
        thread, later = create_run(client, app, "division check using approved lesson")
        assert thread != failed["thread_id"]
        (recalled,) = recall(client, later)["references"]
        assert recalled["id"] == memory_id and recalled["source_type"] == "LESSON"
        final = run_details(client, later)
        assert final["status"] == "SUCCEEDED" and final["tool_calls"][0]["result"] == "0"


def test_cancel_after_artifact_commit_keeps_unknown_and_never_replays(monkeypatch):
    monkeypatch.setenv("HITL_ENABLED", "true")
    monkeypatch.setattr(
        "minideerflow.runtime.runner.build_chat_model", lambda _: ApprovalModel(responses=[])
    )
    app = create_app()
    entered = Event()
    with TestClient(app) as client:
        thread, run = create_run(client, app)
        approval = current_approval(client, run)
        actual_write = app.state.workspace.write_text

        async def withhold_receipt(*args, **kwargs):
            # 副作用已完成，但 ToolGuard 尚未收到合法回执，取消后结果必须是 UNKNOWN。
            await actual_write(*args, **kwargs)
            entered.set()
            await asyncio.Future()

        monkeypatch.setattr(app.state.workspace, "write_text", withhold_receipt)
        assert decide(client, run, approval, CHOICES).status_code == 202
        assert entered.wait(5)
        with ThreadPoolExecutor(max_workers=2) as executor:
            duplicate = executor.submit(decide, client, run, approval, CHOICES)
            cancellation = executor.submit(client.post, f"/api/runs/{run}/cancel")
            assert cancellation.result(4).status_code == 202
            assert duplicate.result(4).status_code in {202, 409}
        drain(client, app)
        result = run_details(client, run)
        assert result["status"] == "FAILED" and result["error_code"] == "OUTCOME_UNKNOWN"
        assert [
            t["tool_call_id"] for t in result["tool_calls"] if t["ok"] and t["name"] == "write_text"
        ] == []
        assert [item["display_name"] for item in artifacts(client, thread)] == ["draft.txt"]
    with TestClient(app) as client:
        assert decide(client, run, approval, CHOICES).status_code == 409
        assert len(artifacts(client, thread)) == 1
        assert (
            client.post(f"/api/threads/{thread}/runs", json={"message": "Replay"}).status_code
            == 409
        )


class RepeatingWriteModel(ApprovalModel):
    """跨段重复同一写提议；用实际拒绝回执计数，不执行写入。"""

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        from minideerflow.agents.loop_detection import WARNING

        if all(message.type != "system" for message in messages):
            summary = AIMessage(content="The reviewer declined repeated attempts to create a file.")
            return ChatResult(generations=[ChatGeneration(message=summary)])
        assert_tool_pairs(messages)
        last = next(
            (message for message in reversed(messages) if isinstance(message, ToolMessage)), None
        )
        rejected = int(last.tool_call_id.split("-")[1]) + 1 if last else 0
        assert (WARNING in messages[0].text) == (rejected == 3)
        response = AIMessage(
            content="",
            tool_calls=[
                call(
                    "write_text",
                    f"repeat-{rejected}",
                    {"filename": "never.txt", "content": "repeat"},
                )
            ],
        )
        return ChatResult(generations=[ChatGeneration(message=response)])


def test_repeat_detector_survives_four_native_approval_segments(monkeypatch):
    monkeypatch.setenv("HITL_ENABLED", "true")
    monkeypatch.setenv("SUMMARIZATION_TRIGGER_MESSAGES", "9")
    monkeypatch.setenv("SUMMARIZATION_KEEP_MESSAGES", "4")
    monkeypatch.setattr(
        "minideerflow.runtime.runner.build_chat_model", lambda _: RepeatingWriteModel(responses=[])
    )
    app = create_app()
    with TestClient(app) as client:
        thread, run_id = create_run(client, app)
        for step in range(1, 5):
            approval = current_approval(client, run_id)
            assert approval["revision"] == step and approval["state"] == "PENDING"
            decide(client, run_id, approval, [{"type": "reject"}]).raise_for_status()
            drain(client, app)
        final = run_details(client, run_id)
        assert final["error_code"] == "LOOP_DETECTED" and final["status"] == "FAILED", final
        assert [t["execution_state"] for t in final["tool_calls"]] == ["REJECTED"] * 4
        assert final["partial_answer"] and not artifacts(client, thread)
        usage = client.get(f"/api/runs/{run_id}/usage").json()
        assert usage["tool_calls"] == 0 and usage["model_calls"] == 6
        assert usage["summary_calls"] == usage["compaction_count"] == 1


def test_child_detector_retains_confirmed_findings_at_native_recursion_boundary():
    from langchain_core.messages import AIMessage
    from test_lead import ScriptedModel
    from test_loop_detection import batch

    from minideerflow.agents.context import ChildContext
    from minideerflow.agents.subagents.config import SPECS
    from minideerflow.agents.subagents.executor import execute_child
    from minideerflow.config import Settings
    from minideerflow.tools.calculator import calculate

    async def scenario():
        context = ChildContext("test-thread", "parent-run", None)
        spec = SPECS["general"]
        model = ScriptedModel(responses=[batch(n, ["7+10"]) for n in range(5)])
        loop = await execute_child(
            spec, "calculate", context, lambda: model, [calculate], "child-1", settings=Settings()
        )
        assert loop.error_code == "LOOP_DETECTED" and loop.status == "FAILED"
        assert "calculate: 17" in loop.summary
        next_model = ScriptedModel(responses=[batch(0, ["7+10"]), AIMessage(content="17")])
        sibling = await execute_child(
            spec,
            "calculate",
            context,
            lambda: next_model,
            [calculate],
            "child-2",
            settings=Settings(),
        )
        assert sibling.status == "COMPLETED" and sibling.summary == "17"

    asyncio.run(scenario())


def test_queue_full_keeps_same_review_pending(monkeypatch):
    monkeypatch.setenv("HITL_ENABLED", "true")
    monkeypatch.setenv("RUN_MAX_CONCURRENCY", "1")
    monkeypatch.setenv("RUN_QUEUE_SIZE", "1")
    monkeypatch.setattr(
        "minideerflow.runtime.runner.build_chat_model", lambda _: ApprovalModel(responses=[])
    )
    app = create_app()
    with TestClient(app) as client:
        thread, run_id = create_run(client, app)
        pending = current_approval(client, run_id)
        service = app.state.runner
        entered = Event()
        original = service._execute_run
        released = asyncio.Event()

        async def hold_ordinary(run):
            if run.input_message == "ordinary":
                entered.set()
                await released.wait()
            await original(run)

        monkeypatch.setattr(service, "_execute_run", hold_ordinary)
        for i in range(2):
            another = client.post("/api/threads", json={}).json()["id"]
            client.post(
                f"/api/threads/{another}/runs", json={"message": "ordinary"}
            ).raise_for_status()
            if i == 0:
                assert entered.wait(3)
        refused = decide(client, run_id, pending, CHOICES)
        assert refused.status_code == 429
        assert current_approval(client, run_id)["state"] == "PENDING"
        assert not artifacts(client, thread)
        client.portal.call(released.set)
        drain(client, app)
        assert decide(client, run_id, pending, CHOICES).json()["queued"]
        drain(client, app)
        assert len(artifacts(client, thread)) == 1


class SearchSequenceModel(ApprovalModel):
    """同一证据集合上的不同查询代表新尝试；仅相同参数构成重复批次。"""

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        assert_tool_pairs(messages)
        goal = next(message.text for message in messages if message.type == "human")
        receipts = [message for message in messages if isinstance(message, ToolMessage)]
        index = len(receipts)
        if index >= 6:
            response = AIMessage(content="lookups completed")
        else:
            query = "compass" if goal == "repeat" else f"compass search variation {index}"
            response = AIMessage(
                content="",
                tool_calls=[
                    call("search_knowledge", f"lookup-{index}", {"query": query, "top_k": 1})
                ],
            )
        return ChatResult(generations=[ChatGeneration(message=response)])


def test_repeated_search_stops_but_six_different_queries_run(monkeypatch, fake_embeddings):
    monkeypatch.setattr(
        "minideerflow.runtime.runner.build_chat_model", lambda _: SearchSequenceModel(responses=[])
    )
    app = create_app()
    with TestClient(app) as client:
        source = client.post("/api/threads", json={}).json()["id"]
        document = index_document(
            client, source, b"A purple compass sits in cabinet 17.", "compass.txt"
        )
        library = base(client, "Equipment")
        join(client, library, document, source).raise_for_status()
        for goal, expected_calls in (("repeat", 4), ("vary", 6)):
            thread = client.post("/api/threads", json={}).json()["id"]
            attach(client, thread, library).raise_for_status()
            _, run_id = create_run(client, app, goal, thread)
            final = run_details(client, run_id)
            assert final["error_code"] == ("LOOP_DETECTED" if goal == "repeat" else None)
            assert final["status"] == ("FAILED" if goal == "repeat" else "SUCCEEDED")
            assert len(final["tool_calls"]) == expected_calls
            assert all(trace["ok"] for trace in final["tool_calls"])
            assert client.get(f"/api/runs/{run_id}/knowledge/evidence").json()["evidence"]
