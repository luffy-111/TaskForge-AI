# TaskForge AI 前端设计文档

| 项目 | 内容 |
|---|---|
| 文档版本 | v1.3.0 |
| 文档状态 | Phase 02 Batch 04-C-3 基线（已验收）；04-D-1-W 确定性基础设施修复已交付，等待人工验收 |
| 编制日期 | 2026-11-29 |
| 适用范围 | `frontend/` 技术栈、视觉系统、页面结构、状态管理、API 契约、安全与测试 |
| 关联决策 | `docs/DECISIONS.md` ADR-014 |

---

## 一、目标与批次边界

### 1.1 本批次目标

1. 将前端从 Element Plus 骨架迁移为 **Vue 3 + TypeScript strict + Tailwind CSS + shadcn-vue 约定**。
2. 交付可用的 **App / DefaultLayout / 任务工作台（Home）/ 任务管理（TaskList）**。
3. 实现浅色、深色、跟随系统三种主题；仅使用 `localStorage['taskforge.theme']` 持久化。
4. 接入真实后端 REST API；不编造指标、不在生产代码中填充演示数据。
5. 建立单元测试、组件测试、Playwright E2E 与真实后端隔离环境。
6. （Batch 04-C-1.1）修正工作台与任务列表的状态语义、KPI 统计口径、时间字段、
   健康状态分区与工具调用空状态；不改变页面结构、视觉体系与既有 API 契约。
7. （Batch 04-C-2）交付 TaskDetail、Run 切换、执行步骤/多计划版本、工具输入输出、
   Run 级 Token Usage、最终回答安全渲染与执行日志任务选择页；不实现 SSE 与审批决策。
8. （Batch 04-C-3）交付 Run 级 SSE 实时视图、断线续传与 SSE/REST 权威同步、审批中心、
   任务详情人工审批卡片（批准/拒绝）、结构化最终回答三层展示与精度感知时长格式；
   保持后端生产代码与数据库结构不变。

### 1.2 明确不在本批次范围

- SSE 之外的新传输层（WebSocket）、Redis Pub/Sub 事件源替代、分布式 Runtime。
- 新的业务工具、知识库/RAG、MCP、多 Agent。
- 后端业务逻辑、认证架构、数据库 Schema、Migration、Python 依赖。
- HttpOnly Cookie、Token 持久化。
- Batch 04-D 已获用户指令；04-D-0 文档治理已交付，等待验收，功能开发与真实 Qwen 验收需逐阶段批准。

---

## 二、技术栈（实际锁定）

| 类别 | 依赖 | 锁定版本 |
|---|---|---|
| 框架 | Vue | 3.5.46 |
| 语言 | TypeScript | 5.6.3（strict） |
| 构建 | Vite / `@vitejs/plugin-vue` | 5.4.21 / 5.2.x |
| 路由 | Vue Router | 4.6.5 |
| 状态 | Pinia | 2.3.1 |
| HTTP | Axios | 1.21.1 |
| 样式 | Tailwind CSS + PostCSS + Autoprefixer | 3.4.19 |
| 组件约定 | shadcn-vue + reka-ui + CVA + clsx + tailwind-merge | reka-ui 2.12.0 |
| 图标 | lucide-vue-next | 0.577.0 |
| 通知 | vue-sonner | 2.0.9 |
| 单元测试 | Vitest + @vue/test-utils + jsdom | 2.1.9 / 2.6.0 / 25.0.1 |
| E2E | Playwright | 1.65.1 |
| 质量 | ESLint 8 + Prettier 3 + vue-tsc | 8.57.1 / 3.10.1 / 2.1.10 |

**已移除**：Element Plus、`element-plus/dist/index.css`、`ElMessage`、`el-*` 组件与相关全局注册。

---

## 三、目录结构

```text
frontend/
├── index.html                 # zh-CN + 首屏前主题脚本（防闪烁）
├── src/
│   ├── main.ts                # Pinia / Router / HTTP / Theme 初始化
│   ├── App.vue                # RouterView + Toaster
│   ├── api/                   # 与后端路由一一对应
│   │   ├── client.ts          # Axios、单飞刷新、受限重试、错误映射
│   │   ├── auth.ts tasks.ts conversations.ts runs.ts approvals.ts health.ts
│   ├── components/
│   │   ├── ui/                # Button/Card/Badge/Input/Dialog/Tooltip...
│   │   └── app/               # AppLogo/ThemeToggle/SidebarNav/TaskCreateDialog...
│   ├── layouts/DefaultLayout.vue
│   ├── lib/
│   │   ├── sse/               # parser.ts（SSE 帧解析）、transport.ts（Fetch 流）
│   │   └── ...                # labels/format/errors/theme/stage/poller/finalAnswer
│   ├── router/index.ts
│   ├── stores/                # auth/theme/health/dashboard/taskList/taskDetail/
│   │                          # runStream/approvals
│   ├── types/api.ts           # 后端公开 DTO
│   └── views/                 # Login/Home/TaskList/TaskDetail/Approvals/
│                              # ExecutionLog/Placeholder
├── mock/devApiPlugin.ts       # 仅 Vite dev --mode mock，不进入客户端 bundle
├── tests/
│   ├── unit/ components/      # Vitest
│   └── e2e/                   # Playwright + 隔离后端脚本
├── tailwind.config.ts postcss.config.cjs components.json
├── vite.config.ts vitest.config.ts playwright.config.ts
```

