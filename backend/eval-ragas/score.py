"""用 RAGAS 官方 collections 对隔离导出的公开/合成证据评分。"""

import argparse
import asyncio
import hashlib
import json
import math
import os
import time
from collections import defaultdict
from contextvars import ContextVar
from pathlib import Path
from statistics import mean
from urllib.parse import urlsplit

import httpx
import ragas
from dotenv import dotenv_values
from instructor import Mode
from openai import AsyncOpenAI
from ragas.llms import llm_factory
from ragas.metrics.collections import (
    ContextPrecision,
    ContextRecall,
    FactualCorrectness,
    Faithfulness,
)

METRICS = ("ContextPrecision", "ContextRecall", "Faithfulness", "FactualCorrectness")
FILES = ("D0", "D1", "D2", "D3", "D4", "P0", "P1", "P2")
CURRENT = ContextVar("judge_calls", default=None)


def save(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    temp.replace(path)


async def record_usage(response):
    """SDK 响应钩子只记计费字段，失败保留未知次数。"""
    ledger = CURRENT.get()
    if ledger is None:
        return
    await response.aread()
    try:
        usage = response.json().get("usage") or {}
    except (ValueError, AttributeError):
        usage = {}
    slot = response.request.extensions.get("p13_judge_slot")
    if slot is not None:
        ledger[slot] = (usage.get("prompt_tokens"), usage.get("completion_tokens"))


async def reserve_usage(request):
    ledger = CURRENT.get()
    if ledger is not None:
        request.extensions["p13_judge_slot"] = len(ledger)
        ledger.append((None, None))


async def score_one(row, llm):
    """逐项评分；缺输入、无穷值、异常均保留原因和有效分母。"""
    metrics = {}
    usage = []
    started = time.monotonic()
    if row["status"] != "SUCCEEDED" or not row.get("response"):
        return {
            "case": row["case"],
            "group": row["group"],
            "category": row["category"],
            "run_status": row["status"],
            "metrics": {name: {"score": None, "state": "GENERATION_FAILED"} for name in METRICS},
            "judge_calls": 0,
            "judge_input_tokens": None,
            "judge_output_tokens": None,
            "judge_usage_unknown": 0,
        }
    question = row["user_input"]
    reference = row["reference"]
    response = row["response"]
    work = (
        (
            ContextPrecision,
            {
                "user_input": question,
                "reference": reference,
                "retrieved_contexts": row["first_contexts"],
            },
        ),
        (
            ContextRecall,
            {
                "user_input": question,
                "reference": reference,
                "retrieved_contexts": row["retrieved_contexts"],
            },
        ),
        (
            Faithfulness,
            {
                "user_input": question,
                "response": response,
                "retrieved_contexts": row["final_contexts"],
            },
        ),
        (FactualCorrectness, {"response": response, "reference": reference}),
    )
    token = CURRENT.set(usage)
    try:
        for metric, inputs in work:
            if "retrieved_contexts" in inputs and not inputs["retrieved_contexts"]:
                metrics[metric.__name__] = {"state": "NO_VERIFIABLE_CONTEXT", "score": None}
                continue
            try:
                async with asyncio.timeout(95):
                    settings = {"mode": "f1"} if metric is FactualCorrectness else {}
                    result = await metric(llm=llm, **settings).ascore(**inputs)
                    if not math.isfinite(result.value):
                        raise ValueError("non-finite")
            except Exception as exc:  # noqa: BLE001 - 仅持久化类别，保留真实失败和覆盖率。
                metrics[metric.__name__] = {
                    "state": "JUDGE_FAILED",
                    "score": None,
                    "error": type(exc).__name__,
                }
            else:
                metrics[metric.__name__] = {"state": "MEASURED", "score": result.value}
    finally:
        CURRENT.reset(token)
    known = [(a, b) for a, b in usage if isinstance(a, int) and isinstance(b, int)]
    return {
        "case": row["case"],
        "group": row["group"],
        "category": row["category"],
        "run_status": row["status"],
        "metrics": metrics,
        "judge_calls": len(usage),
        "judge_usage_unknown": len(usage) - len(known),
        "judge_input_tokens": sum(a for a, _ in known) if known else None,
        "judge_output_tokens": sum(b for _, b in known) if known else None,
        "judge_wall_ms": round((time.monotonic() - started) * 1000),
    }


def aggregate(rows):
    groups = defaultdict(list)
    for row in rows:
        for category in {"all", row.get("category", "unknown")}:
            groups[f"{row['group']}/{category}"].append(row)
    out = {}
    for group, members in sorted(groups.items()):
        out[group] = {}
        for metric in METRICS:
            scores = [
                row["metrics"][metric]["score"]
                for row in members
                if row["metrics"][metric]["score"] is not None
            ]
            out[group][metric] = {
                "mean": mean(scores) if scores else None,
                "valid": len(scores),
                "total": len(members),
                "judge_failures": sum(
                    row["metrics"][metric]["state"] == "JUDGE_FAILED" for row in members
                ),
            }
    return out


async def main():
    # 1. 固定评判配置，核验断点目录与输入集的一致性。
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--max-judge-tokens", type=int, default=4096)
    parser.add_argument("--deepseek-nonthinking", action="store_true")
    parser.add_argument("--independent", action="store_true")
    parser.add_argument("--case-ids", nargs="+")
    parser.add_argument("--concurrency", type=int, choices=range(1, 17), default=4)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=args.resume)
    env = dotenv_values(args.env_file)

    def setting(name, fallback):
        return os.getenv(name) or env.get(name) or os.getenv(fallback) or env.get(fallback)

    model = setting("RAGAS_JUDGE_MODEL", "MODEL_NAME")
    api_key = setting("RAGAS_JUDGE_API_KEY", "MODEL_API_KEY")
    base_url = setting("RAGAS_JUDGE_BASE_URL", "MODEL_BASE_URL")
    if args.independent:
        model = os.getenv("RAGAS_JUDGE_MODEL") or env.get("RAGAS_JUDGE_MODEL")
        api_key = os.getenv("RAGAS_JUDGE_API_KEY") or env.get("RAGAS_JUDGE_API_KEY")
        base_url = os.getenv("RAGAS_JUDGE_BASE_URL") or env.get("RAGAS_JUDGE_BASE_URL")
    if args.deepseek_nonthinking and (
        urlsplit(base_url or "").hostname != "api.deepseek.com"
        or model not in {"deepseek-flash", "deepseek-v4-flash", "deepseek-v4-pro"}
    ):
        parser.error(
            "Only the documented DeepSeek models on the official endpoint support this option"
        )
    source_bytes = (args.input / "manifest.json").read_bytes()
    source = json.loads(source_bytes)
    if source["dataset"] not in {
        "personal-rag-gold-1",
        "personal-rag-gold-2",
        "personal-rag-gold-3",
        "personal-rag-calibration-1",
    }:
        raise ValueError("Unrecognized synthetic fixture manifest")
    manifest = {
        "schema_version": 2,
        "judge_model": model,
        "judge_endpoint": urlsplit(base_url or "https://api.openai.com").hostname,
        "input_manifest_sha256": hashlib.sha256(source_bytes).hexdigest(),
        "dependency_lock_sha256": hashlib.sha256(
            Path(__file__).with_name("uv.lock").read_bytes()
        ).hexdigest(),
        "case_ids": args.case_ids,
        "independent": args.independent,
        "ragas": ragas.__version__,
        "requested_temperature": 0,
        "max_judge_tokens": args.max_judge_tokens,
        "thinking": "disabled" if args.deepseek_nonthinking else "provider_default",
        "response_mode": "instructor JSON",
        "factual_mode": "f1",
        "same_model_as_generator": model == source.get("model"),
        "dataset": source["dataset"],
        "gold_sha256": source["gold_sha256"],
    }
    if not (model and api_key) or args.independent and manifest["same_model_as_generator"]:
        save(args.output / "manifest.json", manifest | {"status": "NOT_RUN_EXTERNAL_DEPENDENCY"})
        return
    if args.resume and (args.output / "manifest.json").exists():
        prior = json.loads((args.output / "manifest.json").read_text())
        if any(prior.get(k) != v for k, v in manifest.items()):
            raise ValueError("Judge manifest mismatch")
    save(args.output / "manifest.json", manifest | {"status": "MEASURED"})
    files = sorted(
        path
        for path in args.input.glob("*.json")
        if path.stem.rsplit("-", 1)[-1] in FILES
        and (not args.case_ids or path.stem.rsplit("-", 1)[0] in args.case_ids)
    )
    # 2. 评分只发送已导出的评测数据。每条落盘后可单独续跑其余样本。
    async with (
        httpx.AsyncClient(
            event_hooks={"request": [reserve_usage], "response": [record_usage]}
        ) as http,
        AsyncOpenAI(
            api_key=api_key, base_url=base_url, http_client=http, max_retries=0, timeout=42
        ) as client,
    ):
        options = (
            {"extra_body": {"thinking": {"type": "disabled"}}} if args.deepseek_nonthinking else {}
        )
        llm = llm_factory(
            model,
            client=client,
            adapter="instructor",
            mode=Mode.JSON,
            temperature=0,
            max_tokens=args.max_judge_tokens,
            **options,
        )
        slots = asyncio.Semaphore(args.concurrency)

        async def run(path):
            target = args.output / path.name
            raw = path.read_bytes()
            fingerprint = hashlib.sha256(raw).hexdigest()
            if target.exists():
                if json.loads(target.read_text()).get("input_sha256") != fingerprint:
                    raise ValueError(f"Judge input changed: {path.name}")
                return
            async with slots:
                result = await score_one(json.loads(raw), llm)
                result["input_sha256"] = fingerprint
                save(target, result)
                print(
                    path.stem,
                    " ".join(f"{k}={v['score']}" for k, v in result["metrics"].items()),
                    flush=True,
                )

        await asyncio.gather(*(run(path) for path in files))
    # 3. 汇总本轮和已落盘的样本，保留空值与失败分母。
    all_rows = [
        json.loads(path.read_text())
        for path in args.output.glob("*.json")
        if path.stem.rsplit("-", 1)[-1] in FILES
    ]
    save(args.output / "summary.json", aggregate(all_rows))


if __name__ == "__main__":
    asyncio.run(main())
