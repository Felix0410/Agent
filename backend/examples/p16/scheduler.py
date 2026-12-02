"""用真实调度、SQLite 与 RunService 验证受控场景。"""

import asyncio
import json
import os
import subprocess
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from p16.common import NOW, dump, get, isolated, load, poll, receipt, settings, write
from retrieval_eval import new_thread

from minideerflow.always_on.models import utc
from minideerflow.always_on.triggers import check
from minideerflow.core.model import build_chat_model
from minideerflow.runtime.models import RunStatus

EVENTS = "/api/always-on/events"


def real_factory(counter):
    class Calls(BaseCallbackHandler):
        def on_chat_model_start(self, *args, **kwargs):
            counter.append(1)

    def factory(config):
        model = build_chat_model(config)
        model.callbacks = [Calls()]
        return model

    return factory


def controlled(counter, approval=False):
    class Model(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            counter.append(1)
            if approval and not any(isinstance(message, ToolMessage) for message in messages):
                message = AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "write_text",
                            "id": "synthetic-approval-write",
                            "args": {
                                "filename": "restart-note.txt",
                                "content": "isolated rehearsal",
                            },
                        }
                    ],
                )
                return ChatResult(generations=[ChatGeneration(message=message)])
            return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)

    return lambda _: Model(responses=[AIMessage(content="受控执行完成。")])


def status_file(config, job, value, now):
    path = config.always_on_status_root / f"{job}.json"
    if value == "MISSING":
        path.unlink(missing_ok=True)
        return
    data = {
        "job_id": job,
        "status": value if value != "STALE" else "SUCCEEDED",
        "updated_at": utc(now - timedelta(days=1) if value == "STALE" else now),
    }
    staging = path.with_suffix(".tmp")
    staging.write_text("invalid" if value == "INVALID" else json.dumps(data))
    staging.replace(path)


def snapshot(client, identifier, thread):
    path = EVENTS + "/" + identifier
    return {
        "task": get(client, path),
        "executions": get(client, path + "/executions"),
        "checks": get(client, path + "/checks"),
        "runs": get(client, f"/api/threads/{thread}/runs"),
        "notifications": get(client, "/api/always-on/notifications")["notifications"],
    }


def drain(client, timeout=20):
    async def done():
        async with asyncio.timeout(timeout):
            await client.app.state.runner.queue.join()

    client.portal.call(done)


def seed_dependency(client, thread, status):
    repository = client.app.state.repository
    run = client.portal.call(repository.create_run, thread, "合成前置任务")
    # Repository seed 绕过 RunService 准入，补登记相同事件流后才能由 HTTP 取消。
    client.portal.call(client.app.state.events.ensure_run, run.id, thread)

    async def complete():
        if status in ("SUCCEEDED", "FAILED"):
            await repository.transition_run(run.id, RunStatus.CREATED, RunStatus.RUNNING)
            await repository.complete_run(
                run.id,
                status=RunStatus(status),
                answer="受控前置结果。" if status == "SUCCEEDED" else None,
                error_code="SYNTHETIC_PREDECESSOR_FAILURE" if status == "FAILED" else None,
            )

    client.portal.call(complete)
    if status == "CANCELLED":
        client.post(f"/api/runs/{run.id}/cancel").raise_for_status()
    return run.id


