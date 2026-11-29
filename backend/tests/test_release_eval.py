"""冻结语料、可复用评分、依赖缺失与脱敏，无需外部请求。"""

import hashlib
import importlib
import json
from pathlib import Path

import pytest

from minideerflow.config import Settings

BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture
def release(monkeypatch):
    monkeypatch.syspath_prepend(str(BACKEND / "examples"))
    return importlib.import_module("release_eval")


def test_release_frozen_set_and_previous_gold_sha(release):
    assert release.dataset_sha(release.FIXTURES) == release.FROZEN_SHA
    p10 = BACKEND / "tests/fixtures/knowledge_p10/gold.json"
    assert hashlib.sha256(p10.read_bytes()).hexdigest() == (
        "e7c93d7eae9a709ba815bb04076a753ba4e2e41c4fd3ef2cd9cf9d4586cd78f5"
    )
    cases = json.loads((release.FIXTURES / "gold.json").read_bytes())["questions"]
    assert len({case["id"] for case in cases}) == 12
    for case in cases:
        for fact in case["required"]:
            text = (release.FIXTURES / fact["file"]).read_text()
            assert fact["text"] in text and fact["section"] in text
    assert max(len(case["required"]) for case in cases) > 5
    assert {case["outcome"] for case in cases} == {"answer", "conflict", "insufficient"}


def test_versioned_aliases_units_conflicts_and_missing(release):
    cases = {
        c["id"]: c for c in json.loads((release.FIXTURES / "gold.json").read_bytes())["questions"]
    }
    assert release.score_answer(cases["S3"], "On Thursdays.")
    assert release.score_answer(cases["E2"], "Use 1,850mL.")
    assert not release.score_answer(cases["E2"], "Use 11.85 liters.")
    assert not release.score_answer(cases["E2"], "Use 1.85 kPa.")
    assert not release.score_answer(cases["E1"], "Use 18.9 kPa.")
    assert not release.score_answer(cases["M3"], "18.4 kPa and 2.65 liters only.")
    assert release.score_answer(cases["C1"], "Both records conflict: 41kPa and 46 kPa.")
    assert not release.score_answer(cases["C1"], "41 kPa or 46 kPa.")
    assert release.score_answer(cases["U1"], "The serial number is not documented.")


def test_failures_count_and_missing_answers_stay_out_of_recall(release):
    retrieval = [
        {
            "question": "U1",
            "strategy": "dense5",
            "group": "missing",
            "found": 0,
            "required": 0,
            "diagnostics": {"degraded_reasons": []},
        },
        {
            "question": "S1",
            "strategy": "dense5",
            "group": "semantic",
            "found": 0,
            "required": 1,
            "recall5": 0,
            "diagnostics": {"degraded_reasons": ["TIMEOUT"]},
        },
    ]
    runs = [
        {
            "strategy": "agentic",
            "group": "semantic",
            "status": "FAILED",
            "correct": False,
            "supported_correct": False,
        },
        {
            "strategy": "agentic",
            "group": "missing",
            "status": "SUCCEEDED",
            "correct": True,
            "supported_correct": True,
        },
    ]
    result = release.summarize(retrieval, runs)
    search = result["retrieval"]["dense5"]
    assert search["all"]["degraded_or_error"] == 1 and search["all"]["micro_recall5"] == 0
    assert search["missing"]["micro_recall5"] is None
    agent = result["agent"]["agentic"]["all"]
    assert (
        agent["questions"] == 2
        and agent["failed_run_count"] == 1
        and agent["supported_correct"] == 1
    )


def test_run_isolation_and_failure_report_excludes_secret(release, tmp_path, monkeypatch):
    secret = "test-only-do-not-log-credential"
    origin = Settings(
        _env_file=None,
        model_name="synthetic-model",
        model_api_key=secret,
        model_base_url="https://example.invalid/private?secret=" + secret,
    )
    monkeypatch.setattr(release, "get_settings", lambda: origin)
    monkeypatch.setattr(
        release, "git_identity", lambda: {"git_sha": "test", "worktree_dirty": False}
    )

    def fail(suite, directory, config):
        raise OSError(f"/private/local/path {secret}")

    monkeypatch.setattr(release, "run_configured", fail)
    missing = release.execute("rag", release.FIXTURES, tmp_path)
    failed = release.execute("files", release.FIXTURES, tmp_path)
    assert missing["status"] == "NOT_RUN_EXTERNAL_DEPENDENCY"
    assert failed == {"status": "BLOCKED", "code": "OSError"}
    assert len(list(tmp_path.glob("*/manifest.json"))) == 2
    for file in tmp_path.glob("*/*.json"):
        value = file.read_text()
        assert all(word not in value for word in (secret, "/private/local/path", "example.invalid"))
    isolated = release.isolate(origin, tmp_path / "isolation", "files")
    assert isolated.runtime_db_path != origin.runtime_db_path
    assert isolated.checkpoint_db_path != isolated.runtime_db_path
    assert isolated.workspace_root_path.parent == isolated.knowledge_chroma_path.parent
    assert not isolated.memory_enabled and not isolated.hitl_enabled
