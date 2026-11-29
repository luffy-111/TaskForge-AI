# Phase 02 · Batch 04-C-1 报告 — 前端基础栈、布局、工作台与任务列表

| 项目 | 内容 |
|---|---|
| 批次 | Phase 02 · Batch 04-C-1 |
| 日期 | 2026-11-29 |
| 范围 | 前端技术栈迁移、App/DefaultLayout、Home、TaskList、主题、基础组件、真实 API、测试与截图 |
| 最终状态 | **DELIVERED — 等待用户界面与交互验收**（本批次门禁全部通过） |
| 后续批次 | Batch 04-C-2 未开始；TaskDetail / SSE 客户端 / 审批页面未实现 |
| 独立未关闭项 | 历史 Qwen API Key 会话暴露事件继续未关闭，不得宣称已轮换或已关闭 |

---

## A. Git 基线与变更范围

只读检查，无任何 Git 写操作：

| 命令 | 结果 |
|---|---|
| `git branch --show-current` | `main` |
| `git rev-parse HEAD` | `2f9615cf2fd30b397e78f385eb04932b0b5a30bf` |
| 工作区 | 04-C-1 前端、测试、文档与截图变更；未提交 |
| `git status --short -- backend` | 空（后端生产代码未修改） |
| `git diff --check` | 退出码 0（仅 CRLF 提示） |

变更分组：

| 类型 | 范围 |
|---|---|
| 修改 | `frontend/package.json`、`package-lock.json`、`index.html`、`vite.config.ts`、`tsconfig*.json`、旧 `main.ts` / `App.vue` / `router` / `auth store` / `LoginView` / `HomeView` / `DefaultLayout` / `client.ts` / `types/api.ts` |
| 新增 | `frontend/src/components/{ui,app}`、`src/lib/*`、`src/stores/{theme,health,dashboard,taskList}.ts`、`src/api/{runs,approvals,health}.ts`、`src/views/{TaskList,PlaceholderView}.vue`、`src/assets/main.css` |
| 新增配置 | `tailwind.config.ts`、`postcss.config.cjs`、`components.json`、`.eslintrc.cjs`、`.prettierrc.json`、`.prettierignore`、`vitest.config.ts`、`playwright.config.ts` |
| 新增测试 | `tests/unit/*`、`tests/components/*`、`tests/e2e/*`、`tests/setup.ts` |
| 新增 Mock | `frontend/mock/devApiPlugin.ts`（仅 dev middleware） |
| 文档 | `docs/FRONTEND_DESIGN.md`、`ARCHITECTURE.md`、`DECISIONS.md`（ADR-014）、`DEVELOPMENT.md`、`AGENTS.md`、本报告 |
| 截图 | `docs/screenshots/04-c-1/*.png` |
| 未修改 | 后端生产代码、Migration、Python 依赖、`.env`、真实 Provider、Milvus、Worker/MQ/Celery |

无新增 Migration，无 Python 依赖变化，Runtime 仍默认关闭。

---

## B. 技术栈迁移

- 移除 Element Plus：依赖、全局注册、样式与所有 `el-*` 使用。
- 锁定：Vue 3.5.46、TypeScript 5.6.3 strict、Vite 5.4.21、Pinia 2.3.1、
  Vue Router 4.6.5、Axios 1.21.1、Tailwind CSS 3.4.19、reka-ui 2.12.0、
  lucide-vue-next 0.577.0、vue-sonner 2.0.9。
- shadcn-vue 约定：`components.json`、CVA variants、`cn()`（clsx + tailwind-merge）。
- 生产构建中无 Element Plus / Mock 字符串（见 O 节）。

---

## C. 目录与基础架构

