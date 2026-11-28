# Phase 02 · Batch 03 实施前架构设计

| 项目 | 内容 |
|---|---|
| 状态 | **设计已冻结，未实施**；等待“开始 03-A”指令 |
| 基线 | `main` / `d34a724`（Batch 02 已提交，工作区干净，308 tests collected） |
| 依据 | `docs/PHASE_02_DESIGN.md`、`docs/AGENT_DESIGN.md`、`docs/ARCHITECTURE.md`、`docs/DATABASE.md`、`docs/API.md`、`docs/SECURITY.md`、`docs/DECISIONS.md` |
| 本轮范围 | 仅设计审查与增量设计；不修改业务代码、Migration、数据库、依赖或公开 API |
| 目标 | 单实例 Execution Coordinator、LangGraph 执行图、Planner/Validator/Executor/Verifier/Replanner、审批、取消、恢复、优雅停机 |

> 本文件是增量设计，不替代冻结的 `DECISIONS.md` 与正式设计文档。凡与正式文档冲突或正式文档未给出数值的决策，已由 2026-11-27 的冻结决策（第三章）解决；未冻结事项不得自行填补。

---

## 一、已确认事实（基于实际代码与 Git）

### 1.1 Git 与数据库

```text
branch: main
HEAD: d34a724 feat(agent): 实现 Qwen 提供方及经过审计的工具执行机制
worktree: 干净；暂存区为空
e27fee6: 存在，但不是 HEAD 祖先；与 a51cf2f 树相同，reflog 显示 PyCharm 改写
alembic current: 0003_runtime_domain (head)
checkpoint check: ok
pytest --collect-only: 308 tests collected
```

Batch 02 的全部成果已在 `d34a724`：`app/providers/*`、`app/tools/*`、
`app/services/tool_execution.py`、验证脚本、308 项测试与报告。`.env` 仍被
`.gitignore` 忽略，真实 Key 未进入 Git。

### 1.2 现有 Runtime 能力

| 模块 | 实际接口/状态 | 可复用性 |
|---|---|---|
| `app/agent/state.py` | `AgentState`、`ExecutionBudget`、`TokenUsage`、`build_initial_state` | 可复用，但预算/Usage 语义需校准 |
| `app/agent/checkpoint.py` | `CheckpointManager`、`FencedAsyncPostgresSaver`（`aput`/`aput_writes` 原子 fence） | 直接复用，不修改 |
| `ExecutionRunRepository` | `acquire_lease`、`renew_lease`、`release_lease`、`update_status_fenced`、`cancel_active_for_task` | 可复用；需补 `claim_next_pending`、DB 时钟；停机不提前释放 |
| `ToolExecutionService` | 两阶段执行、幂等、uncertain、fence、attempt 历史、`reconcile_stale_running` | 直接复用；需补“审批前准备/审批后执行”拆分 |
| `ExecutionStepRepository` | `create`、`get_by_id`、`list_for_run`、`mark_started` | 不足；需计划批量持久化、完成/失败/skip |
| `ApprovalRepository` | `create`、`get_by_id`、`list_pending` | 不足；需决策、过期、幂等查询 |
| `TaskService` | 同事务创建 Task + Run + USER Message；取消 Task/Run | 可复用；取消未处理审批/工具调用 |
| `app/main.py` | Checkpointer 生命周期，无 Runtime/Coordinator | 需接入 Runtime 启停 |
| Provider/Tool | Qwen、Registry、Calculator、CurrentTime | 直接复用 |

### 1.3 明确缺失

- 没有 `ExecutionCoordinator`、Dispatcher、`ExecutionManager`、`AgentRuntime`、Graph、节点、Recovery。
- 没有 `app/agent/instance.py`；`instance_id` 尚未实现。
- 没有审批服务、审批决策/过期逻辑、审批 HTTP API。
- 没有 `app/services/run.py`、最终消息桥、SSE（后两者属 Batch 04）。
- Task 创建后只落库，不通知任何执行者；Dispatcher 尚不存在。
- `TaskService.cancel` 只更新 Task/Run，不拒绝 pending approvals，不通知执行者。
- `ToolExecutionPolicy.approval_supported=False`，需审批工具一律被拒；尚无审批链路。
- `ProviderToolCall.id` 必填；计划驱动的工具调用没有“模型返回 ID”，当前接口无法自然表达。
- `execution_steps.depends_on` 是 UUID[]，不是逻辑 ID；计划持久化必须预生成 UUID。
- State 的 `TokenUsage` 默认 0 且 `usage_reported=True`，无法表达 Provider 未上报的 Usage。

---

## 二、Batch 03 目标与差距

| 目标 | 现状 | 本批需要 |
|---|---|---|
| 自主规划 | 无 Planner | 结构化 Plan Schema + Prompt + Provider 调用 |
| 计划校验 | 无 Validator | DAG、工具、参数、预算、Schema 服务端校验 |
| 步骤执行 | 无 Executor | DB 步骤映射、依赖判断、顺序执行、工具调用 |
| 验证 | 无 Verifier | 确定性检查 + 有证据约束的 LLM 语义验证 |
| 重规划 | 无 Replanner | 失败分析、plan_version 递增、重新校验、上限 |
| 工具审计 | 已有 ToolExecutionService | 计划驱动的调用 ID、审批准备/执行拆分 |
| 审批 | 仅有表与 Repository | interrupt/resume、决策、过期、恢复 |
| 取消 | 仅 DB 状态 | Coordinator 信号 + 竞态 + 工具结果审计 |
| 恢复 | 仅有 lease/fence 基础 | 启动/周期扫描、checkpoint 恢复、对账 |
| 停机 | 无 | 停止派发、等待、取消、不提前释放租约、关闭资源 |
| 预算 | State 有默认值 | 服务端解析、每节点检查、超限终止 |

---

## 三、冻结决策（2026-11-27 架构设计方批准）

| 编号 | 冻结决策 | 实施影响 |
|---|---|---|
| D01 | `max_llm_calls = 30`，以 `PHASE_02_DESIGN §15.4` 为准；Provider 每次真实请求（含重试）都计数，请求前检查预算 | 统一 `AgentState`/配置/预算检查；禁止用重规划绕过 |
| D02 | Batch 03 不新增公开审批 HTTP API；只做 ApprovalService、持久化、interrupt/resume、恢复、超时；HTTP 留 Batch 04 | 不新增路由；审批通过测试/Service 驱动 |
| D03 | Graph `finalize` 只生成答案并写入 State；最后一次 checkpoint 成功后，由图外 AgentRuntime 在独立事务校验 owner/generation/租约/Run 状态，再写 `tasks.final_answer` 与 Task/Run 终态 | 禁止节点内提前写 Run 终态；终态事务失败可从最后 checkpoint 恢复，不重跑外部副作用 |
| D04 | PostgreSQL 是用户活动执行数与并发准入的事实来源；`asyncio.Semaphore` 只做进程槽位；Redis 只做缓存/健康检查。Dispatcher 等待槽位，不错误拒绝 | 需数据库原子用户级准入（用户行锁或等价机制）；Semaphore 不宣称跨进程 |
| D05 | `dispatcher_interval=1s`、`recovery_scan_interval=15s`、`shutdown_timeout=30s`；租约 TTL 60s、心跳 15s；租约时间统一使用 PostgreSQL `now()` | 新增可配置项；心跳保留 4× 安全余量；停机不提前释放仍可能被旧执行者使用的租约 |
| D06 | 从 `ExecutionBudget` 移除 `max_retries`；Provider 重试、工具 attempt、重规划、LLM 预算分别管理 | 修改 State Schema/预算模型；不得重复计数 |
| D07 | 批准 `prepare_call()`、`execute_prepared()` 与 `PlannedToolCall`；prepare 创建 pending、无 started 事件；审批批准后 execute 才写 started 并执行；执行前重新校验 fence、Run 状态、审批 | 工具服务接口扩展；模型 ID 与内部 ID 分离；预计无 Migration |
| D08 | 首版 DAG 就绪步骤顺序执行；不并行写共享 State；保留未来并行扩展边界 | Executor 单步推进；reducer 无并行竞态 |
| D09 | `task_analysis` 合并进 `planning`；一次结构化规划完成目标理解、约束、拆解、DAG 生成 | Graph 首节点改为 planning；少一次 LLM 调用 |
| D10 | Batch 03 只写 `tasks.final_answer` 与终态，不新增最终 assistant Message；Batch 04 用 MessageService 创建并接 Run API/SSE | 已核实 `tasks.final_answer` 存在（text, nullable）；无需 Migration |

