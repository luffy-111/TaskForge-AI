# TaskForge AI — Phase 02 Agent Runtime 实施前技术设计

| 项目 | 内容 |
|---|---|
| 文档版本 | v1.2.0 |
| 状态 | Batch 01、Batch 02 基础实现已完成；真实千问适配等待平台配置确认 |
| 日期 | 2026-11-27 |
| 范围 | Agent Runtime、ExecutionRun、LangGraph + PostgreSQL Checkpointer、千问 Provider、工具调用、进程内调度、恢复、事件与 SSE |
| 本轮性质 | v1.0.0 为设计；v1.1.0 依据 Batch 01 校准原子 fencing/成本/历史数据；v1.2.0 记录 Batch 02 Provider、Tool Registry 与工具执行持久化的实际落地及千问硬门槛 |

---

## 一、文档元信息与阅读约定

### 1.1 输入材料

本设计基于以下材料，而不是仅基于历史实施报告：

1. `docs/` 下八份设计文档（REQUIREMENTS v1.0.0、ARCHITECTURE v1.2.0、DATABASE v1.2.0、AGENT_DESIGN v1.1.0、API v1.2.0、SECURITY v1.2.0、DEVELOPMENT v1.1.0、DECISIONS v1.0.0）。
2. Phase 01 Batch 01/02 的实际代码、Migration、测试与 Git 历史。
3. 2026-11-25 从 PyPI 查询并解包核对的 LangGraph / Checkpointer / psycopg 实际接口（见第九章）。
4. 千问平台的公开资料（仅用于识别“必须由用户确认的配置项”，**不作为项目既定协议**，见第十四章）。

### 1.2 术语

| 术语 | 含义 |
|---|---|
| Task | 用户提交的任务目标，业务实体，`tasks` 表 |
| Run | 一次执行实例，`execution_runs` 表；一个 Task 当前最多一个活动 Run |
| Thread | LangGraph 的状态线程，与 Run 一对一，`execution_runs.thread_id` |
| Checkpoint | LangGraph 持久化的图状态快照，由 Checkpointer 独立管理 |
| Step | 计划中的一个执行步骤，`execution_steps` 表 |
| ToolCall / ToolResult | 工具调用审计与结果，`tool_calls` / `tool_results` 表 |
| Fence | `(execution_owner, lease_generation)` 组成的执行栅栏令牌 |
| Runtime | 本进程内的 Agent 执行子系统，不是独立 Worker |
| 事件 | Run 级、追加式、带连续序号的 `task_events` 记录 |

### 1.3 规范用语

- “必须”表示实施时必须满足的约束；“建议”表示可调整但需记录理由。
- 本文所有代码均为设计示意，不代表已实现。
- 本文不修改任何冻结 ADR。与既有文档的差异在第四章集中列出，实施时按“先更新文档、再写代码”的顺序处理。

---

## 二、范围、目标与非目标

### 2.1 本轮目标

在 Phase 01 已交付的认证、会话、消息、任务与数据库基础上，完成 Agent Runtime 的实施前设计，使后续四个批次可以按明确边界实现：

1. Task → ExecutionRun 的完整生命周期与事务边界。
2. LangGraph State、Graph、节点、Tool Calling 与 Checkpointer 的实际集成方式。
3. 千问 Provider Adapter 的可配置边界与能力校验。
4. 工具调用的持久化、幂等、模糊结果、审批与审计。
5. 单实例、单 Worker、进程内 asyncio 调度和数据库租约/栅栏。
6. PENDING / RUNNING / WAITING_APPROVAL 的恢复、取消与优雅停机。
7. MessageService、Run 事件、SSE 的集成决策。
8. 四个批次的文件、Migration、API、核心类、测试、验收、禁止项与依赖。

### 2.2 非目标

本轮及 Phase 02 首版明确不做：

- 不引入独立 Worker、Kafka、RabbitMQ、Celery、多 Agent、Java。
- 不实现多实例执行协调；`asyncio.Semaphore` 不被描述为跨进程并发控制。
- 不实现 Milvus 长期记忆，不启动 Milvus。
- 不接入 Claude Code、DeepSeek、Kimi 作为产品运行时模型。
- 不实现任意 Python 执行、Shell、文件读写、HTTP 请求工具。
- 不实现任务级事件序号；不把 Task 级事件与 Run 级事件混入同一序号空间。
- 不承诺外部工具副作用 exactly-once；只承诺 at-least-once 调度 + 幂等去重。
- 不修改已冻结 ADR。
- 本轮不写业务代码、不建 Migration、不改数据库、不改 VM。

### 2.3 关键设计决策摘要

| 编号 | 决策 | 结论 |
|---|---|---|
| D-01 | Task 与首个 Run 是否同事务创建 | **是**。同一数据库事务创建 Task + Run，消除“有 Task 无 Run”的崩溃窗口 |
| D-02 | 事件序号作用域 | 仅 Run 级；不引入 Task 级序号，不混用 |
| D-03 | Checkpointer 连接方式 | 独立 `psycopg` `AsyncConnectionPool`，不复用 SQLAlchemy asyncpg Engine；fence 校验与写入在同一连接/事务内完成 |
| D-04 | 是否使用 LangGraph `ToolNode` | 首版**不使用**；使用自定义、可审计的 Tool Execution 节点 |
| D-05 | 工具调用记录位置 | 业务数据库两张表 + 两阶段提交；State 仅保存摘要，不作为审计事实来源 |
| D-06 | 审批实现 | 独立 `approval_gate` 节点 + LangGraph `interrupt()` / `Command(resume=...)`；工具执行在审批之后 |
| D-07 | 并发所有权 | 数据库租约 + `lease_generation` 栅栏是唯一执行所有权依据；Semaphore 仅进程内闸门 |
| D-08 | 千问协议 | 必须由用户提供协议、Base URL、模型与能力；代码不内置默认 URL、不猜测协议 |
| D-09 | 消息集成 | 创建任务时写一条 user 消息；Run 成功终态写一条 assistant 最终消息；中间步骤不写消息 |
| D-10 | 活动 Run 唯一性 | 新增部分唯一索引，活动状态严格为 `pending/running/waiting_approval` |
| D-11 | 未知成本 | `total_cost` 可空 + `cost_status` 枚举；禁止用 0 表示未知 |
| D-12 | 跨表一致性 | 组合外键约束 Run/Step/ToolCall/Approval/Task/User 的归属关系 |
| D-13 | 历史 Task | 不批量补 Run；历史 pending Task 保持安全非执行状态，仅新任务原子创建 Run |
| D-14 | Checkpointer 初始化 | 独立 CLI + advisory lock；普通启动只校验，不执行 DDL |

---

## 三、Git 基线、实际代码盘点与测试基线

### 3.1 Git 基线

开工前检查结果：

| 项 | 实际值 |
|---|---|
| 分支 | `main` |
| HEAD | `89ac023` `feat(api): 新增对话、消息及任务管理功能` |
| 用户提到的 Batch 02 提交 | `3938a11` `feat(api): add conversations, messages and task management` |
| 两个提交的 tree | 均为 `09e295f47f97f41b929b897e60e9ace2c3739376`，内容完全一致 |
| 工作区 | 干净（本轮开始前） |
| 最近提交 | `89ac023`、`ee5f0de`、`4ba6c13`、`7dafcda`、`10c2d46`、`b61eff9`、`e77aab0` |

结论：`3938a11` 与当前 HEAD 指向同一份代码树，差异仅为提交信息（中文/英文，可能经过 amend）。本设计以当前工作区实际内容为准，不把提交号本身作为内容差异。本轮未执行任何破坏性 Git 操作。

### 3.2 实际代码结构（与 Runtime 相关）

| 模块 | 实际状态 | 对 Phase 02 的影响 |
|---|---|---|
| `app/core/config.py` | 已有数据库、Redis、JWT、执行限额（`max_concurrent_tasks=5`、`max_user_concurrent=3`、`task_timeout_seconds=1800`、`lease_ttl_seconds=60`、`lease_heartbeat_seconds=15`） | 需新增 Runtime/Checkpointer/Qwen 配置；现有执行限额可复用 |
| `app/main.py` | lifespan 仅初始化 DB、Redis | 需加入 Checkpointer 池、Coordinator、恢复检查、优雅停机 |
| `app/services/task.py` | 创建任务只建 `tasks` 行；不建 Run、不写事件 | 需在同一事务创建首个 Run |
| `app/repositories/task.py` | 幂等创建、分页、条件取消、执行中计数 | 取消需扩展为同时处理活动 Run 与审批 |
| `app/models/execution_run.py` | 已有 run_number、thread_id、租约字段、`lease_generation`、`last_event_sequence`、`version` | 可复用；需扩展状态转换约束 |
| `app/repositories/execution_run.py` | `acquire_lease` 条件更新并递增 generation；`renew/release/update_status_fenced` | `acquire_lease` 未限制 Run 状态；`update_status_fenced` 未限制合法状态转换；需扩展 |
| `app/repositories/task_event.py` | `append_run_event` 行锁 + 原子序号 + 可选 fence | 可复用；执行路径必须强制传 fence |
| `app/services/message.py` | 写入消息、会话行锁、计数、自动标题 | 可直接被 Runtime 复用；需定义调用时机 |
| `app/api/deps.py` | 每请求 Session，成功后 commit | Runtime 不得复用请求 Session 执行后台任务 |
| `tests/conftest.py` | pgserver 真实 PostgreSQL 16、Alembic 子进程、TRUNCATE | 需加入 Runtime 表与 checkpoint 数据表清理 |
| 数据库 Migration | `9bdda43b6634` 初始、`0002_messages` | 缺 `execution_steps`、`tool_calls`、`tool_results`、`approvals` |
| API | 已实现认证、会话、消息、任务；未实现 runs/events/stream/approvals | Phase 02 按 API.md 实现，不另造接口 |
| 依赖 | 无 `langgraph`、`langchain-core`、`psycopg` | 需在 Batch 01 引入并锁定 |
| 测试 | 79 passed（Batch 01 41 + Batch 02 38） | Phase 02 必须保持全部回归 |

### 3.3 实际代码中的关键约束与缺口

1. `TaskService.create` 创建任务后 `execution_runs` 计数为 0；这是 Batch 02 的明确验收项，Phase 02 将**有意改变**为“同事务创建一个 pending Run”，并同步修改测试。
2. `ExecutionRunRepository.acquire_lease` 只判断 owner/租约过期，不判断 Run 是否处于可执行状态；若 Run 已 cancelled/completed，仍可能被重新占用。必须在条件中限制状态。
3. `update_status_fenced` 只校验 fence，不校验当前状态；旧执行者可能把 cancelled 改回 running。必须加入合法状态转换条件。
4. `TaskEventRepository.append_run_event` 的 fence 是可选的；Runtime 执行路径必须强制要求 fence，只有用户侧取消等非执行写入才允许无 fence，但仍需状态校验。
5. `task_events.run_id` 可空，且 PostgreSQL 的 `UNIQUE(run_id, sequence_number)` 对 NULL 不去重；Phase 02 的事件写入必须保证 `run_id` 非空，不依赖数据库约束。
6. 现有表没有 `execution_steps`、`tool_calls`、`tool_results`、`approvals`，无法落地工具审计、审批与恢复。
7. 现有 `tool_calls` 设计缺少工具能力快照（risk/requires_approval/supports_idempotency）与 `updated_at`，恢复时若 Registry 变化会产生歧义。
8. `execution_steps` 设计缺少稳定的逻辑步骤 ID 与计划版本，跨 Run 幂等键无法稳定计算。
9. `AGENT_DESIGN.md` 8.5 的审批示例只是返回状态，没有真正调用 `interrupt()`；9.1 使用同步 `PostgresSaver`，与 FastAPI 异步运行时不一致。本设计以真实异步 API 为准。
10. `ARCHITECTURE.md` 5.2 通过访问 `Semaphore._value` 做预检，属于私有属性且存在检查-使用竞争；本设计改为由调度循环持有信号量槽位后再派发。
11. `tasks.total_cost` 当前为 `NOT NULL DEFAULT 0`，无法区分“实际为 0”和“未知”；需新增 `cost_status` 并允许 NULL。
12. `tasks` 缺少幂等请求指纹，现有实现同 key 不同请求会静默复用旧任务；需新增 `idempotency_fingerprint`。
13. `messages` 缺少 `task_id` 关联，无法用数据库唯一约束保证一个 Task 只有一条 USER 消息。

---

## 四、与既有设计文档、ADR 的一致性

### 4.1 冻结 ADR 对照

| ADR | 本设计是否遵守 | 说明 |
|---|---|---|
| ADR-001 Python Only | 是 | Runtime 全部 Python |
| ADR-002 FastAPI | 是 | Runtime 运行在 FastAPI 进程生命周期内 |
| ADR-003 LangGraph | 是 | 使用 LangGraph StateGraph + Checkpointer |
| ADR-004 千问运行时 | 是 | 仅实现 Qwen Provider；不接入开发模型 |
| ADR-005 PostgreSQL | 是 | 业务状态、事件、工具审计、Checkpoint 全在 PostgreSQL |
| ADR-006 Milvus | 是 | 本阶段不接入、不启动 |
| ADR-007 Redis | 是 | 不把 Redis 作为执行所有权依据；本阶段 Redis 仅健康检查 |
| ADR-008 JWT | 是 | Runtime 内部不信任客户端 user_id |
| ADR-009 文件存储 | 不涉及 | 首版工具不读写文件 |
| ADR-010 进程内执行 | 是 | 单实例、有界并发、持久化 + 启动恢复；不引入 Worker/MQ |
| ADR-011 单主 Agent | 是 | 单图、单主 Agent、多职责节点；不引入多 Agent |
| ADR-012 Checkpointer | 是 | 使用 LangGraph PostgreSQL Checkpointer；不自研图状态存储 |
| ADR-013 开发/运行时模型隔离 | 是 | 不在 Runtime 中调用 Claude/DeepSeek/Kimi |

**未提出任何 ADR 修改。** 若后续确需 Task 级事件序号或非幂等工具策略，必须单独提 ADR 建议，不能以本文替代。

### 4.2 文档需要同步的差异（实施前处理）

| 文档 | 现状 | 本设计要求 | 建议处理 |
|---|---|---|---|
| `DATABASE.md` 3.7 | `execution_steps` 无 `logical_id`、`plan_version`，唯一约束为 `(run_id, step_index)` | 增加稳定逻辑 ID 与计划版本，唯一约束改为 `(run_id, plan_version, step_index)` / `(run_id, plan_version, logical_id)` | 在 Batch 01 前发布 DATABASE v1.3.0（非 ADR） |
| `DATABASE.md` 3.8 | `tool_calls` 无能力快照、`updated_at`、`lease_generation` | 增加 `risk_level`、`requires_approval`、`supports_idempotency`、`updated_at`、`lease_generation` | 同上 |
| `DATABASE.md` 3.4 | `messages` 无 `task_id`，无法约束 Task 的 USER 消息唯一性 | 增加 `task_id`、组合外键与部分唯一索引 | 同上 |
| `DATABASE.md` 3.5 | `total_cost` 非空默认 0；无成本状态；无幂等指纹 | `total_cost` 可空，新增 `cost_status`、`idempotency_fingerprint`；金额使用 NUMERIC | 同上 |
| `DATABASE.md` 3.6 | 无“每 Task 最多一个活动 Run”约束 | 增加部分唯一索引与恢复索引 | 同上 |
| `DATABASE.md` 3.7–3.10 | 缺逻辑步骤/尝试次数、工具结果历史、审批参数绑定 | 增加 `logical_id/plan_version/attempt_count`、`outcome/attempt_number`、`request_hash` 与组合外键 | 同上 |
| `AGENT_DESIGN.md` 8.5 | 审批示例未使用 `interrupt()` | 使用真实 `interrupt()` / `Command(resume=...)` | Batch 03 前更新示例 |
| `AGENT_DESIGN.md` 9.1 | 同步 `PostgresSaver` | 异步 `AsyncPostgresSaver` + 独立 psycopg 池 | Batch 01 前更新 |
| `AGENT_DESIGN.md` State | `ToolCallRecord.status` 无 `uncertain` | 增加 `uncertain` | 与工具设计同步 |
| `ARCHITECTURE.md` 5.2 | 私有 `Semaphore._value` 预检 | 调度循环持有槽位，禁止私有属性 | Batch 03 前更新 |
| `API.md` | 未列创建会话 40901；未列 Provider 不可用 | 补 40901；新增 50302 定义 | Batch 04 前更新 |
| `DEVELOPMENT.md` | 目录树已有 `agent/`，未细化 runtime 文件 | 按本文 Batch 01–04 文件清单更新 | 随批次更新 |

