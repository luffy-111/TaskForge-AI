# Phase 03-C Batch B 实施报告

**批次**：Phase 03-C / Batch C-B（Session Family、Refresh-only Logout、密码修改、Refresh 保留清理、前端认证生命周期）
**日期**：2026-12-06
**状态**：C-B = CLOSED（以本次正式归档提交成功为生效条件；未 CLOSED 前为 ARCHIVE_READY）
**Git**：基线 `main` / `6ce572f22993f3f3f73b01c6d0d766576f4d654a`；本轮未执行 Git 写操作、未提交、未 Push。

---

## A. 范围与基线

本批次只实施 C-B：

1. Session Family 与 `0005_refresh_session_family` Migration。
2. Refresh-only Logout。
3. 密码修改与账号级全会话撤销。
4. Refresh Session 保留与物理清理 CLI。
5. 前端认证生命周期与密码修改 UI。
6. 后端/前端测试、静态门禁与独立复核。

明确未实施：C-C 的 Job 消费与 Runtime 任务取消；C-D 的软删除、Checkpoint 删除与
SSE `history_expired`；C-E 的外部调度；RBAC、MFA、找回密码、邮件/短信、每用户会话上限、
绝对会话期限；依赖/`uv.lock`、历史 Migration、ADR、真实`.env`、真实业务
PostgreSQL/Redis、真实 Qwen。

基线事实保持不变：单实例、单 Uvicorn worker、进程内执行；JWT Access 15 分钟；
opaque Refresh 7 天滑动、10 秒轮换宽限；Refresh Token 只存 SHA-256 哈希；
Access/Refresh Token 前端只存内存；PostgreSQL 是权威状态来源；锁序
`User -> RefreshSession`。

---

## B. 变更清单

### 新增

| 文件 | 内容 |
|---|---|
| `backend/migrations/versions/0005_refresh_session_family.py` | Family 列/索引、历史会话失效、全用户 `token_version` 递增、审计动作扩展 |
| `backend/app/services/refresh_session_retention.py` | 7 天保留边界、Dry Run、有界 `SKIP LOCKED` 批删除 |
| `backend/tests/integration/test_session_family.py` | Family 创建/轮换继承/隔离/过期与已轮换 Logout/并发 |
| `backend/tests/integration/test_password_change.py` | 密码修改成功、错误旧密码、状态门禁、并发、回滚、审计 |
| `backend/tests/integration/test_password_concurrency.py` | 密码修改 × Refresh/Login/Disable/强制下线并发矩阵 |
| `backend/tests/integration/test_refresh_session_retention.py` | 7 天边界、批上限、幂等、SKIP LOCKED、CLI Dry Run/Apply |
| `backend/tests/integration/test_migration_0005.py` | 0004→0005 历史数据、凭据失效、降级边界、`alembic check` |
| `frontend/src/components/app/PasswordChangeDialog.vue` | 当前/新/确认密码、校验、提交状态、错误与服务端成功处理 |
| `frontend/tests/components/password-change-dialog.spec.ts` | 密码 UI 校验、成功清理、失败保留、重复提交 |

### 修改

| 文件 | 变更 |
|---|---|
| `backend/app/models/refresh_session.py` | `family_id NOT NULL` 与 `(user_id, family_id, revoked_at)` 索引 |
| `backend/app/models/account_lifecycle.py` | 审计动作允许 `password_change` |
| `backend/app/repositories/refresh_session.py` | Family 创建/撤销、过期计数、稳定排序 `FOR UPDATE SKIP LOCKED`、物理删除 |
| `backend/app/services/auth.py` | 登录新建 Family、轮换继承 Family、Refresh-only Logout |
| `backend/app/services/account_lifecycle.py` | 密码修改、User 锁复检、全会话撤销、审计 |
| `backend/app/api/auth.py` | Logout 去除 Access 依赖；新增 `POST /api/v1/auth/password` |
| `backend/app/schemas/auth.py` | `PasswordChangeRequest` 长度与字母+数字校验 |
| `backend/app/ratelimit/policies.py` | Logout 使用 `auth_refresh` IP 策略；密码修改 Fail-Closed 用户策略 |
| `backend/app/core/config.py` | `RATE_LIMIT_PASSWORD_CHANGE_PER_MINUTE`（默认 5） |
| `backend/app/cli/maintenance.py` | `retention refresh-sessions`，Dry Run 默认、显式 `--apply`、有界参数 |
| `.env.example` | 新增密码修改限流配置 |
| `frontend/src/api/auth.ts` | Logout 仅传 Refresh Token；新增密码修改 API |
| `frontend/src/stores/auth.ts` | Logout 结果、重复调用去重、瞬时/确定性刷新失败分级、密码修改清理 |
| `frontend/src/main.ts` | 瞬时刷新失败不清理会话，确定性失败清理并跳转登录 |
| `frontend/src/components/app/SidebarNav.vue` | 修改密码入口；服务端撤销未确认时显示未确认文案；迟到结果防护 |
| `backend/tests/api/test_auth_api.py` 等 | Logout/密码/限流断言更新 |
| `frontend/tests/e2e/app.spec.ts` | Family Logout、密码 API 与暗色/移动端密码 UI 场景 |

