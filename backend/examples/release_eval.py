"""在隔离服务中运行定版评测。真实模型与 Tavily 套件会消耗已配置额度。"""

import argparse
import hashlib
import json
import logging
import platform
import re
import subprocess
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from release_workflows import (
    run_document,
    run_files,
    run_memory,
    run_reliability,
    run_research,
)
from retrieval_eval import (
    _run_agent_case,
    baseline_agent,
    build_corpus,
    locate_gold,
    retrieval_benchmark,
    summarize,
)

from minideerflow.config import get_settings
from minideerflow.knowledge.embedding import embedding_configured
from minideerflow.main import create_app
from minideerflow.runtime import runner

BACKEND = Path(__file__).resolve().parents[1]
FIXTURES = BACKEND / "tests/fixtures/release_eval"
SUITES = ("rag", "research", "document", "files", "memory", "reliability")
FROZEN_SHA = "223b7dbfdbe53eb0da361ffb13ac7587c680fad59e9097bd91d1db8b98766802"
_VARIATION = re.compile(r"(?<=\d)\s*(?=[a-z])")
_CITATION = re.compile(r"\[K:[^\]\r\n]+\]")
_INSUFFICIENT = re.compile(
    r"insufficient|unknown|cannot (?:determine|establish|provide|find)|"
    r"not (?:specified|documented|recorded|listed|available|found|given)|"
    r"no (?:evidence|document(?:ed)?|official serial|serial number|record)"
)
_CONFLICT = re.compile(r"conflict|contradic|disagree|inconsisten|differ|no (?:single|precedence)")


def dataset_sha(directory):
    """同时覆盖冻结问题和索引原文，排序与拼接规则固定。"""
    hasher = hashlib.sha256()
    for path in sorted(directory.iterdir()):
        if path.suffix in {".json", ".md", ".pdf", ".txt"}:
            hasher.update(path.name.encode() + b"\0" + path.read_bytes())
    return hasher.hexdigest()


def normalized(value):
    value = unicodedata.normalize("NFKC", _CITATION.sub(" ", value)).casefold()
    value = re.sub(r"[\-‐‑–—·]", " ", value)
    value = re.sub(r"(?<!\d)(\d+),(\d{3})(?!\d)", r"\1\2", value)
    value = re.sub(r"[^\w./\s]", " ", value)
    return " ".join(_VARIATION.sub(" ", value).split())


def score_answer(case, answer):
    """对冻结允许词形、等值单位和结论做规则核对，引用覆盖仍由实际 evidence 决定。"""
    answer = normalized(answer)
    if case["outcome"] == "insufficient":
        return bool(_INSUFFICIENT.search(answer))
    if case["outcome"] == "conflict" and not _CONFLICT.search(answer):
        return False
    return all(
        any(
            re.search(r"(?<![\w.])" + re.escape(normalized(alias)) + r"(?![\w]|\.\d)", answer)
            for alias in slot
        )
        for slot in case["answer_slots"]
    )


def isolate(settings, root, suite):
    """只在独立目录创建 Runtime、Saver、Workspace 和派生索引。"""
    return settings.model_copy(
        update={
            "runtime_db_path": root / "runtime.sqlite3",
            "checkpoint_db_path": root / "saver.sqlite3",
            "workspace_root_path": root / "workspace",
            "knowledge_chroma_path": root / "chroma",
            "knowledge_enabled": suite in {"rag", "document"},
            "knowledge_hybrid_enabled": True,
            "knowledge_retrieval_candidates": 20,
            "hitl_enabled": suite == "reliability",
            "memory_enabled": suite == "memory",
            "experience_learning_enabled": suite == "memory",
            "tavily_api_key": settings.tavily_api_key if suite == "research" else None,
            "mcp_config_path": None,
            "log_level": "WARNING",
        }
    )


def run_rag(client, directory):
    """一次正式索引，四路检索及两路新会话的真实模型问答。"""
    gold = json.loads((directory / "gold.json").read_bytes())
    if directory.resolve() == FIXTURES.resolve() and dataset_sha(directory) != FROZEN_SHA:
        raise ValueError("RELEASE_DATASET_CHANGED")
    items = gold["questions"]
    status = client.get("/api/knowledge/status").raise_for_status().json()
    if not status["rerank_available"] or not client.app.state.knowledge.search_available:
        return {"status": "BLOCKED", "code": "RETRIEVAL_NOT_INITIALIZED"}
    base, profile = build_corpus(client, directory)
    locations = locate_gold(client, items)
    searches = retrieval_benchmark(client, base, items, locations)
    agents = []
    for label in ("one_search", "agentic"):
        override = (
            patch.object(runner, "build_lead_agent", baseline_agent)
            if label == "one_search"
            else nullcontext()
        )
        with override, ThreadPoolExecutor(max_workers=2) as pool:
            pending = [
                pool.submit(
                    _run_agent_case,
                    client,
                    base,
                    item,
                    locations[item["id"]],
                    label,
                    scorer=score_answer,
                )
                for item in items
            ]
            for item, task in zip(items, pending, strict=True):
                try:
                    agents.append(task.result())
                except Exception as exc:  # noqa: BLE001 - 一题传输失败也要进入分母。
                    agents.append(
                        {
                            "question": item["id"],
                            "group": item["group"],
                            "strategy": label,
                            "status": "EVAL_REQUEST_FAILED",
                            "error_code": type(exc).__name__,
                            "correct": False,
                            "supported_correct": False,
                        }
                    )
    return {
        "status": "MEASURED",
        "dataset_version": gold["version"],
        "scorer_version": gold["scorer_version"],
        "embedding_profile": profile,
        "summary": summarize(searches, agents),
        "retrieval_rows": searches,
        "agent_rows": agents,
    }


