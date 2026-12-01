"""业务用量持久化：最终回复去重计数，真实Provider与估算分列。"""

import json

from pydantic import BaseModel, Field

from minideerflow.runtime.repository import _run


class UsageCall(BaseModel):
    invocation_id: str
    kind: str
    source: str
    usage_source: str = "unknown"
    estimated_input_tokens: int = 0
    estimated_input_tokens_v2: int | None = None
    estimator_version: str | None = None
    provider_input_tokens: int | None = None
    provider_output_tokens: int | None = None
    elapsed_ms: int = 0
    status: str = "PENDING"


class ModelUsageGroup(BaseModel):
    calls: int
    provider_input_tokens: int | None
    provider_output_tokens: int | None
    unknown_calls: int
    elapsed_ms: int


class RunUsage(BaseModel):
    recorded: bool = False
    run_id: str
    model_calls: int = 0
    tool_calls: int = 0
    provider_input_tokens: int | None = None
    provider_output_tokens: int | None = None
    usage_unknown_calls: int = 0
    estimated_input_tokens: int = 0
    estimated_input_tokens_v2: int | None = None
    estimated_v2_calls: int = 0
    estimator_version: str | None = None
    estimated_token_unit: str = "estimated_tokens_v2"
    elapsed_ms: int = 0
    approval_wait_ms: int = 0
    compaction_count: int = 0
    output_externalized_count: int = 0
    budget: dict = Field(default_factory=dict)
    estimate_unit: str = "utf8_json_bytes_v1"
    context_breakdown: dict | None = None
    tool_history_compaction_count: int = 0
    summary_settings: dict = Field(default_factory=dict)
    summary_calls: int = 0
    summary_diagnostic: dict | None = None
    summary_diagnostics: list[dict] | None = None
    summary_elapsed_ms: int | None = None
    summary_diagnostics_truncated: bool | None = None
    model_usage: dict[str, ModelUsageGroup] | None = None
    research_attempts: dict[str, dict[str, int]] = Field(default_factory=dict)
    research_cache_hits: int | None = None
    retrieval_diagnostics: dict | None = None


def retrieval_observations(traces):
    """从持久 ToolMessage 回执还原计数；旧 Run 或失败次数以未知呈现。"""
    searches = [trace for trace in traces if trace.name == "search_knowledge"]
    assessments = sum(trace.name == "assess_knowledge_evidence" for trace in traces)
    history = [trace for trace in traces if trace.name == "search_history"]
    if not searches and not assessments and not history:
        return None
    observations = []
    for trace in searches:
        if not trace.ok:
            continue
        try:
            result = json.loads(trace.result)
            if "retrieval_feedback" in result:
                observations.append((result["retrieval_feedback"], not result["hits"]))
        except (ValueError, TypeError, KeyError):
            continue
    feedback, empty = observations[-1] if observations else ({}, False)
    return {
        "search_tool_calls": len(searches),
        "recorded_retrievals": sum(not item["cache_hit"] for item, _ in observations),
        "cache_hits": sum(item["cache_hit"] for item, _ in observations),
        "unclassified_search_calls": len(searches) - len(observations),
        "assessment_tool_calls": assessments,
        "history_tool_calls": len(history),
        "history_repeated_calls": len(history)
        - len({json.dumps(t.args, sort_keys=True) for t in history}),
        "new_chunks_last": feedback.get("new_chunks"),
        "unique_chunks_in_context": feedback.get("total_unique_chunks"),
        "last_observation": (
            "empty"
            if empty
            else "cache_hit"
            if feedback.get("cache_hit")
            else "no_gain"
            if feedback.get("consecutive_no_gain")
            else "unknown"
        ),
        "stop_reason": "unknown",
    }


