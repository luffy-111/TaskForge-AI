# TaskForge AI 维护运行手册（Phase 03-C）

**适用范围**：单实例、单 Uvicorn worker 的 TaskForge AI 进程内执行架构。
**状态**：C-E 维护规范；未配置任何生产定时器，未对真实业务数据执行清理。
**安全前提**：本手册所有示例只使用占位 UUID 与测试环境说明。维护命令必须在
受信任的维护终端执行，连接目标由运维显式配置；不得把 `.env`、Token、API Key
或数据库凭据写入命令行、日志或工单。

---

## 1. 通用执行规范

维护入口（在 `backend/` 下执行）：

```text
uv run python -m app.cli.maintenance <namespace> <command> [options]
```

- **默认 Dry Run**：所有写入、删除、撤销、状态变更命令默认只读；必须显式
  `--apply` 才产生持久化变化。
- **参数校验**：UUID、批量大小、批次数、文本长度在解析阶段校验；非法参数由
  argparse 以退出码 `2` 结束且不输出 JSON。
- **有界执行**：`--batch-size`、`--max-batches`、`--max-jobs` 均有上限；不会无界
  扫描或无限重试。
- **有界锁等待**：业务数据库连接带 `statement_timeout` / `lock_timeout`，CLI 外层
  还有整体超时；数据库暂时不可用时返回可重试错误，不伪装成功。
- **锁序**：账号维护沿用 `User -> RefreshSession / Job`；Runtime 执行授权沿用
  `User SHARE -> Task -> Run -> ToolCall -> Approval`；清理按单个 Run 短事务
  `FOR UPDATE SKIP LOCKED`。
- **可重复执行**：删除、撤销、Job 消费与清理均为幂等或有界重试；失败项保留到下次
  运行。

### 1.1 结构化输出与退出码

每个命令向 stdout 输出一行 JSON（`ensure_ascii=false`、键排序），包含
`command`、`mode`（`dry_run`/`apply`）、`ok`、`duration_ms`，以及
`stats`、`result`、`preview` 或 `error` 之一。

| 退出码 | 名称 | 含义 | 是否可重试 |
|---|---|---|---|
| `0` | `EXIT_OK` | 完整成功；可能仍有剩余工作，见 `has_more` | — |
| `1` | `EXIT_INTERNAL` | 内部/配置/数据库暂时不可用等执行失败 | 视 `error.retryable` |
| `2` | `EXIT_PARTIAL` | 至少一个条目失败，或批次部分完成 | 通常是 |
| `3` | `EXIT_NOT_FOUND` | 目标资源不存在 | 否 |
| `4` | `EXIT_STATE_CONFLICT` | 当前状态不允许（如未完成 Job 阻止启用） | 修正状态后 |
| `2` | argparse 用法错误 | 参数非法；**没有 JSON 输出** | 修正参数后 |

`EXIT_PARTIAL=2` 与 argparse 用法错误共用数值，这是既有 CLI 契约；运维应通过
是否存在 JSON 输出区分。`error.type` 取值包括 `not_found`、`state_conflict`、
`configuration_error`、`timeout`、`database_unavailable`、`internal_error`；
`error.retryable` 明确是否建议重试。

### 1.2 维护失败可观测性

保留类命令的 `stats` 在原有计数字段之外提供：

- `failed`：失败条目总数；
- `failures`：最多 20 条安全失败摘要，每条形如
  `{"resource_id": "<run-uuid>", "category": "unexpected_error", "retryable": true, "batch": 0}`；
- `failures_truncated`：超过 20 条时为 `true`。

`category` 取值：`timeout`、`database_contention`、`database_unavailable`、
`unexpected_error`、`checkpoint_delete_error`、`checkpoint_marker_error`。
失败摘要**不包含** SQL、驱动消息、连接串、Token、消息正文、模型输出、工具请求/
结果或 Checkpoint 内容。服务端日志同时记录 `retention_kind`、`resource_id`、
`category`、`retryable`，用于定位；日志同样不得附带敏感载荷。