本轮只创建本文，不修改上述文档；实施时先改文档再改代码，避免接口漂移。

---

## 五、Runtime 总体架构

### 5.1 组件图

```mermaid
flowchart TD
    API[FastAPI API] --> TS[TaskService]
    TS -->|同一事务| T[(tasks)]
    TS -->|同一事务| R[(execution_runs)]
    TS -->|同事务可选| M[(messages)]
    API -->|取消/审批| C[ExecutionCoordinator]

    C --> D[Dispatcher Loop]
    D -->|acquire semaphore slot| EM[ExecutionManager]
    EM -->|acquire DB lease| R
    EM --> RT[AgentRuntime]

    RT --> G[LangGraph StateGraph]
    G --> P[Qwen Provider Adapter]
    G --> TX[Audited Tool Executor]
    TX --> TR[Tool Registry]
    TX --> TC[(tool_calls / tool_results)]

    G --> CP[Fenced AsyncPostgresSaver]
    CP --> CPP[psycopg AsyncConnectionPool]
    CPP --> PG[(PostgreSQL)]

    RT --> ER[RunEventRecorder]
    ER --> TE[(task_events)]
    ER --> SSE[SSE Manager]

    RT --> MB[Message Bridge]
    MB --> MS[MessageService]
    MS --> M

    C --> REC[Recovery Service]
    REC --> R
```

### 5.2 组件职责

| 组件 | 职责 | 不负责 |
|---|---|---|
| `ExecutionCoordinator` | 单例；启动/停止恢复；派发 pending Run；取消；审批恢复；定期清理超时审批 | 不执行图、不持有业务事务 |
| `Dispatcher Loop` | 在进程内按有界并发获取 Run；先拿进程槽位，再拿数据库租约 | 不做跨进程排队；不把内存当所有权 |
| `ExecutionManager` | 管理 `asyncio.Task`、取消跟踪、心跳、超时 | 不做数据库状态决策 |
| `AgentRuntime` | 编译图、初始化 State、调用 `astream`、把节点结果映射为业务事件 | 不直接写 HTTP 响应 |
| `FencedAsyncPostgresSaver` | 包装官方 `AsyncPostgresSaver`；写 checkpoint 前校验 fence | 不修改官方存储格式 |
| `ToolExecutionService` | 工具调用两阶段持久化、幂等、审批前置、超时、模糊结果 | 不实现具体工具 |
| `ToolRegistry` | 白名单、Schema、风险等级、能力声明 | 不执行未注册工具 |
| `QwenProvider` | 协议适配、重试、错误分类、Token 统计 | 不决定业务计划 |
| `RunEventRecorder` | 事务内分配序号、写事件、提交后广播 | 不维护 Task 级序号 |
| `SSE Manager` | 进程内订阅、历史补发、心跳、背压 | 不跨实例广播 |
| `RecoveryService` | 启动扫描、租约接管、Checkpoint 恢复、审批过期 | 不盲目重试非幂等工具 |
| `MessageBridge` | 任务创建消息、最终回答消息 | 不写中间步骤消息 |

### 5.3 单实例边界

首版只允许一个应用实例、一个 Uvicorn worker。原因：

- `asyncio.Semaphore` 只约束当前进程，**不是**跨进程并发控制。
- SSE 订阅表在进程内；跨实例需要额外广播机制，首版不做。
- Dispatcher 循环是进程内循环；进程崩溃后依靠数据库租约过期与启动恢复。
- 部署多个实例会破坏上述假设；必须在部署层禁止（文档与启动检查双重约束）。启动时记录 `execution_mode=single-instance/single-worker`。

### 5.4 启动顺序

```text
1. 加载 Settings 并执行生产配置校验
2. 初始化 SQLAlchemy AsyncEngine / Session
3. 初始化 Redis（仅健康检查）
4. 初始化 Checkpointer psycopg 池（open wait）
5. 只读校验 checkpoint schema；默认不执行 DDL。缺失时启动失败并提示运行 `python -m app.agent.checkpoint_cli setup`；仅显式开启 `TASKFORGE_CHECKPOINT_SETUP_ON_STARTUP=true` 才执行 setup（含 advisory lock）
6. 初始化 ToolRegistry 与 Provider（未配置时标记不可用；Batch 01 不接入）
7. 编译 Graph（注入 Checkpointer、Provider、ToolExecutor）
8. 初始化 ExecutionManager、SSE Manager、Coordinator
9. 执行启动恢复扫描
10. 启动 Dispatcher Loop
11. 对外提供 HTTP 服务
```

任一步失败：关闭已初始化资源，应用启动失败并输出不含密钥的错误。Runtime 未配置（无 Qwen）时是否允许启动，由配置 `runtime_enabled` 决定；测试环境默认关闭，生产环境在启用 Runtime 时必须配置完整。

---

## 六、Task → ExecutionRun 生命周期与事务边界

### 6.1 结论：同一事务创建 Task 与首个 Run

**决策 D-01：`POST /api/v1/tasks` 在同一个数据库事务中创建 Task 与 Run，随后提交；提交成功后再通知 Coordinator 派发。**

理由：

1. 消除“Task 已提交、Run 未创建”的崩溃窗口；恢复逻辑不需要修补孤儿 Task。
2. Run 的 `thread_id` 与 `run_number` 在任务创建时就确定，后续派发、SSE、审计都有稳定标识。
3. 幂等键冲突时，重复请求直接返回已存在 Task 及其活动 Run，不会创建第二个 Run。
4. 事务只做 INSERT，不调用 Provider、不执行工具，事务短，不违反“不在事务中做外部调用”。
5. Runtime 已启用但千问配置不完整时，创建任务直接返回 50302，不写 Task/Run，避免产生永远无法执行的 pending 任务；Runtime 未启用（测试/维护模式）时允许创建 pending Run，由后续启用后的恢复接管。

### 6.2 创建流程

```mermaid
sequenceDiagram
    participant C as Client
    participant API as POST /tasks
    participant TS as TaskService
    participant DB as PostgreSQL
    participant CO as Coordinator

    C->>API: objective, conversation_id?, config?, Idempotency-Key?
    API->>TS: create(payload, key)
    TS->>DB: BEGIN
    TS->>DB: 校验会话归属（如有）
    TS->>DB: 统计执行中任务数（用户级上限 3）
    TS->>DB: INSERT tasks (pending) 或 ON CONFLICT 幂等
    alt 新建
        TS->>DB: INSERT messages (user, objective)（如有关联会话）
        TS->>DB: INSERT execution_runs (run_number=1, thread_id, pending)
    else 幂等命中
        TS->>DB: 读取已存在 Task
        TS->>DB: 若无活动 Run 且 Task 可执行，补建 Run
    end
    TS->>DB: COMMIT
    TS-->>API: task
    API->>CO: notify_task_created(task.id)（提交后、尽力而为）
    API-->>C: 201 {id, objective, status: pending, created_at}
```

### 6.3 Thread ID

```python
run_id = uuid.uuid4()
thread_id = f"tf-{task_id}-{run_id}"  # <= 255，唯一，可追溯，不含用户输入
```

不使用客户端提供的 thread_id；不接受客户端指定 Run。

### 6.4 幂等与并发

- `UNIQUE(user_id, idempotency_key)` 保持现有机制：`ON CONFLICT DO NOTHING` 后读取已有 Task。
- 新增 `tasks.idempotency_fingerprint`（SHA-256）：规范化请求指纹 = hash(objective + conversation_id + 最终 config，键排序、紧凑 JSON)。
  - 同 key 同指纹：返回同一 Task/Run/Message，不新建。
  - 同 key 不同指纹：返回 409/40904，禁止静默复用旧任务。
  - 指纹为 NULL 的历史任务（迁移无法回填的极端情况）：返回 409/40904，要求使用新 key。
  - 不同用户可使用相同 key（唯一约束含 user_id）。
- 活动 Run 唯一性由部分唯一索引保证：

```sql
CREATE UNIQUE INDEX uk_execution_runs_active_task
ON execution_runs (task_id)
WHERE status IN ('pending', 'running', 'waiting_approval');
```

- 补建 Run 使用 `INSERT ... ON CONFLICT DO NOTHING`，然后查询活动 Run；并发请求最多成功一个。
- 已处于 `completed` / `failed` / `cancelled` 的 Task 幂等重放时不创建新 Run。
- **历史 Task 不批量补 Run**：迁移只补成本/指纹语义，不为既有 Task 创建 Run。历史 pending Task 保持 pending 且无 Run 的安全非执行状态；只有迁移后新建的 Task 才在同一事务创建首个 Run。历史 Task 的取消仍可用（无 Run 时只取消 Task，不写 Run 事件）。
- 创建后通知 Coordinator 失败不影响请求成功：Run 已是 `pending`，Dispatcher/恢复会接管。

### 6.5 崩溃窗口

| 窗口 | 结果 | 恢复 |
|---|---|---|
| COMMIT 前崩溃 | Task、消息、Run 都不存在 | 客户端重试 |
| COMMIT 后、通知 Coordinator 前崩溃 | Task + Run 均为 pending | 启动恢复扫描 PENDING |
| 通知后、派发前崩溃 | 同上 | 同上 |
| 派发后、获取租约前崩溃 | Run pending | 同上 |
| 获取租约后、进入图前崩溃 | Run running，租约会在 TTL 后过期 | 启动/周期恢复接管，从初始 State 或 Checkpoint 继续 |
| 图执行中崩溃 | Run running + Checkpoint | 租约过期后接管，从最后一个 checkpoint 恢复 |

### 6.6 与 Batch 02 测试的关系

Batch 02 的测试断言“创建任务后 execution_runs 计数为 0”。Phase 02 将该断言改为“恰好 1 个 pending Run，且 thread_id 非空”；这是有意的语义升级，不是回归。历史测试不得删除，只能按新需求更新并保留覆盖。

---

## 七、Run 状态机、租约、栅栏与取消

### 7.1 状态机

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> running: acquire lease + start
    pending --> cancelled: user cancel
    running --> waiting_approval: approval_gate interrupt
    waiting_approval --> running: approved + resume
    waiting_approval --> failed: rejected / expired
    waiting_approval --> cancelled: user cancel
    running --> completed: verified
    running --> failed: error / timeout / budget
    running --> cancelled: user cancel
    completed --> [*]
    failed --> [*]
    cancelled --> [*]
```

### 7.2 状态转换的数据库条件

所有执行侧状态写入必须同时满足：

```sql
WHERE id = :run_id
  AND execution_owner = :me
  AND lease_generation = :my_generation
  AND status = :expected_from
  AND status IN ('running', 'waiting_approval')
```

活动 Run 状态集合固定为 `pending`、`running`、`waiting_approval`；不存在 `planning/verifying/replanning/cancelling` 等额外状态。

`update_status_fenced` 需要从“只校验 fence”升级为“fence + 期望状态 + 非终态”。返回值 `False` 时必须放弃后续写入，不得重试覆盖。

任务侧状态写入使用条件更新：

```sql
UPDATE tasks
SET status = :to, version = version + 1, ...
WHERE id = :task_id
  AND status = :expected_from
  AND deleted_at IS NULL;
```

Run 与 Task 的状态更新在同一事务内完成；先更新 Task，再更新 Run，最后追加事件。若 Task 条件更新失败（例如已被取消），整个事务回滚，不把 Run 写成 completed。

### 7.3 租约获取

`acquire_lease` 必须增加状态限制：

```sql
UPDATE execution_runs
SET execution_owner = :owner,
    lease_expires_at = now() + :ttl,
    heartbeat_at = now(),
    lease_generation = lease_generation + 1,
    version = version + 1,
    updated_at = now()
WHERE id = :run_id
  AND status IN ('pending', 'running', 'waiting_approval')
  AND (execution_owner IS NULL
       OR lease_expires_at IS NULL
       OR lease_expires_at < now())
RETURNING lease_generation;
```

- 返回新 generation 表示获取成功；返回空表示被其他上下文持有或状态不允许。
- 每次获取递增 generation，旧执行者的所有后续 fenced 写入永久失败。
- 仅靠 `version` 不足以防旧执行者复活；`lease_generation` 是栅栏令牌。

### 7.4 实例标识

```python
instance_id = f"tf-{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"[:100]
```

启动时生成一次，进程内不变；日志与 `execution_owner` 使用同一值。

### 7.5 心跳

- 每 `lease_heartbeat_seconds=15` 秒续约一次，TTL 60 秒。
- 心跳使用独立短事务，不复用图节点的 Session。
- 续约条件：`id + execution_owner + lease_generation`，且状态非终态。
- 续约失败（rowcount=0）说明租约被接管或 Run 已终态：立即取消该 `asyncio.Task`，抛出 `LeaseLostError`；不得继续执行工具。
- 心跳任务与主执行任务分离；主任务结束时必须停止并等待心跳任务退出，避免泄漏。

### 7.6 取消

用户取消 `POST /api/v1/tasks/{id}/cancel` 的语义：

1. 事务内条件更新 `tasks`：`pending/running/waiting_approval → cancelled`，写 `completed_at`、`version+1`。
2. 同一事务条件更新该 Task 的活动 Run：非终态 → `cancelled`，写 `completed_at`、`version+1`。
3. 同一事务将未决 `approvals` 置为 `rejected`，`decision_reason='task cancelled'`。
4. 同一事务追加 `run_cancelled` 事件（Run 级序号，无 fence，但校验 Run 刚被取消）。
5. 提交后通知 Coordinator 取消对应 `asyncio.Task`（尽力而为）。
6. 执行者在下一次 fence 校验、心跳、工具调用前检查到终态，停止执行；迟到的 fenced 写入因状态条件失败。

注意：

- 取消不保证立即中断已经发出的外部调用；正在执行的工具结果可能仍产生副作用。该调用的最终状态按工具语义归类为 completed 或 uncertain，但 Run 保持 cancelled。
- 取消后不再写 assistant 最终消息。
- 已进入终态的取消返回 409/40902，与现有 Batch 02 一致。

### 7.7 并发与所有权不变量

| 不变量 | 保证方式 |
|---|---|
| 同一 Run 同时最多一个执行者 | 条件 UPDATE 获取租约 + generation 递增 |
| 旧执行者不能写状态/事件/工具记录 | 所有执行侧写带 `(owner, generation)` |
| 同一 Task 同时最多一个活动 Run | 部分唯一索引 |
| 用户只能操作自己的 Task/Run/Approval | Repository 查询内嵌 user_id 或 JOIN tasks.user_id |
| 进程槽位不等于数据库所有权 | 先拿槽位、再拿租约；拿不到租约立即释放槽位 |
| 单实例假设 | 部署约束 + 启动日志；Semaphore 不宣称跨进程语义 |

---

## 八、LangGraph State、Graph 与节点设计

### 8.1 State 设计原则

1. State 必须可 JSON/序列化往返；禁止数据库连接、HTTP Client、文件句柄、`asyncio.Task`。
2. Pydantic 业务对象在节点返回前统一 `model_dump(mode="json")`；读取时用 `model_validate()` 还原。
3. 历史记录类字段使用 `add` reducer；当前队列/单值字段使用覆盖 reducer。
4. State 不是审计事实来源；工具调用、步骤、审批以 PostgreSQL 表为准。
5. State 中只保存恢复执行所需的最小上下文，避免 checkpoint 膨胀。

### 8.2 State 示意

```python
class AgentState(TypedDict, total=False):
    task_id: str
    run_id: str
    user_id: str
    thread_id: str

    objective: str
    requirements: list[str]
    acceptance_criteria: list[str]

    plan: dict | None                 # ExecutionPlan.model_dump()
    pending_steps: list[dict]         # 覆盖式，重规划整体替换
    completed_steps: Annotated[list[dict], add]
    current_step_id: str | None
    plan_version: int

    tool_calls: Annotated[list[dict], add]
    tool_results: Annotated[list[dict], add]
    observations: Annotated[list[str], add]

    verification_result: dict | None
    retry_count: int
    replan_count: int
    step_count: int
    llm_call_count: int
    failure_reason: str | None

    approval_request: dict | None
    token_usage: dict
    execution_budget: dict
    final_answer: str | None
    status: str
    next_action: str | None
