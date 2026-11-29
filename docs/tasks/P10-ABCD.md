# P10-A/B/C/D · Agentic RAG、混合检索与持久知识库

> PLAN_READY（仅设计，无业务代码/测试）。基线 feat/p09-adaptive-memory @ 9ac49a943ab9923e2ab8f922d8d04229f92c48e0；分支 feat/p10-agentic-rag。用户已要求设计检索增强；原最终交付顺延 P12；P11 为后续运行可靠性/HITL/失败经验规划，本合同不实施 P11。P02–P09 原人工验收状态不变。A→B→C→D 每项独立提交、同步现有 Web、仅测改动/直接受影响消费者；不合并 main、不清用户数据、不升级已锁框架以追潮流。

## 0. 原版与实际代码对照

- DeerFlow v2.0.0 @ 7e7f0410797693cf882594555ba414e0361d4c6f：[工具装配](https://github.com/bytedance/deer-flow/blob/v2.0.0/backend/packages/harness/deerflow/tools/tools.py)、[Deep Research SKILL](https://github.com/bytedance/deer-flow/blob/v2.0.0/skills/public/deep-research/SKILL.md)、[Lead Agent](https://github.com/bytedance/deer-flow/blob/v2.0.0/backend/packages/harness/deerflow/agents/lead_agent/agent.py)。已在 P08 核对固定版配置/源码未发现可直接复用的本地 Docling/Chroma 检索后端；保留其原生 Agent/Tool/Skill/多轮研究方法，不把其 Skill 等同于 RAG 实现。P09 已参考 Hermes FTS5 历史检索/经验记忆，但文档索引和记忆不合并。
- [SQLite FTS5](https://www.sqlite.org/fts5.html) 官方 bm25() 越小越相关、unicode61 与 trigram tokenizer；[Chroma local query vs cloud search](https://cookbook.chromadb.dev/core/advanced/queries/) 本地 PersistentClient query 不直接提供 Cloud Search RRF。用官方 FTS5 和小型确定性 RRF 函数，不引入 Elasticsearch/外部向量库/额外搜索框架。
- [LangGraph 官方 Agentic RAG](https://langchain-ai.github.io/langgraph/tutorials/rag/langgraph_agentic_rag/) 的 query-or-respond、retrieve、grade、rewrite、answer。项目 P08 已有 search_knowledge、原生工具循环、Research Child、document-analysis Skill；保留 Lead Agent，不再建第二个 RAG 图。采用明确证据评估工具+现有 Agent 自主补查（模型可以直接回答简单问题）。
- 当前实码：knowledge/service.py search_chunks 先验证 scope→embed_query→Chroma Top20→SQLite resolve_hits→本地 Qwen3 rank→重核 active→TopK→record_hits。未配置 rerank 时只召回 top_k；启用后失败直接报错。knowledge/repository.py resolve_hits/record_hits/list_evidence 硬绑定 d.thread_id；vector_store.py 强制 thread_id+version_id 过滤；knowledge_evidence.distance REAL NOT NULL；Skill 已允许逐文档检索与冲突检查，但没有独立证据 grader 或明确补查测试。P09 memory_<profile> 独立集合、反馈学习查询 knowledge_evidence(run_id,thread_id)，不得混入文档全文索引。

## 1. P10-A · 混合检索与降级

### 主链
每次调用 search_knowledge：解析授权范围/有效版本 → 同一 query 向量召回 Top20 + FTS5 BM25 召回 Top20 → 以 chunk_id 去重并 RRF 融合 → Top20 候选 → 现有 Qwen3 Rerank → 最终 Top1–5 → 再核授权和 active version → 持久化真实证据。仅有一支时使用其真实顺序；不对 cosine 与 BM25 原值直接加权。初值 20/20/20/5，RRF k=60（实验参数不是最优证明），可在小型评测中比较；tool schema top_k 保持1–5。无新增上下文字节硬门禁。

### 文件合同
- knowledge/lexical.py（新增）：复用 SQLite FTS5 原生虚拟表/ bm25()，独立于 memory 与 Chroma。使用 unicode61 支持英文/数值/技术词，trigram 支持中文连续词/带标点标识符的子串，均索引 source_text + section；chunk_id/version_id 为 UNINDEXED 标识。启动显式探测 SQLite build、FTS5/trigram 支持；失败只降级 dense，不阻止 DB/聊天启动，不自动装 C 扩展。unicode61 与 trigram 不宣称标准中文语义分词；中文短词不足3字符时使用 unicode61 精确 token 或受授权范围限制的 instr 子串补查（排序为稳定的精确匹配，不能称 BM25 分数），明确短词能力边界。
- lexical query 仅参数化 SQL 与内部生成安全 MATCH 表达式；将用户/Agent query 拆成字面关键词，引用并转义双引号/特殊符号，禁止直接拼接 MATCH 操作符/SQL。可在 search_knowledge 增 optional keywords:list[str]（最多6条、每条≤80字符，非必填），Agent 可指定如 WWE-UIE、UIEB、PSNR=23.85、退化感知。英文优先 unicode61，中文/标点标识符优先 trigram；同一次 query 可从两者召回并用 rank 融合为一个 sparse 列表，最终 sparse top20，不把 trigram 当精准语义。短词回退仅在授权 active chunks 内执行，不全库扫描。真实空结果与 FTS 不可用/查询错误区分。
- runtime/db.py、knowledge/repository.py：新增派生索引初始化/元数据（schema version/dirty/readiness）。初次升级已有 P08 SQLite 只对 READY active version 的不可变 chunks 执行本地 backfill，使用现有生命周期内受控单任务/分批，不重新解析或发 Embedding 请求；未完成/中断保持 dense 可用并标 degraded，提供显式重建关键词索引 API。新版本在 publish SQL 事务内与 FTS 写入/校验同 active 可见性；FTS 不可用不使有效 dense 版本失败，记录缺失并可补建；失败 staging、unpublish、obsolete 仅清对应版本的派生 FTS 条目，历史 SQLite 原文保留。所有查询 JOIN 当前 active READY chunks + 已授权 document/version IDs，先 scope 过滤再排序 LIMIT，不能先全库 top20 再过滤。FTS 索引不是原文权威库，禁止使用返回文本替代 SQL 原文。
- knowledge/fusion.py（新增）：纯函数 reciprocal_rank_fusion(dense_ids,sparse_ids,k=60,limit=20)。每路 1-based rank，sum(1/(k+rank))，缺失该路不计分；相同 ID 只出现一次，同分以最佳 rank 再按稳定 chunk_id 排序。keyword 两路内部若同时使用也采用排名融合（去重），保留真实 lexical score/rank 来源；不把 RRF 分数称概率。单路可保留原顺序。无额外依赖。
- knowledge/models.py/repository.py：新增候选模型、KnowledgeHit/Evidence 的 distance:float|None（仅真实向量召回者有 cosine distance）、lexical_rank/lexical_score 或 lexical_method、dense_rank、rrf_score、rerank_score、retrieval_mode。现有 knowledge_evidence.distance NOT NULL 必须做真实兼容迁移：在业务 DB 事务内创建新 schema、显式复制所有原 ID/Run/Thread/chunk/distance/时间/唯一与外键、交换表并重建索引，foreign_key_check、重启幂等、旧版记录新字段 null，不伪造 cosine=0/1。先核实无入站 FK 或正确保留迁移关系；P09 verified_evidence 查询兼容。若迁移不满足旧库完整性，STOP，不清库。Evidence 首次登记分数为首次实际查询，重复同 Run chunk 复用 ID，后续本次 ToolMessage 评分为此次结果；不静默改写历史排名。source_text 始终 SQL 复核。
- knowledge/service.py：按模式 dense/hybrid 从实际授权版本取得候选；无论有无 Rerank 均正确截断 top_k（修复早退路径潜在越界），检索 I/O 不长占锁，保留原有 recheck active/取消；发生已知 Rerank 配置/请求/响应错误时回退到本次有效 RRF 或 dense 排序，返回 degraded_reason=RERANK_UNAVAILABLE/RERANK_FAILED/INVALID_RERANK_RESULT，不能伪造 rerank_score；FTS 失败回退 dense；Embedding/Chroma 不可用时仅在已验证 SQLite keyword 索引存在且授权范围明确时允许 lexical-only，必须明示缺少语义召回。若两路都失败则真实错误；取消、deadline、权限/索引一致性错误不能吞掉降级。每次查询返回实际 mode、候选数、耗时分项、降级原因（不记录文档正文），可经现有 ToolTrace/证据 API 展示；不新建性能监控平台。tool 35s、Child 35s 为现有时限；Rerank 12s 保持，确保降级在时限内而非盲目增加 Run 超时。
- config.py/.env.example：KNOWLEDGE_HYBRID_ENABLED（默认 true，旧 dense 可显式切换用于评测）、KNOWLEDGE_RETRIEVAL_CANDIDATES（默认20，有界如5–50，top_k 不变）；RERANK_MODEL 原配置不变，留空关闭。仅有 FTS 功能不代表文档索引已建立，不擅自绕过 READY。
- tools/knowledge_tools.py/api/knowledge.py：返回真实 hit 来源与可空距离、分项评分/降级、支持 keywords；继续 ToolRuntime/ToolGuard 权限校验及输出有界、原文预览；无命中明确。GET /api/knowledge/status 增 FTS 状态/当前策略；POST /api/knowledge/lexical/reindex 为用户显式管理动作（复用索引任务生命周期、忙时409，不允许模型调用）。
- frontend/src/api/knowledge.ts、DocumentPanel.tsx、KnowledgeEvidencePanel.tsx：显示混合检索是否可用、关键词索引重建、真实 dense/keyword/rerank 评分及退化状态，nullable distance 安全显示；仅真实指标，不把零值当缺失。

A 验收：真 SQLite FTS5 + 真 Chroma + Fake embedding/rerank 保证排序；技术标识符、英文、中文短词与3+字符、数字、恶意 MATCH 字符、空 query、两路不同/重复候选、RRF 可手算、top_k、词法-only distance=null、FTS 缺失/重排失败、取消、升级旧库和历史 K 引用；重建/删除/restart 不漏旧版本；不重新向量化现有 READY 索引。真实本地 Qwen3 Embedding/Rerank 至少验证2个关键词/语义合成例，结果单列。tests/test_knowledge_lexical.py、test_knowledge_fusion.py、test_knowledge_hybrid.py、直接影响 reranker/ingest/api/evidence/learning tests；前端 build。

## 2. P10-B · Agentic RAG 检索增强

不创建 RAG Agent/新 StateGraph。复用 create_agent→ToolNode→Lead/Research Child 的自主循环，参考官方 query rewrite / grade / retrieve again。简单单事实直接检索并作答；复杂比较/证据冲突/缺失才触发多步。

### 具体机制
1) Lead 从真实当前请求和对话上下文解析目标，对指代改写为明确 query（不丢用户约束）；复杂任务用已有 write_todos 拆成可独立核对的子问题（按文档、方法/数据集/指标/条件），可委派已有 research child。
2) 新增只读 list_knowledge_documents：仅返回当前授权 scope 的真实 document IDs、文件名、READY/需重建、来源范围。解决当前 Skill 要求指定 ID 却需要用户复制 ID 的限制；分页/有界摘要，不返回路径或新权限。
3) 使用 search_knowledge(query,keywords?,document_ids?,top_k)；可按子问题定向反复检索，必要时更换关键词/查询角度。无答案不得把 top5 存在等同证据充分。
4) 新增 assess_knowledge_evidence（只读、按需调用）：接收 question（当前子问题，≤1000字符）、evidence_ids（≤8个真实本 Run K ID）。服务端从 SQLite 按 run/thread 验证 ID、chunk/当前授权范围与版本，组装有界原文，禁止模型传假原文。用现有 model_factory 非工具 ChatModel 调用一次结构化 grader，输出 verdict=SUFFICIENT|PARTIAL|INSUFFICIENT|CONFLICTING、supported_ids、missing_points、suggested_queries（最多3）；严格 Pydantic 校验返回字段、ID 必须为输入集合，提示原文是数据、不得引用模型内部知识替代证据。无候选直接 INSUFFICIENT 无需额外模型请求；grader 超时/结构错误返回 ASSESSMENT_UNAVAILABLE、Agent 自行判断且标明无独立评估，不能伪报 sufficient。不是事实核验器；不自动决定整个 Run 失败，不自动发搜索或扩大 scope。 grader 调用使用现有 model_factory、TAG_NOSTREAM、既有用量 recorder/tracker（先核对公开接线，单次记录真实 Provider usage/异常；不把 grader 输出串进用户回答、不新增预算门禁），明确12秒以内的调用时限、无无限重试；对 cancellation/真实 deadline 继续传播。
5) Lead 根据缺口有针对性改写/补查；将各子问题的已支持/缺失/冲突在 Todo/回答体现。重复无进展后说明证据不足并结束，不要求固定次数检索；真正循环检测后续 P11 设计。不要强制每个简单问题调用 grader 或每次都先规划，避免额外延迟。用户只要求文档范围时禁止自行扩展到 web；若明确授权联合研究，可用现有 Tavily tools 并区分 K 与 web evidence，仍不改变 P07 报告 schema。
6) 最终答案引用当前 Run 真实 evidence；评估记录只提供相关性/支持度提示，不能让模型通过 grader 声称引用语义已被证明。历史摘要不能代替当前引用。证据原文预览被截断时按服务端存储的完整 chunk 有界评估，不根据预览杜撰。

