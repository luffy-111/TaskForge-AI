# Phase 02 · Batch 01 实施报告

| 项目 | 内容 |
|---|---|
| 批次 | Phase 02 · Batch 01 — Runtime Domain & PostgreSQL Checkpointer Foundation |
| 执行日期 | 2026-11-25 |
| 分支 / 基线 | `main` / `5e55f01` |
| 最终状态 | **CLOSED**（原子 Fence 已由真实 PostgreSQL 测试证明；无失败测试） |
| 修订记录 | 2026-11-25：最终依赖修正——显式声明 `langchain-core>=1.4.7,<2`，`uv.lock` 仅增加根依赖元数据，无包版本变化；144 tests 复验通过 |
| 范围边界 | 未进入 Batch 02；未接入千问、Tool Registry、完整 Agent Graph、Coordinator、SSE、审批 API、Milvus、独立 Worker 或消息队列 |

---

## A. 基线核对

开工前实际执行：

```text
git branch --show-current  -> main
git log --oneline -5       -> 5e55f01 文档（运行时）：确立“第 2 阶段第 1 批次”的设计基准
                              89ac023 feat(api): 新增对话、消息及任务管理功能
                              ee5f0de feat(infra): integrate Linux VM PostgreSQL/Redis for TaskForge
git status                 -> 仅本批次设计与实施变更，无外部无关改动
```

设计基线：

- 已阅读 `docs/` 八份设计文档及 `docs/PHASE_02_DESIGN.md`。
- `docs/DECISIONS.md` 的 ADR 未修改。
- 未执行 `git reset --hard`、`git clean`、强制推送或 `git checkout` 覆盖成果。
- 未修改历史 Migration `9bdda43b6634` / `0002_messages`。

VM 开发库迁移前真实数据检查：

```text
SELECT count(*) FROM tasks                    -> 0
SELECT count(*) FROM execution_runs           -> 0
SELECT count(*) FROM messages                 -> 0
active runs (pending/running/waiting_approval) -> 0
```

结论：实际开发库为空，不存在需要批量补 Run 的历史数据；迁移中的历史数据策略仍通过独立 0002 数据库测试验证。

---

## B. 设计复核：Checkpoint 原子 Fence

### B.1 被否决方案

v1.0.0 的“业务 Session 先 SELECT 租约，再通过独立 psycopg 连接写 checkpoint”存在不可消除的 TOCTOU 窗口，本批次**未采用**。

### B.2 实际采用的方案

`FencedAsyncPostgresSaver` 对 `aput` / `aput_writes` 执行以下同一连接、同一事务流程：

1. 从独立 psycopg Pool 获取连接。
2. `conn.transaction()` 开启显式事务。
3. `SET LOCAL lock_timeout / statement_timeout`。
4. `SELECT ... FROM execution_runs WHERE id = %s FOR UPDATE`。
5. 校验 `execution_owner`、`lease_generation`、`status IN ('running','waiting_approval')`、`lease_expires_at > now()`、`thread_id`。
6. 官方 `AsyncPostgresSaver(conn=conn, serde=...)` 在同一连接写入。
7. 正常提交；异常整体回滚。

未修改第三方源码、Checkpoint 存储格式或官方 `setup()` DDL。

### B.3 线性化语义与证明

| 场景 | 结果 |
|---|---|
| 旧写入持有行锁，接管 UPDATE 同时到达 | 接管等待行锁；旧写入先提交，接管后 generation +1 |
| 接管先完成，旧执行者后写 | 旧执行者读到新 generation/owner，拒绝，无写入 |
| 租约过期未接管 | `lease_expires_at > now()` 失败，拒绝 |
| Run 已终态 | 状态校验失败，拒绝 |
| 写入过程中异常 | fence 校验与官方 checkpoint SQL 一起回滚 |
| 锁等待/语句超时 | 映射为 `CheckpointBusyError`，不提交 |

测试证据：

