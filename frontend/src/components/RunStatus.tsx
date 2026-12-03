import { useState } from "react";
import ApprovalPanel from "./ApprovalPanel";
import KnowledgeEvidencePanel from "./KnowledgeEvidencePanel";
import RunMemoryPanel from "./RunMemoryPanel";
import RunFeedbackPanel from "./RunFeedbackPanel";
import RunTimeline, { hasHistoryAnswer, hasKnowledgeAnswer } from "./RunTimeline";
import { isTerminal, type RunDto, type RunEvent } from "../api/runtime";

const names = {
  CREATED: "等待执行", RUNNING: "执行中", SUCCEEDED: "已完成",
  FAILED: "执行失败", CANCELLED: "已取消",
};
const errors: Record<string, string> = {
  OUTCOME_UNKNOWN: "有操作已启动但未确认结果。请核对已登记产物或外部系统，再决定是否另发写入请求。",
  CONTEXT_BUDGET_EXCEEDED: "此历史运行超出旧版上下文限制。当前版本使用原生摘要。",
  SUMMARY_FAILED: "自动摘要失败。会话记录仍保留，请检查模型可用性。",
  MODEL_CONTEXT_WINDOW_EXCEEDED: "模型报告上下文窗口不足，请缩小单次输入。",
  AGENT_RECURSION_LIMIT: "已达到图执行保护上限，可查看已保存的回执。",
  APPROVAL_CHECKPOINT_MISMATCH: "原审批检查点无法核验，可保留历史并新建会话。",
  APPROVAL_MEMORY_CHANGED: "等待审批期间召回的记忆已变更，请取消并在新会话继续。",
  MODEL_UPSTREAM_ERROR: "模型服务报错，请检查配置或服务状态。",
  MODEL_TIMEOUT: "模型执行超时，请先查看已保存的回执。",
  RUN_INTERRUPTED: "服务中断了正在执行的运行，请查看已保存的状态。",
};

export default function RunStatus({
  run, events = [], gap = false, preview, revision = 0, cancelPending, onCancel,
}: {
  run: RunDto;
  events?: RunEvent[];
  gap?: boolean;
  preview?: string;
  revision?: number;
  cancelPending?: boolean;
  onCancel?: () => Promise<void>;
}) {
  const [copied, setCopied] = useState("");
  const phase = run.execution_phase;
  const terminal = isTerminal(run);
  const status = !terminal && run.cancel_requested_at ? "正在取消"
    : phase === "WAITING_APPROVAL" ? "等待人工审批"
    : phase === "RESUME_QUEUED" ? "等待恢复执行" : names[run.status];

  async function copy(answer: string) {
    try {
      await navigator.clipboard.writeText(answer);
      setCopied("已复制");
    } catch {
      setCopied("无法访问剪贴板，可以选中文本复制。");
    }
  }

  return (
    <article className="run" id={`run-${run.id}`}>
      <div className="user-message">
        {run.origin === "ALWAYS_ON" && <small>自动任务</small>}
        <p>{run.input_message}</p>
      </div>
      <div className="assistant-message">
        <div className="run-state">
          <p role="status" className="run-status-label" data-state={phase ?? run.status}>{status}</p>
          <button type="button" onClick={() => void copy(run.id)}>复制 Run ID</button>
          {onCancel && !terminal && (
            <button disabled={cancelPending || !!run.cancel_requested_at} onClick={() => void onCancel()}>
              {cancelPending || run.cancel_requested_at ? "正在取消…" : "取消运行"}
            </button>
          )}
        </div>
        {!terminal && (phase === "WAITING_APPROVAL" || phase === "RESUME_QUEUED") && (
          <ApprovalPanel key={phase} runId={run.id} phase={phase} />
        )}
        {run.answer && (
          <section aria-label="最终答复">
            {hasKnowledgeAnswer(run) || hasHistoryAnswer(run)
              ? <KnowledgeEvidencePanel runId={run.id} answer={run.answer} showDocuments={hasKnowledgeAnswer(run)} showHistory={hasHistoryAnswer(run)} />
              : <output className="run-answer">{run.answer}</output>}
            <RunMemoryPanel runId={run.id} finishedAt={run.finished_at} />
            {!hasHistoryAnswer(run) && <small>本轮无历史检索回执。</small>}
            <button className="quiet-button copy-answer" onClick={() => void copy(run.answer!)}>复制答复</button>
            {copied && <small role="status">{copied}</small>}
          </section>
        )}
        {!terminal && preview && !gap && (
          <section aria-label="生成中的答复">
            <p className="streaming-label">正在生成</p>
            <output className="run-answer">{preview}</output>
          </section>
        )}
        {run.error_code && (
          <p role="alert">
            {run.partial_answer ?? errors[run.error_code] ?? "运行未完成，请查看已保存的状态和回执。"}
            {" "}<code>{run.error_code}</code>
          </p>
        )}
        <RunTimeline run={run} gap={gap} events={events} revision={revision} />
        {terminal && <RunFeedbackPanel runId={run.id} succeeded={run.status === "SUCCEEDED"} />}
      </div>
    </article>
  );
}
