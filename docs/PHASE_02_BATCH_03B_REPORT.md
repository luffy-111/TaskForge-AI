# 第 2 阶段第 3 批次 03-B 最终收尾审查报告

| 项目 | 内容 |
|---|---|
| 批次 | Phase 02 / Batch 03 / 03-B：LangGraph Agent Graph 与计划驱动执行 |
| 实施日期 | 2026-11-28 |
| 审查性质 | 归档前最终收尾审查（不进入 03-C） |
| 最终状态 | **CLOSED**：确认的 03-B 范围内缺陷已修复，全部验收通过 |
| 生产 Runtime | 继续默认关闭；真实 Graph Handler 不会被 `create_app()` 自动装配 |
| 本批不包含 | 完整 Verifier、Replanner、持久化全局预算、ApprovalService、RecoveryService、interrupt/resume、终态补写、Run/Approval HTTP/SSE |

---

## A. Git 基线与变更范围

### A.1 审查基线

- 实施开工基线：`HEAD=a82c72661fe85b137d30e79dffd94962cdf25275`（03-A 最终成果）。
- 收尾审查开工时：同一 HEAD；工作树包含 03-B 的未提交修改与新增文件，**无已暂存
  变更**（`git diff --cached --stat` 为空）。
- 本轮未执行任何 Git 写操作：未 `add`、`commit`、`push`、`reset`、`clean`、
  `checkout`、`rebase`，未改写历史。
- `git diff --check` 无错误；未修改 `.env`、密钥、冻结 ADR、历史 Migration、
  ShopPilot 或其他项目基础设施。
- 未新增 Migration；Alembic head 仍为 `0003_runtime_domain`。
- 未新增依赖；`uv.lock` 仍为 102 packages，`uv lock --check` 通过。
- 未调用真实千问；未发起任何外部付费模型请求。

### A.2 交付文件

新增：

```text
backend/app/agent/plan.py                 Plan Schema 与 DAG Validator
backend/app/agent/planner.py              结构化 Planner
backend/app/agent/plan_store.py           计划持久化与步骤状态服务
backend/app/agent/fencing.py              节点/计划共用 DB 栅栏原语
backend/app/agent/budget.py               03-B 有界执行保护
backend/app/agent/graph.py                真实 LangGraph StateGraph
backend/app/agent/runtime.py              内部 GraphExecutionHandler
backend/app/agent/nodes/__init__.py
backend/app/agent/nodes/context.py
backend/app/agent/nodes/common.py
backend/app/agent/nodes/planning.py
backend/app/agent/nodes/validation.py
backend/app/agent/nodes/execution.py
backend/app/agent/nodes/tool_dispatch.py
backend/app/agent/nodes/observation.py
backend/app/agent/nodes/finalize.py
backend/tests/unit/test_agent_plan.py
backend/tests/unit/test_planner.py
backend/tests/unit/test_graph_structure.py
backend/tests/integration/test_tool_execution_two_phase.py
backend/tests/integration/test_agent_graph_db.py
backend/tests/integration/test_graph_handler_runtime.py
backend/tests/integration/test_plan_store_db.py
backend/scripts/verify_batch03b_agent_graph.py
docs/PHASE_02_BATCH_03B_REPORT.md
```

修改：

```text
backend/app/agent/state.py                 TokenUsage/Budget/State 校准
backend/app/agent/errors.py                新增 03-B 控制面异常
backend/app/agent/manager.py               新增 stage_completed 语义
backend/app/core/config.py                 新增有界执行配置
backend/app/repositories/execution_step.py 支持预生成步骤 UUID 与锁定读取
backend/app/services/tool_execution.py     两阶段计划工具调用与 started 复核
backend/tests/unit/test_agent_state.py     按冻结 Usage 语义更新并扩充
docs/PHASE_02_BATCH_03_DESIGN.md           记录 stage_completed 过渡语义
```

收尾审查新增/修订的代码点只有两处缺陷修复，见 J 节；未扩展公开 API、数据库 Schema、
Migration 或依赖。

---

## B. Plan / Checkpoint 一致性

### B.1 计划事实来源与持久化

