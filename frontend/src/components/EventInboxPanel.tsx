import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import {
  changeEvent, getChecks, getEvents, getExecutions, saveEvent,
  type Action, type Check, type EventFields, type Execution, type ScheduleProjection,
  type State, type TaskEvent, type Trigger,
} from "../api/always_on";
import type { Work } from "../api/planner";
import { cancelRun, listThreads, type ThreadDto } from "../api/runtime";
import useVisiblePoll from "./useVisiblePoll";

const labels = {
  ONCE: "一次定时", RECURRING: "周期任务", JOB_STATUS: "外部实验",
  RUN_DEPENDENCY: "前置依赖", SCHEDULE_REMINDER: "日程提醒",
};
const states: Record<string, string> = {
  ACTIVE: "活动", PAUSED: "已暂停", CANCELLED: "已取消", COMPLETED: "已完成",
  FAILED: "失败", EXPIRED: "过期", READY: "等待派发", RUNNING: "已派发",
  WAITING_APPROVAL: "等待审批", SUCCEEDED: "成功", SKIPPED: "已跳过",
};

function showTime(value: string | null) {
  return value ? new Date(value).toLocaleString() : "—";
}

export function EventForm({ initial, timeZone, threads, reminder, work, enabled, onSave, onClose }: {
  initial: TaskEvent | null;
  reminder: ScheduleProjection | null;
  work?: Work;
  timeZone: string;
  threads: ThreadDto[];
  enabled: boolean;
  onSave: (saved: TaskEvent) => void;
  onClose: () => void;
}) {
  const initialTrigger = initial?.trigger;
  const [type, setType] = useState<Trigger["type"]>(initialTrigger?.type ?? (reminder ? "SCHEDULE_REMINDER" : "ONCE"));
  const [action, setAction] = useState<Action["type"]>(initial?.action.type ?? "NOTIFY");
  const [cadence, setCadence] = useState<"DAILY" | "WEEKLY">(initialTrigger?.type === "RECURRING" ? initialTrigger.cadence : "DAILY");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const receipt = useRef<{ signature: string; key: string } | null>(null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!enabled || busy) return;
    // 1. 仅从当前类型的可见字段构造已确认的委托。
    const form = new FormData(event.currentTarget);
    const text = (key: string) => String(form.get(key) ?? "").trim();
    let trigger: Trigger;
    switch (type) {
      case "ONCE":
        trigger = { type, at: text("at") };
        break;
      case "RECURRING":
        trigger = { type, cadence, local_time: text("time"), timezone: text("tz"), weekday: cadence === "WEEKLY" ? Number(text("weekday")) : null };
        break;
      case "JOB_STATUS":
        trigger = { type, job_id: text("job"), poll_seconds: Number(text("poll")), expires_at: text("expiry") || null };
        break;
      case "RUN_DEPENDENCY":
        trigger = {
          type, poll_seconds: Number(text("poll")), expires_at: text("expiry") || null,
          predecessor_run_id: text("previousType") === "run" ? text("previous") : null,
          predecessor_execution_id: text("previousType") === "execution" ? text("previous") : null,
        };
        break;
      case "SCHEDULE_REMINDER":
        trigger = { type, schedule_id: text("schedule"), offset_minutes: Number(text("offset")) };
        break;
    }
    const content = text("actionText");
    const fields: EventFields = {
      title: text("title"), description: text("description"), trigger,
      action: type !== "SCHEDULE_REMINDER" && action === "AGENT_RUN"
        ? { type: "AGENT_RUN", target_thread_id: text("thread"), instruction: content }
        : { type: "NOTIFY", text: content },
    };
    // 2. 对相同请求保留幂等键，网络中断后重试不会产生第二个委托。
    const signature = JSON.stringify(fields);
    if (receipt.current?.signature !== signature) receipt.current = { signature, key: crypto.randomUUID() };
    setBusy(true);
    setError("");
    try {
      const saved = await saveEvent(fields, receipt.current.key, initial ?? undefined);
      onSave(saved);
    } catch (reason) {
      setError(String(reason));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="always-on-form" onSubmit={event => void submit(event)}>
      <strong>{initial ? "编辑委托" : "新建委托"}</strong>
      <label>标题<input name="title" required maxLength={100} defaultValue={initial?.title ?? reminder?.title ?? work?.title.slice(0, 100)} /></label>
      <label>说明<textarea name="description" maxLength={1000} defaultValue={initial?.description} /></label>
      <label>触发类型
        <select value={type} onChange={event => setType(event.target.value as Trigger["type"])}>
          {Object.entries(labels).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
        </select>
      </label>
      {type === "ONCE" && <label>触发时间（含偏移）
        <input name="at" required maxLength={35} placeholder="2030-04-05T09:00:00+08:00" defaultValue={initialTrigger?.type === type ? initialTrigger.at : work?.due_at ?? ""} />
        <small>停机错过后最多补跑 24 小时内的一次任务。</small>
      </label>}
      {type === "RECURRING" && <>
        <label>周期<select value={cadence} onChange={event => setCadence(event.target.value as "DAILY" | "WEEKLY")}>
          <option value="DAILY">每日</option><option value="WEEKLY">每周</option>
        </select></label>
        <label>当地时间<input name="time" type="time" required defaultValue={initialTrigger?.type === type ? initialTrigger.local_time : "09:00"} /></label>
        <label>IANA 时区<input name="tz" required maxLength={80} defaultValue={initialTrigger?.type === type ? initialTrigger.timezone : timeZone} /></label>
        {cadence === "WEEKLY" && <label>星期<select name="weekday" defaultValue={initialTrigger?.type === type ? initialTrigger.weekday ?? 0 : 0}>
          {["一","二","三","四","五","六","日"].map((day, index) => <option key={day} value={index}>星期{day}</option>)}
        </select></label>}
        <small>停机后只补跑最近 24 小时内的一次，未结束的任务不会产生并发执行。</small>
      </>}
      {type === "JOB_STATUS" && <label>实验 ID<input name="job" required pattern="[A-Za-z0-9_\\-]{1,64}" defaultValue={initialTrigger?.type === type ? initialTrigger.job_id : ""} /></label>}
      {type === "RUN_DEPENDENCY" && <>
        <label>前置记录<select name="previousType" defaultValue={initialTrigger?.type === type && initialTrigger.predecessor_execution_id ? "execution" : "run"}>
          <option value="run">Run ID</option><option value="execution">执行 ID</option>
        </select></label>
        <label>前置 ID<input name="previous" required minLength={36} maxLength={36} defaultValue={initialTrigger?.type === type ? initialTrigger.predecessor_run_id ?? initialTrigger.predecessor_execution_id ?? "" : ""} /></label>
      </>}
      {(type === "JOB_STATUS" || type === "RUN_DEPENDENCY") && <>
        <label>检查间隔（秒）<input key={type} name="poll" type="number" min={10} max={type === "JOB_STATUS" ? 86400 : 3600} required defaultValue={initialTrigger?.type === type ? initialTrigger.poll_seconds : type === "JOB_STATUS" ? 600 : 10} /></label>
        <label>截止（含偏移，默认 7 天，最多 90 天）
          <input name="expiry" maxLength={35} placeholder="2030-04-10T09:00:00+08:00" defaultValue={initialTrigger?.type === type ? initialTrigger.expires_at ?? "" : ""} />
        </label>
      </>}
      {type === "SCHEDULE_REMINDER" && <>
        <label>日程 ID<input name="schedule" required minLength={36} maxLength={36} defaultValue={initialTrigger?.type === type ? initialTrigger.schedule_id : reminder?.id} /></label>
        <label>提前分钟<input name="offset" type="number" required min={0} max={1440} defaultValue={initialTrigger?.type === type ? initialTrigger.offset_minutes : 0} /></label>
      </>}
      {type !== "SCHEDULE_REMINDER" && <label>动作<select value={action} onChange={event => setAction(event.target.value as Action["type"])}>
        <option value="NOTIFY">保存站内通知</option><option value="AGENT_RUN">启动 Agent</option>
      </select></label>}
      {type !== "SCHEDULE_REMINDER" && action === "AGENT_RUN" && <>
        <label>目标会话<select name="thread" required defaultValue={initial?.action.type === "AGENT_RUN" ? initial.action.target_thread_id : ""}>
          <option value="">请选择已有会话</option>
          {threads.map(thread => <option key={thread.id} value={thread.id}>{thread.title}</option>)}
        </select></label>
        <small>报告保存为 Run 答复。允许写文件时仍须按原设置审批。</small>
      </>}
      <label>{action === "AGENT_RUN" && type !== "SCHEDULE_REMINDER" ? "任务指令" : "通知文本"}
        <textarea name="actionText" required maxLength={action === "AGENT_RUN" && type !== "SCHEDULE_REMINDER" ? 1800 : 1000}
          defaultValue={initial?.action.type === "AGENT_RUN" ? initial.action.instruction : initial?.action.text ?? (reminder ? "日程即将开始。" : work ? work.title : "")} />
      </label>
      {error && <p role="alert">{error}</p>}
      <div className="always-on-actions">
        <button type="submit" disabled={busy || !enabled}>确认委托</button>
        <button type="button" onClick={onClose}>关闭表单</button>
      </div>
    </form>
  );
}

export default function EventInboxPanel({ status, onOpen, onSchedule, refreshStatus }: {
  status: State | null;
  onOpen: (threadId: string, runId: string) => Promise<void>;
  onSchedule: () => void;
  refreshStatus: () => void;
}) {
  const [items, setItems] = useState<TaskEvent[]>([]);
  const [threads, setThreads] = useState<ThreadDto[]>([]);
  const [schedules, setSchedules] = useState<ScheduleProjection[]>([]);
  const [offset, setOffset] = useState(0);
  const [next, setNext] = useState<number | null>(null);
  const [shown, setShown] = useState<string | null>(null);
  const [historyOffset, setHistoryOffset] = useState(0);
  const [checks, setChecks] = useState<Check[]>([]);
  const [executions, setExecutions] = useState<Execution[]>([]);
  const [epoch, setEpoch] = useState(0);
  const [editor, setEditor] = useState<{ event: TaskEvent | null; reminder: ScheduleProjection | null } | null>(null);
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const mutationKeys = useRef(new Map<string, string>());
  useEffect(() => {
    let current = true;
    if (editor) void listThreads().then(data => { if (current) setThreads(data); })
      .catch(reason => { if (current) setError(String(reason)); });
    return () => { current = false; };
  }, [editor]);

  const refresh = useCallback(async (signal: AbortSignal) => {
    try {
      const result = await getEvents(offset, signal);
      if (signal.aborted) return;
      setItems(result.events);
      setSchedules(result.schedules);
      setNext(result.next_offset);
      if (shown) {
        const [probes, runs] = await Promise.all([
          getChecks(shown, historyOffset, signal), getExecutions(shown, historyOffset, signal),
        ]);
        if (!signal.aborted) { setChecks(probes); setExecutions(runs); }
      }
    } catch (reason) {
      if (!signal.aborted) setError(String(reason));
    }
  }, [offset, shown, historyOffset, epoch]);
  useVisiblePoll(true, 5000, refresh);

  function updated() {
    setEpoch(value => value + 1);
    refreshStatus();
  }

  async function mutate(item: TaskEvent, operation: "pause" | "resume" | "cancel") {
    if (pending || !status?.enabled) return;
    if (operation === "cancel" && !window.confirm("取消未来委托？已派发的 Run 会继续。")) return;
    const signature = `${item.id}:${item.revision}:${operation}`;
    const key = mutationKeys.current.get(signature) ?? crypto.randomUUID();
    mutationKeys.current.set(signature, key);
    setPending(true);
    try {
      await changeEvent(item, operation, key);
      mutationKeys.current.delete(signature);
      setError("");
      updated();
    } catch (reason) {
      setError(String(reason));
    } finally {
      setPending(false);
    }
  }

  async function stop(run: string) {
    if (!window.confirm("取消已派发的本次 Run？已产生的副作用无法撤回。")) return;
    try { await cancelRun(run); updated(); } catch (reason) { setError(String(reason)); }
  }

  return (
    <section aria-label="后台委托列表">
      <p role="status">{status ? !status.enabled ? "后台委托未启用" : status.scheduler_running ? `调度运行中 · 心跳 ${showTime(status.last_tick)}` : "调度已停止" : "调度状态未知"}</p>
      {status?.enabled && !status.model_configured && <p>Agent 模型未配置，站内提醒和条件检查仍可运行。</p>}
      {status?.enabled && !status.job_status_available && <p>外部实验状态目录不可用。</p>}
      <button disabled={!status?.enabled} onClick={() => setEditor({ event: null, reminder: null })}>新建委托</button>
      {editor && <EventForm key={editor.event?.id ?? editor.reminder?.id ?? "new"}
        initial={editor.event} reminder={editor.reminder} timeZone={status?.timezone ?? "Asia/Shanghai"} threads={threads}
        enabled={!!status?.enabled} onSave={() => { setEditor(null); updated(); }} onClose={() => setEditor(null)} />}
      {error && <p role="alert">{error}</p>}
      {!items.length && <p>当前没有待办记录。</p>}
      {items.map(item => (
        <article className="always-on-card" key={item.id}>
          <strong>{item.title}</strong>
          <p>{labels[item.trigger.type]} · {states[item.status]} · 第 {item.revision} 版</p>
          <small>下次检查 {showTime(item.next_check_at)} · 最近检查 {showTime(item.last_checked_at)}</small>
          {item.expires_at && <p>截止 {showTime(item.expires_at)}</p>}
          {item.last_error_code && <p role="status">{item.last_error_code}</p>}
          {item.execution && (
            <p>本次执行 {states[item.execution.status]} {item.execution.last_error_code ?? ""}
              {item.execution.next_attempt_at && ` · 下次派发 ${showTime(item.execution.next_attempt_at)}`}
            </p>
          )}
          <div className="always-on-actions">
            <button onClick={() => { setShown(shown === item.id ? null : item.id); setHistoryOffset(0); setChecks([]); setExecutions([]); }}>委托详情</button>
            {["ACTIVE", "PAUSED"].includes(item.status) && <>
              <button disabled={!status?.enabled || pending} onClick={() => setEditor({ event: item, reminder: null })}>编辑</button>
              <button disabled={!status?.enabled || pending} onClick={() => void mutate(item, item.status === "PAUSED" ? "resume" : "pause")}>{item.status === "PAUSED" ? "恢复" : "暂停"}</button>
              <button disabled={!status?.enabled || pending} onClick={() => void mutate(item, "cancel")}>取消委托</button>
            </>}
          </div>
          {shown === item.id && <>
            {item.description && <p>{item.description}</p>}
            <p>委托 ID {item.id}{item.target_thread_id && ` · 目标会话 ${item.target_thread_id}`}</p>
            <pre>{JSON.stringify(item.trigger, null, 2)}</pre>
            <p>{item.action.type === "AGENT_RUN" ? item.action.instruction : item.action.text}</p>
            <h4>检查记录</h4>
            {checks.length ? <ul>{checks.map(row => <li key={row.id}>{showTime(row.checked_at)} · {row.reason_code}</li>)}</ul> : <p>本页暂无检查。</p>}
            <h4>执行记录</h4>
            {executions.map(run => (
              <p key={run.id}>{showTime(run.triggered_at)} · {states[run.status]} · {run.id}{" "}
                {run.run_id && run.action_snapshot.type === "AGENT_RUN" && <button onClick={() => {
                  if (run.run_id && run.action_snapshot.type === "AGENT_RUN") void onOpen(run.action_snapshot.target_thread_id, run.run_id).catch(reason => setError(String(reason)));
                }}>打开运行</button>}{" "}
                {run.run_id && ["RUNNING","WAITING_APPROVAL"].includes(run.status) && <button onClick={() => run.run_id && void stop(run.run_id)}>取消本次执行</button>}
              </p>
            ))}
            {historyOffset > 0 && <button onClick={() => setHistoryOffset(historyOffset - 20)}>上一页记录</button>}
            {(checks.length === 20 || executions.length === 20) && <button onClick={() => setHistoryOffset(historyOffset + 20)}>下一页记录</button>}
          </>}
        </article>
      ))}
      <h3>日程投影</h3>
      <button onClick={onSchedule}>打开日程管理</button>
      {schedules.map(item => (
        <p key={item.id}>{item.title} · {showTime(item.start_at)}{" "}
          <button disabled={!status?.enabled} onClick={() => setEditor({ event: null, reminder: item })}>创建提醒</button>
        </p>
      ))}
      <div className="always-on-actions">
        {offset > 0 && <button onClick={() => setOffset(Math.max(0, offset - 20))}>上一页</button>}
        {next !== null && <button onClick={() => setOffset(next)}>下一页</button>}
      </div>
    </section>
  );
}
