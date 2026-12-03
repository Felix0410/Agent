"""通过日程快照计算空闲、模拟变更并在审批后原子应用。"""

import json
from datetime import datetime, time, timedelta

from minideerflow.personal.models import PersonalError, date_window, utc_text
from minideerflow.personal.repository import OVERLAPS
from minideerflow.planner.models import PlanningWindow
from minideerflow.planner.repository import create, decode, find, rows, update
from minideerflow.runtime.approval import arguments_digest


def overlaps(left, right):
    """与现有日程保持相同的点事件与半开时间区间规则。"""
    a, b = left["start_at"], left["end_at"]
    c, d = right["start_at"], right["end_at"]
    if b is None:
        return a == c if d is None else c <= a < d
    if d is None:
        return a <= c < b
    return a < d and c < b


def conflicts(events):
    return [
        {"schedule_ids": [left["id"], right["id"]]}
        for index, left in enumerate(events)
        for right in events[index + 1 :]
        if overlaps(left, right)
    ]


def wall_time(day, value, local_zone, fold):
    """DST 缺失时刻向下一个真实时刻推进，重复时刻保留可用边界。"""
    wall = datetime.combine(day, time.fromisoformat(value))
    for _ in range(181):
        stamp = wall.replace(tzinfo=local_zone, fold=fold)
        if (
            datetime.fromisoformat(utc_text(stamp)).astimezone(local_zone).replace(tzinfo=None)
            == wall
        ):
            return utc_text(stamp)
        wall += timedelta(minutes=1)
    raise PersonalError("PLANNER_WINDOW_INVALID", "可用时间在该日期不存在。")


def availability(window, events, now, local_zone):
    slots = []
    day = datetime.fromisoformat(window["start"]).astimezone(local_zone).date()
    while day.isoformat() <= window["to_date"]:
        cursor = max(utc_text(now), wall_time(day, window["available_start"], local_zone, 0))
        end = wall_time(day, window["available_end"], local_zone, 1)
        for event in events:
            start = event["start_at"]
            # 点事件占用该秒，空闲段不能以该点作为开始。
            stop = event["end_at"] or utc_text(datetime.fromisoformat(start) + timedelta(seconds=1))
            if stop <= cursor or start >= end:
                continue
            if cursor < start:
                slots.append({"start_at": cursor, "end_at": start})
            cursor = max(cursor, stop)
        if cursor < end:
            slots.append({"start_at": cursor, "end_at": end})
        day += timedelta(days=1)
    return slots


async def snapshot(conn, personal, window, now):
    if window.available_start >= window.available_end:
        raise PersonalError("PLANNER_WINDOW_INVALID", "可用时间必须在同一天内且结束晚于开始。")
    today = now.astimezone(personal.zone).date()
    start, end = date_window(window.from_date, window.to_date, personal.zone, today, max_days=7)
    dates = {
        "from_date": datetime.fromisoformat(start).astimezone(personal.zone).date().isoformat(),
        "to_date": (
            datetime.fromisoformat(end).astimezone(personal.zone).date() - timedelta(days=1)
        ).isoformat(),
        "available_start": window.available_start,
        "available_end": window.available_end,
    }
    events = await rows(
        conn,
        f"""SELECT s.*,COALESCE(l.flexibility,'FIXED') AS flexibility,
        COALESCE(l.revision,0) AS link_revision,l.work_item_id,l.goal_id
        FROM schedule_events s LEFT JOIN planner_schedule_links l ON l.schedule_id=s.id
        WHERE s.status='ACTIVE' AND {OVERLAPS} ORDER BY start_at,id LIMIT 201""",
        (end, start, start),
    )
    if len(events) > 200:
        raise PersonalError("PLANNER_WINDOW_LIMIT", "日程超过 200 条，请缩短查询范围。", 409)
    return {**dates, "start": start, "end": end, "events": events}


