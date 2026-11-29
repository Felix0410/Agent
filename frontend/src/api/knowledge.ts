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
