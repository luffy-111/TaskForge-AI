# Phase 03-B Batch E — 容量基础设施与全局任务准入验收报告

**日期**：2026-12-06  
**范围**：E-1 独立复核 + E-2 全局任务创建准入容量验证  
**最终状态**：**CLOSED（03-B-E 工程验收，2026-12-06；以本次归档提交成功为生效条件）**

> 性能数据均为本机隔离环境的观测结果。当前没有经过批准的硬性生产容量/延迟阈值，本报告不宣布达到生产容量标准。

---

## A. Git 基线与完整变更文件清单

### A.1 基线

| 项目 | 值 |
|---|---|
| Branch | `main` |
| HEAD | `8a318d1a5ca55b8825ad4c956f2ac4c03203342a` |
| 基线工作区 | 仅 E-1 的 6 个未跟踪文件 |
| 暂存区 | Empty |
| 生产代码修改 | 无 |
| Schema / Migration / 依赖 / `uv.lock` | 未修改 |
| ADR / 前端 / 历史 Evidence | 未修改 |
| Git 写操作 | 未执行 add / commit / push / reset / checkout / restore / clean |

### A.2 变更文件

修改（1）：

- `.gitignore`：新增 `backend/test-results/`，用于忽略容量原始证据。未改写或删除其他规则。

新增 E-1（6）：

- `backend/tests/capacity/__init__.py`
- `backend/tests/capacity/conftest.py`
- `backend/tests/capacity/support/__init__.py`
- `backend/tests/capacity/support/db.py`
- `backend/tests/capacity/support/loadgen.py`
- `backend/tests/unit/test_capacity_metrics.py`

新增 E-2（3 + 本报告）：

- `backend/tests/capacity/support/http.py`：HTTP 请求适配器、用户/会话准备、连接池采样、证据写入。
- `backend/tests/capacity/test_admission_contract.py`：H-02 至 H-08。
- `backend/tests/capacity/test_capacity_levels.py`：L1/L2/L3 顺序执行。
- `docs/PHASE_03_B_BATCH_E_REPORT.md`（本报告）。

E-1 的 `test_capacity_metrics.py` 在 E-2 授权范围内补充了 `duration_seconds` 边界测试；E-1 的 6 个文件均保留，无删除、无重命名。

---

## 1. E-1 独立复核结论

独立 Reviewer Agent 对 E-1 执行了只读复核，未由实施者自行升级状态。

```text
E1 = PASS
P0 = 0
P1 = 0
```

复核实际执行：

```text
cd backend
uv run --locked pytest tests/unit/test_capacity_metrics.py -q
# 16 passed in 10.46s

uv run --locked ruff check tests/capacity tests/unit/test_capacity_metrics.py
# All checks passed!

uv run --locked ruff format --check tests/capacity tests/unit/test_capacity_metrics.py
# 6 files already formatted

uv lock --check --offline
# Resolved 102 packages
```

复核确认：

- loopback 限制生效，远程主机被拒绝；
- 独立数据库创建、Alembic、Checkpoint CLI、dispose、`DROP DATABASE ... WITH (FORCE)` 正常；
- 用户清理只按 run 前缀删除，不使用 `TRUNCATE`；
- 负载生成器有界 worker、用户 Semaphore、Queue、异常隔离、取消清理；
- nearest-rank 百分位、错误码分类、JSON/CSV 安全、确定性均通过。

E-1 复核保留的 P2/P3 边界：

- **P2**：worker 等待用户 Semaphore 时仍占用全局 worker 槽位，`global_concurrency` 是上限而非实际并发；E-2 已用 `ConcurrencyProbe` 记录实际值。
- **P2**：原 E-1 测试未直接覆盖 `duration_seconds`、最大并发边界、`capacity_run` 清理；E-2 补充了 duration 测试，并通过 H/L 场景实际使用 `capacity_run` 与并发探针。
- **P3**：URL Query 覆盖（`?host=` 等）未拒绝、`cleanup_capacity_users` 的 `LIKE` 未转义、dispose 异常时 drop 可能跳过、`duration_seconds` 非有限值未拒绝、CSV 不包含 skipped 行。均为低风险，未在 E-2 扩大修复范围。

---

## 2. H-02 至 H-08 测试矩阵