任何 `failed > 0` 都返回非零退出码（`EXIT_PARTIAL`），绝不会以全成功退出。

---

## 2. 账号维护

所有账号命令要求 `--actor` 与 `--reason`，写入不可变审计；不得使用人工 SQL
替代。

### 2.0 受控创建账号（关闭公开注册后的运维开户）

```text
# Dry Run：校验邮箱格式并检查重复，不写入任何数据
uv run python -m app.cli.maintenance account create-user \
  --email user@example.com --nickname "Operator" \
  --actor operator --reason "controlled onboarding"

# 实际开户（交互式 getpass 安全输入密码，禁止明文命令行传参）
uv run python -m app.cli.maintenance account create-user \
  --email user@example.com --nickname "Operator" \
  --actor operator --reason "controlled onboarding" --apply

# 自动化管道场景（通过标准输入提供单行密码，绝不传入命令行参数）
printf '%s\n' "$PASSWORD" | uv run python -m app.cli.maintenance account create-user \
  --email user@example.com --actor operator --reason "controlled onboarding" \
  --password-stdin --apply
```

行为：复用注册域邮箱规范化与密码强度校验（≥8 位且含字母与数字），以 Argon2 哈希存储，在同一事务内写入 `users` 与不可变 `account_audit_events(action='create_user')`。重复邮箱返回 `EXIT_STATE_CONFLICT (4)`，非法邮箱或弱密码返回 `EXIT_PARTIAL (2)`；输出 JSON 不含密码、Token 或邮箱明文。

### 2.1 禁用账号

```text
uv run python -m app.cli.maintenance account disable-user \
  --user-id 00000000-0000-4000-8000-000000000000 \
  --actor operator --reason "security incident"
```

先执行 Dry Run（不写 `--apply`）检查 `preview.status`、`active_sessions`、
`unfinished_jobs` 与 `would_change`；确认后追加 `--apply`。

行为：状态转为 `disabled`、递增 `token_version`（旧 Access/Refresh 全部失效）、
撤销全部 Refresh Session、写 `disable_user` 审计、创建 `cancel_active_tasks`
取消 Job。Runtime 执行授权闸门会阻止该账号后续执行；已发生的工具副作用不回滚。

### 2.2 消费取消 Job

```text
# Dry Run：只统计到期 Job
uv run python -m app.cli.maintenance jobs run --user-id 00000000-0000-4000-8000-000000000000

# 实际消费（有界领取 + 租约 fencing）
uv run python -m app.cli.maintenance jobs run --user-id 00000000-0000-4000-8000-000000000000 --apply
```

可用 `--job-id` 精确处理单个 Job，`--max-jobs` 限制每次领取数量（1–100，默认 5）。
任务取消后 Job 才完成；若仍有活动 Task/Run，Job 回到 `pending` 并按下一次运行继续。
Runtime Recovery 与 CLI 复用同一 Job Service，可同时消费；`SKIP LOCKED` +
owner/generation/lease 保证同一 Job 不会被重复处理。

失败时查看 `stats.results[].error`（异常类名或 `job_lease_lost` 等安全值）与
`jobs_failed`；退出码为 `2`。失败 Job 保持未完成状态，可直接重跑，不需要清除
失败记录。

### 2.3 确认任务达到终态

```text
uv run python -m app.cli.maintenance jobs run --user-id <uuid> --apply
```

重复执行直到 `jobs_completed` 增加、`active_tasks_remaining=0` 且
`active_runs_remaining=0`。Runtime 本身会通过 Recovery 继续推进；CLI 不是唯一
消费入口。

### 2.4 重新启用账号

```text
uv run python -m app.cli.maintenance account enable-user \
  --user-id 00000000-0000-4000-8000-000000000000 \
  --actor operator --reason "incident resolved" --apply
```