---

## 四、视觉系统

### 4.1 设计方向

- 深色优先的“任务控制台”气质：中性 slate 基底 + indigo/sky 主色。
- 侧边栏固定 256px；移动端为抽屉。
- 卡片化分区、低对比边框、克制的阴影；数据使用 `tabular-nums`。
- 中文界面，英文仅用于品牌、技术名词与 eyebrow 标签。
- 不展示后端未提供的“趋势”“成功率”等伪造指标。

### 4.2 主题令牌

`src/assets/main.css` 定义 HSL CSS 变量，Tailwind 映射为语义色：

| 令牌 | 用途 |
|---|---|
| `background` / `foreground` | 页面基底与正文 |
| `card` / `card-foreground` | 卡片 |
| `primary` / `primary-foreground` | 主操作、焦点态 |
| `muted` / `muted-foreground` | 次级文字、骨架、空态 |
| `border` / `input` / `ring` | 边框、输入、焦点环 |
| `success` / `warning` / `destructive` / `info` | 状态语义 |
| `sidebar*` | 侧边栏专用 |

`darkMode: 'class'`；深色变量定义在 `.dark`。

### 4.3 主题行为

1. `index.html` 内联脚本在 CSS 与应用挂载前读取 `taskforge.theme`，校验
   `light|dark|system`，设置 `.dark`、`colorScheme` 与 `meta[theme-color]`，避免首屏闪烁。
2. `useThemeStore` 暴露 `mode`、`resolved`、`setMode`、`init`。
3. `matchMedia('(prefers-color-scheme: dark)')` 监听器**只注册一次**；`system` 模式下系统变化即时生效。
4. `ThemeToggle` 为 `role=radiogroup`，三个 `role=radio`：Sun / Moon / Monitor；
   支持方向键、Home、End 与 roving tabindex。
5. 持久化键仅为 `taskforge.theme`；不写任何认证数据。

---

## 五、认证与会话

### 5.1 Token 存储

- access token / refresh token **仅保存在 Pinia 内存**。
- 页面刷新后需要重新登录；这是当前批次的明确行为。
- 不使用 localStorage/sessionStorage 保存 Token；不实现 HttpOnly Cookie。

### 5.2 登录与刷新

- 登录：`POST /api/v1/auth/login` → access 15 分钟 / refresh 7 天。
- 刷新：`POST /api/v1/auth/refresh`；Axios 层单飞（single-flight），并发 401 只发一次刷新。
- 代际保护：退出登录或重新登录会使旧刷新结果失效，晚到响应被丢弃。
- 退出：本地状态先清除，再以捕获的 access token 调用 `POST /auth/logout`。
- 错误码映射：40106 凭证错误、40105 锁定、40103/40104 刷新失效、429 限流。

### 5.3 重试规则

认证恢复后仅自动重试：

- `GET` / `HEAD` / `OPTIONS`；
- 或带 `Idempotency-Key` 的 `POST`。

其他 `POST`（如审批决定）不自动重放，向用户提示“请重新提交本次操作”。每个请求最多
自动恢复一次。登录、注册、刷新端点永不触发刷新递归。

### 5.4 路由保护

- 内存无 Token 时访问受保护路由 → `/login?redirect=<内部路径>`。
- `safeRedirect` 拒绝协议相对 URL 与 `/login` 自身，避免 open redirect。
- 页面标题由路由 meta 更新。

### 5.5 SSE 认证与连接安全（04-C-3）

- 使用 `fetch` + `ReadableStream`，不使用 `EventSource`；因此可携带
  `Authorization: Bearer <access_token>`。
- Token 只出现在请求 Header；**绝不**写入 URL、查询参数、localStorage/sessionStorage、
  console 或错误提示。`Last-Event-ID` 只在游标大于 0 时发送。
- `credentials: 'omit'`、`redirect: 'error'`；仅接受 `text/event-stream` 响应。
- 401 由 SSE Store 触发一次单飞刷新；刷新失败进入 `auth_expired` 并提示重新登录；
  403/404 立即停止，不循环重连。
- 退出登录、Token 清空、路由卸载、Run 切换或任务终态都会中止连接，并以代际计数丢弃
  迟到帧，避免旧 Run 数据写入新页面。

---

## 六、页面设计

### 6.1 DefaultLayout

- 桌面：固定左侧栏 + 顶部状态栏 + 内容区。
- 移动：顶部菜单按钮打开 reka-ui Dialog 抽屉（焦点陷阱、Esc 关闭）。
- 顶部：页面标题、健康状态、主题控件、用户头像。
- 侧边栏：总览、任务管理、Agent 引擎、人工审批、知识库、执行日志；人工审批已可用，
  未交付项标注“即将开放”，路由到诚实的占位页。
- 底部：用户信息与退出登录。

### 6.2 HomeView（任务工作台）

