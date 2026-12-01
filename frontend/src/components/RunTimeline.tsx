import { useEffect, useState } from "react";
import { listArtifacts, type ArtifactRecord } from "../api/files";
import { isTerminal, type RunDto, type RunEvent } from "../api/runtime";
import PersonalEvidencePanel from "./PersonalEvidencePanel";
import KnowledgeEvidencePanel from "./KnowledgeEvidencePanel";
import ResearchPanel from "./ResearchPanel";
import RetrievalTracePanel from "./RetrievalTracePanel";
import RunMemoryPanel from "./RunMemoryPanel";
import TaskPanel from "./TaskPanel";
import TodoPanel from "./TodoPanel";
import UsagePanel from "./UsagePanel";

const labels: Record<string, string> = {
  run_start: "开始运行", run_resumed: "原运行恢复", run_end: "运行已结束",
  run_cancel_requested: "已请求取消", error: "运行异常",
  todo_updated: "计划更新", subtask_created: "子任务登记",
  subtask_started: "子任务开始", subtask_completed: "子任务完成",
  subtask_failed: "子任务结束", tool_start: "工具提议",
  tool_end: "工具回执", approval_required: "等待审批",
  approval_decided: "已保存审批决定", loop_warning: "检测到重复调用",
  loop_stopped: "已拦截重复调用", context_compacted: "原生摘要已更新",
  tool_output_externalized: "长回执已外部保存",
  research_report_created: "研究报告已登记",
};

/** 只给实际含引用或查证回执的答复挂证据视图。 */
export function hasKnowledgeAnswer(run: RunDto): boolean {
  return Boolean(
    run.answer && (run.answer.includes("[K:") || run.tool_calls.some((tool) => tool.name === "search_knowledge")),
  );
}

/** 历史来源只在存在实际调用或引用时加载。 */
export function hasHistoryAnswer(run: RunDto): boolean {
  return Boolean(run.answer && (run.answer.includes("[H:") || run.tool_calls.some((tool) => tool.name === "search_history")));
}

export function isTimelineEvent(event: RunEvent): boolean {
  return Object.hasOwn(labels, event.type);
}

function eventLabel(event: RunEvent): string {
  const { payload } = event;
  const name = typeof payload.name === "string" ? payload.name : "";
  if (event.type === "tool_end") {
    if (payload.execution_state === "REJECTED") return `${name} · 已拒绝，未执行`;
    return `${name} · ${payload.ok === true ? "已确认成功" : "已收到失败回执"}`;
  }
  if (event.type === "tool_start") return `${name} · 已提议`;
  return labels[event.type];
}

export default function RunTimeline({
  run, events, gap, revision,
}: {
  run: RunDto;
  events: RunEvent[];
  gap: boolean;
  revision: number;
}) {
  const [open, setOpen] = useState(false);
  const [artifacts, setArtifacts] = useState<ArtifactRecord[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!open) return;
    let current = true;
    // 产物来自已登记文件，工具输出的自然语言和模型声称写入都不是凭据。
    listArtifacts(run.thread_id).then((rows) => {
      if (!current) return;
      setArtifacts(rows.filter((row) => row.run_id === run.id));
      setError("");
    }).catch((reason) => {
      if (current) setError(String(reason));
    });
    return () => { current = false; };
  }, [open, run.id, run.thread_id, run.status, revision]);

  return (
    <div className="run-progress">
      {!isTerminal(run) && !open && !gap && events.length > 0 && (
        <ol className="live-progress" aria-label="近期运行进展">
          {events.slice(-3).map((event) => <li key={event.event_id}>{eventLabel(event)}</li>)}
        </ol>
      )}
      <details className="run-timeline" onToggle={(event) => setOpen(event.currentTarget.open)}>
        <summary>执行轨迹 · {run.tool_calls.length} 条已保存工具回执</summary>
        {open && (
          <>
            {gap && <p role="status">实时事件缺失，仅显示已保存状态。</p>}
            {!gap && events.length === 0 && <p>仅显示已保存状态。</p>}
            {!gap && events.length > 0 && (
              <ol aria-label="本次观察到的实时事件">
                {events.map((event) => (
                  <li key={event.event_id}>
                    <time dateTime={event.timestamp}>{new Date(event.timestamp).toLocaleTimeString()}</time>
                    {" · "}{eventLabel(event)}
                    {event.task_id && <small> · 子任务 {event.task_id}</small>}
                  </li>
                ))}
              </ol>
            )}
            <TodoPanel runId={run.id} status={run.status} revision={revision} />
            <TaskPanel runId={run.id} status={run.status} revision={revision} />
            {run.tool_calls.map((call, index) => (
              <details className="tool-trace" key={call.tool_call_id ?? index}>
                <summary>
                  {call.name} · {call.execution_state === "REJECTED"
                    ? "已拒绝，未执行" : call.ok ? "已确认成功" : "失败回执"}
                  {call.execution_state === "EDITED" && "（使用审核参数）"}
                </summary>
                <pre>{JSON.stringify(call.args, null, 2)}</pre>
                <pre>{call.result}</pre>
              </details>
            ))}
            <RetrievalTracePanel calls={run.tool_calls} />
            {hasKnowledgeAnswer(run) ? (
              <p><a href={`#document-sources-${run.id}`}>查看本轮文档来源</a></p>
            ) : (
              <KnowledgeEvidencePanel runId={run.id} answer={null} />
            )}
              {hasHistoryAnswer(run) && (
              <p><a href={`#history-sources-${run.id}`}>查看本轮历史来源</a></p>
            )}
          <ResearchPanel threadId={run.thread_id} runId={run.id} status={run.status} revision={revision} />
            <section aria-label="本次产物">
              <h4>本次产物</h4>
              {error && <p role="alert">{error}</p>}
              {!artifacts && !error && <p>正在读取已登记产物…</p>}
              {artifacts?.length === 0 && !error && <p>本次没有已登记产物。</p>}
              {artifacts?.map((artifact) => (
                <p key={artifact.artifact_id}>
                  <a href={`/api/artifacts/${encodeURIComponent(artifact.artifact_id)}?thread_id=${encodeURIComponent(run.thread_id)}`}>
                    下载 {artifact.display_name}
                  </a>
                </p>
              ))}
            </section>
            <PersonalEvidencePanel run={run} />
            <UsagePanel runId={run.id} status={run.status} revision={revision} />
            {isTerminal(run) && <RunMemoryPanel runId={run.id} />}
          </>
        )}
      </details>
    </div>
  );
}