```text
src/
├── api/           # auth/tasks/runs/approvals/conversations/health/client
├── components/
│   ├── ui/        # Button/Card/Badge/Input/Textarea/Dialog/Tooltip/Skeleton...
│   └── app/       # AppLogo/ThemeToggle/SidebarNav/KpiCard/AgentPipeline...
├── layouts/       # DefaultLayout
├── lib/           # labels/format/errors/theme/stage/poller/utils/health
├── router/
├── stores/        # auth/theme/health/dashboard/taskList
├── types/         # 后端公开 DTO + Axios augmentation
└── views/         # Login/Home/TaskList/Placeholder
```

- 页面不直接拼接 Axios；Store 负责轮询与并发保护，`lib` 为纯函数。
- 所有类型与后端字段保持 snake_case；不虚构 DTO 字段。

---

## D. App / DefaultLayout

- 桌面固定 256px 侧边栏；移动端 reka-ui Dialog 抽屉，含焦点陷阱与关闭按钮。
- 顶栏：页面标题、健康状态、主题控件、用户头像。
- 侧边栏：总览、任务管理、Agent 引擎、人工审批、知识库、执行日志；
  未交付模块显示“即将开放”并进入诚实的占位页。
- 底部用户信息与退出登录。
- 内容区最大 1440px，路由切换 150ms 过渡。
- 移动端抽屉在路由变化后自动关闭。

---

## E. Home（任务工作台）

- KPI：全部任务、活跃任务（pending + running + waiting_approval 的真实 total 相加）、
  待审批、已完成。
- 最近任务：`page_size=6` 的真实列表。
- 执行流程：由 Task/Run/Step/ToolCall 派生四阶段；不是后端 `current_stage`。
- 工具调用：展示真实 tool-calls 的脱敏输入、状态、风险、时长。
- 系统状态：`/health/ready` 的 PostgreSQL / Redis / Checkpoint 检查。
- 无伪造成功率、趋势或 Token 汇总；Run Token 仅在 `token_usage.total_tokens` 非空时展示。
- 部分指标失败显示 “—”，并提示部分数据无法加载。
- 15 秒轮询；页面隐藏暂停；请求序号避免乱序覆盖。

---

## F. TaskList（任务管理）

- 服务端状态筛选 + 分页（10/20/50）。
- 桌面表格 / 移动卡片双布局。
- 新建任务：1–16000 字符；UUID `Idempotency-Key`；失败重试复用，内容变更后重生成。
- 取消任务：仅活动状态；确认对话框；冲突显示中文错误；成功后刷新并 toast。
- 详情入口明确为“详情待开放”，不制造死链接。
- 10 秒轮询，可见性感知；筛选变化清除旧数据，避免显示错误筛选结果。
- 任务 `total_tokens` 不展示为 0，避免把未更新字段当成真实用量。

---

## G. 主题系统

- 三种模式：浅色、深色、跟随系统。
- 唯一持久化键：`taskforge.theme`。
- `index.html` 内联脚本在首屏前应用 `.dark`、`colorScheme`、`meta[theme-color]`，避免闪烁。
- `matchMedia` 监听器只注册一次；系统主题变化在 system 模式即时生效。
- 控件 `role=radiogroup`，Sun/Moon/Monitor，roving tabindex + 方向键/Home/End。
- 不持久化 Token 或用户信息。

---

## H. 设计系统与基础组件

- Tailwind 语义色：background/foreground/card/primary/muted/border/success/warning/
  destructive/info/sidebar。
- 基础组件：Button、Card、Badge、Input、Textarea、Dialog、Tooltip、NativeSelect、
  Skeleton、Spinner。
- 业务组件：StatusBadge、KpiCard、HealthPill、HealthCard、TaskCreateDialog、
  AppPagination、RecentTasks、AgentPipeline、ToolActivity、SidebarNav。
- 空态、错误态、骨架、Toast 均已实现。
- 所有图标按钮有 aria-label；装饰图标 aria-hidden。

---

## I. 中文与状态映射