所有请求经过真实 `create_app()`、真实 FastAPI 路由、真实 Authentication 依赖、真实 `TaskService`/Repository/Admission 和真实隔离 PostgreSQL；没有 Mock TaskService、TaskRepository 或 AdmissionService。HTTP 使用 `httpx.ASGITransport`，属于进程内 ASGI 层真实路由调用，不是网络/TCP 层压测。

| 场景 | 参数 | 实际结果 | 数据一致性 | 结论 |
|---|---|---|---|---|
| H-02 单用户 Pending | 1 用户，20 请求，全局并发 20，每用户并发 20 | 201=10，42903=10，42904=0，50301=0，其他 5xx=0 | Task=10，Run=10，USER Message=10，Pending=10 | PASS |
| H-03 全局 Pending | 11 用户 ×10，110 请求，全局并发 10，每用户并发 10 | 201=100，42904=10，42903=0，50301=0 | Task=Run=Message=Pending=100 | PASS |
| H-04 执行中优先级 | 真实 FakeProvider Runtime，3 个同用户执行中，Gate 暂停 | 第 4 个请求 429/42902；3 个任务最终 completed；provider 调用 3 次 | Task=Run=USER Message=3，completed=3 | PASS |
| H-05 幂等并发 | 同用户、同 Key、同 fingerprint，20 并发 | 20×201，全部同一 Task ID；不同 fingerprint 为 409/40904 | Task=Run=USER Message=1，Pending=1 | PASS |
| H-06 Advisory Lock | 独立连接持有全局 `pg_advisory_xact_lock` | 请求 503/50301，等待约 2038ms；失败期间 0 写入；释放后 201 | 失败计数 0；恢复后 Task=Run=Message=1 | PASS |
| H-07 行锁竞争 | 用户行锁 + Conversation 行锁 | 用户锁 503/50301 约 2040ms；Conversation 锁 503/50301 约 2012ms；失败期间 0 写入；释放后均 201 | 失败计数 0；恢复后 Task=Run=Message=2 | PASS |
| H-08 连接池复用 | 10 次 checkout/release | 10 次均 `read committed` / `5s` / `2s`；唯一 backend pid 1 个，发生复用 | — | PASS |

### 2.1 H-02 明细

- 10 个 201 创建了 10 个 Pending Task、10 个 Run、10 个 USER Message。
- 10 个 42903 未产生任何 Task/Run/Message 部分写入。
- 没有 42904、50301、其他 5xx、timeout 或 exception。

### 2.2 H-03 明细

- 前 100 个请求填满全局 Pending 100；后 10 个请求属于尚未达到每用户上限的用户，返回 42904。
- 42903=0，说明本次确定性计划没有触发用户级上限。
- Task=Run=USER Message=Pending=100，无超发、无重复、无丢失。

### 2.3 H-04 明细

- 3 个同用户任务通过真实 HTTP 创建为 Pending。
- 真实 `GraphExecutionHandler` + `FakeProvider` + 真实 Checkpoint 启动，3 个任务进入 running 后 Gate 暂停 Planner 调用。
- 第 4 个 HTTP 创建返回 429/42902，优先于 Pending 上限判断。
- 释放 Gate 后 3 个任务 completed；没有任何 SQL 直接修改 Task 状态来伪造 running。
- Runtime 清理后 `coordinator.stop()` 报告 clean。

### 2.4 H-05 明细

- 20 个并发请求全部返回 201，且只产生一个 Task ID。
- 数据库中只有 1 个 Task、1 个 Run、1 个 USER Message；Pending 仍为 1。
- 同 Key 不同 fingerprint 返回 409/40904，数据库计数不变。

### 2.5 H-06 明细

- 独立数据库连接持有真实事务级全局 Advisory Lock。
- 请求在约 2038ms 后返回 503/50301，符合 2 秒 `lock_timeout` 预期，且低于 5 秒请求等待上限。
- 失败请求没有产生 Task/Run/Message。
- 释放锁后同一用户创建成功，计数 1/1/1。

### 2.6 H-07 明细

