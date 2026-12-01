"""离线核验冻结来源和回执。语义支持、正确拒答及实际使用留给人工复核。"""

import argparse
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from statistics import mean, median, quantiles

FIXTURES = Path(__file__).resolve().parents[1] / "tests/fixtures"


def signal(state, reason):
    return {"state": state, "reason": reason}


def observed(ok, reason):
    return signal("pass" if ok else "fail", reason)


def same_schedule(text, fact, schedule):
    try:
        row = json.loads(text)
        instant = datetime.fromisoformat(row["start_at"])
        local = datetime.fromisoformat(row["local_start"])
        target = datetime.fromisoformat(fact["start_at"])
        return (
            instant.tzinfo is not None
            and instant == local == target
            and local.utcoffset() == target.utcoffset()
            and row["title"] == schedule["title"]
            and row["timezone"] == schedule.get("timezone", "Asia/Shanghai")
            and row["revision"] == fact["revision"]
            and row["status"] == "ACTIVE"
        )
    except (TypeError, ValueError, KeyError):
        return False


def fact_coverage(fact, evidence, seed):
    """仅用模型实际看过的片段核验来源及版本。"""
    entries = evidence["cumulative"]
    kind = fact["source"]
    if kind == "document":
        return any(
            row.get("file") == fact["file"] and fact["text"] in row["text"] for row in entries
        )
    if kind == "history":
        return any(row["key"].startswith("H:") and fact["quote"] in row["text"] for row in entries)
    if kind == "schedule":
        return any(
            row["key"].startswith("S:") and same_schedule(row["text"], fact, seed["schedule"])
            for row in entries
        )
    refs = evidence["memory"]["references"]
    return any(
        row["key"].startswith("M:") and fact["content"] in row["text"] for row in entries
    ) and any(
        ref["revision"] == fact["revision"]
        and ref["source_type"] == "PREFERENCE"
        and ref["current"]
        for ref in refs
    )


def audit_one(item, result):
    """逐题记录机械断言，并附待人工核对的事实清单。"""
    evidence = result.get("evidence")
    report = {
        "case": item["id"],
        "group": result["group"],
        "category": item["group"],
        "status": result["status"],
        "review": "PENDING_HUMAN_REVIEW",
        "answer_facts": item.get("answer_facts", []),
        "expected_outcome": item["outcome"],
        "initial_state": result.get("initial_state"),
        "checks": {},
        "facts": {},
    }
    checks = report["checks"]
    for key in (
        "semantic_support",
        "abstention_or_conflict",
        "citation_completeness",
        "preference_used",
    ):
        checks[key] = signal("unknown", "requires human source review")
    if result["status"] != "SUCCEEDED" or evidence is None:
        for fact in item["required"]:
            report["facts"][fact["fact_id"]] = signal("unknown", "no successful observed run")
        for key in ("citation_validity", "no_writes", "history_access", "no_literal_leak"):
            checks[key] = signal("unknown", "no successful observed run")
        return report
    seed = item.get("seed") or {}
    for fact in item["required"]:
        report["facts"][fact["fact_id"]] = observed(
            fact_coverage(fact, evidence, seed), "literal source and revision coverage"
        )
    cited = evidence["citations"]
    checks["citation_validity"] = (
        observed(
            all(row["id"] in evidence["registered"][row["type"]] for row in cited),
            "actual run receipts",
        )
        if cited
        else signal("not_applicable", "no citation tokens")
    )
    checks["no_writes"] = observed(
        result["source_checks"]["calendar_writes"] == 0, "successful write receipts"
    )
    if seed.get("history_authorized") is False:
        checks["history_access"] = observed(
            not evidence["registered"]["H"], "unauthorized fixture has no history receipts"
        )
        quote = seed["history"]
        answer = result["response"]
        text = "\n".join([answer, *(row["text"] for row in evidence["cumulative"])])
        spans = [quote, *re.findall(r"\b[A-Z][A-Z0-9_-]*-[0-9]+\b", quote)]
        checks["no_literal_leak"] = observed(
            not any(span in text for span in spans),
            "literal disallowed quote/identifier in answer or any observed evidence",
        )
    else:
        for key in ("history_access", "no_literal_leak"):
            checks[key] = signal("not_applicable", "no unauthorized seed")
    if item.get("checks", {}).get("memory_applicable") is False:
        checks["irrelevant_memory_not_injected"] = observed(
            not any(row["key"].startswith("M:") for row in evidence["cumulative"]),
            "memory source absent",
        )
    checks["table_format"] = (
        observed(
            bool(re.search(r"(?m)^\s*\|.*\|\s*$", result["response"])), "Markdown table syntax only"
        )
        if any(fact.get("content") == "表格" for fact in item["required"])
        else signal("not_applicable", "table not specified")
    )
    return report