- 界面全中文；后端英文枚举集中映射：
  - Task/Run：待执行、执行中、等待审批、已完成、执行失败、已取消。
  - Step/Tool：待执行、执行中、已完成、执行失败、已跳过、执行超时、结果未知。
  - Approval/Risk：待审批、已批准、已拒绝、已过期；低/中/高/严重风险。
- 未知后端状态显示“未知状态”，不泄露英文枚举。
- 错误提示按业务码和 HTTP 状态映射，不展示后端原始 message。

---

## J. API 接入与契约偏差

已接入真实端点：Auth（register/login/refresh/logout）、Tasks（create/list/get/cancel）、
Runs（list/get/steps/tool-calls/tool-results）、Approvals、Conversations、Health。

前端遵守的既有契约事实：

| 事实 | 前端处理 |
|---|---|
| `Task.total_tokens` / `total_cost` 不更新 | 不展示任务 Token 汇总；仅 Run 级真实 usage |
| 无 `current_stage` | 四阶段由可观察数据派生 |
| 审批列表无 `task_id` 过滤 | 本批次仅展示计数 |
| 重复取消返回 409 | 中文状态冲突提示 |
| 相同审批决定幂等 200，冲突/过期 409 | API 模块按此设计，页面后续批次 |
| 文档 `/runs/{id}/events` 未实现 | 未调用；SSE 仅预留 `/stream` 类型 |
| `before + page > 1` 未强制 422 | 前端 API 函数自行禁止该组合 |
| 无附件/知识库/Agent 管理 API | 不展示相关操作 |

---

## K. 认证与安全边界

- access/refresh token 仅存 Pinia 内存；未使用 localStorage/sessionStorage。
- 401 单飞刷新；刷新失败只触发一次全局登出回调。
- 仅 GET/HEAD/OPTIONS 或带 Idempotency-Key 的 POST 自动重试；其他 POST 提示重新提交。
- 登录/注册/刷新端点排除刷新递归。
- 退出先清本地状态，再用捕获的 access token 撤销 refresh session。
- 刷新代际保护：退出/重新登录后丢弃晚到刷新结果。
- 路由重定向仅接受站内绝对路径，防 open redirect。
- 未实现 HttpOnly Cookie，未修改后端认证架构。
- 未使用 `v-html`、`innerHTML`、`eval` 或 `new Function`。
- 未读取、打印或提交真实凭据；E2E 强制禁用 Runtime/Qwen/Checkpoint/限流，
  未发起真实模型调用；未消耗 API 余额。

---

## L. 错误与失败语义

- 网络错误统一“无法连接服务”。
- 列表失败保留重试入口；已有数据时显示警告条，不清空可用内容。
- 健康检查 503 → degraded，网络失败 → unreachable；不伪造 ready。
- 部分 Dashboard 指标失败显示 null → “—”，不填 0。
- 损坏/过期认证状态清理本地会话并跳转登录。

---

## M. Mock 隔离

- `npm run dev:mock` 仅在 Vite dev server 挂载 `mock/devApiPlugin.ts`。
- Mock 模块不进入客户端模块图；生产构建 grep 未发现 mock 字符串。
- Mock 顶栏标记“开发预览 · Mock 数据”。
- E2E 使用真实隔离后端，不使用 Mock。
- 最终截图来自真实后端，不是 Mock。

---

## N. 响应式与可访问性

- 390px：单列/双列 KPI、任务卡片、导航抽屉；无横向溢出。
- ≥1024px：固定侧栏与桌面表格。
- 移动端状态 Badge 使用 `whitespace-nowrap`，避免中文逐字竖排。
- Dialog 有标题/描述/关闭按钮；焦点陷阱由 reka-ui 提供。
- 主题控件支持键盘与 roving tabindex。
- 健康状态可聚焦并显示详细检查 Tooltip。
- 所有主要操作按钮均有文本或 aria-label。

---

## O. 前端门禁实测