---

## C. Session Family 与 0005 Migration

### C.1 运行语义

- 每次登录创建新的 `family_id`；同一账号的独立登录是不同 Family。
- 普通轮换与 10 秒宽限期内的补发都继承原 Session 的 `family_id`。
- Family 查询始终同时约束 `user_id` 与 `family_id`，不会跨用户。
- 单设备 Logout 撤销该 Family 内全部未撤销行；账号级操作
  （密码修改、禁用、强制下线）仍撤销该用户全部 Family。
- 已轮换的旧 Token 仍能识别 Family，因此可以撤销其后继；旧 Token 本身不会被
  “复活”为可刷新状态。

### C.2 Migration

`0005_refresh_session_family`（`down_revision = 0004_account_lifecycle`）在同一迁移中：

1. 增加可空 `family_id`。
2. 对每一历史行写入**独立** `gen_random_uuid()`；明确不是 `family_id = id`，不声称
   能重建历史轮换链。
3. 只对 `revoked_at IS NULL` 的历史会话写入 `now()`；已有撤销时间保持不变。
4. 对全部用户执行 `token_version = token_version + 1`，包括没有 Refresh Session
   但有有效 Access Token 的用户。迁移后所有迁移前用户必须重新登录；旧 Access 与旧
   Refresh 凭据全部失效。
5. 将 `family_id` 改为 `NOT NULL` 并创建
   `idx_refresh_sessions_user_family_revoked`。
6. 扩展 `ck_account_audit_action`，允许 `password_change`。

降级只删除索引与 `family_id` 列；不恢复已撤销会话、不恢复 `token_version`。审计行是
不可变历史，降级不会窄化审计 CHECK（窄化可能在存在 `password_change` 审计时失败或
要求删除历史）；保留更宽的 CHECK 对旧版本是安全超集。迁移不添加数据库端默认值，
部署顺序仍为先迁移、后启动新代码（单实例架构，不支持混合版本滚动写入）。

---

## D. Refresh-only Logout

`POST /api/v1/auth/logout`：

- 只接收 `{refresh_token}`；不要求、不解析、不信任 Access Token 或客户端 `user_id`。
- 有效、已过期、已轮换、已撤销、不存在、格式合法但无对应行的 Token 均返回
  `200 {code:0,message:"success",data:null}`，不返回存在性/是否撤销等区分信号。
- 空字符串/超长 Token 仍由请求校验返回 422；IP 限流、Redis 故障、数据库错误仍按真实
  错误返回。
- 现有行足够识别 Family：先无锁读取 owner，再按 `User -> RefreshSession` 加锁并
  `populate_existing=True` 复读；随后 `revoke_family(user_id, family_id)`。
- 不递增 `token_version`：单设备 Logout 不会让同账号其他设备的 Access Token 立即失效；
  该 Access Token 仍受 15 分钟到期约束。
- Logout 与 Refresh、密码修改、禁用使用相同的 User 先行锁序，没有
  `RefreshSession -> User` 反向等待。
- 已轮换 Token 的条件明确为“只要能定位到 Session 行即可撤销 Family”，不使用
  `rotated_at`/`expires_at` 阻止撤销，也不触发 Token 复用复活路径。

Logout IP 限流复用 `auth_refresh`（Fail-Closed）；不新增用户级限流，因为该端点无认证
用户身份。

---

## E. 密码修改

`POST /api/v1/auth/password`：

```json
{"old_password": "...", "new_password": "..."}
```

- 必须携带有效 Access Token；`new_password` 长度 8–128，且同时包含字母与数字。
- 服务层先保存认证时看到的密码哈希快照，校验旧密码并使用 Argon2 计算新哈希（均在
  User 行锁之外）。
- 取得 User 行锁后使用 `populate_existing=True` 重新读取，并复检：未软删除、非
  disabled、非有效锁定、`token_version` 与请求认证时一致、当前哈希仍等于已验证哈希。
