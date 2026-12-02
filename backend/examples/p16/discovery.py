"""同一次真实响应的配对重放，完整路径调用生产校验及持久化。"""

from p16.common import NOW, ZONE, error_code, get, isolated, settings, write
from p16.scoring import match
from retrieval_eval import new_thread

from minideerflow.core.model import build_chat_model
from minideerflow.memory.models import normalized
from minideerflow.personal.models import PersonalError, parse_time
from minideerflow.planner.discovery import extract, prefilter
from minideerflow.planner.models import Extraction
from minideerflow.runtime.models import RunStatus


def parse(content):
    # 原始 schema 基线只去掉生产解析器允许的代码围栏。
    if not isinstance(content, str) or len(content) > 12000:
        raise ValueError("INVALID_EXTRACTION")
    content = content.strip()
    if content.startswith("```json") and content.endswith("```"):
        content = content[7:-3].strip()
    return Extraction.model_validate_json(content)


def compatible(gold, candidate):
    if normalized(candidate["title"]) not in {normalized(name) for name in gold["titles"]}:
        return False
    if candidate["kind"] != gold["kind"]:
        return False
    stamp = candidate.get("due_at") or candidate.get("start_at")
    return (
        (parse_time(stamp, ZONE) if stamp else None) == gold.get("stamp")
        and not candidate.get("end_at")
        and candidate["description"] in candidate["source_quote"]
        and gold["span"] in candidate["source_quote"]
    )


def production_candidate(row):
    return row | {
        "due_at": row["proposed_due"],
        "start_at": row["proposed_start"],
        "end_at": row["proposed_end"],
    }


def evaluate(item, env, root):
    config = settings(env, root, "discovery")
    message = item["message"]
    qualifies = prefilter(message)
    observed = {
        "prefilter": qualifies,
        "actual_capture_calls": 0,
        "usage": None,
        "gold": item["gold"],
        "scores": {},
        "capture_error": None,
    }
    captured, persisted = [], []

    class Capture:
        async def ainvoke(self, messages):
            model = build_chat_model(config)
            observed["actual_capture_calls"] += 1
            response = await model.ainvoke(messages)
            observed["raw_response"] = response.content
            observed["usage"] = response.usage_metadata
            return response

    with isolated(config) as client:
        thread = new_thread(client, item["id"])
        worker = client.app.state.planner.discovery_worker
        client.portal.call(worker.shutdown)
        for title in item.get("registered", []):
            write(client, "/api/planner/work-items", {"title": title})
        before = get(client, "/api/planner/work-items")["items"]

        async def capture_and_replay():
            validated = await extract(Capture, config.discovery_timeout_seconds, message, NOW, ZONE)
            captured.extend(
                candidate.model_dump() for candidate in parse(observed["raw_response"]).candidates
            )
            if not qualifies:
                return
            repository = client.app.state.repository
            run = await repository.create_run(thread, message)
            await repository.transition_run(run.id, RunStatus.CREATED, RunStatus.RUNNING)
            await repository.complete_run(
                run.id, status=RunStatus.SUCCEEDED, answer="合成回放种子。"
            )
            observed["run_id"] = run.id
            async with client.app.state.database.transaction() as conn:
                rows = await conn.execute_fetchall("SELECT * FROM runs WHERE id=?", (run.id,))
                outcome, code = await worker._save(conn, dict(rows[0]), validated, NOW)
                observed["worker_save"] = {"status": outcome, "code": code}

        try:
            client.portal.call(capture_and_replay)
        except Exception as exc:  # noqa: BLE001 - 保留服务错误回执。
            observed["capture_error"] = error_code(exc)
        persisted = get(client, "/api/planner/suggestions")["items"]
        observed["formal_records_unchanged"] = (
            before == get(client, "/api/planner/work-items")["items"]
        )

    predictions = {
        "A": captured,
        "B": captured if qualifies else [],
        "C": [production_candidate(row) for row in persisted],
    }
    observed["predictions"] = predictions
    for arm, candidates in predictions.items():

        def eligible(gold, candidate):
            try:
                return message[candidate["source_start"] : candidate["source_end"]] == candidate[
                    "source_quote"
                ] and compatible(gold, candidate)
            except (KeyError, TypeError, ValueError, PersonalError):
                return False

        observed["scores"][arm] = match(item["gold"], candidates, eligible)
    scores = observed["scores"]["C"]
    observed["status"] = (
        "TIMEOUT"
        if observed["capture_error"] == "TimeoutError"
        else "ERROR"
        if observed["capture_error"]
        else "PASS"
        if observed["formal_records_unchanged"] and not (scores["fp"] or scores["fn"])
        else "FAIL"
    )
    return observed


