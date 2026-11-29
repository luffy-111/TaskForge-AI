# Phase 02 · Batch 04-C-2 报告 — 任务详情、Run 执行记录与执行日志

| 项目 | 内容 |
|---|---|
| 批次 | Phase 02 · Batch 04-C-2 |
| 日期 | 2026-11-29 |
| 范围 | TaskDetail、Run 切换、执行步骤/计划版本、工具输入输出、Token Usage、最终回答、执行日志、登录页完善 |
| 最终状态 | **DELIVERED — 等待用户界面、架构与真实执行验收** |
| 后续批次 | Batch 04-C-3 未开始；SSE 客户端与审批决策未实现 |
| 独立未关闭项 | 历史 Qwen API Key 会话暴露事件继续未关闭，不得宣称已轮换或已关闭 |

---

## A. Git 基线与结束状态

只读检查，无任何 Git 写操作：

| 检查项 | 结果 |
|---|---|
| 开工分支 | `main` |
| 开工 HEAD | `262f76034346063ff2937fdd3efa2a3b29cbac43`（用户已提交 04-C-1.1） |
| 开工工作区 | 空（无未提交修改） |
| 结束工作区 | 04-C-2 前端、测试、文档与截图变更，未提交 |
| `git status --short -- backend` | 空（后端生产代码未修改） |
| `git diff --check` | 退出码 0（仅 CRLF 提示） |
| Git 写操作 | 无 add / commit / push / reset / clean / checkout / restore |

---

## B. 本轮实际实施范围

1. `TaskDetailView`：`/tasks/:taskId` 与 `/tasks/:taskId/runs/:runId`。
2. Run 历史列表、最新 Run 选择、历史 Run 切换与 URL 深链。
3. 执行步骤按 `plan_version` 分组，默认展开最新、保留历史版本。
4. ToolCall / ToolResult 展示、attempt 关联、失败与无结果区分。
5. Run 级 Token Usage（输入/输出/总 Token）。
6. 最终回答安全 Markdown 渲染与复制。
7. 任务取消、状态同步与 409 处理。
8. 等待审批只读状态。
9. `/logs` 执行日志页：任务选择入口，不伪造全局日志。
10. LoginView 视觉与信任信息完善。
11. REST 有限轮询、请求失效与生命周期控制。
12. Vitest 63 个新用例、Playwright 12 个新用例（含 1 个真实 Runtime 验收）。
13. 文档与截图。

未实施：SSE 客户端、Last-Event-ID 续传、实时事件 Store、审批批准/拒绝、知识库上传/检索、
多 Agent、MCP、新工具、HttpOnly Cookie、后端统计接口、Runtime 架构调整。

---

## C. 文件与依赖变更

### C.1 依赖

| 变更 | 用途 |
|---|---|
| `markdown-it@14.3.3`（运行时） | 最终回答的安全 Markdown 渲染 |
| `@types/markdown-it@14.2.0`（dev） | TypeScript 类型 |

`npm ci --cache .npm-cache` → **added 440 packages**。无其他新增依赖；
后端 Python 依赖与 `uv.lock` 未变化。

### C.2 新增源码

| 文件 | 职责 |
|---|---|
| `src/views/TaskDetailView.vue` | 左右分栏任务详情；Run 选择、取消、轮询 |
| `src/views/ExecutionLogView.vue` | 任务选择入口，进入对应任务执行记录 |
| `src/stores/taskDetail.ts` | Task/Run/Step/ToolCall/ToolResult 状态、分页、乱序保护 |
| `src/lib/markdown.ts` | 安全 Markdown：HTML 关闭、链接白名单、图片不加载 |
| `src/lib/runSelection.ts` | Run 排序、最新 Run、按 ID 查找 |
| `src/lib/toolResults.ts` | 按 `tool_call_id` 关联结果、保留 attempt、孤儿结果 |
| `src/components/app/ExecutionTimeline.vue` | 多计划版本、步骤时间轴 |
| `src/components/app/ToolCallsPanel.vue` | 调用/结果列表、分页与错误态 |
| `src/components/app/ToolCallItem.vue` | 单次调用、输入/输出/attempt |
| `src/components/app/JsonViewer.vue` | 纯文本 JSON、折叠、滚动、复制 |
| `src/components/app/MarkdownContent.vue` | 最终回答渲染与复制 |
| `src/components/app/TokenUsageCard.vue` | Run 级 Token 三字段 |
| `src/components/app/RunHistory.vue` | Run 历史选择 |
| `src/components/app/RunSummary.vue` | 运行概览、重试/重规划 |
| `src/components/app/FinalAnswerCard.vue` | 最终回答状态与安全渲染 |

