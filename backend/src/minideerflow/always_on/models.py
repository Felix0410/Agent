"""受控触发器、动作和业务时钟合同。"""

import re
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import Field, model_validator

from minideerflow.personal.models import MutationKey, PersonalError, Revision, StrictInput, zone
from minideerflow.planner.models import PLANNER_READS

MAX_INSTRUCTION = 1800
TRIGGER_NOTICE = "\n\n这是已批准的自动任务。请先调用 read_trigger_context 获取本次触发事实。"


def utc(value):
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def aware(value):
    if not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})", value
    ) or value.endswith("-00:00"):
        raise PersonalError("EVENT_INVALID_TIME", "请提供带明确偏移的 RFC3339 时间。")
    try:
        return datetime.fromisoformat(value)
    except (ValueError, OverflowError):
        raise PersonalError("EVENT_INVALID_TIME", "时间无效。") from None


class Once(StrictInput):
    type: Literal["ONCE"]
    at: str = Field(max_length=35)


class Recurring(StrictInput):
    type: Literal["RECURRING"]
    cadence: Literal["DAILY", "WEEKLY"]
    local_time: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    timezone: str = Field(max_length=80)
    weekday: int | None = Field(None, ge=0, le=6)

    @model_validator(mode="after")
    def validate_cadence(self):
        if (self.cadence == "WEEKLY") != (self.weekday is not None):
            raise ValueError("WEEKLY requires weekday; DAILY omits it")
        try:
            zone(self.timezone)
        except PersonalError as exc:
            raise ValueError(exc.message) from None
        return self


class Job(StrictInput):
    type: Literal["JOB_STATUS"]
    job_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    poll_seconds: int = Field(600, ge=10, le=86400)
    expires_at: str | None = Field(None, max_length=35)


class Dependency(StrictInput):
    type: Literal["RUN_DEPENDENCY"]
    predecessor_run_id: str | None = Field(None, max_length=36)
    predecessor_execution_id: str | None = Field(None, max_length=36)
    poll_seconds: int = Field(10, ge=10, le=3600)
    expires_at: str | None = Field(None, max_length=35)

    @model_validator(mode="after")
    def exactly_one(self):
        if (self.predecessor_run_id is None) == (self.predecessor_execution_id is None):
            raise ValueError("Select exactly one predecessor")
        return self


class Reminder(StrictInput):
    type: Literal["SCHEDULE_REMINDER"]
    schedule_id: str = Field(min_length=36, max_length=36)
    offset_minutes: int = Field(0, ge=0, le=1440)


class Notify(StrictInput):
    type: Literal["NOTIFY"]
    text: str = Field(min_length=1, max_length=1000)


class AgentAction(StrictInput):
    type: Literal["AGENT_RUN"]
    target_thread_id: str | None = Field(None, min_length=36, max_length=36)
    instruction: str = Field(min_length=1, max_length=MAX_INSTRUCTION)


class EventFields(StrictInput):
    title: str = Field(min_length=1, max_length=100)
    description: str = Field("", max_length=1000)
    trigger: Annotated[Once | Recurring | Job | Dependency | Reminder, Field(discriminator="type")]
    action: Annotated[Notify | AgentAction, Field(discriminator="type")]


class EventPatch(Revision, EventFields):
    pass


class CreateEvent(EventFields, MutationKey):
    pass


class PatchEvent(EventPatch, MutationKey):
    pass


class EventRevision(Revision, MutationKey):
    pass


class ExternalStatus(StrictInput):
    job_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    status: Literal["PENDING", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"]
    updated_at: str = Field(max_length=35)
    result: dict | None = None


WRITES = frozenset({"create_event", "update_event", "pause_event", "resume_event", "cancel_event"})
AUTO_READ = (
    frozenset(
        {
            "calculate",
            "list_files",
            "read_text",
            "search_knowledge",
            "list_knowledge_documents",
            "assess_knowledge_evidence",
            "list_schedules",
            "search_history",
            "list_skills",
            "read_skill",
            "read_trigger_context",
        }
    )
    | PLANNER_READS
)
