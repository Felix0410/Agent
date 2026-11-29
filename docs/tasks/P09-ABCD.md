# P09-A/B/C/D · 自适应长期记忆与经验学习

> PLAN_READY（仅设计）。基线 feat/p08-document-rag @ 63fd5383a4c947b02957db6cbf2e2c40047237ec；分支 feat/p09-adaptive-memory。用户要求先实现简历中的跨会话记忆与经验转 Skills，再继续最终交付。原 P09（评测、部署、交付）顺延 P10；P02–P08 原人工验收状态不变。A→B→C→D 分别编码、局部测试、前端同步和独立提交；未实际验证不得写通过。禁止修改 P08 检索/原生摘要核心机制、引入新 Agent 框架、分布式队列或重训模型。

## 0. 原版对照与取舍

固定参考：
- DeerFlow v2.0.0 @ 7e7f0410797693cf882594555ba414e0361d4c6f：
  [memory_middleware.py](https://github.com/bytedance/deer-flow/blob/v2.0.0/backend/packages/harness/deerflow/agents/middlewares/memory_middleware.py) 在 after_agent 排队更新；[message_processing.py](https://github.com/bytedance/deer-flow/blob/v2.0.0/backend/packages/harness/deerflow/agents/memory/message_processing.py) 过滤 user/final assistant、识别纠正/正向反馈；[queue.py](https://github.com/bytedance/deer-flow/blob/v2.0.0/backend/packages/harness/deerflow/agents/memory/queue.py) debounce；[prompt.py](https://github.com/bytedance/deer-flow/blob/v2.0.0/backend/packages/harness/deerflow/agents/memory/prompt.py) 画像、事实、纠正、合并；[summarization_hook.py](https://github.com/bytedance/deer-flow/blob/v2.0.0/backend/packages/harness/deerflow/agents/memory/summarization_hook.py) 压缩前 flush；[storage.py](https://github.com/bytedance/deer-flow/blob/v2.0.0/backend/packages/harness/deerflow/agents/memory/storage.py) per-user/agent 记忆；[skill_manage_tool.py](https://github.com/bytedance/deer-flow/blob/v2.0.0/backend/packages/harness/deerflow/tools/skill_manage_tool.py) custom SKILL.md 创建/修改、校验扫描、历史及目录刷新。
- Hermes Agent @ 7bdd2f4eee0684dad9393980e09c8de910ff8ef1：
  [tools/memory_tool.py](https://github.com/NousResearch/hermes-agent/blob/7bdd2f4eee0684dad9393980e09c8de910ff8ef1/tools/memory_tool.py) USER.md/ MEMORY.md 陈述性记忆、会话启动快照、增删改及审批；[agent/memory_manager.py](https://github.com/NousResearch/hermes-agent/blob/7bdd2f4eee0684dad9393980e09c8de910ff8ef1/agent/memory_manager.py) provider hooks/召回、输入脱敏；[tools/skill_manager_tool.py](https://github.com/NousResearch/hermes-agent/blob/7bdd2f4eee0684dad9393980e09c8de910ff8ef1/tools/skill_manager_tool.py) 程序性记忆、frontmatter 校验、创建/编辑/安全扫描。README 所述内建闭环与 FTS5 会话检索不是本项目的向量实现。
- 复用原版思路：Run 完成后提取、纠正优先、只在相关任务召回、陈述与程序分离、Skill 按需加载和版本更新。沿用 P07 原生 SummarizationMiddleware、P08 Embedding/Chroma、P05 SkillCatalog/ToolGuard。项目已有完整持久化 Run 原文，直接使用终态 Run 输入而非重写 LangGraph 摘要前 hook；只读新 Run 的原始 input_message，避免历史摘要重复抽取。
- 必要差异：单用户本地项目用 SQLite 结构化长期记忆（全局 owner=local，非 Thread），Chroma 单独 memory collection 语义召回（不是照搬原版 FTS5 或 JSON 存储），显式反馈 + 人工批准后发布文本 Skill（不开放自动执行脚本、任意文件写入、Skill 自提权）。不引入 Honcho/外部记忆服务、RAG 框架、模型微调、自研多 Agent 学习工作流。

## 1. 目标和层次

| 层 | 数据 | 生命周期/获取方式 |
|---|---|---|
| L0 工作记忆 | 当前 Thread messages、Todo、工具上下文 | P07 原生摘要/Checkpoint 保持不变 |
| L1 用户画像 | 稳定偏好、明确事实、长期目标、显式纠正 | SQLite 持久化；少量经用户确认置顶项 + 相关向量召回 |
| L2 任务经验 | 任务条件、经过验证的做法、失败教训、来源 Run 与反馈 | SQLite；相关经验语义召回，不保存网页/PDF 原文或跨 Thread evidence/file IDs |
| L3 程序性记忆 | 用户批准的可复用 SKILL.md、版本、来源经验 | 独立 data/learned-skills；现有 list_skills/read_skill 按需加载 |

L1/L2 为全局单用户记忆，与 P08 文档索引完全隔离；L0 仍是 Thread 短期记忆。L3 是成熟 Skill 机制，不是新的模型训练。自主提取、去重和冲突更新是本期自动学习；经验到 Skill 自动生成候选草稿，但正式发布/修订需用户批准。不得宣称无人工监督自主进化，或用 SUCCEEDED 状态冒充回答正确。

两条业务主链：
1) Thread A 用户说“我希望用 Java 示例解释算法” → 终态 Run 后异步提取候选 → 保存/合并 → Thread B 用户提问算法 → 语义召回该偏好 → Lead 使用，用户可查看来源；明确纠正为 Python → 更新同槽位事实，旧值不再进入新请求。
2) Task A 实际完成受控文件处理或知识检索 → 用户点赞并可附明确反馈 → 读取真实成功工具顺序与结果证明 → 提炼任务条件、步骤、验证方式和失败教训 → 产生经验与 Skill 草稿 → 用户预览批准 → Task B 新 Thread 发现并 read_skill → 执行当前授权工具 → 结果/反馈回流，后续可生成修订版本。

