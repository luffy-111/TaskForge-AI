# TaskForge AI 架构审查报告

| 项目 | 内容 |
|---|---|
| 文档版本 | v1.0.0 |
| 文档状态 | 审查完成 |
| 审查日期 | 2026-11-25 |
| 审查范围 | 八份设计文档的独立技术审查 |
| 审查人角色 | 资深 Python 后端工程师 / 数据库架构师 / Agent 系统架构师 |

---

## 一、审查范围

本次审查覆盖以下文档的全部内容，并建立跨文档的模块依赖和数据流理解：

| 文档 | 审查重点 |
|---|---|
| REQUIREMENTS.md | 功能需求与可靠性承诺的匹配度 |
| ARCHITECTURE.md | 进程内执行可靠性、并发控制、恢复机制 |
| DATABASE.md | 表结构、约束、索引、并发、幂等、生命周期 |
| AGENT_DESIGN.md | State 设计、Reducer、工作流、循环终止、Checkpoint |
| API.md | 接口幂等、SSE 断线恢复、错误码 |
| SECURITY.md | Token 机制、数据隔离、文件安全 |
| DEVELOPMENT.md | 工程结构、Session 生命周期、测试可行性 |
| DECISIONS.md | ADR 一致性与冻结边界 |

审查方法：
1. 逐文档完整阅读，不依赖上一轮验收报告结论。
2. 跨文档追踪关键链路：任务创建 → Agent 执行 → 工具调用 → 状态持久化 → 崩溃恢复。
3. 针对五个核心故障场景进行推演分析。
4. 区分架构缺陷、实现风险和优化建议，不为追求零问题而过度设计。

---

## 二、总体评价

### 2.1 设计优点

1. **职责边界清晰**：Checkpoint（图状态）与业务数据库（业务实体）分离原则正确，Milvus（向量）与 PostgreSQL（元数据）职责划分合理。
2. **安全意识到位**：用户隔离、工具白名单、路径防护、Prompt Injection 防护覆盖面完整。
3. **架构克制**：未引入独立 Worker、消息队列、多 Agent 等过度设计，符合首版定位。
4. **冻结决策一致**：文档间技术选型和架构决策无冲突。

### 2.2 核心缺陷概述

尽管文档级设计完整，但从**实际崩溃恢复和并发执行**角度推演，发现以下系统性缺陷：

1. **执行可靠性存在真实断点**：任务创建到 Agent 启动之间的崩溃窗口未处理；恢复检查只扫描 RUNNING 状态，遗漏 PENDING 和 WAITING_APPROVAL；缺少执行所有权（租约）机制，无法防止同一 Run 被重复执行。
2. **外部副作用的 exactly-once 未被正确承诺**：文档默认"工具失败可重试"，但未区分幂等工具与非幂等工具的模糊结果恢复策略，存在非幂等副作用重复执行风险。Checkpointer 不能保证外部工具副作用的 exactly-once。
3. **并发控制薄弱**：事件序号生成、状态更新、Token 轮换、登录计数等关键路径缺少原子性设计。
4. **Agent 状态机存在缺陷**：add reducer 在重规划时导致状态膨胀；缺少全局步数和 LLM 调用上限；Replanner 绕过 Plan Validator 形成低效循环。

### 2.3 问题统计

| 严重程度 | 数量 | 说明 |
|---|---|---|
| P0 | 4 | 重大执行可靠性缺陷，可能导致任务丢失或副作用重复 |
| P1 | 16 | 影响核心业务正确性、可靠性或架构实现 |
| P2 | 9 | 影响维护性、扩展性或工程质量 |
| P3 | 3 | 一般优化建议 |

**结论**：当前设计**不具备直接进入 Phase 01 Batch 01 的条件**，需先完成 P0/P1 问题的文档修复。所有修复均不需要修改已冻结的 ADR。

---

## 三、P0 问题（重大执行可靠性缺陷）

### P0-001：任务创建与 Agent 启动之间的崩溃窗口未处理

