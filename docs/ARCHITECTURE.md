# Mini DeerFlow 架构

Mini DeerFlow 是单用户、本地的模块化单体。React/Vite 通过同源 HTTP 与 SSE 访问 FastAPI。默认部署仅回环可访问，应用层未启用公网认证或多租户授权。开发阶段规格在 [DEVELOPMENT.md](DEVELOPMENT.md)，实证状态在 [阶段进度](progress/)。

## 运行主链

~~~mermaid
flowchart TD
    UI[React 工作台] --> API[FastAPI Thread / Run API]
    API --> R[RunService 与有界队列]
    R --> A[LangChain Lead Agent]
    A --> M[原生摘要 / 循环检测 / 可选 HITL]
    M --> T[ToolRuntime / Registry / ToolGuard]
    T --> W[Workspace / Research / Knowledge / Skills]
    T --> D[Todo 与只读 Child Agents]
    A <--> C[独立 SQLite LangGraph Saver]
    R --> DB[业务 SQLite]
    W --> DB
    D --> DB
    R --> SSE[有界进程内 EventBus]
    SSE --> UI
    DB --> Q[终态反馈 / 记忆 Worker]
    Q --> I[独立 Chroma 记忆索引]
~~~

| 链路 | 实际源码与职责 |
| --- | --- |
| 准入、业务终态 | `backend/src/minideerflow/runtime/runner.py`、`runtime/repository.py`。单进程有界 Worker，活跃 Run 独占 Thread 槽位。HTTP 202 仅表示已接受 |
| Lead / Todo / Child | `agents/lead.py` 组装官方 `create_agent`；`tools/todo_tool.py` 更新计划；`agents/subagents/dispatcher.py` 和 `executor.py` 运行独立只读子任务、落库回执 |
| 权限与文件 | `tools/registry.py`、`tools/executor.py` 与 `workspace/storage.py`。可信 Run 和 Thread 由 ToolRuntime 注入。工具不接收宿主路径。文件归属、大小、哈希及产物入库。用目录描述符和 no-follow 校验阻止软链逃逸 |
| 摘要与多轮 | `agents/summarization.py` 复用官方摘要，中间件统计真实用量。 `runtime/checkpoints.py` 使用 AsyncSqliteSaver，图检查点与业务库分别持久化 |
| SSE 与用量 | `runtime/streaming.py` 核对实际 AI/ToolMessage 配对。 `runtime/events.py` 有界缓冲，`runtime/usage.py` 存调用与用量。浏览器 `ChatPanel`/`RunTimeline` 使用权威 GET 快照弥补断线 |
| 公开研究 | `research/provider.py` 只访问固定 Tavily API，`research/service.py` 根据同 Run 证据登记提取结果与报告。网页摘要、提取、失败分别记录 |
| 知识索引 | `knowledge/parser.py` 保存文本页码/行号，`knowledge/service.py` 组合 Chroma、FTS5/BM25、RRF 和本地 Rerank。 `knowledge/library_repository.py` 计算 Thread 授权范围。评估后按缺口补查，引用使用原片段及真实 K ID |
| 记忆与 Skill | `memory/service.py`、`memory/worker.py`、`memory/learning.py` 处理用户声明、当前版本和反馈。批准后进入 SkillCatalog 或 LESSON 召回。向量派生索引与文档索引分离 |
| 审批与停止 | `runtime/approval*.py` 核验 Graph 中断身份、SQL 决策与动作账本；`agents/loop_detection.py` 只统计重复批次，保留正常连续调用 |

## 权威状态和安全

1. Run 业务状态、工具回执和用量从 SQLite 查询。SSE 展示实际事件，缓存过期或重启后可能缺失。客户端用 GET 确认终态。
2. HITL 启用时，混合批次在工具前暂停，释放 Worker 并保留 Thread 槽。审批后用原生 `Command(resume=...)` 续跑同 Run。服务端重验检查点、工具权限、参数和取消。已启动且结果未知的写入不会自动重放。
3. 引用需要来自同 Run 的真实证据。索引更新、授权撤回和取消都有业务库状态边界。历史引用定位原记录，不能作为当前读取权限。
4. 用户反馈、候选草稿和已发布记忆各自有版本。撤回、修订或删除收回新的召回权限。模型处理的来源和记忆均作为数据，不能改变工具授权。
5. 进程中断与 SQLite 提交不能提供任意节点的精确恢复。产品只续跑经过核验的审批暂停点。SSE 历史不会被重造，已确认产物仍可查看。

