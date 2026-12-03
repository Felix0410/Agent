"""日程事务统一处理可信 Run、版本及幂等回执。"""

import json
from uuid import UUID, uuid4

from minideerflow.personal.models import PersonalError

OVERLAPS = "start_at < ? AND ((end_at IS NULL AND start_at >= ?) OR end_at > ?)"


def uuid_text(value):
    try:
        if str(UUID(value)) == value:
            return value
    except (ValueError, TypeError, AttributeError):
        pass
    raise PersonalError("PERSONAL_INVALID_ID", "需要规范的 UUID。")


async def active_run(conn, identity):
    """在同一业务事务内校验 Run 和取消，模型不能提供这些身份。"""
    if identity is None:
        return
    run_id, thread_id = identity
    rows = await conn.execute_fetchall(
        """SELECT 1 FROM runs WHERE id=? AND thread_id=? AND status='RUNNING'
           AND cancel_requested_at IS NULL""",
        (run_id, thread_id),
    )
    if not rows:
        raise PersonalError("PERSONAL_RUN_INACTIVE", "运行已取消或不属于当前会话。", 409)


class ScheduleRepository:
    def __init__(self, database):
        self.database = database

    async def list(self, start, end, offset, limit, identity):
        async with self.database.transaction() as conn:
            await active_run(conn, identity)
            rows = await conn.execute_fetchall(
                f"""SELECT * FROM schedule_events WHERE status='ACTIVE' AND {OVERLAPS}
                     ORDER BY start_at,id LIMIT ? OFFSET ?""",
                (end, start, start, limit + 1, offset),
            )
            more = len(rows) > limit
            return {
                "events": [dict(row) for row in rows[:limit]],
                "has_more": more,
                "next_offset": offset + limit if more else None,
            }

    async def mutate(self, action, event_id, data, actor, key, now, prepare, identity):
        """重试只返回同键同参数的已提交回执，和日程改动在同一事务。"""
        from minideerflow.runtime.approval import arguments_digest

        fingerprint = arguments_digest([action, event_id, data])
        async with self.database.transaction() as conn:
            # 1. 在读旧回执之前也要校验可信运行身份。
            await active_run(conn, identity)
            saved = await conn.execute_fetchall(
                "SELECT fingerprint,receipt_json FROM personal_mutations WHERE actor=? AND action_key=?",
                (actor, key),
            )
            if saved:
                if saved[0]["fingerprint"] != fingerprint:
                    raise PersonalError(
                        "PERSONAL_IDEMPOTENCY_CONFLICT", "同一提交标识不能用于另一项操作。", 409
                    )
                return json.loads(saved[0]["receipt_json"])

            # 2. 校验版本并在同一事务内更新、记录冲突和回执。
            record = await self.write_event(conn, action, event_id, data, now, prepare)
            conflicts = await self._conflicts(conn, record) if record["status"] == "ACTIVE" else []
            receipt = {"event": record, "conflicts": conflicts}
            await conn.execute(
                "INSERT INTO personal_mutations VALUES(?,?,?,?)",
                (actor, key, fingerprint, json.dumps(receipt, ensure_ascii=False)),
            )
            return receipt

    @staticmethod
    async def write_event(conn, action, event_id, data, now, prepare):
        """在调用方事务写入一条日程，供单次修改和批量计划共用。"""
        if action == "create":
            record = dict(
                id=str(uuid4()),
                **prepare(None),
                revision=1,
                status="ACTIVE",
                created_at=now,
                updated_at=now,
            )
            await conn.execute(
                """INSERT INTO schedule_events(id,title,description,start_at,end_at,timezone,
                   revision,status,created_at,updated_at)
                   VALUES(:id,:title,:description,:start_at,:end_at,:timezone,
                   :revision,:status,:created_at,:updated_at)""",
                record,
            )
        else:
            rows = await conn.execute_fetchall(
                "SELECT * FROM schedule_events WHERE id=?", (event_id,)
            )
            if not rows:
                raise PersonalError("SCHEDULE_NOT_FOUND", "未找到该日程。", 404)
            record = dict(rows[0])
            if record["status"] != "ACTIVE" or record["revision"] != data["expected_revision"]:
                raise PersonalError(
                    "SCHEDULE_REVISION_CONFLICT", "日程已变化，请刷新后重新确认。", 409
                )
            if action == "update":
                record.update(prepare(record))
            else:
                record["status"] = "CANCELLED"
            record["expected"] = record["revision"]
            record["revision"] += 1
            record["updated_at"] = now
            await conn.execute(
                """UPDATE schedule_events SET title=:title,description=:description,
                   start_at=:start_at,end_at=:end_at,timezone=:timezone,status=:status,
                   revision=:revision,updated_at=:updated_at WHERE id=:id AND revision=:expected""",
                record,
            )
            del record["expected"]
        return record

    @staticmethod
    async def _conflicts(conn, record):
        t = record["start_at"]
        if record["end_at"] is None:
            condition = "start_at<=? AND (end_at>? OR (end_at IS NULL AND start_at=?))"
            params = (t, t, t)
        else:
            condition = OVERLAPS
            params = (record["end_at"], t, t)
        rows = await conn.execute_fetchall(
            f"""SELECT id,title,start_at,end_at FROM schedule_events
                WHERE status='ACTIVE' AND id<>? AND {condition} ORDER BY start_at,id""",
            (record["id"], *params),
        )
        return [dict(row) for row in rows]
