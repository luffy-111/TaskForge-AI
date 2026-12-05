# Phase 03-B Batch D — Runtime Resource Isolation & Bounded Failure Recovery

日期：2026-12-05
历史实施状态：**REPAIR_COMPLETE — READY_FOR_INDEPENDENT_REVIEW**
（Batch D-R-FIX；历史记录，保留）
最终归档状态：**CLOSED**（Batch D Engineering Acceptance CLOSED；D-R3 = PASS /
ARCHIVE_READY；2026-12-06）

## A. Git 基线及实际文件变更

- 分支：`main`
- 基线 HEAD：`69635a2a6e5c3a2e0f54e1a3addcde552563bae0`
- 本批次为工作区未提交交付物；未执行 `git add/commit/push`。
- 未修改 Schema/Migration、`uv.lock`、生产依赖、A1 BodyLimit 算法、A2 Redis Lua/
  熔断算法、Batch B 容量参数与幂等契约、Batch C 公平轮转算法、Agent Graph 业务规划、
  Provider 预算、Tool Registry、Checkpoint Fencing、Lease 核心或前端。
- 新增/修改清单见 W 节。

## B. 原有资源配置与实际问题核实

以真实源码为准：

- `Database` 原有连接池仅 `pool_size=20`、`max_overflow=10`，无 `pool_timeout`，
  未显式设置隔离级别；`statement_timeout`/`lock_timeout` 无业务连接默认值。
- Task 准入在取得全局 advisory lock 与用户行锁后把 `lock_timeout` 恢复为 `0`；
  后续 Conversation、INSERT、外键检查与 Message 写入可无限等待。
- Conversation 创建只依赖用户行锁，无独立有界等待与错误分类。
- Dispatcher 的候选领取没有把用户行锁/语句等待超时视为“本候选失败”；一次锁等待
  会退出本轮领取。
- Checkpoint 池实际默认 `min_size=1`、`max_size=4`、`timeout=10s`；
  `CheckpointBusyError` 继承自 `CheckpointFenceError`，`GraphExecutionHandler` 将
  两者统一转换为 `LeaseLostError`。
- `SSEConnectionManager` 只有每用户 5 条上限，无进程全局上限；连接 lease 已存在，
  但全局计数与联合准入缺失。
- SSE 数据库查询已是短 Session；空闲/心跳不持有长期 Session，保留该正确实现。

## C. D1 Settings 与 SQLAlchemy pool 实现

新增/冻结：

| 配置 | 默认 | 约束 |
|---|---:|---|
| `DATABASE_POOL_SIZE` | 20 | 1–100 |
| `DATABASE_MAX_OVERFLOW` | 10 | 0–100 |
| `DATABASE_POOL_TIMEOUT_SECONDS` | 3 | 有限正数 |
| `DATABASE_STATEMENT_TIMEOUT_SECONDS` | 5 | 有限正数 |
| `DATABASE_LOCK_TIMEOUT_SECONDS` | 2 | 有限正数 |
| `TASK_ADMISSION_TRANSACTION_TIMEOUT_SECONDS` | 8 | 有限正数，且 ≥ 准入锁等待 |

`Database` 使用 `create_async_engine(..., pool_size, max_overflow, pool_timeout,
isolation_level="READ COMMITTED", connect_args={timeout, server_settings})`。
业务连接建立超时、池获取、语句与锁等待均有界；`Database.check()` 另有
`asyncio.timeout(pool_timeout)` 上界。配置校验禁止 0、负数、Infinity、NaN 与
无限连接池；`.env.example` 已同步。

## D. READ COMMITTED 真实验收

使用独立 pgserver 数据库，先将数据库默认隔离级别改为 `REPEATABLE READ`，再让应用
`Database` 连接：

- `SHOW transaction_isolation` = `read committed`；
- `SHOW statement_timeout` = `5s`；
- `SHOW lock_timeout` = `2s`；
- 4 个用户并发创建、全局 Pending 上限 2：恰好 2 个成功、2 个 `42904`，
  Task/Run 各 2 条。证明等待全局准入锁后的 COUNT 使用 READ COMMITTED 新语句快照，
  未继承 REPEATABLE READ 旧快照。