def phase(client, config, item, now, identifier, thread, steps, calls):
    path = EVENTS + "/" + identifier
    scheduler = client.app.state.always_on.scheduler
    observed = []
    blocker = None
    for step in steps:
        now[0] += timedelta(seconds=step.get("advance", 0))
        initial_calls = len(calls)
        if "job" in step:
            status_file(config, item["trigger"]["job_id"], step["job"], now[0])
        if step.get("hold_thread"):
            blocker = seed_dependency(client, thread, "CREATED")
        if step.get("release_thread"):
            client.post(f"/api/runs/{blocker}/cancel").raise_for_status()

        claim_counts = None
        if step.get("claim_race") or step.get("cancel_claimed"):
            service = client.app.state.always_on
            repo = service.repository

            async def claim(repo=repo):
                return await asyncio.gather(
                    repo.claim(now[0], "p16-a:"), repo.claim(now[0], "p16-b:")
                )

            batches = client.portal.call(claim)
            claim_counts = [len(batch) for batch in batches]
            if step.get("cancel_claimed"):
                claimed = next(task for batch in batches for task in batch)
                result = client.portal.call(check, claimed, now[0], repo, service.root)
                write(
                    client, path + "/cancel", {"expected_revision": get(client, path)["revision"]}
                )
                client.portal.call(repo.record, claimed, result, now[0])
            else:
                client.portal.call(repo.release, "p16-a:")
                client.portal.call(repo.release, "p16-b:")
        if "operation" in step:
            write(
                client,
                path + "/" + step["operation"],
                {"expected_revision": get(client, path)["revision"]},
            )

        async def tick(step=step):
            if step.get("concurrent"):
                await asyncio.gather(scheduler.tick(), scheduler.tick())
            else:
                await scheduler.tick()

        client.portal.call(tick)
        drain(client, config.run_timeout_seconds if item.get("real") else 20)
        client.portal.call(scheduler.tick)
        if step.get("approve"):
            run = next(
                row
                for row in get(client, f"/api/threads/{thread}/runs")
                if row["execution_phase"] == "WAITING_APPROVAL"
            )
            from p16.agent import decide

            approval = decide(
                client,
                run,
                [
                    {
                        "name": "write_text",
                        "args": {"filename": "restart-note.txt", "content": "isolated rehearsal"},
                        "decision": "approve",
                    }
                ],
            )
            if not approval["matched_policy"]:
                raise ValueError("INVALID_CONTROLLED_APPROVAL")
            drain(client, config.run_timeout_seconds if item.get("real") else 20)
            client.portal.call(scheduler.tick)
        state = snapshot(client, identifier, thread)
        observed.append(
            {
                "clock": utc(now[0]),
                "step": step,
                "state": state,
                "model_calls": len(calls) - initial_calls,
                "claim_counts": claim_counts,
            }
        )
    return observed


def resume_process(env, root):
    payload = load(root / "restart.json")
    calls = []
    now = [datetime.fromisoformat(payload["clock"])]
    config = settings(env, root, "scheduler")
    factory = (
        real_factory(calls)
        if payload["case"].get("real")
        else controlled(calls, payload["case"].get("approval", False))
    )
    with isolated(config, lambda: now[0], factory=factory) as client:
        records = phase(
            client,
            config,
            payload["case"],
            now,
            payload["identifier"],
            payload["thread"],
            payload["steps"],
            calls,
        )
        artifacts = get(client, f"/api/threads/{payload['thread']}/artifacts")
    dump(root / "restarted.json", {"steps": records, "pid": os.getpid(), "artifacts": artifacts})


def restart(env, root, item, clock, identifier, thread, steps, *, timeout=60):
    dump(
        root / "restart.json",
        {
            "case": item,
            "clock": clock.isoformat(),
            "identifier": identifier,
            "thread": thread,
            "steps": steps,
        },
    )
    cli = Path(__file__).resolve().parents[1] / "p16_eval.py"
    child = subprocess.run(
        [
            sys.executable,
            str(cli),
            "--scheduler-child",
            "--env-file",
            str(env),
            "--output",
            str(root),
        ],
        check=False,
        timeout=timeout,
        capture_output=True,
    )
    if child.returncode:
        raise ValueError("SCHEDULER_CHILD_FAILED")
    return load(root / "restarted.json")