```

`ToolCallRecord.status` 必须包含 `pending/running/completed/failed/timeout/uncertain`，与数据库 CHECK 一致。

### 8.3 Graph 结构

```mermaid
flowchart TD
    START([START]) --> ANALYSIS[task_analysis]
    ANALYSIS --> PLANNING[planning]
    PLANNING --> VALIDATION[plan_validation]
    VALIDATION -->|valid| EXECUTION[execution]
    VALIDATION -->|invalid| PLANNING
    EXECUTION -->|need approval| APPROVAL[approval_gate]
    APPROVAL -->|approved| EXECUTION
    APPROVAL -->|rejected| FAILED([failed])
    EXECUTION --> OBSERVATION[observation]
    OBSERVATION --> VERIFICATION[verification]
    VERIFICATION -->|pass| COMPLETED([completed])
    VERIFICATION -->|fail & can replan| REPLANNING[replanning]
    REPLANNING --> VALIDATION
    VERIFICATION -->|fail & budget exhausted| FAILED
```

`approval_gate` 在执行工具之前运行；拒绝后进入 failed，不执行工具。

### 8.4 节点职责与持久化

| 节点 | 主要动作 | 业务库写入 | 事件 |
|---|---|---|---|
| `task_analysis` | 调 Provider 提取目标/需求/验收标准；预算检查 | `tasks.acceptance_criteria`（可选） | `plan_created` 仅规划后 |
| `planning` | 调 Provider 生成 DAG；预算检查 | 写 `execution_steps`（新 plan_version） | `plan_created` / `plan_updated` |
| `plan_validation` | 拓扑排序、工具白名单、参数 Schema、依赖完整性 | `execution_steps.status` 不合法则失败 | `plan_validated` |
| `execution` | 选择下一步骤；准备工具调用；预算检查 | 创建 `tool_calls` pending；审批前置 | `tool_call_started` |
| `approval_gate` | 创建审批、`interrupt()` 等待；恢复后读取决定 | `approvals`、Run/Task `waiting_approval` | `approval_requested` |
| `observation` | 解析工具结果、更新步骤 | `tool_results`、`tool_calls` 终态、`execution_steps` | `tool_call_completed/failed`、`step_completed` |
| `verification` | 验证结果；预算检查 | 更新 verification 相关字段 | `step_completed` / `error_occurred` |
| `replanning` | 调 Provider 生成新计划 | 旧步骤标记 skipped；新 plan_version | `plan_updated` |
| 终态处理（图外 Runtime） | `finalize` 只生成答案；Runtime 在最后一次 checkpoint 后写 Task/Run 终态（Batch 03 不写最终消息） | `tasks`、`execution_runs` | `run_completed/failed/cancelled` |

### 8.5 为什么首版不用 ToolNode

LangGraph `ToolNode` 可以直接执行 LangChain Tool，但它不负责：

- 调用前在 `tool_calls` 插入 pending 记录并提交；
- 审批前置与 `interrupt()`；
- `(owner, generation)` 栅栏校验；
- 工具超时后的 `uncertain` 归类；
- 结果与状态在同一事务写入；
- 跨 Run 幂等键查询。

因此首版使用自定义 `tool_execution` 节点。工具接口保持与 LangChain Tool 兼容的 JSON Schema 形态，未来若需要可直接包装，不改变审计层。

### 8.6 节点幂等规则

每个节点入口必须：

1. 检查 Run 状态与 fence；终态/租约丢失立即抛出终止异常。
2. 检查预算（步数、LLM 次数、重规划次数、Token、时间）。
3. 读取业务库中的既成事实：已完成的 `tool_calls` 直接复用结果，不重复执行。
4. 业务写入在返回 State 前完成；若业务写入失败，不返回成功 State。
5. 不使用进程内可变全局状态保存跨节点事实。

### 8.7 审批节点细节

```python
def approval_gate(state: AgentState) -> dict:
    call = load_tool_call(state["pending_tool_call_id"])
    approval = get_or_create_pending_approval(call)  # 幂等：同一 (run_id, tool_call_id) 只有一条
    if approval.status == "pending":
        # interrupt 会抛出 GraphInterrupt；恢复后本节点从头重新执行
        decision = interrupt({
            "approval_id": approval.id,
            "tool_name": call.tool_name,
            "risk_level": call.risk_level,
            "summary": approval.title,
        })
        # 恢复后 decision 为 Command(resume=...) 的值
        return {"approval_request": {**approval.to_dict(), "decision": decision}}
    return {"approval_request": approval.to_dict()}
```

关键：`interrupt()` 恢复时节点会**从头重新执行**，所以 `get_or_create_pending_approval` 必须幂等，且节点内不得执行工具副作用。

---

## 九、PostgreSQL Checkpointer 的真实接口与集成

### 9.1 已核对的事实（2026-11-25）

核对方法：从 PyPI 下载 wheel 并读取源码，而不是仅依赖记忆或博客。

| 包 | 查询到的最新版本 | 关键依赖 |
|---|---|---|
| `langgraph` | 1.2.24 | `langchain-core>=1.4.7,<2`、`langgraph-checkpoint>=4.3.0,<5`、`langgraph-prebuilt>=1.1.3,<1.2`、`langgraph-sdk>=0.4.6,<0.5`、`pydantic>=2.7.4`、`xxhash>=3.5.0` |
| `langgraph-checkpoint-postgres` | 3.2.1 | `langgraph-checkpoint>=4.3.0,<5`、`orjson>=3.11.5`、`psycopg>=3.2.0`、`psycopg-pool>=3.2.0` |
| `langgraph-checkpoint` | 4.3.2 | `langchain-core>=0.2.38`、`ormsgpack>=1.12.0` |
| `psycopg` | 3.3.9 | Python >=3.10 |
| `psycopg-pool` | 3.3.3 | Python >=3.10 |

实际接口（源码核对）：

```python
class AsyncPostgresSaver(BaseCheckpointSaver):
    def __init__(
        self,
        conn: AsyncConnection[DictRow] | AsyncConnectionPool[AsyncConnection[DictRow]],
        pipe: AsyncPipeline | None = None,
        serde: SerializerProtocol | None = None,
    ) -> None: ...

    @classmethod
    @asynccontextmanager
    async def from_conn_string(
        cls,
        conn_string: str,
        *,
        pipeline: bool = False,
        serde: SerializerProtocol | None = None,
    ) -> AsyncIterator[AsyncPostgresSaver]: ...

    async def setup(self) -> None: ...
    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None: ...
    async def alist(self, config, *, filter=None, before=None, limit=None) -> AsyncIterator[CheckpointTuple]: ...
    async def aput(self, config, checkpoint, metadata, new_versions) -> RunnableConfig: ...
    async def aput_writes(self, config, writes, task_id, task_path="") -> None: ...
    async def adelete_thread(self, thread_id: str) -> None: ...
    async def aprune(self, thread_ids, *, strategy="keep_latest") -> None: ...
```

`from_conn_string` 内部使用：

```python
await AsyncConnection.connect(
    conn_string,
    autocommit=True,
    prepare_threshold=0,
    row_factory=dict_row,
)
```

`setup()` 使用包内 `MIGRATIONS` 创建并迁移以下表：

- `checkpoints`
- `checkpoint_blobs`
- `checkpoint_writes`
- `checkpoint_migrations`

其中包含 `CREATE INDEX CONCURRENTLY`，因此连接必须处于 autocommit；不能在 Alembic 事务中调用。

### 9.2 不复用 SQLAlchemy Engine

`langgraph-checkpoint-postgres` 使用 **psycopg 3**，而项目业务库使用 **asyncpg**（SQLAlchemy `postgresql+asyncpg://`）。两者不共享连接、事务或连接池。

因此：

- 禁止把 `AsyncEngine` 传给 `AsyncPostgresSaver`；它不接受，也没有跨驱动适配。
- 禁止把业务 Session 包成 psycopg 连接。
- Checkpointer 使用独立连接池；业务事务与 checkpoint 写入不是同一个事务。
- DSN 需要从 SQLAlchemy URL 转为 libpq 形式：

```python
from sqlalchemy.engine import make_url

url = make_url(settings.database_url)
libpq_dsn = url.set(drivername="postgresql").render_as_string(hide_password=False)
```

如果 URL 中存在 asyncpg 专有 query 参数，必须在配置层显式拒绝或清理；首版只支持标准 libpq 参数。

### 9.3 连接池配置与实际导入路径

实际源码核对得到：`AsyncPostgresSaver` **不由** `langgraph.checkpoint.postgres` 导出，正确导入路径是：

```python
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
```

连接池配置必须与官方 `from_conn_string` 的内部约定一致：

```python
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

pool = AsyncConnectionPool(
    conninfo=libpq_dsn,
    min_size=settings.checkpoint_pool_min_size,  # 默认 1
    max_size=settings.checkpoint_pool_max_size,  # 默认 4
    open=False,
    kwargs={
        "autocommit": True,
        "prepare_threshold": 0,
        "row_factory": dict_row,
    },
    timeout=settings.checkpoint_pool_timeout_seconds,  # 默认 10
)
await pool.open(wait=True, timeout=settings.checkpoint_pool_timeout_seconds)
saver = AsyncPostgresSaver(pool)
```

- 池大小独立于业务池；SQLAlchemy 业务池 20+10，Checkpoint 池 4，测试连接预算可控。
- `autocommit=True` 是 `setup()` 中 `CREATE INDEX CONCURRENTLY` 的前提。
- `prepare_threshold=0` 与官方 `from_conn_string` 一致，避免 pgbouncer/连接池下的 prepared statement 问题。
- 仅使用异步方法（`aget_tuple` / `alist` / `aput` / `aput_writes` / `adelete_thread` / `aprune` / `aget_delta_channel_history`）；同步方法在事件循环中会阻塞，执行侧禁止调用。
- 关闭顺序：先停止 Coordinator/执行任务，再关闭 SSE，最后 `await pool.close()`。
- 不允许在模块 import 时创建池或连接；由 `CheckpointManager.start()` 在 lifespan/CLI 中创建。

### 9.4 Checkpoint 的原子 Fence（对 v1.0.0 竞态的修正）

#### 9.4.1 v1.0.0 方案的缺陷

v1.0.0 采用“先用业务 Session 查询租约，再调用父类 Checkpointer 写入”的两步方案。该方案存在不可消除的 TOCTOU 窗口：

```text
旧执行者 SELECT 租约 -> 校验通过
                       <- 新执行者 UPDATE 接管，generation + 1
旧执行者通过独立 psycopg 连接写 checkpoint
```

两个连接之间没有事务隔离，旧执行者可能在接管后写入。仅在写入前增加一次普通 `SELECT` 不能满足线性化要求，因此本设计废弃该方案。

#### 9.4.2 实际验证可行的原子方案

**核心原则：fence 校验与 Checkpoint 写入必须在同一个 psycopg 连接、同一个显式事务中完成，并通过 `execution_runs` 行锁与接管操作串行化。**

实际源码核对确认：

1. `AsyncPostgresSaver.__init__` 接受单个 `AsyncConnection` 或 `AsyncConnectionPool`。
2. `_cursor(pipeline=True)` 对单个 `AsyncConnection` 使用 `get_connection(self.conn)` 返回**同一个连接**；`pipeline()` 只是批量协议，不会自行提交。
3. 在 `autocommit=True` 的连接上显式 `async with conn.transaction():` 仍会开启真实事务；事务内的官方 `aput`/`aput_writes` 写入可被外层事务提交或回滚。
4. 原型验证：在显式事务中调用官方 Saver 写入后回滚，`checkpoints` 与 `checkpoint_writes` 均为 0 行，证明官方写入没有被 pipeline 或 autocommit 提前提交。

因此 Fenced Saver 的写入路径为：

```python
class FencedAsyncPostgresSaver(AsyncPostgresSaver):
    """执行侧 Checkpointer：fence 校验与写入在同一连接/事务内完成。"""

    def __init__(self, pool, run_id, thread_id, fence, lock_timeout_s, statement_timeout_s):
        super().__init__(pool)
        self._pool = pool
        self._run_id = run_id
        self._thread_id = thread_id
        self._owner = fence.owner
        self._generation = fence.generation
        self._lock_timeout_s = lock_timeout_s
        self._statement_timeout_s = statement_timeout_s

    async def aput(self, config, checkpoint, metadata, new_versions):
        self._assert_thread(config)
        async with self._fence_transaction() as conn:
            # 官方写入器绑定到同一个 conn；不要使用 pool，否则会换连接。
            writer = AsyncPostgresSaver(conn=conn, serde=self.serde)
            return await writer.aput(config, checkpoint, metadata, new_versions)

    async def aput_writes(self, config, writes, task_id, task_path=""):
        self._assert_thread(config)
        async with self._fence_transaction() as conn:
            writer = AsyncPostgresSaver(conn=conn, serde=self.serde)
            return await writer.aput_writes(config, writes, task_id, task_path)

    @asynccontextmanager
    async def _fence_transaction(self):
        async with self._pool.connection() as conn:        # 独立 psycopg 连接
            async with conn.transaction():                 # 显式事务
                # 锁等待/语句执行时间必须有界
                await conn.execute(f"SET LOCAL lock_timeout = '{int(self._lock_timeout_s)}s'")
                await conn.execute(
                    f"SET LOCAL statement_timeout = '{int(self._statement_timeout_s)}s'"
                )

                # 行锁：接管 UPDATE 必须等待本事务提交/回滚
                row = await (await conn.execute(
                    """
                    SELECT execution_owner, lease_generation, status, thread_id,
                           (lease_expires_at IS NOT NULL AND lease_expires_at > now())
                               AS lease_valid
                    FROM execution_runs
                    WHERE id = %s
                    FOR UPDATE
                    """,
                    (self._run_id,),
                )).fetchone()

                self._check_row(row)                        # owner/generation/status/lease/thread
                await self._after_fence_check()             # 测试同步点，生产为空操作
                yield conn                                  # writer 在同一事务内写入
            # 正常退出提交；异常退出回滚；两者都与 checkpoint 写入原子
```

关键点：

- **不是**“先 SELECT 再无条件调用父类”。`SELECT ... FOR UPDATE` 锁住 `execution_runs` 行，直到 checkpoint 写入事务提交/回滚。
- 官方写入器临时绑定到同一 `AsyncConnection`，不使用 pool，避免父类 `_cursor` 获取另一个连接。
- `aput` 与 `aput_writes` 使用完全相同的 fence 事务；不存在只保护其中一个的漏洞。
- 不在事务中执行 Provider/工具调用；事务只包含 fence 校验与 Checkpoint SQL，时间短且有 `lock_timeout`/`statement_timeout` 上界。
- 不修改第三方源码、不改写 Checkpoint 数据格式、不使用 memory saver 替代验收。官方 `setup()`/DDL 仍在管理连接上执行，不经过 fenced 写入路径。

#### 9.4.3 线性化语义

| 场景 | 结果 |
|---|---|
| 旧执行者已持有行锁并写入中，新执行者接管 | 接管 `UPDATE` 在行锁上等待；旧写入先提交，接管后 generation 增加。线性化顺序为“旧写入 < 接管” |
| 新执行者先接管，旧执行者后写入 | 旧执行者 fence 校验读到新 generation，拒绝；无写入 |
| 租约已过期但尚未接管 | 校验 `lease_expires_at > now()` 失败，拒绝；接管者可获取 |
| Run 已进入终态 | 校验 `status IN ('running','waiting_approval')` 失败，拒绝 |
| 接管与写入同时开始 | 由行锁决出唯一顺序；不存在两个写入交错提交 |
| 校验后事务内发生异常 | 事务回滚，fence 校验与 checkpoint 写入一起回滚，无半写状态 |
| 锁等待超时 | 分类为 `CheckpointBusyError`，不写入；调用方按可重试/终止处理 |

**证明边界**：该方案证明的是“fence 校验与 Checkpoint 写入相对于接管操作是原子的”，不是“外部工具副作用 exactly-once”。工具副作用仍按 uncertain 策略处理。

#### 9.4.4 读路径与管理路径

