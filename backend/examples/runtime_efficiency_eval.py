"""使用站点已配置的真实模型，在隔离库中重放固定公开问题。"""

import argparse
import hashlib
import json
import re
import sqlite3
import subprocess
import tempfile
import time
from contextlib import closing, nullcontext
from pathlib import Path

from fastapi.testclient import TestClient

import minideerflow.main as app_module
from minideerflow.config import Settings
from minideerflow.tools.research_tools import fetch_webpage

CASES = {
    "roster": ("今年英雄联盟谁夺冠了", "队员都是谁"),
    "backup_facts": (
        (
            "联网查官方文档，分别回答 Python sqlite3.Connection.backup 是否允许其它客户端"
            "同时访问数据库，以及 PostgreSQL pg_dump 是否阻塞普通读写。各给一个对应出处。"
        ),
    ),
    "backup_report": (
        (
            "请做一份带引用的 Markdown 研究报告并保存产物。对比 Python sqlite3.Connection.backup、"
            "SQLite 官方 Online Backup API/命令和 PostgreSQL pg_dump 在数据库仍有其它客户端读写时的行为与限制。"
            "优先查三个官方文档并核对各自的限制，以事实和证据写结论。需要的话可以委派研究子任务。"
        ),
    ),
}
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED"}


def get(client, path):
    return client.get(path).raise_for_status().json()


