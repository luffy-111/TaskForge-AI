# Phase 03-C Batch E 实施与验收报告

**批次**：Phase 03-C / Batch C-E（统一维护机制、联合验收与阶段收口）
**日期**：2026-12-06
**状态**：C-E = CLOSED（以本次正式归档提交成功为生效条件）；Phase 03-C = CLOSED
**Git**：基线 `main` / `a180b2be8d93565096046aa03de6a304480ba5f7`；本轮未执行 Git 写操作。

---

## A. Git 基线与变更清单

基线：`main` / `a180b2be8d93565096046aa03de6a304480ba5f7`（C-D 归档提交）；
Phase 03-A/03-B 与 C-0/C-A/C-B/C-C/C-D 均已归档；最新 Migration 为
`0007_data_retention`。

本轮修改：

- `backend/app/cli/maintenance.py`：统一 `duration_ms`、错误分类与安全的失败投影。
- `backend/app/services/retention.py`：有界失败摘要（`failures` /
  `failures_truncated`）、批次号、可重试标记与安全日志。
- `backend/app/services/account_lifecycle_jobs.py`：reconcile 输出
  `remaining` / `has_more`。
- `backend/tests/integration/test_retention_db.py`：失败摘要断言。
- `backend/tests/integration/test_retention_cli.py`：CLI 部分失败退出码、安全
  失败详情与重试回归。
- `backend/tests/integration/test_account_lifecycle_cli.py`：有界 reconcile 的
  `remaining` / `has_more` 回归。
- `backend/tests/unit/test_maintenance_cli.py`：错误投影、失败摘要上限与敏感信息
  不泄露的单元测试。

本轮新增：

- `backend/tests/integration/test_phase03c_cross_module.py`：A–E 联合验收。
- `docs/MAINTENANCE_RUNBOOK.md`：维护运行手册。
- `docs/PHASE_03_C_BATCH_E_REPORT.md`、`docs/PHASE_03_C_FINAL_REPORT.md`。

未修改：生产 API 契约、Schema/Migration、依赖/`uv.lock`、ADR、历史归档报告、
前端源码与已归档前端测试。

---

## B. C-E-1 统一维护机制

现有命令全部保留既有名称与参数，未引入第二套维护逻辑：

| 命令 | Dry Run 默认 | 显式 Apply | 有界参数 |
|---|---|---|---|
| `account disable-user` | 是（preview） | `--apply` | UUID/actor/reason 长度 |
| `account enable-user` | 是（preview） | `--apply` | 同上 |
| `account revoke-user-sessions` | 是（preview） | `--apply` | 同上 |
| `account reconcile-disabled-users` | 是 | `--apply` | batch 1–500、batches 1–100 |
| `jobs run` | 是 | `--apply` | max-jobs 1–100 |
| `retention refresh-sessions` | 是 | `--apply` | retention-days ≥7、batch 1–1000、batches 1–100 |
| `retention events` | 是 | `--apply` | batch 1–1000、batches 1–100 |
| `retention tool-logs` | 是 | `--apply` | batch 1–1000、batches 1–100 |
| `retention checkpoints` | 是 | `--apply` | batch 1–1000、batches 1–100 |

统一行为：

- 所有写入命令默认 Dry Run；Dry Run 事务回滚或只读查询，不持久化业务状态。
- 复用 `AccountLifecycleService`、`AccountLifecycleJobService`、
  `DisabledAccountReconciler`、`RefreshSessionRetentionService`、
  `EventRetentionService`、`ToolLogRetentionService`、
  `CheckpointRetentionService`；不新增取消、清理或账号治理实现。
- 保留 User 锁序、Job owner/generation/lease fencing、`FOR UPDATE SKIP LOCKED`、
  指数退避、Checkpoint 官方删除、活动任务与审批证据保护；未引入新调度框架、
  Worker 或 MQ。
- 每个命令输出 `duration_ms`；保留既有 `stats` 字段，不改变历史字段名称。

---

## C. 退出码、错误处理与失败可观测性

退出码保持既有契约：`EXIT_OK=0`、`EXIT_INTERNAL=1`、`EXIT_PARTIAL=2`、
`EXIT_NOT_FOUND=3`、`EXIT_STATE_CONFLICT=4`。参数错误仍由 argparse 以 `2`
结束且不输出 JSON；与 `EXIT_PARTIAL` 的区分已写入运行手册。

错误投影统一为 `error.type` / `error.message` / `error.retryable`：

- `not_found`、`state_conflict`：不可重试；
- `timeout`：可重试；
- `configuration_error`：`retryable` 由具体错误决定（参数/保留期配置错误不可重试，
  Checkpoint 暂不可用可重试）；
- 传输层数据库故障 → `database_unavailable`，可重试；
- 其他未预期异常 → `internal_error`，不可重试。

不输出 SQL、驱动消息、连接串、Token、密码、消息正文、模型输出、工具请求/结果或
Checkpoint 内容。`failed > 0` 一律非零退出（保留类为 `EXIT_PARTIAL`），不会静默
返回全部成功。

