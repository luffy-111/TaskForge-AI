# Phase 03-C Batch C-A-R-FIX 报告

**批次**：Phase 03-C / Batch C-A-R-FIX（ORM Identity Map 一致性根因修复）
**日期**：2026-12-06
**基线**：`main` / `cdb86a4936b860202de1a1bc790d45a5753415ff`（暂存区 Empty）
**授权**：仅修复 C-A-R 确认的 P1-01/P1-02 及经核实同根因的认证/准入路径

---

## A. Git 基线与实际修改范围

本轮没有 Git add/commit/push/reset/clean。C-A 原有未提交实现、设计文档和 C-A-R 复核报告
保持不变；本轮新增/修改如下。

### A.1 根因修复修改

```text
backend/app/repositories/user.py
backend/app/repositories/refresh_session.py
backend/app/services/auth.py
```

### A.2 新增测试

```text
backend/tests/integration/test_auth_identity_map.py
```

### A.3 新增报告

```text
docs/PHASE_03_C_BATCH_A_R_FIX_REPORT.md
```

未修改 Migration、依赖、`uv.lock`、前端、认证契约、Session Family Schema 或历史报告。
未连接真实 PostgreSQL/Redis/Qwen，未读取真实 `.env`，未执行真实账号变更。

---

## B. P1-01 / P1-02 根因

SQLAlchemy `Session` 的 identity map 会缓存普通 ORM 查询得到的实体。后续
`SELECT ... FOR UPDATE` 即使取得 PostgreSQL 行锁，默认也不会覆盖 identity map 中已加载
实体的属性。C-A 的锁内复检因此可能读取旧值：

- **P1-01 登录**：`get_by_email` 先加载 User；密码锁外校验；`get_by_id_for_update`
  返回同一缓存对象，`status/locked_until/password_hash` 仍是锁前值。临时锁定可被
  正确密码跳过；密码哈希变化的复检也无效（且原比较是同一对象自比较）。
- **P1-02 Refresh**：`get_by_hash` 先无锁读取 RefreshSession；`get_by_hash_for_update`
  返回同一缓存对象，`revoked_at/rotated_at/expires_at` 仍是锁前值。撤销/轮换/盗用检测
  可被在途刷新绕过；启用后旧 Refresh 可能重新轮换。

参考实现：`backend/app/services/approval.py:375-386` 已对审批行锁使用
`.execution_options(populate_existing=True)`，本轮沿用同一模式。

---

## C. 修复前复现证据

新增测试先于修复执行，真实隔离 PostgreSQL、独立连接、Event Gate：

```text
cd backend
uv run --locked pytest -q tests/integration/test_auth_identity_map.py
```

结果：**6 failed, 1 passed**（16.72s）。该次修复前运行尚未加入 pending-change
回归；加入后文件共 8 项测试，修复后全部通过。

失败项：

```text
T1 登录与临时锁定竞争          -> DID NOT RAISE AccountLockedError
T2 登录与密码哈希变化竞争      -> DID NOT RAISE InvalidCredentialsError
T3a 并发 Refresh（宽限期内）   -> stale rotated_at，测试失败
T3b 并发 Refresh（宽限期外）   -> 未进入 TokenReuseDetectedError
T4 强制下线与在途 Refresh      -> DID NOT RAISE InvalidTokenError
T5 禁用/启用与在途 Refresh     -> DID NOT RAISE InvalidTokenError
T6 Task Admission 状态新鲜度   -> PASS（标量状态查询，无同根因）
```

这与 C-A-R 报告中两个真实探针一致：登录锁定被绕过；撤销后 enable 的旧 Refresh
可换取新 Token。修复前的 C-A-R 完整证据保留在
`docs/PHASE_03_C_BATCH_A_REVIEW_REPORT.md`。

---

## D. 修复实现与锁序

### D.1 User 加锁读取

`UserRepository.get_by_id_for_update`：

```python
select(User)
    .where(User.id == user_id)
    .with_for_update()
    .execution_options(populate_existing=True)
```