- Plan Schema 严格遵循冻结设计 §8.1：`PlanStep`（`id/name/description/tool_name/
  tool_args/depends_on/completion_criteria`）与 `ExecutionPlan`（`steps/acceptance_criteria`），
  `extra="forbid"`、`frozen=True`，模型不能注入风险、审批、预算、owner/generation 等字段。
- 计划大小、步骤数（≤50）、ID 格式、依赖唯一性、可 JSON 序列化、嵌套深度均受服务端
  上限约束。
- `PlanValidator` 在写库与执行前校验 DAG、循环、未知工具、参数 Schema、风险等级、
  外部副作用与审批要求；非法计划不持久化、不进入执行。
- `execution_steps` 是步骤状态的唯一事实来源；Graph State 只保存摘要。
- `PlanStore.persist_plan()` 先锁定 `execution_runs` 行，再校验 owner/generation/
  Run 状态/数据库租约，在**单个事务**内写入全部步骤与 `plan_created/plan_updated`
  事件；任一步失败整体回滚，不产生部分计划。
- 同一 `(run_id, plan_version)` 的重复写入必须具有相同计划指纹（步骤字段、依赖与
  验收标准全部参与）；不同内容返回 `PlanPersistenceConflictError`，绝不静默覆盖。
- `plan_version` 只由服务端推进；03-B 没有 Replanner，因此规划失败不会伪造新版本。

### B.2 审查场景与结果

| 场景 | 行为 | 证据 |
|---|---|---|
| 模型生成计划后、计划持久化前崩溃 | 业务库无计划；恢复时重新规划；不产生部分步骤 | `test_invalid_plan_is_not_executed_and_planning_retries`、计划事务测试 |
| 计划持久化成功、Checkpoint 写入前崩溃 | planning 优先读取业务库已持久化计划，不再调用 LLM；validation 校验并幂等复用步骤 | `test_plan_persisted_but_checkpoint_missing_is_reused` |
| 恢复时已存在持久化计划 | 绝不重新生成或覆盖；直接复用业务库事实 | 同上 |
| 相同 `plan_version`、不同计划内容 | 计划指纹冲突，拒绝写入并阶段失败 | `test_persist_same_version_with_different_plan_is_rejected` |
| 相同 `logical_step_id`、不同工具参数 | 计划指纹/幂等键冲突，拒绝复用 | 计划冲突测试、工具参数指纹测试 |
| 计划部分持久化失败 | 单事务回滚，不留下半套步骤/事件 | `test_persist_plan_is_transactional_and_idempotent` |
| 步骤已在业务库完成、State/Checkpoint 未记录 | 依据业务库步骤与工具结果复用，不重复执行副作用 | `test_completed_tool_is_reused_when_step_and_checkpoint_are_lost` |
| Checkpoint 显示完成、业务库无可信执行证据 | 不信任 State；Observation 只读取业务库步骤与 `tool_calls/tool_results`。步骤未完成或结果缺失 → 失败 `tool_result_missing`，不描述为成功；步骤已完成时，其 completed 状态只能由先写入的工具结果/纯推理完成路径产生 | `test_prepared_but_never_started_tool_call_is_safely_resumed`、Observation 证据测试 |
| 已持久化计划本身校验失败 | 不得回到 planning 复用同一计划形成无计数循环；直接阶段失败并给出明确原因 | 新增 `test_persisted_invalid_plan_is_not_replanned_or_executed`（J-01） |

### B.3 收尾修复：已持久化非法计划的校验循环（J-01）

修复前：`plan_validation` 对任何非法计划都在预算内路由回 `planning`；若非法计划已
持久化，`planning` 会再次读取同一计划而不增加 `llm_call_count`，形成不消耗 LLM
计数的校验循环，并可能绕过“版本推进必须来自 Replanner”的边界。

修复后：仅当 `latest_plan_version == 0`（计划尚未持久化）时才允许在预算内回到
planning 修复；已持久化计划校验失败直接 `finalize(failed)`。该修复不新增
Replanner，不覆盖持久化计划，不改变 `execution_steps` 或 Schema。回归测试确认：
Provider 请求数为 0、步骤保持 `pending`、无工具调用、失败原因包含 `unknown_tool`。

---

