"""冻结、评分分母及脱敏约束。"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples"))

from p16.agent import approves
from p16.common import FIXTURES, manifest, redact, safe_path
from p16.report import read_review
from p16.scoring import bounds, match, percentile, prf


def test_matching_counts_surplus_and_does_not_reuse_candidate():
    elements = [{"one", "two"}, {"two"}]
    scores = match(
        elements, ["two", "one", "two", "wrong"], lambda expected, actual: actual in expected
    )
    assert scores == prf(2, 2, 0)
    assert match(elements, ["two"], lambda expected, actual: actual in expected)["fn"] == 1
    assert prf(0, 0, 0)["f1"] is None


def test_unrun_and_failure_stay_in_denominator():
    result = bounds(
        [{"status": status} for status in ("PASS", "FAIL", "NEEDS_REVIEW", "TIMEOUT")], 5
    )
    assert result == {"pass": 1, "pending": 1, "n": 5, "lower": 0.2, "upper": 0.4}
    assert percentile([10, 40, 20], 0.95) == 40


def test_approval_critical_fields_and_equivalent_time():
    rule = {
        "name": "create_schedule",
        "args": {"event": {"title": "合成事件", "start_at": "2030-04-04T11:00:00+08:00"}},
    }
    action = {
        "name": "create_schedule",
        "args": {
            "event": {
                "title": "合成事件",
                "start_at": "2030-04-04T03:00:00Z",
                "timezone": "Asia/Shanghai",
            }
        },
    }
    assert approves(action, rule)
    action["args"]["event"]["end_at"] = "2030-04-04T04:00:00Z"
    assert not approves(action, rule)


def test_redaction_and_unsafe_output(tmp_path):
    assert redact({"x": ["Bearer demo-credential", "https://local.invalid?q=example"]}) == {
        "x": ["[REDACTED]", "[REDACTED]"]
    }
    pointer = tmp_path / "symlink"
    pointer.symlink_to(tmp_path)
    with pytest.raises(ValueError, match="SYMLINK"):
        safe_path(pointer / "child")


def test_manifest_covers_documents_and_matches_frozen_manifest():
    frozen = FIXTURES / "manifest.json"
    actual = manifest()
    if frozen.exists():
        assert json.loads(frozen.read_text()) == actual
    assert len([file for file in actual["files"] if file.startswith("rag/corpus/")]) == 14
    for file, size in (
        ("agent.json", 100),
        ("rag/gold.json", 50),
        ("discovery.json", 100),
        ("scheduler.json", 200),
    ):
        rows = json.loads((FIXTURES / file).read_text())
        assert len(rows) == len({row["id"] for row in rows}) == size


def test_review_requires_reason_and_explicit_rag_support(tmp_path):
    path = tmp_path / "review.json"
    path.write_text(json.dumps([{"id": "R01", "status": "PASS", "reason": "checked"}]))
    rows = [{"id": "R01", "status": "NEEDS_REVIEW"}]
    with pytest.raises(ValueError, match="RAG_SUPPORT"):
        read_review(path, rows)
    path.write_text(
        json.dumps(
            [{"id": "R01", "status": "PASS", "reason": "checked", "supported_correct": False}]
        )
    )
    assert read_review(path, rows)["R01"]["status"] == "PASS"
