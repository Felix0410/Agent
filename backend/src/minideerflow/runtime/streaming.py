"""只转换 Graph 的实际本轮消息；不负责调度或业务数据库写入。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
from langgraph.types import Command

from minideerflow.agents.service import (
    AgentResponse,
    ToolTrace,
    extract_final_answer,
)
from minideerflow.runtime.checkpoints import thread_config

EventSink = Callable[[str, dict[str, Any]], Awaitable[None]]


@dataclass
class StreamTrace:
    """保留已确认的回执；暂停和异常不能抹去之前执行的批次。"""

    traces: list[ToolTrace] = field(default_factory=list)
    seen_call_ids: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class StreamPause:
    """只有真实 Saver 中断与流里的 interrupt 更新一致才进入暂停。"""

    snapshot: Any


async def stream_agent(
    agent: Any,
    thread_id: str,
    message: str | Command,
    event_sink: EventSink | None = None,
    *,
    on_graph_start: Callable[[], None] | None = None,
    context: Any | None = None,
    initial_state_extra: dict | None = None,
    recursion_limit: int | None = None,
    trace: StreamTrace | None = None,
    pending_ai: AIMessage | None = None,
    reviewed_calls: dict[str, dict] | None = None,
    gated_names: frozenset[str] = frozenset(),
) -> AgentResponse | StreamPause:
    """以流式方式执行智能体，只验收当前新增消息，排除 Checkpoint 的旧历史。"""
    # 1. 配置 Thread RunnableConfig，确保每个 Thread 有独立的检查点，以及递归限制。
    config = thread_config(thread_id)
    if recursion_limit is not None:
        config["recursion_limit"] = recursion_limit
    # 2. 读取当前 Thread 的历史消息。
    previous = await agent.aget_state(config)
    old_ids = {m.id for m in previous.values.get("messages", []) if m.id}
    # 3. Resume 只认经过 Saver 核验的未完成 AI batch，历史回执来自业务 trace。
    trace = trace if trace is not None else StreamTrace()
    indexed = {}
    calls = {}
    last = None
    if pending_ai:
        old_ids.discard(pending_ai.id)
        indexed[pending_ai.id] = pending_ai
        calls = {call["id"]: call for call in pending_ai.tool_calls}
        trace.seen_call_ids.update(calls)
    reviewed_calls = reviewed_calls or {}
    interrupt_ids = []
    graph_input = (
        message
        if isinstance(message, Command)
        else {**(initial_state_extra or {}), "messages": [{"role": "user", "content": message}]}
    )

    async def emit(kind: str, payload: dict[str, Any]) -> None:
        if event_sink is not None:
            await event_sink(kind, payload)

    # 4. 流只收真实 Graph 更新。流式模型片段无权确认一次工具执行。
    if on_graph_start is not None:
        on_graph_start()
    async for mode, data in agent.astream(
        graph_input,
        config=config,
        stream_mode=["messages", "updates"],
        context=context,
        **({"durability": "sync"} if gated_names else {}),
    ):
        if mode == "messages":
            chunk, metadata = data
            if (
                isinstance(chunk, (AIMessage, AIMessageChunk))
                and metadata.get("langgraph_node") == "model"
                and chunk.id
                and chunk.id not in old_ids
                and not chunk.tool_calls
                and not getattr(chunk, "tool_call_chunks", [])
                and not chunk.invalid_tool_calls
                and chunk.text
            ):
                await emit("assistant_delta", {"message_id": chunk.id, "text": chunk.text})
            continue
        if mode != "updates":
            continue
        if "__interrupt__" in data:
            interrupt_ids.extend(item.id for item in data["__interrupt__"])
        for update in data.values():
            if not isinstance(update, dict):
                continue
            for item in update.get("messages", []):
                if not isinstance(item, (AIMessage, ToolMessage)) or item.id in old_ids:
                    continue
                if not item.id:
                    raise ValueError("missing graph message id")
                if item.id in indexed:
                    # 锁版 HITL 保持 AI 原始 calls，实际编辑参数来自审批记录。
                    if indexed[item.id] != item:
                        raise ValueError("inconsistent repeated message")
                    continue
                indexed[item.id] = item
                last = item
                if isinstance(item, AIMessage):
                    if item.invalid_tool_calls:
                        raise ValueError("invalid tool call")
                    for call in item.tool_calls:
                        call_id = call.get("id")
                        if not call_id or call_id in trace.seen_call_ids:
                            raise ValueError("duplicate tool call id")
                        trace.seen_call_ids.add(call_id)
                        calls[call_id] = call
                        await emit(
                            "tool_start",
                            {
                                "tool_call_id": call_id,
                                "name": call["name"],
                                "args": call["args"],
                                **({"execution_state": "PROPOSED"} if gated_names else {}),
                            },
                        )
                else:
                    call = calls.pop(item.tool_call_id, None)
                    if call is None:
                        raise ValueError("unmatched or repeated tool result")
                    result = item.content if isinstance(item.content, str) else str(item.content)
                    decision = reviewed_calls.get(item.tool_call_id, {})
                    rejected = decision.get("type") == "reject"
                    if rejected and item.status != "error":
                        raise ValueError("invalid rejection receipt")
                    args = decision.get("edited_action", {}).get("args", call["args"])
                    ok = item.status != "error" and not result.startswith("ERROR[")
                    state = (
                        "REJECTED"
                        if rejected
                        else "EDITED"
                        if decision.get("type") == "edit"
                        else "CONFIRMED"
                    )
                    receipt = ToolTrace(
                        name=call["name"],
                        args=args,
                        result=result,
                        ok=ok,
                        tool_call_id=item.tool_call_id,
                        execution_state=state if gated_names else None,
                    )
                    trace.traces.append(receipt)
                    await emit(
                        "tool_end",
                        {
                            "tool_call_id": item.tool_call_id,
                            "name": call["name"],
                            "result": result,
                            "ok": ok,
                            **({"execution_state": state, "args": args} if gated_names else {}),
                        },
                    )
    # 5. 只承认真实持久中断；完成路径仍要求每个提议都有一条匹配回执。
    state = await agent.aget_state(config)
    saved_interrupts = [item.id for task in state.tasks for item in task.interrupts]
    if interrupt_ids or saved_interrupts:
        if not gated_names or len(interrupt_ids) != 1 or interrupt_ids != saved_interrupts:
            raise ValueError("unverified graph interrupt")
        saved = state.values.get("messages", [])
        if (
            not saved
            or not isinstance(saved[-1], AIMessage)
            or calls != {call["id"]: call for call in saved[-1].tool_calls}
        ):
            raise ValueError("pending graph batch does not match streamed calls")
        return StreamPause(state)
    saved = state.values.get("messages", [])
    if calls or not saved or last is None or saved[-1].id != last.id or saved[-1] != last:
        raise ValueError("no current final state or unmatched calls")
    return AgentResponse(answer=extract_final_answer([last]), tool_calls=trace.traces)
