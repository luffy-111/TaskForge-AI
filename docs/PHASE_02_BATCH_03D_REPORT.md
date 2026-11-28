# Phase 02 / Batch 03 / 03-D 实施报告

| 项目 | 内容 |
|---|---|
| 批次 | 03-D：审批、恢复、取消与可靠终态提交 |
| 实施日期 | 2026-11-28 |
| 开工基线 | `HEAD=02597c8347f6d54ae88fdc339ebf3375c2f4d020`（03-C 最终归档） |
| 开工工作树 | clean |
| 最终状态 | **CLOSED**（Final Closure Review 通过；生产 Runtime 仍默认关闭） |
| 本批不包含 | 公开 Run/Approval HTTP API、SSE、最终 assistant Message、前端、Milvus/RAG/Embedding、新真实外部副作用工具、多 Agent/Worker/Celery/MQ |
| Migration / 依赖 | 无新增 Migration；无新增依赖；`uv.lock` 102 packages |
| Git 写操作 | 无（未执行 `add/commit/push/reset/clean/checkout`） |

---

## A. Git 基线、范围与安全边界

- 开工前确认分支 `main`、工作树 clean、`HEAD=02597c8`，03-C 成果完整保留。
- 本轮仅修改工作树，未执行任何 Git 写操作；最终归档由人工审核后完成。
- 未修改冻结 ADR、历史 Migration、`.env`、密钥或 Token；未提交任何凭据。
- 未访问、清空或迁移原 `taskforge` 业务库；未执行 `TRUNCATE`，未删除既有任务。
- 所有真实 PostgreSQL 验收均在唯一命名的临时数据库中进行，结束后
  `DROP DATABASE ... WITH (FORCE)`；最终确认无 `taskforge_03*` 残留数据库。
- 未调用真实千问：所有图执行、Provider、审批与恢复验收均使用
  `FakeProvider` / `FakeTransport`；不发起外网请求、不消耗模型余额。
- 未修改 ShopPilot 或读取其凭据。
- 未进入 Batch 04；未新增公开 API、SSE、前端或最终 assistant Message。

新增核心文件：

```text
backend/app/agent/nodes/approval_gate.py
backend/app/agent/recovery.py
backend/app/agent/runtime_factory.py
backend/app/services/approval.py
backend/app/services/finalization.py
backend/scripts/verify_batch03d_approval_recovery.py
backend/tests/integration/test_approval_recovery_finalization_db.py
docs/PHASE_02_BATCH_03D_REPORT.md
```

修改核心文件：

```text
backend/app/agent/{coordinator,graph,manager,runtime,plan,verification}.py
backend/app/agent/nodes/{__init__,context,execution}.py
backend/app/services/{run,task,tool_execution}.py
backend/app/repositories/{approval,execution_run,task}.py
backend/app/{api/tasks,core/config,main}.py
```

---

## B. 设计映射

| 冻结要求 | 实现位置 |
|---|---|
| 审批持久化状态机 | `services/approval.py`、`repositories/approval.py` |
| 真实 LangGraph `interrupt()` / `Command(resume=...)` | `nodes/approval_gate.py`、`agent/runtime.py` |
| 审批前不执行工具 | `execution` → `approval_gate` → `tool_dispatch` 路由 |
| Run/Task `waiting_approval`，停止心跳 | `ApprovalService.ensure_pending` + `ExecutionManager` |
| 审批后恢复（新 generation） | `RecoveryService` + `RunStateService.begin_execution` |
| 审批拒绝/过期不绕过 | `approval_gate._reject_approval` + `FinalizationService` |
| 完整取消 | `TaskService.cancel` |
| 工具 running → uncertain | 取消事务与 `reconcile_stale_running` |
| RecoveryService | `agent/recovery.py`，启动 + 周期扫描 |
| 图外终态提交 | `services/finalization.py` |
| 终态补写/重试 | `FinalizationService` 幂等 `already_terminal` + Recovery 重扫 |
| Graceful Shutdown | `coordinator.stop` + `manager.shutdown` + `recovery.stop` |
| 正式 Runtime 装配与启动门禁 | `agent/runtime_factory.py` + `main.create_app` |
| 生产默认关闭 | `runtime_enabled=False`，无自动领取 |

---

## C. ApprovalService 与状态机

`ApprovalService` 只提供内部服务，没有 HTTP API（D02）：

- `ensure_pending`：按 `(run_id, tool_call_id, approval_type='tool')` 幂等创建或复用；
  绑定 `request_hash`、Task/Run/User/ToolCall；校验当前 `owner/generation/lease`。
- 只在新建 pending 审批时把 Run/Task 置为 `waiting_approval`，并追加
  `approval_requested`；重复执行不重复写事件。
- `expires_at = min(DB now + approval_ttl_seconds, execution deadline)`；绝不超出 Run
  Deadline，也不使用应用时钟做租约/过期判断。
- `decide`：用户控制面，按 `Task → Run → Approval` 加锁；只允许 `pending` 决策；
  同决策幂等返回，冲突决策抛出 409 语义的 `InvalidStateError`；跨用户返回 404 语义。
- `expire_due`：扫描过期 pending，置 `expired`，追加 `approval_rejected`（`status=expired`）。
- 状态只允许 `pending → approved|rejected|expired`；已决策记录不会被恢复流程改回
  pending，也不会被覆盖。
- 事件写入 `task_events`，`request_data` 仅保留工具名、逻辑调用 ID、参数哈希与风险等级，
  不保存完整参数或凭据。

取消与审批共享锁顺序：取消为 `Task → Run → ToolCall → Approval`，审批创建为
`Task → Run → ToolCall → Approval`，审批决策为 `Task → Run → Approval`，避免交叉死锁。

---

## D. LangGraph interrupt / resume

- `execution` 节点在 `prepare_call` 后，根据服务端工具定义
  `requires_approval` 路由到新的 `approval_gate` 节点。
- `approval_gate`：
  1. 再次执行幂等 `prepare_call`；
  2. `ensure_pending` 提交审批与 `waiting_approval`；
  3. 调用真实 `interrupt({"approval_id", ...})`；
  4. 恢复时节点从头重跑，但**绝不信任 resume payload**，只按
     `run_id + tool_call_id + user_id` 重新读取数据库决策。
- `GraphExecutionHandler` 检测 `__interrupt__` 后返回
  `ExecutionOutcome(status="waiting_approval", approval_id=...)`，不写 Task/Run 终态。
