import { useCallback, useState } from "react";
import {
  readPlanner, type Goal, type GoalLog, type Milestone, type Page, type Plan, type Progress,
  type Status, type Tracking, type Work,
} from "../api/planner";
import {
  DateTimeField, Form, ProgressSummary, labels, numeric, optional, showTime,
  usePlannerMutation, value, type Change,
} from "./plannerFields";
import useVisiblePoll from "./useVisiblePoll";

function GoalForm({ goal, settings, busy, onSave }: {
  goal?: Goal; settings: Status; busy: boolean; onSave: (fields: object) => void;
}) {
  const [type, setType] = useState<Tracking["type"]>(goal?.tracking.type ?? "WEEKLY_COUNT");
  const prior = goal?.tracking;
  function save(data: FormData) {
    let tracking: Tracking;
    if (type === "WEEKLY_COUNT") {
      tracking = { type, target_count: Number(value(data, "target_count")), activity_label: value(data, "activity_label") };
    } else if (type === "METRIC") {
      tracking = {
        type, metric_name: value(data, "metric_name"), unit: value(data, "unit"),
        baseline: Number(value(data, "baseline")), target: Number(value(data, "target")),
        direction: value(data, "direction") as "INCREASE" | "DECREASE",
      };
    } else {
      tracking = { type };
    }
    onSave({
      title: value(data, "title"), description: value(data, "description"), category: value(data, "category"),
      start_date: value(data, "start_date"), target_date: optional(data, "target_date"),
      timezone: value(data, "timezone"), tracking,
    });
  }
  return (
    <Form disabled={busy || !settings.enabled} onSave={save} submit={goal ? "确认更新目标" : "确认创建目标"}>
      <label>目标名称<input name="title" maxLength={120} required defaultValue={goal?.title} /></label>
      <label>类别<select name="category" defaultValue={goal?.category ?? "FITNESS"}>
        <option value="FITNESS">健身</option><option value="STUDY">学习</option><option value="PROJECT">项目</option><option value="OTHER">其他</option>
      </select></label>
      <label>描述<textarea name="description" maxLength={1000} defaultValue={goal?.description} /></label>
      <label>开始日期<input type="date" name="start_date" required defaultValue={goal?.start_date ?? settings.local_date} /></label>
      <label>目标日期<input type="date" name="target_date" defaultValue={goal?.target_date ?? ""} /></label>
      <label>时区<input name="timezone" maxLength={80} required defaultValue={goal?.timezone ?? settings.timezone} /></label>
      <label>追踪方式<select value={type} onChange={(event) => setType(event.target.value as Tracking["type"])}>
        <option value="WEEKLY_COUNT">每周健身次数</option><option value="METRIC">数值变化</option><option value="MILESTONES">项目或学习里程碑</option>
      </select></label>
      {type === "WEEKLY_COUNT" && (
        <>
          <label>每周目标次数<input required name="target_count" type="number" min={1} max={50} defaultValue={prior?.type === "WEEKLY_COUNT" ? prior.target_count : 3} /></label>
          <label>活动名称<input required name="activity_label" maxLength={60} defaultValue={prior?.type === "WEEKLY_COUNT" ? prior.activity_label : "健身"} /></label>
        </>
      )}
      {type === "METRIC" && (
        <>
          <label>指标名称<input name="metric_name" required maxLength={60} defaultValue={prior?.type === "METRIC" ? prior.metric_name : ""} /></label>
          <label>单位<input name="unit" required maxLength={16} defaultValue={prior?.type === "METRIC" ? prior.unit : ""} /></label>
          <label>基线<input name="baseline" required type="number" step="any" defaultValue={prior?.type === "METRIC" ? prior.baseline : ""} /></label>
          <label>目标值<input name="target" required type="number" step="any" defaultValue={prior?.type === "METRIC" ? prior.target : ""} /></label>
          <label>方向<select name="direction" defaultValue={prior?.type === "METRIC" ? prior.direction : "INCREASE"}>
            <option value="INCREASE">增加</option><option value="DECREASE">减少</option>
          </select></label>
        </>
      )}
    </Form>
  );
}

