# Phase 03-B Batch D-R2-FIX 修复报告

状态：**CLOSED**（随 Batch D 最终归档，2026-12-06；D-R3 = PASS / ARCHIVE_READY）

## A. Git 基线与实际变更路径

- Branch：`main`
- HEAD：`69635a2a6e5c3a2e0f54e1a3addcde552563bae0`
- 基线工作区：32 个 D-R-FIX 既有变更路径，暂存区为空；`git diff --check` exit 0。
- 本轮不执行 Git add / commit / push / reset / checkout / restore / clean。
- 本轮未读取真实 `.env`，未连接真实业务 PostgreSQL / Redis，未调用真实 Qwen。
- 本轮变更限定于数据库异常分类、相应测试、必要文档与本报告；未修改 Schema、
  Migration、依赖、前端、Checkpoint 写入协议、Runtime 状态机或 Batch A/A2/B/C 生产行为。

本轮实际变更路径：

- `backend/app/core/db_errors.py`
- `backend/tests/unit/test_db_error_classification.py`
- `backend/tests/integration/test_db_resource_protection.py`
- `backend/tests/integration/test_runtime_resource_isolation.py`
- `AGENTS.md`
- `docs/SECURITY.md`
- `docs/ARCHITECTURE.md`
- `docs/PHASE_03_B_BATCH_D_REPORT.md`（追加 Z 节，保留 Y 节历史）
- `docs/PHASE_03_B_BATCH_D_R2_FIX_REPORT.md`（本报告）

## B. R2-P2-1 根因与修复

原实现 `extract_sqlstate()` 对异常链中任意对象的 `sqlstate` / `pgcode` 取值，只要
值为非空字符串就信任。因此以下伪造对象会被分类为瞬时数据库故障：

```python
class FakeAppError(RuntimeError):
    def __init__(self):
        self.sqlstate = "55P03"
```

修复原则：

1. 仅信任真实数据库驱动异常：`psycopg.Error` 及其子类、`asyncpg.PostgresError`
   及其子类。
2. SQLAlchemy `DBAPIError.orig` 仅在 `orig` 本身是上述真实驱动异常时继续提供
   SQLSTATE；不信任任意对象的 `orig` 属性。
3. SQLSTATE 必须为合法五位大写字母数字：`^[0-9A-Z]{5}$`。
4. `sqlstate` / `pgcode` 的类型必须为字符串；非法长度、非字符串、空的 SQLSTATE
   均不分类。
5. 驱动通过 `importlib` 防御性加载；缺少可选驱动时模块仍可导入，且不会建立数据库
   连接或网络连接。
6. `OperationalError` / `InterfaceError` 类型本身仍不是瞬时证据；隐式 `__context__`
   仍不传播；显式 `__cause__` 仍可追踪。

## C. 异常链处理机制

`exception_chain()` 保持以下规则：

- 默认只遍历当前异常与显式 `__cause__`；
- 仅对 SQLAlchemy `DBAPIError` 继续遍历 `orig`；
- 任意普通异常对象上的 `orig` 属性不被递归信任；
- 不沿隐式 `__context__` 升级；
- 使用 `seen` 防止异常链循环；
- `include_context=True` 仅作为显式诊断选项保留，分类函数默认不使用。

因此：

```python
raise RuntimeError("application failure") from FakeAppError()
```

不会被识别为数据库瞬时故障；而：

```python
raise RuntimeError("wrapped database failure") from real_psycopg_error
```

继续保留真实数据库异常证据。

## D. 正向与负向测试证据

`backend/tests/unit/test_db_error_classification.py` 当前 **57 passed**，覆盖：

### 正向

- 真实 `psycopg.Error` 子类：`55P03`、`57014`、`40P01`、`53300`、`57P01`、
  `57P02`、`57P03`、`08006`、`08003`；
- 真实 `asyncpg.PostgresError` 子类：`55P03`、`57014`、`40P01`、`08003`；
- SQLAlchemy `OperationalError` / `InterfaceError` 包装真实 psycopg / asyncpg
  异常；
