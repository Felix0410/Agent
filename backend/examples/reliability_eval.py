"""P11 确定性入口及固定 P10 金标上的真实模型小样本对照。"""

import argparse
import hashlib
import json
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient
from retrieval_eval import (
    DATASET,
    _run_agent_case,
    build_corpus,
    locate_gold,
)

from minideerflow.config import get_settings
from minideerflow.knowledge.embedding import embedding_configured
from minideerflow.main import create_app
from minideerflow.runtime import runner

GOLD_IDS = frozenset({"E1", "S1", "M1", "U1"})
NEW_PROMPT = (
    "For a single fact, search once first and answer directly if supported. "
    "Avoid repeating list/read/delegation when evidence already supports the answer. "
    "If evidence is insufficient or conflicting, say so. "
)
P10_PROMPT = "If evidence is insufficient or conflicting, say so. Simple facts need no assessment. "
BUILD = runner.build_lead_agent


def p10_prompt(model, tools, checkpointer, **kwargs):
    """只替换对照 Lead 提示片段，向量、重排、工具和 Provider 使用同一配置。"""
    prompt = kwargs["prompt_suffix"]
    if prompt.count(NEW_PROMPT) != 1:
        raise ValueError("P11 prompt excerpt drifted")
    kwargs["prompt_suffix"] = prompt.replace(NEW_PROMPT, P10_PROMPT, 1)
    return BUILD(model, tools, checkpointer, **kwargs)


def compact(rows):
    """保留真实错误码、证据覆盖、补查及成本，不以调用数替代正确性。"""
    fields = (
        "question",
        "status",
        "error_code",
        "correct",
        "supported_correct",
        "required",
        "covered",
        "search_calls",
        "assessments",
        "new_gold_after_assessment",
        "degraded",
        "invalid_citations",
        "model_calls",
        "tool_calls",
        "elapsed_ms",
        "tokens_in",
        "tokens_out",
        "answer",
    )
    return {
        "supported_correct": sum(row["supported_correct"] for row in rows),
        "cases": len(rows),
        "mean_seconds": round(mean(row["elapsed_ms"] for row in rows) / 1000, 3),
        "rows": [{key: row.get(key) for key in fields} for row in rows],
    }


def compare_gold(question_ids=GOLD_IDS):
    """在同一隔离知识库执行冻结子集，逐题记录两个实际模型运行结果。"""
    settings = get_settings()
    if not (
        settings.model_name
        and settings.model_api_key
        and embedding_configured(settings)
        and settings.rerank_model
    ):
        print("NOT_RUN_EXTERNAL_DEPENDENCY")
        return
    frozen = (DATASET / "gold.json").read_bytes()
    gold = json.loads(frozen)
    items = [item for item in gold["questions"] if item["id"] in question_ids]
    if len(items) != len(question_ids):
        raise ValueError("P10 gold subset changed")
    # 1. 索引同一冻结语料。显式屏蔽其它外部工具及用户目录。
    with TemporaryDirectory(prefix="p11-gold-") as directory:
        root = Path(directory).resolve()
        config = settings.model_copy(
            update={
                "knowledge_enabled": True,
                "knowledge_hybrid_enabled": True,
                "knowledge_retrieval_candidates": 20,
                "hitl_enabled": False,
                "memory_enabled": False,
                "experience_learning_enabled": False,
                "tavily_api_key": None,
                "mcp_config_path": None,
                "log_level": "WARNING",
                "runtime_db_path": root / "runtime.db",
                "checkpoint_db_path": root / "checkpointer.db",
                "workspace_root_path": root / "workspace",
                "knowledge_chroma_path": root / "chroma",
            }
        )
        outcomes = {}
        with patch("minideerflow.main.get_settings", return_value=config):
            app = create_app()
            with TestClient(app) as client:
                status = client.get("/api/knowledge/status").raise_for_status().json()
                if not status["rerank_available"]:
                    print("NOT_RUN_EXTERNAL_DEPENDENCY")
                    return
                base_id, profile = build_corpus(client, DATASET)
                locations = locate_gold(client, items)
                # 2. 每题两个独立 Thread，保留检索原始引用和模型真实用量的验证结果。
                for label in ("p10_lead_prompt", "p11_lead_prompt"):
                    override = (
                        patch.object(runner, "build_lead_agent", p10_prompt)
                        if label == "p10_lead_prompt"
                        else nullcontext()
                    )
                    with override:
                        rows = [
                            _run_agent_case(client, base_id, item, locations[item["id"]], label)
                            for item in items
                        ]
                    outcomes[label] = compact(rows)
        print(
            json.dumps(
                {
                    "gold_version": gold["version"],
                    "gold_sha256": hashlib.sha256(frozen).hexdigest(),
                    "embedding_profile": profile,
                    "chat_model": config.model_name,
                    "embedding_model": config.embedding_model,
                    "reranker_model": config.rerank_model,
                    "comparison": outcomes,
                },
                ensure_ascii=False,
                indent=2,
            )
        )


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument(
        "--gold", action="store_true", help="运行实际 ChatModel、Embedding 和 Rerank 对照"
    )
    args.add_argument("--question", choices=sorted(GOLD_IDS), help="复核固定子集中的单题")
    options = args.parse_args()
    if options.gold:
        compare_gold({options.question} if options.question else GOLD_IDS)
    else:
        backend = Path(__file__).resolve().parents[1]
        checks = [
            "test_loop_detection.py",
            "test_hitl.py",
            "test_hitl_recovery.py",
            "test_hitl_idempotency.py",
            "test_hitl_streaming.py",
            "test_failure_lessons.py",
            "test_p11_reliability_e2e.py",
            "test_experience_e2e.py",
        ]
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-v", *(f"tests/{test}" for test in checks)],
            cwd=backend,
            check=False,
        ).returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
