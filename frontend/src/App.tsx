import { useCallback, useEffect, useRef, useState } from "react";
import { getStatus, type State } from "./api/always_on";
import { getRun, listThreads, type RunDto, type ThreadDto } from "./api/runtime";
import CapabilityPanel from "./components/CapabilityPanel";
import ChatPanel from "./components/ChatPanel";
import DebugPanel from "./components/DebugPanel";
import FilesPanel from "./components/FilesPanel";
import HistoryPermissionPanel from "./components/HistoryPermissionPanel";
import SchedulePanel from "./components/SchedulePanel";
import MemoryPanel from "./components/MemoryPanel";
import ThreadList from "./components/ThreadList";
import EventInboxPanel from "./components/EventInboxPanel";
import NotificationPanel from "./components/NotificationPanel";
import { readPlanner, type Status as PlannerStatus } from "./api/planner";
import PersonalContextPanel from "./components/PersonalContextPanel";
import SuggestionPanel from "./components/SuggestionPanel";
import GoalPanel from "./components/GoalPanel";
import PlanningPanel from "./components/PlanningPanel";
import WorkItemsPanel from "./components/WorkItemsPanel";
import useVisiblePoll from "./components/useVisiblePoll";

const panelTitles = {
  schedule: "日程",
  files: "工作区",
  tools: "工具与 Skills",
  debug: "服务调试",
  events: "事件箱",
  notifications: "消息中心",
  personal: "个人管理",
};

type Panel = keyof typeof panelTitles;