| 项目 | 内容 |
|---|---|
| 严重程度 | P0 |
| 文档位置 | ARCHITECTURE.md 5.6/5.7；DEVELOPMENT.md 3.4 TaskService 示例 |
| 具体问题 | `create_task` 先提交 Task/Run 到数据库，再调用 `agent_service.start_execution`（内部 `asyncio.create_task`）。若进程在两步之间崩溃，Run 停留在 PENDING 状态，而启动恢复检查（5.7）只扫描 RUNNING 状态的 Run，该 Run 永远不会被调度执行。 |
| 发生条件 | Task/Run 已提交数据库，asyncio 任务尚未创建时进程崩溃。 |
| 实际影响 | 任务永久卡在 PENDING，用户看到创建成功但永远不执行，形成静默任务丢失。 |
| 推荐修复方案 | 1. 启动恢复检查覆盖 PENDING + RUNNING + WAITING_APPROVAL 三种状态；2. PENDING Run 按"创建时间超过调度阈值"重新调度；3. 将提交与启动设计为可重入：启动操作本身幂等，重复调度安全。 |
| 是否需要修改 ADR | 否 |

### P0-002：缺少执行所有权（Execution Ownership）与租约机制

| 项目 | 内容 |
|---|---|
| 严重程度 | P0 |
| 文档位置 | ARCHITECTURE.md 5.2（ExecutionManager）、5.7（恢复检查） |
| 具体问题 | 执行所有权仅存在于进程内存（`running_tasks` 字典），数据库层面没有 owner 标记和租约。服务重启、滚动部署、恢复重入时，无法防止同一 Run 被两个执行上下文同时接管。 |
| 发生条件 | 1. 滚动重启时旧进程延迟退出，新进程已开始恢复同一 Run；2. 恢复逻辑被重复触发；3. 用户操作与恢复流程并发。 |
| 实际影响 | 同一 Run 重复执行，工具副作用重复，状态互相覆盖，审计记录混乱。 |
| 推荐修复方案 | 1. execution_runs 表增加 `execution_owner`（实例 ID）、`lease_expires_at`、`heartbeat_at` 字段；2. 通过条件 UPDATE 原子获取执行权：`UPDATE ... SET owner=?, lease=now()+interval '60s' WHERE id=? AND (lease_expires_at < now() OR owner IS NULL)`；3. 执行期间定期心跳续约；4. 恢复检查只接管租约已过期的 Run。 |
| 是否需要修改 ADR | 否 |

### P0-003：外部工具副作用的模糊结果恢复策略缺失

| 项目 | 内容 |
|---|---|
| 严重程度 | P0 |
| 文档位置 | DATABASE.md 5.3；ARCHITECTURE.md 5.10；AGENT_DESIGN.md 8.6 |
| 具体问题 | 文档对"工具执行成功但数据库记录失败"的恢复策略是"标记 failed 并允许重试"。该策略未区分工具幂等性：对非幂等工具（HTTP POST、文件写入、外部副作用），结果未知时盲目重试会重复产生副作用。**Checkpointer 只能恢复图状态，不能保证外部工具副作用的 exactly-once。** |
| 发生条件 | 外部工具已在服务端产生效果，但 tool_results 未写入即崩溃；恢复流程将其视为失败并重试。 |
| 实际影响 | 非幂等副作用重复执行（重复请求、重复写入、重复通知），属于不可恢复的数据正确性问题。 |
| 推荐修复方案 | 1. tool_calls 增加 `uncertain` 结果状态（区别于 failed）：RUNNING 超时且结果未知的调用进入 `uncertain`，而非直接 failed；2. 恢复策略按工具属性分流：幂等工具允许自动重试，非幂等工具进入人工确认队列或按预配置策略（跳过/终止）处理；3. 明确文档承诺：系统提供 at-least-once 调度 + 幂等去重，不承诺外部副作用 exactly-once。 |
| 是否需要修改 ADR | 否 |

### P0-004：恢复检查遗漏 PENDING 与 WAITING_APPROVAL 状态

