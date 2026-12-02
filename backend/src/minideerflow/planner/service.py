"""HTTP 和 Lead 共用的个人业务写入、权限和回执。"""

import json
from datetime import date, datetime, timedelta

from minideerflow.personal.models import PersonalError, parse_time, utc_text, zone
from minideerflow.personal.repository import uuid_text
from minideerflow.planner import planning
from minideerflow.planner.context import ITEM_ORDER, get_context
from minideerflow.planner.models import (
    GoalFields,
    LogFields,
    WorkFields,
)
from minideerflow.planner.progress import goal_progress
from minideerflow.planner.repository import (
    TABLES,
    authorize,
    check_revision,
    create,
    decode,
    find,
    preference,
    rows,
    update,
)
from minideerflow.runtime.approval import arguments_digest

TERMINAL_ACTIONS = {
    "dismiss_suggestion",
    "dismiss_plan_draft",
    "void_goal_log",
    "cancel_work_item",
    "clear_suggestions",
}
SORT = {
    "work-items": ITEM_ORDER,
    "logs": "ORDER BY occurred_at DESC,id",
}
STATUSES = {
    "work-items": {"OPEN", "DONE", "CANCELLED"},
    "goals": {"ACTIVE", "PAUSED", "COMPLETED", "CANCELLED"},
    "milestones": {"OPEN", "DONE", "CANCELLED"},
    "logs": {"ACTIVE", "VOID"},
    "plans": {"DRAFT", "APPLIED", "DISMISSED", "STALE", "EXPIRED"},
    "suggestions": {"PENDING", "ACCEPTED", "DISMISSED", "EXPIRED"},
}


def fail(code, message, status=422):
    raise PersonalError(f"PLANNER_{code}", message, status)


def ensure_date(value):
    if value is not None:
        try:
            date.fromisoformat(value)
        except ValueError:
            fail("INVALID_DATE", "日期不存在。")


def ensure_fields(data, required):
    if any(data[field] is None for field in required):
        fail("INVALID_FIELDS", "必填字段不能清空。")