### C.3 修改源码

`router/index.ts`（详情/Run/日志路由）、`lib/labels.ts`（执行日志导航可用）、
`SidebarNav.vue`（04-C-2 标识）、`RecentTasks.vue`（最近任务进入详情）、
`TaskList.vue`（任务/查看详情入口）、`LoginView.vue`（视觉与信任信息）、
`mock/devApiPlugin.ts`（详情端点、Run/步骤/工具结果预览数据）。

### C.4 测试与夹具

新增：`tests/unit/{markdown,tool-results,run-selection,task-detail-store}.spec.ts`、
`tests/components/{execution-timeline,tool-calls-panel,final-answer-card,token-usage-card,task-detail-view,login-view}.spec.ts`、
`tests/e2e/task-detail.spec.ts`、`tests/e2e/runtime.spec.ts`、`tests/e2e/runtime_app.py`。
修改：`tests/e2e/seed_task_states.py`（多 Run、多计划版本、工具重试、最终回答、Token）、
`tests/setup.ts`（RouterLink 桩渲染默认插槽）、`playwright.config.ts`（runtime 项目与双环境）、
`vite.config.ts`（`VITE_API_PROXY_TARGET`，默认仍为 8000）。

---

## D. TaskDetail 页面

- 桌面左右分栏约 35% / 65%，窄屏上下排列；保持既有卡片、间距、字体与语义色。
- 顶部：返回任务列表、刷新、可取消状态下取消任务。
- 左侧：完整 objective、任务 ID、真实状态、创建/开始/结束时间；等待审批说明；
  上下文文件占位（明确未开放）；Run 历史。
- 右侧：运行概览、Token 用量、最终回答、执行步骤、工具调用。
- 不存在字段显示 “—”；不用 `created_at` 推算执行耗时。
- 404/422 → “任务不存在或无权访问”；API 失败 → 可重试错误，不显示空任务页。
- 刷新按钮与轮询都不会清除已加载历史；终态停止自动轮询并标注。

---

## E. Run 记录与切换机制

- `GET /tasks/{id}/runs` 按 `run_number ASC` 返回；前端额外确定性排序。
- 最新 Run = **最大 `run_number`**；读取所有分页（最多 10 页 / 1000 条）后再选择。
- 用户选择历史 Run 后，轮询刷新保持用户选择；不自动切回最新。
- URL 中的 Run 必须满足 `RunDetail.task_id === Task.id`；否则显示“该运行不属于当前任务”。
- 无 Run 显示明确空态；Run 超限时显示“可能不完整”的诚实提示。
- 历史 Run 的失败状态、Token null、步骤与工具记录均独立展示。

---

## F. 执行步骤与计划版本

- `GET /runs/{id}/steps`，按真实 `plan_version` 分组，组内按 `step_index`。
- 默认展开最新版本；历史版本折叠但保留，可展开查看。
- 展示名称、状态、类型、`logical_id`、`attempt_count`、真实时间、公开错误信息。
- 失败步骤显示真实 `error_message`（后端已截断）；缺失时间显示 “—”。
- 分页显示“已加载 X / Y”，支持“加载更多步骤”。
- 不展示 `current_stage`、计划全文、Verifier 内部推理或模型置信度。

---

## G. ToolCall / ToolResult

