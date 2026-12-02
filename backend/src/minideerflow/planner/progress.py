"""从当前有效记录计算进度，使用目标时区的半开周窗口。"""

from datetime import date, datetime, time, timedelta

from minideerflow.personal.models import utc_text, zone
from minideerflow.planner.repository import decode, rows


def calculate(goal, now, logs, milestones, *, trend_days=30):
    """输入仅来自存储的日志与里程碑，不接受模型估计。"""
    tracking = goal["tracking"]
    kind = tracking["type"]
    local_now = now.astimezone(zone(goal["timezone"]))
    today = local_now.date()
    actual = None

    # 1. 只纳入目标开始后、当前时刻之前的有效日志。
    logs = [
        log
        for log in logs
        if log["status"] == "ACTIVE"
        and log["occurred_at"] <= utc_text(now)
        and datetime.fromisoformat(log["occurred_at"]).astimezone(local_now.tzinfo).date()
        >= date.fromisoformat(goal["start_date"])
    ]
    if kind == "WEEKLY_COUNT":
        monday = today - timedelta(days=today.weekday())
        weeks = []
        for index in range(3, -1, -1):
            first = monday - timedelta(weeks=index)
            last = first + timedelta(weeks=1)
            start = utc_text(datetime.combine(first, time.min, local_now.tzinfo))
            end = utc_text(datetime.combine(last, time.min, local_now.tzinfo))
            counts = [
                log["activity_count"]
                for log in logs
                if log["kind"] == "ACTIVITY" and start <= log["occurred_at"] < end
            ]
            weeks.append(
                {
                    "start_date": first.isoformat(),
                    "end_exclusive": last.isoformat(),
                    "actual_count": sum(counts),
                    "has_records": bool(counts),
                }
            )
        actual = weeks[-1]["actual_count"]
        target = tracking["target_count"]
        detail = dict(**weeks[-1], target_count=target, weeks=weeks)
        ratio = actual / target * 100
    elif kind == "METRIC":
        points = sorted(
            (log for log in logs if log["kind"] == "METRIC"),
            key=lambda log: (log["occurred_at"], log["id"]),
        )
        actual = points[-1]["metric_value"] if points else None
        baseline, target = tracking["baseline"], tracking["target"]
        delta = actual - baseline if actual is not None else None
        ratio = delta / (target - baseline) * 100 if delta is not None else None
        start = today - timedelta(days=trend_days - 1)
        detail = {
            "baseline": baseline,
            "latest": actual,
            "target": target,
            "delta": delta,
            "unit": tracking["unit"],
            "has_records": bool(points),
            "trend": [
                {key: point[key] for key in ("id", "occurred_at", "metric_value")}
                for point in points
                if date.fromisoformat(point["local_date"]) >= start
            ][-200:],
        }
    else:
        effective = [item for item in milestones if item["status"] != "CANCELLED"]
        complete = [item for item in effective if item["status"] == "DONE"]
        actual, target = (
            sum(item["weight"] for item in complete),
            sum(item["weight"] for item in effective),
        )
        ratio = actual / target * 100 if target else None
        detail = {
            "completed_weight": actual,
            "total_weight": target,
            "completed_count": len(complete),
            "total_count": len(effective),
            "has_records": bool(effective),
        }

    # 2. 保留原始比例，只有展示用比例被限制在 0–100。
    return dict(
        goal_id=goal["id"],
        type=kind,
        as_of=utc_text(now),
        ratio=ratio,
        display_ratio=min(100, max(0, ratio)) if ratio is not None else None,
        achieved=ratio is not None and ratio >= 100,
        **detail,
    )


async def goal_progress(conn, goal, now, trend_days=30, *, include_trend=True):
    goal = decode(goal)
    kind = goal["tracking_type"]
    logs, milestones = [], []
    if kind == "MILESTONES":
        milestones = await rows(
            conn, "SELECT weight,status FROM planner_milestones WHERE goal_id=?", (goal["id"],)
        )
    else:
        local = now.astimezone(zone(goal["timezone"]))
        today = local.date()
        first = date.fromisoformat(goal["start_date"])
        if kind == "WEEKLY_COUNT":
            first = max(first, today - timedelta(days=today.weekday() + 21))
            logs = await rows(
                conn,
                """SELECT * FROM planner_goal_logs
                WHERE goal_id=? AND status='ACTIVE' AND kind='ACTIVITY'
                AND occurred_at BETWEEN ? AND ?""",
                (
                    goal["id"],
                    utc_text(datetime.combine(first, time.min, local.tzinfo)),
                    utc_text(now),
                ),
            )
        else:
            params = (
                goal["id"],
                utc_text(datetime.combine(first, time.min, local.tzinfo)),
                utc_text(now),
            )
            query = """SELECT * FROM planner_goal_logs
                WHERE goal_id=? AND status='ACTIVE' AND kind='METRIC'
                AND occurred_at BETWEEN ? AND ?"""
            latest = await rows(conn, query + " ORDER BY occurred_at DESC,id DESC LIMIT 1", params)
            if include_trend:
                first = max(first, today - timedelta(days=trend_days - 1))
                logs = await rows(
                    conn,
                    query + " ORDER BY occurred_at DESC,id DESC LIMIT 200",
                    (
                        goal["id"],
                        utc_text(datetime.combine(first, time.min, local.tzinfo)),
                        utc_text(now),
                    ),
                )
            if not logs:
                logs = latest
    result = calculate(goal, now, logs, milestones, trend_days=trend_days)
    if not include_trend:
        result.pop("trend", None)
        result.pop("weeks", None)
    return result
