# Phase 02 / Batch 04 / 04-A 实施报告

| 项目 | 内容 |
|---|---|
| 批次 | 04-A：Run API、Approval API、最终 assistant Message |
| 实施日期 | 2026-11-28 |
| 开工基线 | `HEAD=a8353a04601d8eb84d0e761c6fb9ff274de3048f`，03-D 已由用户手动提交，工作树 clean |
| 开工测试 | 524 passed；Ruff/mypy/Alembic/Checkpoint CLI 通过 |
| 最终测试 | **561 passed**（原 524 项全部保留；新增 37 项，其中 Final Closure Review 新增 9 项） |
| Migration / 依赖 | 无新增 Migration；无新增依赖；Alembic head 仍为 `0003_runtime_domain` |
| 生产 Runtime | 仍默认关闭；本轮验收仅在临时库显式注入 FakeProvider |
| Git 写操作 | 无；未执行 add/commit/push/reset/clean/checkout |
| 最终结论 | **PARTIAL**（代码与验收通过；只读审计命令意外暴露 `.env` 中的 Qwen API Key，需用户先轮换凭据再归档） |

---

## A. Git 基线与变更范围

开工只读检查确认：

```text
branch: main
HEAD:   a8353a04601d8eb84d0e761c6fb9ff274de3048f
git status --short: clean
git diff --check: 无输出
uv lock --check: Resolved 102 packages
```

HEAD 为 03-D 最终提交，包含 524 项测试基线。工作区无无法解释的修改；未执行任何 Git 写操作。

新增文件：

```text
app/api/runs.py
app/api/approvals.py
app/schemas/common.py
app/schemas/run.py
app/schemas/approval.py
app/services/run_query.py
app/services/approval_query.py
app/services/public_view.py
app/services/message_bridge.py
scripts/verify_batch04a_public_api.py
tests/api/test_runs_api.py
tests/api/test_approvals_api.py
tests/api/test_openapi_batch04a.py
tests/integration/test_final_message_db.py
tests/unit/test_public_view.py
docs/PHASE_02_BATCH_04A_REPORT.md
```

修改文件：

```text
app/api/{deps,router}.py
app/repositories/{approval,message}.py
app/services/{approval,finalization,message}.py
docs/API.md
```

未修改：冻结 ADR、历史 Migration、`.env`、前端、SSE、真实 Provider、Worker/MQ/Celery、Milvus/Embedding/RAG。

## B. 正式 API 契约

本轮实现（已同步 `docs/API.md` v1.4.0）：

| Method | Path | 认证 | 说明 |
|---|---|---|---|
| GET | `/api/v1/tasks/{id}/runs` | JWT | Run 历史，`page`/`page_size` |
| GET | `/api/v1/runs/{id}` | JWT | Run 详情 |
| GET | `/api/v1/runs/{id}/steps` | JWT | 执行步骤，`plan_version`/分页 |
| GET | `/api/v1/runs/{id}/tool-calls` | JWT | 工具调用，分页 |
| GET | `/api/v1/runs/{id}/tool-results` | JWT | 工具结果，`tool_call_id`/分页 |
| GET | `/api/v1/approvals` | JWT | 审批列表，`status` 默认 pending，分页 |
| GET | `/api/v1/approvals/{id}` | JWT | 审批详情 |
| POST | `/api/v1/approvals/{id}/approve` | JWT | 批准，body `{reason?}` |
| POST | `/api/v1/approvals/{id}/reject` | JWT | 拒绝，body `{reason?}` |

所有成功响应使用 `{code:0,message:"success",data:...}`；错误使用既有 `AppError` 映射。
`page_size` 最大 100；排序均有稳定次级 UUID 键。

不实现：`/runs/{id}/events`、`/runs/{id}/stream`（04-B）、任何前端接口。
Step/Tool 三个路径是在用户明确批准契约缺口后新增，并已同步 API.md；未修改 ADR。

## C. Run Query Service

`app/services/run_query.py` 提供只读查询：

- `list_runs_for_task`：先按 `Task.user_id + deleted_at` 验证 Task，再查询 Run。
- `get_run`：Run JOIN Task，按当前用户过滤；不存在或他人资源统一 404。
- `list_steps` / `list_tool_calls` / `list_tool_results`：先验证 Run 归属，再查询。
- `tool_call_id` 过滤必须同时匹配本 Run；跨 Run/跨用户返回 404。
- 不获取租约、不续约、不创建事件、不触发 Agent/Graph、不修改任何状态。
- 不按裸 UUID 授权；execution_runs/steps/tool_calls/tool_results 没有 user_id 列，
  一律通过 Task JOIN 隔离。
- 不采用 N+1：ToolResult 查询一次 JOIN ToolCall 取得公开工具名；列表均分页。

## D. Step / ToolCall / ToolResult 查询

公开 Schema：

- Step：`id/logical_id/plan_version/step_index/step_type/name/description/status/
  attempt_count/error_message/started_at/completed_at`。
- ToolCall：`id/tool_name/tool_version/logical_call_id/status/risk_level/
  requires_approval/retry_count/input/started_at/completed_at`。
- ToolResult：`id/tool_call_id/attempt_number/outcome/output/error_type/
  error_message/execution_time_ms/created_at`。

不公开：

- `input_data`/`output_data`/`depends_on` 等内部步骤数据；
- `request_hash`、幂等键、模型 Tool Call ID、lease/fence；
- `raw_response`、原始 Provider 响应、内部异常堆栈。

工具参数/输出采用按工具显式白名单：

