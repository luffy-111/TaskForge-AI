# Phase 02 · Batch 04-C-3 报告 — SSE 实时执行、人工审批与体验优化

| 项目 | 内容 |
|---|---|
| 批次 | Phase 02 · Batch 04-C-3 |
| 日期 | 2026-11-29 |
| 范围 | Run 级 SSE、断线续传、SSE/REST 权威同步、审批中心、任务详情 HITL、结构化最终回答、时长与文案优化 |
| 最终状态 | **CLOSED / ARCHIVED — 用户 2026-11-30 确认人工验收通过并正式归档**（原交付状态 DELIVERED 见 Z.4） |
| 后续批次 | Batch 04-D 已于 2026-11-30 获指令进入 04-D-0；后续阶段逐阶段批准 |
| 独立未关闭项 | 历史 Qwen API Key 会话暴露事件继续未关闭，不得宣称已轮换或已关闭 |

---

## A. Git 基线与结束状态

只读检查，无任何 Git 写操作：

| 检查项 | 结果 |
|---|---|
| 开工分支 | `main` |
| 开工 HEAD | `4e5c7e8bb5544042f50985db2e1b3e39d0bbabf3` |
| 开工工作区 | 已存在 Batch 04-C-3 的前端、测试、文档与截图未提交变更 |
| 结束工作区 | 04-C-3 变更继续未提交；用户既有未解释变更未被覆盖 |
| `git status --short -- backend` | 空（后端生产代码、Migration、依赖均未修改） |
| Git 写操作 | 无 add / commit / push / reset / clean / restore / checkout，无历史改写 |
| 截图副作用 | 回归运行会重写 `04-c-1/` 与 `04-c-2/` 下已验收截图；结束后全部从 HEAD 读取原始 blob 恢复为已验收内容（未使用 Git 写命令），本轮证据只保存在 `04-c-3/` |

---

## B. 本轮实际实施范围

1. Run 级 SSE 客户端：Fetch + ReadableStream、Bearer Header、`Last-Event-ID`。
2. 标准 SSE 解析器与传输层：注释、`retry:`、多行 data、CRLF/BOM、跨 chunk、UTF-8、上限。
3. 连接生命周期与代际保护：切换/卸载/退出/终态中止，可见性暂停/恢复。
4. 有界重连：1–15 秒指数退避、最多 6 次；401 单飞刷新、403/404 停止、
   429/503 有界重试、400 游标重置一次。
5. 游标只在成功处理后推进；重放去重；每 Run 游标上限 20、最近事件上限 100。
6. `token_expired` / `connection_expired` / `server_shutdown` / `event_projection_failed` 区分。
7. SSE/REST 权威同步：400 ms 防抖合并、终态最终同步、fallback 5 秒 / calibration 30 秒。
8. 实时 UI：连接状态、真实公开事件面板、跟随开关、pending/waiting 文案、断开≠失败。
9. 审批 Store：列表/详情/任务关联、重复提交保护、409 重新拉取。
10. 审批中心 `/approvals`：四个状态标签页、分页、详情、批准/拒绝二次确认。
11. 任务详情 HITL 卡片：真实工具/风险/到期时间、批准/拒绝、决策后同步。
12. 结构化最终回答：任务结果 / 验证摘要 / 原始 JSON 三层；未知格式回退安全 Markdown。
13. 精度感知时长格式与用户文案精简，工程细节放入 tooltip / 折叠区。
14. Vitest 新增 72 个用例（32 文件 / 220 用例；含归档前审查新增 10 个）、
    Playwright 新增 3 个真实 Runtime 审批用例。
15. 文档、04-D 待办与 13 张 04-C-3 截图。

未实施：新的业务工具、知识库/RAG、MCP、多 Agent、分布式 Runtime、Redis Pub/Sub 替代
PostgreSQL 事件源、WebSocket、HttpOnly Cookie、数据库结构调整、后端生产代码变更。
未调用真实千问，未消耗真实模型额度。

