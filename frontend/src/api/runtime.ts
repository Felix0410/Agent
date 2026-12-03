/** P02 会话、Run 与有限 SSE 订阅；不向浏览器提供任何模型凭据。 */
import { request } from "../api";

export type ThreadDto = {
  id: string;
  title: string;
  needs_recovery: boolean;
  created_at: string;
  updated_at: string;
};

export type RunDto = {
  id: string;
  thread_id: string;
  input_message: string;
  origin?: "USER" | "ALWAYS_ON";
  status: "CREATED" | "RUNNING" | "SUCCEEDED" | "FAILED" | "CANCELLED";
  answer: string | null;
  execution_phase?: "RUNNING" | "WAITING_APPROVAL" | "RESUME_QUEUED" | null;
  tool_calls: {
    name: string;
    args: Record<string, unknown>;
    result: string;
    ok: boolean;
    tool_call_id?: string;
    execution_state?: string;
  }[];
  partial_answer?: string | null;
  error_code: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  cancel_requested_at: string | null;
};

export function createThread(title?: string): Promise<ThreadDto> {
  return request("/api/threads", title === undefined ? {} : { title });
}

export function listThreads(signal?: AbortSignal): Promise<ThreadDto[]> {
  return request("/api/threads", undefined, { signal });
}

export function listRuns(threadId: string): Promise<RunDto[]> {
  return request(`/api/threads/${encodeURIComponent(threadId)}/runs?limit=50`);
}

export type RunAccepted = {
  run_id: string;
  thread_id: string;
  status: "CREATED";
};

export function startRun(
  threadId: string,
  message: string,
): Promise<RunAccepted> {
  return request(`/api/threads/${encodeURIComponent(threadId)}/runs`, {
    message,
  });
}

export function getRun(runId: string): Promise<RunDto> {
  return request(`/api/runs/${encodeURIComponent(runId)}`);
}

export function isTerminal(run: RunDto): boolean {
  return ["SUCCEEDED", "FAILED", "CANCELLED"].includes(run.status);
}

export type RunEvent = {
  event_id: string;
  run_id: string;
  thread_id: string;
  type: string;
  task_id?: string | null;
  timestamp: string;
  payload: Record<string, unknown>;
};

/** 有限原生重连；自定义事件必须显式注册，过期/缺口交给 GET Run 兜底。 */
export function subscribeRunEvents(
  runId: string,
  threadId: string,
  onEvent: (event: RunEvent) => void,
  onUnavailable: () => void,
): () => void {
  const source = new EventSource(
    `/api/runs/${encodeURIComponent(runId)}/events`,
  );
  let sequence = 0;
  let reconnects = 0;
  let closed = false;
  const stop = () => {
    closed = true;
    source.close();
  };
  const unavailable = () => {
    stop();
    onUnavailable();
  };
  const kinds = [
    "todo_updated",
    "subtask_created",
    "subtask_started",
    "subtask_completed",
    "subtask_failed",
    "budget_updated",
    "context_compacted",
    "tool_output_externalized",
    "research_search_completed",
    "research_evidence_updated",
    "research_report_created",
    "run_cancel_requested",
    "run_start",
    "assistant_delta",
    "tool_start",
    "tool_end",
    "assistant_final",
    "error",
    "loop_warning",
    "loop_stopped",
    "approval_required",
    "approval_decided",
    "run_resumed",
    "run_end",
    "stream_gap",
  ];
  // 1. 校验当前 Run/Thread 与递增 ID，避免重放或切换时把旧数据串入新会话。
  for (const kind of kinds) {
    source.addEventListener(kind, (raw) => {
      if (closed || !(raw instanceof MessageEvent)) return;
      try {
        const event = JSON.parse(raw.data) as RunEvent;
        if (
          event.run_id !== runId ||
          event.thread_id !== threadId ||
          event.type !== kind ||
          (kind !== "stream_gap" && raw.lastEventId !== event.event_id) ||
          !event.payload ||
          typeof event.payload !== "object"
        ) {
          unavailable();
          return;
        }
        if (kind === "stream_gap") {
          stop();
          onEvent(event);
          return;
        }
        const prefix = `${runId}:`;
        const suffix = event.event_id?.startsWith(prefix)
          ? event.event_id.slice(prefix.length)
          : "";
        if (
          !/^[1-9][0-9]*$/.test(suffix) ||
          !Number.isSafeInteger(Number(suffix))
        ) {
          unavailable();
          return;
        }
        const next = Number(suffix);
        if (next <= sequence) return;
        if (next !== sequence + 1) {
          unavailable();
          return;
        }
        sequence = next;
        if (kind === "run_end") stop();
        onEvent(event);
      } catch {
        unavailable();
      }
    });
  }
  // 2. 断线只表示流暂不可用，不是模型失败；超过三次则关闭并有限轮询。
  source.onerror = (event) => {
    // 服务端 error 是带数据的业务事件，不能误算成网络重连失败。
    if (event instanceof MessageEvent) return;
    if (!closed && (source.readyState === EventSource.CLOSED || ++reconnects >= 3)) unavailable();
  };
  return stop;
}