- 用户行锁：外部事务 `SELECT users ... FOR UPDATE`，请求约 2040ms 后 503/50301；事务回滚后无 Task/Run/Message；释放后创建成功。
- Conversation 行锁：外部事务锁定 Conversation 行，请求在准入后写 USER Message 时等待约 2012ms 后 503/50301；Task/Run/Message 全部回滚；释放后创建成功。
- 最终两个用户各有 1 个 Task/Run/USER Message。

### 2.7 H-08 明细

- 10 次连接获取均返回 `transaction_isolation=read committed`、`statement_timeout=5s`、`lock_timeout=2s`。
- 10 次中只出现一个 backend pid（25552），证明至少发生一次物理连接复用。
- 未修改连接池配置。

---

## 3. L1/L2/L3 运行参数及实际结果

每级使用独立 `CAPACITY_RUN_ID`、独立临时 PostgreSQL 数据库，按 L1 → L2 → L3 顺序执行；任一级失败即停止。L1/L2/L3 的 app 设置 `runtime_enabled=false`、`recovery_enabled=false`，没有 Dispatcher/Recovery 消费 Pending 任务。

### 3.1 参数

| 级别 | 用户 | 全局并发 | 每用户并发 | 总请求 | 时间上限 | Seed |
|---|---:|---:|---:|---:|---:|---:|
| L1 | 10 | 20 | 2 | 200 | 120s | 2026120601 |
| L2 | 50 | 50 | 1 | 500 | 300s | 2026120602 |
| L3 | 100 | 100 | 1 | 1000 | 300s | 2026120603 |

统一使用：固定 `total_requests` 的闭环 worker 池；`request_timeout_seconds=30`；`duration_seconds` 仅为安全截止；到期停止启动新请求；不自动重试。

### 3.2 实际结果

| 指标 | L1 | L2 | L3 |
|---|---:|---:|---:|
| total | 200 | 500 | 1000 |
| completed | 200 | 500 | 1000 |
| skipped | 0 | 0 | 0 |
| success (201) | 100 | 100 | 100 |
| rejected | 100 | 400 | 900 |
| 42902 | 0 | 0 | 0 |
| 42903 | 100 | 0 | 0 |
| 42904 | 0 | 400 | 900 |
| 50301 | 0 | 0 | 0 |
| other_5xx | 0 | 0 | 0 |
| timeout / exception / other | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| Pending Task | 100 | 100 | 100 |
| Task / Run / USER Message | 100 / 100 / 100 | 100 / 100 / 100 | 100 / 100 / 100 |
| 实际最大活跃请求 | 19 | 38 | 70 |
| 每用户实际最大并发 | 2 | 1 | 1 |
| 连接池最大 checked out | 19 | 30 | 30 |
| 连接池最大 overflow | -1（低于 pool_size 的原始值） | 10 | 10 |

解释：

- L1 有 10 用户 ×20 请求；每用户 Pending 上限 10，因此 100 成功、100 个 42903，全局 100 恰好填满，无 42904。
- L2 为 50 用户 ×10 请求；全局 Pending 100 先于用户上限生效，因此 100 成功、400 个 42904、0 个 42903。
- L3 为 100 用户 ×10 请求；同样 100 成功、900 个 42904、0 个 42903。
- L1 `pool.overflow()` 的原始值为 -1：SQLAlchemy 在 checked out 小于 pool_size 时返回负值，不是错误；实际没有使用 overflow 连接。

---

## 4. 吞吐量与 P50/P95/P99

| 级别 | 吞吐量（完成请求/秒） | P50 | P95 | P99 | Max |
|---|---:|---:|---:|---:|---:|
| L1 | 114.29 | 129.99 ms | 252.22 ms | 320.65 ms | 354.05 ms |
| L2 | 132.77 | 188.72 ms | 549.11 ms | 704.46 ms | 760.71 ms |
| L3 | 151.31 | 361.09 ms | 765.58 ms | 978.05 ms | 1087.69 ms |

说明：

- 吞吐量为 completed requests / wall-clock elapsed，包含成功与设计性拒绝。
- 延迟为真实 FastAPI 路由 + DB 准入的端到端 HTTP 观测，包含认证、中间件、连接池等待与业务写入；没有单独宣称内部准入事务耗时。
- 实际最大活跃请求数低于配置 worker 上限（L1 19/20、L2 38/50、L3 70/100），不能将 worker 数量直接当作实际并发。
- 上述为单机 pgserver 隔离环境观测值，不是生产容量标准；没有批准的硬性阈值。