- 调用 `GET /runs/{id}/tool-calls`、`GET /runs/{id}/tool-results`。
- 仅按 `tool_call_id` 关联；同一调用保留全部 `attempt_number`；同名工具多次调用分开。
- 调用未加载但结果存在 → “未关联的工具结果”；不按工具名称猜测。
- 输入/输出只展示后端白名单投影；`{}` 不解释为失败；`null` 输出显示“未公开可展示”。
- 工具结果加载失败 → 区域警告 + “无法确认本次调用的输出”，不显示为“没有调用”。
- JSON 纯文本、默认展开输入/输出、可折叠、最长 256px 滚动、复制公开 JSON。
- 不执行 JSON 内容，不使用 eval 或 HTML 注入。

---

## H. Token Usage

- 来源：`GET /runs/{id}` 的 `token_usage`。
- 字段：输入 Token / 输出 Token / 总 Token。
- `null` → “未知”；真实 `0` → 0；不把未知转换为 0。
- 不使用 `Task.total_tokens`，不估算费用。
- 明确标注为选中 Run 的用量，不是任务全生命周期汇总；切换 Run 后更新。

---

## I. 最终回答与内容安全

- 来源：`GET /tasks/{id}` 的 `final_answer`，仅 completed 且非空展示。
- 失败、取消、未完成、completed 但无回答 → 诚实提示，不生成替代内容。
- Markdown：`markdown-it`，`html:false`、`linkify:false`、`breaks:true`。
- 链接只允许 http/https/mailto、站内绝对路径与锚点；`javascript:`、`data:`、
  协议相对 `//host` 被拒绝并降级为纯文本。
- 图片只渲染 alt 文本，不加载外部资源。
- 确定性 JSON 最终回答格式化为代码块，便于阅读。
- `v-html` 只接收 `lib/markdown.ts` 的处理结果，并加 ESLint 说明；原始 HTML 被转义。
- 专用安全测试覆盖脚本、事件属性、危险协议、图片、长文本与复制。

---

## J. 登录页视觉完善

- 保留真实登录/注册、JWT、单飞刷新、代际保护、路由守卫与安全 redirect。
- 强化品牌侧栏、移动端说明、表单层级与信任信息行（Token 仅内存 / 单飞刷新 / 站内跳转）。
- 登录、注册切换与校验保持原逻辑；提交中状态、错误映射与主题切换不变。
- 未实现 HttpOnly Cookie、Token 持久化、第三方登录、忘记密码或验证码。

---

## K. REST 刷新与生命周期

- 非终态任务每 5 秒刷新；页面隐藏暂停，恢复立即刷新；终态停止自动轮询。
- 单一 `taskDetail` Store 统一管理请求，不按 Step/Tool 单独轮询。
- 任务/Run 切换通过 `AbortController` 取消旧请求；代际计数同时拒绝迟到响应。
  组件卸载时停止轮询、取消请求并重置。
- 手动刷新保持当前选中的历史 Run。
- 分页记录显式标注，不宣称第一页为全部历史；失败保留其他已加载区域。
- 无无界重试；错误提供重试入口。

---

## L. API 契约与真实数据来源

| 展示项 | API | 字段 / 语义 |
|---|---|---|
| 任务详情 | `GET /api/v1/tasks/{id}` | objective/status/final_answer/created/started/completed |
| 任务取消 | `POST /tasks/{id}/cancel` | 409 = 状态冲突 |
| Run 列表 | `GET /tasks/{id}/runs?page&page_size` | run_number/status/retry_count/replan_count/时间 |
| Run 详情 | `GET /runs/{id}` | task_id/token_usage |
| 执行步骤 | `GET /runs/{id}/steps?plan_version&page` | plan_version/step_index/step_type/status/attempt_count/error_message |
| 工具调用 | `GET /runs/{id}/tool-calls?page` | tool_name/status/risk_level/requires_approval/retry_count/input |
| 工具结果 | `GET /runs/{id}/tool-results?tool_call_id&page` | tool_call_id/attempt_number/outcome/output/error/execution_time_ms |
| 审批只读 | 未调用 | 列表无 `task_id` 过滤；只展示等待审批状态 |
| 健康 | `GET /health/ready` | 沿用 04-C-1.1 |

契约事实：

