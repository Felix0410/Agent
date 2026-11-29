import { useEffect, useState } from "react";
import {
  getKnowledgeStatus,
  listDocuments,
  startDocumentIndex,
} from "../api/knowledge";
import type { DocumentRecord } from "../api/knowledge";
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
  const [enabled, setEnabled] = useState<boolean | null>(null);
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
        setEnabled(status.enabled);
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

  async function processFile(fileId: string) {
    setPending(true);
    setError("");
    try {
      await startDocumentIndex(threadId, fileId);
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
      {enabled === false && <p>文档处理未启用。</p>}
      {error && <output role="alert">{error}</output>}
      <ul>
        {files.filter((file) =>
          file.kind === "UPLOAD" && documentMimes.has(file.mime)
        ).map((file) => {
          const index = documents.find((record) => record.file_id === file.id)?.latest;
          return (
            <li key={file.id}>
              <strong>{file.display_name}</strong>
              <span>{index ? statusLabel[index.status] : "尚未处理"}</span>
              {index?.status === "PARSED" && <span>{index.chunk_count} 个片段</span>}
              {index?.error_code && <span>{index.error_code}</span>}
              <button disabled={!enabled || pending || processing} onClick={() => processFile(file.id)}>
                解析预览（未向量化）
              </button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