---

## 5. 错误码分布

| 级别 | 201 | 42902 | 42903 | 42904 | 50301 | other_5xx | timeout | exception | other |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| H-02 | 10 | 0 | 10 | 0 | 0 | 0 | 0 | 0 | 0 |
| H-03 | 100 | 0 | 0 | 10 | 0 | 0 | 0 | 0 | 0 |
| L1 | 100 | 0 | 100 | 0 | 0 | 0 | 0 | 0 | 0 |
| L2 | 100 | 0 | 0 | 400 | 0 | 0 | 0 | 0 | 0 |
| L3 | 100 | 0 | 0 | 900 | 0 | 0 | 0 | 0 | 0 |

- H-04 第 4 个请求：429/42902；H-05 冲突：409/40904。
- H-06/H-07 锁竞争：503/50301。
- 所有授权场景均无未分类 5xx、timeout 或客户端 exception。

---

## 6. PostgreSQL 连接池与 Advisory Lock 分析

### 6.1 连接池

- 业务 Engine：pool_size 20、max_overflow 10、pool_timeout 3s、statement_timeout 5s、lock_timeout 2s、`READ COMMITTED`。
- L2/L3 观测到最大 checked out 30（20 + 10 overflow），说明高并发下使用了全部溢出连接；没有出现 pool timeout 或由此导致的 5xx。
- L1 最大 checked out 19，未使用 overflow。
- H-08 连续 10 次 checkout/release 均得到相同 backend pid（25552），证明物理连接复用；每次均保持 `read committed` / `5s` / `2s`。
- 未修改连接池配置来绕过问题。

### 6.2 Advisory Lock

- H-06 持有全局 Advisory Lock 时，真实创建请求在约 **2038ms** 后返回 503/50301，符合 2 秒 `lock_timeout`。
- H-07 用户行锁约 **2040ms**、Conversation 行锁约 **2012ms** 返回 503/50301；失败请求事务完整回滚。
- L1/L2/L3 没有出现 50301；全局准入锁在高并发下没有把锁等待转化为未分类错误。
- 2 秒锁等待与 8 秒准入事务预算的关系：H-06/H-07 的 50301 是锁等待超过 2 秒的受控拒绝，不是 8 秒整体预算耗尽；L 级未观察到 50301，说明本轮并发下准入事务在锁等待边界内完成。

---

## 7. Task / Run / USER Message 一致性证据

| 场景 | Task | Run | USER Message | Pending | 结论 |
|---|---:|---:|---:|---:|---|
| H-02 | 10 | 10 | 10 | 10 | 一致 |
| H-03 | 100 | 100 | 100 | 100 | 一致 |
| H-04 | 3 (completed) | 3 (completed) | 3 | 0 | 一致 |
| H-05 | 1 | 1 | 1 | 1 | 一致 |
| H-06 失败阶段 | 0 | 0 | 0 | 0 | 无部分写入 |
| H-06 恢复后 | 1 | 1 | 1 | 1 | 一致 |
| H-07 失败阶段 | 0 | 0 | 0 | 0 | 无部分写入 |
| H-07 恢复后 | 2 | 2 | 2 | 2 | 一致 |
| L1 | 100 | 100 | 100 | 100 | 一致 |
| L2 | 100 | 100 | 100 | 100 | 一致 |
| L3 | 100 | 100 | 100 | 100 | 一致 |

所有成功创建均同时产生 Task、首个 Run 和 USER Message；拒绝请求没有产生孤立 Task、Run 或 Message。

---

## 8. 事务回滚与恢复证据

- H-06：锁等待超时后失败计数为 0；释放锁后同一用户创建成功，计数 1/1/1。
- H-07 用户行锁：失败期间 0 个 Task/Run/Message；释放后创建成功。
- H-07 Conversation 行锁：Task/Run 已在准入事务中写入后，消息写入因 Conversation 行锁等待而超时；最终计数仍为 0，证明同一事务完整回滚；释放后创建成功。
- H-04：真实 Runtime 的 3 个任务在 Gate 释放后 completed；第 4 个请求 42902，未创建 Task。
- L1/L2/L3：所有拒绝均为准入阶段的设计性 429，没有部分写入；Pending 数等于成功数。

