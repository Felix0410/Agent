"""核验缺失数据及配对边界。"""

import importlib
from pathlib import Path


def test_audit_reports_failed_and_seed_mismatch(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "examples"))
    audit = importlib.import_module("personal_ragas_audit")
    item = {"id": "F001", "group": "fusion", "required": [{"fact_id": "f1"}], "outcome": "answered"}
    failed = {"group": "P2", "status": "SEED_FAILED"}
    assert audit.audit_one(item, failed)["facts"]["f1"]["state"] == "unknown"
    base = {
        "case": "F001",
        "group": "P1",
        "status": "SUCCEEDED",
        "initial_state": {"clock": "first"},
    }
    candidate = base | {"group": "P2", "initial_state": {"clock": "second"}}
    assert audit.pair_differences([base, candidate])["P1-P2"][0]["status"] == "SEED_MISMATCH"
    assert audit.stats([])["mean"] is None
