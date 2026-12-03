import { useCallback, useState } from "react";
import {
  readPlanner, type Block, type Context, type Diff, type Page, type Plan, type Schedule, type Status, type Window,
} from "../api/planner";
import { DateTimeField, Form, labels, optional, showSlot, showTime, usePlannerMutation, value } from "./plannerFields";
import useVisiblePoll from "./useVisiblePoll";

export function PlanChanges({ changes, timezone }: { changes: Diff[]; timezone: string }) {
  return (
    <ol className="planner-diff">
      {changes.map((row) => (
        <li key={row.id}>
          <strong>{row.title} · {labels[row.flexibility]}</strong>
          {row.before && <p>原时间 {showSlot(row.before, row.timezone)} <small>{row.before.start_at} → {row.before.end_at}</small></p>}
          <p>{row.before ? "新时间" : "新增时间"} {showSlot(row, row.timezone || timezone)}
            <small>{row.start_at} → {row.end_at} · {row.timezone}</small>
          </p>
        </li>
      ))}
    </ol>
  );
}

export default function PlanningPanel({ settings, epoch, refresh }: { settings: Status; epoch: number; refresh: () => void }) {
  const [range, setRange] = useState<Window>({
    from_date: settings.local_date, to_date: settings.local_date, available_start: "09:00", available_end: "22:00",
  });
  const [snapshot, setSnapshot] = useState<Context | null>(null);
  const [plans, setPlans] = useState<Page<Plan> | null>(null);
  const [offset, setOffset] = useState(0);
  const [operations, setOperations] = useState<Block[]>([]);
  const [reason, setReason] = useState("");
  const [selected, setSelected] = useState<Schedule | null>(null);
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [editing, setEditing] = useState(false);
  const [slotKey, setSlotKey] = useState(0);
  const [loadError, setLoadError] = useState("");
  const { change, busy, error } = usePlannerMutation(refresh);
  const load = useCallback(async (signal: AbortSignal) => {
    try {
      const [context, page] = await Promise.all([
        readPlanner<Context>(`/planning-context?${new URLSearchParams(range)}`, signal),
        readPlanner<Page<Plan>>(`/plans?offset=${offset}`, signal),
      ]);
      if (!signal.aborted) {
        setSnapshot(context);
        setPlans(page);
        setLoadError("");
      }
    } catch (error) {
      if (!signal.aborted) setLoadError((error as Error).message);
    }
  }, [epoch, offset, range]);
  useVisiblePoll(true, 5000, load);

  function edit(event: Schedule | null, from = "", to = "") {
    setSelected(event);
    setStart(from);
    setEnd(to);
    setSlotKey((old) => old + 1);
    setEditing(true);
  }

  function addOperation(data: FormData) {
    const from = value(data, "start_at");
    const to = value(data, "end_at");
    const item = snapshot?.work_items.items.find((work) => work.id === value(data, "work_item_id"));
    const block: Block = selected
      ? { type: "MOVE_BLOCK", schedule_id: selected.id, expected_revision: selected.revision, new_start: from, new_end: to }
      : {
        type: "CREATE_BLOCK", title: value(data, "title") || item?.title || "",
        description: value(data, "description"), timezone: settings.timezone,
        start_at: from, end_at: to, work_item_id: optional(data, "work_item_id"),
        goal_id: optional(data, "goal_id"),
      };
    if (block.type === "CREATE_BLOCK" && !block.title) {
      setLoadError("请填写时段标题或选择一个待办。");
      return;
    }
    setOperations((previous) => [...previous, block]);
    setEditing(false);
  }

  return (
    <section className="planner-panel" aria-label="动态规划">
      {!settings.enabled && <p>个人规划已关闭。可查看已有草稿或忽略。</p>}
      {(loadError || error) && <p role="alert">{error || loadError}</p>}
      <Form key={JSON.stringify(range)} disabled={false} submit="查询规划范围" onSave={(data) => setRange({
        from_date: value(data, "from_date"), to_date: value(data, "to_date"),
        available_start: value(data, "available_start"), available_end: value(data, "available_end"),
      })}>
        <label>开始日期<input type="date" name="from_date" required defaultValue={range.from_date} /></label>
        <label>结束日期<input type="date" name="to_date" required defaultValue={range.to_date} /></label>
        <label>每天可用开始<input type="time" name="available_start" required defaultValue={range.available_start} /></label>
        <label>每天可用结束<input type="time" name="available_end" required defaultValue={range.available_end} /></label>
      </Form>
      {snapshot && (
        <>
          <section>
            <h3>冲突（{snapshot.conflicts.total}）</h3>
            {snapshot.conflicts.total === 0 && <p>此范围内没有日程冲突。</p>}
            {snapshot.conflicts.items.map(({ schedule_ids }) => (
              <p key={schedule_ids.join()}>{schedule_ids.map((id) => snapshot.schedules.items.find((item) => item.id === id)?.title ?? id).join(" ↔ ")}</p>
            ))}
            {snapshot.conflicts.has_more && <p>仅显示前 {snapshot.conflicts.items.length} 组，请缩小日期范围。</p>}
          </section>
          <section>
            <h3>空闲时段 · {snapshot.timezone}</h3>
            {snapshot.availability.total === 0 && <p>所选窗口没有空闲时段。</p>}
            {snapshot.availability.items.map((slot) => (
              <div className="planner-card" key={slot.start_at}>
                <p>{showSlot(slot, snapshot.timezone)}</p>
                <button type="button" disabled={busy || !settings.enabled || operations.length >= 10}
                  onClick={() => edit(null, slot.start_at, slot.end_at ?? "")}>选用时段</button>
              </div>
            ))}
          </section>
          <section>
            <h3>范围内日程</h3>
            {snapshot.schedules.items.map((event) => (
              <div className="planner-card" key={event.id}>
                <strong>{event.title} · {labels[event.flexibility]}</strong>
                <p>{showSlot(event, event.timezone)}</p>
                <div className="planner-actions">
                  <button type="button" disabled={busy || !settings.enabled} onClick={() => {
                    if (window.confirm(`确认将「${event.title}」设为${event.flexibility === "FIXED" ? "可调整" : "固定"}？`)) {
                      void change(`/schedule-links/${event.id}`, {
                        expected_revision: event.link_revision, flexibility: event.flexibility === "FIXED" ? "FLEXIBLE" : "FIXED",
                      }, "PATCH");
                    }
                  }}>{event.flexibility === "FIXED" ? "设为可调整" : "设为固定"}</button>
                  {event.flexibility === "FLEXIBLE" && !!event.end_at && event.start_at > snapshot.as_of && (
                    <button type="button" disabled={busy || !settings.enabled || operations.length >= 10}
                      onClick={() => edit(event, event.start_at, event.end_at ?? "")}>移动到草稿</button>
                  )}
                </div>
              </div>
            ))}
          </section>
          <section><h3>未安排的待办</h3>
            {snapshot.work_items.items.filter((item) => !item.scheduled).map((item) => (
              <p key={item.id}>{item.title} · {labels[item.priority]} · {item.estimated_minutes ? `${item.estimated_minutes} 分钟` : "时长待确认"}
                {item.due_at && ` · 截止 ${showTime(item.due_at, settings.timezone)}`}</p>
            ))}
            {!snapshot.work_items.items.some((item) => !item.scheduled) && <p>当前显示范围无未安排待办。</p>}
          </section>
        </>
      )}
      <section>
        <h3>拟定草稿</h3>
        <button type="button" disabled={busy || !settings.enabled || operations.length >= 10} onClick={() => edit(null)}>新增时段</button>
        {editing && (
          <Form key={slotKey} disabled={busy || !settings.enabled} submit="加入草稿操作" onSave={addOperation}>
            {selected ? <p>移动「{selected.title}」，保持原时长。</p> : (
              <>
                <label>时段标题<input name="title" maxLength={120} /></label>
                <label>关联待办<select name="work_item_id">
                  <option value="">无</option>
                  {snapshot?.work_items.items.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}
                </select></label>
                <label>关联目标<select name="goal_id">
                  <option value="">随待办或留空</option>
                  {snapshot?.goals.items.map((goal) => <option key={goal.id} value={goal.id}>{goal.title}</option>)}
                </select></label>
                <label>描述<textarea name="description" maxLength={1000} /></label>
              </>
            )}
            <DateTimeField name="start_at" title="新开始（含偏移）" initial={start} required />
            <DateTimeField name="end_at" title="新结束（含偏移）" initial={end} required />
            <button type="button" onClick={() => setEditing(false)}>关闭表单</button>
          </Form>
        )}
        {operations.length > 0 && (
          <>
            <ol className="planner-diff">
              {operations.map((block, index) => {
                const event = block.type === "MOVE_BLOCK" && snapshot?.schedules.items.find((row) => row.id === block.schedule_id);
                return <li key={index}>
                  {block.type === "CREATE_BLOCK"
                    ? `${block.title} · ${block.start_at} → ${block.end_at}`
                    : `${event ? event.title : block.schedule_id} · ${block.new_start} → ${block.new_end}`}
                  <button type="button" onClick={() => setOperations((old) => old.filter((_, i) => i !== index))}>移除</button>
                </li>;
              })}
            </ol>
            <label>计划理由<textarea maxLength={1000} value={reason} onChange={(event) => setReason(event.target.value)} /></label>
            <button type="button" disabled={busy || !settings.enabled} onClick={async () => {
              if (await change("/plans", { ...range, reason, operations })) {
                setOperations([]);
                setReason("");
              }
            }}>验证并保存草稿</button>
          </>
        )}
      </section>
      <section>
        <h3>已保存计划</h3>
        {plans?.items.length === 0 && <p>暂无计划。</p>}
        {plans?.items.map((plan) => (
          <details className="planner-card" key={plan.id}>
            <summary>{plan.scope_from} → {plan.scope_to} · {labels[plan.status]}</summary>
            {plan.reason && <p>{plan.reason}</p>}
            <p>有效期至 {showTime(plan.expires_at, plan.timezone)}</p>
            <PlanChanges changes={plan.operations.diff} timezone={plan.timezone} />
            {["DRAFT", "STALE", "EXPIRED"].includes(plan.status) && (
              <button type="button" disabled={busy || !settings.enabled} onClick={() => {
                setRange(plan.window);
                setOperations(plan.operations.inputs);
                setReason(plan.reason);
                setEditing(false);
              }}>加载为新草稿</button>
            )}
            {plan.status === "DRAFT" && <div className="planner-actions">
              <button type="button" disabled={busy || !settings.enabled} onClick={() => {
                if (window.confirm("确认按所示时间应用全部操作？")) void change(`/plans/${plan.id}/apply`, { expected_revision: plan.revision });
              }}>确认并应用计划</button>
              <button type="button" disabled={busy} onClick={() => void change(`/plans/${plan.id}/dismiss`, { expected_revision: plan.revision })}>忽略草稿</button>
            </div>}
          </details>
        ))}
        <div className="planner-actions">
          {offset > 0 && <button type="button" onClick={() => setOffset(Math.max(0, offset - 20))}>上一页</button>}
          {plans?.next_offset != null && <button type="button" onClick={() => setOffset(plans.next_offset!)}>下一页</button>}
        </div>
      </section>
    </section>
  );
}
