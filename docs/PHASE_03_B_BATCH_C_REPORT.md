# Phase 03-B Batch C — Multi-User Fair Scheduling & Work-Conserving Dispatcher

日期：2026-12-05
状态：**CLOSED**（2026-12-05 用户最终验收通过；Batch C-R = PASS）

## A. 基线及实际文件变更

- 分支 `main`，基线 HEAD `e07f32334ab193313d7ba5dfdc65079fe191e64a`
  （Batch 03-B-B 归档提交）。
- 本批次全部为工作区未提交交付物；未执行 Git 写操作。
- 未修改 Schema/Migration、依赖、`uv.lock`、A1 BodyLimit、A2 限流/熔断、
  Batch B 容量参数与错误契约、JWT、Agent Graph、Planner/Executor/Verifier/Replanner、
  Provider 预算、Checkpoint Fencing、Lease 核心语义、历史证据或前端 UI。

新增：
- `backend/app/agent/scheduling.py`
- `backend/tests/unit/test_fair_scheduling.py`
- `backend/tests/integration/test_fair_scheduling_db.py`
- `backend/tests/integration/test_fair_scheduler_runtime.py`
- `docs/PHASE_03_B_BATCH_C_REPORT.md`

修改：
- `backend/app/agent/coordinator.py`
- `backend/app/agent/recovery.py`
- `backend/app/repositories/execution_run.py`
- `docs/ARCHITECTURE.md`
- `docs/SECURITY.md`
- `AGENTS.md`

## B. 原有调度行为及实际问题

核实（Batch C-0）结论：

- 原候选查询已排除达到用户执行上限的用户（相关子查询
  `active_count < max_user_concurrent`），因此“饱和用户直接造成全队列队头阻塞”
  并非实际缺陷；原实现已具备跳过不合格用户的能力。
- 实际问题是**全局 FIFO/priority 优先**：`ORDER BY Task.priority, Run.created_at
  LIMIT 1`。拥有大量较早 Pending 的用户可持续占据调度机会，新用户必须等待其积压
  清空；持续提交用户可长期压制其他持续合格用户。
- 候选缺少稳定 ID 次序；`created_at` 相同时顺序不确定。
- 一次轮询只尝试一个候选；候选在查询后失效（取消/竞争/禁用）时 Dispatcher 释放槽位
  并等待下一轮，存在可避免的空闲槽位与延迟。
- 禁用/软删除用户仍可被正常 Pending Claim 领取（候选未 join User 状态）。
- Recovery 的 Pending Claim 与原 Dispatcher 共用 `claim_next_pending`，但若公平游标
  只放在 Dispatcher，会形成 Recovery FIFO 旁路。
- 全局执行槽位 5、用户执行上限 3、waiting_approval 计数口径、租约/fence/Checkpoint
  与取消语义均已正确实现，本批次未改变。

## C. 公平调度算法与状态管理

新增 `FairScheduler`（`backend/app/agent/scheduling.py`）：

- 用户级 Round Robin 环，元素仅为当前合格用户 ID。
- 初始环顺序来自 PostgreSQL 候选查询的既有 `priority, created_at, run_id` 顺序；
  每个成功 Claim 后将该用户移到环尾。
- 无合格候选（无 Pending、达到用户上限、禁用、软删除）的用户由 `sync()` 自然移出；
  重新合格或新加入的用户从环尾进入，最多等待当前环大小个成功 Claim。
- 环大小不超过当前候选用户数，不保留历史用户，不依赖 Python `hash()`。
- 公平状态仅进程内；Dispatcher 重启后允许重置，明确不承诺跨重启/多实例连续公平性。
- 成功 Claim 以 `COMMIT` 成功为时点推进环；失败候选不推进。提交结果不确定时异常向上
  传播，不推进环、不盲目重试，保留既有租约/Recovery 语义。
- Dispatcher 与 Recovery 通过 `ExecutionCoordinator.attach_recovery()` 共享同一
  `FairScheduler` 实例；Recovery 单独构造时拥有自己的实例（测试/独立使用）。

## D. 用户内部 FIFO / priority 兼容性

- 同一用户内保持既有顺序：`Task.priority ASC, ExecutionRun.created_at ASC,
  ExecutionRun.id ASC`。
- `Task.priority` 当前无客户端/公开 API，生产创建固定为 0；本批次不新增 priority
  参数、VIP 权重或抢占。
- 跨用户选择由用户轮转决定，因此全局 priority 不再是跨用户排序的第一关键字；
  priority 的既有合法语义保留在同一用户内部。文档已明确这一边界。
- 旧 `claim_next_pending` 入口保留为优先级排序的单候选兼容路径（测试/非生产脚本），
  生产 Dispatcher/Recovery 使用公平入口。

