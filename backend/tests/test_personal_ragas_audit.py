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


def test_schedule_checks_local_offset_title_and_revision(monkeypatch):
    import json

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "examples"))
    audit = importlib.import_module("personal_ragas_audit")
    event = {
        "title": "虚构日程",
        "start_at": "2030-04-05T06:30:00Z",
        "local_start": "2030-04-05T14:30:00+08:00",
        "timezone": "Asia/Shanghai",
        "status": "ACTIVE",
        "revision": 1,
    }
    fact = {"start_at": "2030-04-05T14:30+08:00", "revision": 1}
    schedule = {"title": "虚构日程"}
    assert audit.same_schedule(json.dumps(event), fact, schedule)
    assert not audit.same_schedule(
        json.dumps(event | {"local_start": event["start_at"]}), fact, schedule
    )
    assert not audit.same_schedule(json.dumps(event | {"revision": 2}), fact, schedule)
