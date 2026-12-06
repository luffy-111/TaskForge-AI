# Phase 03-C Batch C 实施报告

**批次**：Phase 03-C / Batch C-C（禁用账号与 Agent Runtime 生命周期治理）
**日期**：2026-12-06
**状态**：C-C = CLOSED（以本次正式归档提交成功为生效条件）
**Git**：基线 `main` / `f58ee2c24912fdeb09b5f4aafcd765835e7a0bc5`；实施与独立复核
轮未执行 Git 写操作；本次正式归档提交仅包含 C-C 交付物，未 Push。

---

## A. 范围与基线

本批次只实施 C-C：

1. 消费 `account_lifecycle_jobs` 持久作业。
2. 取消禁用账号的 Pending Task 并释放容量。
3. 协作式取消 Running Task。
4. 治理 Waiting Approval 与 Tool Call。
5. 增加 Runtime 执行授权闸门。
6. 崩溃恢复、租约接管与幂等重试。
7. 历史已禁用账号补建取消作业。
8. 禁用 → 取消 → 重新启用完整生命周期。
9. `docs/PHASE_03_C_BATCH_C_REPORT.md`（本文件）。
10. 定向测试、真实 PostgreSQL 集成、FakeProvider Runtime 测试、全量回归、静态门禁
    与独立复核。

明确未实施：C-D 的软删除、Checkpoint 删除、保留期清理、SSE `history_expired`；
C-E 的外部调度；真实账号禁用/启用/取消；真实业务数据库 Migration；真实 Qwen；
MQ、Celery、独立 Worker；多 Agent。前端未改动；禁用账号的 Token 撤销与 API 拒绝
沿用 C-A/C-B 现有机制。

基线事实保持不变：单实例、单 Uvicorn worker、进程内执行；PostgreSQL 是权威状态
来源；LangGraph PostgreSQL Checkpointer 与租约 fence；业务数据库事务边界在 Service
层；SSE/REST 语义未变。

---

## B. 变更清单

### 新增

| 文件 | 内容 |
|---|---|
| `backend/app/services/account_lifecycle_jobs.py` | 持久作业消费、租约/代际 fence、有界批次、失败退避、历史禁用账号对账 |
| `backend/app/services/execution_authorization.py` | `lock_active_user_for_execution` 与 `AccountExecutionBlockedError` |
| `backend/migrations/versions/0006_account_job_claim.py` | `claimed_by`、`lease_generation`、`lease_expires_at`、`next_attempt_at`、due/lease 索引、`reconcile_disabled` 审计动作 |
| `backend/tests/integration/test_account_lifecycle_jobs_db.py` | 14 项真实 PostgreSQL 作业/取消/重试/历史对账/审批/恢复顺序测试 |
| `backend/tests/integration/test_execution_authorization_db.py` | 6 项执行授权闸门与工具执行期间禁用测试 |
| `backend/tests/integration/test_migration_0006.py` | 0005→0006→head 与降级边界、索引、回填、审计 CHECK |
| `docs/PHASE_03_C_BATCH_C_REPORT.md` | 本报告 |

### 修改