- `test_inflight_write_blocks_takeover_then_stale_writer_rejected`：通过 `pg_stat_activity.wait_event_type = 'Lock'` 确认接管在 `execution_runs` 行锁上等待；旧写入提交后接管完成，旧 Saver 的再次写入被拒绝。
- `test_write_failure_rolls_back_official_saver_rows`：在 `checkpoints` 表安装强制异常触发器，官方 Saver 写入失败后 `checkpoints` / `checkpoint_blobs` 均为 0 行。
- `test_expired_lease_and_terminal_run_reject_writes`、`test_owner_and_generation_mismatch_reject_writes`、`test_aput_writes_uses_same_fence`、`test_busy_fence_maps_to_retryable_error`。

**证明边界**：证明的是“fence 校验与 checkpoint 写入相对于租约接管是原子的”，不证明外部工具副作用 exactly-once。系统仍按 at-least-once + 幂等去重 + uncertain 语义设计。

### B.4 接口分类

| 接口 | 执行侧行为 |
|---|---|
| `aput` | 原子 fence 事务 |
| `aput_writes` | 原子 fence 事务 |
| `aget_tuple` / `aget` / `alist` / `aget_delta_channel_history` | 只读，强制绑定构造时的 `thread_id` |
| `alist(None)` / 跨 thread 读取 | `CheckpointThreadMismatchError` |
| `adelete_thread` / `aprune` / `adelete_for_runs` / `acopy_thread` / `setup` | `PermissionError` |
| 同步 `put` / `put_writes` / `delete_thread` / `copy_thread` / `prune` | `PermissionError` |

原始 Saver 仅存在于 `CheckpointManager._raw_saver()`，不通过 `app.state` 暴露；执行代码只能获得 `fenced(...)`。

---

## C. 依赖锁定

实际版本（`uv lock --check` 通过）：

| 组件 | 版本 |
|---|---|
| Python | 3.11.9 |
| FastAPI | 0.115.14 |
| Pydantic | 2.14.4 |
| SQLAlchemy | 2.0.58 |
| Alembic | 1.20.1 |
| LangGraph | 1.2.x |
| langgraph-checkpoint-postgres | 3.2.1 |
| langgraph-checkpoint | 4.3.2 |
| langchain-core | 1.8.4 |
| psycopg | 3.3.9 |
| psycopg-pool | 3.3.3 |

真实 import 冒烟：

```text
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver  -> ok
```

约束为：

```toml
"langchain-core>=1.4.7,<2"
"langgraph>=1.2,<1.3"
"langgraph-checkpoint-postgres>=3.2,<3.3"
"psycopg[binary,pool]>=3.2,<3.4"
```

未引入模型 SDK、浏览器自动化、向量库或多 Agent 依赖。

### C.1 直接依赖修正（最终交付审查）

`backend/app/agent/checkpoint.py` 直接使用 `langchain_core.runnables.RunnableConfig`。虽然 `langgraph` 会传递安装 `langchain-core`，但项目必须显式声明自己直接导入的包。

依赖事实核对：

| 项目 | 实际值 |
|---|---|
| 锁定版本 | `langchain-core==1.8.4` |
| `langgraph==1.2.24` 约束 | `langchain-core>=1.4.7,<2` |
| `langgraph-checkpoint==4.3.2` 约束 | `langchain-core>=0.2.38` |
| 最终采用的直接约束 | `langchain-core>=1.4.7,<2` |

`uv lock` 结果：

- 解析包数量仍为 102。
- `uv.lock` 仅增加 2 行：根项目 `dependencies` 与 `requires-dist` 中的 `langchain-core` 条目。
- 所有已锁定包版本、哈希、来源均未变化。
- 未发生无关依赖升级或降级。

---

## D. 数据库模型与迁移

### D.1 新增/调整模型

| 表 | 关键内容 |
|---|---|
| `execution_steps` | 逻辑步骤、`plan_version`、`step_index`、`attempt_count`、Run+计划唯一键 |
| `tool_calls` | `logical_call_id`、非全局 `model_tool_call_id`、`request_hash`、Run 内/跨 Run 幂等键、能力快照、`uncertain` 状态 |
| `tool_results` | 每次物理 attempt 一行；`succeeded/failed/uncertain`；`(tool_call_id, attempt_number)` 唯一 |
| `approvals` | Task/Run/User 组合外键；`request_hash` 与 ToolCall 精确绑定；pending/decided 一致性 CHECK |
| `execution_runs` | 活动 Run 部分唯一索引、恢复索引、复合键 `(id, task_id)` |
| `messages` | `task_id`、会话/任务归属组合外键、每个 Task 仅一条 USER 消息的部分唯一索引 |
| `tasks` | 可空 `total_cost` + `cost_status`、幂等指纹、归属组合外键 |
| `task_events` | `(run_id, task_id) -> execution_runs(id, task_id)` 组合外键 |