- `FencedAsyncPostgresSaver` 的 `aget_tuple` / `alist` / `aget_delta_channel_history` 只允许访问构造时绑定的 `thread_id`；配置中的 thread 不匹配直接拒绝，防止跨 Run 读取。
- 执行侧**禁止**调用 `adelete_thread`、`aprune`、`adelete_for_runs`、`acopy_thread`、`setup` 及所有同步写方法；这些方法在 Fenced Saver 上抛出 `PermissionError`。
- 删除/清理只能由运维 CLI 或显式管理服务使用 `CheckpointManager` 的私有原始 Saver 执行，不暴露给 Agent 执行代码或普通用户。
- 原始 Saver 不通过 `app.state` 公开；业务代码只能通过 `CheckpointManager.fenced(...)` 获取受控实例。

### 9.5 版本锁定

Phase 02 Batch 01 建议锁定：

```toml
"langchain-core>=1.4.7,<2",
"langgraph>=1.2,<1.3",
"langgraph-checkpoint-postgres>=3.2,<3.3",
"psycopg[binary,pool]>=3.2,<3.4",
```

- `langgraph-checkpoint-postgres` 会带入 `langgraph-checkpoint`、`langchain-core`、`orjson`、`psycopg-pool`。
- 业务代码直接导入 `langchain_core.runnables.RunnableConfig`，因此 `langchain-core>=1.4.7,<2` 也显式列为直接依赖，不依赖传递声明。
- 不在业务代码中直接依赖 `langchain` 全量包；只使用 `langgraph` 与 `langchain-core` 的必要类型。
- 升级必须重新执行 checkpoint 往返与恢复测试；不得跨大版本静默升级。

### 9.6 Checkpointer 初始化：独立命令，不在每次启动执行 DDL

- `checkpoint_*` 表由 `AsyncPostgresSaver.setup()` 创建与迁移，**不要**在 Alembic 中重复建表，也不要手写其 DDL。
- `setup()` 包含 `CREATE INDEX CONCURRENTLY`，必须在 autocommit 连接上执行；不能包在 Alembic 事务中。
- 提供独立命令：

```bash
cd backend
uv run python -m app.agent.checkpoint_cli setup
uv run python -m app.agent.checkpoint_cli check
```

- `setup` 使用 PostgreSQL session 级 advisory lock（固定 key）串行化并发初始化；`setup()` 本身幂等，可重复执行。
- `check` 只读校验 `checkpoints`、`checkpoint_blobs`、`checkpoint_writes`、`checkpoint_migrations` 是否存在，不执行 DDL。
- 应用启动时默认只 `check`，不自动 `setup`。若表不存在，启动失败并提示执行上述命令；`TASKFORGE_CHECKPOINT_SETUP_ON_STARTUP=true` 仅供本地开发显式开启。
- `alembic downgrade` 不会删除 checkpoint 表；环境重建时需显式清理。
- 生产环境若数据库账号无 DDL 权限，由管理员预执行 `setup`，应用只校验表存在；不能通过关闭校验来“假装成功”。
- 测试环境使用真实 PostgreSQL 16（pgserver），由测试 fixture 或 CLI 执行一次 `setup()`，并断言表与迁移版本存在。

---

## 十、Checkpoint 与业务状态的一致性、恢复

### 10.1 职责分离

| 数据 | 存储 | 一致性 |
|---|---|---|
| Task / Run / Step / ToolCall / Approval | 业务表（SQLAlchemy/asyncpg） | 强一致，事务边界在 Service |
| 图 State / 节点进度 / pending writes | `checkpoint_*` 表（psycopg） | 最终一致，由 LangGraph 管理 |
| 事件 | `task_events` | 与业务状态同事务追加 |
| SSE 推送 | 进程内队列 | 提交后广播；断线由数据库补发 |

**业务数据库是事实来源。** 若 checkpoint 与业务状态冲突，以业务表为准：已完成/已取消的 Run 不再恢复；工具调用以 `tool_calls` 状态为准。

### 10.2 节点内写入顺序

```text
节点开始
  → fence + 状态 + 预算检查
  → 读取业务既成事实（幂等）
  → 执行业务动作（LLM / 工具 / 验证）
  → 业务库写入（短事务；必要时分阶段）
  → 返回 State 更新
  → LangGraph 写 checkpoint（Fenced）
  → 下一节点
```

禁止在持有数据库事务时调用 Provider 或工具；外部调用不得包在长事务中。

### 10.3 崩溃窗口与恢复语义

| 崩溃点 | 数据库状态 | 恢复动作 | 是否可能重复副作用 |
|---|---|---|---|
| 获取租约前 | pending | 重新派发 | 否 |
| 获取租约后、首个 checkpoint 前 | running，无 checkpoint | 用 Task 重建初始 State 重新执行 | 否（尚未执行工具） |
| LLM 调用后、checkpoint 前 | running | 重跑该节点；再次调用 LLM | 仅重复计费，无外部业务副作用 |
| 工具调用前、tool_calls pending 已提交 | running + pending call | 标记 pending call failed/重试；未执行 | 否 |
| 工具执行中、结果未提交 | running + running call | 超时后转 uncertain；幂等工具可重试 | **可能**（外部已产生副作用） |
| 工具结果已提交、checkpoint 前 | completed call | 重跑节点，命中幂等键返回缓存结果 | 否 |
| 状态已写 completed、checkpoint 前 | completed | 不恢复；以业务表为准 | 否 |
| 等待审批、interrupt 已 checkpoint | waiting_approval | 审批决定后 resume；无决定则等待/过期 | 否 |
| 审批 API 已提交、Coordinator 未收到 resume | waiting_approval + approved | 启动恢复扫描已决定审批并提交 resume | 否 |
| 优雅停机 | running，租约释放 | 启动恢复接管 | 同运行中崩溃 |

系统承诺：**at-least-once 调度 + 幂等去重**；不承诺外部工具副作用 exactly-once。

### 10.4 恢复算法

```python
async def recover_run(run: ExecutionRun) -> None:
    fence = await runs.acquire_lease(run.id, owner=INSTANCE_ID, ttl_seconds=60)
    if fence is None:
        return  # 仍有活跃执行者或被抢先

    try:
        if run.status == "pending":
            await start_and_run(run, fence, initial_state_from_task(run))
        elif run.status == "running":
            await reconcile_runtime_artifacts(run, fence)
            if await has_checkpoint(run.thread_id):
                await start_and_run(run, fence, resume=True)
            else:
                await start_and_run(run, fence, initial_state_from_task(run))
        elif run.status == "waiting_approval":
            await handle_waiting_approval(run, fence)
    except LeaseConflictError:
        return
    except Exception as exc:
        await fail_run_fenced(run, fence, "recovery_failed", exc)
```

### 10.5 恢复时的工具对账

对每个 `running` 且 `started_at + timeout_seconds + 60s < now()` 的调用：

1. 若存在对应 attempt 的 `tool_results`：按 `outcome` 修复 `tool_calls.status`（succeeded→completed，failed→failed，uncertain→uncertain）。
2. 否则置为 `uncertain`。
3. `supports_idempotency=true`：允许按策略重试，并使用跨 Run 幂等键去重。
4. `supports_idempotency=false`：禁止自动重试；创建人工确认审批（`approval_type='uncertain_tool_result'`）或按任务配置终止。
5. `pending` 且从未开始的调用：标记 failed，允许重新调度；不得直接执行。

首版两个工具均为纯函数（幂等），因此 `uncertain` 路径可安全重试；但代码必须保留非幂等分支，不能把“当前工具都幂等”写成全局假设。

### 10.6 Checkpoint 保留

- Run 终态后 checkpoint 保留 30 天（可配置），用于审计与问题定位。
- 清理通过 `adelete_thread(thread_id)` 或 `aprune(thread_ids)` 执行，不手写删除 SQL。
- `task_events`、`tool_calls` 按 DATABASE 1.8 保留 90 天；清理任务不在 HTTP 请求路径中执行。
- 用户删除 Task 时（后续批次提供接口）必须同时安排 checkpoint thread 清理；当前无删除接口，保留策略由运维任务承担。

---

## 十一、Tool Calling 协议、Registry 与最小工具集

### 11.1 统一工具接口

```python
class ToolDefinition(BaseModel):
    name: str
    description: str
    parameters_schema: dict[str, object]
    returns_schema: dict[str, object]
    risk_level: Literal["low", "medium", "high", "critical"] = "low"
    timeout_seconds: int = 60
    supports_idempotency: bool = True
    requires_approval: bool = False
    max_retries: int = 3
    version: str = "1.0.0"


class ToolResult(BaseModel):
    outcome: Literal["succeeded", "failed", "uncertain"]
    attempt_number: int = Field(ge=1)
    data: object | None = None
    error_type: str | None = None
    error_message: str | None = None
    execution_time_ms: int | None = None
    metadata: dict[str, object] = Field(default_factory=dict)


class BaseTool(ABC):
    @property
    @abstractmethod
    def definition(self) -> ToolDefinition: ...

    @abstractmethod
    async def execute(self, params: dict[str, object], context: ToolContext) -> ToolResult: ...
```

参数校验使用每个工具绑定的 Pydantic 参数模型：

- `model_validate(params)` 做运行时校验；
- `model_json_schema()` 生成 Provider 所需的 JSON Schema；
- 不额外引入 `jsonschema` 依赖，避免两套 Schema 语义。

### 11.2 Tool Registry

- 只注册白名单工具；`get(name)` 对未注册名称返回 `ToolNotFound`，不动态导入模块。
- 能力（risk、approval、idempotency、timeout）由注册项声明，写入 `tool_calls` 快照。
- 注册表在启动时构建，运行期只读；不允许模型或用户新增工具。
- 工具名、版本进入审计；升级工具版本不改变历史调用解释。

### 11.3 首版最小工具

| 工具 | 参数 | 风险 | 审批 | 幂等 | 超时 | 说明 |
|---|---|---|---|---|---|---|
| `calculator` | `expression: str` | low | 否 | 是 | 2s | 安全 AST 求值，禁止 `eval`/名称/函数调用 |
| `get_current_time` | `timezone: str = "UTC"` | low | 否 | 是 | 2s | IANA 时区，`zoneinfo` 校验 |

`calculator` 安全规则：

- 仅允许数字常量、`+ - * / // % **`、一元正负号、括号。
- 拒绝变量名、属性访问、下标、函数调用、字符串、布尔、比较、推导式。
- 限制表达式长度（如 256）、幂指数绝对值（如 100）、中间结果与最终结果范围（如 `1e12`）。
- 除零、溢出、语法错误返回结构化失败，不抛未捕获异常。
- 结果以字符串/数字返回，附 `expression` 回显。

`get_current_time`：

- 使用 `zoneinfo.ZoneInfo`；非法时区返回失败。
- 返回 ISO 8601 时间、时区名、UTC 偏移。
- 虽每次结果不同，但无外部副作用，`supports_idempotency=true` 指“可安全重复调用”，不是“返回值相同”。

首版明确不提供：`python_execute`、`shell`、文件读写、`http_request`、数据库访问。SECURITY 8.3 已明确首版不提供 Python 代码执行；本设计遵守。

### 11.4 Provider Tool Calling 适配

- 统一工具定义转换为平台 `tools` 格式；只发送 Registry 中启用且当前任务允许的工具。
- 统一工具调用结构：

```python
class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, object]
```

- 模型返回的工具名不在 Registry → 记录 `tool_call_rejected`，不执行，要求重规划。
- 模型返回的参数不符合 Schema → 记录失败，返回错误观察给模型；不执行。
- 并行工具调用：首版逐个执行，避免并发审批与并发审计复杂度；即使平台返回多个，也按顺序处理。
- `tool_choice` 默认 `auto`；规划节点可要求 `required`，但必须确认平台支持。
- 工具结果回传 Provider 时视为不可信数据，使用明确的 `tool` 角色/消息格式；不在系统提示中拼接为指令。

---

## 十二、工具调用持久化、幂等与审计

### 12.1 事实来源

- `tool_calls` / `tool_results` 是审计与恢复的事实来源。
- LangGraph State 中的 `tool_calls` 只是执行上下文摘要，不能用于判断“是否已执行”。
- 每次工具调用在 State 与数据库都有记录时，以数据库为准。

### 12.2 两阶段持久化

```text
1. 生成 call_id 与 idempotency_key
2. 查询幂等键
   ├─ completed → 直接复用 tool_results，不执行
   ├─ running 且未超时 → 拒绝并发重复调用
   ├─ running 且超时 → 转 uncertain，按策略处理
   ├─ pending → 继续（可能是上次崩溃前未执行）
   └─ 不存在 → 插入 tool_calls(status=pending)，提交
3. 条件更新 status=pending → running，写 started_at，提交
   （fence 校验；失败则不执行）
4. 执行工具（超时控制）
5. 同一事务插入本次 attempt 的 tool_results（attempt_number 递增）+ 更新 tool_calls 终态 + 追加事件
6. 返回结果给图

每次物理尝试写入独立的 `tool_results` 行，`UNIQUE(tool_call_id, attempt_number)` 保证不覆盖历史；禁止更新旧结果行。
```

- 第 2 步的插入必须提交后才能执行工具；若插入失败，禁止执行。
- 第 3 步失败（租约丢失/状态不符）不得执行工具。
- 第 5 步失败会留下 `running`，由恢复对账转 `uncertain`。
- 不在第 4 步持有数据库事务。

### 12.3 幂等键

```text
Run 内：
  idempotency_key = sha256(run_id | step_logical_id | tool_name | canonical_json(params))

跨 Run：
  cross_run_idempotency_key = sha256(task_id | step_logical_id | tool_name | canonical_json(params))
```

- `canonical_json`：键排序、UTF-8、无多余空白。
- `step_logical_id` 来自 `execution_steps.logical_id`，不是数据库 UUID；重规划保持逻辑 ID 稳定才能跨 Run 去重。
- Run 内唯一索引：`UNIQUE(idempotency_key) WHERE idempotency_key IS NOT NULL`。
- 跨 Run 键仅对 `supports_idempotency=true` 的工具生成；普通索引用于查询。
- 参数中包含密钥类字段时先脱敏再哈希/存储；首版工具无此类参数。

### 12.4 状态与模糊结果

| 状态 | 含义 | 恢复策略 |
|---|---|---|
| pending | 已登记、未开始 | 可安全失败/重新调度；不得直接当作已执行 |
| running | 已开始、结果未知 | 超时转 uncertain |
| completed | 明确成功 | 复用结果 |
| failed | 明确失败 | 按 retry_policy 决定是否重试 |
| timeout | 客户端等待超时 | 归入 uncertain，不直接重试 |
| uncertain | 结果未知 | 幂等工具可重试；非幂等工具人工确认/终止 |

`tool_results.outcome` 是权威结果：`succeeded` / `failed` / `uncertain`。`failed` 只表示工具返回明确失败，不表示副作用一定未发生；`uncertain` 必须保留单独历史，不能合并为 failed。多次尝试各自一行，禁止后一次覆盖前一次证据。

### 12.5 重试

- 仅对 `failed` 且错误类型可重试的调用重试；`uncertain` 不进入普通重试。
- 指数退避：`min(base * 2^attempt, max)`，默认 base=1s，max=30s。
- 最大重试次数来自工具定义/调用快照；参数错误、权限拒绝不消耗重试次数。
- 每次重试复用同一 `tool_call` 记录并递增 `retry_count`，或创建新 call 并关联；首版选择同一记录递增，保持幂等键不变。
- 重试前再次 fence 校验与取消检查。

### 12.6 输出限制

- 工具输出 JSONB 大小上限 1 MB；超出截断并写 `metadata.truncated=true`、原始大小。
- 错误信息截断到 4 KB；不记录完整堆栈到 `tool_results`。
- 不把 Provider 原始响应中的密钥、Header 写入数据库。

### 12.7 审计查询

- 按 run_id 查调用与结果；
- 按 tool_name/status 统计失败率；
- 按 idempotency_key 查重复；
- 审批与调用关联查询；
- 所有查询必须经 Run → Task → user_id 隔离。

---

## 十三、人工审批与 interrupt/resume

### 13.1 审批数据

`approvals` 表按 DATABASE 3.10 实现，并增加：