| 文件 | 变更 |
|---|---|
| `backend/app/models/account_lifecycle.py` | 作业领取/租约/代际/重试字段、约束与部分索引 |
| `backend/app/repositories/account_lifecycle.py` | `db_now`、`claim_next_job`、`renew_lease`、`complete_job`、`requeue_job`、`fail_job`、`count_due_jobs` |
| `backend/app/core/config.py` | 作业批次、最大作业数、租约、退避与最大退避配置及交叉校验 |
| `backend/app/services/task.py` | `cancel_reason`，取消事件/审批/工具结果使用 `account_disabled`；保留默认用户取消行为 |
| `backend/app/services/approval.py` | `ensure_pending` 与 `decide` 增加账号执行授权闸门 |
| `backend/app/api/approvals.py` | 决策遇到禁用闸门时映射为受控 409，不返回 500 |
| `backend/app/services/run.py` | `start_run`、`begin_execution`、`finish_run` 账号闸门 |
| `backend/app/services/tool_execution.py` | `_lock_run` 账号闸门 |
| `backend/app/services/finalization.py` | `_lock_terminal` 账号闸门 |
| `backend/app/agent/fencing.py` | `lock_run_fenced` 账号闸门 |
| `backend/app/agent/checkpoint.py` | fenced 写入事务先锁 `users FOR SHARE`，禁用/删除账号拒绝写入 |
| `backend/app/agent/recovery.py` | 扫描先消费作业；恢复候选排除禁用/软删除账号 |
| `backend/app/main.py` | Recovery 装配 `AccountLifecycleJobService` 与本地取消回调 |
| `backend/app/cli/maintenance.py` | `jobs run`、`account reconcile-disabled-users`、`EXIT_PARTIAL` |
| `.env.example` | `ACCOUNT_JOB_*` 配置说明 |
| `backend/tests/integration/test_account_lifecycle_cli.py` | 作业 Dry Run/Apply/部分失败、历史对账 CLI |
| `backend/tests/integration/test_graph_handler_runtime.py` | 禁用前/模型调用中/执行槽位释放 3 项真实 Runtime 测试 |
| `backend/tests/integration/test_migration_0004.py` | head 约束集合纳入 0006 新增的 `ck_account_jobs_lease_generation` |
| `backend/tests/unit/test_settings.py` | 作业配置默认值与边界 |

---

## C. 数据模型与 0006 Migration

`account_lifecycle_jobs` 在原有字段上增加：

- `claimed_by VARCHAR(100) NULL`：当前领取者；
- `lease_generation INTEGER NOT NULL DEFAULT 0`：每次领取递增，旧 worker 的迟到写入
  被 owner + generation fence 拒绝；
- `lease_expires_at TIMESTAMPTZ NULL`：领取租约；
- `next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now()`：初次与重试的可领取时间。

新增约束与索引：

- `ck_account_jobs_lease_generation`：`lease_generation >= 0`；
- `idx_account_jobs_due(next_attempt_at, created_at, id) WHERE status IN ('pending','failed')`；
- `idx_account_jobs_lease(lease_expires_at) WHERE status = 'running'`。

`ck_account_audit_action` 扩展为允许 `reconcile_disabled`。历史审计与作业行不删除、
不改写。降级只移除 0006 新增的作业字段/索引，保留加宽后的不可变审计 CHECK，避免
降级因历史 `reconcile_disabled` 审计失败或要求删除审计证据。

Alembic head：`0006_account_job_claim`。

---

## D. Durable Job 状态机与领取/租约/重试

作业状态：`pending` → `running` → `completed` / `failed`；`failed` 在退避到期后重新
可领取。`pending` / `running` / `failed` 共用未完成作业唯一约束。

领取：

- 仅领取到期的 `pending` / `failed`，或租约已过期的 `running`；
- `SELECT ... FOR UPDATE SKIP LOCKED`，单条作业原子领取；
- 领取时 `lease_generation += 1`、`attempts += 1`，写入 `claimed_by` 与
  `lease_expires_at`；
- 单次扫描最多处理 `ACCOUNT_JOB_MAX_JOBS_PER_RUN` 个作业；每个作业每次最多处理
  `ACCOUNT_JOB_TASK_BATCH_SIZE` 个活动 Task。

处理：

- 复核账号仍为 `disabled` 且未软删除；
- 逐批调用 `TaskService.cancel(task_id, cancel_reason="account_disabled")`；
- 每次取消前续租；续租失败立即停止，不继续写入；
- 仍有活动 Task/Run 时作业回到 `pending`（`next_attempt_at = now()`），下一次扫描继续；
- 活动 Task 与活动 Run 都为 0 时，在作业行锁 + owner/generation fence 下完成；
- 异常写入 `failed` + `last_error` + 有界指数退避，重新启用仍被未完成作业阻止。