function LogForm({ goal, old, done, busy, save }: {
  goal: Goal; old: GoalLog | null; done: Work[]; busy: boolean; save: (fields: object) => void;
}) {
  const [kind, setKind] = useState<GoalLog["kind"]>(old?.kind ?? (goal.tracking.type === "METRIC" ? "METRIC" : "ACTIVITY"));
  const [workId, setWorkId] = useState(old?.source_work_item_id ?? "");
  const unit = goal.tracking.type === "METRIC" ? goal.tracking.unit : null;
  function submit(data: FormData) {
    save({
      occurred_at: value(data, "occurred_at"), notes: value(data, "notes"),
      activity_count: kind === "ACTIVITY" ? (workId ? 1 : numeric(data, "activity_count")) : null,
      duration_minutes: kind === "ACTIVITY" ? numeric(data, "duration_minutes") : null,
      metric_value: kind === "METRIC" ? numeric(data, "metric_value") : null,
      unit: kind === "METRIC" ? unit : null,
      ...(old ? {} : { kind, source_work_item_id: kind === "ACTIVITY" ? workId || null : null }),
    });
  }
  return (
    <Form disabled={busy} onSave={submit} submit={old ? "确认修改记录" : "确认保存实际记录"}>
      <label>记录类型<select value={kind} disabled={!!old} onChange={(event) => setKind(event.target.value as GoalLog["kind"])}>
        <option value="ACTIVITY">活动打卡</option>
        {unit && <option value="METRIC">数值记录</option>}
        <option value="NOTE">备注</option>
      </select></label>
      <DateTimeField name="occurred_at" title={`实际发生时间（${goal.timezone}，含偏移）`}
        initial={old?.occurred_at ?? new Date().toISOString().replace(/\.\d{3}Z$/, "Z")} required />
      {kind === "ACTIVITY" && (
        <>
          {!old && <label>关联已完成待办<select value={workId} onChange={(event) => setWorkId(event.target.value)}>
            <option value="">无</option>
            {done.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}
          </select></label>}
          {workId ? <p>关联待办计一次活动。</p> : <label>实际次数<input name="activity_count" required type="number" min={1} max={20} defaultValue={old?.activity_count ?? 1} /></label>}
          <label>实际分钟<input name="duration_minutes" type="number" min={1} max={1440} defaultValue={old?.duration_minutes ?? ""} /></label>
        </>
      )}
      {kind === "METRIC" && <label>实际数值（{unit}）<input name="metric_value" required type="number" step="any" defaultValue={old?.metric_value ?? ""} /></label>}
      <label>备注<textarea name="notes" maxLength={1000} defaultValue={old?.notes} /></label>
    </Form>
  );
}

function Milestones({ goal, items, change, busy, enabled }: {
  goal: Goal; items: Milestone[]; change: Change; busy: boolean; enabled: boolean;
}) {
  const [editor, setEditor] = useState<Milestone | "new" | null>(null);
  const old = editor === "new" ? null : editor;
  return (
    <section>
      <h3>里程碑</h3>
      <button type="button" disabled={!enabled || busy} onClick={() => setEditor(editor ? null : "new")}>{editor ? "关闭里程碑表单" : "新增里程碑"}</button>
      {editor && (
        <Form key={old?.id ?? "new"} disabled={busy || !enabled} submit="确认保存里程碑" onSave={async (data) => {
          const fields = { title: value(data, "title"), target_date: optional(data, "target_date"), weight: Number(value(data, "weight")) };
          const ok = old
            ? await change(`/milestones/${old.id}`, { ...fields, expected_revision: old.revision, status: value(data, "status") }, "PATCH")
            : await change(`/goals/${goal.id}/milestones`, fields);
          if (ok) setEditor(null);
        }}>
          <label>标题<input name="title" required maxLength={120} defaultValue={old?.title} /></label>
          <label>日期<input name="target_date" type="date" defaultValue={old?.target_date ?? ""} /></label>
          <label>权重<input name="weight" type="number" min={1} max={100} required defaultValue={old?.weight ?? 1} /></label>
          {old && <label>状态<select name="status" defaultValue={old.status}>
            {["OPEN", "DONE", "CANCELLED"].map((status) => <option key={status} value={status}>{labels[status]}</option>)}
          </select></label>}
        </Form>
      )}
      {items.length === 0 && <p>暂无里程碑。</p>}
      {items.map((item) => (
        <div className="planner-card" key={item.id}>
          <strong>{item.title}</strong>
          <p>{labels[item.status]} · 权重 {item.weight}{item.target_date && ` · ${item.target_date}`}</p>
          <button type="button" disabled={!enabled || busy} onClick={() => setEditor(item)}>编辑里程碑</button>
        </div>
      ))}
    </section>
  );
}

