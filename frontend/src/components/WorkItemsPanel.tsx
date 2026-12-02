import { useCallback, useState } from "react";
import { readPlanner, type Goal, type Milestone, type Page, type Status, type Work } from "../api/planner";
import type { TaskEvent } from "../api/always_on";
import { listThreads, type ThreadDto } from "../api/runtime";
import { EventForm } from "./EventInboxPanel";
import useVisiblePoll from "./useVisiblePoll";
import { DateTimeField, Form, labels, numeric, optional, showTime, usePlannerMutation, value } from "./plannerFields";

export default function WorkItemsPanel({ settings, epoch, refresh }: { settings: Status; epoch: number; refresh: () => void }) {
  const [items, setItems] = useState<Page<Work> | null>(null);
  const [goals, setGoals] = useState<Goal[]>([]);
  const [milestones, setMilestones] = useState<Milestone[]>([]);
  const [goalId, setGoalId] = useState("");
  const [formGoal, setFormGoal] = useState("");
  const [status, setStatus] = useState("OPEN");
  const [deadline, setDeadline] = useState<{ before: string | null; after: string | null }>({ before: null, after: null });
  const [offset, setOffset] = useState(0);
  const [editing, setEditing] = useState<Work | "new" | null>(null);
  const [delegate, setDelegate] = useState<Work | null>(null);
  const [retainedEvent, setRetainedEvent] = useState<{ item: Work; event: TaskEvent } | null>(null);
  const [threads, setThreads] = useState<ThreadDto[]>([]);
  const [loadError, setLoadError] = useState("");
  const { change, busy, error } = usePlannerMutation(refresh);
  const load = useCallback(async (signal: AbortSignal) => {
    try {
      const query = new URLSearchParams({ offset: String(offset) });
      if (status) query.set("status", status);
      if (goalId) query.set("goal_id", goalId);
      if (deadline.before) query.set("due_before", deadline.before);
      if (deadline.after) query.set("due_after", deadline.after);
      const [page, allGoals, linked, availableThreads] = await Promise.all([
        readPlanner<Page<Work>>(`/work-items?${query}`, signal),
        readPlanner<Page<Goal>>("/goals?limit=50", signal),
        formGoal ? readPlanner<Page<Milestone>>(`/goals/${formGoal}/milestones?limit=50`, signal) : null,
        delegate ? listThreads(signal) : null,
      ]);
      if (signal.aborted) return;
      setItems(page);
      setGoals(allGoals.items);
      setMilestones(linked?.items ?? []);
      if (availableThreads) setThreads(availableThreads);
      setLoadError("");
    } catch (error) {
      if (!signal.aborted) setLoadError((error as Error).message);
    }
  }, [deadline, delegate, epoch, formGoal, goalId, offset, status]);
  useVisiblePoll(true, 5000, load);

  function edit(item: Work | "new") {
    setEditing(item);
    setFormGoal(item === "new" ? "" : item.goal_id ?? "");
  }

  async function save(data: FormData) {
    const old = editing === "new" ? null : editing;
    const fields = {
      title: value(data, "title"), description: value(data, "description"),
      due_at: optional(data, "due_at"), estimated_minutes: numeric(data, "estimated_minutes"),
      priority: value(data, "priority"), goal_id: optional(data, "goal_id"),
      milestone_id: optional(data, "milestone_id"), linked_event_id: optional(data, "linked_event_id"),
    };
    const ok = old
      ? await change(`/work-items/${old.id}`, { ...fields, expected_revision: old.revision }, "PATCH")
      : await change("/work-items", fields);
    if (ok) setEditing(null);
  }

  const old = editing === "new" ? null : editing;
  return (
    <section className="planner-panel" aria-label="人工待办">
      {!settings.enabled && <p>个人规划已关闭。可查看或取消已保存的待办。</p>}
      <div className="planner-actions">
        <button type="button" disabled={!settings.enabled || busy} onClick={() => edit("new")}>新建人工待办</button>
        <label>状态<select value={status} onChange={(event) => {
          setStatus(event.target.value);
          setOffset(0);
        }}>
          <option value="">全部</option><option value="OPEN">待完成</option><option value="DONE">已完成</option>
          <option value="CANCELLED">已取消</option>
        </select></label>
        <label>目标<select value={goalId} onChange={(event) => {
          setGoalId(event.target.value);
          setOffset(0);
        }}>
          <option value="">全部目标</option>
          {goals.map((goal) => <option key={goal.id} value={goal.id}>{goal.title}</option>)}
        </select></label>
      </div>
      <details><summary>按截止时间筛选</summary>
        <Form disabled={false} submit="查询截止时间范围" onSave={(data) => {
          setDeadline({ before: optional(data, "due_before"), after: optional(data, "due_after") });
          setOffset(0);
        }}>
          <DateTimeField name="due_after" title="截止时间不早于（含偏移）" initial={deadline.after} />
          <DateTimeField name="due_before" title="截止时间不晚于（含偏移）" initial={deadline.before} />
        </Form>
      </details>
      {(loadError || error) && <p role="alert">{error || loadError}</p>}
      {delegate && (
        <EventForm key={delegate.id} initial={null} reminder={null} work={delegate}
          timeZone={settings.timezone} threads={threads} enabled={settings.enabled}
          onClose={() => setDelegate(null)}
          onSave={(event) => {
            // P14 委托已得到明确确认，关联是独立的人工待办修改。
            setRetainedEvent({ item: delegate, event });
            setDelegate(null);
            refresh();
          }} />
      )}
      {retainedEvent && (
        <div className="planner-card">
          <p>已创建委托「{retainedEvent.event.title}」。</p>
          <button type="button" disabled={busy || !settings.enabled} onClick={async () => {
            if (await change(`/work-items/${retainedEvent.item.id}`, {
              linked_event_id: retainedEvent.event.id,
              expected_revision: retainedEvent.item.revision,
            }, "PATCH")) setRetainedEvent(null);
          }}>确认关联到人工待办</button>
          <button type="button" onClick={() => setRetainedEvent(null)}>关闭关联提示</button>
        </div>
      )}
      {editing && (
        <Form key={old?.id ?? "new"} disabled={busy || !settings.enabled} submit="确认保存待办" onSave={save}>
          <label>标题<input name="title" required maxLength={120} defaultValue={old?.title} /></label>
          <label>描述<textarea name="description" maxLength={1000} defaultValue={old?.description} /></label>
          <DateTimeField name="due_at" title="截止时间（可选，含偏移）" initial={old?.due_at} />
          <label>预计分钟<input name="estimated_minutes" type="number" min={5} max={240} defaultValue={old?.estimated_minutes ?? ""} /></label>
          <label>优先级<select name="priority" defaultValue={old?.priority ?? "NORMAL"}>
            {["LOW", "NORMAL", "HIGH"].map((item) => <option value={item} key={item}>{labels[item]}</option>)}
          </select></label>
          <label>关联目标<select name="goal_id" value={formGoal} onChange={(e) => setFormGoal(e.target.value)}>
            <option value="">无</option>
            {goals.map((goal) => <option key={goal.id} value={goal.id}>{goal.title}</option>)}
          </select></label>
          {formGoal && <label>里程碑<select name="milestone_id" key={formGoal} defaultValue={old?.goal_id === formGoal ? old?.milestone_id ?? "" : ""}>
            <option value="">无</option>
            {milestones.filter((item) => item.goal_id === formGoal).map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}
          </select></label>}
          <label>已有后台委托 ID（可选）<input name="linked_event_id" defaultValue={old?.linked_event_id ?? ""} /></label>
          <button type="button" onClick={() => setEditing(null)}>关闭表单</button>
        </Form>
      )}
      {items?.items.length === 0 && <p>没有匹配的人工待办。</p>}
      {items?.items.map((item) => (
        <article key={item.id} className="planner-card">
          <h3>{item.title}</h3>
          <p>{labels[item.status]} · {labels[item.priority]}{item.due_at ? ` · 截止 ${showTime(item.due_at, settings.timezone)}` : ""}</p>
          {item.description && <p>{item.description}</p>}
          {item.linked_event_id && <p>委托 {labels[item.linked_event_status ?? ""] ?? "未知"} · 最近执行 {labels[item.latest_execution_status ?? ""] ?? "暂无记录"}</p>}
          <div className="planner-actions">
            <button type="button" disabled={busy || !settings.enabled} onClick={() => edit(item)}>编辑</button>
            {item.status === "OPEN" && !item.linked_event_id && (
              <button type="button" disabled={busy || !settings.enabled} onClick={() => setDelegate(item)}>安排提醒或委托</button>
            )}
            {item.status !== "CANCELLED" && (
              <>
                <button type="button" disabled={busy || !settings.enabled} onClick={() => {
                  const done = item.status === "OPEN";
                  if (window.confirm(done ? "确认完成这项人工待办？" : "确认重新打开这项待办？")) {
                    void change(`/work-items/${item.id}/${done ? "complete" : "reopen"}`, { expected_revision: item.revision });
                  }
                }}>{item.status === "OPEN" ? "确认完成" : "重开"}</button>
                <button type="button" disabled={busy} onClick={() => {
                  if (window.confirm("确认取消这项待办？")) void change(`/work-items/${item.id}/cancel`, { expected_revision: item.revision });
                }}>取消待办</button>
              </>
            )}
          </div>
        </article>
      ))}
      <div className="planner-actions">
        {offset > 0 && <button type="button" onClick={() => setOffset(Math.max(0, offset - 20))}>上一页</button>}
        {items?.next_offset != null && <button type="button" onClick={() => setOffset(items.next_offset!)}>下一页</button>}
      </div>
    </section>
  );
}