重试是 at-least-once 语义：同一任务可能被重复检查，但 `TaskService.cancel` 只接受活动
Task，重复领取不会重复取消或重复写取消事件；作业完成本身也受 owner/generation 条件
更新保护。

配置：

- `ACCOUNT_JOB_TASK_BATCH_SIZE`：1–500，默认 50；
- `ACCOUNT_JOB_MAX_JOBS_PER_RUN`：1–100，默认 5；
- `ACCOUNT_JOB_LEASE_SECONDS`：10–3600，默认 120；
- `ACCOUNT_JOB_RETRY_BACKOFF_SECONDS`：1–3600，默认 15；
- `ACCOUNT_JOB_MAX_BACKOFF_SECONDS`：1–86400，默认 300；
- 要求 `max_backoff >= retry_backoff` 且 `lease > retry_backoff`。

---

## E. 禁用 → 取消 → 重新启用生命周期

1. `AccountLifecycleService.disable_user` 在 `users FOR UPDATE` 下切换状态、撤销全部
   Refresh Session、递增 `token_version`、写入 `disable_user` 审计并创建
   `cancel_active_tasks` 作业。
2. Recovery 扫描或运维 CLI 消费作业，取消全部活动 Task/Run，并按既有语义关闭
   Approval/ToolCall。
3. 作业完成后活动 Task/Run 为 0，容量自然释放（无计数器）。
4. `enable_user` 仍要求不存在未完成作业；完成后可重新启用。
5. 重新启用后新创建的任务不会被旧作业影响（旧作业已完成，不重新领取）。

历史禁用账号由 `reconcile-disabled-users` 补建作业：

- 默认 Dry Run；
- 只选择 `disabled`、未软删除、且没有未完成作业的用户；
- 在 `users FOR UPDATE` 下再次校验状态与未完成作业；
- 写入 `reconcile_disabled` 审计与 `pending` 作业，payload 标记来源为历史对账；
- 不伪造 `disable_user` 审计；
- 并发/重复执行由唯一审计操作与未完成作业唯一约束收敛；`IntegrityError` 计为 skipped。

---

## F. Task / Run / ToolCall / Approval 取消语义

`TaskService.cancel` 保持既有锁序与状态映射：

- `pending` Task → `cancelled`；
- 活动 Run → `cancelled`，清空执行所有权与租约；
- `pending` Approval → `rejected`，`decision_reason` 为 `account_disabled`；
- `pending` ToolCall → `failed`，ToolResult `outcome=failed`、
  `error_type=account_disabled`；
- `running` ToolCall → `uncertain`，ToolResult `outcome=uncertain`、
  `error_type=account_disabled`；
- 追加 `run_cancelled` 事件，`reason=account_disabled`；
- 已完成 Task/Run、既有 ToolResult、已批准 Approval 不被删除或改写。

`cancel_reason` 默认为 `user_cancelled`，用户主动取消路径保持原行为。系统作业显式
传入 `account_disabled`，便于审计和前端展示。

---

## G. Runtime 执行授权闸门

新增 `lock_active_user_for_execution(session, user_id)`：对 `users` 行取
`FOR SHARE`，账号不存在时抛出 `NotFoundError`，已软删除或状态为 `disabled` 时抛出
`AccountExecutionBlockedError`。临时凭据锁定（`locked`）不终止已有执行，与
Dispatcher 的 Pending Claim 口径一致；该状态由认证层处理。`AccountExecutionBlockedError`
继承 `LeaseLostError`，因此：

- ExecutionManager 视为租约/权限丢失，停止当前尝试；
- 不写 `failed`/`completed` 终态；
- 不重跑图、工具或模型；
- 由禁用作业写入 `cancelled` 终态；
- 执行槽位在 Manager `finally` 中释放。

接入点：

