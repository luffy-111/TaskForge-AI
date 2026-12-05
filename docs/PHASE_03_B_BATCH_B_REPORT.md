# Phase 03-B Batch B — Pending Queue Capacity & Transactional Admission Control

日期：2026-12-05
状态：**Batch B Implementation = CLOSED；Batch B-R = PASS；Batch B 工程验收 = CLOSED
（以本轮归档提交成功为前提）；03-B-C = READY_TO_START**

## A. 基线

- 分支：`main`
- HEAD：`e43dab51efca48baa978cde0b0ed71513da41c7e`
  （安全（03-B-A2）：实现 Redis 分布式限流与熔断保护）
- 本批次全部变更为工作区未提交交付物；未执行 `git add/commit/push`。
- 未修改 Schema、Migration、依赖、`uv.lock`、ADR、真实 `.env`、历史账本、
  Evidence、截图或 A2 限流算法/熔断实现。

## B. 目标与范围

实现以下准入控制，并保持既有执行并发语义不变：

1. 单用户 Pending 任务上限（默认 10）。
2. 全局 Pending 任务上限（默认 100）。
3. 容量检查与 Task/首个 Run/可选 USER Message 写入在真实 PostgreSQL 同一事务内原子完成。
4. 合法幂等重放先于业务容量判断，不因执行中/Pending 已满被 429 拒绝。
5. 修复 Conversation “计数 + 创建”并发竞争（复用用户行锁）。
6. Task/Run/Message 任一写入失败时整笔事务回滚。
7. 真实 PostgreSQL 并发集成验收（pgserver 临时实例），不使用 SQLite 或 mock。
8. 配置、错误码、前端映射与文档同步。

Pending（`status=pending`）与执行中（`running` + `waiting_approval`）是独立口径；
`max_user_concurrent=3`、本进程 Semaphore 5、活动会话 100、A2 请求限流 10/min 均未改变。

## C. 配置

`backend/app/core/config.py` 新增：

| 配置 | 默认值 | 约束 |
|---|---|---|
| `MAX_USER_PENDING_TASKS` | 10 | 正整数，`≤ MAX_GLOBAL_PENDING_TASKS` |
| `MAX_GLOBAL_PENDING_TASKS` | 100 | 正整数 |
| `TASK_ADMISSION_LOCK_TIMEOUT_SECONDS` | 2.0 | 有限正数，≤ 30 |

- 无“关闭准入”开关；production 不能通过非法配置放宽或关闭准入。
- 交叉校验 `max_user_pending_tasks <= max_global_pending_tasks` 在 Settings 构造时
  fail-closed。
- `.env.example` 已补充三项及注释；未读取或修改真实 `.env`。

## D. 数据模型与计数口径

未新增表、列、索引或 Migration。容量查询复用既有模型与索引：

- 单用户 Pending：`Task.user_id = ? AND deleted_at IS NULL AND status = 'pending'`
  （`idx_tasks_user_status`）。
- 全局 Pending：`deleted_at IS NULL AND status = 'pending'`（`idx_tasks_status`）。
- 执行中仍按 `count_executing()`（`running` + `waiting_approval`）。

Task（`pending`）与初始 Run（`pending`）分开计数，但不重复计数：Pending 准入只统计
Task，避免把同一任务的首个 Run 算成两个名额。

## E. 事务与锁

新增 `backend/app/core/admission.py`：

- `pg_advisory_xact_lock(namespace, key)`，常量
  `ADMISSION_LOCK_NAMESPACE = 0x54464200`、`GLOBAL_TASK_ADMISSION_KEY = 1`；
  不使用 Python `hash()`，不使用 session 级锁。
- `set_config('lock_timeout', '<ms>', true)` 为事务本地设置；获取锁成功后恢复为 `0`，
  不影响该连接后续默认行为。
- 全局锁与用户行锁等待均有界；SQLSTATE `55P03`（`lock_not_timeout`）映射为
  `ServiceUnavailableError` → HTTP `503` / `50301`，不伪装成容量 `429`。
- 注解链检查同时接受 asyncpg 原始异常或 SQLAlchemy 包装异常的 `sqlstate`/`pgcode`，
  不直接导入无类型标记的 asyncpg。

`TaskService.create()` 顺序：

1. 校验 Conversation（只读，不持锁）。
2. 构造 config 与规范化指纹。
3. 快速幂等查找：同 Key 同指纹立即返回既有 Task（不占容量）。
4. 获取全局准入锁。
5. 获取用户行锁（有界等待）。
6. 锁内再次幂等检查（防止等待期间其他事务已创建）。
7. 执行中上限 → `42902`。
8. 用户 Pending 上限 → `42903`。
9. 全局 Pending 上限 → `42904`。
10. 同事务写入 Task → 首个 Run → 可选 USER Message。
11. 由 `get_db` 在 handler 成功后统一提交；异常回滚。

锁顺序固定为 **全局准入锁 → 用户行锁**，与 Dispatcher `claim_next_pending`
（用户行锁 → Run 行锁）不构成反向路径；持锁期间不调用 Redis、Qwen 或网络 I/O。