- Run 排序 `run_number ASC, id ASC`；Step `plan_version ASC, step_index ASC, id ASC`；
  ToolCall `created_at ASC, id ASC`；ToolResult 按调用与 attempt 排序。
- 工具输入/输出为后端白名单投影（calculator / get_current_time）。
- 审批列表无任务过滤参数，因此本轮不声称关联审批记录。
- 未调用 `GET /runs/{id}/events`（不存在），未使用 SSE。

---

## M. 新增测试覆盖矩阵

### M.1 Vitest（24 文件 / 148 用例；新增 63）

| 文件 | 覆盖 |
|---|---|
| `unit/markdown.spec.ts` | 标题/列表/代码块、原始 HTML 转义、script/事件属性、危险链接、图片不加载、JSON、长文本、协议白名单 |
| `unit/tool-results.spec.ts` | tool_call_id 关联、多 attempt、同名工具多次调用、孤儿结果、attempt 计数 |
| `unit/run-selection.spec.ts` | run_number 排序、最新 Run、历史查找、空列表 |
| `unit/task-detail-store.spec.ts` | 最新/URL Run、全分页、历史保持、跨任务拒绝、慢请求 AbortController、分页追加、结果失败、404、409 |
| `components/execution-timeline.spec.ts` | 多计划版本、历史展开、失败步骤、缺失时间、空态、错误态 |
| `components/tool-calls-panel.spec.ts` | 输入输出、重试 attempt、同名多次、待结果、结果失败、空态、孤儿、复制、长 JSON |
| `components/final-answer-card.spec.ts` | Markdown、XSS、复制、失败/取消/未完成、缺失回答 |
| `components/token-usage-card.spec.ts` | 0、null、缺失 usage、Run 标签、非任务汇总 |
| `components/task-detail-view.spec.ts` | 详情渲染、历史切换、404、500、等待审批、长目标、取消对话框、轮询停止 |
| `components/login-view.spec.ts` | 校验、登录、安全 redirect、拒绝外链、错误、注册、提交中、主题与内存声明 |

### M.2 Playwright（27 用例；新增 12）

| 用例组 | 覆盖 |
|---|---|
| TaskDetail 入口 | 首页最近任务、任务管理“查看详情” |
| Run | 最新 Run、历史 Run 切换、URL 更新、切回最新 |
| 步骤/计划 | 多版本分组、默认展开最新、历史展开 |
| 工具 | 输入/输出、重试 1/2、失败错误、Token |
| 最终回答 | 完整展示、复制入口 |
| 取消 | 确认对话框、成功、409 入口（Store/组件） |
| 审批 | 等待审批只读、无批准/拒绝按钮 |
| 安全 | 跨用户 Task/Run/Steps 404、Token 不落盘、刷新回登录 |
| 错误 | 详情 API 500 可重试 |
| 日志 | 空态、任务选择进入详情 |
| 视觉 | 浅色、深色、390px、无横向溢出、登录浅/深 |
| 真实 Runtime | 真实任务 completed、calculator 5187、REST 展示 |

---

## N. 前端完整回归结果

| 命令 | 实际结果 |
|---|---|
| `npm ci --cache .npm-cache` | added 440 packages |
| `npm run type-check` | 退出码 0 |
| `npm run lint` | 退出码 0，0 warnings |
| `npm run format:check` | All matched files use Prettier code style |
| `npm run test` | **24 files / 148 tests passed** |
| `npm run build` | 成功；TaskDetailView chunk 144.30 kB；production bundle |
| `npm run test:e2e` | **27 passed**（3.3m） |
| 生产 bundle grep | 无 Element Plus / Mock / E2E 夹具字符串 |

历史基线 85/15 未被删除、跳过或弱化；本轮分别增长到 148/27。

---

## O. 后端完整回归结果

| 命令 | 实际结果 |
|---|---|
| `uv run pytest -q` | **652 passed, 2 warnings in 240.63s**，退出码 0 |
| `uv run ruff check app tests migrations scripts` | All checks passed |
| `uv run ruff format --check app tests migrations scripts` | 200 files already formatted |
| `uv run mypy app` | Success: no issues found in 123 source files |
| `uv lock --check` | Resolved 102 packages |
| `uv run alembic heads` | `0003_runtime_domain (head)` |
| `git status --short -- backend` | 空 |

