"""Personal Agent P16 合成业务评测。"""

import argparse
import importlib.metadata
import json
import platform
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from time import monotonic
from traceback import extract_tb

from p16 import agent, discovery, rag, report, scheduler
from p16.common import (
    BACKEND,
    FIXTURES,
    append,
    dump,
    entries,
    error_code,
    git,
    hashes,
    isolated,
    load,
    manifest,
    production,
    safe_path,
    settings,
)

SIZES = {"agent": 100, "rag": 50, "discovery": 100, "scheduler": 200}
STABLE_SETTINGS = (
    "model_name",
    "embedding_model",
    "rerank_model",
    "knowledge_hybrid_enabled",
    "knowledge_retrieval_candidates",
    "model_timeout_seconds",
    "run_timeout_seconds",
    "embedding_timeout_seconds",
    "discovery_timeout_seconds",
    "hitl_enabled",
    "memory_enabled",
    "experience_learning_enabled",
    "personal_history_enabled",
    "summarization_enabled",
    "summarization_trigger_tokens",
    "summarization_trigger_messages",
    "subagent_recursion_limit",
    "summarization_model_name",
    "subagent_timeout_seconds",
)


def cases(config):
    files = {
        "agent": "agent.json",
        "rag": "rag/gold.json",
        "discovery": "discovery.json",
        "scheduler": "scheduler.json",
    }
    return {name: load(config / file) for name, file in files.items()}


def identity(args, suites):
    from minideerflow.config import Settings

    config = Settings(_env_file=args.env_file)
    return {
        "production": production(),
        "fixtures": manifest(),
        "eval_commit": git("rev-parse", "HEAD"),
        "harness": hashes(BACKEND, [Path(__file__), *(Path(__file__).parent / "p16").glob("*.py")]),
        "mode": "smoke" if args.smoke else "formal",
        "suites": list(suites),
        "python": platform.python_version(),
        "machine": {"os": platform.system(), "arch": platform.machine()},
        "dependency_versions": {
            name: importlib.metadata.version(name)
            for name in ("langchain", "langgraph", "docling", "chromadb", "openai", "fastapi")
        },
        "settings": {name: getattr(config, name) for name in STABLE_SETTINGS},
        "business_clock": "2030-04-03T08:00:00+08:00",
        "timezone": "Asia/Shanghai",
        "sampling": {"temperature": None, "provider_defaults": True, "provider_retries": 0},
        "harness_overrides": {
            "tavily": False,
            "mcp": False,
            "case_concurrency": 1,
            "discovery_enabled_only_in_discovery_suite": True,
            "manual_scheduler_clock_except_wall": True,
            "scheduler_controlled_only": args.scheduler_controlled_only,
        },
    }


def execute(item, suite, args, execute_case, *, append_file=None, base_error=None):
    path = args.output / (append_file or f"{suite}.jsonl")
    journal = args.output / (path.stem + ".started.jsonl")
    identifier = item["id"]
    if any(row["id"] == identifier for row in entries(path)):
        return
    started = {row["id"] for row in entries(journal)}
    record = {
        "id": identifier,
        "group": item["group"],
        "gold_version": "p16-v1",
        "expected": item.get("expected") or item.get("gold") or item.get("required"),
        "fixture": item,
        "request": item.get("question")
        or item.get("message")
        or item.get("turns")
        or item.get("trigger"),
        "model_calls": None,
        "input_tokens": None,
        "output_tokens": None,
    }
    stamp = monotonic()
    if identifier in started:
        result = {"status": "ERROR", "error_code": "INTERRUPTED_AFTER_START"}
    elif base_error:
        result = {"status": "BLOCKED", "error_code": base_error}
    else:
        append(journal, {"id": identifier})
        try:
            result = execute_case()
        except TimeoutError:
            result = {"status": "TIMEOUT", "error_code": "EVAL_TIMEOUT"}
        except Exception as exc:  # noqa: BLE001 - 记录稳定码并保留失败分母。
            result = {
                "status": "ERROR",
                "error_code": error_code(exc),
                "frames": [
                    f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"
                    for frame in extract_tb(exc.__traceback__)[-5:]
                ],
            }
    row = record | result | {"wall_ms": round((monotonic() - stamp) * 1000, 2)}
    if suite == "discovery":
        usage = row.get("usage") or {}
        row.update(
            model_calls=row.get("actual_capture_calls"),
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
        )
    else:
        runs = [
            run
            for run in [
                *row.get("runs", []),
                *row.get("source_runs", []),
                *(row.get("automatic") or {}).get("runs", []),
                row.get("run"),
            ]
            if run
        ]
        for key, usage_key in (
            ("model_calls", "model_calls"),
            ("input_tokens", "provider_input_tokens"),
            ("output_tokens", "provider_output_tokens"),
        ):
            values = [run["usage"].get(usage_key) for run in runs]
            row[key] = (
                sum(values) if values and all(value is not None for value in values) else None
            )
    append(path, row)
    print(
        identifier,
        row["status"],
        row.get("error_code") or row.get("capture_error") or "",
        flush=True,
    )


