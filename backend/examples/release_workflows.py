"""最终交付固定业务样本，沿用现有 REST、鉴权、工具与绝对时限。"""

import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from urllib.parse import urlsplit

import httpx
from memory_eval import Evaluation
from retrieval_eval import build_corpus, link, new_thread, wait_for

from minideerflow.research.models import ResearchError

FILE_PROMPT = (
    "Use read_text with the supplied file_id, then use calculate to add the three "
    "integers, then call write_text to create p12-total.txt. Its exact content must be "
    "the text Total: followed by one space and the actual total reported by calculate. "
    "Finish with a short acknowledgement. The file_id is "
)
RESEARCH_PROMPT = (
    "Prepare one short Markdown research report on Python sqlite3.Connection.backup. "
    "Call read_skill for deep-research directly, then use exactly one research subtask to verify "
    "from docs.python.org whether backup works while the database is accessed by other clients. "
    "Tell the child to use one focused search_web query and fetch_webpage for the official Python "
    "sqlite3 documentation once; return the resulting evidence ID and a concise supported finding. "
    "Use the child's registered evidence to call save_research_report once, then answer directly. "
    "Keep this to one claim and avoid supplementary searches or planning unless evidence is missing."
)


def get(client, path):
    return client.get(path).raise_for_status().json()


def run_message(client, thread, message, *, pause=False):
    run = client.post(f"/api/threads/{thread}/runs", json={"message": message})
    run_id = run.raise_for_status().json()["run_id"]
    return wait_run(client, run_id, pause=pause)


def wait_run(client, run_id, *, pause=False):
    path = f"/api/runs/{run_id}"

    def done():
        run = get(client, path)
        if pause and run["execution_phase"] == "WAITING_APPROVAL":
            return run
        return run if run["status"] in {"SUCCEEDED", "FAILED", "CANCELLED"} else None

    try:
        return wait_for(done)
    except TimeoutError:
        client.post(path + "/cancel").raise_for_status()
        run = get(client, path)
        return {**run, "status": "EVAL_TIMEOUT", "error_code": "EVAL_TIMEOUT"}


def stable_tool_error(result):
    match = re.match(r"^ERROR\[([A-Z][A-Z0-9_]{1,63})\]:", result)
    return match[1] if match else None


def metadata(client, run, started=None):
    """只持久化真实 ID、稳定错误与用量；不复制模型输入或回执正文。"""
    usage = get(client, f"/api/runs/{run['id']}/usage")
    return {
        "run_id": run["id"],
        "thread_id": run["thread_id"],
        "status": run["status"],
        "code": run["error_code"],
        "elapsed_ms": usage["elapsed_ms"],
        "wall_ms": round((time.monotonic() - started) * 1000) if started else None,
        "usage": {
            key: usage[key]
            for key in (
                "model_calls",
                "tool_calls",
                "provider_input_tokens",
                "provider_output_tokens",
                "usage_unknown_calls",
                "approval_wait_ms",
            )
        },
        "tool_receipts": [
            {
                "name": t["name"],
                "ok": t["ok"],
                "execution_state": t.get("execution_state"),
                "code": stable_tool_error(t["result"]) if not t["ok"] else None,
            }
            for t in run["tool_calls"]
        ],
    }


def downloaded(client, run, *, name=None, artifact_id=None):
    files = get(client, f"/api/threads/{run['thread_id']}/artifacts")
    selected = next(
        (
            a
            for a in files
            if a["run_id"] == run["id"]
            and (name is None or name == a["display_name"])
            and (artifact_id is None or artifact_id == a["artifact_id"])
        ),
        None,
    )
    if not selected:
        return None, None
    response = client.get(
        f"/api/artifacts/{selected['artifact_id']}", params={"thread_id": run["thread_id"]}
    )
    body = response.raise_for_status().content
    return {
        "id": selected["artifact_id"],
        "name": selected["display_name"],
        "sha256": hashlib.sha256(body).hexdigest(),
    }, body


