"""审批协议只传用户决定；恢复命令始终依据服务端保存的原生中断生成。"""

import hashlib
import json
from typing import Literal

from langchain.agents.middleware import HumanInTheLoopMiddleware
from langchain_core.messages import AIMessage
from pydantic import BaseModel, ConfigDict, Field

from minideerflow.always_on.models import WRITES as ALWAYS_ON_WRITES
from minideerflow.personal.service import PERSONAL_WRITES
from minideerflow.planner.models import PLANNER_WRITES
from minideerflow.workspace.models import WRITE_LIMIT, WorkspaceError, validate_filename

RULES = {
    "write_text": ["approve", "edit", "reject"],
    "save_research_report": ["approve", "reject"],
    **{key: ["approve", "reject"] for key in PERSONAL_WRITES},
    **{key: ["approve", "reject"] for key in ALWAYS_ON_WRITES | PLANNER_WRITES},
}
GRAPH_VERSION = "p11-native-hitl-v1"


class ApprovalError(Exception):
    """对 API 和 Run 只暴露稳定错误码。"""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class ApprovalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    type: Literal["approve", "edit", "reject"]
    args: dict[str, str] | None = None
    reason: str | None = Field(None, max_length=300)


class ApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_revision: int = Field(ge=1)
    decisions: list[ApprovalDecision] = Field(min_length=1)


def arguments_digest(args) -> str:
    """哈希保留完整参数，只用于比对授权身份。"""
    return hashlib.sha256(
        json.dumps(args, sort_keys=True, ensure_ascii=True, allow_nan=False).encode()
    ).hexdigest()


def native_hitl(names):
    return HumanInTheLoopMiddleware(
        interrupt_on={name: {"allowed_decisions": RULES[name]} for name in names}
    )


def checkpoint_approval(snapshot, gated_names):
    """校验只有一个原生审批中断，按真实 AI 调用顺序绑定ID及原始参数。"""
    interrupts = [(task, item) for task in snapshot.tasks for item in task.interrupts]
    messages = snapshot.values.get("messages", [])
    ai = messages[-1] if messages else None
    if len(interrupts) != 1 or not isinstance(ai, AIMessage) or not ai.id:
        raise ApprovalError("APPROVAL_CHECKPOINT_MISMATCH")
    task, interrupt = interrupts[0]
    checkpoint = snapshot.config["configurable"]
    if task.name != "HumanInTheLoopMiddleware.after_model" or not checkpoint.get("checkpoint_id"):
        raise ApprovalError("APPROVAL_CHECKPOINT_MISMATCH")
    actions = [
        {
            "tool_call_id": call["id"],
            "name": call["name"],
            "args": call["args"],
            "allowed_decisions": RULES[call["name"]],
        }
        for call in ai.tool_calls
        if call["name"] in gated_names
    ]
    expected = [{"name": action["name"], "args": action["args"]} for action in actions]
    value = interrupt.value
    supplied = [{"name": row["name"], "args": row["args"]} for row in value["action_requests"]]
    if (
        not expected
        or supplied != expected
        or value["review_configs"]
        != [
            {"action_name": a["name"], "allowed_decisions": a["allowed_decisions"]} for a in actions
        ]
    ):
        raise ApprovalError("APPROVAL_CHECKPOINT_MISMATCH")
    return {
        "checkpoint_id": checkpoint["checkpoint_id"],
        "checkpoint_ns": checkpoint.get("checkpoint_ns", ""),
        "interrupt_id": interrupt.id,
        "actions": actions,
    }, ai


def native_decisions(actions, request):
    """按已冻结动作列表逐项校验，仅允许编辑 write_text 的原有公开字段。"""
    if len(actions) != len(request.decisions):
        raise ApprovalError("APPROVAL_INVALID_DECISIONS")
    result = []
    for action, decision in zip(actions, request.decisions, strict=True):
        if decision.type not in action["allowed_decisions"]:
            raise ApprovalError("APPROVAL_INVALID_DECISIONS")
        if decision.type == "edit":
            args = decision.args
            if decision.reason is not None or not args or args.keys() != {"filename", "content"}:
                raise ApprovalError("APPROVAL_INVALID_DECISIONS")
            try:
                _, mime = validate_filename(args["filename"])
                if mime == "application/pdf" or len(args["content"].encode("utf-8")) > WRITE_LIMIT:
                    raise ApprovalError("APPROVAL_INVALID_DECISIONS")
            except (UnicodeError, WorkspaceError):
                raise ApprovalError("APPROVAL_INVALID_DECISIONS") from None
            result.append(
                {
                    "type": "edit",
                    "edited_action": {"name": action["name"], "args": args},
                }
            )
        elif decision.args is not None or (
            decision.type == "approve" and decision.reason is not None
        ):
            raise ApprovalError("APPROVAL_INVALID_DECISIONS")
        elif decision.type == "reject" and decision.reason:
            result.append({"type": "reject", "message": decision.reason})
        else:
            result.append({"type": decision.type})
    return result