- 恢复路径使用 `Command(resume=...)`；正常中断恢复使用 `ainvoke(None, config)`；
  已完成图仅后续补写终态，不重跑节点或工具。
- 图结束前校验最终 Checkpoint `next` 为空；非最终结果不得进入终态提交。

---

## E. 审批执行闸门

- `GraphExecutionHandler` 启用 `ToolExecutionPolicy(approval_supported=True)`，
  但每次 `execute_prepared` 仍逐调用校验：
  - Run 的 owner/generation/lease；
  - ToolCall 的 `request_hash`；
  - Approval 的 `(run_id, tool_call_id, type)`；
  - `status='approved'` 且 `expires_at > DB now`。
- `approval_supported=True` 不等于“已批准”，任何缺失/过期/拒绝都不得执行工具。
- 高风险工具只有在 `requires_approval=True` 且审批链路可用时才能通过策略；
  非审批高风险工具仍被拒绝。
- `PlanValidator` 在正式 Runtime 中允许审批工具，但不允许外部副作用工具。

---

## F. 完整取消

`TaskService.cancel` 在同一数据库事务中完成：

1. `Task → cancelled`（条件更新，仅 pending/running/waiting_approval）。
2. 活动 Run → `cancelled`（DB 时间）。
3. `pending` 审批 → `rejected`，`decision_reason='task cancelled'`，追加审批事件。
4. `pending` ToolCall → `failed`（从未开始，写入确定失败结果）。
5. `running` ToolCall → `uncertain`（可能已产生副作用，绝不按失败重试）。
6. 追加 `tool_call_failed` / `tool_call_uncertain` / `run_cancelled` 事件。
7. 提交后由 API 路由对 Coordinator 做尽力而为的本地 `Task.cancel()`；DB 状态才是权威，
   本地取消不构成“已安全停止”的证明。
8. 迟到执行者的写入继续被 Run 终态、lease 与 generation fence 拒绝。

---

## G. Uncertain Tool Reconciliation

- `ToolExecutionService.reconcile_stale_running` 在新 generation 启动时处理旧
  generation 的 `running` 调用：
  - 有已提交 `ToolResult`：按 result 的 `succeeded/failed/uncertain` 修复 ToolCall
    状态并写对应事件，不覆盖真实结果；
  - 无 result：写 `uncertain` 结果与 `tool_call_uncertain` 事件，绝不写成 `failed`。
- 同一 generation 内、尚未超时的 running 调用不会被恢复流程擅自改写。
- 已超时/旧 lease 的工具结果仍遵守“未知结果”语义，非幂等工具不自动重试。

---

## H. RecoveryService

`RecoveryService` 启动时立即扫描一次，此后按
`recovery_scan_interval_seconds`（默认 15s）周期扫描：

1. 先调用 `ApprovalService.expire_due`。
2. 对账 `pending` Run 而 Task 已 cancelled/completed/failed/deleted 的孤儿记录：
   Run → cancelled/failed，追加终态事件，不清除业务数据。
3. 扫描 `pending/running/waiting_approval` 且无 owner 或 lease 已过期的 Run：
   - `pending` 通过 `claim_next_pending` 的数据库原子用户准入领取；
   - `waiting_approval` 仅在审批已 approved/rejected/expired 时恢复；pending 未过期
     审批继续等待；
   - `running` 直接接管，交给 Handler 从 Checkpoint 继续；
   - `waiting_approval` 但审批行缺失视为数据不一致，受控失败，不无限重试。
4. 不抢占仍有效的 lease；不重置预算、Deadline、replan 或工具次数。
5. 恢复通过 `ExecutionManager.start(..., resume=...)`，仍使用数据库 fence 与本地槽位。
6. 最终 Checkpoint 已存在的 Run，Handler 只返回最终状态，由 FinalizationService 补写；
   不重跑节点/工具。
7. **本地槽位先于数据库租约**：候选扫描是只读的；只有取得进程内槽位后，才执行
   `acquire_lease`/`claim_next_pending`。无槽位时不改变 owner、generation 或 lease。
8. 恢复与 Dispatcher 复用同一 `try_acquire_execution_slot` / `start_with_slot` /
   `release_execution_slot` 原语，任何失败路径恰好释放一次本地槽位。

---

## I. 图外终态提交（FinalizationService）

终态提交不发生在 Graph 内部，也不信任 Checkpoint 自述。`finalize_success` 在一个事务中：

1. 先锁 Task、再锁 Run（与取消/恢复统一顺序），采样 DB 时间。
2. 校验 Task/Run 归属、owner、generation、lease、状态。
3. 从业务库重新收集 Verification facts（与常规 Verifier 相同函数）。
4. 确定性验证必须 `data_passed`，且数据库最新 `plan_version == outcome.plan_version`。
5. 读取该版本最新的 `verification_completed` 事件：
   - `passed=True`、`semantic_checked=True`、`status='passed'`；
   - `input_fingerprint` 必须等于当前 facts 的 SHA-256；
   - EvidenceCatalog 必须验证全部引用且要求成功证据；
   - 必须包含当前步骤证据；若存在工具步骤，必须包含成功 tool_result 证据。
6. `verification_completed.created_at <= budget_initialized.deadline_at`。
7. `final_answer` 非空且不超过上限。
8. 追加 `run_completed`，更新 Task/Run 为 completed、写入 final_answer、清理 owner/lease。
9. 提交；任何异常返回 `retryable`，不猜测 COMMIT 结果。
10. 若持久化事实证明是**确定性一致性冲突**（Plan 版本变化、验证事件/指纹/证据不再
    成立、验证发生在 Deadline 之后等），不无限重试，而是提交合法 `failed` 终态：
    `run_failed`、`stage_outcome='execution_blocked'`、`blocked_permanent=true`、
    `failure_reason` 前缀 `finalization_blocked:`。不新增 DB 状态，不伪装 completed。
11. 任何失败终态提交前都会关闭残留的 `pending/running` ToolCall：running 且无结果 →
    uncertain；pending 且从未开始 → failed；已有真实结果 → 按结果修复，绝不覆盖。

`finalize_failure` 同样在事务内校验 fence/状态，只接受受控失败阶段，写 `run_failed`，
不把停机、取消或租约丢失伪造成业务失败。

---

## J. 终态补写与提交歧义

- 最终 Checkpoint 已存在时，恢复只调用 `ainvoke(None, config)`，不重跑 planner、
  executor 或工具；随后重新执行终态校验与提交。