class UsageRepository:
    """同Run调用ID唯一；缺失usage不当作零token或价格。"""

    def __init__(self, database):
        self.database = database

    async def start(self, run_id, budget):
        async with self.database.transaction() as conn:
            await _run(conn, run_id)
            await conn.execute(
                "INSERT OR IGNORE INTO run_usage(run_id,budget_json) VALUES(?,?)",
                (run_id, json.dumps(budget)),
            )

    async def begin(self, run_id, call: UsageCall):
        """先提交调用预留，实际请求失败也保留真实尝试次数。"""
        async with self.database.transaction() as conn:
            await _run(conn, run_id)
            cur = await conn.execute(
                "INSERT OR IGNORE INTO usage_calls(invocation_id,run_id,kind,source,estimated_input_tokens,status,estimated_input_tokens_v2,estimator_version) VALUES(?,?,?,?,?,?,?,?)",
                (
                    call.invocation_id,
                    run_id,
                    call.kind,
                    call.source,
                    call.estimated_input_tokens,
                    "PENDING",
                    call.estimated_input_tokens_v2,
                    call.estimator_version,
                ),
            )
            if cur.rowcount:
                column = "model_calls" if call.kind == "model" else "tool_calls"
                await conn.execute(
                    f"UPDATE run_usage SET {column}={column}+1,estimated_input_tokens=estimated_input_tokens+? WHERE run_id=?",
                    (call.estimated_input_tokens, run_id),
                )
                if call.estimated_input_tokens_v2 is not None:
                    await conn.execute(
                        "UPDATE run_usage SET estimated_input_tokens_v2=COALESCE(estimated_input_tokens_v2,0)+?,estimated_v2_calls=estimated_v2_calls+1,estimator_version=? WHERE run_id=?",
                        (call.estimated_input_tokens_v2, call.estimator_version, run_id),
                    )

    async def finish(self, run_id, call: UsageCall):
        """仅第一次最终回执入账，不在stream chunk再次计费。"""
        async with self.database.transaction() as conn:
            cur = await conn.execute(
                "UPDATE usage_calls SET status=?,elapsed_ms=?,provider_input_tokens=?,provider_output_tokens=?,usage_source=? WHERE invocation_id=? AND run_id=? AND status='PENDING'",
                (
                    call.status,
                    call.elapsed_ms,
                    call.provider_input_tokens,
                    call.provider_output_tokens,
                    call.usage_source,
                    call.invocation_id,
                    run_id,
                ),
            )
            if cur.rowcount and call.kind == "model":
                if call.provider_input_tokens is None:
                    await conn.execute(
                        "UPDATE run_usage SET usage_unknown_calls=usage_unknown_calls+1 WHERE run_id=?",
                        (run_id,),
                    )
                else:
                    await conn.execute(
                        "UPDATE run_usage SET provider_input_tokens=COALESCE(provider_input_tokens,0)+?,provider_output_tokens=COALESCE(provider_output_tokens,0)+? WHERE run_id=?",
                        (call.provider_input_tokens, call.provider_output_tokens, run_id),
                    )

    async def metrics(self, run_id, elapsed_ms, compactions, externalized):
        async with self.database.transaction() as conn:
            await conn.execute(
                "UPDATE run_usage SET elapsed_ms=MAX(elapsed_ms,?),compaction_count=MAX(compaction_count,?),output_externalized_count=MAX(output_externalized_count,?) WHERE run_id=?",
                (elapsed_ms, compactions, externalized, run_id),
            )

    async def context_diagnostic(self, run_id, data):
        """追加到已有预算JSON，旧SQL列值与历史单位均不改变。"""
        async with self.database.transaction() as conn:
            async with conn.execute(
                "SELECT budget_json FROM run_usage WHERE run_id=?", (run_id,)
            ) as cur:
                row = await cur.fetchone()
            if row:
                budget = json.loads(row[0])
                budget["context_breakdown"] = data
                await conn.execute(
                    "UPDATE run_usage SET budget_json=? WHERE run_id=?",
                    (json.dumps(budget), run_id),
                )

    async def record_compaction(self, run_id, reason):
        """刷新后也能区分本轮工具压缩，不从模型文本猜测实际次数。"""
        if reason != "CURRENT_RUN_TOOL_HISTORY":
            return
        async with self.database.transaction() as conn:
            async with conn.execute(
                "SELECT budget_json FROM run_usage WHERE run_id=?", (run_id,)
            ) as cur:
                row = await cur.fetchone()
            budget = json.loads(row[0])
            budget["tool_history_compaction_count"] = (
                budget.get("tool_history_compaction_count", 0) + 1
            )
            await conn.execute(
                "UPDATE run_usage SET budget_json=? WHERE run_id=?", (json.dumps(budget), run_id)
            )

    async def summary_observation(self, run_id, data):
        """只保存官方摘要前后数值，原Run/来源/工具轨迹不因Graph压缩删除。"""
        async with self.database.transaction() as conn:
            async with conn.execute(
                "SELECT budget_json FROM run_usage WHERE run_id=?", (run_id,)
            ) as cur:
                row = await cur.fetchone()
            budget = json.loads(row[0])
            budget["summary_diagnostic"] = data
            recent = [*budget.get("summary_diagnostics", []), data]
            budget["summary_diagnostics"] = recent[-32:]
            budget["summary_diagnostics_truncated"] = (
                budget.get("summary_diagnostics_truncated", False) or len(recent) > 32
            )
            budget["summary_elapsed_ms"] = budget.get("summary_elapsed_ms", 0) + data["elapsed_ms"]
            await conn.execute(
                "UPDATE run_usage SET budget_json=? WHERE run_id=?", (json.dumps(budget), run_id)
            )

    async def get(self, run_id):
        """读取同Run权威累计，未开始时Provider数字仍为NULL。"""
        async with self.database.transaction() as conn:
            run = await _run(conn, run_id)
            async with conn.execute("SELECT * FROM run_usage WHERE run_id=?", (run_id,)) as cur:
                row = await cur.fetchone()
            if row is None:
                return RunUsage(run_id=run_id)
            data = dict(row)
            async with conn.execute(
                """SELECT waiting_ms + CASE WHEN phase='WAITING_APPROVAL' AND ?='RUNNING'
                   THEN MAX(0,CAST(ROUND((julianday('now')-julianday(updated_at))*86400000) AS INTEGER))
                   ELSE 0 END FROM run_execution WHERE run_id=?""",
                (run.status.value, run_id),
            ) as cur:
                waiting = await cur.fetchone()
            if waiting:
                data["approval_wait_ms"] = waiting[0]
            data["recorded"] = True
            data["retrieval_diagnostics"] = retrieval_observations(run.tool_calls)
            data["budget"] = json.loads(data.pop("budget_json"))
            data["context_breakdown"] = data["budget"].get("context_breakdown")
            data["summary_diagnostic"] = data["budget"].get("summary_diagnostic")
            data["summary_settings"] = data["budget"].get("summarization", {})
            data["research_cache_hits"] = data["budget"].get("research_cache_hits")
            for key in (
                "summary_diagnostics",
                "summary_elapsed_ms",
                "summary_diagnostics_truncated",
            ):
                data[key] = data["budget"].get(key)
            if data["summary_settings"].get("strategy_version") and data["compaction_count"] == 0:
                data["summary_diagnostics"] = data["summary_diagnostics"] or []
                data["summary_elapsed_ms"] = data["summary_elapsed_ms"] or 0
                data["summary_diagnostics_truncated"] = False
            # 源记录按 invocation ID 去重；未上报用量的调用保留未知。
            async with conn.execute(
                """SELECT CASE WHEN source IN ('summary','knowledge_assessment')
                   THEN source ELSE 'other' END AS category,
                   COUNT(*) AS calls,SUM(provider_input_tokens) AS provider_input_tokens,
                   SUM(provider_output_tokens) AS provider_output_tokens,
                   SUM(provider_input_tokens IS NULL OR provider_output_tokens IS NULL) AS unknown_calls,
                   SUM(elapsed_ms) AS elapsed_ms FROM usage_calls
                   WHERE run_id=? AND kind='model' GROUP BY category""",
                (run_id,),
            ) as cur:
                groups = {row["category"]: dict(row) for row in await cur.fetchall()}
            data["summary_calls"] = groups.get("summary", {}).get("calls", 0)
            if sum(group["calls"] for group in groups.values()) == data["model_calls"]:
                data["model_usage"] = groups
            async with conn.execute(
                "SELECT kind,status,COUNT(*) FROM research_requests WHERE run_id=? GROUP BY kind,status",
                (run_id,),
            ) as cur:
                attempts = {}
                for kind, status, count in await cur.fetchall():
                    attempts.setdefault(kind, {})[status] = count
                data["research_attempts"] = attempts
            data["tool_history_compaction_count"] = data["budget"].get(
                "tool_history_compaction_count", 0
            )
            return RunUsage(**data)