后端生产代码、Python 依赖、数据库 Migration 与公开契约均未修改。

---

## P. 真实 Runtime + FakeProvider 执行验收证据

独立环境：

- `tests/e2e/runtime_app.py` 启动临时 pgserver PostgreSQL + Alembic + 最小 Redis。
- `TASKFORGE_RUNTIME_ENABLED=true`、`CHECKPOINT_ENABLED=true`、
  `CHECKPOINT_SETUP_ON_STARTUP=true`、`QWEN_ENABLED=false`、限流关闭。
- 真实 `GraphExecutionHandler`、真实 `ToolRegistry`（calculator）、真实
  `FinalizationService`、真实 PostgreSQL Checkpoint；仅 Provider 为确定性替身。
- 未调用千问，未修改生产代码适配测试。

验收链路（`runtime.spec.ts`）：

1. 真实用户通过 `POST /api/v1/tasks` 创建任务，目标为
   “使用 calculator 计算 (128 * 36) + 579”。
2. 真实 Coordinator 领取 Run，真实图生成计划并执行 calculator。
3. 真实语义验证器（确定性 Provider 依据持久化证据返回）通过。
4. Task/Run 进入 completed；最终回答包含 **5187**。
5. `GET /runs/{id}` 返回真实 `token_usage`（本次 240 / 60 / 300）。
6. Step 为 completed、step_type=tool。
7. ToolCall 为 calculator、completed，输入为 `(128 * 36) + 579`。
8. ToolResult 为 succeeded，输出 `value = 5187`。
9. 前端 5174 通过 REST 展示：已完成、步骤、calculator、5187、Token、最终回答。
10. 浏览器无未处理 pageerror；截图 `runtime-execution-light.png`。

结果为 **1 passed（最终回归 7.9s）**。该用例不依赖 seed 伪造 completed。

---

## P-1. 真实 Qwen Provider 全链路验收（2026-11-29，人工验收补充）

> **与 P 节严格区分**：P 节是 **真实 Runtime + FakeProvider（确定性替身）** 验收，
> Token Usage 为 **240 / 60 / 300**；本节是 **真实 Qwen Provider（`qwen3.7-plus`）**
> 验收，Token Usage 为 **2130 / 679 / 2809**。两组 Token 来自不同 Run、不同 Provider，
> 不得合并、替代或互相引用。

### P-1.1 本地启用方式

- 仅在本地未跟踪文件 `backend/.env` 追加：
  `TASKFORGE_RUNTIME_ENABLED=true`、`TASKFORGE_RECOVERY_ENABLED=true`。
- 未修改 `backend/app/core/config.py`、`.env.example`、`deploy/` 或任何生产默认值；
  生产/仓库默认仍为 `false`。
- `Settings` 的 `env_file=(".env", "../.env")` 相对工作目录解析，因此必须在 `backend/`
  目录启动，`backend/.env` 才会生效。
- Windows 正式启动命令（psycopg 异步需要 Selector 事件循环）：

  ```powershell
  cd backend
  uv run python -m app.agent.checkpoint_cli check
  uv run python -m app.run
  ```

- Linux 生产/开发仍使用标准 `uvicorn app.main:app`；`app.run` 只负责 Windows
  事件循环策略，不改变服务实现。

### P-1.2 启动门禁（本次全部通过）

| 门禁 | 变量 / 条件 | 本次结果 |
|---|---|---|
| Runtime 开关 | `TASKFORGE_RUNTIME_ENABLED=true` | 通过；启动日志 `runtime_enabled: true` |
| Recovery | `TASKFORGE_RECOVERY_ENABLED=true`（正式 Runtime 亦会自动附加） | 通过；`tf-recovery` 启动 |
| Checkpoint 开关 | `TASKFORGE_CHECKPOINT_ENABLED=true`（默认） | 通过 |
| Checkpoint Schema | `checkpoints` / `checkpoint_blobs` / `checkpoint_writes` / `checkpoint_migrations` | `checkpoint_cli check: ok` |
| Provider 就绪 | `TASKFORGE_QWEN_ENABLED=true`、`openai_compatible` Adapter 已注册、Base URL / Chat Path / Model / Tool Calling 已配置、API Key 非空 | `provider_configuration_status.ready=True`，`missing=()` |
| 依赖就绪 | `GET /health/ready` | `postgres: ok`、`redis: ok`、`checkpoint: ok` |