- 重复提交返回 `already_terminal`，不会重复写 `run_completed`。
- 提交异常（包括 COMMIT 前失败、COMMIT 已成功但调用方收到异常、数据库暂时不可达）
  返回 `retryable`；Recovery 在后续扫描重新补写。
- 可重试的基础设施失败不写 FAILED、不伪造 completed；永久一致性冲突按 I.10 转为
  带 `finalization_blocked:` 依据的合法 failed 终态，避免恢复循环。
- 取消与成功提交竞争时，终态事务必须重新读取 Task/Run；若任一已取消则拒绝成功提交。
- 永久冲突测试确认真实 PostgreSQL 提交边界：COMMIT 前异常无部分终态；COMMIT 后异常
  重试返回 `already_terminal`，不覆盖 final_answer、不重复事件、不重跑图/模型/工具。

---

## K. Checkpoint 与 Final Checkpoint

- `FencedAsyncPostgresSaver` 继续只允许 `running/waiting_approval` 状态写 Checkpoint，
  且 Checkpoint 写入与 fence 校验处于同一 psycopg 事务。
- 审批中断发生在 `waiting_approval` 状态下，因此中断 Checkpoint 可正常写入。
- 恢复后的 `Command(resume=...)` 只在存在 Checkpoint 时使用；无 Checkpoint 时从初始
  State 开始，审批节点仍从数据库读取既有审批。
- 图结束前检查 `next` 为空；非最终 checkpoint 不得进入终态提交。
- Checkpoint 与业务库冲突时以业务库为准；最终提交重新验证业务事实。

---

## L. Manager / Coordinator 生命周期

- `ExecutionManager.start` 现在接受可选 `resume`，并通过
  `RunStateService.begin_execution` 支持 `pending/running/waiting_approval`：
  - `pending → running` 写 `run_started`；
  - `waiting_approval → running` 写 `run_resumed`；
  - `running` 恢复写 `run_resumed`（带 resume 时）。
- 返回 `waiting_approval` 时 Manager 不写终态、不伪造失败，停止心跳并释放本地槽位；
  租约自然过期后由 Recovery 接管。
- 返回 `stage_completed` 且装配 FinalizationService 时，由 Manager 调用图外终态提交；
  未装配时保持 03-C 非终态兼容语义（既有测试不受影响）。
- Coordinator 提供统一的 `try_acquire_execution_slot` / `start_with_slot` /
  `release_execution_slot`，Dispatcher 与 Recovery 共享同一进程内 Semaphore 及启动原语；
  停机期间不再接受恢复启动，失败路径恰好释放一次槽位。
- Recovery 先于 Dispatcher 停止，再停止 Manager；两者共享同一个单调停机预算；不提前
  释放仍可能被使用的租约。

---

## M. Graceful Shutdown

- 保留 03-A 单一单调时间预算（默认 30s，80% 安全点 + 20% 取消宽限）。
- 停止顺序：Recovery → Dispatcher → Manager → 心跳。
- 不把 RUNNING 批量置 failed；不提前释放租约；超时未确认退出的执行如实报告。
- 停机/取消中断的工具调用由 ToolExecutionService 尽力写 `uncertain`（若 Run 仍活动），
  否则由恢复对账处理。
- 应用关闭时若执行未确认退出，仍拒绝关闭 DB/Checkpoint 资源并抛出错误。

---

## N. 正式 Runtime 装配与启动门禁

- `runtime_enabled=false`（默认）时不创建 Coordinator、不领取任务。
- `runtime_enabled=true` 时：
  - 若注入 Handler，则使用注入 Handler；只有 `recovery_enabled=true` 才启用 Recovery。
  - 未注入 Handler 时尝试正式装配：要求 Checkpoint 可用、Provider 配置 ready；
    任一不满足则 `RuntimeNotConfiguredError`，应用启动失败。
  - 正式装配使用默认工具注册表、GraphExecutionHandler、FinalizationService、
    ApprovalService 与 RecoveryService。
- 装配阶段不发起真实模型请求；第一次真实请求只发生在领取到 Run 后，并受持久化预算与
  Deadline 约束。
- 未新增公开 Run/Approval API；ApprovalService 仅内部/测试驱动。

---

## O. Fencing、租约与并发

- 所有执行侧写入继续校验 `(execution_owner, lease_generation)` 与锁后 DB 时间。
- 审批创建/决策、取消、终态提交、Recovery 接管均遵守统一锁顺序，避免死锁。
- Recovery 只在 lease 过期或无 owner 时 `acquire_lease`，generation 单调递增；旧执行者
  的迟到写入被 fence 拒绝。
- 进程内 Semaphore 仅代表本进程槽位，不宣称跨进程全局并发控制。
- `pending` Run 的接管复用 `claim_next_pending` 的数据库原子用户准入；已在执行中的
  `running/waiting_approval` Run 接管只改变 owner/generation，不重复计算用户并发。
- 本地槽位在数据库 ownership 之前取得：无槽位扫描不改变任何 lease 字段。

---

## P. 安全边界

- 审批决策使用服务端认证用户 ID，不信任客户端 user_id；跨用户审批返回 404 语义。
- 审批行绑定 `(run_id, tool_call_id, request_hash)` 复合外键，参数变化不能复用旧审批。
- `request_data` / 事件不保存完整敏感参数或密钥；只保存工具名、逻辑 ID、哈希、风险等级。
- 未执行任何真实千问请求；未输出 API Key、数据库密码或 Token。
- `.env` 未被修改、未被 Git 跟踪。
- 外部工具副作用仍为 at-least-once + uncertain 语义，不承诺 exactly-once。

---

## Q. Migration 与依赖

- 复核现有 Schema 足以表达 03-D：
  - `approvals` 表与唯一约束/参数哈希外键已存在；
  - `tasks.final_answer` 已存在；
  - `tool_calls.status='pending'` 表达待审批，无需新增状态；
  - `task_events` 可承载审批/恢复/终态事件。
- **无新增 Migration**；Alembic `check` 输出 `No new upgrade operations detected`。
- **无新增依赖**；`uv lock --check` 解析 102 packages。

---

## R. 测试矩阵

最终测试组成（总计 524 项，全部真实执行）：

| 来源 | 数量 | 说明 |
|---|---:|---|
| 03-C 基线及更早 | 490 | 全部保留，无删除/跳过/弱化 |
| 03-D 初次实现 | 10 | `test_approval_recovery_finalization_db.py` |
| Final Closure Review 新增 | 21 | 恢复槽位、提交歧义、永久冲突、并发竞争、停机预算等 |
| Runtime Factory 门禁 | 3 | `test_runtime_factory.py` |
| **合计** | **524** | `uv run pytest -q` → 524 passed |