| 区域 | 数据来源 | 说明 |
|---|---|---|
| KPI：全部任务 | `GET /tasks` total | 历史全部任务 |
| KPI：未完成任务 | `pending + running + waiting_approval` 三个 total 之和 | 三个状态互斥；任一请求失败显示 “—”，不填 0 |
| KPI：待审批 | `GET /approvals?status=pending` total | 审批请求计数，独立展示，不与任务数相加 |
| KPI：已完成 | `GET /tasks?status=completed` total | 仅真实 `completed` 终态 |
| 最近任务 | `GET /tasks?page=1&page_size=6` | 后端创建时间倒序 |
| 执行流程 | Task + Run + Steps + ToolCalls | UI 派生，不是后端 `current_stage` |
| 工具调用 | `GET /runs/{id}/tool-calls` | 展示脱敏输入、状态、风险 |
| 系统状态 | `GET /health/ready` | PostgreSQL / Redis / Checkpoint；Runtime 不在该响应中 |

- 各指标来自独立请求，允许部分失败；失败显示 “—”，不伪造 0。
- “未完成任务”不等于“正在执行”：待执行属于未完成，但不是运行中，界面文案不得把
  pending 描述为执行中。
- 每 15 秒轮询；`document.hidden` 时暂停，恢复可见立即刷新。
- 请求序号防止乱序响应覆盖新数据。

#### 6.2.1 执行流程状态语义（04-C-1.1）

执行流程是前端派生视图，证据优先级：真实 running ToolCall / `step_type=tool` 的 running
Step → 工具执行活跃；真实 running 的非 tool Step → 规划活跃；没有运行中证据时不猜测
当前节点。`pending` 永远显示“等待调度”，不会高亮任何节点。

| 真实 Task / Run 状态 | 页面展示 |
|---|---|
| `pending` | 等待调度；接收任务已完成，其余阶段待执行，无 active 节点 |
| `running` | 有真实执行证据时高亮对应阶段；无证据时显示“Agent 正在执行”，不虚构节点 |
| `waiting_approval` | 工具阶段“等待审批”，显示等待人工审批横幅，无 active 节点 |
| `completed` | 四阶段完成；本次未使用工具时工具阶段标记“未使用” |
| `failed` | 定位失败的规划/工具步骤；无更早失败证据时结果阶段标记失败 |
| `cancelled` | 结果阶段“已取消”；有工具记录时工具阶段标记已取消 |
| 数据不足 | 四阶段“状态未知”，横幅提示执行状态未知 |

Task 状态优先；仅当 Task 仍为 `pending` 而 Run 已推进时采用 Run 状态。轮询刷新不会
重置已加载的真实运行、步骤与工具调用，也不会因重新加载而伪造阶段。

#### 6.2.2 系统状态分区（04-C-1.1）

| 分区 | 数据 | 说明 |
|---|---|---|
| 基础服务 | `/health/ready` 的 status 与 checks | ready / degraded / unreachable；逐项展示 PostgreSQL、Redis、Checkpoint |
| Agent Runtime | 后端未提供 | 明确显示“未提供”，不由前端配置推断启用/不可用 |

Checkpoint `disabled` 只说明可选组件关闭，不表达为整个系统故障。

### 6.3 TaskList（任务管理）

- 状态筛选：全部 / 待执行 / 执行中 / 等待审批 / 已完成 / 执行失败 / 已取消。
- 分页：10 / 20 / 50；服务端分页，不使用客户端假分页。
- 桌面表格 + 移动卡片，自动适配。
- 新建任务：目标 1–16000 字符；每次提交携带 UUID 形式的 `Idempotency-Key`；
  网络失败重试复用同一 key，用户修改内容后重新生成。
- 取消任务：仅对 `pending/running/waiting_approval` 显示；确认对话框；终态冲突显示
  中文错误。
- 详情按钮暂不提供，明确显示“详情待开放”。
- 每 10 秒轮询，可见性感知。
- 时间列：`completed_at` 是后端对所有终态（completed / failed / cancelled）写入的结束时间，
  因此列名为“结束时间”；pending / running 显示 `—`；不使用 `created_at` 冒充，不在前端
  推算结束时间，也不改变 API 字段语义。

### 6.4 LoginView

- 登录 / 注册双模式；注册仅创建账户，不自动登录（后端注册不返回 Token）。
- 前端校验邮箱、密码长度、字母 + 数字规则、昵称长度。
- 主题控件在登录页可用。
- 品牌侧栏说明计划驱动、审批与可靠事件回放；不使用虚假数据。

### 6.5 PlaceholderView

Agent 引擎、知识库统一占位，显示“尚未交付”“无演示数据”，不发起接口调用。

### 6.6 TaskDetailView（04-C-2）

路由：`/tasks/:taskId`（默认最新 Run）与 `/tasks/:taskId/runs/:runId`（深链历史 Run）。

- 桌面左右分栏（约 35% / 65%），窄屏上下排列。
- 左侧：任务信息（完整 objective、ID、状态、创建/开始/结束时间）、等待审批说明、
  上下文文件占位、Run 历史。