| 路径 | 行为 |
|---|---|
| `RunStateService.start_run` / `begin_execution` | 账号不可用返回 `False`，不启动 |
| `RunStateService.finish_run` | 账号不可用返回 `False`，不写终态 |
| `lock_run_fenced` | 先账号闸门，再 Run 行锁 |
| `ToolExecutionService._lock_run` | 先账号闸门，再 Run 行锁（prepare/execute/complete/对账路径） |
| `FinalizationService._lock_terminal` | 先账号闸门，再 Task → Run；结果转为 `retryable`，不改状态 |
| `ApprovalService.ensure_pending` / `decide` | 先账号闸门；`decide` 在确认审批归属后加锁，避免向无关用户泄露；API 层将闸门映射为 409 |
| `CheckpointManager` fenced 写入 | 同一 psycopg 事务内先 `users FOR SHARE`，再 Run `FOR UPDATE` |
| Recovery 候选 | SQL JOIN `users`，排除 `disabled` 或软删除账号 |

`AccountExecutionBlockedError` 不是业务失败：任务不会因禁用被写成 `failed`，最终
状态来自禁用作业的显式取消。

---

## H. Recovery 顺序与崩溃恢复

`RecoveryService.scan_once` 顺序调整为：

1. 消费到期的账号取消作业（最多 `ACCOUNT_JOB_MAX_JOBS_PER_RUN`）；
2. `ApprovalService.expire_due()`；
3. 纯数据库 orphan Pending 对账；
4. 过期租约 Running/Waiting Approval 接管；
5. Pending Claim。

先消费作业可确保禁用账号的活动 Run 在租约被接管前进入终态，避免 Recovery 重新领取
禁用账号的执行。作业扫描异常被记录但不阻断后续 Recovery。

崩溃恢复：

- 作业领取使用数据库行锁，进程崩溃后租约到期可被另一实例/进程重新领取；
- 旧 owner/generation 的续租、完成、失败/重排队更新均返回失败；
- Recovery 自身不创建假终态；恢复失败保留租约等待下一次扫描；
- 同一作业的并发消费者不会双重取消（真实 PostgreSQL 并发测试覆盖）。

---

## I. 历史禁用账号治理

`python -m app.cli.maintenance account reconcile-disabled-users`：

- `--actor`、`--reason` 必填；`--batch-size` 1–500；`--max-batches` 1–100；
- 默认 Dry Run，只输出候选数量与用户 ID；
- `--apply` 创建 `reconcile_disabled` 审计与 `pending` 作业；
- 输出结构化 JSON，不包含 Token、密码、邮箱或请求体。

真实历史数据未在本轮读取或修改；治理逻辑只在隔离 PostgreSQL 测试库验证。

---

## J. CLI 运维入口

`python -m app.cli.maintenance jobs run`：

- 默认 Dry Run，只统计到期作业；
- `--apply` 领取并处理；
- `--job-id` / `--user-id` 可限定范围；Dry Run 的 `jobs_due` 与 Apply 使用同一过滤条件；
- `--max-jobs` 1–100；
- 任一作业失败返回 `EXIT_PARTIAL = 2`，其余成功仍继续；
- 输出 `dry_run`、`jobs_due`、`jobs_claimed`、`jobs_completed`、`jobs_requeued`、
  `jobs_failed`、`tasks_cancelled` 与逐作业结果；
- 超时 `CLI_JOBS_TIMEOUT_SECONDS = 300`。

`account reconcile-disabled-users` 见 I 节。CLI 复用 Service，不执行 ad-hoc SQL。

---

## K. 测试证据

### K.1 定向 C-C 测试

命令：

```bash
uv run --locked pytest -q \
  tests/integration/test_account_lifecycle_jobs_db.py \
  tests/integration/test_execution_authorization_db.py \
  tests/integration/test_migration_0006.py \
  tests/integration/test_account_lifecycle_cli.py \
  tests/integration/test_graph_handler_runtime.py \
  tests/unit/test_settings.py
```

结果：**195 passed**（48.85s）。其中：

