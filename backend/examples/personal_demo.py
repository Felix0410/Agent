"""使用真实配置复现完整的虚构个人管理业务。"""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from release_workflows import get, run_message
from retrieval_eval import build_corpus, link, new_thread, wait_for

import minideerflow.main as application
from minideerflow.config import Settings

PLAN = (
    "Make a study plan for algorithm explanations on 2030-04-05, taking account of my preference "
    "for example language. Consult my actual schedule, the historical device agreement (设备约定), "
    "and the attached workshop handbook (算法工作坊手册). State what each source supports and mark "
    "unavailable evidence. Make recommendations only; do not create or change any event."
)
FIXED_TIME = datetime(2030, 4, 3, tzinfo=UTC)


def setup_settings(root, env_file):
    return Settings(
        _env_file=env_file,
        runtime_db_path=root / "runtime.sqlite3",
        checkpoint_db_path=root / "checkpoints.sqlite3",
        workspace_root_path=root / "workspace",
        knowledge_chroma_path=root / "chroma",
        personal_enabled=True,
        personal_history_enabled=True,
        personal_timezone="Asia/Shanghai",
        memory_enabled=True,
        experience_learning_enabled=False,
        knowledge_enabled=True,
        mcp_config_path=None,
        tavily_api_key=None,
        hitl_enabled=False,
    )


def finished(client, thread, message, pause=False):
    run = run_message(client, thread, message, pause=pause)
    if not pause and run["status"] != "SUCCEEDED":
        raise RuntimeError(run["error_code"])
    return run


def preference(client, text):
    run = finished(client, new_thread(client, "P13 preference"), text)
    record = wait_for(
        lambda: next(
            (
                job
                for job in get(client, "/api/memory/jobs")
                if job["run_id"] == run["id"] and job["status"] in {"DONE", "FAILED", "SKIPPED"}
            ),
            None,
        ),
    )
    return record["status"]


def sources(client, run):
    path = f"/api/runs/{run['id']}"
    return {
        "run": run["id"],
        "answer": run["answer"],
        "tools": [row["name"] for row in run["tool_calls"] if row["ok"]],
        "history": get(client, path + "/history-evidence"),
        "knowledge": get(client, path + "/knowledge/evidence"),
        "memory": get(client, path + "/memory"),
    }


def demo(client, root):
    client.app.state.personal.clock = lambda: FIXED_TIME
    # 1. 通过真实用户陈述、原生审批和明确授权建立同一虚构人的资料。
    job = preference(
        client,
        "For algorithm explanations, I prefer examples in Java. Please remember this stable preference.",
    )
    schedule_thread = new_thread(client, "P13 scheduled workshop")
    proposal = finished(
        client,
        schedule_thread,
        "Create a fictional scheduled event titled 算法工作坊 on 2030-04-05 from 14:00 to 15:00 Asia/Shanghai. Call create_schedule once and wait for my approval.",
        pause=True,
    )
    path = f"/api/runs/{proposal['id']}"
    pending = get(client, path + "/approval")
    assert pending and pending["actions"][0]["name"] == "create_schedule"
    client.post(
        f"{path}/approval/{pending['id']}/decide",
        json={
            "expected_revision": pending["revision"],
            "decisions": [{"type": "approve"}],
        },
    ).raise_for_status()
    assert (
        wait_for(
            lambda: (
                get(client, path)
                if get(client, path)["status"] in {"SUCCEEDED", "FAILED"}
                else None
            )
        )["status"]
        == "SUCCEEDED"
    )
    schedule = "/api/personal/schedules"
    params = {"from_date": "2030-04-05"}
    [event] = client.get(schedule, params=params).raise_for_status().json()["events"]

    old = new_thread(client, "P13 synthetic device history")
    finished(client, old, "当时的虚构设备约定：算法学习用朱红色平板。请只答收到。")
    auth = f"/api/personal/history/threads/{old}"
    client.patch(auth, json={"enabled": True, "expected_revision": 0}).raise_for_status()
    corpus = root / "corpus"
    corpus.mkdir()
    (corpus / "workshop.md").write_text(
        "# 算法工作坊手册\n\n学员需提前完成拓扑排序练习；入场必须携带编号为 W17 的纸质讲义。\n"
    )
    library, profile = build_corpus(client, corpus)
    reader = new_thread(client, "P13 multi-source plan")
    link(client, reader, library)
    result = sources(client, finished(client, reader, PLAN))

    # 2. 更正、缩小范围，再从新 Thread 复核，既往回执原样保留。
    correction = preference(
        client,
        "Correction: For algorithm explanations, I now prefer examples in Python. Please update this stable preference.",
    )
    client.patch(
        f"{schedule}/{event['id']}",
        json={
            "expected_revision": event["revision"],
            "idempotency_key": str(uuid4()),
            "start_at": "2030-04-05T16:00+08:00",
            "end_at": "2030-04-05T17:00+08:00",
        },
    ).raise_for_status()
    client.patch(auth, json={"enabled": False, "expected_revision": 1}).raise_for_status()
    client.put(f"/api/threads/{reader}/knowledge-bases", json={"base_ids": []}).raise_for_status()
    later_reader = new_thread(client, "P13 scoped follow-up")
    later = sources(client, finished(client, later_reader, PLAN))
    return {
        "preference_job": job,
        "correction_job": correction,
        "schedule_run": proposal["id"],
        "fixed_time": FIXED_TIME.isoformat(),
        "embedding_profile": profile,
        "initial_thread": reader,
        "initial": result,
        "after_thread": later_reader,
        "after": later,
        "history_retained": get(client, f"/api/runs/{result['run']}/history-evidence")
        == result["history"],
        "active_events": client.get(schedule, params=params).raise_for_status().json()["events"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    args = parser.parse_args()
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    settings = setup_settings(root, args.env_file)
    application.get_settings = lambda: settings
    with TestClient(application.create_app()) as client:
        knowledge = get(client, "/api/knowledge/status")
        if not settings.model_api_key or not knowledge["available"]:
            print("NOT_RUN_EXTERNAL_DEPENDENCY")
            return
        result = demo(client, root)
        (root / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
        print(result["initial"]["run"], result["after"]["run"], result["history_retained"])


if __name__ == "__main__":
    main()
