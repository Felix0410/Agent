"""子任务执行器"""

import asyncio

from langchain.agents import create_agent
from langchain_core.exceptions import ContextOverflowError
from langgraph.errors import GraphRecursionError
from openai import APIError, APITimeoutError

from minideerflow.agents.context import ChildContext
from minideerflow.agents.loop_detection import STOP, LoopDetectionMiddleware
from minideerflow.agents.middleware import (
    ModelUsageMiddleware,
    ToolTraceObserver,
    ToolUsageMiddleware,
)
from minideerflow.agents.service import extract_final_answer
from minideerflow.agents.subagents.models import TaskResult, TaskStatus
from minideerflow.agents.summarization import SummarizationError, summarization_middleware
from minideerflow.config import get_settings
from minideerflow.runtime.budget import BudgetError
from minideerflow.runtime.plan_service import safe_emit
from minideerflow.tools.executor import ToolGuardMiddleware
from minideerflow.tools.output_budget import ToolOutputBudgetMiddleware


async def execute_child(
    spec,
    description: str,
    child_context: ChildContext,
    model_factory,
    tools: list,
    task_id: str,
    *,
    settings=None,
) -> TaskResult:
    """执行子任务"""
    traces = []

    async def emit_loop(kind, payload):
        await safe_emit(child_context, kind, {**payload, "task_id": task_id})

    try:
        # 1. 子任务使用独立 detector，摘要和工具策略沿用现有装配。
        settings = settings or get_settings()
        detector = LoopDetectionMiddleware(settings, emit_loop)
        model = model_factory()
        agent = create_agent(
            model,
            tools,
            checkpointer=None,
            middleware=[
                ToolTraceObserver(traces),
                *summarization_middleware(model, settings, source="child", task_id=task_id),
                detector,
                ModelUsageMiddleware("child"),
                # Guard 统一计数；旧直接调用接口保留 ToolUsageMiddleware，不叠加。
                ToolGuardMiddleware(child_context.tool_registry)
                if child_context.tool_registry is not None
                else ToolUsageMiddleware(),
                ToolOutputBudgetMiddleware(),
            ],
            context_schema=ChildContext,
            system_prompt=spec.system_prompt,
        )
        # 2. 保留原生递归保护。若第五批已确定被截断，以实际循环原因结束。
        try:
            async with asyncio.timeout(spec.timeout):
                state = await agent.ainvoke(
                    {"messages": [{"role": "user", "content": description}]},
                    config={"recursion_limit": spec.max_steps},
                    context=child_context,
                )
        except GraphRecursionError:
            if not detector.stopped:
                return TaskResult(
                    task_id=task_id, status=TaskStatus.FAILED, error_code="SUBTASK_RECURSION_LIMIT"
                )
            state = None

        # 3. 汇总阶段只读取已执行的回执，父 Agent 可继续使用已确认部分。
        answer = (
            _partial_findings(traces)
            if detector.stopped
            else extract_final_answer(state["messages"])
        )
        if not detector.stopped and any(not trace.ok for trace in traces):
            return TaskResult(
                task_id=task_id, status=TaskStatus.FAILED, error_code="SUBTASK_TOOL_ERROR"
            )
        sources = []
        # 4. 提取子任务来源文件ID
        for trace in traces:
            if trace.name == "read_text" and trace.ok:
                file_id = trace.args["file_id"]
                await child_context.workspace_service.repository.get_file_for_thread(
                    child_context.thread_id, file_id
                )
                if file_id not in sources:
                    sources.append(file_id)
        # 5. 返回子任务结果
        return TaskResult(
            task_id=task_id,
            status=TaskStatus.FAILED if detector.stopped else TaskStatus.COMPLETED,
            error_code="LOOP_DETECTED" if detector.stopped else None,
            summary=answer[:1600],
            truncated=len(answer) > 1600,
            source_file_ids=sources,
        )
    except SummarizationError:
        return TaskResult(
            task_id=task_id, status=TaskStatus.FAILED, error_code="SUBTASK_SUMMARY_FAILED"
        )
    except ContextOverflowError:
        return TaskResult(
            task_id=task_id,
            status=TaskStatus.FAILED,
            error_code="SUBTASK_MODEL_CONTEXT_WINDOW_EXCEEDED",
        )
    except BudgetError:
        raise
    except asyncio.CancelledError:
        raise
    except (TimeoutError, APITimeoutError):
        return TaskResult(
            task_id=task_id, status=TaskStatus.TIMED_OUT, error_code="SUBTASK_TIMEOUT"
        )
    except APIError:
        return TaskResult(
            task_id=task_id, status=TaskStatus.FAILED, error_code="SUBTASK_MODEL_ERROR"
        )
    except Exception:  # noqa: BLE001 - 不能泄露 Provider 或 Workspace 底层异常
        return TaskResult(
            task_id=task_id, status=TaskStatus.FAILED, error_code="SUBTASK_EXECUTION_FAILED"
        )


def _partial_findings(traces) -> str:
    """重复批次终止时只返回真实且不重复的有限结论。"""
    findings = list(
        dict.fromkeys(f"{trace.name}: {trace.result[:300]}" for trace in traces if trace.ok)
    )
    return "\n".join([STOP, *findings[:4]])