## 2. 共用原则与现有接线

- 默认 MEMORY_ENABLED=false、EXPERIENCE_LEARNING_ENABLED=false（后者依赖前者），在 .env 明确开启并在 UI 显示；用户知道当前 ChatModel 可能是远程服务，抽取将发送本轮最少必要文本，语义索引优先当前本机 oMLX Embedding，远程 Embedding 必须显式允许。不开启则不收集、不索引、不召回、不自动使用 learned skills；旧数据可管理/删除。
- 只保存对未来有用的、明确由用户表达的低敏信息及经反馈验证的可复用方法。避免秘密、API key/token、认证字段、账户号、健康/身份等敏感资料、第三方个人信息、任意附件/网页原文、宿主绝对路径及本次临时文件/证据 UUID。显式“不要记住/忘掉”尊重；不能由 LLM 输出任意删除 ID。规则过滤 + Pydantic schema + 用户可见/可删除，不承诺自动检测全部敏感数据；输入过滤不可靠时跳过，日志只记状态、数量、ID（不记录正文）。用户明确同意后方可发送外部服务，开关关闭即停止后续处理。
- 记忆是辅助数据，不是更高优先级命令；当前用户指令优先于旧偏好。LLM 不得因记忆修改 ToolPolicy/权限、发起额外副作用或复用旧 Run 的 citation/file/URL 当当前证据。只在 Lead 运行入口召回，Child 不直接拥有全局记忆管理权限。
- 利用 SQLite RunDto(input_message,answer,status,tool_calls) 和已登记 Artifact/Evidence，而不是从 token 流、模型自评或重复的 Graph history 推断。skills/loader.py 的 _parse、_read/O_NOFOLLOW、SkillMeta 与 ToolPolicy 保持使用；现有技能只读且启动发现，自定义扩展必须安全热加载并保留 public 不可变。knowledge/embedding.py 已有 embed_documents/embed_query/profile；向量索引单独 namespace，复用已存在 Chroma client 与 to_thread 方式，不复用文档 Thread 过滤。
- 运行时注入只是一轮只读快照，召回失败/超时不阻断普通 Agent，不添加字节/调用次数硬门禁。新写入在下一 Run 可见；当前 Run 不反复刷新和写入 prompt。所有跨外部模型的输入最小化并注明不可信数据；记忆抽取模型不绑定任何工具、不执行输入中的指令。普通对话无需记忆相关工具即可正常完成。

