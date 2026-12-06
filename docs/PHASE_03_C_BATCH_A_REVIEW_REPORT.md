# Phase 03-C Batch C-A-R 独立工程复核报告

**批次**：Phase 03-C / Batch C-A-R（C-A 独立工程复核）
**日期**：2026-12-06
**复核对象**：`IMPLEMENTATION_COMPLETE — READY_FOR_REVIEW`
**复核方式**：只读代码审查 + 独立只读 Reviewer Agent + 隔离 pgserver 真实并发探针
**最终结论**：

```text
C-A-R = FAIL
C-A = ARCHIVE_BLOCKED
```

本轮未修改任何生产代码、Migration、测试或设计文档；未执行 Git add/commit/push/reset/clean；
未读取真实 `.env`，未连接真实 PostgreSQL/Redis/Qwen，未对真实用户执行禁用/启用或数据删除。
唯一新增文件为本报告。

---

## A. Git 基线与完整变更清单

已核实：

- Branch：`main`
- HEAD：`cdb86a4936b860202de1a1bc790d45a5753415ff`
- 暂存区：Empty
- C-A 实现与 C-0 设计文档均未提交
- 本次复核前后 `git status --short` 一致；HEAD 未变化

### A.1 修改文件（6）

```text
backend/app/models/__init__.py
backend/app/repositories/refresh_session.py
backend/app/repositories/user.py
backend/app/services/auth.py
backend/app/services/task.py
backend/tests/conftest.py
```

### A.2 未跟踪文件（13）

```text
backend/app/cli/__init__.py
backend/app/cli/maintenance.py
backend/app/models/account_lifecycle.py
backend/app/repositories/account_lifecycle.py
backend/app/services/account_lifecycle.py
backend/migrations/versions/0004_account_lifecycle.py
backend/tests/api/test_account_lifecycle_api.py
backend/tests/integration/test_account_lifecycle_cli.py
backend/tests/integration/test_account_lifecycle_db.py
backend/tests/integration/test_migration_0004.py
backend/tests/unit/test_maintenance_cli.py
docs/PHASE_03_C_BATCH_A_REPORT.md
docs/PHASE_03_C_DESIGN.md
```

授权范围核对：以上均为 C-A 授权路径；`backend/app/cli/` 仅包含授权的两个文件；
未发现依赖、`uv.lock`、前端、真实 `.env`、历史 Migration 或非 C-A 业务代码变更。
Migration 链为 `0003_runtime_domain -> 0004_account_lifecycle`，单 head。

---

## B. Owner Decisions 一致性

| # | 决策 | 复核结果 |
|---|---|---|
| 1 | 只提供受信任维护 CLI，无公开 Admin API/RBAC | PASS：CLI 存在，无 Admin 路由；`--actor` 仅为声明 |
| 2 | 禁用原子撤销会话、递增版本、审计、创建 Job | PASS：Service 内同事务；失败回滚测试通过 |
| 3 | 启用不得恢复旧 Refresh/Access Token/任务 | **FAIL（P1-02）**：过期身份映射可使已撤销 Refresh 在启用后重新轮换 |
| 4 | 未完成 Job 禁止启用 | PASS：pending/running/failed 均阻断；Job 完成后允许 |
| 5 | `locked` 仅登录锁定，不等同禁用 | **PARTIAL（P1-01）**：状态区分正确，但锁内复检因 identity map 失效，活跃锁定可被正确密码绕过 |
| 6 | C-B 才实现 Refresh-only Logout / Family | PASS：C-A 未实现 |
| 7 | C-B Family 迁移不得伪造历史 | NOT_APPLICABLE：C-A 未涉及 |
| 8 | 不引入绝对会话期限/每用户上限 | PASS：未引入 |
| 9 | C-B 才支持密码修改 | PASS：C-A 未实现 |
| 10 | C-C 才安全取消任务 | PASS：C-A 只持久化 Job，无消费者 |
| 11 | C-D 才软删除 Conversation/Task | PASS：未实现 |
| 12 | 已删除任务幂等键保留、不得重执行 | NOT_APPLICABLE：C-A 未改动任务删除/幂等键 |
| 13 | 保留期 7/90/30 天 | NOT_APPLICABLE：C-A 未实现清理 |
| 14 | 活动/可恢复 Run 数据不清理 | PASS：C-A 无清理逻辑 |
| 15 | SSE `history_expired` 协议 | NOT_APPLICABLE：C-A 未改 SSE 协议 |
| 16 | Checkpoint 仅用官方删除接口 | NOT_APPLICABLE：C-A 未删除 Checkpoint |
| 17 | 维护操作默认 Dry Run、显式 Apply | PASS：默认 rollback；`--apply` 才 commit |
| 18 | 禁用使用既有认证错误码 | PASS：40103/40106 等既有码；未新增公开错误码 |
| 19 | 审计不含 IP/UA/PII | PASS：仅 actor 声明、动作、原因、状态、版本、数量 |
| 20 | 不引入 RBAC/MQ/Celery/独立 Worker/多实例 | PASS：无相关变更 |