type Detail = { goal: Goal; progress: Progress; milestones: Page<Milestone>; logs: Page<GoalLog>; open: Work[]; done: Work[]; plans: Plan[] };

export default function GoalPanel({ settings, epoch, refresh }: { settings: Status; epoch: number; refresh: () => void }) {
  const [goals, setGoals] = useState<Page<Goal> | null>(null);
  const [goalId, setGoalId] = useState("");
  const [detail, setDetail] = useState<Detail | null>(null);
  const [editor, setEditor] = useState<"new" | Goal | null>(null);
  const [log, setLog] = useState<GoalLog | "new" | null>(null);
  const [loadError, setLoadError] = useState("");
  const [days, setDays] = useState(30);
  const [offset, setOffset] = useState(0);
  const [logOffset, setLogOffset] = useState(0);
  const [milestoneOffset, setMilestoneOffset] = useState(0);
  const { change, busy, error } = usePlannerMutation(refresh);
  const fetchGoals = useCallback(async (signal: AbortSignal) => {
    try {
      const result = await readPlanner<Page<Goal>>(`/goals?offset=${offset}`, signal);
      if (!signal.aborted) setGoals(result);
    } catch (error) {
      if (!signal.aborted) setLoadError((error as Error).message);
    }
  }, [epoch, offset]);
  const fetchDetail = useCallback(async (signal: AbortSignal) => {
    try {
      const prefix = `/goals/${goalId}`;
      const [goal, progress, milestones, logs, open, done, plans] = await Promise.all([
        readPlanner<Goal>(prefix, signal),
        readPlanner<Progress>(`${prefix}/progress?trend_days=${days}`, signal),
        readPlanner<Page<Milestone>>(`${prefix}/milestones?offset=${milestoneOffset}`, signal),
        readPlanner<Page<GoalLog>>(`${prefix}/logs?offset=${logOffset}`, signal),
        readPlanner<Page<Work>>(`/work-items?goal_id=${goalId}&status=OPEN`, signal),
        readPlanner<Page<Work>>(`/work-items?goal_id=${goalId}&status=DONE&limit=50`, signal),
        readPlanner<Page<Plan>>(`/plans?goal_id=${goalId}&limit=20`, signal),
      ]);
      if (!signal.aborted) {
        setDetail({ goal, progress, milestones, logs, open: open.items, done: done.items, plans: plans.items });
        setLoadError("");
      }
    } catch (error) {
      if (!signal.aborted) setLoadError((error as Error).message);
    }
  }, [days, epoch, goalId, logOffset, milestoneOffset]);
  useVisiblePoll(true, 5000, fetchGoals);
  useVisiblePoll(!!goalId, 5000, fetchDetail);

  function selectGoal(id: string) {
    setGoalId(id);
    setDetail(null);
    setEditor(null);
    setLog(null);
    setLogOffset(0);
    setMilestoneOffset(0);
  }

  const goal = detail?.goal;
  return (
    <section className="planner-panel" aria-label="长期目标">
      {!settings.enabled && <p>个人规划已关闭。仍可查看目标与撤回记录。</p>}
      {(error || loadError) && <p role="alert">{error || loadError}</p>}
      <div className="planner-actions">
        <button type="button" disabled={busy || !settings.enabled} onClick={() => setEditor(editor === "new" ? null : "new")}>新建长期目标</button>
        {offset > 0 && <button type="button" onClick={() => setOffset(Math.max(0, offset - 20))}>上一页</button>}
        {goals?.next_offset != null && <button type="button" onClick={() => setOffset(goals.next_offset!)}>下一页</button>}
      </div>
      {editor === "new" && <GoalForm settings={settings} busy={busy} onSave={async (fields) => {
        if (await change("/goals", fields)) setEditor(null);
      }} />}
      <label>目标<select value={goalId} onChange={(e) => selectGoal(e.target.value)}>
        <option value="">选择目标</option>
        {goals?.items.map((item) => <option value={item.id} key={item.id}>{item.title} · {labels[item.status]}</option>)}
        {goal && !goals?.items.some((item) => item.id === goal.id) && <option value={goal.id}>{goal.title}</option>}
      </select></label>
      {goal && detail && (
        <>
          <div className="planner-card">
            <h3>{goal.title}</h3>
            <p>{labels[goal.status]} · {goal.timezone} · {goal.start_date}{goal.target_date && ` → ${goal.target_date}`}</p>
            {goal.description && <p>{goal.description}</p>}
            <ProgressSummary progress={detail.progress} timezone={goal.timezone} detail />
            {goal.tracking.type === "METRIC" && <label>数值曲线范围<select value={days} onChange={(event) => setDays(Number(event.target.value))}>
              <option value={30}>最近 30 天</option><option value={90}>最近 90 天</option>
            </select></label>}
            <button type="button" disabled={!settings.enabled || busy} onClick={() => setEditor(editor && editor !== "new" ? null : goal)}>编辑目标</button>
            <Form key={goal.revision} disabled={busy || !settings.enabled} submit="确认目标状态" onSave={(data) => {
              void change(`/goals/${goal.id}/status`, { status: value(data, "status"), expected_revision: goal.revision });
            }}>
              <label>状态<select name="status" defaultValue={goal.status}>
                {["ACTIVE", "PAUSED", "COMPLETED", "CANCELLED"].map((status) => <option key={status} value={status}>{labels[status]}</option>)}
              </select></label>
            </Form>
          </div>
          {editor && editor !== "new" && <GoalForm key={editor.id} goal={editor} settings={settings} busy={busy} onSave={async (fields) => {
            if (await change(`/goals/${editor.id}`, { ...fields, expected_revision: editor.revision }, "PATCH")) setEditor(null);
          }} />}
          <section>
            <h3>实际记录</h3>
            <button type="button" disabled={!settings.enabled || busy} onClick={() => setLog(log ? null : "new")}>{log ? "关闭记录表单" : "新增实际记录"}</button>
            {log && <LogForm key={log === "new" ? "new" : log.id} goal={goal} old={log === "new" ? null : log}
              done={detail.done} busy={busy || !settings.enabled} save={async (fields) => {
                const ok = log === "new"
                  ? await change(`/goals/${goal.id}/logs`, fields)
                  : await change(`/logs/${log.id}`, { ...fields, expected_revision: log.revision }, "PATCH");
                if (ok) setLog(null);
              }} />}
            {detail.logs.items.length === 0 && <p>暂无记录。</p>}
            {detail.logs.items.map((item) => (
              <div className="planner-card" key={item.id}>
                <p>{showTime(item.occurred_at, goal.timezone)} · {labels[item.kind]} · {labels[item.status]}</p>
                {item.kind === "ACTIVITY" && <p>{item.activity_count} 次{item.duration_minutes && ` · ${item.duration_minutes} 分钟`}</p>}
                {item.kind === "METRIC" && <p>{item.metric_value} {item.unit}</p>}
                {item.notes && <p>{item.notes}</p>}
                {item.status !== "VOID" && <div className="planner-actions">
                  <button type="button" disabled={!settings.enabled || busy} onClick={() => setLog(item)}>编辑记录</button>
                  <button type="button" disabled={busy} onClick={() => {
                    if (window.confirm("确认撤回记录并重新计算进度？")) void change(`/logs/${item.id}/void`, { expected_revision: item.revision });
                  }}>撤回记录</button>
                </div>}
              </div>
            ))}
            <div className="planner-actions">
              {logOffset > 0 && <button type="button" onClick={() => setLogOffset(Math.max(0, logOffset - 20))}>上一页记录</button>}
              {detail.logs.next_offset != null && <button type="button" onClick={() => setLogOffset(detail.logs.next_offset!)}>下一页记录</button>}
            </div>
          </section>
          <Milestones key={goal.id} goal={goal} items={detail.milestones.items} change={change} busy={busy} enabled={settings.enabled} />
          <div className="planner-actions">
            {milestoneOffset > 0 && <button type="button" onClick={() => setMilestoneOffset(Math.max(0, milestoneOffset - 20))}>上一页里程碑</button>}
            {detail.milestones.next_offset != null && <button type="button" onClick={() => setMilestoneOffset(detail.milestones.next_offset!)}>下一页里程碑</button>}
          </div>
          <section><h3>关联待办</h3>{detail.open.length ? <ul>{detail.open.map((item) => <li key={item.id}>{item.title}</li>)}</ul> : <p>暂无待完成事项。</p>}</section>
          <section><h3>关联计划</h3>{detail.plans.length ? <ul>{detail.plans.map((plan) =>
            <li key={plan.id}>{plan.scope_from} → {plan.scope_to} · {labels[plan.status]} {plan.reason}</li>
          )}</ul> : <p>暂无关联计划。</p>}</section>
        </>
      )}
    </section>
  );
}