async def simulate(conn, personal, scope, operations, now):
    """验证所有操作，将移动对象从旧日程中移除后再一次性检查冲突。"""
    old = {event["id"]: event for event in scope["events"]}
    changes, moved, related = [], set(), {}
    stamp = utc_text(now)
    for index, operation in enumerate(operations):
        data = operation.model_dump()
        if operation.type == "MOVE_BLOCK":
            event = old.get(operation.schedule_id)
            if (
                not event
                or event["id"] in moved
                or event["flexibility"] != "FLEXIBLE"
                or event["revision"] != operation.expected_revision
                or event["start_at"] <= stamp
                or event["end_at"] is None
            ):
                raise PersonalError("PLANNER_CANNOT_MOVE", "日程已变化、已开始或无法移动。", 409)
            fields = personal._prepare(
                {"start_at": data["new_start"], "end_at": data["new_end"]}, event
            )
            before = datetime.fromisoformat(event["end_at"]) - datetime.fromisoformat(
                event["start_at"]
            )
            after = datetime.fromisoformat(fields["end_at"]) - datetime.fromisoformat(
                fields["start_at"]
            )
            if before != after:
                raise PersonalError("PLANNER_MOVE_DURATION", "移动必须保持原时长。")
            moved.add(event["id"])
        else:
            event = None
            fields = personal._prepare(data, None)
        item_id = event["work_item_id"] if event else data["work_item_id"]
        goal_id = event["goal_id"] if event else data["goal_id"]
        if item_id:
            item = await find(conn, "planner_work_items", item_id)
            if item["due_at"] and fields["end_at"] > item["due_at"]:
                raise PersonalError("PLANNER_AFTER_DEADLINE", "该时段结束晚于待办截止时间。", 409)
            if item["status"] != "OPEN" or (goal_id and goal_id != item["goal_id"]):
                raise PersonalError("PLANNER_ITEM_UNAVAILABLE", "待办已结束或目标关联不一致。", 409)
            goal_id = goal_id or item["goal_id"]
            related[item_id] = item["revision"]
        if goal_id:
            goal = await find(conn, "planner_goals", goal_id)
            if goal["status"] != "ACTIVE":
                raise PersonalError("PLANNER_GOAL_UNAVAILABLE", "目标当前不可安排。", 409)
            related[goal_id] = goal["revision"]
        start, end = fields["start_at"], fields["end_at"]
        local_start = datetime.fromisoformat(start).astimezone(personal.zone)
        local_end = datetime.fromisoformat(end).astimezone(personal.zone)
        day = local_start.date()
        if (
            not scope["start"] <= start < end <= scope["end"]
            or start < stamp
            or start < wall_time(day, scope["available_start"], personal.zone, 0)
            or end > wall_time(day, scope["available_end"], personal.zone, 1)
            or local_end.date() != day
        ):
            raise PersonalError("PLANNER_OUTSIDE_WINDOW", "拟安排时段超出可用窗口或已过去。")
        changes.append(
            dict(
                id=event["id"] if event else f"CREATE_BLOCK:{index + 1}",
                before=event,
                work_item_id=item_id,
                goal_id=goal_id,
                flexibility=event["flexibility"] if event else "FLEXIBLE",
                **fields,
            )
        )

    # 每个新时段都与未移动的日程及本草稿中其余时段比较。
    pairs = conflicts([*changes, *(event for event in old.values() if event["id"] not in moved)])
    changed_ids = {change["id"] for change in changes}
    blocked = [pair for pair in pairs if changed_ids.intersection(pair["schedule_ids"])]
    if blocked:
        ids = ", ".join(sorted({key for pair in blocked for key in pair["schedule_ids"]}))
        raise PersonalError("PLANNER_SCHEDULE_CONFLICT", f"时段冲突（{ids}）。", 409)
    digest = arguments_digest(
        [
            {key: scope[key] for key in ("start", "end", "available_start", "available_end")},
            [
                [e[k] for k in ("id", "revision", "start_at", "end_at", "link_revision")]
                for e in old.values()
            ],
            related,
        ]
    )
    return digest, changes