---

## C. 文件与依赖变更

### C.1 依赖

本轮**未新增或升级任何依赖**：前端沿用既有 Vue 3、Pinia、Axios、markdown-it、
lucide、reka-ui、Vitest、Playwright；后端 Python 依赖与 `uv.lock` 未变化。
`npm ci` 包数维持 440。

### C.2 新增源码

| 文件 | 职责 |
|---|---|
| `src/lib/sse/parser.ts` | 标准 SSE 帧解析、缓冲上限、半帧丢弃 |
| `src/lib/sse/transport.ts` | fetch + ReadableStream、Header、状态码、UTF-8 流式解码 |
| `src/stores/runStream.ts` | 连接状态机、游标、去重、退避、终态同步、授权刷新 |
| `src/stores/approvals.ts` | 审批列表/详情、任务关联、决策、409 |
| `src/views/ApprovalsView.vue` | 审批中心页面 |
| `src/components/app/RealtimeStatus.vue` | 实时连接状态条 |
| `src/components/app/RealtimeEvents.vue` | 公开实时事件面板与跟随开关 |
| `src/components/app/TaskApprovalCard.vue` | 任务详情 HITL 审批卡片 |
| `src/components/app/ApprovalDecisionDialog.vue` | 批准/拒绝二次确认 |
| `src/components/app/StructuredFinalAnswer.vue` | 结构化最终回答三层展示 |
| `src/lib/finalAnswer.ts` | 结构化回答识别、校验、状态映射 |

### C.3 修改源码

`src/views/TaskDetailView.vue`（实时状态、审批卡片、事件面板、生命周期）、
`src/components/app/FinalAnswerCard.vue`（结构化/回退渲染）、
`src/components/app/ExecutionTimeline.vue`（精度时长与文案）、
`src/components/app/ToolCallsPanel.vue`（文案与 tooltip）、
`src/views/ExecutionLogView.vue`（文案）、`src/views/HomeView.vue`（能力说明）、
`src/components/app/SidebarNav.vue`（批次标识）、`src/router/index.ts`（`/approvals`）、
`src/lib/labels.ts`（审批与公开事件标签）、`src/lib/format.ts`（精度感知时长）、
`src/stores/taskDetail.ts`（`syncLive`、实时模式、fallback/calibration 轮询）、
`src/api/client.ts`（导出 `API_BASE_URL` 供 SSE transport 使用）。

### C.4 测试与夹具

新增：`tests/unit/{sse-parser,sse-transport,run-stream-store,approvals-store,
final-answer,duration-format}.spec.ts`、
`tests/components/{structured-final-answer,realtime-events}.spec.ts`、
`tests/fixtures/structured-answer.ts`、`tests/e2e/runtime-approval.spec.ts`。
修改：`tests/components/task-detail-view.spec.ts`、`tests/e2e/{app,task-detail,runtime}.spec.ts`、
`tests/e2e/{run_backend,runtime_app}.py`、`playwright.config.ts`（隔离端口 8100/8101/
5273/5274）。

### C.5 后端

`git status --short -- backend` 为空。无生产 API、Schema、Migration、依赖或 Runtime
代码变更；测试专用审批工具只存在于 E2E 装配。

---

## D. API 契约核对（以实际代码为准）

