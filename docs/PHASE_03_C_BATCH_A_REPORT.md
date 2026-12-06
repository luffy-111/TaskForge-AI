# Phase 03-C Batch A 实施报告

**批次**：Phase 03-C / Batch C-A（账户状态机与原子会话撤销）
**日期**：2026-12-06
**状态**：C-A = CLOSED（以本次正式归档提交成功为生效条件）
**Git**：随 Phase 03-C C-0/C-A 联合归档提交；本轮未执行 Push/Reset/Clean。

---

## A. 范围与基线

本批次只实施 C-A：

1. 账户状态机 `disable_user` / `enable_user` / `revoke_user_sessions`。
2. 账户级 Refresh Session 原子撤销与 `token_version` 递增。
3. 登录、刷新、任务准入与禁用并发时的事务/锁序修复。
4. 账户生命周期审计表与持久化禁用取消 Job。
5. 最小必要 Alembic Migration。
6. 受信任维护 CLI。
7. 单元、API 与真实隔离 PostgreSQL 并发/回滚测试。

明确未实施：C-B 的 Refresh-only Logout、Session Family、密码修改 API；C-C 的 Job 消费与 Runtime 任务取消；C-D/C-E；前端；依赖变更；真实 Qwen/Redis/业务数据库/`.env` 连接。

`docs/PHASE_03_C_DESIGN.md` 已追加 “Owner Decisions（2026-12-06 冻结）” 章节，记录本指令的 20 项正式决策；原始候选设计保留，未删除历史分析。

---

## B. 变更清单

### 新增

| 文件 | 内容 |
|---|---|
| `backend/app/models/account_lifecycle.py` | `AccountAuditEvent`、`AccountLifecycleJob` ORM 模型 |
| `backend/app/repositories/account_lifecycle.py` | 审计/Job 查询与写入、未完成 Job 计数 |
| `backend/app/services/account_lifecycle.py` | 账户状态机、原子撤销、审计/Job 写入 |
| `backend/app/cli/__init__.py` | 受信任 CLI 包入口 |
| `backend/app/cli/maintenance.py` | `account disable-user` / `enable-user` / `revoke-user-sessions` |
| `backend/migrations/versions/0004_account_lifecycle.py` | `0004_account_lifecycle` Migration |
| `backend/tests/unit/test_maintenance_cli.py` | CLI 参数、Dry Run 投影与输出安全单元测试 |
| `backend/tests/integration/test_account_lifecycle_db.py` | 真实 PostgreSQL 状态机、回滚、锁序与并发测试 |
| `backend/tests/integration/test_account_lifecycle_cli.py` | CLI Dry Run / Apply 真实数据库测试 |
| `backend/tests/integration/test_migration_0004.py` | 0004 表、索引、约束测试 |
| `backend/tests/api/test_account_lifecycle_api.py` | 禁用/启用后旧 Access/Refresh Token 的 API 测试 |

### 修改

| 文件 | 变更 |
|---|---|
| `backend/app/models/__init__.py` | 导入并导出新模型，保证 Alembic/测试元数据完整 |
| `backend/app/repositories/user.py` | 新增 `get_by_id_for_update` / `get_by_id_any`；登录成功/失败更新改为排除 `disabled` 与软删除 |
| `backend/app/repositories/refresh_session.py` | 新增 `count_active_for_user` |
| `backend/app/services/auth.py` | 登录密码校验后重锁用户并复检；刷新改为 `User -> RefreshSession` 锁序 |
| `backend/app/services/task.py` | 任务准入持有用户行锁后复检 `disabled` / 软删除 |
| `backend/tests/conftest.py` | `TABLES` 增加 `account_lifecycle_jobs`、`account_audit_events` |
| `docs/PHASE_03_C_DESIGN.md` | 追加 Owner Decisions（20 项），保留原始设计 |

未修改：生产 API 路由、JWT 配置、Argon2、数据库历史 Migration、依赖/`uv.lock`、前端、Runtime/Graph/Provider、Phase 03-B A1/A2/B/C/D/E 契约与历史报告。

---

## C. 数据模型与 Migration

### `account_audit_events`

