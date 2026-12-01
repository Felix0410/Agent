"""冻结范围、版本及采集样本的只读校验。"""

import importlib
import json
from collections import Counter
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]


def evaluator(monkeypatch):
    monkeypatch.syspath_prepend(str(BASE / "examples"))
    return importlib.import_module("personal_ragas_export")


def test_frozen_holdout_and_provenance(monkeypatch):
    runner = evaluator(monkeypatch)
    manifest, rows = runner.frozen_dataset()
    assert len({item["id"] for item in rows}) == 100
    assert Counter(item["group"] for item in rows) == {
        "exact": 15,
        "semantic": 15,
        "single": 15,
        "cross": 15,
        "history": 20,
        "fusion": 20,
    }
    assert sum(item["outcome"] != "answered" for item in rows) == 10
    assert set(manifest["smoke_case_ids"]) <= {item["id"] for item in rows}
    for item in rows:
        for required in item["required"]:
            if "file" in required:
                assert required["text"] in (runner.DATASET / required["file"]).read_text()
            if required.get("source") == "history":
                assert item["seed"]["history_authorized"]
                assert item["seed"]["history"] == required["quote"]


def test_actual_context_shapes_and_time_offset(monkeypatch):
    runner = evaluator(monkeypatch)
    payload = {"hits": [{"chunk_id": "id", "source_text": "short real excerpt"}]}
    assert runner.evidence_rows("search_knowledge", json.dumps(payload)) == [
        ("K:id", "short real excerpt")
    ]
    assert runner.evidence_rows("search_history", "Error") == []
    sample = {"title": "fixture", "status": "ACTIVE", "start_at": "2030-04-05T08:00:00Z"}
    assert runner.schedule_present(
        [json.dumps(sample)], {"title": "fixture", "start_at": "2030-04-05T16:00+08:00"}
    )
