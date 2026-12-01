# 本机部署与备份

原生模式使用 Python 3.12、后端 uv 锁和 Node 24。本机 oMLX Embedding/Rerank、只允许回环访问的 MCP 建议从原生环境接入。Tavily 和 ChatModel 的配置就绪只表示接入配置存在，真实请求结果在 Run 中查看。

## Docker Compose

~~~bash
docker compose config --quiet
docker compose build
docker compose up -d --wait
curl --fail http://127.0.0.1:8080/health
docker compose stop
~~~

浏览器访问 http://127.0.0.1:8080，可在根 `.env` 中调整 `MINIDEERFLOW_WEB_PORT`。容器内 API 固定为 8000，只在项目网络供前端代理使用。宿主原生 `MINIDEERFLOW_PORT` 与此独立。两个容器使用非 root 用户。无模型配置仍可启动、管理会话和上传文件，模型 Run 返回 `MODEL_NOT_CONFIGURED`。

Compose 对受信外部 ChatModel 使用 `MODEL_NAME`、`MODEL_BASE_URL`、`MODEL_API_KEY`，后端单独接收 Tavily key。`HITL_ENABLED` 默认为 false，启用时通过前端审核写工具。

本机 oMLX 服务绑定的宿主 `127.0.0.1` 在容器中指向容器自身。Compose 默认关闭知识索引、记忆和 MCP，不继承宿主 oMLX 配置。`COMPOSE_EMBEDDING_*` 等变量只接受明确安排的容器侧配置。Rerank 仍要求本地回环，记忆默认拒绝远程向量服务。使用当前本机 oMLX 与 MCP 的完整验证请用原生部署。当前未验证容器 host networking。

公开文本 PDF 使用现有 Docling 布局模型。缓存保存在独立命名卷，首次准备需要联网。可将仓库合成 PDF 喂给容器内同一解析器，验证缓存而无需启用 Embedding。

~~~bash
docker compose exec -T backend python -c 'import sys; from minideerflow.knowledge.parser import parse_document; print(len(parse_document("application/pdf", sys.stdin.buffer.read()).blocks))' < backend/tests/fixtures/knowledge/meridian.pdf
docker compose exec -T -e HF_HUB_OFFLINE=1 backend python -c 'import sys; from minideerflow.knowledge.parser import parse_document; print(len(parse_document("application/pdf", sys.stdin.buffer.read()).blocks))' < backend/tests/fixtures/knowledge/meridian.pdf
~~~

生产镜像使用固定 Python 基础镜像版本和摘要、现有后端 uv 锁，以及 Node 24 的 npm lock 构建。镜像包含公开 Skills。`.env`、开发环境、宿主数据和模型缓存不进入镜像。

## 实测环境和占用

macOS arm64 上的 Docker Desktop Linux aarch64 已完成镜像构建、非 root 启动、无密钥上传/503 和真实模型审批重启。后端使用 Python 3.12.13、SQLite 3.40.1 和 FTS5。Docling 2.154.0 的缓存实际支持离线重复解析，前置步骤仍需联网下载资产。Docker 报告后端镜像约 20.5 GB，主要是后端锁在 Linux 安装的 PyTorch/NVIDIA 传递依赖，前端约 76.5 MB。其它平台的镜像大小和运行行为需独立核对。

## 一致性备份

先停服务，再备份完整原生数据目录或 Compose 的 `runtime-data` 命名卷。将 Runtime SQLite、Saver SQLite 及其同目录 sidecar、Workspace、Chroma、已审核 learned-skills 放在同一个备份周期内。若使用自定义路径，纳入对应路径。备份模型缓存为可选项。恢复应在另一个隔离目录或命名卷先验证，避免覆盖正在运行的项目数据。单独复制运行中 SQLite WAL 数据库的主文件无法保证一致性。

Compose 重启可保留已验证审批暂停点。未知写入应先核对产物，等待期间的审批记录不能被自动当成授权。

## 个人资源

Compose 支持透传 `PERSONAL_ENABLED`、`PERSONAL_HISTORY_ENABLED`、`PERSONAL_TIMEZONE`，默认两个开关关闭。日程、逐会话权限、FTS 和原始运行回执共用 `runtime-data` 业务库。恢复卷时同时保留独立 Saver。依赖本机时区数据和 SQLite tokenizer，签入配置示例不代表已实测所有容器平台。