Final Closure Review 新增测试文件：

| 文件 | 测试数 | 重点 |
|---|---:|---|
| `tests/integration/test_approval_recovery_finalization_db.py` | 24（较初次 +14） | 槽位先于租约、永久冲突、并发审批/取消/终态、迟到工具结果 |
| `tests/integration/test_coordinator_db.py` | 27（较初次 +4） | Recovery 与 Dispatcher 槽位竞争、Recovery 停机预算、停机窗口 claim |
| `tests/integration/test_finalization_commit_ambiguity.py` | 3 | 真实 PostgreSQL COMMIT 前后故障注入、永久冲突清理 ToolCall |
| `tests/unit/test_runtime_factory.py` | 3 | Runtime 关闭/Checkpoint/Provider 门禁 fail-closed |

完整场景 → 测试函数 → 执行方式映射见文末 **Final Closure Review / M. 覆盖矩阵**。
保留 03-A/B/C 原有测试；未删除、跳过、弱化或使用 mock 掩盖数据库行为。

---

## S. 测试与静态检查结果

```text
uv lock --check                                    → Resolved 102 packages
uv run ruff check app tests scripts                → All checks passed
uv run ruff format --check app tests scripts       → 169 files already formatted
uv run mypy app                                    → no issues (110 source files)
uv run alembic check (isolated temp DB)            → No new upgrade operations detected
uv run python -m app.agent.checkpoint_cli check    → checkpoint check: ok
uv run pytest -q                                   → 524 passed in 178.98s
```

- 原 500 项测试（03-C 490 + 03-D 初次 10）全部保留并通过；Final Closure Review 新增
  21 项可靠性/并发测试与 3 项 Runtime Factory 门禁测试，总计 524。
- 全量测试使用真实 PostgreSQL 16.16（pgserver）+ 真实 Alembic + 真实 LangGraph
  Checkpoint；提交歧义测试在真实 `AsyncSession.commit()` 边界注入异常。
- pgserver 清理阶段仍会输出既有的 `ValueError: I/O operation on closed file` 日志噪声，
  不影响测试结果或产品代码。

---

## T. VM / PostgreSQL 验收

| 脚本 | 结果 |
|---|---|
| `scripts/verify_batch03a_runtime.py` | 10/10 PASS |
| `scripts/verify_batch03b_agent_graph.py` | 9/9 PASS |
| `scripts/verify_batch03c_verification.py` | 11/11 PASS |
| `scripts/verify_batch03d_approval_recovery.py` | 16/16 PASS |

03-D 验收覆盖：

1. 审批 interrupt 持久化 waiting，且工具未执行；
2. 批准后新 generation 恢复，工具只执行一次；
3. 验证通过的最终 Checkpoint 只提交一次终态；
4. 拒绝审批恢复为受控失败；
5. 取消同时处理审批与工具；
6. 已决策审批被 Recovery 接管；
7. 旧 generation running 工具转 uncertain；
8. 无本地槽位时不取得/修改租约；释放槽位后才 takeover；
9. 真实 COMMIT 前失败回滚并可重试；COMMIT 后调用方收到异常时重试为 `already_terminal`；
10. 永久一致性冲突转为可审计 failed 终态，重启/重复扫描不再运行；
11. 取消与终态提交竞争只产生一个合法终态；
12. 正式 Coordinator 自动领取 pending Run、执行图并提交一次终态；
13. 临时数据库创建、迁移、Checkpoint setup、删除全部成功。

所有脚本结束后删除唯一临时数据库；最终确认无 `taskforge_03*` 残留库。

---

## U. 生产隔离与默认关闭

- `runtime_enabled` 默认 `false`；`create_app` 不会自动启动 Dispatcher。
- 正式 Runtime 自动装配仅在显式 `runtime_enabled=true` 且 Provider 配置 ready 时发生；
  否则启动失败，不会半启动。
- `recovery_enabled` 默认 `false`；正式自动装配时启用，注入自定义 Handler 时需显式开启。
- 未调用真实千问；未执行任何现有业务任务。
- 未新增公开 API、SSE 或前端入口。

---

## V. 剩余风险与限制

1. **审批决策恢复延迟**：决策本身不直接唤醒进程；默认需等待 lease TTL（60s）+
   Recovery 扫描间隔（15s）。这是冻结设计的恢复语义，Batch 04 可增加内部通知优化。
2. **永久冲突的业务语义**：确定性一致性冲突会转为 `failed` 且
   `failure_reason=finalization_blocked:*`，不会 completed、也不会无限重试；但当前没有
   独立的人工审查队列，需要 Batch 04 提供运维可见性。
3. **瞬时故障重试节奏**：终态提交失败返回 `retryable`，Run 保持非终态，由 lease
   TTL + Recovery 扫描周期重试；不是紧凑循环，但没有单独的指数退避配置项。
4. **真实千问未调用**：Provider 行为沿用 03-C 的 FakeProvider/FakeTransport 验证；
   真实平台协议仍需运维确认后显式启用。
5. **本地取消仅为优化**：API 路由通知同进程 Coordinator；跨进程停止依赖数据库状态与
   lease 过期，不宣称即时停止。
6. **无公开审批 API**：审批只能由内部 Service/测试驱动，HTTP 留 Batch 04（D02）。
7. **外部副作用语义**：仍为 at-least-once 调度 + uncertain 对账，不承诺 exactly-once。
8. **恢复候选扫描上限**：每次扫描最多 20 个候选；已通过 SQL 排除未过期审批等待，
   避免长期等待饿死后续候选，但极端大量并发竞争下仍可能延后下一批。

---

## W. 与 03-C 的回归一致性

- 恢复 `DeterministicVerifier` 的事实收集为共享函数
  `collect_verification_facts`，常规验证与终态提交使用同一套事实；
  03-C 的验证测试全部通过。
- 预算、Deadline、Plan Version、语义验证缓存与 Replanner 行为未改变。
- `stage_completed` 在未装配 FinalizationService 的旧测试路径中仍保持非终态；
  正式 Runtime 装配后由 Manager 调用图外终态提交。
- 03-A/B/C 验收脚本全部通过，未出现回归。

---

## X. Batch 04 交接条件

Batch 04 可在此基础上增加：