| 项目 | 内容 |
|---|---|
| 严重程度 | P0 |
| 文档位置 | ARCHITECTURE.md 5.7；AGENT_DESIGN.md 8.7 |
| 具体问题 | `startup_recovery` 仅查询 `RunStatus.RUNNING`。除 P0-001 的 PENDING 遗漏外，WAITING_APPROVAL 状态的 Run 也未纳入启动检查：审批超时机制（30 分钟自动拒绝）依赖某种触发器，但文档未说明服务重启后由谁继续执行超时判定。 |
| 发生条件 | 服务重启时存在 PENDING 或 WAITING_APPROVAL 的 Run；审批在停机期间过期。 |
| 实际影响 | PENDING 任务丢失；WAITING_APPROVAL 任务的审批超时语义在重启后失效，任务可能永久挂起。 |
| 推荐修复方案 | 1. 启动检查覆盖 PENDING/RUNNING/WAITING_APPROVAL；2. WAITING_APPROVAL 不自动恢复执行，但需校验审批有效性：已过期的审批按超时拒绝处理并推进状态机；3. 审批超时判定设计为"惰性判定 + 定时扫描"双通道，不依赖内存定时器。 |
| 是否需要修改 ADR | 否 |

---

## 四、P1 问题（核心业务正确性与可靠性）

### P1-001：task_events.sequence_number 并发生成存在竞争条件

| 项目 | 内容 |
|---|---|
| 严重程度 | P1 |
| 文档位置 | DATABASE.md 6.2 |
| 具体问题 | 序号通过"SELECT MAX + 1"生成，并行节点同时写事件时两个事务读到相同 max_seq，导致唯一约束冲突或事件写入失败。 |
| 发生条件 | 并行步骤同时产生事件。 |
| 实际影响 | 事件丢失、SSE 序号不连续、断线重连丢事件。 |
| 推荐修复方案 | tasks 表增加 `last_event_sequence` 字段，通过 `UPDATE tasks SET last_event_sequence = last_event_sequence + 1 WHERE id=? RETURNING last_event_sequence` 原子分配序号（行锁保证）。 |
| 是否需要修改 ADR | 否 |

### P1-002：tasks 与 execution_runs 缺少乐观锁/版本控制

| 项目 | 内容 |
|---|---|
| 严重程度 | P1 |
| 文档位置 | DATABASE.md 3.5/3.6 |
| 具体问题 | 状态更新为读取-修改-写入模式，无版本控制。用户取消、Agent 完成、恢复接管并发时状态互相覆盖。 |
| 发生条件 | 取消与完成并发；恢复与用户操作并发。 |
| 实际影响 | 已取消任务被标记完成，状态机被破坏。 |
| 推荐修复方案 | 两表增加 `version` 字段；状态变更使用条件 UPDATE（`WHERE id=? AND version=?`），冲突时抛并发异常并重新评估状态机。 |
| 是否需要修改 ADR | 否 |

### P1-003：tool_calls 幂等键作用域不清且 running 状态处理阻塞恢复

| 项目 | 内容 |
|---|---|
| 严重程度 | P1 |
| 文档位置 | DATABASE.md 3.8；SECURITY.md 3.7 |
| 具体问题 | 1. 幂等键含 run_id，跨 Run 重试时无法去重，作用域未明确（执行内幂等 vs 跨执行幂等）；2. `execute_with_idempotency` 遇到 running 状态直接抛异常，崩溃恢复时 running 多为僵尸状态，导致恢复流程被阻塞。 |
| 发生条件 | 任务重试/重规划；崩溃恢复遇到 running 调用。 |
| 实际影响 | 副作用重复或恢复卡死。 |
| 推荐修复方案 | 1. 明确两级幂等：Run 内幂等键（含 run_id）防重复调度；跨 Run 幂等键（task_id + step_logical_id + tool + params）防重试副作用，按工具 supports_idempotency 选用；2. running 状态增加僵尸判定：started_at 超过 timeout + 缓冲即允许回收。 |
| 是否需要修改 ADR | 否 |

### P1-004：execution_steps.depends_on 数组缺乏引用完整性