## 部署与参考

原生模式具备当前完整的本机依赖配置。Compose 采用两个非 root 服务和命名卷，后端经私有项目网络由前端同源代理。系统不承载任意代码、OCR、视觉、多模态、层级 RAG、多租户或分布式计划。部署细节与已知限制见 [部署说明](release/DEPLOYMENT.md)。

参考固定 DeerFlow v2.0.0 的 `runtime/runs/manager.py` 和 `frontend/src/core/tasks/context.tsx`。前者按 Thread 索引权威 Run 数据，后者按实际任务事件合并状态。项目保留自己的 SQLite 和 EventBus。长期记忆参考 DeerFlow 的 memory prompt 与 Hermes 的 memory/skill 工具，审核机制复用本地业务层。[P12 对照合同](tasks/P12-ABCD.md) · [DeerFlow 固定源码](https://github.com/bytedance/deer-flow/tree/7e7f0410797693cf882594555ba414e0361d4c6f) · [Hermes 固定源码](https://github.com/NousResearch/hermes-agent/tree/7bdd2f4eee0684dad9393980e09c8de910ff8ef1)

## 个人管理

`personal/repository.py` 与 `personal/history.py` 复用现有业务库。日程 CAS 和业务回执同一事务，审批账本独立核对并保持未知结果语义。日程工具在 Lead 注册，写入走原生中断与审批。历史权限先于 FTS 排名，已完成用户原话按作用域查询，真实命中保留 H 来源。文档 K 来源仍来自显式知识库授权，相关偏好仍由既有 MemoryService 注入。日程或历史工具产生的同轮消息阻止向外部工具或子代理转发。

## 后台委托

`always_on/scheduler.py` 随单进程应用启动。调度器领取到期记录并在事务外检查外部文件，向原 RunService 提交已批准任务。SQLite 同一事务建立 occurrence 与 Run 的关联，NOTIFY 直接保存通知。恢复时先由 RunService 核对遗留 Run 和审批，再由调度器同步结果。React 事件箱和消息中心走有界轮询，现有每 Run SSE 负责聊天和审批。

固定 DeerFlow v2.0.0 的 `backend/packages/harness/deerflow/agents/lead_agent/agent.py` 在 Lead 构造时组装工具、中间件和 Checkpointer。P14 沿用该结构和本仓已有的官方 HITL、中间件与检查点。`backend/packages/harness/deerflow/persistence/__init__.py` 说明业务持久化与图检查点独立。P14 的本机文件条件、日程与事务重试由现有 SQLite 上的薄适配实现，验收覆盖零模型等待和原审批跨进程恢复。[固定 DeerFlow 源码](https://github.com/bytedance/deer-flow/tree/7e7f0410797693cf882594555ba414e0361d4c6f/backend/packages/harness/deerflow) · [实测回执](release/ALWAYS_ON.md)

## P15 个人管理

PlannerService 为工作台和原 Lead 工具提供同一套 DTO 和 SQLite 事务。人工待办、目标日志和里程碑保留独立版本，重复键重放已提交回执。进度从实际记录聚合。Personal Context 在一个业务快照内查询当前目标、待办、权威日程、冲突、空闲和 P14 状态。Memory 仍供应已确认的偏好，History 与 Knowledge 按各自授权和引用路径提供证据。

已同意发现时，成功的用户 Run 在终态事务中记录持久候选 job，使用 SAVEPOINT 隔离可选功能的写入故障。单 worker 使用现有模型工厂，校验候选原话偏移、时间和去重后仅登记待确认建议。草稿通过服务端快照摘要绑定范围、日程及关联版本。应用先重读和模拟，再在同一事务写日程、关联、草稿状态和回执。原 Scheduler 继续依据权威日程调整提醒，自动 Lead 仅得到新增的只读个人工具。实现对照和故障验证见 [P15 合同](tasks/P15.md) 与 [P15 进度](progress/P15.md)。
