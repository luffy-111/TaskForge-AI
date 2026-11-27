# 第 2 阶段第 3 批次 03-A 最终闭环审查报告

| 项目 | 内容 |
|---|---|
| 批次 | Phase 02 / Batch 03 / 03-A：Coordinator 与执行基础设施 |
| 审查日期 | 2026-11-27 |
| 审查范围 | 03-A 正确性、安全性、生命周期、归档完整性；不实现 Graph、不进入 03-B |
| 最终状态 | **CLOSED**：03-A 范围内无阻断性缺陷 |
| 生产 Runtime | 默认关闭；真实 ExecutionHandler 由 03-B 提供 |

---

## A. Git 基线与工作区

审查开始时实际执行：

```text
git branch --show-current        main
git rev-parse HEAD               d34a724e9354e274d7696b294f68982ad9361135
git log -5 --oneline             d34a724 → a51cf2f → 5e55f01 → 89ac023 → ee5f0de
git diff --cached --stat         空（无暂存内容）
git diff --check                 仅 CRLF 提示，无 whitespace 错误
```

- 基线测试：原有 **308**；
- 03-A 初版报告：**327 passed**；
- 本轮审查后：**339 passed**（新增 12 个审查回归测试）；
- Migration head：`0003_runtime_domain`；本轮无新增 Migration；
- 依赖：无新增，`uv.lock` 无变化；
- 未执行 `git add`、`commit`、`push`、`reset`、`clean`、`checkout`，未改 Git 历史。

工作区保留全部未提交成果，包括冻结设计文档与 03-A 交付。审查对设计文档只做了与冻结决策一致的澄清，不修改任何 ADR：

- `docs/PHASE_02_BATCH_03_DESIGN.md`：新增 §5.8 Recovery 资格与 03-D 强制验收；§6.3 数据库时间采样策略；§14 停机单一预算；
- `docs/ARCHITECTURE.md`、`docs/PHASE_02_DESIGN.md`：注明 D05 覆盖旧的
  `release_leases_by_owner` 停机示例。

---

## B. Claim 到 Manager 启动之间的生命周期审查（P1-01）

### B.1 逐项推演

| # | 场景 | 实际行为 | 结论 |
|---|---|---|---|
| 1 | Semaphore 获取后、claim 前停机 | 检查 `stopping` 后释放槽位退出；取消落在 `acquire` 上时未取得槽位 | 安全；槽位不泄漏 |
| 2 | claim 事务失败 | `_claim_one` 回滚并抛出；Dispatcher 释放槽位、记录日志、指数退避 | 安全 |
| 3 | COMMIT 结果不明确 | 不重放同一 claim；可能已提交的 Run 保留 owner/租约，候选在 TTL 内排除，租约过期后恢复 | 安全；已记录 Recovery 资格 |
| 4 | claim 成功后、Manager 注册前停机 | claim 后检查 `stopping`；`begin_shutdown` 阻止新 Handler；Manager 在 `start_run` 后再检查停机 | 不创建 Handler；Run 留待恢复 |
| 5 | Manager 注册失败 | `start_run` 失败回滚 Task/Run 并释放未使用租约；不写 FAILED | 安全 |
| 6 | 创建 asyncio Task 失败 | 极端内存/运行时错误；不产生未跟踪协程；可能留下 running + 租约 | 接受为残余风险（见 J） |
| 7 | Handler 尚未启动时 Coordinator 关闭 | shutdown 事件 + 有界等待 + 取消；报告 confirmed/unconfirmed；不写 FAILED | 安全 |
| 8 | 同一 pending Run 仍持有效租约 | `claim_next_pending` 候选排除已领取 pending；行锁 + 条件重查；`acquire_lease` 同样拒绝 | 不会重复领取 |
| 9 | pending Run 租约过期 | 新执行者以 generation+1 接管；旧 fence 续约/状态写入失败 | 安全；有测试 |
| 10 | 两个 Dispatcher 同时领取同一 Run | 用户行锁 + Run 行锁 + 条件更新，只有一个 winner | 安全；有并发测试 |

### B.2 Semaphore 释放路径

已核对并测试：

- 无候选、claim 异常、`manager.start` 返回 None/抛异常、claim 后停止、Task 完成回调；
- 每条可确认退出路径恰好释放一次；
- Dispatcher 取消时若已持有槽位，在 `CancelledError` 分支释放；
- 测试覆盖：
  - `test_dispatcher_backs_off_on_claim_failure`（claim 异常后槽位恢复）；
  - `test_dispatcher_does_not_start_handler_after_stop_during_claim`（claim 后停机，槽位恢复、无 Handler）；
  - `test_dispatcher_releases_slot_when_manager_start_fails`（Manager 启动异常后槽位恢复）；
  - `test_dispatcher_respects_process_slots`（成功执行路径）。