| 项目 | 内容 |
|---|---|
| 严重程度 | P1 |
| 文档位置 | DATABASE.md 3.7 |
| 具体问题 | `depends_on UUID[]` 无法建立外键，重规划删改步骤后依赖关系可能指向不存在的步骤。 |
| 发生条件 | 重规划重建步骤。 |
| 实际影响 | DAG 依赖校验失效，执行顺序错误。 |
| 推荐修复方案 | 首版采用应用层校验：Plan Validator 强制校验依赖步骤存在且属于同一 Run；文档明确该约束由应用层保证。后续如需强约束再引入关联表。 |
| 是否需要修改 ADR | 否 |

### P1-005：工具重试缺少退避策略与可重试错误分类

| 项目 | 内容 |
|---|---|
| 严重程度 | P1 |
| 文档位置 | AGENT_DESIGN.md 5.1；DATABASE.md 3.8 |
| 具体问题 | 定义了 max_retries 但无重试间隔、退避策略、可重试错误类型，参数错误等不可重试错误也会被重试。 |
| 发生条件 | 工具失败重试。 |
| 实际影响 | 无意义重试、雪崩风险。 |
| 推荐修复方案 | ToolDefinition 增加 `retry_policy`（backoff 类型、base/max delay、retryable_errors）；参数校验类错误禁止重试。 |
| 是否需要修改 ADR | 否 |

### P1-006：工具超时后服务端实际执行状态未知

| 项目 | 内容 |
|---|---|
| 严重程度 | P1 |
| 文档位置 | ARCHITECTURE.md 5.4；AGENT_DESIGN.md 5.1 |
| 具体问题 | `asyncio.wait_for` 超时只取消客户端等待，服务端（如 HTTP 接口）可能已处理请求。按 failed 重试会重复副作用。 |
| 发生条件 | HTTP 工具客户端超时但服务端已受理。 |
| 实际影响 | 重复副作用。 |
| 推荐修复方案 | 超时结果归类为 `uncertain`（与 P0-003 统一处理）；只有明确收到失败响应才标记 failed。 |
| 是否需要修改 ADR | 否 |

### P1-007：AgentState 的 add reducer 在重规划时导致状态膨胀与执行混乱

| 项目 | 内容 |
|---|---|
| 严重程度 | P1 |
| 文档位置 | AGENT_DESIGN.md 2.1/2.2 |
| 具体问题 | `pending_steps` 使用 add reducer，REPLANNING 生成新计划时旧步骤不会被清除，新旧步骤混杂且状态无限膨胀，Checkpoint 持续变大。 |
| 发生条件 | 每次重规划。 |
| 实际影响 | 重复执行旧步骤、状态错误、Checkpoint 膨胀。 |
| 推荐修复方案 | `pending_steps` 改为覆盖式 reducer（重规划整体替换）；`completed_steps` 保留 add 作为历史；可选引入 `plan_version` 隔离不同版本计划。 |
| 是否需要修改 ADR | 否 |

### P1-008：缺少全局最大执行步数与 LLM 调用次数限制

| 项目 | 内容 |
|---|---|
| 严重程度 | P1 |
| 文档位置 | AGENT_DESIGN.md 2.1（ExecutionBudget）、3.x 工作流 |
| 具体问题 | 仅有 Token/时间/replan 限制，无最大执行步数和 LLM 调用次数限制。PLANNING ↔ PLAN_VALIDATION、Verifier ↔ Replanner 之间可能形成不计入 replan_count 的循环。 |
| 发生条件 | 计划持续校验失败；节点间异常循环。 |
| 实际影响 | 无限循环、Token 失控。 |
| 推荐修复方案 | ExecutionBudget 增加 `max_steps`、`max_llm_calls`；AgentState 增加 `step_count`、`llm_call_count`；每个节点入口强制预算检查，超限 FAILED。 |
| 是否需要修改 ADR | 否 |

### P1-009：Replanner 绕过 Plan Validator 形成低效循环

| 项目 | 内容 |
|---|---|
| 严重程度 | P1 |
| 文档位置 | AGENT_DESIGN.md 3.1/3.2.7；ARCHITECTURE.md 3.2 |
| 具体问题 | 工作流为 REPLANNING → EXECUTION，重规划结果未重新校验。无效计划（循环依赖、工具不存在）直接进入执行并再次失败。 |
| 发生条件 | Replanner 生成无效计划。 |
| 实际影响 | 无效执行与资源浪费。 |
| 推荐修复方案 | 工作流修正为 REPLANNING → PLAN_VALIDATION → EXECUTION，并纳入重规划计数与全局步数限制。 |
| 是否需要修改 ADR | 否 |