- 未修改服务器默认隔离级别；未把业务隔离级别套用到 Checkpoint psycopg 连接。

## E. 数据库语句、锁等待及准入事务预算

- 业务连接默认 `statement_timeout=5s`、`lock_timeout=2s`，仅属于业务池。
- Task 准入从全局锁等待开始记录单调时钟预算（默认 8s）；在全局锁、用户行锁、
  COUNT、Task/Run 创建与 Message 写入前调用
  `TaskAdmissionBudget.apply()`，将 `min(默认值, 剩余预算)` 作为事务局部
  `lock_timeout` / `statement_timeout`。
- 获取锁后不再把 `lock_timeout` 恢复为 0；后续业务语句仍有界。
- 预算耗尽抛出 `503/50301`，未提交事务回滚；不在 COMMIT 后声称确定回滚。
- 该预算是操作级预算，不是严格整体 wall-clock 硬截止：同一次 `apply()` 后的一组
  多条 SQL 可以分别消耗该语句超时，整体耗时可能超过 8 秒；每条语句仍有本地超时。
- 已测试：在 Conversation 行锁被外部事务占用时，Task/Run 已写入后 Message 锁等待
  超时，Task/Run/Message 全部回滚；释放后同一用户可重新创建。
- 已测试：先持有全局 advisory lock，再创建任务，锁等待在 2 秒内返回
  `503/50301`，未产生 Task；锁释放后可正常创建。
- 事务局部 `set_config` 不污染连接池：在一连接池中设置 50ms 后超时报废事务，
  下一事务仍看到连接默认 `2s`。

## F. Conversation / Dispatcher 等待边界

- Conversation 创建保留“用户行锁 → COUNT → INSERT”与上限 100、`40901` 语义；
  用户行锁等待由业务连接默认 `lock_timeout` 约束，超时映射为 `503/50301`
  （`ConversationService.create()` 显式分类）。
- Dispatcher 公平领取使用 `claim_fair_pending`：用户行锁/语句等待超时（55P03、
  57014、40P01）视为当前候选失败，回滚该次事务并在既有 8 次有界重选内尝试其他
  用户；不推进公平环、不泄漏槽位、不 busy loop。池获取超时仍向上传播，由调度循环
  释放槽位并按既有间隔等待。
- 已用真实 PostgreSQL 验证：用户 A 行锁被外部事务占用时，Dispatcher 跳过 A 并
  成功领取用户 B；A 的租约未被修改。

## G. 数据库异常分类及事务清理

新增 `backend/app/core/db_errors.py`：

- SQLAlchemy pool timeout；
- PostgreSQL `55P03`（lock_timeout）、`57014`（查询取消）、`40P01`（死锁）、
  `53300`、`57P01/57P02/57P03`、`08xxx` 连接类；
- SQLAlchemy `OperationalError` / `InterfaceError` 连接不可用；
- 通过 `orig`/`__cause__`/`__context__` 链识别包装异常；
- 不把完整性/程序错误伪装为 503；`57014` 只表示查询取消，不推断为
  statement_timeout。

FastAPI 新增 `SQLAlchemyError` handler：仅识别出的瞬时资源错误返回
`503/50301`，其他数据库错误返回 `500/50001`。D1 API 验收：连接池耗尽时
`GET /api/v1/tasks` 返回 503/50301；`/health/ready` 有界返回 503，均未泄漏凭据。

## H. D1 真实 PostgreSQL 测试结果

`tests/integration/test_db_resource_protection.py`：**12 passed**（25.89s），
覆盖：

1. 显式 READ COMMITTED 与连接池/超时参数；
2. REPEATABLE READ 服务器默认下的并发准入可见性；
3. 连接池耗尽与池获取超时分类；
4. 真实语句超时与事务局部配置不污染；
5. 准入剩余预算在取得锁后应用于后续语句；
6. 用户行锁超时 → 503 且无写入；
7. 全局 advisory lock 等待超时与释放；
8. 准入取得锁后 Message 行锁等待、Task/Run/Message 全回滚；
9. Conversation 用户锁有界与 503 映射；
10. Dispatcher 用户锁等待跳过并领取其他用户；
11. 正常 API 与 readiness 在有界时间内返回 503；
12. 取消中的会话释放连接池。