- `request_hash VARCHAR(64) NOT NULL`：工具名 + 版本 + 规范化参数的 SHA-256，与 `tool_calls.request_hash` 绑定；
- 组合外键 `(run_id, task_id) → execution_runs(id, task_id)`、`(task_id, user_id) → tasks(id, user_id)`、`(tool_call_id, run_id, request_hash) → tool_calls(id, run_id, request_hash)`，从数据库层阻止跨 Run、跨用户、参数变化后的旧审批生效；
- `UNIQUE (run_id, tool_call_id, approval_type) WHERE tool_call_id IS NOT NULL`，防止同一调用的同类审批重复创建；同一调用可能同时存在“执行前审批”和“uncertain 人工确认”两类记录；
- `version INTEGER NOT NULL DEFAULT 0`，用于条件更新；
- `CHECK ((status='pending' AND decided_at IS NULL) OR (status IN ('approved','rejected','expired') AND decided_at IS NOT NULL))`；
- 索引 `(status, expires_at)` 支持过期扫描。

### 13.2 流程

```mermaid
sequenceDiagram
    participant G as approval_gate
    participant DB as PostgreSQL
    participant SSE as SSE
    participant API as Approval API
    participant CO as Coordinator

    G->>DB: 幂等创建 approvals(pending) + Run/Task waiting_approval + event
    G->>G: interrupt(payload)
    Note over G: 图暂停，checkpoint 保存，租约释放
    API->>DB: 条件更新 approved/rejected + event
    API->>CO: notify_approval_decided(run_id)
    CO->>DB: acquire lease
    CO->>G: Command(resume={approval_id, status})
    G->>DB: 读取审批（不再 interrupt）
    alt approved
        G->>G: 进入 tool_execution
    else rejected
        G->>G: failed
    end
```

### 13.3 interrupt 语义

- `interrupt()` 抛出 `GraphInterrupt`，必须启用 checkpointer。
- 恢复时**节点从头重新执行**；节点内 interrupt 之前的代码会再次运行。因此：
  - 创建审批必须幂等；
  - 不得在 interrupt 前执行工具；
  - 不得在 interrupt 前产生不可重复的外部副作用。
- 恢复使用 `Command(resume=value)`，并携带相同 `thread_id`。
- 不使用 `interrupt_before/after` 作为主要审批机制；它适合静态断点，不携带业务审批载荷。

### 13.4 审批状态机

```text
pending → approved
pending → rejected
pending → expired（超时）
```

- 只有 `pending` 可被决定；重复决定返回 409/40902。
- 过期由周期性扫描 + 惰性校验双通道处理，不依赖进程内定时器唯一触发。
- 审批过期：事务内置 `expired`，写事件，恢复图并传入 rejected（原因 expired），Run → failed。
- 任务取消：未决审批置 `rejected`，原因 `task cancelled`。

### 13.5 审批 API

按 API.md 第六章实现：

- `GET /api/v1/approvals?status=pending&page=&page_size=`
- `POST /api/v1/approvals/{id}/approve`
- `POST /api/v1/approvals/{id}/reject`

权限：

- 审批必须属于当前用户的 Task；通过 `approvals.user_id` 与 `tasks.user_id` 双重校验。
- 跨用户返回 404，避免泄露存在性。
- `request_data` 返回前脱敏；不返回 Provider 密钥或内部堆栈。

### 13.6 审批超时与恢复

- 默认 30 分钟，来自 REQUIREMENTS 2.14；可配置，范围 1–120 分钟。
- `expires_at = created_at + timeout`，数据库存储 UTC。
- 启动恢复：扫描 `waiting_approval` Run 的审批：
  - pending 且未过期：保持等待；
  - pending 且已过期：置 expired，提交 resume(rejected)；
  - approved/rejected 但未 resume（API 提交后崩溃）：提交 resume，恢复执行。
- 恢复提交 resume 前必须获取租约，避免与活跃执行者重复。

---

## 十四、千问 Provider Adapter

### 14.1 设计原则

1. Provider 只负责模型调用与协议适配，不决定计划、工具或审批。
2. 不内置任何 Base URL、模型名、API Key 默认值。
3. 不假设千问一定使用 DashScope 原生协议或 OpenAI 兼容协议。
4. 不在代码、日志、异常、数据库中记录 API Key。
5. 不在启动时自动发起付费探测请求；能力由配置声明 + 显式检查命令确认。
6. 开发模型（Claude/DeepSeek/Kimi）不得进入 Runtime。

### 14.2 配置项（必须由用户提供）

| 环境变量 | 必填 | 说明 | 默认 |
|---|---|---|---|
| `TASKFORGE_QWEN_API_PROTOCOL` | 是 | 协议适配器，如 `openai_compatible` / `platform_native`；具体枚举以确认结果为准 | 无 |
| `TASKFORGE_QWEN_BASE_URL` | 是 | 平台网关 Base URL，**不猜测** | 无 |
| `TASKFORGE_QWEN_CHAT_PATH` | 视协议 | 聊天补全路径；若协议适配器已固定则可不配 | 无 |
| `TASKFORGE_QWEN_API_KEY` | 是 | 专用密钥；不得复用其他项目变量 | 无 |
| `TASKFORGE_QWEN_MODEL` | 是 | 主模型标识 | 无 |
| `TASKFORGE_QWEN_TOOL_MODEL` | 否 | 工具调用模型；为空则用主模型 | 主模型 |
| `TASKFORGE_QWEN_TOOL_CALLING` | 是 | 该模型是否已确认支持 Tool Calling | 无（必须显式设置） |
| `TASKFORGE_QWEN_PARALLEL_TOOL_CALLS` | 否 | 是否支持并行工具调用 | `false` |
| `TASKFORGE_QWEN_TIMEOUT_SECONDS` | 否 | 单次请求超时 | `60` |
| `TASKFORGE_QWEN_MAX_RETRIES` | 否 | 最大重试次数 | `3` |
| `TASKFORGE_QWEN_PRICING_JSON` | 否 | 价格配置；缺失时成本为未知（NULL + `cost_status='unpriced'`），不编造价格 | 无 |

另有 Runtime 配置：

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `TASKFORGE_RUNTIME_ENABLED` | `true` | 测试可关闭 |
| `TASKFORGE_RUNTIME_DISPATCH_INTERVAL_SECONDS` | `1.0` | 派发扫描间隔 |
| `TASKFORGE_RUNTIME_SHUTDOWN_TIMEOUT_SECONDS` | `30` | 优雅停机等待 |
| `TASKFORGE_CHECKPOINT_POOL_MIN_SIZE` | `1` | psycopg 池 |
| `TASKFORGE_CHECKPOINT_POOL_MAX_SIZE` | `4` | psycopg 池 |
| `TASKFORGE_CHECKPOINT_SETUP_ON_STARTUP` | `false` | 仅本地开发显式开启；默认启动只校验 |
| `TASKFORGE_CHECKPOINT_RETENTION_DAYS` | `30` | checkpoint 保留 |

密钥使用 `SecretStr`，禁止 `Settings.model_dump()` 直接输出明文；Provider 只通过 `get_secret_value()` 读取。

测试环境的 `make_settings` 必须显式设置 `checkpoint_enabled=False`，避免未初始化 Checkpoint schema 时启动失败；Checkpointer 专用测试单独开启并使用真实 PostgreSQL。Batch 03 的 Runtime 测试再注入 FakeProvider/FakeTransport。生产环境启用 Runtime 时，`validate_for_production()` 必须校验协议、Base URL、模型与 API Key 均已配置且非示例值。

### 14.3 公开资料能确认与不能确认的内容

公开资料（Alibaba Cloud Model Studio / Qwen API Platform）说明千问平台存在 OpenAI 兼容接口与平台原生接口两种接入方式，并列出区域化 Base URL 形式。但这些资料**不足以确定本项目的实际网关**：

- 项目可能使用官方公共网关、专有云、代理网关或企业内部网关；
- 区域、Workspace、租户路径可能不同；
- 模型 ID、Tool Calling 能力、并行调用、流式 usage 字段可能不同；
- 鉴权 Header 可能不是 `Authorization: Bearer`。

公开资料入口（仅用于说明存在多种接入方式，**未纳入项目配置，也未作为协议依据**）：

- Alibaba Cloud Model Studio：OpenAI compatible - Chat，<https://www.alibabacloud.com/help/en/model-studio/compatibility-of-openai-with-dashscope>
- Alibaba Cloud Model Studio：Text Generation API Reference，<https://www.alibabacloud.com/help/en/model-studio/qwen-api-reference/>
- Qwen API Platform，<https://qwen.ai/apiplatform>

本项目不根据上述页面猜测实际网关；一切以用户提供的项目级接口文档与配置为准。

因此本文：

- 不写死任何 Base URL；
- 不把“OpenAI 兼容”作为既定事实；
- 把协议、URL、模型、能力列为第十四章 14.2 的必填确认项；
- Batch 02 开始前若未确认，**停止实现真实 Qwen 适配器**，只实现接口与 FakeTransport，不猜测。

### 14.4 统一接口

```python
class BaseProvider(ABC):
    @abstractmethod
    async def chat_completion(self, request: ModelRequest) -> ModelResponse: ...

    @abstractmethod
    def chat_completion_stream(self, request: ModelRequest) -> AsyncIterator[ModelDelta]: ...

    @abstractmethod
    async def check_capabilities(self) -> ProviderCapabilities: ...

    @abstractmethod
    def estimate_tokens(self, text: str) -> int: ...
```

`ModelRequest` / `ModelResponse` / `TokenUsage` / `ProviderError` 按 ARCHITECTURE 4.1.3 与 4.1.7 落地，补齐：

- `tool_calls: list[ToolCall] | None`
- `finish_reason: str`
- `usage: TokenUsage`（必须来自平台；缺失时标记 `usage_reported=false`）
- `raw_response` 仅保存在内存/调试日志，不写数据库（避免泄露）
- `request_id` 用于日志关联

### 14.5 QwenProvider 结构

```text
QwenProvider
  ├── QwenProtocolAdapter（由 api_protocol 选择）
  │     ├── to_request(ModelRequest) -> dict
  │     ├── parse_response(dict) -> ModelResponse
  │     ├── parse_stream_chunk(dict) -> ModelDelta
  │     └── classify_error(status, body) -> ProviderError
  ├── httpx.AsyncClient（base_url、超时、连接池）
  ├── RetryPolicy
  └── TokenUsageRecorder
```

- Adapter 是唯一知道平台字段差异的组件；图与工具层只看到统一模型。
- 只有在用户确认协议后才实现对应 Adapter；另一协议保留接口，不凭猜测实现。
- `httpx.AsyncClient` 在应用 lifespan 中创建与关闭，禁止每请求新建。
- 不自动跟随跨域重定向；不把用户输入拼进 URL。
- TLS 校验默认开启；关闭需显式配置并记录风险。

### 14.6 Tool Calling 适配

- 工具定义转换为平台格式；只发送白名单工具。
- 解析工具调用时校验：
  - `name` 非空且在 Registry；
  - `arguments` 是对象（若是 JSON 字符串则解析，失败即拒绝）；
  - 调用 ID 必须由平台返回且为非空字符串；缺失、空白、首尾空白、非字符串或超长时
    拒绝响应，不在协议层自行生成 `tool_call_id`。
- 模型返回多个工具调用：首版顺序执行，不并行。
- 模型不支持工具调用：配置必须为 false；若任务需要工具，Planner 应生成不依赖工具的答案或任务失败，不得假装调用成功。
- 不把工具调用结果直接拼入系统提示；使用结构化消息。

### 14.7 流式扩展

- Provider 层提供 `chat_completion_stream`，但 Phase 02 首版 Runtime 使用非流式调用，SSE 推送的是 Run 事件，不是 token delta。
- 若后续启用流式：
  - 需要平台明确的流式格式与 usage 字段；
  - 不得把半截 token 写入 `messages`；
  - 事件量控制：不逐 token 写 `task_events`。
- 首版不实现前端 token 流式展示。

### 14.8 错误分类与重试

| 错误 | 类型 | 可重试 | 动作 |
|---|---|---|---|
| 401/403 | authentication/permission | 否 | 任务失败，告警；不记录密钥 |
| 400/422 | invalid_request | 否 | 记录脱敏错误，重规划或失败 |
| 429 | rate_limit | 是 | 尊重 `Retry-After`，指数退避 |
| 5xx | server_error | 是 | 指数退避 |
| 连接失败 | network_error | 是 | 指数退避 |
| 读超时 | timeout | 是 | 重试；总预算内 |
| 取消 | CancelledError | 不重试 | 向上传播，释放资源 |
| 未知 | unknown | 否 | 失败并记录 |

重试只针对单次 LLM 调用，不重试已经产生工具副作用的步骤。每次重试都检查 Run 状态、fence、任务超时与 Token 预算。

### 14.9 Token、成本与能力校验

- 每次调用后原子累加 `execution_runs.token_usage` 与 `tasks.total_tokens`；使用 SQL `+=` 或 JSONB 合并，不做读-改-写覆盖。
- 成本：只有配置了价格且 Provider 返回 usage 时才计算 `total_cost`（NUMERIC/Decimal）并置 `cost_status='estimated'`；实际为 0 时 `total_cost=0` 且 `cost_status='actual'`；无价格配置时 `total_cost=NULL`、`cost_status='unpriced'`；Provider 未返回 usage 或尚未计算时 `total_cost=NULL`、`cost_status='unknown'`。禁止用 0 表示未知。
- 数据库 CHECK 约束绑定成本状态与值：`unknown/unpriced` 必须为 NULL，`estimated/actual` 必须非 NULL；金额只使用 NUMERIC/Decimal，接口序列化为 decimal 字符串。
- 能力校验：
  - 启动时只读取配置，不发请求；
  - 提供显式命令（后续批次）执行一次最小 Tool Calling 探测；
  - 探测失败不得自动降级为“无工具模式”而不告知用户。
- 上下文长度：发送前检查估算 Token；超限时裁剪历史或失败，不能静默截断关键指令。

---

## 十五、进程内调度、并发、超时与预算

### 15.1 Dispatcher Loop

单例循环，负责：

1. 扫描 `pending` Run（按 priority、created_at）。
2. 获取进程内并发槽位。
3. 获取数据库租约。
4. 启动 `asyncio.Task`。
5. 处理取消、审批恢复、过期审批、租约过期接管。

伪代码：

```python
async def dispatch_loop(self) -> None:
    while not self._stopping:
        await self.semaphore.acquire()          # 有界等待，不创建无限任务
        try:
            run = await self.runs.claim_next_pending(self.instance_id)
            if run is None:
                self.semaphore.release()
                await asyncio.sleep(self.interval)
                continue
            task = asyncio.create_task(self._run_claimed(run))
            self.running[run.id] = task
        except Exception:
            self.semaphore.release()
            raise
```

- `acquire()` 在派发循环中等待，不按每个 pending Run 创建任务，因此没有无限内存排队。
- 拿到槽位后再拿租约；拿不到租约立即释放槽位，不阻塞其他 Run。
- 不用 `Semaphore._value` 预检；不把 Semaphore 当数据库锁。
- 单实例下该信号量限制本进程并发；多实例部署时每个进程各有一份，**不具跨进程语义**。

### 15.2 用户级并发

- 创建任务时按 `running/waiting_approval` 计数限制 3（现有逻辑）。
- Dispatcher 派发前再次按用户统计活动 Run；达到上限则跳过，Run 保持 pending，稍后重试。
- 这是最终一致性限制，不保证绝对不超过 3；要强一致需数据库约束/ advisory lock，首版不做，文档不得宣称强一致。

### 15.3 超时

| 层级 | 默认 | 实现 | 结果 |
|---|---|---|---|
| 任务 | 1800s | `asyncio.timeout` 包裹图执行 | failed，原因 `task_timeout` |
| 节点/步骤 | 300s | 节点内检查 + `asyncio.timeout` | 触发重规划或失败 |
| LLM 调用 | 60s | `httpx` timeout + `wait_for` | 可重试错误 |
| 工具调用 | 工具定义（2–60s） | `asyncio.timeout` | `uncertain`（不是 failed） |
| 审批 | 1800s | `expires_at` + 扫描 | expired → failed |

工具超时只取消客户端等待，不代表服务端未执行；必须归入 uncertain。

### 15.4 执行预算

