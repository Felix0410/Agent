import { request } from "../api";

export type RecordId = { id: string; revision: number; status: string };
export type Titled = RecordId & { title: string; description: string };
export type Page<T> = { items: T[]; next_offset: number | null; has_more: boolean };
export type Section<T> = { items: T[]; total: number; has_more: boolean; unavailable?: string };
export type Status = {
  enabled: boolean;
  timezone: string;
  local_date: string;
  discovery_allowed: boolean;
  discovery_enabled: boolean;
  discovery_consent: boolean;
  discovery_revision: number;
  model_available: boolean;
};
export type Tracking =
  | { type: "MILESTONES" }
  | { type: "WEEKLY_COUNT"; target_count: number; activity_label: string }
  | { type: "METRIC"; metric_name: string; unit: string; baseline: number; target: number; direction: "INCREASE" | "DECREASE" };
export type Progress = {
  as_of: string;
  type: Tracking["type"];
  ratio: number | null;
  display_ratio: number | null;
  has_records: boolean;
  actual_count?: number;
  target_count?: number;
  completed_count?: number;
  total_count?: number;
  completed_weight?: number;
  total_weight?: number;
  baseline?: number;
  target?: number;
  latest?: number | null;
  delta?: number | null;
  unit?: string;
  trend?: { id: string; occurred_at: string; metric_value: number }[];
  weeks?: { start_date: string; actual_count: number; has_records: boolean }[];
};
export type Goal = Titled & {
  category: "FITNESS" | "STUDY" | "PROJECT" | "OTHER";
  start_date: string;
  target_date: string | null;
  timezone: string;
  tracking: Tracking;
  progress?: Progress;
};
export type Work = Titled & {
  due_at: string | null;
  estimated_minutes: number | null;
  priority: "LOW" | "NORMAL" | "HIGH";
  goal_id: string | null;
  milestone_id: string | null;
  linked_event_id: string | null;
  linked_event_status: string | null;
  latest_execution_status: string | null;
  scheduled?: boolean;
};
export type Suggestion = Titled & {
  kind: "WORK_ITEM" | "SCHEDULE";
  source_quote: string;
  source_run_id: string;
  source_thread_id: string;
  proposed_due: string | null;
  proposed_start: string | null;
  proposed_end: string | null;
  proposed_timezone: string | null;
  goal_id: string | null;
  estimated_minutes: number | null;
};
export type Milestone = RecordId & { goal_id: string; title: string; target_date: string | null; weight: number };
export type GoalLog = RecordId & {
  kind: "ACTIVITY" | "METRIC" | "NOTE";
  occurred_at: string;
  local_date: string;
  activity_count: number | null;
  duration_minutes: number | null;
  metric_value: number | null;
  unit: string | null;
  notes: string;
  source_work_item_id: string | null;
};
export type TimeSlot = { start_at: string; end_at: string | null };
export type Schedule = Titled & TimeSlot & {
  timezone: string;
  flexibility: "FIXED" | "FLEXIBLE";
  link_revision: number;
  work_item_id: string | null;
  goal_id: string | null;
};
export type Automation = RecordId & { title: string; next_check_at: string | null; latest_execution_status: string | null };
export type Context = {
  as_of: string;
  timezone: string;
  range: Window;
  goals: Section<Goal>;
  work_items: Section<Work>;
  schedules: Section<Schedule>;
  automation: Section<Automation>;
  conflicts: Section<{ schedule_ids: string[] }>;
  suggestions: Section<Suggestion>;
  availability: Section<TimeSlot>;
};
export type Window = { from_date: string; to_date: string; available_start: string; available_end: string };
export type Block =
  | { type: "CREATE_BLOCK"; title: string; description: string; start_at: string; end_at: string; timezone: string; work_item_id: string | null; goal_id?: string | null }
  | { type: "MOVE_BLOCK"; schedule_id: string; expected_revision: number; new_start: string; new_end: string };
export type Diff = TimeSlot & { id: string; title: string; before: Schedule | null; timezone: string; flexibility: Schedule["flexibility"] };
export type Plan = RecordId & {
  scope_from: string;
  scope_to: string;
  timezone: string;
  reason: string;
  expires_at: string;
  window: Window;
  operations: { inputs: Block[]; diff: Diff[] };
};
export type Job = { run_id: string; status: string; attempts: number; error_code: string | null };

const base = "/api/planner";

export function readPlanner<T>(path: string, signal?: AbortSignal) {
  return request<T>(base + path, undefined, { signal });
}

export function writePlanner<T>(path: string, body: object, idempotency_key: string, method = "POST") {
  return request<T>(base + path, { ...body, idempotency_key }, { method });
}