## I. D2 Checkpoint pool 实现

- 默认 `TASKFORGE_CHECKPOINT_POOL_MIN_SIZE=1`、`MAX_SIZE=6`、
  `POOL_TIMEOUT_SECONDS=3`；独立 psycopg pool，不使用 SQLAlchemy pool 替代。
- `start()` 的 `open(wait=True, timeout=...)` 有界；`close(timeout=...)` 有界且失败
  只记录，不无限阻塞停机。
- 业务池 30 + Checkpoint 6 的理论连接总量已文档化；不宣称这是服务端 CPU/内存/
  I/O 的绝对隔离。

## J. CheckpointBusyError / LeaseLostError 分类

- `CheckpointBusyError` 改为直接继承 `CheckpointError`，不再是
  `CheckpointFenceError` 子类。
- 池获取超时、锁/语句等待、连接不可用 → `CheckpointBusyError`；
  owner/generation/lease/status/thread/fence 校验失败 → `CheckpointFenceError`。
- 所有池连接通过 `configure` 设置会话级 PostgreSQL `statement_timeout` /
  `lock_timeout`；读、schema check 与 setup 的 SQL/advisory lock 等待均受服务端超时
  约束，fenced 写路径继续使用更严格的事务局部设置。
- `GraphExecutionHandler` 分开处理：Busy → `RuntimeResourceBusyError`；
  Fence → `LeaseLostError`。不再把资源繁忙伪造成失去租约。
- 读路径（`aget_tuple`/`aget`/`alist`/delta）转换 PoolTimeout/OperationalError/
  锁等待/语句取消为 Busy；`check()` 与 `setup()` 对池/锁/语句超时抛
  `CheckpointBusyError`，GUC 配置错误不伪装为 Busy。
- Fenced Saver 的 `aput`/`aput_writes` 仍与 fence 校验同连接、同事务、同 Run 行锁；
  未移动校验、未提前释放租约。

## K. 瞬时故障与不确定提交处理

- `ExecutionManager` 捕获 `RuntimeResourceBusyError`：记录受控告警，不写
  completed/failed，不重跑图/工具/模型，不伪造 Checkpoint 成功。
- 其他执行路径的瞬时数据库错误（包括包装异常）在 Manager 边界识别，受控停止，
  不写终态。识别仅依据明确的 SQLSTATE、pool timeout 或 SQLAlchemy
  `connection_invalidated` 证据；不因 `OperationalError` / `InterfaceError` 类型本身
  或隐式 `__context__` 把普通应用异常/程序缺陷升级为瞬时资源故障。
- 当前尝试退出后停止心跳，保留租约；租约过期后由既有 Recovery 扫描接管。
  已用真实 PostgreSQL 验证：资源繁忙后租约过期，Recovery `scan_once()` 合法接管，
  owner/generation 更新。
- 心跳续约遇到瞬时业务连接池 TimeoutError 时只记录并继续下一周期，不取消 Handler、
  不误判租约丢失；真正 owner/generation/过期失败仍走既有停止路径。
- 未对 COMMIT 使用 `asyncio.timeout` 包裹并宣称确定回滚；Finalization 仍将提交
  异常返回 `retryable`，由既有恢复补写，不伪造成功/失败。

## L. 模型及工具重复执行保护

- 本批次未引入任何自动重试模型或工具的路径；资源繁忙直接停止当前尝试。
- 既有 RunBudgetGuard、AttemptGuard、ToolCall/ToolResult 两阶段持久化、审批授权
  边界保持不变。
- 既有真实测试（Graph Handler、Tool Execution、Approval、Recovery）全部通过。
- 限制：若 Checkpoint 写入瞬时失败发生在模型/工具结果尚未持久化的节点，Recovery
  可能按 LangGraph 语义重放该节点；本批次不新增重复调用，也不宣称任意节点重放都能
  避免重复模型请求。既有预算/工具结果持久化与幂等边界继续生效。