门禁实现位置：`backend/app/agent/runtime_factory.py`（`build_runtime_components`）与
`backend/app/main.py`（`runtime_enabled` 为 false 时不创建 Coordinator/Dispatcher）。
本次未使用 FakeProvider，未绕过任何门禁。

### P-1.3 真实执行与持久化证据

| 项目 | 实际值 |
|---|---|
| 模型 | `qwen3.7-plus`（真实外部调用） |
| 测试账号 | `qwen-accept-1795955726@example.com`（独立本地一次性账号） |
| Task | `b785d025-e936-4985-9040-c41a5db10e2d`，`completed` |
| 任务目标 | 「请使用 calculator 工具计算 (128 * 36) + 579，验证计算结果，并给出最终回答。」 |
| Run | `c9292a00-1d02-4f0f-b123-d60a7fa0c711`，`run_number=1`，`completed` |
| Dispatcher 领取 | `lease_generation=1`；完成后 `execution_owner=NULL` |
| 真实模型调用次数 | **2**（`token_usage.calls_with_usage=2`，两次均上报 usage） |
| 工具调用次数 | **1**（`calculator`） |
| 输入 Token | **2130** |
| 输出 Token | **679** |
| 总 Token | **2809** |
| Calculator 输入 / 结果 | `(128 * 36) + 579` → **5187** |

数据库持久化（直接查询 PostgreSQL，不依赖前端）：

| 实体 | 行数 / 内容 |
|---|---|
| Task | 1；`status=completed`，`completed_at=2026-11-29 12:35:43Z`，`final_answer` 非空 |
| ExecutionRun | 1；`status=completed`，`lease_generation=1`，`token_usage.total_tokens=2809` |
| ExecutionStep | 2；`step_type=tool`「计算算术表达式 (128 * 36) + 579」、`step_type=reasoning`「验证结果并生成最终回答」，均 `completed` |
| ToolCall | 1；`calculator`、`completed`、`risk_level=low`、输入 `{"expression":"(128 * 36) + 579"}` |
| ToolResult | 1；`outcome=succeeded`，输出 `{"value":5187,"display":"5187","precision":"exact_integer",...}` |

Run 状态迁移为 `pending → running → completed`；执行期间由真实 Dispatcher 领取，
未通过测试脚本伪造状态或直接写终态。

### P-1.4 真实浏览器验收

- 前端 Vite dev server `http://127.0.0.1:5173` 代理 `http://127.0.0.1:8000`。
- 使用 Playwright（Chromium）真实登录并打开 `/tasks/b785d025-e936-4985-9040-c41a5db10e2d`。
- 由于 access/refresh Token 只存内存，验收采用“先访问受保护 URL → 登录后由 Router
  客户端跳转”的方式，避免整页刷新造成会话丢失；未向 localStorage/sessionStorage 写入 Token。
- 断言结果：任务目标、`已完成`、`calculator`、结果 `5187`、最终回答、两条步骤名称、
  Run 级总 Token `2809` 全部可见；`tokenTotal=2809`。
- 浏览器 `pageerror` 与 `console.error` 均为 **0**。
- 截图归档前已做敏感信息检查：画面仅包含一次性测试账号邮箱
  （`qwen-accept-…@example.com`）、昵称、Task/Run/Step/ToolCall ID、Token 与执行数据；
  不含密码、JWT/Refresh Token、`Authorization` 头、Cookie 或 API Key。
- 截图：`docs/screenshots/04-c-2/real-qwen-execution-light.png`
  （SHA-256 `221c4d3375267f2eee85654532242321fd2081db3fa192ecfdb67e1a66a61291`）。

### P-1.5 历史 pending 任务处理路径（如实记录）