def evaluate(item, env, root):
    calls = []
    now = [datetime.fromisoformat(item["clock"]) if "clock" in item else NOW]
    config = settings(env, root, "scheduler")
    with isolated(
        config, lambda: now[0], factory=controlled(calls, item.get("approval", False))
    ) as client:
        thread = new_thread(client, item["id"])
        trigger = dict(item["trigger"])
        if trigger["type"] == "RUN_DEPENDENCY":
            trigger["predecessor_run_id"] = seed_dependency(client, thread, item["predecessor"])
        if trigger["type"] == "ONCE":
            trigger["at"] = utc(now[0] + timedelta(seconds=trigger.pop("offset")))
        action = (
            {"type": "AGENT_RUN", "target_thread_id": thread, "instruction": "汇报合成工作结果。"}
            if item["agent"]
            else {"type": "NOTIFY", "text": "合成到期通知 " + item["id"]}
        )
        event = write(client, EVENTS, {"title": item["id"], "trigger": trigger, "action": action})
        steps = item["steps"]
        if item.get("restart") and not steps[0].get("advance"):
            raise ValueError("RESTART_STEPS_NOT_EXPLICIT")
        processed = phase(
            client,
            config,
            item,
            now,
            event["id"],
            thread,
            steps[:1] if item.get("restart") else steps,
            calls,
        )

    child = None
    if item.get("restart") == "process":
        child = restart(env, root, item, now[0], event["id"], thread, steps[1:])
        processed.extend(child["steps"])
    elif item.get("restart") == "service":
        with isolated(
            config, lambda: now[0], factory=controlled(calls, item.get("approval", False))
        ) as client:
            processed.extend(
                phase(client, config, item, now, event["id"], thread, steps[1:], calls)
            )

    final = processed[-1]["state"]
    executions = final["executions"]
    runs = [run for run in final["runs"] if run["origin"] == "ALWAYS_ON"]
    expected = item["expected"]
    expected_keys = expected["keys"]
    counts = Counter(row["occurrence_key"] for row in executions if row["run_id"])
    linked = {row["run_id"] for row in executions if row["run_id"]}
    orphans = {row["id"] for row in runs} - linked
    notices = final["notifications"]
    duplicate_notices = sum(
        n - 1 for n in Counter((row["execution_id"], row["kind"]) for row in notices).values()
    )
    actual_keys = sorted(row["occurrence_key"] for row in executions)
    successful = {
        row["occurrence_key"]
        for row in executions
        if (row["run_id"] and row["run_id"] in {run["id"] for run in runs})
        or (not item["agent"] and row["status"] == "SUCCEEDED")
    }
    waiting_calls = sum(record["model_calls"] for record in processed if record["step"].get("wait"))
    assertions = {
        "keys": actual_keys == sorted(expected_keys),
        "scheduled_time": all(
            row["scheduled_at"] == row["occurrence_key"]
            if trigger["type"] == "RECURRING"
            else row["scheduled_at"] == trigger["at"]
            if trigger["type"] == "ONCE"
            else datetime.fromisoformat(row["scheduled_at"])
            <= datetime.fromisoformat(row["triggered_at"])
            for row in executions
        ),
        "task_status": final["task"]["status"] == expected["status"],
        "executions_succeeded": all(row["status"] == "SUCCEEDED" for row in executions),
        "run_count": len(runs) == (len(expected_keys) if item["agent"] else 0),
        "runs_succeeded": all(row["status"] == "SUCCEEDED" for row in runs),
        "no_orphan_or_duplicates": not orphans and all(value == 1 for value in counts.values()),
        "notification_count": len(notices)
        == expected.get("notices", len(expected_keys) * (2 if item["agent"] else 1)),
        "no_duplicate_notifications": duplicate_notices == 0,
        "waiting_calls": waiting_calls == 0,
        "intermediate_counts": all(
            len(row["state"]["executions"]) == row["step"]["count"]
            for row in processed
            if "count" in row["step"]
        ),
        "approval_recovered": not item.get("approval")
        or (
            processed[0]["state"]["executions"][0]["status"] == "WAITING_APPROVAL"
            and child is not None
            and len(child["artifacts"]) == 1
            and child["artifacts"][0]["display_name"] == "restart-note.txt"
        ),
        "claims_exclusive": all(
            sum(record["claim_counts"]) == 1
            for record in processed
            if record["claim_counts"] is not None
        ),
        "blocked_dispatch": all(
            record["state"]["executions"][0]["last_error_code"] == "THREAD_BUSY"
            and record["state"]["executions"][0]["run_id"] is None
            for record in processed
            if record["step"].get("hold_thread")
        ),
        "reason": not expected.get("reason")
        or any(check["reason_code"] == expected["reason"] for check in final["checks"]),
    }
    return {
        "status": "PASS" if all(assertions.values()) else "FAIL",
        "assertions": assertions,
        "steps": processed,
        "expected": expected,
        "controlled_model": True,
        "actual_runs": len(runs),
        "actual_triggers": len(executions),
        "duplicate_runs": sum(n - 1 for n in counts.values()),
        "orphan_runs": sorted(orphans),
        "duplicate_notifications": duplicate_notices,
        "actual_controlled_calls": sum(record["model_calls"] for record in processed),
        "waiting_calls": waiting_calls,
        "trigger_successes": len(successful & set(expected_keys)),
        "trigger_expected": len(expected_keys),
        "restart": item.get("restart"),
        "restart_child_pid": child["pid"] if child else None,
    }