## M. Checkpoint Fencing 与 Recovery 兼容

- Fence 校验顺序、Run 行锁、`clock_timestamp()`、thread_id/owner/generation/lease/
  status 条件未变。
- 真正 fence 失败仍为 `CheckpointFenceError`，Runtime 仍抛 `LeaseLostError`；
  真实测试验证旧 generation 不能写入。
- Recovery 的过期租约接管、Running/Waiting Approval 恢复、Pending 公平领取路径未改；
  资源繁忙只延长“租约到期后可接管”的路径，不新增 Pending 伪造。

## N. D2 真实 Runtime 故障测试

`tests/integration/test_runtime_resource_isolation.py`：**11 passed**（37.64s）：

1. `CheckpointBusyError` 不是 `CheckpointFenceError`；
2. 池耗尽时 `aput`/`aget_tuple` 均为 Busy；释放后真实写读成功；
3. 真实 GraphExecutionHandler 在池耗尽时抛 `RuntimeResourceBusyError`，
   Task/Run 保持 running、lease owner/generation 不变、无终态事件；
4. ExecutionManager 对 `RuntimeResourceBusyError` 不写终态；
5. ExecutionManager 对业务连接池 TimeoutError 按瞬时资源故障处理，不写终态；
6. 心跳续约遇到瞬时的业务池 TimeoutError 不会取消 Handler 或误判租约丢失；
7. Coordinator 在资源繁忙后释放执行槽位（`available_slots` 恢复）；
8. 资源繁忙后租约过期，Recovery `scan_once()` 实际接管；
9. 真实 generation 不匹配仍为 Fence 失败；
10. Checkpoint 资源故障不释放有效 lease；
11. 3 条活动 SSE 连接存在时，真实 FakeProvider/Graph/Checkpoint Runtime 仍完成
    `stage_completed/verified`，SSE 计数不变。

真实数据库/psycopg 故障与“模拟 Committed 不确定”严格区分：本批次没有把模拟故障
宣称为真实网络断线验收。既有 `test_finalization_commit_ambiguity.py` 覆盖“提交前失败
回滚后恢复”“调用方看到错误但提交已成功时按 already_terminal 处理”，在本轮全量中
继续执行；未新增对 COMMIT 结果的伪造或自动重放。

## O. D3 SSE 全局连接容量

- 新增 `TASKFORGE_SSE_MAX_GLOBAL_CONNECTIONS=30`，正整数，且不得小于每用户上限；
  production 不能通过非法配置变为无限连接。
- `SSEConnectionManager` 同时维护每用户计数与进程 `_active`；`acquire()` 在同一个
  同步临界区先检查全局、再检查用户并一次性登记，拒绝时不产生部分注册。
- 用户上限保留 `429/42901`；全局上限新增 `503/50301`；服务停机仍为 503。
- 全局/用户计数只在建立连接时增加一次；心跳、轮询与事件不改变容量。

## P. SSE 联合准入与生命周期

- `ConnectionLease` 一次性释放；`release()` 对未知/重复释放不递减计数，用户计数归零
  即清理用户字典。
- 路由在认证、Run 归属、游标校验之后、构造 `SSEResponse` 之前联合 `acquire()`；
  响应构造异常释放 lease；生成器 finally、`SSEResponse.__call__` finally、停机路径
  均幂等释放。
- 已覆盖：用户上限、全局上限、认证/游标失败不消耗配额、响应构造失败释放、请求取消、
  发送超时、连接到期、终态关闭、应用停机。
- 全部拒绝发生在 HTTP 200/SSE 建立之前；没有“先 200 再发错误事件”的伪拒绝。

## Q. SSE 数据库资源及 Runtime 隔离证据

- `RunEventQueryService` 每个 `check_access`/`poll` 使用独立短 Session，查询结束
  立即释放；现有 `test_stream_releases_session_before_yielding` 继续通过，空闲时
  `engine.pool.checkedout() == 0`。