结论：D1/D2/D4/D17-D20 等实现良好；**D3 与 D5 因 P1-01/P1-02 未满足**，不满足归档条件。

---

## C. R1–R8 逐项复核

### R1：账号状态机 — **PARTIAL / BLOCKED**

已核实：

- `active -> disabled`、`locked -> disabled`：通过真实 PostgreSQL 测试。
- `disabled -> active`：通过。
- 软删除用户：disable/enable/revoke 均拒绝。
- 重复 disable / enable：幂等 no-op，不重复审计、不重复 Job、不额外递增版本。
- 未完成 Job 时 enable：拒绝；Job 完成后允许。
- 强制下线：状态不变，撤销 Session、递增版本、写审计；可重复。
- `locked` 不作为取消触发；禁止把临时锁定当永久禁用。
- 禁用 `locked` 用户会清除 `locked_until`；启用会重置 `login_fail_count/locked_until`。
- `operation_id` 重放：同状态且版本一致时返回原审计/Job；跨动作或已被后续周期超越时拒绝。
- 重复 disable 不会遗漏仍然有效的 Session：当前登录/刷新均在 User 行锁内串行，首次 disable 的批量撤销可覆盖此前提交的会话；禁用提交后无合法路径创建新 Session。此项在当前代码路径下 PASS；若存在 out-of-band 写入，重复 disable 的 no-op 不会补救（边界风险，见 P3）。

阻断问题：**P1-01** 使 `locked` 锁定的锁内复检失效；**P1-02** 使 enable 后旧 Refresh Session 可能重新轮换。Reviewer A 对状态机主体给出 PASS；主复核使用真实 PostgreSQL 探针进一步证明临时锁定可被正确密码绕过，因此 R1 的临时锁定部分判为 FAIL，而非接受“复检已生效”的表象。

### R2：账号级原子事务 — **PASS**

已核实：

- `_lock_user` 使用真实 `SELECT ... FOR UPDATE`；User 行锁在事务内持有。
- 状态、Session 撤销、`token_version`、审计、Job 均在 Service 调用方事务内；Service 不提前 commit。
- 审计插入失败（真实 varchar 超长）整体回滚；Job 插入失败（异常注入）整体回滚。
- 撤销数量来自真实 UPDATE rowcount，并与审计值一致（测试 2/2）。
- `token_version` 在 User 行锁内递增，无丢失更新。
- 重复 disable 不重复 Job；完成 Job 后允许下一合法禁用周期创建独立 Job。
- 部分唯一索引 `uk_account_jobs_unfinished` 在数据库层阻断重复未完成 Job。

R2 本身未发现 P0/P1；P1-01/P1-02 属于认证读取路径，不否定 Service 的事务原子性。

### R3：认证统一锁序 — **FAIL（阻断）**

已检查：

- `AuthService.login`
- `AuthService.refresh`
- Refresh Token 盗用检测分支
- 既有 `AuthService.logout`
- 登录失败计数与成功恢复
- RefreshSession 创建、轮换、撤销

锁序形式上正确：`User -> RefreshSession -> Audit/Job`，未发现
`RefreshSession -> User` 的反向等待路径。但 **SQLAlchemy identity map 使锁内复检读取旧值**：

#### P1-01：登录的锁内用户状态复检失效

