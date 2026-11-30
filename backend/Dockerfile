# syntax=docker/dockerfile:1.7
FROM ghcr.io/astral-sh/uv:0.11.7@sha256:240fb85ab0f263ef12f492d8476aa3a2e4e1e333f7d67fbdd923d00a506a516a AS uv-bin
FROM python:3.12.13-slim-bookworm@sha256:4766d8b510c428e595d74b9cc5bbb2fae8e26316fffb4adc89908d79aacd58a2

WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src \
    PATH=/app/.venv/bin:$PATH \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    HF_HOME=/app/model-cache/huggingface \
    XDG_CACHE_HOME=/app/model-cache

# 依赖层只用后端锁。源码从 /app/src 导入，保留公开 Skills 的原相对位置。
COPY --from=uv-bin /uv /usr/local/bin/uv
RUN apt-get update \
    && apt-get install --no-install-recommends -y libgomp1 \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-install-project

RUN groupadd -g 10001 minideerflow \
    && useradd -u 10001 -g 10001 -M -s /usr/sbin/nologin minideerflow \
    && install -o 10001 -g 10001 -d /app/data /app/model-cache
COPY src ./src
COPY skills/public ./skills/public

USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "minideerflow.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log", "--timeout-graceful-shutdown", "10"]
