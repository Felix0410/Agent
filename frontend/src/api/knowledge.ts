import { request } from "../api";

export type DocumentRecord = {
  id: string;
  file_id: string;
  filename: string;
  active_version_id: string | null;
  latest: {
    id: string;
    status: "PARSING" | "PARSED" | "EMBEDDING" | "READY" | "FAILED";
    chunk_count: number;
    error_code: string | null;
  };
};

function documentsPath(threadId: string) {
  return `/api/threads/${encodeURIComponent(threadId)}/documents`;
}

export function getKnowledgeStatus(): Promise<{ enabled: boolean }> {
  return request("/api/knowledge/status");
}

export function listDocuments(threadId: string): Promise<DocumentRecord[]> {
  return request(documentsPath(threadId));
}

export function startDocumentIndex(threadId: string, fileId: string) {
  return request(`${documentsPath(threadId)}/${encodeURIComponent(fileId)}/index`, {});
}