---

## 9. JSON / CSV 证据位置

正式证据目录（已加入 `.gitignore`，不提交原始数据）：

```text
backend/test-results/capacity/<CAPACITY_RUN_ID>/
    summary.json
    requests.csv
    environment.json
    db_counts.json
```

说明：`requests.csv` 由 loadgen 驱动的运行生成（H-02、H-03、L1/L2/L3）。H-04 至 H-08 是自定义契约场景，生成 `summary.json`、`db_counts.json` 和 `environment.json`，不生成请求级 CSV。

本轮 E-2 最新运行：

| 场景 | CAPACITY_RUN_ID |
|---|---|
| H-02 | `cap-20261206T045424-bc03fb89b550` |
| H-03 | `cap-20261206T045426-24b8141f170e` |
| H-04 | `cap-20261206T045430-43ff40c5ab21` |
| H-05 | `cap-20261206T045433-5d4bf12f0c1c` |
| H-06 | `cap-20261206T045435-02c659e15068` |
| H-07 | `cap-20261206T045440-8d3c84761e6e` |
| H-08 | `cap-20261206T045446-31901ef06d24` |
| L1 | `cap-20261206T045448-d037232cb1fd` |
| L2 | `cap-20261206T045452-34b2f3156785` |
| L3 | `cap-20261206T045458-160120862726` |

历史容量证据目录保留，不删除。`requests.csv` 只包含请求序号、内部用户标识、请求类型、状态码、业务码、耗时、成功/超时/异常类型；不包含密码、JWT、Token、API Key、Authorization、请求/响应正文。`environment.json` 只记录 host/port/name，不记录密码。

---

## 10. P0 / P1 / P2 / P3 风险清单

### P0

- 无。

### P1

- 无。

### P2

1. **ASGI 层而非网络/TCP 层**：使用 `httpx.ASGITransport` 调用真实 FastAPI app，未启动 Uvicorn 监听端口；本报告的并发/吞吐不包含网络栈、反向代理或网关容量。
2. **单机 pgserver 非生产等价**：PostgreSQL 16.2 临时实例运行在 Windows 本机，不等于生产硬件、参数、连接数或 I/O 条件。
3. **实际并发低于 worker 上限**：L1 19/20、L2 38/50、L3 70/100；worker 数量只是上限，报告已用 `ConcurrencyProbe` 记录实际值。
4. **无内部准入事务耗时仪表**：报告中的延迟是端到端 HTTP 观测；未修改生产代码增加内部 span，无法区分认证、连接池、锁等待和写入的精确耗时。
5. **无批准的生产性能阈值**：吞吐/P50/P95/P99 仅作观测，不宣布达到生产容量标准。
6. **Checkpoint 池未做容量压力**：H-04 只验证 Runtime 执行路径；E-2 不覆盖 Checkpoint 池耗尽（属后续范围）。
7. **E-1 复核 P2 边界**：worker 等待每用户 Semaphore 时占用全局槽位；E-2 已记录实际并发，但生成器本身未改为工作保持调度。

### P3

1. E-1 `assert_loopback_database_url` 未拒绝 `?host=`/`?hostaddr=`/`?service=` 等 Query 覆盖；当前 URL 来自可信 `pg_uri`。
2. `cleanup_capacity_users` 的 `LIKE` 未转义 `%`/`_`；生成 run ID 只含字母数字和连字符。
3. `duration_seconds` 的 NaN 会绕过 `<= 0` 校验；本轮实际使用有限正数。
4. `write_results_csv` 不输出 skipped 行；本轮 L1/L2/L3 skipped 均为 0。
5. L1 `pool.overflow()` 原始值为 -1，低于 pool_size 时 SQLAlchemy 返回负值；已按原始值保留，不作错误解释。
6. pgserver 会话清理阶段出现 `I/O operation on closed file` 日志；pytest exit 0，测试全部通过，属于夹具清理日志。
7. 证据目录会随重复运行增长；本轮保留历史目录，未删除。

---

## 11. 与 E-1 的兼容性及回归结果