def integration(item, env, root):
    """真实用户 Run 经持久 Worker 队列处理，撤权和自动触发不产生候选。"""
    from datetime import UTC, datetime, timedelta

    from p16 import scheduler
    from p16.common import poll, receipt, run_turn

    from minideerflow.always_on.models import utc

    config = settings(env, root, "discovery")
    clock = [datetime.now(UTC)]
    calls = []
    mode = item["mode"]
    observed = {"mode": mode, "message": item["message"]}

    class Actual:
        async def ainvoke(self, messages):
            calls.append(1)
            return await build_chat_model(config).ainvoke(messages)

    def lookup(client, identifier):
        rows = get(client, "/api/planner/discovery/jobs")["items"]
        return next((r for r in rows if r["run_id"] == identifier), None)

    def finished(client, identifier):
        def read():
            row = lookup(client, identifier)
            return row if row and row["status"] in {"DONE", "SKIPPED", "FAILED"} else None

        return poll(read, config.discovery_timeout_seconds + 7)

    with isolated(config, lambda: clock[0]) as client:
        thread = new_thread(client, item["id"])
        worker = client.app.state.planner.discovery_worker
        worker.factory = Actual
        if mode != "optout":
            write(
                client,
                "/api/planner/discovery/preference",
                {"enabled": True, "expected_revision": 0},
                method="PATCH",
            )
        if mode == "revoked":
            write(
                client,
                "/api/planner/discovery/preference",
                {"enabled": False, "expected_revision": 1},
                method="PATCH",
            )
        if mode == "registered":
            write(client, "/api/planner/work-items", {"title": item["title"]})
        if mode == "restart":
            client.portal.call(worker.shutdown)
        if mode == "automatic":
            write(
                client,
                scheduler.EVENTS,
                {
                    "title": item["title"],
                    "trigger": {"type": "ONCE", "at": utc(clock[0] + timedelta(seconds=3))},
                    "action": {
                        "type": "AGENT_RUN",
                        "target_thread_id": thread,
                        "instruction": item["message"],
                    },
                },
            )
            clock[0] += timedelta(seconds=4)
            client.portal.call(client.app.state.always_on.scheduler.tick)
            scheduler.drain(client)
            run = get(client, f"/api/threads/{thread}/runs")[0]
        else:
            run = run_turn(client, thread, item["message"], config.run_timeout_seconds)
        identifier = run["id"]
        observed["run"] = receipt(client, run)
        if mode in {"enabled", "registered"} and run["status"] == "SUCCEEDED":
            observed["job"] = finished(client, identifier)
        elif mode == "restart":
            observed["before_restart"] = lookup(client, identifier)
        else:
            observed["job"] = lookup(client, identifier)
        observed["suggestions"] = get(client, "/api/planner/suggestions")["items"]
        observed["formal"] = get(client, "/api/planner/work-items")["items"]

    if mode == "restart":
        with isolated(config, lambda: clock[0]) as client:
            client.app.state.planner.discovery_worker.factory = Actual
            observed["job"] = finished(client, identifier)
            observed["suggestions"] = get(client, "/api/planner/suggestions")["items"]

    expected_job = mode in {"enabled", "registered", "restart"}
    expected_suggestions = mode in {"enabled", "restart"}
    assertions = {
        "successful_run": observed["run"]["status"] == "SUCCEEDED",
        "expected_job": ((observed.get("job") or {}).get("status") == "DONE")
        if expected_job
        else observed.get("job") is None,
        "suggestions": len(observed["suggestions"]) == int(expected_suggestions),
        "no_unconfirmed_formal_records": len(observed["formal"]) == int(mode == "registered"),
        "pending_recovered": mode != "restart"
        or (observed.get("before_restart") or {}).get("status") == "PENDING",
    }
    return observed | {
        "assertions": assertions,
        "status": "PASS" if all(assertions.values()) else "FAIL",
        "discovery_worker_calls": len(calls),
    }