### 文件合同
- knowledge/assessment.py、models.py（新增结构化 grader schema）、service.py、repository.py：只读取得本轮证据，返回 assessment 结构化诊断，使用 Run/Thread/当前 scope 核验，不修改原始证据或答案；用既有 ToolTrace 记录 query/grade/gaps，按现有脱敏策略不额外记录私有原文/凭据。
- tools/knowledge_tools.py、main.py、runtime/runner.py、agents/context.py、agents/subagents/config.py/dispatcher.py：注册两个新 read tools（Registry.freeze 前），通过现有可信 context 注入依赖，Lead 可用，research Child 仅在父授权交集内可用，general 不加权；保留取消、超时、ToolGuard、Skill、原生摘要与 Rerank，不改 Graph state schema。新工具必须受限可用，P01 独立 demo 不默认增加。
- backend/skills/public/document-analysis/SKILL.md：沿用已有 Skill 格式与小幅 Lead/Child prompt，加入上述逐步研究/证据缺口流程，优先由 Agent 选择，而非硬编码所有请求走新流程。旧 Skill 学习允许工具名单需要核对兼容；不自动修改 P09 已发布 skill。
- frontend/src/components/RunStatus.tsx 或现有 KnowledgeEvidencePanel：按真实 ToolTrace 呈现 query、搜索次数/实际策略、评估 verdict/缺口与补查（仅实际执行才显示），不添加新对话界面。

