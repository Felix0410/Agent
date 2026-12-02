"""日历边界与专用状态文件读取，不连接模型。"""

import json
import os
from datetime import UTC, datetime

import pytest

from minideerflow.always_on.triggers import occurrence, read_status
from minideerflow.personal.models import PersonalError


def test_dst_gap_fold_and_weekly():
    daily = {"timezone": "America/New_York", "cadence": "DAILY", "local_time": "02:30"}
    assert occurrence(daily, datetime(2026, 3, 8, tzinfo=UTC), future=True) == datetime(
        2026, 3, 9, 6, 30, tzinfo=UTC
    )
    weekly = daily | {"cadence": "WEEKLY", "weekday": 6, "local_time": "01:30"}
    first = datetime(2026, 11, 1, 5, 30, tzinfo=UTC)
    assert occurrence(weekly, datetime(2026, 11, 1, tzinfo=UTC), future=True) == first
    assert occurrence(weekly, datetime(2026, 11, 1, 6, 45, tzinfo=UTC), future=False) == first
    assert occurrence(weekly, first, future=True) == datetime(2026, 11, 8, 6, 30, tzinfo=UTC)


def test_status_reader_validates_file_and_untrusted_result(tmp_path):
    root = tmp_path.resolve()
    path = root / "job.json"
    data = {
        "job_id": "job",
        "status": "SUCCEEDED",
        "updated_at": "2030-01-01T00:00:00Z",
        "result": {"metrics": {"psnr": 30.5}},
    }
    path.write_text(json.dumps(data))
    assert read_status(root, "job")[1] == {"metrics": {"psnr": 30.5}}
    for contents in (
        b"x" * 65537,
        b'{"job_id":"job","job_id":"other"}',
        json.dumps(data | {"result": {"summary": "api_key=example"}}).encode(),
        json.dumps(data | {"result": {"metrics": {"psnr": float("nan")}}}).encode(),
        json.dumps(data | {"job_id": "wrong"}).encode(),
        json.dumps(data | {"updated_at": "2030-01-01T00:00:00"}).encode(),
    ):
        path.write_bytes(contents)
        with pytest.raises((ValueError, PersonalError)):
            read_status(root, "job")
    with pytest.raises(ValueError):
        read_status(root, "../job")
    path.unlink()
    other = root / "other.json"
    other.write_text(json.dumps(data))
    os.link(other, path)
    with pytest.raises(ValueError):
        read_status(root, "job")
    path.unlink()
    path.symlink_to(other)
    with pytest.raises(OSError):
        read_status(root, "job")
    path.unlink()
    os.mkfifo(path)
    with pytest.raises(ValueError):
        read_status(root, "job")


def test_standalone_source_root_allows_read_only_sibling_mount(monkeypatch, tmp_path):
    from minideerflow.always_on import triggers
    from minideerflow.config import Settings

    root = tmp_path.resolve()
    app = root / "app"
    external = root / "mount"
    external.mkdir()
    module = app / "src/minideerflow/always_on/triggers.py"
    module.parent.mkdir(parents=True)
    monkeypatch.setattr(triggers, "__file__", str(module))
    settings = Settings(
        always_on_status_root=external,
        runtime_db_path=app / "data/runtime.sqlite3",
        checkpoint_db_path=app / "data/checkpoints.sqlite3",
        workspace_root_path=app / "data/workspaces",
    )
    assert triggers.safe_root(settings) == external
    assert triggers.safe_root(settings.model_copy(update={"always_on_status_root": app})) is None