| 预算 | 默认 | 来源 | 超限动作 |
|---|---|---|---|
| `max_steps` | 50 | 任务 config 可覆盖 | failed `budget_exceeded` |
| `max_llm_calls` | 30 | 任务 config | 同上 |
| `max_replans` | 3 | 任务 config | 同上 |
| `max_tokens` | 100000 | 任务 config | 停止发起新 LLM 调用，failed |
| `max_tool_calls` | 100/run | 固定 | failed |
| `max_tool_calls_per_step` | 10 | 固定 | 该步骤失败 |
| `max_tool_retries` | 3 | 工具定义 | failed |
| `max_time_seconds` | 1800 | 任务 config | failed |

- 每个节点入口检查预算；预算检查失败是确定性内部终止，不涉及外部副作用。
- Token 预算在每次 LLM 调用后累加；可能超出一个调用的量，不能宣称硬实时截止。
- 任务 config 在创建时校验类型与范围，非法返回 422。

### 15.5 与 Redis 的关系

- 首版不使用 Redis 做执行锁、队列、计数器或跨进程协调。
- Redis 仅保留健康检查与未来缓存用途。
- 不得用 Redis 计数替代数据库租约；也不得宣称 Semaphore/Redis 具有全局并发语义。

---

## 十六、启动恢复、优雅停机与故障矩阵

### 16.1 启动恢复

启动时在 Dispatcher 开始前执行一次全量扫描：

| Run 状态 | 条件 | 动作 |
|---|---|---|
| pending | 全部 | 尝试获取租约并派发 |
| running | 租约已过期 | 获取租约，从 checkpoint 恢复或重建 |
| running | 租约未过期 | 跳过；周期扫描在过期后重试 |
| waiting_approval | 审批 pending 未过期 | 保持等待 |
| waiting_approval | 审批 pending 已过期 | 置 expired，提交 resume(rejected) |
| waiting_approval | 审批已 approved/rejected 但未 resume | 获取租约，提交 resume |
| waiting_approval | 无审批记录 | 标记 failed（数据不一致），写事件 |

恢复必须幂等：重复扫描不会重复执行已完成工具、不会创建第二个审批、不会把终态改回运行态。

### 16.2 周期扫描

Dispatcher 每轮除 pending 外，还执行：

- 接管租约已过期的 running Run（限流，避免一次抢占过多）；
- 处理过期审批；
- 恢复已决定但未 resume 的审批；
- 对账超时 running 工具调用；
- 可选：清理超过保留期的 checkpoint/events（低频，独立任务）。

### 16.3 优雅停机

```text
1. 设置 stopping 标志，停止派发新 Run
2. 等待 running 任务到安全点（最长 shutdown_timeout）
3. 仍未结束：取消 asyncio.Task，捕获 CancelledError
4. 释放本实例持有的全部租约（release_leases_by_owner）
5. 关闭 SSE 连接，发送 server_shutdown 注释/事件
6. 关闭 Checkpointer 池
7. 关闭 SQLAlchemy Engine 与 Redis
```

- 停机不强行把 Run 标记 failed/completed；保持 running/pending，由下次启动恢复。
- **Batch 03 冻结决策 D05 覆盖本节步骤 4**：停机不得调用 `release_leases_by_owner`
  提前释放仍可能被旧执行者使用的租约；租约由 TTL 自然过期，恢复扫描凭新 generation 接管。
- 被取消的工具调用按 uncertain 处理，不盲目标 failed。
- 与进程崩溃走同一恢复路径，不设计两套语义。

### 16.4 故障矩阵

| 故障 | 检测 | 系统行为 | 恢复 |
|---|---|---|---|
| 进程崩溃 | 租约过期 | Run 保持 running | 启动/周期扫描接管 |
| 数据库短暂不可用 | 心跳/查询异常 | 心跳失败 → 取消执行 | 租约过期后接管 |
| Checkpointer 池断开 | aput/aget 异常 | 节点失败；图停止 | 重连后从最后 checkpoint 恢复 |
| Provider 429 | 错误分类 | 退避重试 | 预算内继续 |
| Provider 超时 | 超时 | 可重试；不产生工具副作用 | 重试或失败 |
| 工具超时 | `asyncio.timeout` | call → uncertain | 幂等重试/人工确认 |
| 工具成功但结果写库失败 | 结果缺失 | call 保持 running | 对账转 uncertain |
| 审批 API 提交后崩溃 | approved 未 resume | Run waiting | 启动扫描 resume |
| SSE 客户端断线 | 连接关闭 | 事件继续写库 | Last-Event-ID 补发 |
| 事件广播队列满 | 队列满 | 关闭该订阅，客户端重连补发 | 数据库为准 |
| 旧执行者复活 | fence 校验失败 | 写入被拒绝 | 新执行者继续 |
| 时钟漂移 | 租约/心跳异常 | 使用数据库 `now()` 而非应用时间 | NTP；监控 |

---

## 十七、MessageService 集成

### 17.1 决策

| 场景 | 是否写消息 | 角色 | 时机 |
|---|---|---|---|
| 创建带 `conversation_id` 的 Task | 是，恰好一条 | user | 与 Task/Run 同一事务 |
| Agent 中间步骤/工具结果 | 否 | - | 只写 `task_events` / `tool_calls` |
| Run 成功终态 | 是，一条最终回答 | assistant | 与 Run/Task completed 同一事务 |
| Run 失败/取消 | 否 | - | 失败原因在 Task/Run 字段与事件中 |
| 无 `conversation_id` | 否 | - | 消息不落库 |

理由：

- 会话是用户可见上下文；任务目标必须出现在会话中，否则刷新后丢失。
- 中间工具噪声不进入对话，避免消息表膨胀与上下文污染。
- 最终回答与终态同事务，避免“任务完成但消息缺失”。

### 17.2 实现方式

- 复用现有 `MessageService`（会话行锁、计数、自动标题、用户归属）。
- `messages` 新增 `task_id`（可空，FK tasks）与组合外键 `(conversation_id,user_id) → conversations(id,user_id)`、`(task_id,user_id) → tasks(id,user_id)`；部分唯一索引 `UNIQUE(task_id) WHERE task_id IS NOT NULL AND role='user'` 从数据库层保证一个 Task 只有一条 USER 消息。
- 任务创建：

```python
if new_task and payload.conversation_id:
    await message_service.create_message(
        conversation_id=payload.conversation_id,
        role="user",
        content=payload.objective,
        content_type="text",
        task_id=task.id,
        metadata={"task_id": str(task.id), "source": "task_creation"},
    )
```

- 终态：

```python
await message_service.create_message(
    conversation_id=task.conversation_id,
    role="assistant",
    content=final_answer[:32000],
    content_type="markdown",
    token_count=usage.total_tokens,
    metadata={"task_id": str(task.id), "run_id": str(run.id), "source": "agent_final"},
)
```

### 17.3 幂等

- 任务创建消息与 Task 插入同事务；幂等重放不会再次创建。
- 最终消息与 Run/Task 终态同事务；只有成功把 Run 从非终态转为 completed 的执行者才写消息，重复完成条件更新失败，不写第二条。
- USER 消息由 `messages.task_id` + 部分唯一索引提供数据库级去重；不是进程内检查。
- 若历史数据存在同 Task 多条 USER 消息，迁移不会静默删除；应先人工审计。当前开发库为空。

### 17.4 长度与内容

- `MessageService` 当前上限 32000 字符；最终回答超过时截断并写 `metadata.truncated=true`、`metadata.original_length`。
- 最终回答为空时不写 assistant 消息；Run 仍可 completed，但需在事件/日志中记录 `empty_final_answer`，避免 MessageService 因空内容拒绝导致终态事务回滚。
- 不在消息中写入 Provider 原始响应、工具参数中的敏感值、内部堆栈。
- Markdown 内容类型用于最终回答；用户任务目标使用 text。
- 会话计数、`last_message_at`、自动标题由现有服务维护，不重复实现。

### 17.5 不新增 HTTP 消息接口

R-02 保持：API.md 没有 `POST /conversations/{id}/messages`，Phase 02 不新增。Runtime 通过 Service 层写入。若产品需要人工在会话中发消息，必须先更新 API.md 再实现。

---

## 十八、Run 事件与 SSE

### 18.1 事件作用域

- 只使用 Run 级序号：`execution_runs.last_event_sequence` 原子递增。
- 不创建 Task 级序号，不把 `task_created` 写入 `task_events`。
- Task 状态通过 `tasks.status`、Run 事件与 API 查询体现；Task 级时间线若未来需要，单独建表并走 ADR。
- `run_id` 在 Phase 02 事件中必须非空；应用层强制，不依赖可空列。

### 18.2 事件写入

```python
async def record(
    run_id: UUID,
    event_type: str,
    source: str,
    data: dict,
    fence: LeaseFence | None,
    session: AsyncSession,
) -> TaskEvent:
    run = await lock_run_for_update(session, run_id)
    if fence and (run.execution_owner, run.lease_generation) != (fence.owner, fence.generation):
        raise LeaseConflictError()
    # 执行侧写入不得在终态后追加；用户侧取消事件（fence=None）在状态刚变为
    # cancelled 的同一事务中写入，是唯一允许在终态追加事件的路径。
    if fence is not None and run.status in TERMINAL:
        raise InvalidStateError()
    run.last_event_sequence += 1
    event = TaskEvent(...)
    session.add(event)
    await session.flush()
    return event
```

- 事件与业务状态在同一事务；提交后才广播。
- 序号连续无空洞：事务回滚时序号递增一并回滚。
- `UNIQUE(run_id, sequence_number)` 是最终兜底。
- 执行路径必须传 fence；取消/审批等用户侧写入可无 fence，但必须校验状态。

### 18.3 事件类型映射

| DB `event_type` | SSE `event` | 数据要点 |
|---|---|---|
| `run_started` | `task_started` | task_id, run_id, started_at |
| `step_started` | `step_started` | step_id, name |
| `step_completed` | `step_completed` | step_id, summary |
| `step_failed` | `step_failed` | step_id, error_type |
| `tool_call_started` | `tool_call_started` | tool_name, call_id |
| `tool_call_completed` | `tool_call_completed` | tool_name, call_id, duration |
| `tool_call_failed` | `tool_call_failed` | tool_name, call_id, error_type |
| `approval_requested` | `approval_requested` | approval_id, tool_name, risk_level |
| `approval_approved` | `approval_approved` | approval_id |
| `approval_rejected` | `approval_rejected` | approval_id, reason |
| `plan_created` | `plan_created` | plan_version, step_count |
| `plan_updated` | `plan_updated` | plan_version, reason |
| `run_completed` | `task_completed` | final_answer（截断）, usage |
| `run_failed` | `task_failed` | error_type, message（脱敏） |
| `run_cancelled` | `task_cancelled` | reason |
| `error_occurred` | `error` | error_type, message |

API.md 的 SSE 事件名是客户端契约；DB 类型可更具体，映射层负责转换。

### 18.4 SSE 端点

`GET /api/v1/runs/{run_id}/stream`

- 认证：Bearer；仅 Run 所属用户。
- `Last-Event-ID` 为整数序号；非法值返回 400 或忽略（首版返回 400）。
- 响应头：`Content-Type: text/event-stream`、`Cache-Control: no-cache`、`X-Accel-Buffering: no`。
- 每条事件：`id: <sequence>`、`event: <type>`、`data: <json>`。
- 心跳：每 30 秒 `: heartbeat` 或 `event: heartbeat`；不占序号。
- 终态事件发送后，排空队列再关闭；客户端可用 `retry: 3000`。
- 订阅流程严格按 API.md：**先订阅、再补历史、后实时**，用序号去重。

### 18.5 背压与内存

- 每个订阅使用有界队列（如 1000）。
- 队列满：关闭该订阅（发送 `error`/直接断开），不阻塞事件写入；客户端重连后从数据库补发。
- 不把长时间不消费的客户端留在内存中。
- SSE Manager 仅进程内；单实例假设。多实例需额外广播，首版不做。

### 18.6 提交后广播

- 事务内只写数据库，不直接推 SSE。
- 事务提交成功后调用 `publish(event)`；若广播失败只记录日志，不影响任务。
- 使用 SQLAlchemy `after_commit` 或显式提交后调用；禁止在 commit 前广播。
- 审批 API 在提交后同样广播。

### 18.7 客户端重连

```python
async def stream(run_id, last_event_id):
    queue = await sse.subscribe(run_id)
    try:
        async for event in events.list_after(run_id, last_event_id or 0):
            yield to_sse(event)
        while True:
            event = await queue.get()
            if event.sequence_number <= last_seen:
                continue
            yield to_sse(event)
            if event.event_type in TERMINAL:
                break
    finally:
        await sse.unsubscribe(run_id, queue)
```

订阅与历史查询之间产生的新事件会进入队列；历史补发后按序号去重，避免丢失与重复。

---

## 十九、数据模型变更与 Migration 设计

### 19.1 新增表（Migration `0003_runtime_domain`）

按照 DATABASE v1.3.0 实现，并加入本设计确认的最小增量。

#### `execution_steps`

| 列 | 类型 | 约束 |
|---|---|---|
| id | UUID | PK |
| run_id | UUID | NOT NULL；FK execution_runs, CASCADE |
| logical_id | VARCHAR(100) | NOT NULL；逻辑步骤 ID，同一 Run + plan_version 内唯一 |
| plan_version | INTEGER | NOT NULL DEFAULT 1；CHECK >= 1 |
| step_index | INTEGER | NOT NULL；CHECK >= 0 |
| step_type | VARCHAR(50) | NOT NULL |
| name | VARCHAR(200) | NOT NULL |
| description | TEXT | NULL |
| status | VARCHAR(20) | CHECK pending/running/completed/failed/skipped |
| input_data / output_data | JSONB | NULL |
| depends_on | UUID[] | NULL；应用层校验存在/同 Run/同 plan_version/无环 |
| attempt_count | INTEGER | NOT NULL DEFAULT 0；CHECK >= 0 |
| last_attempt_at | TIMESTAMPTZ | NULL |
| error_message | TEXT | NULL |
| started_at / completed_at | TIMESTAMPTZ | NULL |
| created_at / updated_at | TIMESTAMPTZ | NOT NULL |

索引/约束：

- `UNIQUE(run_id, plan_version, step_index)`
- `UNIQUE(run_id, plan_version, logical_id)`
- `UNIQUE(id, run_id)` —— 供 tool_calls 组合外键引用
- `(run_id, status)`
- 不对 `depends_on` 建外键（PostgreSQL 数组限制）；Plan Validator 强制校验。
- 重规划创建新 `plan_version` 的步骤行，旧版本保留用于审计并置 `skipped`；`depends_on` 只允许引用同一 `plan_version` 内的步骤 UUID。
- `attempt_count` 记录物理尝试次数；逻辑步骤与物理尝试通过 `logical_id + plan_version + attempt_count` 区分，重试不得覆盖旧步骤审计。

`logical_id` 由 Planner 生成（如 `step_1`），在同一 Task 的重规划中尽量稳定；跨 Run 幂等键使用它。DATABASE 3.7 原有的 `UNIQUE(run_id, step_index)` 调整为上述按计划版本唯一。

#### `tool_calls`

| 列 | 类型 | 约束/说明 |
|---|---|---|
| id | UUID | PK，逻辑调用 ID |
| run_id | UUID | NOT NULL；FK execution_runs, CASCADE |
| step_id | UUID | NULL；组合 FK `(step_id, run_id) → execution_steps(id, run_id)` |
| logical_call_id | VARCHAR(100) | NOT NULL；同一 Run 内稳定；`UNIQUE(run_id, logical_call_id)` |
| model_tool_call_id | VARCHAR(255) | NULL；模型返回 ID，**不作全局唯一 ID** |
| tool_name | VARCHAR(100) | NOT NULL |
| tool_version | VARCHAR(20) | NULL |
| request_hash | VARCHAR(64) | NOT NULL；工具名+版本+规范化参数的 SHA-256 |
| idempotency_key | VARCHAR(255) | NULL；Run 内幂等键 |
| cross_run_idempotency_key | VARCHAR(255) | NULL；跨 Run 幂等键 |
| input_params | JSONB | NOT NULL |
| status | VARCHAR(20) | CHECK pending/running/completed/failed/timeout/uncertain |
| retry_count | INTEGER | NOT NULL DEFAULT 0；CHECK 0 <= retry_count <= max_retries |
| max_retries | INTEGER | NOT NULL DEFAULT 3 |
| retry_policy | JSONB | NULL |
| timeout_seconds | INTEGER | NOT NULL DEFAULT 60；CHECK > 0 |
| risk_level | VARCHAR(20) | 调用时快照；CHECK low/medium/high/critical |
| requires_approval | BOOLEAN | 调用时快照 |
| supports_idempotency | BOOLEAN | 调用时快照 |
| lease_generation | INTEGER | 创建时执行者 generation，审计 |
| started_at / completed_at | TIMESTAMPTZ | NULL |
| created_at / updated_at | TIMESTAMPTZ | NOT NULL |

