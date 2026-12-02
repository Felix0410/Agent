import { request } from "../api";

export type MemoryStatus = {
  enabled: boolean;
  experience_enabled: boolean;
  lessons_enabled: boolean;
  recall: string;
  chat_model: string | null;
};
export type MemoryEntry = {
  id: string;
  kind: string;
  subject: string;
  attribute: string;
  scope_key: string;
  content: string | null;
  revision: number;
  pinned: boolean;
  updated_at: string;
  sources: { thread_id: string | null; run_id: string | null; quote: string | null; revision: number }[];
};
export type MemoryJob = { id: string; run_id: string; kind: string; status: string; error_code: string | null };

export function memoryStatus(signal?: AbortSignal) {
  return request<MemoryStatus>("/api/memory/status", undefined, { signal });
}

export function listMemories(signal?: AbortSignal) {
  return request<MemoryEntry[]>("/api/memory/entries", undefined, { signal });
}

export function listMemoryJobs(signal?: AbortSignal) {
  return request<MemoryJob[]>("/api/memory/jobs", undefined, { signal });
}

export function retryMemoryJob(id: string) {
  return request(`/api/memory/jobs/${encodeURIComponent(id)}/retry`, {});
}

async function mutate(id: string, method: "PATCH" | "DELETE", data?: object) {
  const response = await fetch(`/api/memory/entries/${encodeURIComponent(id)}`, {
    method,
    ...(data && { headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) }),
  });
  if (!response.ok) {
    const result = await response.json();
    throw new Error(result.detail?.message ?? JSON.stringify(result.detail));
  }
}

export function patchMemory(entry: MemoryEntry, patch: { content?: string; pinned?: boolean }) {
  return mutate(entry.id, "PATCH", { ...patch, expected_revision: entry.revision });
}

export function forgetMemory(id: string) {
  return mutate(id, "DELETE");
}

export type RunMemory = {
  status: string;
  declaration_enabled: boolean;
  declaration: {
    status: "PENDING" | "RUNNING" | "DONE" | "SKIPPED" | "FAILED";
    error_code: string | null;
  } | null;
  references: {
    id: string;
    revision: number;
    source_type: string;
    current: boolean;
    channel?: "pinned" | "typed_preference" | "semantic" | "fallback";
    sources?: { thread_id: string | null; run_id: string | null; thread_title: string | null }[];
  }[];
};

export function getRunMemory(runId: string, signal?: AbortSignal) {
  return request<RunMemory>(`/api/runs/${encodeURIComponent(runId)}/memory`, undefined, { signal });
}

export function reindexMemory() {
  return request<{ ready: number; dirty: number }>("/api/memory/reindex", {});
}

export type RunFeedback = { revision: number; rating: "POSITIVE" | "NEGATIVE"; confirmed: number; comment: string | null };
export type Draft = {
  title: string; when_to_use: string; steps: string[]; required_tools: string[];
  verification: string; avoid: string;
};
export type SkillCandidate = {
  id: string; name: string; state: string; run_id: string; feedback_revision: number;
  comment: string | null; target_version: string | null; draft: Draft | null;
};
export type LearnedSkill = {
  name: string; active_version_id: string | null; status: string;
  versions: { id: string; run_id: string; status: string; uses: number; confirmed_uses: number }[];
};

export function getFeedback(runId: string) {
  return request<RunFeedback | null>(`/api/runs/${encodeURIComponent(runId)}/feedback`);
}

export function sendFeedback(runId: string, data: { rating: RunFeedback["rating"]; comment: string | null; confirmed: boolean }) {
  return request<RunFeedback>(`/api/runs/${encodeURIComponent(runId)}/feedback`, data);
}

export function listExperiences(signal?: AbortSignal) {
  return request<MemoryEntry[]>("/api/memory/experiences", undefined, { signal });
}

export function listSkillCandidates(signal?: AbortSignal) {
  return request<SkillCandidate[]>("/api/memory/skill-candidates", undefined, { signal });
}

export function listLearnedSkills(signal?: AbortSignal) {
  return request<LearnedSkill[]>("/api/memory/learned-skills", undefined, { signal });
}

async function learningAction(path: string, method = "POST", payload: object = {}) {
  const response = await fetch(path, {
    method,
    ...(method !== "DELETE" && { headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) }),
  });
  if (!response.ok) {
    const result = await response.json();
    throw new Error(result.detail?.message ?? JSON.stringify(result.detail));
  }
}

export function decideCandidate(id: string, action: "approve" | "reject") {
  return learningAction(`/api/memory/skill-candidates/${encodeURIComponent(id)}/${action}`);
}

export function manageSkill(skill: LearnedSkill, action: "disable" | "delete" | "rollback", versionId?: string) {
  const path = `/api/memory/learned-skills/${encodeURIComponent(skill.name)}`;
  if (action === "delete") return learningAction(path, "DELETE");
  return learningAction(`${path}/${action}`, "POST", {
    version_id: versionId, expected_version_id: skill.active_version_id,
  });
}

export type FailureLesson = {
  id: string;
  run_id: string;
  feedback_revision: number;
  state: "PENDING_REVIEW" | "APPROVED" | "REJECTED" | "STALE";
  memory_id: string | null;
  draft: {
    task_type: string;
    scope: string;
    observed_problem: string;
    observed_evidence_refs: string[];
    suggested_avoidance: string;
    verification: string;
    uncertainty: string;
    source_quote: string;
  } | null;
};

export function listFailureLessons(signal?: AbortSignal) {
  return request<FailureLesson[]>("/api/memory/failure-lessons", undefined, { signal });
}

export function decideLesson(id: string, action: "approve" | "reject") {
  return learningAction(`/api/memory/failure-lessons/${encodeURIComponent(id)}/${action}`);
}

export function deleteLessonDraft(id: string) {
  return learningAction(`/api/memory/failure-lessons/${encodeURIComponent(id)}`, "DELETE");
}

export function withdrawFeedback(runId: string) {
  return learningAction(`/api/runs/${encodeURIComponent(runId)}/feedback`, "DELETE");
}
