"""按实际工具批次识别重复循环，每个 Run 或 Child 使用独立实例。"""

import hashlib
import json
from collections import deque
from dataclasses import replace

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, SystemMessage

WARNING = (
    "Loop warning: the same tool batch has repeated. Use confirmed results, change strategy "
    "only if evidence is missing, or finish and say what could not be verified."
)
STOP = "检测到重复工具调用，已停止本次运行。请查看已完成的工具结果，并核对尚未完成的事项。"


def batch_fingerprint(calls) -> str:
    """完整参数参与哈希，忽略调用 ID 和批次顺序，保留调用的重复次数。"""
    canonical = []
    for call in calls:
        args = call["args"]
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                pass
        if (
            call["name"] == "search_knowledge"
            and isinstance(args, dict)
            and isinstance(args.get("document_ids"), list)
        ):
            ids = args["document_ids"]
            if all(isinstance(item, str) for item in ids):
                args = {**args, "document_ids": sorted(ids)}
        canonical.append(json.dumps([call["name"], args], sort_keys=True, ensure_ascii=False))
    payload = json.dumps(sorted(canonical), ensure_ascii=False).encode()
    return hashlib.sha256(payload).hexdigest()


class LoopDetectionMiddleware(AgentMiddleware):
    """按 DeerFlow 的滑动窗口发出提醒，并在重复批次进入工具节点前截断。"""

    def __init__(self, settings, emit=None):
        self.enabled = settings.loop_detection_enabled
        self.warn_threshold = settings.loop_warn_threshold
        self.hard_threshold = settings.loop_hard_threshold
        self.history = deque(maxlen=settings.loop_window_size)
        self.warned: set[str] = set()
        self.warning_pending = False
        self.stopped = False
        self.emit = emit

    def snapshot(self):
        """跨审批仅保存有界哈希窗口与待发提醒，不保存工具参数。"""
        return {
            "history": list(self.history),
            "warned": sorted(self.warned),
            "warning_pending": self.warning_pending,
        }

    def hydrate(self, state):
        self.history.extend(state["history"])
        self.warned.update(state["warned"])
        self.warning_pending = state["warning_pending"]

    async def awrap_model_call(self, request, handler):
        """仅在模型请求副本插入提醒，保持 Graph 中 AI/Tool 配对和用户消息原样。"""
        # 1. 官方模型节点已完成上一批 ToolMessage 配对；临时系统指令不进入历史。
        if self.warning_pending:
            system = request.system_message
            blocks = system.content_blocks if system else []
            request = request.override(
                system_message=SystemMessage(content=[*blocks, {"type": "text", "text": WARNING}])
            )
            self.warning_pending = False
        response = await handler(request)
        if not self.enabled or not response.result:
            return response
        message = response.result[-1]
        if not isinstance(message, AIMessage) or not message.tool_calls:
            return response

        # 2. 只计实际新模型响应的完整批次；恢复工具节点本身不会经过此 hook。
        fingerprint = batch_fingerprint(message.tool_calls)
        self.history.append(fingerprint)
        self.warned.intersection_update(self.history)
        count = self.history.count(fingerprint)
        if count >= self.hard_threshold:
            self.stopped = True
            if self.emit:
                await self.emit("loop_stopped", {"code": "LOOP_DETECTED", "count": count})
            # 3. 只截断本次尚未执行的调用；保留真实 usage，且不创建假的工具回执。
            stopped = AIMessage(
                id=message.id,
                content=STOP,
                usage_metadata=message.usage_metadata,
            )
            return replace(response, result=[*response.result[:-1], stopped])
        if count >= self.warn_threshold and fingerprint not in self.warned:
            self.warned.add(fingerprint)
            self.warning_pending = True
            if self.emit:
                await self.emit("loop_warning", {"count": count})
        return response
