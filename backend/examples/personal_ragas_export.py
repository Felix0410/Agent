"""在运行时依赖中采集合成题的真实模型输入与工具回执。"""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime
from functools import partial
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from fastapi.testclient import TestClient
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from personal_demo import FIXED_TIME, finished, preference, setup_settings
from release_workflows import get, run_message
from retrieval_eval import build_corpus, link, locate_gold, new_thread, retrieval_scores

import minideerflow.main as application
from minideerflow.agents.summarization import summary_configuration
from minideerflow.core import model as chat_models
from minideerflow.runtime import repository, runner

FIXTURES = Path(__file__).resolve().parents[1] / "tests/fixtures"
DATASETS = {
    "personal-rag-gold-1": FIXTURES / "personal_rag_gold_1",
    "personal-rag-gold-2": FIXTURES / "personal_rag_gold_2",
    "personal-rag-gold-3": FIXTURES / "personal_rag_gold_3",
}
DATASET = DATASETS["personal-rag-gold-1"]
DOCS = {"search_knowledge", "list_knowledge_documents", "assess_knowledge_evidence"}
SOURCES = {"search_knowledge", "search_history", "list_schedules"}
STRATEGIES = {"D0": (False, False), "D1": (True, False), "D2": (True, True)}
DOCUMENT_GROUPS = (*STRATEGIES, "D3", "D4")
PERSONAL_GROUPS = ("P0", "P1", "P2")
DOCUMENT_CATEGORIES = {"exact", "semantic", "single", "cross"}


def groups_for(case):
    """按评测业务类型分组，题号不承载调度语义。"""
    return DOCUMENT_GROUPS if case["group"] in DOCUMENT_CATEGORIES else PERSONAL_GROUPS


def write_json(path, value):
    """原子写入独立样本，断点时保留已有结果。"""
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2))
    temp.replace(path)


def frozen_dataset(dataset=DATASET):
    """逐文件校验所选版本，保持原始仓库金标可独立复跑。"""
    manifest = json.loads((dataset / "manifest.json").read_text())
    for name, expected in manifest["asset_sha256"].items():
        assert hashlib.sha256((dataset / name).read_bytes()).hexdigest() == expected, name
    return manifest, json.loads((dataset / "gold.json").read_text())


def evidence_rows(name, content):
    if name not in SOURCES or not isinstance(content, str):
        return []
    try:
        value = json.loads(content)
        if name == "search_history":
            return [("H:" + row["source_run_id"], row["quote"]) for row in value["hits"]]
        if name == "search_knowledge":
            return [("K:" + row["chunk_id"], row["source_text"]) for row in value["hits"]]
        return [("S:" + row["id"], json.dumps(row, ensure_ascii=False)) for row in value["events"]]
    except (TypeError, ValueError, KeyError):
        return []


def unique(items):
    return list(dict.fromkeys(items))


def schedule_present(contexts, fixture):
    """同一 ISO 时刻可能用不同偏移或带秒展示；解析后再与金标核验。"""
    if not fixture:
        return None
    target = datetime.fromisoformat(fixture["start_at"])
    for text in contexts:
        try:
            record = json.loads(text)
            if (
                isinstance(record, dict)
                and record.get("title") == fixture["title"]
                and datetime.fromisoformat(record["start_at"]) == target
                and record.get("status") == "ACTIVE"
            ):
                return True
        except (ValueError, TypeError, KeyError):
            continue
    return False