- 右侧：运行概览、Token Usage、最终回答、执行步骤、工具调用。
- Run 历史按 `run_number` 确定性排序；默认选最大 `run_number`，不使用列表第一项；
  用户选择历史 Run 后，轮询刷新不得自动切回最新。
- URL 指定的 Run 必须校验 `RunDetail.task_id === Task.id`；跨任务组合拒绝展示。
- 取消任务复用确认对话框；成功后刷新 Task/Run，409 显示中文状态冲突；终态隐藏取消。
- 任务终态停止自动轮询；非终态在 SSE 未存活时每 5 秒 REST 同步，SSE 存活时降为
  30 秒校准；页面隐藏暂停。
- 切换 Task/Run 或卸载时通过 `AbortController` 取消旧请求，并以代际计数拒绝迟到响应。

等待审批时展示 `TaskApprovalCard`：优先使用 SSE `approval_requested` 的 `approval_id`，
校验 `task_id` 后读取审批详情；没有 SSE id 时只做有界分页扫描，并按 `task_id` 关联。
找不到可靠记录时明确说明“不猜测归属”，不展示虚假审批。批准/拒绝必须二次确认，
成功后刷新权威 REST；批准成功只表示授权记录已写入，不表示工具已执行。

#### 6.6.1 实时状态与最终回答（04-C-3）

- 顶部实时状态条：`connecting / live / reconnecting / paused / unavailable /
  projection_error / auth_expired / ended`；断开或不可用**不等于任务失败**。
- `pending` 显示“等待调度”，`waiting_approval` 显示“等待人工审批”，不宣称正在执行。
- 任务/Run 进入终态后立即停止 SSE 并做最终 REST 同步；历史终态 Run 只走 REST。
- 最终回答仍以 REST `final_answer` 为准；SSE 只用于触发刷新，不用事件预览拼接回答。
- 结构化回答（识别 `verification` schema 时）分三层：任务结果、验证摘要（含可展开检查
  与验收条件）、可折叠原始 JSON + 复制；不硬编码工具结果，不认识或非法时回退安全
  Markdown，不生成替代散文。

### 6.7 ExecutionLogView（04-C-2）

后端没有全局 Run/日志查询 API，因此 `/logs` 只做任务选择：分页加载任务并进入
TaskDetail 查看对应 Run 记录；没有任务时显示明确空态。不生成全局事件流。

#### 6.7.1 执行步骤与计划版本

- 数据来自 `GET /runs/{id}/steps`，按真实 `plan_version` 分组，组内按 `step_index`。
- 默认展开最新计划版本，历史版本折叠保留；折叠只影响展示，不删除记录。
- 展示 step 名称、状态、类型、logical_id、尝试次数、真实时间与公开错误信息。
- 不展示隐藏思维链、计划全文、Verifier 内部推理或模型置信度。

#### 6.7.2 工具调用与结果

- 工具调用按 `GET /runs/{id}/tool-calls`；结果按 `GET /runs/{id}/tool-results`。
- 只按 `tool_call_id` 关联；同一调用保留全部 `attempt_number`；同名工具多次调用分开。
- 结果存在但调用未加载时进入“未关联的工具结果”，不按工具名称猜测。
- 输入/输出仅展示后端白名单投影；空对象不解释为失败；结果加载失败不显示为“无结果”。
- JSON 使用纯文本、可折叠、可复制、可滚动视图，不执行内容；深色/浅色同令牌。
- 分页加载时明确显示“已加载 X / Y”，不宣称第一页就是全部历史。

#### 6.7.3 Token Usage 与最终回答

- Token 来自 `GET /runs/{id}` 的 `token_usage`：输入/输出/总 Token。
- `null` 显示“未知”，真实 0 显示 0；不展示不可靠的 `Task.total_tokens`；
  不估算费用；明确这是选中 Run 的用量，不是任务全生命周期汇总。
- 最终回答来自 `GET /tasks/{id}` 的 `final_answer`，仅 completed 且非空时展示。
- Markdown 使用 `markdown-it`：`html: false`、`linkify: false`；链接仅允许
  http/https/mailto/站内路径/锚点；图片只渲染 alt，不加载外部资源；JSON 回答美化。
- `v-html` 只接收 `lib/markdown.ts` 的处理结果；原始 HTML 被转义，脚本不可执行。
- 失败、取消、未完成或 completed 但无回答时显示诚实提示，不生成替代回答。

### 6.8 Run 级 SSE 实时视图（04-C-3）

端点：`GET /api/v1/runs/{run_id}/stream`，只对**当前选中且非终态**的 Run 建立连接；
历史终态 Run 只用 REST，不重放旧连接。

#### 6.8.1 解析与传输

- `lib/sse/parser.ts` 实现标准 SSE 帧：`id` / `event` / `data` / `retry` / 注释；
  支持多行 `data`、LF/CRLF、BOM、跨 chunk 分割与 UTF-8 多字节边界。
- 单事件上限 64 KiB、缓冲区上限 128 KiB；超限或 EOF 时残留的半帧丢弃，不产生半截事件。
- `lib/sse/transport.ts` 使用 fetch + ReadableStream + `TextDecoder(stream: true)`；
  仅接受 `text/event-stream`；错误响应体读取有上限。
