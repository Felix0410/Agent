import MemoryPanel from "./components/MemoryPanel";
import CapabilityPanel from "./components/CapabilityPanel";
import { useEffect, useRef, useState } from "react";
import { request } from "./api";
import ThreadList from "./components/ThreadList";
import ChatPanel from "./components/ChatPanel";
import FilesPanel from "./components/FilesPanel";
import { listThreads } from "./api/runtime";
import type { ThreadDto } from "./api/runtime";

type AgentResponse = {
  answer: string;
  tool_calls: {
    name: string;
    args: Record<string, unknown>;
    result: string;
    ok: boolean;
  }[];
};

export default function App() {
  const [selectedThread, setSelectedThread] = useState<ThreadDto | null>(null);
  const [threadEpoch, setThreadEpoch] = useState(0);
  const [fileEpoch, setFileEpoch] = useState(0);
  const selectionVersion = useRef(0);

  function selectThread(thread: ThreadDto) {
    ++selectionVersion.current;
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
  const [health, setHealth] = useState("尚未检查");
  const [expression, setExpression] = useState("(12+8)*3");
  const [result, setResult] = useState("");
  const [healthBusy, setHealthBusy] = useState(false);
  const [calcBusy, setCalcBusy] = useState(false);
  const [message, setMessage] = useState("请计算 (12+8)*3");
  const [agentBusy, setAgentBusy] = useState(false);
  const [agentError, setAgentError] = useState("");
  const [agentResponse, setAgentResponse] = useState<AgentResponse | null>(
    null,
  );

  async function askAgent() {
    // 1. 清空上一次结果并显示等待态，防止把历史回答误认为当前请求的结果。
    setAgentBusy(true);
    setAgentError("");
    setAgentResponse(null);

    try {
      // 2. 调用真实后端；回答与工具调用轨迹都来自服务端实际执行消息。
      setAgentResponse(
        await request<AgentResponse>("/api/demo/agent", { message }),
      );
    } catch (error) {
      setAgentError(String(error));
    } finally {
      // 3. 无论成功还是失败都恢复交互状态，不伪造 Agent 的完成结果。
      setAgentBusy(false);
    }
  }

  async function checkHealth() {
    setHealthBusy(true);
    try {
      const data = await request<{ status: string }>("/health");
      setHealth(data.status);
    } catch (error) {
      setHealth(String(error));
    } finally {
      setHealthBusy(false);
    }
  }

  async function compute() {
    setCalcBusy(true);
    setResult("");
    try {
      const data = await request<{ result: string }>("/api/demo/calculate", {
        expression,
      });
      setResult(data.result);
    } catch (error) {
      setResult(String(error));
    } finally {
      setCalcBusy(false);
    }
  }

  return (
    <main>
      <header>
        <p>本地开发验证台</p>
        <h1>Mini DeerFlow</h1>
      </header>

      <div className="thread-workbench">
        <ThreadList
          selectedId={selectedThread?.id ?? null}
          onSelect={selectThread}
          refreshKey={threadEpoch}
        />
        <ChatPanel
          key={selectedThread?.id ?? "none"}
          thread={selectedThread}
          onThreadUpdate={updateThread}
          onRunFinished={() => setFileEpoch((old) => old + 1)}
        />
      </div>

      {selectedThread && (
        <FilesPanel
          key={selectedThread.id}
          threadId={selectedThread.id}
          refreshKey={fileEpoch}
        />
      )}

      <details>
        <summary>服务调试</summary>
        {/* 健康检查和计算器独立运行，不依赖模型配置。 */}
        <section>
          <h2>服务健康</h2>
          <button disabled={healthBusy} onClick={checkHealth}>
            {healthBusy ? "检查中…" : "检查健康"}
          </button>
          <output aria-live="polite">{health}</output>
        </section>

        <section>
          <h2>安全计算器</h2>
          <label>
            算式
            <input
              value={expression}
              onChange={(event) => setExpression(event.target.value)}
            />
          </label>
          <button disabled={calcBusy} onClick={compute}>
            {calcBusy ? "计算中…" : "计算"}
          </button>
          <output aria-live="polite">{result}</output>
        </section>

        <section>
          <h2>Agent 问答</h2>
          <p>需配置支持 Tool Calling 的模型。每次请求独立，不保留历史。</p>
          <label>
            问题
            <textarea
              value={message}
              maxLength={2000}
              onChange={(event) => setMessage(event.target.value)}
            />
          </label>
          <button disabled={agentBusy || !message.trim()} onClick={askAgent}>
            {agentBusy ? "等待模型…" : "发送"}
          </button>
          {agentError && <output role="alert">{agentError}</output>}

          {agentResponse && (
            <>
              <h3>最终答复</h3>
              <output>{agentResponse.answer}</output>
              <h3>实际工具调用轨迹</h3>
              {agentResponse.tool_calls.length === 0 ? (
                <p>本次没有工具调用</p>
              ) : (
                agentResponse.tool_calls.map((call, index) => (
                  <article key={index}>
                    <strong>
                      {index + 1}. {call.name} · {call.ok ? "成功" : "失败"}
                    </strong>
                    <details>
                      <summary>查看参数和回执</summary>
                      <pre>{JSON.stringify(call.args, null, 2)}</pre>
                      <output>{call.result}</output>
                    </details>
                  </article>
                ))
              )}
            </>
          )}
        </section>

      </details>
      <MemoryPanel />
      <CapabilityPanel />
      <footer>
        当前已实现：P00 健康 / P01 单轮 Agent 与计算 / P02 会话记忆 / 后台 Run /
        SSE。P03 上传 / 文件工具 / Artifact。P04 Todo / 只读子代理委派。P05 工具目录 / 本机 MCP / 按需 Skills。P06 共享预算 / 自动摘要
        / 主动取消。P07 Tavily研究 / 证据 / 引用报告。P08 文档索引 / 会话内检索 / 原文引用。P09 长期记忆 / 反馈学习 / 审批 Skills。P10 混合检索 / 证据评估 / 持久知识库。
        P11 重复调用检测 / 写操作审批 / 审核失败教训。
      </footer>
    </main>
  );
}
