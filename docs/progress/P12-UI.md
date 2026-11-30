# P12-UI · 工作台界面收尾

> **PENDING_REVIEW** · 界面调整与回归已完成，等待人工验收。基线 `e6fb3627b9bcecfacb8b3c657aa7ba976da09e4f`；分支 `refactor/p12-workspace-ui`；[实施合同](../tasks/P12-UI.md)。P12 业务功能冻结，原验收状态不变。

## 2026-11-30 · 设计

- 核对现有 App、ThreadList、ChatPanel、RunStatus、RunTimeline、FilesPanel、Memory/Experience/Capability 面板，以及 DeerFlow 固定版工作台、侧栏、聊天、消息和 Artifact 组件。
- 采用全高左会话栏、中间对话、右侧可折叠工作区和管理入口；保留现有 API/事件/审批/引用及权限、React/Vite 和依赖锁。仅优化阅读和操作布局，不引入新业务机制或 Markdown 解析包。
- 本轮未修改前端源码、后端、配置、用户数据或运行测试。实际浏览器、窄屏、审批及会话切换回归待实现核对。

## 2026-11-30 · 实施与验证

- 实施起点 `ff3d940`。重新读取 DeerFlow v2.0.0 固定 SHA 下的 `workspace-content.tsx`、`workspace-sidebar.tsx`、`recent-chat-list.tsx`、`chat-box.tsx`、`message-list.tsx` 和 `artifact-file-detail.tsx`。沿用独立全高导航、限宽的对话阅读区和可开关的文件区域；沿用本项目现有 React、CSS 和状态，产物保留下载与引用查看。[原版对照](../tasks/P12-UI.md#0-实际源码及原版对照)
- `App.tsx`、`ThreadList.tsx`、`styles.css` 和 `DebugPanel.tsx` 提供三栏、会话高亮和恢复标识、管理入口、窄屏抽屉，以及 Esc 关闭与焦点恢复。服务调试保留原请求和状态。面板隐藏时组件仍挂载，Thread 变化通过原有 key 卸载会话数据。
- `ChatPanel.tsx`、`RunStatus.tsx`、`RunTimeline.tsx`、`ApprovalPanel.tsx`、`RunFeedbackPanel.tsx` 重新组织气泡、输入、状态、回复、审批和回执；滚动跟随和 IME 守卫用中文说明。实时摘要直接显示最近真实事件，完整轨迹与反馈仍按需展开，回复只渲染一次。既有 Run 查询、SSE、轮询、发送和取消路径保持原样。
- `FilesPanel.tsx`、`KnowledgeEvidencePanel.tsx` 和局部 CSS 整理文件与产物、文档索引、知识库折叠区、技术 ID 和可定位原文。记忆、经验、知识库、索引和工具目录仍使用原组件与权限。[使用说明](../../README.md#工作台演示与故障排查)

### 构建与边界

- Node 24.13.0 / npm 11.6.2 实际执行 `npm --prefix frontend ci`、`npm --prefix frontend run build`，56 个模块构建成功，安装审计为 0 vulnerabilities。npm 有现有环境变量 `min-release-age` 的提示。 `git diff --check` 通过。
- 比对分支差异，后端、前端 API 模块、依赖锁和部署配置无改动。测试用隔离 Uvicorn、Vite production preview、SQLite/Saver、Workspace、Chroma 与 learned-skills，读取已配置模型，使用合成文件和测试输入。后端全量测试沿用原阶段记录，本轮没有重跑。

### Chromium 158 回归

| 项目 | 实际结果 |
| --- | --- |
| 布局与导航 | 1440×900、1280×800 的 240px 左栏和 350px 右栏；390×844 左右抽屉；另在 900×620 验证右栏覆盖。无页面横向溢出，输入位于可见区域。会话创建、恢复、来回切换、桌面折叠和 Esc 焦点恢复通过。 |
| 输入与 SSE | Shift+Enter 实际换行、Enter 实际发送；Chromium 合成 composition/keydown 检查中文输入法守卫。真实流式输出期间开关抽屉，观测到 1 次 EventSource、0 次重新加载 Run 列表。上翻保持滚动位置，点击「回到最新消息」回底。 |
| 文件、索引与引用 | 浏览器上传合成 `meridian.pdf`，索引期间关闭并重新打开工作区，两段索引实际发布。新 Thread 文件列表与来源隔离，关联知识库后用真实模型查询。Run `603857ca-213a-47be-813b-957f1f169edb` 的引用可跳转 PDF 第 1 页，展开原文中的 `indigo`。 |
| 学习及管理 | 实际声明偏好后在新 Thread 召回，Run `e2d68c23-e49e-4e04-a26e-8769d76b10db` 返回 `Java` 并显示记忆证据。UI 正负反馈实测，真实 Skill 候选 `ccc5d625-b7fe-4239-bc4e-c056baa5fd90` 和失败教训 `5339fb37-7457-474a-8b30-97b0480ad8f9` 从待审变为已批准。工具目录可访问，健康检查返回 `ok`。 |
| 审批、产物、拒绝、取消 | Run `b080bbc9-c88e-48ef-a866-a8d841b0905f` 实际暂停，SSE 204、产物为零，开关面板后审批选择保留。重启后端并刷新浏览器仍恢复到原 Run，批准后下载一份 `ui-approved.txt`，字节为 `Verified total: 42`，SHA256 `a2be57eef5a91c32b20a05cde18931b7eb0f81d999c9ee689db12c904804c3db`。另外实际拒绝和取消待审写入，回执确认拒绝未执行并且无产物。 |
| 缓冲缺口 | 在浏览器请求注入失效的 SSE `Last-Event-ID`。实际服务返回缺口，界面提示仅显示已保存状态，仍通过 GET 显示最终结果。 |

合成数据截图在本机 `/private/tmp/p12-ui.sk3gjo/workspace-{1440,1280,390}.png`，未纳入仓库。中文 IME 使用浏览器合成事件校验，实体键盘输入法、其他浏览器及用户人工验收尚待验证。

提交消息 `refactor(ui): organize workspace around chat and artifacts`。等待用户验收。
