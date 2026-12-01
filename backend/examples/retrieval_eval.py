"""在同一隔离索引上用真实模型评估 P10 的四路检索和两路问答。"""

import argparse
import hashlib
import json
import re
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from functools import partial
from math import log2
from pathlib import Path
from statistics import mean
from unittest.mock import patch

from fastapi.testclient import TestClient

from minideerflow.config import get_settings
from minideerflow.knowledge.embedding import embedding_configured
from minideerflow.knowledge.models import KnowledgeError
from minideerflow.main import create_app
from minideerflow.runtime import runner

DATASET = Path(__file__).resolve().parents[1] / "tests/fixtures/knowledge_p10"
STRATEGIES = {
    "dense5": (False, False),
    "dense20_rerank5": (False, True),
    "hybrid5": (True, False),
    "hybrid20_rerank5": (True, True),
}
_MARKER = re.compile(r"\[K:([^\]\r\n]*)\]")
_INSUFFICIENT = re.compile(
    r"insufficient|no (?:information|document|evidence|mention|record|source)|"
    r"not (?:documented|specified|mentioned|stated|provided|identified|available|contain|include|give)|"
    r"(?:cannot|can't|unable to) (?:determine|identify|establish|find)|unknown",
    re.IGNORECASE,
)
_CONFLICT = re.compile(
    r"conflict|disagree|discrepanc|inconsisten|do not agree|differ|not agree", re.IGNORECASE
)


def wait_for(check, timeout=120):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result is not None:
            return result
        time.sleep(0.12)
    raise TimeoutError("Evaluation did not reach a terminal state")


def new_thread(client, title):
    return client.post("/api/threads", json={"title": title}).raise_for_status().json()["id"]


def link(client, thread, library):
    client.put(
        f"/api/threads/{thread}/knowledge-bases", json={"base_ids": [library]}
    ).raise_for_status()


def build_corpus(client, dataset, *, name=None, documents=None):
    """建立一次真实索引，所有评估运行共用同一个显式关联库。"""
    source = new_thread(client, f"Corpus · {name}" if name else "P10 synthetic corpus")
    base = (
        client.post("/api/knowledge-bases", json={"name": name or "P10 gold"})
        .raise_for_status()
        .json()["id"]
    )
    profile = None
    for file in sorted(dataset.iterdir()):
        if (
            file.suffix not in {".md", ".pdf"}
            or documents is not None
            and file.name not in documents
        ):
            continue
        upload = client.post(
            f"/api/threads/{source}/files", files={"file": (file.name, file.read_bytes())}
        )
        file_id = upload.raise_for_status().json()["id"]
        client.post(f"/api/threads/{source}/documents/{file_id}/index").raise_for_status()

        def indexed(fid=file_id):
            items = client.get(f"/api/threads/{source}/documents").raise_for_status().json()
            return next(
                (
                    row
                    for row in items
                    if row["file_id"] == fid and row["latest"]["status"] in {"READY", "FAILED"}
                ),
                None,
            )

        record = wait_for(indexed)
        if not record["active"]:
            raise RuntimeError(record["latest"]["error_code"])
        if profile and profile != record["active"]["embedding_profile"]:
            raise RuntimeError("Corpus embedding profile changed")
        profile = record["active"]["embedding_profile"]
        client.post(
            f"/api/knowledge-bases/{base}/documents",
            json={
                "document_id": record["id"],
                "source_thread_id": source,
            },
        ).raise_for_status()
    return base, profile


def _matches(fact, row):
    return (
        row["filename"] == fact["file"]
        and fact["text"] in row["source_text"]
        and ("section" not in fact or row["section"] == fact["section"])
        and ("page" not in fact or fact["page"] in (row["pages"] or ()))
    )


def locate_gold(client, questions):
    """将预先冻结的文件、页/章节、字面事实映射到本次索引的真实 chunk。"""

    async def chunks():
        async with client.app.state.database.transaction() as conn:
            rows = await conn.execute_fetchall("""SELECT c.id,c.source_text,c.section,c.page_numbers,f.display_name
                FROM knowledge_chunks c JOIN knowledge_documents d ON d.active_version_id=c.version_id
                JOIN files f ON f.id=d.file_id""")
            return [
                dict(row)
                | {"filename": row["display_name"], "pages": json.loads(row["page_numbers"])}
                for row in rows
            ]

    indexed = client.portal.call(chunks)
    mapping = {}
    for item in questions:
        groups = [
            {row["id"] for row in indexed if _matches(fact, row)} for fact in item["required"]
        ]
        if not all(groups):
            raise ValueError(f"Gold location missing: {item['id']}")
        mapping[item["id"]] = groups
    return mapping


