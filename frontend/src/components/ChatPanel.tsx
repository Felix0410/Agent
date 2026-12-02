import { useEffect, useRef, useState, type MouseEvent } from "react";
import { HttpError } from "../api";
import {
  getRun, cancelRun, isTerminal, listRuns, listThreads, startRun, subscribeRunEvents,
  type RunDto, type RunEvent, type ThreadDto,
} from "../api/runtime";
import RunStatus from "./RunStatus";
import { isTimelineEvent } from "./RunTimeline";

const observation = (runId = "") => ({ runId, events: [] as RunEvent[], preview: "", gap: false });

export default function ChatPanel({
  thread, onThreadUpdate, onRunFinished, workspaceOpen, onWorkspace, backgroundEpoch, focusedRun,
}: {
  thread: ThreadDto | null;
  onThreadUpdate: (thread: ThreadDto) => void;
  onRunFinished: () => void;
  workspaceOpen: boolean;
  onWorkspace: (event: MouseEvent<HTMLButtonElement>) => void;
  backgroundEpoch: number;
  focusedRun: RunDto | null;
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
  const scrollArea = useRef<HTMLDivElement>(null);
  const history = useRef<HTMLDivElement>(null);
  const followBottom = useRef(true);
  const composing = useRef(false);
  const [showJump, setShowJump] = useState(false);
  const refreshActive = useRef<() => void>(() => {});
  const focus = useRef(focusedRun);
  focus.current = focusedRun;

  useEffect(() => {
    if (!thread) return;
    let current = true;
    setLoading(true);
    listRuns(thread.id).then((data) => {
      if (!current) return;
      const pinned = focus.current;
      setRuns(pinned && !data.some(run => run.id === pinned.id) ? [pinned, ...data] : data);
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
    if (!thread || !backgroundEpoch || activeRun || sending) return;
    let current = true;
    void listRuns(thread.id).then(data => {
      if (!current) return;
      const pinned = focus.current;
      setRuns(pinned && !data.some(run => run.id === pinned.id) ? [pinned, ...data] : data);
    }).catch(() => { /* 自动刷新失败时继续保留当前聊天。 */ });
    return () => { current = false; };
  }, [thread?.id, backgroundEpoch, activeRun, sending]);

  useEffect(() => {
    if (!thread || focusedRun?.thread_id !== thread.id) return;
    // 通知可指向分页以外的旧 Run，保留同一聊天和原审批组件。
    setRuns(old => old.some(run => run.id === focusedRun.id) ? old : [focusedRun, ...old]);
    if (!isTerminal(focusedRun)) setActiveRun(focusedRun.id);
    const frame = requestAnimationFrame(() => {
      followBottom.current = false;
      document.getElementById(`run-${focusedRun.id}`)?.scrollIntoView({ block: "start" });
    });
    return () => cancelAnimationFrame(frame);
  }, [focusedRun, thread?.id]);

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

  const sendDisabled = !thread || loading || recovering || sending || !!activeRun || !message.trim();

  function jumpToBottom() {
    followBottom.current = true;
    const area = scrollArea.current;
    if (area) area.scrollTop = area.scrollHeight;
    setShowJump(false);
  }

  useEffect(() => {
    const area = scrollArea.current;
    const content = history.current;
    if (!area || !content) return;
    // 只跟随贴近底部的读者。流式文本和异步加载的审批、轨迹共用同一个观察器。
    const resize = new ResizeObserver(() => {
      if (followBottom.current) area.scrollTop = area.scrollHeight;
    });
    resize.observe(content);
    resize.observe(area);
    return () => resize.disconnect();
  }, []);

  return (
    <section aria-label="会话聊天" className="chat-panel">
      <div className="chat-viewport">
        <div
          className="chat-scroll"
          ref={scrollArea}
          role="region"
          tabIndex={0}
          aria-label="消息记录"
          onScroll={(event) => {
            const area = event.currentTarget;
            followBottom.current = area.scrollHeight - area.scrollTop - area.clientHeight < 96;
            setShowJump(!followBottom.current);
          }}
        >
          <div className="chat-history" ref={history}>
            {!thread && (
              <div className="empty-chat">
                <h2>开始一段对话</h2>
                <p>从会话导航新建或选择会话。</p>
              </div>
            )}
            {loading && <p className="chat-notice" role="status">正在加载历史…</p>}
            {!loading && thread && runs.length === 0 && (
              <div className="empty-chat">
                <h2>有什么可以帮你？</h2>
                <p>输入问题，或在工作区上传文件。</p>
              </div>
            )}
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
          </div>
        </div>
        {showJump && (
          <button className="jump-to-bottom" type="button" onClick={jumpToBottom}>
            ↓ 回到最新消息
          </button>
        )}
      </div>

      <div className="composer-dock">
        <div className="composer-inner">
          {recovering && <p role="alert">当前会话保留了中断时的状态，请新建会话继续。</p>}
          {observationStopped && (
            <p role="status">
              状态查询已暂停，后台状态以服务端为准。
              <button onClick={() => setReload((n) => n + 1)}>重新查询运行</button>
            </p>
          )}
          {error && <output role="alert">{error}</output>}
          <form className="composer" onSubmit={(event) => {
            event.preventDefault();
            if (sendDisabled) return;
            jumpToBottom();
            void send();
          }}>
            <textarea
              aria-label="会话消息"
              placeholder={thread ? "输入消息…" : "请先选择会话"}
              rows={2}
              maxLength={2000}
              value={message}
              disabled={!thread}
              onChange={(event) => setMessage(event.target.value)}
              onCompositionStart={() => { composing.current = true; }}
              onCompositionEnd={() => { composing.current = false; }}
              onKeyDown={(event) => {
                // 输入法确认候选词时也会发出 Enter，保持原输入法行为。
                if (event.key !== "Enter" || event.shiftKey || composing.current
                  || event.nativeEvent.isComposing || event.keyCode === 229) return;
                event.preventDefault();
                if (!sendDisabled) event.currentTarget.form?.requestSubmit();
              }}
            />
            <div className="composer-actions">
              <button type="button" aria-controls="workspace-panel" aria-expanded={workspaceOpen} onClick={onWorkspace}>
                打开文件工作区
              </button>
              <button className="primary-button" disabled={sendDisabled}>
                {sending ? "正在提交…" : activeRun ? "会话运行中" : "发送到会话"}
              </button>
            </div>
          </form>
          <p className="composer-hint">Enter 发送 · Shift+Enter 换行</p>
        </div>
      </div>
    </section>
  );
}