加锁后强制用数据库当前行覆盖 identity map。登录、生命周期 disable/enable/revoke 使用同一
方法；不会改变 `User -> RefreshSession -> Audit/Job` 锁序。

### D.2 RefreshSession 加锁读取

`RefreshSessionRepository.get_by_hash_for_update` 同样增加
`.execution_options(populate_existing=True)`。Refresh 的锁内判断现在基于行锁保护下的
`revoked_at`/`rotated_at`/`expires_at`。

### D.3 登录密码哈希快照

`AuthService.login` 在密码校验通过后保存标量
`verified_password_hash = user.password_hash`，锁后与 `locked_user.password_hash` 比较。
原因：`locked_user` 与 `user` 可能是同一 identity-map 对象；直接比较
`locked_user.password_hash != user.password_hash` 永远为假。标量快照使并发密码变化
能够被真实拒绝。

### D.4 事务与未提交修改

- 不增加 commit；不改变调用方事务边界。
- 不设置全局 Session 配置，不使用 `expire_all()`。
- `populate_existing` 执行前 SQLAlchemy 会 autoflush 当前 Session 的合法未提交修改；
  本轮新增 `pending-change` 测试验证 pending `nickname` 不会被覆盖，而是先持久化再读取。
- 锁序保持 `User -> RefreshSession -> Audit/Job`；未引入 `RefreshSession -> User` 反向等待。
- 既有 10 秒 grace、盗用检测、logout 语义未修改。

---

## E. 同类风险定向排查矩阵

| 路径 | 锁前 ORM 实体加载 | 锁后同一实体 | Identity Map 风险 | 本轮处理 |
|---|---|---|---|---|
| `AuthService.login` User 锁 | 是，`get_by_email` | 是 | 是（P1-01） | `populate_existing` + 哈希标量快照 |
| `AuthService.refresh` User 锁 | 否（本 Session 首次 User 读取） | 是 | 防御性 | 同一 `get_by_id_for_update` 已刷新 |
| `AuthService.refresh` Session 锁 | 是，`get_by_hash` | 是 | 是（P1-02） | `populate_existing` |
| `AccountLifecycleService._lock_user` | 生产 CLI 无同一 Session 预读；测试可能 | 是 | 潜在 | 复用已修复的 `get_by_id_for_update` |
| 登录失败计数 `register_login_failure` | 否 | 否 | 无：Core UPDATE 原子条件 | 不修改 |
| 登录成功恢复 `register_login_success` | 否 | 否 | 无：Core UPDATE 条件 | 不修改 |
| `token_version` 递增 | 否 | 否 | 无：Core UPDATE + RETURNING | 不修改 |
| disable/enable/revoke | 生命周期 `_lock_user` | 是 | 由 User 修复覆盖 | 不额外修改 |
| Task Admission User 行锁 | 否；`User.id` 标量 | 否 | 无：标量查询 | T6 回归确认 |
| 既有 Logout | `get_by_hash`，随后直接 revoke | 否（无加锁复读） | 无同一锁读风险；并发 family 语义属 C-B | 不扩展 |
| `UserRepository.lock_user` / admission | 否；`User.id` 标量 | 否 | 无 | 不修改 |

结论：只修复能证明存在同根因的 User/RefreshSession 加锁读取及登录哈希快照；未扩展为
全项目 ORM 重构。未发现新的反向锁序或额外事务提交。

---

## F. 确定性并发测试结果

`backend/tests/integration/test_auth_identity_map.py` 共 **8 passed**（16.59s），包含：

- T1：登录读取 active、锁前暂停；独立事务设置 locked + 未来 `locked_until`；登录必须
  `AccountLockedError`，不新增 Refresh Session，状态保持 locked，锁定时间仍有效。
- T2：锁前正确密码校验；独立事务替换 `password_hash`；旧密码登录必须
  `InvalidCredentialsError`，不签发会话；新密码仍可登录。