| 契约 | 实际实现 | 前端处理 |
|---|---|---|
| SSE | `GET /api/v1/runs/{run_id}/stream` | 仅当前选中非终态 Run；Bearer Header |
| `Last-Event-ID` | 正则 `^[0-9]{1,10}$`，上限 2,147,483,647 | 只在游标 > 0 时发送；相同上限校验 |
| 事件 ID | Run 级 `sequence_number`，**允许不连续** | 只要求单调递增；不要求连续 |
| 公开事件 | `PUBLIC_EVENT_TYPES` 白名单 | 未知事件安全忽略，不生成实体 |
| 终态事件 | task_completed / failed / cancelled | 收到后停止连接并做最终 REST 同步 |
| 注释 | heartbeat / token_expired / connection_expired / server_shutdown | 分别处理；EOF 不当任务结束 |
| 投影失败 | `error` 事件 `event_projection_failed` | `projection_error`，停止并切换 REST |
| 审批列表 | `GET /approvals?status&page&page_size`，**无 task/run 过滤** | 仅 SSE id 校验或限定页扫描，按 `task_id` 关联 |
| 审批 DTO | `task_id` 有，`run_id` **无** | 不声称审批属于某个 Run |
| 审批决策 | `POST approve/reject`，可选 `{reason}` ≤2000 | 二次确认；不自动提交 |
| 审批冲突 | 同决定幂等 200；已决策/过期 409 | 409 重新拉取并提示 |
| 审批过期 | 服务端先持久化 `expired` 再返回 409 | 展示已过期，不再允许操作 |

结论：**未发现必须扩大后端范围的公开契约缺口**。唯一已知限制是审批列表没有
task/run 过滤参数，前端按 `task_id` 做有界关联并明确“不猜测归属”；未修改后端。

---

## E. SSE 传输与解析

- `fetch` + `ReadableStream`，不使用 `EventSource`；支持 `Authorization: Bearer`。
- 请求头：`Accept: text/event-stream`、`Authorization`、必要时 `Last-Event-ID`；
  `credentials: 'omit'`、`redirect: 'error'`。
- 仅接受 `text/event-stream` 响应；错误响应体读取有上限。
- 解析支持：`id` / `event` / `data` / `retry` / 注释；多行 `data` 以 `\n` 连接；
  LF 与 CRLF；BOM 去除；跨 chunk 分割；UTF-8 多字节跨 chunk。
- 上限：单事件 64 KiB、缓冲区 128 KiB；超限或 EOF 丢弃未完成帧，不产生半截事件。
- 非法 JSON、缺失事件名、非法事件序号：不推进游标、不伪造业务事件，停止并切换 REST。

---

## F. 生命周期与代际保护

- 只允许一个活动连接；切换 Run、任务切换、卸载、退出登录、Token 清空、任务/Run
  终态都会 `AbortController.abort()`。
- 每个连接循环持有代际号；迟到帧/迟到异常不写入当前 Run。
- `document.hidden` 暂停连接并进入 `paused`；恢复可见后从已确认游标重连。
- 历史终态 Run 不建立 SSE，只用 REST；页面不会为同一 Run 重复建立连接。
- 终态事件到达后立即停止，执行最多 4 次、间隔 300 ms 的最终 REST 同步，
  确保 `final_answer`、Token 与工具记录落地。

---

## G. 重连、游标与去重

| 场景 | 行为 |
|---|---|
| 普通 EOF / 网络中断 | 指数退避 1–15 秒，最多 6 次，携带 `Last-Event-ID` |
| `: connection_expired` | 立即重连（服务端连接时限） |
| `: token_expired` | 先刷新 Token，再重连 |
| `: server_shutdown` | 退避至少 5 秒基准后重连 |
| 401 | 单飞刷新一次；失败进入 `auth_expired` |
| 403 / 404 | 停止自动重连并提示无权访问/不存在 |
| 429 / 503 | 有界退避重试 |
| 400（游标非法） | 重置游标一次并重连；再次失败停止 |
| `event_projection_failed` | `projection_error`，停止并切换 REST |
| 重放事件 | `id <= 游标` 直接忽略，不重复生成实体 |

游标仅在事件成功解析并处理后推进；每 Run 游标 Map 上限 20，最近事件内存上限 100，
不使用无界 ID 集合。`retry:` 只调整退避基准，不绕过上限。

---

## H. Token 刷新与连接安全

