"""已有记忆 worker 中的失败教训、审核、撤回及跨 Thread 复用。"""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from test_hitl import call, create_run, run_details
from test_lead import ScriptedModel
from test_memory_api import wait_job
from test_memory_feedback import feedback

from minideerflow.main import create_app

COMMENT = "The division denominator was zero. Check the denominator before computing the quotient."


class LessonModel(ScriptedModel):
    """从真实工具回执决定流程，并核对只有批准后的教训实际进入模型请求。"""

    mode: str = "normal"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        system = messages[0].text
        last = messages[-1]
        if system.startswith("Extract durable"):
            reply = AIMessage(content='{"candidates":[]}')
        elif system.startswith("Extract one failure lesson"):
            payload = json.loads(last.content)
            assert set(payload) == {"task_type", "scope", "evidence", "tool_order", "user_feedback"}
            refs = [item["ref"] for item in payload["evidence"]]
            draft = {
                "task_type": payload["task_type"],
                "scope": payload["scope"],
                "observed_problem": "Candidate observation",
                "observed_evidence_refs": ["forged-result"] if self.mode == "fake_ref" else refs,
                "source_quote": "Fabricated feedback."
                if self.mode == "fake_quote"
                else payload["user_feedback"],
                "suggested_avoidance": "Check the denominator before division.",
                "verification": (
                    "Verify the divisor is nonzero using calculation."
                    if self.mode == "paraphrase"
                    else "Calculate whether the denominator equals zero."
                ),
                "uncertainty": "The proposed check needs verification on the next task.",
            }
            reply = AIMessage(content=json.dumps(draft))
        elif system.startswith("Decide whether two durable declarations"):
            payload = json.loads(last.content)
            reply = AIMessage(
                content=json.dumps(
                    {
                        "action": "MERGE",
                        "target_id": payload["existing"]["id"],
                        "expected_revision": payload["existing"]["revision"],
                        "reason": "Equivalent division denominator check",
                    }
                )
            )
        elif isinstance(last, ToolMessage):
            if last.tool_call_id.startswith("loop-"):
                response_count = sum(
                    isinstance(m, ToolMessage) and m.tool_call_id.startswith("loop-")
                    for m in messages
                )
                reply = AIMessage(
                    content="",
                    tool_calls=[call("calculate", f"loop-{response_count}", {"expression": "5/0"})],
                )
            else:
                reply = AIMessage(content=f"Verified denominator: {last.text}")
        elif last.text == "exercise repeated division":
            reply = AIMessage(
                content="", tool_calls=[call("calculate", "loop-0", {"expression": "5/0"})]
            )
        elif last.text == "division check using approved lesson":
            assert '"kind": "LESSON"' in system and "human-reviewed failure lesson" in system
            assert "Check the denominator" in system
            reply = AIMessage(
                content="", tool_calls=[call("calculate", "verify", {"expression": "7-7"})]
            )
        else:
            reply = AIMessage(
                content="no lesson" if '"kind": "LESSON"' not in system else "lesson present"
            )
        return ChatResult(generations=[ChatGeneration(message=reply)])


def enable_lessons(monkeypatch, mode="normal"):
    monkeypatch.setenv("MEMORY_ENABLED", "true")
    monkeypatch.setenv("EXPERIENCE_LEARNING_ENABLED", "true")
    monkeypatch.setenv("EMBEDDING_BASE_URL", "http://127.0.0.1:9998/v1")
    monkeypatch.setattr(
        "minideerflow.runtime.runner.build_chat_model",
        lambda _: LessonModel(responses=[], mode=mode),
    )


def negative(client, run, comment=COMMENT):
    return feedback(client, run, rating="NEGATIVE", confirmed=False, comment=comment)


def entries(client):
    return client.get("/api/memory/entries?kind=LESSON").json()


def drafts(client):
    return client.get("/api/memory/failure-lessons").json()


def approve(client, candidate):
    return client.post(f"/api/memory/failure-lessons/{candidate['id']}/approve")


def recall(client, run_id):
    return client.get(f"/api/runs/{run_id}/memory").json()


def make_draft(client, app, msg="exercise repeated division", comment=COMMENT):
    _, run_id = create_run(client, app, msg)
    run = run_details(client, run_id)
    assert negative(client, run, comment).status_code == 200
    assert wait_job(client, run_id, "FAILURE_LESSON")["status"] == "DONE"
    return run, next(row for row in drafts(client) if row["run_id"] == run_id)


def test_failed_lesson_review_cross_thread_recall_and_withdraw(monkeypatch, fake_embeddings):
    enable_lessons(monkeypatch)
    app = create_app()
    with TestClient(app) as client:
        failed, candidate = make_draft(client, app)
        assert failed["status"] == "FAILED" and failed["error_code"] == "LOOP_DETECTED"
        assert len(failed["tool_calls"]) == 4 and all(not t["ok"] for t in failed["tool_calls"])
        assert candidate["draft"]["source_quote"] == COMMENT
        assert "CALC_DIV_ZERO" in candidate["draft"]["observed_problem"]
        assert "5/0" not in json.dumps(candidate["draft"])
        assert entries(client) == []
        assert negative(client, failed).json()["revision"] == 1
        with ThreadPoolExecutor(max_workers=2) as executor:
            replies = list(executor.map(lambda _: approve(client, candidate), range(2)))
        assert sorted(reply.status_code for reply in replies) == [200, 409]
        (memory,) = entries(client)
        assert memory["index_status"] == "READY"
        assert client.get("/api/memory/skill-candidates").json() == []
    with TestClient(app) as client:
        _, unrelated = create_run(client, app, "describe a sunrise")
        assert not recall(client, unrelated)["references"]
        new_thread, later = create_run(client, app, "division check using approved lesson")
        assert new_thread != failed["thread_id"]
        assert recall(client, later)["references"] == [
            {"id": memory["id"], "revision": 1, "source_type": "LESSON", "current": True}
        ]
        final = run_details(client, later)
        assert final["status"] == "SUCCEEDED"
        assert final["tool_calls"][0]["result"] == "0"
        assert client.delete(f"/api/runs/{failed['id']}/feedback").status_code == 204
        assert entries(client) == []
        assert client.get(f"/api/runs/{failed['id']}/feedback").json() is None
        assert not recall(client, later)["references"][0]["current"]
        assert drafts(client)[0]["draft"] is None and approve(client, candidate).status_code == 409
        assert negative(client, failed).json()["revision"] == 3


