"""在独立应用和真实模型上验证 P14 日历、依赖、重启及原生审批。"""

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from always_on_acceptance import poll
from fastapi.testclient import TestClient

import minideerflow.main as app_module
from minideerflow.config import Settings

EVENTS = "/api/always-on/events"
SCHEDULE = "/api/personal/schedules"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--resume", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    root = args.output.resolve()
    data = root / "data"
    if not args.resume:
        data.mkdir(parents=True)
    settings = Settings(
        _env_file=args.env_file,
        runtime_db_path=data / "runtime.sqlite3",
        checkpoint_db_path=data / "checkpoints.sqlite3",
        workspace_root_path=data / "workspaces",
        knowledge_chroma_path=data / "chroma",
        knowledge_enabled=False,
        tavily_api_key=None,
        mcp_config_path=None,
        personal_enabled=True,
        personal_history_enabled=True,
        memory_enabled=False,
        experience_learning_enabled=False,
        hitl_enabled=True,
        always_on_enabled=True,
        always_on_tick_seconds=60,
    )
    app_module.get_settings = lambda: settings
    clock = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    evidence_path = root / "evidence.json"
    evidence = json.loads(evidence_path.read_text()) if args.resume else {}
    constructions = []

    def boot(app, client):
        scheduler = app.state.always_on.scheduler
        client.portal.call(scheduler.shutdown)
        app.state.always_on.clock = lambda: clock
        factory = app.state.runner.model_factory

        def count(config):
            constructions.append(1)
            return factory(config)

        app.state.runner.model_factory = count

        def tick():
            client.portal.call(scheduler.tick)

        return tick

    def get(client, path):
        return client.get(path).raise_for_status().json()

    def submit(client, path, **body):
        return client.post(path, json=body).raise_for_status().json()

    def delegated(client, title, trigger, action=None):
        record = submit(
            client,
            EVENTS,
            title=title,
            trigger=trigger,
            action=action or {"type": "NOTIFY", "text": title},
            idempotency_key=str(uuid4()),
        )
        return f"{EVENTS}/{record['id']}"

    def phase(client, run, expected):
        current = get(client, "/api/runs/" + run)
        return current if expected in {current["status"], current["execution_phase"]} else None

    def completed(client, tick, event, expected):
        def read():
            tick()
            row = get(client, event)
            execution = row["execution"]
            return execution if execution and execution["status"] == expected else None

        return poll(read, 60)

    def runs(client, thread):
        return get(client, f"/api/threads/{thread}/runs")

    try:
        if args.resume:
            context = evidence.pop("resume_context")
            thread, write = context["thread"], context["write"]
            clock = datetime.fromisoformat(context["clock"])
            run = evidence["approval"]["run_id"]
            app = app_module.create_app()
            with TestClient(app) as client:
                tick = boot(app, client)
                tick()
                resumed = get(client, f"/api/runs/{run}/approval")
                assert resumed["id"] == evidence["approval"]["approval_id"]
                decision = f"/api/runs/{run}/approval/{resumed['id']}/decide"
                decision_args = {
                    "expected_revision": resumed["revision"],
                    "decisions": [{"type": "approve"}],
                }
                submit(client, decision, **decision_args)
                poll(lambda: phase(client, run, "SUCCEEDED"), 60)
                assert not submit(client, decision, **decision_args)["queued"]
                completed(client, tick, write, "SUCCEEDED")
                artifacts = get(client, f"/api/threads/{thread}/artifacts")
                assert [row["display_name"] for row in artifacts] == ["p14-review.txt"]
                assert len(get(client, write + "/executions")) == 1
                evidence["approval"].update(after="SUCCEEDED", artifact=artifacts[0]["artifact_id"])
                evidence["usage"] = {
                    identifier: get(client, f"/api/runs/{identifier}/usage")
                    for identifier in [
                        *evidence["recurring"],
                        evidence["successful_dependency"],
                        run,
                    ]
                }
                evidence["status"] = "MEASURED"
            return

        # 1. 可控时钟推动真实模型完成两次周期总结与一次同会话依赖。
        app = app_module.create_app()
        with TestClient(app) as client:
            tick = boot(app, client)
            thread = submit(client, "/api/threads", title="虚构周期业务")["id"]
            action = {
                "type": "AGENT_RUN",
                "target_thread_id": thread,
                "instruction": "调用 read_trigger_context，报告本次 UTC 触发时间并输出一句简短总结。",
            }
            recurring = delegated(
                client,
                "周期总结",
                {"type": "RECURRING", "cadence": "DAILY", "local_time": "01:00", "timezone": "UTC"},
                action,
            )
            clock += timedelta(hours=1)
            first = completed(client, tick, recurring, "SUCCEEDED")
            tick()
            clock += timedelta(days=3)
            second = completed(client, tick, recurring, "SUCCEEDED")
            assert first["id"] != second["id"] and len(runs(client, thread)) == 2
            timeline = get(client, recurring + "/checks")
            assert any(row["reason_code"] == "RECURRING_MISSED" for row in timeline)
            evidence["recurring"] = [first["run_id"], second["run_id"]]
            evidence["recurring_checks"] = timeline
            follow = delegated(
                client,
                "前置成功",
                {"type": "RUN_DEPENDENCY", "predecessor_run_id": second["run_id"]},
                action,
            )
            result = completed(client, tick, follow, "SUCCEEDED")
            evidence["successful_dependency"] = result["run_id"]
            assert len(runs(client, thread)) == 3

            # 2. 改期、取消和普通日程投影不构造模型。
            before = len(constructions)
            schedule = submit(
                client,
                SCHEDULE,
                title="改期虚构日程",
                start_at=(clock + timedelta(minutes=1)).isoformat(),
                idempotency_key=str(uuid4()),
            )["event"]
            schedule_path = f"{SCHEDULE}/{schedule['id']}"
            reminder = delegated(
                client, "改期提醒", {"type": "SCHEDULE_REMINDER", "schedule_id": schedule["id"]}
            )
            later = clock + timedelta(minutes=2)
            changed = (
                client.patch(
                    schedule_path,
                    json={
                        "start_at": later.isoformat(),
                        "expected_revision": schedule["revision"],
                        "idempotency_key": str(uuid4()),
                    },
                )
                .raise_for_status()
                .json()["event"]
            )
            assert any(row["id"] == schedule["id"] for row in get(client, EVENTS)["schedules"])
            clock += timedelta(minutes=1)
            tick()
            assert get(client, reminder)["execution"] is None
            clock = later
            moved = completed(client, tick, reminder, "SUCCEEDED")
            assert moved["run_id"] is None
            cancelled = delegated(
                client, "取消提醒", {"type": "SCHEDULE_REMINDER", "schedule_id": schedule["id"]}
            )
            revision = changed["revision"]
            submit(
                client,
                schedule_path + "/cancel",
                expected_revision=revision,
                idempotency_key=str(uuid4()),
            )
            tick()
            assert get(client, cancelled)["status"] == "CANCELLED"
            assert len(constructions) == before
            evidence["schedule"] = {
                "reminder_execution": moved["id"],
                "cancellation": get(client, cancelled)["status"],
                "model_factory_calls": len(constructions) - before,
            }

            # 3. 自动写入等待原生审批。关停期间不执行写操作。
            write = delegated(
                client,
                "真实审批恢复",
                {"type": "ONCE", "at": (clock + timedelta(seconds=1)).isoformat()},
                action
                | {
                    "instruction": "本次任务的唯一动作是通过 write_text 创建 p14-review.txt，文件内容 p14-approved。请调用该工具并等待人工审批，不要仅作说明。"
                },
            )
            clock += timedelta(seconds=2)
            waiting = completed(client, tick, write, "WAITING_APPROVAL")
            run = waiting["run_id"]
            approval = get(client, f"/api/runs/{run}/approval")
            assert approval["actions"][0]["name"] == "write_text"
            assert get(client, f"/api/threads/{thread}/artifacts") == []
            evidence["approval"] = {
                "run_id": run,
                "approval_id": approval["id"],
                "before": "WAITING_APPROVAL",
            }

        # 4. 独立进程加载相同 SQLite 与 Saver，完成原审批和 Run。
        evidence["resume_context"] = {"thread": thread, "write": write, "clock": clock.isoformat()}
        evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2))
        subprocess.run(
            [
                sys.executable,
                __file__,
                "--env-file",
                str(args.env_file),
                "--output",
                str(root),
                "--resume",
            ],
            check=True,
        )
        evidence = json.loads(evidence_path.read_text())
    except BaseException as exc:
        evidence["status"] = "FAILED"
        evidence["failure"] = type(exc).__name__
        raise
    finally:
        evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2))
    print(evidence["status"], evidence["approval"]["run_id"])


if __name__ == "__main__":
    main()