- 连接只允许一个活动实例；切换 Run、卸载、退出、终态都会 `AbortController.abort()`，
  并以代际计数丢弃迟到帧。

#### 6.8.2 状态语义

| 状态 | 含义 |
|---|---|
| `connecting` | 正在建立首个连接 |
| `live` | 已收到服务端流，等待公开事件 |
| `reconnecting` | 断线后的有界重连中，显示次数与预计延迟 |
| `paused` | 页面隐藏，主动暂停；返回可见后从游标继续 |
| `unavailable` | 重连耗尽或不可恢复；切换有界 REST 同步 |
| `projection_error` | 服务端无法公开某条已持久化事件；记录可能不完整 |
| `auth_expired` | 401 刷新失败；需重新登录 |
| `ended` | 终态事件已到达或任务/Run 已终态；不再连接 |

以上状态只表达连接与事件投影，**不表达任务成功或失败**；任务结果始终看 REST 状态。

页面在状态条下方展示“公开实时事件”面板：只列出来自公开投影的真实事件，按 id 去重，
默认跟随最新事件，可暂停/恢复跟随；内存只保留最近 100 条。面板不生成业务实体，
其下方明确声明执行步骤、工具结果、Token 与最终回答仍以 REST 为准。

#### 6.8.3 续传、去重与重试

- 重连携带 `Last-Event-ID`；游标只在事件成功解析并处理**之后**推进。
- `id <= 当前游标` 视为重放，直接忽略，不重复生成步骤/工具/审批记录。
- 每个 Run 的游标 Map 上限 20 项，最近事件内存上限 100 条，不使用无界 ID 集合；
  事件面板只属于当前 Run，切换 Run 清空，游标重置也清空，避免重放重复展示。
- 退避为 1–15 秒指数退避，最多 6 次；服务端 `retry:` 只调整基准值。
- 失败预算只在收到**新的业务事件**或连接稳定存活 ≥10 秒后重置；心跳、短暂连上
  立即 EOF 不算进展，否则连接抖动会形成无界重连。
- `token_expired` 最多触发 2 次刷新，超过后进入 `auth_expired`，不形成刷新风暴。
- 401 单飞刷新一次；403/404 停止；429/503 有界重试；400 游标重置一次后仍失败则停止。
- 注释 `token_expired` 触发刷新后重连；`connection_expired` 立即重连；
  `server_shutdown` 使用更长退避；`error` 事件 `event_projection_failed` 进入
  `projection_error` 并停止。
- 不合法 JSON、非法事件名或非法事件序号：不推进游标、不伪造业务事件，切换 REST。

#### 6.8.4 SSE 与 REST 同步

- REST 是唯一权威来源：SSE 只触发 `syncLive()`，不直接写入步骤、工具结果、Token 或
  最终回答；不用 SSE 事件计算 Token，也不用预览拼装 `final_answer`。
- 事件合并为 400 ms 防抖刷新；终态事件立即同步，并最多重试 4 次等待终态落地。
- 只有权威 REST 已确认终态时才显示“已结束”；若最终同步暂时失败，进入
  `unavailable` 并保留有界 5 秒 REST 刷新，后续确认终态后停止，不宣称已结束。
- 手动“重试”会先中止旧连接并提升代际，旧连接的迟到帧不会写入新状态；终态已到但
  同步失败时，“重试”只重新执行 REST 同步，不重建 SSE。
- 合并按实体 ID 更新，不清空已加载分页；切换任务/Run 后的迟到响应由代际计数丢弃。
- 轮询策略：无活动 SSE 时 5 秒 fallback；SSE `live` 时 30 秒校准；终态停止；
  手动刷新保留；用户选择的历史 Run 不被实时刷新切回最新。
- 任务切换/手动刷新会提升代际并释放单一飞行锁；被取代的旧同步不得让后续 SSE
  同步永久排队。

### 6.9 ApprovalsView（04-C-3）

- 路由 `/approvals`；标签页：待审批 / 已批准 / 已拒绝 / 已过期；服务端分页。
- 列表行展示真实 `task_id`、标题、工具、风险级别、状态与时间；**不展示 `run_id`**，
  因为公开 DTO 没有该字段，不猜测 Run 归属。
- 详情对话框展示公开请求数据、风险、过期时间与决策原因；批准/拒绝均需二次确认。
- 提交中禁用重复提交；409 表示已决策/已过期，重新拉取详情并提示；404 提示记录不存在。
- 网络中断导致提交结果未知时，必须重新读取真实状态：已生效则按成功确认，否则显示失败。
- 退出登录/Token 清空会清空审批列表、详情与任务审批缓存，避免跨账号短暂显示旧记录。
- 任务切换或快速连续打开时，旧请求由代际计数丢弃；加载开始即清空上一条任务审批。
- 批准成功只代表授权写入成功，界面明确“不代表工具已执行，Agent 恢复后的结果以真实
  执行记录为准”；拒绝后的 Task/Run/工具结果状态以真实 Runtime 为准。
- 任务详情等待审批卡片与审批中心共享同一 Store 与安全关联规则。