- 作业/取消/历史对账/审批/恢复顺序：14；
- 执行授权闸门、工具执行期间禁用与临时锁定语义：7；
- 0006 Migration：2；
- CLI 作业/历史对账/用户过滤：10；
- Runtime 禁用场景：9；
- Settings 默认值/边界：153（含 10 项 account job）。

### K.2 真实 Runtime + FakeProvider 覆盖

- Pending Task 禁用取消；
- 模型调用前禁用：Provider 调用次数 0，无终态写入；
- 模型调用期间禁用：迟到写入被拒绝，Run 保持 running，作业随后取消；
- 工具获得许可前禁用：`prepare_call` 被拒；
- 工具执行期间禁用：运行中 ToolCall 记为 `uncertain`，不写成功结果；
- Waiting Approval 禁用：Approval rejected、ToolCall failed、ToolResult failed；
- 已批准但未执行工具：Approval 保持 approved 证据，ToolCall failed，不执行；
- 禁用 + Recovery：作业先于租约接管取消，Recovery admission 未启动；
- 旧 generation：续租/完成返回 False，不能覆盖新 generation；
- 已有 Tool Result：保留原结果；
- 执行槽位：Manager 记录移除，`active_run_ids` 为空；
- 已完成 Task：保持 completed 与 final_answer，不被覆盖。

### K.3 审批/图运行时回归

```bash
uv run --locked pytest -q \
  tests/api/test_approvals_api.py \
  tests/integration/test_approval_recovery_finalization_db.py \
  tests/integration/test_agent_graph_db.py
```

结果：**48 passed**（47.53s）。

### K.4 全量后端回归

```bash
uv run --locked pytest -q
```

结果：**1450 passed / 20 skipped / 3 warnings**（806.37s，exit 0）。20 项 skipped
为 A2 真实 Redis opt-in 套件，未计为 passed；3 warnings 为既有 Starlette/websockets
弃用提示。

首轮全量发现 2 项回归并已修复：`test_migration_0004` 的 head 约束集合未纳入 0006
新增 `ck_account_jobs_lease_generation`；错误用户 UUID 在工具执行入口被新闸门转成
`LeaseLost` 而不是既有 `NotFoundError`。修复后针对性用例与最终全量均通过；上述
中间状态作为历史事实保留，不改写。

### K.5 静态门禁

| 门禁 | 结果 |
|---|---|
| `uv run --locked ruff check app tests scripts` | 通过 |
| `uv run --locked ruff format --check app tests scripts` | 295 files |
| `uv run --locked mypy app` | 143 source files，通过 |
| `uv lock --check` | 102 packages |
| `uv run --locked alembic heads` | `0006_account_job_claim (head)` |
| `git diff --check` | 通过 |

---

## L. 锁序与并发核对

统一锁序：

- 账号生命周期：`User -> RefreshSession -> Audit/Job`；
- 执行授权闸门：`User FOR SHARE -> Task/Run`；
- 工具/审批/终结：`User SHARE -> Task -> Run -> ToolCall -> Approval`；
- 禁用作业取消：沿用 `Task -> Run -> ToolCall -> Approval`；
- Dispatcher/Recovery：`User -> Run`。

禁用事务持有 `users FOR UPDATE`，执行侧先取 `users FOR SHARE`，两者串行化；不存在
`Run -> User` 反向等待。作业取消不持 `users` 锁，因此不会与执行闸门形成环。

已用真实 PostgreSQL 测试覆盖：

- 作业并发消费者只取消一次；
- 过期租约被新 generation 领取；
- 旧 generation 不能续租/完成；
- 审批决策在禁用后被拒，作业随后拒绝待审批；
- Recovery 扫描与作业顺序；
- Runtime/工具/Checkpoint/finalization 闸门。

---

## M. 安全边界与禁止事项核对