- 公开 Approval API（列表/批准/拒绝）与 SSE 事件白名单；
- 审批决策后的进程内唤醒优化（不得绕过 lease/fence）；
- 最终 assistant Message 与前端展示；
- 终态校验失败升级与人工审查入口；
- 真实千问协议确认后的 Provider 启用与运维观测。

Batch 04 不得：

- 绕过 ApprovalService 或直接修改审批状态；
- 在 Checkpoint 内写 Task/Run 终态；
- 把 `uncertain` 当作确定失败自动重试非幂等工具；
- 引入 Worker/MQ/Celery 破坏单实例进程内语义；
- 宣称进程内 Semaphore 具备跨进程全局并发控制。

---

## Y. 最终结论

**CLOSED**

03-D 范围内的 ApprovalService、真实 interrupt/resume、审批持久化与恢复、完整取消、
uncertain 工具对账、RecoveryService、图外终态提交、终态补写、Graceful Shutdown 与
正式 Runtime 启动门禁均已实现并验证。无新增 Migration 或依赖，未进入 Batch 04，
未启用生产 Runtime，未调用真实千问，未执行 Git 写操作。

全量 524 项测试通过；Ruff/mypy/Alembic/Checkpoint CLI 检查通过；03-A/B/C/D 验收脚本
全部通过；临时数据库已清理。等待架构审查与人工 Git 归档。

---

# Final Closure Review（2026-11-28）

> 本节针对架构审查提出的 03-D 最终关闭意见重新审计。结论取代前文的 500 项测试、
> 10 项 03-D 测试和“待修复风险”描述；前文设计说明仍然有效。

## A. 基线、范围与结论

| 项目 | 结果 |
|---|---|
| 审查前基线 | 500 项测试全部通过（03-C 490 + 03-D 初次 10） |
| 最终测试 | **524 passed**（新增 21 项可靠性/并发 + 3 项 Runtime Factory 门禁） |
| Git | 仅读取；未执行 `add/commit/push/reset/clean/checkout` |
| 范围 | 仅 03-D 关闭修复；未进入 Batch 04；无公开 API/SSE/前端 |
| 依赖/迁移 | 无新增依赖；无新增 Migration；历史 Migration 未修改 |
| 生产 Runtime | 默认关闭；未调用真实千问；未执行真实业务任务 |
| 最终结论 | **CLOSED** |

## B. P1-01：Recovery 必须先取得本地槽位，再取得数据库所有权

根因：旧实现先 `acquire_lease`（写入 owner/generation/lease），再把执行提交到
Semaphore 队列；槽位满时数据库 ownership 已被无执行能力者占用。

修复：

1. 候选扫描改为只读 `SELECT`，不改变 owner/generation/lease。
2. `RecoveryService` 先调用 `try_acquire_execution_slot()`；无槽位直接返回。
3. 取得槽位后才 `claim_next_pending`（pending）或 `acquire_lease`（running/
   waiting_approval 接管）。
4. Dispatcher 与 Recovery 复用 Coordinator 的
   `try_acquire_execution_slot` / `start_with_slot` / `release_execution_slot`。
5. `start_with_slot` 返回 False（Manager 启动失败、停机窗口）时，调用方恰好释放一次；
   返回 True 时由 Manager task done callback 释放。
6. 等待未过期审批的 waiting Run 在 SQL 中排除，避免长期审批等待占满候选上限。
7. 删除旧 `submit_recovered` 路径，避免两套并发语义。

验证：`test_recovery_without_slot_does_not_acquire_lease_or_claim_pending`、
`test_recovery_slot_released_after_claim_failure_and_after_start_failure`、
`test_two_recovery_workers_race_for_the_same_run`、
`test_slot_released_then_recovery_claims_pending`、
`test_recovery_holds_no_lease_until_a_local_slot_is_available`、
`test_dispatcher_slot_blocks_recovery_until_it_is_released`、
`test_recovery_shutdown_during_claim_keeps_lease_and_releases_slot`。

## C. P1-02：真实 PostgreSQL COMMIT 歧义

`tests/integration/test_finalization_commit_ambiguity.py` 使用 `AsyncSession` 子类在
真实 `commit()` 前后注入异常，数据库仍执行真实 COMMIT/ROLLBACK：

| 场景 | 结果 |
|---|---|
| A. COMMIT 前异常 | `retryable`；Task/Run 仍 running，无终态事件，final_answer 为空；重试成功 |
| B. COMMIT 已成功但调用方收到异常 | 调用方见 `retryable`；数据库已 completed；重试返回 `already_terminal`，不覆盖 final_answer，不重复 `run_completed` |
| C. 数据库暂时不可用（session factory 抛错） | `retryable`；不猜测终态，不写 FAILED，不覆盖已提交终态 |

同时断言 Provider 请求数不变（不重跑图/模型/工具）。

## D. P1-03：永久不一致不得无限恢复

分类原则：

- **瞬时基础设施故障**（连接/提交异常）：返回 `retryable`，Run 保持非终态，由 lease
  TTL + Recovery 扫描周期重试；不映射为 FAILED。
- **正常等待**（pending 未过期审批）：Recovery 跳过，不消耗失败次数。
- **确定性一致性冲突**（Plan 版本变化、确定性验证不再通过、验证事件/指纹/报告/证据
  永久不成立、验证晚于 Deadline）：转为合法 `failed` 终态，不新增 DB 状态。

终态依据：

```text
run_failed.event_data.stage_outcome = "execution_blocked"
run_failed.event_data.blocked_permanent = true
run_failed.event_data.plan_version = <version>
Task.failure_reason = "finalization_blocked:<reason>"
```

失败终态提交前还会清理残留 `pending/running` ToolCall：无结果 running → uncertain，
pending → failed，有真实结果 → 按结果修复；绝不伪造 completed。

验证：`test_finalization_rejects_changed_verification_facts`（含两次新 Recovery 实例
模拟重启）、`test_final_checkpoint_with_old_plan_version_is_persistently_blocked`、
`test_one_inconsistent_run_does_not_block_other_recovery_candidates`、
`test_recovery_takes_over_expired_running_and_skips_pending_approval`、
`test_permanent_conflict_never_leaves_running_tool_call_behind`。

## E. Approval / Interrupt / Resume 复核

