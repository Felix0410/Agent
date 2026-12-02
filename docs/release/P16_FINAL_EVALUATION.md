# P16 最终系统评测与交付

**PARTIAL · PENDING_REVIEW。** 正式计分为 450 个自建合成个人业务场景，独立烟测、无效评测回执和补充调度另列。生产基线提交为 6a503258702eeed8dc88d9bfc0186ef7275e2743，冻结样本 SHA256 为 27138d3fa3bce2d39b2d0846b339d8c74e7ad647300e7954dec08452d13f9a7a。主模型为 deepseek-flash，Embedding 为 Qwen3-Embedding-0.6B-4bit-DWQ，Reranker 为 Qwen3-Reranker-0.6B-4bit。

| 正式组 | 自动通过 | 待人工 | 结果状态计数 |
| --- | --- | --- | --- |
| 真实模型 A | 34/100 | 56 | FAIL 10，PASS 34，NEEDS_REVIEW 56 |
| 文档问答 R | 0/50 | 36 | NEEDS_REVIEW 36，FAIL 14 |
| 发现 D（规则评分） | 91/100 | 0 | PASS 91，FAIL 9 |
| 受控调度 S | 200/200 | 0 | PASS 200 |

## A　真实模型端到端

已执行 100/100。自动通过 34 题，另有 56 题通过机器门槛，仍待人工核对。任务成功率的保守区间为 **34.00%–90.00%**，最终 TSR 待审核。用例墙钟 P50/P95 为 5,145 ms/9,297 ms。A 组本身观察到 5 个真实自动 Run，5 个成功。

| 组 | 计划 | 自动通过 | 待人工 | 其余 |
| --- | --- | --- | --- | --- |
| work_schedule | 20 | 10 | 8 | 2 |
| goals | 15 | 7 | 6 | 2 |
| planning | 15 | 7 | 2 | 6 |
| memory_history | 15 | 0 | 15 | 0 |
| knowledge | 10 | 0 | 10 | 0 |
| fusion | 15 | 0 | 15 | 0 |
| delegation | 10 | 10 | 0 | 0 |

较常见的失败断言为 approval_0 10，state_0 3。同一题可触发多项断言，分项不可相加当作失败题数。正式 A 包含 42 个负向或边界用例。本轮 A 的自然语言委托写入集中在单次委托，周期、实验、依赖与重启审批的实测在 S 补充组。规划覆盖多操作草稿、固定占用、过期/冲突和拒批，未覆盖所有弹性移动与提醒联动组合。

## R　当前文档检索问答

**宏平均 Recall@5 64.00%**，证据项 micro Recall@5 35/70（50.00%），全部必要证据进入前五的题有 29/50。原始检索记录报告 0 题降级。K 标记按题内去重，155/167（92.81%）属于本轮可登记证据。

| 题型 | 题数 | 宏平均 Recall@5 | 命中证据项 |
| --- | --- | --- | --- |
| exact | 15 | 100.00% | 15/15 |
| semantic | 15 | 93.33% | 14/15 |
| multi_fact | 10 | 0.00% | 0/20 |
| cross_document | 10 | 30.00% | 6/20 |

原始检索的主要缺口在单文档多事实和跨文档题。R 有 36 题满足字面规则，人工回答正确率及语义引用支持尚无最终值。模型未成功结束的实际运行码为 AGENT_RECURSION_LIMIT 14，保留在分母中。先看原始查询证据和范围，再用当轮实际可见工具回执核对最终答案的单位、归属、否定、旧值和引用。

## D　主动任务发现配对消融

已完成 100/100 次真实响应捕获，错误 0 次。生产预筛应调 53/100 轮，对全量捕获反事实的调用减少为 **47.00%**。候选级规则匹配结果如下。

| 路径 | TP | FP | FN | Precision | Recall | F1 | 应调模型轮次 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| A | 60 | 6 | 0 | 90.91% | 100.00% | 95.24% | 100 |
| B | 51 | 5 | 9 | 91.07% | 85.00% | 87.93% | 53 |
| C | 51 | 0 | 9 | 100.00% | 85.00% | 91.89% | 53 |

生产链路 C 的规则 F1 为 **91.89%**。轮次层实际混淆统计为 gold_positive/prediction_positive 41，gold_positive/prediction_negative 9，gold_negative/prediction_negative 50。C 漏召回集中在 10 条隐含承诺中被预筛拦住的 9 条。当前错配复核队列含 15 轮，内含 A/B 额外候选与 C 的漏召回；人工语义复核尚未回填。D 的 Worker 集成烟测为 PASS 10。