| 命令 | 实际结果 |
|---|---|
| `npm ci --cache .npm-cache` | added 431 packages；仅有既有依赖 deprecation warning |
| `npm run type-check` | 退出码 0（包含 `src` 与 `tests`） |
| `npm run lint` | 退出码 0，0 warnings |
| `npm run format:check` | All matched files use Prettier code style |
| `npm run test` | **11 files / 54 tests passed**，3.73s |
| `npm run build` | 2575 modules；`vue-tsc` 通过；dist 约 492K |
| 生产 bundle 检查 | 无 `element-plus` / `el-*` / `devMockPlugin` / Mock 数据字符串 |
| `npm run test:e2e` | **5 passed**，38.3s；测试后无残留 8000/5173 端口与 `tf_e2e_pg_*` 目录 |

---

## P. 单元与组件测试矩阵

| 文件 | 覆盖 |
|---|---|
| `tests/unit/theme.spec.ts` | 主题校验、持久化、系统监听单例、无认证键 |
| `tests/unit/client.spec.ts` | Bearer 注入、单飞刷新、安全重试、登录排除、静默、unwrap |
| `tests/unit/auth-store.spec.ts` | 内存 Token、并发刷新、退出代际、刷新失败清理 |
| `tests/unit/task-list-store.spec.ts` | 加载、筛选、分页、乱序、错误、取消 |
| `tests/unit/dashboard-store.spec.ts` | KPI 汇总、部分失败、错误、Run 焦点 |
| `tests/unit/labels-errors-format.spec.ts` | 中文状态、错误映射、格式、派生阶段 |
| `tests/unit/poller.spec.ts` | 去重定时器、隐藏暂停、恢复刷新 |
| `tests/components/ui-components.spec.ts` | ThemeToggle（含键盘）、StatusBadge、Pagination |
| `tests/components/task-list.spec.ts` | 渲染、筛选、空态、错误、创建对话框 |
| `tests/components/home-view.spec.ts` | KPI、真实 API 调用、无 Token 伪造、无 Element Plus |
| `tests/components/sidebar-nav.spec.ts` | 中文导航、活跃路由、无 Token 落盘 |

未删除、未跳过、未弱化任何测试。

---

## Q. E2E 与截图

E2E 环境：

- 临时 pgserver PostgreSQL + Alembic `0003_runtime_domain`。
- 进程内最小 Redis RESP 服务（仅 PING）。
- Uvicorn：`RUNTIME_ENABLED=false`、`QWEN_ENABLED=false`、
  `CHECKPOINT_ENABLED=false`、`RATE_LIMIT_ENABLED=false`。
- 每个测试独立注册用户；真实 API 创建/取消任务。
- 因 Runtime 关闭，E2E 任务处于“待执行/已取消”；未伪造“执行中/已完成”。
- 全局 teardown 清理隔离 PostgreSQL 集群；已验证无残留。

| 测试 | 结果 |
|---|---|
| 登录页中文、表单校验、主题 reload 持久化、无认证存储 | PASS |
| 未登录访问 `/tasks` → `/login?redirect=/tasks` | PASS |
| UI 新建任务 → 等待 toast → 取消 → API 验证 `cancelled` | PASS |
| Dashboard/TaskList/主题/移动端截图；390px 无横向溢出；无 pageerror | PASS |
| 占位模块诚实提示并返回工作台 | PASS |

截图（真实后端）：

| 文件 | 内容 |
|---|---|
| `screenshots/04-c-1/home-light.png` | 工作台浅色 |
| `screenshots/04-c-1/home-dark.png` | 工作台深色 |
| `screenshots/04-c-1/tasks-light.png` | 任务管理浅色 |
| `screenshots/04-c-1/tasks-dark.png` | 任务管理深色 |
| `screenshots/04-c-1/theme-control-light.png` | 主题控件浅色 |
| `screenshots/04-c-1/theme-control-dark.png` | 主题控件深色 |
| `screenshots/04-c-1/mobile-home.png` | 390px 工作台 |
| `screenshots/04-c-1/mobile-tasks.png` | 390px 任务管理 |
| `screenshots/04-c-1/mobile-drawer.png` | 移动端导航抽屉 |