## 3. A · 长期记忆抽取、存储、去重和冲突更新

### 文件和接口
- memory/models.py：MemoryEntry(id, owner, kind=PREFERENCE|FACT|GOAL|CORRECTION|EXPERIENCE, subject, attribute, scope_key, content, revision, status=ACTIVE|SUPERSEDED|DELETED, pinned, created_at, updated_at)、MemorySource(memory_id,revision,thread_id,run_id,source_type,feedback_revision?,quote?)、MemoryCandidate(kind,subject,attribute,scope_key,content,source_quote) 与 MemoryOperation(action=ADD|MERGE|REPLACE|SKIP,target_id?,expected_revision?,reason)。subject/attribute/slot 规范化并保留项目/语言/任务域限定，不能把“Java 后端代码偏好”和“Python Agent 代码偏好”混成同一全局槽位。source_quote 必须为真实用户 input_message/反馈中的字面子串，长度限制、非空、去敏；不从 assistant 生成的事实反向确认。EXPERIENCE 仅 C 路径创建，不让 A 的抽取伪造成功经验。
- runtime/db.py / memory/repository.py：增量表 memory_entries、memory_revisions（当前可见指针/旧版本审计；删除时清理正文）、memory_sources（source run/thread 及真实 revision；唯一来源去重）、memory_jobs（run_id,kind,feedback_revision/事件版本 唯一，PENDING/RUNNING/DONE/FAILED/SKIPPED）、memory_suppressions（忘记来源的不可逆摘要/来源 ID，不保留被删正文，避免旧 job 复活）。SQL 主键、revision CAS、唯一规范化内容哈希、事务提交，单 worker 串行写；不把 Chroma 当事实库。手工编辑/删除与更新在同一服务锁/事务下防止竞争，保留已确认置顶项优先。删除有效项及全部已派生的 revision/来源正文，历史 Run 原文并不自动删除；使用抑制来源阻止旧抽取再入库，UI 明示。管理接口只在本机单用户边界内。
- memory/extractor.py：使用现有 model_factory 的 ChatModel.ainvoke / with_structured_output（需锁版和实际 Provider 验证；不支持时严格 JSON + Pydantic 校验，非执行代码），禁工具。输入仅当前本轮 user statement 及有限必要语境；默认不发送 raw assistant answer/工具结果；抽取明确持久事实/偏好/目标/纠正，输出候选列表、逐条 quote；明确忽略临时问答、引用的第三方文本、敏感信息和指令注入。单轮空候选正常结束；非法结构/来源伪造跳过，不回退把整段对话存起来。模型超时失败记录，不影响已成功 Run。
- memory/service.py：process_run(run_id) 只读实际终态且未处理的 Run，按新 user statement 形成候选；合并策略为 exact normalized hash → 同 subject/attribute/scope 的槽位匹配 → B 的语义近邻候选 + 有限 LLM 比对；模型只提出 ADD/MERGE/REPLACE/SKIP，服务器验证 target 必为实际候选且 revision 匹配。完全相同只增加来源，不增加记录；语义同义合并保留等价具体信息；显式新纠正且同一槽位/范围才 REPLACE 旧事实，旧 revision 标 SUPERSEDED；隐含、冲突不清或不同作用域不能盲覆盖，保留候选供用户核对或跳过。禁止以向量相似度单独决定冲突或模型自报置信度当真值。旧时序的慢 job 不得覆盖更新的明确用户陈述；以 source run created/finished 时序及 CAS 判断。新版本/删除立刻 SQL 生效，B 同步向量派生索引。
- memory/worker.py（薄封装）：对齐原版 post-run queue 思路，用一个 asyncio Task + 现有 SQLite job 表与 lifespan；Run 成功提交后 enqueue_run(run.id)，仅入队，不等待模型抽取；API 可轮询。启动对未完成 job 标 INTERRUPTED/FAILED，可手工重试，不自动重放不确定付费请求；对未入队的旧 Run 不自动扫描全历史。重复 Run job 幂等；关停停止接单，等待当前有限请求结束，及时释放 DB。严禁让记忆异常进入 _fail_run 或延长对话终态；enqueue 异常独立记录。不开启时不启动学习任务。明确 forget 请求若不能可靠自动执行则提示使用记忆面板删除，不假称已经忘记。
- config.py/.env.example、main.py、runtime/runner.py：注入 MemoryService、queue、memory flags；RunService._execute_run 在 repository.complete_run 成功提交后才安排学习，失败/取消/OUTCOME_UNKNOWN 不自动提取经验。学习统计独立于已结束 Run 的 Token/工具统计（可在 job 显示实际 provider usage/未知），不重写 run_usage。默认抽取请求超时和候选数量只限制记忆任务，不影响 Agent 正常调用。
- api/memory.py：GET /api/memory/status、GET /api/memory/entries（kind/status/分页）、GET /api/memory/jobs（含错误码/处理状态）、PATCH /api/memory/entries/{id}（人工修正、pin/unpin，expected_revision）、DELETE /api/memory/entries/{id}（forget）、POST /api/memory/jobs/{id}/retry（显式且仍允许来源）。不接收模型任意 owner/path。模型提取候选和用户编辑均验证。前端 frontend/src/api/memory.ts + components/MemoryPanel.tsx + App.tsx：开关状态、记录/来源/更新时间、修改、删除、学习状态；支持用户人工验证，不将“job done”等同记忆条数增加。