class PlannerService:
    def __init__(self, database, personal, settings):
        self.database = database
        self.personal = personal
        self.settings = settings
        self.discovery_worker = None
        self.model_available = lambda: bool(
            settings.model_name
            and settings.model_api_key
            and settings.model_api_key.get_secret_value().strip()
        )

    @property
    def enabled(self):
        return self.settings.personal_planner_enabled

    async def _expire(self, conn, now):
        stamp = utc_text(now)
        for table, status, field, cutoff in (
            ("planner_suggestions", "PENDING", "created_at", utc_text(now - timedelta(days=30))),
            ("planner_plan_drafts", "DRAFT", "expires_at", stamp),
        ):
            await conn.execute(
                f"""UPDATE {table} SET status='EXPIRED',revision=revision+1,
                updated_at=? WHERE status=? AND {field}<=?""",
                (stamp, status, cutoff),
            )

    async def status(self):
        async with self.database.transaction() as conn:
            pref = await preference(conn)
        return {
            "enabled": self.enabled,
            "timezone": self.personal.zone.key,
            "local_date": self.personal.clock().astimezone(self.personal.zone).date().isoformat(),
            "discovery_allowed": self.enabled and self.settings.personal_discovery_enabled,
            "discovery_enabled": bool(pref["enabled"])
            and self.enabled
            and self.settings.personal_discovery_enabled,
            "discovery_consent": bool(pref["enabled"]),
            "discovery_revision": pref["revision"],
            "model_available": self.model_available(),
        }

    async def discovery_jobs(self, offset, limit):
        """仅返回发现运行状态与错误码，不返回身份以外的对话内容。"""
        async with self.database.transaction() as conn:
            result = await rows(
                conn,
                """SELECT run_id,status,attempts,created_at,finished_at,error_code
                FROM planner_discovery_jobs ORDER BY created_at DESC,run_id LIMIT ? OFFSET ?""",
                (limit + 1, offset),
            )
        more = len(result) > limit
        return {
            "items": result[:limit],
            "has_more": more,
            "next_offset": offset + limit if more else None,
        }

    async def list(
        self,
        resource,
        *,
        goal_id=None,
        status=None,
        offset=0,
        limit=20,
        due_before=None,
        due_after=None,
        identity=None,
        omit_quotes=False,
    ):
        if status is not None and status not in STATUSES[resource]:
            fail("INVALID_STATUS", "状态筛选无效。")
        clauses, params = [], []
        if goal_id:
            clauses.append(
                "EXISTS (SELECT 1 FROM json_each(operations_json,'$.diff') op "
                "WHERE json_extract(op.value,'$.goal_id')=?)"
                if resource == "plans"
                else "goal_id=?"
            )
            params.append(uuid_text(goal_id))
        if status:
            clauses.append("status=?")
            params.append(status)
        if resource == "suggestions" and status == "PENDING" and identity is not None:
            clauses.append("created_at>?")
            params.append(utc_text(self.personal.clock() - timedelta(days=30)))
        for operator, value in (("<=", due_before), (">=", due_after)):
            if value:
                clauses.append(f"due_at{operator}?")
                params.append(parse_time(value, self.personal.zone))
        where = "WHERE " + " AND ".join(clauses) if clauses else ""
        order = SORT.get(resource, "ORDER BY created_at DESC,id")
        async with self.database.transaction() as conn:
            await authorize(conn, identity)
            if goal_id:
                await find(conn, "planner_goals", goal_id)
            if resource in {"plans", "suggestions"} and self.enabled and identity is None:
                await self._expire(conn, self.personal.clock())
            records = await rows(
                conn,
                f"SELECT * FROM {TABLES[resource]} {where} {order} LIMIT ? OFFSET ?",
                (*params, limit + 1, offset),
            )
            if resource == "work-items":
                for record in records[:limit]:
                    linked = await find(
                        conn, "always_on_tasks", record["linked_event_id"], required=False
                    )
                    record["linked_event_status"] = linked["status"] if linked else None
                    record["latest_execution_status"] = None
                    if linked:
                        executions = await rows(
                            conn,
                            """SELECT status FROM always_on_executions
                            WHERE task_id=? ORDER BY created_at DESC,id DESC LIMIT 1""",
                            (linked["id"],),
                        )
                        if executions:
                            record["latest_execution_status"] = executions[0]["status"]
        items = [decode(record) for record in records[:limit]]
        if omit_quotes:
            for item in items:
                for field in (
                    "source_quote",
                    "description",
                    "source_start",
                    "source_end",
                    "source_run_id",
                    "source_thread_id",
                ):
                    item.pop(field, None)
        more = len(records) > limit
        return {"items": items, "has_more": more, "next_offset": offset + limit if more else None}

    async def get(self, resource, key, *, identity=None):
        async with self.database.transaction() as conn:
            await authorize(conn, identity)
            if resource == "plans" and self.enabled:
                await self._expire(conn, self.personal.clock())
            return decode(await find(conn, TABLES[resource], uuid_text(key)))

    async def progress(self, goal_id, trend_days=30, *, identity=None):
        async with self.database.transaction() as conn:
            await authorize(conn, identity)
            goal = await find(conn, "planner_goals", uuid_text(goal_id))
            return await goal_progress(conn, goal, self.personal.clock(), trend_days)

    async def context(
        self, window, sections=None, goal_id=None, *, identity=None, planning_view=False
    ):
        async with self.database.transaction() as conn:
            await authorize(conn, identity)
            if goal_id:
                await find(conn, "planner_goals", uuid_text(goal_id))
            return await get_context(
                conn,
                self.personal,
                self.personal.clock(),
                window,
                sections,
                goal_id,
                planning=planning_view,
                automation=self.settings.always_on_enabled,
            )

    async def write(self, action, resource, dto, *, target=None, identity=None, tool_call_id=None):
        """先重放已提交回执，再执行一个事务内的业务变化及 CAS。"""
        if target is not None:
            uuid_text(target)
        data = dto.model_dump(exclude_unset=True)
        if identity is None:
            actor, key = "ui", uuid_text(data.pop("idempotency_key"))
        else:
            if not tool_call_id:
                fail("INVALID_ID", "缺少可信工具调用标识。", 409)
            actor, key = identity[0], tool_call_id
        fingerprint = arguments_digest([action, target, data])
        now = self.personal.clock()
        stamp = utc_text(now)
        async with self.database.transaction() as conn:
            # 1. 可信 Run 和旧回执均在写锁内校验。
            await authorize(conn, identity, write=True)
            saved = await rows(
                conn, "SELECT * FROM planner_mutations WHERE actor=? AND key=?", (actor, key)
            )
            if saved:
                if saved[0]["fingerprint"] != fingerprint:
                    fail("IDEMPOTENCY_CONFLICT", "提交标识已用于其他操作。", 409)
                receipt = json.loads(saved[0]["receipt_json"])
            else:
                cancellation = action == "set_goal_status" and dto.status == "CANCELLED"
                if (
                    not self.enabled
                    and action not in TERMINAL_ACTIONS | {"discovery_preference"}
                    and not cancellation
                ):
                    fail("DISABLED", "个人规划未启用。", 409)
                # 2. 执行并保存唯一回执。过期或失效的应用状态也需要提交。
                if action == "discovery_preference":
                    receipt = await self._set_preference(conn, dto, now)
                elif action in {"clear_suggestions", "retry_discovery"}:
                    receipt = await self._discovery_action(conn, action, target, stamp)
                else:
                    handler = {
                        "goals": self._goal,
                        "milestones": self._milestone,
                        "logs": self._log,
                        "work-items": self._work,
                        "suggestions": self._suggestion,
                        "plans": self._plan,
                        "schedule-links": self._link,
                    }[resource]
                    receipt = decode(await handler(conn, action, dto, target, now, identity))
                await conn.execute(
                    "INSERT INTO planner_mutations VALUES(?,?,?,?,?)",
                    (
                        actor,
                        key,
                        fingerprint,
                        json.dumps(receipt, ensure_ascii=False),
                        stamp,
                    ),
                )
        if action in {"discovery_preference", "retry_discovery"} and self.discovery_worker:
            self.discovery_worker.wake()
        if action == "apply_plan_draft" and receipt["status"] in {"STALE", "EXPIRED"}:
            fail(receipt["status"], "计划已失效，请重新生成并确认。", 409)
        return receipt

    async def _set_preference(self, conn, dto, now):
        allowed = self.enabled and self.settings.personal_discovery_enabled
        if dto.enabled and not allowed:
            fail("DISCOVERY_DISABLED", "服务配置未开放主动发现。", 409)
        old = await preference(conn)
        check_revision(old, dto.expected_revision)
        stamp = utc_text(now, timespec="microseconds")
        enabled_at = (old["enabled_at"] if old["enabled"] else stamp) if dto.enabled else None
        await conn.execute(
            """INSERT INTO planner_preferences VALUES (1,?,?,?)
            ON CONFLICT(singleton) DO UPDATE SET enabled=excluded.enabled,
            revision=excluded.revision,enabled_at=excluded.enabled_at""",
            (int(dto.enabled), old["revision"] + 1, enabled_at),
        )
        if not dto.enabled:
            await conn.execute(
                """UPDATE planner_discovery_jobs SET status='SKIPPED',lease_until=NULL,
                error_code='CONSENT_REVOKED',finished_at=? WHERE status IN ('PENDING','RUNNING')""",
                (stamp,),
            )
        return {"enabled": dto.enabled, "revision": old["revision"] + 1}

    async def _discovery_action(self, conn, action, target, stamp):
        if action == "clear_suggestions":
            cursor = await conn.execute(
                """UPDATE planner_suggestions SET status='DISMISSED',
                source_quote='', source_start=0, source_end=0, title='已清除', description='',
                proposed_due=NULL, proposed_start=NULL, proposed_end=NULL,
                revision=revision+1,updated_at=? WHERE status IN ('PENDING','EXPIRED','DISMISSED')
                AND source_quote<>''""",
                (stamp,),
            )
            return {"cleared": cursor.rowcount}
        pref = await preference(conn)
        if not self.settings.personal_discovery_enabled or not pref["enabled"]:
            fail("DISCOVERY_DISABLED", "主动发现未启用。", 409)
        cursor = await conn.execute(
            """UPDATE planner_discovery_jobs SET status='PENDING',
            finished_at=NULL, error_code=NULL WHERE run_id=? AND status='FAILED'
            AND attempts<2 AND julianday(created_at)>=julianday(?)""",
            (target, pref["enabled_at"]),
        )
        if cursor.rowcount != 1:
            fail("DISCOVERY_RETRY_UNAVAILABLE", "这次发现无法重试。", 409)
        return {"run_id": target, "status": "PENDING"}

    async def _goal(self, conn, action, dto, target, now, identity):
        table = "planner_goals"
        stamp = utc_text(now)
        old = await find(conn, table, target) if target else None
        changes = dto.model_dump(
            exclude_unset=bool(old), exclude={"expected_revision", "idempotency_key"}
        )
        if old:
            check_revision(old, dto.expected_revision)
        if action == "set_goal_status":
            if changes["status"] == "ACTIVE" and old["status"] != "ACTIVE":
                await self._active_limit(conn)
            return await update(conn, table, old, changes, stamp)
        fields = dict(changes)
        if old:
            fields = {**{key: decode(old)[key] for key in GoalFields.model_fields}, **changes}
        ensure_fields(fields, ("title", "category", "description", "start_date", "tracking"))
        fields["timezone"] = zone(fields["timezone"] or self.personal.zone.key).key
        ensure_date(fields["start_date"])
        ensure_date(fields["target_date"])
        if fields["target_date"] and fields["target_date"] < fields["start_date"]:
            fail("GOAL_DATES", "目标日期不能早于开始日期。")
        tracking = fields.pop("tracking")
        if old:
            previous = decode(old)["tracking"]
            existing = await rows(
                conn, "SELECT 1 FROM planner_goal_logs WHERE goal_id=? LIMIT 1", (target,)
            )
            if existing and (
                old["timezone"] != fields["timezone"]
                or previous["type"] != tracking["type"]
                or previous.get("unit") != tracking.get("unit")
            ):
                fail("GOAL_TRACKING_LOCKED", "有日志的目标不能变更时区、追踪类型或单位。", 409)
        fields.update(
            tracking_type=tracking["type"], tracking_json=json.dumps(tracking, ensure_ascii=False)
        )
        if old:
            return await update(conn, table, old, fields, stamp)
        await self._active_limit(conn)
        return await create(conn, table, {**fields, "status": "ACTIVE"}, stamp)

    @staticmethod
    async def _active_limit(conn):
        count = await rows(conn, "SELECT COUNT(*) AS n FROM planner_goals WHERE status='ACTIVE'")
        if count[0]["n"] >= 50:
            fail("GOAL_LIMIT", "活跃目标最多 50 个。", 409)

    async def _milestone(self, conn, action, dto, target, now, identity):
        stamp = utc_text(now)
        table = "planner_milestones"
        if action == "create_milestone":
            await find(conn, "planner_goals", target)
            ensure_date(dto.target_date)
            return await create(
                conn,
                table,
                {
                    **dto.model_dump(include={"title", "target_date", "weight"}),
                    "goal_id": target,
                    "status": "OPEN",
                    "completed_at": None,
                },
                stamp,
            )
        old = await find(conn, table, target)
        check_revision(old, dto.expected_revision)
        changes = dto.model_dump(
            exclude_unset=True, exclude={"expected_revision", "idempotency_key"}
        )
        effective = {**old, **changes}
        ensure_fields(effective, ("title", "weight", "status"))
        ensure_date(effective["target_date"])
        if effective["status"] != old["status"]:
            changes["completed_at"] = stamp if effective["status"] == "DONE" else None
        return await update(conn, table, old, changes, stamp)

    async def _prepare_work(self, conn, data):
        ensure_fields(data, ("title", "description", "priority"))
        if data["goal_id"]:
            await find(conn, "planner_goals", data["goal_id"])
        if data["milestone_id"]:
            milestone = await find(conn, "planner_milestones", data["milestone_id"])
            if milestone["goal_id"] != data["goal_id"]:
                fail("MILESTONE_GOAL", "里程碑必须属于该目标。")
        if data["linked_event_id"]:
            await find(conn, "always_on_tasks", data["linked_event_id"])
        data["due_at"] = parse_time(data["due_at"], self.personal.zone) if data["due_at"] else None
        return data

    async def _work(self, conn, action, dto, target, now, identity):
        table = "planner_work_items"
        stamp = utc_text(now)
        if action == "create_work_item":
            fields = await self._prepare_work(
                conn, dto.model_dump(include=set(WorkFields.model_fields))
            )
            return await create(
                conn,
                table,
                {
                    **fields,
                    "status": "OPEN",
                    "origin_run_id": identity[0] if identity else None,
                    "origin_thread_id": identity[1] if identity else None,
                    "origin_suggestion_id": None,
                    "completed_at": None,
                },
                stamp,
            )
        old = await find(conn, table, target)
        check_revision(old, dto.expected_revision)
        if action == "update_work_item":
            fields = {key: old[key] for key in WorkFields.model_fields}
            fields.update(dto.model_dump(exclude_unset=True, include=set(WorkFields.model_fields)))
            return await update(conn, table, old, await self._prepare_work(conn, fields), stamp)
        status = {
            "complete_work_item": "DONE",
            "reopen_work_item": "OPEN",
            "cancel_work_item": "CANCELLED",
        }.get(action)
        if status is None:
            status = dto.status
        allowed = {"OPEN": {"DONE", "CANCELLED"}, "DONE": {"OPEN", "CANCELLED"}, "CANCELLED": set()}
        if status not in allowed[old["status"]]:
            fail("WORK_TRANSITION", "待办不支持该状态转换。", 409)
        return await update(
            conn,
            table,
            old,
            {"status": status, "completed_at": stamp if status == "DONE" else None},
            stamp,
        )

    async def _log(self, conn, action, dto, target, now, identity):
        table = "planner_goal_logs"
        stamp = utc_text(now)
        old = await find(conn, table, target) if action != "record_goal_log" else None
        if old:
            check_revision(old, dto.expected_revision)
            if old["status"] != "ACTIVE":
                fail("LOG_VOID", "记录已撤回。", 409)
            if action == "void_goal_log":
                return await update(conn, table, old, {"status": "VOID"}, stamp)
        goal_id = old["goal_id"] if old else target
        goal = decode(await find(conn, "planner_goals", goal_id))
        data = {key: old[key] for key in LogFields.model_fields} if old else {}
        data.update(dto.model_dump(exclude_unset=bool(old), include=set(LogFields.model_fields)))
        ensure_fields(data, ("notes", "occurred_at"))
        local_zone = zone(goal["timezone"])
        data["occurred_at"] = parse_time(data["occurred_at"], local_zone)
        local_date = (
            datetime.fromisoformat(data["occurred_at"]).astimezone(local_zone).date().isoformat()
        )
        if data["occurred_at"] > stamp or local_date < goal["start_date"]:
            fail("LOG_DATE", "记录必须已发生，且不能早于目标开始日期。")
        count, minutes, value, unit = (
            data[k] for k in ("activity_count", "duration_minutes", "metric_value", "unit")
        )
        item_id = data["source_work_item_id"]
        if data["kind"] == "METRIC":
            if (
                goal["tracking_type"] != "METRIC"
                or unit != goal["tracking"]["unit"]
                or (value is None or count is not None or minutes is not None or item_id)
            ):
                fail("LOG_UNIT", "数值记录需要与目标一致的单位和值。")
        elif data["kind"] == "ACTIVITY":
            if count is None or value is not None or unit is not None or (item_id and count != 1):
                fail("LOG_ACTIVITY", "活动记录需要次数，关联完成待办时计一次。")
        elif any(field is not None for field in (count, minutes, value, unit, item_id)):
            fail("LOG_NOTE", "备注不能携带数值或关联计数。")
        if item_id and not old:
            item = await find(conn, "planner_work_items", item_id)
            if (
                item["status"] != "DONE"
                or item["goal_id"] != goal_id
                or await find(conn, table, item_id, required=False, column="source_work_item_id")
            ):
                fail("LOG_WORK_ITEM", "只能关联同一目标下尚未登记的已完成待办。", 409)
        data.update(local_date=local_date, timezone_at_record=local_zone.key)
        if old:
            return await update(conn, table, old, data, stamp)
        return await create(
            conn,
            table,
            {
                **data,
                "goal_id": goal_id,
                "status": "ACTIVE",
                "source": "USER_CONFIRMED" if identity or item_id else "USER_MANUAL",
            },
            stamp,
        )

    async def _suggestion(self, conn, action, dto, target, now, identity):
        stamp = utc_text(now)
        table = "planner_suggestions"
        old = await find(conn, table, target)
        check_revision(old, dto.expected_revision)
        if old["status"] != "PENDING" or old["created_at"] <= utc_text(now - timedelta(days=30)):
            fail("SUGGESTION_CLOSED", "建议已处理或已过期。", 409)
        if action == "dismiss_suggestion":
            dismissed = await update(conn, table, old, {"status": "DISMISSED"}, stamp)
            return {key: dismissed[key] for key in ("id", "status", "revision", "updated_at")}
        if dto.target == "WORK_ITEM":
            from minideerflow.planner.models import WorkChanges

            if dto.fields is not None and not isinstance(dto.fields, WorkChanges):
                fail("SUGGESTION_FIELDS", "待办编辑字段无效。")
            fields = WorkFields(
                title=old["title"],
                description=old["description"],
                due_at=old["proposed_due"],
                priority=old["priority"],
                estimated_minutes=old["estimated_minutes"],
                goal_id=old["goal_id"],
            ).model_dump()
            if dto.fields:
                fields.update(dto.fields.model_dump(exclude_unset=True))
            item = await create(
                conn,
                "planner_work_items",
                {
                    **await self._prepare_work(conn, fields),
                    "status": "OPEN",
                    "completed_at": None,
                    "origin_suggestion_id": old["id"],
                    "origin_run_id": old["source_run_id"],
                    "origin_thread_id": old["source_thread_id"],
                },
                stamp,
            )
            acceptance = {"accepted_work_item_id": item["id"]}
        else:
            from minideerflow.personal.models import ScheduleFields

            if old["kind"] != "SCHEDULE" or (
                dto.fields and not isinstance(dto.fields, ScheduleFields)
            ):
                fail("SUGGESTION_FIELDS", "需要开始时间明确的日程建议。")
            if dto.fields is None and not old["proposed_start"]:
                fail("SUGGESTION_FIELDS", "需要用户补充开始时间。")
            data = (
                dto.fields.model_dump()
                if dto.fields
                else {
                    "title": old["title"],
                    "description": old["description"],
                    "start_at": old["proposed_start"],
                    "end_at": old["proposed_end"],
                    "timezone": old["proposed_timezone"],
                }
            )
            fields = self.personal._prepare(data, None)
            if fields["start_at"] < stamp:
                fail("SUGGESTION_PAST", "请提供未来的日程时间。", 409)
            event = await self.personal.repository.write_event(
                conn,
                "create",
                None,
                {},
                stamp,
                lambda _: fields,
            )
            if await self.personal.repository._conflicts(conn, event):
                fail("SCHEDULE_CONFLICT", "时段与现有日程冲突。", 409)
            acceptance = {"accepted_schedule_id": event["id"]}
        accepted = await update(conn, table, old, {**acceptance, "status": "ACCEPTED"}, stamp)
        return {
            key: accepted[key]
            for key in (
                "id",
                "status",
                "revision",
                "updated_at",
                "accepted_work_item_id",
                "accepted_schedule_id",
            )
        }

    async def _plan(self, conn, action, dto, target, now, identity):
        if action == "create_plan_draft":
            # 外层统一解码，因此草稿函数返回存储行。
            return await planning.create_draft(conn, self.personal, dto, now, identity)
        table = "planner_plan_drafts"
        old = await find(conn, table, target)
        check_revision(old, dto.expected_revision)
        if old["status"] != "DRAFT":
            fail("PLAN_CLOSED", "计划已处理或已失效。", 409)
        if action == "dismiss_plan_draft":
            return await update(conn, table, old, {"status": "DISMISSED"}, utc_text(now))
        return await planning.apply_draft(conn, self.personal, old, now)

    async def _link(self, conn, action, dto, target, now, identity):
        event = await find(conn, "schedule_events", target)
        return await planning.change_link(conn, event, dto, utc_text(now))