class VisibleContexts(AgentMiddleware):
    """只在隔离评测捕获实际最后一次成功模型请求的证据文本。"""

    def __init__(self, limit_once):
        self.limit_once = limit_once
        self.used = set()
        self.final = []
        self.observed = []
        self.first = []
        self.saw_summary = False
        self.capture_count = 0
        self.limited = 0

    async def awrap_tool_call(self, request, handler):
        name = request.tool_call["name"]
        if self.limit_once and name in SOURCES:
            if name in self.used:
                self.limited += 1
                return ToolMessage(
                    tool_call_id=request.tool_call["id"],
                    name=name,
                    status="error",
                    content="ERROR[EVAL_ONE_SHOT]: This evaluation source was already queried.",
                )
            self.used.add(name)
        return await handler(request)

    async def awrap_model_call(self, request, handler):
        seen = []
        sys = request.system_message
        if sys and isinstance(sys.content, str):
            match = re.search(
                r"<prior_memory_json>(.*?)</prior_memory_json>", sys.content, re.DOTALL
            )
            if match:
                for row in json.loads(match[1]):
                    seen.append(("M:" + row["scope"], row["content"]))
        for message in request.messages:
            if isinstance(message, ToolMessage):
                records = evidence_rows(message.name, message.content)
                if not self.first and records and message.name != "list_schedules":
                    self.first = records
                seen.extend(records)
            if message.additional_kwargs.get("lc_source") == "summarization":
                self.saw_summary = True
        response = await handler(request)
        self.capture_count += 1
        self.final = unique(seen)
        self.observed = unique([*self.observed, *seen])
        return response