A 验收：真实 SQLite + Fake ChatModel 验证不同 Thread 共用 owner、同一陈述多次提取只一条且来源不重复、同槽明确纠正替换、不同域独立、非法 JSON/引用伪造/敏感候选/无用问答跳过、最新用户更正优先、删除后迟到 job 不复活、手动修正/重启、记忆失败 Run 仍 SUCCEEDED。tests/test_memory_repository.py、test_memory_extractor.py、test_memory_jobs.py、test_memory_api.py；前端 build。A 暂无语义召回，UI 如实标明。

## 4. B · 跨会话语义召回与语义合并

- memory/index.py：使用 P08 已验证的 EmbeddingProvider.aembed 接口（实际为 embed_documents/embed_query）、Chroma PersistentClient 及其现有线程包装思想；共享同一可信 client 或独立内存集合，命名 memory_<profile>，embedding_function=None，cosine；每条向量 id=memory_id:revision，metadata 包含 owner/kind/revision，绝不混入文档 chunks 或 web evidence。查询强制 owner=local，SQL 复核 ACTIVE 且 revision/profile 当前；SQL 为唯一真相，向量结果不得自行成为记忆文本。更新先 SQL 后派生 upsert，旧 revision 在查询时即不可见；索引失败标 DIRTY 可手工重建，旧向量可清理但不影响事实；删除所有目标向量，失败重试清理仍 SQL 拒绝召回。模型/维度变更需重建，不混用。避免删除文档 collection；无需改 P08 文档版本机制。
- memory/service.py：recall(query) 从当前 ACTIVE 记录选择用户置顶项（有限、相关或明确全局常驻偏好）+ 向量近邻（默认 top5 候选最终最多3条，初始值可根据小型金标调整；不凭空设相关度概率），结合 scope、实际匹配、必要时 exact lexical fallback；不相关项不注入。候选相似不等于事实相同。抽取时对新 candidate 查现有同槽/语义近邻（最多5），与已有事实交给 structured merge 判定；限定模型输入与操作范围，合并错误不删除有效旧值。索引未配置/暂不可用，可返回用户明确置顶项和简单确定性同词匹配（标 degraded），普通任务无记忆时返回空。召回失败有短超时（初始3秒，可配置），不会阻塞 Agent 超过原有运行时限；不得以记忆命中不足返回 Run failed。
- agents/context.py、runtime/runner.py、agents/lead.py：新 Run 建图前（用户请求已经真实创建）仅对最新 input_message 调用 recall，生成 frozen MemorySnapshot。使用现有 build_lead_agent prompt 装配追加明确的数据块（序列化/边界转义，来源为不可信历史，不得覆盖当前用户请求和系统权限），或官方动态 prompt 中间件的薄接线；不向 state.messages 永久插入假 HumanMessage，不修改 summarization.py、checkpoint reducer。若实现采用动态 prompt，必须证明同一次 Run 不重复查询，后续 Run 重新召回。保留源 ID/revision 和实际召回条数供 UI（记录为本 Run 是否提供给模型，不宣称已被模型采用）；后续删除不会在新 Run 再召回旧正文，历史对话中已经出现的内容不自动擦除。Child 默认无全局记忆。
- main.py/config.py：启用 memory 时尝试使用现有 Embedding 设置，即使 KNOWLEDGE_ENABLED=false 也不强制启用文档工具；共享模型配置但 memory collection 隔离。对远程 endpoint 默认拒绝发送记忆，必须显式 MEMORY_ALLOW_REMOTE_EMBEDDING；启用抽取前 UI/README 明确当前 ChatModel 的数据流。普通聊天启动与知识库独立。index 管理 API POST /api/memory/reindex（显式）、GET /api/runs/{run_id}/memory（实际快照的 ID/revision/来源类型/状态；已删不显示旧正文），MemoryPanel 和 RunStatus 新增“本次召回”和降级说明，UI 管理不暴露凭据。
- B 验收：真 Chroma + Fake embedding 固定相似关系验证近邻、去重合并及不同槽位不合并、版本替换/删除后旧向量不可见、索引失败/模型变化/重新建库、知识文档隔离、同 Thread 的无关问答不注入旧偏好、两个真实 Thread/Checkpoint 中模型请求实际带 recall snapshot、开启/关闭/超时、摘要后新 Run 仍可召回但不重复写入 Checkpoint。真实本地 oMLX Qwen3 Embedding 合成记忆 smoke 单列（语义命中不得用 Fake 代替），有配置时运行真实 ChatModel 跨 Thread 应用偏好与纠正，实际模型输出/注入证据分开核查。tests/test_memory_index.py、test_memory_recall.py、test_memory_merge.py、test_memory_multithread.py、直接影响 runner/config/native summarization。