def retrieval_scores(groups, ranked, candidates):
    found = sum(bool(set(ranked) & group) for group in groups)
    rel = [int(any(key in group for group in groups)) for key in ranked]
    ideal = sum(1 / log2(rank + 2) for rank in range(min(5, len(groups))))
    return {
        "required": len(groups),
        "found": found,
        "recall5": found / len(groups) if groups else None,
        "mrr5": next((1 / rank for rank, value in enumerate(rel, 1) if value), 0.0)
        if groups
        else None,
        "ndcg5": sum(value / log2(rank + 2) for rank, value in enumerate(rel)) / ideal
        if ideal
        else None,
        "candidate_recall20": sum(bool(set(candidates) & group) for group in groups) / len(groups)
        if groups
        else None,
        "all_required": found == len(groups) if groups else None,
    }


def retrieval_benchmark(client, base, questions, gold):
    consumer = new_thread(client, "P10 retrieval measurement")
    link(client, consumer, base)
    service = client.app.state.knowledge
    results = []
    for item in questions:
        requests = {}
        timings = {}
        for key, strategy in STRATEGIES.items():
            start = time.monotonic()
            try:
                call = partial(
                    service.retrieve, consumer, None, item["question"], 5, strategy=strategy
                )
                requests[key] = client.portal.call(call)
            except KnowledgeError as exc:
                requests[key] = exc.code
            finally:
                timings[key] = round((time.monotonic() - start) * 1000, 2)
        for key, result in requests.items():
            candidate_key = "dense20_rerank5" if key.startswith("dense") else key
            candidate_result = requests[candidate_key]
            candidates = (
                candidate_result.candidate_ids if not isinstance(candidate_result, str) else []
            )
            diagnostics = (
                result.diagnostics.model_dump()
                if not isinstance(result, str)
                else {"degraded_reasons": [result]}
            )
            hits = [hit.chunk.id for hit in result.hits] if not isinstance(result, str) else []
            results.append(
                {
                    "question": item["id"],
                    "group": item["group"],
                    "strategy": key,
                    **retrieval_scores(gold[item["id"]], hits, candidates),
                    "hits": hits,
                    "wall_ms": timings[key],
                    "diagnostics": diagnostics,
                }
            )
    return results


def baseline_agent(model, tools, checkpointer, **kwargs):
    """复用生产图的同一装配函数，只限制评测基线路径的工具和提示。"""
    kwargs["prompt_suffix"] = (
        " This evaluation baseline must call search_knowledge exactly once with top_k=5. "
        "Answer using the returned snippets; if evidence is incomplete say so; cite actual K IDs."
    )
    return BUILD_LEAD(
        model,
        [tool for tool in tools if tool.name == "search_knowledge"],
        checkpointer,
        **kwargs,
    )


BUILD_LEAD = runner.build_lead_agent


def _literal_answer(item, answer):
    if item["outcome"] == "insufficient":
        return bool(_INSUFFICIENT.search(answer))
    facts_match = all(
        re.search(r"(?<!\w)" + re.escape(token) + r"(?!\w)", answer, re.IGNORECASE)
        for token in item["terms"]
    )
    return facts_match and (item["outcome"] != "conflict" or bool(_CONFLICT.search(answer)))


