# P12-A/B/C/D · 最终评测、工程交付与定版

> PLAN_READY，仅设计。基线 feat/p11-agent-reliability @ 7c059a097c464ed8d4723aab7e3efed5ca6da198，分支 feat/p12-final-delivery。用户明确停止新增功能，冻结 P00–P11；此前讨论的 Sandbox、脚本 Skills、层级/父子 RAG、OCR、多模态、多租户、分布式均 DEFERRED，不进入本期。不修改既有阶段验收状态，不合并 main、不擅自打 release tag、不清用户数据。A/B/C/D 分别交付、提交；最后停 PENDING_REVIEW 供用户验收。

## 0. 原版对照、实际基线和目标

- 固定 DeerFlow v2.0.0 @ 7e7f0410797693cf882594555ba414e0361d4c6f：[runtime/runs/manager.py](https://github.com/bytedance/deer-flow/blob/v2.0.0/backend/packages/harness/deerflow/runtime/runs/manager.py) 管理实际 Run 及持久状态、按 Thread 索引；[frontend/src/core/tasks/context.tsx](https://github.com/bytedance/deer-flow/blob/v2.0.0/frontend/src/core/tasks/context.tsx) 以实际子任务更新合并状态，保护终态，供 UI 观察。保留其状态/界面组织思想；本项目已有 SQLite RuntimeRepository、独立官方 Saver、RunEvent/SSE、TaskRegistry，直接复用，不复制复杂 RunStore、前端状态库、服务平台或沙箱。部署为本项目单机 Compose 最小适配，原版 docker-compose.yaml 猜测路径未读取成功，不声称复用了该文件。
- 现有后端 LangChain 1.4.9/LangGraph 1.2.20/SQLite Saver 3.1.3，Python >=3.12,<3.13，锁文件 backend/uv.lock；React/Vite 现有 npm lock，开发入口 backend/src/minideerflow/main.py，Vite 5173 代理根 .env 的 MINIDEERFLOW_PORT（默认8000，oMLX 同端口时8001）。根 pyproject.toml 是另一份 Python>=3.14 的旧项目清单；不要误用根 uv sync 或升级现行后端。P11 全量498 passed、专项28 passed（来自提交记录，不是本次独立重跑）；现行后端锁通过、旧根锁提示更新；真实 Tavily 未验证。P10 24题小型金标，Dense/Hybrid Recall@5 饱和，单次检索23/24、Agentic20/24，4.14s/15.41s；P11 四题提示词对照样本过小且有 Thursday/Thursdays 字面歧义。不能宣称普遍提高准确率/速度。
- 当前 EventBus 是有界进程内缓冲，终态缓存600秒；SSE gap/重启不能保证完整回放，WAITING_APPROVAL GET 200 状态与 events 204 是真实协议。RunDto 有 execution_phase、partial_answer、tool_calls；已有 GET todos/subtasks/usage/approval/evidence/knowledge evidence/recall/artifacts 与前端面板；基于真实记录做统一视图，不新增持久化全量日志/event store/调度器。
- 目标：现有真实能力可复现、可观察、可解释、可手测；已知问题与安全边界真实说明。修复仅限观察到的 release blocker（复现→最小补丁→针对测试）；不得为追求评测数字改大架构、改金标、放开权限、硬编码回答、增加预算门禁。

## 1. P12-A · 使用体验、Trace 与脱敏诊断

### 文件与实现
- frontend/src/components/RunTimeline.tsx（新增）、ChatPanel.tsx、RunStatus.tsx、App.tsx、api/runtime.ts（必要时现有公共 request helper）：统一可折叠的执行视图，显示实际 Run 状态、计划、子任务、工具提议/确认/拒绝/未知、审批等待/恢复、循环警告、引用/文件产物和现有统计。复用 UsagePanel、ApprovalPanel、RetrievalTracePanel、KnowledgeEvidencePanel、RunMemoryPanel 等；不另建重复 API 或全站状态库。模型正文/最终回答与轨迹分开，原始工具参数/大结果默认折叠，既有安全权限不变。保留调试 Demo（可折叠）、中文状态与错误提示、加载/空状态、复制回答/下载现有 Artifact、会话切换不串数据。无新增文件类型、编辑器或用户系统。
- Live timeline 仅由现有 RunEvent 的真实 type/id/run/thread/payload 驱动，按 event_id 在同一连接世代去重，父/子 task id 区分。不要把 tool_start 提议显示成实际完成，拒绝审批不计已执行；不把 assistant_delta 当最终答案。SSE reconnect/gap/204、切换 Thread、重启后使用 GET run/todos/subtasks/usage/approval/evidence/artifacts 权威快照，现有 fetch 竞态保护保留；终态不回退 RUNNING，不无限重连、不重复轮询。历史 Run 只展示持久化真实记录，不伪造丢失事件顺序/时间；明确“实时事件缺失，仅显示已保存状态”，不增加全量事件持久化。现有 P11 同 Run 审批继续、取消/OUTCOME_UNKNOWN 与 needs_recovery 说明准确，提示用户下一步，不隐瞒已确认产物。
- backend/src/minideerflow/core/logging.py（小模块，若现有 logging 已足够则扩展现有）、main.py、runtime/runner.py、必要的工具/研究边界：标准库 logging 结构化摘要（时间、level、event、run_id/thread_id/task_id、状态、稳定错误码、实际耗时或计数），不增加外部监控依赖；不记录原始 prompt、私有文档、模型回答、工具完整参数、绝对路径、认证头、API key、URL query 或 Provider 异常正文。敏感值不从环境读出打印，不启用第三方 verbose debug dump。SSE/本地 UI 已有受控真实正文和工具回执不是应用日志，禁止新日志复制它们。配置 LOG_LEVEL 仍生效。按现有数据库/API 可查询而不承诺跨进程完整 trace。
- README/前端：能力状态明确区分 disabled/configured/local_initialized/real runtime error；配置就绪不等于外部服务在线，不主动发收费健康请求。知识库、记忆、学习、HITL、MCP、Tavily 开关/错误给实际说明；所有默认值核对 Settings，不修改真实 .env。
- 验收：真实隔离 Web/HTTP 流检查普通问答、任务列表、工具回执、审批 pause/restart/resume、取消、gap 重连、终态历史、切换会话、引用点击/产物下载。真实 RunDto 数据源与渲染一致，敏感日志测试用合成 token/path/text，确认未出现；tests/test_release_observability.py + 直接影响 events/runs_api/runner/hitl 测试，npm build。前端若无已有测试框架，不为本期引入大型 UI 测试依赖，至少真实浏览器手测与可重复步骤，记录浏览器版本。只修改必要组件。

## 2. P12-B · 最终评测（真实结果，不追指标）

### 复用已有入口
- backend/examples/retrieval_eval.py、memory_eval.py、reliability_eval.py、knowledge_eval.py 保持原接口，优先复用真实现有 Service/API、评分与可控模型测试；不要再写一套 Agent 框架。新增 backend/examples/release_eval.py 薄总入口，支持 --suite/--dataset/--output 等实际参数，按各 suite 明确依赖并隔离临时 Runtime DB、Saver、Workspace、Chroma、learned-skills、日志（默认忽略的 backend/data/release-eval/，绝不覆盖用户数据）。写实际版本/commit、模型名及配置非秘密摘要、dataset SHA、启动时间、逐题结果/错误码/降级、实际 evidence/Artifact SHA、provider usage 或 unknown/estimated、wall time；禁止保存凭据、私有原文到 Git。实际有配置才发真实外部请求；评测只用合成/可合法公开资料，标明会消耗模型/搜索额度，不能自动跑无限任务。已有脚本在依赖缺失时 NOT_RUN_EXTERNAL_DEPENDENCY，不用 Fake 顶替。
- 固定集：保留 P10 p10-gold-1（24题/10篇，原 SHA 不变）。新增 backend/tests/fixtures/release_eval/（或 knowledge_p12/）至少12个预先冻结的困难 RAG 问题与可核对原文：增加干扰文档/同义表述/相近数字、跨文档需超过单个Top5可覆盖的证据集合、缺失/冲突。每题先写 required facts、原文/页码/章节定位、允许同义词/词形/单位等答案判定，区分检索与答案评分；不要在见结果后挑题/改金标/硬编码 agent。若要改善 P10 Thursday/Thursdays 字面评分，保留旧结果原样，另记录预先声明的新 normalization/scorer version、旧分与复核理由，不将评分修正当模型提升。困难集不强求大规模或证明所有方法优越，测试集难度和饱和程度据实报告。
- 检索层：同一已建索引/模型/范围和题目，dense、dense+rerank、hybrid、hybrid+rerank；Recall@5、MRR@5、nDCG@5、候选 recall@20、完整证据覆盖、各组实际 latency（含失败降级）；复用 P10 定义。问答层：相同配置下单次查证与自然 Agentic（新 Thread，关闭记忆学习、联网和 HITL 干扰），记录正确、必要证据实际引用、拒答/冲突、非法引用、grader 与补查、新证据、实际调用和耗时。人工/确定性检查支持度；LLM judge 如用只辅助、注明非独立真值。用已有模型与本机 oMLX，保持同一模型参数；明确无答案不混作 Recall 分母；至少跑新增12题检索+两种问答对照（真实配置可用时）；不强制重跑已完整记录的 P10 96/48 次，若比较 P11 或修改 scorer 明确控制变量和样本。不得把单次随机输出或小样本差异作稳定提升结论。
- 真实联网 Research：有 TAVILY_API_KEY 时至少完成1个有明确主题和出处的公开信息任务（可选官方技术文档主题，使用真实 search_web/fetch_webpage/实际 report 保存，保留链接、引用及下载 SHA，检索内容核查来源支持度）；验证真实 Tavily 成功与非成功分支，现有额度/时限/出网边界不变。无 Key、不可达或配额问题真实记录 BLOCKED/NOT_RUN；不能用网页 fixture 或 Fake Tavily 声称联网完成。
- 其他业务套件：文件处理 read/calculate/write 真实产物可确定性核验；长期偏好跨 Thread 提取→召回→纠正→删除，新会话应用记录；正反馈→Skill 草稿→批准→真实新任务读取版本，负反馈→LESSON 审核→召回；HITL 实际待审、拒绝/批准/重启同 Run 恢复及确认写入；循环确定性测试。用 P09/P11 既有 smoke/脚本与可重复样本，必要时新增薄 case。至少一条真实模型记忆/Skill/失败教训闭环与一条真实审批演示；真实运行和确定性 Fake 框架测试单列。对学习效果不宣称普遍节省调用。无额外真实模型配置时明确未跑。
- 输出 backend/data/release-eval/<run-id>/manifest.json、summary.json/逐题 json（忽略），提交 docs/release/EVALUATION.md 脱敏汇总、金标版本、真实命令、实际失败/未测、对照结果与默认推荐。P10 混合与 Rerank收益有限、Agentic成本高，允许基于数据建议默认/按需使用，若要改现有默认必须记录实际证据、最小变更及回归，不在本期自动切换策略。无大规模统计不报告虚构 P95/显著性。每组失败计分母，不删除失败 Run。
- tests/test_release_eval.py：无网络测试 scorer/统计边界、词形/单位、固定输入 hash、隔离、失败计数和报告脱敏；运行直接影响的 tests；如果改生产行为加最小真实回归，前端没有用户可见变更则在进度说明。

## 3. P12-C · Docker Compose 与可重复环境

### 先解决真实环境边界
- 当前正式项目只有 backend/pyproject.toml（Python3.12 + backend/uv.lock）与 frontend/package-lock.json（现行 Node24 实测）；根 pyproject.toml/uv.lock 是独立 Python>=3.14 旧清单。先用 git grep/依赖入口核对是否还被使用；README 仅指定 cd backend && uv sync --locked --group dev，根锁提示不得被当后端失败。若根项目仍有用途保留并明确范围；若完全遗留，仅报告建议清理，用户未明确同意不删除、不升级根/后端依赖来消提示。记录运行实测 Python/Node/uv/SQLite FTS5、OS/架构及锁检查结果。
- 本机 oMLX embedding/rerank 常用 http://127.0.0.1:8000/v1，RerankProvider 只允许显式 loopback；MCP 也限制本机端点，memory 默认不允许远程 embedding。Docker bridge 内 localhost 指容器，不是 Mac 宿主。禁止用 host.docker.internal 偷换 loopback、安全校验或默认开启远程记忆。原生 PyCharm+Vite 保持全功能推荐；Compose 默认 bridge 支持无外部依赖及真正可达的受信 ChatModel/合法配置，部分本机能力按 unavailable/disabled 显示。如环境已有支持且用户显式允许的 host networking（Linux、满足条件的 Docker Desktop），可单独验证可选配置，要求实际 host loopback 可达与仅回环暴露；没有实际验证则文档说明本机模型/MCP 用 native，不能宣称 Docker 全功能验证。不要在容器里运行 oMLX、不要增加模型服务器或代理来绕过保护。

### 文件合同
- backend/Dockerfile：Python3.12 固定可复现基础镜像/版本，使用 uv 与 backend/uv.lock 安装生产依赖（优先 uv sync --locked --no-dev，记录实际 build），本地开发仍支持 dev。非 root 固定 UID/GID，工作目录明确，复制 backend/src、公开 skills、必要配置模板，不复制 .env、用户 DB、.venv、tests、私有 learned-skills、模型缓存。运行一个 uvicorn worker，容器内监听0.0.0.0固定内部端口8000但宿主不映射 backend，外部只经同网段 frontend 代理；健康检查 /health 不发模型请求。SQLite/Chroma/workspace/learned-skills 在统一持久目录（如 /app/data）的独立子路径，runtime/checkpoint 分离；挂载命名 volume 正确可写、非 root。Docling 现有文本型 PDF 模型资产与缓存单独卷/可选受控准备命令（首次真实 PDF 可能下载，记录真实联网需求、版本、HF_HUB_OFFLINE=1 验证已准备缓存；不假装没有资源下载）；不引入 OCR。
- frontend/Dockerfile：Node24 锁定 npm ci/build 多阶段，静态产物用非 root HTTP server（例如 nginx unprivileged）服务，配置同源 /api、/health → backend:8000；SSE 禁止 proxy buffering/cache，足够 read timeout、真实 Last-Event-ID/响应流转发，204/409/503 保持，上传请求大小至少满足既有10MiB（考虑 multipart）但不放大后端限制；静态页面回退路径与 API 错误分离。记录实际镜像标签/架构，不能仅展示 Vite dev 代替生产部署。
- compose.yaml、frontend/nginx.conf（或等价实际配置）、根及各 build context .dockerignore、.env.example：单 backend+frontend，命名数据卷，前端宿主仅 127.0.0.1:可配置端口（例5173/8080），backend internal network 不公开，restart policy 不自动重放 Run；healthcheck/depends_on 可用。显式环境传入当前需要的模型/知识/记忆/Tavily 等配置；仅后端读取敏感变量，frontend 不接收模型 key、不构建进 bundle/image；不把根 .env 挂成公共静态文件，不复制真实 .env。路径用容器环境独立覆盖，宿主 backend/data 不默认挂载；文档区分 native MINIDEERFLOW_PORT 与 Compose 内端口，避免 oMLX 8000 冲突。Docker 不运行时报告 BLOCKED 并给出实际错误，不使用 docker system prune/down -v 或删除用户卷。
- 验收：实际 docker compose config（输出可能含 secrets，不提交/不打印带 key 的配置）、build、up -d、健康/非 root/仅 loopback 端口、前端可打开、同源 API 与 SSE/暂停204，上传/产物下载、重启保留 DB/引用/审批暂停点；无 key 能启动、模型调用给真实503；可用真实外部 ChatModel 时做一条 Compose 真实计算/文件任务；否则明确模型验证缺失。验证当前平台实际 Docker 版本/架构/镜像，不把 macOS arm64 实测说成 Linux/x86 验证。关停/重启不破坏用户数据。tests/test_release_smoke.py 仅本次变化相关自动 smoke + 真实 Compose 手测；npm build/后端锁/Ruff。

## 4. P12-D · 交付验收、文档、代码可读性

- README.md 整理为面向首次使用者的最终入口：定位、实际能力与不支持清单、最短 native（PyCharm/终端）启动、明确 backend uv/Node24、根 .env 配置步骤（oMLX、本机 rerank、Tavily、MCP、记忆/HITL可选开关）、本机 vs Compose 边界、部署/备份（停服务后完整备份一致的 data/两个 SQLite/Chroma/Workspace/learned-skills；不要直接复制运行中的 WAL 主文件冒充备份）、故障排查、实际 Demo、评测链接、参考源和许可。旧各阶段重复启动/测试说明可移动到 docs/archive/DEVELOPMENT_HISTORY.md 或以原 progress 链接代替，不抹去历史证据；不把 PLAN_READY/旧默认误写成当前实现。禁止把 .env、私有资料、真实模型 key、用户记忆、私有聊天提交。
- docs/ARCHITECTURE.md、docs/release/DEMO.md、docs/release/RELEASE_CHECKLIST.md：更新最终架构、主要链路及关键源码定位（Lead→middleware→ToolRuntime/Guard→子 Agent→SSE/SQL、原生 summary/checkpoint、P07 Research、P08/P10 RAG、P09/P11 记忆/Skill/LESSON、P11 HITL 和 loop）；图与真实路径一致，中文注释/较长逻辑按1/2/3检查，修复明显过期注释、死文档链接和不一致的 README。只做必要可读性修正，不大范围重构或生成大量模板。补齐 upstream attribution：核对实际 LICENSE/NOTICE、第三方借鉴代码许可；无明确项目许可证不得自行选新许可证或宣称开源，交用户决定。明确单用户本地信任边界、非通用代码沙箱、无 OCR/视觉/层级 RAG、多租户/分布式、任意崩溃精确续跑不支持、记忆不保证识别所有隐私、引用ID有效不等于语义正确、当前评测局限。
- 五条完整业务演示用隔离库并保留脱敏输入、Run/证据/产物 ID 或 hash、真实执行路径和结果：
  1. Deep Research：真实 Tavily + Lead/Research child（复杂任务才委派）→真实引用→报告下载核验；缺 Key 明示阻塞。
  2. 文档研究：真实 Docling 文本PDF/MD、Embedding/Chroma/FTS/Rerank→用户建库并新 Thread 关联→实际问答/原文页码→撤权后不可检索。
  3. Workspace：上传文本→读取/计算→输出真实报告→下载校验；仅实际支持 PDF/MD/TXT/CSV/JSON 类型及写入规则，不宣称能执行任意代码/生成 Excel。
  4. 自适应记忆与学习：真实跨 Thread 偏好提取/纠正，用户反馈→审核 Skill 草稿→下一任务读取版本，失败教训批准后新 Thread 召回；撤回/删除不再召回，现有历史不伪装擦除。
  5. 可靠性：真实工具提议→HITL 暂停（无产物）→后端重启/用户审批→同 Run 唯一产物→拒绝/取消不写；重复调用/未知结果场景用确定性测试，正常15轮/多工具继续。不得称 exactly-once。
  每条标 PASS/FAIL/BLOCKED/NOT_RUN，真实与 Fake 分列；A/C 已验证的步骤可引用实际日志/记录，不重复收费演示只为凑数。用户人工验收单列待完成。
- 最终代码审计：检查既有工具授权/文件路径与 symlink、P10 scope/version/K引用、P09/P11 反馈审批与删除、SSE取消恢复、敏感日志/密钥、配置与错误；发现缺陷写最小复现→最小修复→回归，不为本期重写成熟组件。未知结果禁止自动重放。核对 git status、diff --check、未跟踪敏感文件、依赖锁，记录最终实际 SHA。P11 已跑498项全量；D 先跑本次直接受影响测试+关键全链路测试，若本轮涉及跨阶段行为或用户明确同意，建议再运行 backend 全量 pytest 作为最终回归（实际执行才报数；不无意义重复）。Ruff check/format、backend uv lock --check --offline（必要时解释网络）、npm ci/build。真实环境失败列出，不强行 ACCEPTED。
- 最终状态 PENDING_REVIEW，输出最终能力清单、评测结论及限制、运行命令、测试数量、真实未测依赖、Git SHA 和人工验收表。若任何核心安全/数据/部署阻塞则 BLOCKED，停止，不新增 P13/P14，不擅自合并/tag。只有用户确认后才进行 main 合并/版本标记（另行执行）。

## 5. 提交与停止条件

A feat(p12-a): unify runtime observability and UX；B test(p12-b): record reproducible release evaluations；C build(p12-c): package local single-node deployment；D docs(p12-d): finalize verified release and demos。每阶段更新 docs/progress/P12.md（唯一真实进度，实际命令/结果/未测/偏差/提交 SHA），前端变更必 build，无用户可见变更说明。所有源代码遵守 AGENTS.md。数据丢失、权限放宽、密钥泄漏、审批重复副作用、错误引用、取消失效、虚报真实评测、依赖/部署破坏正常 native 主链立即 STOP。功能冻结，禁止以修复名义新增 Sandbox、OCR、层级 RAG、浏览器、模型路由、分布式或复杂监控。
