import { useEffect, useState } from "react";
import {
  dropDocumentIndex,
  getKnowledgeStatus,
  listDocuments,
  rebuildLexicalIndex,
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

function latestLabel(record: DocumentRecord | undefined, available: boolean) {
  if (!record) return "尚未建索引";
  if (record.latest.status !== "READY") return statusLabel[record.latest.status];
  if (!record.active) return "索引已移除";
  if (!available) return "已发布，当前不可检索";
  return record.requires_rebuild ? "需重建" : statusLabel.READY;
}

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
  const [notice, setNotice] = useState("");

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
        if (status.lexical_status === "rebuilding" || records.some(({ latest }) =>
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
    setNotice("");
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
      {status?.enabled && (
        <>
          <p>检索策略 {status.retrieval_mode} · 关键词索引 {status.lexical_status}</p>
          <button
            disabled={pending || processing || ["unavailable", "rebuilding"].includes(status.lexical_status)}
            onClick={() => updateIndex(rebuildLexicalIndex)}
          >
            重建关键词索引
          </button>
        </>
      )}
      {status?.enabled && status.rerank_model && (
        <p>
          {status.rerank_available
            ? `本地重排已配置（${status.rerank_model}），查询和候选片段发送至同一个本地服务。`
            : `本地重排配置不可用（${status.rerank_model}）。`}
        </p>
      )}
      {documents.some((record) => record.active) && status?.available && (
        <p>需要限定问答范围时，在消息中提供要检索的文档 ID。</p>
      )}
      {error && <output role="alert">{error}</output>}
      {notice && <output role="status">{notice}</output>}
      <ul>
        {files.filter((file) =>
          file.kind === "UPLOAD" && documentMimes.has(file.mime)
        ).map((file) => {
          const record = documents.find((item) => item.file_id === file.id);
          const index = record?.latest;
          return (
            <li key={file.id}>
              <strong>{file.display_name}</strong>
              <span>{latestLabel(record, status?.available ?? false)}</span>
              {record?.active && (
                <span>
                  {record.active.chunk_count} 个已发布片段
                  {record.requires_rebuild && "（需重建）"}
                  {status?.available && !record.requires_rebuild && index?.status === "FAILED" && "（旧索引仍可用）"}
                </span>
              )}
              {index?.status === "EMBEDDING" && <span>{index.chunk_count} 个待索引片段</span>}
              {index?.error_code && <span>{index.error_code}</span>}
              {record?.active && !record.requires_rebuild && status?.available && (
                <button
                  onClick={async () => {
                    try {
                      await navigator.clipboard.writeText(record.id);
                      setNotice(`已复制 ${file.display_name} 的文档 ID。`);
                    } catch {
                      setNotice(`可手动复制文档 ID：${record.id}`);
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