```text
calculator:      expression / (expression,value,value_type,display,precision)
get_current_time: timezone  / (timezone,iso8601,utc_iso8601,utc_offset_seconds)
unknown tool:    空参数、空输出
```

## E. 用户权限隔离

- 所有新路由复用 `get_current_user`（JWT Bearer）。
- Service/Repository 内完成 Task JOIN 用户过滤，而非只在 Route 检查。
- Task/Run/Step/ToolCall/ToolResult/Approval 跨用户统一 404，不泄露存在性。
- Approval 决策使用认证用户 ID，不接受 body/user_id；不信任 resume payload。
- 错误响应只含统一错误码/脱敏消息，不含 traceback、SQL、密钥或文件路径。
- 测试覆盖：A 用户读取 B 的 Task/Run/Step/Tool/Approval，以及 A 对 B 的审批
  approve/reject。

## F. Public Response Schema 与 Token Usage

- 所有响应使用 Pydantic Schema；不直接序列化 ORM。
- 公开 Run 字段严格限制为 API.md 定义；`execution_owner`、`thread_id`、
  `lease_generation`、`heartbeat_at`、`lease_expires_at` 不公开。
- Token Usage 使用 API.md 字段名 `prompt_tokens/completion_tokens/total_tokens`：
  - 内部 `input_tokens/output_tokens` 映射；
  - `usage_reported=false` 或无效历史数据 → `null`，绝不写成 0；
  - 合法已上报零 Token → `0`；
  - 无模型调用 → `token_usage=null`；
  - 不公开 calls/attempt 计数、预算预占事件或成本伪值。
- Approval `request_data` 最小披露：工具名、逻辑调用 ID、风险等级、已知工具白名单参数；
  不返回 request_hash、幂等键、完整内部参数。
- 原始 task_events / Checkpoint / Agent State 不进入公开响应。

## G. 分页与查询性能

- 继续使用 `page`（≥1）/`page_size`（1–100），响应包含 items/total/page/page_size/
  total_pages。
- Run 历史排序：`run_number ASC, id ASC`；Step：`plan_version, step_index, id`；
  ToolCall：`created_at, id`；ToolResult：ToolCall.created_at, tool_call_id, attempt。
- 分页一致性：执行中持续新增的记录可能出现在后续页；每次请求按数据库当前快照查询，
  UUID 次级排序防止同时间戳抖动；不宣称跨页强一致快照。
- 查询均使用现有索引：`(task_id, run_number)`、`(run_id, status)`、`(run_id, plan_version)`、
  `idx_tool_calls_run_id`、`UNIQUE(tool_call_id, attempt_number)`、审批 `(user_id,status)`。
- 无新增索引需求；`alembic check` 无新操作。

## H. Approval HTTP API

- 列表/详情均按 `Approval.user_id` + `Task.user_id` 双重隔离；跨用户 404/空列表。
- 决策调用现有 `ApprovalService.decide`，Route 不重写状态机。
- 决策事务锁顺序：Task → Run → ToolCall → Approval。
- 新增 `populate_existing=True`：初始读取命中旧快照后，拿到行锁必须刷新数据库当前值，
  防止并发 approve/reject 都返回 200。
- 批准前额外校验：
  - Task/Run 仍为 active；
  - ToolCall 仍存在、属于同 Run、request_hash 与审批一致、状态为 pending。
- 过期审批：服务提交 expired 后 HTTP 返回 409；不执行工具。
- 已取消/终态任务：即使审批行异常仍为 pending，也拒绝批准。
- 重复相同决策幂等返回 200；冲突决策 409/40902。
- 响应成功仅表示决策已持久化，不表示工具已执行；工具恢复仍由 Recovery/lease TTL 驱动。
- 未增加审批决策后的进程内唤醒：当前设计不能绕过 lease/Semaphore，保留 TTL+扫描，
  在风险中记录延迟。

## I. 审批恢复唤醒策略

本轮未实现“审批决定后立即唤醒”。原因：

- 03-D 的等待 Run 仍持有未过期 lease；直接 resume 会绕过有效租约语义；
- 必须走 Recovery 的槽位/Fencing/用户级原子准入；
- 在 HTTP 请求内直接调用 Graph resume 被禁止。

因此保持：决策事务提交 → lease 自然过期 → Recovery 扫描 → 新 generation 接管 →
`Command(resume=...)`。审批 API 返回不承诺立即执行；验收等待该路径完成。

## J. 最终 Assistant Message

- 新增 `MessageBridge`，只在图外成功终态事务内调用：
  - 仅 Task 有 `conversation_id` 时写入；
  - 内容来自 `tasks.final_answer`，类型 markdown；
  - 失败/取消/无 Conversation/Conversation 已删除 → 不写消息；
  - 不在 Graph 节点中提前写最终消息。
- 复用 `MessageService` 的会话行锁、计数、标题与用户归属；不单独提交。
- 会话锁在 Task→Run 之后获取；`created_at` 在获得会话锁后采样数据库时间，保证同一
  Conversation 并发完成的最终消息排序稳定。
- 成功终态顺序：验证门禁 → final_answer → assistant Message → `assistant_message_created`
  审计事件 → `run_completed` → Task/Run completed → COMMIT。
- 消息正文截断到 32000 字符并保留 `metadata.truncated/original_length` 语义；
  当前 Finalization 已先限制 32000，正常不会触发。

## K. 消息原子性、幂等性与数据库身份

采用**确定性 UUID 主键**（不新增 Migration）：

```text
FINAL_MESSAGE_NAMESPACE = uuid5(NAMESPACE_URL, "taskforge:final-assistant-message:v1")
message_id = uuid5(FINAL_MESSAGE_NAMESPACE, "task:<task_id>")
```

