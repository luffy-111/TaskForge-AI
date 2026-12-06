# Phase 03-C Batch D 实施报告

**批次**：Phase 03-C / Batch C-D（数据删除、保留策略与历史执行治理）
**日期**：2026-12-06
**状态**：C-D = ARCHIVE_READY（独立复核 PASS_WITH_NO_P0_P1；P2-01 已修复；
未 CLOSED，等待用户授权归档）
**Git**：基线 `main` / `8cac488d0231445bdb2e76f57157f4da4e06fbdc`；本轮未执行 Git 写操作。

---

## A. Git 基线与变更清单

基线：`main` / `8cac488d0231445bdb2e76f57157f4da4e06fbdc`；Phase 03-A/03-B 与
C-0/C-A/C-B/C-C 均已归档；最新 Migration 为 `0006_account_job_claim`。

本轮新增/修改（以工作区实际文件为准）：

**新增**
- `backend/migrations/versions/0007_data_retention.py`
- `backend/app/services/retention.py`
- `backend/tests/api/test_delete_api.py`
- `backend/tests/integration/test_retention_db.py`
- `backend/tests/integration/test_retention_cli.py`
- `backend/tests/integration/test_migration_0007.py`
- `frontend/src/components/app/ConversationManageDialog.vue`
- `frontend/tests/components/conversation-manage-dialog.spec.ts`
- `docs/PHASE_03_C_BATCH_D_REPORT.md`

**修改**
- 删除 API/服务：`app/services/task.py`、`conversation.py`；`app/repositories/task.py`、
  `conversation.py`；`app/api/tasks.py`、`conversations.py`；`app/core/exceptions.py`
  （`40905 TASK_DELETED`）。
- 保留：`app/models/execution_run.py`、`app/services/event_query.py`、
  `app/services/sse.py`、`app/api/runs.py`、`app/schemas/run.py`、
  `app/agent/checkpoint.py`、`app/cli/maintenance.py`。
- 测试：`tests/api/test_runs_api.py`、`test_openapi_batch04a.py`、`test_sse_api.py`；
  `frontend` 任务列表/详情/SSE/Tool 面板及对应 Vitest、Playwright。

---

## B. Conversation / Task 删除契约

### Conversation

`DELETE /api/v1/conversations/{conversation_id}` → **204 无正文**。

- 仅本人；不存在或不属于当前用户 → 既有 404。
- 重复删除已删除会话 → 204（幂等）。
- 存在 `pending/running/waiting_approval` Task → `409/40902`，不隐式取消
  Runtime。
- 写 `deleted_at`，不物理删除会话/消息/任务。
- 已删除会话从列表、详情、消息查询隐藏，不能创建新 Task。
- 会话数量计数按 `deleted_at IS NULL`，删除后真实释放配额。
- 关联非删除 Task 仍可独立访问；删除会话不级联删除历史 Task。

### Task

`DELETE /api/v1/tasks/{task_id}` → **204 无正文**。

- 仅 `completed/failed/cancelled` 可删除。
- `pending/running/waiting_approval` → `409/40902`。
- 重复删除 → 204；跨用户/不存在 → 404。
- 只写 `deleted_at`/`updated_at`/version；不改变已提交终态，不写取消事件，
  不删除 Task/Run/Event/Tool/Approval/Checkpoint，不重新执行。

---

## C. 资源可见性与幂等保护

已删除 Task 在以下路径全部隐藏（复用 Task 归属与 `deleted_at` 条件）：

- Task 列表/详情；
- Run 列表/详情；
- Execution Steps；
- Tool Calls / Tool Results；
- Approval 列表/详情/决策（决策条件含 `Task.deleted_at IS NULL`）；
- SSE 初始鉴权与轮询；
- 以 Run ID、Approval ID 或子资源 ID 的直接访问都会先解析 Task 归属并拒绝。

Conversation 软删除后消息不可读取；Task 软删除不修改 Conversation 中已有消息。

幂等键：

- 保留 `(user_id, idempotency_key)` 唯一约束；软删除不释放键。
- 同 Key、同 fingerprint、原 Task 未删除 → 既有 `201`/重放。
- 同 Key、同 fingerprint、原 Task 已删除 → **`409/40905 TASK_DELETED`**，
  不返回已删除正文。
- 同 Key、不同 fingerprint → 仍 `40904`。
- 不创建第二组 Task/Run/USER Message；无 Tombstone 表，无硬删除。

---

## D. 前端删除功能

- Task 列表：终态任务显示“删除”，活动任务只显示“取消”；确认对话框提示
  “删除后从列表与详情隐藏，执行记录仍保留”。成功后刷新权威列表；失败保留行。