def _run_agent_case(client, base, item, groups, label, *, scorer=_literal_answer):
    thread = new_thread(client, f"P10 {label} {item['id']}")
    link(client, thread, base)
    message = (
        item["question"] + " Use only the attached knowledge base. Cite current-run K references. "
        "If a requested fact is not documented, state that there is insufficient evidence. Answer in English."
    )
    start = time.monotonic()
    accepted = (
        client.post(f"/api/threads/{thread}/runs", json={"message": message})
        .raise_for_status()
        .json()
    )
    path = f"/api/runs/{accepted['run_id']}"

    def terminal():
        run = client.get(path).raise_for_status().json()
        return run if run["status"] not in {"CREATED", "RUNNING"} else None

    try:
        final = wait_for(terminal)
    except TimeoutError:
        client.post(path + "/cancel")
        return {
            "question": item["id"],
            "strategy": label,
            "group": item["group"],
            "status": "EVAL_TIMEOUT",
            "run_id": accepted["run_id"],
            "correct": False,
            "supported_correct": False,
            "elapsed_ms": round((time.monotonic() - start) * 1000, 2),
        }
    elapsed = round((time.monotonic() - start) * 1000, 2)
    refs = client.get(path + "/knowledge/evidence").raise_for_status().json()
    usage = client.get(path + "/usage").raise_for_status().json()
    calls = final["tool_calls"]
    citations = [row for row in refs["evidence"] if row["cited"]]
    cited_chunks = {row["chunk"]["id"] for row in citations}
    covered = sum(bool(group & cited_chunks) for group in groups)
    answer = final["answer"] or ""
    correct = final["status"] == "SUCCEEDED" and scorer(item, answer)
    search_count = sum(call["name"] == "search_knowledge" for call in calls)
    first_hits = set()
    after_grade_hits = set()
    assessments = []
    reasons = []
    for call in calls:
        if not call["ok"]:
            reasons.append(call["result"].split(":", 1)[0])
            continue
        # 某些长回执只保留安全的外部引用，评测保留 Run 并注明该步骤无法拆解。
        if call["name"] not in {"search_knowledge", "assess_knowledge_evidence"}:
            continue
        try:
            returned = json.loads(call["result"])
            if call["name"] == "search_knowledge":
                ids = {row["chunk_id"] for row in returned["hits"]}
                reasons.extend(returned["retrieval"]["degraded_reasons"])
                target = after_grade_hits if assessments else first_hits
                target.update(ids)
            else:
                assessments.append(returned["verdict"])
        except (ValueError, KeyError, TypeError):
            reasons.append("TRACE_PAYLOAD_UNAVAILABLE")
    new_gold = sum(
        bool(group & after_grade_hits) and not bool(group & first_hits) for group in groups
    )
    return {
        "question": item["id"],
        "group": item["group"],
        "strategy": label,
        "status": final["status"],
        "run_id": final["id"],
        "error_code": final["error_code"],
        "correct": bool(correct),
        "supported_correct": bool(
            correct and covered == len(groups) and not refs["invalid_reference_count"]
        ),
        "search_calls": search_count,
        "model_calls": usage["model_calls"],
        "tool_calls": usage["tool_calls"],
        "elapsed_ms": elapsed,
        "tokens_in": usage["provider_input_tokens"],
        "tokens_out": usage["provider_output_tokens"],
        "invalid_citations": refs["invalid_reference_count"],
        "citation_markers": len(_MARKER.findall(answer)),
        "required": len(groups),
        "covered": covered,
        "assessments": assessments,
        "new_gold_after_assessment": new_gold,
        "degraded": reasons,
        "baseline_protocol_ok": search_count == 1 if label == "one_search" else None,
        "answer": answer,
        "cited_sources": [
            {
                "id": row["id"],
                "chunk_id": row["chunk"]["id"],
                "file": row["filename"],
                "section": row["chunk"]["section"],
                "pages": row["chunk"]["page_numbers"],
                "text": row["chunk"]["source_text"],
            }
            for row in citations
        ],
    }


def agent_benchmark(client, base, questions, gold, label):
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(_run_agent_case, client, base, item, gold[item["id"]], label)
            for item in questions
        ]
        return [future.result() for future in futures]


def _mean(rows, key):
    values = [row[key] for row in rows if row.get(key) is not None]
    return round(mean(values), 4) if values else None