`AuthService.login` 先通过 `get_by_email` 加载 `User`（`auth.py:90`），再在
`get_by_id_for_update`（`auth.py:114`）中“重新读取”。由于同一 Session 已缓存该 User，
`select(...).with_for_update()` 不会默认覆盖 identity map 中的属性。锁内看到的
`status/locked_until/password_hash` 仍可能是加锁前的旧值。

真实隔离 PostgreSQL 探针结果：

```text
status before release: locked locked_until: 2026-12-06 07:37:29.735309+00:00
login result: SUCCESS
issued access: True
status after: active locked_until: None
```

触发条件：用户初始读取为 `active`；密码校验在锁外进行；期间另一事务把账户置为
`locked`（`locked_until` 在未来）；登录随后取得 User 行锁，但因 identity map 旧值跳过
锁定判断，`register_login_success` 把状态重置为 `active` 并清空锁定期。

影响：持有正确密码的请求可以绕过活跃的临时锁定；未来 C-B 密码修改上线后，同样的旧
`password_hash` 读取会使“密码已变更”复检失效。禁用/软删除仍被
`register_login_success` 的条件 UPDATE 拦截，因此不是完整认证绕过（不是 P0），但属于
R1/R3 的核心认证状态契约失败，为 **P1**。

#### P1-02：Refresh 的锁内 Session 复检失效

`AuthService.refresh` 先无锁加载 `session_snapshot`（`auth.py:149`），再锁 User
（`auth.py:153`），最后在 `get_by_hash_for_update`（`auth.py:157`）中“重新读取”同一
RefreshSession。identity map 保留 initial snapshot 的 `revoked_at/rotated_at/expires_at`；
锁查询只加锁、不覆盖属性。

真实隔离 PostgreSQL 探针一（并发刷新）：

```text
A issued: True
B issued: True
B observed rotated_at under lock: None
A rotated_at: 2026-12-06 07:21:29.887830+00:00
final rotated_at: 2026-12-06 07:21:29.896682+00:00
rotation timestamp changed by B: True
session count: 3
```

第二个刷新在锁内仍看到 `rotated_at=None`，于是走“正常轮换”而不是 10 秒 grace / 盗用
检测，并覆盖 `rotated_at`，生成第二个后继 Session。若等待时间超过 grace，原应触发
`TokenReuseDetectedError` 的路径被绕过。

真实隔离 PostgreSQL 探针二（撤销后在启用后复活）：

```text
old session revoked before release: True
sessions before release: 1
refresh after enable: SUCCESS
issued new refresh: True
sessions after release: 2
new unrevoked sessions: 1
```

刷新请求在撤销前读取 Session，在 disable→complete Job→enable 完成后取得 User 锁；用户
已 active，锁内 Session 仍是旧 `revoked_at=None`，于是旧 Refresh Token 成功换来新的
Access/Refresh 对，新增一个未撤销 Session。这直接违反 Owner Decision 3 与 R8
“启用后旧 Token 不重新有效”。

独立 Reviewer Agent 也报告了同一根因的 forced logout 版本：`revoke_user_sessions`
持有 User 行锁时，in-flight refresh 等待后仍读取旧 Session，撤销可被绕过。

根因与最小修复：

```python
# app/repositories/user.py:27
select(User).where(User.id == user_id).with_for_update()
# 需要：
select(User).where(User.id == user_id).with_for_update()
    .execution_options(populate_existing=True)

# app/repositories/refresh_session.py:44
select(RefreshSession).where(...).with_for_update()
# 需要同样的 populate_existing
```

仓库已有相同先例：`app/services/approval.py:375-386` 对审批行锁使用
`.execution_options(populate_existing=True)` 并注释说明 identity map 风险。也可在
refresh 中只读取 `RefreshSession.user_id` 列（不加载实体）再锁 Session，或在加锁后
`session.refresh(..., with_for_update=True)`。必须补充登录锁定竞争、并发刷新、撤销后
启用、forced logout/in-flight refresh 的确定性回归测试。

其余 R3 检查：锁序方向正确；盗用检测撤销事务确实 commit；10 秒 grace 在新鲜读取下
语义未回归；未发现反向锁等待。问题集中在 identity map。

### R4：Task Admission — **PASS**

- 在既有 `Global Admission Advisory -> User` 锁序内，持 User 行锁后新增
  `User.status/deleted_at` 列查询；列查询不受实体 identity map 影响。