- SQLAlchemy pool timeout；
- `connection_invalidated=True` 且无可信 SQLSTATE；
- 内建 socket/操作 `TimeoutError`；
- 直接 socket `ConnectionError`（拒绝、重置、管道断开）；
- 显式 cause 包含真实 psycopg / asyncpg 异常；
- 可信驱动的 `pgcode` 别名。

### 负向

- `RuntimeError(sqlstate="55P03")` 与 `RuntimeError(pgcode="55P03")`；
- `FakeAppError(sqlstate / pgcode)`；
- SQLAlchemy `DBAPIError` 包装伪造 `sqlstate` / `pgcode` 的应用异常；
- 任意异常对象的 `orig` 指向真实驱动异常（不跟踪任意 `orig`）；
- `RuntimeError from FakeAppError`；
- 无可信 SQLSTATE 的 `OperationalError` / `InterfaceError`；
- 非资源型可信 SQLSTATE（`26000`、`23505`、`42601`）；
- 非法格式、非字符串、空 SQLSTATE；
- `ValueError(context=OperationalError)`；
- `TypeError`、`AttributeError`、`AssertionError`；
- `CancelledError` 不分类并正常传播；
- 普通 `OSError`。

测试使用真实 psycopg / asyncpg 异常类型，不以普通 mock 代替正向数据库异常。

## E. SQLAlchemy / psycopg / asyncpg 兼容性

实测依赖：

- SQLAlchemy `2.0.58`
- psycopg `3.3.9`
- asyncpg `0.30.0`

兼容性结论：

- `psycopg.Error` 及其 `errors.*` 子类的 `sqlstate` 正常识别；
- `asyncpg.PostgresError` 及其子类的 `sqlstate` 正常识别；
- SQLAlchemy `DBAPIError.orig` 包装上述两类驱动异常时正常识别；
- `DBAPIError.connection_invalidated` 仍是独立证据，不要求同时存在特定 SQLSTATE；
- 缺少可选驱动时 `importlib` 加载失败被忽略，应用导入不失败；
- 不建立数据库连接或网络连接。

## F. API / Runtime / Checkpoint 回归

### API

`test_db_resource_protection.py` 当前 **17 passed**，新增
`fake_sqlstate_operational` 用例：SQLAlchemy `OperationalError` 包装伪造
`sqlstate="55P03"` 的应用异常，真实 FastAPI 路由仍返回 `500/50001`，不是
`503/50301`。

### Runtime

`test_runtime_resource_isolation.py` 当前 **14 passed**，新增
`fake_sqlstate_operational` Handler：伪造 SQLSTATE 进入 failed 终态，不产生
`RuntimeResourceBusyError`，不写虚假 Busy，不伪造终态成功。

### Checkpoint

`test_checkpoint_resource_timeouts.py` 当前 **9 passed**：

- 所有 Checkpoint 读写路径仍按真实 PostgreSQL 服务端超时返回
  `CheckpointBusyError`；
- `CheckpointBusyError` 与 `CheckpointFenceError` 仍相互独立；
- fenced 写入仍保持同一连接、同一事务、Run 行锁与 owner/generation/lease 校验；
- Runtime 对 Busy 仍停止尝试且不写终态。

### Recovery / Heartbeat / 调度

定向回归覆盖 Checkpoint、Approval、Recovery、Finalization、Graph Handler Runtime、
Task Admission、Fair Scheduling、Coordinator、Lease 与 SSE，未发现状态机或租约
语义变化。

## G. P2-2 配置口径纠正

R2-P2-2 撤销。此前复核指令把上限写反；正确且已授权的规范为：

| 配置 | 正确范围 |
|---|---:|
| `checkpoint_lock_timeout_seconds` | 1–60 秒 |
| `checkpoint_statement_timeout_seconds` | 1–300 秒 |
| `checkpoint_pool_timeout_seconds` | 大于 0，最大 60 秒 |

本轮未修改配置上限、未修改真实配置、未缩短 `statement_timeout`、未扩大
`lock_timeout`。原始独立复核报告保留，不改写历史记录。

## H. 质量门禁

本轮实际执行：