- `id` UUID 主键；`user_id` FK `users(id) ON DELETE CASCADE`。
- `actor_type`：`cli` / `system` / `self`。
- `actor_id`（≤200）、`action`（`disable_user` / `enable_user` / `revoke_sessions`）、`reason`。
- `old_status` / `new_status`（`active` / `locked` / `disabled`）。
- `old_token_version` / `new_token_version`，`CHECK new >= old`。
- `revoked_session_count >= 0`。
- `operation_id` 可空、唯一索引，作为显式幂等边界。
- `created_at`；索引 `(user_id, created_at)`。
- 不保存 IP、User-Agent、邮箱、密码哈希、Token 或请求体。

### `account_lifecycle_jobs`

- `id`、`user_id`、`audit_event_id`（唯一，FK 审计）。
- `action='cancel_active_tasks'`、`status`（`pending` / `running` / `completed` / `failed`）。
- `attempts`、`last_error`、`payload` JSONB、`started_at` / `completed_at` / `created_at` / `updated_at`。
- 部分唯一索引 `uk_account_jobs_unfinished(user_id, action)`，仅约束
  `pending/running/failed`；Job 完成后允许后续合法禁用周期创建新 Job。
- C-A 只创建 `pending` Job，不消费、不执行取消。

Migration：`0004_account_lifecycle`，`down_revision = 0003_runtime_domain`。升级在隔离 pgserver 中由测试夹具执行；`alembic check` 在现有 Migration 测试中通过，确认模型与 Schema 未漂移。未连接真实业务数据库。

---

## D. 账户状态机

### 禁用

在调用方事务内：

1. `SELECT ... FOR UPDATE` 锁定 `users` 行（含软删除，用于拒绝）。
2. 已软删除 → `InvalidStateError`。
3. 已 `disabled` → 幂等 no-op，不新增审计/Job，不递增版本。
4. 指定 `operation_id` 且已存在、且当前 `token_version` 仍与该操作结果一致 → 返回原
   审计/Job 结果，标注 `replayed=True`；若已被后续生命周期动作超越则拒绝为冲突。
5. 置 `status='disabled'`，清空 `locked_until`。
6. 撤销该用户全部未撤销 Refresh Session。
7. 原子递增 `token_version`。
8. 写入审计。
9. 写入唯一 `pending` 取消 Job。
10. 任一步异常由调用方回滚整个事务。

### 启用

1. 锁定用户未删除。
2. `operation_id` 重放优先返回原结果；若已被后续生命周期动作超越则拒绝。
3. 存在 `pending/running/failed` Job → `InvalidStateError`，禁止启用。
4. 已 `active` → no-op；`locked` 不允许直接启用。
5. `disabled -> active`，清空 `login_fail_count` / `locked_until`。
6. 再次撤销全部 Session、递增 `token_version`、写审计。
7. 不恢复旧 Session、旧 Access Token 或旧任务。

### 强制下线

- 锁定用户未删除；`operation_id` 重放优先。
- 状态不变，撤销全部 Session、递增 `token_version`、写审计。
- 可重复执行；每次产生独立审计与版本递增。

---

## E. 锁序与认证事务

固定顺序：`User -> RefreshSession -> Audit/Job`。

- **登录**：先按邮箱读取与校验密码（不持锁）；通过后 `SELECT users FOR UPDATE`，
  复检软删除、`disabled`、密码哈希是否变化、锁定窗口；再执行带 `status != 'disabled'`
  条件的成功更新。登录成功不会把并发禁用覆盖回 `active`。
- **刷新**：先无锁读取 Refresh Session 取得 `user_id`；锁 `users` 行并复检；再锁
  Refresh Session 行并复检归属。禁用后刷新失败，不轮换、不签发新 Token。
- **登录失败计数**：`register_login_failure` 与锁定更新均带
  `deleted_at IS NULL AND status != 'disabled'` 条件；禁用状态不会被失败计数或锁定覆盖。
- **任务准入**：沿用 `全局 Advisory -> User -> Task/Run`；在既有用户行锁内新增
  `status` / `deleted_at` 复检，禁用后不能创建新 Task/Run。账户生命周期事务不获取全局
  Advisory 锁，不形成反向锁序。
