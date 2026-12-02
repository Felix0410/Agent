"""子任务工具"""

from langchain.tools import ToolRuntime, tool

from minideerflow.agents.context import AgentRunContext
from minideerflow.agents.subagents.dispatcher import TaskDispatcher
from minideerflow.runtime.budget import BudgetError
from minideerflow.runtime.plan_repository import PlanError


@tool
async def task(
    agent_type: str,
    description: str,
    runtime: ToolRuntime[AgentRunContext],
    todo_id: str | None = None,
) -> str:
    """Delegate focused independent work (1-1000 chars) only when it materially improves the result. Research is for essential evidence gaps that need independent investigation. Complete ordinary writing, study plans, and simple lookups directly. Both roles are read-only; research web access requires configuration and authorization. Optional todo_id must belong to this run. No more than four tasks per run."""
    try:
        # 1. 检查上下文是否有效
        context = runtime.context
        if not isinstance(context, AgentRunContext) or not isinstance(
            context.task_dispatcher, TaskDispatcher
        ):
            raise PlanError("SUBTASK_CONTEXT_INVALID")
        # 2. 调用任务分发器委派任务
        result = await context.task_dispatcher.dispatch(context, agent_type, description, todo_id)
        if result.error_code:
            return f"ERROR[{result.error_code}]: " + result.model_dump_json()
        # 3. 返回任务结果
        return result.model_dump_json()
    except BudgetError:
        raise
    except Exception as exc:  # noqa: BLE001 - 模型边界只输出稳定错误码
        code = exc.code if isinstance(exc, PlanError) else "SUBTASK_UNAVAILABLE"
        return f"ERROR[{code}]: Delegation failed"


task.args_schema.model_config["extra"] = "forbid"
task.args_schema.model_rebuild(force=True)