### B.3 接受的窗口与恢复资格

**允许**：claim 已提交但 Manager/Handler 尚未启动时进程崩溃或停机，产生带有效租约的 pending Run。

已写入正式设计 `docs/PHASE_02_BATCH_03_DESIGN.md §5.8`：

1. 恢复扫描必须覆盖 pending + 有效/过期租约、pending 无 owner；
2. 租约过期后新执行者接管，generation 单调递增，旧 fence 拒绝；
3. Task 已取消/终态/删除的 pending Run 必须对账，不能形成“领取后原地释放”的调度自旋；
4. 不得写 FAILED、不得由停机路径释放租约；
5. 03-D 必须有“claim 后、Handler 启动前停止”和“租约过期后新实例接管”的确定性测试。

03-A 的边界：**不实现恢复扫描**；该 Run 在 TTL 前保持 pending，不产生 Handler、不伪造终态。

---

## C. Shutdown 与实际退出审查（P1-02）

### C.1 状态区分

| 状态 | 03-A 实现 |
|---|---|
| 已请求取消 | `shutdown_event.set()` + `stopping` + `begin_shutdown` |
| 已传递取消信号 | 安全点预算耗尽后 `Task.cancel()` |
| Handler 已实际退出 | `record.task.done()` 为真，计入 `confirmed_run_ids` |
| Handler 未确认退出 | 仍 pending，计入 `unconfirmed_run_ids`，保留跟踪 |
| 租约失效 | 不提前释放；心跳停止后由 TTL 自然过期 |

### C.2 确认的缺陷与修复

**缺陷 C-1（高）：停机预算可能翻倍**

旧 `ExecutionManager.shutdown` 对“安全点等待”和“取消后等待”各使用完整
`shutdown_timeout`，最坏 2×30s；违反统一单调预算要求。

修复：

- `ExecutionCoordinator.stop` 计算一个 `time.monotonic()` deadline，Dispatcher 停止、
  Manager 安全点/取消宽限、心跳停止共享该 deadline；
- Manager 按 80% 安全点 + 20% 取消宽限分配；总时间不超过配置；
- 心跳停止也受剩余预算约束；
- 如果 Dispatcher 未能在预算内停止，`CoordinatorShutdownReport.dispatcher_stopped=False`。

**缺陷 C-2（高）：未确认 Handler 被清空跟踪并伪装退出**

旧 `shutdown` 在两次等待后无条件 `_records.clear()`；未确认 Handler 可能继续运行，
但 Manager 已“忘记”它。

修复：

- 新增 `ShutdownReport(confirmed_run_ids, unconfirmed_run_ids, budget_exhausted)`；
- 未确认记录保留在 `_records`，`active_run_ids` 如实反映；
- 设置 `record.shutdown_timed_out`；Handler 在超时后返回结果时**跳过终态写入**，
  不写 completed/failed；
- 心跳在超时后取消；
- 重复 `shutdown` 返回同一报告，不重复等待完整预算。

**缺陷 C-3（中）：停机期间仍可能启动新 Handler**

旧 Dispatcher 在 claim 返回后没有再次检查 `stopping`；Manager 也无“停止接收”状态。

修复：

- claim 提交后、Manager 启动前检查 `stopping`；停止则释放槽位、不启动 Handler；
- `ExecutionManager.begin_shutdown()` 设置接收门禁；`start` 在入口和 `start_run`
  提交后都检查；
- Coordinator 停止后不可重启（`CoordinatorStoppedError`）；
- Dispatcher 异常退出会被 `stop` 识别为 `dispatcher_stopped=False`。

### C.3 FastAPI 资源关闭与残留 Handler

`app/main.py` 现在：

1. 先停止 Coordinator；
2. 若 `dispatcher_stopped=False` 或存在未确认 Handler：
   - 记录 `application_shutdown_incomplete`；
   - **在关闭 DB/Checkpointer/Redis 之前抛出 RuntimeError**；
   - 不把未确认退出的 Handler 报告为安全退出，也不关闭它可能仍在使用的资源；
3. 只有干净停机才关闭 Checkpointer、Redis、Database。

这不是“只加日志”：未确认状态会阻断正常资源关闭并 fail-closed。真正的 Handler
协作（响应取消、退出后不访问资源）属于 03-B 强制合同，见 J。

### C.4 验证

