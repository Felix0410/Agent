import { useEffect, useState } from "react";
import { getUsage } from "../api/runtime";
import type { RunUsage } from "../api/runtime";

const triggerLabels: Record<string, string> = {
  APPROX_TOKENS: "近似上下文 Token 达阈值",
  PROVIDER_REPORTED_TOTAL: "上一同 Provider 调用上报总 Token 达阈值",
  MESSAGE_COUNT: "消息数达阈值",
  UNKNOWN: "触发依据未知",
};

/** 显示SQL权威用量，缺失Provider数字不会显示为零费用。 */
export default function UsagePanel({
  runId,
  status,
  revision,
}: {
  runId: string;
  status: string;
  revision: number;
}) {
  const [usage, setUsage] = useState<RunUsage | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    getUsage(runId)
      .then((data) => {
        if (live) {
          setUsage(data);
          setError("");
        }
      })
      .catch((e) => {
        if (live) setError(String(e));
      });
    return () => {
      live = false;
    };
  }, [runId, status, revision]);
  return (
    <section aria-label="运行用量">
      <h4>运行用量</h4>
      {error && <p role="alert">{error}</p>}
      {usage?.recorded === false && (
        <p>此Run未开始或没有P06用量记录；Provider统计未知。</p>
      )}
      {usage && usage.recorded !== false && (
        <>
          <p>
            模型调用：{usage.model_calls}；工具调用：{usage.tool_calls}
            {usage.budget.mode === "observe_only"
              ? "（仅统计，不设调用次数或字节执行额度）"
              : "（历史Run统计；原预算仅供查阅）"}
          </p>
          <p>
            Provider已报告输入/输出（真实Token）：
            {usage.provider_input_tokens === null
              ? "未提供统计"
              : `${usage.provider_input_tokens} / ${usage.provider_output_tokens}`}
          </p>
          <p>未返回Provider统计的调用：{usage.usage_unknown_calls}</p>
          {usage.model_usage && Object.entries(usage.model_usage).map(([kind, data]) => (
            <p key={kind}>
              {kind === "summary" ? "摘要模型" : kind === "knowledge_assessment" ? "证据评估模型" : "其它模型（含子任务）"}：
              {data.calls} 次，已报告输入/输出 {data.provider_input_tokens ?? "未知"} /{" "}
              {data.provider_output_tokens ?? "未知"}，未知 {data.unknown_calls} 次，调用累计 {data.elapsed_ms} ms。
            </p>
          ))}
          {usage.retrieval_diagnostics && (
            <details>
              <summary>检索诊断</summary>
              <p>
                文档工具调用 {usage.retrieval_diagnostics.search_tool_calls} 次 · 已确认检索执行{" "}
                {usage.retrieval_diagnostics.recorded_retrievals} 次 · 回执复用{" "}
                {usage.retrieval_diagnostics.cache_hits} 次 · 未分类{" "}
                {usage.retrieval_diagnostics.unclassified_search_calls} 次
              </p>
              <p>
                最近新增片段 {usage.retrieval_diagnostics.new_chunks_last ?? "未知"} · 当前执行上下文累计{" "}
                {usage.retrieval_diagnostics.unique_chunks_in_context ?? "未知"} · 评估工具{" "}
                {usage.retrieval_diagnostics.assessment_tool_calls} 次
              </p>
              <p>
                历史查询 {usage.retrieval_diagnostics.history_tool_calls} 次 · 相同参数{" "}
                {usage.retrieval_diagnostics.history_repeated_calls} 次 · 最近检索观察{" "}
                {({ empty: "空结果", cache_hit: "回执复用", no_gain: "无新增" } as Record<string, string>)[usage.retrieval_diagnostics.last_observation] ?? "未知"} ·
                停止原因 {usage.retrieval_diagnostics.stop_reason === "unknown" ? "未知" : usage.retrieval_diagnostics.stop_reason}
              </p>
            </details>
          )}
          {Object.entries(usage.research_attempts ?? {}).map(([kind, states]) => (
            <p key={kind}>
              {kind === "SEARCH" ? "联网搜索" : "外部正文提取"}尝试：
              {Object.values(states).reduce((total, count) => total + count, 0)}{" "}
              （{Object.entries(states).map(([state, count]) => `${state} ${count}`).join("、")}）
            </p>
          ))}
          {!!usage.research_attempts?.EXTRACT && (
            <p>本地正文复用：{usage.research_cache_hits ?? "历史记录未知"} 次。</p>
          )}
          {usage.budget.mode === "observe_only" && (
            <>
              <p>摘要模型尝试：{usage.summary_calls}；原生自动摘要次数：{usage.compaction_count}</p>
              <p>
                自动摘要：{usage.summary_settings.enabled ? "已启用" : "已关闭"}；
                Token 阈值 {usage.summary_settings.trigger_tokens ?? "—"}；
                {usage.summary_settings.trigger_messages === 0
                  ? "消息数触发已关闭"
                  : `消息数触发 ${usage.summary_settings.trigger_messages ?? "未知"}`}，保留最近{" "}
                {usage.summary_settings.keep_messages ?? "—"} 条（工具配对由框架保护）。
                LangChain 比较近似上下文 Token 和上一同 Provider 调用上报的总 Token。
              </p>
              {usage.summary_settings.enabled && usage.summary_settings.summary_mode && (
                <p>
                  {usage.summary_settings.summary_mode === "separate_model" ? "独立摘要模型" : "复用主模型"}{" "}
                  {usage.summary_settings.summary_model ?? "未知"}，摘要输入裁剪目标{" "}
                  {usage.summary_settings.trim_tokens ?? "未知"} 近似 Token；
                  已确认输入窗口 {usage.summary_settings.confirmed_model_window ?? "未配置"}。
                </p>
              )}
              {usage.summary_diagnostic && (
                <p>
                  最近摘要消息数：{usage.summary_diagnostic.old_message_count} →{" "}
                  {usage.summary_diagnostic.new_message_count}；近似Token：{" "}
                  {usage.summary_diagnostic.estimated_before} → {usage.summary_diagnostic.estimated_after}；
                  耗时 {usage.summary_diagnostic.elapsed_ms} ms。
                  {usage.summary_diagnostic.matched_triggers?.map((key) => triggerLabels[key] ?? key).join("、")
                    ?? "触发依据未知"}。
                  {usage.summary_diagnostic.provider_reported_total != null
                    && `上一次上报总量 ${usage.summary_diagnostic.provider_reported_total} Token。`}
                </p>
              )}
              {usage.summary_elapsed_ms != null && (
                <p>成功摘要阶段累计 {usage.summary_elapsed_ms} ms；并行调用的累计值与墙钟耗时分别统计。</p>
              )}
              {!!usage.summary_diagnostics?.length && (
                <details>
                  <summary>摘要诊断记录{usage.summary_diagnostics_truncated ? "（最近 32 条）" : ""}</summary>
                  <ol>
                    {usage.summary_diagnostics.map((entry, index) => (
                      <li key={index}>
                        {entry.source ?? "未知来源"} ·{" "}
                        {entry.matched_triggers?.map((key) => triggerLabels[key] ?? key).join("、")} ·{" "}
                        近似 Token {entry.estimated_before} → {entry.estimated_after} · {entry.elapsed_ms} ms
                      </li>
                    ))}
                  </ol>
                </details>
              )}
            </>
          )}
          {usage.budget.mode !== "observe_only" && (
            <p>
              历史UTF-8字节近似诊断（非真实Token、非当前执行额度）：
              {usage.estimated_input_tokens}（{usage.estimate_unit}）
            </p>
          )}
          {usage.budget.mode !== "observe_only" && usage.estimated_input_tokens_v2 !== null && (
            <p>输入Token保守预估：{usage.estimated_input_tokens_v2}（{usage.estimated_token_unit} / {usage.estimator_version}；覆盖 {usage.estimated_v2_calls} 次调用，非Provider实际统计）</p>
          )}
          {usage.budget.mode !== "observe_only" && usage.context_breakdown && (
            <p>
              最近请求：System {usage.context_breakdown.system_bytes}；工具定义{" "}
              {usage.context_breakdown.tool_schema_bytes}；消息{" "}
              {usage.context_breakdown.message_bytes}；合计{" "}
              {usage.context_breakdown.total_bytes} / {usage.context_breakdown.hard_bytes} 字节近似。
              原因：{usage.context_breakdown.reason}
            </p>
          )}
          {usage.tool_history_compaction_count > 0 && (
            <p>已压缩本轮工具历史：{usage.tool_history_compaction_count} 次，完整来源仍保留。</p>
          )}
          <p>
            执行耗时：{(usage.elapsed_ms / 1000).toFixed(2)} /{" "}
            {usage.budget.max_seconds ?? "—"}秒；上下文压缩：
            {usage.compaction_count}；长结果引用：
            {usage.output_externalized_count}
          </p>
          {!!usage.approval_wait_ms && (
            <p>人工审批等待：{(usage.approval_wait_ms / 1000).toFixed(2)} 秒。</p>
          )}
        </>
      )}
    </section>
  );
}