保留类命令 `stats` 新增：

- `failures`：最多 20 条安全摘要
  `{resource_id, category, retryable, batch}`；
- `failures_truncated`：截断标记。

`category` 为 `timeout` / `database_contention` / `database_unavailable` /
`unexpected_error` / `checkpoint_delete_error` / `checkpoint_marker_error`，
并写入不含敏感载荷的结构化日志。

reconcile 新增 `remaining` / `has_more`，便于有界批次连续运行；Dry Run 与 Apply
使用同一候选条件。

---

## D. C-E-2 维护可观测性收口

- 修复 C-D P3-02：保留服务不再只暴露聚合 `failed` 计数；失败条目携带类别、
  资源 UUID、批次与可重试标记，服务端日志可定位，但日志不含异常消息或业务载荷。
- 失败项整事务回滚（事件 floor 与事件删除同事务），下次运行可重试。
- Checkpoint 删除失败与标记失败分别归类；官方删除成功后标记补写可重试。
- 未扩大架构：无新增表、列、Migration、依赖或调度器。

---

## E. C-E-3 维护运行手册

新增 `docs/MAINTENANCE_RUNBOOK.md`，覆盖：

- 账号禁用/启用/撤销会话/历史治理/Job 消费与永久失败排查原则（禁止人工 SQL
  绕过启用限制）；
- 数据保留冻结期限：Refresh Session ≥7 天、Events/Tool Logs ≥90 天、
  Checkpoint ≥30 天；
- 活动/可恢复资源保护、Approval 引用保留例外、Session Family 边界、
  SSE `history_expired`、软删除与物理删除区别、Checkpoint 失败重试；
- 每类命令的实际语法、Dry Run/Apply 示例、参数范围、退出码、安全检查、失败处理
  与不可逆操作说明（仅占位 UUID）；
- 推荐频率、并发限制、失败告警与人工检查方式；明确本轮不安装任何生产调度器。

---

## F. C-E-4 跨模块联合验收

新增 `backend/tests/integration/test_phase03c_cross_module.py`，使用真实隔离
PostgreSQL、真实 FastAPI 应用、真实 Service 与真实 Runtime Graph + FakeProvider：

- **场景 A 账号完整生命周期**：注册 → 登录 → 创建 Task → 禁用（旧 Token 失效、
  未完成 Job 阻止启用）→ `jobs run` 消费 → Task 取消 → 启用 → 重新登录 → 新禁用
  周期不受旧 Job 干扰。
- **场景 B 认证与会话安全**：双设备登录 → Refresh Rotation → 单 Family Logout →
  其他 Family 保持有效 → 修改密码 → 全部旧 Refresh/Access 失效 → 新密码登录。
- **场景 C 资源删除与幂等**：API 创建 Task → FakeProvider 真实 Runtime 完成 →
  活动任务删除被 409/40902 拒绝 → 软删除终态 Task → 子资源 404 → 40905/40904 →
  Task/Run/Event/Tool 证据与 Message 数量不变 → Conversation 配额释放。
- **场景 D 历史保留与维护**：Dry Run 无持久化变更 → Events/Tool Logs Apply →
  Approval 关联证据保留 → SSE `history_expired` 无伪终态 → REST 返回权威最终答案
  与 `tool_history_status=partial` → 官方 Checkpoint 删除并幂等重跑。
- **场景 E 并发与资源保护**：Runtime/CLI 共享 Job Service 并发消费只取消一次；
  两个清理命令并发只删除一次事件，floor 正确；失败后重试成功；终态与证据不被覆盖。

联合测试未使用纯 Mock 替代关键事务或持久化。

---

## G. C-E-5 质量门禁

以下数字均来自独立复核修复后的最终代码与测试树（2026-12-06）：

- 聚焦 C-E：**45 passed**（35.47s，exit 0；含跨模块 7、保留 DB 10、保留 CLI 4、
  账号 CLI 11、CLI 单元 13）。
- 相关 API 回归：**50 passed**（delete / SSE / runs / auth / account lifecycle）。
- 后端全量：**1486 passed / 20 skipped / 3 warnings**（838.12s，exit 0）；
  20 项 skipped 为 A2 真实 Redis opt-in，未计为 passed；3 warnings 为既有
  Starlette/websockets 弃用提示。
- Ruff check 通过、Format **309 files**、mypy **144 source files**、
  `uv lock --check --offline` **102 packages**、Alembic head
  `0007_data_retention`、`git diff --check` 通过。
- 前端未修改；沿用 C-D 已归档 Vitest **36 files / 288 passed**、Playwright
  **39 passed** 作为历史证据，非 C-E 新执行结果。
- 未执行容量 L1/L2/L3 重跑（本轮未涉及容量路径），未执行 L4/L5，未调用真实
  Qwen，未重跑未受影响的专项套件。

---

## H. C-E-6 独立复核

