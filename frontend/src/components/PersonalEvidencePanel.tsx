import type { RunDto } from "../api/runtime";

type EventReceipt = {
  id: string;
  title: string;
  revision: number;
  status: string;
  local_start?: string;
  local_end?: string | null;
  start_at: string;
  end_at: string | null;
  timezone: string;
};

function isEvent(row: unknown): row is EventReceipt {
  if (!row || typeof row !== "object") return false;
  const item = row as Partial<EventReceipt>;
  return typeof item.id === "string" && typeof item.title === "string" &&
    typeof item.start_at === "string" && typeof item.revision === "number";
}

/** 只展示服务端真实的个人日程回执，不把模型正文识别成操作结果。 */
export default function PersonalEvidencePanel({ run }: { run: RunDto }) {
  const entries = run.tool_calls.flatMap((call, index) => {
    if (!call.ok || !["list_schedules", "create_schedule", "update_schedule", "cancel_schedule"].includes(call.name)) return [];
    try {
      const result = JSON.parse(call.result);
      const rows = call.name === "list_schedules" ? result?.events : [result?.event];
      return Array.isArray(rows) ? [{ index, rows: rows.filter(isEvent), timezone: result.timezone }] : [];
    } catch {
      return [];
    }
  });
  if (!entries.length) return null;
  return (
    <section aria-label="日程证据">
      <h4>本轮实际日程回执</h4>
      {entries.map(({ index, rows, timezone }) => (
        <div key={index}>
          {!rows.length && <p>查询窗口无有效日程{timezone && `（${timezone}）`}。</p>}
          {rows.map((event) => (
            <details key={event.id}>
              <summary>
                {event.title} · {event.local_start ?? event.start_at} · 第 {event.revision} 版
                {event.status === "CANCELLED" && " · 已取消"}
              </summary>
              <p>{event.timezone} · 结束 {event.local_end ?? event.end_at ?? "无（时间点）"}</p>
              <code>{event.id}</code>
            </details>
          ))}
        </div>
      ))}
    </section>
  );
}