索引/约束：

- `UNIQUE(idempotency_key) WHERE idempotency_key IS NOT NULL`
- `UNIQUE(run_id, logical_call_id)`
- `UNIQUE(id, run_id, request_hash)` —— 供 approvals 绑定参数
- `(run_id)`, `(step_id)`, `(tool_name)`, `(status)`, `(cross_run_idempotency_key)`
- CHECK `length(request_hash)=64`。
- 参数变化时必须创建新的 `logical_call_id` / `idempotency_key` / 行，不能修改旧行复用旧幂等键；历史调用只增不改。

#### `tool_results`

| 列 | 类型 | 约束/说明 |
|---|---|---|
| id | UUID | PK |
| tool_call_id | UUID | NOT NULL；FK tool_calls, CASCADE |
| attempt_number | INTEGER | NOT NULL；CHECK >= 1；`UNIQUE(tool_call_id, attempt_number)` |
| outcome | VARCHAR(20) | NOT NULL；CHECK succeeded/failed/uncertain |
| output_data | JSONB | NULL |
| error_type | VARCHAR(50) | NULL |
| error_message | TEXT | NULL |
| execution_time_ms | INTEGER | NULL；CHECK >= 0 |
| raw_response | JSONB | NULL |
| created_at | TIMESTAMPTZ | NOT NULL |

- 一次物理尝试一行；不覆盖旧结果。
- `outcome` 取代 v1.0.0 的 `success` 布尔值，明确区分确定成功、确定失败、结果未知。
- 索引 `(tool_call_id, attempt_number)` 唯一、`(outcome)`、`(created_at)`。

#### `approvals`

| 列 | 类型 | 约束/说明 |
|---|---|---|
| id | UUID | PK |
| task_id | UUID | NOT NULL |
| run_id | UUID | NOT NULL |
| user_id | UUID | NOT NULL |
| tool_call_id | UUID | NULL |
| approval_type | VARCHAR(50) | NOT NULL |
| title | VARCHAR(200) | NOT NULL |
| description | TEXT | NULL |
| risk_level | VARCHAR(20) | CHECK low/medium/high/critical |
| request_data | JSONB | NULL |
| request_hash | VARCHAR(64) | NOT NULL；与 tool_calls.request_hash 绑定 |
| status | VARCHAR(20) | CHECK pending/approved/rejected/expired |
| decision_reason | TEXT | NULL |
| expires_at | TIMESTAMPTZ | NOT NULL；CHECK > created_at |
| decided_at | TIMESTAMPTZ | NULL |
| version | INTEGER | NOT NULL DEFAULT 0 |
| created_at / updated_at | TIMESTAMPTZ | NOT NULL |

约束：

- `UNIQUE(run_id, tool_call_id, approval_type) WHERE tool_call_id IS NOT NULL`
- `FOREIGN KEY (run_id, task_id) REFERENCES execution_runs(id, task_id) ON DELETE CASCADE`
- `FOREIGN KEY (task_id, user_id) REFERENCES tasks(id, user_id) ON DELETE CASCADE`
- `FOREIGN KEY (tool_call_id, run_id, request_hash) REFERENCES tool_calls(id, run_id, request_hash)`
- `CHECK ((status='pending' AND decided_at IS NULL) OR (status IN ('approved','rejected','expired') AND decided_at IS NOT NULL))`
- `(status, expires_at)`, `(user_id, status)`, `(run_id)` 索引。

### 19.2 既有表增量

#### `execution_runs`

```sql
-- 每 Task 最多一个活动 Run；活动集合与冻结状态机一致
CREATE UNIQUE INDEX uk_execution_runs_active_task
ON execution_runs (task_id)
WHERE status IN ('pending', 'running', 'waiting_approval');

CREATE INDEX idx_execution_runs_recovery
ON execution_runs (status, lease_expires_at)
WHERE status IN ('pending', 'running', 'waiting_approval');

-- 供 approvals/task_events 组合外键引用
ALTER TABLE execution_runs
ADD CONSTRAINT uk_execution_runs_id_task UNIQUE (id, task_id);
```

#### `tasks`

- `total_cost NUMERIC(10,6) NULL`（去掉 NOT NULL 与默认 0）；
- `cost_status VARCHAR(20) NOT NULL DEFAULT 'unknown'`，CHECK `unknown/unpriced/estimated/actual`；
- `idempotency_fingerprint VARCHAR(64) NULL`，CHECK 长度 64；
- CHECK `total_cost IS NULL OR total_cost >= 0`；
- `UNIQUE (id, user_id)` 供 messages/approvals 组合外键引用；
- 组合 FK `(conversation_id, user_id) → conversations(id, user_id) ON DELETE SET NULL (conversation_id)`；
- 迁移把既有任务 `total_cost` 置 NULL、`cost_status='unknown'`（0 不再表示未知）；有 idempotency_key 的历史任务按 v1 规范回填指纹。

#### `conversations`

- `UNIQUE (id, user_id)`，作为 messages/tasks 组合外键目标。

#### `messages`

- 新增 `task_id UUID NULL`，FK tasks(id) ON DELETE SET NULL；
- 组合 FK `(conversation_id, user_id) → conversations(id, user_id) ON DELETE CASCADE`（替换原单列会话外键）；
- 组合 FK `(task_id, user_id) → tasks(id, user_id) ON DELETE SET NULL (task_id)`；
- 部分唯一索引 `UNIQUE(task_id) WHERE task_id IS NOT NULL AND role='user'`；
- `(task_id)` 索引；
- 既有消息 `task_id` 为 NULL，不静默删除。

#### `task_events`

- 组合 FK `(run_id, task_id) → execution_runs(id, task_id) ON DELETE CASCADE`，替换原单列 run_id 外键；
- 保留 `UNIQUE(run_id, sequence_number)`；
- 不引入 Task 级序号列，不写 run_id 为 NULL 的新事件。

### 19.3 Checkpointer 表

- 不由 Alembic 创建；由 `AsyncPostgresSaver.setup()` 创建。
- 初始化通过 `python -m app.agent.checkpoint_cli setup`；测试 fixture 调用同一初始化逻辑。
- 普通应用启动只校验表存在，默认不执行 DDL；生产环境见 9.6 的权限策略。
- 不手写 `checkpoint_*` DDL，不修改其存储格式。

### 19.4 Migration 测试

- 在真实 PostgreSQL 16 上 `alembic upgrade head`。
- 验证所有表、索引、CHECK、部分唯一索引存在。
- 验证两个并发插入活动 Run 只有一个成功。
- 验证从 0002 升级、空白库完整升级、downgrade 到 0002、再次 upgrade。
- 在 0002 阶段插入历史 Task（pending/cancelled、含/不含 idempotency_key、含 total_cost=0），升级后断言：无自动 Run、成本未知、指纹正确回填、历史消息 task_id 为 NULL。
- 验证 ORM metadata 与实际 Schema 一致（`alembic check` 或等价 introspection）。
- 不使用 SQLite 验证事务/并发。

### 19.5 文档同步

Batch 01 实施前将 DATABASE 升到 v1.3.0，记录上述增量；不得只改代码不改文档。本文与 DATABASE/ARCHITECTURE/AGENT_DESIGN/API/SECURITY/DEVELOPMENT 同批更新。

---

## 二十、API 变更、安全边界、可观测性与测试策略

### 20.1 API

Phase 02 实现 API.md 已定义但尚未实现的接口，不新增冲突接口：

| Method | Path | 批次 | 说明 |
|---|---|---|---|
| GET | `/api/v1/tasks/{id}/runs` | B4（读） | Run 历史 |
| GET | `/api/v1/runs/{id}` | B4 | Run 详情 |
| GET | `/api/v1/runs/{id}/events` | B4 | 事件分页/after_sequence |
| GET | `/api/v1/runs/{id}/stream` | B4 | SSE |
| GET | `/api/v1/approvals` | B3/B4 | 待审批 |
| POST | `/api/v1/approvals/{id}/approve` | B3/B4 | 批准 |
| POST | `/api/v1/approvals/{id}/reject` | B3/B4 | 拒绝 |

变更：

- `POST /api/v1/tasks` 响应保持不变，但内部创建 Run；客户端无感。
- 新增错误码 `50302`：`Model provider unavailable/not configured`，用于 Runtime 已启用但千问配置缺失时拒绝创建/派发任务。API.md 需补定义。
- 新增错误码 `40904`：`Idempotency key reused with different request`；同 key 不同规范化请求返回冲突，不静默复用。
- `GET /tasks/{id}` 的 `total_cost` 改为可空，并新增 `cost_status`；未知成本返回 `null`，不得返回 0。
- 补充 `40901`（会话数量上限）到 API.md（R-03）。
- 明确 `before` 与 `page`：`before` 存在时仅允许 `page=1`；`page>1 + before` 返回 422，避免“先过滤再分页”的歧义。
- 不增加 `POST messages`。
- 所有跨用户资源返回 404，不泄露存在性。

### 20.2 安全边界

| 边界 | 措施 |
|---|---|
| 多租户 | Run/Step/ToolCall/Approval 通过 Task JOIN 校验 user_id；不接受客户端 user_id |
| Provider 密钥 | `TASKFORGE_QWEN_API_KEY` 专用变量、`SecretStr`、不落库、不日志、不回显 |
| 其他项目密钥 | 不读取、不复用其他项目 API Key；不使用通用 `OPENAI_API_KEY`/`DASHSCOPE_API_KEY` |
| 工具白名单 | Registry 只注册 calculator/get_current_time；模型不能动态加载 |
| 任意代码/命令 | 不提供 Python/Shell/文件/HTTP 工具 |
| SSRF | Base URL 仅由运维配置；不接受用户 URL；不跟随重定向到任意主机 |
| Prompt Injection | 用户输入、工具结果、未来检索内容均视为不可信；系统提示隔离；计划/工具调用经 Schema 校验 |
| 审批 | 高风险工具必须审批；审批归属校验；超时拒绝 |
| 并发/旧执行者 | DB 租约 + generation + 所有执行侧写入 fence；Checkpointer 写入包装校验 |
| 资源耗尽 | 并发上限、任务超时、Token/步数/工具次数预算、输出截断、SSE 有界队列 |
| 数据保留 | checkpoint 30 天、事件/工具 90 天；清理不使用请求路径 |
| 错误泄露 | 对外只返回错误码与脱敏消息；堆栈只进日志 |

### 20.3 可观测性

- 结构化日志字段：`task_id`、`run_id`、`thread_id`、`step_id`、`tool_call_id`、`lease_generation`、`event_type`。
- 不记录消息正文、工具完整参数、Provider 原始响应、Authorization。
- 关键日志：租约获取/续约失败、fence 拒绝、恢复动作、审批过期、Provider 重试、工具 uncertain、SSE 队列溢出。
- 指标（若后续引入）：运行中 Run 数、排队 pending 数、租约过期接管数、LLM 延迟/错误率、工具失败率、事件写入延迟。
- 健康检查 `/health/ready` 在 DB/Redis 之外，于 Checkpointer 启用时增加 `checkpoint` 项（只校验 Checkpoint 表可访问，不执行 DDL）；不暴露密钥与内部 URL。

### 20.4 测试策略

原则：真实 PostgreSQL、真实 Checkpointer、真实并发；不 mock 数据库；Provider 使用 HTTP 层 Fake（不调用真实千问）。

| 层 | 内容 | 工具 |
|---|---|---|
| 单元 | State reducer/序列化往返、预算、calculator AST、时区、错误分类、SSE 格式化 | pytest |
| 集成 | 任务+Run+USER Message 同事务、活动 Run 唯一、租约竞争、心跳过期接管、**fence 校验与 checkpoint/pending writes 写入的原子性**、checkpoint 往返/恢复/线程隔离、工具两阶段、多次 attempt 历史、幂等、uncertain、审批 interrupt/resume、事件序号并发、取消 | pgserver PostgreSQL 16 |
| Provider | FakeTransport 返回 tool_calls/429/5xx/timeout/usage；重试与错误映射；不访问外网 | httpx.MockTransport |
| SSE | 先订阅后补发、Last-Event-ID、去重、心跳、终态关闭、队列溢出 | ASGITransport |
| 故障注入 | 关闭 Session 模拟崩溃、新 Coordinator 接管过期租约、checkpoint 事务内抛错验证无半写、删除 checkpoint 模拟缺失、审批提交后不 resume | 真实 PG |
| E2E | 创建任务 → pending → running → 工具 → completed → 最终消息 → 事件/SSE | Fake Provider + 真实 PG |
| 回归 | Phase 01 79 项全部保留；更新 Batch 02 “无 Run”断言 | pytest |

测试隔离：

- TRUNCATE 应用表，追加 `execution_steps, tool_calls, tool_results, approvals`。
- Checkpoint 表：按 thread_id 清理或 TRUNCATE `checkpoints, checkpoint_blobs, checkpoint_writes`；**不要** TRUNCATE `checkpoint_migrations`。存在性检查后条件清理，兼容未启用 Checkpointer 的测试。
- 每个测试使用独立 Task/Run/thread_id，避免跨测试污染。
- 不用 SQLite；不以 mock 替代数据库并发验证。

### 20.5 测试命令与门禁

```bash
cd backend
uv run ruff check .
uv run ruff format --check .
uv run mypy app
uv run pytest -q
```

- 新增 Runtime 测试不得减少原有 79 项。
- 任何失败测试不得删除、跳过或以 mock 掩盖。
- Batch 04 结束前执行一次真实 VM PostgreSQL 冒烟（不调用真实千问），清理冒烟数据。

---

## 二十一、四批次实施计划、遗留问题、待确认项与风险

### 21.1 Batch 01 — Runtime Domain / ExecutionRun / Checkpointer 基础设施

| 项 | 内容 |
|---|---|
| 目标 | 建立 Runtime 数据模型、Task+Run 同事务、Checkpointer 生命周期、Fenced 包装；不执行图 |
| 涉及文件 | `backend/pyproject.toml`；`app/core/config.py`；`app/models/{execution_step,tool_call,tool_result,approval}.py`；`app/models/__init__.py`；`app/repositories/{execution_step,tool_call,approval}.py`；`app/repositories/execution_run.py`；`app/services/task.py`；`app/agent/{checkpoint,instance}.py`；`app/main.py` |
| Migration | `0003_runtime_domain`：4 张新表、`execution_runs` 部分唯一索引/恢复索引；不建 checkpoint 表 |
| API | 无新增；`POST /tasks` 内部创建 Run，响应不变 |
| 核心类 | `ExecutionStep/ToolCall/ToolResult/Approval` 模型与 Repository；`CheckpointManager`；`FencedAsyncPostgresSaver`；`AgentState` 基础类型；`checkpoint_cli`；`instance_id` |
| 测试 | 迁移/索引真实 PG；Task+Run 同事务；USER Message 同事务与唯一约束；创建 Run/Message 失败回滚；顺序/并发幂等与不同请求冲突；活动 Run 唯一并发；历史 Task 不补 Run；pending 取消同步 Run/事件；checkpoint setup 幂等/往返/隔离；原子 fencing 并发；79 项回归（更新 Batch 02 断言）；测试 settings 默认 `checkpoint_enabled=False` |
| 验收 | `alembic upgrade head` + 降级通过；任务创建后恰好 1 个 pending Run + 1 条 USER Message；checkpoint 表由 CLI/fixture `setup()` 创建；原子 fencing 并发测试通过；无真实千问调用；Ruff/mypy/pytest 全绿 |
| 禁止项 | 不实现图节点、不调用 Provider、不实现 SSE、不修改 ADR、不建 checkpoint 表 |
| 依赖 | 无；可立即开始 |

