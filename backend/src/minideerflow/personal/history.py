"""逐会话授权的 FTS5 派生索引与本轮历史证据。"""

import json
import re
import sqlite3
from datetime import datetime
from uuid import uuid4

from minideerflow.knowledge.fusion import reciprocal_rank_fusion
from minideerflow.knowledge.lexical import _match, _terms
from minideerflow.personal.models import PersonalError, date_window
from minideerflow.personal.repository import active_run, uuid_text
from minideerflow.runtime.models import utc_now_iso

TABLES = {"unicode61": "personal_fts_words", "trigram": "personal_fts_trigrams"}
SCOPED = """FROM runs r JOIN personal_history_permissions p ON p.thread_id=r.thread_id
            JOIN threads t ON t.id=r.thread_id"""
HIT_FIELDS = """r.id,r.thread_id,r.input_message,r.created_at,t.title,
                p.revision AS permission_revision"""


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class HistoryIndex:
    def __init__(self, database, personal):
        self.database = database
        self.personal = personal
        self.tables = {}

    def check_enabled(self):
        if not self.personal.settings.personal_history_enabled:
            raise PersonalError("PERSONAL_HISTORY_DISABLED", "个人历史检索未启用。", 409)

    async def initialize(self):
        """探测真实 tokenizer；重建过的空索引标记 dirty，不宣称历史完整。"""
        if not self.personal.settings.personal_history_enabled:
            return
        for tokenizer, table in TABLES.items():
            try:
                async with self.database.transaction() as conn:
                    present = await conn.execute_fetchall(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                    )
                    await conn.execute(
                        f"""CREATE VIRTUAL TABLE IF NOT EXISTS {table} USING fts5(
                            input_message, run_id UNINDEXED, thread_id UNINDEXED, tokenize='{tokenizer}')"""
                    )
                    if not present:
                        await conn.execute(
                            "UPDATE personal_history_permissions SET dirty=1 WHERE enabled=1"
                        )
                self.tables[tokenizer] = table
            except sqlite3.Error:
                continue

    async def _permission(self, conn, thread_id):
        if not await conn.execute_fetchall(
            "SELECT 1 FROM threads WHERE id=?", (uuid_text(thread_id),)
        ):
            raise PersonalError("PERSONAL_THREAD_NOT_FOUND", "未找到会话。", 404)
        rows = await conn.execute_fetchall(
            "SELECT enabled,revision,dirty FROM personal_history_permissions WHERE thread_id=?",
            (thread_id,),
        )
        if not rows:
            return {"enabled": False, "revision": 0, "index_state": "disabled"}
        row = rows[0]
        enabled = bool(row["enabled"])
        degraded = bool(row["dirty"]) or len(self.tables) != len(TABLES)
        return {
            "enabled": enabled,
            "revision": row["revision"],
            "index_state": ("degraded" if degraded else "ready") if enabled else "disabled",
        }

    async def permission(self, thread_id):
        self.check_enabled()
        async with self.database.transaction() as conn:
            return await self._permission(conn, thread_id)

    async def set_permission(self, thread_id, expected_revision, enabled=None):
        """授权和撤回由用户发出，revision 防止旧 UI 请求覆盖新状态。"""
        self.check_enabled()
        async with self.database.transaction() as conn:
            saved = await self._permission(conn, thread_id)
            if saved["revision"] != expected_revision or (enabled is None and not saved["enabled"]):
                raise PersonalError("PERSONAL_HISTORY_CONFLICT", "授权状态已变化，请刷新。", 409)
            target = saved["enabled"] if enabled is None else enabled
            revision = expected_revision + 1 if enabled is not None else expected_revision
            await conn.execute(
                """INSERT INTO personal_history_permissions VALUES(?,?,?,?,1)
                   ON CONFLICT(thread_id) DO UPDATE SET enabled=excluded.enabled, revision=excluded.revision,
                   updated_at=excluded.updated_at,dirty=1""",
                (thread_id, int(target), revision, utc_now_iso()),
            )
            await self._rebuild(conn, thread_id, target)
            return await self._permission(conn, thread_id)

    async def _rebuild(self, conn, thread_id, enabled):
        # 权限在派生索引之前落位，清理失败仍通过权限 JOIN 拒绝新检索。
        await conn.execute("SAVEPOINT personal_history_rebuild")
        try:
            for table in self.tables.values():
                await conn.execute(f"DELETE FROM {table} WHERE thread_id=?", (thread_id,))
                if not enabled:
                    continue
                after = ""
                while True:
                    rows = await conn.execute_fetchall(
                        """SELECT id,input_message FROM runs WHERE thread_id=? AND status='SUCCEEDED' AND origin='USER'
                           AND id>? ORDER BY id LIMIT 200""",
                        (thread_id, after),
                    )
                    if not rows:
                        break
                    await conn.executemany(
                        f"INSERT INTO {table}(input_message,run_id,thread_id) VALUES(?,?,?)",
                        [(row["input_message"], row["id"], thread_id) for row in rows],
                    )
                    after = rows[-1]["id"]
            if self.tables:
                await conn.execute(
                    "UPDATE personal_history_permissions SET dirty=0 WHERE thread_id=?",
                    (thread_id,),
                )
        except sqlite3.Error:
            await conn.execute("ROLLBACK TO personal_history_rebuild")
        finally:
            await conn.execute("RELEASE personal_history_rebuild")

    async def observe_success(self, conn, run):
        """终态事务中的派生写入；索引错误不改主 Run 成功语义。"""
        enabled = await conn.execute_fetchall(
            "SELECT 1 FROM personal_history_permissions WHERE thread_id=? AND enabled=1",
            (run.thread_id,),
        )
        if not enabled or not self.tables:
            return
        await conn.execute("SAVEPOINT personal_history_turn")
        try:
            for table in self.tables.values():
                await conn.execute(
                    f"INSERT INTO {table}(input_message,run_id,thread_id) VALUES(?,?,?)",
                    (run.input_message, run.id, run.thread_id),
                )
        except sqlite3.Error:
            await conn.execute("ROLLBACK TO personal_history_turn")
            await conn.execute(
                "UPDATE personal_history_permissions SET dirty=1 WHERE thread_id=?",
                (run.thread_id,),
            )
        finally:
            await conn.execute("RELEASE personal_history_turn")

    def _bounds(self, first, last):
        today = self.personal.clock().astimezone(self.personal.zone).date()
        params = []
        clauses = []
        for value, start in ((first, True), (last, False)):
            if value:
                bounds = date_window(value, value, self.personal.zone, today)
                clauses.append("r.created_at>=?" if start else "r.created_at<?")
                params.append(datetime.fromisoformat(bounds[0 if start else 1]).isoformat())
        if first and last and first > last:
            raise PersonalError("PERSONAL_INVALID_DATE_RANGE", "截止日期早于起始日期。")
        return clauses, params

    async def search(self, identity, query, keywords, thread_id, first, last, top_k):
        """同一 SQL 快照完成 scope、排序、实际摘录及来源登记。"""
        self.check_enabled()
        words, trigrams, short = _terms(query, keywords)
        clauses = ["p.enabled=1", "r.status='SUCCEEDED'", "r.origin='USER'", "r.id<>?"]
        params = [identity[0]]
        if thread_id is not None:
            clauses.append("r.thread_id=?")
            params.append(uuid_text(thread_id))
        bounds, dates = self._bounds(first, last)
        clauses.extend(bounds)
        params.extend(dates)
        scope = " AND ".join(clauses)
        async with self.database.transaction() as conn:
            await active_run(conn, identity)
            dirty = await conn.execute_fetchall(
                "SELECT 1 FROM personal_history_permissions WHERE enabled=1 AND dirty=1 LIMIT 1"
            )
            degraded = bool(dirty) or len(self.tables) != len(TABLES)
            branches = []
            try:
                for tokenizer, terms in (("unicode61", words), ("trigram", trigrams)):
                    table = self.tables.get(tokenizer)
                    if table and terms:
                        branches.append(
                            await conn.execute_fetchall(
                                f"""SELECT {HIT_FIELDS} {SCOPED}
                            JOIN {table} ON {table}.run_id=r.id AND {table}.thread_id=r.thread_id
                            WHERE {scope} AND {table} MATCH ?
                            ORDER BY bm25({table}),r.created_at DESC,r.id LIMIT 24""",
                                (*params, _match(terms)),
                            )
                        )
            except sqlite3.Error:
                degraded = True
            substring_terms = [*short, *words, *trigrams] if degraded else short
            if substring_terms:
                checks = " OR ".join(
                    "instr(lower(input_message),lower(?))>0" for _ in substring_terms
                )
                # 缺索引时最近 500 条授权原话为候选，限制发生在逐条文案比较之前。
                cap = "LIMIT 500" if degraded else ""
                branches.append(
                    await conn.execute_fetchall(
                        f"""WITH scoped AS (SELECT {HIT_FIELDS} {SCOPED} WHERE {scope}
                        ORDER BY r.created_at DESC,r.id {cap})
                        SELECT * FROM scoped WHERE {checks} ORDER BY created_at DESC,id LIMIT 24""",
                        (*params, *substring_terms),
                    )
                )
            by_id = {row["id"]: row for branch in branches for row in branch}
            ranked = []
            for branch in branches:
                ranked = [
                    key
                    for key, _ in reciprocal_rank_fusion(
                        ranked, list(dict.fromkeys(row["id"] for row in branch)), limit=24
                    )
                ]
            result = {"index_state": "degraded" if degraded else "ready", "hits": []}
            for run_id in ranked[:top_k]:
                hit = self._excerpt(by_id[run_id], [*short, *words, *trigrams])
                if len(encode({**result, "hits": [*result["hits"], hit]}).encode()) > 8192:
                    result["truncated"] = True
                    break
                await conn.execute(
                    """INSERT INTO run_history_evidence
                       (id,run_id,source_run_id,source_thread_id,source_title,quote,start_offset,
                        end_offset,source_time,permission_revision,truncated)
                       VALUES(:id,:run_id,:source_run_id,:source_thread_id,:source_title,:quote,
                        :start_offset,:end_offset,:source_time,:permission_revision,:truncated)""",
                    {**hit, "run_id": identity[0]},
                )
                result["hits"].append(hit)
            return result

    @staticmethod
    def _excerpt(row, terms):
        """只返回实际原话的连续片段，标记字符偏移。"""
        text = row["input_message"]
        matches = [re.search(re.escape(term), text, re.IGNORECASE) for term in terms]
        first = min((match.start() for match in matches if match), default=0)
        start = max(0, first - 55)
        quote = text[start : start + 300]
        return {
            "id": str(uuid4()),
            "source_run_id": row["id"],
            "source_thread_id": row["thread_id"],
            "source_title": row["title"],
            "quote": quote,
            "start_offset": start,
            "end_offset": start + len(quote),
            "source_time": row["created_at"],
            "role": "user",
            "permission_revision": row["permission_revision"],
            "truncated": start > 0 or start + len(quote) < len(text),
        }

    async def evidence(self, run_id):
        """旧证据回执只显示当时已返回的内容，当前权限不能由旧引用恢复。"""
        async with self.database.transaction() as conn:
            runs = await conn.execute_fetchall(
                "SELECT answer,partial_answer FROM runs WHERE id=?", (uuid_text(run_id),)
            )
            if not runs:
                raise PersonalError("RUN_NOT_FOUND", "未找到运行。", 404)
            row = runs[0]
            ids = set(
                re.findall(r"\[H:([^\]\r\n]*)\]", row["answer"] or row["partial_answer"] or "")
            )
            rows = await conn.execute_fetchall(
                "SELECT * FROM run_history_evidence WHERE run_id=? ORDER BY rowid", (run_id,)
            )
            evidence = [
                {
                    **dict(hit),
                    "truncated": bool(hit["truncated"]),
                    "role": "user",
                    "cited": hit["id"] in ids,
                }
                for hit in rows
            ]
            invalid = ids - {item["id"] for item in evidence}
            return {
                "evidence": evidence,
                "invalid_reference_count": len(invalid),
                "citation_gap_candidate": bool(
                    row["answer"] and evidence and not any(hit["cited"] for hit in evidence)
                ),
            }
