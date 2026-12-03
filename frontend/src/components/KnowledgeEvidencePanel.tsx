import { useEffect, useState } from "react";
import { listKnowledgeEvidence } from "../api/knowledge";
import type { KnowledgeReferences } from "../api/knowledge";
import { historyEvidence, type HistoryReferences } from "../api/personal";
import HistoryEvidencePanel, { historyTarget } from "./HistoryEvidencePanel";

export default function KnowledgeEvidencePanel({
  runId,
  answer,
  showDocuments = true,
  showHistory = false,
}: {
  runId: string;
  answer: string | null;
  showDocuments?: boolean;
  showHistory?: boolean;
}) {
  const [references, setReferences] = useState<KnowledgeReferences | null>(null);
  const [error, setError] = useState("");
  const [history, setHistory] = useState<HistoryReferences | null>(null);
  const [historyError, setHistoryError] = useState("");

  useEffect(() => {
    if (!showDocuments) return;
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
  }, [runId, showDocuments]);

  useEffect(() => {
    if (!showHistory) return;
    let active = true;
    historyEvidence(runId).then((result) => {
      if (active) setHistory(result);
    }).catch((reason) => {
      if (active) setHistoryError(String(reason));
    });
    return () => { active = false; };
  }, [runId, showHistory]);

  // 持久化回答中的标记需经同 Run 的证据 API 核验后才能跳转。
  const evidence = references?.evidence ?? [];
  const cited = new Set(evidence.filter((item) => item.cited).map((item) => item.id));
  const past = new Set(history?.evidence.filter((item) => item.cited).map((item) => item.id));
  const invalidCount = references?.invalid_reference_count ?? 0;
  function target(id: string) {
    return `source-${runId}-${id}`;
  }

  return (
    <>
      {answer && (
        <output className="document-answer">
          {answer.split(/(\[[KH]:[^\]\r\n]*\])/g).map((part, index) => {
            const isHistory = part.startsWith("[H:");
            const id = part.slice(3, -1);
            if (isHistory ? !past.has(id) : !part.startsWith("[K:") || !cited.has(id)) return part;
            const anchor = isHistory ? historyTarget(runId, id) : target(id);
            return (
              <a
                className="citation-link"
                key={index}
                href={`#${anchor}`}
                onClick={() => {
                  const source = document.getElementById(anchor);
                  if (source instanceof HTMLDetailsElement) {
                    source.open = true;
                    const section = source.parentElement?.closest("details");
                    if (section) section.open = true;
                  }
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
      {showDocuments && (answer || evidence.length > 0) && (
        <section id={`document-sources-${runId}`} className="document-sources" aria-label="文档来源">
          <h3>文档来源</h3>
          <p>
            {references?.citation_gap_candidate && "本轮取回文档片段，回答未引用该类来源。"}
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
      {showHistory && <HistoryEvidencePanel runId={runId} references={history} error={historyError} />}
    </>
  );
}