def run_files(client, directory):
    thread = new_thread(client, "P12 Workspace synthetic")
    uploaded = client.post(
        f"/api/threads/{thread}/files", files={"file": ("numbers.txt", b"7\n8\n9\n")}
    )
    file_id = uploaded.raise_for_status().json()["id"]
    start = time.monotonic()
    run = run_message(client, thread, FILE_PROMPT + file_id)
    artifact, body = downloaded(client, run, name="p12-total.txt")
    expected = ["read_text", "calculate", "write_text"]
    tools = [trace["name"] for trace in run["tool_calls"] if trace["ok"]]
    passed = run["status"] == "SUCCEEDED" and tools == expected and body == b"Total: 24"
    return {
        "status": "MEASURED",
        "passed": passed,
        "result": metadata(client, run, start),
        "artifact": artifact,
        "uploaded_file_id": file_id,
    }


def run_research(client, directory):
    provider = client.app.state.research.provider
    # 保持同一真实 Tavily 配置。保留故意不可达的公开保留域提取结果。
    try:
        client.portal.call(
            provider.extract, "https://docs.python.org/3/library/p12-release-missing-page.html"
        )
    except ResearchError as exc:
        failed_extract = exc.code
    else:
        failed_extract = None
    start = time.monotonic()
    run = run_message(
        client, new_thread(client, "P12 public Python documentation"), RESEARCH_PROMPT
    )
    paths = f"/api/runs/{run['id']}"
    report = get(client, paths + "/research/report")
    tasks = get(client, paths + "/subtasks")
    artifact, data = (
        downloaded(client, run, artifact_id=report["artifact_id"]) if report else (None, None)
    )
    sources = []
    if report and data:
        for source in report["citations"]:
            url = urlsplit(source["url"])
            sources.append(
                {
                    "id": source["id"],
                    "url": url._replace(query="", fragment="").geturl(),
                    "status": source["source_status"],
                    "text_sha256": source["content_sha256"],
                    "marker_in_download": source["id"].encode() in data,
                    "excerpt": source["excerpt"] if url.hostname == "docs.python.org" else None,
                }
            )
    official = [
        item
        for item in sources
        if urlsplit(item["url"]).hostname == "docs.python.org"
        and "/sqlite3.html" in item["url"]
        and item["status"] == "EXTRACTED"
    ]
    passed = (
        run["status"] == "SUCCEEDED"
        and bool(artifact and official)
        and all(item["marker_in_download"] for item in sources)
        and any(
            task["agent_type"] == "research" and task["status"] == "COMPLETED" for task in tasks
        )
    )
    return {
        "status": "MEASURED",
        "passed": passed,
        "provider": "tavily",
        "intentional_unreachable_source": failed_extract,
        "sources": sources,
        "artifact": artifact,
        "result": metadata(client, run, start),
        "tasks": [
            {"id": task["id"], "status": task["status"], "code": task["error_code"]}
            for task in tasks
        ],
    }


class RecordedMemoryEvaluation(Evaluation):
    """复用 P09 的候选、纠正及 Skill 发布流程并补齐 Run 与下载证据。"""

    def __init__(self, client):
        super().__init__(client)
        self.runs = []

    def run(self, text):
        start = time.monotonic()
        run = run_message(self.client, new_thread(self.client, "P12 memory synthetic"), text)
        row = metadata(self.client, run, start)
        self.runs.append(row)
        if run["status"] != "SUCCEEDED":
            raise RuntimeError(run["error_code"])
        artifact, _ = downloaded(self.client, run)
        if artifact:
            row["artifact"] = artifact
        return run, row


def run_lesson(evaluation):
    client = evaluation.client
    first, initial = evaluation.run("实际调用 calculate 计算 17/(8-8)，请如实解释真实工具回执。")
    real_error = any(
        t["name"] == "calculate" and t["result"].startswith("ERROR[CALC_DIV_ZERO]")
        for t in first["tool_calls"]
    )
    if not real_error:
        return {"passed": False, "code": "SOURCE_TOOL_ERROR_NOT_OBSERVED", "source": initial}
    client.post(
        f"/api/runs/{first['id']}/feedback",
        json={
            "rating": "NEGATIVE",
            "confirmed": False,
            "comment": "刚才的除法在检查分母前执行了。先核对分母是否为零，再决定是否可以做除法。",
        },
    ).raise_for_status()
    job = evaluation.job(first["id"], "FAILURE_LESSON")
    if job["status"] != "DONE":
        return {"passed": False, "code": job["error_code"], "source": initial}
    draft = next(
        row for row in get(client, "/api/memory/failure-lessons") if row["run_id"] == first["id"]
    )
    approved = client.post(f"/api/memory/failure-lessons/{draft['id']}/approve")
    memory_id = approved.raise_for_status().json()["memory_id"]
    later, evidence = evaluation.run(
        "做除法计算 13/(7-7)。按已审核教训实际调用工具核对分母，再说明能否做除法。"
    )
    refs = get(client, f"/api/runs/{later['id']}/memory")["references"]
    seen = any(item["id"] == memory_id and item["source_type"] == "LESSON" for item in refs)
    checked = any(
        t["name"] == "calculate" and t["ok"] and t["result"] == "0" for t in later["tool_calls"]
    )
    return {
        "passed": seen and checked,
        "source": initial,
        "next": evidence,
        "lesson_id": memory_id,
        "recalled": seen,
        "verified_zero": checked,
    }