---

## 七、API 契约与已知偏差

### 7.1 已接入端点

| 模块 | 端点 |
|---|---|
| Auth | register / login / refresh / logout |
| Tasks | create / list / get / cancel |
| Runs | list by task / get / steps / tool-calls / tool-results / **stream（SSE）** |
| Approvals | list / get / approve / reject（页面已接入） |
| Conversations | list / create / get / messages（API 模块就绪） |
| Health | `/health/ready`（根路径，不带 `/api/v1`） |

### 7.2 后端契约事实（前端遵守）

- `Task.total_tokens` / `total_cost` 创建后不再更新；工作台不展示任务 Token 汇总，
  仅在 Run 的 `token_usage.total_tokens` 非空时展示运行级用量。
- 后端无 `current_stage`；执行流程完全由 Task/Run/Step/ToolCall 数据派生。
- 审批列表无 `task_id` 过滤参数；前端只按 SSE `approval_id`（校验 `task_id`）或限定页
  扫描关联，找不到时不猜测归属。
- 审批 DTO 只有 `task_id`，没有 `run_id`；界面不得声称审批属于某个 Run。
- 审批状态为 `pending / approved / rejected / expired`；相同决定幂等 200，
  冲突/过期 409；过期由服务端持久化为 `expired` 后返回 409。
- SSE 事件 ID 是 Run 级 `sequence_number`，**不连续**属正常；客户端不得要求连续，
  只按 `id` 单调递增去重。`PUBLIC_EVENT_TYPES` 白名单之外的事件不会出现。
- SSE 注释帧用于 `heartbeat`、`token_expired`、`connection_expired`、`server_shutdown`；
  `error` 事件的 `event_projection_failed` 表示公开投影失败，客户端应停止并切换 REST。
- 服务端连接有最长时限与心跳；客户端收到 EOF 后必须按 `Last-Event-ID` 重连，
  不能把 EOF 当作任务结束。
- Run 列表按 `run_number ASC, id ASC`；最新 Run 是最大 `run_number`，不能假设第一项最新。
- Step 列表按 `plan_version ASC, step_index ASC, id ASC`；支持 `plan_version` 过滤。
- ToolCall 按 `created_at ASC, id ASC`；ToolResult 按 `tool_call_id`、`attempt_number` 排序，
  只能通过 `tool_call_id` 关联调用。
- 工具输入/输出仅公开 calculator / get_current_time 的指定字段；未知工具为空。
- `token_usage` 的 `prompt/completion/total` 均可能为 `null`；合法零保持 0。
- `Task.completed_at` 在 completed / failed / cancelled 三种终态均由后端写入数据库时间；
  前端统一展示为“结束时间”，不区分“成功完成时间”。
- `/health/ready` 只返回 postgres / redis / checkpoint；不返回 Agent Runtime 状态，
  前端不得由配置推断，统一显示“未提供”。
- 重复取消任务返回 409；前端映射为中文状态冲突。
- 审批相同决定幂等返回 200，冲突/过期返回 409；审批页与任务详情审批卡片已按此实现。
- 文档中的 `GET /runs/{id}/events` 尚未实现；SSE 只有 `GET /runs/{id}/stream`。
- `before + page > 1` 的服务端 422 规则尚未强制；前端 `listMessages` 自行禁止该组合。
- 附件上传、知识库、Agent 管理 API 当前不存在。

### 7.3 错误展示

`lib/errors.ts` 按业务码与 HTTP 状态映射中文提示；网络错误统一为“无法连接服务”。
不直接展示后端原始 message（避免内部诊断或敏感信息泄露）。列表页使用内联错误态，
变更操作使用 toast。

---

## 八、状态与数据流

```text
View ──> Pinia Store ──> api/*.ts ──> Axios client ──> Backend
  ▲            │
  └── 计算属性 / 派生函数（labels、format、stage）
```

- `auth`：内存 Token、单飞刷新、代际保护。
- `theme`：主题模式与系统监听。
- `health`：30 秒轮询。
- `dashboard`：KPI + 最近任务 + 焦点 Run 详情，15 秒轮询。
- `taskList`：筛选、分页、取消、10 秒轮询。
- `taskDetail`：Task/Run/Step/ToolCall/ToolResult 的选中 Run 视图、分页加载、
  `syncLive()` 权威合并与 fallback/calibration 轮询模式；代际计数防止切换后的慢响应覆盖。
- `runStream`：SSE 连接生命周期、状态、游标（有界）、重连退避、终态同步与授权刷新；
  只触发 REST 同步，不持有业务实体。
- `approvals`：审批列表/详情/任务关联、决策提交、重复提交保护与 409 重新拉取。
- 轮询器统一为 `createVisibilityPoller`：不叠加定时器、页面隐藏暂停。

---

## 九、Mock 隔离策略

- 入口：`npm run dev:mock`。
- 实现：`mock/devApiPlugin.ts` 作为 **Vite dev server 中间件**，只在 `mode === 'mock'` 挂载。
- 不导入任何客户端模块，不进入生产 bundle。
- 顶栏显示“开发预览 · Mock 数据”。
- 生产构建（`npm run build`）不包含 mock 代码或演示数据。
- E2E 使用真实隔离后端，不使用 mock。