## F. 幂等语义

- 同用户、同 `Idempotency-Key`、同规范化指纹：返回既有 Task，HTTP 仍为 `201`，
  `created=False`；不新建 Task/Run/Message，不占用新容量。
- 执行中已满或 Pending 已满时，合法重放仍成功（有真实 PostgreSQL 测试覆盖）。
- 同 Key 不同指纹：`409` / `40904`，优先于容量判断。
- 并发同 Key：全局锁 + 用户行锁 + 锁内二次检查保证只创建一个 Task、一个初始 Run、
  一条 USER Message（真实并发测试覆盖 6 路并发）。
- A2 用户级限流在认证依赖中先执行，`42901` 仍可能先于业务幂等/容量返回；本批次未改变
  该顺序。

## G. 错误契约

新增：

| 错误码 | HTTP | 语义 |
|---|---|---|
| `42903` | 429 | 同一用户 Pending 任务数达上限 |
| `42904` | 429 | 系统全局 Pending 任务数达上限 |

保留：`42901`（A2 请求限流）、`42902`（执行中并发）、`40904`（幂等冲突）。
新增 `50301` 在任务创建场景的语义：准入锁等待超时；不返回伪造的 429、`Retry-After`
或配额头。前端 `frontend/src/lib/errors.ts` 已增加 42903/42904 中文映射；A2 的
42901 与业务 42902 映射未变。

## H. 容量释放与历史数据

- 容量随 Task 离开 `pending` 自然释放，无计数器、无补偿任务、无后台扣减。
- 历史已超限数据不迁移、不删除、不强制取消；仍可查询、执行、取消。
- 历史超限数据只阻止“新的准入”，不会让 Recovery/Dispatcher 因当前配置而丢弃任务。
- Pending 上限是准入限制，不是数据库绝对不变量。

## I. Conversation 并发

`ConversationService.create()` 在 `count_active()` 之前锁定用户行：

- 同一用户并发“计数 + 创建”串行化，最多 100 条；超出仍返回既有 `40901`
  （`ConflictError`）。
- 不同用户使用不同用户行，不互相竞争。
- active/deleted/archived 计数语义与错误契约未改变。
- 该锁未使用本批次的全局准入锁，避免与任务创建共享全局锁造成无关串行化。

## J. 前端

- `frontend/src/lib/errors.ts`：新增 `42903`、`42904` 中文提示。
- `frontend/tests/unit/labels-errors-format.spec.ts`：新增两条断言。
- 未修改页面、状态机、Token 存储、SSE 或任何生产架构。

## K. 测试证据

### K.1 新增真实 PostgreSQL 集成测试

`backend/tests/integration/test_task_admission_db.py`（13 项，pgserver 临时实例）：

| 场景 | 断言 |
|---|---|
| 单用户 Pending 并发（上限 3，8 路） | 恰好 3 成功、5 个 `42903`；Task/Run 均为 3 |
| 全局 Pending 并发（上限 5，双用户 10 路） | 恰好 5 成功、5 个 `42904`；Task/Run 均为 5 |
| 并发幂等（6 路同 Key 同指纹） | 同一 Task；创建成功 1 次；Task/Run/USER Message 各 1 |
| 容量满时的合法重放 | 重放成功；执行中上限满也不影响 |
| 同 Key 不同指纹 | `40904`，不被容量错误掩盖 |
| Pending 释放 | Task 转 `running` 后新任务可准入 |
| 历史超限 | 旧数据保留，新准入被 `42903` 拒绝 |
| Run 创建失败 | Task/Run/Message 全部回滚 |
| Message 创建失败 | Task/Run/Message 全部回滚 |
| 全局准入锁超时 | `503/50301`；释放后重试成功 |
| 用户行锁超时 | `503/50301`；无业务写入 |
| Conversation 并发（95 预置 + 10 路） | 恰好 5 成功、总数 100；其他用户不受影响 |
| 持全局锁时 Dispatcher 领取 | 2 秒内成功领取，不需全局准入锁 |

### K.2 新增 API 测试

`backend/tests/api/test_task_capacity_api.py`（7 项，真实 FastAPI + PostgreSQL）：

- 正常创建 `201`，产生一个 pending Task。
- 用户 Pending 上限 → `429/42903`，无新增 Task/Run。
- 全局 Pending 上限 → `429/42904`。
- 合法幂等重放 → 同一 Task，`201`，仅一条记录。
- 幂等冲突 → `409/40904`。
- 执行中上限 → `429/42902`（先于 Pending 判断）。
- 全局准入锁超时 → `503/50301`、无写入、释放后重试 `201`。

### K.3 测试结果

| 测试 | 结果 |
|---|---|
| 新增集成 + API | **20 passed** |
| 任务/会话 API + Settings 回归 | **133 passed** |
| 前端 Vitest | **34 files / 271 passed** |
| 后端全量 | **1119 passed, 20 skipped, 2 warnings**（693.61s，exit 0；跳过项为未提供测试 Redis 的真实 Redis 集成套件） |

