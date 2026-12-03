"""规划业务共享的严格输入。"""

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, model_validator

from minideerflow.personal.models import (
    Revision,
    ScheduleFields,
    StrictInput,
)

Title = Annotated[str, Field(min_length=1, max_length=120, pattern=r"\S")]
Description = Annotated[str, Field(max_length=1000)]
DateText = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
Instant = Annotated[str, Field(max_length=25)]
Zone = Annotated[str, Field(min_length=1, max_length=80)]
Identifier = Annotated[str, Field(pattern=r"^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$")]
Priority = Literal["LOW", "NORMAL", "HIGH"]
Minutes = Annotated[int, Field(ge=5, le=240)]


def check_precision(value):
    """限制记录精度，避免极小的基线差导致进度比例溢出。"""
    digits = Decimal(str(value)).normalize().as_tuple().exponent
    if digits < -8:
        raise ValueError("数值最多保留 8 位小数")
    return value


Number = Annotated[
    float, Field(allow_inf_nan=False, ge=-1e12, le=1e12), AfterValidator(check_precision)
]
GoalStatus = Literal["ACTIVE", "PAUSED", "COMPLETED", "CANCELLED"]
MilestoneStatus = Literal["OPEN", "DONE", "CANCELLED"]
Section = Literal[
    "goals", "work_items", "schedules", "automation", "conflicts", "suggestions", "availability"
]


class Milestones(StrictInput):
    type: Literal["MILESTONES"]


class WeeklyCount(StrictInput):
    type: Literal["WEEKLY_COUNT"]
    target_count: int = Field(ge=1, le=50)
    activity_label: str = Field(min_length=1, max_length=60)


class Metric(StrictInput):
    type: Literal["METRIC"]
    metric_name: str = Field(min_length=1, max_length=60)
    unit: str = Field(min_length=1, max_length=16, pattern=r"\S")
    baseline: Number
    target: Number
    direction: Literal["INCREASE", "DECREASE"]

    @model_validator(mode="after")
    def direction_matches(self):
        if self.target == self.baseline or (self.target > self.baseline) != (
            self.direction == "INCREASE"
        ):
            raise ValueError("目标数值与变化方向不一致")
        return self


Tracking = Annotated[Milestones | WeeklyCount | Metric, Field(discriminator="type")]
Category = Literal["FITNESS", "STUDY", "PROJECT", "OTHER"]


class GoalFields(StrictInput):
    title: Title
    category: Category
    description: Description = ""
    start_date: DateText
    target_date: DateText | None = None
    timezone: Zone | None = None
    tracking: Tracking


class GoalPatch(Revision):
    title: Title | None = None
    category: Category | None = None
    description: Description | None = None
    start_date: DateText | None = None
    target_date: DateText | None = None
    timezone: Zone | None = None
    tracking: Tracking | None = None


class GoalTransition(Revision):
    status: GoalStatus


class MilestoneFields(StrictInput):
    title: Title
    target_date: DateText | None = None
    weight: int = Field(default=1, ge=1, le=100)


class MilestonePatch(Revision):
    title: Title | None = None
    target_date: DateText | None = None
    weight: int | None = Field(default=None, ge=1, le=100)
    status: MilestoneStatus | None = None


class WorkFields(StrictInput):
    title: Title
    description: Description = ""
    goal_id: Identifier | None = None
    milestone_id: Identifier | None = None
    due_at: Instant | None = None
    priority: Priority = "NORMAL"
    estimated_minutes: Minutes | None = None
    linked_event_id: Identifier | None = None


class WorkChanges(StrictInput):
    title: Title | None = None
    description: Description | None = None
    goal_id: Identifier | None = None
    milestone_id: Identifier | None = None
    due_at: Instant | None = None
    priority: Priority | None = None
    estimated_minutes: Minutes | None = None
    linked_event_id: Identifier | None = None


class WorkPatch(WorkChanges, Revision):
    pass


class WorkTransition(Revision):
    status: MilestoneStatus


class LogFields(StrictInput):
    kind: Literal["ACTIVITY", "METRIC", "NOTE"]
    occurred_at: Instant
    activity_count: int | None = Field(default=None, ge=1, le=20)
    duration_minutes: int | None = Field(default=None, ge=1, le=1440)
    metric_value: Number | None = None
    unit: str | None = Field(default=None, max_length=16)
    notes: Description = ""
    source_work_item_id: Identifier | None = None


class LogPatch(Revision):
    occurred_at: Instant | None = None
    activity_count: int | None = Field(default=None, ge=1, le=20)
    duration_minutes: int | None = Field(default=None, ge=1, le=1440)
    metric_value: Number | None = None
    unit: str | None = Field(default=None, max_length=16)
    notes: Description | None = None


