# P12-Fix · 联网任务过度执行与高频上下文摘要修复

> PLAN_READY，P12 收尾缺陷修复，不是新增功能阶段。分支 fix/p12-runtime-efficiency，基线 refactor/p12-workspace-ui @ ff3d940053e455fa02a8aeca5ede0a04be2a9bff（业务基线 e6fb3627b9bcecfacb8b3c657aa7ba976da09e4f）。当前远端 UI 仅设计；本地未推送 UI 实现需先保留/提交，再把实际 UI 提交合入修复分支，不 reset、不覆盖用户修改、不合并 main。P12 原人工验收暂停，修复后再验收。

## 0. 真实现象及归因边界

用户 2026-12-01 18:06:28–18:07:44 的手动联网任务（从查询推断是 BLG S16 夺冠阵容；完整原始问题需读取用户本地该 Run 的 input_message 或由用户提供；不编造）：
- Run 57d0582a-3fec-4b49-82f9-b44ec4efe861，耗时76.06秒，search_web 3、fetch_webpage 6，15条证据，9个工具均有成功回执；模型调用10，其中4次摘要，6次其它模型；累计 Provider input/output 56365/10916，不是单次上下文长度。最后摘要 12→9 messages、4189→3502 approx tokens、11181ms；其余摘要耗时须从本地 usage_calls 核查，不以末次耗时乘4。
- 源码 config.py 默认6000 tokens 或24 messages、keep8、trim4000；agents/summarization.py 使用官方算法，主模型浅副本作为摘要器，无显式关闭思考；官方锁版 LangChain 1.4.9 在 tokens 分支近似计数不足时，还比较最近 AIMessage.usage_metadata.total_tokens >= threshold 且 provider 匹配。因此最后一次低于界面两阈值仍可能合理触发。实际单次触发原因需观测，不能先认定框架 bug 或删除 provider 保护。源：[官方锁版](https://github.com/langchain-ai/langchain/blob/langchain==1.4.9/libs/langchain_v1/langchain/agents/middleware/summarization.py)。
- [DeerFlow v2.0.0 固定配置](https://github.com/bytedance/deer-flow/blob/7e7f0410797693cf882594555ba414e0361d4c6f/config.example.yaml) 默认32000 tokens、消息50仅注释选项、keep10、trim15564，summary model 可指定；[agent.py](https://github.com/bytedance/deer-flow/blob/7e7f0410797693cf882594555ba414e0361d4c6f/backend/packages/harness/deerflow/agents/lead_agent/agent.py) 摘要模型 thinking_enabled=False。复用现有官方中间件，不重写摘要算法/图，不增加总 Token 或工具次数门禁。
- research/provider.py 保存原始提取正文最多20KiB；repository.py _record 给 API 仅前1500字符；research_tools.py 给模型每次3KiB JSON、title90/ snippet120/ excerpt768 UTF-8 bytes，中文正文明显过短；搜狐例回执在阵容前被截断，保存摘录却含阵容。不能声称此因已被实验证实，须 A/B 隔离。现有 fetch 每次都会向 Tavily 提取；Lead prompt 把 web research 与深度报告指导混用，缺少明确证据充分停止规则。
- 15条证据和大量展开的 JSON 是观察面板数据，不等于全部传给模型；不通过隐藏 UI 数字伪装优化。

## A. 原生摘要策略与真实诊断

1. config.py/.env.example：SUMMARIZATION_TRIGGER_TOKENS=32000、SUMMARIZATION_TRIGGER_MESSAGES=0（禁用消息触发；兼容原正整数≥3）、KEEP_MESSAGES=10、TRIM_TOKENS=15564。校验消息阈值非零才要求 >keep。MODEL_CONTEXT_WINDOW_TOKENS 仍为显式确认的输入窗口，沿用 min(trigger,65% window)、min(trim,window/2)；未知不捏造模型窗口/不将32k宣称适合所有模型。小窗口优先保留正确性。明确旧本地 .env 中显式6000/24等会覆盖默认；不偷偷重写用户 .env，实际报告有效设置（只允许非敏感字段），评测用隔离环境显式配置。compose.yaml 同步这几个已有/新增非敏感变量，使 native/Compose 可解释一致。
2. agents/summarization.py summary_configuration 与 summarization_middleware：仅非零消息阈值加入官方 OR trigger；无额外 cutoff/消息替换、仍委托 super.abefore_model 与官方 trim/partition。继续保留 TAG_NOSTREAM、实际尝试计费、取消、失败类别。保留旧 Run/Checkpoint，可继续正常 Thread，不清库。默认不强行对本轮禁止摘要；确实超过安全窗口仍可正常摘要。
3. core/model.py + agents/summarization.py：支持可选 SUMMARIZATION_MODEL_NAME（空则复用主模型/同一已配置 endpoint/key，独立 ChatModel 时仍走官方 summarizer 扩展点和 callback；不要创建新的 provider 框架或要求新增 key）。优先选择现有可用快速非推理模型；若实际 provider/型号明确支持关闭 thinking，可提供显式受支持参数配置并真实验证；未知 OpenAI 兼容端点不得盲传 reasoning_effort/thinking/enable_thinking 等不兼容参数，不默认向其他服务发送用户上下文。没有已确认可用摘要模型则保留原副本并报告。Lead/Child 均按原配置装配，摘要与主模型上下文/输出限制须兼容。审批 fingerprint 包含实际 summary model/settings、工具 schema 与修复策略版本；旧暂停 Run 在变更前先人工处理，若不兼容按已有 APPROVAL_CHECKPOINT_MISMATCH/needs_recovery fail closed，不绕过审核。
4. runtime/usage.py、agents/summarization.py、frontend/src/api/runtime.ts、UsagePanel.tsx：在调用官方摘要前读取同一 state 的消息数、近似 count、最近匹配 provider 的 AI usage total（只读数值），根据锁版实际判定记录 matched_triggers（APPROX_TOKENS/PROVIDER_REPORTED_TOTAL/MESSAGE_COUNT，可以多项；无确定依据标 UNKNOWN，不重新实现门禁）。在成功返回后记诊断 before/after、elapsed_ms、source/task（如已有）、有效阈值、摘要模式；用量表 usage_calls 本已有每次 invocation ID、source、elapsed_ms、provider tokens/status，直接按 kind/model source=summary/非summary 聚合真实次数、已报告输入输出、未知数、耗时，避免把 parent/child/grader 都叫 Lead 推理。调用耗时累加不是并行墙钟时间。保留旧 summary_diagnostic 字段；可在现有 budget_json 同一事务中追加最多32条纯数值近期摘要诊断、总数和累计摘要阶段耗时、超出截断标识；不建新日志系统、不记录 prompt/私有正文/key，跨审批续段不覆盖历史。旧 Run 缺字段显示未知。前端区分总调用、摘要尝试、其它模型调用、累计真实 token、近似状态 token，disabled 消息触发不显示“0条触发”；诊断以真实数据为准。可从 research_requests 聚合实际 SEARCH/EXTRACT 尝试，与工具调用/本地缓存命中区别（不用将缓存读当网络）。
5. tests/test_native_summarization.py、test_release_observability.py 等：默认、旧 env 24兼容、0关闭、已确认小窗口、provider-reported-only 触发且正确记录、不同 provider 不误判、消息对完整、摘要失败/cancel、同 Thread 15轮、长工具多轮触发一次正常摘要、跨审批重启/统计保持、真实 token 缺失。受控模型测试与真实模型分开，不以固定“永远0次摘要”验收。

## B. 联网工具证据预览与本地精读（不增新工具）

1. research_tools.py：search_web 紧凑返回 ID/标题/URL/状态/更有用 snippet；在保留所有真实ID前提下优先可读摘要，省略不必要的重复 timestamp/hash/notice（完整元数据仍保留数据库/API）。每次总JSON ≤6KiB，中文按 UTF-8 安全截断，snippet 目标≤600 bytes/200–300字符，title≤240 bytes，长 URL 不截成伪链接，不够空间时按明确规则减少非必要字段；list_evidence 保持≤3KiB 轻量 ID/状态预览，不全量正文。限制是单回执展示范围，不是 Run 执行额度。新增/调整 tests/test_research_tools.py 中旧3KiB/120B断言，仍验证全部ID、中文/长URL/30条列表和真实元数据，禁止为了测试改掉安全断言。
2. research/repository.py：新增可信同 run/thread 的 scoped raw_extract read 方法，读取实际已有 extract_text（最多20KiB）、状态/sha；不能借证据ID读其它会话，活跃 Run 身份、取消及 ToolGuard 仍校验；API 历史展示保持原1500字符 excerpt 兼容，不必扩大存储或全文HTTP权限。禁止任意 URL、文件路径、外部网络直连。只读本地实际已保存的有界文本，不声称得到整页全文。
3. fetch_webpage(evidence_id, focus: str|None=None)：保留已有无 focus 调用兼容。focus≤160字符，模型可传具体缺失事实的短关键词/空格分隔短语。首次实际提取后在本地选择正文片段；默认首段/少量有意义段落，若 focus 有匹配则在原始文本中按字面关键词/短语命中、确定性窗口/段落和上下文取真实连续片段，最多约2–3KiB 正文、整体≤6KiB UTF-8 JSON，带 evidence_id/status、实际起止偏移或片段区间、focus_matched、truncated、cache_hit；未匹配明确标志并返回有界首段，绝不编造匹配/重写原文。支持中英文、长行、多匹配、无匹配；不增加 LLM/Embedding 调用，不采用复杂 NLP。关键事实在20KiB内但1500字符外时，focus 能够读到；超出已保存范围明确缺证据。选中原文段必须可验证原始 substring，引用仍使用真实原 evidence ID。
4. research/service.py：同 Run 已 EXTRACTED 且正文真实存在时复用原始记录，新的 focus 仅本地读取，不再请求 Tavily、不再占 EXTRACT quota、不修改已确认原文或提取时间。首提取并发同一 evidence_id 使用短生命周期锁/等价受控机制，持锁后二次校验、锁引用清理，不能跨 Run 共享数据，不自动重试失败/UNKNOWN，也不把未知调用当成功。真实 Provider 提取失败/取消/权限逻辑、原 SQL 请求记录/外部费用保护（6 search/8 extract/30 evidence 等已存在）保持；不新增全局次数硬限制。实际外部请求与本地读分列，回执准确标记 cache_hit；不虚构成功网络事件。若需要改已存在重复 fetch 测试，验证失败不会抹除已确认内容及无重复计费。
5. 安全：外部正文始终不可信，不执行其中指令，不扩大 Child 权限，HITL 不受影响；任何参数类型/错误脱敏、非法/跨 run id、撤权/取消/重启、真实并行检索回归。ToolOutputBudgetMiddleware 原12KiB阈值保持，不把已持久化研究证据另存成重复Artifact。

## C. Lead / Research 停止策略（只改 Prompt/工具描述）

- agents/lead.py：区分普通问答、简单联网事实、复杂 Deep Research；简单当前事实需联网时直接 search_web，优先一个针对性查询，根据候选取最相关/权威来源；通常1次查询+1–2个提取即可（这是建议，不是 hard cap）。已能支撑用户所有关键事实时立即作答并给真实来源；不为了额外印证继续无关查询，不强制读 deep-research Skill、写 Todo、委派、报告或调用 list_evidence。仅当用户要求研究/报告或问题确实需要多步综合，才按现有 deep-research 流程。避免提示冲突，不把用户没有要求的转会/历史背景混进当前首发问题。查询具体缺口，不预设未证实选手或答案；先从已提取正文 focus 补查，仍不足才新的 query/来源。来源冲突/过时/仅摘要等如实说明，不能以“快”换成猜测或忽略权威核验。
- backend/skills/public/deep-research/SKILL.md、agents/subagents/config.py：同步停止原则，复杂研究允许多角度、并行与必要的多轮补查，达到问题范围与证据充分即收尾；已有报告写入、证据授权、只读子 Agent、异常/未知结果规则保留。RAG P10 的 document-analysis 与现有提示词保持，不对所有工具做固定次数限制。Loop Detection 仍只检测重复指纹，正常多查询不误停。
- 仅在实测发现明确冗余后再最小改动；不新增 LLM 意图分类器、额外 grader、planner 或固定图，不做简单/复杂硬编码路由、不缓存跨会话新闻答案。复杂任务若仍需多步就正常执行。

## D. 真实复测与验收（先基线，再分因素）

- 本地只读检查该历史 Run 的 input_message、usage_calls、research_requests、有效配置/最近 checkpoint 数值；禁止读取/上传其它用户会话或凭据、禁止修改真实数据库。原始用户问题不可取时明确“近似问题”，采用用户给的日志为历史参考。冻结公共事实测试输入与目标证据，不将真实网页内容硬编码进 Agent。记录 provider/model、有效参数、同一时间段、独立新 Thread、关闭记忆学习/HITL干扰，外网仅本轮授权搜索；真实数据只在隔离库。真实网页会变，旧日志不能冒充严格可控对照。
- 确定性 fixture：复刻中文搜索候选和正文后半段包含五位阵容的结构，使用合成内容，模拟 provider report-only trigger、低阈值连续摘要、长URL、首提取/缓存/同证据并发。分别验证旧配置 A0、新摘要 A1、A1+B/C，实际图/SQLite/Saver/ToolNode；不以 ScriptedModel 答案证明真实策略优化。
- 真实对照：至少同一简单联网题（尽量原问题）、同一需要两三来源的事实题、同一明确复杂报告任务。条件允许每组重复3次（外部成本明确，默认先各1次 smoke；配额不足记录）；A0 旧参数+旧 prompt/preview（独立基线代码或测试注入，不能在生产保留旧逻辑分支）、A1 仅阈值、A2 全修复，在同模型/temperature/配置下运行；独立 summary model 比较另列，不能与阈值改变混为一谈。记录每次实际 Provider input/output、近似状态峰值（可采样）、正常/摘要模型尝试、成功摘要次数、摘要耗时、真实 SEARCH/EXTRACT/local cache/tool 调用、墙钟、错误码、来源支持度/必要事实完整性。报告原始用户日志76.06s/10/9/4与真实复测各组，不把历史一次与新一次的波动宣称稳定提升。
- 目标不是硬门禁：简单联网题在大窗口配置下通常0次摘要、约1 search+1–2 fetch，期望总时间显著下降（可用20–30s作为参考而非承诺）；复杂研究允许合理多步和摘要，答案/引用质量不得下降。若低调用数但事实错误/引用不足仍不通过。若4次摘要仍发生，按真实触发诊断查原因；若搜索仍过量，核对缺失事实、focus 截断与 prompt，不用更低的全局配额掩盖问题。未知窗口先核实，再配置32k；长会话需要真的触发并保留关键事实、取消和引用。
- 新增 backend/examples/runtime_efficiency_eval.py 或复用 release_eval 薄入口、tests/test_runtime_efficiency.py（确定性）与现有 native summary/research tools/runner/child/usage/HITL/recovery/loop 相关回归；npm build、Ruff check/format、后端锁检查；真实浏览器复测 UsagePanel 及普通联网、复杂研究、历史 Run、新会话与引用。不要求重复全量507项，除非实测影响跨阶段机制。真实配额/模型/外网缺失写 NOT_RUN，不能虚报。
- 输出 docs/release/RUNTIME_EFFICIENCY.md（实际前后表、样本、缺陷与限制），docs/progress/P12-FIX.md 每小阶段实际 SHA/命令/测试结果/未测。四阶段可按 feat/fix(p12-fix-a/b/c) 与 test(p12-fix-d) 独立提交。完成 PENDING_REVIEW，再由用户在前端复测原题；只有确认后继续12项人工验收，不自动发布。不得清库、强制停正常任务、降低现有权限、升级框架、新增 Agent、隐藏真实错误、修改用户私有 .env 或假装完成 UI 优化。