- Task 详情：终态任务显示“删除任务”；成功后停止 SSE/轮询、跳回任务列表并
  Toast；失败保留详情并显示原因。
- 会话管理：Task 列表页新增“管理会话”对话框；列出当前账户最近 100 个会话，
  删除需二次确认；活动任务冲突显示后端错误；成功后刷新列表。
- 文案避免“永久清除数据库”；明确历史执行证据保留。
- 单飞：Task 列表 `deletingId`、Task 详情 `deleting`、会话 `deletingId` 阻止重复
  提交；网络失败不摘除本地资源，重新拉取权威状态。
- `history_expired` 新增状态与中文提示；清空事件缓存、停止重连、REST 同步。
- Tool 面板按 `tool_history_status` 区分：从未调用 / 部分清理 / 全部清理 /
  因审批保留；不会把已清理显示为“从未调用工具”。

---

## E. Task Events 保留与清理

- 固定保留期：终态后 **90 天**。
- 资格：Run 与 Task 均终态、Run `completed_at <= cutoff`、租约已释放；
  活动/可恢复 Run 永不清理。
- 每 Run 一个短事务：锁定 Run 行、复检资格、先设
  `event_history_floor = last_event_sequence + 1`，再删除该 Run 的 `task_events`，
  同一事务提交。
- 不重置 `last_event_sequence`，不删除 Task/Run 核心记录、最终答案或终态事件之外
  的业务结果；不伪造终态事件。
- Dry Run 不删除；批大小/批数有界；并发消费者使用 `FOR UPDATE SKIP LOCKED`。
- Task/Run 终态不一致时资格不满足，计入跳过。

---

## F. Tool Logs 保留与 Approval 保护

- 固定保留期：终态后 **90 天**。
- 只处理终态 Run；活动/等待审批/仍可恢复的 Run 不清理。
- 仍被 `approvals.tool_call_id` 引用的 ToolCall **不删除**，其 ToolResult 一并保留；
  不删除 Approval、不修改 FK、不伪造关联。
- 删除其余 ToolCall 时由 FK `ON DELETE CASCADE` 删除对应 ToolResult。
- Run 记录清理元数据：`tool_logs_cleared_at`、`tool_logs_cleared_count`、
  `tool_logs_retained_count`。
- Run 详情返回 `tool_history_status`：
  - `available`：未清理（含原本无工具调用）；
  - `partial`：部分清理且有审批保留；
  - `cleared`：全部清理；
  - `retained`：未删除、因审批依赖保留。
- 实际可清理范围小于 90 天目标时，通过 retained 计数和报告如实记录。

---

## G. SSE 历史过期协议

- `execution_runs.event_history_floor INTEGER NOT NULL DEFAULT 0`。
- 清理后 floor = `last_event_sequence + 1`；SSE `StreamAccess` 读取该值。
- 初次连接或重连时若 `floor > 0`：
  - 返回 `event: history_expired`、`data: {"floor": n}`；
  - 无 `id`，不伪造 `task_completed/task_failed/task_cancelled`；
  - 正常关闭并释放用户/全局连接配额。
- `Last-Event-ID == floor` 不再按越界 400 拒绝；明确按历史过期结束。
- 无游标、低于 floor、等于 floor 的行为一致：有限关闭，前端停止重连并 REST 回退。
- 正常 Run（floor=0）保持既有重放、游标推进、终态关闭与配额释放语义。

---

## H. Checkpoint 清理与恢复机制

- 使用官方 `AsyncPostgresSaver.adelete_thread(thread_id)`；不直接删除 LangGraph
  内部表，不通过执行侧 `FencedAsyncPostgresSaver` 删除。
- `CheckpointManager.delete_thread` 仅供受信任维护 CLI；执行侧 fence 限制保留。
- 资格：Run/Task 终态、`completed_at <= now-30d`、租约已释放、无活动执行、
  `thread_id` 非空；以 `execution_runs` 为 manifest。
- 删除成功后写 `checkpoint_deleted_at`；业务 DB 与 Checkpoint 非同一事务：
  - 删除成功、标记失败 → 下次重试官方删除（幂等）并补标记；
  - 删除异常 → 下次重试；
  - 重复删除同一 thread 不报错。
- 不在业务数据库长事务中执行 Checkpoint 删除；删除前短事务复检并释放锁。
- 不清理 Activity/Recovery 可用 Run；孤儿 Checkpoint 不扫描、不自动删除。

---

## I. 事务锁序与并发证据