def run_turn(client, thread, prompt, database, timeout):
    """按真实 HTTP 入口运行，使用数据库请求账本区分外部尝试与工具。"""
    started = time.monotonic()
    response = client.post(f"/api/threads/{thread}/runs", json={"message": prompt})
    run_id = response.raise_for_status().json()["run_id"]
    while True:
        run = get(client, f"/api/runs/{run_id}")
        if run["status"] in TERMINAL:
            break
        if time.monotonic() - started > timeout:
            client.post(f"/api/runs/{run_id}/cancel").raise_for_status()
            raise TimeoutError("Run did not reach a terminal snapshot within the evaluation limit")
        time.sleep(0.35)
    wall_ms = round((time.monotonic() - started) * 1000)
    usage = get(client, f"/api/runs/{run_id}/usage")
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        requests = [
            dict(row)
            for row in db.execute(
                "SELECT kind,status,error_code,count(*) AS attempts FROM research_requests "
                "WHERE run_id=? GROUP BY kind,status,error_code ORDER BY kind,status",
                (run_id,),
            )
        ]
        sources = [
            dict(row)
            for row in db.execute(
                "SELECT id,canonical_url,title,status,snippet,extract_text FROM research_evidence "
                "WHERE run_id=? ORDER BY searched_at,id",
                (run_id,),
            )
        ]
        model_calls = [
            dict(row)
            for row in db.execute(
                "SELECT source,status,elapsed_ms,provider_input_tokens,provider_output_tokens "
                "FROM usage_calls WHERE run_id=? AND kind='model' ORDER BY rowid",
                (run_id,),
            )
        ]
        report = db.execute(
            "SELECT artifact_id,evidence_ids_json FROM research_reports WHERE run_id=?", (run_id,)
        ).fetchone()
    tools = []
    for call in run["tool_calls"]:
        result = call["result"]
        code = re.match(r"^ERROR\[([A-Z][A-Z0-9_]{1,63})\]", result)
        try:
            payload = json.loads(result) if call["name"] == "fetch_webpage" else None
        except ValueError:
            payload = None
        tools.append(
            {
                "name": call["name"],
                "ok": call["ok"],
                "code": code[1] if code else None,
                "cache_hit": payload.get("cache_hit") if isinstance(payload, dict) else None,
            }
        )
    artifact = None
    if report:
        body = (
            client.get(f"/api/artifacts/{report['artifact_id']}", params={"thread_id": thread})
            .raise_for_status()
            .content
        )
        artifact = {
            "id": report["artifact_id"],
            "sha256": hashlib.sha256(body).hexdigest(),
            "source_ids": json.loads(report["evidence_ids_json"]),
            "public_report": body.decode(),
        }
    return {
        "run_id": run_id,
        "thread_id": thread,
        "status": run["status"],
        "error_code": run["error_code"],
        "wall_ms": wall_ms,
        "public_answer": run["answer"] or run.get("partial_answer"),
        "usage": usage,
        "attempts": requests,
        "model_invocations": model_calls,
        "tools": tools,
        "sources": sources,
        "report": artifact,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--variant", choices=("A0", "A1", "A2"), required=True)
    parser.add_argument("--confirmed-window", type=int, required=True)
    parser.add_argument("--case", action="append", choices=CASES)
    parser.add_argument("--runtime-dir", type=Path, help="新建隔离目录，保留供本次浏览器复核")
    args = parser.parse_args()
    cases = args.case or list(CASES)
    # 运行的是 import 所在的代码树。防止把当前完整策略误标为基线或仅改摘要。
    source_root = Path(app_module.__file__).resolve().parents[3]
    has_new_summary = "summarization_model_name" in Settings.model_fields
    has_focus = "focus" in fetch_webpage.tool_call_schema.model_json_schema()["properties"]
    if (has_new_summary, has_focus) != {
        "A0": (False, False),
        "A1": (True, False),
        "A2": (True, True),
    }[args.variant]:
        parser.error("所选 A0/A1/A2 与加载的代码树不匹配")
    # 1. 评测值优先于私有 .env，每个变体共享同模型与原端点；关闭额外 Agent 干扰。
    old = args.variant == "A0"
    if args.runtime_dir:
        args.runtime_dir.mkdir(parents=True, exist_ok=False)
    runtime_dir = (
        nullcontext(args.runtime_dir)
        if args.runtime_dir
        else tempfile.TemporaryDirectory(prefix="p12-fix-")
    )
    with runtime_dir as temp:
        root = Path(temp).resolve()
        settings = Settings(
            _env_file=args.env_file,
            runtime_db_path=root / "runtime.sqlite3",
            checkpoint_db_path=root / "checkpoints.sqlite3",
            workspace_root_path=root / "workspace",
            knowledge_chroma_path=root / "chroma",
            memory_enabled=False,
            experience_learning_enabled=False,
            knowledge_enabled=False,
            mcp_config_path=None,
            hitl_enabled=False,
            summarization_enabled=True,
            summarization_trigger_tokens=6000 if old else 32000,
            summarization_trigger_messages=24 if old else 0,
            summarization_keep_messages=8 if old else 10,
            summarization_trim_tokens=4000 if old else 15564,
            model_context_window_tokens=args.confirmed_window,
        )
        if hasattr(settings, "summarization_model_name"):
            settings = settings.model_copy(update={"summarization_model_name": None})
        output = args.output.resolve()
        output.mkdir(parents=True, exist_ok=False)
        manifest = {
            "variant": args.variant,
            "source": subprocess.check_output(
                ["git", "-C", str(source_root), "rev-parse", "HEAD"], text=True
            ).strip(),
            "model": settings.model_name,
            "temperature": "provider_default",
            "cases": {case: CASES[case] for case in cases},
            "model_context_window_tokens": settings.model_context_window_tokens,
        }
        if not (settings.model_api_key and settings.model_name and settings.tavily_api_key):
            manifest["status"] = "NOT_RUN_EXTERNAL_DEPENDENCY"
            (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False))
            return
        manifest["status"] = "MEASURED"
        (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False))
        # 2. 每题新 Thread，同题的历史上下文仅来自该题重放的前导问题。
        app_module.get_settings = lambda: settings
        with TestClient(app_module.create_app()) as client:
            for case in cases:
                thread = client.post("/api/threads", json={"title": case})
                thread_id = thread.raise_for_status().json()["id"]
                turns = []
                for prompt in CASES[case]:
                    turns.append(
                        run_turn(
                            client,
                            thread_id,
                            prompt,
                            settings.runtime_db_path,
                            settings.run_timeout_seconds + 20,
                        )
                    )
                    (output / f"{case}.json").write_text(
                        json.dumps(turns, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                print(case, turns[-1]["status"], turns[-1]["wall_ms"], flush=True)


if __name__ == "__main__":
    main()