- E-1 的 6 个文件完整保留，未删除、未重命名。
- E-1 聚焦测试在补充 duration 边界后为 **17 passed in 10.40s**。
- E-2 专项：`pytest tests/capacity -q` → **8 passed in 52.56s**。
- E-1 + E-2 联合聚焦：`pytest tests/unit/test_capacity_metrics.py tests/capacity -q` → **25 passed in 55.58s**。
- 静态门禁：
  - `uv run --locked ruff check .` → All checks passed
  - `uv run --locked ruff format --check .` → 277 files already formatted
  - `uv lock --check --offline` → 102 packages
  - `git diff --check` → exit 0（仅既有 LF/CRLF 提示）
- 本轮未重跑全量后端 pytest；全量回归属于 E-6，不以 E-2 专项结果冒充全量。
- 未修改生产代码、Schema、Migration、依赖、`uv.lock`、ADR、前端或历史 Evidence。

---

## 12. 最终状态

**IMPLEMENTATION_COMPLETE — READY_FOR_INDEPENDENT_REVIEW**

E-1 独立复核 **PASS**；H-02 至 H-08 全部 PASS；L1/L2/L3 全部 PASS 且严格顺序执行；没有 P0/P1；没有未分类 5xx、超发、数据不一致、非预期部分写入或无法恢复的锁竞争。容量数据作为本机隔离环境观测结果保留，不宣称生产容量标准。

> 本节保留 E-2 阶段原始结论。E-6 最终工程验收、修复与全量门禁见 §13。

---

## 13. E-6 最终工程验收、全量回归与归档准备（2026-12-06）

**范围**：Batch E 的 E-1/E-2/E-6。E-3/E-4/E-5 未进入，未声称完成。E-6 仅处理测试设施、回归、静态门禁、报告与归档准备；未修改生产代码、Schema/Migration、依赖/`uv.lock`、前端、A1/A2/B/C/D 已归档实现、ADR 或历史 Evidence。

### 13.1 Git 基线与工作区

| 项目 | 值 |
|---|---|
| Branch | `main` |
| HEAD | `8a318d1a5ca55b8825ad4c956f2ac4c03203342a` |
| 暂存区 | Empty |
| Git 写操作 | E-6 验收阶段未执行；归档提交由本次授权单独执行，Commit Hash 不写入本文件 |

工作区仅包含：

- 修改：`.gitignore`（新增 `backend/test-results/`，一行）。
- 新增测试设施：`backend/tests/capacity/`（8 个 Python 文件）与 `backend/tests/unit/test_capacity_metrics.py`。
- 新增报告：`docs/PHASE_03_B_BATCH_E_REPORT.md`、`docs/PHASE_03_B_BATCH_E_REVIEW_REPORT.md`。

`git diff --stat` 仅显示 `.gitignore` 一处新增；未发现 `app/`、`alembic/`、`pyproject.toml`、`uv.lock`、`frontend/` 或历史 Evidence 的修改。E-1/E-2 原始文件均保留，无删除、重命名或覆盖。

### 13.2 E-1 遗留风险核对与最小修复

| 事项 | E-6 处理 | 证据 |
|---|---|---|
| URL Query 覆盖 loopback 限制 | 修复。Windows 拒绝任意 Query；POSIX 只允许 pgserver 的单个 `host` 绝对目录 socket，拒绝 `hostaddr`、重复/编码/其他键、authority+socket 歧义和 dialect 重写目标 | `db.py` URL guard；9 个 Query 参数测试、POSIX allow/reject、Windows 分支 |
| dispose 失败后跳过 DROP | 修复。dispose、初始化、body 或 admin 连接失败后仍尝试 `DROP DATABASE ... WITH (FORCE)`；body 原始异常优先 | dispose 失败、初始化失败、body 异常与 cleanup 失败组合测试 |
| 清理阶段控制流异常 | 修复。body 成功时，清理中的 `CancelledError` / `KeyboardInterrupt` / `SystemExit` / `GeneratorExit` 在 DROP 后重抛，不伪装成 `RuntimeError` | cancellation cleanup 测试 |
| LIKE 前缀未转义 | 修复。`%`、`_`、`\` 均转义并使用 `ESCAPE '\'` | prefix/LIKE 安全测试 |
| 未验证 Alembic/Checkpoint 是否创建对象 | 修复。测试直接断言 `alembic_version`、`tasks`、`execution_runs`、`users` 与 Checkpoint 表存在 | 隔离数据库测试 |
| 空样本非法 percentile | 修复。先校验 `p`，空样本不会掩盖非法参数 | 空样本/边界测试 |
| `summarize_pool` 重复导出 | 清理。定义与 `__all__` 均为单次 | `http.py` 检查 |
| `duration_seconds` NaN、CSV skipped 行、`pool.overflow()` 负值等 | 未在本轮修改；保留为 P3 | 见 §13.8 |