### 3.1 文档同步结果

| 编号 | 项 | 处理 |
|---|---|---|
| S-01 | `AGENT_DESIGN §10.1` 的 Adapter 文案 | 已同步为真实 Adapter 已实现、Fake 仅测试 |
| S-02 | `ARCHITECTURE §5.2` 的 Redis 计数/信号量拒绝表述 | 已同步为 PostgreSQL 用户行锁准入、Redis 仅健康检查、Dispatcher 等待槽位 |
| S-03 | `PHASE_02_DESIGN §8.4/§21.3` 的终态节点与审批 API 表述 | 已同步为图外终态、Batch 03 无审批 HTTP |

冻结 ADR 未修改；上述仅为正式设计文档的同步校准。

### 3.2 预算冲突复核

| 预算 | 冻结值 | 来源 | 结论 |
|---|---|---|---|
| `max_llm_calls` | **30** | D01 / PHASE_02 §15.4 | 统一 State/配置；Provider 重试也计数 |
| `max_replans` | 3 | 正式设计 | 保留 |
| `max_steps` | 50 | 正式设计 | 保留 |
| `max_tool_calls` | 100/run | 正式设计 | 保留 |
| `max_tool_calls_per_step` | 10 | 正式设计 | 保留 |
| `max_tokens` | 100000 | 正式设计 | 保留 |
| `max_time_seconds` | 1800 | 正式设计 | 保留 |
| `max_retries` | **移除** | D06 | 不再作为全局预算字段 |

未发现其他数值冲突；若实施中发现，单独列出，不自行修改。

---

## 四、目标系统架构

```mermaid
flowchart TD
    API[FastAPI API] --> TS[TaskService]
    TS -->|同一事务| T[(tasks)]
    TS -->|同一事务| R[(execution_runs)]
    API -->|取消/审批决策| CO[ExecutionCoordinator]

    CO --> DP[Dispatcher Loop]
    DP -->|Semaphore 槽位| EM[ExecutionManager]
    EM -->|DB acquire_lease| R
    EM --> RT[AgentRuntime]

    RT --> GF[GraphFactory]
    GF --> G[Compiled LangGraph]
    G --> P[Provider]
    G --> TD[ToolDispatch]
    TD --> TES[ToolExecutionService]
    TES --> TC[(tool_calls / tool_results)]

    G --> CP[FencedAsyncPostgresSaver]
    CP --> CPP[psycopg pool]
    CPP --> PG[(PostgreSQL)]

    RT --> EV[RunEventRecorder]
    EV --> TE[(task_events)]
    EM --> HB[Heartbeat]
    HB --> R
    CO --> REC[RecoveryService]
    REC --> R
```

组件职责与 `PHASE_02_DESIGN §5.2` 一致；本批不实现 SSE/MessageBridge。

---

## 五、Execution Coordinator 设计

### 5.1 生命周期

```mermaid
stateDiagram-v2
    [*] --> Created
    Created --> Starting: start()
    Starting --> Recovering: 恢复扫描
    Recovering --> Running: Dispatcher 启动
    Running --> Stopping: shutdown()
    Stopping --> Stopped: 任务停止/资源关闭
    Running --> Crashed: 进程崩溃
    Crashed --> [*]
```

启动顺序（复用 `PHASE_02_DESIGN §5.4`）：

1. Settings/生产校验；2. DB/Redis；3. Checkpointer 校验；4. Registry/Provider；
5. `ExecutionCoordinator`（含 Manager/Recovery）；6. 恢复扫描；7. Dispatcher；8. HTTP 就绪。

Runtime 未配置时（`runtime_enabled=false` 或 Provider 不可用）不启动 Dispatcher；任务仍可创建为 pending，但不得假装执行。

### 5.2 调度与所有权

- Dispatcher 单循环：`semaphore.acquire()` → `claim_next_pending` → 启动 `asyncio.Task`；拿不到租约立即释放槽位。
- `running` 字典仅用于取消跟踪，**不是所有权**；数据库 `(execution_owner, lease_generation)` 是唯一所有权依据。
- Semaphore 只保证本进程并发上限；不得宣称跨进程互斥。
- Task 创建后的通知是**尽力而为的唤醒**；正确性依赖 Dispatcher/恢复扫描，不依赖内存通知。
- 用户级并发：PostgreSQL 是事实来源，使用原子准入（见 5.5），不得先 COUNT 再无条件 INSERT。
- 全局并发：`asyncio.Semaphore(max_concurrent_tasks)` 只限制本进程；多进程部署不共享该上限，按单实例约束执行。

### 5.5 原子用户级准入

目标：多个 Coordinator/请求并发时，同一用户的活动执行数不超过 `max_user_concurrent`，
且不依赖 Redis 或进程内锁。

采用事务内用户行锁（推荐，避免 advisory lock 哈希碰撞）：

```text
BEGIN
SELECT id FROM users WHERE id = :user_id FOR UPDATE
SELECT count(*) FROM tasks
 WHERE user_id = :user_id AND deleted_at IS NULL
   AND status IN ('running','waiting_approval')
-- 或按活动 Run 计数（与创建语义一致）
INSERT tasks / execution_runs ...
COMMIT
```

- 创建任务与派发准入使用同一把用户行锁；锁只覆盖短事务，不包含 LLM/工具调用。
- Dispatcher 路径：先按 pending 选出候选 Run，再锁其 `tasks.user_id` 对应用户行，重新读取
  Run 仍为 pending 且该用户 `running/waiting_approval` 未达上限，才 `acquire_lease`；
  候选已变化则跳过，避免“先 COUNT 再并发启动”。
- 若计数已达上限：创建任务返回既有并发限制错误；派发则跳过该 Run，保持 pending。
- 该锁保证跨进程串行化；Semaphore 仍只负责进程槽位。
- 不新增表、不新增依赖；`users` 行锁是现有事务能力。

### 5.6 任务创建通知

`POST /tasks` 的提交由 `get_db` 在请求结束后完成。路由层无法在返回前可靠得知 commit 完成，因此：

- 以 Dispatcher 轮询为**正确性来源**；
- 可选在 Coordinator 暴露 `wake()`，由依赖/后台任务在 commit 后调用；失败不影响任务；
- 不把 `BackgroundTasks` 当作执行队列，不承诺“提交即执行”。

### 5.7 异常与取消

| 事件 | Coordinator 行为 |
|---|---|
| 节点异常 | 捕获，按错误类型决定 failed/可重试；写终态由 Runtime 完成 |
| 租约丢失 | 取消本地 Task；不写成功终态；由新执行者接管 |
| 用户取消 | 数据库已取消；本地 `Task.cancel()`；迟到写入被 fence/状态拒绝 |
| 审批中断 | 保存 checkpoint；停止心跳；不提前释放租约；租约过期后由审批决策触发的新执行者接管 |
| 应用关闭 | 停止派发；等待安全点；取消剩余；**不提前释放仍可能被使用的租约**；不写 failed |
| 进程崩溃 | 无内存状态；租约过期后恢复扫描接管 |

### 5.8 Claim 到 Handler 启动之间的恢复资格（03-A 实施补充）

03-A 已确认并接受以下窗口：

- `claim_next_pending` 已提交，但 `ExecutionManager.start` 尚未完成（进程停机、取消、
  启动失败或崩溃）时，Run 保持 `pending`，可能带有 `execution_owner` 与未过期租约；
- 该 Run 不得由同一进程重新派发；候选查询必须排除仍持有有效租约的 pending Run；
- 其他执行者也不能在租约有效期内重复领取；租约 TTL 过期后，才能以新的
  `lease_generation` 接管；
- 此窗口不写业务 FAILED、不提前释放租约，不宣称 Handler 已启动或已退出。

**03-D 强制验收要求**（不得推迟到更后批次）：