- 未读取真实 `.env`；
- 未连接真实业务 PostgreSQL/Redis；
- 未调用真实 Qwen；
- 未禁用/启用/取消任何真实账号或任务；
- 未执行真实数据库 Migration；0006 只在隔离 pgserver 验证；
- 未删除 Task/ToolCall/ToolResult/Approval/审计/事件证据；
- 未修改历史 Migration（0001–0005）；
- 未修改依赖或 `uv.lock`；
- 未实施 C-D 数据删除/保留期清理或 C-E 调度；
- 未引入 MQ、Celery、独立 Worker、多 Agent；
- 未执行 Git add/commit/push/reset/clean；
- 未进入 C-D。

所有作业/迁移/Runtime 测试均使用隔离 pgserver、测试配置、禁用 dotenv 的测试进程、
FakeProvider；0006 Alembic 子进程显式设置 `TASKFORGE_DISABLE_DOTENV=1`，未继承真实
凭据或真实目标。

---

## N. 兼容性与遗留风险

1. 作业失败没有永久 `dead` 终态；退避有界但可无限重试，重新启用会持续被阻止。
   需要人工修复导致失败的数据/状态。归入后续运维治理。
2. `user_not_disabled` 视为作业失败（`failed`）并重试；若通过非受控路径重新启用，
   作业仍可能重试。当前 `enable_user` 已阻止该路径。
3. 批次上限可能让大型账号跨多次扫描完成；作业按创建时间领取，极端情况下一个持续
   重排队的作业可能占用单次扫描的多个名额。
4. 无真实跨进程/多实例验收；所有租约/代际验证在单进程测试进程内完成。
5. 运行中的外部工具无法被协作取消；禁用时以 `uncertain` 记录未知结果，符合既有
   at-least-once/未知结果语义。
6. 0006 为新增 Migration，真实业务数据库尚未升级；部署顺序与回滚边界需在归档/发布
   批次确认。
7. C-A 遗留的“历史已禁用用户未补建作业”由本批次 CLI 对账解决，但本轮未在真实业务
   数据上执行。
8. 前端未改动；禁用账号的 Token 已被 C-A/C-B 撤销，租约/API 准入在服务端完成。
9. 独立复核 P3 保留：`account_lifecycle_jobs.py` 的 `_remaining` / `_requeue` 未被
   使用，Repository 的 `complete_job` / `requeue_job` 只被测试直接使用；
   `_complete_if_idle` 另有一套等价 fence 实现；`claim_next_job` 的排序无法完全利用
   due 索引；`cancel_active_for_task` 依赖“每 Task 至多一个活动 Run”不变量。以上均
   不构成当前功能缺陷，列入后续技术债。

---

## O. 未完成项

- 独立复核（本轮实施完成后执行）。
- 真实业务 PostgreSQL 的 0006 Migration 与历史对账执行（需单独授权）。
- C-D：软删除、Checkpoint 删除、保留期清理、SSE `history_expired`。
- C-E：外部调度与定时作业。
- 真实多进程/多实例压力与故障注入。

---

## P. 最终状态

**C-C = CLOSED（以本次正式归档提交成功为生效条件）**

独立复核结论：**PASS_WITH_NO_P0_P1**（最终工作树）。复核确认持久作业领取/租约/重试、
取消语义、执行授权闸门与锁序、Recovery 顺序、历史对账、0006 升级/降级与 CLI 均满足
C-C 要求；未发现 P0/P1。复核提出的 P2-1（`.env.example` 缺少 `TASKFORGE_` 前缀）
已修复；P3 事项保留为后续技术债（未使用/重复的作业辅助方法、无 `dead` 终态、
无限重试阻止启用、索引排序限制等），不阻断本批次。

最终阶段状态：`C-0 = CLOSED`、`C-A = CLOSED`、`C-B = CLOSED`、`C-C = CLOSED`、
`C-D = READY_TO_START`、`C-E = NOT_STARTED`、`Phase 03-C = IN_PROGRESS`。本轮不进入
C-D，未 Push。