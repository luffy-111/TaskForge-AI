# Phase 03-B Batch E 最终独立复核报告

**日期**：2026-12-06  
**复核对象**：E-1 容量测试基础设施 + E-2 H-02 至 H-08、L1/L2/L3  
**复核方式**：两个独立只读 Reviewer Agent 并行审查，复查原始测试、原始 JSON/CSV 证据与数据库计数；不把实施者报告中的结论直接作为 PASS 依据。  
**最终结论**：

```text
E-1 = PASS
E-2 = PASS
Batch E = ARCHIVE_READY
P0 = 0
P1 = 0
```

残余 P2/P3 见第 8 节；P2 不构成阶段验收阻断，但应在后续治理中处理。

---

## 1. Git 基线与文件范围

### 1.1 基线

| 项目 | 值 |
|---|---|
| Branch | `main` |
| HEAD | `8a318d1a5ca55b8825ad4c956f2ac4c03203342a` |
| 暂存区 | Empty |
| 已跟踪修改 | `.gitignore` 仅新增一行 |
| Git 写操作 | 未执行 add / commit / push / reset / checkout / restore / clean |

`.gitignore` 实际差异：

```diff
+backend/test-results/
```

只增加容量证据忽略规则，未改写或删除其他规则。

### 1.2 变更文件

修改（1）：

- `.gitignore`

新增 E-1（6）：

- `backend/tests/capacity/__init__.py`
- `backend/tests/capacity/conftest.py`
- `backend/tests/capacity/support/__init__.py`
- `backend/tests/capacity/support/db.py`
- `backend/tests/capacity/support/loadgen.py`
- `backend/tests/unit/test_capacity_metrics.py`

新增 E-2（3）：

- `backend/tests/capacity/support/http.py`
- `backend/tests/capacity/test_admission_contract.py`
- `backend/tests/capacity/test_capacity_levels.py`

新增文档（2）：

- `docs/PHASE_03_B_BATCH_E_REPORT.md`（实施报告，本轮不修改）
- `docs/PHASE_03_B_BATCH_E_REVIEW_REPORT.md`（本复核报告）

### 1.3 文件边界结论

- E-1 的 6 个文件完整保留，无删除、无重命名。
- E-2 的 3 个文件全部属于授权范围。
- 未修改生产代码、Schema、Migration、依赖、`uv.lock`、ADR、前端或历史 Evidence。
- `backend/test-results/` 已被 `.gitignore` 忽略；`git ls-files backend/test-results/*` 为空，没有容量原始证据进入 Git。
- 复核前已有的 37 个容量证据目录全部保留；复核测试运行只创建新的唯一 run 目录，未覆盖或删除历史证据。

---

## 2. E-1 独立复核结论

### 2.1 结论

**E1 = PASS**；P0 = 0，P1 = 0。

独立 Reviewer 实际执行：

```text
cd backend
uv run --locked pytest tests/unit/test_capacity_metrics.py -q
# 17 passed in 10.53s

uv run --locked ruff check tests/capacity tests/unit/test_capacity_metrics.py
# All checks passed!

uv run --locked ruff format --check tests/capacity tests/unit/test_capacity_metrics.py
# 9 files already formatted

uv lock --check --offline
# Resolved 102 packages
```

独立只读探针另行确认：

- `global_concurrency=4`、`per_user_concurrency=2` 时，实际 `max_active=4`、`max_per_user=2`；
- `duration_seconds=0.02` 时没有请求在截止后启动，`skipped = total - completed`；
- 取消后没有遗留任务；
- 分类结果 `rejected=2`，50301 与 other_5xx 未混入；
- 百分位符合 nearest-rank。

### 2.2 E-1 覆盖的 12 项

| # | 检查项 | 结果 |
|---|---|---|
| 1 | loopback 安全边界 | 直接远程 authority 主机被拒绝；Query 参数绕过为 P2 |
| 2 | 独立数据库、Alembic、Checkpoint、dispose/drop | 通过；表存在性未显式断言为 P2 |
| 3 | 用户清理仅按 run 前缀 | 代码正确；E-1 测试未直接覆盖，E-2 间接使用 |
| 4 | 有界并发、Semaphore、Queue | 实现正确；E-1 测试未断言，独立探针通过 |
| 5 | 取消与异常隔离 | 通过 |
| 6 | duration_seconds | skipped 记账通过；Semaphore 竞争下的 no-start 未由测试直接覆盖，独立探针通过 |
| 7 | nearest-rank 百分位 | 通过 |
| 8 | 错误码分类 | 通过 |
| 9 | JSON/CSV 隐私 | 通过；未发现敏感字段 |
| 10 | 确定性 | 通过 |
| 11 | 17 项测试 | 通过 |
| 12 | Git/文件边界 | 通过 |

