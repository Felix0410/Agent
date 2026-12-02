# Personal Agent

面向个人的本机任务 Agent。它将多轮会话、受控工具、可追溯来源、目录内文件和人工审批放在同一个工作台中。核心运行架构沿用 P11，个人业务扩展包括日程、历史与后台委托。

| 能力 | 可验证的结果 |
| --- | --- |
| 会话与任务 | 同一 Thread 的多轮上下文、Todo、只读子任务、原生摘要、Run 轨迹及取消 |
| Workspace | 上传 UTF-8 文本或文本型 PDF，读取登记文件、计算、生成并下载文本产物 |
| Deep Research | Tavily 搜索及页面提取、来源等级、报告与真实引用 |
| 文档知识 | Docling 文本型 PDF、文本索引、Embedding、Chroma、FTS5/BM25、RRF 和可选重排。授权知识库可关联到新会话 |
| 记忆与学习 | 用户长期偏好、纠正和删除；人工审核后发布 Skill 或失败教训 |
| 个人管理 | 可选日程、逐会话授权的历史原话检索，联合当前记忆和已关联知识库 |
| 后台委托 | 事件箱、定时和周期、实验状态、前置依赖、Agent 按需运行及站内通知 |
| 可靠性 | 重复调用检测；启用后可审批指定写工具，核验后的暂停点可重启后恢复 |

本项目使用单用户本地信任边界。任意代码执行、Sandbox、OCR、视觉/多模态、层级 RAG、多租户和分布式部署不在交付范围。

## 原生启动

准备 Python 3.12、uv 和 Node 24。在仓库根目录保留现有 `.env`，初次使用从模板创建。

~~~bash
test -f .env || cp .env.example .env

cd backend
uv sync --locked --group dev
uv run --locked python src/minideerflow/main.py
~~~

在另一个终端从仓库根目录运行。

~~~bash
cd frontend
npm ci
npm run dev
~~~

浏览器访问 http://127.0.0.1:5173。Vite 代理和后端读取根目录的 `MINIDEERFLOW_PORT`，默认 8000；本机 oMLX 占用该端口时可为 Personal Agent 选择 8001。后端使用 `backend/pyproject.toml` 和 `backend/uv.lock`。仓库根目录另一份 Python 清单保留供原用途核对。

PyCharm 选择 `backend/.venv/bin/python`，Run/Debug 的脚本为 `backend/src/minideerflow/main.py`，工作目录为 `backend/`。后端按源码位置定位根 `.env`，可直接运行脚本。修改配置后重启后端；修改代理端口后同时重启前端。

## 配置

复制模板后只在自己的 `.env` 填写配置。健康接口只确认进程就绪，外部请求用实际 Run 回执核对。

| 配置 | 作用 |
| --- | --- |
| `MODEL_NAME`、`MODEL_API_KEY`、`MODEL_BASE_URL` | 支持 Tool Calling 的 OpenAI 兼容 ChatModel；配置缺失时会话和上传仍可用 |
| `KNOWLEDGE_ENABLED=true`、`EMBEDDING_MODEL`、`EMBEDDING_BASE_URL`、`EMBEDDING_API_KEY` | 索引与检索。oMLX 使用实际本机地址，如 `http://127.0.0.1:8000/v1` |
| `RERANK_MODEL` | 可选本地重排。实测模型为 `Qwen3-Reranker-0.6B-4bit`，与本机 Embedding 复用配置端点 |
| `TAVILY_API_KEY` | 注册真实联网检索、提取及报告工具 |
| `MCP_CONFIG_PATH` | 可选本机可信 MCP 配置，端点及工具仍受现有策略校验 |
| `MEMORY_ENABLED`、`EXPERIENCE_LEARNING_ENABLED` | 默认关闭，启用后按反馈产生待审结果。默认使用本机向量服务 |
| `HITL_ENABLED=true` | 默认关闭；Lead 的 `write_text` 和已注册的 `save_research_report` 执行前需要审批 |
| `SUMMARIZATION_*` | 默认 Token 阈值 32000、关闭消息数触发、保留 10 条、摘要裁剪 15564；已有 `.env` 的显式值优先。可选 `SUMMARIZATION_MODEL_NAME` 使用同一端点 |
| `PERSONAL_ENABLED`、`PERSONAL_TIMEZONE` | 默认关闭。日程可用 IANA 时区，默认 Asia/Shanghai。无模型也可在工作台管理 |
| `PERSONAL_HISTORY_ENABLED` | 默认关闭，需开启个人管理，再逐会话授权 |
| `ALWAYS_ON_ENABLED`、`ALWAYS_ON_STATUS_ROOT` | 默认关闭。启用需开启个人管理，实验状态目录可选 |
| `LOG_LEVEL` | 应用摘要日志级别，默认 INFO |

上传支持 TXT、MD、CSV、JSON 和 PDF。文本写入支持 TXT、MD、CSV、JSON，可下载且不可覆盖同名产物。PDF 文本抽取首次可能需要准备 Docling 模型缓存。

## Docker Compose

~~~bash
docker compose config --quiet
docker compose up -d --build --wait
curl --fail http://127.0.0.1:8080/health
~~~

容器非 root，Web 宿主端口只绑定回环。数据库、文件和模型缓存使用命名卷。桥接模式可接入容器可达的受信 ChatModel，当前本机 oMLX 和 MCP 使用原生启动。环境复现、缓存准备与停机一致性备份见 [部署文档](docs/release/DEPLOYMENT.md)。