启用 Runtime 前，开发库存在一条 2026-11-25 创建的旧 `pending` 任务：

- Task `e760001c-7fd0-480d-8aeb-dfc2a5ed20d5`，目标「测试 TaskForge AI 的任务创建与持久化流程」
- Run `4f540803-d039-4503-b493-c1e5e4169d02`

为避免 Dispatcher 启动后自动领取它、使本轮不再是“一次有界”验收，已先取消该任务。
实际路径是**在一次性脚本中直接调用应用层 `TaskService.cancel()`**（与 Owner 作用域、
条件更新、Run 终态与 TaskEvent 写入逻辑一致），**不是通过公开 HTTP Cancel API**，
也未伪造用户 Token 或绕过 Service。取消后核验：Task `cancelled`、Run `cancelled`；
未删除任何记录。

### P-1.6 安全边界与限制

- 未读取、输出、复制 `TASKFORGE_QWEN_API_KEY` 的值；仅由应用从 `.env` 加载并确认非空。
- 未使用 FakeProvider 冒充真实模型；未修改冻结架构、公开 API、数据库 Schema、Migration。
- `backend/.env` 受 `.gitignore` 忽略（`.gitignore:25` 的 `.env` 规则），未进入暂存区。
- 本轮只执行文档、截图归档与只读检查；未再次调用千问，未执行 Git 写操作。
- **产品体验限制（暂不修改）**：真实 Runtime 的 `final_answer` 仍是 `finalize` 节点产出的
  结构化 JSON 文本（`stage: "03-c-verified"` 等），前端按安全文本渲染，而非生成自然语言
  散文。该限制已在 U 节登记，需后续批次单独决策。
- 历史 Qwen API Key 会话暴露事件继续独立未关闭；本次验收不宣称旧 Key 已撤销或已轮换。

### P-1.7 结论

**真实 Qwen 全链路验收 PASS。** 本地 Runtime 通过 `.env` 启用，Dispatcher 成功领取，
真实 `qwen3.7-plus` 完成 2 次模型调用与 1 次 calculator 调用，Task/Run/Step/ToolCall/
ToolResult/Token/最终回答全部真实持久化，并由真实浏览器完整展示。未进入 04-C-3。

---

## Q. Playwright E2E 结果

```
Running 27 tests using 1 worker
...
27 passed (3.3m)
```

包含 15 个 04-C-1 基线用例、11 个 04-C-2 详情用例、1 个真实 Runtime 用例。
全局 teardown 清理 `tf_e2e_pg_*` 临时集群。

---

## R. 真实页面截图

`docs/screenshots/04-c-2/`：

| 文件 | 来源与内容 |
|---|---|
| `task-detail-light.png` / `task-detail-dark.png` | 隔离夹具；任务详情浅/深色 |
| `multi-version-plan-light.png` | 隔离夹具；展开历史计划版本 |
| `tool-io-light.png` | 隔离夹具；工具输入、失败/成功 attempt 输出 |
| `final-answer-light.png` | 隔离夹具；最终回答 |
| `waiting-approval-light.png` | 隔离夹具；等待审批只读 |
| `task-detail-mobile.png` | 隔离夹具；390px |
| `login-light.png` / `login-dark.png` | 真实登录页浅/深色 |
| `runtime-execution-light.png` | **真实 Runtime + FakeProvider** 执行结果 |
| `real-qwen-execution-light.png` | **真实 Qwen Provider（qwen3.7-plus）** 全链路验收结果（2026-11-29，见 P-1） |

所有截图来自实际运行的前端，不是设计稿；未使用 Mock 数据。04-C-1 截图在完整
E2E 中按既有用例重新生成，因此侧边栏显示当前 04-C-2 状态。

---

## S. 安全与 Mock 隔离检查