export default function App() {
  const [selectedThread, setSelectedThread] = useState<ThreadDto | null>(null);
  const [threadEpoch, setThreadEpoch] = useState(0);
  const [fileEpoch, setFileEpoch] = useState(0);
  const [backgroundEpoch, setBackgroundEpoch] = useState(0);
  const [alwaysOn, setAlwaysOn] = useState<State | null>(null);
  const [statusEpoch, setStatusEpoch] = useState(0);
  const [planner, setPlanner] = useState<PlannerStatus | null>(null);
  const [plannerError, setPlannerError] = useState("");
  const [personalTab, setPersonalTab] = useState<"overview" | "suggestions" | "goals" | "planning" | "memory" | "history">("overview");
  const [eventTab, setEventTab] = useState<"automation" | "work">("automation");
  const [unread, setUnread] = useState(0);
  const [focusedRun, setFocusedRun] = useState<RunDto | null>(null);
  const lastExecution = useRef<string | null>(null);
  const selectionVersion = useRef(0);

  const refreshStatus = useCallback(async (signal: AbortSignal) => {
    try {
      const result = await getStatus(signal);
      if (signal.aborted) return;
      setAlwaysOn(result);
      setUnread(result.unread_count);
      if (lastExecution.current !== result.latest_execution_at) {
        lastExecution.current = result.latest_execution_at;
        setThreadEpoch(old => old + 1);
        setBackgroundEpoch(old => old + 1);
      }
    } catch {
      if (!signal.aborted) setAlwaysOn(null);
    }
  }, [statusEpoch]);
  useVisiblePoll(true, 10000, refreshStatus);

  const refreshPlanner = useCallback(() => setFileEpoch((old) => old + 1), []);
  const loadPlanner = useCallback(async (signal: AbortSignal) => {
    try {
      const settings = await readPlanner<PlannerStatus>("/status", signal);
      if (!signal.aborted) {
        setPlanner(settings);
        setPlannerError("");
      }
    } catch (error) {
      if (!signal.aborted) setPlannerError((error as Error).message);
    }
  }, [fileEpoch]);

  function selectThread(thread: ThreadDto) {
    ++selectionVersion.current;
    setFocusedRun(null);
    setSelectedThread(thread);
    // 只保留会话身份，用户消息与模型凭据不写进浏览器存储。
    try {
      localStorage.setItem("minideerflow.thread", thread.id);
    } catch {
      /* 隐私模式不妨碍使用 */
    }
  }

  function updateThread(thread: ThreadDto) {
    setSelectedThread((old) => (old?.id === thread.id ? thread : old));
    setThreadEpoch((old) => old + 1);
  }

  useEffect(() => {
    let live = true;
    const version = selectionVersion.current;
    let saved: string | null = null;
    try {
      saved = localStorage.getItem("minideerflow.thread");
    } catch {
      return;
    }
    if (saved) {
      // 刷新后用后端真实列表恢复选择，不凭本地 ID 编造一个会话。
      listThreads()
        .then((threads) => {
          if (!live || version !== selectionVersion.current) return;
          const thread = threads.find((item) => item.id === saved);
          if (thread) setSelectedThread(thread);
        })
        .catch(() => {
          /* ThreadList 独立展示列表加载错误 */
        });
    }
    return () => {
      live = false;
    };
  }, []);
  const [panel, setPanel] = useState<Panel | null>(null);
  useVisiblePoll(panel === "personal" || (panel === "events" && eventTab === "work"), 5000, loadPlanner);
  const [sidebar, setSidebar] = useState(false);
  const [layout, setLayout] = useState(() => ({ narrow: window.innerWidth < 1024, mobile: window.innerWidth < 700 }));
  const panelTrigger = useRef<HTMLElement | null>(null);
  const sidebarTrigger = useRef<HTMLButtonElement>(null);
  const panelHeading = useRef<HTMLHeadingElement>(null);
  const sidebarHeading = useRef<HTMLDivElement>(null);

  useEffect(() => {
    function resize() {
      setLayout({ narrow: window.innerWidth < 1024, mobile: window.innerWidth < 700 });
    }
    window.addEventListener("resize", resize);
    return () => window.removeEventListener("resize", resize);
  }, []);

  const sidebarDrawer = layout.mobile && sidebar && !panel;
  const panelDrawer = layout.narrow && panel !== null;

  function closePanel() {
    setPanel(null);
    requestAnimationFrame(() => {
      const trigger = panelTrigger.current;
      if (trigger?.getClientRects().length && !trigger.closest("[inert]")) {
        trigger.focus();
      } else {
        sidebarTrigger.current?.focus();
      }
    });
  }

  async function openRun(threadId: string, runId: string) {
    const version = selectionVersion.current;
    const [threads, run] = await Promise.all([listThreads(), getRun(runId)]);
    const thread = threads.find(item => item.id === threadId);
    if (!thread || run.thread_id !== threadId) throw new Error("未找到该运行对应的会话。");
    if (selectionVersion.current !== version) return;
    selectThread(thread);
    setFocusedRun(run);
    setSidebar(false);
    setPanel(null);
  }

  function closeSidebar() {
    setSidebar(false);
    requestAnimationFrame(() => sidebarTrigger.current?.focus());
  }

  function togglePanel(next: Panel, trigger: HTMLElement) {
    if (panel === next) {
      closePanel();
      return;
    }
    panelTrigger.current = trigger;
    setPanel(next);
  }

  useEffect(() => {
    if (panel) panelHeading.current?.focus({ preventScroll: true });
    else if (sidebarDrawer) sidebarHeading.current?.focus({ preventScroll: true });
  }, [panel, sidebarDrawer]);

  useEffect(() => {
    function onEscape(event: KeyboardEvent) {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing) return;
      if (panel) closePanel();
      else if (sidebarDrawer) closeSidebar();
    }
    window.addEventListener("keydown", onEscape);
    return () => window.removeEventListener("keydown", onEscape);
  }, [panel, sidebarDrawer]);

  return (
    <div className="workspace-shell" data-sidebar={sidebar} data-panel={panel !== null}>
      <aside
        className="workspace-sidebar"
        id="conversation-sidebar"
        aria-label="会话导航"
        role={sidebarDrawer ? "dialog" : undefined}
        aria-modal={sidebarDrawer || undefined}
        inert={panelDrawer}
      >
        <div className="brand" ref={sidebarHeading} tabIndex={-1}>
          <span aria-hidden="true" className="brand-mark">P</span>
          <span className="brand-name">Personal Agent</span>
          <button type="button" className="icon-button mobile-sidebar-close" aria-label="关闭会话导航" onClick={closeSidebar}>×</button>
        </div>

        <ThreadList
          selectedId={selectedThread?.id ?? null}
          onSelect={(thread) => {
            selectThread(thread);
            if (layout.mobile) closeSidebar();
          }}
          refreshKey={threadEpoch}
        />

        <nav className="management-nav" aria-label="管理">
          {(["personal", "schedule", "tools", "debug", "events", "notifications"] as const).map((item) => (
            <button
              key={item}
              type="button"
              title={panelTitles[item]}
              aria-label={panelTitles[item]}
              aria-controls="workspace-panel"
              aria-expanded={panel === item}
              onClick={(event) => togglePanel(item, event.currentTarget)}
            >
              <span aria-hidden="true" className="nav-mark">{{ personal: "人", schedule: "历", tools: "具", debug: "调", events: "待", notifications: "铃" }[item]}</span>
              <span className="nav-text">{panelTitles[item]}</span>
              {item === "notifications" && unread > 0 && <span className="notice-count" aria-label={`${unread} 条未读`}>{unread}</span>}
            </button>
          ))}
        </nav>
      </aside>

      <main className="workspace-main" inert={panelDrawer || sidebarDrawer}>
        <header className="conversation-header">
          <button
            type="button"
            ref={sidebarTrigger}
            className="icon-button"
            aria-label="切换会话导航"
            aria-controls="conversation-sidebar"
            aria-expanded={layout.mobile ? sidebarDrawer : !sidebar}
            title="切换会话导航"
            onClick={() => setSidebar((open) => !open)}
          >
            ☰
          </button>
          <h1 title={selectedThread?.title}>{selectedThread?.title ?? "新会话"}</h1>
          <button
            type="button"
            className="workspace-toggle"
            aria-controls="workspace-panel"
            aria-expanded={panel === "files"}
            onClick={(event) => togglePanel("files", event.currentTarget)}
          >
            工作区
          </button>
        </header>
        <ChatPanel
          key={selectedThread?.id ?? "none"}
          thread={selectedThread}
          onThreadUpdate={updateThread}
          onRunFinished={refreshPlanner}
          workspaceOpen={panel === "files"}
          onWorkspace={(event) => togglePanel("files", event.currentTarget)}
          backgroundEpoch={backgroundEpoch}
          focusedRun={focusedRun}
        />
      </main>

      {(sidebarDrawer || panelDrawer) && (
        <button
          type="button"
          className="drawer-backdrop"
          tabIndex={-1}
          aria-label={panelDrawer ? "关闭面板" : "关闭会话导航"}
          onClick={panelDrawer ? closePanel : closeSidebar}
        />
      )}

      {/* 面板隐藏时保留同一挂载，进行中的上传、索引和审批不依赖显示状态。 */}
      <aside
        id="workspace-panel"
        className="workspace-panel"
        aria-label={panel ? panelTitles[panel] : "工作区"}
        role={panelDrawer ? "dialog" : undefined}
        aria-modal={panelDrawer || undefined}
        hidden={!panel}
      >
        <header className="panel-header">
          <h2 tabIndex={-1} ref={panelHeading}>{panel ? panelTitles[panel] : "工作区"}</h2>
          <button type="button" className="icon-button" aria-label="关闭右侧面板" onClick={closePanel}>×</button>
        </header>
        <div className="panel-body">
          <div hidden={panel !== "files"}>
            {selectedThread ? (
              <FilesPanel key={selectedThread.id} threadId={selectedThread.id} refreshKey={fileEpoch} />
            ) : <p>请先新建或选择会话。</p>}
          </div>
          <div hidden={panel !== "schedule"}><SchedulePanel refreshKey={fileEpoch} /></div>
          <div hidden={panel !== "tools"}><CapabilityPanel /></div>
          <div hidden={panel !== "debug"}><DebugPanel /></div>
          {panel === "personal" && (
            <>
              <nav aria-label="个人工作台" className="planner-actions">
                {(["overview", "suggestions", "goals", "planning", "memory", "history"] as const).map((tab) => (
                  <button type="button" key={tab} aria-pressed={personalTab === tab} onClick={() => setPersonalTab(tab)}>
                    {{ overview: "个人概览", suggestions: "建议", goals: "目标", planning: "规划", memory: "记忆与学习", history: "历史隐私" }[tab]}
                  </button>
                ))}
              </nav>
              {personalTab === "memory" && <MemoryPanel epoch={fileEpoch} />}
              {personalTab === "history" && <HistoryPermissionPanel key={selectedThread?.id ?? "none"} thread={selectedThread} epoch={fileEpoch} />}
              {plannerError && personalTab !== "history" && personalTab !== "memory" && <p role="alert">{plannerError}</p>}
              {!planner && !plannerError && personalTab !== "history" && personalTab !== "memory" && <p>正在读取个人规划状态…</p>}
              {planner && personalTab === "overview" && <PersonalContextPanel settings={planner} epoch={fileEpoch} />}
              {planner && personalTab === "suggestions" && <SuggestionPanel settings={planner} epoch={fileEpoch}
                refresh={refreshPlanner} onSource={(thread, run) => {
                  void openRun(thread, run).catch((error) => setPlannerError((error as Error).message));
                }} />}
              {planner && personalTab === "goals" && <GoalPanel settings={planner} epoch={fileEpoch} refresh={refreshPlanner} />}
              {planner && personalTab === "planning" && <PlanningPanel settings={planner} epoch={fileEpoch} refresh={refreshPlanner} />}
            </>
          )}
          {panel === "events" && (
            <>
              <nav aria-label="事件箱分类" className="planner-actions">
                <button type="button" aria-pressed={eventTab === "automation"} onClick={() => setEventTab("automation")}>后台委托</button>
                <button type="button" aria-pressed={eventTab === "work"} onClick={() => setEventTab("work")}>人工待办</button>
              </nav>
              {eventTab === "automation" && <EventInboxPanel status={alwaysOn} onOpen={openRun}
                onSchedule={() => setPanel("schedule")} refreshStatus={() => setStatusEpoch(n => n + 1)} />}
              {eventTab === "work" && plannerError && <p role="alert">{plannerError}</p>}
              {eventTab === "work" && planner && <WorkItemsPanel settings={planner} epoch={fileEpoch} refresh={refreshPlanner} />}
            </>
          )}
          {panel === "notifications" && <NotificationPanel enabled={!!alwaysOn?.enabled} onOpen={openRun} onUnread={setUnread} />}
        </div>
      </aside>
    </div>
  );
}