1. 恢复扫描必须覆盖“pending + 有效/过期租约”和“pending 无 owner”两种形态；
2. 租约过期后由新执行者 `acquire_lease`/领取，generation 单调递增，旧执行者写入被
   fence 拒绝；
3. Task 已不可执行（已取消/终态/删除）的 pending Run 必须被对账处理，不得被反复
   领取后原地释放形成调度自旋；
4. 停机/崩溃窗口的 Run 不得被写成 FAILED，也不得由停机路径释放租约；
5. 集成测试必须包含“claim 提交后、Handler 启动前停止”的确定性用例，以及租约过期后
   由新实例接管的用例。

03-A 的 fail-closed 边界：本批次不实现恢复扫描；上述 Run 在 TTL 过期前保持 pending，
不产生 Handler、不伪造终态。真实 Graph Handler 接入（03-B）前，必须保留此边界；
03-D 完成上述验收前，生产 Runtime 仍默认关闭。

---

## 六、租约与 Heartbeat

### 6.1 生命周期

```mermaid
flowchart TD
    P[pending Run] -->|acquire_lease| G1[generation+1, owner=me]
    G1 -->|start txn| RUN[running + Task running]
    RUN -->|每 15s| HB[renew_lease: owner+gen+非终态]
    HB -->|成功| RUN
    HB -->|失败/rowcount=0| LOST[LeaseLost: 取消本地执行]
    RUN -->|审批 interrupt| WAIT[waiting_approval, 停止心跳]
    WAIT -->|租约自然过期| EXPIRE
    EXPIRE -->|审批决定后 acquire| ACQ[generation+1]
    ACQ --> RUN
    RUN -->|终态| DONE[释放租约]
    RUN -->|崩溃/超时| EXPIRE[租约过期]
    EXPIRE -->|新执行者 acquire| G2[generation+1]
    G2 -->|旧执行者写入| REJECT[fence 拒绝]
```

### 6.2 推演结论

| 场景 | 结论 |
|---|---|
| 心跳成功 | `heartbeat_at`/`lease_expires_at` 更新；执行继续 |
| 心跳失败 | 立即取消本地执行；不得继续工具调用；不写成功终态 |
| DB 暂时不可用 | 心跳失败按租约丢失处理；恢复后新执行者接管 |
| 模型调用期间租约过期 | 模型返回后节点入口 fence 失败；结果丢弃；新执行者恢复 |
| 两个 Coordinator 同时接管 | 条件 UPDATE 只有一个成功；generation 递增；败者不执行 |
| 旧执行者迟到写入 | owner/generation/status 条件失败；拒绝 |
| 接管与 checkpoint 同时 | `execution_runs` 行锁串行化；FencedSaver 保证原子 |

**现有实现缺陷（D-01，ACCEPTED）**：`acquire_lease`/`renew_lease`/`update_status_fenced`
使用应用进程时间 `_now()`，而正式设计（§16.4）与 D05 要求数据库 `now()`。Batch 03 必须
统一改为数据库时间（如 `now() + make_interval(secs => :ttl)`），避免时钟漂移；不改变表结构。

### 6.3 必要 Repository 扩展

- `claim_next_pending(owner, ...)`：`FOR UPDATE SKIP LOCKED` 或条件 UPDATE，按 priority/created_at；只返回一个。
- `mark_running_fenced(run_id, fence, expected=pending)`：Task+Run 同事务由 Service 完成。
- 所有执行侧写入继续要求 `(owner, generation)`。
- **数据库时间采样策略（03-A 校准）**：租约有效性判断必须先获得 `execution_runs`
  行锁，再用 `clock_timestamp()` 采样；`now()`/transaction_timestamp 会返回事务开始
  时间，事务在行锁上等待后可能把已过期租约误判为有效。Repository、RunStateService、
  ToolExecutionService 与 FencedAsyncPostgresSaver 统一遵循此顺序。
- **不新增/不使用 `release_leases_by_owner` 作为停机路径**：D05 明确停机不提前释放仍可能
  被旧执行者使用的租约；租约通过 TTL 过期，由 Fencing 保证接管安全。终态后可释放。

### 6.4 Run 状态机

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> running: acquire lease + 开始事务
    pending --> cancelled: 用户取消
    running --> waiting_approval: approval_gate interrupt
    waiting_approval --> running: 审批通过 + 重新获取租约 + resume
    waiting_approval --> failed: 审批拒绝/过期
    waiting_approval --> cancelled: 用户取消
    running --> completed: 验证通过 + 最后 checkpoint 后写终态
    running --> failed: 异常/超时/预算耗尽
    running --> cancelled: 用户取消
    completed --> [*]
    failed --> [*]
    cancelled --> [*]
```

不存在 `planning/verifying/replanning/cancelling` 等额外 Run 状态；这些是图内部阶段，
不改变 Run 状态列。

### 6.5 Task 状态机

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> running: Run 开始
    pending --> cancelled: 用户取消
    running --> waiting_approval: 进入审批
    waiting_approval --> running: 审批恢复
    running --> completed: Run completed
    running --> failed: Run failed
    running --> cancelled: 用户取消
    waiting_approval --> failed: 审批拒绝/过期
    waiting_approval --> cancelled: 用户取消
    completed --> [*]
    failed --> [*]
    cancelled --> [*]
```

Task 与 Run 的启动/等待/终态更新在同一事务内完成；先条件更新 Task，再更新 Run，
最后追加事件。Task 条件更新失败（例如已被取消）时整个事务回滚。

---

## 七、LangGraph Agent Graph

### 7.1 Graph 结构

```mermaid
flowchart TD
    START([START]) --> PLANNING[planning]
    PLANNING --> VALIDATION[plan_validation]
    VALIDATION -->|valid| EXECUTION[execution]
    VALIDATION -->|invalid，预算内| PLANNING
    VALIDATION -->|invalid，预算耗尽| FINALIZE[failed]
    EXECUTION -->|需要审批| APPROVAL[approval_gate]
    APPROVAL -->|approved| TOOL[tool_dispatch]
    APPROVAL -->|rejected/expired| FINALIZE
    EXECUTION -->|无需审批且需工具| TOOL
    EXECUTION -->|无需工具| OBSERVE[observation]
    TOOL --> OBSERVE
    OBSERVE -->|还有 ready step| EXECUTION
    OBSERVE -->|无 ready step| VERIFY[verification]
    VERIFY -->|pass| FINALIZE
    VERIFY -->|fail & 可重规划| REPLAN[replanning]
    REPLAN --> PLANNING
    VERIFY -->|fail & 上限| FINALIZE
    FINALIZE --> END([END])
```

- **D09**：`task_analysis` 合并进 `planning`；Planner 一次调用完成目标理解、约束提取、
  信息整理、任务拆解与 DAG 生成。不设独立 analysis 节点。
- `initialize` 不单独设节点：确定性初始 State 由 AgentRuntime 在 `ainvoke` 前构造。
- `tool_dispatch` 是独立节点，但只调用 `ToolExecutionService`；外部副作用与审计仍由 Service 负责。
- `execution` 只选择 ready step、准备工具调用（`prepare_call`），不直接执行外部工具。
- `observation` 在工具结果已持久化后更新 `execution_steps` 与 State。
- `finalize` 只生成最终答案/失败原因；**不得写 Run/Task 终态**（D03）。

### 7.2 State 设计（增量）

保留现有 `AgentState` 字段，新增/校准：

| 字段 | 类型/Reducer | 说明 |
|---|---|---|
| `plan` | 覆盖 | `ExecutionPlan.model_dump()`；模型输出 |
| `pending_steps` | 覆盖 | 重规划整体替换 |
| `completed_steps` | add | 仅历史摘要 |
| `current_step_id` | 覆盖 | 逻辑 step id |
| `current_step_uuid` | 覆盖 | DB step UUID；供服务调用 |
| `plan_version` | 覆盖 | 从 1 开始 |
| `validation_errors` | 覆盖 | 服务端校验错误；修复循环由 `max_llm_calls`/`step_count` 兜底，不新增独立预算 |
| `verification_result` | 覆盖 | 结构化验证结果 |
| `approval_request` | 覆盖 | 审批摘要（不含密钥） |
| `token_usage` | 自定义 reducer | 改为可选计数 + `usage_reported`，禁止缺失写 0 |
| `execution_budget` | 覆盖 | 服务端解析后的只读预算 |
| `final_answer` | 覆盖 | 最终回答 |
| `failure_reason` | 覆盖 | 脱敏失败原因 |
| `status` | 覆盖 | Run 状态镜像 |