### P1-010：Milvus 同步补偿缺少同步状态跟踪与重试上限

| 项目 | 内容 |
|---|---|
| 严重程度 | P1 |
| 文档位置 | DATABASE.md 7.3/7.4 |
| 具体问题 | 仅通过 `vector_id 为空` 识别未同步记录，无同步状态、失败原因、重试次数字段；删除方向同步失败无补偿查询机制；故障时可能无限重试。 |
| 发生条件 | Milvus 持续不可用。 |
| 实际影响 | 补偿任务失控、同步状态不可观测。 |
| 推荐修复方案 | memories 表增加 `sync_status`、`sync_retry_count`、`last_sync_error`、`synced_at`；设最大重试上限（如 10 次）并告警；删除同步复用同一状态机。 |
| 是否需要修改 ADR | 否 |

### P1-011：并发刷新导致 Refresh Token 轮换误判盗用

| 项目 | 内容 |
|---|---|
| 严重程度 | P1 |
| 文档位置 | SECURITY.md 1.3 |
| 具体问题 | 多标签页并发刷新时，第一个请求完成轮换后，第二个请求使用同一旧 Token 会被"盗用检测"判定为攻击并撤销全部会话。 |
| 发生条件 | 正常用户并发刷新。 |
| 实际影响 | 正常用户被强制登出。 |
| 推荐修复方案 | 1. 刷新操作按 session 串行化（SELECT FOR UPDATE）；2. 引入轮换宽限期（如 10 秒）：宽限期内旧 Token 重复刷新返回同一新 Token，超出宽限期才判定盗用。 |
| 是否需要修改 ADR | 否 |

### P1-012：Access Token 撤销机制缺失，登出/改密后仍可访问

| 项目 | 内容 |
|---|---|
| 严重程度 | P1 |
| 文档位置 | SECURITY.md 1.5；DECISIONS.md ADR-008 |
| 具体问题 | 登出仅撤销 Refresh Token，Access Token 在 15 分钟有效期内仍可用；修改密码、强制下线场景同样存在窗口。 |
| 发生条件 | 登出/改密后旧 Access Token 继续调用 API。 |
| 实际影响 | 权限撤销不生效的安全窗口。 |
| 推荐修复方案 | users 表增加 `token_version`，改密/强制下线时递增，Access Token 携带版本号并在校验时比对；保留短有效期作为兜底。该方案与 ADR-008 演进方向一致，不修改冻结决策。 |
| 是否需要修改 ADR | 否 |

### P1-013：SSE 断线重连存在历史补齐与实时订阅之间的事件丢失窗口

| 项目 | 内容 |
|---|---|
| 严重程度 | P1 |
| 文档位置 | API.md 5.4；ARCHITECTURE.md 5.9 |
| 具体问题 | 重连流程为"先查历史事件，再建立订阅"。两步之间产生的新事件既不在历史结果中，也未被订阅捕获，导致丢失。 |
| 发生条件 | 重连间隙恰好产生新事件。 |
| 实际影响 | 前端事件流不连续、状态不一致。 |
| 推荐修复方案 | 先建立订阅（Queue），再按 Last-Event-ID 查询历史并推送，随后切换到实时队列；按事件序号去重；客户端以事件 ID 去重作为最后防线。 |
| 是否需要修改 ADR | 否 |

### P1-014：文件写入场景符号链接防护不完整（TOCTOU）

| 项目 | 内容 |
|---|---|
| 严重程度 | P1 |
| 文档位置 | SECURITY.md 4.1/4.6 |
| 具体问题 | `realpath` 检查与实际写入之间存在时间差，攻击者可在检查后替换为符号链接；新建文件路径检查也无法完全防止中间目录被替换。 |
| 发生条件 | 用户目录下存在或被植入符号链接。 |
| 实际影响 | 文件被写出用户隔离目录。 |
| 推荐修复方案 | 1. 存储路径完全由服务端 UUID 生成，不接受用户路径分量；2. Linux 下使用 `os.open(..., O_NOFOLLOW)` 写入；3. 上传内容禁止符号链接；4. 定期扫描隔离目录。 |
| 是否需要修改 ADR | 否 |