@pytest.mark.parametrize("mode", ["fake_ref", "fake_quote"])
def test_fabricated_evidence_or_quote_is_rejected(monkeypatch, mode):
    enable_lessons(monkeypatch, mode)
    app = create_app()
    with TestClient(app) as client:
        _, run_id = create_run(client, app, "exercise repeated division")
        run = run_details(client, run_id)
        assert (
            negative(client, run, "The denominator included password details.").status_code == 422
        )
        assert negative(client, run).status_code == 200
        assert wait_job(client, run_id, "FAILURE_LESSON")["error_code"] == "INVALID_LESSON_SOURCE"
        assert drafts(client) == []


def test_semantic_same_domain_keeps_valid_source_and_delete_removes_lesson(
    monkeypatch, fake_embeddings
):
    enable_lessons(monkeypatch)
    app = create_app()
    with TestClient(app) as client:
        first, draft_one = make_draft(client, app)
        memory = approve(client, draft_one).json()["memory_id"]
        app.state.runner.model_factory = lambda _: LessonModel(responses=[], mode="paraphrase")
        _, draft_two = make_draft(client, app)
        assert approve(client, draft_two).json()["memory_id"] == memory
        assert len(entries(client)[0]["sources"]) == 2
        assert client.delete(f"/api/runs/{first['id']}/feedback").status_code == 204
        assert len(entries(client)) == 1
        assert client.delete(f"/api/memory/entries/{memory}").status_code == 204
        assert not entries(client) and all(item["draft"] is None for item in drafts(client))


@pytest.mark.parametrize("status", ["FAILED", "CANCELLED"])
def test_no_trace_keeps_only_run_facts_and_cancellation_needs_correction(monkeypatch, status):
    from minideerflow.runtime.models import RunStatus

    enable_lessons(monkeypatch)
    app = create_app()
    with TestClient(app) as client:

        async def make_terminal():
            # 控制终态以隔离无 trace 分支，不将此记录用作真实模型结果。
            repository = app.state.runner.repository
            thread = await repository.create_thread()
            run = await repository.create_run(thread.id, "synthetic case")
            if status == "CANCELLED":
                await repository.request_cancel(run.id)
                return await repository.get_run(run.id)
            return await repository.complete_run(
                run.id, status=RunStatus.FAILED, error_code="AGENT_EXECUTION_FAILED"
            )

        run = client.portal.call(make_terminal).model_dump()
        if status == "CANCELLED":
            assert negative(client, run, "The user chose to cancel.").status_code == 200
            assert not client.get("/api/memory/jobs").json()
            assert (
                negative(
                    client, run, "Correction: check the supplied arithmetic input first."
                ).status_code
                == 200
            )
        else:
            assert (
                negative(client, run, "The input was not checked before answering.").status_code
                == 200
            )
        assert wait_job(client, run["id"], "FAILURE_LESSON")["status"] == "DONE"
        (candidate,) = drafts(client)
        observed = candidate["draft"]["observed_problem"]
        assert observed == (
            "Run status was FAILED (AGENT_EXECUTION_FAILED)."
            if status == "FAILED"
            else "The user reported a task issue."
        )
        assert "root cause" in candidate["draft"]["uncertainty"]
        assert not entries(client)
        assert (
            client.post(f"/api/memory/failure-lessons/{candidate['id']}/reject").status_code == 204
        )
        assert approve(client, candidate).status_code == 409
        assert client.delete(f"/api/memory/failure-lessons/{candidate['id']}").status_code == 204
        assert drafts(client)[0]["draft"] is None


def test_unknown_write_lesson_requires_reconciliation(monkeypatch):
    from minideerflow.runtime.models import RunStatus

    enable_lessons(monkeypatch)
    app = create_app()
    with TestClient(app) as client:

        async def unknown():
            repository = app.state.runner.repository
            thread = await repository.create_thread()
            run = await repository.create_run(thread.id, "synthetic unknown write")
            return await repository.complete_run(
                run.id, status=RunStatus.FAILED, error_code="OUTCOME_UNKNOWN"
            )

        run = client.portal.call(unknown).model_dump()
        assert (
            negative(
                client, run, "Verify the artifact before deciding whether another write is needed."
            ).status_code
            == 200
        )
        assert wait_job(client, run["id"], "FAILURE_LESSON")["status"] == "DONE"
        (candidate,) = drafts(client)
        assert "outcome was unknown" in candidate["draft"]["observed_problem"]
        assert "Do not retry" in candidate["draft"]["suggested_avoidance"]
        assert "explicit user confirmation" in candidate["draft"]["verification"]
        assert approve(client, candidate).status_code == 200
        assert "does not establish whether" in entries(client)[0]["content"]