### 2.3 E-1 P2/P3

**P2**

1. **loopback 守卫可通过 Query 参数绕过**：`support/db.py:34-37` 只检查 `url.host`；SQLAlchemy asyncpg dialect 会应用 `url.query` 覆盖连接目标。例如 `?host=db.example.com` 或 `?hostaddr=10.0.0.5` 可通过守卫。实际影响有限，因为 URL 来自可信的 `pgserver` fixture，但“fail-closed”声明不完整。
2. **E-1 测试未直接覆盖两个安全契约**：`cleanup_capacity_users` / `capacity_run` 清理夹具未被 E-1 单测引用；`test_capacity_database_is_isolated_and_disposed` 未显式断言 Alembic 应用表与 Checkpoint catalog 存在。代码检查真实调用 CLI，属于覆盖缺口，不是行为缺陷。

**P3**

1. `dispose()` 或 admin 重连失败时，`DROP DATABASE ... WITH (FORCE)` 可能被跳过；临时集群最终由 session fixture 清理，影响有界。
2. `LIKE` 前缀未转义 `%`/`_`；当前 run ID 仅含字母数字和连字符。
3. duration 测试只使用一个用户，无法区分“只在 worker 循环顶部检查截止”的实现；独立探针已验证 Semaphore 竞争路径；0.01s 截止与 0.05s 请求只有约 5 倍余量，存在轻微时序敏感性。
4. 取消测试只检查 `capacity-worker-*` 名称的任务；独立探针检查全部任务，未发现遗留。
5. `percentile([], 0.0)` 返回 `None` 而不是抛错；空样本优先于参数校验，属于轻微 API 不一致。
6. 实施报告同时出现“16 passed”（E-1 初版复核）与“17 passed”（补充 duration 测试后）；实际为 17，建议后续文档明确区分两个时点。
7. `support/http.py` 的 `__all__` 中 `summarize_pool` 重复一次；无功能影响。

---

## 3. H-02 至 H-08 独立证据复核

独立 Reviewer 检查了测试代码、原始 `summary.json` / `db_counts.json` / `environment.json`，并重新执行完整套件；原始证据的 run ID 与实施报告一致。

| 场景 | CAPACITY_RUN_ID | HTTP 结果 | DB 计数 | 并发/池 | 结论 |
|---|---|---|---|---|---|
| H-02 | `cap-20261206T045424-bc03fb89b550` | 201=10，42903=10，42904=0，50301=0，其他 0 | Task=10，Run=10，USER Message=10，Pending=10 | max_active 20/20 | PASS |
| H-03 | `cap-20261206T045426-24b8141f170e` | 201=100，42904=10（全部 u0010），42903=0，50301=0 | 100/100/100，Pending=100 | max_active 10 | PASS |
| H-04 | `cap-20261206T045430-43ff40c5ab21` | 第 4 个 429/42902；provider_calls=3 | Task=3，completed=3，Run=3，Message=3，Pending=0 | Runtime 真实执行 | PASS |
| H-05 | `cap-20261206T045433-5d4bf12f0c1c` | 20×201，同一 Task ID；冲突 409/40904 | 1/1/1，Pending=1 不变 | — | PASS |
| H-06 | `cap-20261206T045435-02c659e15068` | 503/50301 于 2038.31ms；恢复 201 | 失败阶段 0/0/0；恢复后 1/1/1 | — | PASS |
| H-07 | `cap-20261206T045440-8d3c84761e6e` | 用户锁 503/50301 于 2039.54ms；Conversation 锁 503/50301 于 2011.66ms；均恢复 201 | 失败阶段 0/0/0；恢复后 2/2/2 | — | PASS |
| H-08 | `cap-20261206T045446-31901ef06d24` | 10/10 检查均为 `read committed` / `5s` / `2s`；唯一 pid 25552 复用 | — | — | PASS |