## C. 两阶段工具执行安全性

### C.1 阶段定义

```text
prepare_call()
  ├─ 校验可信身份 / fence / Run 状态 / 步骤归属
  ├─ 校验工具、参数、风险、外部副作用、审批策略
  ├─ 写入 tool_calls(status='pending', started_at=NULL, model_tool_call_id=NULL)
  └─ 不写 tool_call_started、不执行工具、不创建结果

execute_prepared()
  ├─ 重新锁定 Run，校验 owner/generation/租约/Run 状态/步骤绑定
  ├─ 审批与策略校验（写 started 之前）
  ├─ pending → running（写 started_at 与 tool_call_started）
  ├─ 在数据库事务外执行工具
  └─ 独立短事务写 tool_results、终态与事件
```

计划调用没有平台协议 ID：`model_tool_call_id=NULL`；`ProviderToolCall.id` 仍为必填，
生产 Adapter 的严格校验未弱化。`ToolExecutionResponse.provider_tool_call_id` 对计划
调用为 `None`，`to_provider_response()` 拒绝无平台 ID 的计划响应，绝不伪造。

03-B 的 Graph 只使用计划调用路径。Provider 原生工具调用路径保留 Batch 02 已审计的
`begin_call + execute` 语义；其 `uncertain` 在工具显式声明可幂等时允许受控重试，
不属于 03-B 计划执行路径的自动重试，也未在本批修改。

### C.2 审查场景与结果

| 场景 | 行为 | 证据 |
|---|---|---|
| 重复 prepare | 返回同一内部 UUID；无 started 事件、无工具执行 | `test_duplicate_prepare_is_idempotent` |
| 同一逻辑 ID、不同参数 | 参数指纹/幂等键冲突，拒绝 | `test_planned_call_parameter_fingerprint_conflict_is_rejected` |
| 多个执行者同时 execute 同一 pending 调用 | 行锁 + 状态转换只允许一个赢家；其余返回 `ToolConcurrentExecution` 或复用终态 | `test_concurrent_execute_of_same_pending_call_runs_tool_once` |
| prepare 成功后进程崩溃 | pending 记录保留；恢复时幂等 prepare 后正常执行一次 | `test_prepared_but_never_started_tool_call_is_safely_resumed` |
| running 已提交、工具尚未执行时崩溃 | 同一 generation 未超时 → 拒绝并发出执行；旧 generation/超时 → 标记 `uncertain`，不自动重试 | `_start_pending_prepared`、`_prepare_existing_pending` 测试 |
| 工具执行完成、结果持久化前崩溃 | 恢复时 running/超时 → `uncertain`；不把未知结果当成功 | 超时与 uncertain 测试 |
| completed 结果持久化、Checkpoint 写入前崩溃 | 恢复只复用原始 `ToolResult`，不重复副作用 | `test_execute_prepared_runs_once_and_reuses_completed_result` |
| uncertain 后恢复（计划调用路径） | 保守复用 uncertain 终态，不自动重试 | `test_uncertain_result_is_not_retried_automatically` |
| 旧 owner/generation 执行 prepared 调用 | 数据库栅栏拒绝，不执行工具 | `test_old_generation_and_expired_lease_are_rejected`、新增 started 回归 |
| 等待锁期间租约到期 | 获取行锁后用 `clock_timestamp()` 判定，过期即拒绝 | 两阶段租约测试 |
| 已终态/已取消 Run 执行工具 | `_lock_run` 拒绝 | `test_terminal_run_rejects_execute_prepared` |
| 审批缺失/未批准/过期 | 写 started 之前 fail-closed；不执行工具 | `test_approval_required_tool_is_fail_closed_without_started_event` |

### C.3 收尾修复：started 快照未经复核即执行（J-02）

修复前：`execute_prepared()` 收到 `phase="started"` 的快照时直接执行工具，仅在
`complete_call()` 中才校验 generation/retry_count/终态。若快照已属于旧 generation、
Run 已终态、调用已完成或已超时，工具副作用会先发生，随后才被拒绝或复用，违反
“不得重复/越权产生副作用”。

修复后：

