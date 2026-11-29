import { useEffect, useState } from "react";
import { getRunMemory } from "../api/memory";
import type { RunMemory } from "../api/memory";

export default function RunMemoryPanel({ runId }: { runId: string }) {
  const [snapshot, setSnapshot] = useState<RunMemory | null>(null);
  useEffect(() => {
    let active = true;
    getRunMemory(runId)
      .then((result) => { if (active) setSnapshot(result); })
      .catch(() => { if (active) setSnapshot(null); });
    return () => { active = false; };
  }, [runId]);

  if (!snapshot || snapshot.status === "unavailable" ||
      (snapshot.status === "available" && snapshot.references.length === 0)) return null;
  return (
    <details>
      <summary>本次提供给模型的记忆（{snapshot.references.length} 条）</summary>
      {snapshot.status === "degraded" && <p>语义召回已降级。</p>}
      {snapshot.references.map((item) => (
        <p key={item.id}>第 {item.revision} 版 · {item.source_type === "LESSON" ? "已审核失败教训" : item.source_type} · {item.id}
          {!item.current && " · 此版本已替换或删除"}
        </p>
      ))}
    </details>
  );
}