存在未完成取消 Job（`pending`/`running`/`failed`）时返回 `EXIT_STATE_CONFLICT`，
必须先消费 Job 并确认无活动 Task/Run。启用不会恢复旧 Token 或已取消任务；用户
需要重新登录。

### 2.5 强制撤销全部会话

```text
uv run python -m app.cli.maintenance account revoke-user-sessions \
  --user-id 00000000-0000-4000-8000-000000000000 \
  --actor operator --reason "suspected token theft" --apply
```

撤销全部 Session Family 并递增 `token_version`；不改变账号状态、不创建取消 Job。

### 2.6 历史 disabled 用户治理

```text
# Dry Run：列出需要补建取消 Job 的历史禁用账号
uv run python -m app.cli.maintenance account reconcile-disabled-users \
  --actor operator --reason "historical reconciliation"

# 实际补建（有界批次）
uv run python -m app.cli.maintenance account reconcile-disabled-users \
  --actor operator --reason "historical reconciliation" \
  --batch-size 50 --max-batches 10 --apply
```

输出 `candidates`、`created`、`skipped`、`remaining`、`has_more` 与处理过的
`user_ids`。`has_more=true` 时重复运行直到 `remaining=0`。该命令只创建审计与
`pending` Job，不伪造 `disable_user` 审计。

### 2.7 Job 永久失败的安全排查

当前没有 `dead` 终态；永久失败 Job 会持续阻止重新启用。处理原则：

1. 读取 Job 的 `last_error` 与 `next_attempt_at`，定位失败类别；
2. 修复根因（数据库可用性、锁竞争、Runtime 取消路径等）；
3. 重新运行 `jobs run --job-id <uuid> --apply`，让现有重试与租约机制推进；
4. 若 Job 持续失败，保留失败记录并升级人工评审。

**禁止**通过人工 SQL 把 Job 标记为 `completed`、删除 Job 行或清除
`last_error` 来绕过启用限制；这会被视为破坏审计与安全约束。数据库中的终态
Task/Run、审批与工具证据同样不得用 SQL 覆盖。

---

## 3. 数据保留

已冻结的最短保留期（不可通过任意 cutoff 缩短）：

| 数据 | 保留期 | 起点 |
|---|---|---|
| Refresh Session | 至少 **7 天** | 会话过期后 |
| Task Events | 至少 **90 天** | 终态 Task/Run 的 `completed_at` |
| Tool Logs | 至少 **90 天** | 终态 Task/Run 的 `completed_at` |
| Checkpoint | 至少 **30 天** | 终态 Task/Run 的 `completed_at` |

清理通用前提：Task 与 Run 均为终态、`completed_at <= cutoff`、执行租约已释放；
活动/可恢复 Run 永不清理。所有命令默认 Dry Run。

### 3.1 Refresh Session

```text
uv run python -m app.cli.maintenance retention refresh-sessions
uv run python -m app.cli.maintenance retention refresh-sessions --apply \
  --batch-size 500 --max-batches 10
```

`--retention-days` 最小 7（默认 7，最大 3650）。物理删除过期 Session；删除后
历史 Refresh Token 不再能作为 Family 撤销入口。单 Family Logout 只撤销该
Family，不递增 `token_version`；账号级操作才撤销全部 Family。

### 3.2 Task Events

```text
uv run python -m app.cli.maintenance retention events
uv run python -m app.cli.maintenance retention events --apply \
  --batch-size 100 --max-batches 10
```

保留期固定 90 天，无 cutoff 参数。每个 Run 一个短事务：先写
`event_history_floor = last_event_sequence + 1`，再删除该 Run 的事件；核心
Task/Run、最终答案与事件序列分配器保留。失败时整事务回滚，floor 与事件同时
保留，可重试。

### 3.3 Tool Logs