- SSE 的 401 使用 Auth Store 的单飞刷新；同一连接周期只允许一次。
- access/refresh Token 仍只在内存；未写入 URL、查询参数、存储、日志或错误文案。
- E2E 显式断言：流请求 URL 不含 Token、不含 `access_token`；存在 Bearer Header；
  `Accept` 为 `text/event-stream`。
- 未实现 HttpOnly Cookie，未修改后端认证架构。

---

## I. SSE 与 REST 同步

- **REST 是唯一权威来源**：SSE 只触发 `syncLive()`，不直接写步骤、工具结果、Token、
  最终回答或审批决定。
- 事件合并为 400 ms 防抖；终态事件立即同步。
- `syncLive()` 拉取 Task、Run 首页、选中 Run、步骤/调用/结果首页并按 ID 合并，
  不清空已加载分页；代际计数拒绝旧任务/旧 Run 的迟到响应。
- 轮询模式：SSE 不可用时 5 秒 fallback；SSE `live` 时 30 秒校准；终态停止；
  手动刷新保留；用户选中的历史 Run 不被切回最新。
- 不使用 SSE 计算 Token，不使用 SSE 预览拼装 `final_answer`；最终回答只在 REST
  返回 completed Task 的完整字段后渲染。

---

## J. 实时 UI

- 状态：`connecting / live / reconnecting / paused / unavailable / projection_error /
  auth_expired / ended`；断开只表示连接问题，不表示任务失败。
- `pending` → “等待调度”；`waiting_approval` → “等待人工审批”；不把 pending 描述为执行中。
- “公开实时事件”面板只展示服务端公开投影的真实事件，按 id 去重，默认跟随最新，
  可暂停/恢复跟随；内存上限 100 条；下方明确业务数据仍以 REST 为准。
- 终态后状态条显示“执行已结束，已停止实时连接”，并保留 REST 历史。
- 历史终态 Run 不显示实时事件面板（只走 REST）。

---

## K. 审批 API 与关联规则

- 公开列表没有 task/run 过滤；详情也没有 `run_id`。
- 任务详情优先使用 SSE `approval_requested` 的 `approval_id`，读取详情后校验
  `approval.task_id === Task.id`。
- 没有 SSE id 时，最多扫描 10 页 × 100 条 pending 记录，按 `task_id` 精确匹配；
  截断或未找到时明确提示“不猜测归属”，不显示批准/拒绝按钮。
- 审批中心不展示 Run 归属，不按工具名或时间猜测。
- 审批 `request_data` 仅展示后端公开字段；测试工具的公开投影为 `null` 时如实显示
  “后端未公开可展示的字段”，不恢复脱敏内容。

---

## L. 审批中心

- `/approvals`：待审批 / 已批准 / 已拒绝 / 已过期四个标签页，服务端分页。
- 列表展示标题、状态、风险、`task_id`、创建/到期时间与任务链接。
- 详情对话框展示公开请求内容、风险、到期时间、决策原因；批准与拒绝都必须二次确认。
- 提交中禁用重复提交；409 表示已决策/已过期，重新拉取并提示；404 提示记录不存在。
- 批准成功文案明确“授权成功不代表工具已执行”；拒绝后的状态完全以真实 Runtime 为准。
- 空态显示真实“暂无待审批记录”，不填充演示审批。

---

## M. 任务详情 HITL 集成

- `waiting_approval` 时展示真实审批卡片；卡片显示标题、状态、风险、工具（公开时）、
  公开请求数据、请求/到期时间。
- 批准/拒绝使用同一确认对话框；成功后触发 `syncLive()`，由 SSE/REST 更新后续执行。
- 找不到可可靠关联的审批时，显示“公开审批列表不支持按任务过滤……不猜测归属”，
  并提供前往审批中心与重新检查；不显示虚假记录或按钮。
- 审批决定不会在前端伪造工具执行；恢复后的真实状态来自 Runtime。

---

## N. LangGraph interrupt / resume 真实链路验收

