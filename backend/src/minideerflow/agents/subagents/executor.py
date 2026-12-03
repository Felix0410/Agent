"""子任务执行器"""

import asyncio
import re
from dataclasses import replace
from typing import Annotated, NotRequired

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain.agents.middleware.types import PrivateStateAttr
from langchain_core.exceptions import ContextOverflowError
from langchain_core.messages import AIMessage, SystemMessage
from langgraph.errors import GraphRecursionError
from langgraph.managed.is_last_step import RemainingStepsManager
from openai import APIError, APITimeoutError

from minideerflow.agents.context import ChildContext
from minideerflow.agents.loop_detection import STOP, LoopDetectionMiddleware
from minideerflow.agents.middleware import (
    ModelUsageMiddleware,
    ToolTraceObserver,
    ToolUsageMiddleware,
)
from minideerflow.agents.service import extract_final_answer
from minideerflow.agents.subagents.models import TaskResult, TaskStatus, TaskToolError
from minideerflow.agents.summarization import SummarizationError, summarization_middleware
from minideerflow.config import get_settings
from minideerflow.runtime.budget import BudgetError
from minideerflow.runtime.plan_service import safe_emit
from minideerflow.tools.executor import ToolGuardMiddleware
from minideerflow.tools.output_budget import ToolOutputBudgetMiddleware

TOOL_ERROR_CODE = re.compile(r"^ERROR\[([A-Z][A-Z0-9_]{0,63})\]")
RESEARCH_WRAP_UP = (
    "Finish now using the evidence already collected. Return concise Findings, real Evidence IDs "
    "and Missing or Limitations. Explain any essential facts you could not verify. Do not call tools."
)


class _ResearchState(AgentState):
    # LangGraph 提供剩余步数。该字段只供当前模型节点读取，不能由输入写入。
    remaining_steps: NotRequired[Annotated[int, PrivateStateAttr, RemainingStepsManager]]


class _ResearchWrapUp(AgentMiddleware):
    """在递归上限前为 Research 保留一次综合已获证据的机会。"""

    state_schema = _ResearchState

    async def awrap_model_call(self, request, handler):
        remaining = request.state.get("remaining_steps")
        # 再执行一批工具可能还需要 tools、摘要 hook 和下一次 model 三步。
        if remaining is None or remaining > 3:
            return await handler(request)

        # 仅修改当前请求，原系统规则及历史 Tool Call/ToolMessage 配对继续保留。
        blocks = request.system_message.content_blocks if request.system_message else []
        response = await handler(
            request.override(
                tools=[],
                system_message=SystemMessage(
                    content=[*blocks, {"type": "text", "text": RESEARCH_WRAP_UP}]
                ),
            )
        )
        message = response.result[-1] if response.result else None
        if isinstance(message, AIMessage) and (message.tool_calls or message.invalid_tool_calls):
            # Provider 若仍返回调用，丢弃尚未执行的提议，交由原有部分结果路径收尾。
            unfinished = AIMessage(id=message.id, content="", usage_metadata=message.usage_metadata)
            return replace(response, result=[*response.result[:-1], unfinished])
        return response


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
    status = TaskStatus.COMPLETED
    error_code = None
    answer = ""
    detector = None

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
                *([_ResearchWrapUp()] if spec.name == "research" else []),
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
        # 2. 由原生图执行至终态。单次工具失败仍作为回执交给模型处理。
        async with asyncio.timeout(spec.timeout):
            state = await agent.ainvoke(
                {"messages": [{"role": "user", "content": description}]},
                config={"recursion_limit": spec.max_steps},
                context=child_context,
            )
        if detector.stopped:
            error_code = "LOOP_DETECTED"
        else:
            try:
                answer = extract_final_answer(state["messages"])
            except ValueError:
                error_code = "SUBTASK_NO_FINAL_ANSWER"
    except GraphRecursionError:
        error_code = "LOOP_DETECTED" if detector and detector.stopped else "SUBTASK_RECURSION_LIMIT"
    except SummarizationError:
        error_code = "SUBTASK_SUMMARY_FAILED"
    except ContextOverflowError:
        error_code = "SUBTASK_MODEL_CONTEXT_WINDOW_EXCEEDED"
    except (BudgetError, asyncio.CancelledError):
        raise
    except (TimeoutError, APITimeoutError):
        status = TaskStatus.TIMED_OUT
        error_code = "SUBTASK_TIMEOUT"
    except APIError:
        error_code = "SUBTASK_MODEL_ERROR"
    except Exception:  # noqa: BLE001 - 不能泄露 Provider 或 Workspace 底层异常
        error_code = "SUBTASK_EXECUTION_FAILED"

    # 3. 来源只取已完成的真实回执，继续校验文件归属。
    diagnostics = _tool_errors(traces, {tool.name for tool in tools})
    sources = []
    try:
        for trace in traces:
            if trace.name == "read_text" and trace.ok:
                file_id = trace.args["file_id"]
                if file_id in sources:
                    continue
                await child_context.workspace_service.repository.get_file_for_thread(
                    child_context.thread_id, file_id
                )
                sources.append(file_id)
    except (BudgetError, asyncio.CancelledError):
        raise
    except Exception:  # noqa: BLE001 - 归属复核失败的文件内容不可作为部分结果返回
        traces = [trace for trace in traces if trace.name != "read_text"]
        error_code = error_code or "SUBTASK_EXECUTION_FAILED"

    # 4. 最终答复与工具诊断分别返回。图未完成时仅提供已成功回执的片段。
    if error_code:
        if status == TaskStatus.COMPLETED:
            status = TaskStatus.FAILED
        answer = _partial_findings(traces, error_code)
    return TaskResult(
        task_id=task_id,
        status=status,
        error_code=error_code,
        summary=answer,
        source_file_ids=sources,
        tool_errors=diagnostics,
    )


def _tool_errors(traces, known_tools):
    """仅转发当前子任务工具名与稳定错误码，不返回参数或异常正文。"""
    failures = {}
    for trace in traces:
        if not trace.ok:
            name = trace.name if trace.name in known_tools else "unknown_tool"
            match = TOOL_ERROR_CODE.match(trace.result)
            failures[(name, match[1] if match else "TOOL_EXECUTION_FAILED")] = None
    return [TaskToolError(tool_name=name, error_code=code) for name, code in failures]


def _partial_findings(traces, error_code) -> str:
    """图未返回最终答复时，区分实际完成的工具回执与未知结果。"""
    findings = list(
        dict.fromkeys(f"{trace.name}: {trace.result[:300]}" for trace in traces if trace.ok)
    )
    if error_code == "LOOP_DETECTED":
        return "\n".join([STOP, *findings[:4]])
    return "\n".join(["Partial tool results:", *findings[:4]]) if findings else ""