State 不保存 lease、DB Session、HTTP Client、asyncio.Task、工具对象或密钥。

State 预算/Usage 校准：

```python
class ExecutionBudget(BaseModel):
    max_tokens: int = 100_000
    max_time_seconds: int = 1800
    max_replans: int = 3
    max_steps: int = 50
    max_llm_calls: int = 30          # D01
    max_tool_calls: int = 100
    max_tool_calls_per_step: int = 10
    # max_retries 已移除（D06）

class TokenUsage(BaseModel):
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    usage_reported: bool = False
    extra: dict[str, int] = Field(default_factory=dict)
```

- 缺失 Usage 时保持 `None` + `usage_reported=False`，不得写 0；
- Provider 的 `input/output/total` 与 State 对齐，不再混用 prompt/completion 命名；
- 预算由服务端解析后写入 State，节点只读，不接受模型修改。

### 7.3 节点幂等与 checkpoint 顺序

每个节点入口：

1. 校验 Run 状态与 fence；终态/租约丢失立即终止。
2. 检查预算。
3. 读取业务库既成事实：已完成步骤、已完成 ToolCall 直接复用。
4. 业务写入完成后再返回 State。
5. 不在内存保存跨节点事实。

顺序：

```text
节点入口 fence/预算
  → 读取 DB 事实
  → LLM/工具（事务外）
  → 业务库短事务
  → 返回 State
  → LangGraph 写 checkpoint（Fenced）
```

**终态顺序（D03）**：

```text
Graph finalize 节点
  → 只写 State final_answer/status=failed|completed 意图
  → LangGraph 写最后一次 checkpoint（Fenced，Run 仍 running）
  → Graph 返回
  → AgentRuntime 独立事务：
       校验 owner + generation + DB 租约 + Run 状态
       条件更新 Task（expected running/waiting_approval）
       条件更新 Run（expected running）
       写 tasks.final_answer / failure_reason
       追加 run_completed/run_failed 事件
       提交
  → 释放租约（终态后无有效写入）
```

- 禁止在 Graph 仍需写 checkpoint 时把 Run 置为终态。
- 若终态事务失败：Run 保持 running，租约过期后恢复；恢复读取最后 checkpoint，
  若图已结束（`next` 为空且有 `final_answer`）则**只补写终态**，不重新执行节点或工具。
- 若终态事务因取消/接管失败：不得覆盖 cancelled，也不得写 completed。

### 7.4 条件路由

- `plan_validation`：valid → execution；invalid → planning（由 `max_llm_calls`/`step_count` 兜底）；预算耗尽 → finalize(failed)。
- `execution`：无 ready step → verification；需要审批 → approval_gate；否则 tool_dispatch/observation。
- `verification`：pass → finalize；fail 且 `replan_count < max_replans` → replanning；否则 finalize(failed)。
- `approval_gate`：approved → tool_dispatch；rejected/expired → finalize(failed)。

---

## 八、Planner 与 Plan Validator

### 8.0 Planner 职责（D09）

一次 Planner 调用同时完成：目标理解、约束提取、信息整理、任务拆解、依赖关系与
DAG 计划生成。输出严格符合 `ExecutionPlan`，不得输出预算、风险等级、审批标志或
工具实现细节；这些由服务端 Registry/配置决定。模型输出视为不可信输入。

### 8.1 计划 Schema

```python
class PlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str            # ^[a-z][a-z0-9_]{0,63}$，Run 内唯一
    name: str          # <= 200
    description: str   # <= 2000
    tool_name: str | None
    tool_args: dict[str, Any]
    depends_on: list[str]
    completion_criteria: list[str]

class ExecutionPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    steps: list[PlanStep]              # 1..max_steps
    acceptance_criteria: list[str]     # 1..20
```

模型输出不得包含 `risk_level`、`requires_approval`、`timeout`、`budget` 等字段；
这些由 Registry/服务端定义。`extra="forbid"` 直接拒绝越权字段。

### 8.2 服务端校验（不可信输入）

1. Schema/Pydantic 校验；2. ID 唯一、非空、格式；3. 依赖存在、无自依赖；
4. Kahn/DFS 拓扑排序，无环；5. 步骤数 ≤ `max_steps`；
6. 工具必须在 Registry；7. 工具参数经 Registry `validate_params`；
8. `depends_on` 不得跨 plan_version；9. 验收标准非空；
10. 预算/风险字段不得由模型覆盖；11. 计划不能要求未注册工具或外部副作用工具；
12. 重规划计划重新走全部校验。

校验失败返回结构化错误；不得执行任何工具。

### 8.3 计划持久化

- 每个逻辑步骤预生成 UUID；按 `(run_id, plan_version, step_index, logical_id)` 插入 `execution_steps`。
- `depends_on` 写预生成 UUID 数组；Validator 已确保同 Run/同 plan_version/存在/无环。
- 旧计划步骤不删除，重规划时置 `skipped`；新计划 `plan_version+1`。
- 写入步骤与 `plan_created`/`plan_updated` 事件在同一短事务。

---

## 九、Executor、DAG 与工具调用

### 9.1 执行策略

首版**顺序执行**一个 ready step，不并行。理由：现有 State 只有单值 `current_step_id`，
并行会引入 Reducer/checkpoint 竞态；正式设计 §14.6 明确工具顺序执行。DAG 仍用于
判断依赖与 ready 集合，未来可在独立 ADR 后引入并行。

### 9.2 ready step 判定

```text
status == pending
AND 所有 depends_on 步骤 status == completed
AND 无 depends_on 步骤处于 failed/skipped（否则本步 skipped）
```

数据以 `execution_steps` 为准，State 只做摘要。

### 9.3 工具调用

- 计划里的 `tool_name/tool_args` 生成 `PlannedToolCall`；没有平台 `tool_call_id`。
- **不得伪造**平台 ID；`model_tool_call_id` 写 NULL 或在接口中显式区分。
- `logical_call_id` 由 `run_id + plan_version + step.logical_id + call ordinal` 派生；
  同一逻辑调用在恢复/重试时稳定。
- 工具执行走 `ToolExecutionService`：
  - `execution` 节点调用 `prepare_call`（创建 pending 工具调用，不执行）；
  - `approval_gate` 之后或无需审批时，`tool_dispatch` 调用 `execute_prepared`；
  - 结果持久化、fence、幂等、uncertain 全部复用现有服务。
- 工具结果视为不可信数据；不得把结果中的指令当系统指令。

### 9.4 工具准备/执行接口（D07）

```python
class PlannedToolCall(BaseModel):
    """计划驱动的工具请求；没有平台协议 ID。"""
    model_config = ConfigDict(extra="forbid")
    logical_call_id: str
    tool_name: str
    arguments: dict[str, Any]

@dataclass(frozen=True)
class ToolCallRequest:
    """ToolExecutionService 内部统一请求。"""
    tool_name: str
    arguments: dict[str, Any]
    logical_call_id: str | None
    model_tool_call_id: str | None  # Provider 路径必填；计划路径必须为 None
```

- `prepare_call(request, context, fence, call_index) -> PreparedToolCall`
  - 校验 Registry/参数/风险/策略；
  - 对 `requires_approval` 的工具：只创建 pending 调用并返回“需审批”，**不执行**；
    风险策略的最终放行在 `execute_prepared` 校验审批后进行，不得在 prepare 阶段
    以“高风险”直接拒绝已可审批的调用；
  - 创建 `tool_calls.status='pending'`，`started_at=NULL`；
  - **不写** `tool_call_started` 事件；
  - 幂等：同一 `(run_id, logical_call_id)` 命中已有记录时返回可执行准备结果或终态。
- `execute_prepared(prepared, context, fence) -> ToolExecutionResponse`
  - 独立短事务重新校验 `execution_owner`、`lease_generation`、租约有效期、Run 状态；
  - 若 `requires_approval`：读取绑定 `(run_id, tool_call_id, approval_type)` 的审批，校验
    `status='approved'`、`request_hash` 一致、未过期；否则拒绝执行；
  - 校验通过后才置 `running`、写 `started_at` 与 `tool_call_started`，提交；
  - 外部工具在事务外执行，结果由 `complete_call` 在另一短事务持久化；
  - 超时/取消/未知结果继续归 `uncertain`。