- SSE 只使用连接容量，不接触 Runtime Semaphore；全局执行槽位仍为 5、用户执行上限
  仍为 3。组合测试在 3 条 SSE 连接存在时运行真实 FakeProvider/Graph/Checkpoint
  Runtime 并完成 verified；Runtime 执行槽位与 SSE 计数互不影响。
- 数据库不可用时 SSE 只用既有有界 `SQLAlchemyError` 重试/错误帧，不伪造 Task/Run
  终态；未延长数据库全局超时来“通过”测试。
- 有限并发测试不等于生产容量压力测试；未宣称任意规模下绝对隔离。

## R. D3 真实 API / ASGI / loopback 验收

- `tests/unit/test_sse_connection_manager.py`：新增全局上限、联合原子性、重复释放、
  配置约束测试；**全部通过**。
- `tests/api/test_sse_api.py`：新增真实 FastAPI 路由的每用户 429、全局 503/50301、
  终态流结束后全局槽位释放；**全部通过**。
- `tests/integration/test_sse_global_capacity_http.py`：真实 Uvicorn loopback，
  每用户 2、全局 5；同时建立 5 条连接，第 6 条全局 503、用户第 3 条 429；
  停机唤醒后所有计数归零；另有 SSE 连接与 Runtime 5 槽位独立性的组合测试。
  **2 passed**。
- 现有 SSE 流式/发送超时/停机 HTTP 测试继续通过；客户端主动断开的 ASGI 级测试
  继续通过。

## S. A1/A2/B/C 与既有业务回归

已执行聚焦回归（中间批次 **207 passed / 133.11s**；之后补充 D1 全局 advisory lock、
D2 槽位释放/业务池超时、Settings 与 SSE 用例，最终全量见 T 节）：

- Batch C 单元 + 真实 PostgreSQL + Runtime：29 passed；
- Coordinator/Approval/Recovery/Finalization/Batch B 聚焦：通过；
- Checkpoint 16 passed、Graph Handler Runtime 6 passed；
- SSE 单元/API/流式/停机/全局容量：通过；
- D1 **12 passed**、D2 **11 passed**；
- Ruff / Format / mypy / lock / `git diff --check` 通过。

A1 BodyLimit、A2 限流/熔断、Batch B 准入、Batch C 公平算法未改。A2 真实 Redis
opt-in 测试未在本批执行，保留历史 20 passed 证据，不混淆。

## T. 全量质量门禁

本轮最终实际执行：

| 门禁 | 结果 |
|---|---|
| `uv run --locked pytest -q` | **1194 passed, 20 skipped, 2 warnings**（722.54s，exit 0） |
| `uv run --locked ruff check .` | 通过 |
| `uv run --locked ruff format --check .` | **266 files** 通过 |
| `uv run --locked mypy app` | **135 source files** 通过 |
| `uv lock --check --offline` | **102 packages** 通过 |
| `git diff --check` | 通过（exit 0） |

20 项 skipped 为 A2 原有真实 Redis opt-in 测试；本批未连接真实 Redis，不将其计为
passed，保留 A2 历史 20 passed 证据。前端未修改；保留历史 Vitest **34 files /
271 passed** 与 type-check/lint/format/build 证据，未重复运行。

## U. 文档更新

- `docs/ARCHITECTURE.md`：5.2.2 资源上限表与 D1/D2/D3 实现；5.9 全局 SSE 容量与
  短 Session。
- `docs/SECURITY.md`：7.2.1 准入预算；新增 7.2.3 数据库/Checkpoint/SSE 资源保护。
- `docs/API.md`：50301 扩展、Task 准入数据库资源超时、SSE 全局 503 与短 Session。
- `AGENTS.md`：本批次状态与证据。
- `.env.example`：数据库池/超时、准入预算、Checkpoint 6/3、SSE 全局 30。
- 本报告。

## V. 剩余 P0/P1/P2/P3

**P0：0**
**P1：0**

**P2：**

1. 连接池隔离不是 PostgreSQL 服务端 CPU/内存/I/O 的绝对隔离；总连接上界为业务 30 +
   Checkpoint 6，另加管理/测试连接。
