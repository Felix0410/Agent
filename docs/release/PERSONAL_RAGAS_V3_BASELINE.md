# Personal Agent · v3 冻结基线

P13-F 复用现有 Lead、ToolRegistry、ToolGuard、知识库、SQLite 和 LangChain 原生摘要。DeerFlow v2.0.0 固定版本的 Lead 通过同一个 `create_agent` 装配工具和中间件；其 Deep Research Skill 先核对已得证据，再按未覆盖问题定向补查。Mini DeerFlow 保留这条链，本地文档的 Docling、Chroma 和 SQLite 权限仍由原服务管理。[DeerFlow Lead](https://github.com/bytedance/deer-flow/blob/7e7f0410797693cf882594555ba414e0361d4c6f/backend/packages/harness/deerflow/agents/lead_agent/agent.py) · [Deep Research Skill](https://github.com/bytedance/deer-flow/blob/7e7f0410797693cf882594555ba414e0361d4c6f/skills/public/deep-research/SKILL.md)

## 可复现边界

- 冻结运行时 `12e55f77aaa815b00c7c0906679d562b379b8fd9`。评测入口核对实际导入目录的 Git blobs，实际归并 SHA-256 为 `3e1a4f1c842e2136b8441b454c5dc1c2b60205fb1adf5ea7186e52e5796ccbbd`。[实施合同](../tasks/P13-F.md)
- v3 共 100 题。Dev 40，test 60。资料、虚拟用户和场景族拆分，按各 split 建立真实索引。文档工作时钟为 2030-04-03 08:00 Asia/Shanghai。v2 的雨天活动地点不能推出集合点，v3 将集合点和已经确认的地点安排分开给定，新旧分数独立。v3 金标 SHA-256 为 `f4772ad8d72994a09b704955de9c99db2053c5cd36f681bcd7be80aed67d250c`。出处、许可证和文件哈希随冻结资产保存。金标出处由确定性检查核对，独立人工复核 pending。[冻结资产](../../backend/tests/fixtures/personal_rag_gold_3/manifest.json) · [划分](../../backend/tests/fixtures/personal_rag_gold_3/split.json)
- 每组拥有单独应用目录。用已关闭的语料模板复制知识索引，每道每组通过真实 Worker 建立偏好，核对 active kind、content、revision、scope、attribute；按场景初始化授权历史和日程。同题初始内容或元数据不一致时不计入配对。比较使用实际 ToolMessage、有界摘录、SQL 回执及模型请求中的记忆。人工语义支持、拒答、引用完整性和偏好使用与机械断言分开。
- DeepSeek 生成使用供应商默认采样，Embedding 和 Rerank 使用同一个已配置的本地 Qwen 模型。manifest 记录不含密钥的模型、主机、索引 profile、候选数、摘要是否启用及其阈值、生产锁。实际 RAGAS 0.4.4 复用同一 DeepSeek 模型，关闭思考、输出上限 4096。虽然请求 temperature 为 0，DeepSeek Flash 在非思考模式下使用固定 1.0。独立 judge 凭据未配置，校准和预选 dev 样本均为 NOT_RUN_EXTERNAL_DEPENDENCY。
- v2、v3 首批试验和 v3 dev 正式结果独立。v3 初批出现跨 TestClient 事件循环复用异步连接池，D3 在首个模型请求即失败，M029 偏好题还触发了可选历史字段的 KeyError；已保留失败，两项仅在评测隔离入口修复。正式基线从锁定源码继续。顺序执行被有意中断一次，再按缺失样本并行补齐，已保存行未覆盖。

## 判分校准

| 样例 | ContextPrecision | ContextRecall | Faithfulness | FactualCorrectness |
| --- | ---: | ---: | ---: | ---: |
| 青桥正确答案 | 1.000 | 1.000 | 1.000 | 0.000 |
| 错误地点 | 1.000 | 1.000 | 0.000 | 0.000 |
| 部分地点 | 1.000 | 1.000 | 1.000 | 0.670 |
| 自相矛盾 | 1.000 | 1.000 | 0.500 | 0.670 |
| 正确拒答 | null | null | null | 1.000 |

青桥的正确答案和错误地点的 F1 相同，且低于部分地点和自相矛盾答案。上下文固定时 Precision/Recall 对生成答案错误不敏感，这符合指标输入口径。缺上下文的三个指标保留空值。逐样本真实得分保留，当前 judge 的分数只作为辅助。 [校准输入](../../backend/tests/fixtures/personal_rag_calibration/manifest.json)

## 复现

```bash
baseline_root=$(mktemp -d)
git archive 12e55f7 backend/src | tar -x -C "$baseline_root"
PYTHONPATH="$baseline_root/backend/src" backend/.venv/bin/python \
  backend/examples/personal_ragas_export.py --dataset personal-rag-gold-3 \
  --env-file .env --runtime-ref 12e55f7 --split dev --groups D2 D3 P0 P1 \
  --output backend/data/p13-f-repro/dev-baseline
```

先以 `--smoke` 跑预选 dev 小批。路径独立时可用 `--shard 0/4` 到 `--shard 3/4` 并行运行相同计划。正式记录按题号和组别合并，已落盘的失败与成功保留。日历规则、授权安全及人工语义正确性不从 RAGAS 自动推断。

## v2 回归与 v3 dev 基线

v2 同一冻结题真实生成 16/16。下表的四项顺序为 ContextPrecision、ContextRecall、Faithfulness、FactualCorrectness。v2 仍留作历史诊断。

| v2 组 | RAGAS 宏均值及有效分母 |
| --- | --- |
| D2 | 0.417（6/6） / 0.917（6/6） / 0.824（6/6） / 0.418（6/6） |
| D3 | 0.639（6/6） / 1.000（6/6） / 0.911（6/6） / 0.403（6/6） |
| P1 | 0.333（3/4） / 0.750（3/4） / 0.625（1/4） / 0.403（4/4） |

v3 dev 原运行时写出全部 80 个计划行。D3 有 5 个递归上限失败、2 个评测超时，原样保留。其余组本轮生成成功。

| v3 dev 基线组 | 成功 | 机械必要事实覆盖 | 单题模型 / 工具调用均值 | 单题输入 / 输出 Token 均值 | 耗时均值 / 中位 / p95（秒） |
| --- | ---: | ---: | ---: | ---: | ---: |
| D2 | 22/22 | 8/34 | 2.00 / 1.00 | 4,399.64 / 620.77 | 7.34 / 6.69 / 11.24 |
| D3 | 15/22 | 23/34（11 未知） | 10.07 / 9.73 | 58,902.40 / 9,210.73 | 55.97 / 56.79 / 94.53 |
| P0 | 18/18 | 23/34 | 2.94 / 2.56 | 8,699.89 / 1,321.50 | 9.71 / 8.57 / 19.12 |
| P1 | 18/18 | 26/34 | 6.61 / 7.89 | 29,480.11 / 5,146.28 | 32.01 / 11.01 / 76.25 |

耗时和用量只统计成功样本，失败率按全部样本。文档覆盖统计已核验的必要位置。融合组同时使用日程时刻/版本、历史原话和当前记忆等机械证据。用量不含索引、额外固定排名查询及 judge。分数及最终并跑对照统一见 [P13-F 综合报告](PERSONAL_RAGAS_V3_FINAL.md)。

### 生效参数

| 设置 | 实测配置 |
| --- | --- |
| 生成 | `deepseek-flash`，`api.deepseek.com`，供应商默认采样，单请求超时 45 秒 |
| 本地向量和重排 | `Qwen3-Embedding-0.6B-4bit-DWQ`、`Qwen3-Reranker-0.6B-4bit`，`127.0.0.1:8000` |
| 索引 | Embed profile `d4d93078376fe24409836c124e29ed4e1e37b84db6167690-1024`，Embedding 批 16，候选 20，最多切片 2000，页限 100。单次消融 top 5 |
| 摘要 | 主模型、原生开启，近似 Token 阈值 6000，消息阈值 24，保留 8，裁剪目标 4000，窗口未确认 |
| 生产锁 SHA-256 | `efbf5547330b567e5bf94bbd607c04bb838229bc5b450a09ec520810e1cab70e` |
| RAGAS 锁 SHA-256 | `d3f69a7d596b616257332637882c357f61ac94aaa73587c07519c7d3a5394a2e` |