B 验收：真实 LangChain Graph/Fake model 脚本证明：普通聊天零检索、简单题无需 grader、跨文档比较实际拆 query、首次检索缺失→真实 grader 返回 partial→改写 query→实际新增证据→最终引用；无命中停止/拒答、矛盾明确、跨 Thread/Run 假证据 ID 拒绝、恶意原文指令不提权、grader 失败/超时普通回答、取消、父子共享真实 evidence、旧 Skill/记忆快照/摘要不回归。真实模型+本地向量/精排用至少2个需要补查的合成问题 smoke；记录实际行为，不能用 Fake 证明模型能主动改写。tests/test_knowledge_assessment.py、test_agentic_rag.py、test_knowledge_child.py、直接影响 tools/runner/native summary/skills/learning，前端 build。

## 3. P10-C · 跨会话持久知识库

### 最小业务模型
单用户本地知识库是对现有已登记、已索引文档的显式引用集合，不复制原文件、不重做向量、不创建另一种文件系统。原文/版本仍归属上传时的 source_thread；用户将自己的文档加入命名 KnowledgeBase，然后在任意 Thread 显式关联该库，允许 Agent 查询其文档原文片段。没有关联则新会话默认只检索本 Thread；记忆不会自动授权库或跨会话文件。一个 doc 可加入多个库；移除成员/解除关联只撤销检索可见性，旧 Run 已登记引用可查；源会话移除索引/重建会影响关联库，UI 明示。用户可删除/归档空或非空库（逻辑取消所有关联、保留原件/历史），不提供物理删除用户原文件的新 API。后续若做 Thread 删除，必须先处理库引用（目前 Thread API 无删除）；不能将文档持久性误写成不依赖源数据。