2. 准入 8 秒是业务执行预算，不是已发出 COMMIT 的硬截止；提交结果不确定时不自动
   重放非幂等创建。
3. Checkpoint 资源故障发生在模型/工具结果尚未持久化的节点时，Recovery 可能按
   LangGraph 语义重放节点；本批不新增重复调用，但不宣称任意重放均无重复模型请求。
4. Recovery 接管依赖租约 TTL 到期，不是立即接管；这是既有 lease 语义。
5. SSE 全局容量是单进程配额，不支持多实例/多 Worker 全局共享。
6. 禁用用户 Pending 容量残留、历史超限候选截断、单进程近似公平、A2 剩余风险、
   Phase 03-A 凭据事件均保持原状态。
7. 未做生产容量压力测试；有限并发测试不等于生产容量验收。

**P3：**

1. 57014 只按查询取消分类，无法区分 statement_timeout 与其他取消原因。
2. Checkpoint `close()` 超时后只记录告警，极端情况下资源回收可能延后。
3. `attach_recovery` 对测试替身使用 `getattr`；非真实 Recovery 对象可能不共享调度器。
4. 旧 `claim_next_pending` FIFO 兼容入口仍保留，仅测试/非生产脚本使用。
5. 未新增数据库/SSE 资源指标或公开管理 API。

## W. 精确交付文件清单

新增（5）：

- `backend/app/core/db_errors.py`
- `backend/tests/integration/test_db_resource_protection.py`
- `backend/tests/integration/test_runtime_resource_isolation.py`
- `backend/tests/integration/test_sse_global_capacity_http.py`
- `docs/PHASE_03_B_BATCH_D_REPORT.md`

修改（25）：

- `backend/app/core/config.py`
- `backend/app/core/database.py`
- `backend/app/core/admission.py`
- `backend/app/services/task.py`
- `backend/app/services/conversation.py`
- `backend/app/services/sse.py`
- `backend/app/agent/scheduling.py`
- `backend/app/agent/checkpoint.py`
- `backend/app/agent/errors.py`
- `backend/app/agent/runtime.py`
- `backend/app/agent/manager.py`
- `backend/app/api/runs.py`
- `backend/app/main.py`
- `backend/tests/unit/test_settings.py`
- `backend/tests/unit/test_sse_connection_manager.py`
- `backend/tests/unit/test_sse_response_lifecycle.py`
- `backend/tests/unit/test_sse_shutdown_hook.py`
- `backend/tests/api/test_sse_api.py`
- `backend/tests/integration/test_sse_shutdown_http.py`
- `backend/tests/integration/test_sse_streaming_db.py`
- `.env.example`
- `AGENTS.md`
- `docs/API.md`
- `docs/ARCHITECTURE.md`
- `docs/SECURITY.md`

## X. 最终状态

**REPAIR_COMPLETE — READY_FOR_INDEPENDENT_REVIEW**

Batch D-R-FIX 已修复 Checkpoint 全路径有界等待与数据库异常严格分类；未 CLOSED、
未标记 ARCHIVE_READY；未执行 Git 写操作；未进入 Batch E。

## Y. Batch D-R-FIX 追加记录（2026-12-05）

### Y.1 P1-01：Checkpoint 全路径服务端有界等待

- 所有 Checkpoint psycopg 池连接通过 `configure` 设置会话级 PostgreSQL
  `statement_timeout` 与 `lock_timeout`（默认 30s / 5s，Settings 上限 300s / 60s）。
- `aget_tuple` / `aget` / `alist` / `aget_delta_channel_history` 的锁/语句超时转换为
  `CheckpointBusyError`；`check()` 增加真实表读取，`setup()` 的 advisory lock 等待
  同样受服务端超时约束；`close()` 仍使用有界池关闭。
- fenced 写路径保留事务局部更严格超时；Run 行锁、owner/generation/lease/status/thread
  校验与官方 saver 写入仍同连接、同事务、同 Run 行锁。