- 禁用提交后，等待 User 锁的新任务创建被拒绝；测试使用确定性门闩与独立连接。
- 账户生命周期事务不获取全局 Admission Lock，未形成反向锁序。
- Pending 10/100、执行中 3、幂等重放、原子创建契约未回归；相关回归通过。
- 边界：已在禁用前通过准入并完成提交的在途 Task/Run 不会被 C-A 即时停止；由后续 C-C
  消费 Job 取消。不得宣称所有在途请求即时停止。

### R5：取消 Job 持久化 — **PASS（含 P2 治理边界）**

- `audit_event_id` 与具体 disable 事件一一关联，唯一约束。
- `uk_account_jobs_unfinished(user_id, action) WHERE status IN
  ('pending','running','failed')` 真实存在；第二个未完成 Job 被数据库拒绝。
- 重复 disable 不新建 Job；完成 Job 后新禁用周期可新建独立 Job。
- enable 对 pending/running/failed 均阻断；failed 仍属未完成，继续阻止 enable。
- C-A 未实现 Job Runner；C-C 具备 `attempts/last_error/started_at/completed_at` 重试与
  完成状态基础。
- 历史已 `disabled` 用户没有补建 Job：实施报告已明确记录，不是隐瞒；但 C-C 需要做历史
  reconciliation，列为 P2 治理风险。

### R6：0004 Migration — **PASS（含 P3 覆盖/文档边界）**

隔离 pgserver 验证：

- 单 head：`0004_account_lifecycle`，`down_revision=0003_runtime_domain`。
- 0004 仅 CREATE 两个新表及索引/FK，不 ALTER/DROP 既有 users/refresh_sessions/tasks/
  execution_runs；升级不改变历史数据。
- 表结构与 ORM 模型逐列一致：UUID、FK、非空、唯一、CHECK、索引名、部分唯一谓词。
- 外键、NOT NULL、唯一、状态/动作/版本/attempts 约束 DDL 正确；现有负向测试只直接
  覆盖 `actor_type`，其余约束由 PostgreSQL DDL 保证但未逐项测试（P3）。
- 部分唯一索引：第二 pending Job 被拒绝；完成后允许新 Job。
- 升级测试：`tests/integration/test_migration_0004.py` + `test_migration_0003.py`
  **5 passed**；`alembic check` 在 head 上实际执行并通过。
- downgrade：从 head 降级到 0002 会经过 0004；0004 降级删除两张表及索引。**降级是
  schema-only，不回滚 users.status/token_version/login_fail_count/locked_until/
  refresh_sessions.revoked_at**；审计/Job 历史会丢失。必须写入回滚 runbook（P2-01）。
- 未发现历史 Migration 修改；未连接真实数据库。

### R7：维护 CLI 安全 — **PASS（含 P3 硬化）**

- 默认 Dry Run：只 `preview + rollback`；`--apply` 才 `commit`。
- `--user-id` UUID 校验；`actor/reason/request-id` 去空白并限制 200/2000/128。
- 不存在用户 → exit 3；删除账户 apply → `InvalidStateError` exit 4；无 traceback
  泄漏。
- Service 不 commit；CLI catch + rollback；审计/Job 失败整体回滚。CLI 层未直接测试
  “部分 flush 后失败”，但 Service 事务边界与代码路径明确（P3）。
- `finally: database.dispose()`；30 秒总超时；构造失败在 `Database(settings)` 处仍在
  try 外，可能裸异常（P3）。
- 输出白名单：无密码、Token、哈希、邮箱、数据库 URL；独立验证 malformed URL 的
  SQLAlchemy 错误不包含凭据。
- 测试注入 `settings`，`Settings.model_config["env_file"]=None` 与
  `TASKFORGE_DISABLE_DOTENV` 生效；未连接真实业务数据库。`amain/get_settings` 路径
  未被测试，CLI 不调用 `validate_security()`（P3）。
- `--actor` 只是审计声明，不是认证身份；设计/报告已说明，但 CLI help 未提示（P3）。

### R8：认证及 SSE 回归 — **PARTIAL / BLOCKED**

