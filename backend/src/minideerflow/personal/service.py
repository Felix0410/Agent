"""API 和工具共享日程时钟、规范化和交易。"""

from datetime import UTC, datetime, timedelta

from minideerflow.personal.models import PersonalError, date_window, parse_time, utc_text, zone
from minideerflow.personal.repository import uuid_text

PERSONAL_WRITES = frozenset({"create_schedule", "update_schedule", "cancel_schedule"})
PERSONAL_TOOLS = PERSONAL_WRITES | {"list_schedules", "search_history"}
FIELDS = ("title", "description", "start_at", "end_at", "timezone")


class PersonalService:
    def __init__(self, repository, settings, *, clock=None):
        self.repository = repository
        self.settings = settings
        self.zone = zone(settings.personal_timezone)
        self.clock = clock or (lambda: datetime.now(UTC))

    def status(self):
        now = self.clock().astimezone(self.zone)
        return {
            "enabled": self.settings.personal_enabled,
            "history_enabled": self.settings.personal_history_enabled,
            "available": self.settings.personal_enabled,
            "timezone": self.zone.key,
            "now": now.isoformat(timespec="seconds"),
            "local_date": now.date().isoformat(),
            "tomorrow_date": (now.date() + timedelta(days=1)).isoformat(),
        }

    def check_enabled(self):
        if not self.settings.personal_enabled:
            raise PersonalError("PERSONAL_DISABLED", "个人管理未启用。", 409)

    async def list_schedules(self, first, last, offset=0, limit=20, *, identity=None):
        self.check_enabled()
        start, end = date_window(first, last, self.zone, self.clock().astimezone(self.zone).date())
        result = await self.repository.list(start, end, offset, limit, identity)
        return {**result, **self.status()}

    async def write(self, action, dto, *, event_id=None, identity=None, tool_call_id=None):
        self.check_enabled()
        data = dto.model_dump(exclude_unset=True)
        if identity is None:
            actor, key = "ui", uuid_text(data.pop("idempotency_key"))
        else:
            if not tool_call_id:
                raise PersonalError("PERSONAL_INVALID_ID", "缺少可信工具调用标识。", 409)
            actor, key = identity[0], tool_call_id
        if event_id is not None:
            uuid_text(event_id)
        return await self.repository.mutate(
            action,
            event_id,
            data,
            actor,
            key,
            utc_text(self.clock()),
            lambda old: self._prepare(data, old),
            identity,
        )

    def _prepare(self, data, old):
        """合并补丁后一次校验整条日程，开始/结束保持 UTC 固定格式。"""
        record = (
            {field: old[field] for field in FIELDS} if old else {"description": "", "end_at": None}
        )
        record.update({field: data[field] for field in FIELDS if field in data})
        event_zone = zone(record.get("timezone") or self.zone.key)
        title = record.get("title")
        if not title or not title.strip() or record["description"] is None:
            raise PersonalError("SCHEDULE_INVALID_FIELDS", "标题和描述格式不正确。")
        start = parse_time(record.get("start_at"), event_zone)
        end = None if record["end_at"] is None else parse_time(record["end_at"], event_zone)
        if end is not None and end <= start:
            raise PersonalError("SCHEDULE_INVALID_INTERVAL", "结束时间必须晚于开始时间。")
        return {
            **record,
            "title": title.strip(),
            "start_at": start,
            "end_at": end,
            "timezone": event_zone.key,
        }
