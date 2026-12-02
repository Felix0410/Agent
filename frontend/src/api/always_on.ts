import { request } from "../api";

export type Trigger =
  | { type: "ONCE"; at: string }
  | { type: "RECURRING"; cadence: "DAILY" | "WEEKLY"; local_time: string; timezone: string; weekday?: number | null }
  | { type: "JOB_STATUS"; job_id: string; poll_seconds: number; expires_at: string | null }
  | {
      type: "RUN_DEPENDENCY";
      predecessor_run_id?: string | null;
      predecessor_execution_id?: string | null;
      poll_seconds: number;
      expires_at: string | null;
    }
  | { type: "SCHEDULE_REMINDER"; schedule_id: string; offset_minutes: number };

export type Action =
  | { type: "NOTIFY"; text: string }
  | { type: "AGENT_RUN"; target_thread_id: string; instruction: string };

export type EventFields = { title: string; description: string; trigger: Trigger; action: Action };
export type EventStatus = "ACTIVE" | "PAUSED" | "CANCELLED" | "COMPLETED" | "FAILED" | "EXPIRED";
export type Execution = {
  id: string;
  task_revision: number;
  scheduled_at: string;
  triggered_at: string;
  status: "READY" | "RUNNING" | "WAITING_APPROVAL" | "SUCCEEDED" | "FAILED" | "CANCELLED" | "SKIPPED";
  run_id: string | null;
  last_error_code: string | null;
  dispatch_attempts: number;
  next_attempt_at: string | null;
  action_snapshot: Action;
};
export type TaskEvent = EventFields & {
  id: string;
  status: EventStatus;
  revision: number;
  next_check_at: string | null;
  last_checked_at: string | null;
  last_error_code: string | null;
  expires_at: string | null;
  target_thread_id: string | null;
  execution: Execution | null;
};
export type ScheduleProjection = { id: string; title: string; start_at: string; timezone: string; revision: number };
export type State = {
  enabled: boolean;
  scheduler_running: boolean;
  last_tick: string | null;
  counts: Partial<Record<EventStatus, number>>;
  job_status_available: boolean;
  model_configured: boolean;
  unread_count: number;
  latest_execution_at: string | null;
  timezone: string;
};
export type Notice = {
  id: string;
  kind: "TRIGGERED" | "REMINDER" | "APPROVAL_REQUIRED" | "COMPLETED" | "FAILED" | "EXPIRED";
  title: string;
  body: string;
  created_at: string;
  read_at: string | null;
  run_id: string | null;
  thread_id: string | null;
};
export type Check = { id: number; checked_at: string; reason_code: string; outcome: string };
const base = "/api/always-on";
const eventPath = (id: string) => `${base}/events/${encodeURIComponent(id)}`;

export const getStatus = (signal: AbortSignal) => request<State>(`${base}/status`, undefined, { signal });
export const getEvents = (offset: number, signal: AbortSignal) => request<{
  events: TaskEvent[]; schedules: ScheduleProjection[]; next_offset: number | null;
}>(`${base}/events?offset=${offset}`, undefined, { signal });
export const getChecks = (id: string, offset: number, signal: AbortSignal) =>
  request<Check[]>(`${eventPath(id)}/checks?offset=${offset}`, undefined, { signal });
export const getExecutions = (id: string, offset: number, signal: AbortSignal) =>
  request<Execution[]>(`${eventPath(id)}/executions?offset=${offset}`, undefined, { signal });
export const saveEvent = (fields: EventFields, key: string, event?: TaskEvent) => event
  ? request<TaskEvent>(eventPath(event.id), { ...fields, expected_revision: event.revision, idempotency_key: key }, { method: "PATCH" })
  : request<TaskEvent>(`${base}/events`, { ...fields, idempotency_key: key });
export const changeEvent = (event: TaskEvent, operation: "pause" | "resume" | "cancel", key: string) =>
  request<TaskEvent>(`${eventPath(event.id)}/${operation}`, { expected_revision: event.revision, idempotency_key: key });
export const getNotices = (offset: number, unread: boolean, signal: AbortSignal) => request<{
  notifications: Notice[]; unread_count: number; next_offset: number | null;
}>(`${base}/notifications?offset=${offset}&unread=${unread}`, undefined, { signal });
export const markRead = (id?: string) =>
  request<{ read: boolean }>(id ? `${base}/notifications/${encodeURIComponent(id)}/read` : `${base}/notifications/read-all`, {});