### 3.1 关键结论

- H-04 使用真实 FakeProvider Runtime、真实 Checkpoint、真实 Coordinator，没有通过 SQL 直接修改 Task 状态伪造 running；Gate 释放后 3 个任务 completed，第 4 个请求 42902。
- H-05 20 个并发重放全部返回 201 且只关联一个 Task ID；数据库只有一组 Task/Run/USER Message；不同 fingerprint 返回 40904，计数不变。
- H-06 的 50301 来自真实全局 Advisory Lock 等待，不是普通业务拒绝；失败阶段没有 Task/Run/Message，释放后恢复。
- H-07 的 Conversation 行锁场景证明：Task/Run 已在准入事务内写入后，Message 写入等待 Conversation 行锁超时，最终事务完整回滚，未留下部分写入。
- H-08 连续 10 次 checkout/release 保持事务配置不变，并观察到物理连接复用。

---

## 4. L1 / L2 / L3 原始数据复核

| 级别 | CAPACITY_RUN_ID | total | success | 42903 | 42904 | 50301 | skipped | timeout | exception | other_5xx | Pending | Task/Run/Message |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| L1 | `cap-20261206T045448-d037232cb1fd` | 200 | 100 | 100 | 0 | 0 | 0 | 0 | 0 | 0 | 100 | 100/100/100 |
| L2 | `cap-20261206T045452-34b2f3156785` | 500 | 100 | 0 | 400 | 0 | 0 | 0 | 0 | 0 | 100 | 100/100/100 |
| L3 | `cap-20261206T045458-160120862726` | 1000 | 100 | 0 | 900 | 0 | 0 | 0 | 0 | 0 | 100 | 100/100/100 |

### 4.1 实际并发与连接池

| 级别 | 实际最大活跃 | worker 上限 | 每用户最大 | 池最大 checked out | 说明 |
|---|---:|---:|---:|---:|---|
| L1 | 19 | 20 | 2 | 19 | 未使用 overflow |
| L2 | 38 | 50 | 1 | 30 | 20 + 10 overflow |
| L3 | 70 | 100 | 1 | 30 | 20 + 10 overflow |

- worker 数量只是上限；实际并发由 `ConcurrencyProbe` 记录。
- L2/L3 达到 20 pool + 10 overflow = 30，符合业务池配置；未出现 pool timeout。
- L1 `pool.overflow()` 原始值为 -1，是 SQLAlchemy 在 checked out 小于 pool_size 时的负值语义，不是错误。

### 4.2 复跑一致性

独立 Reviewer 重新执行完整套件，生成新的唯一 run 目录，复现相同分布；仅有正常延迟/吞吐波动，例如：

- L2 max_active 37 vs 38；
- L3 throughput 146.78 vs 151.31 req/s。

原有证据目录未被覆盖或删除。

---

## 5. 性能指标口径复核

### 5.1 吞吐量

代码事实：`throughput = stats.completed / elapsed_seconds`。

- `completed` 包含所有已完成 HTTP 请求，包括 201 成功与 429 设计性拒绝；
- 不是“成功创建数 / 时间”，也没有把 429 当作成功；
- 不是计划请求数 / 时间。

因此报告中的吞吐量是“已完成请求吞吐”，需要在阅读时与“成功创建吞吐”区分。报告已明确该口径。

### 5.2 百分位

`percentile()` 使用真正的 nearest-rank：

```text
rank = ceil(p * n / 100)
value = sorted(values)[rank - 1]
```

- 不做线性插值或平均；
- 空样本返回 `None`；
- 单元测试覆盖 P50/P95/P99 边界。

### 5.3 延迟口径

- 延迟在 `_execute_one` 中测量，位于每用户 Semaphore 获取之后；
- 覆盖认证、HTTP 中间件、准入、数据库等待与写入；
- 不包含 worker 排队等待；
- 没有内部准入事务 span，因此报告将延迟表述为端到端 HTTP 观测，不宣称内部准入耗时。

### 5.4 P95 随负载变化的解释

独立 Reviewer 的逐错误码数据：

- 成功请求 P50：171.8 → 398.1 → 765.6 ms（L1→L2→L3）；
- 成功请求 P95：284.3 → 704.5 → 1031.4 ms；
- 42904 P95：261 → 466 ms。

P95 上升与以下因素一致：

