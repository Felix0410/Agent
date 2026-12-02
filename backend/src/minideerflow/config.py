"""运行配置与本地环境变量加载。"""

from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """应用配置：基础服务可独立启动，模型字段仅在调用 Agent 时校验。"""

    # 从仓库根目录加载本地 .env，避免 PyCharm 与终端工作目录不同导致读取失败。
    # 真实环境变量优先于 .env；密钥字段使用 SecretStr，禁止日志输出明文。
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[3] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    minideerflow_port: int = Field(default=8000, ge=1, le=65535)
    personal_enabled: bool = False
    always_on_enabled: bool = False
    personal_planner_enabled: bool = False
    personal_discovery_enabled: bool = False
    discovery_timeout_seconds: float = Field(default=15, ge=5, le=30)
    always_on_tick_seconds: int = Field(5, ge=1, le=60)
    always_on_probe_concurrency: int = Field(4, ge=1, le=8)
    always_on_max_tasks: int = Field(200, ge=1, le=200)
    always_on_status_root: Path | None = None
    personal_history_enabled: bool = False
    personal_timezone: str = "Asia/Shanghai"
    memory_enabled: bool = False
    experience_learning_enabled: bool = False
    memory_allow_remote_embedding: bool = False
    memory_recall_timeout_seconds: float = Field(default=3, gt=0, le=10)
    memory_extract_timeout_seconds: float = Field(default=20, gt=0, le=60)
    knowledge_hybrid_enabled: bool = True
    knowledge_retrieval_candidates: int = Field(default=20, ge=5, le=50)
    knowledge_enabled: bool = False
    knowledge_chroma_path: Path | None = None
    embedding_model: str | None = None
    embedding_api_key: SecretStr | None = None
    embedding_base_url: str | None = None
    embedding_batch_size: int = Field(default=16, ge=1, le=64)
    embedding_timeout_seconds: float = Field(default=30, gt=0, le=120)
    rerank_model: str | None = None
    knowledge_max_pages: int = Field(default=100, ge=1, le=100)
    knowledge_max_chunks: int = Field(default=2000, ge=1, le=2000)
    tavily_api_key: SecretStr | None = None
    mcp_config_path: Path | None = None
    model_name: str | None = None
    model_api_key: SecretStr | None = None
    model_base_url: str | None = None
    model_timeout_seconds: float = Field(default=45, gt=0, le=300)
    # 默认数据目录固定在 backend 下，避免 PyCharm 与终端从不同 cwd 创建多份库。
    runtime_db_path: Path = Path(__file__).resolve().parents[2] / "data/runtime.sqlite3"
    checkpoint_db_path: Path = Path(__file__).resolve().parents[2] / "data/checkpoints.sqlite3"
    workspace_root_path: Path = Path(__file__).resolve().parents[2] / "data/workspaces"
    run_max_concurrency: int = Field(default=2, ge=1, le=2)
    run_queue_size: int = Field(default=8, ge=1, le=8)
    # P06 持久Run最长600秒，与前端720秒轮询配套；P01单轮仍为45秒。
    run_timeout_seconds: float = Field(default=600, gt=0, le=600)
    # 未知窗口不猜模型规格；官方近似Token/消息数只触发摘要，不作为执行许可。
    hitl_enabled: bool = False
    loop_detection_enabled: bool = True
    loop_warn_threshold: int = Field(default=3, ge=1)
    loop_hard_threshold: int = Field(default=5, ge=2)
    loop_window_size: int = Field(default=20, ge=2)
    summarization_enabled: bool = True
    summarization_trigger_tokens: int = Field(default=32000, ge=128, le=1000000)
    summarization_trigger_messages: int = Field(default=0, ge=0, le=1000)
    summarization_keep_messages: int = Field(default=10, ge=2, le=100)
    summarization_trim_tokens: int = Field(default=15564, ge=128, le=1000000)
    summarization_model_name: str | None = None
    # 已确认的窗口仅用于更早触发摘要，不作为本地执行许可。
    model_context_window_tokens: int | None = Field(default=None, ge=128, le=2000000)
    subagent_timeout_seconds: float = Field(default=35, gt=0, le=35)
    subagent_recursion_limit: int = Field(default=14, ge=2, le=14)
    max_subagent_concurrency: int = Field(default=3, ge=1, le=3)
    max_subagent_calls_per_run: int = Field(default=4, ge=1, le=4)

    @field_validator("personal_timezone")
    @classmethod
    def validate_personal_timezone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("PERSONAL_TIMEZONE must name an available IANA timezone") from None
        return value

    @field_validator("model_context_window_tokens", mode="before")
    @classmethod
    def optional_window(cls, value):
        """Compose 的空值与原生未配置窗口含义相同。"""
        return None if value == "" else value

    @field_validator("mcp_config_path", mode="before")
    @classmethod
    def mcp_path(cls, value):
        """空配置不连接；相对路径以backend为准，不依赖IDE工作目录。"""
        if value is None or value == "":
            return None
        path = Path(value).expanduser()
        return path if path.is_absolute() else Path(__file__).resolve().parents[2] / path

    @field_validator("runtime_db_path", "checkpoint_db_path", mode="before")
    @classmethod
    def resolve_database_path(cls, value: str | Path) -> Path:
        """相对配置也以 backend 为基准，保持从 PyCharm/终端启动的一致性。"""
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = Path(__file__).resolve().parents[2] / path
        return path.resolve()

    @field_validator("knowledge_chroma_path", mode="before")
    @classmethod
    def chroma_path(cls, value: str | Path | None) -> Path | None:
        """默认使用业务库同级的 Chroma 目录，独立于 Workspace。"""
        return cls.resolve_database_path(value) if value else None

    @model_validator(mode="after")
    def separate_database_files(self) -> "Settings":
        """业务库与 Graph 库必须分开，不能误认为两者有原子事务。"""
        if self.personal_planner_enabled and not (self.personal_enabled and self.always_on_enabled):
            raise ValueError(
                "PERSONAL_PLANNER_ENABLED requires PERSONAL_ENABLED and ALWAYS_ON_ENABLED"
            )
        if self.personal_discovery_enabled and not self.personal_planner_enabled:
            raise ValueError("PERSONAL_DISCOVERY_ENABLED requires PERSONAL_PLANNER_ENABLED")
        if self.personal_history_enabled and not self.personal_enabled:
            raise ValueError("PERSONAL_HISTORY_ENABLED requires PERSONAL_ENABLED")
        if self.always_on_enabled and not self.personal_enabled:
            raise ValueError("ALWAYS_ON_ENABLED requires PERSONAL_ENABLED")
        if not self.loop_warn_threshold < self.loop_hard_threshold <= self.loop_window_size:
            raise ValueError("loop thresholds must satisfy warn < hard <= window")
        if (
            self.summarization_trigger_messages
            and self.summarization_trigger_messages <= self.summarization_keep_messages
        ):
            raise ValueError("summary message trigger must exceed retained messages")
        if self.runtime_db_path == self.checkpoint_db_path:
            raise ValueError("runtime and checkpoint databases must use separate files")
        if any(
            path == self.workspace_root_path or path.is_relative_to(self.workspace_root_path)
            for path in (self.runtime_db_path, self.checkpoint_db_path)
        ):
            raise ValueError("workspace must not contain runtime databases")
        return self

    @field_validator("always_on_status_root", mode="before")
    @classmethod
    def optional_status_root(cls, value):
        """空配置等同于未挂载目录，保留路径供无跟随校验。"""
        return value or None

    @field_validator("workspace_root_path", mode="before")
    @classmethod
    def workspace_path(cls, value: str | Path) -> Path:
        """不 resolve 工作区 symlink，交给存储层逐级无跟随校验。"""
        import os

        path = Path(value).expanduser()
        if not path.is_absolute():
            path = Path(__file__).resolve().parents[2] / path
        return Path(os.path.abspath(path))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """复用同一份已解析配置；修改 .env 后需要重启进程或显式清缓存。"""
    return Settings()