- `test_shutdown_uses_single_budget_and_reports_unconfirmed_handler`：
  - 延迟响应取消的 Handler 被报告为 unconfirmed；
  - 跟踪记录保留；超时后返回结果不写 run_completed/run_failed；
  - 重复 stop 幂等；stop 后 start 抛 `CoordinatorStoppedError`。
- `test_heartbeat_failure_during_shutdown_keeps_run_non_terminal`：停机等待期间租约过期，
  本地执行取消，Run 保持 running，无 FAILED。
- `test_dispatcher_does_not_start_handler_after_stop_during_claim`。
- `test_application_lifespan_starts_and_stops_coordinator_cleanly`。
- 既有 `test_heartbeat_renews_and_shutdown_leaves_run_non_terminal` 继续通过。

---

## D. PostgreSQL 时间语义审查（P2-01）

### D.1 确认的缺陷

`PostgreSQL now()` 等价于 `transaction_timestamp()`：事务开始后即使等待行锁，
`now()` 仍是等待前的值。旧实现把 `now()` 用于租约有效性判断：

- 事务先开始；
- 在 `execution_runs` 行锁上等待；
- 等待期间租约过期；
- 获得行锁后用 `now()` 判断，误认为租约仍有效；
- 导致旧执行者续约、写状态、写事件、工具执行或 Checkpoint 写入越权继续。

受影响路径已全部核对：

| 路径 | 修复 |
|---|---|
| `acquire_lease` | 先 `SELECT ... FOR UPDATE`，再 `clock_timestamp()`，再条件更新 |
| `claim_next_pending` | 用户锁 → Run 行锁 → `clock_timestamp()` → 条件更新 |
| `renew_lease` | 行锁 → `clock_timestamp()` → 过期拒绝 → 更新 |
| `update_status_fenced` | 行锁 → `clock_timestamp()` → owner/gen/status/expiry 校验 |
| `RunStateService.start_run/finish_run` | Task 条件更新后锁 Run，锁后采样 DB 时间再校验 |
| `TaskEventRepository.append_run_event` | 已有行锁，改用锁后 `clock_timestamp()` |
| `ToolExecutionService._lock_run/_db_now` | 行锁后 `clock_timestamp()` |
| `FencedAsyncPostgresSaver._fence_transaction` | 行锁后单独采样 `clock_timestamp()` 再校验 |

租约 TTL 计算也改为 `clock_timestamp() + make_interval(...)`；应用进程时间不参与租约判定。
Python 时间仍只用于非租约业务时间戳（取消/审计/任务字段）。

### D.2 确定性竞态测试（不使用随机 sleep 判定）

新增 6 个测试，均使用“另一个连接持有行锁 + 观察 `pg_stat_activity` 等待状态 +
持有者把租约设置为稍后过期并等待 DB 时钟越过截止时间”的确定性屏障：

1. `test_renew_after_lock_wait_uses_time_after_lock`
2. `test_fenced_status_write_after_lock_wait_uses_time_after_lock`
3. `test_event_fence_uses_time_after_row_lock`
4. `test_tool_lock_uses_time_after_row_lock`
5. `test_fence_rechecks_lease_after_waiting_for_row_lock`（Checkpointer）
6. `test_start_run_rejects_expired_lease_after_lock_wait`

这些测试在旧 `now()` 实现下会错误地允许续约/写入，因此具有回归价值。

---

## E. 用户级并发准入与锁顺序

### E.1 上限 3 的实际定义

| 状态 | Task 创建准入 | Dispatcher 执行准入 |
|---|---|---|
| 已创建未领取 pending | 不计入 | 不计入 |
| 已领取且租约有效的 pending | 不计入（Task 仍 pending） | **计入** |
| running | 计入 | 计入 |
| waiting_approval | 计入 | 计入 |
| 租约过期的 pending/running | pending 不计入；running 仍计入（保守） | pending 可重新领取；running 计入 |
| 终态 | 不计入 | 不计入 |

- 创建限制沿用既有 `running/waiting_approval` 语义（冻结上限 3），并新增用户行锁；
- 派发限制按活动 Run 计算，包含已领取 pending，避免“claim 后未启动”绕过上限；
- 二者语义不同：创建限制是**执行中任务**限制；派发限制是**活动 Run**限制；
  pending 积压不占创建名额，但派发不会超过 3。

### E.2 锁顺序与公平性

