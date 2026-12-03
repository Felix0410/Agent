import { HttpError, request } from "../api";

export type PersonalStatus = {
  enabled: boolean;
  history_enabled: boolean;
  available: boolean;
  timezone: string;
  now: string;
  local_date: string;
  tomorrow_date: string;
};
export type ScheduleDraft = {
  title: string;
  description: string;
  start_at: string;
  end_at: string | null;
  timezone: string;
};
export type ScheduleEvent = ScheduleDraft & {
  id: string;
  revision: number;
  status: "ACTIVE" | "CANCELLED";
};
export type SchedulePage = PersonalStatus & {
  events: ScheduleEvent[];
  has_more: boolean;
  next_offset: number | null;
};
type ScheduleReceipt = {
  event: ScheduleEvent;
  conflicts: Pick<ScheduleEvent, "id" | "title" | "start_at" | "end_at">[];
};

export const personalStatus = (signal?: AbortSignal) => request<PersonalStatus>("/api/personal/status", undefined, { signal });

export function listSchedules(from: string, to: string, offset: number) {
  const params = new URLSearchParams({ from_date: from, to_date: to, offset: String(offset) });
  return request<SchedulePage>(`/api/personal/schedules?${params}`);
}

export async function personalPatch<T>(path: string, body: object): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    throw new HttpError(0, "NETWORK_ERROR", "暂时无法连接服务");
  }
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    throw new HttpError(response.status, data?.detail?.code ?? "PERSONAL_REQUEST_FAILED", data?.detail?.message ?? "个人管理操作失败");
  }
  return data as T;
}

export function writeSchedule(draft: ScheduleDraft, key: string, event?: ScheduleEvent) {
  const data = { ...draft, idempotency_key: key };
  return event
    ? personalPatch<ScheduleReceipt>(`/api/personal/schedules/${encodeURIComponent(event.id)}`, { ...data, expected_revision: event.revision })
    : request<ScheduleReceipt>("/api/personal/schedules", data);
}

export function cancelSchedule(event: ScheduleEvent, key: string) {
  return request<ScheduleReceipt>(`/api/personal/schedules/${encodeURIComponent(event.id)}/cancel`, {
    expected_revision: event.revision,
    idempotency_key: key,
  });
}

export type HistoryPermission = {
  enabled: boolean;
  revision: number;
  index_state: "ready" | "degraded" | "disabled";
};
export type HistoryReference = {
  id: string;
  source_run_id: string;
  source_thread_id: string;
  source_title: string;
  quote: string;
  role: "user";
  source_time: string;
  start_offset: number;
  end_offset: number;
  permission_revision: number;
  truncated: boolean;
  cited: boolean;
};
export type HistoryReferences = {
  evidence: HistoryReference[];
  lookups?: ("hit" | "partial" | "no_match" | "incomplete" | "error")[];
  invalid_reference_count: number;
  citation_gap_candidate?: boolean;
};

const historyPath = (threadId: string) => `/api/personal/history/threads/${encodeURIComponent(threadId)}`;
export const historyPermission = (threadId: string, signal?: AbortSignal) =>
  request<HistoryPermission>(historyPath(threadId), undefined, { signal });
export const setHistoryPermission = (threadId: string, previous: HistoryPermission, enabled: boolean) =>
  personalPatch<HistoryPermission>(historyPath(threadId), { enabled, expected_revision: previous.revision });
export const rebuildHistory = (threadId: string, previous: HistoryPermission) =>
  request<HistoryPermission>(historyPath(threadId) + "/rebuild", { expected_revision: previous.revision });
export const historyEvidence = (runId: string) =>
  request<HistoryReferences>(`/api/runs/${encodeURIComponent(runId)}/history-evidence`);