- `messages.id` 主键提供数据库级重复插入保护；
- 同一 Task 的重试/恢复/多个 finalization 调用派生同一 UUID；
- Task/Run 行锁与 completed 条件保证只有一个事务能写终态；
- 插入前按 `task_id + user_id + role='assistant'` 查找历史消息：
  - 内容一致 → 复用，不追加；
  - 内容不同 → `FinalMessageConflictError`，终态转 `finalization_blocked:assistant_message_conflict`，
    保留历史消息，不覆盖、不伪造 completed；
- 不依赖进程内集合，不按内容相同判断新增。

数据库现状说明：`messages` 没有 assistant 专用部分唯一索引，也没有 run_id；确定性
主键是本轮无需 Migration 的数据库级身份方案。应用路径不会生成随机 UUID 的最终
assistant 消息；历史/异常行由上述查找拦截。

## L. 历史数据兼容性

- 03-D 及更早的 completed Task 不会自动回填 assistant Message。
- 旧 completed Task 再次调用 Finalization 返回 `already_terminal`，不写消息。
- 无 Conversation 的新/旧 Task 均不自动创建 Conversation。
- 已有 assistant 消息的 Task 不删除、不改写；内容一致复用，内容不一致受控失败。
- 不批量修改原 `taskforge` 业务库任何历史记录。

## M. COMMIT 歧义回归

使用真实 PostgreSQL `AsyncSession.commit()` 前后故障注入：

| 场景 | 验证 |
|---|---|
| COMMIT 前失败 | Task/Run 仍 running；无消息、无 `run_completed`；重试后恰好一条消息 |
| COMMIT 已成功但调用方见异常 | DB completed 且恰好一条消息；重试 `already_terminal`；不重复事件/消息 |
| 数据库暂时不可用 | 返回 retryable；不猜测终态；不写 FAILED；恢复后按真实事实核对 |
| Recovery 补写最终 Checkpoint | 不重跑 Graph/模型/工具；补写终态并只创建一条消息 |
| 旧 generation | fence 校验拒绝，不能创建消息 |
| 取消 vs 完成 | 只产生一个合法终态；completed → 一条消息，cancelled → 无消息 |

## N. 数据库锁顺序

| 流程 | 锁顺序 |
|---|---|
| Task 创建 | User → Task/Run → Conversation |
| 审批创建 | Task → Run → ToolCall → Approval |
| 审批决策 | Task → Run → ToolCall → Approval（本轮补齐） |
| 取消 | Task → Run → ToolCall → Approval |
| 成功终态 + 消息 | Task → Run → Conversation |
| 失败终态 / 工具收尾 | Task → Run → ToolCall |

- 最终消息写入未引入反向依赖：Conversation 之后不再获取 Task/User 锁。
- 同一 Conversation 两个 Task 并发完成时，会话行锁串行化消息写入与时间戳采样。
- 真实并发测试：approve/reject 单赢家、approve/cancel、approve/expiry、
  cancel/finalization、同一 Conversation 两个 Task 完成、同 Task 两个 finalization。

## O. OpenAPI 与错误处理

- 新增路由全部注册 `response_model`，使用 `SuccessEnvelope[T]` / `PageData[T]`；
- JWT 使用现有 HTTPBearer Security；
- 路由声明 401/404/409/422 错误 Schema；
- `summary` 由函数名生成，`description` 不再包含内部执行细节；
- `ApprovalDecisionRequest` 设置 `extra="forbid"`，客户端不能提交
  `status`、`resume`、`execution_owner` 等任意字段；
- OpenAPI 测试验证路径、JWT、分页最小值/最大值、响应字段白名单；
- 原有认证/Conversation/Task 路径仍注册；
- 全局 `AppError` 处理器保持统一响应；500 不泄露 traceback/SQL/文件路径/凭据。

## P. SSE 前置契约（仅核对，不实现）

- `task_events.sequence_number` 为 Run 级单调序号；本轮未新增事件作用域。
- 本轮新增 `assistant_message_created` 内部审计事件；SSE 白名单不得直接公开。
- 内部事件仍包括 `budget_initialized`、`llm_attempt_reserved`、
  `llm_attempt_confirmed`、验证缓存/恢复细节，04-B 必须使用独立公开白名单。
- 最终 `run_completed`/`assistant_message_created` 与最终消息在同一事务，04-B 可据此
  推导“消息已就绪”。
- 本轮未新增 SSE Endpoint、客户端或推送循环。

## Q. 测试矩阵

最终 **561 项**：原 524 项全部保留，新增 37 项（初版 28 项 + Closure Review 9 项）：

| 文件 | 新增/变化 | 覆盖 |
|---|---:|---|
| `tests/api/test_runs_api.py` | 8 | Run 列表/详情、分页、Token Usage（含部分缺失）、Step、ToolCall、ToolResult、隔离、只读不取租约 |
| `tests/api/test_approvals_api.py` | 4 | 列表/详情、批准/拒绝、幂等、冲突、过期、取消、跨用户、并发 |
| `tests/api/test_openapi_batch04a.py` | 2 | 新路由、JWT、分页约束、响应字段白名单、旧契约 |
| `tests/integration/test_final_message_db.py` | 20 | 消息原子性、确定性 UUID、冲突行、COMMIT 歧义、Recovery、旧 generation、取消竞争、同会话排序、历史兼容 |
| `tests/unit/test_public_view.py` | 3 | 工具白名单、未知/部分 Usage 不写 0、合法零、确定性 UUID |

