type RetrievalCall = { name: string; args: Record<string, unknown>; result: string; ok: boolean };
type RetrievalResult = {
  retrieval?: {
    mode: string; dense_candidates: number; lexical_candidates: number;
    reranked: boolean; degraded_reasons: string[];
  };
  verdict?: string;
  missing_points?: string[];
};

export default function RetrievalTracePanel({ calls }: { calls: RetrievalCall[] }) {
  const relevant = calls.filter((call) =>
    call.name === "search_knowledge" || call.name === "assess_knowledge_evidence"
  );
  if (!relevant.length) return null;

  let assessed = false;
  return (
    <details aria-label="检索与证据评估">
      <summary>检索与证据评估 · {relevant.filter((item) => item.name === "search_knowledge").length} 次检索</summary>
      <ol>
        {relevant.map((call, index) => {
          let result: RetrievalResult = {};
          if (call.ok) {
            try {
              result = JSON.parse(call.result) ?? {};
            } catch {
              // 历史回执格式可能不同，仍展示实际调用和查询。
            }
          }
          if (call.name === "assess_knowledge_evidence") {
            assessed = true;
            return (
              <li key={index}>
                证据评估 · {result.verdict ?? "不可用"}
                {result.missing_points?.map((point, n) => <p key={n}>{point}</p>)}
              </li>
            );
          }
          const diagnostic = result.retrieval;
          return (
            <li key={index}>
              {assessed ? "补查" : "检索"} · {String(call.args.query ?? "")}
              {diagnostic && (
                <p>
                  {diagnostic.mode} · 向量 {diagnostic.dense_candidates} · 词法 {diagnostic.lexical_candidates}
                  {diagnostic.reranked && " · 已精排"}
                  {!!diagnostic.degraded_reasons.length && ` · 降级 ${diagnostic.degraded_reasons.join("、")}`}
                </p>
              )}
            </li>
          );
        })}
      </ol>
    </details>
  );
}