- 全局准入锁串行化；
- 100 并发请求竞争 30 个业务连接；
- L3 的 1000 请求持续排队；
- 池 checked out 达到 30 后，部分请求等待连接。

没有发现把 429 计入成功、用计划数计算吞吐或百分位插值等口径错误。

**本轮数据仍只是单机隔离环境观测，不是生产容量保证。**

---

## 6. Advisory Lock 与连接池分析

### 6.1 Advisory Lock

- H-06 在独立 `engine.begin()` 连接上持有真实事务级 `pg_advisory_xact_lock`；
- 请求在约 2038ms 后返回 503/50301，与 2 秒 `lock_timeout` 一致；
- 失败阶段 Task/Run/USER Message 均为 0；
- 释放锁后创建成功，计数 1/1/1；
- 50301 不计入 429 rejected，分类由 SQLSTATE 55P03 严格识别，不把 57014 当作锁超时。

### 6.2 行锁

- H-07 用户行锁约 2039.54ms、Conversation 行锁约 2011.66ms，均为 503/50301；
- Conversation 场景中 Task/Run 已写入后，Message 等待 Conversation 行锁超时，最终事务完整回滚；
- 释放后两个场景均恢复 201，最终计数 2/2/2。

### 6.3 事务预算

- ~2 秒 50301 与 `lock_timeout=2s` 一致；
- 8 秒整体准入预算是操作级预算，不是本轮 50301 的直接触发条件；
- L1/L2/L3 没有出现 50301，未发现事务预算被绕过。

### 6.4 连接池

- 业务池配置 20 + 10 overflow；
- L2/L3 最大 checked out 30，与配置一致；
- H-08 连续 10 次 checkout/release 观察到同一 backend pid 复用；
- 每次连接均保持 `read committed`、`statement_timeout=5s`、`lock_timeout=2s`。

---

## 7. 数据一致性与事务回滚

| 场景 | 结果 |
|---|---|
| H-02 | Task=Run=USER Message=10，Pending=10；无部分写入 |
| H-03 | 100/100/100，Pending=100；无超发/重复/丢失 |
| H-04 | 3 个 completed，第 4 个 42902 未创建 Task |
| H-05 | 20 并发只产生 1 个 Task ID；冲突 40904 不改变计数 |
| H-06 | 失败阶段 0/0/0；恢复后 1/1/1 |
| H-07 | 两类锁失败阶段 0/0/0；恢复后 2/2/2；Conversation 场景证明 Task/Run 回滚 |
| L1/L2/L3 | Task=Run=USER Message=成功数，Pending=100 |

补充核验：

- H-02、H-03、L1/L2/L3 的 `requests.csv` 行数分别等于 20、110、200、500、1000，与 `stats.completed` 一致；
- CSV index 唯一且连续；
- H-04 至 H-08 是自定义契约场景，按设计不生成请求级 CSV；
- 证据中未发现 Token、JWT、密码、API Key、Authorization、请求/响应正文；
- `db_counts.json` 与 `summary.json` 的 `database_counts` 一致。

---

## 8. P0 / P1 / P2 / P3 清单

### P0

- 无。

### P1

- 无。

### P2（非阻断，后续治理）

1. **E-1 loopback 守卫 Query 参数绕过**  
   `support/db.py:34-37` 只检查 `url.host`；`?host=` / `?hostaddr=` 可覆盖连接目标。当前 URL 来自可信 `pgserver` fixture，实际风险有限，但 fail-closed 声明需收口。

2. **E-1 覆盖缺口**  
   `cleanup_capacity_users` / `capacity_run` 清理夹具未被 E-1 单测直接引用；DB 隔离测试未显式断言 Alembic 应用表与 Checkpoint catalog 存在。E-2 已间接使用清理夹具，行为未发现问题。

3. **测试环境的容量口径**  
   E-2 使用进程内 `httpx.ASGITransport` 与单机 pgserver；结果不包含网络/TCP、反向代理、生产硬件或生产 PostgreSQL 参数，不能视为生产容量保证。

4. **无内部准入事务计时**  
   延迟为端到端 HTTP 观测，无法分离认证、连接池、锁等待与写入的精确耗时；当前没有获批的生产性能阈值。

