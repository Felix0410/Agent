import { request } from "../api";

export type DocumentRecord = {
  id: string;
  file_id: string;
  filename: string;
  active_version_id: string | null;
  active: IndexVersion | null;
  requires_rebuild: boolean;
  latest: IndexVersion;
};

type IndexVersion = {
    id: string;
    status: "PARSING" | "PARSED" | "EMBEDDING" | "READY" | "FAILED";
    chunk_count: number;
    error_code: string | null;
};

function documentsPath(threadId: string) {
  return `/api/threads/${encodeURIComponent(threadId)}/documents`;
}

export type KnowledgeStatus = {
  enabled: boolean;
  configured: boolean;
  available: boolean;
  model: string | null;
  error_code: string | null;
  rerank_model: string | null;
  rerank_available: boolean;
  lexical_status: string;
  retrieval_mode: string;
};

export function getKnowledgeStatus(): Promise<KnowledgeStatus> {
  return request("/api/knowledge/status");
}

export function listDocuments(threadId: string): Promise<DocumentRecord[]> {
  return request(documentsPath(threadId));
}

export function startDocumentIndex(threadId: string, fileId: string) {
  return request(`${documentsPath(threadId)}/${encodeURIComponent(fileId)}/index`, {});
}

export async function dropDocumentIndex(threadId: string, documentId: string) {
  const response = await fetch(
    `${documentsPath(threadId)}/${encodeURIComponent(documentId)}/index`,
    { method: "DELETE" },
  );
  if (!response.ok) {
    const data = await response.json();
    throw new Error(`${data.detail?.code ?? response.status}: ${data.detail?.message ?? "移除索引失败"}`);
  }
}

export type KnowledgeEvidence = {
  id: string;
  run_id: string;
  thread_id: string;
  filename: string;
  file_id: string;
  distance: number | null;
  lexical_rank?: number | null;
  lexical_score?: number | null;
  lexical_method?: string | null;
  dense_rank?: number | null;
  rrf_score?: number | null;
  rerank_score?: number | null;
  retrieval_mode?: string | null;
  cited: boolean;
  chunk: {
    id: string;
    document_id: string;
    version_id: string;
    source_text: string;
    section: string | null;
    page_numbers: number[] | null;
    source_ref: string;
    source_offsets: [number, number];
    line_range: [number, number] | null;
  };
};

export type KnowledgeReferences = {
  evidence: KnowledgeEvidence[];
  invalid_reference_count: number;
};

export function listKnowledgeEvidence(runId: string): Promise<KnowledgeReferences> {
  return request(`/api/runs/${encodeURIComponent(runId)}/knowledge/evidence`);
}

export function rebuildLexicalIndex() {
  return request<KnowledgeStatus>("/api/knowledge/lexical/reindex", {});
}