隔离套件使用真实 FastAPI + PostgreSQL + Alembic + Checkpoint + LangGraph 图 +
Tool Registry + ApprovalService + RecoveryService；仅外部模型由确定性 Provider 替代。

批准链：

1. 创建审批计划任务，Run 进入 `waiting_approval`，真实写入 ToolCall 与 Approval。
2. 浏览器通过 SSE 收到 `approval_requested` 与真实 `approval_id`。
3. 审批中心/任务详情显示真实 medium 风险审批；人工点击批准并二次确认。
4. ApprovalService 持久化 `approved`；RecoveryService 恢复被 interrupt 的图。
5. 图重新读取数据库真值后执行 `test_approval_tool`，写入 ToolResult。
6. Task/Run `completed`，最终回答包含 `approved-test-value` 与 `executed: true`；
   前端以结构化三层展示。

拒绝链：

1. 人工拒绝并填写真实备注 `e2e reject`。
2. ApprovalService 持久化 `rejected`。
3. 图恢复后拒绝分支写入失败 ToolResult（`error_type=approval_rejected`），
   ExecutionStep/Task/Run 进入 failed。
4. Task `final_answer` 为 `null`；前端显示“执行失败 / 暂无最终回答”，
   审批中心“已拒绝”标签页展示真实备注。

---

## O. 最终回答优化

- 识别后端 `verification` 结构化 schema（`stage: "03-c-verified"`）时分层渲染：
  1. 任务结果：`answer_basis` 或 `summary` + 已完成步骤与公开工具结果；
  2. 验证摘要：状态、检查项（可展开）、未满足条件、验收条件与说明；
  3. 原始 JSON：默认折叠、可复制原文。
- 不硬编码 calculator、5187 或任何测试值；不编造自然语言总结。
- 未知/非法/缺字段时回退既有安全 Markdown；`html:false`、链接白名单、图片不加载，
  `v-html` 仍只接收 `lib/markdown.ts` 的输出。
- 最终回答始终来自 completed Task 的 `final_answer`，与选中 Run 的 Token 分开展示；
  页脚说明“任务级回答不随选中 Run 变化”。

---

## P. 时长格式与用户文案

- `formatDurationMs`：真实 0 保留 `0 ms`；<1 秒显示毫秒；秒保留 1 位小数；
  分钟/秒、小时/分钟、天/小时；缺失显示 `—`。
- 仅当时间戳具有亚秒精度时才显示毫秒，避免用粗粒度时间伪造毫秒。
- 执行时间轴、任务生命周期、Run 概览统一使用精度感知格式。
- 文案精简：卡片标题下保留一句用户目标，工程解释放入 `title` tooltip 或折叠区；
  实时/历史措辞随连接状态与终态动态变化；不宣称 SSE 是可靠事件源或全局并发语义。

---

## Q. 新增测试覆盖矩阵

### Q.1 Vitest（32 文件 / 220 用例；新增 72）

> 归档前架构审查（`docs/PHASE_02_BATCH_04C3_ARCH_REVIEW.md`）在初审 210 个用例基础上
> 新增 10 个回归用例：手动重试中止旧连接、心跳不重置预算、终态同步有界恢复、
> token_expired 上限、审批缓存清理与竞态、未知提交结果核对、Abort reader 取消等。

| 文件 | 覆盖 |
|---|---|
| `tests/unit/sse-parser.spec.ts`（11） | 多行 data、CRLF、BOM、注释、retry、跨 chunk、上限、半帧 |
| `tests/unit/sse-transport.spec.ts`（8） | Header、游标、内容类型、中止 reader、错误、UTF-8 |
| `tests/unit/run-stream-store.spec.ts`（20） | 状态、去重、退避、401/403/404/400、终态、可见性、有界内存、重试换代、心跳预算、刷新上限 |
| `tests/unit/approvals-store.spec.ts`（12） | 列表/详情/关联/409/重复提交/截断、缓存清理、竞态、未知结果核对 |
| `tests/unit/final-answer.spec.ts`（5） | 结构化识别、非法回退、状态映射 |
| `tests/unit/duration-format.spec.ts`（5） | 0、毫秒、秒、分钟、缺失 |
| `tests/components/structured-final-answer.spec.ts`（6） | 三层、展开、复制、回退 |
| `tests/components/realtime-events.spec.ts`（3） | 真实事件顺序、跟随开关、REST 声明 |
| `tests/components/task-detail-view.spec.ts`（+1 净增） | 活跃任务轮询、终态停止、审批文案、SSE mock |
| `tests/unit/task-detail-store.spec.ts`（+1） | 刷新与在途 SSE 同步的单一飞行锁恢复 |