- T3a：并发 Refresh 宽限期内，第二个请求锁内必须观察到第一次的 `rotated_at`；不得覆盖
  时间戳；仍按 10 秒 grace 安全再轮换。
- T3b：宽限期为 0 时，第二个请求必须进入 `TokenReuseDetectedError`，撤销全部 Session、
  递增 `token_version`，不签发新会话。
- T4：Refresh 初次查询后暂停；`revoke_user_sessions` 提交；Refresh 必须
  `InvalidTokenError`，不新增有效 Session。
- T5：Refresh 初次查询后暂停；disable → 测试夹具完成 Job → enable；原 Refresh 必须
  `InvalidTokenError`；旧 Session 保持撤销；重新正确密码登录可建立新会话。
- T6：Task Admission 在 User 行锁后读取标量 `status/deleted_at`，禁用提交后不得创建
  Task；该测试在修复前后均通过，证明无同根因。
- pending-change：`populate_existing` 前 autoflush 合法未提交修改，确认不会覆盖。

所有测试均使用真实隔离 PostgreSQL、独立 AsyncSession/连接、Event Gate；不依赖最终计数
单独判断，核心断言是锁内实际读取到的时间戳/状态。

---

## G. 聚焦及全量回归结果

### 聚焦回归（修复后）

```text
tests/integration/test_auth_identity_map.py
tests/integration/test_account_lifecycle_db.py
tests/integration/test_account_lifecycle_cli.py
tests/integration/test_migration_0004.py
tests/api/test_account_lifecycle_api.py
tests/unit/test_maintenance_cli.py
tests/api/test_auth_api.py
tests/api/test_sse_api.py
tests/integration/test_refresh_flow.py
tests/integration/test_task_admission_db.py
```

结果：**91 passed**（62.66s，exit 0）。

补充 Dispatcher/资源/迁移回归：

```text
tests/integration/test_fair_scheduler_runtime.py
tests/integration/test_coordinator_db.py
tests/integration/test_sse_streaming_db.py
tests/integration/test_db_resource_protection.py
tests/integration/test_migration_0003.py
tests/integration/test_users_db.py
tests/integration/test_tasks_db.py
```

结果：**96 passed**（73.88s，exit 0，1 个既有 Starlette 弃用警告）。

### 全量后端回归

```text
cd backend
uv run --locked pytest -q
```

结果：**1377 passed, 20 skipped, 3 warnings in 764.38s (0:12:44)**，exit 0。

- 20 skipped 均为 A2 真实 Redis opt-in 套件（要求 `TASKFORGE_TEST_REDIS_URL` 与
  `ALLOW=1`），按既有规则跳过，不计为 passed。
- 3 warnings 为既有依赖弃用提示（Starlette `BlockingPortal`、websockets legacy /
  `WebSocketServerProtocol`），不涉及本轮认证修复。
- 全量收集包含 `tests/capacity` 的 L1/L2/L3 与既有容量用例；容量运行使用各自独立的
  `capacity_run_id`，未执行额外未授权压力测试。

---

## H. 静态质量门禁

```text
uv run --locked ruff check .            -> All checks passed!
uv run --locked ruff format --check .   -> 289 files already formatted
uv run --locked mypy app                -> Success: no issues found in 140 source files
uv lock --check --offline               -> Resolved 102 packages
git diff --check                        -> exit 0（仅 Git LF→CRLF 提示）
```

未修改依赖或 `uv.lock`。

---

## I. 独立复核结论

独立只读 Reviewer Agent 已完成对本轮修复差异、新增测试、锁序与 identity-map 语义的
聚焦复核，未修改任何文件，未执行 Git 操作，未连接真实服务。

复核命令：

```text
cd backend
uv run --locked pytest -q   tests/integration/test_auth_identity_map.py   tests/integration/test_account_lifecycle_db.py   tests/api/test_account_lifecycle_api.py   tests/integration/test_refresh_flow.py   tests/api/test_auth_api.py
```

