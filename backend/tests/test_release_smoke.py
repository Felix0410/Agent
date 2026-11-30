"""检查 Compose 的发布边界及可选的隔离部署 smoke。"""

import os
from pathlib import Path

import httpx
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_compose_only_publishes_frontend_and_mounts_named_volumes():
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text())
    services = compose["services"]
    backend, frontend = services["backend"], services["frontend"]
    assert set(services) == {"backend", "frontend"}
    assert not backend.get("ports") and "network_mode" not in backend
    assert len(frontend["ports"]) == 1 and frontend["ports"][0].startswith("127.0.0.1:")
    assert "environment" not in frontend and "args" not in frontend["build"]
    assert set(backend["volumes"]) == {"runtime-data:/app/data", "model-cache:/app/model-cache"}
    assert backend["environment"]["RUNTIME_DB_PATH"] != backend["environment"]["CHECKPOINT_DB_PATH"]
    assert "host.docker.internal" not in (ROOT / "compose.yaml").read_text()
    assert frontend["depends_on"]["backend"]["condition"] == "service_healthy"


def test_build_inputs_and_sse_proxy_are_bounded():
    backend = (ROOT / "backend/Dockerfile").read_text()
    frontend = (ROOT / "frontend/Dockerfile").read_text()
    nginx = (ROOT / "frontend/nginx.conf").read_text()
    assert "uv sync --locked --no-dev --no-install-project" in backend
    assert "COPY skills/public" in backend and "USER 10001:10001" in backend
    assert "npm ci" in frontend and "USER 101:101" in frontend
    assert "proxy_buffering off" in nginx and "proxy_cache off" in nginx
    assert "Last-Event-ID $http_last_event_id" in nginx and "client_max_body_size 12m;" in nginx
    for folder in ("backend", "frontend"):
        assert "**/.env" in (ROOT / folder / ".dockerignore").read_text()


@pytest.mark.skipif(
    not os.getenv("RELEASE_SMOKE_URL"), reason="requires an isolated Compose project"
)
def test_running_compose_same_origin_and_keyless_service():
    """只向显式指定的隔离 Compose 项目写一份合成上传。"""
    base = os.environ["RELEASE_SMOKE_URL"]
    assert base.startswith("http://127.0.0.1:")
    with httpx.Client(base_url=base, timeout=10, trust_env=False) as client:
        assert client.get("/health").raise_for_status().json() == {"status": "ok"}
        assert "Mini DeerFlow" in client.get("/").raise_for_status().text
        # nginx 的尾斜杠重定向必须保留宿主端口，并落到 API 的 404。
        redirect = client.get("/api", follow_redirects=True)
        assert redirect.status_code == 404 and redirect.url.port == httpx.URL(base).port
        assert client.get("/api/route-that-does-not-exist").status_code == 404
        thread = (
            client.post("/api/threads", json={"title": "P12 keyless smoke"})
            .raise_for_status()
            .json()
        )
        path = f"/api/threads/{thread['id']}"
        uploaded = client.post(path + "/files", files={"file": ("compose.txt", b"fixture")})
        assert uploaded.raise_for_status().json()["display_name"] == "compose.txt"
        run = client.post(path + "/runs", json={"message": "Use the model"})
        assert run.status_code == 503 and run.json()["detail"]["code"] == "MODEL_NOT_CONFIGURED"
