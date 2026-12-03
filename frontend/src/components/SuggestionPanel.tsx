import { useCallback, useState } from "react";
import { readPlanner, type Goal, type Job, type Page, type Status, type Suggestion } from "../api/planner";
import { DateTimeField, Form, labels, numeric, optional, showTime, usePlannerMutation, value } from "./plannerFields";
import useVisiblePoll from "./useVisiblePoll";

export default function SuggestionPanel({ settings, epoch, refresh, onSource }: {
  settings: Status; epoch: number; refresh: () => void;
  onSource: (thread: string, run: string) => void;
}) {
  const [page, setPage] = useState<Page<Suggestion> | null>(null);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [goals, setGoals] = useState<Goal[]>([]);
  const [status, setStatus] = useState("PENDING");
  const [offset, setOffset] = useState(0);
  const [editing, setEditing] = useState<{ item: Suggestion; target: "WORK_ITEM" | "SCHEDULE" } | null>(null);
  const [loadError, setLoadError] = useState("");
  const { change, busy, error } = usePlannerMutation(refresh);
  const load = useCallback(async (signal: AbortSignal) => {
    try {
      const [suggestions, discovery, allGoals] = await Promise.all([
        readPlanner<Page<Suggestion>>(`/suggestions?status=${status}&offset=${offset}`, signal),
        readPlanner<Page<Job>>("/discovery/jobs?limit=10", signal),
        readPlanner<Page<Goal>>("/goals?status=ACTIVE&limit=50", signal),
      ]);
      if (signal.aborted) return;
      setPage(suggestions);
      setJobs(discovery.items);
      setGoals(allGoals.items);
      setLoadError("");
    } catch (error) {
      if (!signal.aborted) setLoadError((error as Error).message);
    }
  }, [epoch, offset, status]);
  useVisiblePoll(true, 4000, load);

  async function accept(data: FormData) {
    if (!editing) return;
    const { item, target } = editing;
    const fields = {
      title: value(data, "title"),
      description: value(data, "description"),
      ...(target === "WORK_ITEM" ? {
        due_at: optional(data, "due_at"), estimated_minutes: numeric(data, "estimated_minutes"),
        goal_id: optional(data, "goal_id"),
      } : {
        start_at: value(data, "start_at"), end_at: optional(data, "end_at"),
        timezone: item.proposed_timezone ?? settings.timezone,
      }),
    };
    if (await change(`/suggestions/${item.id}/accept`, { expected_revision: item.revision, target, fields })) {
      setEditing(null);
    }
  }

  return (
    <section className="planner-panel" aria-label="建议箱">
      <p>启用发现后，符合线索的新对话会把当轮原话和时间发给当前主模型进行额外提取。建议需确认后才登记。</p>
      <p>{settings.discovery_enabled ? "主动发现已启用" : "主动发现已关闭"}{!settings.model_available && " · 主模型未配置"}</p>
      {(!settings.discovery_allowed && !settings.discovery_enabled) && <p>服务配置未开放主动发现。仍可查看、忽略或清除已保存的建议。</p>}
      <div className="planner-actions">
        <button type="button" disabled={busy || (!settings.discovery_allowed && !settings.discovery_consent)} onClick={() => {
          const enabled = !settings.discovery_consent;
          if (!enabled || window.confirm("同意将符合线索的新对话原话发送给当前主模型作额外提取？")) {
            void change("/discovery/preference", { enabled, expected_revision: settings.discovery_revision }, "PATCH");
          }
        }}>{settings.discovery_consent ? "撤销发现同意" : "同意并启用发现"}</button>
        <button type="button" disabled={busy} onClick={() => {
          if (window.confirm("清除未接受建议与保存的原话片段？")) void change("/suggestions/clear", {});
        }}>清除未接受建议</button>
      </div>
      {(error || loadError) && <p role="alert">{error || loadError}</p>}
      <label>建议状态<select value={status} onChange={(event) => {
        setStatus(event.target.value);
        setOffset(0);
      }}>
        {["PENDING", "ACCEPTED", "DISMISSED", "EXPIRED"].map((item) => <option key={item} value={item}>{labels[item]}</option>)}
      </select></label>
      {page?.items.length === 0 && <p>暂无匹配建议。</p>}
      {page?.items.map((item) => (
        <article className="planner-card" key={item.id}>
          <h3>{item.title}</h3>
          <p>{labels[item.kind]} · {labels[item.status]}</p>
          {item.source_quote && <blockquote>{item.source_quote}</blockquote>}
          {item.source_quote && <button type="button" onClick={() => onSource(item.source_thread_id, item.source_run_id)}>查看来源对话</button>}
          {item.description && <p>{item.description}</p>}
          {item.proposed_due && <p>建议截止 {showTime(item.proposed_due, settings.timezone)}</p>}
          {item.proposed_start && <p>建议开始 {showTime(item.proposed_start, item.proposed_timezone ?? settings.timezone)}</p>}
          {item.status === "PENDING" && (
            <div className="planner-actions">
              <button type="button" disabled={!settings.enabled || busy} onClick={() => setEditing({ item, target: "WORK_ITEM" })}>编辑后登记待办</button>
              {item.kind === "SCHEDULE" && <button type="button" disabled={!settings.enabled || busy} onClick={() => setEditing({ item, target: "SCHEDULE" })}>编辑后加入日程</button>}
              <button type="button" disabled={busy} onClick={() => void change(`/suggestions/${item.id}/dismiss`, { expected_revision: item.revision })}>忽略</button>
            </div>
          )}
          {editing?.item.id === item.id && (
            <Form key={editing.target} disabled={busy || !settings.enabled} onSave={accept}
              submit={editing.target === "SCHEDULE" ? "确认加入日程" : "确认登记待办"}>
              <label>标题<input name="title" maxLength={120} required defaultValue={item.title} /></label>
              <label>描述<textarea name="description" maxLength={1000} defaultValue={item.description} /></label>
              {editing.target === "SCHEDULE" ? (
                <>
                  <DateTimeField name="start_at" title="开始（含偏移）" initial={item.proposed_start} required />
                  <DateTimeField name="end_at" title="结束（含偏移）" initial={item.proposed_end} />
                </>
              ) : (
                <>
                  <DateTimeField name="due_at" title="截止（含偏移）" initial={item.proposed_due} />
                  <label>预计分钟<input type="number" name="estimated_minutes" min={5} max={240} defaultValue={item.estimated_minutes ?? ""} /></label>
                  <label>关联目标<select name="goal_id" defaultValue={item.goal_id ?? ""}>
                    <option value="">无</option>
                    {goals.map((goal) => <option key={goal.id} value={goal.id}>{goal.title}</option>)}
                  </select></label>
                </>
              )}
              <button type="button" onClick={() => setEditing(null)}>关闭表单</button>
            </Form>
          )}
        </article>
      ))}
      <div className="planner-actions">
        {offset > 0 && <button type="button" onClick={() => setOffset(Math.max(0, offset - 20))}>上一页</button>}
        {page?.next_offset != null && <button type="button" onClick={() => setOffset(page.next_offset!)}>下一页</button>}
      </div>
      {jobs.length > 0 && (
        <details><summary>最近发现记录</summary>
          {jobs.map((job) => (
            <div className="planner-card" key={job.run_id}>
              {labels[job.status] ?? job.status} {job.error_code ?? ""}
              {job.status === "FAILED" && job.attempts < 2 && settings.discovery_enabled && settings.model_available &&
                <button type="button" disabled={busy} onClick={() => void change(`/discovery/jobs/${job.run_id}/retry`, {})}>重试</button>}
            </div>
          ))}
        </details>
      )}
    </section>
  );
}