5. **实际并发低于 worker 上限**  
   L1 19/20、L2 38/50、L3 70/100；worker 在等待每用户 Semaphore 时仍占用全局槽位。报告已记录实际并发，不把 worker 数当实际并发。

### P3（非阻断优化）

1. `dispose()` 或 admin 重连失败时，`DROP DATABASE ... WITH (FORCE)` 可能被跳过；临时集群最终由 session fixture 清理。
2. `LIKE` 前缀未转义 `%`/`_`；当前 run ID 仅含安全字符。
3. duration 测试未直接覆盖 Semaphore 竞争下的 no-start 分支，且 0.01s/0.05s 时序余量较小；独立探针已验证实现。
4. 取消测试只按 `capacity-worker-*` 名称过滤；独立探针检查全部任务，未发现遗留。
5. `percentile([], invalid_p)` 返回 `None` 而非抛错；不在运行路径。
6. 实施报告同时出现 E-1 初版 16 passed 与补充 duration 后 17 passed；实际 17，建议后续文档明确时点。
7. `support/http.py` 的 `__all__` 重复 `summarize_pool`。
8. H-08 使用容量夹具的 `Database` engine 而非 app engine；两者配置相同，但证据未标识 app engine 实例。
9. H-02/H-03 `summary.json` 缺少 `test` 字段；场景依赖 run-id 表映射。
10. 其他场景的“无重复 Task”主要依赖 UUID 主键与计数一致性，直接 Task ID 唯一性断言仅 H-05。
11. `write_results_csv` 不输出 skipped 行；本轮 skipped 均为 0。
12. pgserver 清理阶段出现 `I/O operation on closed file` 日志；pytest exit 0，测试通过，属于夹具清理日志。

---

## 9. 实际执行的测试与质量门禁

### 9.1 E-1 独立 Reviewer

```text
uv run --locked pytest tests/unit/test_capacity_metrics.py -q
# 17 passed in 10.53s

uv run --locked ruff check tests/capacity tests/unit/test_capacity_metrics.py
# All checks passed!

uv run --locked ruff format --check tests/capacity tests/unit/test_capacity_metrics.py
# 9 files already formatted

uv lock --check --offline
# Resolved 102 packages
```

### 9.2 E-2 独立 Reviewer

```text
uv run --locked pytest tests/unit/test_capacity_metrics.py tests/capacity -q
# 25 passed in 58.15s
# 17 unit + 8 capacity（H-02..H-08 = 7，L1/L2/L3 顺序 = 1）

uv run --locked ruff check .
# All checks passed!

uv run --locked ruff format --check .
# 277 files already formatted

uv lock --check --offline
# Resolved 102 packages
```

### 9.3 其他门禁

- `git diff --check`：exit 0（仅现有 LF/CRLF 警告）；
- `git status --short --untracked-files=all`：`.gitignore` 修改 + 9 个测试文件 + 2 个文档；
- `git ls-files backend/test-results/*`：空；
- 证据扫描：未发现 Token、JWT、密码、API Key、Authorization 或请求/响应正文。

pgserver 清理日志 `ValueError: I/O operation on closed file` 在测试通过后出现，pytest exit 0；与实施报告记录的 P3 一致，不影响结果。

---

## 10. 最终工程验收结论

**E-1 = PASS**  
**E-2 = PASS**  
**Batch E = ARCHIVE_READY**

依据：

- E-1 独立复核 17 项测试通过，P0/P1 = 0；
- H-02 至 H-08 全部通过，无超发、重复、部分写入或错误分类；
- L1/L2/L3 严格顺序执行，成功数与 Pending 数一致，Task/Run/USER Message 一致；
- skipped、timeout、exception、other_5xx 均为 0；
- 2 秒锁等待与 50301 一致，失败事务完整回滚并可恢复；
- 连接池最大 30 与 20 + 10 配置一致；
- 性能指标口径正确：吞吐基于全部 completed 请求，429 未计为成功，百分位为 nearest-rank；P95 上升可由负载/池/串行准入解释；
- Git 与文件边界符合授权，证据未进入 Git，无生产代码或敏感数据泄露。

残余 P2/P3 见第 8 节，均不构成阶段验收阻断；后续治理应优先处理 loopback Query 参数守卫和 E-1 覆盖缺口。

本轮未执行 Git Commit / Push，未修改原始 Batch E 实施报告或历史证据。等待负责人批准归档。