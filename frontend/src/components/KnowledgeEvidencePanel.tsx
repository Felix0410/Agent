import { useEffect, useState } from "react";
import { listKnowledgeEvidence } from "../api/knowledge";
import type { KnowledgeReferences } from "../api/knowledge";

export default function KnowledgeEvidencePanel({
  runId,
  answer,
}: {
  runId: string;
  answer: string | null;
}) {
  const [references, setReferences] = useState<KnowledgeReferences | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    listKnowledgeEvidence(runId)
      .then((result) => {
        if (active) setReferences(result);
      })
      .catch((reason) => {
        if (active) setError(String(reason));
      });
    return () => {
      active = false;
    };
  }, [runId]);

  // 持久化回答中的标记需经同 Run 的证据 API 核验后才能跳转。
  const evidence = references?.evidence ?? [];
  const cited = new Set(evidence.filter((item) => item.cited).map((item) => item.id));
  const invalidCount = references?.invalid_reference_count ?? 0;
  function target(id: string) {
    return `source-${runId}-${id}`;
  }

  return (
    <>
      {answer && (
        <output className="document-answer">
          {answer.split(/(\[K:[^\]\r\n]*\])/g).map((part, index) => {
            const id = part.startsWith("[K:") ? part.slice(3, -1) : "";
            if (!cited.has(id)) return part;
            return (
              <a
                className="citation-link"
                key={index}
                href={`#${target(id)}`}
                onClick={() => {
                  const source = document.getElementById(target(id));
                  if (source instanceof HTMLDetailsElement) source.open = true;
                }}
              >
                {part}
              </a>
            );
          })}
        </output>
      )}
      {error && <p role="alert">文档来源加载失败：{error}</p>}
      {invalidCount > 0 && <p role="alert">{invalidCount} 个引用没有本轮登记来源。</p>}
      {(answer || evidence.length > 0) && (
        <section id={`document-sources-${runId}`} className="document-sources" aria-label="文档来源">
          <h3>文档来源</h3>
          <p>
            {answer && cited.size === 0 ? "回答没有有效文档引用。" : ""}
            {evidence.length > 0 ? "可展开原文片段核对回答。" : "当前没有可定位的文档片段。"}
          </p>
          {evidence.map((item) => {
            const chunk = item.chunk;
            return (
              <details id={target(item.id)} key={item.id}>
                <summary>
                  {item.filename}
                  {item.base_name && ` · 库 ${item.base_name}`}
                  {chunk.page_numbers?.length ? ` · 第 ${chunk.page_numbers.join("、")} 页` : ""}
                  {chunk.line_range && ` · 第 ${chunk.line_range.join("–")} 行`}
                  {chunk.section && ` · ${chunk.section}`}
                  {item.cited ? " · 已引用" : ""}
                </summary>
                <p className="thread-id">[K:{item.id}] · 文件 ID {item.file_id}</p>
                <p>
                  {item.retrieval_mode && `策略 ${item.retrieval_mode} · `}
                  {item.distance != null && `余弦距离 ${item.distance.toFixed(4)} · `}
                  {item.lexical_rank != null && `词法第 ${item.lexical_rank} 位 · `}
                  {item.lexical_score != null && `BM25 ${item.lexical_score.toFixed(4)} · `}
                  {item.rrf_score != null && `RRF ${item.rrf_score.toFixed(4)} · `}
                  {item.rerank_score != null && `精排 ${item.rerank_score.toFixed(4)}`}
                </p>
                <pre>{chunk.source_text}</pre>
              </details>
            );
          })}
        </section>
      )}
    </>
  );
}