- 真实 PostgreSQL 验证：`LOCK TABLE checkpoints IN ACCESS EXCLUSIVE MODE` 下
  `aget_tuple`/`aget`/`alist`/delta 在 1 秒级 `lock_timeout` 内抛 Busy；写路径同样
  Busy；释放表锁后所有读取、`check()`、`setup()` 恢复；连接池可继续使用。
- 配置错误（GUC 非法值）不被伪装为 Busy；异常分类专项锁定
  `ValueError(context=OperationalError)`、非资源型 `OperationalError` 为非瞬时。

### Y.2 P1-02：数据库异常严格分类

- 仅识别 SQLAlchemy pool timeout、`55P03`、`57014`、`40P01`、`53300`、
  `57P01/57P02/57P03`、`08xxx`、SQLAlchemy `connection_invalidated` 和 asyncpg
  直接抛出的 socket `ConnectionError`（连接拒绝/重置）。
- 不再仅凭 `OperationalError` / `InterfaceError` 类型分类；不再沿隐式
  `__context__` 传播；显式 `raise ... from` 的 `__cause__` 仍可保留基础设施证据。
- 真实终止连接（`pg_terminate_backend`）仍识别为瞬时并可由连接池恢复；
  非资源型 `OperationalError` 与带 OperationalError 上下文的 `ValueError` 按普通
  业务失败终态处理，不写 Runtime Busy。

### Y.3 新增专项

- `backend/tests/integration/test_checkpoint_resource_timeouts.py` **9 passed**：
  读路径、delta、`check()`、`setup()`、`close()`、Busy 恢复、POOL/GUC 边界。
- `backend/tests/unit/test_db_error_classification.py` **23 passed**：
  资源/非资源/显式 cause/隐式 context/socket 连接错误矩阵。
- `backend/tests/integration/test_runtime_resource_isolation.py` 新增 2 项：
  非资源 `OperationalError` 与上下文 `ValueError` 正常进入 failed 终态。
- `backend/tests/integration/test_db_resource_protection.py` 新增真实连接终止分类、
  数据库 socket 拒绝时 API 有界返回 503/50301，以及非资源/上下文异常仍返回 500。

### Y.4 最终全量回归

`uv run --locked pytest -q`：

```text
1243 passed, 20 skipped, 3 warnings in 728.32s (0:12:08), exit 0
```

- 20 项 skipped 为 A2 真实 Redis opt-in，未计为 passed。
- 3 个 warning：`starlette.testclient` 的 anyio `BlockingPortal` 弃用告警，以及
  `websockets.legacy` / `uvicorn` websockets 的两项既有弃用告警。
- Ruff / Format **268 files**、mypy **135 source files**、`uv lock --check
  --offline` **102 packages**、`git diff --check` 均通过。
- 未调用真实 Qwen，未读取真实 `.env`，未连接真实开发/生产 PostgreSQL/Redis；
  未修改历史账本/Evidence/截图。

### Y.5 剩余边界

- 8 秒准入预算仍为操作级预算，不是严格整体 wall-clock；同组多条 SQL 可分别消耗
  语句超时。
- Checkpoint 池仍不是 PostgreSQL 服务端 CPU/内存/I/O 的绝对隔离。
- Recovery 仍依赖租约 TTL；已完成工具复用、预算不重置、审批不绕过等既有证据不变。
- 心跳“续约结果未知”的第三态（P2-03）按本轮范围未修改；SSE 全局/用户同时满的
  全局优先优先级（P3）、URL `options`/`isolation_level` 在连接期 fail-closed 的
  配置 UX（P3）保持原状。
- 未做生产容量压力测试；单实例单 Worker、A2 真实 Redis 未重跑、Phase 03-A 凭据事件
  保持原状态。
- asyncpg 建立连接阶段的内建 `TimeoutError`（目标主机不可达而非拒绝/重置）尚未统一
  映射为 503；本轮已覆盖连接拒绝/重置/终止、池耗尽和已建立连接失效。该项作为 P3
  边界保留，不伪装为程序错误已修复。

## Z. Batch D-R2-FIX 追加记录（2026-12-05）