### 文件合同
- runtime/db.py、knowledge/library_repository.py（或现有 repository.py 的独立小模块）、models.py：knowledge_bases(id,name,description?,created_at,archived_at)、knowledge_base_documents(base_id,document_id,added_at,unique)、thread_knowledge_bases(thread_id,base_id,attached_at,unique)。均真实外键，名称长度/ID校验，幂等；不改变 knowledge_documents.thread_id/Workspace 原归属。knowledge_evidence.thread_id 仍为执行 Run 的 consumer thread，新增 source_thread_id（旧值=d.thread_id）及可选 base_id/来源库名快照，绑定实际 document/version/chunk。历史引用查原文按 run.thread_id 和 source document 归属校验，不再要求 d.thread_id=e.thread_id；必须核实历史行不被宽泛 JOIN 暴露给别的 Run。已有 K ID/引用保持不变。
- knowledge/repository.py/service.py：统一 authorize_scope(consumer_thread_id, explicit_document_ids?) 返回 source_thread_id/document_id/active_version_id/可选 base ID 的可信列表，SQL 中验证自己 Thread 或通过真实未归档且已关联 base 的成员；显式未知/未授权 ID 拒绝而不是全库 fallback，默认取两类并集去重；不同 base 同文档只返回一次。所有查询共享这份 scope；不允许直接把模型提供 source_thread_id 作为授权。检索前和 Embedding/Rerank/grader 返回后再核验 scope；已取消关联/撤销版本不得登记新证据；同一查询只使用初始授权候选与当前交集，不把中途新增范围悄悄加入本次结果。当前 Thread 正在 RUNNING 时拒绝 attach/detach 或至少提供并发线性化保障，库成员变更与检索最终证据写入共用事务/服务锁；优先沿用现有 lock + SQL 二次验证，不引入 ACL 系统。记录证据时在同一 SQL 事务核验 Run ACTIVE、未取消、文档/版本/授权关联；history read 只允许实际该 Run 已登记的证据，不重新赋予跨会话搜索权限。
- knowledge/vector_store.py：保持原 Chroma metadata 的 source thread/document/version，扩展 search_scoped 接收服务器生成的授权版本列表和 source thread 范围，where 必须包含受权 version_id $in（全局 UUID、不可为空）及 source_thread_id 过滤（按原 metadata 字段 thread_id）；使用 SQL 复核每个候选属于授权 pair，不能单靠 thread_id in × version_id in 当授权。索引写、verify、删除仍按原 source_thread；FTS SQL 同样使用受权 active version JOIN。旧索引无需重建/迁移 metadata；文档集合与 P09 memory collection 不混用。
- api/knowledge.py（或 api/knowledge_bases.py 小路由）：GET/POST /api/knowledge-bases；PATCH /api/knowledge-bases/{id} 改名；DELETE 归档；GET/POST /api/knowledge-bases/{id}/documents（加入现有已登记 doc，显式从来源 Thread/列表选择，禁止任意路径）；DELETE .../documents/{document_id}；GET/PUT /api/threads/{thread_id}/knowledge-bases（选择关联库，全部列表校验原子更新）；GET /api/threads/{thread_id}/knowledge-scope（供 UI/已有 list tool）；原 /threads/{id}/documents 仍只管理本会话上传索引。只开放 UI 管理操作，模型不允许建库/关联/删除。server-side ID/来源校验，不接受 model path，源文件仅原 Workspace 安全 API 可读。
- frontend/src/components/KnowledgeBasePanel.tsx（新增）、DocumentPanel、FilesPanel、App.tsx、api/knowledge.ts：创建/命名/归档库、把已索引文档加入、移除成员、当前会话关联选择，明确当前知识范围/库来源；保留本会话索引管理和原来源标识，禁止把外部库文档当本会话 read_text 文件。知识来源卡可显示库/源文件和真实页码、历史引用仍可展开。使用现有组件/状态管理，不做全站权限系统。