1. 任何 `phase="started"` 快照在真正执行前必须经过 `_confirm_started_prepared()`：
   锁定 Run 与 ToolCall，校验身份、逻辑 ID、参数指纹、步骤绑定、当前 generation
   与 `retry_count`；
2. 已是终态 → 只复用原始结果，不再执行；
3. 非 running → 明确非法状态；
4. `started_at + timeout_seconds <= clock_timestamp()` → 标记 `uncertain` 并返回，
   不执行、不自动重试；
5. 仅当仍是当前 generation 的同一 running attempt 且未超时才允许执行一次；
6. 同一进程内对同一 `(run_id, tool_call_id)` 的并发 started 执行直接拒绝
   `ToolConcurrentExecution`。该集合只是进程内重入保护，**不宣称跨进程并发语义**；
   跨进程所有权仍由数据库租约、generation 与状态转换保证。

新增回归覆盖：同一 started 快照顺序执行两次只产生一次副作用并复用终态；旧
generation 接管后工具执行次数为 0；超时 started 快照转为 uncertain 且不执行；
并发 started 执行只允许一个成功。

---

## D. stage_completed 生命周期

### D.1 语义

- `ExecutionOutcome.status="stage_completed"` 是 03-B 的**内存阶段结果**，不是
  Task/Run 数据库状态，也不是正式成功。
- Manager 只对 `completed/failed` 调用 `_finish()`；`stage_completed` 不写
  `execution_runs`、`tasks` 终态，不写 `tasks.final_answer`，不伪造失败原因。
- Handler 返回前最后 Checkpoint 写入时 Run 仍为 `running`，`FencedSaver` 不会因
  提前终态拒绝写入。
- `_execute()` 的 `finally` 总是设置 shutdown event、停止 Heartbeat、移除本地
  `_records` 记录；Dispatcher 的 Semaphore 在本地执行 Task 完成回调中释放，即
  Heartbeat 与本地资源清理完成后才腾出进程槽位。
- 不提前释放数据库租约；Run 留待租约过期后的新执行者接管（03-D RecoveryService）。
- Graph 正常结束、失败、巡检异常均不得被包装成 `completed`；Handler 自身从不写
  Task/Run 终态。Handler 抛出真实异常时，由 Manager 在 `stage_completed` 之外的
  异常路径写入受控 `failed`；租约丢失/取消/停机不写终态。
- 生产 `create_app()` 不自动装配真实 Graph Handler；生产 Runtime 仍 fail-closed。

### D.2 竞态检查

| 竞态 | 结果 |
|---|---|
| Handler 返回 stage_completed 与 Heartbeat 同时发生 | 返回后 finally 取消 Heartbeat；不写终态 |
| Handler 取消与 stage_completed 同时发生 | 取消路径优先；不写终态、不伪造成败 |
| Shutdown 与最后 Checkpoint 写入同时发生 | 节点入口检查停机；Saver 仍校验 running 租约；不提前终态 |
| 租约丢失后 Handler 返回 stage_completed | Manager 检查 `lease_lost`，不写终态 |
| Dispatcher 在 stage_completed 后再次调度该 Run | Run 仍为 running，`claim_next_pending` 不重复领取；租约过期后由恢复流程接管 |
| Handler 退出后残留后台任务 | 不创建无人管理的后台协程；Graph 任务被等待/取消 |

过渡语义与 03-C/03-D 的替换要求已同步写入 `docs/PHASE_02_BATCH_03_DESIGN.md`。

---

## E. Budget 与 Usage 语义

### E.1 计数口径（重要更正）

| 计数 | 03-B 的实际语义 |
|---|---|
| `llm_call_count` | **逻辑模型调用次数**：每次 planning 节点真实发起一次 Planner/Provider 调用记 1；不是 Provider 内部 HTTP attempt 数，也不是 Graph 节点数 |
| Provider HTTP attempts | Qwen Provider 内部可对可重试错误进行 `max_retries+1` 次 HTTP 尝试；03-B **没有**逐 attempt 计数，也没有把内部重试纳入预算 |
| Provider retries | 同上；03-B 不宣称 Provider 内部重试已被完整预算覆盖，完整预算属 03-C（D01） |
| 工具调用次数 | 以 `tool_calls` 逻辑记录计；全局上限读取 State 中已持久化结果摘要，单步骤上限读取数据库记录数（包含当前已 prepare 的调用） |
| Graph 节点执行次数 | 只由 `recursion_limit` 作为硬 backstop，不等同于费用/Token/LLM 预算 |