```text
uv run python -m app.cli.maintenance retention tool-logs --apply
```

保留期固定 90 天。被 Approval 引用的 ToolCall 及其 ToolResult 永久保留例外；
其余 ToolCall 删除（ToolResult 随外键级联），不删除 Approval、不修改外键。
Run 记录 `tool_logs_cleared_at`、`tool_logs_cleared_count`、
`tool_logs_retained_count`；Run 详情 `tool_history_status` 取值：

- `available`：未清理（含从未调用工具）；
- `partial`：部分清理且有审批保留；
- `cleared`：全部清理；
- `retained`：未删除、因审批依赖保留。

已清理不等于“从未调用工具”；接口与前端按上述状态如实展示。

### 3.4 Checkpoint

```text
uv run python -m app.cli.maintenance retention checkpoints
uv run python -m app.cli.maintenance retention checkpoints --apply \
  --batch-size 50 --max-batches 10
```

保留期固定 30 天。只通过官方 `AsyncPostgresSaver.adelete_thread(thread_id)` 删除，
不直接操作 LangGraph 内部表；执行侧 fenced saver 仍拒绝终态 Run 写入。删除成功
后才写 `checkpoint_deleted_at`：

- 删除成功、标记失败 → 下次重试官方删除（幂等）并补标记；
- 删除异常 → 保留，下次重试；
- 重复删除同一 thread 不报错。

失败项在 `stats.failures` 中显示 `checkpoint_delete_error` 或
`checkpoint_marker_error`，`retryable=true`。

### 3.5 软删除与物理删除

- Conversation / Task 删除是**软删除**：写 `deleted_at`，公开路径隐藏，
  配额释放，历史 Task/Run/Event/Tool/Approval/Checkpoint 证据保留。
- 已删除 Task 的幂等键继续保留：同 Key 同 fingerprint 重放返回
  `409/40905 TASK_DELETED`，不同 fingerprint 返回 `40904`。
- 物理删除只发生在上述保留期清理与 Refresh Session 保留策略中；本手册不提供
  任意物理删除入口。
- SSE 在事件被清理后返回 `event: history_expired`（无 `id`、不伪造终态事件）
  并有限关闭；REST 始终是业务状态权威，前端应回退 REST 查询。

---

## 4. 维护调度建议（仅规范，不启用）

- **Job 消费**：每分钟 1 次，串行或低并发；单次 `--max-jobs` 建议 5–20。
- **Refresh Session 保留**：每日 1 次，低峰期，`--batch-size 500`、
  `--max-batches 10`。
- **Events / Tool Logs**：每日或每周 1 次，低峰期，单次批大小 ≤ 500。
- **Checkpoint**：每日 1 次，与 Tool Logs 错峰，避免同时占用数据库连接。
- **并发限制**：同一命令在同一数据库上避免多个实例同时运行；清理依赖
  `FOR UPDATE SKIP LOCKED` 防重复，但不要刻意制造竞争。
- **失败告警**：退出码非 0 或 `failed > 0` 时告警；`database_unavailable` /
  `timeout` 可自动重试，`state_conflict` / `not_found` 需人工确认。
- **人工检查**：每周核对 `has_more`、`remaining`、`failed` 趋势与 Job 积压；
  每月复核保留期与 Approval 保留例外。

本轮不安装 systemd timer、Cron、Kubernetes CronJob 或任何生产调度服务；
生产调度与部署阶段一并处理。

---

## 5. 禁止事项

- 禁止读取或输出真实 `.env`、数据库凭据、JWT Secret、API Key、Refresh Token。
- 禁止在未授权的真实业务数据库上执行 `--apply`、Migration 或数据清理。
- 禁止用人工 SQL 绕过 Job 完成条件、账号启用限制、软删除或保留期。
- 禁止删除 Approval/审计证据来“清理”数据。
- 禁止在没有 Dry Run 与影响评估的情况下运行不可逆命令。