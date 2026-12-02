"""以独立目录、真实模型和独立计算进程验收实验自动唤醒。"""

import argparse
import json
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

import minideerflow.main as app_module
from minideerflow.config import Settings


def poll(read, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = read()
        if data:
            return data
        time.sleep(0.25)
    raise TimeoutError("Acceptance condition not observed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir(parents=True)
    data = root / "data"
    state = root / "status"
    data.mkdir()
    state.mkdir()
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
        always_on_enabled=True,
        always_on_status_root=state,
        always_on_tick_seconds=1,
    )
    app_module.get_settings = lambda: settings
    app = app_module.create_app()
    evidence = {}
    try:
        with ExitStack() as runtime:
            client = runtime.enter_context(TestClient(app))

            def get(path):
                return client.get(path).raise_for_status().json()

            status = get("/api/always-on/status")
            assert (
                status["scheduler_running"]
                and status["job_status_available"]
                and status["model_configured"]
            )
            constructions = []
            factory = app.state.runner.model_factory

            def counted(config):
                constructions.append(time.monotonic())
                return factory(config)

            app.state.runner.model_factory = counted
            thread = (
                client.post("/api/threads", json={"title": "P14 合成信号验收"})
                .raise_for_status()
                .json()["id"]
            )
            job = "synthetic-" + uuid4().hex
            event = (
                client.post(
                    "/api/always-on/events",
                    json={
                        "title": "合成信号实验完成后分析",
                        "trigger": {"type": "JOB_STATUS", "job_id": job, "poll_seconds": 10},
                        "action": {
                            "type": "AGENT_RUN",
                            "target_thread_id": thread,
                            "instruction": "调用 read_trigger_context，报告真实 input_psnr 与 output_psnr、状态和触发时间。只输出报告。",
                        },
                        "idempotency_key": str(uuid4()),
                    },
                )
                .raise_for_status()
                .json()
            )
            event_path = "/api/always-on/events/" + event["id"]
            poll(lambda: get(event_path + "/checks"), 5)
            with subprocess.Popen(
                [
                    sys.executable,
                    str(Path(__file__).with_name("always_on_demo_job.py")),
                    job,
                    str(state),
                    "--minimum-seconds",
                    "30",
                ],
                stdout=subprocess.PIPE,
                text=True,
            ) as process:
                try:

                    def running_checks():
                        rows = [
                            row
                            for row in get(event_path + "/checks")
                            if row["reason_code"] == "JOB_RUNNING"
                        ]
                        return rows if len(rows) >= 2 else None

                    evidence["waiting_checks"] = poll(running_checks, 27)
                    evidence["waiting_runs"] = get(f"/api/threads/{thread}/runs")
                    evidence["model_factory_during_wait"] = len(constructions)
                    assert (
                        not evidence["waiting_runs"]
                        and not constructions
                        and process.poll() is None
                    )
                    # 计算子进程在后端重启期间继续运行，重启不应提前派发。
                    runtime.close()
                    app = app_module.create_app()
                    client = runtime.enter_context(TestClient(app))
                    factory = app.state.runner.model_factory
                    app.state.runner.model_factory = counted
                    evidence["restart_during_wait"] = {
                        "task_status": get(event_path)["status"],
                        "runs": len(get(f"/api/threads/{thread}/runs")),
                        "process_running": process.poll() is None,
                    }
                    assert evidence["restart_during_wait"] == {
                        "task_status": "ACTIVE",
                        "runs": 0,
                        "process_running": True,
                    }
                    output, _ = process.communicate(timeout=30)
                    assert process.returncode == 0
                    evidence["external_result"] = json.loads(output)
                finally:
                    if process.poll() is None:
                        process.terminate()

            def completed():
                row = get(event_path)
                return row if row["status"] in {"COMPLETED", "FAILED", "EXPIRED"} else None

            final = poll(completed, 120)
            evidence["task"] = final
            execution = final["execution"]
            run = get("/api/runs/" + execution["run_id"])
            evidence["run"] = run
            evidence["usage"] = get("/api/runs/" + run["id"] + "/usage")
            evidence["notifications"] = get("/api/always-on/notifications")
            evidence["all_executions"] = get(event_path + "/executions")
            assert final["status"] == "COMPLETED" and run["origin"] == "ALWAYS_ON"
            assert run["answer"] and len(evidence["all_executions"]) == 1
            tool = next(
                row
                for row in run["tool_calls"]
                if row["ok"] and row["name"] == "read_trigger_context"
            )
            assert json.loads(tool["result"])["facts"]["result"] == evidence["external_result"]
            assert evidence["usage"]["model_calls"] >= 1
            assert any(
                row["kind"] == "COMPLETED" and row["run_id"] == run["id"]
                for row in evidence["notifications"]["notifications"]
            )
            evidence["status"] = "MEASURED"
        # 真实关闭并复用相同 SQLite，检查终态不会重放。
        with TestClient(app_module.create_app()) as client:
            time.sleep(1.3)
            evidence["restart_execution_count"] = len(get(event_path + "/executions"))
            assert evidence["restart_execution_count"] == 1
    except BaseException as exc:
        evidence["status"] = "FAILED"
        evidence["failure"] = type(exc).__name__
        raise
    finally:
        (root / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2))
    print(evidence["status"], evidence["run"]["id"])


if __name__ == "__main__":
    main()