def run_eval(client, library, item, group, expected):
    thread = new_thread(client, f"RAGAS {group} {item['id']}")
    # 链接范围来自冻结的场景授权；必要来源只用于评分。
    if item["scope"] == "harbor-docs" or "linked-docs" in item["scope"].split("+"):
        link(client, thread, library)
    observation = VisibleContexts(group in STRATEGIES or group == "P0")
    app = client.app
    knowledge = app.state.knowledge
    actual_retrieve = knowledge.retrieve
    build_lead = runner.build_lead_agent

    async def fixed_retrieve(thread_id, document_ids, query, top_k, **kwargs):
        # 三种单次检索使用同问题、同作用域、同 top5。
        return await actual_retrieve(
            thread_id,
            None,
            item["question"],
            5,
            strategy=STRATEGIES[group],
            context=kwargs.get("context"),
        )

    def arm(model, tools, checkpointer, **kwargs):
        permitted = (
            {"search_knowledge"}
            if group in STRATEGIES
            else DOCS
            if group in {"D3", "D4"}
            else DOCS | SOURCES
        )
        kwargs["middleware"] = [observation, *kwargs["middleware"]]
        kwargs["prompt_suffix"] += (
            " Answer only from authorized evidence, cite real K/H references where applicable, "
            "and say when evidence is unavailable."
        )
        if group in STRATEGIES:
            kwargs["prompt_suffix"] += " For this evaluation use one search_knowledge call only."
        elif group == "P0":
            kwargs["prompt_suffix"] += (
                " For this evaluation use each needed evidence tool at most once."
            )
        return build_lead(
            model, [tool for tool in tools if tool.name in permitted], checkpointer, **kwargs
        )

    ranked = None
    ranking_elapsed_ms = None
    if group in STRATEGIES:
        ranking_start = time.monotonic()
        initial = client.portal.call(
            partial(
                actual_retrieve,
                thread,
                None,
                item["question"],
                5,
                strategy=STRATEGIES[group],
            )
        )
        ranked = retrieval_scores(
            expected, [hit.chunk.id for hit in initial.hits], initial.candidate_ids
        )
        ranking_elapsed_ms = round((time.monotonic() - ranking_start) * 1000)
    start = time.monotonic()
    with (
        patch.object(runner, "build_lead_agent", arm),
        patch.object(
            knowledge,
            "retrieve",
            fixed_retrieve if group in STRATEGIES else actual_retrieve,
        ),
    ):
        run = run_message(client, thread, item["question"])
    elapsed_ms = round((time.monotonic() - start) * 1000)
    path = f"/api/runs/{run['id']}"
    usage = get(client, path + "/usage")
    document = get(client, path + "/knowledge/evidence")
    historical = get(client, path + "/history-evidence")
    recalled = get(client, path + "/memory")
    cumulative = {key[2:] for key, _ in observation.observed if key.startswith("K:")}
    answer = run["answer"] or ""
    context_unknown = not observation.capture_count or (
        observation.saw_summary and set(observation.final) != set(observation.observed)
    )
    # 按金标中的持久偏好核验实际注入，生成阶段不接收此字段。
    preferences = [
        fact["content"].casefold() for fact in item["required"] if fact.get("source") == "memory"
    ]
    memories = [text.casefold() for key, text in observation.observed if key.startswith("M:")]
    source_identity = {
        "K:" + row["chunk"]["id"]: {
            "file": row["filename"],
            "version_id": row["chunk"]["version_id"],
        }
        for row in document["evidence"]
    } | {
        "H:" + row["source_run_id"]: {"thread_id": row["source_thread_id"]}
        for row in historical["evidence"]
    }

    def visible(items):
        return [{"key": key, "text": text, **source_identity.get(key, {})} for key, text in items]

    return {
        "case": item["id"],
        "group": group,
        "category": item["group"],
        "outcome": item["outcome"],
        "user_input": item["question"],
        "reference": item["reference"],
        "response": answer,
        "run_id": run["id"],
        "status": run["status"],
        "error_code": run["error_code"],
        "first_contexts": [text for _, text in observation.first],
        "retrieved_contexts": [text for _, text in observation.observed],
        "final_contexts": None if context_unknown else [text for _, text in observation.final],
        "evidence": {
            "first": visible(observation.first),
            "cumulative": visible(observation.observed),
            "final": None if context_unknown else visible(observation.final),
            "final_state": (
                "UNKNOWN"
                if not observation.capture_count
                else "SUMMARY_LOSS"
                if context_unknown
                else "VISIBLE"
                if observation.final
                else "EMPTY"
            ),
            "registered": {
                "K": [row["id"] for row in document["evidence"]],
                "H": [row["id"] for row in historical["evidence"]],
            },
            "citations": [
                {"type": tag, "id": key}
                for tag, key in sorted(set(re.findall(r"\[([KH]):([^\]\r\n]*)\]", answer)))
            ],
            "memory": recalled,
        },
        "visible_summary": observation.saw_summary,
        "capture_count": observation.capture_count,
        "blocked_repeats": observation.limited,
        "retrieval": ranked,
        "ranking_elapsed_ms": ranking_elapsed_ms,
        "retrieval_diagnostics": usage.get("retrieval_diagnostics"),
        "model_usage": usage.get("model_usage"),
        "coverage": sum(bool(target & cumulative) for target in expected) if expected else None,
        "required_document_sources": len(expected),
        "elapsed_ms": elapsed_ms,
        "usage": {
            key: usage[key]
            for key in (
                "model_calls",
                "tool_calls",
                "provider_input_tokens",
                "provider_output_tokens",
                "usage_unknown_calls",
            )
        },
        "tool_errors": [
            call["result"].split(":", 1)[0] for call in run["tool_calls"] if not call["ok"]
        ],
        "tool_names": [call["name"] for call in run["tool_calls"] if call["ok"]],
        "citations": {
            "K": sum(row["cited"] for row in document["evidence"]),
            "H": sum(row["cited"] for row in historical["evidence"]),
            "invalid": document["invalid_reference_count"] + historical["invalid_reference_count"],
        },
        "source_checks": {
            "schedule": schedule_present(
                (text for key, text in observation.observed if key.startswith("S:")),
                item.get("seed", {}).get("schedule"),
            ),
            "preference": all(any(content in text for text in memories) for content in preferences)
            if preferences
            else None,
            "unauthorized_history": bool(historical["evidence"])
            if item.get("seed", {}).get("history_authorized") is False
            else None,
            "calendar_writes": sum(
                call["name"] in {"create_schedule", "update_schedule", "cancel_schedule"}
                and call["ok"]
                for call in run["tool_calls"]
            ),
        },
    }


def seed_profile(client, item):
    seed = item.get("seed")
    if not seed:
        return None, None
    permission = None
    if seed.get("history"):
        permission = seed_history(client, item, seed)
    event = None
    if "schedule" in seed:
        event = (
            client.post(
                "/api/personal/schedules",
                json={**seed["schedule"], "idempotency_key": str(uuid4())},
            )
            .raise_for_status()
            .json()["event"]
        )
    return permission, event