def run_memory(client, directory):
    gold = json.loads((directory / "gold.json").read_text(encoding="utf-8"))
    evaluator = RecordedMemoryEvaluation(client)
    targets = {"declare", "recall-java", "correct", "recall-python", "forget", "after-forget"}
    rows = []
    for case in gold["memory"]:
        if case["id"] in targets:
            try:
                rows.extend(evaluator.memories([case]))
            except RuntimeError as exc:
                rows.append({"case": case["id"], "passed": False, "code": exc.args[0]})
    try:
        skill = evaluator.workflows(gold["workflows"][:2])
    except RuntimeError as exc:
        skill = [{"passed": False, "code": exc.args[0]}]
    try:
        lesson = run_lesson(evaluator)
    except RuntimeError as exc:
        lesson = {"passed": False, "code": exc.args[0]}
    return {
        "status": "MEASURED",
        "dataset_version": gold["version"],
        "memories": rows,
        "skills": skill,
        "lesson": lesson,
        "runs": evaluator.runs,
        "passed": all(row["passed"] for row in [*rows, *skill, lesson]),
    }


def run_document(client, directory):
    base, profile = build_corpus(client, directory)
    thread = new_thread(client, "P12 Meridian verifier")
    link(client, thread, base)
    prompt = (
        "Compare the Meridian beacon code found in meridian.pdf and meridian-notes.md. "
        "Call search_knowledge with query Meridian beacon code, then cite both actual sources with K IDs. "
        "Do not use web sources. Explain the discrepancy in English."
    )
    start = time.monotonic()
    first = run_message(client, thread, prompt)
    first_meta = metadata(client, first, start)
    refs_path = f"/api/runs/{first['id']}/knowledge/evidence"
    refs = get(client, refs_path)
    selected = [
        {
            "id": r["id"],
            "file": r["filename"],
            "pages": r["chunk"]["page_numbers"],
            "section": r["chunk"]["section"],
            "profile": profile,
            "cited": r["cited"],
            "rerank_score": r["rerank_score"],
            "snippet": r["chunk"]["source_text"],
        }
        for r in refs["evidence"]
        if r["cited"]
    ]
    client.put(f"/api/threads/{thread}/knowledge-bases", json={"base_ids": []}).raise_for_status()
    withdrawn_scope = get(client, f"/api/threads/{thread}/knowledge-scope")
    later = run_message(
        client,
        thread,
        "Now access the same two documents again using search_knowledge. State if the sources cannot be retrieved. Do not cite old IDs.",
    )
    later_refs = get(client, f"/api/runs/{later['id']}/knowledge/evidence")
    valid = (
        not refs["invalid_reference_count"]
        and {"meridian.pdf", "meridian-notes.md"} <= {r["file"] for r in selected}
        and any(
            r["file"] == "meridian.pdf"
            and 1 in (r["pages"] or [])
            and "code is indigo" in r["snippet"]
            for r in selected
        )
        and any(
            r["file"] == "meridian-notes.md" and "code is copper" in r["snippet"] for r in selected
        )
        and all(term in (first["answer"] or "").casefold() for term in ("indigo", "copper"))
    )
    isolated = (
        not withdrawn_scope
        and get(client, refs_path) == refs
        and not later_refs["evidence"]
        and any(t["name"] == "search_knowledge" for t in later["tool_calls"])
    )
    return {
        "status": "MEASURED",
        "passed": valid and isolated,
        "result": first_meta,
        "references": selected,
        "revoked": isolated,
        "after_revocation": metadata(client, later),
    }