def summarize(retrieval, agents):
    variants = defaultdict(list)
    for row in retrieval:
        for group in ("all", row["group"]):
            variants[(row["strategy"], group)].append(row)
    search_summary = {}
    for (strategy, group), rows in variants.items():
        expected = sum(row["required"] for row in rows)
        values = {
            key: _mean(rows, key)
            for key in ("recall5", "mrr5", "ndcg5", "candidate_recall20", "all_required")
        }
        values["micro_recall5"] = sum(row["found"] for row in rows) / expected if expected else None
        values["questions"] = len(rows)
        values["degraded_or_error"] = sum(
            bool(row["diagnostics"]["degraded_reasons"]) for row in rows
        )
        stages = ("embedding", "dense", "lexical", "rerank", "total")
        values["mean_ms"] = {
            key: _mean([row["diagnostics"].get("elapsed_ms", {}) for row in rows], key)
            for key in stages
        }
        search_summary.setdefault(strategy, {})[group] = values
    agent_summary = {}
    for label in ("one_search", "agentic"):
        selected = [row for row in agents if row["strategy"] == label]
        if not selected:
            continue
        for group in ("all", *sorted({row["group"] for row in selected})):
            rows = [row for row in selected if group == "all" or row["group"] == group]
            if not rows:
                continue
            markers = sum(row.get("citation_markers", 0) for row in rows)
            invalid = sum(row.get("invalid_citations", 0) for row in rows)
            agent_summary.setdefault(label, {})[group] = {
                "questions": len(rows),
                "failed_run_count": sum(row["status"] != "SUCCEEDED" for row in rows),
                "correct": sum(row["correct"] for row in rows),
                "supported_correct": sum(row["supported_correct"] for row in rows),
                "valid_citation_markers": markers - invalid,
                "citation_markers": markers,
                "baseline_protocol_ok": sum(
                    row.get("baseline_protocol_ok") is True for row in rows
                ),
                "assessed_runs": sum(bool(row.get("assessments")) for row in rows),
                "gained_gold_runs": sum(
                    row.get("new_gold_after_assessment", 0) > 0 for row in rows
                ),
                "mean": {
                    key: _mean(rows, key)
                    for key in (
                        "elapsed_ms",
                        "model_calls",
                        "tool_calls",
                        "search_calls",
                        "tokens_in",
                        "tokens_out",
                    )
                },
            }
    return {"retrieval": search_summary, "agent": agent_summary}


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--dataset", type=Path, default=DATASET)
    args.add_argument("--layer", choices=("both", "retrieval", "agent"), default="both")
    args.add_argument(
        "--output", type=Path, default=Path(__file__).resolve().parents[1] / "data/p10-eval.json"
    )
    options = args.parse_args()
    settings = get_settings()
    if not (
        embedding_configured(settings)
        and settings.rerank_model
        and (options.layer == "retrieval" or settings.model_name and settings.model_api_key)
    ):
        print("NOT_RUN_EXTERNAL_DEPENDENCY")
        return
    gold_bytes = (options.dataset / "gold.json").read_bytes()
    data = json.loads(gold_bytes)
    questions = data["questions"]
    agents = []
    retrieval = []
    with tempfile.TemporaryDirectory(prefix="p10-eval-") as directory:
        root = Path(directory).resolve()
        settings = settings.model_copy(
            update={
                "knowledge_enabled": True,
                "knowledge_hybrid_enabled": True,
                "knowledge_retrieval_candidates": 20,
                "memory_enabled": False,
                "experience_learning_enabled": False,
                "tavily_api_key": None,
                "mcp_config_path": None,
                "runtime_db_path": root / "runtime.sqlite3",
                "checkpoint_db_path": root / "checkpoints.sqlite3",
                "workspace_root_path": root / "files",
                "knowledge_chroma_path": root / "chroma",
            }
        )
        with patch("minideerflow.main.get_settings", return_value=settings):
            with TestClient(create_app()) as client:
                status = client.get("/api/knowledge/status").raise_for_status().json()
                if not status["rerank_available"]:
                    raise RuntimeError("Configured reranker is unavailable")
                base, profile = build_corpus(client, options.dataset)
                mapping = locate_gold(client, questions)
                if options.layer in {"both", "retrieval"}:
                    retrieval = retrieval_benchmark(client, base, questions, mapping)
                    print(
                        json.dumps({"retrieval_cases": len(retrieval), "profile": profile}),
                        flush=True,
                    )
            if options.layer in {"both", "agent"}:
                for label in ("one_search", "agentic"):
                    override = (
                        patch.object(runner, "build_lead_agent", baseline_agent)
                        if label == "one_search"
                        else nullcontext()
                    )
                    with override, TestClient(create_app()) as client:
                        agents.extend(agent_benchmark(client, base, questions, mapping, label))
                    print(json.dumps({"completed": label, "runs": len(questions)}), flush=True)
    summary = summarize(retrieval, agents)
    report = {
        "dataset": data["version"],
        "gold_sha256": hashlib.sha256(gold_bytes).hexdigest(),
        "chat_model": settings.model_name,
        "embedding_model": settings.embedding_model,
        "embedding_profile": profile,
        "reranker_model": settings.rerank_model,
        "candidate_limit": 20,
        "top_k": 5,
        "rrf_k": 60,
        "summary": summary,
        "retrieval_rows": retrieval,
        "agent_rows": agents,
    }
    options.output.parent.mkdir(parents=True, exist_ok=True)
    options.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps({"output": str(options.output), "summary": summary}, ensure_ascii=False),
        flush=True,
    )


if __name__ == "__main__":
    main()