旧报告“每次真实 Provider 调用都会记录 `llm_call_count`”的表述已更正为上述口径。

### E.2 已实现与未实现的预算

已实现：

- `max_llm_calls`：planning 前检查，达到上限不再发模型请求；
- `max_steps`：步骤领取前检查；
- `max_tool_calls`：工具执行前检查已持久化调用；
- `max_tool_calls_per_step`：tool_dispatch 前检查数据库记录；
- Token 上限：仅在 Usage 已知（`usage_reported=True` 且 `total` 可确定）时检查；
- 步骤/规划/工具/Checkpoint/Provider 均有超时或硬上限；
- `graph_recursion_limit` 为显式硬上限，不是预算替代。

未实现（属 03-C）：

- 跨 attempt 的持久化 Token/时间/费用预算；
- 将 Provider 内部重试尝试数纳入 `max_llm_calls` 或独立预算；
- 预算耗尽后对已发 HTTP 请求的精确对账；
- 动态重规划预算与 `max_replans` 的实际闸门。

### E.3 Usage 语义

- 缺失值绝不以 0 补齐；`usage_reported=False` 且计数 `None` 表示未知。
- 合法零 Token 表达为计数 `0` 且 `usage_reported=True`。
- 部分调用已知、部分未知时 `usage_reported=False`，只累加双方均已知的计数，
  不丢失“曾发生模型请求”的事实。
- `calls_with_usage` / `calls_without_usage` 区分已知/未知调用；Checkpoint 恢复
  通过自定义 reducer 累加，已验证不重复计数。
- 旧 Checkpoint 的 `prompt_tokens/completion_tokens` 自动映射；旧的
  “全 0 + usage_reported=True” 保守视为未知。
- Provider 内部重试若失败未返回 Usage，不会伪造该次尝试的 Token；最终成功响应
  的 Usage 只计一次。

---

## F. DAG 与失败传播

- 顺序执行，一次只选择一个就绪步骤，不并行修改共享 State；不引入 Worker/MQ/多 Agent。
- 就绪条件：`status='pending'` 且所有 `depends_on` 步骤 `completed`。
- 依赖失败/跳过：后继在事务内标记 `skipped` 并追加事件，不执行。
- 存在 running 步骤时优先恢复该步骤，不创建重复行。
- 已完成步骤复用；`failed` 不得改为 `completed`；`skipped` 不得重新执行。
- 步骤逻辑唯一性 `(run_id, plan_version, logical_id)`；位置唯一性
  `(run_id, plan_version, step_index)`；依赖以预生成 UUID 数组持久化，同时保留
  逻辑 ID 供恢复重建。
- 流程无死循环：无就绪步骤且全部终态 → 阶段结果；存在失败/跳过 → 明确失败；
  其他 → 受控失败 `no_ready_step`；另有 `recursion_limit` 硬上限。
- 计划与工具参数只作为 JSON 数据；未使用 `eval`、`exec`、模板语言或动态代码执行。
- 模型不能覆盖风险等级、审批、外部副作用、预算、执行身份等服务端权限。

---

## G. LangGraph 与 Fencing / Checkpoint

- 使用真实 LangGraph `StateGraph` 编译（`planning → plan_validation → execution →
  tool_dispatch → observation → finalize`），不是手写循环；条件边显式声明。
- 使用真实 `FencedAsyncPostgresSaver`；`thread_id` 来自 `execution_runs.thread_id`，
  跨线程读取拒绝。
- Handler 每次恢复都从当前 `ExecutionContext` 取 owner/generation，并构造新的
  FencedSaver；Checkpoint 中的旧执行身份不被信任。
- Saver 写入前锁定 Run 行，再用锁后 `clock_timestamp()` 校验 owner/generation/
  状态/租约；03-A 的数据库时间语义未回退。
- Graph State 不含 API Key、Session、HTTP Client、Semaphore、租约或 owner/generation；
  节点入口仍独立校验数据库租约。
