"""FastAPI 应用与 SQLite 资源生命周期；保留 P01 调试入口。"""

import asyncio
import logging
import sqlite3
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI

from minideerflow.always_on.repository import EventRepository
from minideerflow.always_on.scheduler import EventScheduler
from minideerflow.always_on.service import AlwaysOnService
from minideerflow.api.always_on import router as always_on_router
from minideerflow.api.capabilities import router as capabilities_router
from minideerflow.api.demo import router
from minideerflow.api.files import router as files_router
from minideerflow.api.knowledge import router as knowledge_router
from minideerflow.api.knowledge_bases import router as knowledge_bases_router
from minideerflow.api.memory import router as memory_router
from minideerflow.api.memory import run_router as run_memory_router
from minideerflow.api.personal import router as personal_router
from minideerflow.api.personal import run_router as run_history_router
from minideerflow.api.planner import router as planner_router
from minideerflow.api.research import router as research_router
from minideerflow.api.runs import router as runs_router
from minideerflow.api.tasks import router as tasks_router
from minideerflow.api.threads import router as threads_router
from minideerflow.config import get_settings
from minideerflow.core.logging import configure_logging, log_event
from minideerflow.knowledge.embedding import EmbeddingProvider, embedding_configured
from minideerflow.knowledge.lexical import LexicalIndex
from minideerflow.knowledge.library_repository import KnowledgeBaseRepository
from minideerflow.knowledge.repository import KnowledgeRepository
from minideerflow.knowledge.reranker import RerankProvider
from minideerflow.knowledge.service import KnowledgeService
from minideerflow.knowledge.vector_store import ChromaIndex
from minideerflow.memory.extractor import MemoryExtractor
from minideerflow.memory.index import MemoryIndex
from minideerflow.memory.learning import LearningService
from minideerflow.memory.learning_repository import LearningRepository
from minideerflow.memory.repository import MemoryRepository
from minideerflow.memory.service import MemoryService
from minideerflow.memory.worker import MemoryWorker
from minideerflow.personal.history import HistoryIndex
from minideerflow.personal.repository import ScheduleRepository
from minideerflow.personal.service import PersonalService
from minideerflow.planner.discovery_worker import DiscoveryWorker
from minideerflow.planner.service import PlannerService
from minideerflow.research.provider import TavilyProvider
from minideerflow.research.repository import ResearchRepository
from minideerflow.research.service import ResearchService
from minideerflow.runtime.checkpoints import open_checkpointer
from minideerflow.runtime.db import RuntimeDatabase
from minideerflow.runtime.events import EventBus
from minideerflow.runtime.plan_repository import PlanRepository
from minideerflow.runtime.plan_service import PlanService
from minideerflow.runtime.repository import RuntimeRepository
from minideerflow.runtime.runner import RunService
from minideerflow.runtime.task_registry import TaskRegistry
from minideerflow.skills.learned import LearnedSkillStore
from minideerflow.skills.loader import SkillCatalog
from minideerflow.tools.always_on_tools import register_always_on_tools
from minideerflow.tools.history_tools import register_history_tool
from minideerflow.tools.knowledge_tools import register_knowledge_tools
from minideerflow.tools.mcp_adapter import register_mcp_tools
from minideerflow.tools.personal_tools import register_schedule_tools
from minideerflow.tools.planner_tools import register_planner_tools
from minideerflow.tools.registry import ToolRegistry, register_builtin_tools
from minideerflow.tools.research_tools import register_research_tools
from minideerflow.tools.skill_tools import register_skill_tools
from minideerflow.workspace.repository import WorkspaceRepository
from minideerflow.workspace.service import WorkspaceService
from minideerflow.workspace.storage import WorkspaceStorage


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """FastAPI 应用与 SQLite 资源生命周期管理"""
    # 1. 初始化配置
    settings = get_settings()
    configure_logging(settings.log_level)
    async with AsyncExitStack() as stack:
        # 2. 初始化数据库连接
        database = await RuntimeDatabase.open(settings.runtime_db_path)
        stack.push_async_callback(database.close)
        await database.init_schema()
        # 3. 初始化检查点数据库连接
        saver = await stack.enter_async_context(open_checkpointer(settings.checkpoint_db_path))
        # 4. 初始化运行时仓库
        repository = RuntimeRepository(database)
        app.state.database = database
        app.state.checkpointer = saver
        app.state.repository = repository
        # 5. 初始化计划仓库
        app.state.plans = PlanRepository(database)
        await app.state.plans.reconcile_orphaned_subtasks()
        # 6. 初始化工作空间仓库
        storage = WorkspaceStorage(settings.workspace_root_path)
        storage.open()
        stack.callback(storage.close)
        app.state.workspace = WorkspaceService(WorkspaceRepository(database), storage)
        knowledge_repository = KnowledgeRepository(database)
        app.state.knowledge_bases = KnowledgeBaseRepository(database)
        await knowledge_repository.reconcile_orphans()
        if settings.knowledge_enabled:
            try:
                lexical = LexicalIndex(database)
                await lexical.initialize()
                knowledge_repository.lexical = lexical
            except sqlite3.Error:
                logging.getLogger("minideerflow").warning(
                    "Knowledge keyword initialization unavailable"
                )
        embedding = index = None
        if settings.knowledge_enabled and embedding_configured(settings):
            try:
                path = settings.knowledge_chroma_path or settings.runtime_db_path.parent / "chroma"
                if path.resolve().is_relative_to(settings.workspace_root_path.resolve()):
                    raise ValueError("Chroma cannot be stored inside the workspace")
                embedding = EmbeddingProvider(settings)
                index = await asyncio.to_thread(ChromaIndex, path)
            except Exception:  # noqa: BLE001 - 知识依赖失败时保持既有功能可用。
                logging.getLogger("minideerflow").error("Knowledge initialization failed")
        reranker = None
        if index is not None and (settings.rerank_model or "").strip():
            try:
                reranker = RerankProvider(settings)
            except ValueError:
                logging.getLogger("minideerflow").error(
                    "Local knowledge reranker configuration is invalid"
                )
        app.state.knowledge = KnowledgeService(
            knowledge_repository, app.state.workspace, settings, embedding, index, reranker
        )
        stack.push_async_callback(app.state.knowledge.shutdown)
        if knowledge_repository.lexical and knowledge_repository.lexical.state == "dirty":
            await app.state.knowledge.start_lexical_reindex(missing_only=True)
        # 7. 初始化事件总线
        events = EventBus()
        events.start()
        stack.push_async_callback(events.shutdown)
        app.state.events = events
        # 8. 初始化任务注册器
        registry = TaskRegistry(
            settings.max_subagent_concurrency, settings.max_subagent_calls_per_run
        )
        app.state.task_registry = registry
        stack.push_async_callback(registry.shutdown)
        # 9. 初始化工具注册器
        tool_registry = ToolRegistry()
        register_builtin_tools(tool_registry)
        register_knowledge_tools(tool_registry, app.state.knowledge.search_available)
        # 研究服务只连固定Tavily API；无Key保持旧能力且不注册联网工具。
        research_repository = ResearchRepository(database)
        await research_repository.reconcile_orphans()
        key = settings.tavily_api_key
        provider = TavilyProvider(key) if key and key.get_secret_value().strip() else None
        app.state.research = ResearchService(research_repository, provider, app.state.workspace)
        register_research_tools(tool_registry, provider is not None)
        # 10. 初始化 MCP 工具注册器
        await register_mcp_tools(tool_registry, settings.mcp_config_path)
        # 11. 初始化技能工具注册器
        register_skill_tools(tool_registry)
        app.state.personal = PersonalService(ScheduleRepository(database), settings)
        history = HistoryIndex(database, app.state.personal)
        await history.initialize()
        app.state.personal.history = history
        if settings.personal_history_enabled:
            repository.history_index = history
            history.start()
            stack.push_async_callback(history.shutdown)
        register_schedule_tools(tool_registry, settings.personal_enabled)
        register_history_tool(tool_registry, settings.personal_history_enabled)
        app.state.always_on = AlwaysOnService(EventRepository(database), settings)
        repository.event_clock = lambda: app.state.always_on.clock()
        register_always_on_tools(tool_registry, settings.always_on_enabled)
        app.state.planner = PlannerService(database, app.state.personal, settings)
        register_planner_tools(tool_registry, settings.personal_planner_enabled)
        tool_registry.freeze()
        app.state.skill_service = SkillCatalog(tool_registry)
        app.state.tool_registry = tool_registry
        # 12. 初始化运行服务
        runner = RunService(
            repository,
            saver,
            settings,
            events=events,
            workspace=app.state.workspace,
            plans=PlanService(app.state.plans),
            task_registry=registry,
            tool_registry=tool_registry,
            skill_service=app.state.skill_service,
            research_service=app.state.research,
            knowledge_service=app.state.knowledge,
            personal_service=app.state.personal,
            always_on_service=app.state.always_on,
            planner_service=app.state.planner,
        )
        memory_index = None
        if settings.memory_enabled and embedding_configured(settings):
            try:
                host = urlsplit(settings.embedding_base_url or "").hostname
                if (
                    host in {"127.0.0.1", "::1", "localhost"}
                    or settings.memory_allow_remote_embedding
                ):
                    if index is None:
                        path = (
                            settings.knowledge_chroma_path
                            or settings.runtime_db_path.parent / "chroma"
                        )
                        if path.resolve().is_relative_to(settings.workspace_root_path.resolve()):
                            raise ValueError("Memory index must be outside the workspace")
                        memory_chroma = await asyncio.to_thread(ChromaIndex, path)
                    else:
                        memory_chroma = index
                    memory_index = MemoryIndex(
                        memory_chroma.client, embedding or EmbeddingProvider(settings)
                    )
            except Exception:  # noqa: BLE001 - 索引初始化失败时降级为确定性 SQL 匹配。
                logging.getLogger("minideerflow").warning("Memory index initialization unavailable")
        # 学习使用同一模型工厂的无工具调用，独立于 Agent 的终态和用量。
        memory = MemoryService(
            MemoryRepository(database),
            repository,
            MemoryExtractor(
                lambda: runner.model_factory(settings),
                settings.memory_extract_timeout_seconds,
                personal_enabled=settings.personal_enabled or settings.personal_history_enabled,
            ),
            settings,
            memory_index,
        )
        app.state.memory = memory
        app.state.memory_worker = MemoryWorker(memory)
        learned_root = settings.runtime_db_path.parent / "learned-skills"
        learned_store = None
        try:
            expected = learned_root.resolve()
            workspace_root = settings.workspace_root_path.resolve()
            source_root = Path(__file__).resolve().parents[1]
            if (
                learned_root.is_symlink()
                or expected.is_relative_to(workspace_root)
                or workspace_root.is_relative_to(expected)
                or expected.is_relative_to(source_root)
                or expected.is_relative_to(app.state.skill_service.root.parent.resolve())
            ):
                raise ValueError("Unsafe learned skill directory")
            learned_store = LearnedSkillStore(learned_root, tool_registry)
        except (OSError, RuntimeError, ValueError):
            logging.getLogger("minideerflow").warning("Learned skill storage unavailable")
        learning = LearningService(
            LearningRepository(database),
            memory,
            app.state.workspace,
            app.state.skill_service,
            learned_store,
        )
        learning.worker = app.state.memory_worker
        memory.learning = learning
        app.state.learning = learning
        app.state.skill_service.learned = learning
        await app.state.memory_worker.start()
        stack.push_async_callback(app.state.memory_worker.shutdown)
        runner.memory_worker = app.state.memory_worker
        runner.memory_service = memory
        app.state.knowledge.assessment_model_factory = lambda: runner.model_factory(settings)
        # 13. 启动运行服务
        await runner.reconcile_orphans()
        runner.start()
        stack.push_async_callback(runner.shutdown)
        app.state.runner = runner
        # 14. 调度在 Run 准入后启动，按逆序在 Run worker 前停止。
        scheduler = EventScheduler(app.state.always_on, runner)
        app.state.always_on.scheduler = scheduler
        scheduler.start()
        stack.push_async_callback(scheduler.shutdown)
        if settings.personal_discovery_enabled:
            worker = DiscoveryWorker(app.state.planner, lambda: runner.model_factory(settings))
            await worker.start()
            stack.push_async_callback(worker.shutdown)
            app.state.planner.discovery_worker = worker
            repository.discovery_worker = worker
        log_event("application_ready")
        yield


def create_app() -> FastAPI:
    """注册演示 API 和基础健康检查，应用启动不要求模型已配置。"""
    app = FastAPI(title="Personal Agent", version="0.1.0", lifespan=lifespan)

    app.include_router(router)
    app.include_router(threads_router)
    app.include_router(runs_router)
    app.include_router(files_router)
    app.include_router(tasks_router)
    app.include_router(capabilities_router)
    app.include_router(research_router)
    app.include_router(personal_router)
    app.include_router(always_on_router)
    app.include_router(planner_router)
    app.include_router(run_history_router)
    app.include_router(knowledge_router)
    app.include_router(knowledge_bases_router)
    app.include_router(memory_router)
    app.include_router(run_memory_router)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()


if __name__ == "__main__":
    # 允许直接在 PyCharm 中运行 main.py；仅监听本机，避免暴露无鉴权 Demo。
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=get_settings().minideerflow_port, access_log=False)