### P1-015：ExecutionManager 并发计数检查与 Semaphore 重复且存在竞争

| 项目 | 内容 |
|---|---|
| 严重程度 | P1 |
| 文档位置 | ARCHITECTURE.md 5.2.1 |
| 具体问题 | `submit_task` 先检查 `len(running_tasks) >= max_concurrent` 再创建任务，与 Semaphore 控制重复且存在检查-创建竞争；超限直接拒绝与 Semaphore 排队语义不一致。 |
| 发生条件 | 高并发提交。 |
| 实际影响 | 并发行为不符合预期。 |
| 推荐修复方案 | 统一由 Semaphore 控制并发，running_tasks 仅用于取消跟踪；明确提交策略（拒绝或排队）；用户级并发通过数据库条件计数或 Redis 原子计数保证。 |
| 是否需要修改 ADR | 否 |

### P1-016：服务关闭时未持久化可恢复状态与释放执行权

| 项目 | 内容 |
|---|---|
| 严重程度 | P1 |
| 文档位置 | ARCHITECTURE.md 5.2.1（shutdown） |
| 具体问题 | shutdown 等待后取消剩余任务，但不更新数据库执行状态、不释放执行租约，工具调用中间状态未处理。 |
| 发生条件 | 优雅停机时有任务在执行。 |
| 实际影响 | 恢复语义不清晰，可能重复执行。 |
| 推荐修复方案 | shutdown 流程：停止接收新任务 → 更新心跳/释放租约 → 等待窗口期 → 未完成任务保持可恢复状态由启动检查接管 → 工具调用按 P0-003 策略处理。 |
| 是否需要修改 ADR | 否 |

---

## 五、P2 问题（维护性与工程质量）

| 编号 | 文档位置 | 问题 | 修复方案 | 是否当前修复 |
|---|---|---|---|---|
| P2-001 | DATABASE.md 3.4 | messages.user_id 冗余但无与 conversations.user_id 的一致性约束 | 创建消息时应用层强制赋值一致 | 是 |
| P2-002 | AGENT_DESIGN.md 2.1 | State 中 Pydantic 对象的 Checkpoint JSON 序列化未验证 | 明确 model_dump/model_validate 序列化约定并补充测试要求 | 是 |
| P2-003 | DATABASE.md 8.7 | Milvus 检索与 is_active 软删除存在最终一致窗口，top_k 可能不足 | 检索后过滤并允许适度 over-fetch | 是 |
| P2-004 | SECURITY.md 1.8 | 登录失败计数读取-修改-写入竞争 | 原子 UPDATE ... RETURNING | 是 |
| P2-005 | API.md 5.4；DATABASE.md 3.11 | SSE 按 run_id 订阅但事件序号按 task_id 递增，语义不一致 | 明确 Run 级 SSE 使用 task_id 序号空间 + run_id 过滤，或调整事件模型 | 是 |
| P2-006 | API.md 4.1 | 创建任务 Idempotency-Key 无数据库存储设计 | tasks 增加 idempotency_key + (user_id, key) 唯一索引 | 是 |
| P2-007 | SECURITY.md 4.4 | 文件名冲突场景说明不足（UUID 目录已基本规避） | 文档明确 UUID 目录隔离策略即可 | 记录 |
| P2-008 | SECURITY.md 2.2 | BaseRepository 假设所有表有 user_id，关联表（runs/steps/tool_calls）无法适用 | 区分直接隔离与 JOIN 关联隔离 Repository | 是 |
| P2-009 | DEVELOPMENT.md 3.6 | 测试 fixture engine 未 dispose、表结构跨测试残留 | session 级 engine + function 级事务回滚 + 测试后 dispose | 是 |

---

## 六、P3 问题（优化建议，记录即可）

