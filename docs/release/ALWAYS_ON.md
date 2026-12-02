# Always-on Personal Agent

P14 为单用户、单后端进程提供持久委托。事件箱支持一次定时、按本地日历周期、外部实验状态、已存在的前置 Run 或执行、显式日程提醒。消息中心保存触发、提醒、审批及终态，关闭浏览器后可重新查看。

## 启用与使用

在现有 `.env` 设置 `PERSONAL_ENABLED=true` 和 `ALWAYS_ON_ENABLED=true`，重启一个后端 Worker。扫描默认 5 秒，单批最多 20 项，默认探测并发为 4，活动及暂停委托默认上限 200。个人时区沿用 `PERSONAL_TIMEZONE`。无模型配置时仍可保存通知及检查条件，待派发 Agent 按退避间隔重试至截止。

- 在「事件箱」手动确认触发条件、通知内容或已有目标会话和任务指令。也可发起自然语言委托，核对工具参数后提交原生审批。委托的五个写工具始终要求批准或拒绝。
- 暂停保留尚未派发的执行，恢复后仍按原截止判断。取消会停止未来触发。已派发的 Run 由原取消入口管理。成功的自动任务将报告保存在原会话。需要工作区产物时启用 `HITL_ENABLED`，由原写入审批确认。
- 日程由「日程」面板维护。普通日程在事件箱只读展示，显式新建的提醒会跟踪触发之前的改期和取消。周期任务按 IANA 时区计算，停机补跑限最近一个且在 24 小时内。尚未结束的周期任务会跳过错过的轮次。
- 自动调用限本地受控工具，使用当前授权记忆、知识、历史和日程。外部结果由 `read_trigger_context` 作为不可信数据返回。Run 已关联后，调度器保留实际回执，不重放。

## 外部实验状态

`ALWAYS_ON_STATUS_ROOT` 指向独立且可读的目录，放在仓库和应用数据之外，路径不使用软链。每次实验生成唯一 ASCII job ID。部署者让实验程序在该目录用同目录临时文件和 `os.replace` 写入 `<job_id>.json`。示例程序持续计算合成信号去噪，并发布 `RUNNING` 与 `SUCCEEDED`。

~~~bash
cd backend
uv run --locked python examples/always_on_demo_job.py example-job-unique /absolute/separate/status --minimum-seconds 30
~~~

先登记对应委托，再启动示例。JOB_STATUS 默认轮询间隔 600 秒、截止 7 天，验收改为 10 秒。文件时间必须带偏移且不早于委托创建时刻。结果限 `metrics`、`summary`、`error_code`，文件上限 64 KiB，结果上限 16 KiB。校验连续失败五次后暂停并通知。外部状态目录不可用时，其他触发类型仍可使用。

API 以 `/api/always-on` 开头。可查询 `/status`、`/events`、任务的 `/checks` 与 `/executions`、`/notifications`。编辑和状态变更要求当前 revision 与幂等键，通知读状态持久保存。Run、产物和审批沿用原 API。升级前先处理存量待审 Run，旧审批因配置或工具签名不匹配时按原逻辑停止恢复。

## 实测验收

2026-12-02，原生 macOS 后端、Chromium、独立 SQLite/Saver/Workspace，模型从本地配置读取。实验进程计算的是合成信号。以下 JSON 来自运行 API 回执，仅包含合成数据。

| 场景 | 实际观察 |
| --- | --- |
| 独立实验运行及等待期间重启 | 两次 `JOB_RUNNING`，0 Run、0 模型工厂调用。后端重启时委托仍 ACTIVE、实验进程仍在计算。生产者发布 SUCCEEDED 后生成唯一自动 Run。PSNR 从 23.0081 到 32.5575，报告通过 `read_trigger_context` 核对同一份指标。再次重启后执行仍为 1。 |
| 周期与依赖 | 真实模型成功运行两次周期总结。推进三天时只补最近一次。第二次 Run 完成后唤醒一个同会话 Run。另用试运行中真实 FAILED 的 Run 验证后续委托失败、0 新 Run、0 模型工厂调用。 |
| 日程 | 改期后旧时间不发，新时间一次提醒。取消日程后未发提醒转 CANCELLED。普通日程可从事件箱查询，整个分支 0 模型工厂调用。 |
| 自动任务审批 | 原审批等待时无产物。独立进程加载相同 SQLite 与 Saver 后批准同一 Run，写入一个 `p14-review.txt`，再次提交同一决定没有重新入队。 |
| Chromium | 从完成通知定位合成信号报告和执行轨迹。自然语言委托经 UI 批准，关闭原页后另开页仍可看到到期通知，提醒执行 `run_id=null`。390px 视口宽度与页面宽度均为 390，验证表单新建、暂停、恢复、取消。 |

最终实测 Run `ee352e43-840e-4ef2-b35c-8c5b12764ba0`。外部进程完成 6877 次迭代，状态发布到触发回执耗时 0.160 秒，模型 2 次、工具 1 次，Run 用时 2160 ms，供应商返回输入 3861 Token、输出 229 Token。该延迟来自一次 10 秒检查间隔、1 秒扫描间隔的验收样本。

证据：[最终实验](evidence/p14/experiment-final.json) · [首轮实验](evidence/p14/experiment-first.json) · [等待期间重启](evidence/p14/experiment-restart.json) · [周期、日程和审批](evidence/p14/workflow.json) · [失败依赖](evidence/p14/failed-dependency.json) · [浏览器业务回执](evidence/p14/browser.json)

复现命令从仓库根目录运行，`--output` 传入全新且位于仓库之外的路径。

~~~bash
cd backend
uv run --locked python examples/always_on_acceptance.py --env-file ../.env --output /absolute/tmp/p14-experiment
uv run --locked python examples/always_on_workflow.py --env-file ../.env --output /absolute/tmp/p14-workflow
~~~

工作流早期验收脚本先遇到日程接口 HTTP 405 与审批字段名错误，改用 PATCH 返回的 revision 和实际审批字段后复测。同进程重新创建 TestClient 时，LangChain 的 HTTP 连接池仍关联已关闭的事件循环，出现 `AGENT_EXECUTION_FAILED`，当时已有写入回执，保留该失败且未补写。最终使用独立后端进程验证重启恢复。浏览器首轮中模型曾把已保存回执描述成仍待批准，审批动作、任务及到期通知以数据库为准，提示词随后明确成功回执已经通过批准。模型自由文本仍可能误述。

停机期间没有实时检查。交付范围为单进程与站内通知。实际训练服务器、容器内的任务业务链、系统级通知和多实例未验证。本次保留 P13-F [最终消融报告](PERSONAL_RAGAS_V3_FINAL.md)及 **BLOCKED** 结论。