## S　受控调度与真实补充

正确执行 200/200（**100.00%**）。应触发 165 个 occurrence，其中 165 个成功准入或落通知，触发成功率 100.00%。实际触发 165 次，关联真实 RunService 记录 54 条，重复 Run 0，未关联 Run 0，重复通知 0。非预期触发 0，实际完成 Agent Run 54/54。受控等待共观察到 0 次模型调用。预期可恢复场景通过 20/20，实际跨进程重启 10 个。受控组用确定性模型响应，环境未改变生产调度事务、队列与恢复链路。

| 墙钟路径 | 有效测量 n | P50 | P95 | 最大 |
| --- | --- | --- | --- | --- |
| ONCE | 10 | 2,669 ms | 4,016 ms | 4,016 ms |
| JOB_STATUS | 10 | 9,931 ms | 9,993 ms | 9,993 ms |

实际墙钟回执状态 PASS 20。5 个真实模型补充场景状态为 PASS 4，FAIL 1，外部合成脚本计算指标保存在单列回执。SR05 的真实模型只在文本里请用户确认，未发起原生审批调用，因此未验证真实审批恢复。真实补充记录 5 次等待探测、0 次等待模型调用。延迟只代表本轮机器与轮询配置。

## 评测工具修正与回归

正式集冻结后，A 首轮的草稿审批 DTO 和历史撤回 revision 适配不匹配，首次重跑加载的版本仍误拒绝委托描述字段。按两个独立故障修正，各整组重跑一次，保留两轮 100 条原回执。S 首轮用 Repository 注入前置 Run 时遗漏事件流注册，8 题的取消步骤报错。补齐生产事件总线登记后整体重跑 200 个受控场景，原轮 20 个墙钟和 5 个真实补充回执独立保留。测试集、gold、生产模型策略与生产源码无变更。

pytest FAIL（18 failed, 539 passed, 1 skipped, 7 warnings in 55.39s）；ruff PASS（All checks passed!）；format PASS（9 files already formatted）；frontend PASS（✓ built in 601ms）；compose PASS；uv-backend PASS（Resolved 207 packages in 6ms）；uv-ragas PASS（Resolved 95 packages in 5ms）；uv-root FAIL（Resolved 52 packages in 678ms）。

独立生产基线回归结果为 18 failed, 533 passed, 1 skipped, 7 warnings in 55.50s。两次失败用例 ID 集完全一致，详见回归回执。根目录锁检查的预存差异作为单独项目记录。

## 简历可用表述

- 构建 450 个自建合成个人业务评测场景与逐题回执，在 50 道文档问答中测得生产检索 Recall@5 64.00%。
- 在 100 条任务发现样本的配对消融中，规则核验候选级 F1 为 91.89%，预筛相对全量提取减少 47.00% 的发现模型调用。
- 在 200 个受控调度场景中正确执行 200/200，预期触发 165 次、成功 165 次，等待阶段观察到 0 次模型调用。

## 评分与运行方式

- **A · 端到端任务。** 逐题启动隔离实例，使用真实 Lead、ToolGuard、HITL、后台 Worker、API 和 SQLite。对批准动作核对关键字段，模拟用户只执行合同声明的审批和外部状态操作。成功需满足结构化结果和副作用断言，需解释或复述事实的回答进入人工队列。用保守下界 PASS/100 和上界 (PASS+待复核)/100 表示未定稿 TSR。墙钟统计包含用例准备和检查，Run 用量单独记录。
- **R · 文档问答。** 14 份合成文档含两个文本型 PDF。原始查询先经过当前生产检索策略，按 50 题的必要证据项 Recall@5 取宏平均。同时报告按证据项计数的 micro 和达到全部必要项的题数。独立授权 Thread 的真实 Lead 同题问答提供本轮工具回执。机器仅统计去重 K 标记中可登记到当轮的合法 ID。引用旁陈述是否被可见摘录支持、答案是否完整准确，需要人审。规则字面覆盖仅辅助复核。
- **D · 主动任务发现。** 50 个合成正轮次和 50 个对照轮次，同一轮原话只捕获一次真实模型输出。A 使用原始 schema 合法候选，B 应用生产预筛，C 再使用生产 quote/日期验证和真实 SQLite Worker 保存去重。候选按冻结别名和时间做最大一对一匹配，额外、重复或缺失分别进入 FP/FN。未预筛通过的调用仅为合成数据反事实，减少率按（100－应调轮次）/100。指标限于发现阶段。
- **S · 调度。** 200 个场景使用真实调度器、Repository、RunService、SQLite、通知和隔离状态文件。模型由确定性响应控制，以实际模型调用入口计数。正确执行率按场景，触发成功率按应触发 occurrence。重复 Run、孤立 Run 和重复通知单列。推进业务时钟只核对逻辑，真实墙钟延迟取 UTC 到期或状态可见至通知落库，使用 5s 扫描、10s 条件探测和 nearest-rank 分位数。真实模型补充单列。
- **隔离与边界。** 真实模型组使用配置中的主模型和本机 Embedding/Rerank，关闭真实 MCP、Tavily 和用户文件接入。A、D、S 每题独立数据库和工作区。R 共享合成只读语料索引，关闭跨题记忆与历史，检索及回答独立会话。样本均为合成业务，结果的适用范围限于本机与本轮配置。

