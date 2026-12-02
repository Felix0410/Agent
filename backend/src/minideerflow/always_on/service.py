"""规范化用户已确认的委托，不把检查结果拼进模型输入。"""

from datetime import UTC, datetime, timedelta

from minideerflow.always_on.models import aware, utc
from minideerflow.always_on.repository import dump, one, reject
from minideerflow.always_on.triggers import occurrence, safe_root
from minideerflow.personal.models import PersonalError
from minideerflow.personal.repository import uuid_text


class AlwaysOnService:
    def __init__(self, repository, settings, *, clock=None):
        self.repository = repository
        self.settings = settings
        self.clock = clock or (lambda: datetime.now(UTC))
        self.root = safe_root(settings) if settings.always_on_enabled else None
        self.scheduler = None

    def check_enabled(self):
        if not self.settings.always_on_enabled:
            raise PersonalError("ALWAYS_ON_DISABLED", "后台委托未启用。", 503)

    async def status(self):
        counts, unread, recent = await self.repository.counts()
        key = self.settings.model_api_key
        return {
            "enabled": self.settings.always_on_enabled,
            "scheduler_running": bool(self.scheduler and self.scheduler.running),
            "last_tick": self.scheduler.last_tick if self.scheduler else None,
            "counts": counts,
            "unread_count": unread,
            "latest_execution_at": recent,
            "job_status_available": self.root is not None,
            "model_configured": bool(
                (self.settings.model_name or "").strip() and key and key.get_secret_value().strip()
            ),
            "timezone": self.settings.personal_timezone,
        }

    async def mutate(self, operation, dto, task_id=None, *, identity=None, tool_call_id=None):
        """表单使用 UUID 幂等键，工具只认运行层注入的调用 ID。"""
        self.check_enabled()
        if task_id is not None:
            task_id = uuid_text(task_id)
        data = dto.model_dump()
        if identity is not None and not tool_call_id:
            raise reject("EVENT_SCOPE_DENIED", 403)
        actor = f"run:{identity[0]}" if identity else "user"
        key = tool_call_id if identity else uuid_text(data.pop("idempotency_key"))
        now = self.clock()

        async def prepare(conn, current):
            return await self._prepare(conn, data, current, identity, now)

        return await self.repository.mutate(
            operation,
            task_id,
            data,
            actor,
            key,
            now,
            prepare,
            identity,
            self.settings.always_on_max_tasks,
        )

    async def _prepare(self, conn, data, current, identity, now):
        trigger = dict(data["trigger"])
        action = dict(data["action"])
        kind = trigger["type"]
        if (
            not data["title"].strip()
            or not (action.get("instruction") or action.get("text") or "").strip()
        ):
            raise PersonalError("EVENT_EMPTY_TEXT", "请提供标题和有效的动作文本。")
        # 1. 核验当前目标和依赖关系。工具默认当前会话，界面要求显式选择。
        target = None
        if action["type"] == "AGENT_RUN":
            target = action["target_thread_id"] or (identity[1] if identity else None)
            target = uuid_text(target) if target is not None else None
            if target is None or not await one(
                conn, "SELECT id FROM threads WHERE id=?", (target,)
            ):
                raise PersonalError("EVENT_TARGET_NOT_FOUND", "请选择已有目标会话。", 404)
            action["target_thread_id"] = target
        if kind == "RUN_DEPENDENCY":
            key = (
                "predecessor_run_id"
                if trigger["predecessor_run_id"]
                else "predecessor_execution_id"
            )
            trigger[key] = uuid_text(trigger[key])
            predecessor = await self.repository._predecessor(conn, trigger)
            if predecessor is None:
                raise PersonalError("EVENT_PREDECESSOR_NOT_FOUND", "未找到前置运行或执行。", 404)
            if current and predecessor["task_id"] == current["id"]:
                raise PersonalError("EVENT_SELF_DEPENDENCY", "委托不能依赖自己的执行。")
            if target is not None and predecessor["thread_id"] != target:
                raise PersonalError(
                    "EVENT_CROSS_THREAD_DEPENDENCY", "Agent 必须在前置任务的同一会话运行。"
                )
        if kind == "JOB_STATUS" and self.root is None:
            raise PersonalError("JOB_STATUS_UNAVAILABLE", "外部状态目录未配置或不可用。", 503)

        # 2. 时间规范化。只编辑标题时保留原触发日期、状态及默认截止。
        expires = None
        if kind == "ONCE":
            point = aware(trigger["at"])
            trigger["at"] = utc(point)
        elif kind in {"JOB_STATUS", "RUN_DEPENDENCY"}:
            supplied = trigger["expires_at"]
            if supplied:
                expires = utc(aware(supplied))
            elif current and current["trigger_type"] == kind:
                expires = current["expires_at"]
            expires = expires or utc(now + timedelta(days=7))
            trigger["expires_at"] = expires
        unchanged = current and current["trigger_json"] == dump(trigger)
        if not unchanged and expires and not now < aware(expires) <= now + timedelta(days=90):
            raise PersonalError("EVENT_INVALID_DEADLINE", "截止必须在未来 90 天内。")
        schedule_id = None
        due = now
        if kind == "ONCE":
            if not unchanged and point <= now:
                raise PersonalError("EVENT_TIME_NOT_FUTURE", "一次任务时间必须在未来。")
            due = point
        elif kind == "RECURRING":
            due = occurrence(trigger, now, future=True)
        elif kind == "SCHEDULE_REMINDER":
            if action["type"] != "NOTIFY":
                raise PersonalError("REMINDER_MUST_NOTIFY", "日程提醒只支持通知。")
            schedule_id = uuid_text(trigger["schedule_id"])
            schedule = await self.repository._schedule(conn, schedule_id)
            if not schedule or schedule["status"] != "ACTIVE":
                raise PersonalError("EVENT_SCHEDULE_UNAVAILABLE", "日程不存在或已取消。", 404)
            due = aware(schedule["start_at"]) - timedelta(minutes=trigger["offset_minutes"])
            if not unchanged and due < now - timedelta(hours=24):
                raise PersonalError("EVENT_TIME_NOT_FUTURE", "提醒已超出 24 小时补跑时限。")
        return {
            "title": data["title"].strip(),
            "description": data["description"],
            "trigger_type": kind,
            "trigger_json": dump(trigger),
            "action_type": action["type"],
            "action_json": dump(action),
            "target_thread_id": target,
            "schedule_id": schedule_id,
            "expires_at": expires,
            "next_check_at": utc(due),
        }

    async def read_trigger(self, identity):
        self.check_enabled()
        return await self.repository.trigger_context(identity)