## E. PostgreSQL 候选查询与锁内资格复检

`ExecutionRunRepository.list_pending_candidates()`：

- 以 `DISTINCT ON (Task.user_id)` 在数据库侧选出每个合格用户的最佳 Pending Run。
- 资格条件：Run `pending`；Task `pending/running/waiting_approval` 且未删除；
  Run 无有效租约；User 未禁用、未软删除；相关活动执行计数低于
  `max_user_concurrent`。
- 输出按 `priority, created_at, run_id` 排序；查询上限
  `max(256, max_global_pending_tasks + max_concurrent_tasks + max_user_concurrent)`，
  不将历史表整体加载到 Python，不做逐用户 N+1 查询。
- 候选集合覆盖正常准入范围内所有合格用户；Batch B 全局 Pending 上限默认 100。

`ExecutionRunRepository.claim_pending_candidate()`：

- 对选中用户执行 `SELECT ... FOR UPDATE`，同时复检未删除、非 disabled。
- 复检用户活动执行数。
- 复检 Task 活跃状态。
- 对 Run 行加锁，复检 Run pending、owner、租约未过期。
- 使用既有 owner/generation fence 更新租约并返回 `ClaimedRun`。
- 锁顺序仍为 users → execution_runs；与 Task 创建（Batch B 全局→用户）、
  Conversation 创建及 Recovery 接管兼容，未引入反向锁序。
- 候选查询不持有行锁；最终领取在同一事务/连接完成，由调用方提交。

## F. Work-Conserving 与队头阻塞治理

- Dispatcher 保持“先获得本进程 Semaphore 槽位，再 Claim”的既有结构。
- 每次领取在 `claim_fair_pending()` 内进行最多 **8** 次有界重选；候选在查询后失效时
  仅在本轮排除该用户并重新查询，不推进公平环。
- 单个用户饱和、禁用、候选被取消或被其他合法路径领取，不再使整轮直接空转。
- 没有合格候选时释放槽位并按既有 `dispatcher_interval_seconds` 轮询，不形成 busy loop。
- 存在合格候选和空闲槽位时，Dispatcher 连续领取直至槽位耗尽。
- 不修改 Dispatcher 间隔、Lease TTL、Heartbeat、Run Deadline 或 Provider 预算。

## G. 公平性测试及成功 Claim 顺序

真实 PostgreSQL（独立 Session/事务）：

1. `test_users_rotate_while_each_user_stays_fifo`：A/B/C 各 3 个偏斜时间任务，
   9 次成功 Claim 顺序为 A,B,C ×3；用户内 Run 顺序为 A1,A2,A3 等。
2. `test_single_user_uses_its_own_capacity_without_waiting`：单用户 5 个 Pending，
   上限 3，成功 3 次后返回 None；活动计数恰为 3。
3. `test_saturated_earlier_users_do_not_block_later_eligible_user`：A/B 先各占满 3，
   全局最早未领取任务仍属于 A/B；后续合格 C 正常领取。
4. `test_new_user_enters_rotation_within_bounded_turns`：A/B 连续轮转后加入 C，
   C 在 3 个成功机会内进入。
5. `test_continuous_submission_does_not_reset_other_users_rotation`：A 持续补充任务，
   9 次成功 Claim 仍为 A,B,C ×3。
6. `test_concurrent_claims_respect_user_capacity_and_do_not_duplicate`：8 路并发、
   上限 2/用户；无重复 Run、每用户最终 2 个、后续工作保持轮次补齐剩余容量。
7. `test_same_run_has_one_winner_under_fair_claims`：同一 Run 并发公平领取仅 1 个赢家。
8. `test_candidate_cancelled_after_selection_is_not_claimed`：候选查询后取消，
   锁内领取返回 None。
9. `test_user_capacity_recheck_after_selection`：候选查询后用户达到上限，
   锁内拒绝领取。
10. `test_disabled_user_pending_is_skipped_without_deleting_history`：禁用用户 Pending
    不被领取、不被删除，其他用户正常调度，Pending 容量统计保持。
11. `test_dispatcher_and_recovery_share_one_rotation_without_duplicates`：共享
    scheduler 的 Dispatcher/Recovery 并发领取 6 个 Run，无重复。
12. `test_fair_claim_is_compatible_with_task_admission_locks`：公平领取与 Batch B
    任务准入并发执行，无死锁/异常。
13. `test_recreated_scheduler_resumes_from_database_state`：重建 scheduler 后从数据库
    继续领取，已租约 Run 不被重新领取，环保持有界。

单元测试（`test_fair_scheduling.py`，8 项）：初始顺序、成功轮转、失败不推进、
排除不改变环、新用户尾部加入、失效用户移除、环大小有界、重复成功不重复入环、
reset。