- Graph 内部不写 Task/Run 终态；最后 Checkpoint 写入时 Run 保持 running。
- 新 generation 可重新绑定并恢复最后 Checkpoint；旧 generation 被拒绝。

---

## H. 生产隔离

- `runtime_enabled=False` 默认关闭；`create_app()` 不创建 Coordinator、不自动装配
  Graph Handler。
- `runtime_enabled=True` 且未显式提供 Handler 时启动失败 `RuntimeNotConfiguredError`，
  不领取任务。
- FakeProvider 只用于测试/验收；生产工厂不会默认产生 FakeProvider 执行路径。
- 普通 pytest 不调用真实千问；本报告所有验收均为 FakeProvider。
- 未启用生产自动执行；03-C/03-D 完成并通过验收前继续保持关闭。
- 未新增公开 API、HTTP/SSE 路由或前端变更。

---

## I. VM PostgreSQL 验收统计核对

脚本 `scripts/verify_batch03b_agent_graph.py` 的统计口径：

| 序号 | 实质验收项 |
|---|---|
| 1 | PostgreSQL 可达且版本为 16.16 |
| 2 | 单步计划、工具审计与 PostgreSQL Checkpoint 持久化 |
| 3 | Run/Task 保持 running，未验证阶段不写成功终态 |
| 4 | Checkpoint 丢失后复用已持久化计划，无第二次 LLM 调用 |
| 5 | 已完成工具复用，无重复副作用 |
| 6 | 非法计划拒绝执行，合法重试后执行 |
| 7 | 失败步骤传播 skip，受控停止并给出明确原因 |
| 8 | 新 generation 恢复 Checkpoint，旧 generation 被栅栏拒绝 |
| 9 | Usage 缺失跨序列化保持未知而非 0 |

共 **9 项实质检查**。脚本最后一行 `PASS acceptance checks passed: 9` 是汇总行，
不是第 10 项独立业务检查。报告此前“8 项实质、脚本 9 项”的口径已更正，不存在重复
统计或把汇总行当作验收项。

- 每次创建唯一命名临时库 `taskforge_03b_<unique>`，执行 Alembic 与 Checkpoint
  schema setup，结束后 `DROP DATABASE ... WITH (FORCE)`。
- 不使用 TRUNCATE；不读写现有 `taskforge` 业务数据库；不触碰 ShopPilot。
- 修复后重新执行：9/9 PASS；03-A 回归 10/10 PASS。
- 验收后复核原库：`pending_runs=1`、`running_runs=0`、`users=1`；
  `taskforge_03b_*` 临时库 0、`taskforge_03a_*` 临时库 0。

```text
uv run python scripts/verify_batch03b_agent_graph.py
...
PASS acceptance checks passed: 9
INFO temporary database dropped: taskforge_03b_<unique>

uv run python scripts/verify_batch03a_runtime.py
...
PASS acceptance checks passed: 10
INFO temporary database dropped: taskforge_03a_<unique>
```

---

## J. 确认缺陷与修复

### J-01 已持久化非法计划触发无计数校验循环

- **根因**：`plan_validation` 只依据 LLM/步骤预算决定是否回到 planning，未区分
  “新生成的计划”与“已持久化的计划”。已持久化非法计划会被 planning 原样复用，
  不增加 `llm_call_count`，形成循环并可能覆盖版本语义。
- **修复**：只有 `latest_plan_version == 0` 时才允许回到 planning；已持久化计划
  校验失败直接阶段失败。无 Schema/API 变化。
- **回归**：`test_persisted_invalid_plan_is_not_replanned_or_executed` 验证
  Provider 请求 0 次、步骤保持 pending、无工具调用、失败原因明确。

### J-02 started 快照未复核即执行工具

- **根因**：`execute_prepared` 对 `phase="started"` 直接执行，终态/generation/
  retry/timeout 校验只发生在结果写入阶段，副作用可能先发生。
- **修复**：新增 `_confirm_started_prepared()`，执行前锁定 Run/ToolCall 并复核
  身份、参数指纹、步骤绑定、generation、retry_count、终态与超时；终态只复用，
  超时转 uncertain，非当前 attempt 拒绝；同进程并发 started 重入直接拒绝。