| 编号 | 文档位置 | 问题 | 建议 |
|---|---|---|---|
| P3-001 | ARCHITECTURE.md 7.1；DEVELOPMENT.md 2.2 | langgraph/langchain-core 版本约束宽泛 | 由待定-002 在环境搭建时锁定 |
| P3-002 | REQUIREMENTS.md 3.7 | 请求追踪 ID 未贯穿 Agent 节点与工具调用 | AgentState 增加 trace_id 并在 ToolContext 传递 |
| P3-003 | DATABASE.md 3.13 | artifacts.is_public 与严格用户隔离模型存在语义冲突 | 首版建议禁用公开访问或明确公开链接规则 |

---

## 七、已修复问题

以下问题已在对应文档中完成修复（修复内容见各文档"修订记录"及更新章节）：

### 7.1 ARCHITECTURE.md 修复

- P0-001/P0-004：恢复检查扩展为 PENDING/RUNNING/WAITING_APPROVAL 全状态覆盖。
- P0-002：新增执行所有权与租约机制（owner/lease/heartbeat 字段及原子获取流程）。
- P0-003：明确 at-least-once 调度语义，新增 `uncertain` 工具结果状态与按幂等性分流的恢复策略。
- P1-006：工具超时归类为结果未知而非直接失败。
- P1-015：并发控制统一由 Semaphore 负责，明确提交策略。
- P1-016：完善优雅停机流程（停止接收、释放租约、状态接管）。

### 7.2 DATABASE.md 修复

- P1-001：tasks 表增加 `last_event_sequence`，事件序号改为原子分配。
- P1-002：tasks/execution_runs 增加 `version` 乐观锁字段。
- P1-003：tool_calls 幂等键明确两级作用域，running 僵尸回收规则。
- P1-004：depends_on 引用完整性由 Plan Validator 应用层保证。
- P1-005：工具重试策略（退避与可重试错误分类）。
- P1-010：memories 增加同步状态字段。
- P2-001/P2-006：messages 一致性约束说明、tasks.idempotency_key 唯一约束。

### 7.3 AGENT_DESIGN.md 修复

- P1-007：pending_steps 改为覆盖式 reducer。
- P1-008：ExecutionBudget 增加 max_steps/max_llm_calls，State 增加计数字段。
- P1-009：工作流修正为 REPLANNING → PLAN_VALIDATION → EXECUTION。
- P2-002：Checkpoint 序列化约定。

### 7.4 SECURITY.md 修复

- P1-011：刷新串行化 + 轮换宽限期。
- P1-012：token_version 撤销机制。
- P1-014：符号链接与 TOCTOU 防护。
- P2-004：登录计数原子更新。

### 7.5 API.md 修复

- P1-013：SSE 重连改为"先订阅、再补历史、后切实时"流程。
- P2-005：Run 级 SSE 事件序号语义澄清。

### 7.6 DEVELOPMENT.md 修复

- P2-008：关联表 JOIN 隔离 Repository 模式。
- P2-009：测试 fixture 生命周期规范。

---

## 八、未修复问题

| 编号 | 原因 | 处理计划 |
|---|---|---|
| P2-007 | UUID 目录隔离已基本规避文件名冲突，仅需文档说明，非阻塞 | 记录，Phase 01 实现时补充注释 |
| P3-001 | 依赖版本需实际环境验证，属待定-002 流程 | Phase 01 环境搭建时锁定 |
| P3-002 | trace_id 贯穿属于可观测性增强，不阻塞核心链路 | Phase 02 可观测性建设时处理 |
| P3-003 | is_public 语义冲突建议首版禁用公开访问 | 产品确认后处理，首版默认不开放 |

无 P0/P1 问题遗留未修复。

---

## 九、ADR 变更建议

**无需变更任何已冻结 ADR。**

所有 P0/P1 问题均属于实现层设计缺陷，修复方案在既定架构约束内完成：
- 执行所有权与租约是"FastAPI 进程内异步执行"（ADR-010）内部的可靠性补强，未引入独立 Worker 或消息队列。
- token_version 撤销机制符合 ADR-008 已声明的演进方向。
- 工具模糊结果处理未改变工具协议与单主 Agent 架构（ADR-011）。