本节修正 Y.2 中“SQLSTATE”来源表述，不改变 Y 节的历史测试记录；R2-P2-1 的完整
修复证据见 `docs/PHASE_03_B_BATCH_D_R2_FIX_REPORT.md`。

- `extract_sqlstate()` 现在只接受可信数据库驱动异常（`psycopg.Error`、
  `asyncpg.PostgresError`）或其 SQLAlchemy `DBAPIError.orig` 包装中的 SQLSTATE；
  任意应用异常上的 `sqlstate` / `pgcode` 不再被信任，任意异常的 `orig` 不再被
  递归跟随。
- SQLSTATE 必须为合法五位大写字母数字；非法长度、非字符串与空值不分类。
- 分类专项由 23 项扩展为 **57 passed**，覆盖真实 psycopg/asyncpg、SQLAlchemy
  包装、伪造属性、伪造 `orig`、显式 cause、隐式 context、格式校验与
  `connection_invalidated`。
- `test_db_resource_protection.py` **17 passed**，`test_runtime_resource_isolation.py`
  **14 passed**；新增伪造 SQLSTATE 的 API 500 与 Runtime failed 终态用例。
- R2-P2-2 配置口径已撤销：`checkpoint_lock_timeout_seconds` 正确范围为 1–60 秒，
  `checkpoint_statement_timeout_seconds` 为 1–300 秒，`checkpoint_pool_timeout_seconds`
  为大于 0 且最大 60 秒；未修改配置。
- 本轮定向回归：**97 + 135 + 167 passed**（命令间存在少量重复文件）；Ruff /
  Format **268 files**、mypy **135 source files**、lock **102 packages**、
  `git diff --check` 通过。
- 未重跑历史 1243 项全量；A2 真实 Redis 未重跑；未调用真实 Qwen；未执行 Git 写操作。
- Y.5 记录的“asyncpg 裸内建 `TimeoutError` 尚未统一映射为 503”边界仍保留：本轮只在
  分类函数中识别该异常，未新增裸 `TimeoutError` 的独立 API handler；绕过 SQLAlchemy
  数据库异常包装时仍按既有通用异常边界处理。
- 状态 **REPAIR_COMPLETE — READY_FOR_INDEPENDENT_REVIEW**。

## AA. Batch D-R3 独立复核与最终归档（2026-12-06）

D-R3 对 Batch D 原始实现、D-R-FIX、D-R2-FIX、异常分类兼容性、Checkpoint/Runtime/
Recovery 资源保护、配置与文档一致性执行最终独立复核。

- 复核结论：**ARCHIVE_READY**。
- P0 = 0；P1 = 0。
- P2 = 1：**D-R3-P2-01** — 内建 `TimeoutError` 被加入瞬时数据库故障分类，分类范围
  过宽。该问题非阻断：D-R2-FIX 指令 §3.3 曾要求保持内建 `TimeoutError`，影响有界
  且由租约/Recovery 兜底；未在本轮修复，保留给后续批次（D-R4 或清理批次）确认保留
  或撤销。
- P3 风险按独立复核报告保留：网络黑洞等待边界、Checkpoint 对
  `psycopg.OperationalError` 的较宽捕获、`start()` 池清理、`setup()` 解锁异常覆盖、
  可选驱动加载异常边界、A2 真实 Redis 未重跑等。
- 核心安全、数据库资源保护、Checkpoint、Runtime、Recovery 回归通过。
- 独立测试：97 + 135 + 167 + 164 passed（部分命令存在重复文件）；Ruff、Format、
  mypy、`uv lock --check --offline`、`git diff --check` 全部通过。
- 未重跑历史 1243 项全量；历史测试与修复记录保留；未执行 Git Push；未启动 Batch E。

最终状态：

- Batch D Implementation = **CLOSED**
- Batch D-R2-FIX = **CLOSED**
- Batch D-R3 = **PASS**
- Batch D Engineering Acceptance = **CLOSED**
- 03-B-D = **CLOSED**
- 03-B-E = **READY_TO_START（尚未启动，等待负责人授权）**