- **Token 失效**：禁用/启用/强制下线均递增 `token_version`，REST 认证继续拒绝旧
  Access Token；Refresh Session 全部撤销。

---

## F. 审计与 Job 原子性

- 审计、Job 与账户状态/会话撤销在同一事务内写入；审计 `add_audit` 与 `add_job` 均
  `flush`，但 Service 不提交，由调用方决定提交或回滚。
- 审计失败（数据库约束/长度）与 Job 失败均通过真实回滚测试验证：用户状态、会话
  撤销、`token_version`、审计、Job 全部不落库。
- Job 部分唯一索引在数据库层保证同一用户同一动作最多一个未完成 Job；并发/重启不会
  产生重复 Job。
- C-A 不改变 Runtime/Dispatcher/Recovery；Job 的消费、重试和启用前置检查的解除由
  C-C 实现。

---

## G. 维护 CLI

命令：

```text
uv run python -m app.cli.maintenance account disable-user \
  --user-id <uuid> --actor <声明> --reason <原因> [--request-id <id>] [--apply]
uv run python -m app.cli.maintenance account enable-user ...
uv run python -m app.cli.maintenance account revoke-user-sessions ...
```

- 默认 Dry Run；只有显式 `--apply` 才提交。
- Dry Run 返回当前状态、有效 Session 数、未完成 Job 数、是否会产生变更及阻断原因。
- `--actor` 为审计声明，不是已认证管理员身份；无密码参数。
- 复用 `AccountLifecycleService`，不直接写 SQL。
- 结构化 JSON 输出；不输出邮箱、密码哈希、Access/Refresh Token 或驱动错误细节。
- 退出码：`0` 成功/正常 Dry Run，`1` 内部错误/超时，`3` 用户不存在，
  `4` 状态冲突；参数错误由 argparse 返回 `2`。
- 30 秒总超时；数据库连接使用既有 5 秒语句 / 2 秒锁 / 有界连接池配置。
- 未提供公开 Admin HTTP API、RBAC 或独立管理员认证。

---

## H. 测试证据

### 聚焦 C-A 测试

```text
uv run --locked pytest -q \
  tests/unit/test_maintenance_cli.py \
  tests/integration/test_migration_0004.py \
  tests/integration/test_account_lifecycle_db.py \
  tests/integration/test_account_lifecycle_cli.py \
  tests/api/test_account_lifecycle_api.py
```

结果：**40 passed**（31.17s，exit 0）。

覆盖：

- 状态矩阵：禁用/启用/强制下线、已禁用 no-op、`locked` 禁止启用、禁用 `locked`
  清锁、软删除拒绝。
- `operation_id` 重放、跨动作复用拒绝、跨生命周期周期的过期重放拒绝、重复禁用
  不重复 Job/不递增版本。
- 禁用后旧 Session 全部撤销、`token_version` 递增；启用后旧 Session 仍撤销。
- 审计字段、状态迁移、撤销数量、审计/Job 关联。
- 审计插入失败与 Job 插入失败的真实 PostgreSQL 回滚。
- `uk_account_jobs_unfinished` 部分唯一索引：未完成 Job 唯一；完成后允许下一周期。
- 迁移表、索引、CHECK 约束与 0004 结构。
- CLI Dry Run 不写库、Apply 写审计/Job、未完成 Job 时启用阻断、未知用户退出码、
  输出无凭据/PII。
- API：禁用后旧 Access 401、旧 Refresh 401、登录 401；启用后旧 Token 仍 401，
  新登录与新 Access 正常。

### 真实并发/锁序测试

均使用真实隔离 PostgreSQL、独立连接与显式事务/事件门闩，不以仅最终计数代替：

- 登录在密码校验后被门闩暂停；并发禁用提交后，登录在用户行锁内复检并失败，未创建
  Refresh Session。
- 刷新在读取 Session 后被门闩暂停；并发禁用提交后，刷新在用户锁内失败，旧 Session
  保持撤销且未轮换。
