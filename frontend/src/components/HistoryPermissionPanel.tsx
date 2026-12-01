import { useEffect, useState } from "react";
import {
  historyPermission, personalStatus, rebuildHistory, setHistoryPermission, type HistoryPermission,
} from "../api/personal";
import type { ThreadDto } from "../api/runtime";

export default function HistoryPermissionPanel({ thread }: { thread: ThreadDto | null }) {
  const [available, setAvailable] = useState<boolean>();
  const [permission, setPermission] = useState<HistoryPermission>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    let live = true;
    personalStatus().then(async (status) => {
      if (!live) return;
      setAvailable(status.history_enabled);
      if (status.history_enabled && thread) {
        const state = await historyPermission(thread.id);
        if (live) setPermission(state);
      }
    }).catch((reason) => { if (live) setError(String(reason)); });
    return () => { live = false; };
  }, [thread?.id, revision]);

  async function update(action: "grant" | "revoke" | "rebuild") {
    if (!thread || !permission || busy) return;
    setBusy(true);
    setError("");
    try {
      setPermission(action === "rebuild"
        ? await rebuildHistory(thread.id, permission)
        : await setHistoryPermission(thread.id, permission, action === "grant"));
    } catch (reason) {
      setError(String(reason));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-label="历史检索授权">
      <p>成功运行中的用户原话可在授权后被其它会话检索。命中片段会提供给已配置的主模型。</p>
      <p>撤回停止新的检索，原对话和旧引用仍保留。删除长期记忆时，如需停止检索原对话，请另行撤回授权。</p>
      {error && <output role="alert">{error}</output>}
      {available === false && <p>历史检索未启用。可在本机配置 PERSONAL_HISTORY_ENABLED。</p>}
      {available && !thread && <p>请先在左侧选择要管理的会话。</p>}
      {available && thread && (
        <>
          <h3>{thread.title}</h3>
          <p role="status">
            {permission ? permission.enabled ? "已授权跨会话检索" : "未授权" : "正在读取授权…"}
            {permission?.index_state === "degraded" && " · 索引降级，结果可能不完整"}
          </p>
          <div className="button-row">
            <button disabled={!permission || busy} onClick={() => void update(permission?.enabled ? "revoke" : "grant")}>
              {permission?.enabled ? "撤回授权" : "允许跨会话检索"}
            </button>
            {permission?.enabled && <button disabled={busy} onClick={() => void update("rebuild")}>重建本会话索引</button>}
            <button disabled={busy} onClick={() => setRevision((value) => value + 1)}>刷新授权</button>
          </div>
        </>
      )}
    </section>
  );
}
