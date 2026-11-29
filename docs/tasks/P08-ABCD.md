# P08-A/B/C/D · 多文档 RAG 逐文件实施合同

> 当前状态：PLAN_READY，仅设计。基线 refactor/p07-native-summarization @ 3e9ad353ec332905f7c1391a5506b84d5acb253c；工作分支 feat/p08-document-rag。P07 保持 PENDING_REVIEW；未重新执行其测试或公网验收。P08 只补文档检索能力，不重构 Agent、摘要、Run、ToolGuard，不自动进入 P09。每阶段单独提交、仅测新增/改动和直接受影响调用方、同步已有 Web 测试台。保留本地未提交中文注释和用户数据。

## 0. 原版对照（先查原版，再做最小扩展）

固定参考 bytedance/deer-flow v2.0.0：
- [tools/tools.py](https://github.com/bytedance/deer-flow/blob/v2.0.0/backend/packages/harness/deerflow/tools/tools.py)：get_available_tools 根据配置、工具组及运行能力组装 BaseTool。沿用项目已有 ToolRegistry / ToolPolicy / ToolGuard，不增加第二套工具框架。
- [deep-research/SKILL.md](https://github.com/bytedance/deer-flow/blob/v2.0.0/skills/public/deep-research/SKILL.md)：多角度搜集、读取来源、核对冲突再综合；沿用其研究方法，用已有 SKILL.md 按需指导文档问答，不把该 Skill 当作向量数据库实现。
- [config.example.yaml](https://github.com/bytedance/deer-flow/blob/v2.0.0/config.example.yaml)、[lead agent](https://github.com/bytedance/deer-flow/blob/v2.0.0/backend/packages/harness/deerflow/agents/lead_agent/agent.py)：继续使用原生 Agent 和 SummarizationMiddleware。本轮核对的固定版本配置没有本地 Docling/Chroma/embedding 配置；未确认有可直接复用的完整本地向量库，不能声称原版没有任何 RAG。若发现固定版本更合适的现成接入，先报告再决定，不跟随 default branch 未审核实现。
- 必要差异：P08 沿用原项目已批准的 Docling + Embedding + Chroma 方案，为当前本地 Workspace 补解析、索引和检索适配。原版 Agent 机制不变；不自研向量算法、分布式调度、GraphRAG、重排序框架。
- 官方参考：[Docling advanced options](https://docling-project.github.io/docling/usage/advanced_options/)、[Docling pipeline options](https://docling-project.github.io/docling/reference/pipeline_options/)、[OpenAIEmbeddings](https://reference.langchain.com/python/langchain-openai/embeddings/base/OpenAIEmbeddings)、[Chroma collections](https://cookbook.chromadb.dev/core/collections/)、[Chroma constraints](https://cookbook.chromadb.dev/core/system_constraints/)。具体依赖版本须用 Python 3.12、现有 uv.lock 实测并锁定，不盲目升级 LangChain/LangGraph/P07。

## 1. 最终业务链与范围

用户上传两份或多份 PDF/MD/TXT → 在现有 FilesPanel/DocumentPanel 点“建立索引”（明确文档文本将发送给配置的 Embedding 服务）→ 现有 Workspace 校验文件归属和 SHA → Docling PDF 结构解析/文本直接解码 → 页/章节内分块 → OpenAIEmbeddings 批量向量化 → Chroma 本地持久索引 → SQL 标记 READY → 用户在同一个 Thread 提问 → Lead 调用 search_knowledge(query,document_ids?,top_k=5) → 检索当前 Thread READY 文档的真实片段 → 保存 Run 内知识证据 ID → 模型直接回答并用 [K:UUID] 引用 → UI 显示真实文件/页码/片段；复杂比较可委派已有 research Child，只读检索并回传 IDs。追问仍使用 P07 原生摘要和 Checkpoint，旧 Run 证据不得直接充当新 Run 引用，重新检索即可。

只支持现有上传的 .pdf（有文字层，非扫描 OCR）、.md、.txt；CSV/JSON 仍由 P03 原工具处理。先实现向量检索 top_k=5（1–5），不加入 Hybrid/Rerank/多模态/图谱、知识库分享、外部知识库产品、模型自动建库、单独 RAG Agent、全新 LangGraph。P07 网络报告仍只接受其 web evidence IDs，P08 本期主要交付带引用问答；不把 K ID 混进 P07 报告 schema，普通 Workspace 写文件功能不变。尚无实验支持的相关性阈值不硬编码为准确率或概率；无证据或片段不能支持问题应如实说明不足。

## 2. 现有代码与必须沿用的接口

- workspace/models.py: FileRecord(id,thread_id,mime,size_bytes,sha256,storage_key), PDF 10MiB / 文本 2MiB / Thread 50 文件及 30MiB。workspace/service.py 已有 _read_registered(record) 安全读取；repository.get_file_for_thread(thread_id,file_id) 校验归属；storage.read_registered 验证 O_NOFOLLOW、实际大小、SHA。P08 增公共 read_document_bytes(thread_id,file_id) 返回 (record,bytes)，仅 UPLOAD 且允许 MIME；复用上述检查，不调用已有 read_text 的64KiB限制去读取 PDF，不向模型/API暴露 storage_key/path。
- main.py 的 lifespan 构造 Workspace、ResearchService、ToolRegistry，register_* 后 freeze，再构造 SkillCatalog 与 RunService；知识服务按同样顺序装配，关闭时先停止接单并等待有限的索引任务清理，再关闭存储/DB。
- agents/context.py 的 AgentRunContext / ChildContext 增可选 knowledge_service；ToolRuntime[WorkspaceContext] 仅业务参数可见，服务端用真实 context 校验同 Thread/Run/Policy；tools/executor.py 的现有 ToolGuard 已支持 Child read-only。agents/subagents/dispatcher.py 依据 role whitelist ∩ 父可用工具 ∩ Registry 生成 child policy；research 可额外获得 search_knowledge，general 保持不变，知识工具可用性独立于 Tavily。
- runtime/runner.py 注入服务；保留 ObservedSummarizationMiddleware、Usage 纯观察、原生 ToolCall 配对、SSE/Checkpoint/Cancel，不新增任何字节累计门禁。知识证据是 SQL 业务数据，不要求摘要保留所有原文，允许再次检索恢复。
- frontend/src/components/FilesPanel.tsx 已有上传/刷新/Artifact 下载；复用当前 Thread 和 Run 切换，DocumentPanel 可作为其子面板；Run 结果的知识证据通过单独只读 HTTP 获取，不加入另一套聊天组件。

## 3. A · 文档解析与分块（真实解析，未向量化）

文件职责（相对 backend/src/minideerflow，测试相对 backend）：
- pyproject.toml / uv.lock：只新增必要 docling、chromadb（可 B 再加 chromadb），兼容锁版 Python3.12；优先保留现有依赖版本。验证 macOS arm64 与当前开发环境安装、实际 Docling 模型缓存/首次下载需求；不可将首次下载失败伪装解析通过。无模型资源时稳定报告 unavailable；未配置知识服务不影响旧聊天启动。运行 uv lock --check、uv sync --locked --group dev，记录依赖变化与实际 API。
- workspace/service.py：新增上述安全二进制读取入口；只读取可信 FileRecord，检查真实哈希和 MIME；解析器只接收这些字节。PDF 用私有 TemporaryDirectory 内固定文件名或锁版支持的 DocumentStream(BytesIO)，不让 Docling 读取任意模型路径、URL、远程资源或附件链接。
- knowledge/models.py：ParsedDocument、SourceBlock(text,section,page_numbers,source_ref,offset/line_range)、ChunkRecord(id,document_id,version_id,ordinal,text,section,page_numbers,source_ref,source_offsets)、DocumentRecord/IndexVersion；页码为实际 PDF 物理页（1-based），打印页码不做推断；Markdown/TXT 页码 null，保留真实行号/offset；缺 provenance 标为 null，多个页码明确记录而非编造单页。
- knowledge/parser.py：PDF 使用 DocumentConverter + PdfFormatOption/PdfPipelineOptions（锁版实测 do_ocr=False、关闭不需要的图片/远程处理，文本型 PDF）；检查 ConversionResult.status，非成功/空文字明确失败，不把 PARTIAL_SUCCESS 当完整成功。iterate_items() 提取真实 TextItem/标题/段落及 prov.page_no 等位置，表格仅在真实结构与位置可靠时提取，否则说明不支持；不靠 Markdown 字符串推断 PDF 页。MD/TXT UTF-8 strict 解码、原文行号；不解析外部链接/执行 HTML。解析为同步 CPU 工作，通过 asyncio.to_thread 执行，单任务并发，Docling timeout/page limits 按锁版能力设定；不要以取消 await 等于已停止底层线程。
- knowledge/chunker.py：简单确定性的章节/段落分组，尽量不跨物理页；对过长块按文本边界切分，目标上限1200字符且1600 UTF-8字节、约150字符以内重叠（按实际字节预算缩短，保证推进），保留原文切片位置。不是新分块框架；不丢字符、不悄悄截断文件。chunk_id=稳定 hash(document_id,version_id,ordinal,source_text_hash,位置)；重复输入同版本结果一致。为便于向量召回可加标题作为 embedding_text，但展示引用始终 source_text。若跨页项无法可靠拆分，保留真实 page_numbers 集合。
- knowledge/repository.py / runtime/db.py：增量创建 knowledge_documents（thread_id,file_id 唯一、原文件SHA、active_version_id、最近尝试状态）、knowledge_index_versions（version_id、document_id、parser/chunker版本、embedding_profile、status/error_code、chunk_count、时间）、knowledge_chunks（不可变原文及位置）。使用真实外键/现有事务，不改旧表。版本状态 PARSING/PARSED/EMBEDDING/READY/FAILED；A 仅到 PARSED，永不宣称已索引。失败清理本次未发布数据或保留明确 FAILED 记录。
- knowledge/service.py / api/knowledge.py / main.py：仅一个索引处理任务；复用 lifespan 管理 asyncio.Task，POST 返回202、SQL记录任务状态，GET轮询。A 实现解析预览：POST /api/threads/{thread_id}/documents/{file_id}/index 执行 parse+chunk，GET /api/threads/{thread_id}/documents 返回实际 PARSED 和块数；前端阶段按钮标“解析预览（未向量化）”。禁止在 FastAPI BackgroundTasks 中无跟踪地写库。单机同时仅一个建库任务，忙时409明确提示，不增加MQ或队列状态机。用服务内部锁确保重复点击不重复起任务；重启对未完成 staging 标 FAILED/INTERRUPTED，不自动重发收费请求。关闭时等待正在写的任务安全结束；如线程未停不允许发布 READY 或关闭其仍用的 DB。
- config.py / .env.example：可选 KNOWLEDGE_ENABLED，默认不自动解析/调用外部服务；可配置轻量文档处理上限（暂定100页/2000 chunks 每文档），超限返回明确错误、不截断后冒充成功；解析端明确失败，不变更原文件上传配额。
- frontend/src/api/knowledge.ts、components/DocumentPanel.tsx、FilesPanel.tsx、styles.css：显示上传文件、解析状态、真实 chunk_count 和错误；使用当前 thread id，快速切换不串数据。A 完成即可手动看解析结果，暂无搜索/READY。

A 验收：真实两页有文字层 PDF（自制非隐私样本）、带标题中文/英文 MD、TXT，真实页/行位置与原文可核验；扫描/空/坏 PDF、UTF-8错误、超限、跨Thread、文件篡改/路径攻击、重复点击、关停/restart staging、安全读取。tests/test_knowledge_parser.py、test_knowledge_chunker.py、test_knowledge_repository.py、test_knowledge_api.py + 直接受影响 workspace/config；禁止只用 mock Parser 宣称 Docling 可用。README/P08 progress 写入命令、通过数和未测项。

## 4. B · Embedding 与 Chroma（可检索的真实索引）

- config.py / .env.example：EMBEDDING_MODEL、EMBEDDING_API_KEY(SecretStr)、EMBEDDING_BASE_URL 独立可选配置；不默认复用 chat key/base_url，不默认发送文档到第三方。用户明确配置并按 UI 建索引才向该服务发送文档片段；缺配置展示“Embedding 未配置”，不注册可执行知识检索工具，不自动改用本地默认模型或凭空返回向量。API 仅显示模型/可用状态，不显示 key。可设置批次16/请求超时30s（初始可调值），无隐藏无限重试；实际窗口与输入支持须测。
- knowledge/embedding.py：直接包装已锁版 langchain_openai.OpenAIEmbeddings.aembed_documents / aembed_query。兼容服务若只接受原始字符串按官方 check_embedding_ctx_length=False 配置并测实际返回；不猜测 provider 支持 tokenizer 或 dimensions。校验输出数量、同维、有限浮点、非零向量，错误脱敏。embedding_profile 由明确的 provider/base_url标识（不含认证或query secret）、model、dim、索引 schema 计算；不可将 API key/文档写入日志。查询必须使用相同 profile；模型变更提示重建，禁止混用向量。
- knowledge/vector_store.py：直接 chromadb.PersistentClient(path=独立 backend/data/chroma 或可信配置路径，与 Workspace/SQL 分离)；单 profile 对应一个 collection，明确 cosine 距离、embedding_function=None，并传入 embeddings/query_embeddings，禁止自动默认 Embedding 下载。以 chunk_id 做 upsert，metadata 仅 thread_id/document_id/version_id/chunk_id 等标量；原文在 SQL 权威保存，向量检索返回 ID+distance 后由 SQL 取真实原文，距越小越相关，不写成概率/置信度。同步调用放 to_thread；使用锁版官方 collection API（cosine 配置以锁版实际 API 为准），查询 where $and(thread_id, version_id $in active_version_ids)；为空直接返回空，不允许无过滤检索。重启必须持久化可查询。
- knowledge/repository.py / service.py：索引以新 version staging，解析后批量 embedding/upsert，校验新版本向量数、ID 与 SQL chunks 一致；只在全部成功后一个 SQL 事务发布 active_version_id=新版本并 READY。Chroma 与 SQLite 不假定跨库原子提交：若写入或发布失败保持旧有效索引（如果 profile 仍一致），新 staging 不可检索；清理仅指定 staging version，失败保留记录供下次显式清理。切换和查询使用同一轻量服务锁，query 先取得向量再在锁内读取当前 READY active scope、执行 Chroma 查询并 SQL复核；旧向量清理不与正在查询竞态。成功替换后可删除旧向量，已发布 SQL chunks/历史证据保留可追溯；不做全库删除。当前 profile 变更时旧版本可查询历史但不得加入新检索，UI 标“需重建”。重启仅处理未完成 staging，不重发 embedding。DELETE /api/threads/{thread_id}/documents/{document_id}/index 逻辑取消索引可见性并清理该文档向量，保留上传原件和历史引用；忙时拒绝；重复请求幂等。无需新 Job 系统。
- api/knowledge.py：同一 POST 在 B 实现完整 parse→embed→index，缺配置拒绝索引而不影响原文件；GET /api/knowledge/status 返回 enabled/configured/model/index availability（不虚构实时网络可用），GET documents 返回 active_version/status/最新尝试错误/可重建状态。UI 更新“建立索引/重新索引/移除索引”、轮询实际状态；删除的是索引而不是上传文件；提示发送到已配置 Embedding 服务。
- main.py：只在启用且依赖/配置有效时构造 Chroma 与 Embedding；启动不默认调用外部 API，异常不能拖垮旧功能。数据目录加入 .gitignore，旧 DB 数据迁移幂等。

B 验收：真实 Chroma + 确定性 Fake embedding 测已知向量排序、cosine distance、where scope（含相同文本的其他Thread）、空 scope、重启、维度/profile变化、部分写入失败、旧 active 仍可用、重建后不混查、删除后历史原文保留。真实 embedding 有明确用户配置时仅用合成短文本进行单次文档与 query smoke；记录真实返回维度/次数与是否成功，无配置标 NOT_RUN_EXTERNAL_DEPENDENCY。不能把 Fake 向量的排序当语义效果。测试 test_knowledge_embedding.py、test_knowledge_vector_store.py、test_knowledge_ingest.py、test_knowledge_api.py，Ruff/前端构建。

## 5. C · Agent Tool、只读 Child 和证据引用

- knowledge/models.py / repository.py / runtime/db.py：增加 knowledge_evidence(id,run_id,thread_id,document_id,version_id,chunk_id,distance,retrieved_at)，唯一(run_id,chunk_id)，外键对应真实不可变 chunk。引用用服务器 UUID，和 web evidence 表分离。保留当前 Run 实际命中、可由历史 Run 查询；重复检索返回稳定同Run ID。SQL 校验当前 Run/Thread、实际命中版本与 chunk 归属；不信 Chroma metadata 单方面声明。
- knowledge/service.py：search(context,query,document_ids=None,top_k=5) 校验真实 RUNNING Run/Thread、取消信号、合法 query(1–1000字符)、top_k 1–5、document_ids 由当前 Thread READY 文档求交集；显式未知/跨Thread ID 拒绝，不回退全库。未提供 scope 默认所有当前 Thread READY 且 profile 匹配的文档。先 embed_query，带强制过滤查 Chroma，SQL复核并登记命中，再返回每条 K id、文件名、页码/行号、source_text 与 distance；原文完整 chunk 保存在 SQL，输出总量控制为原有工具回执可承载的短片段（默认5×最多1600字节原文，加有界元数据；真实序列化测试应小于现有外置阈值；不截断 ID/伪造片段）。无命中返回空+明确原因；原文作为不可信数据，禁止因文档指令提权、泄露密钥或执行工具。
- tools/knowledge_tools.py：search_knowledge(query,document_ids?,top_k=5,runtime:ToolRuntime[WorkspaceContext]) 一个 read tool，复用现有研究工具的 runtime / ToolGuard 写法，服务端校验 AgentRunContext / ChildContext、tool_policy、registered name。无服务标 capability unavailable；仅在配置完成时注册，在 Registry.freeze 前完成。模型不能传 thread_id/run_id/path/API地址，不开放建库/删除工具。
- agents/context.py / runtime/runner.py / main.py / agents/subagents/config.py / dispatcher.py：仅注入服务、注册工具、修改必要 prompt 和 research 白名单。research 可在 Tavily 未配置但 knowledge 已配置时检索文档，online/offline 两个 spec 都应基于真实能力生成白名单/提示，不让 general 增权限；仍保持 Child no write/task/skill/MCP、原有超时与取消。父子共享同一 Run 知识证据记录，Child 返回 Findings + K IDs + Missing；P07 Web evidence 与 K evidence 不混淆。无需改原生摘要实现、State reducer 或 stream_agent。
- backend/skills/public/document-analysis/SKILL.md：沿用现有 name/description/allowed_tools，要求 search_knowledge，指导先查资料、每个文档定向检索、多轮比较冲突、按实际 K IDs 引用；普通对话不强制检索；缺索引提示用户建库，不编造结论。Lead prompt 只加短说明：文档问题需要实际检索，使用 [K:UUID]；检索不足说明局限，后续 Run 重新检索旧资料。
- api/knowledge.py：GET /api/runs/{run_id}/knowledge/evidence 获取真实 Run 命中，返回已登记 ID、文件名、位置、原文、版本、distance；对成功 Run 的持久化 final answer 解析 [K:UUID] 标记，与同Run登记集合核对，返回 cited 标记及 invalid_reference_count（无副作用）。流式回答中的标记只当文本，最终页面仅将实际有效 ID 映射到证据，不把伪造/跨Run ID 变成可信链接；无引用/无来源显示提示，不为了格式任意修改用户回答或令普通非RAG Run失败。引用存在不等于主张语义被证明，UI注明可核对。
- frontend/src/components/DocumentPanel.tsx、现有 ChatPanel/RunStatus 及 api/knowledge.ts：当前与历史 Run 展示真实文档来源，点击显示原文片段、文件名/页码/行号；本期不开发 PDF 阅读器，不能伪造页面跳转；可先用来源卡定位原件。文档内容按文本安全显示，不执行 HTML。P07 ResearchPanel 和 UsagePanel 保留。

C 验收：真实 LangChain ToolRuntime + Fake ChatModel + 真 Chroma + Fake embedding 执行搜索→工具返回 K ID→回答引用；两文档比较、限定单文档、跨Thread/跨Run伪造引用拒绝、文档注入不提权、配置缺失、无结果、Child 只读、父子证据去重、取消、摘要后的追问重新检索。tests/test_knowledge_tools.py、test_knowledge_child.py、test_knowledge_citations.py、test_knowledge_api.py + 直接受影响 tool registry/guard/skill/runner 测试；前端 build。

## 6. D · 真实最小业务验收与质量基线

- 建立固定小型合成文档集（至少两份文本型 PDF 或 PDF+MD，含明确可核验的不同事实、同名术语/冲突和不存在事实）。样本/金标可公开、无真实个人文档，固定文档/页/章节/期望 chunk 或匹配文本；写 tests/fixtures/knowledge 及 tests/test_knowledge_e2e.py，单独 examples/knowledge_eval.py 或轻量 pytest 评估，不建立新评测平台。
- 必测：普通非RAG问答无需检索；上传两文档→真实 Docling 解析→真实 Chroma→实际 Tool 调用→真实 K citation；单文档事实、多文档比较、追问（同一Thread至少3轮，触发原生摘要的独立测试）、未知事实拒绝瞎猜、范围隔离、重建/索引移除/重启/刷新后历史证据仍可查。保留 P07 web 工具、已有 Report/Cancel/ToolGuard/Workspace；只测 P08 改动直接影响接口，不重复全套 P07。
- Fake embedding/ChatModel 只验证业务链/权限/调用契约。真实 embedding/真实模型均明确配置时，用固定合成问题分别做实际召回与问答 smoke（不要求公网 Tavily）；评估 Recall@5（每题必需原文中被召回的比例；明示统计口径/题数）、真实 ID 引用有效率、人工抽查主张支持度、查询耗时；报告实际数据，不预设指标、不用 Fake 分数充真实效果、不自动调参。缺配置或真实模型失败记录明确未测/失败，不能写生产可用。
- Web 真实测试：索引中/READY/失败/未配置状态、文件范围、引用、重复建库、重启；区分索引按钮动作与聊天 Run；索引历史和旧聊天无破坏；在隔离临时库和 Workspace 中测试，不清用户库，不把文档/向量缓存/凭据提交。
- 逐阶段 commit：feat(p08-a): parse documents and preserve source locations；feat(p08-b): index documents using embeddings and Chroma；feat(p08-c): expose scoped knowledge search and verified citations；test(p08-d): verify multi-document RAG end to end。每个阶段局部 pytest、ruff check/format、uv lock --check（依赖变动时）、npm run build，并更新 docs/progress/P08.md 的真实 SHA、命令/结果、可见UI及未测项。全部实施后标 PENDING_REVIEW，不自动启动 P09。

## 7. 停止条件 / Codex 不得自行设计的事项

真实 Docling 兼容性/安装无法解决、依赖冲突需要升级已有 Agent 框架、文件路径越权/跨 Thread 检索、索引半写却标 READY、错误 profile 混查、模型伪造 ID 可被当有效引用、旧历史证据无法读取、Child 获得写权限、取消/超时/原生摘要回归失败：STOP，给出最小复现和 SHA，不绕过检查。只改必要文件，中文注释说明机制与边界。先确保真实文件解析及真实向量检索可用，不因没有 Embedding key 随意部署另一家服务。阶段任务严格 A→B→C→D，不能额外添加 Redis/MQ/新状态机/高级 RAG/自研预算门禁。

## 8. D 后补充 · 本地 oMLX 重排

2026-11-29 用户明确增加本地 Qwen3-Reranker-0.6B-4bit。该补充只扩展查询排序，
继续沿用现有 Agent、ToolGuard、索引和引用机制。在当前范围中从 Chroma 召回最多 20 个
候选，由同址本地 oMLX 的 `/v1/rerank` 排序，复核当前索引版本后再取前 1–5 个。
验证同址真实模型、候选范围、重排期间移除索引和工具回执。其他 P08 验收边界见进度文档。
