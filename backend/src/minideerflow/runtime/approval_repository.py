"""SQL 管理原生中断的业务游标、决策以及副作用前的 CAS。"""

import json
from uuid import uuid4

from minideerflow.agents.service import ToolTrace
from minideerflow.runtime.approval import ApprovalError, arguments_digest
from minideerflow.runtime.models import RunStatus, utc_now_iso
from minideerflow.runtime.repository import _run

APPROVAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS run_execution (
    run_id TEXT PRIMARY KEY REFERENCES runs(id),
    phase TEXT NOT NULL CHECK(phase IN ('RUNNING','WAITING_APPROVAL','RESUME_QUEUED')),
    policy_fingerprint TEXT NOT NULL, graph_version TEXT NOT NULL,
    active_elapsed_ms INTEGER NOT NULL, waiting_ms INTEGER NOT NULL DEFAULT 0,
    snapshot_json TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS run_approvals (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
    thread_id TEXT NOT NULL REFERENCES threads(id),
    revision INTEGER NOT NULL, checkpoint_id TEXT NOT NULL, checkpoint_ns TEXT NOT NULL,
    interrupt_id TEXT NOT NULL, action_json TEXT NOT NULL, decision_json TEXT,
    state TEXT NOT NULL CHECK(state IN ('PENDING','DECIDED','RESUMING','RESOLVED','CANCELLED','STALE')),
    created_at TEXT NOT NULL, UNIQUE(run_id,revision)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_approval ON run_approvals(run_id)
    WHERE state IN ('PENDING','DECIDED','RESUMING');
CREATE TABLE IF NOT EXISTS run_approval_actions (
    approval_id TEXT NOT NULL REFERENCES run_approvals(id), tool_call_id TEXT NOT NULL,
    name TEXT NOT NULL, original_args_digest TEXT NOT NULL, approved_args_digest TEXT,
    decision TEXT, receipt_json TEXT, execution_state TEXT NOT NULL DEFAULT 'NOT_STARTED'
       CHECK(execution_state IN ('NOT_STARTED','STARTED','CONFIRMED','REJECTED')),
    PRIMARY KEY(approval_id,tool_call_id)
);
"""


async def _one(conn, sql, params):
    async with conn.execute(sql, params) as cursor:
        return await cursor.fetchone()


def _decode(row):
    if row is None:
        return None
    data = dict(row)
    data["actions"] = json.loads(data.pop("action_json"))
    decision = data.pop("decision_json")
    data["decision"] = json.loads(decision) if decision else None
    return data


class ApprovalRepository:
    """Run 的真实决策、去重和副作用身份均取自 SQLite。"""

    def __init__(self, database):
        self.database = database

    async def read(self, run_id, approval_id=None):
        async with self.database.transaction() as conn:
            run = await _run(conn, run_id)
            if approval_id:
                row = await _one(
                    conn,
                    "SELECT * FROM run_approvals WHERE run_id=? AND id=?",
                    (run_id, approval_id),
                )
            else:
                row = await _one(
                    conn,
                    "SELECT * FROM run_approvals WHERE run_id=? ORDER BY revision DESC LIMIT 1",
                    (run_id,),
                )
            execution = await _one(conn, "SELECT * FROM run_execution WHERE run_id=?", (run_id,))
            return run, _decode(row), dict(execution) if execution else None

    async def pause(self, run, cursor, *, snapshot, fingerprint, version, elapsed_ms, traces):
        """Graph 已同步落盘后提交等待与审批动作。取消竞争由同一事务裁定。"""
        async with self.database.transaction() as conn:
            current = await _run(conn, run.id)
            if current.status != RunStatus.RUNNING or current.cancel_requested_at:
                raise ApprovalError("RUN_CANCEL_REQUESTED")
            # 1. 只有完成的恢复段能被新审批接替，未知写入由 Runner 优先拦截。
            await conn.execute(
                "UPDATE run_approvals SET state='RESOLVED' WHERE run_id=? AND state='RESUMING'",
                (run.id,),
            )
            row = await _one(
                conn,
                "SELECT COALESCE(MAX(revision),0) + 1 FROM run_approvals WHERE run_id=?",
                (run.id,),
            )
            revision = row[0]
            approval_id = str(uuid4())
            now = utc_now_iso()
            # 2. 保存已确认轨迹以及真实中断游标，再以同事务发布 WAITING_APPROVAL。
            await conn.execute(
                """INSERT INTO run_approvals VALUES(?,?,?,?,?,?,?,?,NULL,'PENDING',?)""",
                (
                    approval_id,
                    run.id,
                    run.thread_id,
                    revision,
                    cursor["checkpoint_id"],
                    cursor["checkpoint_ns"],
                    cursor["interrupt_id"],
                    json.dumps(cursor["actions"]),
                    now,
                ),
            )
            await conn.executemany(
                """INSERT INTO run_approval_actions
                   (approval_id,tool_call_id,name,original_args_digest) VALUES(?,?,?,?)""",
                [
                    (
                        approval_id,
                        action["tool_call_id"],
                        action["name"],
                        arguments_digest(action["args"]),
                    )
                    for action in cursor["actions"]
                ],
            )
            await conn.execute(
                """INSERT INTO run_execution
                   (run_id,phase,policy_fingerprint,graph_version,active_elapsed_ms,snapshot_json,updated_at)
                   VALUES(?,'WAITING_APPROVAL',?,?,?,?,?)
                   ON CONFLICT(run_id) DO UPDATE SET phase='WAITING_APPROVAL',
                   active_elapsed_ms=excluded.active_elapsed_ms, snapshot_json=excluded.snapshot_json,
                   updated_at=excluded.updated_at""",
                (run.id, fingerprint, version, elapsed_ms, json.dumps(snapshot), now),
            )
            await conn.execute(
                "UPDATE runs SET tool_trace_json=? WHERE id=?",
                (json.dumps([trace.model_dump() for trace in traces], ensure_ascii=False), run.id),
            )
            return approval_id

    async def decide(self, run_id, approval, decisions, *, queue_available):
        """原决定可幂等读取；只有等待态第一次写入或原 DECIDED 可进入恢复队列。"""
        async with self.database.transaction() as conn:
            run = await _run(conn, run_id)
            row = await _one(conn, "SELECT * FROM run_approvals WHERE id=?", (approval["id"],))
            current = _decode(row)
            if not current or current["revision"] != approval["revision"]:
                raise ApprovalError("APPROVAL_STALE")
            if current["decision"] is not None and current["decision"] != decisions:
                raise ApprovalError("APPROVAL_DECISION_CONFLICT")
            if current["state"] in {"RESOLVED", "RESUMING"} and current["decision"] == decisions:
                return False
            if run.status != RunStatus.RUNNING or run.cancel_requested_at:
                raise ApprovalError("APPROVAL_STALE")
            if current["state"] not in {"PENDING", "DECIDED"}:
                raise ApprovalError("APPROVAL_STALE")
            if not queue_available:
                raise ApprovalError("RUN_QUEUE_FULL")
            if current["state"] == "DECIDED":
                return True
            # 拒绝回执由官方 middleware 生成，不进入真实工具执行计数。
            for action, decision in zip(current["actions"], decisions, strict=True):
                choice = decision["type"]
                args = decision["edited_action"]["args"] if choice == "edit" else action["args"]
                await conn.execute(
                    """UPDATE run_approval_actions SET decision=?, approved_args_digest=?,
                       execution_state=? WHERE approval_id=? AND tool_call_id=?""",
                    (
                        choice,
                        arguments_digest(args),
                        "REJECTED" if choice == "reject" else "NOT_STARTED",
                        current["id"],
                        action["tool_call_id"],
                    ),
                )
            await conn.execute(
                "UPDATE run_approvals SET state='DECIDED',decision_json=? WHERE id=? AND state='PENDING'",
                (json.dumps(decisions), current["id"]),
            )
            now = utc_now_iso()
            await conn.execute(
                """UPDATE run_execution SET phase='RESUME_QUEUED',updated_at=?,
                   waiting_ms=waiting_ms + MAX(0,CAST(ROUND((julianday(?) - julianday(updated_at))*86400000) AS INTEGER))
                   WHERE run_id=? AND phase='WAITING_APPROVAL'""",
                (now, now, run_id),
            )
            return True

    async def claim(self, run_id, approval_id):
        """只有未取消的明确决定能消费恢复；RESUMING 永远不会由重启自动消费。"""
        async with self.database.transaction() as conn:
            run = await _run(conn, run_id)
            if run.cancel_requested_at or run.status != RunStatus.RUNNING:
                raise ApprovalError("RUN_CANCEL_REQUESTED")
            async with conn.execute(
                "UPDATE run_approvals SET state='RESUMING' WHERE id=? AND run_id=? AND state='DECIDED'",
                (approval_id, run_id),
            ) as cursor:
                if cursor.rowcount != 1:
                    raise ApprovalError("APPROVAL_STALE")
            await conn.execute(
                "UPDATE run_execution SET phase='RUNNING',updated_at=? WHERE run_id=?",
                (utc_now_iso(), run_id),
            )

    async def begin_action(self, run_id, call):
        """权限校验后、真正执行前记录 STARTED；不自动重放已启动的写操作。"""
        async with self.database.transaction() as conn:
            run = await _run(conn, run_id)
            if run.cancel_requested_at or run.status != RunStatus.RUNNING:
                raise ApprovalError("RUN_CANCEL_REQUESTED")
            row = await _one(
                conn,
                """SELECT a.* FROM run_approval_actions a JOIN run_approvals p ON a.approval_id=p.id
                   WHERE p.run_id=? AND p.state='RESUMING' AND a.tool_call_id=?""",
                (run_id, call["id"]),
            )
            if row and row["execution_state"] == "STARTED":
                raise ApprovalError("OUTCOME_UNKNOWN")
            if (
                row is None
                or row["execution_state"] != "NOT_STARTED"
                or row["name"] != call["name"]
                or row["approved_args_digest"] != arguments_digest(call["args"])
            ):
                raise ApprovalError("APPROVAL_ACTION_DENIED")
            await conn.execute(
                """UPDATE run_approval_actions SET execution_state='STARTED'
                   WHERE approval_id=? AND tool_call_id=? AND execution_state='NOT_STARTED'""",
                (row["approval_id"], call["id"]),
            )
            return row["approval_id"]

    async def confirm_action(self, approval_id, call, result):
        """与 CONFIRMED 同事务写真实回执，覆盖流消费前进程被取消的窗口。"""
        async with self.database.transaction() as conn:
            row = await _one(
                conn,
                "SELECT decision FROM run_approval_actions WHERE approval_id=? AND tool_call_id=?",
                (approval_id, call["id"]),
            )
            text = result.content if isinstance(result.content, str) else str(result.content)
            trace = ToolTrace(
                tool_call_id=call["id"],
                name=call["name"],
                args=call["args"],
                result=text,
                ok=result.status != "error" and not text.startswith("ERROR["),
                execution_state="EDITED" if row and row["decision"] == "edit" else "CONFIRMED",
            )
            async with conn.execute(
                """UPDATE run_approval_actions SET execution_state='CONFIRMED', receipt_json=?
                   WHERE approval_id=? AND tool_call_id=? AND execution_state='STARTED'""",
                (trace.model_dump_json(), approval_id, call["id"]),
            ) as cursor:
                if cursor.rowcount != 1:
                    raise ApprovalError("OUTCOME_UNKNOWN")

    async def merge_confirmed(self, run_id, traces):
        """补齐未被流消费的确认回执，同一工具 ID 只出现一次。"""
        async with (
            self.database.transaction() as conn,
            conn.execute(
                """SELECT a.receipt_json FROM run_approval_actions a JOIN run_approvals p
                   ON a.approval_id=p.id WHERE p.run_id=? AND a.execution_state='CONFIRMED'
                   AND a.receipt_json IS NOT NULL ORDER BY p.revision, a.rowid""",
                (run_id,),
            ) as cursor,
        ):
            confirmed = [ToolTrace.model_validate_json(row[0]) for row in await cursor.fetchall()]
        seen = {trace.tool_call_id for trace in traces if trace.tool_call_id}
        return [*traces, *(trace for trace in confirmed if trace.tool_call_id not in seen)]

    async def recoverable(self):
        async with (
            self.database.transaction() as conn,
            conn.execute(
                """SELECT r.id FROM runs r JOIN run_execution e ON r.id=e.run_id
                   WHERE r.status='RUNNING'"""
            ) as cursor,
        ):
            return [row[0] for row in await cursor.fetchall()]

    async def action_states(self, approval_id):
        async with (
            self.database.transaction() as conn,
            conn.execute(
                "SELECT execution_state FROM run_approval_actions WHERE approval_id=?",
                (approval_id,),
            ) as cursor,
        ):
            return {row[0] for row in await cursor.fetchall()}