关键测试映射：

| 场景 | 测试 |
|---|---|
| 跨用户 Run/Step/Tool | `test_run_list_and_detail_are_user_scoped`、`test_steps_are_public_safe_and_scoped`、`test_tool_calls_and_results_hide_internal_fields` |
| 分页上限/稳定排序 | `test_run_history_pagination_orders_by_run_number`、`test_run_pagination_limits_and_stable_fields` |
| 查询不取租约 | `test_read_apis_never_acquire_or_renew_lease` |
| 未知 Usage/零 Token | `test_token_usage_never_fabricates_zero`、`test_public_token_usage_never_fabricates_zero` |
| 审批幂等/冲突/过期/取消 | `test_list_and_decision_are_user_scoped_and_sanitized`、`test_reject_and_expired_approval`、`test_cancelled_task_cannot_be_approved` |
| 审批并发单赢家 | `test_validation_and_concurrent_decisions` |
| 最终消息原子/幂等 | `test_success_creates_one_final_message_in_terminal_transaction`、`test_concurrent_finalization_creates_exactly_one_message` |
| COMMIT 歧义 | `test_commit_failure_before_commit_leaves_no_message_then_retry_creates_one`、`test_commit_succeeded_but_caller_saw_error_never_duplicates_message` |
| Recovery/旧 generation | `test_recovery_supplement_creates_final_message_without_rerun`、`test_old_generation_cannot_create_final_message` |
| 取消/完成竞争 | `test_cancel_and_terminal_race_keeps_message_consistent` |
| 同会话消息顺序 | `test_two_tasks_in_one_conversation_keep_message_order` |
| 历史兼容 | `test_existing_historical_assistant_message_is_not_duplicated`、`test_deleted_conversation_does_not_block_terminal_commit` |
| OpenAPI | `test_openapi_registers_new_apis_with_jwt_and_schemas`、`test_openapi_pagination_and_approval_constraints` |

## R. VM 真实验收与清理

全部使用 Linux/VM PostgreSQL 16.16 隔离临时数据库；FakeProvider，无真实千问。

| 脚本 | 结果 |
|---|---|
| `verify_batch03a_runtime.py` | 10/10 PASS |
| `verify_batch03b_agent_graph.py` | 9/9 PASS |
| `verify_batch03c_verification.py` | 11/11 PASS |
| `verify_batch03d_approval_recovery.py` | 16/16 PASS |
| `verify_batch04a_public_api.py` | **17/17 PASS** |

04-A 覆盖：注册/登录、Conversation、Task、Runtime 自动领取、FakeProvider Graph、
Task/Run 完成、Run/Step/Tool 查询、最终 assistant Message、Approval 列表/详情/
批准/拒绝、跨用户隔离、重复批准幂等、拒绝不执行工具、OpenAPI。

临时数据库精确创建/删除；无 `taskforge_03*` 残留；未触碰原 taskforge/ShopPilot；
未执行 TRUNCATE；验收脚本本身未输出密码/API Key/Token。

## S. Migration 与依赖

- 无新增 Migration；Alembic head `0003_runtime_domain`。
- `alembic check`：`No new upgrade operations detected`。
- `uv.lock`：102 packages，`uv lock --check` 通过。
- `messages` 现有 PK/索引满足确定性 UUID 主键方案；不新增 assistant 部分唯一索引。
- 未修改历史 Migration；未新增依赖。

## T. 剩余风险与限制

1. 审批决策后不立即唤醒：依赖 lease TTL + Recovery 扫描；API 响应不代表工具已执行。
2. 最终消息身份依赖应用生成的确定性 UUID；数据库没有“Task 最多一条 assistant”
   的通用部分唯一索引。MessageBridge 会核对确定性主键、角色、Task、Conversation、
   用户与内容，并拒绝重复/不一致历史行；但绕过 Bridge 的任意写库仍不受 DB 约束。
3. Conversation 在终态前被软删除时不写最终消息；Task 仍可 completed。
4. 分页为数据库当前快照，执行中新增记录可能出现在后续页；不宣称跨页强一致。
5. Token Usage 字段名沿用 API.md 冻结名；未知或部分缺失为 null（不把已知下界伪装成
   完整累计值），前端需按可空处理。
6. 失败/取消任务不写 assistant 消息（冻结设计）。
7. 无公开 POST messages；人工消息仍需先更新正式契约。
8. 外部工具副作用仍为 at-least-once + uncertain，不承诺 exactly-once。

## U. 04-B 强制交接条件

04-B（SSE）必须：

- 只使用 Run 级序号与稳定的公开事件白名单；
- 排除 `budget_initialized`、`llm_attempt_reserved`、`llm_attempt_confirmed`、
  验证缓存、恢复调度、内部 ToolCall 细节等非公开事件；
- 保证先订阅、后补历史、再切实时；`Last-Event-ID` 去重；
- 终态事件与最终 assistant Message 同一业务事实；
- 通过 Task JOIN 校验用户归属；
- 不修改 04-A 的 Run/Approval 响应字段，不泄露 execution_owner/lease/thread_id；
- 不宣称跨实例实时广播；单实例进程内 SSE 仍受 Semaphore 语义约束。

## V. 最终验收结论

**PARTIAL（代码/功能验收通过，凭据事件待处理）**

04-A 的 Run/Step/ToolCall/ToolResult 查询、Approval 列表/详情/批准/拒绝、最终
assistant Message、用户隔离、公开 Schema、OpenAPI 与真实 PostgreSQL HTTP 集成
验收均完成。原 524 项测试全部保留，最终 **561 passed**；Ruff/mypy/Alembic/
Checkpoint CLI 通过；03-A/B/C/D VM 验收 10/9/11/16 通过；04-A 验收 17/17 通过。

