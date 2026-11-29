"""应用运行摘要只接受标识、固定分类和数值，远离原始业务正文。"""

import json
import logging
import re
from datetime import UTC, datetime
from uuid import UUID

APP_LOGGER = logging.getLogger("minideerflow")
_CATEGORY = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}", re.ASCII)


def configure_logging(level: str) -> None:
    """遵循现有 LOG_LEVEL；独立 uvicorn 进程也有应用日志输出。"""
    APP_LOGGER.setLevel(level)
    if not APP_LOGGER.hasHandlers():
        APP_LOGGER.addHandler(logging.StreamHandler())
    # HTTP 库的请求行可能含带 query 的 Provider URL。
    for name in ("httpx", "httpx2", "httpcore", "httpcore2", "openai"):
        logging.getLogger(name).setLevel(logging.WARNING)


def log_event(
    event: str,
    *,
    level: int = logging.INFO,
    run_id: str | None = None,
    thread_id: str | None = None,
    task_id: str | None = None,
    status: str | None = None,
    error_code: str | None = None,
    elapsed_ms: int | None = None,
    tool_count: int | None = None,
) -> None:
    """字段白名单不接收 prompt、Provider 异常或工具参数。"""
    record = {"timestamp": datetime.now(UTC).isoformat(), "level": logging.getLevelName(level)}
    for field, value in (("event", event), ("status", status), ("error_code", error_code)):
        if isinstance(value, str) and _CATEGORY.fullmatch(value):
            record[field] = value
    for field, value in (("run_id", run_id), ("thread_id", thread_id), ("task_id", task_id)):
        if isinstance(value, str):
            try:
                record[field] = str(UUID(value))
            except ValueError:
                continue
    for field, value in (("elapsed_ms", elapsed_ms), ("tool_count", tool_count)):
        if type(value) is int and value >= 0:
            record[field] = value
    APP_LOGGER.log(level, json.dumps(record, separators=(",", ":")))


def log_run(event, run, *, elapsed_ms=None, level=logging.INFO):
    """只从权威 Run 取生命周期字段和已登记的工具条数。"""
    log_event(
        event,
        level=level,
        run_id=run.id,
        thread_id=run.thread_id,
        status=run.execution_phase or run.status.value,
        error_code=run.error_code,
        elapsed_ms=elapsed_ms,
        tool_count=len(run.tool_calls),
    )