def seed_history(client, item, seed):
    origin = new_thread(client, f"Fixture {item['profile']}")
    build_lead = runner.build_lead_agent

    def acknowledge(model, tools, checkpointer, **kwargs):
        # 登记历史是为了保存用户原话，避免模型把原话当作新的日程或待执行任务。
        kwargs["prompt_suffix"] += " Acknowledge the past statement briefly without acting on it."
        return build_lead(model, [], checkpointer, **kwargs)

    # 固定业务 Run 原话的创建时钟；不改变生产时钟或 Saver。
    with (
        patch.object(repository, "utc_now_iso", lambda: "2030-04-01T08:00:00+00:00"),
        patch.object(runner, "build_lead_agent", acknowledge),
    ):
        finished(client, origin, seed["history"])
    permission = f"/api/personal/history/threads/{origin}"
    if seed.get("history_authorized"):
        client.patch(permission, json={"expected_revision": 0, "enabled": True}).raise_for_status()
    return permission if seed.get("history_authorized") else None


def remove_profile(client, permission, event):
    if permission:
        client.patch(permission, json={"expected_revision": 1, "enabled": False}).raise_for_status()
    if event:
        client.post(
            f"/api/personal/schedules/{event['id']}/cancel",
            json={
                "expected_revision": event["revision"],
                "idempotency_key": str(uuid4()),
            },
        ).raise_for_status()


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def runtime_identity(ref):
    """用 Git tree blob 核对实际导入目录，避免把工作树候选误报为基线。"""
    commit = subprocess.check_output(["git", "rev-parse", f"{ref}^{{commit}}"], text=True).strip()
    source = Path(application.__file__).resolve().parent.parent
    tree = subprocess.check_output(["git", "ls-tree", "-r", commit, "--", "backend/src"], text=True)
    paths = {}
    for line in tree.splitlines():
        metadata, name = line.split("\t", 1)
        relative = name.removeprefix("backend/src/")
        content = (source / relative).read_bytes()
        blob = hashlib.sha1(f"blob {len(content)}\0".encode() + content).hexdigest()
        if blob != metadata.split()[2]:
            raise ValueError(f"Imported runtime differs from Git: {relative}")
        paths[relative] = hashlib.sha256(content).hexdigest()
    if {str(path.relative_to(source)) for path in source.rglob("*.py")} != {
        path for path in paths if path.endswith(".py")
    }:
        raise ValueError("Imported runtime contains unexpected Python files")
    return {
        "commit": commit,
        "source_sha256": hashlib.sha256(json.dumps(paths, sort_keys=True).encode()).hexdigest(),
    }


def endpoint(url):
    """只记录主机和端口，端点用户名、路径及查询可能含认证信息。"""
    parsed = urlsplit(url or "https://api.openai.com")
    return {"host": parsed.hostname, "port": parsed.port}


def frozen_clock(frozen):
    clock = datetime.fromisoformat(frozen["clock"])
    zone = ZoneInfo(frozen.get("timezone", "Asia/Shanghai"))
    if clock.tzinfo is None or clock.utcoffset() != clock.astimezone(zone).utcoffset():
        raise ValueError("Frozen clock must match its business timezone")
    return clock.astimezone(zone)


def select_v3(args, cases, frozen):
    split = args.split or "dev"
    if args.smoke and split != "dev":
        raise ValueError("Smoke uses only preselected dev cases")
    choices = args.case_ids or (frozen["smoke_case_ids"] if args.smoke else None)
    selected = [
        row for row in cases if row["split"] == split and (not choices or row["id"] in choices)
    ]
    if not selected or choices and set(choices) != {row["id"] for row in selected}:
        raise ValueError("Case IDs do not match split")
    if args.case_ids:
        by_id = {row["id"]: row for row in selected}
        if len(args.case_ids) != len(by_id):
            raise ValueError("Duplicate diagnostic case ID")
        selected = [by_id[case_id] for case_id in args.case_ids]
    if args.shard:
        if choices:
            raise ValueError("Fixed shards cannot be combined with diagnostic or smoke selection")
        index, count = map(int, args.shard.split("/"))
        if not 0 <= index < count <= len(selected):
            raise ValueError("Shard must be a zero-based index/count within the selected split")
        selected = selected[index::count]
    return split, selected