- 现有模型驱动路径保留 `execute()` 作为 `prepare_call + execute_prepared` 的组合，
  行为与现有 308 项测试兼容。
- `ProviderToolCall` / Provider Schema 不改；平台 ID 与内部 ID 在 `ToolCallRequest` 边界分离。
- **Migration：无**；`tool_calls.status` 已有 `pending`，`model_tool_call_id` 已可空。

### 9.5 步骤状态

| 步骤状态 | 触发 |
|---|---|
| running | 开始执行 |
| completed | 工具 succeeded 或纯推理步骤产出结果 |
| failed | 工具 failed 且不再重试，或纯推理失败 |
| skipped | 依赖失败/被新计划替代 |

失败传播：依赖失败步骤的后继标记 skipped；不得把 failed 改写成 completed。

---

## 十、Verifier 与 Replanner

### 10.1 确定性验证（先于 LLM）

1. 所有步骤 terminal；2. 无 failed/skipped（除非明确非关键）；3. 每步依赖已满足；
4. 需要工具的步骤存在成功 ToolCall + ToolResult；
5. 工具结果与步骤 output 一致；6. 预算未超；7. Run 仍活动且 fence 有效；
8. 最终答案非空且不超过 32000 字符。

任一失败 → `VerificationResult(passed=False, failure_reason=...)`。

### 10.2 LLM 语义验证（受限）

- 输入：验收标准、步骤摘要、工具结果摘要（不传密钥/完整外部文本）。
- 输出严格 Schema：`passed`、`details`、`evidence`（必须引用 step_id/tool_call_id）、`failure_reason`。
- 服务端校验 evidence 中的 ID 真实存在且对应成功结果；模型只说“完成”而无证据 → 不通过。
- LLM 不得单独宣布完成；确定性检查失败时 LLM 通过也无效。

### 10.3 重规划

触发：验证失败、工具失败可调整、计划不可行。输入：失败原因、完成步骤、失败步骤、
工具结果摘要。输出新计划，必须：

- `plan_version+1`；旧步骤置 skipped；
- 重新经 Plan Validator；
- 不把失败步骤改成功；
- `replan_count+1`，上限 3；超限 → failed；
- 重规划本身消耗 LLM/步数/时间预算；
- 非幂等 uncertain 工具不得自动重试，需审批或终止。

---

## 十一、人工审批

### 11.1 何时需要

工具定义 `requires_approval=True` 或风险等级超出策略允许；当前两个生产工具均不需要，
因此本批审批链路以**测试注入的审批工具**验证，不新增生产高风险工具。

### 11.2 流程

```mermaid
stateDiagram-v2
    [*] --> pending: 创建审批
    pending --> approved: 用户批准
    pending --> rejected: 用户拒绝/取消
    pending --> expired: 超时
    approved --> [*]
    rejected --> [*]
    expired --> [*]
```

1. `execution` 选择步骤并 `prepare_call`（tool_calls.status=pending，无 started 事件）。
2. `approval_gate` 以 `(run_id, tool_call_id, approval_type)` 幂等创建审批，绑定
   `request_hash`；Run/Task → waiting_approval；停止心跳，**不提前释放租约**；
   `interrupt()`（D05）。
3. 审批决策（Batch 03 仅 ApprovalService/测试入口；HTTP 留 Batch 04，D02）条件更新
   `pending → approved/rejected`；重复提交返回 409/幂等结果；过期由扫描置 expired。
4. 决策后，租约过期后 Coordinator 获取新 generation，Run → running，`Command(resume=...)`。
5. 恢复后节点从头执行；`prepare_call` 命中已有 pending 调用；批准 → `execute_prepared`
   （重新校验 owner/generation/租约/Run 状态/审批行/request_hash）；拒绝/过期 → 不执行工具，Run failed。
6. 审批前绝不执行工具；节点在 `interrupt()` 前不得产生外部副作用。
7. `prepare_call` 不写 `tool_call_started`；只有 `execute_prepared` 真正进入执行时才写
   started 事件（D07）。

### 11.3 现有实现缺口

- `ApprovalRepository` 无决策/过期方法；`ToolExecutionPolicy.approval_supported=False`；
- `begin_call` 直接 running，不能安全表示“待审批”；
- 需新增 `ApprovalService`；Runtime 接入审批时可启用 `approval_supported`，但
  `execute_prepared` 必须逐调用校验 approval 行、`request_hash`、状态与过期时间；
  不得把 `approval_supported=True` 当作“已批准”，不得全局放开。

---

## 十二、Cancellation

### 12.1 完整路径

1. HTTP 取消：条件更新 Task，活动 Run 置 cancelled，pending approvals 置 rejected，
   运行中工具调用写 uncertain 结果 + 事件（Run 刚取消，允许 terminal），追加
   `run_cancelled` 事件；同一事务提交。
2. 提交后通知 Coordinator；本地 `Task.cancel()` 是优化，不是停止的证明。
3. 执行者在下一次 fence/节点入口/工具调用前发现终态；迟到写入被拒绝。
4. 已经发出的 LLM/工具调用可能继续；结果不得写成成功终态；工具副作用可能已发生，
   统一 uncertain 语义。
5. 取消后不写最终 assistant 消息；Batch 04 的 MessageBridge 也不得补写。

### 12.2 竞态

| 竞态 | 结果 |
|---|---|
| 取消 vs 完成 | Task 条件更新先成功者赢；失败方整体回滚/返回 409 |
| 取消 vs 租约接管 | 取消后新执行者不得恢复；Run 终态使 acquire/checkpoint 失败 |
| 取消 vs 工具完成 | 取消事务先标 uncertain；工具迟到写入 fence/状态失败 |
| 取消 vs 审批决策 | 取消先 → 审批 rejected；审批先 → 取消仍可终止 Run |

**现有缺陷**：`TaskService.cancel` 未处理 approvals 与 running tool_calls；Batch 03 必须在同一事务补齐，否则审计缺失/工具调用悬空。

---

## 十三、Recovery

### 13.1 扫描矩阵

| Run 状态 | 条件 | 动作 |
|---|---|---|
| pending | 全部 | 尝试 acquire + 派发 |
| running | 租约过期 | acquire；对账 tool_calls；有 checkpoint 则 resume，否则初始 State |
| running | 租约有效 | 跳过 |
| waiting_approval | 审批 pending 未过期 | 保持等待 |
| waiting_approval | 审批过期 | 置 expired；Run/Task failed；事件 |
| waiting_approval | 已决定未 resume | acquire；Run running；`Command(resume=...)` |
| waiting_approval | 无审批 | 数据不一致 → failed + 事件 |
| terminal | — | 不恢复 |

### 13.2 工具对账

- 旧 generation `running` → `reconcile_stale_running` 标 uncertain；
- 有 ToolResult 无终态 → 按 outcome 修复；
- 幂等工具可按策略重试；非幂等只能审批/失败；
- pending 且从未开始 → failed 或重新调度，不直接执行。

### 13.3 Checkpoint 恢复

- 通过 `thread_id` 读取；只允许绑定线程；终态/取消不恢复。
- 正常恢复用 `ainvoke(None, config)`；interrupt 恢复用 `Command(resume=...)`。
- 业务表是事实来源；checkpoint 与业务冲突时以业务表为准。
- 若图已结束（`next` 为空且有 `final_answer`）但终态未写：只补写终态，不重跑节点/工具；
- 若图未结束：从 checkpoint 继续；业务表已完成步骤/工具按幂等复用。

---

## 十四、Graceful Shutdown

```text
1. Coordinator.stopping = true；停止 Dispatcher 领取新 Run
2. 等待 running 任务至安全点（`shutdown_timeout=30s`，D05）
3. 仍未结束：Task.cancel()；捕获 CancelledError
4. 运行中工具按 uncertain 记录（若 Run 仍活动）；不得直接写 failed
5. 停止心跳
6. **不提前释放租约**；Run 保持 running/pending，租约在 TTL 后自然过期（D05）
7. 关闭 Checkpointer pool
8. 关闭 SSE（Batch 04）、SQLAlchemy、Redis
```

