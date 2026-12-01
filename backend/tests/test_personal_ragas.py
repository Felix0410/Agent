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


def test_personal_workspace_corpus_is_independently_frozen(monkeypatch):
    runner = evaluator(monkeypatch)
    dataset = runner.DATASETS["personal-rag-gold-2"]
    manifest, rows = runner.frozen_dataset(dataset)
    assert manifest["version"] == "personal-rag-gold-2"
    assert Counter(row["group"] for row in rows) == {
        "exact": 2,
        "semantic": 1,
        "single": 1,
        "cross": 2,
        "history": 2,
        "fusion": 2,
    }
    assert Counter(row["outcome"] for row in rows) == {
        "answered": 6,
        "conflict": 2,
        "insufficient": 2,
    }
    assert set(manifest["smoke_case_ids"]) == {row["id"] for row in rows}
    for row in rows:
        for required in row["required"]:
            if "file" in required:
                assert required["text"] in (dataset / required["file"]).read_text()
            elif required["source"] == "history":
                assert row["seed"]["history_authorized"]
                assert row["seed"]["history"] == required["quote"]
            elif required["source"] == "memory":
                assert required["content"] in row["seed"]["preference"]
            elif required["source"] == "schedule":
                assert required["start_at"] == row["seed"]["schedule"]["start_at"]


def test_v3_split_has_disjoint_document_families(monkeypatch):
    runner = evaluator(monkeypatch)
    dataset = runner.DATASETS["personal-rag-gold-3"]
    manifest, rows = runner.frozen_dataset(dataset)
    split = json.loads((dataset / "split.json").read_text())
    expected = {
        "dev": (6, 6, 4, 6, 6, 4, 8),
        "test": (9, 9, 6, 9, 9, 6, 12),
    }
    assert len({row["profile"] for row in rows}) == len({row["id"] for row in rows}) == 100
    assert sum(bool(row["labels"]) for row in rows) >= 20
    assert set(split["dev"]["documents"]).isdisjoint(split["test"]["documents"])
    families = {}
    for name, counts in expected.items():
        group = [row for row in rows if row["split"] == name]
        assert Counter(row["group"] for row in group) == dict(
            zip(
                ("exact", "semantic", "single", "cross", "history", "memory", "fusion"),
                counts,
                strict=True,
            )
        )
        assert [row["id"] for row in group] == split[name]["case_ids"]
        families[name] = {row["scenario_family"] for row in group}
        for row in group:
            assert row["verification"] == "pending"
            for source in row["required"]:
                if "file" in source:
                    assert source["file"] in split[name]["documents"]
                    assert source["text"] in (dataset / source["file"]).read_text()
                if source["source"] == "history":
                    assert row["seed"]["history_authorized"]
                    assert row["seed"]["history"] == source["quote"]
    assert families["dev"].isdisjoint(families["test"])
    assert set(manifest["smoke_case_ids"]) <= set(split["dev"]["case_ids"])
    assert len(set(manifest["independent_judge_dev_ids"])) == 10
    assert set(manifest["independent_judge_dev_ids"]) <= set(split["dev"]["case_ids"])
    assert runner.frozen_clock(manifest).isoformat() == manifest["clock"]