### D.2 约束与语义

- 一个 Task 同时最多一个 `pending/running/waiting_approval` Run。
- 跨表归属由组合外键保证：Task/Conversation/User、Message/Task、Step/ToolCall、Approval/ToolCall 参数、Event/Run。
- 成本：`unknown/unpriced -> total_cost IS NULL`；`estimated/actual -> total_cost IS NOT NULL`；实际 0 为 `0.000000 + actual`，绝不伪造 NULL 或 0 混淆。
- 工具参数变化会生成不同 `request_hash` 与幂等键；旧审批无法通过组合外键绑定新参数。

### D.3 Migration

新增 `0003_runtime_domain`，未修改历史 Migration。

验证：

- 独立 scratch 数据库：`0002_messages` → 插入历史用户/会话/pending Task/Message → `head`。
- 断言历史 Task 的 `total_cost` 变为 NULL、`cost_status=unknown`、幂等指纹回填、Run 数量仍为 0。
- 断言新表、组合外键、活动 Run 部分唯一索引存在。
- 断言 `task_events` 跨 Task/Run 被拒绝、非法 cost_status 被拒绝。
- `0002` → `head` → `0002` → `head` 全部成功。
- `alembic check` 在迁移后通过；`migrations/env.py` 显式排除 LangGraph 自有的 `checkpoint_*` 表，避免误报删除。

VM 开发库实际执行（仅正向）：

```text
alembic upgrade head -> 0003_runtime_domain
alembic check        -> No new upgrade operations detected
```

迁移后实际 schema：

```text
alembic_version: 0003_runtime_domain
tables: approvals, checkpoint_blobs, checkpoint_migrations, checkpoint_writes,
        checkpoints, execution_steps, tool_calls, tool_results
constraints: ck_tasks_cost_consistency, fk_approvals_tool_call_params,
             fk_messages_task_owner, fk_task_events_run_task,
             fk_tasks_conversation_owner
active_index: UNIQUE (task_id) WHERE status IN ('pending','running','waiting_approval')
```

---

## E. Task + Run + Message 原子创建

- `TaskService.create()` 在同一事务内创建 Task、首个 `run_number=1` 的 pending Run、关联会话时的 USER Message。
- Run 的 `id` 与 `thread_id` 服务端生成，`thread_id = tf-{task_id}-{run_id}`；测试验证两者一致。
- Task 与 Run 均保持 pending；不触发任何异步执行。
- 幂等指纹覆盖 objective（trim）、conversation_id、规范化 config（键顺序无关）。
- 同 key 同请求返回同一 Task/Run/Message；同 key 不同请求返回 `40904`。
- 数据库部分唯一索引保证一个 Task 仅一条 USER 消息。
- 故障注入验证：Run 创建失败、Message 创建失败均回滚 Task/Run/Message 全部写入。
- 历史 Task（无 Run）不会被幂等重放或取消路径隐式补 Run；取消只更新 Task，不写 Run 事件。
- 取消新 Task 时，Task、Run、`run_cancelled` 事件同事务提交，Run 级序号为 1；取消后租约获取失败、执行侧事件写入被拒绝。
- 设计 18.1 明确不创建 Task 级事件，因此没有 `task_created` 事件表写入。

---

## F. Checkpointer 基础设施

