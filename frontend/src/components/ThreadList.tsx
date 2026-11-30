import { useEffect, useRef, useState } from "react";
import { createThread, listThreads } from "../api/runtime";
import type { ThreadDto } from "../api/runtime";

/** 展示真实会话及历史查询结果；不把 P01 单轮请求混入持久会话。 */
export default function ThreadList({
  selectedId,
  onSelect,
  refreshKey,
}: {
  selectedId: string | null;
  refreshKey: number;
  onSelect: (thread: ThreadDto) => void;
}) {
  const [threads, setThreads] = useState<ThreadDto[]>([]);
  const [title, setTitle] = useState("");
  const [listBusy, setListBusy] = useState(true);
  const [creating, setCreating] = useState(false);
  const [listError, setListError] = useState("");
  const refreshVersion = useRef(0);

  async function refresh() {
    // 刷新与新建可能交错；只接收最后一次列表请求，避免旧结果覆盖新会话。
    const version = ++refreshVersion.current;
    setListBusy(true);
    setListError("");
    try {
      const data = await listThreads();
      if (version === refreshVersion.current) setThreads(data);
    } catch (error) {
      if (version === refreshVersion.current) setListError(String(error));
    } finally {
      if (version === refreshVersion.current) setListBusy(false);
    }
  }

  useEffect(() => {
    void refresh();
    return () => {
      ++refreshVersion.current;
    };
  }, [refreshKey]);

  async function create() {
    setCreating(true);
    setListError("");
    try {
      // 只展示后端实际保存的会话，成功后再刷新列表并选中新会话。
      const thread = await createThread(title.trim() || undefined);
      setTitle("");
      onSelect(thread);
      setThreads((items) => [
        thread,
        ...items.filter((item) => item.id !== thread.id),
      ]);
      await refresh();
    } catch (error) {
      setListError(String(error));
    } finally {
      setCreating(false);
    }
  }

  return (
    <section className="thread-navigation" aria-label="会话工作台">
      <form onSubmit={(event) => {
        event.preventDefault();
        if (!creating) void create();
      }}>
        <button
          className="new-thread primary-button"
          aria-label="新建会话"
          disabled={creating}
          title="新建会话"
        >
          <span aria-hidden="true">＋</span>
          <span className="nav-text">{creating ? "新建中…" : "新建会话"}</span>
        </button>
        <details className="thread-options">
          <summary>设置会话标题</summary>
          <label>
            会话标题（可选）
            <input maxLength={100} value={title} onChange={(event) => setTitle(event.target.value)} />
          </label>
        </details>
      </form>
      <div className="thread-list-header">
        <h2>历史会话</h2>
        <button
          type="button"
          className="icon-button"
          title="刷新会话"
          aria-label="刷新会话"
          disabled={listBusy || creating}
          onClick={refresh}
        >
          ↻
        </button>
      </div>
      {listError && <output className="sidebar-notice" role="alert">{listError}</output>}
      {listBusy && <p className="sidebar-notice" role="status">正在加载会话…</p>}
      {!listBusy && !listError && threads.length === 0 && <p className="sidebar-notice">暂无会话。</p>}
      <ul className="thread-list">
        {threads.map((thread) => (
          <li key={thread.id}>
            <button
              type="button"
              aria-label={thread.needs_recovery ? `${thread.title}，需恢复` : thread.title}
              aria-current={selectedId === thread.id ? "true" : undefined}
              title={thread.title}
              onClick={() => onSelect(thread)}
            >
              <span aria-hidden="true" className="thread-mark">{thread.title.slice(0, 1) || "◌"}</span>
              <span className="thread-name">{thread.title}</span>
              {thread.needs_recovery && <small className="recovery-tag">需恢复</small>}
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}