def unavailable(settings, suite):
    if not (
        settings.model_name
        and settings.model_api_key
        and settings.model_api_key.get_secret_value().strip()
    ):
        return "MODEL_NOT_CONFIGURED"
    if suite in {"rag", "document"} and not (
        embedding_configured(settings) and settings.rerank_model
    ):
        return "RETRIEVAL_NOT_CONFIGURED"
    if suite == "memory" and not embedding_configured(settings):
        return "EMBEDDING_NOT_CONFIGURED"
    if suite == "research" and not (
        settings.tavily_api_key and settings.tavily_api_key.get_secret_value().strip()
    ):
        return "TAVILY_NOT_CONFIGURED"
    return None


def write_json(path, result):
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def git_identity():
    """只保存 Git revision 和 dirty 标志，省略变更路径及内容。"""

    def run(*args):
        return subprocess.check_output(["git", "-C", str(BACKEND), *args], text=True).strip()

    return {
        "git_sha": run("rev-parse", "HEAD"),
        "worktree_dirty": bool(run("status", "--porcelain")),
    }


def execute(suite, directory, output):
    settings = get_settings()
    run_id = str(uuid4())
    destination = output.resolve() / run_id
    destination.mkdir(parents=True, exist_ok=False)
    manifest = {
        "run_id": run_id,
        "suite": suite,
        **git_identity(),
        "started_at": datetime.now(UTC).isoformat(),
        "python": platform.python_version(),
        "machine": platform.machine(),
        "chat_model": settings.model_name,
        "embedding_model": settings.embedding_model
        if suite in {"rag", "document", "memory"}
        else None,
        "reranker_model": settings.rerank_model if suite in {"rag", "document"} else None,
        "dataset_sha": (
            dataset_sha(directory)
            if suite in {"rag", "document", "memory"}
            else hashlib.sha256(
                Path(__file__).with_name("release_workflows.py").read_bytes()
            ).hexdigest()
        ),
        "config": {
            "candidate_limit": 20,
            "top_k": 5,
            "run_timeout_seconds": settings.run_timeout_seconds,
            "knowledge_hybrid": suite in {"rag", "document"},
            "memory": suite == "memory",
            "hitl": suite == "reliability",
            "public_web": suite == "research",
        },
        "provider_usage": "authoritative_when_present",
        "mode": "actual_providers",
    }
    write_json(destination / "manifest.json", manifest)
    error = unavailable(settings, suite)
    if error:
        result = {"status": "NOT_RUN_EXTERNAL_DEPENDENCY", "code": error}
    else:
        try:
            with TemporaryDirectory(prefix="minideerflow-release-") as tmp:
                config = isolate(settings, Path(tmp).resolve(), suite)
                with patch("minideerflow.main.get_settings", return_value=config):
                    result = run_configured(suite, directory, config)
        except Exception as exc:  # noqa: BLE001 - 结果只留异常分类，不回显 Provider 正文或路径。
            if (
                isinstance(exc, RuntimeError)
                and exc.args
                and re.fullmatch(r"[A-Z][A-Z0-9_]{2,63}", str(exc.args[0]))
            ):
                code = str(exc.args[0])
            else:
                code = type(exc).__name__
            result = {"status": "BLOCKED", "code": code}
            logging.getLogger("minideerflow").warning("Release validation stopped: %s", code)
    rows = {key: result.pop(key) for key in ("retrieval_rows", "agent_rows") if key in result}
    if rows:
        write_json(destination / "cases.json", rows)
    write_json(destination / "summary.json", result)
    print(json.dumps({"run_id": run_id, "suite": suite, "status": result["status"]}), flush=True)
    return result


def run_configured(suite, directory, config):
    if suite == "reliability":
        return run_reliability(config)
    operations = {
        "rag": run_rag,
        "research": run_research,
        "document": run_document,
        "files": run_files,
        "memory": run_memory,
    }
    with TestClient(create_app()) as client:
        return operations[suite](client, directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=(*SUITES, "all"), required=True)
    parser.add_argument("--dataset", type=Path, help="选择本地合成/公开资料目录，默认使用冻结样本")
    parser.add_argument("--output", type=Path, default=BACKEND / "data/release-eval")
    args = parser.parse_args()
    selected = SUITES if args.suite == "all" else (args.suite,)
    defaults = {
        "document": BACKEND / "tests/fixtures/knowledge",
        "memory": BACKEND / "tests/fixtures/memory",
    }
    runs = [
        execute(suite, args.dataset or defaults.get(suite, FIXTURES), args.output)
        for suite in selected
    ]
    return 0 if all(run["status"] == "MEASURED" for run in runs) else 2


if __name__ == "__main__":
    raise SystemExit(main())