公平指标口径：成功 Claim 次数、轮转顺序、用户内顺序；不将任务完成数量/耗时、
CPU、Token 或执行时间作为公平指标，也不声称绝对最大等待时间。

并发共享环探测（一次性 pgserver + 真实 Alembic/Repository，不修改仓库文件）：
实际 SQL 使用 `DISTINCT ON (tasks.user_id)`，内层按 `tasks.user_id, priority,
created_at, run_id` 排序，外层按 `priority, created_at, run_id` 排序。场景中
Dispatcher 先取得 `[A,B]` 快照，随后 C 合格并由 Recovery 先领取 A；Dispatcher 用
陈旧快照同步时短暂移除 C 并领取 B，环变为 `[A,B]`；下一次全新快照恢复 C 并成功
领取。三次成功 Claim 对应三个不同 Run，无重复、无永久丢失、未把已成功用户回插
队首。该结果确认共享环为并发近似轮转，边界见 P2 #5。

## H. 全局/用户执行槽位生命周期

- 既有 Semaphore 生命周期未改变：Dispatcher 获得槽位后 Claim；启动失败释放一次；
  Handler 任务完成回调释放一次；停机期间 Claim 后不启动并释放；CancelledError 释放。
- 新测试验证 Claim 竞争失败、无候选、取消、失败终态、waiting_approval 后槽位释放，
  后续用户可被调度。
- 未发现 permit 泄漏、重复释放或同一 Run 重复 Runtime 启动。

## I. Dispatcher / Recovery / Cancellation 兼容性

- Dispatcher 与 Recovery 正常 Pending Claim 共用 `claim_fair_pending` 与同一
  `FairScheduler`，不存在 Recovery FIFO 旁路。
- Recovery 的过期租约接管、Running/Waiting Approval 恢复、孤儿协调与终态修复仍走
  原路径，不进入公平轮转，不被公平状态延迟。
- 取消、fence、heartbeat、Checkpoint、审批恢复语义未修改。
- 真实测试：Recovery 相关既有 33 项回归通过；共享轮转并发测试无重复领取。

## J. 禁用用户调度与 Pending 容量处理

- 候选查询与锁内领取均排除 `User.status='disabled'` 及软删除用户。
- 未删除任何历史 Task/Run，未伪造终态，未修改租约/Checkpoint。
- 禁用用户的 Pending 仍按 Batch B 口径计入全局 Pending 容量；本轮不修改 COUNT、
  不批量取消，也不通过排除计数掩盖容量占用。
- Running/Waiting Approval/Recovery 中的既有任务保持原有语义。
- 剩余容量问题记录为后续账号生命周期/容量治理风险。

## K. 真实 PostgreSQL 并发测试结果

`tests/integration/test_fair_scheduling_db.py`：**13 passed**（pgserver 临时实例，
独立 Session/连接/事务；无 SQLite/Mock Repository）。

## L. FakeProvider Runtime 端到端结果

`tests/integration/test_fair_scheduler_runtime.py`：**8 passed**。

- 真实 PostgreSQL + LangGraph Checkpoint + FakeProvider + GraphExecutionHandler：
  - 2 用户 ×3 任务并行执行；全局并发不超过 5、单用户不超过 3；全部 completed；
    6 个 Run completed、ExecutionStep 存在、final_answer 非空。
  - 可控阻塞首个 Planner 调用：慢任务运行期间新用户任务完成；释放后慢任务完成。
  - 真实审批工具计划：首个用户进入 waiting_approval（Approval pending、未执行工具），
    唯一进程槽位释放后另一个用户完成。
  - 首个 Planner 抛出受控 ProviderError：任务合法失败，槽位释放后下一用户完成。
- 受控 Handler（非 FakeProvider）补充槽位语义：
  - waiting_approval 持久化后释放进程槽位，其他用户获得唯一槽位；
  - 首个任务 controlled failure 后槽位释放，下一用户完成；
  - Dispatcher 实例启动顺序为 A,B,C,A,B（真实 Coordinator + 阻塞 Handler）；
  - Runtime 关闭后不再领取，排队任务保持 pending、运行中 Run 保留租约且非终态。
- 现有真实审批/恢复/FakeProvider 测试（33 项）继续通过；未调用真实 Qwen。

## M. Batch B 及既有业务回归

- Batch B 专项（`test_task_admission_db.py` + `test_task_capacity_api.py`）：
  **20 passed**。
- Coordinator 既有套件：**29 passed**；Approval/Recovery/Finalization 既有套件：
  **27 passed**；Graph Handler Runtime 既有套件通过。
- 未修改 Batch B 容量参数、错误契约、准入事务或锁序。