安全边界核对：

| 边界 | 结果 |
|---|---|
| 新接口认证 | 全部使用 JWT `get_current_user`；无匿名绕过 |
| 用户隔离 | 统一经 `Task.user_id` JOIN；跨用户 404/空列表 |
| 凭据 | 未将真实凭据写入代码、文档、报告或数据库；但一次只读 `.env` 审计命令将 Qwen API Key 输出到了本会话终端，未调用、未落盘、未提交，建议立即轮换后再归档 |
| 生产 Runtime | 默认关闭；验收仅在隔离库显式注入 FakeProvider |
| 外部副作用 | 未调用真实千问、ShopPilot 或其他项目服务 |
| 数据库 | 仅创建/删除本轮及既有验收脚本精确命名的临时库；原业务库未变更 |
| Migration / 依赖 | 无新增；历史 Migration/冻结 ADR 未改 |
| 数据披露 | 公开字段白名单；不返回 lease/fence/thread_id/request_hash/原始响应 |
| 可靠性语义 | 调度为 at-least-once + 幂等；不承诺工具副作用 exactly-once |
| 测试真实性 | 未删除/跳过测试；数据库集成使用真实 PostgreSQL，不用 mock 替代 |

最终门禁命令与结果：

| 命令 | 结果 |
|---|---|
| `uv lock --check` | `Resolved 102 packages` |
| `uv run pytest -q` | **561 passed in 225.35s** |
| `uv run ruff check app tests migrations scripts` | `All checks passed!` |
| `uv run ruff format --check app tests migrations scripts` | `188 files already formatted` |
| `uv run mypy app` | `Success: no issues found in 119 source files` |
| `alembic upgrade head` / `alembic check`（隔离临时库） | 迁移成功；`No new upgrade operations detected.` |
| `app.agent.checkpoint_cli setup` / `check`（隔离临时库） | `checkpoint setup: ok` / `checkpoint check: ok` |
| `git diff --check` | 无输出 |
| 临时库残留检查 | 无 `taskforge_%` 临时库 |

说明：完整 pytest 结束后，`pgserver` 在解释器退出阶段的日志清理器向已关闭流写入了一条
`ValueError: I/O operation on closed file` 堆栈；出现在 `561 passed` 之后，进程退出码为 0，
不属于测试失败，也不影响断言结果。定向测试与 04-A 验收出现同一无害清理日志。

无新增 Migration/依赖；生产 Runtime 仍默认关闭；未调用真实千问；未进入 04-B；
未执行任何 Git 写操作。等待架构审查与用户手动 Git 归档。

---

# Final Closure Review（04-A 归档前最终审查）

## Final Closure A. Git 基线与变更范围

只读检查记录：

```text
branch: main
HEAD:   a8353a04601d8eb84d0e761c6fb9ff274de3048f
log:    a8353a0 feat(agent): 实现审批、恢复及可靠的终结机制
git diff --cached --stat: 空
```

本轮起始工作区 clean；现在保留 04-A 的全部实现与文档变更。没有覆盖、丢弃或提交
已有修改。当前工作区为 8 个已跟踪修改 + 16 个未跟踪新文件（含本报告），与交付
范围一致。未执行任何 Git 写操作。

## Final Closure B. 三项已批准决策

| 决策 | 落实位置 | 边界 |
|---|---|---|
| D04A-01 公开 Step/Tool API | `app/api/runs.py`；`docs/API.md` 5.5–5.7 | 仅 `steps`、`tool-calls`、`tool-results` 三个只读端点，无其他新契约 |
| D04A-02 最终消息确定性 UUID | `app/services/message_bridge.py` | UUIDv5，不新增 Migration；不宣称数据库对任意 assistant 行有 Task 级唯一约束 |
| D04A-03 Token 公开字段 | `app/schemas/run.py`、`app/services/public_view.py` | `prompt_tokens`/`completion_tokens`/`total_tokens`；内部字段名不变；未知/部分缺失为 null |

三项均已写入 API 契约或实施报告，并保持冻结决策的适用边界。

## Final Closure C. 确定性 UUID 与消息幂等

- Namespace：`UUID5(NAMESPACE_URL, "taskforge:final-assistant-message:v1")`。
- 派生输入包含明确的最终消息类型标识与 `task:<task_id>`。
- 不依赖随机数、时间戳、`hash()` 或进程内缓存；同一 Task 跨进程重启生成相同 UUID。
- 不同 Task 的 UUID 独立；单元测试验证稳定性和 Task 隔离。
- 生产代码只有 `MessageBridge` 生成最终 assistant 消息；`TaskService` 只生成 USER 消息。
- 已有行必须同时满足：assistant 角色、同一 Task、同一用户、同一 Conversation、
  `markdown` 类型、内容与当前可信 `final_answer` 一致。
- 确定性主键被错误角色、其他 Task、其他 Conversation 或不同内容占用时，抛出
  `FinalMessageConflictError`，终态转为合法 blocked failed，绝不覆盖/删除/静默忽略。
- 历史同 Task 的 assistant 行：
  - 恰好一条且完全一致 → 复用，不追加；
  - 多条 → 冲突；
  - 任意不一致 → 冲突；
  - 会话已删除 → 不写、不恢复会话。
- 真实主键竞争：插入使用 savepoint；`IntegrityError` 后重新读取确定性主键并核对，
  一致则复用，不一致则冲突；不再把永久唯一键冲突误报为无限 retryable。