- 审批状态只允许 `pending → approved|rejected|expired`；决策按数据库行锁与 DB 时间。
- `interrupt()` 前工具不执行；恢复时节点重跑但只读取数据库决策，不信任 resume payload。
- 审批绑定 `(run_id, tool_call_id, request_hash)`；篡改参数/新逻辑调用不能复用旧审批。
- 重复 `Command(resume=...)` 只执行一次工具、只提交一次终态。
- 批准/拒绝竞争、批准/取消竞争、批准/过期竞争均只有一个合法赢家。
- 审批等待不创建执行槽位占用，也不被 Recovery 当作失败重试。

## F. Cancellation / Uncertain 复核

- 取消顺序：`Task → Run → ToolCall → Approval`；审批创建/决策、终态提交共用一致顺序。
- pending 审批 → rejected；pending 工具 → failed；running 工具 → uncertain。
- 取消与终态提交并发时，只有一个合法终态（completed 或 cancelled），不会两个事件都写。
- 取消与 running 工具完成竞争时，不允许在 uncertain 语义下覆盖出“成功”。
- 本地 `Coordinator.cancel_local` 只是优化；数据库状态与 fence 才是权威。

## G. Deadline 与迟到工具结果

- 工具在 Deadline 后返回：真实结果持久化，但 ToolCall 记为 **uncertain**，
  `error_type=late_after_deadline`、`reported_outcome=succeeded|failed`，随后抛
  DeadlineExceeded；不把迟到成功写成确定成功。
- 已存在的最终 Checkpoint 若验证发生在 Deadline 前，可在 Deadline 后补写终态；
  Finalization 判断 `verification_completed.created_at <= deadline_at`，而不是当前时间。
- 迟到模型响应仍不能继续执行（03-C 既有语义保留）。

## H. Finalization 成功门禁复核

提交成功必须同时满足：

1. Task/Run 仍 running，owner/generation/lease 有效（DB 时间）。
2. 业务库最新 Plan Version == outcome.plan_version。
3. 确定性验证 `data_passed`。
4. 最新 `verification_completed` 事件存在且 `passed/semantic_checked/status=passed`。
5. `input_fingerprint` 等于当前 facts 指纹；EvidenceCatalog 全部有效且要求成功证据。
6. 包含当前步骤证据；存在工具步骤时必须包含成功 tool_result 证据。
7. 验证事件时间不晚于持久化 Deadline。
8. final_answer 非空且未超限。
9. `run_completed` 只写一次；Task/Run 同事务 completed，清理 owner/lease。

不满足的**瞬时**条件返回 retryable；**永久**条件进入 D 的 blocked failed 路径。

## I. Recovery 状态矩阵复核

| 状态 | 动作 | 关键约束 |
|---|---|---|
| pending 无 owner/租约 | 先槽位，再原子 claim | 用户并发准入由 DB claim 完成 |
| pending 有租约（claim 后崩溃） | lease 未过期不抢占；过期后接管 | 不重复 claim 其他候选 |
| running lease 有效 | 不处理 | 不抢占 |
| running lease 过期/无 owner | 槽位 → takeover generation+1 → start | 旧 generation 被 fence |
| waiting_approval + pending 未过期 | 跳过 | 不占槽位、不计失败 |
| waiting_approval + approved | 槽位 → takeover → resume | 工具只执行一次 |
| waiting_approval + rejected/expired | 槽位 → takeover → Handler 受控失败 | 不执行工具 |
| waiting_approval 无审批行 | 受控 failed | 记录原因，不无限重试 |
| 最终 Checkpoint 已存在 | 只补写终态，不重跑 Graph | 成功门禁重新从 DB 校验 |
| 永久一致性冲突 | blocked failed，可审计 | 重启后不再恢复执行 |
| pending Run + Task 终态/删除 | 对账 orphan Run | 不删除历史 |
| 瞬时提交/连接故障 | 保持非终态，后续扫描重试 | 不写 FAILED，不伪造 completed |

## J. 锁顺序与并发复核

| 流程 | 锁顺序 |
|---|---|
| 审批创建 | Task → Run → ToolCall → Approval |
| 审批决策 | Task → Run → Approval |
| 取消 | Task → Run → ToolCall → Approval |
| 终态提交 | Task → Run（再处理 ToolCall） |
| Recovery 不一致失败 | Task → Run |
| 工具执行 | Run/ToolCall 按现有 fence 规则 |

已用真实并发测试覆盖：审批决策竞争、审批/取消、审批/过期、取消/终态、取消/运行中
工具完成、两个 Recovery worker 竞争、Dispatcher/Recovery 最后一槽竞争。

## K. Shutdown 统一预算复核

- `Coordinator.stop()` 只计算一次单调 deadline；Recovery 在剩余预算内停止，再停
  Dispatcher，最后 Manager/心跳。
- `recovery_stopped=false`、Dispatcher 未停止或存在未确认 Handler 时 `clean=false`；
  应用拒绝关闭 DB/Checkpointer 资源。
- 不批量写 FAILED，不提前释放租约；停机窗口内已 claim 的 Run 留待 lease 过期恢复。
- 测试：`test_shutdown_uses_single_budget_and_reports_unconfirmed_handler`、
  `test_coordinator_shutdown_includes_recovery_in_the_single_budget`、
  `test_dispatcher_does_not_start_handler_after_stop_during_claim`。

## L. Runtime Factory 安全复核

- `runtime_enabled=false`：不创建 Coordinator、不领取任务。
- `runtime_enabled=true`：必须 Checkpoint enabled + Provider ready，否则
  `RuntimeNotConfiguredError`，应用启动失败，不存在半启动。
- 正式装配不发起网络请求；第一次真实 Provider 请求只发生在 claim 后，仍受持久化预算
  与 Deadline 约束。
- 注入 Handler 时仍接入 Finalization/Approval；只有显式 `recovery_enabled` 或正式
  Runtime 才启用 Recovery。
- `RuntimeComponents.aclose()` 只关闭自己拥有的 Provider。
- 测试：`test_runtime_factory_refuses_disabled_runtime`、
  `test_runtime_factory_requires_checkpoint_store`、
  `test_runtime_factory_requires_ready_provider`、
  `test_production_runtime_fails_closed_without_handler`、
  `test_graph_handler_is_not_default_wiring`。

## M. 覆盖矩阵（最终测试 → 场景）

缩写：`LG`=真实 LangGraph，`FI`=故障注入；所有“执行”均为 2026-11-28 最终
`uv run pytest -q`（524 passed）或 VM 脚本真实执行；无 mock 数据库。