- `CheckpointManager` 使用独立 psycopg `AsyncConnectionPool`，不复用 SQLAlchemy/asyncpg Engine。
- DSN 通过 `make_url` + `psycopg.conninfo.make_conninfo` 组件化构造；不对 URL 做字符串替换；特殊字符密码（`@ : / ? # % + 空格 引号 反斜杠`）测试通过。
- asyncpg 专有查询参数（如 `statement_cache_size`）显式拒绝。
- Pool 配置：`autocommit=True`、`prepare_threshold=0`、`dict_row`；min/max/timeout 来自 `TASKFORGE_CHECKPOINT_*`。
- 模块 import 不建立连接；生命周期由 lifespan/CLI 管理；关闭顺序先 checkpoint 再 Redis/DB。
- 启动默认只做只读表校验；缺表直接启动失败并提示 CLI。
- `python -m app.agent.checkpoint_cli setup` 使用 session advisory lock 串行化并发初始化；重复执行幂等。
- `checkpoint_*` 表未写入 Alembic；`setup()` 由官方 Saver 管理。
- Windows 下 psycopg 不支持 ProactorEventLoop；新增 `python -m app.run` 在创建事件循环前切换 Selector policy。Linux 继续使用标准 uvicorn。

---

## G. Agent State 基础类型

- 新增 `ExecutionIdentity`、`ExecutionBudget`、`ToolCallSpec`、`ToolResult`、`VerificationResult`、`AgentState`、`build_initial_state()`。
- State 不包含 `execution_owner`、`lease_generation`、租约时间、Session、连接池、HTTP Client 或密钥。
- `token_usage` 以普通 dict 存储，避免 LangGraph strict msgpack 需要注册项目类。
- 预算由程序构造和校验，模型输出不得设置/放宽。
- 通过 `json.dumps` 与 LangGraph `JsonPlusSerializer` 双向往返测试。
- 仅提供类型与最小 Counter 测试图；未实现完整 Agent Graph。

---

## H. 测试与验证

### H.1 命令

```bash
cd backend
uv lock --check
uv run ruff check app tests migrations
uv run ruff format --check app tests migrations
uv run mypy app
uv run pytest -q
```

```bash
cd frontend
npm run type-check
npm run build
```

### H.2 结果

| 检查 | 结果 |
|---|---|
| Ruff | All checks passed |
| Ruff format | 88 files already formatted |
| mypy strict | Success: no issues found in 60 source files |
| pytest | **144 passed**，73.06s |
| 前端 type-check | 通过 |
| 前端 build | 通过（仅 Vite chunk >500kB 提示，非错误） |
| 基线测试 | Phase 01 的 79 个测试全部保留；无删除、无跳过、无放宽 |
| 新增测试 | 65 个：checkpoint 15、runtime domain 29、migration 2、state 7、checkpoint config 7、idempotency 5 |

**依赖修正后复验（2026-11-25，当前工作区）**：

| 检查 | 结果 |
|---|---|
| `uv lock --check` | 通过，102 packages |
| `uv sync --locked --extra dev` | 通过；仅重建本项目的根包 |
| pytest | **144 passed**，73.28s |
| Ruff / format / mypy | 全部通过；60 source files |
| 前端 type-check / build | 通过 |
| Alembic | `0003_runtime_domain (head)`，`No new upgrade operations detected` |
| Checkpoint CLI | `checkpoint check: ok` |

原始验收结果保留不变；上述复验对应当前加入显式依赖声明后的工作区。

### H.3 仅有的两处既有断言更新

| 测试 | 变更 | 原因 |
|---|---|---|
| `tests/api/test_tasks_api.py` | Run 数量从 0 改为“恰好 1 个 pending Run”，并校验 `run_number=1`、thread_id 前缀、成本未知 | 本批次正式行为：Task 创建同事务创建首个 Run |
| `tests/integration/test_tasks_db.py` | 同上，并校验 `thread_id == tf-{task_id}-{run_id}` | 同上；同时修复 thread_id 使用临时 UUID 而非实际 Run ID 的问题 |

未删除任何测试覆盖。

### H.4 关键测试覆盖

- 迁移：历史 0002 数据、升级/降级/再升级、约束、`alembic check` 排除 checkpoint 表。
- 原子创建：成功路径、Run 失败回滚、Message 失败回滚、并发幂等、同 key 异请求 40904。
- 数据库：活动 Run 唯一、thread/run_number 唯一、跨用户 Message、跨 Run Step/ToolCall、工具 attempt 历史、审批参数哈希、非法状态、成本一致性。
- Checkpoint：真实图往返、关闭后重开恢复、新线程拒绝、管理接口拒绝、租约过期/终态/owner/generation 拒绝、接管行锁等待、回滚、锁超时、并发 setup。
- 启动：缺表失败且不执行 DDL；显式 `setup_on_startup` 幂等建表。
- 配置：特殊字符密码、非法查询参数、`TASKFORGE_` 环境变量、边界校验。