- 失败登录计数更新与禁用竞争；条件更新不覆盖 `disabled`，`login_fail_count` 不变。
- 任务准入在等待用户行锁时暂停；禁用提交后，准入取得锁并拒绝创建 Task/Run。
- 禁用已轮换 Token 后重放：不签发新 Token，不触发复用签发路径。
- 审计/Job 失败整体回滚（真实数据库约束与异常注入）。

### 受影响回归

```text
uv run --locked pytest -q \
  tests/api/test_auth_api.py \
  tests/api/test_sse_api.py \
  tests/api/test_tasks_api.py \
  tests/integration/test_refresh_flow.py \
  tests/integration/test_users_db.py \
  tests/integration/test_task_admission_db.py \
  tests/integration/test_fair_scheduling_db.py \
  tests/integration/test_db_resource_protection.py \
  tests/integration/test_migration_0003.py \
  tests/unit/test_rate_limit_service.py
```

结果：**101 passed**（80.02s，exit 0，1 个既有 Starlette 弃用警告）。

补充 Dispatcher/Runtime 与 SSE 流式回归：

```text
uv run --locked pytest -q   tests/integration/test_fair_scheduler_runtime.py   tests/integration/test_coordinator_db.py   tests/integration/test_sse_streaming_db.py
```

结果：**58 passed**（39.64s，exit 0）。

覆盖 Auth/Refresh/Logout、用户状态 REST 认证、SSE 身份复核与流式读取、Task Admission、
公平调度 Dispatcher/Coordinator、数据库资源保护、0003 迁移与 `alembic check`、A2 普通
限流逻辑。未运行全量 Phase 03-B 容量压测。

### 静态门禁

```text
uv run --locked ruff check .            # All checks passed
uv run --locked ruff format --check .   # 288 files already formatted
uv run --locked mypy app                # Success: no issues found in 140 source files
uv lock --check --offline               # Resolved 102 packages
git diff --check                        # exit 0（仅 Git CRLF 行尾提示）
```

未修改 `uv.lock` 或依赖。

---

## I. 安全边界核对

- 不新增公开 Admin API/RBAC；CLI 仅面向具有主机/数据库访问权限的受信任操作者。
- 不提交/输出密码、Token、密钥；CLI 输出经过结构化白名单。
- 密码哈希仍为 Argon2；Refresh Token 仍只存 SHA-256 哈希；JWT/Refresh 有效期未改。
- 审计不保存 IP/User-Agent/PII。
- 禁用后旧 Access Token 因 `token_version` 失效；旧 Refresh Token 因撤销 + 禁用复检失败。
- 禁用/启用/强制下线均在 Service 事务内完成；失败不产生部分状态。
- 未连接真实 PostgreSQL/Redis/Qwen，未读取真实 `.env`，未调用真实模型。
- 未修改前端、依赖、公开 API、Runtime/Graph/Provider、Phase 03-B 历史证据。
- 未执行任何真实禁用、任务取消或数据清理；测试仅操作隔离 pgserver。

---

## J. 未完成项与风险

1. **Job 尚未消费**：C-A 创建 `pending` Job；在 C-C 实现前，真实环境中的禁用账户会因
   未完成 Job 无法被启用。这是设计前置条件，不是缺陷；运维需等待 C-C 或按批准流程
   处理。
2. **历史已禁用账户无 Job**：C-A 只对新禁用创建 Job；既往已 `disabled` 且存在活动
   任务的账户不会被本批次补建取消 Job。C-C 需考虑历史数据 reconciliation。
3. **审计不可变仅在应用层**：未增加数据库 UPDATE/DELETE 拒绝触发器；当前无更新接口。
4. **`operation_id` 跨用户冲突**：不同用户复用同一 `operation_id` 时由唯一索引拒绝，
   CLI 返回通用内部错误；未新增公开错误码。
5. **CLI 长事务边界**：账户 Session 极多时可能触及 5 秒语句超时；属于既有有界资源
   保护，失败整体回滚。
6. **未运行全量后端套件**：按本批次授权只运行聚焦与受影响回归；不将 40/101 表述为
   全量结果。
7. **未执行 Migration downgrade 专项**：0004 升级与约束已由真实 pgserver 验证；
   `0003` 迁移测试的 downgrade 路径会经过 0004 降级，但未单独断言审计数据保留策略。