class AcceptSuggestion(Revision):
    target: Literal["WORK_ITEM", "SCHEDULE"]
    fields: WorkChanges | ScheduleFields | None = None


class DiscoveryPreference(StrictInput):
    expected_revision: int = Field(ge=0)
    enabled: bool


class Candidate(StrictInput):
    kind: Literal["WORK_ITEM", "SCHEDULE"]
    title: Title
    description: Description = ""
    source_quote: str = Field(min_length=1, max_length=480)
    source_start: int = Field(ge=0, lt=2000)
    source_end: int = Field(ge=1, le=2000)
    due_at: Instant | None = None
    start_at: Instant | None = None
    end_at: Instant | None = None
    estimated_minutes: Minutes | None = None
    priority: Priority = "NORMAL"


class Extraction(StrictInput):
    candidates: list[Candidate] = Field(max_length=3)


class PlanningWindow(StrictInput):
    from_date: DateText | None = None
    to_date: DateText | None = None
    available_start: str = Field(default="09:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    available_end: str = Field(default="22:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class CreateBlock(ScheduleFields):
    type: Literal["CREATE_BLOCK"]
    end_at: Instant
    work_item_id: Identifier | None = None
    goal_id: Identifier | None = None


class MoveBlock(Revision):
    type: Literal["MOVE_BLOCK"]
    schedule_id: Identifier
    new_start: Instant
    new_end: Instant


Operation = Annotated[CreateBlock | MoveBlock, Field(discriminator="type")]


class PlanFields(PlanningWindow):
    reason: Description = ""
    operations: list[Operation] = Field(min_length=1, max_length=10)


class ScheduleLink(StrictInput):
    expected_revision: int = Field(ge=0)
    flexibility: Literal["FIXED", "FLEXIBLE"]
    work_item_id: Identifier | None = None
    goal_id: Identifier | None = None


# 同一写入合同服务于 HTTP、ToolGuard 和原生审批。
WRITES = {
    "create_goal": ("goals", GoalFields, None, "Create the user's explicitly defined goal."),
    "update_goal": (
        "goals",
        GoalPatch,
        "goal_id",
        "Update an existing goal and its tracking settings.",
    ),
    "set_goal_status": ("goals", GoalTransition, "goal_id", "Change a goal's lifecycle status."),
    "create_milestone": (
        "milestones",
        MilestoneFields,
        "goal_id",
        "Add a confirmed goal milestone.",
    ),
    "update_milestone": (
        "milestones",
        MilestonePatch,
        "milestone_id",
        "Edit or explicitly complete a milestone.",
    ),
    "record_goal_log": (
        "logs",
        LogFields,
        "goal_id",
        "Record a user-reported occurrence. Confirm date, value and unit; never infer a measurement or completion.",
    ),
    "update_goal_log": ("logs", LogPatch, "log_id", "Correct a specific user record."),
    "void_goal_log": ("logs", Revision, "log_id", "Void the specified record without deleting it."),
    "create_work_item": (
        "work-items",
        WorkFields,
        None,
        "Add a personal manual work item; leave unknown due dates and estimates empty.",
    ),
    "update_work_item": (
        "work-items",
        WorkPatch,
        "work_item_id",
        "Edit a specific manual work item.",
    ),
    "set_work_item_status": (
        "work-items",
        WorkTransition,
        "work_item_id",
        "Complete, reopen or cancel a manual work item with explicit user intent.",
    ),
    "accept_suggestion": (
        "suggestions",
        AcceptSuggestion,
        "suggestion_id",
        "Accept a specified suggestion using fields the user confirmed.",
    ),
    "dismiss_suggestion": ("suggestions", Revision, "suggestion_id", "Dismiss one suggestion."),
    "create_plan_draft": (
        "plans",
        PlanFields,
        None,
        "Save a draft only. Read get_planning_context first and use actual IDs, revisions and explicit times. Move only flexible blocks.",
    ),
    "apply_plan_draft": (
        "plans",
        Revision,
        "draft_id",
        "Apply a previously displayed plan. Use exact ID and revision; do not apply a stale draft or assume confirmation.",
    ),
    "dismiss_plan_draft": ("plans", Revision, "draft_id", "Dismiss the specified draft."),
    "set_schedule_flexibility": (
        "schedule-links",
        ScheduleLink,
        "schedule_id",
        "Set whether a schedule may be moved in a plan. First link revision is zero.",
    ),
}
PLANNER_WRITES = frozenset(WRITES)
PLANNER_READS = frozenset(
    {
        "get_personal_context",
        "list_goals",
        "get_goal_progress",
        "list_work_items",
        "get_planning_context",
        "list_suggestions",
    }
)