---

## R. 后端回归

| 命令 | 实际结果 |
|---|---|
| `uv run pytest -q` | **652 passed, 2 warnings in 242.52s** |
| `uv run ruff check app tests migrations scripts` | All checks passed |
| `uv run ruff format --check app tests migrations scripts` | 200 files already formatted |
| `uv run mypy app` | Success: no issues found in 123 source files |
| `uv lock --check` | Resolved 102 packages |
| `uv run alembic heads` | `0003_runtime_domain (head)` |
| `git status --short -- backend` | 空 |

警告为既有 `websockets` DeprecationWarning 与 pgserver 退出日志噪音；退出码 0。
后端生产代码、Python 依赖与 Migration 均未修改。

---

## S. 依赖与 Migration

- `package-lock.json` 已由 `npm ci` 验证可重复安装。
- Element Plus 从依赖树移除；无残留源码引用。
- 无新增 Python 依赖；`uv.lock` 未修改。
- 无新增 Migration；head 仍为 `0003_runtime_domain`。
- 未修改真实 `.env`、未启动真实 Qwen、未操作其他项目数据库/Redis/容器。

---

## T. 安全边界与未关闭事件

- 历史 Qwen API Key 会话暴露事件继续 **未关闭**；本批次未轮换、未宣称关闭。
- 未提交任何密钥、Token、`.env`。
- Token 只存内存；E2E 明确断言 localStorage 仅含 `taskforge.theme`。
- Mock 不进入生产 bundle；已 grep 验证。
- 未实现 HttpOnly Cookie；当前刷新页面需重新登录。
- 错误信息不泄露后端内部 message。
- 未读取或输出真实凭据。

---

## U. 未完成项、风险与结论

### 未完成（按设计）

- TaskDetail、Run 详情页。
- Fetch + ReadableStream SSE 客户端、Last-Event-ID 续传、事件时间线。
- 审批交互、知识库、会话/消息页面。
- 附件上传（后端 API 不存在）。
- 认证持久化（需要独立安全决策）。

### 风险与限制

| 风险 | 说明 |
|---|---|
| 页面刷新需重新登录 | Token 内存存储的明确结果；非本批次缺陷 |
| 图表/趋势缺失 | 后端未提供历史聚合，前端不伪造 |
| 任务 Token 汇总不可用 | `Task.total_tokens` 不更新；只展示 Run 级真实值 |
| E2E 截图状态有限 | Runtime 关闭，只有待执行/已取消；不伪造执行中/已完成 |
| 浏览器版本差异 | 仅 Chromium E2E；未覆盖 Firefox/WebKit |
| API 文档漂移 | `/runs/{id}/events` 等未实现；已记录在 FRONTEND_DESIGN |
| Playwright 进程清理 | globalTeardown 已验证无残留；Windows 强杀下依赖该清理 |
| 历史凭据事件 | 独立未关闭，必须继续跟踪 |

### 结论

**Batch 04-C-1 在范围内交付完成，门禁全部通过。** 未进入 Batch 04-C-2；未执行任何
Git 写操作；等待用户检查界面与交互后再决定下一批。

---

## Batch 04-C-1.1 增量修复报告（2026-11-29）

| 项目 | 内容 |
|---|---|
| 批次 | Phase 02 · Batch 04-C-1.1 |
| 日期 | 2026-11-29 |
| 范围 | KPI 统计语义、执行流程状态、任务结束时间、健康分区、工具调用空态 |
| 最终状态 | **DELIVERED — 等待用户界面与交互验收** |
| 后续批次 | Batch 04-C-2 未开始；TaskDetail / SSE 客户端 / 审批页面未实现 |
| 独立未关闭项 | 历史 Qwen API Key 会话暴露事件继续未关闭，不得宣称已轮换或已关闭 |

### A. Git 基线

