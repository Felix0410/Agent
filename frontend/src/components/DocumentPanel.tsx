import { useEffect, useState } from "react";
import {
  dropDocumentIndex,
  getKnowledgeStatus,
  listDocuments,
  startDocumentIndex,
} from "../api/knowledge";
import type { DocumentRecord, KnowledgeStatus } from "../api/knowledge";
import type { FileRecord } from "../api/files";

const documentMimes = new Set(["application/pdf", "text/markdown", "text/plain"]);
const statusLabel = {
  PARSING: "解析中",
  PARSED: "已解析，未向量化",
  EMBEDDING: "向量化中",
  READY: "可检索",
  FAILED: "处理失败",
};

export default function DocumentPanel({
  threadId,
  files,
}: {
  threadId: string;
  files: FileRecord[];
}) {
  const [documents, setDocuments] = useState<DocumentRecord[]>([]);
  const [status, setStatus] = useState<KnowledgeStatus | null>(null);
  const [pending, setPending] = useState(false);
  const [revision, setRevision] = useState(0);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function refresh() {
      try {
        // 轮询只跟随当前 Thread，卸载后忽略仍在途的响应。
        const [status, records] = await Promise.all([
          getKnowledgeStatus(),
          listDocuments(threadId),
        ]);
        if (!active) return;
        setStatus(status);
        setDocuments(records);
        if (records.some(({ latest }) =>
          latest.status === "PARSING" || latest.status === "EMBEDDING"
        )) {
          timer = setTimeout(refresh, 1000);
        }
      } catch (reason) {
        if (active) setError(String(reason));
        if (active) timer = setTimeout(refresh, 3000);
      }
    }
    void refresh();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [threadId, revision]);

  async function updateIndex(action: () => Promise<unknown>) {
    setPending(true);
    setError("");
    try {
      await action();
    } catch (reason) {
      setError(String(reason));
    } finally {
      setRevision((value) => value + 1);
      setPending(false);
    }
  }

  const processing = documents.some(({ latest }) =>
    latest.status === "PARSING" || latest.status === "EMBEDDING"
  );
  return (
    <section className="document-panel" aria-label="文档处理">
      <h3>文档处理</h3>
      {status && !status.enabled && <p>文档处理未启用。</p>}
      {status?.enabled && !status.configured && <p>Embedding 未配置。</p>}
      {status?.enabled && status.configured && !status.available && <p>索引服务不可用。</p>}
      {status?.available && (
        <p>建立或重建索引会将文档片段发送给已配置的 Embedding 服务（{status.model}）。</p>
      )}
      {documents.some((record) => record.active) && status?.available && (
        <p>需要限定问答范围时，在消息中提供要检索的文档 ID。</p>
      )}
      {error && <output role="alert">{error}</output>}
      <ul>
        {files.filter((file) =>
          file.kind === "UPLOAD" && documentMimes.has(file.mime)
        ).map((file) => {
          const record = documents.find((item) => item.file_id === file.id);
          const index = record?.latest;
          const label = index?.status === "READY" && !record?.active
            ? "索引已移除"
            : index ? statusLabel[index.status] : "尚未建索引";
          return (
            <li key={file.id}>
              <strong>{file.display_name}</strong>
              <span>{record?.requires_rebuild && index?.status === "READY" ? "需重建" : label}</span>
              {record?.active && (
                <span>
                  {record.active.chunk_count} 个已发布片段
                  {record.requires_rebuild ? "（需重建）" : index?.status === "FAILED" ? "（旧索引仍可用）" : ""}
                </span>
              )}
              {index?.status === "EMBEDDING" && <span>{index.chunk_count} 个待索引片段</span>}
              {index?.error_code && <span>{index.error_code}</span>}
              {record?.active && !record.requires_rebuild && status?.available && (
                <button
                  onClick={async () => {
                    try {
                      await navigator.clipboard.writeText(record.id);
                    } catch {
                      setError(`可手动复制文档 ID：${record.id}`);
                    }
                  }}
                >
                  复制文档 ID
                </button>
              )}
              <button
                disabled={!status?.available || pending || processing}
                onClick={() => updateIndex(() => startDocumentIndex(threadId, file.id))}
              >
                {record?.active ? "重新索引" : "建立索引"}
              </button>
              {record?.active && (
                <button
                  disabled={pending || processing}
                  onClick={() => updateIndex(() => dropDocumentIndex(threadId, record.id))}
                >
                  移除索引
                </button>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