export type TodoItem = {
  todo_id: string;
  title: string;
  status: "pending" | "in_progress" | "completed";
  position: number;
};
export function getTodos(runId: string): Promise<TodoItem[]> {
  return request(`/api/runs/${encodeURIComponent(runId)}/todos`);
}

export type TaskRecord = {
  id: string;
  run_id: string;
  thread_id: string;
  agent_type: string;
  description: string;
  todo_id: string | null;
  status:
    "PENDING" | "RUNNING" | "COMPLETED" | "FAILED" | "TIMED_OUT" | "CANCELLED";
  result_summary: string | null;
  error_code: string | null;
  source_file_ids: string[];
  truncated: boolean;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
};
export function getSubtasks(runId: string): Promise<TaskRecord[]> {
  return request(`/api/runs/${encodeURIComponent(runId)}/subtasks`);
}

export type ModelUsageGroup = {
  calls: number;
  provider_input_tokens: number | null;
  provider_output_tokens: number | null;
  unknown_calls: number;
  elapsed_ms: number;
};

type SummaryDiagnostic = {
  old_message_count: number;
  new_message_count: number;
  estimated_before: number;
  estimated_after: number;
  elapsed_ms: number;
  estimate_unit: string;
  matched_triggers?: string[];
  provider_reported_total?: number | null;
  source?: string;
};

export type RunUsage = {
  recorded?: boolean;
  run_id: string;
  model_calls: number;
  tool_calls: number;
  provider_input_tokens: number | null;
  provider_output_tokens: number | null;
  usage_unknown_calls: number;
  estimated_input_tokens: number;
  estimated_input_tokens_v2: number | null;
  estimated_v2_calls: number;
  estimator_version: string | null;
  estimated_token_unit: string;
  summary_calls: number;
  model_usage?: Record<string, ModelUsageGroup> | null;
  research_attempts?: Record<string, Record<string, number>>;
  research_cache_hits?: number | null;
  retrieval_diagnostics?: {
    search_tool_calls: number;
    recorded_retrievals: number;
    cache_hits: number;
    unclassified_search_calls: number;
    assessment_tool_calls: number;
    history_tool_calls: number;
    history_repeated_calls: number;
    new_chunks_last: number | null;
    unique_chunks_in_context: number | null;
    last_observation: string;
    stop_reason: string;
  } | null;
  summary_settings: {
    enabled?: boolean;
    trigger_tokens?: number;
    trigger_messages?: number;
    keep_messages?: number;
    trim_tokens?: number;
    estimate_unit?: string;
    confirmed_model_window?: number | null;
    summary_model?: string | null;
    summary_mode?: "main_model" | "separate_model";
  };
  summary_diagnostic: SummaryDiagnostic | null;
  summary_diagnostics?: SummaryDiagnostic[] | null;
  summary_elapsed_ms?: number | null;
  summary_diagnostics_truncated?: boolean | null;
  estimate_unit: string;
  context_breakdown: {
    system_bytes: number;
    tool_schema_bytes: number;
    message_bytes: number;
    total_bytes: number;
    soft_bytes: number;
    hard_bytes: number;
    reason: string;
  } | null;
  elapsed_ms: number;
  approval_wait_ms?: number;
  compaction_count: number;
  tool_history_compaction_count: number;
  output_externalized_count: number;
  budget: Record<string, unknown> & {
    max_model_calls?: number;
    max_tool_calls?: number;
    max_input_tokens_estimate?: number;
    max_seconds?: number;
  };
};
export const getUsage = (runId: string): Promise<RunUsage> =>
  request(`/api/runs/${encodeURIComponent(runId)}/usage`);

export async function cancelRun(runId: string): Promise<{
  run_id: string;
  status: RunDto["status"];
  cancel_requested_at: string | null;
}> {
  const response = await fetch(
    `/api/runs/${encodeURIComponent(runId)}/cancel`,
    { method: "POST" },
  );
  const data = await response.json();
  if (!response.ok)
    throw new Error(data.detail?.message ?? "Cancel request failed");
  return data;
}

export type ApprovalDecision =
  | { type: "approve" }
  | { type: "reject"; reason?: string }
  | { type: "edit"; args: { filename: string; content: string } };

export type ApprovalDto = {
  id: string;
  revision: number;
  state: "PENDING" | "DECIDED" | "RESUMING" | "RESOLVED" | "CANCELLED" | "STALE";
  actions: {
    tool_call_id: string;
    name: string;
    args: Record<string, unknown>;
    allowed_decisions: ApprovalDecision["type"][];
  }[];
  decision?: {
    type: ApprovalDecision["type"];
    message?: string;
    edited_action?: { args: { filename: string; content: string } };
  }[] | null;
};

export function getApproval(runId: string): Promise<ApprovalDto | null> {
  return request(`/api/runs/${encodeURIComponent(runId)}/approval`);
}

export function decideApproval(
  runId: string,
  approvalId: string,
  revision: number,
  decisions: ApprovalDecision[],
): Promise<{ queued: boolean }> {
  return request(`/api/runs/${encodeURIComponent(runId)}/approval/${encodeURIComponent(approvalId)}/decide`, {
    expected_revision: revision,
    decisions,
  });
}