---

## 十、修复后的文档一致性检查

| 检查项 | 结果 | 说明 |
|---|---|---|
| 1. REQUIREMENTS 与 API 一致 | 通过 | 功能点与接口对应无变化 |
| 2. API 与 DATABASE 一致 | 通过 | 幂等键、事件序号、乐观锁字段与接口语义对齐 |
| 3. DATABASE 与 ORM 设计一致 | 通过 | 新增字段均有对应模型约束说明 |
| 4. AGENT_DESIGN 与 ARCHITECTURE 一致 | 通过 | 工作流修正与执行管理、恢复流程一致 |
| 5. Checkpoint 与业务库职责 | 通过 | 图状态与业务实体仍严格分离，租约属业务实体 |
| 6. Milvus 与 PostgreSQL 职责 | 通过 | 同步状态字段不改变职责边界 |
| 7. 进程内执行可靠性承诺 | 通过 | 明确 at-least-once + 幂等去重，不承诺外部副作用 exactly-once |
| 8. JWT 与 Refresh Token 安全 | 通过 | 并发刷新与撤销窗口已闭环 |
| 9. SSE 断线重连 | 通过 | 订阅优先 + 序号去重，无丢失窗口 |
| 10. 文件路径安全 | 通过 | 服务端路径生成 + O_NOFOLLOW |
| 11. 工具重复执行风险 | 通过 | 两级幂等 + uncertain 状态 + 幂等性分流 |
| 12. 用户隔离覆盖 | 通过 | 直接隔离与 JOIN 关联隔离均有规范 |
| 13. 过度设计检查 | 通过 | 未引入新基础设施组件 |

---

## 十一、是否具备进入 Phase 01 Batch 01 的条件

**结论：修复后具备进入条件。**

| 评估维度 | 结论 |
|---|---|
| P0 问题 | 全部修复，执行可靠性闭环（创建→调度→执行→恢复→停机） |
| P1 问题 | 全部修复，核心业务正确性有保障 |
| P2 问题 | 8/9 修复，剩余 1 项为文档说明级，不阻塞 |
| P3 问题 | 记录，不阻塞 |
| ADR 稳定性 | 无变更，冻结决策保持一致 |
| 过度设计 | 未引入新组件，符合首版克制原则 |

**进入 Phase 01 Batch 01 时的强制要求**：
1. 执行所有权/租约、事件序号原子分配、乐观锁必须在第一批基础设施代码中落地，不得推迟。
2. 工具调用的 `uncertain` 状态与幂等性分流策略必须与 Tool Layer 同步实现。
3. 依赖版本锁定（待定-002）需在环境搭建任务中完成并记录。
4. Embedding 模型（待定-001）不阻塞 Batch 01（长期记忆为 P1 功能），但 Milvus Collection 创建前必须确认。
5. 代码执行工具（待定-003）首版默认不提供，如需提供必须先完成隔离方案安全评审。

---

## 十二、文档修改清单

| 文档 | 修改类型 | 主要内容 |
|---|---|---|
| ARCHITECTURE.md | 修订 | 执行所有权与租约、全状态恢复检查、优雅停机、并发控制统一、工具模糊结果策略 |
| DATABASE.md | 修订 | 事件序号原子分配、乐观锁、幂等键作用域、工具重试策略、记忆同步状态、任务幂等键 |
| AGENT_DESIGN.md | 修订 | Reducer 修正、执行预算扩展、重规划工作流修正、Checkpoint 序列化约定 |
| SECURITY.md | 修订 | 刷新并发控制、token_version 撤销、符号链接防护、登录计数原子化 |
| API.md | 修订 | SSE 重连流程、Run 级事件序号语义 |
| DEVELOPMENT.md | 修订 | 关联表隔离 Repository、测试 fixture 生命周期 |
| REQUIREMENTS.md | 不变 | 无修改 |
| DECISIONS.md | 不变 | 无 ADR 变更 |
| ARCHITECTURE_REVIEW.md | 新增 | 本审查报告 |