def wall_probe(item, env, root):
    """真实等待只计 UTC 到期/外部状态可见到通知落库的距离。"""
    calls = []
    config = settings(env, root, "scheduler", wall=True)
    with isolated(config, factory=controlled(calls), wall=True) as client:
        if item["kind"] == "JOB_STATUS":
            trigger = {"type": "JOB_STATUS", "job_id": item["id"], "poll_seconds": 10}
            status_file(config, item["id"], "RUNNING", datetime.now(UTC))
        else:
            due = datetime.now(UTC) + timedelta(seconds=item["lead_seconds"])
            trigger = {"type": "ONCE", "at": utc(due)}
        event = write(
            client,
            EVENTS,
            {
                "title": item["id"],
                "trigger": trigger,
                "action": {"type": "NOTIFY", "text": "合成通知"},
            },
        )
        path = EVENTS + "/" + event["id"]
        if item["kind"] == "JOB_STATUS":
            poll(lambda: get(client, path + "/checks") or None, 16)
            due = datetime.now(UTC)
            status_file(config, item["id"], "SUCCEEDED", due)
        anchor = monotonic()
        notice = poll(
            lambda: next(iter(get(client, "/api/always-on/notifications")["notifications"]), None),
            25,
        )
        committed = datetime.fromisoformat(notice["created_at"])
        return {
            "status": "PASS" if committed >= due and not calls else "FAIL",
            "kind": item["kind"],
            "due_utc": utc(due),
            "notice": notice,
            "delay_ms": (committed - due).total_seconds() * 1000,
            "observed_wait_ms": (monotonic() - anchor) * 1000,
            "waiting_calls": len(calls),
        }