## N. 全量质量门禁

| 门禁 | 结果 |
|---|---|
| Batch C 新增测试 | 单元 8 + 真实 PostgreSQL 13 + Runtime 8 = **29 passed** |
| 后端全量 `uv run --locked pytest -q` | **1148 passed, 20 skipped, 2 warnings**（687.22s，exit 0） |
| Ruff check | 通过 |
| Ruff format --check | **262 files** 通过 |
| mypy app | **134 source files** 通过 |
| `uv lock --check --offline` | **102 packages** 通过 |
| `git diff --check` | 通过（exit 0） |
| 前端 | 未修改；沿用历史 Vitest **34 files / 271 passed** 与 build 证据，未重复运行 |

20 项 skipped 为 A2 真实 Redis opt-in 测试（本批未连接 Redis，未描述为通过）。

## O. 文档更新

- `docs/ARCHITECTURE.md`：5.2.1 公平选择；5.2.2 候选查询、轮转、锁内复检、
  Dispatcher/Recovery、禁用用户与容量边界；5.7 Recovery 共享入口。
- `docs/SECURITY.md`：新增 7.2.2 调度公平与禁用账号。
- `AGENTS.md`：记录 Batch C 状态与证据。
- 本报告。

## P. 剩余 P0/P1/P2/P3

**P0：0**
**P1：0**

**P2：**

1. 候选查询上限为 `max(256, global pending + 5 + 3)`。正常 Batch B 准入范围内，
   候选上限能够覆盖全部合格用户；历史超限数据、配置收紧或绕过正式准入时，固定
   LIMIT 可能导致后排用户在前排长期积压时持续不可见，甚至无限延后。不得宣称
   历史超限场景仍具有完整公平性保证。
2. 公平环仅进程内，重启重置；不支持多实例/多 Worker 连续公平。架构冻结为单实例。
3. 禁用用户的历史 Pending 仍占用全局 Pending 容量；未授权删除或强制取消，
   需账号生命周期治理。
4. 公平是调度机会公平，不保证执行时间/CPU/Token 公平；长任务占用槽位时新用户仍需
   等待槽位释放，不提供最大绝对等待时间。
5. Dispatcher 与 Recovery 并发共享环时，环顺序按成功提交顺序近似轮转，不提供并发
   线性化证明；无重复领取与用户超发已由 PostgreSQL 锁复检保证。独立探测显示：陈旧
   候选快照可短暂移除快照之后才合格的新用户，并使并发成功者多获得一次机会；下一次
   全新快照会恢复该用户并正常领取，未观察到永久丢失、重复领取或队首回插。该行为
   为已记录的并发近似边界，不构成正常范围内的长期饥饿。

**P3：**

1. 旧 `claim_next_pending` 保留给直接调用/测试，是非公平 FIFO 兼容入口；生产不用。
2. 每次领取最多 8 次候选重选，高竞争下可能多一次轮询间隔才补齐槽位。
3. 未进行生产容量/压力测试；有限并发测试不等于任意负载无饥饿证明。
4. 未新增调度指标/公开管理 API；仅保留进程内状态计数与既有日志。
5. 仅验证禁用状态；`locked`（临时登录锁定）仍允许其 Pending 被调度，属于既有语义。
6. 未新增 priority 客户端能力或调度权重。

## Q. 精确交付文件清单

新增（5）：
1. `backend/app/agent/scheduling.py`
2. `backend/tests/unit/test_fair_scheduling.py`
3. `backend/tests/integration/test_fair_scheduling_db.py`
4. `backend/tests/integration/test_fair_scheduler_runtime.py`
5. `docs/PHASE_03_B_BATCH_C_REPORT.md`

修改（6）：
6. `backend/app/agent/coordinator.py`
7. `backend/app/agent/recovery.py`
8. `backend/app/repositories/execution_run.py`
9. `docs/ARCHITECTURE.md`
10. `docs/SECURITY.md`
11. `AGENTS.md`

合计 **11** 个路径；工作区存在上述未提交变更，暂存区为空，无 Git 写操作。

## R. 最终状态

**03-B-C CLOSED — 03-B-D READY_TO_START**

Batch C Implementation = CLOSED；Batch C-R = PASS；Batch C 工程验收 = CLOSED
（以本轮归档提交成功为前提）。C-R 独立复核 29 passed / 29.99s、聚焦回归
76 passed / 52.19s、Graph Handler Runtime 关闭/取消 6 passed / 15.53s，Ruff /
Format 262 / mypy 134 / lock 102 / `git diff --check` 通过；P0 = 0、P1 = 0、
无阻断归档的 P2；未重跑 1148 项全量，保留历史证据。未自动进入 03-B-D。