---

## 十、响应式与可访问性

- 断点：<768px 移动卡片/抽屉；≥1024px 固定侧栏；1440px 内容上限。
- 所有交互控件有可见 focus ring。
- 对话框使用 reka-ui 焦点陷阱与 `DialogTitle`。
- 状态 Badge 通过 `aria-label="状态：…"` 暴露中文语义。
- 主题控件支持键盘。
- 图标按钮均有 `aria-label`；装饰图标 `aria-hidden`。
- 颜色对比使用语义令牌；深色与浅色分别校准。
- 移动端状态 Badge 不换行，避免中文逐字竖排。

---

## 十一、测试策略

### 11.1 单元 / 组件（Vitest）

覆盖（04-C-3 共 **32 个文件 / 220 个用例**；04-C-2 为 24 / 148；04-C-1.1 为 14 / 85）：

- 主题读写、系统监听单例、文档 class、无认证存储；
- HTTP Bearer 注入、单飞刷新、安全重试、登录端点排除、错误静默；
- Auth Store 内存 Token、并发刷新、退出代际保护；
- TaskList Store 筛选/分页/乱序响应/取消；
- Dashboard 汇总、部分失败、Token 不伪造、工具调用失败不伪装为空；
- 中文标签、错误映射、时间/时长格式、派生阶段；
- 阶段状态矩阵：pending 不等于 running、running 无证据不虚构节点、
  真实 running 工具/规划证据、waiting_approval、completed、failed、cancelled、unknown；
- KPI 三个状态 total 求和、任一失败显示未知而非 0、无重复计数；
- 任务结束时间：取消任务使用真实 `completed_at`，缺失显示 `—`，不用 `created_at`；
- 健康状态：基础服务与 Runtime 分区、degraded 不推断 Runtime 故障、Checkpoint
  disabled 不等于系统故障；
- 工具调用：未创建任务、待调度、执行中无调用、终态无记录、加载、失败六种状态的区分；
- 轮询器暂停/恢复与去重；
- ThemeToggle、StatusBadge、Pagination、TaskList、HomeView、SidebarNav、
  AgentPipeline、HealthCard、ToolActivity。
- 04-C-2 新增：TaskDetail Store（最新/历史 Run、归属校验、乱序、分页、409）、
  TaskDetailView、ExecutionTimeline（多计划版本）、ToolCallsPanel、TokenUsageCard、
  FinalAnswerCard、LoginView 以及安全 Markdown 渲染。
- 04-C-3 新增：SSE 解析器（多行 data、CRLF、BOM、跨 chunk、上限、半帧丢弃）、
  Fetch 传输（Header/游标/内容类型/中止）、RunStream Store（状态机、重连退避、
  401 单飞、403/404 停止、400 游标重置、终态、可见性、去重、有界内存）、
  SSE/REST 同步、审批 Store（列表/详情/关联/409/重复提交）、结构化最终回答解析与组件、
  公开实时事件面板（真实事件、顺序、跟随开关）、精度感知时长格式、
  TaskDetailView 实时与审批卡片测试。归档前审查补充：手动重试中止旧连接与迟到帧、
  心跳不重置重连预算、终态同步失败的有界恢复、token_expired 刷新上限、
  审批缓存退出清理与跨任务竞态、未知提交结果按权威状态确认、反斜杠链接拒绝、
  Abort 后 reader 取消。

### 11.2 E2E（Playwright）

- 真实 Uvicorn + 隔离 pgserver PostgreSQL + 进程内最小 Redis PING 服务；
- 主套件 Runtime / Qwen / Checkpoint / 限流关闭；不调用任何真实模型；
- 专用端口避免接触本地真实服务：主套件后端 **8100**、前端 **5273**；
  真实 Runtime 套件后端 **8101**、前端 **5274**（默认值，均可用环境变量覆盖）；
- 04-C-3 共 **30 个 E2E 用例**（主套件 26 + 真实 Runtime 4），覆盖：
  04-C-1 的登录、主题、任务列表/KPI、健康、错误态与截图基线；
  04-C-2 的 TaskDetail、历史 Run、多计划版本、工具重试、Token、最终回答、取消、
  跨用户 404、执行日志与响应式；
- 04-C-3 真实 Runtime/FakeProvider 套件：真实 FastAPI + PostgreSQL + Checkpoint +
  LangGraph interrupt/resume + ApprovalService + RecoveryService，仅外部模型由确定性
  Provider 替代；覆盖 SSE live、服务端 `connection_expired` 后 Last-Event-ID 重连、
  事件去重、审批中心与任务详情批准、恢复至 completed、结构化最终回答、真实拒绝链
  （failed + `approval_rejected`）、慢速执行中的 live 状态与终态结束、Token 不出现在
  URL、Authorization Header 安全；
- 测试专用 `test_approval_tool` 只存在于 `tests/e2e/runtime_app.py` 的独立装配，
  不进入生产 Tool Registry；无外部副作用；
