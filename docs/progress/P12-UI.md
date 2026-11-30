# P12-UI · 工作台界面收尾

> PLAN_READY，仅设计，未编码/未测试。基线 `e6fb3627b9bcecfacb8b3c657aa7ba976da09e4f`；分支 `refactor/p12-workspace-ui`；[实施合同](../tasks/P12-UI.md)。P12 业务功能冻结，原验收状态不变。

## 2026-11-30 · 设计

- 核对现有 App、ThreadList、ChatPanel、RunStatus、RunTimeline、FilesPanel、Memory/Experience/Capability 面板，以及 DeerFlow 固定版工作台、侧栏、聊天、消息和 Artifact 组件。
- 采用全高左会话栏、中间对话、右侧可折叠工作区和管理入口；保留现有 API/事件/审批/引用及权限、React/Vite 和依赖锁。仅优化阅读和操作布局，不引入新业务机制或 Markdown 解析包。
- 本轮未修改前端源码、后端、配置、用户数据或运行测试。实际浏览器、窄屏、审批及会话切换回归待实现核对。

完成后追加真实 SHA、修改文件、npm ci/build、浏览器和未测记录，状态 PENDING_REVIEW。未经人工确认不得合并、ACCEPTED 或进入新阶段。
