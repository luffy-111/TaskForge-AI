# TaskForge AI 前端设计文档

| 项目 | 内容 |
|---|---|
| 文档版本 | v1.1.0 |
| 文档状态 | Phase 02 Batch 04-C-1.1 基线（含 04-C-1.1 状态语义修复） |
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

### 1.2 明确不在本批次范围

- TaskDetail / Run 详情页。
- 完整 SSE 客户端与实时事件时间线。
- 审批交互页面、知识库、多 Agent、MCP。
- 后端业务逻辑、认证架构、数据库 Schema、Migration。
- HttpOnly Cookie、Token 持久化、SSE 之外的 WebSocket。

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
│   ├── lib/                   # labels/format/errors/theme/stage/poller/utils
│   ├── router/index.ts
│   ├── stores/                # auth/theme/health/dashboard/taskList
│   ├── types/api.ts           # 后端公开 DTO
│   └── views/                 # LoginView/HomeView/TaskList/PlaceholderView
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

---

## 六、页面设计

### 6.1 DefaultLayout

- 桌面：固定左侧栏 + 顶部状态栏 + 内容区。
- 移动：顶部菜单按钮打开 reka-ui Dialog 抽屉（焦点陷阱、Esc 关闭）。
- 顶部：页面标题、健康状态、主题控件、用户头像。
- 侧边栏：总览、任务管理、Agent 引擎、人工审批、知识库、执行日志；未交付项标注
  “即将开放”，路由到诚实的占位页。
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

Agent 引擎、人工审批、知识库、执行日志统一占位，显示“尚未交付”“无演示数据”，
不发起接口调用。

---

## 七、API 契约与已知偏差

### 7.1 已接入端点

| 模块 | 端点 |
|---|---|
| Auth | register / login / refresh / logout |
| Tasks | create / list / get / cancel |
| Runs | list by task / get / steps / tool-calls / tool-results |
| Approvals | list / get / approve / reject（API 模块就绪，页面后续批次） |
| Conversations | list / create / get / messages（API 模块就绪） |
| Health | `/health/ready`（根路径，不带 `/api/v1`） |

### 7.2 后端契约事实（前端遵守）

- `Task.total_tokens` / `total_cost` 创建后不再更新；工作台不展示任务 Token 汇总，
  仅在 Run 的 `token_usage.total_tokens` 非空时展示运行级用量。
- 后端无 `current_stage`；执行流程完全由 Task/Run/Step/ToolCall 数据派生。
- 审批列表无 `task_id` 过滤参数；本批次只展示计数，不做客户端伪造过滤。
- `Task.completed_at` 在 completed / failed / cancelled 三种终态均由后端写入数据库时间；
  前端统一展示为“结束时间”，不区分“成功完成时间”。
- `/health/ready` 只返回 postgres / redis / checkpoint；不返回 Agent Runtime 状态，
  前端不得由配置推断，统一显示“未提供”。
- 重复取消任务返回 409；前端映射为中文状态冲突。
- 审批相同决定幂等返回 200，冲突/过期返回 409；后续页面必须按此实现。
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

覆盖（04-C-1.1 共 14 个文件 / 85 个用例）：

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

### 11.2 E2E（Playwright）

- 真实 Uvicorn + 隔离 pgserver PostgreSQL + 进程内最小 Redis PING 服务；
- Runtime / Qwen / Checkpoint / 限流关闭；不调用任何真实模型；
- 04-C-1.1 共 15 个 E2E 用例，覆盖：登录校验、主题持久化与无 Token 落盘、
  未登录跳转、UI 创建/取消任务、导航占位、桌面/移动端截图；
  KPI 全部/未完成/待审批/已完成与隔离夹具状态；pending 不显示为执行中；
  running / waiting_approval / completed / failed / cancelled 各自真实流程；
  结束时间列语义；基础服务 degraded 与 Runtime “未提供”；
  任务 API 失败显示可重试错误而非空态；工具调用 API 失败不显示为零记录；
  浅色/深色/390px 移动端布局无横向溢出；
- 夹具通过 `tests/e2e/seed_task_states.py` 写入隔离数据库的真实表结构；
  Runtime 关闭，因此 E2E 不伪造 Agent 执行；
- 每个测试使用独立注册用户；不共享业务数据库。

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

---

## 十三、后续批次

0. Batch 04-C-1.1 已交付，等待用户界面与交互验收；未获明确指令前不得进入 04-C-2。
1. Batch 04-C-2：TaskDetail、Run 详情、SSE Fetch + ReadableStream 客户端、
   `Last-Event-ID` 续传、事件时间线。
2. 审批交互页：列表、风险详情、批准/拒绝、过期处理。
3. 知识库：等待后端文档 API 落地。
4. 会话与消息页面：已有 API 模块可复用。
5. 认证持久化方案：需要单独安全决策，当前明确不做。