- `assistant_message_created` 只在本次真正插入时追加；复用历史行不伪造“已创建”事件。

限制：确定性主键只约束遵守本派生规则的写入路径，不等同于数据库对任意 assistant
写入施加 Task 级唯一约束；未新增该索引/Migration。

## Final Closure D. Task/Run/Message 原子事务

`finalize_success` 在同一数据库事务内完成：

1. Task → Run 行锁与归属/租约/状态校验；
2. 重新读取持久化验证事实、版本、证据与 Deadline；
3. `MessageBridge` 生成/复用最终 assistant Message；
4. `assistant_message_created`（仅新消息）与 `run_completed` 审计事件；
5. `tasks.final_answer`、Task completed、Run completed、owner/lease 清理；
6. 单次 COMMIT。

`MessageService` 只 flush，不 commit；消息内容来自 `tasks.final_answer` 的可信结果，
不重新调用模型。失败、取消、无 Conversation、已删除 Conversation 均不会生成成功
消息。`already_terminal` 只做幂等短路，不按历史缺失消息判定数据损坏或回填。

## Final Closure E. COMMIT 歧义回归

使用真实 PostgreSQL 与 `AsyncSession.commit()` 前后故障注入：

| 场景 | 验证 |
|---|---|
| COMMIT 前异常 | Task/Run 仍 running，final_answer 为空，无消息/终态事件；重试原子补写，恰好一条消息 |
| COMMIT 已成功但调用方见异常 | DB 已 completed，恰好一条消息、一次 `run_completed`；重试 `already_terminal`，不覆盖 |
| COMMIT 结果不明确后数据库不可达 | 返回 retryable，不猜结果、不写 failed、不重复消息；DB 恢复后核对事实 |
| Recovery 补写 | 不重跑 Graph/模型/工具，只补终态并恰好一条消息 |
| 旧 generation | 未通过 fence/lease，不能创建消息 |
| 取消 vs 完成 | 单赢家；completed → 一条消息，cancelled → 无消息 |

## Final Closure F. 锁顺序与消息序号

- 创建 Task：User → Conversation（MessageService）。
- Finalization/成功消息：Task → Run → Conversation。
- 取消：Task → Run → ToolCall → Approval。
- 审批创建/决策：Task → Run → ToolCall → Approval。
- Recovery 终态补写：Task → Run → Conversation。
- 不存在反向依赖或循环锁；消息写入不持有锁调用外部服务。
- Conversation 行锁串行化 `message_count`、`last_message_at` 和最终消息时间戳；
  `created_at` 在获得会话锁后使用数据库 `clock_timestamp()`；排序为
  `(created_at, id)`；同一会话两个 Task 并发完成不会重复或相互覆盖。
- 未通过增大超时掩盖死锁；真实 PostgreSQL 并发测试通过。

## Final Closure G. 公开数据投影

公开响应均经显式 Schema/白名单：

- Run：仅 API 定义字段；不返回 `execution_owner`、`lease_generation`、
  `lease_expires_at`、`thread_id`、Checkpoint 或事件原始 payload。
- Step：不返回 `input_data`、`output_data`、`depends_on`。
- ToolCall：输入按 calculator/get_current_time 白名单；不返回 request_hash、幂等键、
  model tool call ID、lease/fence。
- ToolResult：输出按工具白名单；不返回 `raw_response`、Provider Header/Response。
- Approval：`request_data` 仅工具名、逻辑调用 ID、风险等级、已知工具白名单参数。
- Token Usage：只映射三个公开字段；不返回预算/attempt/内部事件明细。
- 未知工具默认不返回输入或输出字段；错误文本限制 500 字符，不含 traceback/SQL/凭据。
- 回归测试在工具输入、输出、`raw_response`、审批参数中注入测试专用敏感标记，公开
  响应中均不可见。

## Final Closure H. 用户隔离

- 新端点全部依赖 JWT `get_current_user`；无认证或无效 JWT 返回 401。
- Run/Step/ToolCall/ToolResult 通过 `execution_runs.task_id → tasks.user_id` 与
  `tasks.deleted_at IS NULL` 校验；不信任客户端 user_id。
- Approval 同时按 `Approval.user_id`、`Task.user_id` 过滤；跨用户统一 404/空列表。
- ToolResult 的 `tool_call_id` 必须属于同一已授权 Run；跨 Run/跨用户 404。
- 无差异化错误泄露其他用户资源存在性。
- 已覆盖不存在资源、错误 Task/Run/Approval 关联、跨用户读取和跨用户决策。

## Final Closure I. Approval API

- 列表/详情/批准/拒绝全部复用 `ApprovalService`，Route 不直接 resume Graph 或执行工具。
- 决策锁顺序 Task → Run → ToolCall → Approval；ToolCall 行锁重新校验 request_hash。
- 终态/非活动 Task/Run 拒绝决策；批准要求 ToolCall 仍为 pending。
- 过期审批提交 expired 后返回 409；重复相同决策返回 200；冲突决策 409/40902。
- 请求体 `extra="forbid"`，客户端不能提交 resume/status/user_id 等任意字段。
- HTTP 成功只表示决策已持久化；恢复仍由 lease TTL + Recovery 扫描驱动。
- 未绕过 Semaphore、租约或 Fencing。

## Final Closure J. Conversation 删除语义