结果：**44 passed**（41.78s，exit 0）。

复核结论：

- **P1-01 = CLOSED**：`populate_existing` + 锁前 `verified_password_hash` 标量快照；
  T1/T2 修复前失败、修复后通过；锁定/哈希变化均被拒绝。
- **P1-02 = CLOSED**：RefreshSession 锁查询 `populate_existing`；T3a/T3b/T4/T5 覆盖
  宽限期、盗用检测、forced logout、disable→enable，修复前失败、修复后通过。
- 未发现新的 P0/P1/P2。
- 锁序保持 User → RefreshSession；无反向等待、无新增 commit、无全局 Session 配置修改、
  无 `expire_all()`、无事务边界变化。
- 既有 P2-03（Logout 单 Session/无 Family）仍为 C-B 范围，非本轮回归。
- P3（非阻断）：测试 Gate 在 repository 方法外层、测试引擎未显式固定 READ COMMITTED、
  早期 lockout 预检可能造成保守拒绝；均不影响本轮安全结论。

**独立复核：ARCHIVE_READY。**

---

## J. 剩余风险及 C-B/C-C 边界

- 历史已 disabled 账户仍没有补建取消 Job；C-C 需要 reconciliation。C-A 未实现 Job Runner。
- Migration downgrade 仍是 schema-only，不是业务回滚；审计/Job 历史会丢失（既有 P2）。
- 既有 Logout 只撤销指定 Refresh Session，不撤销并发刷新产生的后继 Session；
  Refresh-only Logout/Session Family 属 C-B，未在 C-A-R-FIX 实现。
- C-A 不主动停止 Runtime/工具/模型调用；在途请求边界不变，Task/Run 取消由 C-C 负责。
- 未运行未授权压力测试；全量 pytest 仅按既有收集规则执行一次。
- 未修改 Migration/依赖/前端；未连接真实业务服务。
- 独立复核 P3（非阻断）：确定性测试在 repository 方法外层设置 Gate，未覆盖“SELECT
  语句在行锁等待中暂停”的字面路径；测试引擎未显式固定 READ COMMITTED；早期 lockout
  预检在账户被并发解锁时可能造成保守拒绝。均为测试强度/可用性观察，不影响 P1 关闭。

---

## K. 最终归档文件清单

### 本轮修复

```text
backend/app/repositories/user.py
backend/app/repositories/refresh_session.py
backend/app/services/auth.py
backend/tests/integration/test_auth_identity_map.py
docs/PHASE_03_C_BATCH_A_R_FIX_REPORT.md
```

### C-A 既有未提交实现（归档时一并纳入）

```text
backend/app/models/__init__.py
backend/app/models/account_lifecycle.py
backend/app/repositories/account_lifecycle.py
backend/app/services/account_lifecycle.py
backend/app/cli/__init__.py
backend/app/cli/maintenance.py
backend/app/services/task.py
backend/tests/conftest.py
backend/migrations/versions/0004_account_lifecycle.py
backend/tests/api/test_account_lifecycle_api.py
backend/tests/integration/test_account_lifecycle_cli.py
backend/tests/integration/test_account_lifecycle_db.py
backend/tests/integration/test_migration_0004.py
backend/tests/unit/test_maintenance_cli.py
docs/PHASE_03_C_DESIGN.md
docs/PHASE_03_C_BATCH_A_REPORT.md
docs/PHASE_03_C_BATCH_A_REVIEW_REPORT.md
```

最终状态：

```text
P1-01 = CLOSED
P1-02 = CLOSED
C-A-R-FIX = PASS
C-A = ARCHIVE_READY
```

P1-01/P1-02 已由修复后确定性测试、91/96 聚焦回归、全量 **1377 passed / 20 skipped**
及独立复核关闭；未发现新增 P0/P1；静态门禁通过。本轮已停止，未执行 Git add/commit/
push/reset/clean，未进入 C-B，等待负责人正式 Git 归档授权。