- **回归**：`test_started_snapshot_is_confirmed_and_executed_only_once`、
  `test_started_snapshot_from_stale_generation_never_executes`、
  `test_timed_out_started_snapshot_becomes_uncertain_without_execution`、
  `test_concurrent_started_snapshot_execution_is_rejected`。

### J-03 文档计数口径

- `llm_call_count` 是逻辑模型调用计数，不包含 Provider 内部 HTTP 重试；03-B
  不宣称 Provider 内部重试已被完整预算。旧报告相关表述已更正（见 E.1）。

### J.4 未修复/未扩展项

- 未实现 Verifier、Replanner、持久化全局预算、ApprovalService、RecoveryService、
  interrupt/resume、终态补写或公开 API；均属 03-C/03-D。
- 修复不需要数据库 Schema 变更，未新增 Migration/依赖。
- 两处修复不改变 03-C/03-D 的数据前置条件：03-C 仍必须实现 Replanner 与覆盖
  Provider 重试的完整预算；03-D 仍必须实现 ApprovalService、RecoveryService 与
  图外终态提交。
- 未发现其他可确认的 03-B 范围缺陷；剩余风险见 L 节。

---

## K. 新增测试与最终回归

### K.1 新增回归测试

收尾审查新增 6 项测试：

- `test_persisted_invalid_plan_is_not_replanned_or_executed`（J-01）
- `test_concurrent_execute_of_same_pending_call_runs_tool_once`（两阶段并发）
- `test_started_snapshot_is_confirmed_and_executed_only_once`（J-02）
- `test_started_snapshot_from_stale_generation_never_executes`（J-02）
- `test_timed_out_started_snapshot_becomes_uncertain_without_execution`（J-02）
- `test_concurrent_started_snapshot_execution_is_rejected`（J-02）

未删除、跳过或弱化任何既有测试。`tests/unit/test_agent_state.py` 中旧的
“默认 0 + usage_reported=True” 断言按冻结 Usage 语义更新，并新增未知/部分未知/
合法零/旧 Checkpoint 兼容覆盖；这是修复已确认的语义缺陷，不是降低安全标准。

### K.2 最终全量回归

```text
uv lock --check                          Resolved 102 packages（无变化）
uv run pytest -q                         408 passed（约 120s）
uv run ruff check .                      All checks passed!
uv run ruff format --check .             146 files already formatted
uv run mypy app                          Success: no issues found in 97 source files
uv run alembic check                     No new upgrade operations detected
uv run python -m app.agent.checkpoint_cli check
                                         checkpoint check: ok
```

- 基线 339 项保留并全部通过；本批新增 69 项，共 **408 passed**。
- 真实 PostgreSQL 验收：03-B 9/9、03-A 回归 10/10。
- 未使用 mock 掩盖数据库集成问题；集成测试使用真实 PostgreSQL 临时库。

---

## L. 剩余风险

| 编号 | 风险 | 说明 / 缓解 |
|---|---|---|
| R-03B-01 | 无完整 Verifier | Graph 正常结束只是 `stage_completed`；Run 保持 running，不写正式成功终态。03-C 补确定性/语义 Verifier。 |
| R-03B-02 | 无 Replanner | 规划/步骤失败直接受控终止；已持久化非法计划直接失败，不伪造重规划。03-C 补。 |
| R-03B-03 | 无 ApprovalService/interrupt | 审批工具继续 fail-closed；逐调用校验审批行，未全局放开。03-D 补。 |
| R-03B-04 | 全局时间/Token 预算未完整执行 | 有 Provider/工具超时、步骤/LLM/工具/递归上限；Usage 未知时不假装 Token 预算精确。完整持久化预算属 03-C。 |
| R-03B-05 | Provider 内部重试未逐 attempt 计数 | `llm_call_count` 只计逻辑调用；03-B 不宣称重试已被完整预算。03-C 必须覆盖。 |
| R-03B-06 | `recursion_limit` 不是费用预算 | 仅作为硬 backstop；另有显式计数上限，不宣称等价全局预算。 |
| R-03B-07 | 计划 Schema 无独立约束/参数引用字段 | 冻结设计 §8.1 未定义；未引入模板/eval/exec。 |
| R-03B-08 | stage_completed 扩展了 03-A Handler 合同 | 仅增加内存阶段状态；不写终态。03-A 测试与 VM 验收已回归。 |
| R-03B-09 | 进程内 Semaphore/started 重入集合不是全局并发控制 | 数据库租约是唯一所有权；started 集合仅防同进程重入；跨进程由行锁/generation/状态保证。 |
| R-03B-10 | Checkpoint 保留/清理未实现 | 保留策略属运维/后续批次。 |
| R-03B-11 | FakeProvider 非真实千问验收 | 本轮不发起真实模型请求；真实千问端到端能力需显式 opt-in 验证。 |
| R-03B-12 | 无终态补写/恢复扫描 | 阶段结束后 Run 保持 running，租约过期后需 03-D RecoveryService 接管。 |
| R-03B-13 | 已持久化非法计划无自动修复 | 03-B 选择 fail-closed；03-C Replanner 必须通过 `plan_version+1` 生成并校验新计划，不得覆盖旧版本。 |

