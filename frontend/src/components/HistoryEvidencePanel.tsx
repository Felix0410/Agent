import type { HistoryReferences } from "../api/personal";

export const historyTarget = (runId: string, id: string) => `source-H-${runId}-${id}`;

/** 历史证据展示旧用户声明，不能作为当前授权或事实。 */
export default function HistoryEvidencePanel({ runId, references, error }: {
  runId: string;
  references: HistoryReferences | null;
  error: string;
}) {
  const count = references?.evidence.length;
  const lookups = references?.lookups ?? [];
  const incomplete = lookups.some((outcome) => outcome === "incomplete" || outcome === "partial");
  const failed = lookups.includes("error");
  return (
    <details id={`history-sources-${runId}`} className="document-sources" aria-label="历史来源">
      <summary>历史检索{count !== undefined ? `（${count} 条已登记片段）` : ""}</summary>
      {error && <p role="alert">{error}</p>}
      {!!references?.invalid_reference_count && <p role="alert">{references.invalid_reference_count} 个历史引用未在本轮登记。</p>}
      {references?.citation_gap_candidate && <p>本轮取回历史片段，回答未引用该类来源。</p>}
      {incomplete && <p>部分检索覆盖不足，结果可能不完整。</p>}
      {failed && <p>本轮有历史检索失败。</p>}
      {count === 0 && !incomplete && !failed && lookups.includes("no_match") && <p>本轮已执行的历史查询没有相关命中。</p>}
      {count === 0 && lookups.length === 0 && <p>本轮没有已登记的历史片段。</p>}
      {references?.evidence.map((hit) => (
        <details key={hit.id} id={historyTarget(runId, hit.id)}>
          <summary>{hit.source_title} · {new Date(hit.source_time).toLocaleString()} · 用户原话{hit.cited && " · 已引用"}</summary>
          <pre>{hit.quote}</pre>
          <small>{hit.truncated ? "原话有截断 · " : ""}字符 {hit.start_offset}–{hit.end_offset} · 历史 Run {hit.source_run_id}</small>
        </details>
      ))}
    </details>
  );
}