### 21.2 Batch 02 — 千问 Provider / Tool Calling / 工具审计

| 项 | 内容 |
|---|---|
| 目标 | 统一 Provider 接口与 Qwen 适配骨架、FakeTransport、Tool Registry、最小工具、工具调用两阶段持久化、审批数据层 |
| 涉及文件 | `app/providers/{base,errors,qwen,factory}.py`；`app/tools/{base,registry,calculator,current_time}.py`；`app/services/{tool_execution,approval}.py`；`app/schemas/tool.py`；测试 `tests/unit/`、`tests/integration/test_tool_calls_db.py` |
| Migration | 无（Batch 01 已建表；若 Batch 01 未建审批表则不得开始本批） |
| API | 无；审批 HTTP 在 Batch 03/04 |
| 核心类 | `BaseProvider`、`QwenProvider`、`QwenProtocolAdapter`、`RetryPolicy`、`ToolRegistry`、`CalculatorTool`、`CurrentTimeTool`、`ToolExecutionService` |
| 测试 | Fake HTTP 返回 tool_calls/usage/429/5xx/timeout；错误分类与退避；calculator 安全边界；时区；两阶段持久化；幂等键复用；pending/running/uncertain 对账；fence 拒绝；不访问外网 |
| 验收 | 用户提供 Qwen 配置后可按协议实现；未提供时只完成接口 + Fake；工具调用真实写 PG；无任意代码/Shell/文件工具；无真实千问 CI 调用 |
| 禁止项 | 不猜测 Base URL/协议；不读取其他项目 Key；不实现 `python_execute`；不使用 ToolNode 绕过审计；不把工具结果只放 State |
| 依赖 | Batch 01；**Qwen 协议与配置确认是真实适配器的硬门槛** |

### 21.3 Batch 03 — Execution Coordinator / 租约 / 恢复 / 图执行

| 项 | 内容 |
|---|---|
| 目标 | 单实例调度、有界并发、DB 租约/心跳、图节点、审批 interrupt/resume、取消、超时/预算、启动恢复、优雅停机 |
| 涉及文件 | `app/agent/{coordinator,manager,graph,state,recovery,budget}.py`；`app/agent/nodes/*.py`；`app/services/run.py`；`app/repositories/execution_run.py`/`task_event.py` 扩展；`app/main.py`；测试 `tests/integration/test_{lease_recovery,approval_flow,cancel}.py`、`tests/agent/` |
| Migration | 无（除非 Batch 01 表结构需修正，必须新迁移，不改历史） |
| API | 无；Batch 03 只做 ApprovalService/interrupt/resume，审批 HTTP 留 Batch 04 |
| 核心类 | `ExecutionCoordinator`、`ExecutionManager`、`AgentRuntime`、`CompiledGraphFactory`、`RecoveryService`、`ExecutionBudget`、`ApprovalService` |
| 测试 | 两执行者竞争租约仅一成功；心跳过期接管；旧 fence 写入拒绝；checkpoint 恢复；中断后审批 approve/reject/expire；取消 pending/running/waiting；停机不断言终态；预算/超时；图节点幂等 |
| 验收 | 单个 pending Run 能完整执行（Fake Provider）；崩溃模拟后从 checkpoint 恢复；不重复执行 completed 工具；waiting_approval 可恢复；无 Worker/MQ；Semaphore 文档明确非跨进程 |
| 禁止项 | 不实现多实例协调；不把内存字典当所有权；不盲目重试 uncertain 非幂等工具；不新增任务级事件序号 |
| 依赖 | Batch 02 |

### 21.4 Batch 04 — Run API / 事件 / SSE / 消息 / E2E

| 项 | 内容 |
|---|---|
| 目标 | 实现 Run 读 API、事件 API、SSE、最终消息、前端类型与端到端验证 |
| 涉及文件 | `app/api/{runs,approvals}.py`；`app/api/router.py`；`app/agent/sse.py`；`app/services/{run_query,message_bridge}.py`；`frontend/src/api/runs.ts`、`types/api.ts`；测试 `tests/api/test_runs_api.py`、`test_sse.py`、`tests/e2e/test_task_runtime_e2e.py` |
| Migration | 无 |
| API | `GET /tasks/{id}/runs`、`GET /runs/{id}`、`GET /runs/{id}/events`、`GET /runs/{id}/stream`、审批三接口；补 40901、50302 文档 |
| 核心类 | `RunQueryService`、`SSEManager`、`MessageBridge`、前端 `runApi` |
| 测试 | 用户隔离；分页/after_sequence；SSE 先订阅后补发/重连去重/心跳/终态关闭/背压；任务创建 user 消息；完成 assistant 消息；事件序号连续；Fake Provider E2E；79+ 回归 |
| 验收 | 真实 PG + Fake Provider 完成“创建任务 → 执行 → 完成 → 消息 → 事件/SSE”；断线重连不丢事件；事件序号无洞；无 SSH/VM 变更；无真实千问 |
| 禁止项 | 不引入 Task 级事件表；不在 SSE 推送 token 级增量；不把 SSE 做成跨实例广播；不新增 POST messages |
| 依赖 | Batch 03 |

### 21.5 Phase 01 遗留问题策略（R-01 至 R-07）

| 编号 | 问题 | Phase 02 策略 | 是否阻塞 |
|---|---|---|---|
| R-01 | Task 级事件无合法序号空间 | 仅使用 Run 级事件；不写 `task_created`；Task 状态由 `tasks.status` 与 Run 事件表达。若未来需要 Task 时间线，新增 `task_activity_events` + `tasks.last_event_sequence` 并提 ADR | 否 |
| R-02 | 无 `POST messages` | 保持不新增；Runtime 通过 MessageService 内部写入；人工发消息需先更新 API.md | 否 |
| R-03 | 会话上限 40901 未在 API.md 列出 | Batch 04 更新 API.md；不改行为 | 否 |
| R-04 | 附件仅保存引用 | 首版工具不读取附件；附件实体批次另行设计 | 否 |
| R-05 | 会话无重命名/删除 | 不属 Runtime；不实现 | 否 |
| R-06 | 任务 running 不可达 | Phase 02 Batch 03 起可达；Batch 01/02 仍不可达，属预期 | 否 |
| R-07 | `before` + page 并存 | 保持现有语义；不在 Runtime 批次修改分页契约 | 否 |

### 21.6 待用户确认事项

**A. 千问平台（阻塞 Batch 02 真实适配器）**

1. API 协议：OpenAI 兼容 / 平台原生 / 其他网关协议？请提供官方接口文档或明确协议名。
2. Base URL 与区域/Workspace 路径（不要提供密钥）。
3. 聊天补全的 HTTP 路径、鉴权 Header 形式。
4. 主模型 ID、工具调用模型 ID；各模型是否支持 Tool Calling、并行工具调用、流式 usage。
5. 请求/响应中 tool_calls、finish_reason、usage、错误码的实际字段。
6. 是否提供真实测试凭据；若没有，Batch 02 仅做 FakeTransport 契约测试，真实联调推迟。
7. 价格配置（可选）；不提供则成本为 NULL + `cost_status='unpriced'`，不记 0。

**B. 设计取舍**

1. 是否确认 Task + 首个 Run 同事务创建（推荐：是）。
2. 是否确认创建任务时写一条 user 消息（推荐：是）。
3. 是否确认新增 `execution_steps.logical_id/plan_version`、`tool_calls` 能力快照字段与活动 Run 部分唯一索引（推荐：是）。
4. 审批超时 30 分钟、任务超时 1800 秒、预算默认值是否接受。
5. Checkpoint 保留 30 天、事件/工具 90 天是否接受。
6. 最终回答超过 32000 字符时截断并标记，是否接受。
7. 生产环境 Checkpointer `setup()` 由应用执行还是管理员预执行。

**C. 未确认前的实施边界**

- Batch 01 可立即开始（不依赖千问）。
- Batch 02 的 Provider 接口、Tool 层、FakeTransport、工具审计可实现；**真实 Qwen 协议适配不得凭猜测编写**。
- 未确认协议前，不得在 `.env.example` 写入具体 URL/模型作为默认值。

### 21.7 风险清单

| 编号 | 风险 | 影响 | 缓解 |
|---|---|---|---|
| RK-01 | LangGraph/Checkpointer API 变更 | 高 | 锁定次版本；升级必须跑 checkpoint/恢复测试 |
| RK-02 | `setup()` 的 `CREATE INDEX CONCURRENTLY` 权限/事务问题 | 中 | autocommit 池；生产预执行；启动校验 |
| RK-03 | 租约过期但旧执行者仍写 checkpoint | 高 | Fenced 包装 + 心跳失租取消；残余竞争记录，不宣称绝对 |
| RK-04 | 工具成功但结果未落库 | 高 | 两阶段 + uncertain + 幂等重试；非幂等人工确认 |
| RK-05 | interrupt 节点重执行导致重复副作用 | 高 | 审批节点不执行工具；审批创建幂等 |
| RK-06 | 业务库与 checkpoint 不一致 | 中 | 业务库为事实来源；恢复对账；终态不恢复 |
| RK-07 | 千问协议/能力未知 | 高 | 列为硬门槛；FakeTransport；不猜测 |
| RK-08 | Token/成本统计不准确 | 中 | 以平台 usage 为准；缺失标记；不编造价格 |
| RK-09 | SSE 进程内丢失 | 中 | DB 补发 + Last-Event-ID；单实例约束 |
| RK-10 | 长时间 LLM 调用导致事件循环阻塞 | 中 | httpx 异步；不执行同步阻塞；心跳独立 |
| RK-11 | 非幂等工具误重试 | 高 | 默认不自动重试；需显式 supports_idempotency |
| RK-12 | 工具输出/事件过大 | 中 | 1MB/4KB 截断；SSE 有界队列 |
| RK-13 | Prompt Injection 诱导工具滥用 | 中 | 白名单、Schema、审批、结果视为不可信 |
| RK-14 | 单实例部署被误扩为多实例 | 高 | 启动检查/部署文档；Semaphore 明确非跨进程 |

### 21.8 是否具备进入 Phase 02 Batch 01 的条件

**具备。** 理由：

- 代码基线、Migration、测试基线已核对。
- Task→Run 事务、租约/fencing、Checkpointer 真实接口、数据模型增量已明确。
- Batch 01 不依赖千问配置，可独立实施与验收。
- 冻结 ADR 未被修改；未引入 Worker/MQ/多 Agent/Milvus。

**不具备进入 Batch 02 真实 Qwen 适配的条件**，直到 21.6 A 的协议、URL、模型与能力信息由用户确认。Batch 02 可先完成接口、FakeTransport、工具与审计，但不得猜测真实协议。

---

**设计结论**：Phase 02 的实施边界、数据模型、LangGraph/Checkpointer 集成、工具审计、审批、调度与恢复语义已定义；Batch 01 可立即开始，Batch 02 的真实千问部分等待确认。本轮到此停止，不进入实施。

---

## 二十二、Batch 02 实施记录（2026-11-27）

### 22.1 已落地范围

| 模块 | 实际位置 | 说明 |
|---|---|---|
| Provider 中立模型 | `app/providers/schemas.py` | `LLMRequest`、`LLMResponse`、`ChatMessage`、`ToolCall`、`ToolResponse`、`TokenUsage`、`ModelCapabilities`、`FinishReason` |
| Provider 错误体系 | `app/providers/exceptions.py` | 认证/限流/超时/不可用/非法请求/非法响应/能力不支持/重试预算耗尽；明确可重试性 |
| Provider 接口 | `app/providers/base.py` | `BaseProvider` 与 `ProtocolAdapter`；Provider 不执行工具、不修改业务状态 |
| 千问 HTTP Provider | `app/providers/qwen.py` | 可配置端点、超时、有界重试、响应校验、Tool Call 解析、Usage；不内置 URL/模型 |
| Provider 工厂 | `app/providers/factory.py` | 配置诊断；无已确认 Adapter 时关闭式失败 |
| 测试替身 | `app/providers/fake.py` | 虚构测试协议、脚本化 HTTP；可为虚构协议生成测试 ID，不用于生产 |
| Tool Registry | `app/tools/registry.py` | 只读白名单、重复注册拒绝、未知工具拒绝、Provider Schema 转换 |
| Calculator | `app/tools/calculator.py` | AST 白名单；无 eval/exec；长度/节点/深度/指数/数值范围限制 |
| Current Time | `app/tools/current_time.py` | zoneinfo、UTC/IANA、ISO 8601、可注入 Clock、路径穿越拒绝 |
| 工具执行服务 | `app/services/tool_execution.py` | 两阶段持久化、幂等、参数指纹冲突、uncertain、attempt 历史、fencing、Run 事件 |
| 真实验证脚本 | `backend/scripts/verify_qwen_tool_calling.py` | 显式 opt-in；验证数学/时间两场景；默认不运行 |

目录采用 `app/providers/` 与 `app/tools/`，与 `DEVELOPMENT.md` 及本文 21.2 的既有
规划一致；没有采用 `app/agent/providers/` 的建议路径，以避免与 `app/agent/` 的图
执行职责混合。

### 22.2 千问硬门槛的实际结论

Batch 02 开工检查确认：

- 当时 `docs/`、`.env.example`、`backend/.env` 与进程环境中均无已确认的千问 API
  协议、Base URL、聊天路径、模型 ID、Tool Calling 能力或测试凭据。
- 因此 Batch 02 初期**没有实现任何具体线上协议 Adapter**，`_CONFIRMED_ADAPTERS` 为空；
  Batch 02-D 已根据架构设计方确认的 OpenAI Compatible 协议实现并登记
  `openai_compatible` Adapter。真实网络调用仍需用户本地 API Key 与显式验收开关。
- `QwenProvider` 的传输、重试、错误分类、Usage、能力检查与 Tool Call 解析通过
  `FakeProtocolAdapter` + `FakeTransport` 完整验证；这不等于真实模型验收。
- 真实模型验收状态为 **CLOSED**：协议、Base URL、请求路径、模型与能力已由架构
  设计方在 Batch 02-D 确认；用户本地配置 API Key 并开启验收开关后，Calculator 5187
  与 Current Time UTC/Asia/Shanghai 两场景均通过，真实 Usage 与持久化证据已记录。

### 22.3 工具执行语义校准

1. 调用开始与结果持久化是两个独立短事务；工具执行不持有数据库事务。
2. 两个事务都在 `execution_runs` 行锁下校验 `(owner, lease_generation)`、活动状态、
   数据库租约有效期和 Task/User 归属；旧执行者无法写入新执行者的工具记录。
3. 旧 generation 的 `running` 调用由接管者通过 `reconcile_stale_running` 标记为
   `uncertain`，插入独立 `tool_results` 行并写事件；不写成 `failed`。
4. 同一 generation 且未超时的重复调用直接拒绝；超时或旧 generation 的幂等工具
   可以在写入 uncertain 后认领新的物理 attempt。
5. 参数变化会生成不同幂等键；若逻辑调用 ID 或幂等键指向不同 `request_hash`，
   直接拒绝而不是复用。
6. 审批工具、high/critical 风险工具在本轮没有审批链路时拒绝执行，并留下
   `tool_call_rejected` 审计；不模拟审批成功。声明 `has_external_side_effects=true`
   的工具同样被默认策略拒绝。
7. 模型返回的 `tool_call_id` 只作为单次响应的关联 ID；逻辑调用 ID 由 Run、模型
   轮次、调用位置与模型 ID 派生，不能作为跨 Run 全局标识。

### 22.4 与 v1.1.0 的差异

- 未新增 Migration；Batch 01 的表结构已满足本批次需求。
- 未实现完整 Agent Graph、Coordinator、审批 API、SSE、恢复扫描、租约心跳。
- Calculator/Current Time 的 `max_retries` 设为 3：确定失败默认不自动重试，但
  `uncertain` 在幂等工具上允许有界重试。该值与本文默认值一致。
- 真实千问未接入，因此本文 14.4 的流式接口、14.9 的成本计算与显式能力探测命令
  仍未实现；不得以“接口已预留”宣称已完成。
- 跨 Run 幂等复用尚未接入：`tool_calls.cross_run_idempotency_key` 保留 NULL，当前只
  实现 Run 内复用。该列与索引保留给 Batch 03 在 Coordinator/恢复语义明确后接入。