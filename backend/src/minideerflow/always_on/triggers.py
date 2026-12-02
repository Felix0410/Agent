"""按本地日历计算时刻，并检测受限的实验与 SQL 状态。"""

import asyncio
import json
import math
import os
import re
import stat
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

from minideerflow.always_on.models import ExternalStatus, aware, utc
from minideerflow.personal.models import PersonalError, zone

DAY = timedelta(days=1)
MAX_FILE = 65536
# 状态产物只允许简短的结果数据，秘密字段或常见凭据不能进入快照。
_SENSITIVE = re.compile(
    r"(?i)(password|secret|credential|api[_ -]?key|bearer\s|-----BEGIN|(?:^|[^\w])(?:sk|ghp|github_pat|xoxb)[_-][\w-]{8,})"
)
_RESULT_FIELDS = {"metrics", "summary", "error_code"}


@dataclass(frozen=True)
class ProbeResult:
    outcome: str
    reason: str
    facts: dict = field(default_factory=dict)


def occurrence(trigger, now, *, future):
    """在 IANA 本地日历搜索，有歧义取 fold=0，跳过不存在的时刻。"""
    tz = zone(trigger["timezone"])
    day = now.astimezone(tz).date()
    wall = time.fromisoformat(trigger["local_time"])
    for step in range(15):
        local_day = day + timedelta(days=step if future else -step)
        if trigger["cadence"] == "WEEKLY" and local_day.weekday() != trigger["weekday"]:
            continue
        naive = datetime.combine(local_day, wall)
        value = naive.replace(tzinfo=tz, fold=0).astimezone(UTC)
        if value.astimezone(tz).replace(tzinfo=None) != naive:
            continue
        if (value > now) if future else (value <= now):
            return value
    raise ValueError("No calendar occurrence")


def safe_root(settings):
    """只接受部署者提供的独立目录，避免探测仓库和应用数据。"""
    root = settings.always_on_status_root
    if root is None:
        return None
    root = Path(root).absolute()
    if any(path.is_symlink() for path in (root, *root.parents)):
        return None
    resolved = root.resolve()
    # 容器源码位于 /app/src；没有仓库根时保护 /app，避免误禁整个文件系统。
    source_root = Path(__file__).resolve().parents[3]
    project_root = (
        source_root.parent if (source_root.parent / "AGENTS.md").is_file() else source_root
    )
    protected = (
        project_root,
        settings.runtime_db_path.parent.resolve(),
        settings.checkpoint_db_path.parent.resolve(),
        settings.workspace_root_path.resolve(),
        (settings.knowledge_chroma_path or settings.runtime_db_path.parent / "chroma").resolve(),
    )
    if any(resolved.is_relative_to(path) or path.is_relative_to(resolved) for path in protected):
        return None
    return root if root.is_dir() and os.access(root, os.R_OK | os.X_OK) else None


def _safe_result(result):
    if result is None:
        return {}
    if not set(result) <= _RESULT_FIELDS:
        raise ValueError("Invalid result fields")
    metrics = result.get("metrics", {})
    if (
        not isinstance(metrics, dict)
        or len(metrics) > 100
        or any(
            not re.fullmatch(r"[A-Za-z0-9_. -]{1,64}", key)
            or type(value) not in (int, float)
            or not math.isfinite(value)
            for key, value in metrics.items()
        )
    ):
        raise ValueError("Invalid metrics")
    for key in ("summary", "error_code"):
        if key in result and (
            not isinstance(result[key], str)
            or len(result[key]) > (1000 if key == "summary" else 80)
        ):
            raise ValueError("Invalid result text")
    wire = json.dumps(result, ensure_ascii=False, allow_nan=False)
    if len(wire.encode()) > 16384 or _SENSITIVE.search(wire):
        raise ValueError("Unsafe result")
    return result