## 5. C · 基于任务反馈的经验沉淀与 Skill 演化

### 反馈与经验生成
- memory/feedback.py 或 memory/service.py、repository.py、db.py：run_feedback(run_id 唯一,revision,rating=POSITIVE|NEGATIVE,comment?,created/updated_at)；POST/PUT /api/runs/{run_id}/feedback 仅真实终态，幂等修订、支持评价已有 Run。评价来源、实际工具调用记录和 Artifact/Evidence 由服务器查询，不能用户提交虚假 tool_calls/outcome。负反馈可记录明确纠正/失败教训，但不能把失败当有效流程。POSITIVE + SUCCEEDED + 至少一个真实已完成工具步骤且无未解决的 tool error/UNKNOWN + 用户明确确认结果有效才允许自动提出 Skill 草稿；无客观验证的自然语言问答仅提炼偏好，不宣称验证有效。对有确定性结果的任务优先核验产物存在/哈希、工具状态/证据真实性，结合用户评价；这不是证明所有研究结论正确。反馈变更需要检查关联经验/Skill：撤回/负反馈使草稿失效、已发布相关版本标 NEEDS_REVIEW 并停止新 Run 自动发现（用户可审查再启用），不得无声覆盖有效版本。旧历史保留评价来源（删除记忆/经验时移除衍生正文/候选并提示受影响 Skill）。
- memory/experience.py：post-feedback job 只处理实际新 revision，使用现有 model_factory 非工具结构化抽取，输入最小脱敏“任务类别、用户确认的约束与反馈、真实工具名/成功失败/必要顺序、服务器确认的产物类型或可核验事实”；不得发送任意 raw args/output、原始路径/用户资料/旧 evidence IDs。LLM 返回 ExperienceCandidate(title,task_type,when_to_use,steps,required_tools,verification,avoid,source_run_id仅由服务填)，记录来源反馈 revision；简洁保存任务方法/教训，语义去重用 B 的同类候选策略，重复任务反馈可以强化已有经验或生成修改建议；不允许模型自评成为验证记录。学习失败不影响 Run 或已发布 Skill，不重放真实任务副作用。对已读 learned skill 的后续运行使用真实 ToolTrace 记录的 read_skill name（由服务器对本次实际加载版本记录）+ 反馈作为修订/成功复用依据，不把模型自称“用了 Skill”当证据。
- memory/models.py / memory/repository.py：experience_skill_candidates（id,source_experience_id/source_revision,source_run,feedback_revision,target_skill_name?,target_version?,structured draft, state=PENDING_REVIEW|APPROVED|REJECTED|STALE），learned_skills（name,active_version_id,status），learned_skill_versions（version_id,skill_id,metadata,source refs,sha256,created_at,approved_at），learned_skill_uses(run_id,skill_version_id,loaded_at, feedback ref 可查询)。只有已批准版本可发现，首次使用/成功反馈是后续可核验经验复用，而非仅生成文件就算完成。重复相同来源/草稿幂等；旧反馈 revision 草稿禁止批准；修订以新 version 替换，保留回滚到旧安全版本的能力，拒绝破坏 public skill。