| # | 场景 | 测试函数 / 脚本 | 类型 | PG | LG | FI | 执行 | 结论 |
|---:|---|---|---|:--:|:--:|:--:|:--:|---|
| 1 | 审批幂等、用户绑定、冲突决策 | `test_approval_lifecycle_is_idempotent_and_bound_to_user` | 集成 | ✔ | — | — | ✔ | PASS |
| 2 | 审批中断不执行工具、waiting 持久化 | `test_approval_interrupt_resume_executes_once_and_finalizes` | 集成 | ✔ | ✔ | — | ✔ | PASS |
| 3 | 批准恢复执行一次并终态提交 | 同上 | 集成 | ✔ | ✔ | — | ✔ | PASS |
| 4 | 重复 resume 不重复执行 | 同上（第二次 handler.run 断言） | 集成 | ✔ | ✔ | — | ✔ | PASS |
| 5 | 拒绝审批不执行工具、受控失败 | `test_approval_rejection_resumes_to_controlled_failure` | 集成 | ✔ | ✔ | — | ✔ | PASS |
| 6 | 审批绑定 request_hash/逻辑调用 | `test_approval_is_bound_to_exact_request_hash_and_tool_call` | 集成 | ✔ | — | — | ✔ | PASS |
| 7 | 批准 vs 拒绝单赢家 | `test_concurrent_approve_and_reject_have_exactly_one_winner` | 并发 | ✔ | — | — | ✔ | PASS |
| 8 | 批准 vs 取消 | `test_concurrent_approve_and_user_cancel_leave_cancelled_state` | 并发 | ✔ | — | — | ✔ | PASS |
| 9 | 批准 vs 过期 | `test_concurrent_approve_and_expiry_never_approve_after_deadline` | 并发 | ✔ | — | — | ✔ | PASS |
| 10 | 过期审批扫描 | `test_expired_approval_is_rejected_by_expiry_scan` | 集成 | ✔ | — | — | ✔ | PASS |
| 11 | 取消审批与工具 | `test_cancel_rejects_pending_approval_and_marks_running_uncertain` | 集成 | ✔ | — | — | ✔ | PASS |
| 12 | 取消 vs 终态 | `test_cancel_and_finalization_race_has_one_legal_terminal_state` | 并发 | ✔ | ✔ | — | ✔ | PASS |
| 13 | 取消 vs running 工具完成 | `test_cancel_racing_running_tool_never_overwrites_success_fact` | 并发 | ✔ | — | — | ✔ | PASS |
| 14 | 迟到工具结果 → uncertain | `test_late_tool_result_is_persisted_uncertain_not_success` | 集成 | ✔ | — | — | ✔ | PASS |
| 15 | Deadline 后补写最终 Checkpoint | `test_verified_final_checkpoint_can_be_supplemented_after_deadline` | 集成 | ✔ | ✔ | — | ✔ | PASS |
| 16 | 验证事实变化 → 永久 blocked | `test_finalization_rejects_changed_verification_facts` | 集成 | ✔ | ✔ | — | ✔ | PASS |
| 17 | 旧 Plan Version → 永久 blocked | `test_final_checkpoint_with_old_plan_version_is_persistently_blocked` | 集成 | ✔ | ✔ | — | ✔ | PASS |
| 18 | COMMIT 前失败回滚/重试 | `test_commit_failure_before_postgres_commit_rolls_back_and_recovers` | 集成 | ✔ | ✔ | ✔ | ✔ | PASS |
| 19 | COMMIT 后异常 → already_terminal | `test_commit_succeeded_but_caller_saw_error_is_already_terminal_on_retry` | 集成 | ✔ | ✔ | ✔ | ✔ | PASS |
| 20 | blocked 失败不留 running 工具 | `test_permanent_conflict_never_leaves_running_tool_call_behind` | 集成 | ✔ | ✔ | — | ✔ | PASS |
| 21 | 无槽位不取得/修改 lease | `test_recovery_without_slot_does_not_acquire_lease_or_claim_pending` | 集成 | ✔ | — | — | ✔ | PASS |
| 22 | 释放槽位后领取 pending | `test_slot_released_then_recovery_claims_pending` | 集成 | ✔ | — | — | ✔ | PASS |
| 23 | Dispatcher/Recovery 最后一槽 | `test_dispatcher_slot_blocks_recovery_until_it_is_released` | 并发 | ✔ | — | — | ✔ | PASS |
| 24 | 两个 Recovery worker 竞争同一 Run | `test_two_recovery_workers_race_for_the_same_run` | 并发 | ✔ | — | — | ✔ | PASS |
| 25 | claim 失败/start 失败释放槽位 | `test_recovery_slot_released_after_claim_failure_and_after_start_failure` | 集成 | ✔ | — | — | ✔ | PASS |
| 26 | 停机发生在 claim 后、start 前 | `test_recovery_shutdown_during_claim_keeps_lease_and_releases_slot` | 并发 | ✔ | — | — | ✔ | PASS |
| 27 | Recovery 纳入统一停机预算 | `test_coordinator_shutdown_includes_recovery_in_the_single_budget` | 集成 | — | — | — | ✔ | PASS |
| 28 | 用户并发不阻塞其他用户 | `test_claimed_pending_run_does_not_shadow_other_users`、`test_user_admission_is_atomic_and_does_not_block_other_users` | 集成 | ✔ | — | — | ✔ | PASS |
| 29 | pending 未过期审批不重试 | `test_recovery_takes_over_expired_running_and_skips_pending_approval` | 集成 | ✔ | — | — | ✔ | PASS |
| 30 | 单个坏 Run 不阻塞其他候选 | `test_one_inconsistent_run_does_not_block_other_recovery_candidates` | 集成 | ✔ | — | — | ✔ | PASS |
| 31 | 永久冲突跨重启不恢复 | #16 中两次新 Recovery 实例 + #17 | 集成 | ✔ | ✔ | — | ✔ | PASS |
| 32 | 瞬时故障不映射 FAILED | #18、#19；最终化 unavailable 分支 | 故障注入 | ✔ | ✔ | ✔ | ✔ | PASS |
| 33 | 最终 Checkpoint 只补终态不重跑 | `test_recovery_after_final_checkpoint_only_supplements_terminal_state` | 集成 | ✔ | ✔ | — | ✔ | PASS |
| 34 | 取消/Run 终态 fence | `test_cancelled_run_cannot_be_finished_by_executor` | 集成 | ✔ | — | — | ✔ | PASS |
| 35 | Shutdown 单预算/未确认 Handler | `test_shutdown_uses_single_budget_and_reports_unconfirmed_handler` | 集成 | ✔ | — | — | ✔ | PASS |
| 36 | Runtime 默认关闭/注入 Handler 非默认 | `test_graph_handler_is_not_default_wiring` | 集成 | ✔ | — | — | ✔ | PASS |
| 37 | Runtime Factory 三重 fail-closed | `test_runtime_factory_*`（3 项） | 单元 | — | — | — | ✔ | PASS |
| 38 | 应用启动无 Handler 失败关闭 | `test_application_startup_fails_closed_without_handler` | 集成 | ✔ | — | — | ✔ | PASS |
| 39 | 正式 Runtime 自动调度到终态 | `verify_batch03d` / “runtime: dispatcher claims pending Run…” | 验收 | ✔ | ✔ | — | ✔ | PASS |
| 40 | 外部副作用 exactly-once | — | — | — | — | — | — | **NOT COVERED（冻结语义明确不承诺 exactly-once）** |