- 成功后同一事务内：更新 Argon2 哈希、撤销该用户全部 Refresh Session、递增
  `token_version`、写入 `account_audit_events`（`actor_type=self`、
  `action=password_change`、旧/新版本与撤销数量）；不创建 Job。
- 错误旧密码返回统一 `401/40106` 且无副作用；并发两次修改只有一次成功；并发禁用/
  强制下线/刷新由 User 锁串行化；审计或撤销失败时哈希、版本、会话、审计整体回滚。
- 不记录密码、哈希、Token、Authorization 或请求体；审计只保存状态、版本与计数。

---

## F. Refresh Session 保留与清理

CLI：

```text
python -m app.cli.maintenance retention refresh-sessions [--apply]
  [--retention-days 7] [--batch-size 100] [--max-batches 10]
```

- 默认 Dry Run，仅统计 `expires_at < now_utc - retention_days`；`--apply` 才物理删除。
- `retention_days` 必须为 7–3650，不能配置为低于 7 天；`batch_size` 1–1000；
  `max_batches` 1–100。
- Apply 按 `expires_at ASC, id ASC` 稳定排序，`FOR UPDATE SKIP LOCKED` 选择有界批次，
  同一批内物理 `DELETE`，每批一个短事务并提交；最多 `max_batches` 批。
- 被其他事务锁定的行被跳过，`exhausted=false`；后续运行继续处理。重复 Apply 幂等。
- 输出结构化 `cutoff/retention_days/dry_run/batch_size/max_batches/eligible_total/
  batches/deleted/exhausted`，退出码 0；配置错误/超时/内部错误返回非 0 且不输出
  Token、哈希或凭据。
- 没有生产定时器、后台任务或自动清理；必须由受信任操作者显式运行。

安全边界：物理删除会移除旧 Refresh Token 哈希。删除后，使用该历史 Token 调用 Logout
仍返回统一 200，但**无法再通过该 Token 定位并撤销其 Family**；客户端必须以仍保留的
当前 Token 撤销。由于只删除过期满 7 天的行，仍有效的后继 Session 不受影响，但历史
Token 的“撤销入口”能力会随清理消失。该行为必须在运维文档与事故响应中明确。

---

## G. 前端认证生命周期

- Access/Refresh Token 仍只存 Pinia 内存；不写 `localStorage`/`sessionStorage`；唯一持久化
  键仍为 `taskforge.theme`。
- Logout 只发送 Refresh Token，不再要求 Access Token；本地先清理，服务端 200 才报告
  “已退出登录”，网络/429/503/超时显示
  “本地已退出，服务端会话撤销未确认。”，不伪造服务端成功。
- 重复 Logout 共用同一个 Promise；退出期间的新登录不会被迟到 Logout 结果清理或跳转
  （Sidebar 在结果返回后检查 `isAuthenticated`）。
- Refresh 失败分级：
  - 401/403 确定性认证失败：清除内存 Token 并跳转登录；
  - 429/503/网络/超时：清除不可信 Access Token、保留 Refresh Token、递增
    `sessionEpoch`，停止受保护访问并显示无法确认登录状态；不显示“已登出”；
  - 单飞 Promise 与既有 10 秒轮换宽限不变；每个请求最多一次认证恢复重试，不建立无限
    刷新循环。
- 密码修改对话框：当前/新/确认密码、前端校验、提交中禁止重复提交、服务端错误展示、
  当前密码错误使用专门中文文案；成功后清理本地会话并跳转登录。入口位于侧边栏用户卡片，
  支持浅色/深色/系统主题与移动端布局。

---

## H. 限流与错误语义

- `POST /api/v1/auth/logout`：`auth_refresh` IP 策略（30/分钟，Fail-Closed）；无用户
  身份，因此不套用用户策略。
- `POST /api/v1/auth/password`：`password_change` 用户策略（默认 5/分钟，
  Sliding Window，Fail-Closed）；Redis 不可用时返回 `503/50301`，不绕过。
- Logout 的成功信封不因 Token 状态变化；格式错误仍 422；限流/数据库错误仍为真实错误。
- 未新增管理员 HTTP API/RBAC；密码修改是自助操作，强制下线仍走既有受信任 CLI。

---

## I. 测试证据

### 聚焦 C-B 后端测试

```text
uv run --locked pytest -q \
  tests/integration/test_session_family.py \
  tests/integration/test_password_change.py \
  tests/integration/test_password_concurrency.py \
  tests/integration/test_refresh_session_retention.py \
  tests/integration/test_migration_0005.py \
  tests/integration/test_refresh_flow.py \
  tests/integration/test_auth_identity_map.py \
  tests/integration/test_account_lifecycle_cli.py \
  tests/integration/test_account_lifecycle_db.py \
  tests/api/test_auth_api.py \
  tests/api/test_rate_limit_api.py \
  tests/api/test_account_lifecycle_api.py \
  tests/unit/test_rate_limit_policies.py \
  tests/unit/test_maintenance_cli.py \
  tests/unit/test_settings.py
```