### H.5 运行态健康检查

使用 VM 开发库启动应用（Windows Selector loop）：

```text
GET /health/ready -> HTTP 200
{"code":0,"message":"success","data":{"status":"ready",
 "checks":{"postgres":"ok","redis":"ok","checkpoint":"ok"}}}
```

`python -m app.agent.checkpoint_cli check` 在 VM 库返回 `checkpoint check: ok`。

> 测试会话结束时 pgserver 自身 `_cleanup` 有一条日志 handler 已关闭的 stderr 噪音；pytest 退出码为 0，不是测试失败。

---

## I. 配置、前端与文档

- `.env.example` 新增 `TASKFORGE_CHECKPOINT_*` 配置，不含真实密钥。
- `Settings` 新增 checkpoint 配置、边界校验、别名；未改变 VM PostgreSQL/Redis 地址。
- 前端 `TaskDetail`：`total_cost: string | null`（Decimal 保精度序列化）、新增 `cost_status`。
- README 更新为 Phase 02 Batch 01，补充 checkpoint CLI、Windows 启动与健康检查说明。
- `docs/API.md` 补充金额字符串与 NULL/0 语义。
- `docs/DATABASE.md`、`docs/PHASE_02_DESIGN.md` 补充成本一致性 CHECK 与金额序列化。
- `docs/DEVELOPMENT.md` 补充 Windows 入口与 checkpoint 初始化。
- 未创建前端页面、消息 POST、重命名/删除/附件接口或审批 API。

---

## J. 安全边界与已知限制

### J.1 安全边界核对

- 未提交真实 `.env`、密钥或 Token；`.env` 仍被忽略。
- 未读取/复制其他项目 API Key；未接入真实千问。
- 未启动 Milvus，未修改 VM 容器或部署，未触及其他项目数据库。
- 用户归属不信任客户端 user_id：Message/Approval/Task 组合外键与服务层均强制归属。
- Checkpoint 原始管理接口不对执行代码暴露；删除/清理接口未提供。
- 未宣称外部工具 exactly-once；仅声明调度 at-least-once + 幂等去重 + uncertain 结果。
- 未声称进程内 Semaphore 具备跨进程全局并发语义。

### J.2 已知限制 / 后续批次

| 项 | 状态 |
|---|---|
| Coordinator、Heartbeat、恢复扫描、执行循环 | 未实现（后续 Batch） |
| 真实千问 Provider、Tool Registry、工具执行 | 未实现（后续 Batch） |
| 完整 Agent Graph、SSE、审批 API/API 恢复 | 未实现（后续 Batch） |
| 工具幂等键已提供纯函数与表约束，但尚未接入工具执行 | 后续 Batch |
| Checkpoint 保留清理任务（30 天策略） | 仅配置，未实现运维任务 |
| Windows uvicorn 默认 Proactor | 必须使用 `python -m app.run`；Linux 不受影响 |
| 0003 降级将 NULL 成本转 0 | 0002 schema 无 unknown 语义；仅在独立测试库验证降级 |
| 活动 Run 部分唯一索引 | 若非空历史库存在同一 Task 多个 active Run，升级会在建索引时安全失败并需人工核对；VM 实际数据已核验为 0，不适用 |

---

## K. 完成状态

**Phase 02 · Batch 01 = CLOSED**

- 原子 Fence 已通过真实 PostgreSQL 16 的确定性行锁观察、回滚与陈旧写入测试证明。
- 全量测试 144 passed，Ruff / mypy / 前端 type-check / build 全部通过。
- 最终依赖修正后再次复验：144 passed（73.28s），迁移与 checkpoint 状态未变化。
- VM 开发库已正向迁移到 `0003_runtime_domain` 并完成 checkpoint schema 初始化；健康检查包含 checkpoint。
- 未进入 Batch 02，未开始 Coordinator、Provider、Tool、Graph、SSE 或审批实现。