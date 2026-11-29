"""局部测试隔离：不加载用户 .env、不写真实数据库、不消费模型额度。"""

from collections.abc import Iterator
from pathlib import Path

import pytest

from minideerflow.config import Settings, get_settings


@pytest.fixture(autouse=True)
def isolated_runtime_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    # 1. 在每个测试开始前切断真实配置；显式传入的 Fake 模型仍可正常验证 Agent。
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setenv("RUNTIME_DB_PATH", str(tmp_path / "runtime.sqlite3"))
    monkeypatch.setenv("CHECKPOINT_DB_PATH", str(tmp_path / "checkpoints.sqlite3"))
    monkeypatch.setenv("WORKSPACE_ROOT_PATH", str(tmp_path / "workspaces"))
    get_settings.cache_clear()
    yield
    # 2. 防止 Settings 缓存把临时路径或测试密钥带到下一个测试。
    get_settings.cache_clear()


class DeterministicEmbedding:
    """仅用于流程与隔离测试，固定向量不代表语义模型。"""

    profile_key = "fake-embedding"
    batch_size = 1
    dimension = 2

    def profile(self, dim):
        return f"{self.profile_key}-{dim}"

    def vector(self, text):
        a, b = (1.0, 0.0) if "compass" in text.lower() else (0.0, 1.0)
        return [a, b] + [0.0] * (self.dimension - 2)

    async def embed_documents(self, texts):
        return [self.vector(text) for text in texts]

    async def embed_query(self, text):
        return self.vector(text)


@pytest.fixture
def fake_embeddings(monkeypatch):
    provider = DeterministicEmbedding()
    monkeypatch.setenv("KNOWLEDGE_ENABLED", "true")
    monkeypatch.setenv("EMBEDDING_MODEL", "synthetic")
    monkeypatch.setenv("EMBEDDING_API_KEY", "synthetic")
    monkeypatch.setattr("minideerflow.main.EmbeddingProvider", lambda _: provider)
    return provider
