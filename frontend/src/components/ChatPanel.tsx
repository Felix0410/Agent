import { useEffect, useRef, useState } from "react";
import { HttpError } from "../api";
import {
  getRun, cancelRun, isTerminal, listRuns, listThreads, startRun, subscribeRunEvents,
  type RunDto, type RunEvent, type ThreadDto,
} from "../api/runtime";
import RunStatus from "./RunStatus";
import { isTimelineEvent } from "./RunTimeline";

const observation = (runId = "") => ({ runId, events: [] as RunEvent[], preview: "", gap: false });

export default function ChatPanel({
  thread, onThreadUpdate, onRunFinished,
}: {
  thread: ThreadDto | null;
  onThreadUpdate: (thread: ThreadDto) => void;
  onRunFinished: () => void;
}) {
  const [runs, setRuns] = useState<RunDto[]>([]);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [sending, setSending] = useState(false);
  const [cancelPending, setCancelPending] = useState(false);
  const [activeRun, setActiveRun] = useState<string | null>(null);
  const [recovering, setRecovering] = useState(thread?.needs_recovery ?? false);
  const [trace, setTrace] = useState(observation);
  const [revision, setRevision] = useState(0);
  const [reload, setReload] = useState(0);
  const [observationStopped, setObservationStopped] = useState(false);
  const refreshActive = useRef<() => void>(() => {});

  useEffect(() => {
    if (!thread) return;
    let current = true;
    setLoading(true);
    listRuns(thread.id).then((data) => {
      if (!current) return;
      setRuns(data);
      setActiveRun(data.find((run) => !isTerminal(run))?.id ?? null);
      setError("");
    }).catch((reason) => {
      if (current) setError(String(reason));
    }).finally(() => {
      if (current) setLoading(false);
    });
    return () => { current = false; };
  }, [thread?.id]);

  useEffect(() => {
    if (!activeRun || !thread) return;
    const runId = activeRun;
    const threadId = thread.id;
    let current = true;
    let timer: ReturnType<typeof setTimeout>;
    let stopStream: (() => void) | undefined;
    let pending = false;
    let refreshAgain = false;
    let approval = false;
    let attempts = 0;
    setTrace(observation(runId));
    setObservationStopped(false);

    function recordGap() {
      setTrace((old) => old.runId === runId ? { ...old, events: [], preview: "", gap: true } : old);
    }

    function connect() {
      stopStream = subscribeRunEvents(runId, threadId, (event) => {
        if (!current) return;
        if (event.type === "stream_gap") {
          recordGap();
          void poll();
          return;
        }
        if (isTimelineEvent(event)) {
          setTrace((old) => {
            if (old.runId !== runId || old.gap || old.events.some((entry) => entry.event_id === event.event_id)) return old;
            return { ...old, events: [...old.events, event].slice(-80) };
          });
          void poll();
        } else if (event.type === "assistant_delta" && typeof event.payload.text === "string") {
          const text = event.payload.text;
          setTrace((old) => old.runId === runId && !old.gap
            ? { ...old, preview: old.preview + text }
            : old);
        }
      }, () => {
        if (!current || approval) return;
        recordGap();
        void poll();
      });
    }

    // 1. 单一在途 GET 负责权威状态，期间事件合并为一次补查。
    async function poll() {
      if (!current) return;
      if (pending) {
        refreshAgain = true;
        return;
      }
      clearTimeout(timer);
      pending = true;
      let terminal = false;
      try {
        const run = await getRun(runId);
        if (!current) return;
        setRuns((old) => old.some((record) => record.id === run.id)
          ? old.map((record) => record.id === run.id ? run : record)
          : [...old, run]);
        setRevision((n) => n + 1);
        terminal = isTerminal(run);
        if (terminal) {
          stopStream?.();
          onRunFinished();
          setCancelPending(false);
          // needs_recovery 取自 Thread 的服务端标志。
          try {
            const fresh = (await listThreads()).find((item) => item.id === threadId);
            if (current && fresh) {
              setRecovering(fresh.needs_recovery);
              onThreadUpdate(fresh);
            }
          } finally {
            if (current) setActiveRun(null);
          }
          return;
        }
        // 2. 等待审批时 GET 204 不视为异常；恢复后新订阅可回放最近事件。
        const waiting = run.execution_phase === "WAITING_APPROVAL" || run.execution_phase === "RESUME_QUEUED";
        if (waiting && !approval) {
          stopStream?.();
          stopStream = undefined;
        } else if (!waiting && (approval || !stopStream)) {
          if (approval) {
            setTrace((old) => ({ ...old, preview: "" }));
          }
          connect();
        }
        approval = waiting;
        if (waiting) attempts = 0;
        setError("");
      } catch (reason) {
        if (current) setError(String(reason));
      } finally {
        pending = false;
        if (current && !terminal) {
          if (++attempts >= 720) {
            stopStream?.();
            setObservationStopped(true);
          } else {
            const delay = refreshAgain ? 60 : approval ? 2500 : 1000;
            refreshAgain = false;
            timer = setTimeout(poll, delay);
          }
        }
      }
    }
    refreshActive.current = () => { void poll(); };
    void poll();
    return () => {
      current = false;
      clearTimeout(timer);
      stopStream?.();
      refreshActive.current = () => {};
    };
  }, [activeRun, thread?.id, reload]);

  async function send() {
    if (!thread || !message.trim() || sending || activeRun) return;
    setSending(true);
    setError("");
    try {
      const accepted = await startRun(thread.id, message);
      setActiveRun(accepted.run_id);
      setMessage("");
    } catch (reason) {
      setError(String(reason));
      if (reason instanceof HttpError && reason.code === "THREAD_REQUIRES_RECOVERY") {
        setRecovering(true);
      }
    } finally {
      setSending(false);
    }
  }

  async function cancelCurrent(runId: string) {
    setCancelPending(true);
    try {
      await cancelRun(runId);
    } catch (reason) {
      setError(String(reason));
    } finally {
      setCancelPending(false);
      refreshActive.current();
    }
  }

  return (
    <section aria-label="会话聊天">
      <h2>{thread ? `当前会话：${thread.title}` : "请选择会话"}</h2>
      {loading && <p>正在加载历史…</p>}
      {!loading && thread && runs.length === 0 && <p>此会话暂无运行记录。</p>}
      {runs.map((run) => (
        <RunStatus
          key={run.id}
          run={run}
          events={trace.runId === run.id ? trace.events : undefined}
          gap={trace.runId === run.id && trace.gap}
          preview={trace.runId === run.id ? trace.preview : undefined}
          revision={run.id === activeRun ? revision : 0}
          cancelPending={cancelPending}
          onCancel={run.id === activeRun ? () => cancelCurrent(run.id) : undefined}
        />
      ))}
      {recovering && <p role="alert">当前会话保留了中断时的状态，请新建会话继续。</p>}
      {observationStopped && (
        <p role="status">
          状态查询已暂停，后台状态以服务端为准。
          <button onClick={() => setReload((n) => n + 1)}>重新查询运行</button>
        </p>
      )}
      {error && <output role="alert">{error}</output>}
      <label>
        会话消息
        <textarea maxLength={2000} value={message} onChange={(event) => setMessage(event.target.value)} />
      </label>
      <button disabled={!thread || loading || recovering || sending || !!activeRun || !message.trim()} onClick={send}>
        {sending ? "正在提交…" : activeRun ? "会话已有活动运行" : "发送到会话"}
      </button>
    </section>
  );
}
