import { useCallback, useState } from "react";
import { getNotices, markRead, type Notice } from "../api/always_on";
import useVisiblePoll from "./useVisiblePoll";

const kinds = {
  TRIGGERED: "已触发", REMINDER: "提醒", APPROVAL_REQUIRED: "等待审批",
  COMPLETED: "已完成", FAILED: "执行异常", EXPIRED: "已过期",
};

export default function NotificationPanel({ enabled, onOpen, onUnread }: {
  enabled: boolean;
  onOpen: (threadId: string, runId: string) => Promise<void>;
  onUnread: (count: number) => void;
}) {
  const [notices, setNotices] = useState<Notice[]>([]);
  const [unread, setUnread] = useState(false);
  const [offset, setOffset] = useState(0);
  const [next, setNext] = useState<number | null>(null);
  const [epoch, setEpoch] = useState(0);
  const [error, setError] = useState("");
  const refresh = useCallback(async (signal: AbortSignal) => {
    try {
      const result = await getNotices(offset, unread, signal);
      if (signal.aborted) return;
      setNotices(result.notifications);
      setNext(result.next_offset);
      onUnread(result.unread_count);
    } catch (reason) {
      if (!signal.aborted) setError(String(reason));
    }
  }, [offset, unread, epoch, onUnread]);
  useVisiblePoll(true, 5000, refresh);

  async function read(id?: string) {
    try {
      await markRead(id);
      setError("");
      setEpoch(value => value + 1);
    } catch (reason) {
      setError(String(reason));
    }
  }

  return (
    <section aria-label="站内通知">
      <p>后台任务运行时会保存站内通知。关闭浏览器后可重新打开查看。</p>
      <label>
        <input type="checkbox" checked={unread} onChange={event => { setOffset(0); setUnread(event.target.checked); }} />
        只看未读
      </label>{" "}
      <button disabled={!enabled} onClick={() => void read()}>全部标为已读</button>
      {error && <p role="alert">{error}</p>}
      {!notices.length && <p>没有可显示的通知。</p>}
      {notices.map(item => (
        <article className="always-on-card" key={item.id}>
          <strong>{kinds[item.kind]} · {item.title}</strong>
          <p>{item.body}</p>
          <small>{new Date(item.created_at).toLocaleString()} · {item.read_at ? "已读" : "未读"}</small>
          <div className="always-on-actions">
            {item.run_id && item.thread_id && (
              <button onClick={() => {
                const thread = item.thread_id;
                const run = item.run_id;
                if (thread && run) void onOpen(thread, run).catch(reason => setError(String(reason)));
              }}>打开运行</button>
            )}
            {!item.read_at && <button disabled={!enabled} onClick={() => void read(item.id)}>标为已读</button>}
          </div>
        </article>
      ))}
      <div className="always-on-actions">
        {offset > 0 && <button onClick={() => setOffset(Math.max(0, offset - 20))}>上一页</button>}
        {next !== null && <button onClick={() => setOffset(next)}>下一页</button>}
      </div>
    </section>
  );
}