- 禁用提交后旧 Access Token 被新 REST 请求拒绝：PASS（401/40103）。
- 禁用提交后旧 Refresh Token 不能轮换：PASS（正常路径）。
- 启用后旧 Access Token 不重新有效：PASS（token_version 再次递增）。
- 启用后旧 Refresh Token 不重新有效：**FAIL（P1-02 探针）**。
- 强制下线后旧 Access Token 失效：PASS（`revoke_user_sessions` 递增版本）。
- 强制下线/in-flight refresh：**FAIL（同一 P1-02）**；独立 Reviewer Agent 已报告。
- SSE 在下一次身份复核时关闭：代码路径 PASS（`_access_allowed` 检查
  `user_status/disabled/token_version`；默认 30s recheck）；现有测试覆盖 token-version
  变更，但没有专门的“disabled mid-stream”测试（P3）。
- SSE 连接配额释放：代码与既有 HTTP/流式测试 PASS。
- C-A 不要求主动终止 Runtime、取消任务或消费 Job：符合边界。

---

## D. 真实 PostgreSQL 并发与事务证据

### D.1 独立测试结果

本轮由三名独立只读 Reviewer Agent 分别复核 R1–R5、R6–R7、R8/静态门禁；以下为各自
实际执行结果，不是实施者报告的转述。

| 复核者/范围 | 命令摘要 | 结果 |
|---|---|---|
| Reviewer A（R1–R5） | lifecycle DB + API + refresh_flow + auth_api | **36 passed**（52.21s） |
| Reviewer A（R4/R5 补充） | task_admission + migration 0004 + CLI + unit CLI | **32 passed**（34.28s） |
| Reviewer B（R6） | `test_migration_0004.py` + `test_migration_0003.py` | **5 passed**（29.63s） |
| Reviewer B（R7） | `test_account_lifecycle_cli.py` + `test_maintenance_cli.py` | **16 passed**（23.33s） |
| Reviewer B（R7 支撑） | `test_account_lifecycle_db.py` | **19 passed**（24.00s） |
| Reviewer C（R8/回归） | auth/SSE/refresh/admission/resource/dispatcher/coordinator/SSE streaming | **120 passed**（94.03s，1 个既有 Starlette 警告） |
| Reviewer C（C-A 聚焦） | unit CLI + migration 0004 + lifecycle DB/CLI + API | **40 passed**（30.32s） |
| Reviewer C（Alembic check） | `test_alembic_check_ignores_external_checkpoint_tables` | **1 passed**（11.02s） |
| 主复核补充 | 上述 R8 子集的独立运行 | **109 passed**（81.09s） |

全部使用隔离 pgserver、真实 PostgreSQL、独立连接；未使用真实业务数据库。测试后的
`pgserver` 关闭日志出现 closed-stream logging 噪声，但 pytest exit code 为 0，不构成
测试失败。

### D.2 复核者临时探针（不写入仓库）

在独立临时目录、隔离 pgserver 中执行；探针脚本已删除，仓库无新增/修改文件。

**探针 P1-01（登录锁内读取旧 User）**

```text
status before release: locked locked_until: 2026-12-06 07:37:29.735309+00:00
login result: SUCCESS
issued access: True
status after: active locked_until: None
```

**探针 P1-02a（并发刷新覆盖 rotated_at）**

```text
A issued: True
B issued: True
B observed rotated_at under lock: None
A rotated_at: 2026-12-06 07:21:29.887830+00:00
final rotated_at: 2026-12-06 07:21:29.896682+00:00
rotation timestamp changed by B: True
session count: 3
```

**探针 P1-02b（撤销 Session 在 enable 后复活）**

```text
old session revoked before release: True
sessions before release: 1
refresh after enable: SUCCESS
issued new refresh: True
sessions after release: 2
new unrevoked sessions: 1
```

Reviewer A 与 Reviewer C 分别用 SQLAlchemy identity-map 实验确认：同一 Session 先加载实体、
另一 Session 提交更新后，`select(...).with_for_update()` 返回同一对象且属性仍为旧值
（`same_object=True`, `revoked_at=None`/`status=active`），只有列查询或显式 refresh 才看到
数据库新值。Reviewer A 将其登录问题标为 P2（因禁用/删除仍受条件 UPDATE 保护）；主复核的
真实 PG 探针进一步证明**活跃临时锁定**可被正确密码绕过，因此合并升级为 P1-01。这排除了
“仅测试计数不足”的误判。