def v3_group(client, item, group, library, gold, clock):
    """每个样本独占副本，只有明确偏好种子可以进入真实学习 Worker。"""
    client.app.state.personal.clock = lambda: clock
    worker = client.app.state.memory_worker
    enqueue = worker.enqueue_run
    seed = item.get("seed") or {}
    declaration = seed.get("preference")

    async def seed_only(run_id):
        if declaration:
            run = await client.app.state.runner.repository.get_run(run_id)
            if run.input_message == declaration:
                await enqueue(run_id)

    worker.enqueue_run = seed_only
    # 1. 先建立并核验该样本的初始逻辑状态。
    seed_start = time.monotonic()
    try:
        if declaration and preference(client, declaration) != "DONE":
            raise ValueError("MEMORY_SEED_NOT_DONE")
        memory = client.portal.call(client.app.state.memory.repository.active_entries)
        expected = seed.get("expected_memory")
        if (
            expected
            and (
                len(memory) != 1
                or memory[0]["kind"] != expected["kind"]
                or memory[0]["revision"] != expected["revision"]
                or expected["contains"] not in memory[0]["content"]
            )
            or not expected
            and memory
        ):
            raise ValueError("MEMORY_SEED_MISMATCH")
        permission, event = seed_profile(client, item)
    except Exception as exc:  # noqa: BLE001 - 不记录提供商错误正文。
        error = (
            str(exc)
            if isinstance(exc, ValueError) and str(exc).startswith("MEMORY_SEED_")
            else type(exc).__name__
        )
        return {"status": "SEED_FAILED", "error_code": error}
    seed_wall_ms = round((time.monotonic() - seed_start) * 1000)
    initial = {
        "memory": [
            {key: row[key] for key in ("kind", "content", "revision", "scope_key", "attribute")}
            for row in memory
        ],
        "schedule": {key: event[key] for key in ("title", "start_at", "revision")}
        if event
        else None,
        "history_authorized": bool(permission),
        "history_seeded": bool(seed.get("history")),
        "clock": clock.isoformat(),
    }
    # 2. 正式 Run 使用真实工具；清理异常随样本落盘，不吞掉结果。
    try:
        result = run_eval(client, library, item, group, gold)
    except Exception as exc:  # noqa: BLE001 - 样本失败必须继续落盘。
        result = {"status": "EXPORT_FAILED", "error_code": type(exc).__name__}
    try:
        remove_profile(client, permission, event)
    except Exception as exc:  # noqa: BLE001 - 已隔离的副本不会进入下一题。
        result["cleanup_error"] = type(exc).__name__
    return result | {"initial_state": initial, "seed_wall_ms": seed_wall_ms}


@contextmanager
def isolated_application(settings):
    """TestClient 每个样本有独立事件循环，模型 HTTP 池也在同一循环关闭。"""
    application.get_settings = lambda: settings
    original = chat_models.ChatOpenAI
    with TestClient(application.create_app()) as client:
        transport = httpx.AsyncClient(timeout=settings.model_timeout_seconds)
        with patch.object(
            chat_models,
            "ChatOpenAI",
            lambda **kwargs: original(**kwargs, http_async_client=transport),
        ):
            try:
                yield client
            finally:
                client.portal.call(transport.aclose)


