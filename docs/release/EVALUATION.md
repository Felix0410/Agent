# Mini DeerFlow 最终评测

本次真实运行使用 deepseek-flash、Qwen3-Embedding-0.6B-4bit-DWQ 和 Qwen3-Reranker-0.6B-4bit。本机 oMLX 提供向量与重排，运行、检查点、Workspace 和 Chroma 均在独立临时目录。报告输出保存在忽略目录 `backend/data/release-eval/`。命令会消耗配置的模型或 Tavily 额度。

## 冻结语料和方法

- `p12-gold-1` 包含 12 题、11 份合成 Markdown。书面金标同时冻结同义词、词形、单位、必要证据和章节指纹。语料加金标 SHA256 为 `223b7dbfdbe53eb0da361ffb13ac7587c680fad59e9097bd91d1db8b98766802`。评分使用 `p12-rules-1`，分别核对字面答案和当前 Run 引用对必要证据的覆盖。
- 旧 `p10-gold-1` 仍为 24 题、10 份文档，原金标 SHA256 为 `e7c93d7eae9a709ba815bb04076a753ba4e2e41c4fd3ef2cd9cf9d4586cd78f5`。本次未重跑或改分。P11 的 Thursday/Thursdays 字面差异保留在原记录。
- 四个检索变体使用同一索引、查询和授权范围，无答案题不进入 Recall 分母。候选 Recall@20 按 P10 口径报告同族上限。最后返回最多五个片段。问答实测分别用一次 search_knowledge 与现有自由 Agentic 工具链，两个组都关闭记忆、外网和 HITL，每题新建 Thread。
- 检索的必要证据按原文和位置映射。答案规则的数字或词形命中不等于支持结论。对缺失、冲突、超出 Top5 容量以及无效引用结果另行复核。

```bash
backend/.venv/bin/python backend/examples/release_eval.py --suite rag
backend/.venv/bin/python backend/examples/release_eval.py --suite document
backend/.venv/bin/python backend/examples/release_eval.py --suite files
backend/.venv/bin/python backend/examples/release_eval.py --suite research
backend/.venv/bin/python backend/examples/release_eval.py --suite memory
backend/.venv/bin/python backend/examples/release_eval.py --suite reliability
```

`--dataset` 可替换为独立合成/公开文档目录，`--output` 为新结果目录的父目录。每次启动生成唯一结果 ID。首个真实对照 `b7dd007e-b4aa-4f0a-8ddb-ded503ac0ecc` 在 `f778c5d` 上运行，当时工作区含 P12-B 评测实现。该次逐题与汇总同存 summary.json，现行入口另写 cases.json。无法配置的外部依赖写 `NOT_RUN_EXTERNAL_DEPENDENCY`。

## 检索对照

48 次真实查询全部完成。表中 Recall@5 为有证据题的宏平均，完全覆盖分母为 11 道有证据题。耗时为该次实际检索服务阶段总耗时均值。

| 策略 | Recall@5 | MRR@5 | nDCG@5 | 候选 Recall@20 | 完全覆盖 | 均值 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Dense | 0.9610 | 0.8864 | 0.9020 | 1.0000 | 10/11 | 50.5 ms |
| Dense + Rerank | 0.9740 | 0.9091 | 0.9386 | 1.0000 | 10/11 | 1065.9 ms |
| Hybrid | 0.9610 | 0.8409 | 0.8674 | 1.0000 | 10/11 | 52.8 ms |
| Hybrid + Rerank | 0.9740 | 0.8636 | 0.9050 | 1.0000 | 10/11 | 1097.9 ms |

M3 需要七份不同证据。Dense/Hybrid 各返回 4/7，两个精排变体各返回 5/7。候选召回在该小语料饱和，精排增加近一秒，本次混合组的 MRR 没有超过同条件 Dense。当前默认策略保持原配置。

## 问答对照

| 策略 | 结束 Run | 字面规则通过 | 通过且引证完整 | 可定位引用标记 | 平均耗时 | 平均检索次数 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 单次查证 | 12/12 | 10/12 | 10/12 | 41/41 | 5.10 s | 1.00 |
| Agentic | 12/12 | 12/12 | 11/12 | 55/57 | 16.74 s | 3.83 |

- M3 由单次 4/7 提高到 Agentic 7/7。Agentic 在这一题调用 11 次检索，并留下 `FILE_NOT_FOUND` 工具失败，最终 Run 和答案通过。
- S1 单次检索只找到训练复制品位置，明确证据不足。Agentic 引证了备用仪器所在的 Mica cabinet 17。
- S2 Agentic 的数字匹配了 23 分钟，但正文拒绝将题述暖状态与 warm restart 对应，还使用了两个无法解析为本轮证据的标记。该题未计为引证通过。这也是字面评分不能代替答案验收的例子。
- 两组都报告了 C1 的等优先级压力冲突，以及 U1 找不到序列号。Agentic 有一次实际评估 PARTIAL，未记录评估之后新增金标证据的案例。其余补查属于模型自然工具调用。
- 简短事实采用一次查证通常够用；明确跨多份来源的组合问题可以允许按缺口补查。该建议基于这组观测，数据不足以估计稳定的耗时、显著性或普遍提升。

## 真实业务证据

| 套件 | 结果 | 本地结果 ID |
| --- | --- | --- |
| 文档文献 | PDF 第 1 页和 Markdown 章节双引证，撤权后同 Thread 无新证据，原引用仍可查看 | `e9e57f38-d032-4123-b4f0-be8ff10be52b` |
| Workspace | 实际读取、计算和写入，下载字节精确为 Total: 24 | `53ecfa3a-19c0-4571-a972-110d807a2dd5` |
| 记忆学习 | 六个偏好步骤通过；真实发布 Skill，后续新 Thread 读取；审核 LESSON 后实际核对除法分母为零 | `ac5f6a67-b07e-40ea-b158-e4bc50d0002c` |
| 可靠性 | 实际 Uvicorn 进程重启，原 Run 保存后唯一产物，重复决定幂等，拒绝未写入 | `a0ce32d6-450f-47c9-a76a-9017dce82475` |
| 公开研究 | 首次 Run 碰到原生递归上限，留下已确认报告；独立聚焦案例的 Research 子任务与 Lead 均完成，已下载报告 | 首次 `dc706721-d946-4277-abc5-efd11ac86806`，聚焦 `f6312058-e2a7-49e3-a7a0-ddbb193626b1` |

真实研究的公开 Python 文档缺页探针返回 `RESEARCH_EXTRACTION_FAILED`。聚焦报告的官方来源真实标记为 EXTRACTED，下载内容中存在对应证据 ID。采集的短摘录集中在官方页面介绍，手工复核需看 [Connection.backup 小节](https://docs.python.org/3/library/sqlite3.html#sqlite3.Connection.backup)。公开报告下载 SHA256 为 `68335b0d1bc4ebc5e918df68010011601b8a4e5444d4aceb3412fe1eb87c43e8`。

首版可靠性评测曾在重开 TestClient 事件循环后复用 SDK 连接，产生 `AGENT_EXECUTION_FAILED`，下载列表可见一次确认写入。同一决定未再次执行，返回 409。将评测入口改为两次实际 Uvicorn 进程并复测通过，应用恢复逻辑保持原样。保留首次失败记录 `2f057ca8-453a-47b5-9837-48855ffb6983`。
