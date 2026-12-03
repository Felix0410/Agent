import { useCallback, useState } from "react";
import { historyPermission, personalStatus, setHistoryPermission, type HistoryPermission } from "../api/personal";
import type { ThreadDto } from "../api/runtime";
import useVisiblePoll from "./useVisiblePoll";

export default function HistoryPermissionPanel({ thread, epoch }: { thread: ThreadDto | null; epoch: number }) {
  const [available, setAvailable] = useState<boolean>();
  const [permission, setPermission] = useState<HistoryPermission>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const threadId = thread?.id;
  const load = useCallback(async (signal: AbortSignal) => {
    try {
      const [status, state] = await Promise.all([
        personalStatus(signal), threadId ? historyPermission(threadId, signal) : undefined,
      ]);
      if (!signal.aborted) {
        setAvailable(status.history_enabled);
        setPermission(state);
        setError("");
      }
    } catch (reason) {
      if (!signal.aborted) setError(String(reason));
    }
  }, [epoch, threadId]);
  useVisiblePoll(!busy, 4000, load);

  async function update() {
    if (!thread || !permission || busy) return;
    setBusy(true);
    setError("");
    try {
      setPermission(await setHistoryPermission(thread.id, permission, !permission.enabled));
    } catch (reason) {
      setError(String(reason));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-label="历史检索隐私">
      <p>其他会话默认可以检索成功对话中的用户原话。命中片段会提供给已配置的主模型。</p>
      <p>排除会话后，新检索将跳过该会话，原对话和旧引用仍可查看。</p>
      {error && <output role="alert">{error}</output>}
      {available === false && <p>历史检索已全局停用。可在本机配置 PERSONAL_HISTORY_ENABLED。</p>}
      {!thread && <p>请先在左侧选择要管理的会话。</p>}
      {thread && (
        <>
          <h3>{thread.title}</h3>
          <p role="status">
            {permission ? permission.enabled ? "允许跨会话检索" : "已排除跨会话检索" : "正在读取隐私设置…"}
            {permission?.index_state === "degraded" && " · 索引待同步或已降级，当前结果可能不完整"}
          </p>
          <button disabled={!permission || busy} onClick={() => void update()}>
            {permission?.enabled ? "排除该会话" : "允许跨会话检索"}
          </button>
        </>
      )}
    </section>
  );
}