独立复核结论：**PASS_WITH_NO_P0_P1**（P0=0、P1=0、P2=0）。复核基线
`main` / `a180b2b`，工作区未提交 C-E 变更；复核仅执行只读 Git 与隔离测试，
未读取真实 `.env`、未连接真实业务服务、未调用真实 Qwen、未修改文件、未执行 Git
写操作。

复核覆盖：9 个写命令的 Dry Run/`--apply`/有界参数、Dry Run 无持久化、固定保留期
不可绕过；Apply 的锁序、`SKIP LOCKED`、Approval 保护、Checkpoint 官方删除与
fenced 执行侧拒绝；退出码与失败统计真实性；运行手册与源码一致性；A–E 跨模块
验收真实性；历史 P3 记录；测试环境隔离。

复核执行：聚焦 **45 passed**（36.26s，exit 0）、Ruff check / Format
**276 files**、mypy **144 source files** 通过。

发现问题与处置：

- **P3-CE-01（已修复）**：Checkpoint 剩余判断缺少 `thread_id IS NOT NULL`，存在
  NULL thread 时 `has_more` 可能瞬时虚报。已在剩余查询补同一候选条件。
- **P3-CE-02（已修复）**：`retention refresh-sessions` 的
  `RetentionConfigurationError` 错误投影缺少 `retryable`。已补 `retryable=false`
  （配置错误需人工修正），并统一文档措辞：`configuration_error` 的可重试性由
  具体错误决定（Checkpoint 暂不可用为 true）。

两项 P3 修复后聚焦回归 **45 passed**；全量回归以 G 节最终树结果为准。无开放
P0/P1/P2。

---

## I. 安全边界核对

- 未读取真实 `.env`，未连接真实业务 PostgreSQL/Redis，未调用真实 Qwen。
- 未操作真实账号/任务，未清理真实业务数据，未迁移真实数据库。
- 未修改历史 Migration、依赖或 `uv.lock`，未修改公开 API 契约与前端。
- 未执行 Git add/commit/push/reset/clean，未进入部署阶段或操作远程服务器。

---

## J. 前端证据说明

本轮不修改前端与公开 API 契约，沿用 C-D 已归档前端验收证据（Vitest 36 files /
288 passed、Playwright 39 passed），属于历史证据，不作为 C-E 新执行结果。

---

## K. 保留风险与未实现边界

- Job 无 `dead` 终态；永久失败 Job 会持续阻止重新启用（手册已给出安全排查原则）。
- Job 索引排序限制、单活动 Run 不变量依赖、重复/未使用辅助方法等历史技术债保留。
- 删除接口锁竞争仍可能映射为 500/50001 而非 503（C-D P3-01）。
- 维护失败摘要上限 20 条；更多失败以 `failed` 计数与截断标记体现。
- 未实现生产维护定时器、生产部署、真实业务数据清理或真实数据库升级。
- C-E 仅形成维护规范与验收证据，不代表生产环境已验收。

---

## L. 归档文件清单（草稿）

新增：`backend/tests/integration/test_phase03c_cross_module.py`、
`docs/MAINTENANCE_RUNBOOK.md`、`docs/PHASE_03_C_BATCH_E_REPORT.md`、
`docs/PHASE_03_C_FINAL_REPORT.md`。

修改：`backend/app/cli/maintenance.py`、`backend/app/services/retention.py`、
`backend/app/services/account_lifecycle_jobs.py`、
`backend/tests/integration/test_retention_db.py`、
`backend/tests/integration/test_retention_cli.py`、
`backend/tests/integration/test_account_lifecycle_cli.py`、
`backend/tests/unit/test_maintenance_cli.py`。

归档时以实际 `git status` 为准，不纳入无关文件。

---

## M. 状态

**C-E = CLOSED（以本次正式归档提交成功为生效条件）；Phase 03-C = CLOSED**
（2026-12-06）。独立复核 PASS_WITH_NO_P0_P1，P0/P1/P2 = 0；两项 P3 已修复；
全量后端回归与静态门禁通过。项目随后进入 **PAUSED**，Deployment =
**DEFERRED**，Deployment Readiness = **NOT_YET_VALIDATED**；未 Push、未进入
容器化或部署阶段。

---

## N. 复现命令

```bash
cd backend
uv run --locked pytest -q tests/integration/test_phase03c_cross_module.py
uv run --locked pytest -q tests/integration/test_retention_db.py \
  tests/integration/test_retention_cli.py \
  tests/integration/test_account_lifecycle_cli.py \
  tests/unit/test_maintenance_cli.py
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy app
uv lock --check --offline
```

---

## O. 未实现/未改变项

- 未新增 dead 终态、未重写 Job 调度、未修改保留期限。
- 未新增维护命令、未改变既有命令名称与参数。
- 未新增前端功能、未修改 API Schema、未新增 Migration。
- 未配置生产调度、未执行部署或云端操作。

---

## P. 结论

C-E 已完成统一维护契约、失败可观测性、运行手册与 A–E 跨模块联合验收；全量回归
与独立复核均通过，**C-E = ARCHIVE_READY**。未提交、未 Push、未进入部署。