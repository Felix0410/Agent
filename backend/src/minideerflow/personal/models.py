"""个人日程的公开输入和服务器时间契约。"""

import re
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field

RFC3339 = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})")
LOCAL_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


class PersonalError(Exception):
    def __init__(self, code, message, status=422):
        super().__init__(code)
        self.code = code
        self.message = message
        self.status = status


class StrictInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class ScheduleFields(StrictInput):
    title: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)
    start_at: str = Field(max_length=25)
    end_at: str | None = Field(default=None, max_length=25)
    timezone: str | None = Field(default=None, max_length=80)


class Revision(StrictInput):
    expected_revision: int = Field(ge=1)


class SchedulePatch(Revision):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    start_at: str | None = Field(default=None, max_length=25)
    end_at: str | None = Field(default=None, max_length=25)
    timezone: str | None = Field(default=None, max_length=80)


class MutationKey(StrictInput):
    idempotency_key: str = Field(min_length=36, max_length=36)


class CreateSchedule(ScheduleFields, MutationKey):
    pass


class PatchSchedule(SchedulePatch, MutationKey):
    pass


class CancelSchedule(Revision, MutationKey):
    pass


def zone(name):
    """仅接受有效 IANA 名称，缺少系统时区数据时明确拒绝。"""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, TypeError, ValueError):
        raise PersonalError("PERSONAL_INVALID_TIMEZONE", "无效或不可用的 IANA 时区。") from None


def utc_text(value, *, timespec="seconds"):
    return value.astimezone(UTC).isoformat(timespec=timespec).replace("+00:00", "Z")


def parse_time(value, event_zone):
    """UTC 输入表示绝对时刻，其余偏移必须匹配该时区在此时刻的墙上时间。"""
    if not isinstance(value, str) or not RFC3339.fullmatch(value) or value.endswith("-00:00"):
        raise PersonalError("SCHEDULE_INVALID_TIME", "请提供含明确偏移的 RFC3339 时间。")
    try:
        parsed = datetime.fromisoformat(value)
        local = parsed.astimezone(event_zone)
        if parsed.utcoffset() != timedelta(0) and (
            parsed.utcoffset() != local.utcoffset()
            or parsed.replace(tzinfo=None) != local.replace(tzinfo=None)
        ):
            raise ValueError
        return utc_text(parsed)
    except (ValueError, OverflowError):
        raise PersonalError("SCHEDULE_INVALID_TIME", "时间、偏移与事件时区不一致。") from None


def date_window(first, last, local_zone, today, *, max_days=31):
    """按用户时区将包含首尾的日期范围转换为 UTC 半开窗口。"""
    try:
        if any(value is not None and not LOCAL_DATE.fullmatch(value) for value in (first, last)):
            raise ValueError
        start = date.fromisoformat(first) if first is not None else today
        end = date.fromisoformat(last) if last is not None else start
        if not 0 <= (end - start).days < max_days:
            raise ValueError
        return (
            utc_text(datetime.combine(start, time.min, local_zone)),
            utc_text(datetime.combine(end + timedelta(days=1), time.min, local_zone)),
        )
    except (ValueError, OverflowError):
        raise PersonalError(
            "PERSONAL_INVALID_DATE_RANGE", f"请使用 YYYY-MM-DD 和最多 {max_days} 天的范围。"
        ) from None


class HistoryPermission(StrictInput):
    enabled: bool
    expected_revision: int = Field(ge=0)