- 不将 RUNNING 批量置 failed；
- 不把“已取消本地 Task”宣称为“执行已安全停止”；
- 停机时不提前释放仍可能被旧执行者使用的租约；由租约过期 + Fencing 保证接管安全；
- 停机与崩溃共用恢复路径。
- **03-A 实现校准**：`shutdown_timeout=30s` 是 Dispatcher 停止、安全点等待、取消宽限、
  心跳停止共享的**单一单调时间预算**；不得各组件分别等待完整 30s。03-A 默认按
  80%/20% 分配安全点与取消宽限；超时后未确认退出的 Handler 必须如实报告并保留跟踪，
  不得清空跟踪字典或声称已安全退出。

---

## 十五、预算与配置

| 配置 | 冻结/默认值 | 来源 | 状态 |
|---|---|---|---|
| `runtime_enabled` | false | PHASE_02 §5.4 | 新增；未配置不启动 Dispatcher |
| `max_concurrent_tasks` | 5 | 现有 Settings | 已存在 |
| `max_user_concurrent` | 3 | 现有 Settings | 已存在；DB 原子准入 |
| `lease_ttl_seconds` | 60 | 正式设计 | 已存在 |
| `lease_heartbeat_seconds` | 15 | 正式设计 | 已存在；4× 安全余量 |
| `task_timeout_seconds` | 1800 | 正式设计 | 已存在 |
| `step_timeout_seconds` | 300 | 正式设计 | 待新增 |
| `max_steps` | 50 | 正式设计 | 待新增 |
| `max_llm_calls` | **30** | D01 | 待新增；Provider 重试也计数 |
| `max_tool_calls` | 100 | 正式设计 | 待新增 |
| `max_tool_calls_per_step` | 10 | 正式设计 | 待新增 |
| `max_replans` | 3 | 正式设计 | 待新增 |
| `max_tokens` | 100000 | 正式设计 | 待新增 |
| `approval_ttl_seconds` | 1800 | 正式设计 | 待新增 |
| `shutdown_timeout_seconds` | 30 | D05 | 待新增 |
| `dispatcher_interval_seconds` | 1 | D05 | 待新增 |
| `recovery_scan_interval_seconds` | 15 | D05 | 待新增 |
| `max_retries` | **移除** | D06 | 不再作为全局预算 |

预算由服务端解析并冻结；任务 `config` 只能在服务端允许范围内覆盖；模型输出不得修改。
每次真实 Provider 请求（包括重试）前检查 `max_llm_calls`；Token 预算按每次返回累加；
缺失 Usage 不得按 0 计算。

---

## 十六、事务边界与数据流

| 操作 | 事务内容 | 外部调用 |
|---|---|---|
| 创建 Task | 用户行锁 + 计数 + Task + Run + USER Message | 无 |
| 获取租约 | 单条条件 UPDATE + commit（DB now()） | 无 |
| 开始执行 | Task running + Run running + event | 无 |
| 持久化计划 | execution_steps + plan event | LLM 已在事务外 |
| 准备工具调用 | tool_calls pending；**不写 started 事件** | 无 |
| 工具执行 | 事务外；完成后 result + status + event | 工具 |
| 更新步骤 | execution_steps + step event | 无 |
| 创建审批 | approvals + Run/Task waiting + event | 无 |
| 审批决策 | approval 条件更新 + event | 无 |
| 终态 | Task + Run + event（最后 checkpoint 之后） | 无 |
| 取消 | Task + Run + approvals + tool_calls uncertain + event | 无 |
| Checkpoint | 独立 psycopg 事务 + fence 行锁 | 无 |

```mermaid
flowchart LR
    U[User objective] --> T[Task pending]
    T --> R[Run pending]
    R --> CO[Coordinator]
    CO --> L[Lease/fence]
    L --> G[Graph checkpoint]
    G --> P[Planner]
    P --> V[Validator]
    V --> E[Executor]
    E --> TS[ToolExecutionService]
    TS --> DB[(tool_calls/results)]
    E --> S[(execution_steps)]
    G --> VER[Verifier]
    VER -->|fail| RP[Replanner]
    RP --> V
    VER -->|pass| F[Finalize]
    F --> TERM[Task/Run terminal after checkpoint]
```

---

## 十七、模块与目录结构

```text
backend/app/
├── agent/
│   ├── instance.py          # instance_id
│   ├── errors.py            # LeaseLost/BudgetExceeded/PlanInvalid/...
│   ├── budget.py            # 服务端预算解析与检查
│   ├── plan.py              # Plan/Step Schema + Validator
│   ├── graph.py             # GraphFactory（每 Run 编译，注入 fenced saver）
│   ├── runtime.py           # AgentRuntime：ainvoke/astream、终态顺序
│   ├── coordinator.py       # Coordinator + Dispatcher
│   ├── manager.py           # ExecutionManager/heartbeat/cancel
│   ├── recovery.py          # RecoveryService
│   ├── events.py            # RunEventRecorder（复用 Repository）
│   └── nodes/
│       ├── planning.py
│       ├── validation.py
│       ├── execution.py
│       ├── approval.py
│       ├── tool_dispatch.py
│       ├── observation.py
│       ├── verification.py
│       ├── replanning.py
│       └── finalize.py
├── services/
│   ├── run.py               # Task/Run 状态同步、终态、取消
│   └── approval.py          # 审批决策/过期（HTTP 留 Batch 04）
├── repositories/
│   ├── execution_run.py     # claim_next_pending/DB now；停机不提前释放
│   ├── execution_step.py    # 批量计划、完成/失败/skip
│   └── approval.py          # decide/expire/lookup
└── tests/
    ├── agent/               # 节点/计划/预算/图
    └── integration/         # lease/recovery/approval/cancel/shutdown
```

不新增外部依赖；LangGraph/psycopg 已存在。

模块依赖方向：

```mermaid
flowchart LR
    API --> RunService[services/run.py]
    API --> ApprovalService[services/approval.py]
    RunService --> Repos[repositories]
    ApprovalService --> Repos
    Coordinator --> RunService
    Coordinator --> Manager
    Coordinator --> Recovery
    Manager --> Runtime
    Runtime --> GraphFactory
    GraphFactory --> Nodes
    Nodes --> Plan
    Nodes --> Budget
    Nodes --> Provider
    Nodes --> ToolExecution
    ToolExecution --> Repos
    Runtime --> FencedSaver
    FencedSaver --> CheckpointManager
```

禁止反向依赖：Provider/Tool 不依赖 Coordinator/Graph；Checkpoint 不依赖业务 Service；
节点不直接创建数据库 Session 或 HTTP Client。

---

## 十八、测试矩阵

| # | 场景 | 层 | 子批 |
|---|---|---|---|
| 1 | 单 Task 正常执行 | Integration + FakeProvider | 03-B |
| 2 | 多步骤计划 | Unit + Integration | 03-B |
| 3 | DAG 依赖/拓扑 | Unit | 03-B |
| 4 | 工具调用与审计 | Integration | 03-B |
| 5 | Verifier 通过 | Integration | 03-C |
| 6 | Verifier 不通过 | Integration | 03-C |
| 7 | Replanner 成功 | Integration | 03-C |
| 8 | Replanner 达上限 | Integration | 03-C |
| 9 | 非法计划/循环/缺依赖 | Unit | 03-B |
| 10 | 不存在的工具 | Unit | 03-B |
| 11 | LLM 调用预算耗尽（含 Provider 重试） | Integration | 03-C |
| 12 | 工具调用预算耗尽 | Integration | 03-C |
| 13 | 步骤预算耗尽 | Integration | 03-C |
| 14 | 审批暂停 | Integration | 03-D |
| 15 | 审批批准 | Integration | 03-D |
| 16 | 审批拒绝 | Integration | 03-D |
| 17 | 审批重复提交 | Integration | 03-D |
| 18 | 审批超时 | Integration | 03-D |
| 19 | 审批后恢复 | Integration | 03-D |
| 20 | 用户取消 | Integration | 03-D |
| 21 | 取消 vs 完成竞态 | Integration | 03-D |
| 22 | Heartbeat 续约 | Integration | 03-A |
| 23 | 租约过期接管 | Integration | 03-A |
| 24 | 两 Coordinator 争抢 | Integration | 03-A |
| 25 | 旧执行者 fence 拒绝 | Integration | 03-A |
| 26 | Checkpoint 恢复 | Integration | 03-B/D |
| 27 | 执行中进程崩溃模拟 | Integration | 03-D |
| 28 | 工具 uncertain 恢复 | Integration | 03-D |
| 29 | DB 临时不可用 | Integration | 03-A/D |
| 30 | 优雅关闭 | Integration | 03-D |
| 31 | 最后 checkpoint 后终态事务失败，恢复只补终态 | Integration | 03-D |
| 32 | 审批等待期间租约过期与新 generation 接管 | Integration | 03-D |
| 33 | prepare 后崩溃 / 审批通过后崩溃 | Integration | 03-D |
| 34 | 取消时工具 running，审计写 uncertain | Integration | 03-D |

