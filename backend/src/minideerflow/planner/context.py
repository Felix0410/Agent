"""个人上下文在一个 SQLite 快照内投影当前事实与待确认建议。"""

from datetime import timedelta

from minideerflow.personal.models import utc_text
from minideerflow.planner.models import PlanningWindow
from minideerflow.planner.planning import availability, conflicts, snapshot
from minideerflow.planner.progress import goal_progress
from minideerflow.planner.repository import decode, rows

SECTIONS = (
    "goals",
    "work_items",
    "schedules",
    "automation",
    "conflicts",
    "suggestions",
    "availability",
)
ITEM_ORDER = """ORDER BY due_at IS NULL,due_at,
    CASE priority WHEN 'HIGH' THEN 0 WHEN 'NORMAL' THEN 1 ELSE 2 END,id"""


def section(records, limit, total=None):
    return {
        "items": records[:limit],
        "total": len(records) if total is None else total,
        "has_more": (len(records) if total is None else total) > limit,
    }


async def select_section(conn, query, params, limit, order):
    totals = await rows(conn, f"SELECT COUNT(*) AS n FROM ({query})", params)
    records = await rows(conn, query + " " + order + " LIMIT ?", (*params, limit))
    return section(records, limit, totals[0]["n"])


async def get_context(
    conn, personal, now, window, sections=None, goal_id=None, *, planning=False, automation=True
):
    """关联筛选作用于投影，冲突和空闲仍使用完整的范围日程。"""
    if window.from_date is None and window.to_date is None and not planning:
        today = now.astimezone(personal.zone).date()
        window = PlanningWindow(
            from_date=today.isoformat(), to_date=(today + timedelta(days=6)).isoformat()
        )
    scope = await snapshot(conn, personal, window, now)
    stamp = utc_text(now)
    limit = 20 if planning else 10
    result = {
        "as_of": stamp,
        "timezone": personal.zone.key,
        "range": {key: scope[key] for key in PlanningWindow.model_fields},
    }
    events = scope["events"]
    filter_goal = " AND goal_id=?" if goal_id else ""
    params = (goal_id,) if goal_id else ()
    for name in sections if sections is not None else SECTIONS:
        if name == "goals":
            result[name] = await select_section(
                conn,
                "SELECT * FROM planner_goals WHERE " + ("id=?" if goal_id else "status='ACTIVE'"),
                params,
                limit,
                "ORDER BY created_at DESC,id",
            )
            for index, record in enumerate(result[name]["items"]):
                goal = decode(record)
                goal["progress"] = await goal_progress(conn, record, now, include_trend=False)
                result[name]["items"][index] = goal
        elif name == "work_items":
            result[name] = await select_section(
                conn,
                """SELECT w.*,a.status AS linked_event_status,
                EXISTS(SELECT 1 FROM planner_schedule_links l JOIN schedule_events s
                  ON l.schedule_id=s.id WHERE l.work_item_id=w.id AND s.status='ACTIVE'
                  AND s.start_at>=?) AS scheduled
                FROM planner_work_items w LEFT JOIN always_on_tasks a ON w.linked_event_id=a.id
                WHERE w.status='OPEN'"""
                + (" AND w.goal_id=?" if goal_id else ""),
                (stamp, *params),
                limit,
                ITEM_ORDER.replace("END,id", "END,w.id"),
            )
        elif name == "schedules":
            result[name] = section(
                [e for e in events if not goal_id or e["goal_id"] == goal_id],
                200 if planning else limit,
            )
        elif name == "automation":
            if not automation:
                result[name] = {**section([], limit), "unavailable": "ALWAYS_ON_DISABLED"}
                continue
            result[name] = await select_section(
                conn,
                """SELECT t.id,t.title,t.status,t.revision,t.next_check_at,
                     (SELECT e.status FROM always_on_executions e WHERE e.task_id=t.id
                      ORDER BY e.created_at DESC,e.id DESC LIMIT 1) AS latest_execution_status
                     FROM always_on_tasks t WHERE t.status IN ('ACTIVE','PAUSED')"""
                + (
                    " AND t.id IN (SELECT linked_event_id FROM planner_work_items WHERE goal_id=?)"
                    if goal_id
                    else ""
                ),
                params,
                limit,
                "ORDER BY next_check_at IS NULL,next_check_at,id",
            )
        elif name == "suggestions":
            result[name] = await select_section(
                conn,
                """SELECT id,kind,title,status,revision,proposed_due,proposed_start
                    FROM planner_suggestions WHERE status='PENDING' AND created_at>?"""
                + filter_goal,
                (utc_text(now - timedelta(days=30)), *params),
                limit,
                "ORDER BY created_at DESC,id",
            )
        elif name == "conflicts":
            result[name] = section(conflicts(events), limit)
        else:
            result[name] = section(
                availability(scope, events, now, personal.zone), 201 if planning else limit
            )
    return result