### Q.2 Playwright（30 用例；新增 3）

- 主套件 26：既有登录/主题/任务/KPI/健康/详情/Run/工具/Token/取消/跨用户/日志/响应式，
  更新 3 条 04-C-3 语义断言（审批中心空态、真实 seed 审批卡片、执行日志文案）。
- 真实 Runtime 4：
  1. SSE live → `connection_expired` → `Last-Event-ID` 重连 → 去重 → 审批批准 →
     Recovery 恢复 → completed → 结构化最终回答；跨用户 404、匿名 401/403。
  2. 真实拒绝 → Task/Run failed、ToolResult `approval_rejected`、审批中心已拒绝。
  3. 慢速执行中 `live` + 真实事件面板 → 终态 `ended`；Token 不在 URL、Header 安全。
  4. FakeProvider calculator 全链路（沿用 04-C-2 回归）。

---

## R. 前端完整回归

| 命令 | 结果 |
|---|---|
| `npm run type-check` | 通过 |
| `npm run lint` | 通过（0 warning） |
| `npm run format:check` | 通过 |
| `npm run test` | **32 files / 220 passed** |
| `npm run build` | 通过 |
| `npm run test:e2e` | **30 passed**（主套件 26 + 真实 Runtime 4） |
| 生产 bundle | 无 Element Plus / Mock / 演示数据 |

---

## S. 后端完整回归

| 命令 | 结果 |
|---|---|
| `uv run pytest -q` | **652 passed** |
| `uv run ruff check app tests migrations scripts` | 通过（200 files） |
| `uv run ruff format --check ...` | 200 files already formatted |
| `uv run mypy app` | 通过（123 source files） |
| `uv lock --check` | 102 packages，未变化 |
| `uv run alembic heads` | `0003_runtime_domain (head)` |

后端生产代码、Migration、依赖均未修改；652 基线未被削弱。

---

## T. 真实 Runtime + FakeProvider SSE 验收

- 隔离后端 8101、前端 5274，真实 PostgreSQL（pgserver 临时集群）+ Alembic +
  Checkpoint + Runtime + Recovery + 真实 Tool Registry（仅测试装配追加审批工具）。
- Runtime 设置：`runtime_enabled=True`、`checkpoint_enabled=True`、
  `recovery_enabled=True`、`qwen_enabled=False`；未读取真实 API Key。
- 真实任务执行到 `waiting_approval`，SSE 事件 #1 task_started、#5 plan_created、
  #6 step_started、#7 approval_requested；ID 不连续属正常。
- 批准后恢复至 completed；Token 为 FakeProvider 的 **240 / 60 / 300**
  （两次模型调用：规划 120/30，验证 120/30），与 04-C-2 FakeProvider 及真实 Qwen
  证据链相互独立。

---

## U. 批准链验收证据

| 证据 | 结果 |
|---|---|
| Approval | `test_approval_tool`，medium risk，pending → approved |
| Task / Run | completed / completed |
| ExecutionStep | completed |
| ToolCall | completed，`test_approval_tool` |
| ToolResult | succeeded；最终回答含 `approved-test-value`、`executed: true` |
| 最终回答 | 结构化三层：任务结果、验证通过、原始 JSON |
| 前端 | 审批卡片 → 确认 → 恢复 → completed；无 pageerror/console.error |