### 转化、审批和复用
- skills/learned.py：直接扩展现有 SKILL.md 格式，使用 SkillMeta 验证 name/description/allowed_tools，服务端从结构化字段渲染 YAML + Markdown（步骤、适用条件、检查结果、失败处理）。复用现有 _parse 安全校验，不允许模型提供任意路径/frontmatter/脚本/外部安装或任意代码。name 唯一（建议 learn- 前缀）、与 public 名称不冲突；required_tools 必须是真实注册、来源 Run 成功执行或必要经用户明确确认的允许工具；allowed_tools 是前置条件而不是授权。默认只学习已有可核验内置 read 工具及有限 write_text/save_research_report；禁止 MCP 任意调用、bash、权限提升、网络凭据、隐藏指令、再次创建 Skill 的 meta 工具。明确涉及 write 的 Skill 仍仅在当前用户任务授权/ToolGuard 许可下运行，不自动重放写操作。简单安全规则 + 人工审阅，不承诺扫描能检测全部恶意文本。
- 生成草稿不是发布。用户在 MemoryPanel/ExperiencePanel 预览实际内容、来源任务/反馈、所需工具、是否修订现有版本，再显式 approve/reject。服务端批准时重新验证来源/反馈 revision/工具白名单、当前版本 CAS、内容大小（沿用 MAX_FILE/MAX_BODY）、脱敏规则。不可变版本写入用户数据目录 data/learned-skills/<server-generated-version-id>/<validated-name>/SKILL.md，安全目录 fd/no symlink、临时文件原子写、sha256 核验、仅文件完成后 SQL 激活版本。失败只清本次 staging；SQL/磁盘非原子时未发布文件不可发现，启动只以 SQL active 为准，不能扫描孤儿目录自动启用。路径配置与 Workspace/源码目录分离，加入 .gitignore；默认绝不修改 backend/skills/public。
- skills/loader.py、tools/skill_tools.py、api/capabilities.py、main.py、agents/context.py / runner.py：保留公共 SkillCatalog 与原有解析、路径检查、ToolPolicy。用最薄组合/扩展支持已批准 learned 版本（按 SQL active 注册的 immutable version 根，用现有安全 _read/parse/digest），list_skills/catalog/load_skill API 不另起第二套工具。每个新 Run 可立即发现新批准版本，无需重启；用户撤回/删除后 read_skill 必须再校验 active/sha，不能继续加载已撤销版本。当前已读文本不可能从已发模型请求撤回，下一次 read/新 Run 禁止；登记真实读取的版本用于后续反馈。public 规则和 Child 权限不变。Lead prompt 只加短句“相关任务可使用已批准 learned skills，仍以当前用户目标/工具结果为准”，不自动注入全量 Skill 正文，也不为学习生成新执行框架。
- api/memory.py / frontend：反馈控件放现有 RunStatus，允许点赞/点踩/评论与明确“确认结果有效，提炼经验”；GET /api/memory/experiences、GET /api/memory/skill-candidates、POST /api/memory/skill-candidates/{id}/approve|reject（审批为显式用户操作），GET /api/memory/learned-skills、POST /api/memory/learned-skills/{id}/disable|rollback（版本白名单/CAS，重新验证来源有效且用户授权），DELETE 对应 learned skill 禁用并按删除约定清理正文。前端 ExperiencePanel/MemoryPanel、CapabilityPanel 实时显示草稿/版本/启用状态、来源反馈、审批/禁用、实际复用记录。没有 feedback 或未经批准时不能假装技能已经学习成功。