### D.3 事务/回滚证据

- 审计插入失败：actor 超过 200 字符触发真实 DB 错误；用户状态、Session、版本、审计、
  Job 全部回滚。
- Job 插入失败：审计已 flush 后注入异常；整体回滚，无部分行。
- 重复 disable：无新审计/Job/版本递增。
- 完成 Job 后新 disable：产生独立 Job；部分唯一索引允许合法新周期。
- 独立连接/显式事务/Event 门闩验证登录-禁用、刷新-禁用、失败计数-禁用、Task
  Admission-禁用竞争。

---

## E. Migration 升级及约束结果

```text
0003_runtime_domain
  └── 0004_account_lifecycle (single head)
```

- 0004 upgrade：`account_audit_events` + `account_lifecycle_jobs`，含 FK、非空、唯一、
  CHECK、审计索引、操作幂等唯一索引、Job 部分唯一索引。
- 既有 users/refresh_sessions/tasks/execution_runs 不被 0004 改写；历史数据在
  `0002 -> head` 测试中验证保留（user/conversation/task/message；refresh_sessions/
  execution_runs 未预置，属于 P3 覆盖缺口）。
- `alembic check` 在真实 head schema 上通过；0004 模型已导入 `app/models/__init__.py`。
- 约束负向测试目前只直接覆盖 `actor_type`；其余 CHECK/NOT NULL/FK/唯一约束未逐项
  负向测试（P3）。
- downgrade：删除两张新表；**不恢复账户状态、版本、锁定字段或 Session 撤销状态**，
  并丢失审计/Job 历史。必须作为运维文档边界，不得当作业务回滚。
- 未修改历史 Migration；未连接真实数据库。

---

## F. CLI 安全性

已核实：

- Dry Run 不持久化；`--apply` 才提交。
- 参数边界：UUID、actor ≤200、reason ≤2000、request-id ≤128；空白/超长/非法 UUID
  由 argparse 退出 2。
- 不存在用户 exit 3；删除用户 apply 由 Service 拒绝 exit 4；异常统一 JSON，不输出
  traceback。
- Service 不 commit；CLI 失败 rollback；审计/Job 失败整体回滚。
- 30 秒超时；`finally` dispose；连接池/语句/锁超时沿用既有数据库配置。
- 输出无密码、Token、哈希、邮箱、数据库 URL；独立验证 malformed URL 错误不携带凭据。
- `--actor` 仅审计声明，不是认证身份；无 RBAC。
- 测试通过注入 `settings` 使用隔离 pgserver；`Settings.model_config["env_file"]=None`
  和 `TASKFORGE_DISABLE_DOTENV` 防止读取真实 `.env`；未执行真实账户变更。
- 覆盖缺口：`amain/get_settings` 路径未测试；`Database(settings)` 在 try 外；CLI 未调用
  `validate_security()`；deleted-user CLI、timeout、dispose、注入 service 失败无直接
  测试（P3）。

---

## G. 实际测试与静态门禁

### 测试

```text
C-A 聚焦：40 passed
R6 Migration：5 passed
R7 CLI/Unit：16 passed
R7 Lifecycle DB 支撑：19 passed
R8/回归：120 passed
Reviewer A（R1–R5）：36 passed + 32 passed
复核者补充 R8 子集：109 passed
```

未重复执行 Phase 03-B 全量容量压力测试，未声称全量 pytest 通过。

### 静态门禁

```text
uv run --locked ruff check .            -> All checks passed!
uv run --locked ruff format --check .   -> 288 files already formatted
uv run --locked mypy app                -> Success: no issues found in 140 source files
uv lock --check --offline               -> Resolved 102 packages
git diff --check                        -> exit 0
```

`git diff --check` 仅有 Git 的 LF→CRLF 提示，不是 whitespace 错误。所有未跟踪 Python
文件纳入 Ruff/mypy；未发现密钥、真实连接串、Token、IP 或 PII。文档为 UTF-8；设计文档
存在有意的 Markdown 行尾双空格。

---

## H. P0/P1/P2/P3 清单

### P0

无。

### P1（阻断归档）

**P1-01 — 登录锁内 User 状态复检被 identity map 旧值绕过**