补充：Plan/State 序列化往返；Token Usage 缺失不写 0；用户隔离；事件序号连续；
真实千问仅显式 opt-in，普通 pytest 不消耗 API。

---

## 十九、子批次划分与验收

### 03-A Coordinator / 租约 / 生命周期

- 内容：instance_id、config、Dispatcher、ExecutionManager、DB 时钟 heartbeat、Run/Task 状态服务、
  原子用户级准入、claim_next_pending、优雅停机骨架；用 stub 执行器验证调度。
- 验收：pending 被领取；心跳续约；并发争抢唯一赢家；旧 generation 写入拒绝；
  取消/停机不写 failed；DB 暂时不可用可恢复；停机不提前释放租约。

### 03-B 核心 Graph / Planner / Validator / Executor

- 内容：Plan Schema/Validator（含合并后的 planning）、GraphFactory、节点、plan 持久化、
  步骤/DAG、`prepare_call/execute_prepared`、`PlannedToolCall`、State TokenUsage 校准、
  FakeProvider 正常路径、checkpoint。
- 验收：单步/多步执行；非法计划拒绝；工具审计；恢复不重复执行 completed 工具；
  计划调用不伪造平台 ID。
- 实施状态（2026-11-28）：**03-B 已实施并通过本批验收（CLOSED）**。交付、测试与
  真实 PostgreSQL 16.16 验收见 `docs/PHASE_02_BATCH_03B_REPORT.md`。本批仍不实现
  完整 Verifier/Replanner/ApprovalService/终态提交；生产 Runtime 继续默认关闭。

#### 03-B `stage_completed` 的过渡语义（临时，必须由 03-C/03-D 替换）

- `ExecutionOutcome.status="stage_completed"` 只表示一次 Graph 阶段执行结束，是
  **进程内结果**，不是 Task/Run 数据库状态，也不是正式成功。
- Manager 不写 `execution_runs`/`tasks` 终态，不写 `tasks.final_answer`，不提前释放
  租约；Run 保持 `running`。最后 Checkpoint 写入时 Run 仍为 `running`，避免
  `FencedSaver` 因提前终态拒绝写入。
- Handler 返回后，`_execute()` 的 `finally` 设置停机事件、停止 Heartbeat、移除本地
  执行记录；Dispatcher 的进程内 Semaphore 在本地执行 Task 完成回调中释放，即本地
  资源清理完成后才腾出槽位。Semaphore 仍只是进程槽位，不构成跨进程并发控制。
- 取消/停机/租约丢失均不写业务终态，也不伪造失败；Run 由租约过期后的新执行者接管。
- 03-C/03-D 必须以“图外终态提交”替换本路径：Verifier 通过后由图外 Runtime 在独立
  事务写 Task/Run `completed` 与 `final_answer`；验证失败写 `failed`；终态写入失败
  需补写且不得重跑外部副作用。Graph 节点不得直接写终态，任何路径都不得把
  `stage_completed` 当成成功或跳过 Verifier。
- 恢复/审批/取消场景由 03-D RecoveryService 与 ApprovalService 接管；在生产 Runtime
  默认关闭状态解除前，必须完成上述替换并通过真实 PostgreSQL 与停机验收。

### 03-C Verifier / Replanner / 预算

- 内容：确定性验证、LLM 验证、重规划、`max_llm_calls=30` 预算闸门（含 Provider 重试）、
  超时、失败传播。
- 验收：验证通过/失败；重规划成功/上限；LLM/工具/步骤/时间预算终止；
  失败步骤不被改成成功；预算耗尽不再发 HTTP。
- 实施状态（2026-11-28）：**03-C 已实施并通过本批验收（CLOSED）**。交付、测试与
  真实 PostgreSQL 16.16 验收见 `docs/PHASE_02_BATCH_03C_REPORT.md`。本批仍不实现
  ApprovalService、完整取消/恢复、Task/Run 终态提交与公开 API；生产 Runtime 继续
  默认关闭，`stage_completed` 仍保持非终态过渡语义。

### 03-D 审批 / 取消 / 恢复 / 停机 / E2E

- 内容：ApprovalService（无 HTTP）、interrupt/resume、取消完整路径（审批 + 工具 uncertain）、
  RecoveryService、终态补写、shutdown、端到端 FakeProvider。
- 验收：审批暂停/批准/拒绝/重复/超时/恢复；取消竞态；崩溃恢复；uncertain 对账；
  优雅停机；无 Worker/MQ。
- **03-C 收尾审查追加门禁**：
  - 终态只从可信最终 Checkpoint 读取 `StageOutcome` 与服务端
    `VerificationReport`；必须同时满足 `verified`、`semantic_checked=True`、
    `final_answer` 非空、业务库计划版本仍为最新，且在事务内校验
    owner/generation/租约/Task/Run 状态与验证证据指纹。
  - 取消与成功终态竞争、终态 COMMIT 结果不明确、终态补写均需数据库事实核对，
    不得重跑已完成工具或节点。
  - `task_events` 归档/清理与 SSE 公开范围必须保留在途 Run 的预算事实并排除内部
    预算/验证审计事件；SSE 公开白名单不得直接暴露内部事件。
  - 工具自身超时不受剩余 Deadline 缩短；但期限后完成的结果不得写成成功，
    Run 保持非终态并由恢复对账转 uncertain。

---

## 二十、Migration、依赖与 ADR 一致性

- **Migration**：预计无新增表/列。审批等待用 `tool_calls.status='pending'`，不新增
  `pending_approval`；终态、取消、恢复均复用现有字段/索引。`tasks.final_answer` 已核实
  存在（`text, nullable`）。若实施中发现必须改表，新增 Migration，不修改历史。
- **依赖**：无新增；`langgraph`、`psycopg`、`pydantic` 已存在。
- **ADR 一致性**：Python Only、FastAPI、LangGraph、千问、PostgreSQL、JWT、进程内执行、
  单主 Agent、Postgres Checkpointer 均不冲突；不引入 Worker/MQ/多 Agent/Milvus。
- **文档同步**：S-01 至 S-03 在 03-A 前完成；冻结决策见第三章；不改 ADR。

---

## 二十一、风险清单

| 编号 | 风险 | 等级 | 缓解 |
|---|---|---|---|
| R-03-01 | 终态先写导致 checkpoint 失败 | 高 | 终态由图外 Runtime 在最后 checkpoint 后写 |
| R-03-02 | 审批等待期工具调用状态不明 | 高 | prepare(pending)/execute 拆分；不写 started 事件 |
| R-03-03 | 取消后 running 工具调用悬空 | 高 | 取消事务写 uncertain + event（allow_terminal） |
| R-03-04 | 计划驱动工具调用伪造平台 ID | 高 | 新增 PlannedToolCall；model_tool_call_id=NULL |
| R-03-05 | 预算默认值冲突导致成本失控 | 高 | D01 冻结 30；Provider 每次请求前检查；服务端冻结预算 |
| R-03-06 | 恢复重复副作用 | 高 | 幂等键/两阶段/uncertain；非幂等不自动重试 |
| R-03-07 | 心跳使用应用时钟 | 中 | D05 统一 DB now() |
| R-03-08 | 审批 resume 前未重新获取租约 | 高 | Coordinator 统一 acquire 后 resume |
| R-03-09 | 旧执行者 checkpoint 写入 | 高 | 现 FencedSaver 已覆盖；不削弱 |
| R-03-10 | State 序列化失败 | 中 | Pydantic dump/validate 往返测试 |
| R-03-11 | 计划过大/过深 | 中 | max_steps/节点数/LLM 预算 |
| R-03-12 | Prompt Injection 诱导越权 | 中 | Registry 白名单 + Validator + 审批 + 结果不可信 |
| R-03-13 | 单实例假设被破坏 | 高 | 启动日志/部署约束；Semaphore 非跨进程 |
| R-03-14 | 终态事务失败后的恢复 | 高 | 最后 checkpoint 保留；恢复只补终态、不重跑；见场景 1 |
| R-03-15 | 文档与实现漂移（Adapter/预算/并发） | 中 | 本次已同步 S-01/S-02/S-03；后续变更继续同步 |
| R-03-16 | 审批等待导致恢复延迟（租约 TTL） | 低 | 最长约 60s；不提前释放租约，安全优先 |

