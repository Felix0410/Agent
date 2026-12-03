import { useCallback, useState } from "react";
import { readPlanner, type Context, type Status } from "../api/planner";
import { labels, ProgressSummary, showSlot, showTime } from "./plannerFields";
import useVisiblePoll from "./useVisiblePoll";

export default function PersonalContextPanel({ settings, epoch }: { settings: Status; epoch: number }) {
  const [context, setContext] = useState<Context | null>(null);
  const [error, setError] = useState("");
  const refresh = useCallback(async (signal: AbortSignal) => {
    try {
      const result = await readPlanner<Context>("/context", signal);
      if (!signal.aborted) {
        setContext(result);
        setError("");
      }
    } catch (error) {
      if (!signal.aborted) setError((error as Error).message);
    }
  }, [epoch]);
  useVisiblePoll(true, 5000, refresh);

  return (
    <section className="planner-panel" aria-label="个人概览">
      {!settings.enabled && <p>个人规划已关闭。此处显示已保存的业务记录。</p>}
      {error && <p role="alert">{error}</p>}
      {!context && !error && <p>正在读取个人记录…</p>}
      {context && (
        <>
          <p>{context.range.from_date} → {context.range.to_date} · {context.timezone}</p>
          <section><h3>活跃目标（{context.goals.total}）</h3>
            {context.goals.items.length === 0 && <p>暂无活跃目标。</p>}
            {context.goals.items.map((goal) => (
              <div className="planner-card" key={goal.id}>
                <strong>{goal.title}</strong>
                {goal.progress && <ProgressSummary progress={goal.progress} timezone={goal.timezone} />}
              </div>
            ))}
          </section>
          <section><h3>日程（{context.schedules.total}）</h3>
            {context.schedules.items.length === 0 && <p>近期没有日程。</p>}
            {context.schedules.items.map((event) => (
              <p key={event.id}>{event.title} · {showSlot(event, event.timezone)}</p>
            ))}
            {context.conflicts.total > 0 && <p>有 {context.conflicts.total} 组日程冲突。</p>}
          </section>
          <section><h3>待完成事项（{context.work_items.total}）</h3>
            {context.work_items.items.length === 0 && <p>没有待完成事项。</p>}
            {context.work_items.items.map((item) => (
              <p key={item.id}>{item.title} · {labels[item.priority]}{item.due_at && ` · ${showTime(item.due_at, context.timezone)}`}</p>
            ))}
          </section>
          <section><h3>后台委托（{context.automation.total}）</h3>
            {context.automation.unavailable && <p>后台委托已关闭。</p>}
            {!context.automation.unavailable && context.automation.total === 0 && <p>暂无活跃或暂停的委托。</p>}
            {context.automation.items.map((item) => (
              <p key={item.id}>{item.title} · {labels[item.status] ?? item.status} · 下次检查 {showTime(item.next_check_at, context.timezone)}
                {item.latest_execution_status && ` · 最近执行 ${labels[item.latest_execution_status] ?? item.latest_execution_status}`}</p>
            ))}
          </section>
          <p>待确认建议 {context.suggestions.total} 条</p>
        </>
      )}
    </section>
  );
}