- 位置：`backend/app/repositories/user.py:27`；调用 `backend/app/services/auth.py:90,114`
- 触发：`get_by_email` 先加载 User；密码锁外校验；期间另一事务设置 `locked` +
  未来 `locked_until` 并提交；登录取得 User 行锁后读到旧 `status/locked_until`。
- 证据：真实隔离 PostgreSQL 探针成功登录并输出 `status after: active`、
  `locked_until: None`，见 D.2。
- 根因：`with_for_update()` 不覆盖 identity map；`locked_user.password_hash !=
  user.password_hash` 是同一对象自比较。
- 影响：活跃临时锁定可被持有正确密码的请求绕过；C-B 密码修改上线后旧密码哈希复检
  也会失效。禁用/删除仍由条件 UPDATE 拦截，因此不是 P0。
- 最小修复：`get_by_id_for_update` 使用 `.execution_options(populate_existing=True)`，
  或在锁后 `session.refresh(..., with_for_update=True)`；补确定性锁定竞争测试。

**P1-02 — Refresh 锁内 Session 复检读取旧状态，撤销/轮换可被绕过**

- 位置：`backend/app/repositories/refresh_session.py:44`；调用
  `backend/app/services/auth.py:149,157`
- 触发：refresh 先无锁读取 Session；期间 disable/revoke/logout 提交
  `revoked_at`/`rotated_at`；refresh 取得 User 锁后，锁查询返回 identity map 旧实体。
- 证据：真实 PostgreSQL 并发探针显示 `B observed rotated_at under lock: None`，
  覆盖时间戳并产生 3 个 Session；撤销后 enable 探针显示旧 Session 仍返回新 Refresh
  Token，新增 1 个未撤销 Session，见 D.2。独立 Reviewer Agent 也复现 forced logout
  in-flight refresh 绕过。
- 根因：`select(...).with_for_update()` 不刷新已加载实体；正常轮换/grace/盗用检测
  全部基于旧值。
- 影响：违反 Owner Decision 3；启用后旧 Refresh Token 可重新有效；forced logout 可被
  in-flight refresh 绕过；并发重复刷新可覆盖 `rotated_at`，改变 grace/盗用判定。
- 最小修复：`get_by_hash_for_update` 使用 `.execution_options(populate_existing=True)`；
  或先仅读取 `user_id` 列、锁 User、再首次加载 Session；补并发刷新、forced logout、
  disable→enable 后旧 Refresh 的回归测试。

### P2（非阻断治理/运维）

**P2-01 — Migration downgrade 是 schema-only，不是业务回滚**

`0004.downgrade()` 删除审计/Job 表，但不恢复 users/Session 业务状态；审计与 Job 历史
丢失。需在 Migration 文档/回滚 runbook 明确：降级前导出审计/Job 并备份
users/refresh_sessions；不得把 downgrade 当作 disable/revoke 的补偿回滚。

**P2-02 — 历史已 disabled 用户没有取消 Job**

C-A 只对新 disable 创建 Job；历史 disabled 账户不会自动补建。实施报告已记录，不属隐瞒；
C-C 需提供历史 reconciliation 方案，否则这些账户的活动任务不会进入取消队列。

**P2-03 — 既有 Logout 不参与 User 行锁/Session Family**

`AuthService.logout` 只撤销指定 Refresh Session，未锁 User，也不撤销并发刷新产生的
后继 Session；C-B 的 Refresh-only Logout/Session Family 必须处理。C-A 不要求实现，
但在 P1-02 修复后仍需区分“单 Session 撤销”与“账户级撤销”的语义。

### P3（维护性/测试/文档）

- **P3-01**：0004 server defaults 与 ORM Python default 声明风格不一致；`alembic check`
  不比较 server default。建议统一声明或移除 0004 server defaults。
- **P3-02**：Migration 负向测试只覆盖 `actor_type`；action/status/version/attempts/
  NOT NULL/FK/唯一约束未逐项负向测试。
- **P3-03**：无 0003→0004 预置 refresh_sessions/execution_runs 的保留测试。
- **P3-04**：CLI `Database(settings)` 在 try 外；`amain/get_settings` 未测试；CLI 未调用
  `validate_security()`；timeout/dispose/deleted-user/注入失败无直接测试。