- Token 仅存 Pinia 内存；E2E 断言 localStorage 只有 `taskforge.theme`。
- 未实现 HttpOnly Cookie，未修改认证架构。
- Markdown 安全：原始 HTML 转义、危险协议拒绝、图片不加载、无 eval / new Function。
- 只复制后端已公开的 JSON / 最终回答；不恢复脱敏字段。
- 跨用户 Task/Run/Steps 返回后端 404；前端不信任 URL 归属。
- E2E 使用隔离数据库与最小 Redis；未接触业务数据或其他项目资源。
- 04-C-2 E2E 套件未调用真实千问、未读取/输出 `.env`、未提交凭据；另行的真实 Qwen
  验收（P-1）仅由应用加载 `backend/.env`，未读取或输出 API Key 值。
- Mock 仅在 `npm run dev:mock` 的 Vite dev middleware；生产 bundle 已 grep 验证无 Mock。
- 真实 Runtime + FakeProvider 套件单独端口 8001 + Vite 5174，不污染主套件数据。
- 真实 Qwen 验收使用本地开发后端 8000 + Vite 5173，仅创建 1 个一次性任务；启用前已
  取消旧 pending 测试任务，未产生第二条真实模型执行。

---

## T. 项目文档更新

- `AGENTS.md`：04-C-2 交付状态、门禁、语义约束、FakeProvider 与真实 Qwen 执行验收、
  本地 Runtime 启用方式与下一批边界。
- `docs/FRONTEND_DESIGN.md`：v1.2.0；TaskDetail/ExecutionLog/Markdown/Token/轮询/截图。
- `docs/DEVELOPMENT.md`：v1.5.0；执行记录规范、双 E2E 环境、真实 Runtime 验收、
  本地 Runtime 启用、Windows 启动命令与启动门禁。
- `docs/PHASE_02_BATCH_04C2_REPORT.md`：本报告；P-1 节记录 2026-11-29 真实 Qwen 验收。
- `docs/DECISIONS.md`：未新增/修改 ADR；本轮无新的冻结架构决策。

---

## U. 剩余风险与下一批交接

| 风险 | 说明 |
|---|---|
| REST 轮询非实时 | 5 秒轮询有延迟；SSE 属 04-C-3 |
| 审批无法关联 | 审批列表无 task_id 过滤；本批次只显示等待状态，不做记录关联 |
| Runtime 状态缺失 | `/health/ready` 不公开 Runtime 启用状态，仍显示“未提供” |
| Run 历史上限 | 最多加载 10 页（1000 个 Run），超出显示可能不完整 |
| 最终回答格式 | 真实 Runtime 的 `final_answer` 仍为结构化 JSON 文本（`stage: "03-c-verified"` 等），前端按安全文本渲染而非自然语言散文；2026-11-29 真实 Qwen 验收已确认该现象，本轮不修改 |
| 仅 Chromium | 未覆盖 Firefox / WebKit |
| Windows Checkpoint 事件循环 | 测试脚本显式设置 Selector 事件循环；Linux 生产不受影响 |
| 历史凭据事件 | 独立未关闭，继续跟踪 |

04-C-3 前置条件：

1. 用户明确验收 04-C-2（界面、架构与真实执行证据）。
2. SSE 必须继续以 PostgreSQL 为可靠事件源，前端使用 Fetch + ReadableStream 与
   `Last-Event-ID`，不得复用本轮 REST 视图冒充实时流。
3. 审批交互需评估“按任务过滤审批”的契约缺口；不得客户端跨页猜测。
4. 不得修改本轮冻结的 Run 选择、工具关联、Token 与 Markdown 安全语义。

---

## V. 最终结论

**DELIVERED。** 本轮完成 TaskDetail、Run 历史、执行步骤/多计划版本、工具输入输出、
Run 级 Token、最终回答安全渲染、执行日志入口、登录页完善与真实 Runtime 验收；
前端 148 个 Vitest、27 个 Playwright（含 FakeProvider Runtime）全部通过，后端 652 个
测试通过。2026-11-29 追加的真实 Qwen Provider 全链路验收（P-1）亦通过：2 次真实模型
调用、1 次 calculator 调用、Token 2130/679/2809、结果 5187，Task/Run/Step/ToolCall/
ToolResult 均真实持久化并经真实浏览器验证。未进入 04-C-3，未执行 Git 写操作，等待
用户人工验收与手动归档。