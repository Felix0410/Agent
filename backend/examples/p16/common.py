"""独立数据库、固定业务时钟、运行回执和冻结校验。"""

import hashlib
import json
import os
import re
import subprocess
from contextlib import asynccontextmanager, contextmanager, nullcontext
from datetime import datetime
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from langchain_openai.chat_models import base as openai_models
from langchain_openai.chat_models._client_utils import _cached_async_httpx_client
from release_workflows import get, metadata

import minideerflow.main as application
from minideerflow.config import Settings
from minideerflow.runtime import runner as runtime_runner

BACKEND = Path(__file__).resolve().parents[2]
ROOT = BACKEND.parent
FIXTURES = BACKEND / "tests/fixtures/p16"
BASE = "6a503258702eeed8dc88d9bfc0186ef7275e2743"
ZONE = ZoneInfo("Asia/Shanghai")
NOW = datetime(2030, 4, 3, 8, tzinfo=ZONE)
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED"}
_SECRET = re.compile(
    r"(?i)(bearer\s+[^\s]+|(?:sk|ghp|github_pat|xoxb)[_-][\w-]{10,}|"
    r"https?://[^\s\"<>]+|/Users/[^\s\"<>]+)"
)


def redact(value):
    """公开回执只保存合成数据，清除路径、URL 与常见凭据形式。"""
    if isinstance(value, dict):
        return {key: redact(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return _SECRET.sub("[REDACTED]", value)
    return value


def dump(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n")


def load(path):
    return json.loads(path.read_text())


def append(path, data):
    with path.open("a") as stream:
        stream.write(json.dumps(redact(data), ensure_ascii=False, default=str) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def entries(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def hashes(root, files):
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(files)
    }


def manifest():
    files = (p for p in FIXTURES.rglob("*") if p.is_file() and p.name != "manifest.json")
    listing = hashes(FIXTURES, files)
    return {
        "sha256": hashlib.sha256(json.dumps(listing, sort_keys=True).encode()).hexdigest(),
        "files": listing,
    }


def production():
    paths = [
        "backend/src",
        "backend/skills",
        "backend/config",
        "frontend",
        "compose.yaml",
        "backend/pyproject.toml",
        "backend/uv.lock",
    ]
    if git("diff", "--name-only", BASE, "--", *paths) or git(
        "ls-files", "--others", "--exclude-standard", "--", *paths
    ):
        raise ValueError("PRODUCTION_BASELINE_MISMATCH")
    files = [ROOT / name for name in git("ls-files", "--", *paths).splitlines()]
    return {"base": BASE, "files": hashes(ROOT, files)}


def safe_path(path):
    path = path.absolute()
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError("SYMLINK_OUTPUT")
    path = path.resolve()
    if path.is_relative_to(ROOT) or ROOT.is_relative_to(path):
        raise ValueError("OUTPUT_MUST_BE_OUTSIDE_REPOSITORY")
    return path


def settings(env, root, suite, *, wall=False):
    data = root / "data"
    status = root / "status"
    status.mkdir(parents=True, exist_ok=True)
    controlled = suite == "scheduler"
    options = {
        "runtime_db_path": data / "runtime.sqlite3",
        "checkpoint_db_path": data / "checkpoints.sqlite3",
        "workspace_root_path": data / "workspaces",
        "knowledge_chroma_path": data / "chroma",
        "always_on_status_root": status,
        "tavily_api_key": None,
        "mcp_config_path": None,
        "personal_enabled": True,
        "always_on_enabled": True,
        "personal_planner_enabled": True,
        "personal_discovery_enabled": suite == "discovery",
        "personal_timezone": ZONE.key,
        "log_level": "ERROR",
        "always_on_tick_seconds": 5 if wall else 60,
    }
    if controlled:
        options.update(
            knowledge_enabled=False,
            memory_enabled=False,
            experience_learning_enabled=False,
            hitl_enabled=True,
        )
    elif suite == "discovery":
        options.update(
            knowledge_enabled=False, memory_enabled=False, experience_learning_enabled=False
        )
    elif suite == "rag":
        # R 共用只读语料库，关闭跨题记忆和历史，保证独立问答。
        options.update(
            memory_enabled=False,
            experience_learning_enabled=False,
            personal_history_enabled=False,
        )
    return Settings(_env_file=env, **options)


@contextmanager
def isolated(config, clock=None, *, factory=None, wall=False):
    """隔离应用生命周期。时钟注入仅用于受控场景。"""
    # TestClient 每次创建新事件循环。锁定版本的 SDK 全局连接池仍可能持有上一循环。
    # 重置评测进程缓存，当前 case 内仍按生产方式复用同一传输。
    _cached_async_httpx_client.cache_clear()
    transports = set()
    get_transport = openai_models._get_default_async_httpx_client

    def tracked_transport(*args, **kwargs):
        transport = get_transport(*args, **kwargs)
        transports.add(transport)
        return transport

    api = application.create_app()
    lifespan = api.router.lifespan_context

    @asynccontextmanager
    async def cleanup(app):
        try:
            async with lifespan(app):
                yield
        finally:
            # 先结束生产 worker，再在所属事件循环关闭 SDK 连接。
            for transport in transports:
                await transport.aclose()
            _cached_async_httpx_client.cache_clear()

    api.router.lifespan_context = cleanup
    with (
        patch.object(application, "get_settings", lambda: config),
        patch.object(openai_models, "_get_default_async_httpx_client", tracked_transport),
        patch.object(runtime_runner, "build_chat_model", factory) if factory else nullcontext(),
        TestClient(api) as client,
    ):
        app = client.app.state
        if not wall:
            client.portal.call(app.always_on.scheduler.shutdown)
            if clock is None:
                clock = lambda: NOW
            app.personal.clock = clock
            app.always_on.clock = clock
        yield client


def request(client, path, body=None, *, method="POST"):
    return client.request(method, path, json=body).raise_for_status().json()


def write(client, path, body, *, method="POST"):
    return request(client, path, {**body, "idempotency_key": str(uuid4())}, method=method)


def poll(read, seconds):
    deadline = monotonic() + seconds
    while True:
        result = read()
        if result is not None:
            return result
        if monotonic() >= deadline:
            raise TimeoutError
        sleep(0.1)


def wait(client, identifier, timeout, *, approval=True):
    path = f"/api/runs/{identifier}"

    def terminal():
        run = get(client, path)
        paused = approval and run["execution_phase"] == "WAITING_APPROVAL"
        return run if paused or run["status"] in TERMINAL else None

    try:
        return poll(terminal, timeout)
    except TimeoutError:
        client.post(path + "/cancel")
        return get(client, path) | {"status": "EVAL_TIMEOUT", "error_code": "EVAL_TIMEOUT"}


def run_turn(client, thread, message, timeout):
    identifier = request(client, f"/api/threads/{thread}/runs", {"message": message})["run_id"]
    return wait(client, identifier, timeout)


def receipt(client, run):
    return metadata(client, run) | {
        "answer": run["answer"],
        "tools": [
            {key: trace.get(key) for key in ("name", "ok", "args", "result", "execution_state")}
            for trace in run["tool_calls"]
        ],
    }


def error_code(exc):
    response = getattr(exc, "response", None)
    if response is not None and hasattr(response, "status_code"):
        try:
            data = response.json()
        except (TypeError, ValueError):
            data = None
        if isinstance(data, dict):
            detail = data.get("detail")
            fields = detail if isinstance(detail, dict) else data
            value = fields.get("error_code") or fields.get("code")
            if isinstance(value, str) and re.fullmatch(r"[A-Z0-9_]+", value):
                return value
        return f"HTTP_{response.status_code}"
    value = getattr(exc, "code", None)
    return (
        value
        if isinstance(value, str) and re.fullmatch(r"[A-Z0-9_]+", value)
        else type(exc).__name__
    )