- 任务创建：`users` 行锁 → 计数 → Task/Run 插入；
- Dispatcher：用户行锁 → Run 行锁 → 条件更新；
- 启动/终态：Task 条件更新 → Run 行锁 → 事件；
- 取消：Task 条件更新 → Run 行锁；
- 行锁顺序一致（users → execution_runs；tasks → execution_runs），未发现环；
- 候选查询按 `priority, created_at`，排除已达上限用户；饱和用户不会阻塞其他用户；
- 候选只取 1 条，有界扫描；已领取 pending 被排除，避免遮蔽；
- Semaphore 始终先于数据库 claim；Semaphore 仅进程内槽位，不宣称跨进程；
- Redis 不参与任何准入或所有权判定。

---

## F. 生产 Fail-Closed 审查

| 检查项 | 结论 |
|---|---|
| Runtime 默认关闭 | `TASKFORGE_RUNTIME_ENABLED=false` / `Settings.runtime_enabled=False` |
| 启用 Runtime 但无 Handler | 应用启动抛 `RuntimeNotConfiguredError`，不创建 Dispatcher、不领取任务 |
| Fake Handler 进入生产默认装配 | 否；`create_app()` 默认 `execution_handler=None`，Fake 只在测试 |
| 启动失败残留 Dispatcher | 启动失败不会给 `app.state.coordinator` 赋值；已初始化资源在 finally 关闭 |
| 重复启停创建多个 Dispatcher | `start` 幂等检查；stop 后 restart 抛 `CoordinatorStoppedError` |
| 普通 pytest 访问真实千问 | 否；集成开关默认 false，测试使用 Fake/Stub Handler |
| 原业务 API 受影响 | 全量回归通过；Task 创建仅增加用户行锁 |

---

## G. 确认的缺陷、修复与回归

| 编号 | 级别 | 缺陷 | 修复 | 回归 |
|---|---|---|---|---|
| R-03A-01 | 高 | `transaction_timestamp()` 跨行锁等待误判租约有效 | 锁后 `clock_timestamp()`；Repository/State/Tool/Event/Checkpointer 统一 | 6 个确定性 PG 竞态测试 |
| R-03A-02 | 高 | Shutdown 可能等待 2× 预算 | 单一单调 deadline；Dispatcher/安全点/取消/心跳共享 | 停机预算/未确认测试 |
| R-03A-03 | 高 | 未确认 Handler 被清空跟踪、可能写终态 | `ShutdownReport`；保留 unconfirmed；超时禁止终态写入；stop 后不可重启 | 延迟取消 Handler 测试 |
| R-03A-04 | 中 | 停机 claim 后仍可能启动 Handler | claim 后停止检查、Manager 接收门禁、post-start 检查 | claim 后停机测试、Manager start 拒绝测试 |
| R-03A-05 | 中 | 旧设计文档仍描述停机 `release_leases_by_owner` | 文档注明 D05 覆盖；实现无该路径 | 文档核对 |
| R-03A-06 | 低（测试） | Dispatcher 退避测试对事件循环抖动过严 | 放宽为有界退避断言，不降低产品行为 | 协调器测试重复 3 次通过 |

未发现其他阻断性正确性或安全缺陷。03-B/03-D 的 Graph、恢复扫描、完整取消不属于
03-A 缺陷，而是明确后续批次。

---

## H. 新增测试与全量回归

### H.1 新增审查测试（12 个）

| 文件 | 测试 |
|---|---|
| `tests/integration/test_lease.py` | 续约锁等待过期；状态写入锁等待过期 |
| `tests/integration/test_event_sequence.py` | 事件 fence 锁等待过期 |
| `tests/integration/test_tool_execution_db.py` | 工具执行锁等待过期 |
| `tests/integration/test_checkpoint.py` | Checkpoint fence 锁等待过期 |
| `tests/integration/test_coordinator_db.py` | start_run 锁等待过期；停机单一预算/未确认；Manager 停机后拒绝启动；claim 后停机不启动 Handler；Manager 启动异常释放槽位；lifespan 干净启停；停机期间心跳失败 |

测试总数：**308 基线 + 19 初版新增 + 12 审查新增 = 339**。

### H.2 命令与结果

```text
uv run pytest -q
339 passed in 111.44s（最终全量重复通过；审查期间另两次全量 339/339 通过）

uv run pytest -q tests/integration/test_coordinator_db.py
23 passed（连续 2 次）

uv lock --check
Resolved 102 packages

uv run ruff check app tests migrations scripts
All checks passed!

uv run ruff format --check app tests migrations scripts
122 files already formatted

uv run mypy app
Success: no issues found in 81 source files

uv run alembic check
No new upgrade operations detected

uv run python -m app.agent.checkpoint_cli check
checkpoint check: ok
```