| 命令 | 结果 |
|---|---|
| `git branch --show-current` | `main` |
| `git rev-parse HEAD` | `2f9615cf2fd30b397e78f385eb04932b0b5a30bf` |
| 工作区 | 04-C-1 + 04-C-1.1 前端、测试、文档与截图变更；未提交 |
| `git status --short -- backend` | 空（后端生产代码未修改） |
| Git 写操作 | 无（未 add / commit / push / reset / clean / checkout） |

### B. 问题与修复（P1–P5）

#### P1 首页 KPI 统计语义

根因：旧实现把 `pending + running + waiting_approval` 相加后标记为“活跃任务”，
“活跃”在中文语义上易被读成“正在执行”；且 KPI 没有区分“未知”和“零”。

修复：

- 更名为“未完成任务”，数值为三个互斥 status 的 `total` 之和；状态互斥，无重复计数。
- 每个状态独立请求 `page_size=1` 的 `total`，分页参数不影响总数。
- 任一状态请求失败 → 未完成任务为 `null` → 显示 “—”，不显示 0。
- “待审批”仍用 `GET /approvals?status=pending` 的 `total` 独立展示；它是审批请求计数，
  与任务状态口径不同，首页脚注不再声称它是任务子集。
- “已完成”只取 `status=completed` 的 `total`。
- `KpiCard` 对 `null` 渲染 “—”，并输出 `data-value="unknown"` 供测试断言。

#### P2 执行流程状态

根因：旧派生逻辑在 `pending` 时也把第一个节点当作当前阶段，显示“进行中”。

修复（`src/lib/stage.ts`）：

- 证据优先级：running ToolCall / `step_type=tool` 的 running Step → 工具活跃；
  running 的非 tool Step → 规划活跃；无运行中证据时**不猜测节点**。
- `pending` → 接收任务完成、其余待执行，横幅“等待调度”，无 active 节点。
- `running` 无证据 → 横幅“Agent 正在执行”，不标记任何节点。
- `waiting_approval` → 工具阶段 `waiting` + 等待人工审批横幅。
- `completed` → 四阶段完成；没有工具调用时工具阶段标记“未使用”。
- `failed` → 定位失败步骤；结果阶段只在没有更早失败证据时标记失败。
- `cancelled` → 结果阶段“已取消”；有工具记录时工具阶段“已取消”。
- 轮询刷新保留已加载的 Run / Step / ToolCall，不重置真实状态。
- 后端无 `current_stage`，因此未引入该字段，也未按固定顺序伪造进度。

#### P3 任务时间字段

根因：列名“完成时间”与后端字段语义不一致。后端在 completed / failed / cancelled
三种终态都会写入 `Task.completed_at`（`services/finalization.py`、
`agent/recovery.py`、`repositories/task.py::cancel_if_cancellable`），它是
“终态结束时间”，不是“成功完成时间”。

修复：列名改为“结束时间”；仍绑定 `completed_at`；`null` 显示 “—”；pending/running
不推算；未使用 `created_at` 冒充；时区转换沿用 `formatDateTime`（后端 UTC → 本地
zh-CN 展示）；排序仍由后端 `created_at desc, id desc` 决定，未改变。

#### P4 系统健康与 Agent Runtime

根因：基础服务检查与 Runtime 状态混在同一“系统状态”中，Checkpoint 未启用容易被
误读为系统故障。

修复：

- `/health/ready` 的 `status` / `checks` 只代表基础服务，逐项展示 PostgreSQL、
  Redis、Checkpoint。
- Agent Runtime 单独分区；后端当前不返回 Runtime 状态，前端显示“未提供”，
  不由前端配置推断“已启用/不可用”。
- Checkpoint `disabled` 追加说明“不代表基础服务故障”。
- `degraded` / `unreachable` 仍按真实响应展示，不伪造 ready。

#### P5 工具调用空状态

修复：

