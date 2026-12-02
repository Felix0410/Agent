import { useRef, useState, type FormEvent, type ReactNode } from "react";
import { HttpError } from "../api";
import { writePlanner, type Progress, type TimeSlot } from "../api/planner";

export type Change = (path: string, body: object, method?: string) => Promise<boolean>;

export const labels: Record<string, string> = {
  OPEN: "待完成", DONE: "已完成", CANCELLED: "已取消", ACTIVE: "活跃", PAUSED: "暂停",
  COMPLETED: "已完成", VOID: "已撤回", PENDING: "待确认", ACCEPTED: "已接受", DISMISSED: "已忽略",
  EXPIRED: "已过期", DRAFT: "待审批草稿", APPLIED: "已应用", STALE: "已失效", FIXED: "固定",
  FLEXIBLE: "可调整", NORMAL: "普通", HIGH: "高", LOW: "低", ACTIVITY: "活动", METRIC: "数值",
  NOTE: "备注", WORK_ITEM: "待办建议", SCHEDULE: "日程建议", RUNNING: "处理中",
  SKIPPED: "已跳过", FAILED: "失败", SUCCEEDED: "成功",
};

export function showTime(value: string | null | undefined, timezone: string) {
  if (!value) return "—";
  return new Intl.DateTimeFormat("zh-CN", {
    timeZone: timezone, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZoneName: "short",
  }).format(new Date(value));
}

export function showSlot(slot: TimeSlot, timezone: string) {
  return [showTime(slot.start_at, timezone), slot.end_at && showTime(slot.end_at, timezone)]
    .filter(Boolean).join(" → ");
}

export function value(data: FormData, key: string) {
  return String(data.get(key) ?? "").trim();
}

export function optional(data: FormData, key: string) {
  return value(data, key) || null;
}

export function numeric(data: FormData, key: string) {
  const input = optional(data, key);
  return input === null ? null : Number(input);
}

export function DateTimeField({ name, title, initial, required = false }: {
  name: string; title: string; initial?: string | null; required?: boolean;
}) {
  return (
    <label>{title}
      <input name={name} defaultValue={initial ?? ""} placeholder="YYYY-MM-DDTHH:mm+08:00"
        required={required} maxLength={25} />
    </label>
  );
}

export function Form({ onSave, children, disabled, submit, className = "planner-form" }: {
  onSave: (data: FormData) => void; children: ReactNode; disabled: boolean; submit: string; className?: string;
}) {
  function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    onSave(new FormData(event.currentTarget));
  }
  return (
    <form className={className} onSubmit={send}>
      <fieldset disabled={disabled}>
        {children}
        <button type="submit">{submit}</button>
      </fieldset>
    </form>
  );
}

export function ProgressSummary({ progress, timezone, detail = false }: {
  progress: Progress; timezone: string; detail?: boolean;
}) {
  const percent = progress.ratio === null ? null : Intl.NumberFormat("zh-CN", { maximumFractionDigits: 1 }).format(progress.ratio);
  let summary: string;
  if (progress.type === "WEEKLY_COUNT") {
    summary = `本周 ${progress.actual_count}/${progress.target_count} 次`;
  } else if (progress.type === "METRIC") {
    summary = `${progress.baseline} → ${progress.latest ?? "暂无测量"} → ${progress.target} ${progress.unit}`;
  } else {
    summary = `里程碑 ${progress.completed_count}/${progress.total_count}，权重 ${progress.completed_weight}/${progress.total_weight}`;
  }
  return (
    <div className="planner-progress">
      <strong>{summary}</strong>
      {progress.has_records && percent !== null && (
        <div><progress max={100} value={progress.display_ratio ?? 0} /> {percent}%</div>
      )}
      {!progress.has_records && <p>暂无有效记录</p>}
      {progress.delta != null && <p>数值变化 {Number(progress.delta.toFixed(8))} {progress.unit}</p>}
      {detail && progress.weeks?.map((week) => (
        <small key={week.start_date} className="planner-detail">
          {week.start_date} 周 · {week.has_records ? `${week.actual_count} 次` : "暂无记录"}
        </small>
      ))}
      {detail && progress.trend && <MetricTrend points={progress.trend} timezone={timezone} />}
    </div>
  );
}

function MetricTrend({ points, timezone }: { points: NonNullable<Progress["trend"]>; timezone: string }) {
  if (points.length === 0) return null;
  const times = points.map((point) => Date.parse(point.occurred_at));
  const values = points.map((point) => point.metric_value);
  const low = Math.min(...values);
  const high = Math.max(...values);
  const first = Math.min(...times);
  const last = Math.max(...times);
  const coordinates = points.map((_, index) => ({
    x: first === last ? 120 : 10 + (times[index] - first) * 220 / (last - first),
    y: high === low ? 45 : 80 - (values[index] - low) * 70 / (high - low),
  }));
  return (
    <svg viewBox="0 0 240 90" className="planner-trend" role="img" aria-label="实际数值记录曲线">
      <polyline points={coordinates.map((point) => `${point.x},${point.y}`).join(" ")}
        fill="none" stroke="currentColor" strokeWidth="2" />
      {points.map((point, index) => (
        <circle key={point.id} cx={coordinates[index].x} cy={coordinates[index].y} r="3" fill="currentColor">
          <title>{showTime(point.occurred_at, timezone)} · {point.metric_value}</title>
        </circle>
      ))}
    </svg>
  );
}

export function usePlannerMutation(refresh: () => void) {
  const pending = useRef<{ signature: string; key: string } | null>(null);
  const locking = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function change(path: string, body: object, method = "POST") {
    if (locking.current) return false;
    locking.current = true;
    setBusy(true);
    setError("");
    // 连接中断后保留同一操作的键，可安全重试已提交但未收到的回执。
    const signature = JSON.stringify([path, method, body]);
    const key = pending.current?.signature === signature ? pending.current.key : crypto.randomUUID();
    pending.current = { signature, key };
    try {
      await writePlanner(path, body, key, method);
      pending.current = null;
      refresh();
      return true;
    } catch (error) {
      if (error instanceof HttpError && error.status >= 400 && error.status < 500) {
        pending.current = null;
        if (error.status === 409) refresh();
      }
      setError(error instanceof Error ? error.message : "保存失败");
      return false;
    } finally {
      locking.current = false;
      setBusy(false);
    }
  }
  return { change, busy, error };
}
