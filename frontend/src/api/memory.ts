import { request } from "../api";

export type MemoryStatus = {
  enabled: boolean;
  experience_enabled: boolean;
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

export function memoryStatus() {
  return request<MemoryStatus>("/api/memory/status");
}

export function listMemories() {
  return request<MemoryEntry[]>("/api/memory/entries");
}

export function listMemoryJobs() {
  return request<MemoryJob[]>("/api/memory/jobs");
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
  references: { id: string; revision: number; source_type: string; current: boolean }[];
};

export function getRunMemory(runId: string) {
  return request<RunMemory>(`/api/runs/${encodeURIComponent(runId)}/memory`);
}

export function reindexMemory() {
  return request<{ ready: number; dirty: number }>("/api/memory/reindex", {});
}