## 工作台、演示与故障排查

左侧创建或切换会话，底部可打开记忆与学习、工具与 Skills、服务调试。中间输入框支持 Enter 发送和 Shift+Enter 换行。右上角「工作区」与输入框旁的入口打开同一面板，可上传文件、查看和下载产物、管理文档索引与知识库。窄屏使用抽屉，按 Esc 可关闭。待审批操作在对应回复旁显示。左栏「日程」显示今天或未来七日，支持单次有明确时刻的事项。对话中创建、修改和取消必须审批，表单提交由用户直接确认。

「历史检索授权」按左栏当前会话独立开启。检索只返回已完成的用户原话，命中片段会送给已配置的主模型。撤回阻止新的历史检索，旧回执仍保留。删除长期记忆与撤回原对话授权是独立操作。与个人工具同轮的联网、MCP 和委派会被拦截。跨轮隐私仍需依赖本机信任边界和用户对共享内容的选择。

- [五条业务演示](docs/release/DEMO.md) 包含可重复输入、实际 Run、引用、下载校验及失败记录。
- [真实评测](docs/release/EVALUATION.md) 包含冻结金标、检索/问答对照与限制。
- [Personal Agent RAGAS 评测](docs/release/PERSONAL_RAGAS.md) 记录 8 题固定样本的消融、评判失败及复跑命令。
- [P16 最终系统评测](docs/release/P16_FINAL_EVALUATION.md) 汇总自建合成业务基准的 450 个场景，分别报告真实模型端到端任务、文档检索问答、任务发现配对消融和受控调度。逐题回执、评分边界及待人工复核项见 [P16 证据目录](docs/release/evidence/p16/)。
- [联网与摘要效率对照](docs/release/RUNTIME_EFFICIENCY.md) 包含实际生效配置、原题复测及证据限制。
- [架构](docs/ARCHITECTURE.md)、[最终验收表](docs/release/RELEASE_CHECKLIST.md)、[阶段记录](docs/progress/) 提供源码路径和审查依据。

浏览器中可以展开每个 Run 的执行轨迹核对已登记回执、用量和产物。SSE 断线或缓存过期时由 HTTP 快照恢复显示。若出现 `OUTCOME_UNKNOWN`，先核对产物或外部系统，再决定是否在新任务中写入。原检查点无法安全继续时，保留历史并新建 Thread。

检索不可用时检查 Knowledge 开关、容器/宿主地址和索引状态。该运行的有效引用可以点开原文；引用存在仍应核对支撑是否充分。已提取网页不代表独立核真。记忆筛查不能保证识别所有私人信息，避免在反馈与记忆中放入凭据或隐私。

## 后台委托与实验状态

在现有配置中开启 `PERSONAL_ENABLED=true` 和 `ALWAYS_ON_ENABLED=true`，然后在「事件箱」登记委托、在「消息中心」查看到期提醒和自动 Run。只需通知时不调用模型。自然语言创建或修改委托需要审批，自动 Run 使用原会话、原执行轨迹与当前授权。

给训练脚本配置独立目录，并将部署端的 `ALWAYS_ON_STATUS_ROOT` 指向同一目录。每次实验用唯一 `job_id`，计算开始写 `RUNNING`，成功后用相同方式写 `SUCCEEDED` 和实际指标。

~~~python
import json, os, tempfile
from datetime import UTC, datetime

def publish_status(directory, job_id, state, metrics):
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as tmp:
        json.dump({"job_id": job_id, "status": state,
                   "updated_at": datetime.now(UTC).isoformat(),
                   "result": {"metrics": metrics}}, tmp, allow_nan=False)
    os.replace(tmp.name, os.path.join(directory, f"{job_id}.json"))
~~~

`directory` 是部署者配置的独立状态目录，`job_id` 由训练程序生成。合成信号示例、实测记录和恢复边界见 [Always-on 验收](docs/release/ALWAYS_ON.md)。

## 参考与许可

独立实现参考 DeerFlow 2.0.0 固定提交的 Agent 和运行事件组织，以及 Hermes Agent 的长期记忆与程序性经验。LangChain 与 LangGraph 通过现有依赖使用。上游 DeerFlow 与 Hermes 在所参考提交使用 MIT；本仓库未记录独立项目许可证，项目许可由仓库所有者决定。[DeerFlow LICENSE](https://github.com/bytedance/deer-flow/blob/7e7f0410797693cf882594555ba414e0361d4c6f/LICENSE) · [Hermes LICENSE](https://github.com/NousResearch/hermes-agent/blob/7bdd2f4eee0684dad9393980e09c8de910ff8ef1/LICENSE)

### 主动式个人管理（P15）

在应用环境中启用 `PERSONAL_ENABLED=true`、`ALWAYS_ON_ENABLED=true` 和 `PERSONAL_PLANNER_ENABLED=true`。重启后从「个人管理」查看概览、建议、目标和规划，从「事件箱 → 人工待办」登记自己的事项。目标进度由用户确认的活动日志、数值记录或里程碑计算。

如需主动发现，再配置 `PERSONAL_DISCOVERY_ENABLED=true`，并在「建议」中明确同意。符合线索的新用户对话会把当轮原话和时间交给当前主模型进行一次额外提取。关闭发现可撤销同意并清除未接受建议的摘录。接受建议与应用计划分别需要明确确认。未配置模型时，可继续手动管理目标、待办、日程和计划。[操作与验证结果](docs/release/PROACTIVE_PERSONAL.md)