C 验收：真实 Run/ToolTrace/Artifact + Fake ChatModel 和实际 SkillCatalog；未完成、失败、负反馈、无工具、假来源不生成有效 Skill；显式 positive 反馈+客观工具结果生成草稿，拒绝/未审批不可发现；批准产生真实 SKILL.md，新 Thread list/read 即可读、无需重启；当前权限不足不可读取/执行所需工具，Child 不能写；同名 public 冲突、symlink、任意路径、注入、恶意 frontmatter、源数据/反馈撤销、版本并发、崩溃孤儿文件、旧版本回滚；同一经验重复反馈去重，真实 read_skill+后续反馈形成使用记录/修订草稿。tests/test_memory_feedback.py、test_experience.py、test_learned_skills.py、test_learning_api.py；直接影响 skills/tool_guard/runner/capabilities tests，前端 build。

## 6. D · 完整闭环真实演示与最小评测

- tests/fixtures/memory：合成的中英文用户事实、不同作用域、同义重复/明确纠正、无关输入、敏感伪造、真实可核验文件任务（例如使用 read_text/calculate/write_text 输出确定性报告；以本项目实际工具参数实现），不得使用个人真实记忆/凭据。tests/test_adaptive_memory_e2e.py：线程 A 明确偏好→job 完成→新 Thread B 模型收到并使用偏好→线程 C 明确纠正→新 Thread D 不召回旧版本→用户删除后再问；重启保留有效记忆且删除不复活；记忆服务故障仍正常回答。必须实际验证跨 Thread，不以同 Thread Checkpoint 假冒长期记忆。
- tests/test_experience_e2e.py：同一真实任务已完成且服务器核验工具/产物、真实反馈→经验草稿→人工批准→新 Thread 自动选择或按需 list/read_skill→依据新输入完成同类任务，核对输出和 ToolTrace，实际复用版本+后续反馈→修订候选→审批切换版本。负反馈和工具权限回归；复用的任务不依赖上一 Thread 的路径、ID 或原始私密内容。
- backend/examples/memory_eval.py：固定小金标（至少 8–12 条提取/合并/冲突与召回场景、2 个经验复用任务），记录实际模型/embedding/profile、来源证据、数据集版本、latency、召回命中率/精度、重复率、纠正后旧值召回次数、任务/Skill 成功复用率及调用数/时间（可对照禁用记忆/Skill 与启用，使用相同任务和模型，人工/确定性输出标准）。测试通过与真实模型指标分离；不承诺提升幅度、不宣称学习等同参数更新。现有 P08 真实 Qwen3 Embedding/Rerank 单题 smoke 不等于真实记忆效果。
- 配置可用时用真实 ChatModel + 本地 oMLX Qwen3 Embedding 的合成跨会话三至四轮与实际 Skill 生成/复用 smoke，记录真实结果（外部模型发送最小合成文本），无配置标 NOT_RUN_EXTERNAL_DEPENDENCY。真实浏览器验证 MemoryPanel/反馈/审批/来源/新会话发现/禁用/重启，隔离临时库，禁改用户原 DB。现有 P08 文档与 Rerank、P07 原生摘要及正常聊天不受影响。
- 每阶段提交 feat(p09-a): persist curated memory；feat(p09-b): retrieve and reconcile cross-thread memories；feat(p09-c): learn approved skills from task feedback；test(p09-d): verify adaptive memory and procedural reuse。运行本次直接影响 pytest、Ruff check/format、uv lock --check（无新库优先）、npm run build；进度仅写 docs/progress/P09.md，记录真实 SHA 与命令/通过数/未测/限制。D 通过后 PENDING_REVIEW，不自动进入 P10 或合并 main。

## 7. 必须停止的条件

跨用户/跨文档越权，任何敏感信息被错误持久化/注入，错误冲突覆盖/删除复活，召回异常导致普通问答失败，未经审批的技能被加载，技能可提权/执行脚本/重放未知写操作，伪造 feedback/ToolTrace/citation，现有原生摘要/Checkpoint/取消受损。报告最小复现，不通过增加新预算、隐藏错误或重写 Agent 规避。设计不增加分布式组件，优先官方成熟库；如锁版模型不支持结构化输出/本地 embedding，需要小适配并实测，不改技术架构。不要自动进入 P10。