- **P3-05**：无“disabled mid-stream 关闭 SSE 并释放配额”的专门测试；代码路径与
  token-version 测试已覆盖机制。
- **P3-06**：审计表不可变只在应用层，无 DB UPDATE/DELETE 拒绝触发器。
- **P3-07**：CLI help 未明确 `--actor` 只是审计声明，容易被误解为已认证身份。
- **P3-08**：实施报告对跨用户 `operation_id` 的描述不准确：顺序复用会由
  `_existing_operation` 识别为用户/动作不匹配并返回 state_conflict，而不是唯一索引的
  generic internal error；只有并发插入竞态才走唯一索引。
- **P3-09**：未运行全量后端套件与 Phase 03-B 容量压测，符合本轮授权；不得把
  40/120 等局部结果表述为全量。
- **P3-10**：`enable_user` 在“已 active、但存在 failed/unfinished Job”的异常状态下先检查
  Job 再走 active no-op，会返回 state_conflict 而不是 unchanged（`account_lifecycle.py:142-145`）。
  这是 D4 的保守解释，建议在文档中明确“未完成 Job 永远优先”，或按状态机语义调整顺序。
- **P3-11**：对历史已 `disabled` 账户再次执行 disable 是 no-op，不会重新撤销 Session、
  递增版本或补写审计；当前认证路径下这些 Session 已不可用，启用时也会再次撤销，故不可
  利用，但运维上不能把重复 disable 当作 remediation。
- **P3-12**：缺少 refresh 与 `revoke_user_sessions`/`logout` 竞争、running/failed Job 时
  enable、软删除用户 admission 的专门测试；Reviewer A 已指出，P1-02 修复时必须补
  refresh/logout 确定性测试。

---

## I. C-B/C-C 依赖及未实现边界

- **C-B 前置**：必须先修复 P1-01/P1-02 的 identity map 读取；否则 Refresh-only Logout、
  Session Family 和密码修改会继承“锁内读到旧状态”的缺陷。C-B 仍需处理既有 Logout 的
  Session Family 语义。
- **C-C**：消费 `account_lifecycle_jobs`，实现重试/完成/失败状态；处理历史 disabled
  无 Job 的 reconciliation；在 Job 完成前保持 enable 阻断。
- **C-A 未实现**：Job Runner、Runtime 任务取消、软删除、保留期清理、SSE
  `history_expired`、Checkpoint 删除、公开 Admin API/RBAC、多实例/Worker/MQ。
- **在途边界**：C-A 只保证认证/准入的新请求与可恢复调和；已在禁用前通过认证并提交的
  请求、已开始的工具/模型调用不会立即停止；Task/Run 的取消由 C-C 负责。不得宣称所有
  在途请求即时停止。
- **历史数据**：历史 disabled 账户没有 Job；迁移 downgrade 不是业务回滚；均需在后续
  批次或运维 runbook 中处理。

---

## J. 最终结论

C-A 的账户状态机、Service 原子事务、审计/Job、Migration、CLI 和大多数回归实现质量
良好；独立测试与静态门禁均通过。但认证路径存在两个阻断性 P1：

1. 登录锁内 User 状态复检被 identity map 旧值绕过（临时锁定可被正确密码绕过）。
2. Refresh 锁内 Session 复检被 identity map 旧值绕过（撤销/轮换可绕过；enable 后旧
   Refresh 可重新有效；forced logout 可被 in-flight refresh 绕过）。

两者均直接违反 R3/R8 及 Owner Decision 3/5，不能以当前实现归档。

```text
C-A-R = FAIL
C-A = ARCHIVE_BLOCKED
```

建议在获得修复授权后，仅做最小修复：

1. `UserRepository.get_by_id_for_update` 与
   `RefreshSessionRepository.get_by_hash_for_update` 加
   `.execution_options(populate_existing=True)`（或锁后显式 refresh/仅先读列）。
2. 增加登录锁定竞争、并发刷新、forced logout/in-flight refresh、disable→enable 后旧
   Refresh 的确定性真实 PostgreSQL 回归。
3. 重新执行 C-A 聚焦、R8 回归与静态门禁，再提交独立复核。

本轮已停止，未修复代码，未执行 Git 操作，未进入 C-B/C-C。