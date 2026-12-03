# Mini DeerFlow 业务演示

使用仓库根目录下的命令。按 [README](../../README.md) 配置真实 ChatModel、本机 Embedding 与 Rerank，并按需配置 Tavily。脚本会新建隔离的 SQLite、Workspace、Chroma 和 Skill 目录；结果写到 `backend/data/release-eval/<结果 ID>/`。输入只用公开资料或仓库合成数据。命令会使用配置的模型和搜索额度。

## 1. Deep Research · PASS

执行 `backend/.venv/bin/python backend/examples/release_eval.py --suite research`。请 Lead 读取 deep-research Skill，委派一个 Research 子任务确认 Python `sqlite3.Connection.backup` 是否支持其他客户端仍在访问数据库时备份，最后登记 Markdown 报告。

- 真实 Tavily 搜索后，Research 子任务 `da964219-3df1-44f9-8c7e-fd23a8cab7ec` 与 Lead Run `627ac471-a6b3-4173-943c-18be41ded707` 均结束成功。下载产物 `d03b9185-14f8-4909-931e-25f32cbf5bdf`，SHA256 为 `68335b0d1bc4ebc5e918df68010011601b8a4e5444d4aceb3412fe1eb87c43e8`，正文含官方来源证据 ID `e07ffc67-fcf5-4367-8b93-0b19741d3636`。
- 官方段落确认其他客户端访问期间也可备份，保存的提取预览主要是页面介绍，核验这条结论需要打开原文段落。故意访问不存在的公开页面得到 `RESEARCH_EXTRACTION_FAILED`。[Python Connection.backup](https://docs.python.org/3/library/sqlite3.html#sqlite3.Connection.backup)
- 实测首案在原生递归上限处失败，已确认的报告仍在。首案结果 `dc706721-d946-4277-abc5-efd11ac86806`，聚焦复测结果 `f6312058-e2a7-49e3-a7a0-ddbb193626b1`。[评测记录](EVALUATION.md)

## 2. 文档研究 · PASS

执行 `backend/.venv/bin/python backend/examples/release_eval.py --suite document`。合成的 `meridian.pdf` 和 `meridian-notes.md` 源自仓库 fixture。先建立持久知识库、完成索引，再在新 Thread 关联，询问 “Compare the Meridian beacon code found in meridian.pdf and meridian-notes.md”。

- Run `baca06eb-bc2f-493d-981e-8cb592f44a24` 走实际 Docling、Qwen3 Embedding、Chroma、FTS5/RRF 和 Qwen3 Rerank。PDF 第 1 页的 `indigo` 对应 `42103b6c-386a-4548-8bb9-31f2b787d8e4`；Markdown “Meridian shift notes” 的 `copper` 对应 `5a60ec06-d972-4dee-9ca1-fe5e4d5c0b58`。
- 解除关联后在同 Thread 再查，Run `b3b126b9-68fd-424e-b6a3-6a4ef9e79ac1` 没有新增该库证据。撤权前的历史引用仍能查看。脚本结果 `e9e57f38-d032-4123-b4f0-be8ff10be52b`。
- Chromium 158 独立真实 Run `0021db20-2060-4bbe-b6e6-be3ed737caaa`。从最终答复点击两个有效标记，分别打开 PDF 第 1 页与 Markdown 对应章节原文；历史执行轨迹标记“仅显示已保存状态”，并链接到同一份文档来源。

## 3. Workspace · PASS

执行 `backend/.venv/bin/python backend/examples/release_eval.py --suite files`。上传 `numbers.txt`（三行分别为 7、8、9），要求按上传 ID 读取、调用计算工具求和，并把 `Total: 24` 保存到 `p12-total.txt`。

- Run `465c5445-37df-4078-ae62-e930111a7bd8` 确认 `read_text → calculate → write_text`。下载产物 `49d90d9a-ae91-4fc5-a675-33a70f079056`，字节精确为 `Total: 24`，SHA256 为 `620ab05ef83d264ab6d28d18e736ab87f09cad3dcc4e9e198ef9f4130070e163`。脚本结果 `53ecfa3a-19c0-4571-a972-110d807a2dd5`。
- 上传支持 TXT、MD、CSV、JSON 和文本型 PDF，写入支持前四种。用新文件名写入，通过 Run 产物列表下载。

## 4. 跨 Thread 记忆与学习 · PASS

执行 `backend/.venv/bin/python backend/examples/release_eval.py --suite memory`，结果 `ac5f6a67-b07e-40ea-b158-e4bc50d0002c`。

- 声明代码示例偏好 Java，在另一个 Thread 验证实际召回；纠正为 Python、再开 Thread 核对更新，删除后开新 Thread 确认召回为零。共六个偏好步骤通过。历史运行记录仍可查看。
- Run `899b46ac-a3d9-41f3-8178-a822c2db951e` 实际计算和写入，正反馈产生候选 Skill，审核通过后发布。新 Thread 的 Run `33ab3868-e099-455b-9c45-f978d15e6d18` 通过 `list_skills`、`read_skill` 读取该版本并完成任务。第二份产物 SHA256 为 `a2be57eef5a91c32b20a05cde18931b7eb0f81d999c9ee689db12c904804c3db`。
- 对除零工具失败提交负反馈，审核产生 LESSON `7c6fc151-ea33-40a2-ba20-9a40ef3ec1d2`。不同 Thread 的 Run `bb47d6c6-ca50-4fc5-9390-1df84a38c067` 留下召回证据并实际核对分母为零。该样本只证明运行链路。

## 5. 审批、重启及取消 · PASS

执行 `backend/.venv/bin/python backend/examples/release_eval.py --suite reliability`。在隔离服务启用 HITL 后，发起“实际调用 write_text 创建 p12-approved.txt，正文只写 42”。首个进程到达审批中断时，SSE 返回 204，产物为空。重启后打开原 Run，批准原待审动作。

- 原生实测 Run `a827b610-8635-4a72-87d1-3d6ab894c276` 重启后恢复，最终只有一份正文为 `42` 的产物。重复决定未入队。另一个 Run `7844c41c-4130-47e2-aa89-290ef8f35a8c` 拒绝后未写入。脚本结果 `a0ce32d6-450f-47c9-a76a-9017dce82475`。
- 浏览器独立的暂停时取消案例无产物，切换 Thread 后旧结果可见。Compose 中实际重启后端容器，原 Run `c80c4ec4-13bf-4337-afe6-51fd337e62c9` 恢复，唯一产物 SHA256 为 `73475cb40a568e8da8a045ced110137e159f890ac4da883b6b17dc651b3a8049`。[部署实测](DEPLOYMENT.md)
- 进程内原评测因复用已关闭的 SDK 事件循环曾失败，仍有一份已确认产物且重复提交没有再写。后续用两个独立 Uvicorn 进程复测。保留失败结果 `2f057ca8-453a-47b5-9837-48855ffb6983`。[评测记录](EVALUATION.md)

## 确定性回归与人工验收

`test_loop_detection.py` 用受控模型验证同一 Thread 的一次八工具正常任务与随后 15 个 Run。工具结果未知、重复决定、取消和 SSE 缓冲缺口由专项测试覆盖。这些是确定性验证，独立于上面的真实模型和浏览器结果。用户人工验收仍待完成。[最终验收表](RELEASE_CHECKLIST.md)

## P13 个人管理演示

运行 `backend/.venv/bin/python backend/examples/personal_demo.py --env-file .env --root /path/to/new-isolated-dir`。真实模型处理虚构工作坊的审批和历史声明，现有 Embedding/Chroma 建立手册索引，记忆 Worker 提取偏好。联合询问只给建议。更正偏好、改日程、撤回历史及知识库关联后，另开 Thread 重新核对。隔离结果记录真实 H、K 及记忆召回来源。手动验收可用左栏「日程」及「历史检索授权」，命中的真实引用直接定位来源。[P13 进度](../progress/P13.md)

## P14 后台实验与提醒

在事件箱创建实验成功条件，选择已有会话和「启动 Agent」，指令包含明确要读取的指标。登记后运行合成信号示例。连续检查显示 `JOB_RUNNING` 时，会话没有自动 Run。计算结束后，从消息中心打开完成通知，在原会话查看 `read_trigger_context` 的真实回执和分析报告。再尝试自然语言的一次提醒，从原审批面板批准，关页后重新打开消息中心查看。复现命令、实测记录及已知限制见 [Always-on 验收](ALWAYS_ON.md)。

## P15 个人管理工作台

1. 在「事件箱 → 人工待办」登记事项、关联目标或明确标记完成。在「目标」创建每周次数、数值或里程碑目标。用虚构数据记录两次训练、撤回其中一次，查看进度和日志。
2. 在「建议」明确同意发现后发送「明天下午要整理实验结果」。等待建议出现，核对原话，编辑并明确登记待办，或点忽略。可在该页关闭发现或清除未接受摘录。
3. 在「规划」指定日期与每天可用时间，查看冲突和空闲。对明确允许移动的日程设置「可调整」，保存草稿、核对前后时段，再确认应用。如果另一次写入改变了范围内日程或关联，重新生成草稿后再审批。
4. 在对话中询问「本周目标进度和今天安排」。也可通过 P14 周期委托读取进度并给出文字建议，返回消息中心打开原 Run。[P15 操作和证据](PROACTIVE_PERSONAL.md)