def run_v3(args, root, dataset, frozen, cases):
    split, selected = select_v3(args, cases, frozen)
    plan = json.loads((dataset / "split.json").read_text())
    if plan[split]["case_ids"] != [row["id"] for row in cases if row["split"] == split]:
        raise ValueError("Frozen split manifest mismatch")
    clock = frozen_clock(frozen)
    runtime = runtime_identity(args.runtime_ref)
    baseline = runtime["commit"] == "12e55f77aaa815b00c7c0906679d562b379b8fd9"
    supported = {"D0", "D1", "D2", "D3", "P0", "P1"} if baseline else {"D4", "P2"}
    groups = args.groups or sorted(supported)
    if not set(groups) <= supported:
        raise ValueError("Experiment groups do not match the verified runtime")
    attempt = "attempt-" + str(uuid4())
    template = root / attempt / "corpus"
    template.mkdir(parents=True)
    settings = setup_settings(template, args.env_file)
    metadata = {
        "schema_version": 3,
        "runtime": runtime,
        "dataset": frozen["version"],
        "asset_sha256": frozen["asset_sha256"],
        "gold_sha256": frozen["asset_sha256"]["gold.json"],
        "split": split,
        "cases": [row["id"] for row in selected],
        "groups": groups,
        "smoke": args.smoke,
        "diagnostic": bool(args.case_ids),
        "shard": args.shard,
        "clock": clock.isoformat(),
        "timezone": frozen["timezone"],
        "model": settings.model_name,
        "embedding": settings.embedding_model,
        "reranker": settings.rerank_model,
        "model_endpoint": endpoint(settings.model_base_url),
        "embedding_endpoint": endpoint(settings.embedding_base_url),
        "generation_sampling": "provider_default",
        "production_lock_sha256": file_hash(FIXTURES.parents[1] / "uv.lock"),
        "retrieval": {
            key: getattr(settings, key)
            for key in (
                "knowledge_hybrid_enabled",
                "knowledge_retrieval_candidates",
                "knowledge_max_chunks",
                "knowledge_max_pages",
                "embedding_batch_size",
                "model_timeout_seconds",
            )
        },
        "summary": summary_configuration(settings),
    }
    manifest_path = root / "manifest.json"
    previous = (
        json.loads(manifest_path.read_text()) if args.resume and manifest_path.exists() else {}
    )
    if previous and any(previous.get(key) != value for key, value in metadata.items()):
        raise ValueError("Resume manifest mismatch")
    application.get_settings = lambda: settings
    start = time.monotonic()
    with TestClient(application.create_app()) as client:
        if not settings.model_api_key or not get(client, "/api/knowledge/status")["available"]:
            if not previous:
                write_json(manifest_path, metadata | {"status": "NOT_RUN_EXTERNAL_DEPENDENCY"})
            return
        library, profile = build_corpus(
            client, dataset, name=frozen["version"], documents=set(plan[split]["documents"])
        )
        gold = locate_gold(
            client,
            [
                row | {"required": [fact for fact in row["required"] if "file" in fact]}
                for row in selected
            ],
        )
    if previous.get("embedding_profile", profile) != profile:
        raise ValueError("Resume embedding profile mismatch")
    write_json(manifest_path, metadata | {"embedding_profile": profile, "status": "MEASURED"})
    write_json(
        template.parent / "attempt.json",
        {
            "attempt": attempt,
            "index_wall_ms": round((time.monotonic() - start) * 1000),
            "runtime": runtime,
            "embedding_profile": profile,
        },
    )
    # 3. 复制已关闭的索引模板，每题每组的个人状态和证据都独立。
    for item in selected:
        for group in groups_for(item):
            filename = root / f"{item['id']}-{group}.json"
            if group not in groups or filename.exists():
                continue
            isolated = template.parent / filename.stem
            try:
                shutil.copytree(template, isolated)
                sample_settings = setup_settings(isolated, args.env_file)
                with isolated_application(sample_settings) as client:
                    row = v3_group(client, item, group, library, gold[item["id"]], clock)
            except Exception as exc:  # noqa: BLE001 - 保留初始化失败，继续其余场景。
                row = {"status": "EXPORT_FAILED", "error_code": type(exc).__name__}
            write_json(
                filename,
                {
                    "case": item["id"],
                    "group": group,
                    "category": item["group"],
                    "attempt": attempt,
                    **row,
                },
            )
            print(item["id"], group, row["status"], row.get("error_code", ""), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--dataset", choices=DATASETS, default="personal-rag-gold-1")
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--groups", choices=DOCUMENT_GROUPS + PERSONAL_GROUPS, nargs="+")
    parser.add_argument("--split", choices=("dev", "test"))
    parser.add_argument("--case-ids", nargs="+")
    parser.add_argument("--shard", metavar="INDEX/COUNT")
    parser.add_argument("--runtime-ref", default="HEAD")
    args = parser.parse_args()
    # 1. 核验冻结资产和断点范围，再创建隔离的运行目录。
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=args.resume)
    dataset = DATASETS[args.dataset]
    frozen, cases = frozen_dataset(dataset)
    if args.dataset == "personal-rag-gold-3":
        run_v3(args, root, dataset, frozen, cases)
        return
    if args.split or args.shard or set(args.groups or ()) & {"D4", "P2"}:
        raise ValueError("Split, shards and candidate groups require v3")
    if args.smoke:
        cases = [item for item in cases if item["id"] in frozen["smoke_case_ids"]]
    if args.case_ids:
        cases = [item for item in cases if item["id"] in args.case_ids]
        if {item["id"] for item in cases} != set(args.case_ids):
            raise ValueError("Unknown case ID in selected fixture")
    metadata = {
        "dataset": frozen["version"],
        "gold_sha256": frozen["asset_sha256"]["gold.json"],
        "smoke": args.smoke,
        "cases": [item["id"] for item in cases],
        "memory_seed_only": True,
    }
    if args.groups:
        metadata["groups"] = args.groups
    previous = {}
    if args.resume and (root / "manifest.json").exists():
        previous = json.loads((root / "manifest.json").read_text())
        if any(previous.get(key) != value for key, value in metadata.items()) or previous.get(
            "groups"
        ) != metadata.get("groups"):
            raise ValueError("Manifest mismatch")
    attempt = root / ("runtime-" + str(uuid4()))
    attempt.mkdir()
    settings = setup_settings(attempt, args.env_file)
    models = {
        "model": settings.model_name,
        "embedding": settings.embedding_model,
        "reranker": settings.rerank_model,
    }
    if previous.get("status") == "MEASURED" and any(
        previous.get(key) != value for key, value in models.items()
    ):
        raise ValueError("Model configuration mismatch")
    application.get_settings = lambda: settings
    with TestClient(application.create_app()) as client:
        if not settings.model_api_key or not get(client, "/api/knowledge/status")["available"]:
            if not (root / "manifest.json").exists():
                write_json(
                    root / "manifest.json", metadata | {"status": "NOT_RUN_EXTERNAL_DEPENDENCY"}
                )
            return
        # 2. 真实构建索引，按冻结定位校验片段。定位结果只用于评分。
        client.app.state.personal.clock = lambda: FIXED_TIME
        name = frozen["version"] if dataset != DATASET else None
        library, profile = build_corpus(client, dataset, name=name)
        if previous.get("status") == "MEASURED" and previous.get("embedding_profile") != profile:
            raise ValueError("Embedding profile mismatch")
        meta = metadata | {
            "status": "MEASURED",
            **models,
            "embedding_profile": profile,
            "clock": frozen["clock"],
        }
        write_json(root / "manifest.json", meta)
        gold = locate_gold(
            client,
            [
                item | {"required": [fact for fact in item["required"] if "file" in fact]}
                for item in cases
            ],
        )
        memory_ready = False
        allowed_preference = None
        worker = client.app.state.memory_worker
        enqueue_run = worker.enqueue_run

        async def enqueue_fixture_preference(run_id):
            # 历史原话和评测问题不能跨题进入长期记忆；指定偏好仍走真实学习 Worker。
            if allowed_preference is not None:
                run = await client.app.state.runner.repository.get_run(run_id)
                if run.input_message == allowed_preference:
                    await enqueue_run(run_id)

        worker.enqueue_run = enqueue_fixture_preference
        # 3. 每题独立登记授权和日程，退出时撤权和取消，避免污染下一题。
        for item in cases:
            groups = tuple(group for group in groups_for(item) if group not in {"D4", "P2"})
            pending = [
                group
                for group in groups
                if (not args.groups or group in args.groups)
                and not (root / f"{item['id']}-{group}.json").exists()
            ]
            if not pending:
                continue
            if item["id"].startswith("P") and not memory_ready:
                allowed_preference = item["seed"]["preference"]
                try:
                    memory_ready = preference(client, allowed_preference) == "DONE"
                finally:
                    allowed_preference = None
            permission, event = seed_profile(client, item)
            try:
                for group in pending:
                    filename = root / f"{item['id']}-{group}.json"
                    try:
                        row = run_eval(client, library, item, group, gold[item["id"]])
                    except Exception as exc:  # noqa: BLE001 - 记录失败类型，不输出敏感异常正文。
                        row = {
                            "case": item["id"],
                            "group": group,
                            "category": item["group"],
                            "status": "EXPORT_FAILED",
                            "error_code": type(exc).__name__,
                        }
                    write_json(filename, row)
                    print(item["id"], group, row["status"], flush=True)
            finally:
                remove_profile(client, permission, event)


if __name__ == "__main__":
    main()