- Conversation 删除：`User FOR UPDATE -> Conversation FOR UPDATE -> 活动 Task COUNT`。
- Task 创建：全局 Advisory -> `User` 行锁 -> `Conversation FOR SHARE` -> Task/Run/
  Message；与 Conversation 删除串行化，删除提交后等待中的创建观察到
  `deleted_at` 并返回 404。
- Task 删除：`Task FOR UPDATE`，仅终态；不取得 User 反向锁。
- 清理：单 Run 短事务，`Run FOR UPDATE SKIP LOCKED`，批间释放；不持 Run 锁等待
  Checkpoint 连接。
- 真实测试覆盖：删除与 Task 创建并发、删除与 Finalization 并发（Finalization 持
  User SHARE 完成后删除成功）、多清理消费者、Checkpoint 删除失败重试、
  重复删除、活动/近期资源保留。

---

## J. Schema / Migration

`0007_data_retention`（`0006_account_job_claim` 之后）新增：

- `execution_runs.event_history_floor INT NOT NULL DEFAULT 0` +
  `ck_execution_runs_event_history_floor`；
- `execution_runs.checkpoint_deleted_at TIMESTAMPTZ NULL`；
- `execution_runs.tool_logs_cleared_at TIMESTAMPTZ NULL`；
- `tool_logs_cleared_count` / `tool_logs_retained_count INT NOT NULL DEFAULT 0`
  + `ck_execution_runs_tool_history_counts`；
- 部分索引 `idx_execution_runs_terminal_completed(completed_at) WHERE status IN
  ('completed','failed','cancelled')`。

升级/降级均在隔离 PostgreSQL 用 Alembic 子进程验证；降级只删除 0007 列/索引/
约束，不删除 Task/Run/事件/工具/Checkpoint 数据。`alembic check` 通过。

---

## K. 维护 CLI

`app.cli.maintenance` 新增：

```text
maintenance retention events [--apply] [--batch-size N] [--max-batches N]
maintenance retention tool-logs [--apply] [--batch-size N] [--max-batches N]
maintenance retention checkpoints [--apply] [--batch-size N] [--max-batches N]
```

- 默认 Dry Run；显式 `--apply` 才删除。
- 固定最短保留期（事件/工具 90 天、Checkpoint 30 天），无任意 cutoff 绕过。
- 批大小 1–1000、批数 1–100；Checkpoint 默认批 50；超时 300 秒。
- 输出 scanned / eligible / deleted / deleted_rows / skipped / failed / has_more；
  不输出消息、工具请求/结果、Checkpoint 内容或凭据。
- 幂等、可重试；Dry Run 与 Apply 使用同一资格条件。
- 不配置生产定时器；调度留给 C-E。

---

## L. 真实 PostgreSQL 与 Checkpoint 专项测试

- 软删除 API：正常/重复/跨用户/活动拒绝/子资源不可见/配额释放/
  已删除会话禁止创建 Task/40905/40904/无重复 Task-Run-Message。
- 并发：Conversation 删除与 Task 创建；Conversation 删除等待 Finalization 完成。
- 事件保留：90 天边界、floor 推进、核心记录保留、Dry Run、并发消费者。
- 工具保留：普通调用删除、Approval 引用保留、partial/retained/cleared 计数、
  重复执行 no-op。
- Checkpoint：官方 `adelete_thread` 真实删除、活动/近期保留、失败重试、
  幂等删除、业务标记。
- SSE：history_expired 三种游标、无伪造终态、有限关闭、配额释放。
- Migration：0006→0007 升级、默认值/索引/约束、降级保留业务行、`alembic check`。

---

## M. 前后端联合验收

- 后端隔离 FastAPI + PostgreSQL API 测试验证真实删除/保留契约。
- Playwright 使用隔离 FastAPI/PostgreSQL/Vite：真实登录、Task 删除确认与列表
  消失、Conversation 管理对话框删除确认。
- Vitest 覆盖 Task 列表/详情删除单飞与失败保留、Conversation 删除确认、
  SSE `history_expired` 停止重连/REST 回退、Tool 历史状态展示。
- Mock UI 测试与真实后端证据分开记录；不使用 Mock 冒充真实删除验收。

---

## N. 全量回归与静态门禁

以下数字均来自独立复核修复后的最终代码与测试树（2026-12-06）：

- 定向 C-D 后端：**49 passed**（48.47s）。
- 前端 Vitest：**36 files / 288 passed**。
- Playwright：**39 passed**（4.2m；主套件 21 + 详情 11 + Runtime 7；含 Task/
  Conversation 删除与既有证据）。
