import ExperiencePanel from "./ExperiencePanel";
import { useCallback, useEffect, useState } from "react";
import {
  forgetMemory, listMemories, listMemoryJobs, memoryStatus, patchMemory, retryMemoryJob,
} from "../api/memory";
import type { MemoryEntry, MemoryJob, MemoryStatus } from "../api/memory";

import useVisiblePoll from "./useVisiblePoll";

export default function MemoryPanel({ epoch }: { epoch: number }) {
  const [status, setStatus] = useState<MemoryStatus | null>(null);
  const [entries, setEntries] = useState<MemoryEntry[]>([]);
  const [jobs, setJobs] = useState<MemoryJob[]>([]);
  const [editing, setEditing] = useState<{ entry: MemoryEntry; content: string } | null>(null);
  const [error, setError] = useState("");

  const refresh = useCallback(async (signal?: AbortSignal) => {
    try {
      const [state, memories, recent] = await Promise.all([
        memoryStatus(signal), listMemories(signal), listMemoryJobs(signal),
      ]);
      if (signal?.aborted) return;
      setStatus(state);
      setEntries(memories);
      setJobs(recent);
      setError("");
    } catch (reason) {
      if (!signal?.aborted) setError(String(reason));
    }
  }, [epoch]);
  useVisiblePoll(true, 4000, refresh);

  useEffect(() => {
    const sync = () => { void refresh(); };
    window.addEventListener("memory-feedback-changed", sync);
    return () => window.removeEventListener("memory-feedback-changed", sync);
  }, [refresh]);

  async function update(action: () => Promise<unknown>) {
    try {
      await action();
      await refresh();
      return true;
    } catch (reason) {
      setError(String(reason));
      return false;
    }
  }

  return (
    <section aria-label="长期记忆">
      <h2>长期记忆</h2>
      {status && (
        <p>
          {status.enabled ? "提取已启用。" : "提取已停用。"}
          启用时，符合线索的用户陈述会发送至配置的 ChatModel。可在本机配置 MEMORY_ENABLED 和 EXPERIENCE_LEARNING_ENABLED 停用。
          {status.recall === "degraded" && " 当前使用确定性匹配。"}
          {status.recall === "available" && " 已配置语义索引。"}
        </p>
      )}
      {error && <output role="alert">{error}</output>}
      <ul>
        {entries.map((entry) => (
          <li key={entry.id}>
            <p>{entry.kind === "LESSON" ? "失败教训" : entry.kind} · {entry.scope_key} · 第 {entry.revision} 版 · {entry.updated_at}</p>
            <p>{entry.content}</p>
            {editing?.entry.id === entry.id ? (
              <>
                <label>
                  修改记忆
                  <textarea value={editing.content}
                    onChange={(event) => setEditing({ entry, content: event.target.value })} />
                </label>
                <button onClick={async () => {
                  const saved = await update(() => patchMemory(editing.entry, { content: editing.content }));
                  if (saved) setEditing(null);
                }}>保存记忆</button>
                <button onClick={() => setEditing(null)}>取消编辑</button>
              </>
            ) : (
              !["EXPERIENCE", "LESSON"].includes(entry.kind) && <button onClick={() => setEditing({ entry, content: entry.content ?? "" })}>修改</button>
            )}
            <button onClick={() => update(() => patchMemory(entry, { pinned: !entry.pinned }))}>
              {entry.pinned ? "取消置顶" : "置顶"}
            </button>
            <button onClick={() => {
              if (window.confirm("删除此记忆和派生正文。历史 Run 原文仍保留。")) {
                void update(async () => {
                  await forgetMemory(entry.id);
                  window.dispatchEvent(new Event("memory-feedback-changed"));
                });
              }
            }}>删除</button>
            <details>
              <summary>来源</summary>
              {entry.sources.map((source, index) => (
                <p key={index}>第 {source.revision} 版 · {source.thread_id ?? "人工编辑"} · {source.run_id} {source.quote}</p>
              ))}
            </details>
          </li>
        ))}
      </ul>
      <ExperiencePanel
        epoch={epoch}
        enabled={status?.experience_enabled ?? false}
        lessonsEnabled={status?.lessons_enabled ?? false}
      />
      <h3>学习任务</h3>
      <ul>
        {jobs.map((job) => (
          <li key={job.id}>
            {job.kind} · {job.status} · {job.run_id} {job.error_code}
            {job.status === "FAILED" && status?.enabled && (
              <button onClick={() => update(() => retryMemoryJob(job.id))}>重试</button>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