def _open_root(root):
    # 逐级打开目录并拒绝 symlink 替换，最后只使用稳定的目录 fd。
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(root.anchor, flags)
    try:
        for part in root.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def read_status(root, job_id):
    """同目录 fd 安全读取普通文件，拒绝越界、阻塞文件及超限 JSON。"""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job_id):
        raise ValueError("Invalid job ID")
    try:
        directory = _open_root(root)
    except FileNotFoundError as exc:
        raise ValueError("Status root unavailable") from exc
    try:
        fd = os.open(
            job_id + ".json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
        )
        with os.fdopen(fd, "rb") as source:
            attrs = os.fstat(source.fileno())
            if not stat.S_ISREG(attrs.st_mode) or attrs.st_nlink != 1 or attrs.st_size > MAX_FILE:
                raise ValueError("Invalid file")
            data = source.read(MAX_FILE + 1)
            if len(data) > MAX_FILE:
                raise ValueError("Oversize status")

        def strict_object(pairs):
            result = dict(pairs)
            if len(result) != len(pairs):
                raise ValueError("Duplicate JSON key")
            return result

        record = ExternalStatus.model_validate(
            json.loads(data.decode("utf-8"), object_pairs_hook=strict_object)
        )
        # 路径内记录先通过完整时间校验，再由探测器判断新旧。
        aware(record.updated_at)
        if record.job_id != job_id:
            raise ValueError("Wrong job ID")
        return record, _safe_result(record.result)
    finally:
        os.close(directory)


async def check(task, now, repository, root):
    """检查结果只包含必要事实，异常正文不会写入检查日志。"""
    if task["expires_at"] and now >= aware(task["expires_at"]):
        return ProbeResult("EXPIRED", "DEADLINE")
    trigger = task["trigger"]
    kind = trigger["type"]
    if kind == "ONCE":
        due = aware(trigger["at"])
        if now - due > DAY:
            return ProbeResult("EXPIRED", "MISSED_WINDOW")
        return ProbeResult("READY", "TIME_DUE", {"due": utc(due), "key": "once"})
    if kind == "RECURRING":
        due = occurrence(trigger, now, future=False)
        return ProbeResult(
            "READY",
            "TIME_DUE",
            {
                "key": utc(due),
                "due": utc(due),
                "skipped_older": utc(due) != task["next_check_at"],
            },
        )
    if kind == "SCHEDULE_REMINDER":
        schedule = await repository.schedule(trigger["schedule_id"])
        if not schedule or schedule["status"] != "ACTIVE":
            return ProbeResult("TERMINAL_FAILED", "SCHEDULE_CANCELLED")
        due = aware(schedule["start_at"]) - timedelta(minutes=trigger["offset_minutes"])
        facts = {"due": utc(due), "key": f"schedule:{schedule['id']}", "schedule": schedule}
        if now - due > DAY:
            return ProbeResult("EXPIRED", "MISSED_WINDOW")
        return ProbeResult("READY" if due <= now else "WAITING", "SCHEDULE_DUE", facts)
    if kind == "RUN_DEPENDENCY":
        dep = await repository.predecessor(trigger)
        if not dep or dep["status"] in {"FAILED", "CANCELLED", "SKIPPED", "EXPIRED"}:
            return ProbeResult("TERMINAL_FAILED", "PREDECESSOR_FAILED")
        if dep["status"] == "SUCCEEDED":
            return ProbeResult(
                "READY", "PREDECESSOR_SUCCEEDED", {"key": "once", "predecessor": dep}
            )
        return ProbeResult("WAITING", "PREDECESSOR_WAITING")
    if root is None:
        return ProbeResult("ERROR", "JOB_STATUS_UNAVAILABLE")
    try:
        async with asyncio.timeout(4):
            record, result = await asyncio.to_thread(read_status, root, trigger["job_id"])
        changed = aware(record.updated_at)
        if changed > now + timedelta(minutes=5):
            return ProbeResult("ERROR", "JOB_CLOCK_SKEW")
        if changed < aware(task["created_at"]):
            return ProbeResult("WAITING", "JOB_STATUS_STALE")
    except FileNotFoundError:
        return ProbeResult("WAITING", "JOB_NOT_REGISTERED")
    except (OSError, TimeoutError, ValueError, PersonalError, RecursionError, OverflowError):
        return ProbeResult("ERROR", "JOB_STATUS_INVALID")
    if record.status in {"FAILED", "CANCELLED"}:
        return ProbeResult("TERMINAL_FAILED", f"JOB_{record.status}")
    if record.status == "SUCCEEDED":
        return ProbeResult(
            "READY",
            "JOB_SUCCEEDED",
            {
                "key": "once",
                "job_id": record.job_id,
                "status": record.status,
                "updated_at": utc(changed),
                "result": result,
            },
        )
    return ProbeResult("WAITING", f"JOB_{record.status}")