8. C-B/C-C 依赖：Refresh-only Logout、Session Family、密码修改、Job 消费/重试、Runtime
   安全取消均未实现。

---

## K. C-B / C-C 交接约束

- **C-B**：不得把旧会话通过 `family_id=id` 伪装为历史 Family；迁移必须撤销旧会话并
  使旧 Access Token 失效；Logout 改为 Refresh-only；密码修改支持但不引入忘记密码/
  邮件/短信/MFA；不引入绝对期限或每用户 Session 上限。
- **C-C**：只消费 `account_lifecycle_jobs` 中 `pending/running/failed` Job；安全取消
  必须保留真实终态与工具证据；不得伪造 exactly-once；启用仍受未完成 Job 阻断，直到
  Job 达到允许状态。
- **C-D/C-E**：继续遵守 Owner Decisions 第 10–17 项；本批次未实现清理与软删除。

---

## L. 文档

- `docs/PHASE_03_C_DESIGN.md`：保留原始 A–O 设计，追加 20 项 Owner Decisions。
- 本报告：`docs/PHASE_03_C_BATCH_A_REPORT.md`。
- 归档时更新 `AGENTS.md` 状态；历史阶段报告、ADR、README/SECURITY 文档未修改。

- **格式例外**：`docs/PHASE_03_C_DESIGN.md` 头部第 3–7 行的 Markdown 行尾双空格为
  有意的强制换行；`git diff --cached --check` 仅报告这些 Markdown 空格。代码路径
  （`git diff --cached --check -- backend`）无 whitespace 错误。

---

## M. 最终状态

```text
Phase 03-C = IN_PROGRESS
C-0 = CLOSED
C-A Implementation = COMPLETE
C-A-R（历史）= FAIL（P1-01 / P1-02）
P1-01 = CLOSED
P1-02 = CLOSED
C-A-R-FIX = PASS
C-A = CLOSED
C-B = READY_TO_START
C-C/C-D/C-E = NOT_STARTED
```

以上 CLOSED 状态以本次正式归档提交成功为生效条件。历史 C-A-R FAIL 结论保留，不改写为
PASS。

归档收口记录：

1. 根因：SQLAlchemy Session Identity Map 缓存普通 ORM 实体；`SELECT ... FOR UPDATE`
   取得 PostgreSQL 行锁时不自动刷新旧属性，导致登录/Refresh 锁内复检读取旧状态。
2. 修复：User 与 RefreshSession 的 `with_for_update()` 查询增加
   `.execution_options(populate_existing=True)`。
3. 修复：`AuthService.login` 锁前保存 `verified_password_hash` 标量，锁后比较最新哈希。
4. 修复前确定性测试：**6 failed / 1 passed**（T1/T2/T3a/T3b/T4/T5 复现 P1；T6 无同根因）。
5. 修复后专项：**8 passed**；C-A 聚焦 **91 passed**；Dispatcher/资源/迁移补充
   **96 passed**。
6. 全量后端：**1377 passed / 20 skipped / 3 warnings**（764.38s，exit 0）。
7. 20 项 skipped 为 A2 真实 Redis opt-in；3 warnings 为既有 Starlette/websockets
   弃用提示。
8. 锁序：`User -> RefreshSession -> Audit/Job`；未引入反向等待。
9. Migration：`0004_account_lifecycle`（`0003_runtime_domain` 之后）；真实业务数据库
   未升级。
10. 禁用取消 Job：C-A 只创建 `pending` Job，C-C 尚未实现消费/重试/Runtime 取消。
11. 未完成 Job（pending/running/failed）时禁止重新启用。
12. 历史已 `disabled` 用户尚未补建取消 Job；C-C 需要 reconciliation。

未实现边界：Refresh-only Logout、Session Family、密码修改 API、Job Runner、Runtime
任务取消、软删除、保留期清理、SSE `history_expired`、Checkpoint 删除、公开 Admin
API/RBAC、多实例/Worker/MQ 均未实现。C-A 维护 CLI 尚不用于真实账号禁用操作，等待 C-C
完成任务治理闭环。本轮未 Push，未进入 C-B。