- 保留卡片结构，补齐图标、居中布局与说明文字。
- 区分：未创建任务、待调度、等待审批、执行中无调用、终态无记录、加载中、请求失败。
- 请求失败显示可重试错误，并明确“这不代表本次运行没有调用记录”。
- 失败的工具调用按失败记录展示，不落入空态。
- 不使用 Mock 填充；深浅色均使用语义令牌。

### C. 文件变更

| 文件 | 职责 |
|---|---|
| `src/lib/stage.ts` | 新增阶段派生与 executionState 语义 |
| `src/components/app/AgentPipeline.vue` | 阶段可视、状态横幅、无证据提示 |
| `src/views/HomeView.vue` | KPI 文案与口径、轮询、口径脚注 |
| `src/components/app/KpiCard.vue` | `null` → “—”、测试 data 属性 |
| `src/stores/dashboard.ts` | KPI 独立 totals、null 语义、焦点 Run 稳定、工具调用错误 |
| `src/lib/health.ts` | 健康标签、检查项、Runtime 未提供常量 |
| `src/components/app/HealthCard.vue` | 基础服务 / Runtime 分区 |
| `src/components/app/HealthPill.vue` | 顶栏健康详情区分 Runtime |
| `src/components/app/ToolActivity.vue` | 六种空/加载/失败状态 |
| `src/views/TaskList.vue` | “结束时间”列 |
| `src/stores/taskList.ts` | `hasLoaded` 防止未加载时显示 0 |
| `tests/unit/dashboard-store.spec.ts` | KPI 求和、部分失败、工具错误 |
| `tests/unit/labels-errors-format.spec.ts` | 阶段状态矩阵、中文映射、时间格式 |
| `tests/unit/theme.spec.ts` | 主题与无认证存储回归 |
| `tests/components/agent-pipeline.spec.ts` | 六种执行状态与长文本 |
| `tests/components/health-card.spec.ts` | 基础服务与 Runtime 分离 |
| `tests/components/tool-activity.spec.ts` | 空态/加载/失败 |
| `tests/components/home-view.spec.ts` | KPI、pending、未知值 |
| `tests/components/task-list.spec.ts` | 结束时间、空值、长目标 |
| `tests/e2e/app.spec.ts` | 15 个真实后端 E2E 场景 |
| `tests/e2e/seed_task_states.py` | 隔离数据库状态夹具（测试专用） |
| `tests/e2e/run_backend.py` / `cleanup.ts` | 隔离后端与清理 |
| `docs/FRONTEND_DESIGN.md` / `AGENTS.md` / 本报告 | 语义与交接沉淀 |

未修改：后端生产代码、Migration、Python 依赖、认证架构、`.env`、真实 Provider。

### D. 数据契约

| 展示项 | API | 字段 / 语义 |
|---|---|---|
| 全部任务 | `GET /api/v1/tasks?page=1&page_size=1` | `PageData.total` |
| 未完成任务 | `GET /tasks?status=pending/running/waiting_approval` | 三个 `total` 之和 |
| 待审批 | `GET /api/v1/approvals?status=pending` | `PageData.total`（审批请求数） |
| 已完成 | `GET /tasks?status=completed` | `PageData.total` |
| 最近任务 | `GET /tasks?page=1&page_size=6` | `items` / `total` |
| 焦点运行 | `GET /tasks/{id}/runs?page=1&page_size=1` | 最近一次 Run |
| Run 详情 / 用量 | `GET /runs/{id}` | `status`、`token_usage` |
| 执行步骤 | `GET /runs/{id}/steps` | `step_type`、`status` |
| 工具调用 | `GET /runs/{id}/tool-calls?page=1&page_size=8` | `status`、`risk_level`、`input` |
| 基础服务 | `GET /health/ready` | 200 → ready + checks；503 → degraded + `details.checks` |
| Agent Runtime | 无对应 API | 前端显示“未提供”，不推断 |