- 项目当前没有公开 Conversation 删除 HTTP 接口；数据库中有软删除字段。
- `MessageBridge` 先锁定 `deleted_at IS NULL` 的 Conversation；无有效会话则不写消息。
- 软删除不会恢复会话、不会把消息写到其他会话、不会绕过用户归属。
- Task final_answer 与 completed 仍可提交；不产生孤立新消息。
- 已有消息位于已删除会话时不被重新使用，也不会追加新消息。
- 未提前新增删除 API；数据库外键/ON DELETE 行为按现有 Migration 保持。

## Final Closure K. 分页与 Token Usage

- 所有新列表端点 `page ≥ 1`、`page_size ≤ 100`，有稳定次级排序。
- total/count 与列表使用相同用户约束；无无界读取；Approval 批量加载工具调用。
- Token Usage：合法零 → 0；完全未知 → null；部分缺失 → 三个字段均 null；
  已知完整累计 → 原值；多次模型调用由内部可空累加保证不伪造零。
- 不公开调用次数、预算预占或 attempt 计数；未把下界伪装成完整累计值。

## Final Closure L. OpenAPI 契约

- OpenAPI 注册 9 个 04-A 路径，全部 JWT Security 与响应 Schema。
- 分页约束、ApprovalDecisionRequest `extra=forbid`、响应字段白名单由测试验证。
- 原有认证/Conversation/Task/消息路径仍注册，未发生契约回归。
- 错误响应按列表/详情/决策分组：401/404/409/422 与实现一致。
- `/runs/{id}/events` 与 `/runs/{id}/stream` 仍属 04-B 目标契约，本轮不实现；
  OpenAPI 中不出现，报告明确记录，不用文档掩盖偏差。

## Final Closure M. 测试覆盖矩阵

| 场景 | 对应测试 | 类型 / 基础设施 | 结果 |
|---|---|---|---|
| 确定性 UUID、Task 隔离 | `test_final_message_id_is_deterministic_and_task_scoped` | 单元 | PASS |
| 同 Task 并发 finalization | `test_concurrent_finalization_creates_exactly_one_message` | 集成 / 真 PG / LangGraph / FakeProvider | PASS |
| 同 ID 错误角色 | `test_deterministic_message_id_occupied_by_wrong_role_blocks` | 集成 / 真 PG | PASS |
| 同 ID 内容不一致 | `test_deterministic_message_id_with_different_content_blocks` | 集成 / 真 PG | PASS |
| 同 ID 错误 Conversation | `test_deterministic_message_id_in_wrong_conversation_blocks` | 集成 / 真 PG | PASS |
| 同 ID 属于其他 Task | `test_deterministic_message_id_belonging_to_another_task_blocks` | 集成 / 真 PG | PASS |
| 多条历史 assistant 行 | `test_multiple_historical_assistant_messages_block` | 集成 / 真 PG | PASS |
| 一致历史消息复用、事件不重复 | `test_consistent_historical_message_is_reused_without_new_event` | 集成 / 真 PG | PASS |
| COMMIT 前/后歧义 | `test_commit_failure_before_commit...`、`test_commit_succeeded...` | 集成 / 真 PG / 故障注入 | PASS |
| COMMIT 后数据库不可达 | 上述测试中的 `_UnavailableFactory` 分支 | 集成 / 真 PG / 故障注入 | PASS |
| Recovery 补写、旧 generation | `test_recovery_supplement...`、`test_old_generation...` | 集成 / 真 PG / LangGraph | PASS |
| 取消 vs 完成 | `test_cancel_and_terminal_race_keeps_message_consistent` | 集成 / 真 PG | PASS |
| 同会话两 Task 消息顺序 | `test_two_tasks_in_one_conversation_keep_message_order` | 集成 / 真 PG | PASS |
| 删除会话 | `test_deleted_conversation...` 两个测试 | 集成 / 真 PG | PASS |
| 历史 completed 无消息 | `test_already_terminal_old_task_without_message_is_not_backfilled` | 集成 / 真 PG | PASS |
| Run/Step/Tool 隔离与脱敏 | `test_run_list...`、`test_steps...`、`test_tool_calls...` | API / 真 FastAPI + PG | PASS |
| 分页与 Token Usage | `test_run_pagination...`、`test_token_usage...` | API + 单元 / 真 FastAPI | PASS |
| 审批隔离/并发/过期/取消 | `test_list_and_decision...`、`test_validation...`、`test_reject...`、`test_cancelled...` | API / 真 FastAPI + PG | PASS |
| OpenAPI 契约 | `test_openapi...` 两项 | API / 真 FastAPI | PASS |
| 敏感标记不泄露 | `test_tool_calls_and_results_hide_internal_fields`、`test_tool_public_fields...` | API + 单元 | PASS |

全部测试使用真实 PostgreSQL；Graph 相关测试使用真实 LangGraph/Checkpointer 与
FakeProvider，不调用真实千问。未删除、跳过或弱化原测试。

## Final Closure N. 已确认缺陷与修复

| 编号 | 缺陷 | 根因 | 修复 |
|---|---|---|---|
| FC-01 | 同 Task 已有同 ID 错误角色/错误 Conversation/其他 Task 行时，可能返回 retryable 或错误复用 | Bridge 只查 role/task/user/content，未核对确定性主键占用者及会话，且只取第一条 | 先锁有效 Conversation；按确定性 ID + 全量最多两条 assistant 行核对角色/Task/用户/Conversation/类型/内容；冲突 blocked |
| FC-02 | 历史多条 assistant 行可能被静默当成一条 | `LIMIT 1` | 最多读取两条，多于一条直接冲突，不覆盖/删除 |
| FC-03 | 实际唯一键竞争落入外层 retryable，可能无限重试 | 插入前预检无法覆盖真实并发 | savepoint 内插入；`IntegrityError` 后重读确定性 ID 核对，一致复用，否则 blocked |
| FC-04 | 部分 Usage 缺失时公开已知下界，可能被误认为完整累计 | 未检查 `usage_reported` | `usage_reported=false` 且有调用时三个公开字段均为 null |
| FC-05 | 审批文档示例/403 状态码与实现不一致；OpenAPI 错误分组过宽 | 文档与路由 responses 未同步 | API.md 示例改为最小披露；移除未实现的 403；路由按列表/详情/决策分组 |
| FC-06 | 旧 docstring 仍称“不实现公开审批 API”/决策锁顺序不准确 | 03-D 遗留文字 | 改为当前 04-A 语义与 Task→Run→ToolCall→Approval |