## 原版机制对照

固定 DeerFlow v2.0.0 的 Lead 装配使用 LangChain Agent、工具与 Checkpointer。MemoryMiddleware 在 Agent 轮次后交给后台记忆处理，Run Manager 持久化执行与恢复状态。P16 通过现有 Mini DeerFlow API 和生产生命周期采样，评测侧只注入隔离路径、时间、受控响应或故障，无生产代码、Prompt、模型策略或 RAGAS 变动。对应参考源码为 [Lead 装配](https://github.com/bytedance/deer-flow/blob/7e7f0410797693cf882594555ba414e0361d4c6f/backend/packages/harness/deerflow/agents/lead_agent/agent.py)、[记忆中间件](https://github.com/bytedance/deer-flow/blob/7e7f0410797693cf882594555ba414e0361d4c6f/backend/packages/harness/deerflow/agents/middlewares/memory_middleware.py) 与 [Run Manager](https://github.com/bytedance/deer-flow/blob/7e7f0410797693cf882594555ba414e0361d4c6f/backend/packages/harness/deerflow/runtime/runs/manager.py)。

## 证据与复现

- [统计 JSON](evidence/p16/summary.json)、[环境、生产文件指纹与评测实现提交](evidence/p16/environment.json)、[逐题回执清单与散列](evidence/p16/inventory.json)。
- [逐题异常原因](evidence/p16/failures.md)、[A/R 人工复核队列](evidence/p16/review_queue.md)、[人工回填模板](evidence/p16/review_template.json)。结构化队列另附实际可见摘录，D 的规则错配在 discovery_alignment_queue.json.gz。
- 原始隔离目录保留在本机 /private/tmp/p16-formal-agent-01、p16-formal-agent-02、p16-formal-agent-03、p16-formal-rag-01、p16-formal-discovery-01、p16-formal-scheduler-01、p16-formal-scheduler-02 下。目录内有每轮 SQLite、Saver 和合成产物。提交的是压缩 JSONL 和摘要，可用 gzip -dc 逐条查看。INVALID_HARNESS 的两轮 A 和一轮 S 受控回执完整单列保留。
- 独立冒烟包括 A 的创建、拒批与查询，R 的 Markdown 和文本 PDF，D 的配对重放和 10 条真实 Worker 集成，S 的通知、不触发、真实跨进程与审批恢复。检测到的 SDK 连接池跨 TestClient 事件循环复用，已在评测侧按生命周期收尾。

~~~bash
cd backend
uv run --locked python examples/p16_eval.py --suite all --env-file ../.env --output /absolute/fresh/p16-smoke --smoke
uv run --locked python examples/p16_eval.py --suite all --env-file ../.env --output /absolute/fresh/p16-final
uv run --locked python examples/p16_eval.py --suite all --env-file ../.env --output /absolute/fresh/p16-final --resume
uv run --locked python examples/p16_eval.py --suite all --env-file ../.env --output /absolute/fresh/p16-final --report-only --review /absolute/review.json
~~~

原运行使用每套独立输出，复核时应填对应的 --suite。回填仅包含已审核条目，提供 PASS/FAIL 与理由，R 另填 supported_correct。按环境回执重现各套实际评测，代码树和冻结集可逐项校验。继续已有运行只执行原日志中未开始的 ID。