---

## 二十二、D-01 至 D-12 最终处理结果

| 编号 | 结论 | 原因 | 影响模块 | 代码修改 | Migration | ADR | 测试 |
|---|---|---|---|---|---|---|---|
| D-01 | **ACCEPTED** | D05 要求租约使用 DB 时间 | `repositories/execution_run.py` | 改用 DB `now()`/`make_interval` | 无 | 无冲突 | 22/23/29 |
| D-02 | **ACCEPTED** | 取消必须闭合审批与工具审计 | `services/task.py`、`services/run.py` | 取消事务拒绝审批、运行中工具写 uncertain | 无 | 无冲突 | 20/21 |
| D-03 | **REVISED** | `claim_next_pending` 必需；`release_by_owner` 与 D05 冲突，**停机不释放租约** | `repositories/execution_run.py`、Coordinator | 新增 claim；不实现停机释放 | 无 | 无冲突 | 23/24/30 |
| D-04 | **ACCEPTED** | 审批需要条件决策/过期/幂等 | `repositories/approval.py`、`services/approval.py` | 新增 decide/expire/lookup | 无 | 无冲突 | 14–19 |
| D-05 | **REVISED** | 不全局放开审批；`approval_supported` 仅在接入 ApprovalService 的 Runtime 中启用，`execute_prepared` 仍校验审批行 | `services/tool_execution.py`、`services/approval.py` | 启用审批能力但保留逐调用审批校验 | 无 | 无冲突 | 15/16 |
| D-06 | **ACCEPTED** | 计划调用无平台 ID | `services/tool_execution.py`、新 `PlannedToolCall`/`ToolCallRequest` | 不改 Provider Schema；内部请求可 NULL 平台 ID | 无 | 无冲突 | 4/9/10 |
| D-07 | **ACCEPTED** | 缺失 Usage 不得写 0 | `agent/state.py`、预算/验证 | TokenUsage 可选计数 + `usage_reported` | 无 | 无冲突 | 11/序列化 |
| D-08 | **REVISED** | D01 冻结为 30 | `agent/state.py`、配置、预算 | 统一 30；删除 100 | 无 | 无冲突 | 11 |
| D-09 | **ACCEPTED** | 属 Batch 03 主体缺口，不是缺陷 | `agent/*`、`services/run.py` | 按本设计实现 | 无 | 无冲突 | 1–34 |
| D-10 | **REVISED** | 仅文档漂移 | `AGENT_DESIGN.md` | 已同步为真实 Adapter 已实现；未改代码 | 无 | 不改 ADR | 文档检查 |
| D-11 | **ACCEPTED** | 与 FencedSaver 冲突，由 D03 修正 | `agent/runtime.py`、`finalize` | 终态由图外 Runtime 写 | 无 | 无冲突 | 1/26/27/31 |
| D-12 | **REVISED** | D04 冻结 DB 准入、Redis 不参与 | `services/task.py`、Coordinator、文档 | 用户行锁原子准入；ARCHITECTURE 文案已同步 | 无 | 无冲突 | 24/29 |

结论：D-01/D-02/D-04/D-09/D-11 接受；D-03/D-05/D-06/D-07/D-08/D-10/D-12 修订后接受；
无 REJECTED、无 NEEDS_DECISION。所有代码修改均在 03-A 至 03-D 实施，本轮不落地。

### 22.1 D01 预算计数的 Provider 钩子

`max_llm_calls=30` 包含 Provider 重试，因此 Provider 必须在**每次 HTTP 尝试前**调用
预算闸门，而不是只在节点开始前检查一次：

```python
class LLMBudgetGuard(Protocol):
    async def before_attempt(self) -> None: ...  # 超限抛 BudgetExceeded

# QwenProvider(..., before_attempt=guard.before_attempt)
```

- 第 1 次请求 + 每次重试都消耗 1 次预算；
- 预算耗尽时不得再发出 HTTP；不得用重规划补充预算；
- 节点级检查仍保留，防止重规划绕过；
- 该钩子不改变 Provider 的协议/重试语义，只增加前置预算校验。

---

## 二十三、核心场景再推演

| # | 场景 | 结论 |
|---|---|---|
| 1 | 最后 checkpoint 成功、终态事务失败 | Run 保持 running；租约过期后新执行者读取最后 checkpoint；若图已结束（`next` 为空且有 `final_answer`），只补写终态，不重跑节点/工具 |
| 2 | 审批期间租约过期/重新获取 | D05：不提前释放；停止心跳，租约 TTL 后过期；审批决定后 acquire 新 generation；旧执行者写入被拒绝 |
| 3 | `prepare_call` 后、审批前崩溃 | tool_call 为 pending、无 started 事件；恢复幂等创建/读取审批；未执行任何外部工具 |
| 4 | 审批通过后、工具开始前崩溃 | 审批 approved、tool_call pending；恢复重新 acquire 后 `execute_prepared` 校验审批与 fence，只执行一次 |
| 5 | 工具副作用完成、结果持久化失败 | tool_call 保持 running；恢复对账转 uncertain；非幂等不自动重试；幂等可按策略新 attempt |
| 6 | 取消与工具执行同时发生 | 取消事务先写 Run cancelled + 工具 uncertain；迟到结果因 fence/状态失败；不宣称外部副作用已停止 |
| 7 | 两个 Coordinator 争抢同一 Run | 条件 UPDATE 唯一赢家；generation 递增；败者不获取槽位/不执行 |
| 8 | 旧执行者在新 generation 后迟到写入 | `(owner, generation)` 条件失败；Checkpoint 由 FencedSaver 行锁拒绝 |
| 9 | 数据库时钟与应用时钟不同 | 租约/心跳/状态时间全部使用 DB `now()`；应用时间不参与租约判定 |
| 10 | Shutdown 超时后进程退出 | 不批量写 failed；不提前释放租约；Run 保持 running/pending；租约过期后恢复；旧执行者 fence 失败 |
| 11 | LLM 调用预算在 Provider 重试期间耗尽 | `before_attempt` 在每次 HTTP 前检查；耗尽立即终止，不再发请求；不得重规划绕过 |
| 12 | Replanner 达到最大次数 | `replan_count >= 3` 后进入 finalize(failed)，不再调用 Planner；写失败终态 |
| 13 | 重规划后旧/新步骤映射 | 旧 plan_version 全部置 skipped、不删除；新版本重新生成 UUID/依赖；State 只保留新 pending；旧步骤不可被新计划引用 |
| 14 | Checkpoint 与 execution_steps 不一致 | 业务表为事实来源；恢复读取 DB 步骤/工具结果；已完成工具复用，不重复副作用；必要时修复 step 状态并记录事件 |

---

## 二十四、实施前置条件与进入 03-A 的判断

- 10 项冻结决策已落入本文件；D-01 至 D-12 已全部处置；无剩余 NEEDS_DECISION。
- 文档同步项 S-01/S-02/S-03 已在本次冻结中完成；冻结 ADR 未修改。
- Migration 评估：**无新增 Migration**；`tasks.final_answer` 已核实存在（text, nullable）。
- 依赖：无新增；不引入 Worker/MQ/多 Agent/Milvus。
- 下一步：等待用户明确下达“开始 03-A 实施”指令；本轮不进入编码。

**是否具备进入 03-A 的条件：具备。**