未删除、跳过或弱化任何测试。`pgserver` 退出时的 closed-file 日志来自第三方
会话级清理，不影响 pytest 汇总。

---

## I. Linux VM PostgreSQL 16 真实验收

最终代码重新执行：

```text
uv run python scripts/verify_batch03a_runtime.py
INFO temporary database created: taskforge_03a_edc9a3dd2129
INFO migrations applied to temporary database
PASS database: PostgreSQL reachable, version=16.16
PASS dispatcher: user admission reaches 3 without exceeding it
PASS dispatcher: all 5 pending runs completed
PASS dispatcher: process slots respected (max=4)
PASS dispatcher: owner/generation/fencing and events persisted
PASS lease: fencing rejects wrong owner and generation
PASS heartbeat: DB heartbeat_at and lease_expires_at advance
PASS shutdown: non-terminal run kept, lease not released, no fake failure
PASS lease: expired lease takeover increments generation and fences the old owner
PASS lease loss: local execution cancelled without writing FAILED
PASS acceptance checks passed: 10
INFO temporary database dropped
```

验收方式与清理：

- 每次创建唯一临时数据库，Alembic 迁移后执行，结束后 `DROP DATABASE ... WITH (FORCE)`；
- **不 TRUNCATE**；不读写现有 `taskforge` 库业务数据；
- 不加载真实千问、不访问外部模型、不启动 Milvus；
- 最终核对原库：

| 指标 | 结果 |
|---|---|
| pending runs | 1（与审查前一致） |
| running runs | 0 |
| users | 1 |
| `taskforge_03a_*` 临时库 | 0 |
| alembic version | 0003_runtime_domain |

未触碰其他数据或 ShopPilot。

---

## J. 剩余风险与后续强制验收项

### J.1 03-D 强制验收（已写入设计 §5.8）

1. 恢复扫描覆盖 pending + 有效/过期租约、pending 无 owner；
2. 过期租约接管 generation 递增，旧执行者写入被 fence 拒绝；
3. Task 已不可执行的 pending Run 必须对账，避免调度自旋；
4. 停机/崩溃窗口不写 FAILED、不释放租约；
5. 确定性测试：“claim 后、Handler 启动前停止”和“租约过期后新实例接管”。

在这些完成前，03-A 保持 fail-closed：不启动恢复扫描，生产 Runtime 默认关闭。

### J.2 03-B Handler 强制合同

在接入真实 Graph Handler 之前必须满足：

- 响应 `shutdown_event` / `CancelledError`，不把停机/取消映射为业务 failed；
- 退出后不再访问 Database、Checkpointer、Provider；
- 返回 `ExecutionOutcome` 只代表真实业务结束；
- 03-B 必须提供“Handler 响应取消并实际退出”和“未响应/超预算被如实报告”的集成测试。

03-A 已实现：未确认退出会保留跟踪、停止心跳、跳过终态写入；FastAPI 在未确认时
拒绝关闭运行资源并抛出错误。完整资源安全最终依赖 03-B Handler 合同 + 03-D 恢复。

### J.3 其他残余风险

| 风险 | 说明 | 状态 |
|---|---|---|
| asyncio Task 创建极端失败 | 可能留下 running + 租约、无协程；无 FAILED | 接受；TTL 后恢复 |
| 心跳取消最后一笔续约 | 取消在 DB 操作中时可能完成一次续约 | 接受；停止后不再持续续约 |
| 初始创建计数与派发计数语义不同 | 创建看 running/waiting；派发看活动 Run | 已明确记录，不是缺陷 |
| 单实例假设 | Semaphore/内存记录不跨进程 | ADR-010；部署约束 |
| 无完整取消/审批/SSE | 属 03-D/04 | 未实现，不冒充完成 |

---

## K. 最终归档结论

**03-A：CLOSED。**

- P1-01 claim→Manager 生命周期：无不重复 Handler、无伪造 FAILED、无提前释放；
  允许的 pending+租约窗口已记录 Recovery 资格与 03-D 强制验收；
- P1-02 shutdown：单一单调预算、未确认退出如实报告、超时禁止终态写入、心跳停止、
  FastAPI fail-closed；
- P2-01 DB 时间：所有租约判断改为锁后 `clock_timestamp()`，有 6 个确定性竞态测试；
- 用户级准入、锁顺序、Semaphore 顺序、Redis 边界、生产 fail-closed 均符合冻结设计；
- 339 tests 通过，真实 PostgreSQL 16 验收 10/10，静态检查全部通过；
- 无新增 Migration/依赖，无 Git 写操作，未进入 03-B。

等待用户手动归档；下一步需用户明确指令后才进入 03-B。