公开 REST 投影对未知测试工具返回 `null` 输入/输出（生产白名单不认识该工具）；
最终回答仍包含图状态中的真实工具输出。未修改生产白名单掩盖该限制。

---

## V. 拒绝链验收证据

| 证据 | 结果 |
|---|---|
| Approval | pending → rejected，`decision_reason = "e2e reject"` |
| Task / Run | failed / failed |
| ToolResult | failed，`error_type = approval_rejected` |
| 其他结果 | 无 succeeded |
| Task.final_answer | `null` |
| 前端 | 显示执行失败与“暂无最终回答”；审批中心已拒绝标签页展示真实备注 |

---

## W. 断线重连验收

- 测试后端设置 `sse_max_connection_seconds=6`，服务端主动发送 `: connection_expired`
  并关闭连接（不使用浏览器离线模拟，因为已建立的流不会被 `setOffline` 中断）。
- 客户端进入 `reconnecting`/`unavailable`，随后携带 `Last-Event-ID > 0` 重连；
  重连请求存在且游标有效；恢复 `live`。
- 重放事件被去重：工具调用 DOM 的 `data-tool-call-id` 无重复；事件面板 id 无重复。
- 断线期间任务状态不被误判为失败；最终仍以 REST 终态为准。

---

## X. 截图证据

`docs/screenshots/04-c-3/`（13 张，均来自实际运行前端）：

| 文件 | 内容 |
|---|---|
| `realtime-running-light.png` | 慢速执行中的 live 状态 |
| `realtime-reconnecting-light.png` | 服务端连接到期后的重连状态 |
| `waiting-approval-light.png` | 实时事件面板 + 真实审批卡片 |
| `approval-confirm-light.png` | 批准二次确认 |
| `approval-reject-confirm-light.png` | 拒绝二次确认与备注 |
| `approval-detail-light.png` | 审批中心详情 |
| `approvals-list-light.png` | 待审批列表 |
| `approvals-rejected-light.png` | 已拒绝标签页 |
| `approval-resumed-light.png` | 批准后恢复并 completed |
| `approval-rejected-light.png` | 拒绝后 failed、无最终回答 |
| `final-answer-structured-light.png` | 结构化最终回答（展开 JSON） |
| `task-detail-dark.png` | 深色任务详情 |
| `task-detail-mobile.png` | 390px 任务详情 |

fullPage 截图前先回到顶部并等待瞬时 toast 消失；对话框使用视口截图，避免 fixed
侧边栏/对话框在滚动位置被重复绘制。截图中账号均为一次性测试账号，不含密码、
Token 或 API Key。

---

## Y. 安全与测试隔离

- 未读取/输出真实 API Key；未调用真实千问；未消耗真实模型额度。
- `backend/.env` 未被覆盖或暂存；本地真实 Runtime 启用配置保持不变。
- E2E 使用专用端口 8100/8101/5273/5274，不接触 8000/5173 的本地服务与业务库。
- 每个测试注册独立用户；pgserver 临时集群由 teardown 清理；不污染业务数据库。
- 不停止其他项目的 PostgreSQL、MySQL、Redis 或 Docker 容器。
- Token 只在内存与请求 Header；localStorage 仍只有 `taskforge.theme`。
- 测试专用审批工具只在隔离装配注册，生产 Tool Registry 未变化。
- 不宣称旧暴露 API Key 已撤销；该事件继续独立未关闭。

---

## Z. 文档、04-D 待办、风险与结论

### Z.1 文档更新

- `AGENTS.md`：04-C-3 状态、门禁、SSE/审批冻结语义与下一批边界。
- `docs/FRONTEND_DESIGN.md`：v1.3.0；SSE 客户端、审批、结构化回答、时长与截图。
- `docs/DEVELOPMENT.md`：v1.6.0；SSE/审批规范、隔离端口、测试要求。
- `docs/DECISIONS.md`：未新增/修改 ADR；本轮无新的冻结架构决策。
- `docs/PHASE_02_BATCH_04C3_ARCH_REVIEW.md`：归档前最终架构、安全与并发一致性审查；
  记录 6 个 P1、8 个 P2 的根因、修复与回归结果。