结果：**292 passed**（83.55s，exit 0）。

覆盖：

- 登录新建 Family、轮换继承、两个独立登录隔离、跨用户隔离、过期/已轮换/已撤销/
  不存在 Token 的 Logout、并发 Logout/Refresh。
- Refresh-only Logout 的 API 层统一 200：无 Access、无效 Access、真实过期 Access、
  已轮换祖先撤销后继；不递增 `token_version`。
- 密码修改：正确旧密码、错误旧密码、弱新密码、未认证、过期 Access、并发修改、
  disabled/locked/deleted、撤销失败回滚、审计失败回滚、全部 Family 失效。
- 密码修改 × Refresh / Login / Disable / 强制下线四组真实并发：User 先行锁下无死锁，
  密码成功时不存在未撤销 Session；禁用后终态为 disabled；强制下线按锁顺序得到版本
  1（先 bump）或 2（密码先成功），两种结果均无未撤销 Session。
- 0004→0005：独立 Family 回填、未撤销会话撤销、已有撤销时间保留、全用户版本递增、
  NOT NULL/索引、`alembic check`、降级不恢复凭据且保留不可变审计。
- Retention：7 天严格边界、未过期不删除、Dry Run、显式 Apply、批数/批大小上限、
  幂等、SKIP LOCKED 留待下次、低于 7 天 CLI 拒绝、输出无敏感字段。
- 既有 Refresh 轮换/宽限、C-A 身份映射、账户生命周期 CLI/DB、认证与限流 API 回归。

### 全量后端回归

```text
uv run --locked pytest -q
```

结果：**1410 passed / 20 skipped / 3 warnings**（731.95s，exit 0）。20 项 skipped 为
A2 真实 Redis opt-in 套件，未计为 passed；3 项 warnings 为既有依赖弃用提示。
本次全量共收集 **1430** 项（1410 + 20），已包含复核后新增的 4 项
`test_password_concurrency.py` 并发测试；未把历史全量数字改写为 1414。

### 前端

```text
npm run type-check
npm run lint
npm run format:check
npm run test
npm run build
npm run test:e2e
```

结果：type-check / lint / format:check / build 通过；Vitest **35 files / 281 passed**；
Playwright **37 passed**（主套件 19 + 详情 11 + Runtime 7，含新增 Family Logout、
密码 API、暗色/移动端密码 UI 3 项）。E2E 使用隔离端口与独立 PostgreSQL/FakeProvider，
未连接真实业务服务；生产 bundle 未包含 Element Plus 或 Mock 入口。

### 静态与迁移门禁

```text
uv run --locked ruff format --check .   # 296 files already formatted
uv run --locked ruff check .            # All checks passed
uv run --locked mypy app                # Success: no issues found in 141 source files
uv lock --check --offline               # Resolved 102 packages
uv run --locked alembic heads           # 0005_refresh_session_family (head)
git diff --check                        # exit 0（仅 Git CRLF 行尾提示）
```

未修改 `uv.lock` 或依赖；未修改历史 Migration。

---

## J. 锁序与并发核对

```text
Account lifecycle / password change: User -> RefreshSession -> Audit
Refresh rotation:                    User -> RefreshSession
Refresh-only logout:                 (unlocked owner read) -> User -> RefreshSession
Task admission:                      Global admission advisory -> User -> Task/Run
Dispatcher/Recovery:                 User -> Run
```

- Logout/Refresh/密码修改/禁用都先取得 User 行锁，再读取/更新 Refresh Session。
- 没有新增 `RefreshSession -> User` 反向等待；测试中的并发 Logout/Refresh 未死锁，
  最终 Family 内不存在未撤销行。
- 密码修改的 Argon2 验证/哈希在锁外，User 锁内只做状态/版本/哈希复检与短事务写入。
- Refresh Session 清理按批提交，不在一个长事务内持有大量行锁；`SKIP LOCKED` 避免等待
  活跃轮换事务。

---

## K. 安全边界核对

- 未读取真实 `.env`，未连接真实业务 PostgreSQL/Redis，未调用真实 Qwen；测试使用隔离
  pgserver、`TASKFORGE_DISABLE_DOTENV=1` 与显式测试配置。