---

## M. 03-C / 03-D 强制后续条件

### 03-C

1. 确定性 Verifier：所有步骤终态、无失败/跳过、依赖满足、工具结果证据、预算、
   最终答案长度等。
2. 受限 LLM 语义 Verifier：证据必须引用真实 step/tool_call；服务端校验证据。
3. Replanner：失败分析、`plan_version+1`、旧步骤 skipped、重新校验、`max_replans`；
   必须显式处理“已持久化非法计划”，不得回到 planning 覆盖旧版本。
4. 完整预算闸门：`max_llm_calls=30` 必须覆盖 Provider 内部每次 HTTP 重试；
   Token/时间/步骤/工具预算；预算耗尽不再发 HTTP。
5. 失败传播与验证失败处理完善；不得把 failed 改成 completed。

### 03-D

1. ApprovalService（无 HTTP）：创建/决策/过期/幂等查询。
2. LangGraph `interrupt()/Command(resume=...)` 完整接线；审批前无 started 事件。
3. 取消完整路径：Task/Run、pending approvals、running tool_calls → uncertain + 事件。
4. RecoveryService：pending/有效/过期租约、running 租约过期、waiting_approval、
   工具对账、旧 generation 写入拒绝。
5. 最后 Checkpoint 后由图外 Runtime 在独立事务写 Task/Run 终态与
   `tasks.final_answer`；终态事务失败的补写；不重跑外部副作用。
6. 必须替换 03-B 的 `stage_completed` 过渡路径：Verifier 通过后写正式终态；
   验证失败写 failed；不得让 Graph 节点直接写终态。
7. 优雅停机与恢复的强制验收；生产 Runtime 在通过前继续关闭。
8. 最终 assistant Message/SSE/Run/Approval HTTP 属 Batch 04，不在本批。

---

## N. 最终归档结论

**03-B：CLOSED。**

- Plan Schema、Planner、DAG Validator、真实 LangGraph StateGraph、计划持久化、
  就绪步骤顺序执行、PlannedToolCall、两阶段工具执行、Observation、TokenUsage 校准、
  PostgreSQL Checkpoint、ExecutionHandler 接线与生产 fail-closed 全部交付。
- 收尾审查确认并修复 2 个范围内缺陷（J-01/J-02），补充 6 项真实集成回归测试；
  未发现其他可确认缺陷。
- 408 项测试全部通过；Ruff、format、mypy(strict)、Alembic、Checkpoint CLI 全部通过。
- 真实 PostgreSQL 16.16 验收：03-B **9 项实质检查**全部通过，03-A 回归 10 项全部
  通过；汇总行不计为独立检查。
- 无新增 Migration、无新增依赖、无 Git 写操作、未调用真实千问、未修改冻结决策。
- 未修改数据库 Schema、公开接口或测试标准；未触发“必须停止并报告”的前置条件。
- 未进入 Batch 03-C；未提前实现 Verifier/Replanner/持久化预算/ApprovalService/
  RecoveryService/终态补写。

等待用户手动归档；下一步需用户明确指令后才进入 03-C。