- 前端 type-check / lint / format:check / build 通过。
- 后端全量：**1474 passed / 20 skipped / 3 warnings**（766.84s，exit 0）；
  20 项 skipped 为 A2 真实 Redis opt-in，未计为 passed。
- 后端 Ruff check 通过、Format **308 files**、mypy **144 source files**、
  `uv lock --check` **102 packages**、Alembic head `0007_data_retention`、
  `git diff --check` 通过（仅 LF/CRLF 提示，无空白错误）。

复核修复后新增/变更的测试：零工具 Run 清理推进回归、Conversation 配额释放
断言、40905 重放后 USER Message 不重复断言、前端删除迟到响应保护。修复前的
历史运行（1471 passed）仅作为过程记录，不作为最终质量证据。

---

## O. 独立复核及风险分级

独立复核结论：**PASS_WITH_NO_P0_P1**。复核基线 `main` /
`8cac488d0231445bdb2e76f57157f4da4e06fbdc`，工作区 C-D 变更范围与声明一致；
复核使用隔离 pgserver、显式测试配置与 `TASKFORGE_DISABLE_DOTENV`，未读取真实
`.env`、未连接真实业务 PostgreSQL/Redis、未调用真实 Qwen、未执行 Git 写操作。

复核覆盖 10 组要求：Conversation 删除（锁序/幂等/活动冲突/配额/隐藏/禁建新
Task）；Task 删除（仅终态/跨用户 404/证据保留/子资源隐藏）；幂等 40905/40904
与无重复 Task/Run；Events 保留（资格、floor 原子性、核心记录保留、并发）；
Tool Logs 保留（Approval 引用保护、计数与状态）；SSE `history_expired` 协议
（无伪终态、有限关闭、配额释放）；Checkpoint 官方 `adelete_thread` 与删除后
fence 拒绝；0007 升级/降级/一致性检查；前端确认与失败保留；锁序与测试真实性。
复核执行：定向 C-D **46 passed**、`tests/api` 全目录 **116 passed**、Ruff /
Format / mypy / lock / Alembic / `git diff --check` 通过、前端 type-check 与
Vitest **36 files / 287 passed**。

发现与处置：

- **P2-01（已修复）Tool Logs 清理队首饥饿**：零工具调用终态 Run 不写清理标记，
  且按 `completed_at` 最旧优先扫描；累计超过 `batch_size` 后会长期占用候选窗口，
  使后续有工具日志的 Run 无法推进。修复：候选查询、剩余判断与锁内复检统一增加
  `EXISTS(SELECT 1 FROM tool_calls WHERE tool_calls.run_id = execution_runs.id)`，
  零工具 Run 不再进入清理队列（其 `tool_logs_cleared_at` 保持为空，
  `tool_history_status=available` 仍如实表示“从未调用”）。新增回归
  `test_tool_retention_progresses_past_zero_tool_runs`：3 个更旧的零工具 Run +
  `batch_size=1` 下仍能清理到后续工具 Run。
- **P3-01（保留）删除锁竞争未映射 503**：Delete 在 `FOR UPDATE` 等待超时时可能
  返回 500/50001 而非 503/50301；事务短、概率低，记录为残留风险。
- **P3-02（保留）保留服务静默吞异常**：`_clean_run` 仅返回失败哨兵并由聚合
  `failed` 计数体现，无逐项日志；不影响正确性。
- **P3-03（部分修复）测试/导出缺口**：已补 Conversation 配额释放断言
  （`ConversationRepository.count_active() == 0`）、40905 重放后 USER Message
  不重复断言，并把 `history_expired_frame` 加入 `sse.__all__`。Checkpoint Dry Run
  仍会启动 `CheckpointManager`；锁内路径 40905 未单独构造竞态测试。
- **P3-04（已修复）前端删除迟到响应**：`taskDetail.deleteTask` 增加选择代际与
  task 身份判断，删除响应迟到时不得 `clearAll()` 新打开的任务；新增 Vitest
  覆盖。

修复后聚焦回归：C-D 后端 **49 passed**（48.47s）、前端 Vitest
**36 files / 288 passed**；全量回归与 Playwright 以 N 节最终树结果为准。
残余 P3 不阻断归档。

---

## P. 未实现边界与归档文件清单

未实现/不在本轮：

- 账号自助注销、账号硬删除、Task/Conversation 自动硬删除；
- RBAC、附件/文件上传；
- 生产定时调度、真实业务数据清理；
- 删除 Approval 审计、修改历史 Migration、修改依赖/`uv.lock`；
- C-E 最终维护治理与联合归档。

归档前需由用户授权；本轮不 Commit/Push，不进入 C-E。