def run(args, suites, data, dataset):
    for suite in suites:
        with ExitStack() as stack:
            base_error = None
            if suite == "rag":
                try:
                    config = settings(args.env_file, args.output / "rag-corpus", suite)
                    client = stack.enter_context(isolated(config))
                    base, profile, mapping = rag.build(client, dataset / "rag/corpus", data[suite])
                except Exception as exc:  # noqa: BLE001 - 记录稳定码并保留失败分母。
                    base_error = error_code(exc)
                    dump(
                        args.output / "rag-index-error.json",
                        {
                            "code": base_error,
                            "frames": [
                                f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"
                                for frame in extract_tb(exc.__traceback__)[-5:]
                            ],
                        },
                    )
            for item in data[suite]:
                case_root = args.output / "cases" / item["id"]
                if suite == "rag":
                    case = (
                        partial(
                            rag.evaluate,
                            item,
                            client,
                            base,
                            profile,
                            mapping[item["id"]],
                            config.run_timeout_seconds,
                        )
                        if not base_error
                        else None
                    )
                elif suite == "agent":
                    case = partial(
                        agent.evaluate, item, args.env_file, case_root, dataset / "agent_corpus"
                    )
                else:
                    evaluator = discovery.evaluate if suite == "discovery" else scheduler.evaluate
                    case = partial(evaluator, item, args.env_file, case_root)

                execute(item, suite, args, case, base_error=base_error)
        if suite == "scheduler" and not args.scheduler_controlled_only:
            for item in load(dataset / "scheduler_wall.json"):
                execute(
                    item,
                    suite,
                    args,
                    partial(
                        scheduler.wall_probe,
                        item,
                        args.env_file,
                        args.output / "cases" / item["id"],
                    ),
                    append_file="scheduler-wall.jsonl",
                )
        if suite == "scheduler" and not args.scheduler_controlled_only:
            for item in load(dataset / "scheduler_real.json"):
                execute(
                    item,
                    "scheduler-real",
                    args,
                    partial(
                        scheduler.real_probe,
                        item,
                        args.env_file,
                        args.output / "cases" / item["id"],
                    ),
                    append_file="scheduler-real.jsonl",
                )
        if suite == "discovery" and args.smoke:
            for item in load(dataset / "discovery_integration.json"):
                execute(
                    item,
                    suite,
                    args,
                    partial(
                        discovery.integration,
                        item,
                        args.env_file,
                        args.output / "cases" / item["id"],
                    ),
                    append_file="discovery-integration.jsonl",
                )
        report.summary(args.output, data, suites)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=(*report.SUITES, "all"), default="all")
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--report-only", action="store_true")
    parser.add_argument("--review", type=Path)
    parser.add_argument("--scheduler-controlled-only", action="store_true")
    parser.add_argument("--scheduler-child", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    args.env_file = args.env_file.resolve(strict=True)
    args.output = safe_path(args.output)
    if args.scheduler_child:
        scheduler.resume_process(args.env_file, args.output)
        return
    suites = report.SUITES if args.suite == "all" else (args.suite,)
    dataset = FIXTURES / "smoke" if args.smoke else FIXTURES
    data = cases(dataset)
    if not args.smoke:
        frozen = load(FIXTURES / "manifest.json")
        if frozen != manifest():
            raise SystemExit("FROZEN_FIXTURE_MISMATCH")
        if any(
            len(data[name]) != size or len({row["id"] for row in data[name]}) != size
            for name, size in SIZES.items()
        ):
            raise SystemExit("FROZEN_CASE_COUNT_MISMATCH")

    metadata_path = args.output / "identity.json"
    if args.report_only:
        if load(metadata_path)["fixtures"] != manifest():
            raise SystemExit("FROZEN_FIXTURE_MISMATCH")
        report.summary(args.output, data, suites, args.review)
        return
    current = identity(args, suites)
    if args.resume:
        if load(metadata_path) != json.loads(json.dumps(current)):
            raise SystemExit("RESUME_IDENTITY_MISMATCH")
    else:
        args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
        dump(metadata_path, current)
    run(args, suites, data, dataset)


if __name__ == "__main__":
    main()