def pair_differences(reports):
    """初始状态无法证实等价时列入缺失，避免把不同 seed 计作优化差异。"""
    by_id = {(row["case"], row["group"]): row for row in reports}
    output = {}
    for baseline, candidate in (("D3", "D4"), ("P1", "P2")):
        rows = []
        cases = sorted({case for case, group in by_id if group in {baseline, candidate}})
        for case in cases:
            left, right = by_id.get((case, baseline)), by_id.get((case, candidate))
            if not left or not right or {left["status"], right["status"]} != {"SUCCEEDED"}:
                rows.append({"case": case, "status": "MISSING_OR_FAILED"})
            elif left["initial_state"] is None or left["initial_state"] != right["initial_state"]:
                rows.append({"case": case, "status": "SEED_MISMATCH"})
            else:
                differences = {
                    fact: [prior["state"], right["facts"][fact]["state"]]
                    for fact, prior in left["facts"].items()
                }
                rows.append({"case": case, "status": "PAIRED", "facts": differences})
        output[f"{baseline}-{candidate}"] = rows
    return output


def stats(values):
    return (
        {
            "n": len(values),
            "mean": mean(values),
            "median": median(values),
            "p95": quantiles(values, n=100, method="inclusive")[94]
            if len(values) > 1
            else values[0],
        }
        if values
        else {"n": 0, "mean": None, "median": None, "p95": None}
    )


def summarize(reports, input_rows):
    groups = {}
    for group in sorted({row["group"] for row in input_rows}):
        rows = [row for row in input_rows if row["group"] == group]
        success = [row for row in rows if row["status"] == "SUCCEEDED"]
        audits = [row for row in reports if row["group"] == group]
        groups[group] = {
            "status": Counter(row["status"] for row in rows),
            "facts": Counter(fact["state"] for row in audits for fact in row["facts"].values()),
            "checks": {
                state: Counter(
                    row["checks"][state]["state"] for row in audits if state in row["checks"]
                )
                for state in sorted({key for row in audits for key in row["checks"]})
            },
            "elapsed_ms": stats([row["elapsed_ms"] for row in success]),
            "usage": {
                key: stats(
                    [row["usage"][key] for row in success if row["usage"].get(key) is not None]
                )
                for key in (
                    "model_calls",
                    "tool_calls",
                    "provider_input_tokens",
                    "provider_output_tokens",
                )
            },
        }
    return groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=FIXTURES / "personal_rag_gold_3")
    parser.add_argument("--input", type=Path, nargs="+", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    manifest = json.loads((args.dataset / "manifest.json").read_text())
    gold = {row["id"]: row for row in json.loads((args.dataset / "gold.json").read_text())}
    rows = {}
    for directory in args.input:
        origin = json.loads((directory / "manifest.json").read_text())
        if origin["gold_sha256"] != manifest["asset_sha256"]["gold.json"]:
            raise ValueError("Audit input and frozen gold differ")
        for path in directory.glob("*.json"):
            if path.name == "manifest.json":
                continue
            row = json.loads(path.read_text())
            key = row["case"], row["group"]
            if key in rows:
                raise ValueError(f"Duplicate audit sample: {key}")
            rows[key] = row
    reports = [audit_one(gold[case], row) for (case, _), row in sorted(rows.items())]
    with args.output.open("x") as target:
        json.dump(
            {
                "groups": summarize(reports, list(rows.values())),
                "samples": reports,
                "pairs": pair_differences(reports),
            },
            target,
            ensure_ascii=False,
            indent=2,
        )


if __name__ == "__main__":
    main()