未发现需要新增 Migration、依赖或修改冻结 ADR 的缺陷。

## Final Closure O. 全量测试与 VM 验收

| 门禁 | 实际结果 |
|---|---|
| `uv run pytest -q` | **561 passed in 225.35s**（原 524 全部保留） |
| `uv run ruff check app tests migrations scripts` | `All checks passed!` |
| `uv run ruff format --check ...` | `188 files already formatted` |
| `uv run mypy app` | `Success: no issues found in 119 source files` |
| `uv lock --check` | `Resolved 102 packages` |
| `alembic upgrade head` / `alembic check`（隔离库） | 成功 / `No new upgrade operations detected.` |
| `checkpoint_cli setup` / `check`（隔离库） | `checkpoint setup: ok` / `checkpoint check: ok` |
| `git diff --check` | 无空白错误（仅 Git 的 CRLF 提示） |
| 03-A / 03-B / 03-C / 03-D / 04-A | 10/10、9/9、11/11、16/16、17/17 PASS |

pytest 退出码为 0；`pgserver` 在解释器退出清理阶段出现的
`ValueError: I/O operation on closed file` 日志发生在 `561 passed` 之后，不是测试
失败，也不影响断言结果。验收临时数据库精确创建/删除；本报告生成前检查无
`taskforge_%` 残留；未触碰原 taskforge 业务库或 ShopPilot。

## Final Closure P. Migration / 依赖

- 无新增 Migration；Alembic head `0003_runtime_domain`；历史 Migration 未修改。
- 无新增依赖；`uv.lock` 102 packages。
- 未修改 `.env`；未引入密钥。
- 生产 Runtime 默认关闭（`runtime_enabled=False`、`recovery_enabled=False`）。

## Final Closure Q. 剩余风险

1. 审批决策后仍依赖 lease TTL + Recovery 扫描，不保证 API 返回后立即执行；这是冻结
   安全机制，不以绕过 Semaphore/租约换取延迟。
2. 最终消息确定性 UUID 是应用级业务身份；数据库没有 assistant 的 Task 级部分唯一
   索引。绕过 MessageBridge 的任意写库仍不受约束；当前生产路径只有 Bridge。
3. Conversation 在终态前软删除时不写最终消息；历史 completed Task 不自动回填。
4. 分页是数据库当前快照，执行中新增记录可能出现在后续页；不承诺跨页强一致。
5. Token Usage 部分缺失统一为 null，前端必须按可空处理；不显示内部预算/attempt。
6. 外部工具副作用仍为 at-least-once + uncertain，不承诺 exactly-once。
7. SSE、真实千问 E2E、前端业务页仍属后续批次；本轮未实现。
8. 审计过程凭据事件：`.env` 中的 Qwen API Key 被一次只读检查命令输出到本会话终端；
   未调用、未落盘、未提交，但必须由用户轮换后才能归档。

## Final Closure R. 04-B SSE 强制交接条件

- 只使用 Run 级 `sequence_number`，事件白名单显式构造；不得直接序列化
  `task_events.event_data`。
- 必须隔离 `budget_initialized`、`llm_attempt_reserved`、`llm_attempt_confirmed`、
  验证缓存/恢复调度/租约控制等内部事件。
- 通过 Task JOIN 校验用户归属；禁止跨用户订阅。
- 先订阅、再补历史、再切实时；`Last-Event-ID` 去重；终态关闭连接。
- 终态事件与最终 assistant Message 使用同一业务事实；不得在 SSE 层另造消息。
- 不修改 04-A 的 Run/Approval 公开字段；不泄露 execution_owner/lease/thread_id/
  request_hash/原始 Provider 数据。
- 单实例进程内 SSE，不宣称跨实例广播。

## Final Closure S. 最终归档结论

**PARTIAL（代码与验收门禁通过；凭据轮换待用户确认）**

三项批准决策正确落实；确定性 UUID/历史冲突/真实主键竞争均有回归；Task/Run/Message
同事务；COMMIT 歧义不重复消息；锁顺序无已知阻断缺陷；公开投影与用户隔离通过；
Approval 不绕过 Runtime 安全机制；OpenAPI 与 API.md 一致；原 524 项 + 新增 37 项
共 **561 passed**；VM 验收 10/9/11/16/17 全部通过；无新增 Migration/依赖；生产
Runtime 默认关闭；未调用真实千问；未执行 Git 写操作；未进入 04-B。

唯一未关闭项是审计过程安全事件：一次只读 `.env` 检查命令将 Qwen API Key 输出到了
本会话终端。该值未写入代码、报告、日志文件或数据库，未用于任何外部请求，也未提交
Git；但凭据已经暴露于会话，必须由用户立即轮换后再归档。因此本轮不能报告 CLOSED。

等待用户轮换凭据、架构审查与手动 Git 归档。