未发现需要扩大修改范围的生产代码缺陷；未用 mock 掩盖真实 PostgreSQL、Alembic、Checkpoint、FastAPI 路由或准入事务。

### 13.3 测试设施实际变更

修改：

- `backend/tests/capacity/support/db.py`：URL 安全 guard、POSIX pgserver socket 允许条件、逗号多主机拒绝、清理流程与 DROP 保证、LIKE 转义。
- `backend/tests/capacity/support/loadgen.py`：percentile 参数校验顺序。
- `backend/tests/capacity/support/http.py`：清理 `summarize_pool` 的重复导出。
- `backend/tests/unit/test_capacity_metrics.py`：补强 URL、数据库生命周期、清理与统计边界测试。

未修改 `backend/tests/capacity/conftest.py`、E-2 契约测试或 L1/L2/L3 测试逻辑；未修改生产代码、Schema/Migration、依赖或前端。

### 13.4 新增/更新测试结果

E-1 单元测试：

```text
uv run --locked pytest tests/unit/test_capacity_metrics.py -q
42 passed in 24.67s
```

新增覆盖包括：

- 9 个 URL Query 覆盖参数（host/hostaddr/port/dbname/user/service/options/重复/编码）。
- POSIX pgserver socket 正常路径、非目录/非绝对路径/逗号目录/authority+socket/Windows 分支拒绝。
- Alembic 与 Checkpoint 表/对象初始化断言。
- dispose 失败、初始化失败、body 异常与 cleanup 异常、cleanup cancellation 后的 DROP。
- LIKE 前缀与 `%`/`_`/`\` 转义。
- 空样本非法 percentile。

E-1+E-2 聚焦回归：

```text
uv run --locked pytest tests/unit/test_capacity_metrics.py tests/capacity -q
50 passed in 74.05s
```

L1/L2/L3 重新执行，使用新的 `CAPACITY_RUN_ID`；未执行 L4/L5，未增加未授权压力测试。

### 13.5 最终全量后端回归

```text
uv run --locked pytest -q
1329 passed, 20 skipped, 3 warnings in 683.66s (0:11:23)
EXIT: 0
```

- 20 项 skipped 全部为 A2 真实 Redis opt-in 集成；未配置 `TASKFORGE_TEST_REDIS_URL` 与 `ALLOW=1`，不将 skipped 计为 passed。
- 使用真实临时 pgserver PostgreSQL 16.2、真实 Alembic 与 Checkpoint CLI；`tests/conftest.py` 设置 `ENVIRONMENT=test`、测试 JWT、`TASKFORGE_QWEN_ENABLED=false`、`TASKFORGE_DISABLE_DOTENV=1`，并将 `Settings.model_config["env_file"]` 置空。
- 未读取真实 `.env`，未调用真实 Qwen，未连接真实业务 PostgreSQL/Redis；Runtime 测试使用 FakeProvider 或测试装配。
- pgserver 退出阶段的 `ValueError: I/O operation on closed file` 为既知清理日志，pytest exit 0。

### 13.6 静态门禁

| 命令 | 结果 |
|---|---|
| `uv run --locked ruff check .` | All checks passed |
| `uv run --locked ruff format --check .` | 277 files already formatted |
| `uv run --locked mypy app` | Success: no issues found in 135 source files |
| `uv lock --check --offline` | Resolved 102 packages |
| `git diff --check` | exit 0（仅 `.gitignore` 的 LF/CRLF 提示） |

另检查全部未跟踪 Python 文件：9 个，均在授权测试路径；Ruff/Format 覆盖通过。`git diff --check` 不覆盖未跟踪文件，因此对未跟踪 Python 文件单独执行了格式检查；文档为 Markdown，无代码门禁变更。

### 13.7 独立复核

- E-1/E-2 归档前独立复核：**E-1 = PASS、E-2 = PASS、Batch E = ARCHIVE_READY、P0/P1 = 0**，详见未修改的 `docs/PHASE_03_B_BATCH_E_REVIEW_REPORT.md`。
- E-6 第一次聚焦复核：Windows 基线 **PASS**；指出 POSIX pgserver Query 兼容性 P1、清理控制流 P2、body 异常覆盖 P2 及 P3。相关代码与测试已修复。
- E-6 第二次差异复核：**PASS，无 P0/P1**；指出 POSIX 测试断言 P2 与逗号多主机 P3。已修复。
- E-6 最终差异复核：**PASS，无 P0/P1/P2**；仅保留非阻断 P3（极端包含逗号的 TMPDIR 会被拒绝）。最终复核命令 `uv run --locked pytest tests/unit/test_capacity_metrics.py -q` 为 **42 passed in 25.05s**。

### 13.8 E-2 容量证据（保留原值）

| 级别 | 请求总数 | 成功 201 | 42903 | 42904 | 50301 | other_5xx | timeout / exception | skipped |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| L1 | 200 | 100 | 100 | 0 | 0 | 0 | 0 / 0 | 0 |
| L2 | 500 | 100 | 0 | 400 | 0 | 0 | 0 / 0 | 0 |
| L3 | 1000 | 100 | 0 | 900 | 0 | 0 | 0 / 0 | 0 |

- 合计 1700 个请求、300 个成功、1400 个设计性拒绝、0 个 50301/未分类 5xx/timeout/exception/skipped。
- Pending 均为 100；Task / Run / USER Message 与成功数一致（100/100/100）。
- 吞吐量（completed/elapsed）：L1 114.29/s、L2 132.77/s、L3 151.31/s；P95：252.22/549.11/765.58 ms；实际最大活跃请求：19/38/70（worker 上限 20/50/100）。
- 以上为单机隔离 pgserver 观测值；没有批准的生产容量或 SLA 阈值，不宣称达到生产容量标准。历史 Evidence 目录保留，未覆盖或删除。

### 13.9 剩余风险与历史未关闭项

未关闭的架构/验证边界（不转化为已解决）：

1. ASGI 层测试，不含真实网络、反向代理、网关或生产 TCP 栈。
2. 单机临时 pgserver 不等于生产硬件、参数、连接数或 I/O 条件。
3. 实际最大并发低于 worker 上限，worker 数不能当作实际并发。
4. 未增加内部准入事务 span，端到端延迟无法分解认证、连接池、锁等待与写入。
5. 没有批准的生产性能阈值；Checkpoint 池未做容量压力。
6. E-1 worker 等待每用户 Semaphore 时占用全局槽位；生成器未改为工作保持调度。
7. P3：`duration_seconds` 的 NaN 不入本轮修复；`requests.csv` 不输出 skipped 行；`pool.overflow()` 在低于 pool_size 时可为负；pgserver 清理日志；证据目录随重复运行增长。
8. POSIX pgserver 支持仅由单元测试分支覆盖，未在 Linux/macOS 实机执行真实 socket 集成；当前验收环境为 Windows。
9. 历史风险保持原状：D-R3-P2-01、禁用用户历史 Pending 容量、历史超限候选 LIMIT、公平调度边界、生产容量压测、A2 真实 Redis 历史证据、Phase 03-A 历史凭据暴露事件均未关闭或未被本轮证明。

### 13.10 最终状态

```text
E-1 = PASS
E-2 = PASS
E-6 = PASS
03-B-A1 = CLOSED
03-B-A2 = CLOSED
03-B-B  = CLOSED
03-B-C  = CLOSED
03-B-D  = CLOSED
03-B-E  = CLOSED
Batch E = CLOSED
Phase 03-B = CLOSED
Phase 03-C = READY_TO_START（尚未启动）
```

上述 CLOSED 状态**以本次归档提交成功为生效条件**；Commit Hash 不写入本文件。E-3/E-4/E-5 未纳入本批次授权范围，未声称完成；未执行 Git Push，未启动 Phase 03-C。