- 夹具通过 `tests/e2e/seed_task_states.py` 写入隔离数据库的真实表结构；
  主套件 Runtime 关闭，因此不伪造 Agent 执行；
- 每个测试使用独立注册用户；不共享业务数据库，不使用真实千问或真实 API Key。

### 11.3 门禁命令

```bash
npm ci
npm run type-check
npm run lint
npm run format:check
npm run test
npm run build
npm run test:e2e
```

---

## 十二、截图证据

真实后端运行截图位于 `docs/screenshots/04-c-1/`：

| 文件 | 内容 |
|---|---|
| `home-light.png` | 工作台浅色 |
| `home-dark.png` | 工作台深色 |
| `tasks-light.png` | 任务管理浅色 |
| `tasks-dark.png` | 任务管理深色 |
| `theme-control-light.png` | 主题控件浅色 |
| `theme-control-dark.png` | 主题控件深色 |
| `mobile-home.png` | 390px 工作台 |
| `mobile-tasks.png` | 390px 任务管理 |
| `mobile-drawer.png` | 移动端导航抽屉 |

截图中的任务、状态、健康检查与计数均来自 E2E 隔离后端；没有 Mock 数据。

截图由 04-C-1.1 门禁重新生成：工作台展示“未完成任务”口径、pending 的“等待调度”
（无 active 节点）、Agent Runtime“未提供”与工具调用空态；任务管理列名为“结束时间”，
取消任务的结束时间来自后端 `completed_at`。

04-C-2 截图位于 `docs/screenshots/04-c-2/`：

| 文件 | 内容 |
|---|---|
| `task-detail-light.png` / `task-detail-dark.png` | 任务详情浅色/深色 |
| `multi-version-plan-light.png` | 展开历史计划版本 |
| `tool-io-light.png` | 工具输入/输出（含重试失败与成功） |
| `final-answer-light.png` | 最终回答 |
| `waiting-approval-light.png` | 等待审批只读状态 |
| `task-detail-mobile.png` | 390px 任务详情 |
| `login-light.png` / `login-dark.png` | 登录页浅色/深色 |
| `runtime-execution-light.png` | 真实 Runtime + FakeProvider 执行结果 |

其中 `runtime-execution-light.png` 来自真实 FastAPI + PostgreSQL + Runtime +
Checkpoint + calculator 工具与确定性测试 Provider；其余详情/登录截图来自隔离
测试夹具，均在页面中明确区分，不使用 Mock 生产数据。

04-C-3 截图位于 `docs/screenshots/04-c-3/`：

| 文件 | 内容 |
|---|---|
| `realtime-running-light.png` | 慢速执行中的 live 状态与真实权威数据 |
| `realtime-reconnecting-light.png` | 服务端连接到期后的重连状态 |
| `waiting-approval-light.png` | 任务详情等待人工审批卡片 |
| `approval-confirm-light.png` | 批准二次确认（风险、工具、备注） |
| `approval-reject-confirm-light.png` | 拒绝二次确认（真实备注） |
| `approval-detail-light.png` | 审批中心详情对话框 |
| `approvals-list-light.png` | 审批中心待审批列表 |
| `approvals-rejected-light.png` | 已拒绝标签页 |
| `approval-resumed-light.png` | 批准后恢复执行并进入 completed |
| `approval-rejected-light.png` | 拒绝后任务失败、无最终回答 |
| `final-answer-structured-light.png` | 结构化最终回答三层展示（展开原始 JSON） |
| `task-detail-dark.png` | 任务详情深色 |
| `task-detail-mobile.png` | 390px 任务详情 |

这些截图来自隔离的真实 Runtime + FakeProvider E2E（8101/5274），不是设计稿；
审批工具为测试专用，无外部副作用。截图中不含 Token、密码或 API Key。

---

## 十三、后续批次

0. Batch 04-C-3 已由用户于 2026-11-30 确认人工验收通过并正式归档。
1. Batch 04-D：04-D-0 文档治理已完成；04-D-1-W 确定性基础设施修复已交付（CD-01 至 CD-08），
   归档前专项复核为 APPROVED（未 CLOSED），等待人工验收；04-D-2 FakeProvider 功能验收
   已交付并完成证据收口（未 CLOSED）；04-D-3 真实 Qwen 核心场景 Q1–Q3 与 Q6 已真实
   通过，Q4/Q5 未执行，待最终收口（未 CLOSED）；04-D-4 视觉未授权，04-D-5 上线准备。
2. 04-D-1-W 前端增量：终态同步 generation 绑定、Run 选择代际、终态 Run 事件清理、
   SSE 首字节/读空闲超时、登录/退出用户作用域缓存清理、迟到 runLoop 不得清空新连接、
   截图目录 realpath/junction 校验。Vitest 33 文件 / 244 用例，
   Playwright 31 用例（主套件 27 + 真实 Runtime 4）。
2. 视觉一致性精修、最终回答多场景兼容、SSE 长时稳定性、失败/恢复与取消/审批冲突、
   演示流程与上线准备。
3. 知识库：等待后端文档 API 落地。
4. 会话与消息页面：已有 API 模块可复用。
5. 认证持久化方案：需要单独安全决策，当前明确不做。