- 本报告。

### Z.2 Batch 04-D 待办

1. 全站视觉一致性精修与设计令牌审查。
2. 最终回答在真实 Qwen、失败、取消、多工具、超长内容等场景的兼容性。
3. SSE 长时运行稳定性（心跳、连接轮换、长时间断网、移动端切后台）。
4. 真实 Qwen 多场景验收（工具、审批、拒绝、失败、重规划），严格预算控制。
5. 任务失败/恢复、取消与审批并发冲突的边界验证。
6. 模型预算、API Key 管理与历史凭据事件收口。
7. 测试账号与临时数据清理策略。
8. 演示流程与运行文档（含 Windows 启动、故障排查）。
9. 恢复技术成果并准备生产部署前置检查。
10. 审批列表按任务过滤的契约评估（需用户批准后才可改后端）。

### Z.3 剩余风险

| 风险 | 说明 |
|---|---|
| 审批关联为有界扫描 | 无 task/run 过滤；超过 1000 条 pending 时可能找不到，界面如实提示 |
| 测试工具公开投影为空 | 生产白名单不认识测试工具；REST 输入/输出为 `null`，最终回答仍真实 |
| SSE 事件非连续 | ID 不连续是设计；只按单调递增去重，不能假设逐条连续 |
| 浏览器覆盖 | 仅 Chromium；未覆盖 Firefox/WebKit |
| 真实 Qwen 未复测 | 本轮按约束未调用真实模型；04-C-2 的真实 Qwen 证据仍是独立基线 |
| 历史凭据事件 | 继续未关闭，未宣称已轮换 |
| 截图工具副作用 | 回归会重写 04-C-1/04-C-2 已验收截图；已全部恢复为 HEAD 内容，后续批次应显式指定输出目录 |

### Z.4 结论

**DELIVERED。** 本轮完成 Run 级 SSE 客户端、断线续传与去重、SSE/REST 权威同步、
审批中心与任务详情 HITL、真实 interrupt/resume 批准与拒绝链、结构化最终回答、
精度感知时长与文案优化；前端 220 个 Vitest、30 个 Playwright（含 4 个真实
Runtime/FakeProvider）与后端 652 个测试全部通过。未修改后端生产代码，未调用真实
千问，未执行 Git 写操作。等待用户人工验收、架构审查与手动归档；未进入 04-D。

---

## AA. 正式验收记录（2026-11-30）

| 项目 | 内容 |
|---|---|
| 人工验收 | **通过**（用户确认） |
| 验收日期 | 2026-11-30 |
| 架构审查 | **APPROVED**（2026-11-29；6 个 P1、8 个 P2 已修复） |
| 归档状态 | **用户已验收并正式归档** |
| 归档提交 | `61ce6c2dc0bc5a842defebef3a701b492683eb79`（04-C-3 提交） |
| 本轮新增测试 | 无；沿用 2026-11-29 的 220 Vitest / 30 Playwright / 652 pytest 证据 |
| 安全事件 | 历史 Qwen API Key 会话暴露事件仍独立未关闭，本次验收不宣称已轮换 |

说明：

- 本节仅追加正式验收事实，不修改上方交付范围、测试数字、技术证据与 Z.4 的
  DELIVERED 历史结论。
- 04-D-0 文档治理的只读审查与交付报告分别为
  `docs/PHASE_02_BATCH_04D0_READONLY_REPORT.md` 与
  `docs/PHASE_02_BATCH_04D0_REPORT.md`。
- 本验收记录不推断 04-A、04-B、04-C-1、04-C-1.1、04-C-2 的最终归档状态；这些批次的
  历史口径仍以各自报告与用户后续确认为准。