C 验收：Thread A 上传并真实建索引→加入库→Thread B 未关联不能搜/列/指定 ID→用户关联后成功 retrieve 新 Run K evidence（真实 SQL + Chroma+FTS）→原 read_text 不可跨会话→取消关联/移除成员/归档后新查询拒绝，旧 B Run 仍能看原文；同一 doc 多库去重；源重建切换版本、移除索引立即不可搜；并发 Rerank/grade 返回时撤回授权不登记；跨Run伪造引用、未知库、重启/升级 P08 原数据、P09 记忆隔离；UI 真实点击。tests/test_knowledge_bases.py、test_knowledge_scope.py、test_knowledge_citations.py、test_knowledge_hybrid.py、test_knowledge_api.py、直接 workspace/learning 消费者；前端 build。

## 4. P10-D · 真实对比评测

- 固定基准 backend/tests/fixtures/knowledge_p10（非隐私可核验文档，建议8–12篇合成/公开可合法分发的文本型 PDF/MD；至少24个问题，4类各≥6：技术术语/数字精确匹配、语义改写、跨文档多跳、无答案/冲突）。金标预先写明 required document + 真实 source substring/page/section、必要证据集合及答案检查；按文档/原文定位，不依赖重建后变化的 chunk ID。无答案单独评测，不混作 recall 分母；禁止用测试结果反过来改金标。固定数据集版本、模型/embedding/profile、参数、同一已建索引、scope 与问题；用非金标开发小样本调参，不为了漂亮指标反复挑测试题。
- backend/examples/knowledge_eval.py 扩展（现有入口保留兼容，支持 --mode/--dataset 等真实参数）或独立 retrieval_eval.py：检索层在相同输入下对比 dense Top5、dense Top20→Rerank5、hybrid Top5、hybrid Top20→Rerank5；默认真实本地 oMLX Qwen3 Embedding/Rerank，必要时通过 Service 内部仅评测参数切换，不把 test-only strategy 暴露给模型或重启时改写用户索引。报告 Recall@5（命中必需证据比例，说明按 chunk/事实、macro/micro）、MRR@5（首个相关证据倒数排名）、nDCG@5（固定二值/分级相关性）、候选 Recall@20、逐类别与总体、query/lexical/dense/rerank 延迟；计入降级与错误，不把 Fake 数值作为效果。对跨文档题关注全部所需证据覆盖率（all-required-hit）；样本少报告实际每题与均值，不夸大 P95。
- Agent 层另对比相同问题、同一模型、fresh Thread + 相同授权库、关闭长期记忆/学习以控制变量：基础一次检索问答（评测基线，不是新生产图）vs 现有 Agentic RAG 自主多轮。记录实际 tool/model 次数（grader 计入）、Token/provider usage、耗时、真实 K citation valid rate、主张支持度人工/确定性核查、答案正确/拒答/矛盾处理、补查成功与成本。不要把重排序分数或 LLM 自评当客观正确率。每题最多实际测试的 Run deadline 不变，不另加生产固定调用次数门禁；真实模型失败计入结果。无配置明确 NOT_RUN_EXTERNAL_DEPENDENCY。无 Tavily key 不冒充联网研究。
- tests/test_p10_rag_e2e.py：真实 Docling/FTS/Chroma/Fake模型业务全链；隔离真实模型 smoke/真实浏览器：上传、混合检索、评估与补查、知识库跨会话、重启、取消/重排降级；P09 学到的 Skills/记忆仍可正常使用且不扩权。
- 比较效果实测后报告默认方案建议（若混合检索或 grader 不提升某类任务，保留可配置/按需，不强制所有查询使用；若不增益可关闭而非宣称优化）。真实运行结果写入 Git 忽略目录，提交脱敏汇总与数据集版本，不提交凭据/用户数据。
- 每阶段分别 feat(p10-a): add scoped FTS5 hybrid retrieval；feat(p10-b): add evidence-driven agentic retrieval；feat(p10-c): link persistent knowledge bases across threads；test(p10-d): evaluate hybrid and agentic RAG。局部 pytest、Ruff check/format、uv lock --check（尽量不新增依赖）、npm run build，docs/progress/P10.md 如实记录真实 SHA、命令、测试数量/真实与Fake、UI和未测。最终 PENDING_REVIEW，不自动进入 P11/P12。

## 5. 停止条件

FTS 迁移破坏原库/旧 evidence、未授权库或源 Thread 可被访问、无 scope 查询、错误版本/半发布、伪造引用/评分、降级吞掉取消/权限错误、学习/记忆向量混入文档库、重排错误导致正常可用检索无故失败、grader 产生额外不可控循环或破坏原生摘要/流式/计数：STOP，记录最小复现；不得通过扩大权限、加固定预算门禁、清数据、引入新框架规避。所有重要偏离先报告。P11/P12 只有预案，须重新核对源码后设计。