```text
uv run --locked pytest tests/unit/test_db_error_classification.py \
  tests/integration/test_checkpoint_resource_timeouts.py \
  tests/integration/test_db_resource_protection.py \
  tests/integration/test_runtime_resource_isolation.py
# 97 passed

uv run --locked pytest tests/integration/test_checkpoint.py \
  tests/integration/test_approval_recovery_finalization_db.py \
  tests/integration/test_graph_handler_runtime.py \
  tests/integration/test_task_admission_db.py \
  tests/integration/test_fair_scheduling_db.py \
  tests/integration/test_fair_scheduler_runtime.py \
  tests/integration/test_coordinator_db.py \
  tests/integration/test_lease.py \
  tests/api/test_sse_api.py \
  tests/integration/test_sse_global_capacity_http.py
# 135 passed

uv run --locked pytest tests/integration/test_body_limit_asgi.py \
  tests/integration/test_body_limit_uvicorn.py \
  tests/api/test_body_limit_api.py \
  tests/integration/test_exception_handlers.py \
  tests/unit/test_rate_limit_circuit.py \
  tests/unit/test_rate_limit_policies.py \
  tests/unit/test_rate_limit_service.py \
  tests/unit/test_rate_limit_identity.py \
  tests/unit/test_sse_connection_manager.py \
  tests/unit/test_sse_response_lifecycle.py \
  tests/unit/test_sse_shutdown_hook.py \
  tests/api/test_sse_api.py \
  tests/integration/test_sse_streaming_db.py \
  tests/integration/test_sse_shutdown_http.py
# 167 passed

uv run --locked ruff check .
# All checks passed!

uv run --locked ruff format --check .
# 268 files already formatted

uv run --locked mypy app
# Success: no issues found in 135 source files

uv lock --check --offline
# Resolved 102 packages

git diff --check
# exit 0；仅有既有 LF/CRLF 提示
```

说明：

- 三组 pytest 命令存在少量重复文件，计数为执行项次，不宣称互不相交。
- 本轮未重跑历史 1243 项全量；D-R-FIX 的 **1243 passed / 20 skipped / 3 warnings**
  继续作为历史实施证据，不冒充本轮结果。
- 20 项 A2 真实 Redis opt-in 未运行，未连接真实 Redis，不计为本轮 passed。
- 测试后的 `pgserver` 清理日志出现一次 `I/O operation on closed file`，为夹具
  清理阶段日志，pytest exit 0，不是测试失败。
- 仅出现既有 `websockets.legacy` / `uvicorn` 弃用告警。

## I. 剩余 P0/P1/P2/P3

- P0：无。
- P1：无。
- 历史 P2 结论（D-R2-FIX 实施时）：R2-P2-1 已修复；R2-P2-2 已撤销；当时未发现
  新的 P2。
- D-R3 独立复核补充：发现 **D-R3-P2-01**，内建 `TimeoutError` 被加入瞬时数据库
  故障分类，分类范围过宽。该问题非阻断，本次归档不擅自修复，保留给后续批次
  （D-R4 或清理批次）确认保留或撤销。
- P3（保留）：
  - 网络黑洞可能导致客户端等待边界不同于服务端 `statement_timeout`；
  - 内建 `TimeoutError` 在分类函数中识别为瞬时，但未新增裸异常的独立 API handler；
    若裸异常绕过 SQLAlchemy 数据库异常包装，仍按既有通用异常边界处理；
  - Checkpoint 读写路径对 `psycopg.OperationalError` 的既有捕获边界；
  - `start()` 启动失败时池对象清理仍可进一步明确；
  - `setup()` 的 `finally` 解锁失败仍可能覆盖原始异常。
- 本轮未扩大修复范围；上述 P3 若升级为 P0/P1，应停止并单独报告。

## J. 最终状态

历史实施状态：REPAIR_COMPLETE — READY_FOR_INDEPENDENT_REVIEW

最终归档状态：**CLOSED**（随 Batch D 最终归档，2026-12-06；D-R3 = PASS /
ARCHIVE_READY；D-R3-P2-01 非阻断并保留后续批次）