真实 Redis 集成测试在本轮未设置 `TASKFORGE_TEST_REDIS_URL`，
按既有设计跳过（未连接 Redis，未启动/清理容器）。

### K.4 B-R 独立复核证据

- 聚焦专项：`tests/integration/test_task_admission_db.py` +
  `tests/api/test_task_capacity_api.py` + `tests/unit/test_settings.py`
  → **138 passed**（32.66s，exit 0）。
- 前端聚焦：`labels-errors-format.spec.ts` → **1 file / 16 passed**。
- Ruff check / format（**258 files**）、mypy app（**133 source files**）、
  `uv lock --check --offline`（**102 packages**）、`git diff --check` 全部通过。
- 独立真实 PostgreSQL 探测确认：READ COMMITTED；锁等待后可见事务 A 已提交的 Pending；
  `pg_locks` 中存在 granted 的 advisory ExclusiveLock；全局/用户行锁超时均为
  `503/50301`；取消、回滚后锁释放；连接池复用无 `lock_timeout` 残留；不同用户同 Key
  隔离；HTTP 取消后等待锁清空且后续创建 `201`。
- 结论：**ARCHIVE_READY**；P0 = 0、P1 = 0、无阻断归档的 P2。
- B-R 未重跑 1119 项全量；实施阶段全量证据保持不变。

## L. 质量门禁

| 门禁 | 结果 |
|---|---|
| Ruff check | 通过（258 files） |
| Ruff format --check | 通过（258 files） |
| mypy app | 通过（133 source files） |
| `uv lock --check` | 通过（102 packages） |
| `git diff --check` | 通过 |
| 前端 type-check / lint / format:check | 通过 |
| 前端 build | 通过（`vue-tsc --noEmit && vite build`，exit 0） |

## M. 安全边界与未变更项

未修改：Schema/Migration、A2 限流算法与熔断、Agent Graph、
Planner/Executor/Verifier/Replanner、Checkpoint Fencing、租约/Recovery 核心、
Dispatcher 公平调度、Provider 预算、JWT 契约、历史账本/Evidence/截图、依赖与
`uv.lock`。未调用真实 Qwen，未读取真实 `.env`，未连接真实业务 PostgreSQL/Redis，
未执行 Git 写操作，未进入 03-B-C。

## N. 风险与遗留

### P2

1. 全局及用户行锁获取后的 Conversation `FOR UPDATE`、INSERT、FK 等待等不受当前
   2 秒 `lock_timeout` 约束；准入事务尚未建立完整的有界执行保障。归入
   **03-B-D 资源与数据库等待边界治理**。
2. 准入正确性依赖 PostgreSQL **READ COMMITTED**。当前真实测试已确认，但应用尚未
   显式固定隔离级别；READ COMMITTED 必须作为后续**生产部署门禁**，不能仅作为普通
   性能建议。归入 **03-B-D**。
3. `ConversationService` 与 Dispatcher 的用户行锁等待尚未独立设置超时；归入
   **03-B-D**。
4. 全局准入锁串行化所有新任务创建，生产高并发容量尚未验证；归入
   **03-B-E 容量测试**。

### P3

1. `_is_lock_timeout` 的异常原因链识别存在理论边界。
2. 非生产验收脚本直接调用 `TaskRepository`，绕过正式准入路径。
3. 并发同 Key 不同 fingerprint 尚无专门并发测试。
4. A2 真实 Redis 套件本轮未执行（20 项 skipped，不得描述为本轮 PASS）。
5. 禁用用户的 Pending Task 仍可能占用全局名额；建议在 Batch C 核实其调度与资源
   占用，但不得擅自删除历史任务。
6. B-R 未重新执行完整后端回归，实施阶段 1119 项全量证据为历史证据。

其他历史 A2 风险及 Phase 03-A 凭据安全事件保持原有状态，不因本批次归档改变。

## O. 文档更新

- `docs/API.md`：错误码表、任务创建准入/幂等语义、状态码与错误码；补充幂等 Key
  同用户作用域、容量拒绝优先级（42902 → 42903 → 42904）、幂等判断先于容量判断、
  A2 42901 可先行及容量拒绝不伪造 `Retry-After`。
- `docs/SECURITY.md`：新增 7.2.1 任务准入与 Pending 容量；区分
  42901/42902/42903/42904；明确 2 秒 `lock_timeout` 仅覆盖全局 advisory lock 与
  用户行锁获取，获取完成后恢复为 0，不是整个准入事务的执行时间上限。
- `docs/ARCHITECTURE.md`：5.2.2 增加 Pending 配置与锁序说明。
- `AGENTS.md`：记录本批次状态与证据。
- 本报告。

## P. 最终状态

**03-B-B CLOSED — 03-B-C READY_TO_START**

Batch B Implementation = CLOSED；Batch B-R = PASS；Batch B 工程验收 = CLOSED
（以本轮归档提交成功为前提）。未自动进入 03-B-C。