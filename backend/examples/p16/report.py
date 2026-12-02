"""合并全分母结果，导出待核对项目并验证人工回填。"""

from collections import Counter
from statistics import mean

from p16.common import dump, entries, load
from p16.scoring import bounds, percentile, prf, ratio

SUITES = ("agent", "rag", "discovery", "scheduler")


def read_review(path, rows):
    if path is None:
        return {}
    queue = {row["id"]: row for row in rows if row["status"] == "NEEDS_REVIEW"}
    decisions = {}
    for item in load(path):
        identifier = item["id"]
        if (
            identifier not in queue
            or identifier in decisions
            or item["status"] not in {"PASS", "FAIL"}
            or not isinstance(item.get("reason"), str)
            or not item["reason"].strip()
            or item.get("supported_correct") not in {None, True, False}
            or (item.get("supported_correct") and item["status"] != "PASS")
        ):
            raise ValueError("INVALID_REVIEW")
        if identifier.startswith("R") and type(item.get("supported_correct")) is not bool:
            raise ValueError("RAG_SUPPORT_REVIEW_REQUIRED")
        decisions[identifier] = item
    return decisions


def summary(output, cases, suites, review=None):
    planned = {name: len(cases[name]) for name in suites}
    results = {name: entries(output / f"{name}.jsonl") for name in suites}
    decisions = read_review(review, [row for rows in results.values() for row in rows])
    pending = []
    totals = {}
    for name, originals in results.items():
        rows = [
            row | {"status": decisions[row["id"]]["status"], "review": decisions[row["id"]]}
            if row["id"] in decisions
            else row
            for row in originals
        ]
        counts = Counter(row["status"] for row in rows)
        unrun = [
            item["id"] for item in cases[name] if item["id"] not in {row["id"] for row in rows}
        ]
        result = totals[name] = {
            "planned": planned[name],
            "attempted": len(rows) - counts["BLOCKED"],
            "completed": sum(counts[k] for k in ("PASS", "FAIL", "NEEDS_REVIEW")),
            "statuses": dict(counts),
            "unrun_ids": unrun,
            "bounds": bounds(rows, planned[name]),
            "latency_ms": {
                "p50": percentile([r["wall_ms"] for r in rows], 0.5),
                "p95": percentile([r["wall_ms"] for r in rows], 0.95),
            },
            "state": "BLOCKED"
            if not rows or counts["BLOCKED"] == planned[name]
            else "PARTIAL"
            if unrun or counts["BLOCKED"]
            else "NEEDS_REVIEW"
            if counts["NEEDS_REVIEW"]
            else "MEASURED",
            "groups": {
                group: bounds([row for row in rows if row["group"] == group], size)
                for group, size in Counter(item["group"] for item in cases[name]).items()
            },
            "not_passed": [
                {
                    "id": r["id"],
                    "status": r["status"],
                    "reason": (
                        r.get("error_code")
                        or r.get("capture_error")
                        or r.get("answer_error")
                        or r.get("retrieval_error")
                        or (r.get("review") or {}).get("reason")
                    ),
                    "failed_assertions": [
                        key for key, ok in r.get("assertions", {}).items() if not ok
                    ],
                }
                for r in rows
                if r["status"] != "PASS"
            ],
        }
        pending += [r for r in rows if r["status"] == "NEEDS_REVIEW"]
        if name == "rag":
            found = sum(r.get("found", 0) for r in rows)
            required = sum(len(x["required"]) for x in cases[name])
            valid = sum(len(r.get("valid_markers", [])) for r in rows)
            markers = sum(len(r.get("markers", [])) for r in rows)
            result["retrieval"] = {
                "macro_recall5": ratio(sum(r.get("recall5") or 0 for r in rows), planned[name])
                if len(rows) == planned[name] and counts["BLOCKED"] < planned[name]
                else None,
                "micro_recall5": ratio(found, required) if len(rows) == planned[name] else None,
                "evidence_found": found,
                "evidence_required": required,
                "all_required": sum(bool(r.get("all_required")) for r in rows),
                "degraded": sum(
                    bool((r.get("retrieval") or {}).get("diagnostics", {}).get("degraded_reasons"))
                    for r in rows
                ),
                "valid_markers": valid,
                "markers": markers,
                "citation_validity": ratio(valid, markers),
                "rule_terms_all": sum(
                    r.get("rule_terms_found") == r.get("answer_rule") and "answer_rule" in r
                    for r in rows
                ),
                "supported_correct": sum(
                    bool(r.get("review", {}).get("supported_correct")) for r in rows
                ),
                "answer_accuracy_final": ratio(counts["PASS"], planned[name])
                if len(rows) == planned[name]
                and not counts["NEEDS_REVIEW"]
                and not counts["BLOCKED"]
                else None,
            }
        if name == "discovery":
            by_arm = {}
            indexed = {row["id"]: row for row in rows}
            for arm in "ABC":
                scores = [
                    indexed.get(item["id"], {}).get("scores", {}).get(arm)
                    or {"tp": 0, "fp": 0, "fn": len(item["gold"])}
                    for item in cases[name]
                ]
                by_arm[arm] = prf(
                    *(sum(score.get(k, 0) for score in scores) for k in ("tp", "fp", "fn"))
                )
            eligible = sum(bool(r.get("prefilter")) for r in rows)
            result["ablation"] = {
                "arms": by_arm,
                "eligible_calls": eligible,
                "planned_calls": planned[name],
                "actual_capture_calls": sum(r.get("actual_capture_calls", 0) for r in rows),
                "capture_errors": sum(r["status"] in {"ERROR", "TIMEOUT"} for r in rows),
                "alignment_review_ids": [
                    r["id"]
                    for r in rows
                    if any(score["fp"] or score["fn"] for score in r.get("scores", {}).values())
                ],
                "rounds_c": dict(
                    Counter(
                        ("gold_positive" if r.get("gold") else "gold_negative")
                        + "/"
                        + (
                            "prediction_positive"
                            if r.get("predictions", {}).get("C")
                            else "prediction_negative"
                        )
                        for r in rows
                        if "scores" in r
                    )
                ),
                "paired_call_reduction": ratio(planned[name] - eligible, planned[name])
                if len(rows) == planned[name] and all("prefilter" in r for r in rows)
                else None,
            }
            if result["ablation"]["alignment_review_ids"] and result["state"] == "MEASURED":
                result["state"] = "NEEDS_REVIEW"
        if name == "scheduler":
            expected = sum(len(item["expected"]["keys"]) for item in cases[name])
            successful = sum(r.get("trigger_successes", 0) for r in rows)
            restarts = [item for item in cases[name] if item.get("restart")]
            result["triggers"] = {
                "expected": expected,
                "successes": successful,
                "rate": ratio(successful, expected),
                "actual": sum(r.get("actual_triggers", 0) for r in rows),
                "runs": sum(r.get("actual_runs", 0) for r in rows),
                "duplicate_runs": sum(r.get("duplicate_runs", 0) for r in rows),
                "orphan_runs": sum(len(r.get("orphan_runs", [])) for r in rows),
                "duplicate_notifications": sum(r.get("duplicate_notifications", 0) for r in rows),
                "waiting_calls": sum(r.get("waiting_calls", 0) for r in rows),
                "expected_restart_cases": len(restarts),
                "passed_restart_cases": sum(
                    bool(r.get("restart")) and r["status"] == "PASS" for r in rows
                ),
                "observed_process_restarts": sum(bool(r.get("restart_child_pid")) for r in rows),
            }
            wall = entries(output / "scheduler-wall.jsonl")
            supplemental = entries(output / "scheduler-real.jsonl")
            result["real_model_supplement"] = dict(Counter(r["status"] for r in supplemental))
            result["wall"] = {}
            for kind in ("ONCE", "JOB_STATUS"):
                times = [r["delay_ms"] for r in wall if r["kind"] == kind and r["status"] == "PASS"]
                result["wall"][kind] = {
                    "n": len(times),
                    "mean_ms": mean(times) if times else None,
                    "p50_ms": percentile(times, 0.5),
                    "p95_ms": percentile(times, 0.95),
                    "max_ms": max(times, default=None),
                }
    dump(output / "review_queue.json", pending)
    dump(output / "summary.json", totals)
    return totals
