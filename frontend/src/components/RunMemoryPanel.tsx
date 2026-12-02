import { useCallback, useState } from "react";
import { getRunMemory } from "../api/memory";
import type { RunMemory } from "../api/memory";
import useVisiblePoll from "./useVisiblePoll";

const channels = { pinned: "置顶相关项", typed_preference: "场景偏好", semantic: "语义召回", fallback: "本地相关匹配" };
const declarationLabels = {
  PENDING: "后台记忆处理待开始",
  RUNNING: "正在处理本轮长期记忆",
  DONE: "本轮已更新长期记忆",
  SKIPPED: "本轮无需更新长期记忆",
  FAILED: "本轮后台记忆处理异常",
};

export default function RunMemoryPanel({ runId, finishedAt }: { runId: string; finishedAt: string | null }) {
  const [snapshot, setSnapshot] = useState<RunMemory | null>(null);
  const [failed, setFailed] = useState(false);
  const load = useCallback(async (signal: AbortSignal) => {
    try {
      const result = await getRunMemory(runId, signal);
      if (!signal.aborted) {
        setSnapshot(result);
        setFailed(false);
      }
    } catch {
      if (!signal.aborted) setFailed(true);
    }
  }, [runId]);
  const declaration = snapshot?.declaration;
  // Run 先结束再入队，只对刚结束且尚无登记的对话短暂轮询。
  const awaitingRegistration = Boolean(
    snapshot?.declaration_enabled && !declaration && finishedAt
    && Date.now() - Date.parse(finishedAt) < 30000,
  );
  const processing = declaration?.status === "PENDING" || declaration?.status === "RUNNING";
  useVisiblePoll((!snapshot && !failed) || awaitingRegistration || processing, 3000, load);

  if (failed) return <small>本轮记忆召回回执加载失败。</small>;
  if (!snapshot) return null;
  return (
    <>
      {declaration && declaration.status !== "SKIPPED" && <p role="status">{declarationLabels[declaration.status]}。</p>}
      {awaitingRegistration && <small>本轮后台记忆状态等待确认。</small>}
      <details>
        <summary>{snapshot.status === "unavailable"
          ? "本轮没有可用的记忆召回记录"
          : `本次提供给模型的记忆（${snapshot.references.length} 条）`}</summary>
        {declaration?.status === "SKIPPED" && <p>{declarationLabels.SKIPPED}。</p>}
        {snapshot.status === "degraded" && <p>语义召回已降级，结果可能不完整。</p>}
        {snapshot.status === "skipped" && <p>本轮未执行记忆检索。</p>}
        {snapshot.status === "error" && <p>记忆召回异常，无法判断是否有相关记忆。</p>}
        {snapshot.status === "available" && snapshot.references.length === 0 && <p>本轮没有相关记忆命中。</p>}
        {snapshot.references.map((item) => (
          <div key={item.id}>
            <p>
              第 {item.revision} 版 · {item.source_type === "LESSON" ? "已审核失败教训" : item.source_type} · {item.id}
              {item.channel && ` · ${channels[item.channel]}`}
              {!item.current && " · 此版本已替换或删除"}
            </p>
            {item.sources?.map((source, index) => (
              <small key={index} className="planner-detail">
                {source.thread_title ?? "本地记忆"}{source.run_id && ` · Run ${source.run_id}`}
              </small>
            ))}
          </div>
        ))}
      </details>
    </>
  );
}