- 未修改依赖、`uv.lock`、历史 Migration、ADR；未执行 Git add/commit/push/reset/clean。
- Refresh Token 仍只存 SHA-256；密码仍用 Argon2；日志/CLI 输出不含 Token、哈希、密码、
  Authorization 或请求体。
- 迁移使全部迁移前 Access/Refresh 凭据失效；降级不恢复任何凭据。
- 单设备 Logout 只撤销 Family，不冒称撤销账号全部会话；账号级操作仍撤销全部 Family。
- 前端不把本地清理、瞬时故障或 429/503 显示为服务端撤销成功；受保护数据在无法确认
  会话时停止展示。

---

## L. 兼容性与遗留风险

- 单实例部署必须先执行 0005 再启动新代码；`family_id` 无数据库默认值，混合版本滚动
  写入不受支持。
- 0005 使用 PostgreSQL 13+ 内建 `gen_random_uuid()`；部署前提为 PostgreSQL ≥ 13，
  迁移在更低版本会 fail-safe 失败，不会产生部分数据破坏。
- 单设备 Logout 不递增 `token_version`，已签发 Access Token 在最多 15 分钟内仍有效；
  强制全设备立即失效需密码修改或受信任 CLI。
- 物理清理删除历史 Token 后，该 Token 不再能作为 Family 撤销入口；见 F 节安全边界。
- 没有绝对会话期限、每用户 Session 上限、Refresh Session 后台定时清理或自动调度。
- 瞬时刷新失败后保留的 Refresh Token 只存在内存；页面刷新会丢失。若用户随后重新登录，
  旧 Family 可能保留到自然过期（无自动撤销）。
- 密码策略仍为长度 8–128 + 字母/数字；未引入泄露密码库、MFA 或找回密码。
- 密码修改的错误旧密码不增加登录失败计数；有 5/分钟 Fail-Closed 用户限流且必须持有
  有效 Access Token（≤15 分钟），但仍属于纵深防御缺口。
- Logout 与 Refresh 共用 `auth_refresh` IP 桶；同一 NAT 下的 Logout 激增可能使合法
  Refresh 短暂 429，属于可用性边界，不是认证绕过。
- Logout 对不存在 Token 与存在 Token 的数据库路径不同，响应完全一致但存在理论时序
  差异；Token 为高熵随机串。
- 退化为单实例架构，Family 与清理逻辑不依赖跨进程协调。

---

## M. 未完成项

- C-C：禁用账号的 Job 消费、Task/Run 取消、容量释放与 Runtime/Recovery 协调。
- C-D：软删除、保留期执行、SSE `history_expired`、Checkpoint 安全清理。
- C-E：外部调度、独立维护任务与可观测性。
- 未实现 RBAC、管理员 HTTP API、MFA、邮件/短信找回密码、绝对会话期限、每用户会话上限。
- 未对真实业务数据库执行 0005，未执行真实账号密码修改/会话撤销/清理。

---

## N. 最终状态

### 独立复核

独立只读复核结论为 **PASS**，P0 = 0、P1 = 0；提出 2 项 P2：

- P2-1：0005 依赖 PostgreSQL 13+ 内建 `gen_random_uuid()`。已在 L 节声明部署前提
  PostgreSQL ≥ 13，并记录低版本会 fail-safe 失败。
- P2-2：密码修改并发矩阵证据不足。复核后新增
  `backend/tests/integration/test_password_concurrency.py`（4 项），覆盖密码修改 ×
  Refresh / Login / Disable / 强制下线；连续 5 次复跑均为 **4 passed**。

P3/残留风险（错误旧密码不计数、Logout/Refresh 共用 IP 桶、Logout 时序差异、物理清理
后的历史 Token 边界等）见 L 节，均不阻断归档。

### 验收结论

| 项目 | 结果 |
|---|---|
| Session Family | PASS |
| 0005 Migration | PASS |
| Refresh-only Logout | PASS |
| Password Change | PASS |
| Refresh Retention | PASS |
| Frontend Auth Lifecycle | PASS |
| Backend Regression | PASS（1410 passed / 20 skipped） |
| Frontend Regression | PASS（Vitest 281 / Playwright 37） |
| Independent Review | PASS |
| P0 / P1 | 0 / 0 |

**C-B = CLOSED**（以本次正式归档提交成功为生效条件；提交前为 ARCHIVE_READY）。
**C-C = READY_TO_START**，等待负责人另行授权。
**Phase 03-C = IN_PROGRESS**；C-0 / C-A 保持 CLOSED，C-D / C-E 保持 NOT_STARTED。

历史阶段状态、C-A 的 FAIL 报告与既有证据保持不变，未改写。