其余 03-A/B/C 场景（租约、fencing、心跳、预算、Provider 预算、验证/Replan）继续由原
测试覆盖；最终全量 524 项无失败。

## N. 本轮发现与修复

| 编号 | 缺陷/风险 | 修复 |
|---|---|---|
| F-01 | Recovery 先取 lease 后等槽位，槽位满仍占用 ownership | 槽位先行；只读扫描；共享 slot 原语；失败恰好释放一次 |
| F-02 | 终态 COMMIT 歧义仅靠推理，无真实边界故障测试 | 真实 AsyncSession commit 前后注入 + 不可用工厂 |
| F-03 | 永久验证冲突会被 Recovery 无限重试 | 确定性冲突转 blocked failed，带 `finalization_blocked:` 审计 |
| F-04 | 失败终态可能留下 pending/running ToolCall | 失败提交前统一关闭/修复，不覆盖真实结果 |
| F-05 | 长期 pending 审批可能占满候选导致后续 Run 饥饿 | SQL 排除未过期 pending 审批的最多 20 候选 |
| F-06 | `_fail_inconsistent` 先 Run 后 Task，可能与取消交叉死锁 | 统一 Task → Run |
| F-07 | DeadLine 后迟到工具结果可能被写成成功 | 记 uncertain + reported_outcome，再抛 DeadlineExceeded |
| F-08 | 恢复停机未纳入统一预算 | Recovery 在剩余预算内停止，干净退出包含 `recovery_stopped` |
| F-09 | Runtime Factory 门禁缺少直接测试 | 新增 3 项 fail-closed 单元测试 |
| F-10 | `start_with_slot` 兼容旧测试可能传错 resume 参数 | resume=None 保持旧调用，非空才传 `resume=` |

## O. 回归与静态检查（最终）

```text
uv lock --check                                  Resolved 102 packages
uv run ruff check app tests scripts              All checks passed
uv run ruff format --check app tests scripts     169 files already formatted
uv run mypy app                                  Success: no issues (110 source files)
uv run pytest -q                                 524 passed in 178.98s
uv run alembic check (isolated temp DB)          No new upgrade operations detected
uv run python -m app.agent.checkpoint_cli setup  checkpoint setup: ok
uv run python -m app.agent.checkpoint_cli check  checkpoint check: ok
```

- 原 500 项测试全部保留；新增 24 项，总计 524。
- 无删除、跳过、弱化测试；无数据库 mock；提交歧义使用真实 PostgreSQL COMMIT 边界。
- pgserver 清理日志噪声（`I/O operation on closed file`）仍存在，不影响结果。

## P. VM / PostgreSQL 验收（最终）

| 脚本 | 结果 |
|---|---|
| `scripts/verify_batch03a_runtime.py` | **10/10 PASS** |
| `scripts/verify_batch03b_agent_graph.py` | **9/9 PASS** |
| `scripts/verify_batch03c_verification.py` | **11/11 PASS** |
| `scripts/verify_batch03d_approval_recovery.py` | **16/16 PASS** |

03-D 新增验收场景：无槽位不取 lease、释放后 takeover、COMMIT 前后歧义、永久冲突
可审计失败、取消/终态竞争、正式 Runtime 自动调度。所有数据库均为唯一临时库，
结束后 DROP；未触碰原 `taskforge` 业务库或 ShopPilot。

## Q. 安全边界复核

- 未提交 `.env`/密钥/Token；未输出 API Key、数据库密码；未修改 `.env`。
- 未调用真实千问；所有验收使用 FakeProvider/FakeTransport。
- 密码/Refresh Token/审批绑定/用户隔离约束未改变。
- 未新增公开 Run/Approval API、SSE、最终 assistant Message。
- 未新增 Worker/MQ/Celery/多 Agent；进程内 Semaphore 仍只代表本进程槽位。
- 未修改冻结 ADR、历史 Migration；无新增 Migration/依赖。
- 未执行 Git 写操作；未进入 Batch 04。

## R. 剩余风险与 Batch 04 交接

1. 审批决策后仍依赖 lease TTL + Recovery 扫描唤醒，存在固有延迟；Batch 04 可加内部
   通知，但不得绕过 lease/fence。
2. `finalization_blocked:*` 已可审计，但尚无人工审查队列/告警面板；Batch 04 可补
   运维可见性。
3. 瞬时终态提交失败按 TTL/扫描周期重试，没有单独的指数退避配置；不构成紧凑循环。
4. 真实千问协议未启用；Provider 仍需运维确认后显式开启。
5. 外部副作用仍为 at-least-once + uncertain，不承诺 exactly-once。
6. 恢复候选每批 20 条；极端大量竞争下可能延后下一批，但不改变正确性。
7. 无公开审批 API；Batch 04 才允许暴露。

## S. 最终结论

**CLOSED**

P1-01/P1-02/P1-03 均完成修复并有真实 PostgreSQL 测试证据；Approval/Interrupt/Resume、
Cancellation/Uncertain、Deadline 迟到结果、Finalization 成功门禁、Recovery 状态矩阵、
锁顺序与并发、Shutdown 统一预算、Runtime Factory 安全均已复核。全量 **524 项测试**
通过，Ruff/mypy/Alembic/Checkpoint CLI 通过，03-A/B/C/D VM 验收 **10/9/11/16** 全部
通过。未新增 Migration/依赖，未启用生产 Runtime，未调用真实千问，未执行 Git 写操作，
未进入 Batch 04。等待架构审查与人工 Git 归档。