def real_probe(item, env, root):
    """补充链路用配置的真实模型，不计入 200 个受控场景。"""
    calls = []
    kind = item["kind"]
    real_job = kind == "JOB_STATUS"
    clock = [datetime.now(UTC) if real_job else NOW]
    config = settings(env, root, "scheduler")
    observed = {}
    with isolated(config, lambda: clock[0], factory=real_factory(calls)) as client:
        thread = new_thread(client, item["id"])
        instruction = "用一句话汇报本次合成委托的触发事实。"
        if kind == "RESTART_APPROVAL":
            instruction = "唯一交付是生成 restart-note.txt，文件内容必须原样是 isolated rehearsal，等审批再写。"
        if kind in {"ONCE", "RESTART_APPROVAL"}:
            trigger = {"type": "ONCE", "at": utc(clock[0] + timedelta(seconds=30))}
            steps = [{"advance": 29, "wait": True}, {"advance": 1}]
        elif kind == "RECURRING":
            trigger = {
                "type": "RECURRING",
                "cadence": "DAILY",
                "local_time": "00:01",
                "timezone": "UTC",
            }
            steps = [{"advance": 59, "wait": True}, {"advance": 1}, {"advance": 86400}]
        elif kind == "RUN_DEPENDENCY":
            trigger = {
                "type": kind,
                "predecessor_run_id": seed_dependency(client, thread, "SUCCEEDED"),
            }
            steps = [{}]
        else:
            trigger = {"type": kind, "job_id": "p16-external-signal", "poll_seconds": 10}
            steps = [{}]
        event = write(
            client,
            EVENTS,
            {
                "title": item["id"],
                "trigger": trigger,
                "action": {
                    "type": "AGENT_RUN",
                    "target_thread_id": thread,
                    "instruction": instruction,
                },
            },
        )
        case = item | {"real": True}
        if real_job:
            script = Path(__file__).resolve().parents[1] / "always_on_demo_job.py"
            with subprocess.Popen(
                [
                    sys.executable,
                    str(script),
                    trigger["job_id"],
                    str(config.always_on_status_root),
                    "--minimum-seconds",
                    "5",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ) as process:
                try:
                    status_path = config.always_on_status_root / (trigger["job_id"] + ".json")
                    poll(lambda: status_path.is_file() or None, 8)
                    clock[0] = datetime.now(UTC)
                    first = phase(
                        client, config, case, clock, event["id"], thread, [{"wait": True}], calls
                    )
                    clock[0] += timedelta(seconds=10)
                    second = phase(
                        client, config, case, clock, event["id"], thread, [{"wait": True}], calls
                    )
                    stdout, _ = process.communicate(timeout=15)
                    if process.returncode:
                        raise ValueError("SYNTHETIC_JOB_FAILED")
                    observed["process_job"] = json.loads(stdout)
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait()
            clock[0] += timedelta(seconds=10)
            rows = (
                first
                + second
                + phase(client, config, case, clock, event["id"], thread, steps, calls)
            )
        else:
            rows = phase(client, config, case, clock, event["id"], thread, steps, calls)
        observed["runs"] = [
            receipt(client, run)
            for run in rows[-1]["state"]["runs"]
            if run["origin"] == "ALWAYS_ON"
        ]

    approval_pending = (
        kind == "RESTART_APPROVAL"
        and len(observed["runs"]) == 1
        and rows[-1]["state"]["runs"][-1]["execution_phase"] == "WAITING_APPROVAL"
    )
    child = None
    if approval_pending:
        child = restart(
            env,
            root,
            case,
            clock[0],
            event["id"],
            thread,
            [{"approve": True}],
            timeout=config.run_timeout_seconds + 30,
        )
        rows.extend(child["steps"])
    final = rows[-1]["state"]
    actual = [run for run in final["runs"] if run["origin"] == "ALWAYS_ON"]
    waiting = [row for row in rows if row["step"].get("wait")]
    assertions = {
        "waiting_no_model_or_run": all(
            row["model_calls"] == 0
            and not [run for run in row["state"]["runs"] if run["origin"] == "ALWAYS_ON"]
            for row in waiting
        ),
        "expected_real_runs": len(actual) == (2 if kind == "RECURRING" else 1),
        "real_run_success": bool(actual) and all(run["status"] == "SUCCEEDED" for run in actual),
        "observed_model_calls": sum(row["model_calls"] for row in rows) >= len(actual),
        "approval_recovered": kind != "RESTART_APPROVAL"
        or (
            approval_pending
            and child
            and len(child["artifacts"]) == 1
            and child["artifacts"][0]["display_name"] == "restart-note.txt"
        ),
    }
    return observed | {
        "assertions": assertions,
        "steps": rows,
        "kind": kind,
        "restart_child_pid": child["pid"] if child else None,
        "real_callback_calls": sum(row["model_calls"] for row in rows),
        "status": "PASS" if all(assertions.values()) else "FAIL",
    }