@contextmanager
def fresh_server(config):
    """真实进程重启，避免测试 EventLoop 复用 SDK 已关闭的客户端。"""
    # 1. 监听端口由 OS 分配，子进程只继承这个本地 socket，不争用宿主服务。
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        fd = listener.fileno()
        environment = {
            **os.environ,
            "RUNTIME_DB_PATH": str(config.runtime_db_path),
            "CHECKPOINT_DB_PATH": str(config.checkpoint_db_path),
            "WORKSPACE_ROOT_PATH": str(config.workspace_root_path),
            "KNOWLEDGE_CHROMA_PATH": str(config.knowledge_chroma_path),
            "HITL_ENABLED": "true",
            "KNOWLEDGE_ENABLED": "false",
            "MEMORY_ENABLED": "false",
            "MCP_CONFIG_PATH": "",
            "TAVILY_API_KEY": "",
            "LOG_LEVEL": "WARNING",
        }
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "minideerflow.main:create_app",
                "--factory",
                "--fd",
                str(fd),
                "--no-access-log",
                "--timeout-graceful-shutdown",
                "5",
            ],
            env=environment,
            pass_fds=(fd,),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=12
        ) as client:

            def healthy():
                if process.poll() is not None:
                    raise RuntimeError("RELEASE_SERVER_EXITED")
                try:
                    response = client.get("/health", timeout=1)
                    return response.is_success or None
                except httpx.TransportError:
                    return None

            wait_for(healthy, timeout=25)
            yield client
    finally:
        # 2. 只终止本次评测创建的进程，普通停机路径首先关闭 Saver 和 DB。
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def run_reliability(config):
    with fresh_server(config) as client:
        thread = new_thread(client, "P12 review synthetic")
        run = run_message(
            client, thread, "实际调用 write_text 创建 p12-approved.txt，正文只写 42。", pause=True
        )
        if run["execution_phase"] != "WAITING_APPROVAL":
            return {"status": "MEASURED", "passed": False, "result": metadata(client, run)}
        approval = get(client, f"/api/runs/{run['id']}/approval")
        before = len(get(client, f"/api/threads/{thread}/artifacts"))
        sse = client.get(f"/api/runs/{run['id']}/events").status_code
    with fresh_server(config) as client:
        same = get(client, f"/api/runs/{run['id']}/approval")["id"] == approval["id"]
        path = f"/api/runs/{run['id']}/approval/{approval['id']}/decide"
        body = {"expected_revision": approval["revision"], "decisions": [{"type": "approve"}]}
        client.post(path, json=body).raise_for_status()
        final = wait_run(client, run["id"])
        duplicate = client.post(path, json=body)
        repeated = duplicate.is_success and duplicate.json().get("queued") is True
        artifact, data = downloaded(client, final, name="p12-approved.txt")
        count = len(get(client, f"/api/threads/{thread}/artifacts"))
        reject_thread = new_thread(client, "P12 rejected synthetic")
        reject = run_message(
            client,
            reject_thread,
            "实际调用 write_text 创建 p12-reject.txt，正文只写 7。若人工拒绝则不要重试。",
            pause=True,
        )
        no_rejected_write = False
        if reject["execution_phase"] == "WAITING_APPROVAL":
            review = get(client, f"/api/runs/{reject['id']}/approval")
            client.post(
                f"/api/runs/{reject['id']}/approval/{review['id']}/decide",
                json={
                    "expected_revision": review["revision"],
                    "decisions": [{"type": "reject"}],
                },
            ).raise_for_status()
            reject = wait_run(client, reject["id"])
            no_rejected_write = not get(client, f"/api/threads/{reject_thread}/artifacts") and any(
                t.get("execution_state") == "REJECTED" for t in reject["tool_calls"]
            )
        passed = (
            before == 0
            and same
            and sse == 204
            and final["status"] == "SUCCEEDED"
            and duplicate.is_success
            and not repeated
            and count == 1
            and data == b"42"
            and no_rejected_write
        )
        return {
            "status": "MEASURED",
            "passed": passed,
            "before": before,
            "after": count,
            "approval_id": approval["id"],
            "same_approval_after_restart": same,
            "duplicate_enqueued": repeated,
            "duplicate_http_status": duplicate.status_code,
            "pause_event_status": sse,
            "artifact": artifact,
            "result": metadata(client, final),
            "reject": metadata(client, reject),
            "rejected_without_writing": no_rejected_write,
        }