async def create_draft(conn, personal, body, now, identity):
    scope = await snapshot(conn, personal, body, now)
    digest, changes = await simulate(conn, personal, scope, body.operations, now)
    window = {key: scope[key] for key in PlanningWindow.model_fields}
    record = await create(
        conn,
        "planner_plan_drafts",
        {
            "scope_from": scope["from_date"],
            "scope_to": scope["to_date"],
            "timezone": personal.zone.key,
            "source_run_id": identity[0] if identity else None,
            "source_thread_id": identity[1] if identity else None,
            "snapshot_digest": digest,
            "window_json": json.dumps(window),
            "operations_json": json.dumps(
                {"inputs": [op.model_dump() for op in body.operations], "diff": changes},
                ensure_ascii=False,
            ),
            "reason": body.reason,
            "status": "DRAFT",
            "expires_at": utc_text(now + timedelta(hours=24)),
        },
        utc_text(now),
    )
    return record


async def change_link(conn, event, body, stamp):
    if event["status"] != "ACTIVE":
        raise PersonalError("PLANNER_SCHEDULE_UNAVAILABLE", "日程已取消。", 409)
    old = await find(
        conn, "planner_schedule_links", event["id"], required=False, column="schedule_id"
    )
    if (old["revision"] if old else 0) != body.expected_revision:
        raise PersonalError("PLANNER_REVISION_CONFLICT", "日程关联已变化。", 409)
    data = body.model_dump(exclude_unset=True, exclude={"expected_revision", "idempotency_key"})
    item_id = data.get("work_item_id", old["work_item_id"] if old else None)
    goal_id = data.get("goal_id", old["goal_id"] if old else None)
    if item_id:
        item = await find(conn, "planner_work_items", item_id)
        if goal_id and item["goal_id"] != goal_id:
            raise PersonalError("PLANNER_ITEM_UNAVAILABLE", "待办和目标关联不一致。", 409)
    if goal_id:
        await find(conn, "planner_goals", goal_id)
    if old:
        return await update(conn, "planner_schedule_links", old, data, stamp, column="schedule_id")
    return await create(
        conn, "planner_schedule_links", data, stamp, key={"schedule_id": event["id"]}
    )


async def apply_draft(conn, personal, record, now):
    from minideerflow.planner.models import PlanFields

    stamp = utc_text(now)
    if record["expires_at"] <= stamp:
        return await update(conn, "planner_plan_drafts", record, {"status": "EXPIRED"}, stamp)
    stored = decode(record)
    body = PlanFields(**stored["window"], operations=stored["operations"]["inputs"])
    # 1. 重读快照。失效状态与幂等回执一起提交，事务外再返回冲突。
    try:
        scope = await snapshot(conn, personal, body, now)
        digest, changes = await simulate(conn, personal, scope, body.operations, now)
    except PersonalError:
        digest = None
    if digest != record["snapshot_digest"]:
        return await update(conn, "planner_plan_drafts", record, {"status": "STALE"}, stamp)

    # 2. 排他事务内写全部日程、关联和回执。任一写入失败都回滚。
    schedules = []
    for change in changes:
        old = change["before"]
        fields = personal._prepare(change, old)
        event = await personal.repository.write_event(
            conn,
            "update" if old else "create",
            old["id"] if old else None,
            {"expected_revision": old["revision"]} if old else {},
            stamp,
            lambda _, fields=fields: fields,
        )
        if not old:
            await create(
                conn,
                "planner_schedule_links",
                {
                    "work_item_id": change["work_item_id"],
                    "goal_id": change["goal_id"],
                    "flexibility": "FLEXIBLE",
                },
                stamp,
                key={"schedule_id": event["id"]},
            )
        schedules.append(event)
    return await update(
        conn,
        "planner_plan_drafts",
        record,
        {
            "status": "APPLIED",
            "receipt_json": json.dumps({"schedules": schedules}, ensure_ascii=False),
        },
        stamp,
    )
