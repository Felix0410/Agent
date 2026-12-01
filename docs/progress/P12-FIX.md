# P12-Fix · 执行效率修复

> **PENDING_REVIEW** · A/B/C/D 已实施并验证，等待原问题人工复测。业务基线 `e6fb362`，修复计划基线 `467ba80`。分支 `fix/p12-runtime-efficiency`。[实施合同](../tasks/P12-FIX.md)。

## 2026-12-01 · 设计与问题基线

- 用户真实 Run：76.06s、3 SEARCH、6 EXTRACT、15条证据、10模型调用含4摘要、累计 Provider 56365/10916 Token，末次摘要11181ms、12→9条消息及近似4189→3502 Token。完整问题与逐次用量/触发依据待本地只读核对；不是严格可控对照。
- 核对现行摘要配置、LangChain 1.4.9 的 Provider total_tokens 触发路径、DeerFlow 固定原版32000/keep10/trim15564及可选消息触发、Research实际20KiB存储与3KiB预览、Lead/Child提示、HITL fingerprint。采用原生策略调整、同Run本地证据focus读取、停止决策和真实诊断；不增加全局预算门禁。
- 本轮只设计，不修改源码、用户数据或真实 .env，不运行测试；实际模型窗口、摘要模式支持、原问题对照和质量收益待验证。

| 阶段 | 目标 | 状态 |
| --- | --- | --- |
| A | 官方摘要配置与用量诊断 | `9bc41c6` |
| B | 联网预览与同 Run 已提取证据精读 | `c8c96cb` |
| C | 简单及复杂联网停止策略 | `2cb0644`、`9272c14`、`bf4bae2` |
| D | 真实对照、直接影响回归与浏览器 | 最终交付提交 |


## A · 原生摘要与用量

- 本地 UI 已有提交 `8a435f7`，工作区干净。集成到本分支为 `b04e95c`。只读核对目标 Run，原文「队员都是谁」，前导问题「今年英雄联盟谁夺冠了」。历史四次摘要模型调用累计 52.109 秒；旧记录无逐次触发依据。实际本地设置仍为 6000/24/8/4000，窗口未显式配置。
- 核对 DeerFlow 固定配置及 Agent 装配和 LangChain 1.4.9 最后一个 AIMessage 的同 Provider 触发路径。默认改为 32000/0/10/15564；Compose 同步。当前摘要仍使用主模型，可选同端点摘要模型，未发送未经验证的 thinking 参数。图仍由官方中间件裁剪和替换。审批指纹包含策略版本及实际摘要配置。
- 用量区分摘要、其它模型、真实 Token、未知次数、近似上下文和联网请求账本。最近 32 次成功摘要记录触发命中及耗时。旧记录缺字段显示未知。
- 摘要、多轮、Child、用量、脱敏、HITL 恢复回归 26 passed，前端 56 模块 build、Ruff 和 Compose config 检查通过。提交 `fix(p12-fix-a): tune native summary and report actual usage`。

## B · 网页回执与同 Run 本地精读

- 搜索简化为证据 ID、等级及有界 URL、标题、摘要，整体≤6 KiB；列表≤3 KiB。取文支持可选 160 字符 focus，返回有界连续原文、字符偏移和命中/截断/本地复用标识。保留历史 HTTP 摘录和原存储。
- 同 Run 同证据首提取串行；再次读取核对活动身份，直接复用已提交正文、哈希和时间。等待期间取消、跨 Thread 和未知外部调用仍拦截。前端用量分别显示网络尝试与本地复用，现有供应商费用上限及 ToolGuard 不变。
- 联网工具/仓库/供应商/报告、研究主链、Child 与 ToolGuard 共 45 passed。合成晚段五人阵容可定位原文，两个并行工具只提取一次。前端 56 模块 build，Ruff 通过。提交 `fix(p12-fix-b): focus and reuse extracted web evidence`。

## C · 联网查证停止策略

- Lead 对简单当前事实直接搜索，证据够用即回答；低调用建议不构成门禁。缺口先精读既有正文，确需时再补来源。明确报告与复杂综合仍走原研究 Skill、可用计划与只读委派。
- Research Child 与 deep-research Skill 同步按证据覆盖停止。未改 RAG 提示、授权、取消、循环保护或 Agent 图。现有前端入口同步复核，56 模块 build。
- Lead、Research Demo、上下文研究、子任务、循环检测与 HITL 共 43 passed，Ruff 通过。提交 `fix(p12-fix-c): stop research when evidence is sufficient`。

### C 修正 · 固定相对日期

- 真实完整方案首轮把「今年」误解成 2025，阵容题答成 T1。保留首轮测量；补充当前服务端日期，并要求日期敏感查询包含解析出的年份及核对来源时期。只改 Lead 提示。
- 日期修正后三次原题运行均返回 2026 阵容；复杂对照仍出现同页多次本地 focus，最终触及原生递归保护。再次收紧提示中的收尾依据，明确同一事实缺失时不循环改写 focus，核心资料齐备先保存报告，外部配额报错后停止联网并写局限。未增加预算。保留此前两轮完整方案的结果。

## D · 真实分组与最终验收

- 新增 `backend/examples/runtime_efficiency_eval.py`，固定原问题及前导轮、双来源事实和复杂报告。A0 `b04e95c`、A1 `9bc41c6`、A2 `bf4bae2` 分别从真实代码树跑 DeepSeek 和 Tavily。脚本检查加载树和分组对应关系，缺配置写 NOT_RUN。每组原题三个样本，双来源和复杂报告各一个。所有现场数据保存在隔离目录，无配置或用户数据写入提交。
- 原题墙钟中位数 72.40、29.15、12.76 秒。最终 A2 三次答出同一五人首发，登记支持均为搜索摘要。双来源核心事实正确。复杂 A2 成功保存，94.63 秒，5 次外部提取、3 次本地复用，累计输入 Token 比其它组多。保留首轮日期错误、递归结束及所有质量限制。[实际对照与复现命令](../release/RUNTIME_EFFICIENCY.md)
- 隔离真实多轮诊断用 3200 配置连续跑 7 轮，摘要两次且均为同 Provider 上报总量触发。第七轮回忆首轮合成代号并接续 calculate = 42。Chromium 158 核对历史阈值与未知依据、新工作区的真实当前阈值、模型分组用量、联网尝试和来源链接。实际研究报告通过 UI 查看并下载，本地 SHA256 为 `9e1328889aa8837091f01dbb11836f24040dc5446b04cea83ba6fd72d7daf3b3`。
- 最终定向后端 pytest 112 passed。Ruff check/format（203 文件）、后端 `uv lock --check --offline`、前端 npm ci/build（56 模块）、Compose config、文档链接与 `git diff --check` 通过。当前项目根 `.env` 的历史 6000/24 配置仍优先，启动时从实际 Run 用量核对。独立摘要模型通过同端点装配测试，真实对照仍使用主模型。
- 提交消息 `test(p12-fix-d): verify runtime efficiency with real comparisons`。状态 **PENDING_REVIEW**，停止开发并等待人工验收。
