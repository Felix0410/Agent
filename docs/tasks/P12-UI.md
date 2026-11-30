# P12-UI · DeerFlow 风格的轻量工作台调整

> PLAN_READY，仅 UI 收尾补充，不是 P13，不增加业务功能。基线 feat/p12-final-delivery @ e6fb3627b9bcecfacb8b3c657aa7ba976da09e4f；分支 refactor/p12-workspace-ui。保留 P12 与以前阶段人工验收状态。用户已要求参考 DeerFlow 优化前端，优先实现少量布局和交互改动，再恢复人工验收。后端、API、数据、配置、Agent、依赖框架和权限不改；不合并 main。

## 0. 实际源码及原版对照

固定 DeerFlow v2.0.0 @ 7e7f0410797693cf882594555ba414e0361d4c6f，核对以下实际文件（链接均为固定 SHA）：
- [workspace-content.tsx](https://github.com/bytedance/deer-flow/blob/7e7f0410797693cf882594555ba414e0361d4c6f/frontend/src/app/workspace/workspace-content.tsx)：全高 SidebarProvider + WorkspaceSidebar + min-w-0 内容区。
- [workspace-sidebar.tsx](https://github.com/bytedance/deer-flow/blob/7e7f0410797693cf882594555ba414e0361d4c6f/frontend/src/components/workspace/workspace-sidebar.tsx)、[recent-chat-list.tsx](https://github.com/bytedance/deer-flow/blob/7e7f0410797693cf882594555ba414e0361d4c6f/frontend/src/components/workspace/recent-chat-list.tsx)：侧栏按导航和历史组织，可折叠、选中态明确、长标题截断。
- [chat-box.tsx](https://github.com/bytedance/deer-flow/blob/7e7f0410797693cf882594555ba414e0361d4c6f/frontend/src/components/workspace/chats/chat-box.tsx)：聊天区 + 可展开 Artifact 区，关闭后恢复聊天宽度。
- [message-list.tsx](https://github.com/bytedance/deer-flow/blob/7e7f0410797693cf882594555ba414e0361d4c6f/frontend/src/components/workspace/messages/message-list.tsx)：阅读宽度约束、消息分组、子任务与文件、流式提示、复制和用量。
- [artifact-file-detail.tsx](https://github.com/bytedance/deer-flow/blob/7e7f0410797693cf882594555ba414e0361d4c6f/frontend/src/components/workspace/artifacts/artifact-file-detail.tsx)：产物标题、预览/代码与操作分离。本项目只保留已有下载/原文查看，不实现代码编辑、HTML 执行、其它格式预览。
- 我方 App.tsx 目前把 ThreadList/ChatPanel 置于窄双栏，FilesPanel/MemoryPanel/CapabilityPanel/调试区纵向排列；styles.css 全局 main max-width 900px、所有 section 卡片、input 宽100%，影响 checkbox/按钮与长历史阅读。ChatPanel 已有唯一 GET、SSE gap/204/重连、切换竞态保护及 RunStatus/RunTimeline；FilesPanel 已有独立上传/下载、DocumentPanel/KnowledgeBasePanel。直接保留这些组件和状态管理，不迁移 Next.js/Tailwind/shadcn、路由/全局 store，不复制原版不具备的 rename/delete/share/project/agent/model 切换入口。

## 1. 布局（桌面主场景）

全窗口高度，三栏 CSS Grid/Flex，独立滚动；不使用全页面 max-width 900px。
- 左栏约 240px（可折叠至窄图标/文字栏）：Mini DeerFlow 品牌、醒目的「+ 新建会话」、历史列表、当前项高亮、需要恢复标识；标题可选字段保留在紧凑创建表单（默认直接新建），刷新和真实错误保留。底部独立入口「记忆与学习」「工具与 Skills」「服务调试」，开启管理面板（右侧同一个区域或独立非阻塞面板），不离开当前 ChatPanel，不重置 Thread，不制造新 API。关闭后回工作区/聊天。无空壳按钮。
- 中间主栏占剩余宽度；顶部紧凑当前会话标题和工作区开关；正文独立滚动、阅读区 max-width 760–840px，居中，用户输入用浅色气泡靠右，助手回复自然正文靠左，留白明显，不再给每一轮套大绿边卡片；顶部无巨大品牌横幅。底部固定/粘滞输入框（只占主栏、不遮历史或审批），Enter 发送、Shift+Enter 换行、中文 IME isComposing/keydown 229 不误发；同一 send 函数、现有2000字符与所有禁用条件保持。点击发送、加载、错误、取消、审批状态真实可见；只在已靠近底部或发新消息时跟随滚动，用户上翻读历史不抢滚动，提供回到底部按钮（实际滚动）。无会话时提示先创建，选空会话时显示简洁欢迎语，不伪造示例会话或执行结果。
- 右栏约 320–380px，默认收起以保留主对话宽度，可按顶部「工作区」打开；若用户需要上传文件，可从输入区附近同一个按钮打开，不复制上传逻辑。工作区内组织「文件与产物」「文档索引」「知识库」为可切换标签或可折叠子区（推荐现有 FilesPanel 的三个子区，最小改动）；实际已登记文件名、类型/大小/下载、索引状态与当前关联清晰；技术 ID 收进详情但可复制或原样查看，保留原错误/权限/限制。所有原操作仍可完成。记忆与学习/工具与 Skills/服务调试通过独立导航切换右栏内容，不与会话文件混为一体。所有面板可关闭或切换，切换时不重置聊天或中止后台 Run；上传/索引/审批等进行中操作的状态不因 UI 隐藏丢失（保留已挂载组件或有真实刷新恢复），禁止重复挂载同一组件造成重复请求/HTML ID 冲突。不同 Thread 用原 key 卸载旧数据。
- 宽度不足（约 <1024px）右栏改覆盖抽屉而非挤压消息；窄屏左栏可打开/关闭，单主栏可用，不强求移动端大重做。Esc 关闭抽屉、按钮有 aria-label/aria-expanded、键盘 focus 可见、关闭后焦点合理恢复，重要状态不能只靠颜色。独立滚动 min-height:0/min-width:0；长 URL、UUID、代码和回执不会撑破网格。浅色中性（暖白/浅灰、深灰字、少量绿色主按钮保留项目识别），状态色仅成功/等待/失败；不新增主题切换或动画系统。原生 CSS 变量即可。

## 2. 执行轨迹和回答阅读

- RunStatus.tsx：将用户消息、assistant content、紧凑状态条/取消/复制/反馈与审批分开。已有 ApprovalPanel 放在对应 Run 正文附近、醒目且不默认藏在折叠里；取消和错误提示保留。运行失败的 partial_answer 不当成功回答。历史默认折叠技术详情。RunTimeline.tsx：现有真实事件按小型时间线/折叠区域显示，Todo/Task/Tool/Evidence/Usage 等组件保留、按需读取；进度只用实际数据，不能虚构百分比或思考过程。活跃 Run 可默认展开简明进展，允许用户收起，不在每次 stream delta 时强行展开。最终回答只渲染一次，流式预览保留纯文本及 gap 条件。当前 citations 锚点/原文页码、回执类型、拒绝未执行、OUTCOME_UNKNOWN、204 等语义不变。原始参数/回执用滚动 pre/details，不自动执行内容。
- 本轮以布局、易读性、操作入口为主，不要求新 Markdown 解析依赖。保留原本安全纯文本/已有 K 引用渲染，改善段落行高、宽度、pre 样式和引用按钮外观；如果实际阅读时确认需要 Markdown，单独评审成熟安全渲染器（禁止 raw HTML/远程图片自动加载，K 引用仍需证据 API），本合同不自行加包、不写临时 regex HTML 解析器。反馈保留原动作，必要时收纳「反馈与学习」details，不隐藏待审批准。

## 3. 逐文件执行顺序

1. App.tsx、styles.css（可新增 workspace.css）实现布局 shell、导航、右栏模式、响应式及样式作用域。服务调试原状态/函数可提取 DebugPanel.tsx（保持原调用逻辑），删除页面过时阶段 footer 仅展示真实项目名，不改变 API。ThreadList.tsx 改为紧凑侧栏，保留请求竞态与新建动作。
2. ChatPanel.tsx 调整 JSX 容器/输入与滚动；不重写 listRuns、startRun、poll、subscribeRunEvents、cancel、refreshActive 的逻辑；只必要键盘/UI 事件。RunStatus.tsx、RunTimeline.tsx、ApprovalPanel.tsx 样式/语义分组，保持原 props、调用、反馈及状态条件。
3. FilesPanel.tsx、DocumentPanel.tsx、KnowledgeBasePanel.tsx、MemoryPanel.tsx、ExperiencePanel.tsx、CapabilityPanel.tsx：小范围布局/样式、操作入口收纳，不改上传、索引、关联、审批、版本、删除语义；确认按钮组/checkbox 可用，错误可见，长文档原文可滚动。若有纯 CSS 足够，避免大规模组件拆分。
4. README 更新 UI 使用说明（真实截图可选且仅合成数据，不需要改总体架构），docs/progress/P12-UI.md 记录实际变更/测试/截图路径（忽略私有数据）与未验证；不覆盖 P12 历史记录。不改 package.json/package-lock、后端文件、API schema、Dockerfile、业务评测。若确有不能避免的改变，STOP 说明并请求用户审核。

## 4. 验收与提交

- npm ci（锁定现有依赖）、npm run build、git diff --check；后端未改，无需重跑507项（如意外涉及接口则先报告）。
- 实际浏览器（可用时）至少 1440×900、1280×800、390×844，使用隔离配置/合成数据：新建/切换 Thread、发送普通消息、多轮、上翻与流式滚动、回到底部、Enter/Shift+Enter/IME、打开关闭右栏，聊天不重挂载；上传→索引/知识库关联→引用/下载，记忆/Skill/LESSON 审核入口、工具目录和调试入口可达。实际运行待审批→开关工作区→批准/拒绝/取消，后台真实状态不被重置；刷新/重启/GAP 保持原恢复协议。不能用截图或 Fake 数据证明真实模型行为；隔离后端/真实模型是否使用据实记录。浏览器环境缺失明确 NOT_RUN。不要执行用户已有任务或使用私有数据测试。
- 无空壳导航、横向溢出、输入区遮挡、无障碍标签缺失、重复 SSE/GET、丢失正在进行的任务/反馈、跨 Thread 污染、原文引用跳转失效。若出现以上问题优先最小修复，不大改后端。
- 单个 UI 提交 refactor(ui): organize workspace around chat and artifacts（必要时两次：layout + regression docs），独立分支保持 PENDING_REVIEW；手动验收仍由用户执行，未确认不标 ACCEPTED，不自动合并或新增阶段。
