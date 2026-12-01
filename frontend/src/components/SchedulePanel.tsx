import { useEffect, useRef, useState } from "react";
import {
  cancelSchedule, listSchedules, personalStatus, writeSchedule,
  type PersonalStatus, type ScheduleDraft, type ScheduleEvent, type SchedulePage,
} from "../api/personal";

const addDays = (day: string, count: number) => {
  const value = new Date(`${day}T00:00:00Z`);
  value.setUTCDate(value.getUTCDate() + count);
  return value.toISOString().slice(0, 10);
};

export default function SchedulePanel({ refreshKey }: { refreshKey: number }) {
  const [status, setStatus] = useState<PersonalStatus | null>(null);
  const [range, setRange] = useState({ from: "", to: "" });
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<SchedulePage | null>(null);
  const [edit, setEdit] = useState<ScheduleEvent>();
  const [draft, setDraft] = useState<ScheduleDraft | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [version, setVersion] = useState(0);
  const submission = useRef({ payload: "", key: "" });

  useEffect(() => {
    let live = true;
    personalStatus().then((result) => {
      if (!live) return;
      setStatus(result);
      setRange({ from: result.local_date, to: addDays(result.local_date, 6) });
    }).catch((reason) => { if (live) setError(String(reason)); });
    return () => { live = false; };
  }, []);

  useEffect(() => {
    if (!status?.enabled || !range.from || !range.to) return;
    let live = true;
    setPage(null);
    setLoading(true);
    listSchedules(range.from, range.to, offset).then((result) => {
      if (live) {
        setPage(result);
        setStatus(result);
      }
    }).catch((reason) => { if (live) setError(String(reason)); })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [status?.enabled, range, offset, version, refreshKey]);

  function changeRange(from: string, to: string) {
    setError("");
    setOffset(0);
    setRange({ from, to });
  }

  function openForm(event?: ScheduleEvent) {
    setEdit(event);
    setError("");
    submission.current = { payload: "", key: "" };
    setDraft(event
      ? { title: event.title, description: event.description, start_at: event.start_at, end_at: event.end_at, timezone: event.timezone }
      : { title: "", description: "", start_at: "", end_at: null, timezone: status!.timezone });
  }

  async function submit(event?: ScheduleEvent) {
    if (busy || (!event && !draft)) return;
    const data = JSON.stringify(event ? ["cancel", event.id, event.revision] : ["save", edit?.id, edit?.revision, draft]);
    // 同一表单在网络故障后重试保留提交标识，修改字段时使用新标识。
    if (submission.current.payload !== data) {
      submission.current = { payload: data, key: crypto.randomUUID() };
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = event
        ? await cancelSchedule(event, submission.current.key)
        : await writeSchedule(draft!, submission.current.key, edit);
      setDraft(null);
      setNotice(result.conflicts.length
        ? `已保存，与以下日程重叠：${result.conflicts.map((item) => item.title).join("、")}`
        : event ? "已取消日程。" : "已保存日程。");
      submission.current = { payload: "", key: "" };
      setVersion((value) => value + 1);
    } catch (reason) {
      setError(String(reason));
    } finally {
      setBusy(false);
    }
  }

  function localTime(value: string, zone: string) {
    return new Intl.DateTimeFormat("zh-CN", {
      timeZone: zone, dateStyle: "short", timeStyle: "short",
    }).format(new Date(value));
  }

  return (
    <section aria-label="个人日程">
      {error && <output role="alert">{error}</output>}
      {notice && <output role="status">{notice}</output>}
      {!status && !error && <p role="status">正在读取日程设置…</p>}
      {status && !status.enabled && <p>日程未启用。可在本机配置 PERSONAL_ENABLED。</p>}
      {status?.enabled && (
        <>
          <p>日程时区 {status.timezone}</p>
          <div className="button-row">
            <button onClick={() => changeRange(status.local_date, status.local_date)}>今日</button>
            <button onClick={() => changeRange(status.tomorrow_date, status.tomorrow_date)}>明日</button>
            <button onClick={() => changeRange(status.local_date, addDays(status.local_date, 6))}>未来 7 天</button>
            <button onClick={() => { setError(""); setVersion((value) => value + 1); }}>刷新</button>
          </div>
          <label>起始日期<input type="date" value={range.from} onChange={(e) => changeRange(e.target.value, range.to)} /></label>
          <label>截止日期<input type="date" value={range.to} onChange={(e) => changeRange(range.from, e.target.value)} /></label>
          <button className="primary-button" disabled={busy} onClick={() => openForm()}>新建日程</button>
          {draft && (
            <form onSubmit={(event) => { event.preventDefault(); void submit(); }}>
              <fieldset disabled={busy}>
                <legend>{edit ? "修改日程" : "新建日程"}</legend>
                <label>标题<input required maxLength={120} value={draft.title} onChange={(e) => setDraft({ ...draft, title: e.target.value })} /></label>
                <label>描述<textarea maxLength={1000} value={draft.description} onChange={(e) => setDraft({ ...draft, description: e.target.value })} /></label>
                <label>开始时间<input required maxLength={25} placeholder="2026-12-01T15:00+08:00" value={draft.start_at} onChange={(e) => setDraft({ ...draft, start_at: e.target.value })} /></label>
                <label>结束时间（可选）<input maxLength={25} placeholder="含时区偏移" value={draft.end_at ?? ""} onChange={(e) => setDraft({ ...draft, end_at: e.target.value || null })} /></label>
                <label>事件时区<input required maxLength={80} value={draft.timezone} onChange={(e) => setDraft({ ...draft, timezone: e.target.value })} /></label>
                <button className="primary-button">确认保存</button>
                <button type="button" onClick={() => setDraft(null)}>关闭表单</button>
              </fieldset>
            </form>
          )}
          {loading && <p role="status">正在读取日程…</p>}
          {page?.events.length === 0 && <p>这段时间没有登记日程。</p>}
          {page?.events.map((event) => (
            <article className="schedule-event" key={event.id}>
              <strong>{event.title}</strong>
              <p>{localTime(event.start_at, event.timezone)}{event.end_at && ` – ${localTime(event.end_at, event.timezone)}`} · {event.timezone} · 第 {event.revision} 版</p>
              {event.description && <p>{event.description}</p>}
              <div className="button-row">
                <button disabled={busy} onClick={() => openForm(event)}>修改</button>
                <button disabled={busy} onClick={() => {
                  if (window.confirm(`取消「${event.title}」？`)) void submit(event);
                }}>取消日程</button>
              </div>
            </article>
          ))}
          <div className="button-row">
            {offset > 0 && <button onClick={() => setOffset(Math.max(0, offset - 20))}>上一页</button>}
            {page?.next_offset != null && <button onClick={() => setOffset(page.next_offset!)}>下一页</button>}
          </div>
        </>
      )}
    </section>
  );
}