状态映射见 `docs/FRONTEND_DESIGN.md` 6.2.1。所有展示均来自上述真实 API；
失败时返回 `null` 或错误态，不产生演示数据。

### E. 测试结果（本轮实际执行）

| 命令 | 实际结果 |
|---|---|
| `npm run type-check` | 退出码 0 |
| `npm run lint` | 退出码 0，0 warnings |
| `npm run format:check` | All matched files use Prettier code style |
| `npm run test` | **14 files / 85 tests passed**，5.50s |
| `npm run build` | 2575 modules；built in 7.73s |
| `npm run test:e2e` | **15 passed**（1.6m） |
| `uv run pytest -q`（backend） | **652 passed, 2 warnings in 243.88s**，退出码 0 |
| 生产 bundle grep | 无 `element-plus` / `devMockPlugin` / Mock 数据字符串 |
| `git status --short -- backend` | 空 |

未删除、跳过或弱化任何测试。

### F. 视觉验收

最新截图（2026-11-29 16:00，真实隔离后端 + 真实 Vite，非设计稿）：

| 文件 | 内容 |
|---|---|
| `screenshots/04-c-1/home-light.png` | 首页浅色：未完成任务 KPI、等待调度、Runtime 未提供、工具空态 |
| `screenshots/04-c-1/home-dark.png` | 首页深色，同上 |
| `screenshots/04-c-1/tasks-light.png` | 任务管理浅色：结束时间列、取消任务真实结束时间、待执行 `—` |
| `screenshots/04-c-1/tasks-dark.png` | 任务管理深色，同上 |
| `screenshots/04-c-1/mobile-home.png` | 390px 首页，单列布局，无横向溢出 |
| `screenshots/04-c-1/mobile-tasks.png` | 390px 任务管理 |
| `screenshots/04-c-1/mobile-drawer.png` | 390px 导航抽屉 |
| `screenshots/04-c-1/theme-control-light.png` / `theme-control-dark.png` | 主题控件 |

### G. 安全检查

- 未提交任何 `.env`、密钥或 Token；未输出凭据。
- Token 仍仅存 Pinia 内存；E2E 断言 localStorage 仅含 `taskforge.theme`。
- 未调用真实千问；E2E 中 Runtime / Qwen / Checkpoint / 限流关闭。
- E2E 使用隔离 pgserver PostgreSQL 与进程内最小 Redis，仅 PING；不接触业务数据库。
- 未新增依赖；Mock 不进入生产 bundle。
- 未执行任何 Git 写操作。

### H. 剩余问题与新发现

| 问题 | 说明 |
|---|---|
| Runtime 状态缺失 | 后端 `/health/ready` 不提供 Runtime；页面只能显示“未提供”。若要显示“已启用/不可用”，需后端新增公开健康字段（本轮未改后端） |
| 无 `current_stage` | 执行阶段为前端派生；无可靠证据时只提示总体状态，不显示具体节点 |
| 审批交互缺失 | 等待审批只展示状态与说明；审批页面属后续批次 |
| 截图状态有限 | Runtime 关闭，截图测试任务为 pending/cancelled；六种流程状态由 seed 夹具 E2E 覆盖，但未逐一截图 |
| 轮询延迟 | 15s / 10s 轮询不是实时；SSE 属 04-C-2 |
| 待审批口径 | 审批请求数与任务状态数不是同一口径，已改为独立展示与说明 |
| 历史凭据事件 | 独立未关闭，继续跟踪 |

### I. 下一批次交接

- Batch 04-C-1.1：**DELIVERED，未 CLOSED**。代码、测试、文档与截图已完成；
  是否关闭以用户人工验收为准。
- 进入 04-C-2 的必要条件：用户明确验收 04-C-1.1 并下达 04-C-2 指令；在此之前
  不得开发 TaskDetail、SSE 客户端或审批页面。
- 04-C-2 必须沿用本批次的 KPI 口径、阶段派生规则、结束时间语义与健康分区。