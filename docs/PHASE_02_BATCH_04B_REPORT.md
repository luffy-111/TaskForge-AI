# Phase 02 · Batch 04-B 报告 — Server-Sent Events 与持久化事件重放

| 项目 | 内容 |
|---|---|
| 批次 | Phase 02 · Batch 04-B |
| 日期 | 2026-11-29 |
| 范围 | SSE 公开接口、PostgreSQL 事件重放、Last-Event-ID、公开投影、资源保护 |
| 最终状态 | **CLOSED（04-B 范围内全部强制门禁通过）** |
| 独立未关闭项 | 历史 Qwen API Key 会话暴露事件仍未关闭，不得视为已轮换或已关闭 |

---

## A. Git 基线与变更范围

只读基线检查（无任何 Git 写操作）：

| 命令 | 结果 |
|---|---|
| `git branch --show-current` | `main` |
| `git rev-parse HEAD` | `4687eb80b6277bb0326da359c386bb13f39f96e5`（04-A 最终提交） |
| `git status --short`（开工时） | 工作区干净 |
| `git diff --check` | 退出码 0 |
| `uv lock --check` | `Resolved 102 packages` |
| Alembic heads | `0003_runtime_domain` |

变更文件：

| 类型 | 文件 |
|---|---|
| 新增 | `backend/app/schemas/event.py` |
| 新增 | `backend/app/services/public_event.py` |
| 新增 | `backend/app/services/event_query.py` |
| 新增 | `backend/app/services/sse.py` |
| 新增 | `backend/scripts/verify_batch04b_sse.py` |
| 新增测试 | `tests/unit/test_public_event.py`、`tests/unit/test_sse_connection_manager.py`、`tests/integration/test_sse_streaming_db.py`、`tests/api/test_sse_api.py` |
| 修改 | `app/core/config.py`、`app/api/deps.py`、`app/api/runs.py`、`app/main.py`、`app/services/public_view.py` |
| 文档 | `docs/API.md`（仅追加实现状态）、本报告 |
| 未修改 | 冻结 ADR、历史 Migration、`.env`、前端、真实 Provider、Worker/MQ/Celery、Milvus |

无新增 Migration，无新增 Python 依赖，生产 Runtime 仍默认关闭。

---

## B. 正式 SSE API 契约

以 `docs/API.md` 5.4 与 `docs/PHASE_02_DESIGN.md` 第十八章为准：

| 项目 | 实现 |
|---|---|
| Method / Path | `GET /api/v1/runs/{run_id}/stream` |
| 认证 | `Authorization: Bearer <access_token>`（JWT）；不接受 Query/Cookie/Last-Event-ID 中的 Token |
| Path 参数 | `run_id: UUID` |
| Query 参数 | 无（不新增游标 Query 参数） |
| 请求头 | `Accept: text/event-stream`、可选 `Last-Event-ID: <int>` |
| 成功 | `200`，`Content-Type: text/event-stream; charset=utf-8` |
| 失败（流开始前） | `400` 非法游标、`401` 未认证/过期、`403` 账户锁定、`404` 不存在/跨用户、`429` 连接超限、`503` 停机中 |
| 响应头 | `Cache-Control: no-cache`、`Connection: keep-alive`、`X-Accel-Buffering: no` |
| 事件格式 | `id: <run 级序号>` + `event: <白名单事件名>` + `data: <JSON>` + 空行 |
| 心跳 | SSE 注释 `: heartbeat`（不占序号、无 id/event/data） |
| 终态 | 终态事件发送并排空后关闭连接 |
| 重连 | `Last-Event-ID` 续传；`retry: 3000` |

产品只冻结了 Run 级 SSE；本轮**不创建** Task 级 SSE，也不提供 WebSocket 替代。

设计取舍（均已由冻结设计允许，不修改契约）：

1. `PHASE_02_DESIGN 18.4` 允许心跳为 `: heartbeat` 或 `event: heartbeat`；本轮采用注释形式，避免客户端把心跳误当业务事件，且不改变 `Last-Event-ID`。
2. `step_started` 的 `name` 不在事件载荷中；查询层对本批次的 step UUID 做一次批量名称补充（单批次一次查询，无 N+1），未发明新事件。
3. `tool_call_completed` 的 `result` 使用 04-A 已验收的 `public_tool_output` 白名单，仅对已知工具公开安全结果；未知工具不公开结果。
4. `step_skipped`、`tool_call_uncertain`、`run_resumed`、`assistant_message_created` 等未在冻结映射表中列出，按默认拒绝原则不公开；客户端可从 Task/Run 查询获得最终状态。

---

## C. 持久化事件来源

- 唯一可靠来源：PostgreSQL `task_events`。内存 Queue、字典、`asyncio.Event`、Redis Pub/Sub、Graph 临时输出均不作为事件可靠性前提。
- 每次轮询使用独立短生命周期 `AsyncSession`；查询、投影完成后立即释放连接，再向客户端发送。
- 查询：`task_events JOIN tasks`，条件 `run_id = ? AND task.user_id = ? AND task.deleted_at IS NULL AND sequence_number > ? ORDER BY sequence_number LIMIT ?`。
- 索引：已有 `UNIQUE(run_id, sequence_number)`（`uk_task_events_run_sequence`）即可完成范围扫描；`run_id` 过滤与排序天然命中。无需新增 Migration。
- 不修改 Task/Run 状态，不获取/续约租约，不触发 Agent 执行。
- 单实例进程内无广播依赖；服务重启、通知丢失、客户端断开后仍可从数据库重放。

---

## D. Event ID 与 Cursor

- `task_events.sequence_number` 为 **Run 级**序号，由 `execution_runs.last_event_sequence` 在 `SELECT ... FOR UPDATE` 行锁下原子递增（`TaskEventRepository.append_run_event`）。
- 该行锁在事务提交时释放，因此**低序号事务必须先提交，高序号事务才能分配/提交**；读者不可能先看到 N+1 而永久跳过低序号 N。新增测试 `test_sequence_allocation_serializes_commit_order` 直接证明第二个写入者阻塞在行锁上、未提交前读者看不到任何事件。
- 事件 ID = 持久化序号，跨进程重启稳定；同一事件重放 ID 不变。
- 服务端内部扫描游标 `scan_cursor` 会越过内部事件；客户端可见的 `Last-Event-ID` 是最后发送的公开事件序号。二者分离，内部事件不会造成重复扫描或后续公开事件丢失。
- 非法游标：格式非 `^[0-9]{1,10}$`、负数、浮点、超过 PostgreSQL INTEGER 上限、大于当前 `last_event_sequence` 一律在响应头之前返回 `400`。
- 事件 ID 是 Run 级裸整数（冻结契约），无法密码学绑定到具体 Run；跨 Run 的数字游标只能被解释为目标 Run 内的位置，所有查询仍强制 `run_id + Task.user_id`，因此不会泄露其他用户数据；恶意更高游标只会造成自身漏读，不影响服务端。

---

## E. Last-Event-ID

- 客户端记录收到的事件 ID，断开后携带 `Last-Event-ID: N` 重连；服务端从 `sequence_number > N` 的持久化事件继续发送。
- 重连不重新执行 Agent、不重置 Task/Run、不重置预算、不获取额外租约、不创建新业务事件。
- 已持久化历史事件重放使用原始稳定 ID；重放与实时读取连续衔接。
- 传输语义为 at-least-once：网络层允许重复投递，客户端必须按事件 ID 去重；SSE 不是事件确认协议。

---

## F. 历史重放与实时衔接

不采用“先查历史、再订阅不可靠通知”的顺序。实现为**同一持久化 Cursor 的连续有界查询**：

1. 按 `sequence_number > scan_cursor` 读取有界批次；
2. 有事件则按顺序发送并推进扫描位置，立即继续查询；
3. 无事件时，在同一短会话内读取 Run 状态与 `last_event_sequence`；
4. 若 `last_event_sequence > scan_cursor`，立即继续查询（事件已提交，必然可见）；
5. 若仍在运行/等待审批，进行可取消等待并发送心跳；
6. 若状态终态且 `last_event_sequence <= scan_cursor`，确认排空后关闭。

终态竞态处理：状态读取发生在空事件查询**之后**。若状态已是终态，则同一终态事务提交的终态事件在随后任何快照中必然可见；代码要求 `last_event_sequence <= scan_cursor` 才关闭，避免“状态已终态但终态事件尚未发送”时提前断开。测试 `test_status_snapshot_after_empty_poll_fetches_terminal_event` 与真实 HTTP 验收共同覆盖。

---

## G. 公开事件类型白名单

白名单显式映射（数据库类型 → SSE 事件名），未列类型一律不公开：

| DB `event_type` | SSE `event` | 公开载荷（仅这些字段） |
|---|---|---|
| `run_started` | `task_started` | `task_id`, `run_id`, `started_at` |
| `plan_created` | `plan_created` | `plan_version`, `step_count` |
| `plan_updated` | `plan_updated` | `plan_version`, `previous_version`, `step_count` |
| `step_started` | `step_started` | `step_id`, `logical_id`, `plan_version`, `attempt_count`, `name` |
| `step_completed` | `step_completed` | `step_id`, `logical_id`, `attempt_count`, `name` |
| `step_failed` | `step_failed` | `step_id`, `logical_id`, `attempt_count`, `name`, `error_message` |
| `tool_call_started` | `tool_call_started` | `tool_name`, `logical_call_id`, `attempt_number` |
| `tool_call_completed` | `tool_call_completed` | `tool_name`, `logical_call_id`, `attempt_number`, `duration_ms`, `result`（工具白名单） |
| `tool_call_failed` | `tool_call_failed` | `tool_name`, `logical_call_id`, `attempt_number`, `error_type`（折叠后的安全分类） |
| `approval_requested` | `approval_requested` | `approval_id`, `tool_name`, `risk_level` |
| `approval_approved` | `approval_approved` | `approval_id` |
| `approval_rejected` | `approval_rejected` | `approval_id`, `reason` |
| `run_completed` | `task_completed` | `final_answer`（≤4000 截断预览）, `usage` |
| `run_failed` | `task_failed` | `error_type`（白名单分类）, `error_message`（≤500） |
| `run_cancelled` | `task_cancelled` | `reason` |
| `error_occurred` | `error` | `error_type`, `message` |

永不直接公开的内部事件（默认拒绝，非黑名单）：

`budget_initialized`、`llm_attempt_reserved`、`llm_attempt_confirmed`、`replan_started`、`verification_completed`、`assistant_message_created`、`run_resumed`、`step_skipped`、`tool_call_uncertain`、`plan_validated`、`memory_retrieved`、`memory_stored`，以及任何未知/未来事件。

---

## H. Public Event Projection

- `app/schemas/event.py` 为每种公开事件定义独立 Pydantic 字段模型；`app/services/public_event.py` 只从 `event_data` 读取白名单键并重建载荷。
- 不直接序列化 ORM；不返回原始 `task_events.event_data`；未知字段无法自动进入公开事件。
- 嵌套对象只按工具级白名单投影（`public_tool_input` / `public_tool_output`）。
- 异常文本统一经 `public_error_message` 截断；工具错误码经 `public_tool_error_type` 折叠，`lease_taken_over` 等内部码不会公开。
- 终态回答使用同一终态事务持久化的 `final_answer_preview`，最多 4000 字符，不做任何 LLM 再调用。
- 明确不公开：API Key、Access/Refresh Token、Authorization、数据库凭据、Provider 请求头、系统 Prompt、隐藏推理、原始 Agent State、Checkpoint、`execution_owner`、`lease_generation`、`lease_expires_at`、`thread_id`、`request_hash`、未脱敏堆栈、内部预算审计。

---

## I. 内部事件隔离

- 采用应用层投影过滤：数据库扫描包含内部事件，`scan_cursor` 必定越过它们；公开事件 ID 出现间隔是正常的，不伪造填充事件。
- 测试覆盖：内部事件与公开事件交错时，后续公开事件仍能获取；内部事件不导致重复无限扫描；终态判断不受影响。
- 专项测试：`test_internal_and_unknown_events_are_never_public`（参数化 13 类内部/未知事件）、`test_public_projection_filters_internal_events_and_keeps_ids`、真实 HTTP 验收中的 `_assert_no_internal` 全文扫描。

---

## J. SSE Wire Format

- UTF-8；`json.dumps(ensure_ascii=False)` 保留中文。
- JSON 编码转义换行；用户文本无法注入新的 `id:` / `event:` / `data:` 字段（测试 `test_format_event_preserves_utf8_and_escapes_injection` 构造 `event: hacked` 文本验证）。
- `event` 名只能来自固定枚举并再次正则校验；`id` 只能是非负整数。
- 单事件大小上限 16 KiB；字段本身已截断，异常超限时发送安全 `error` 帧并关闭。
- 心跳与流级错误帧不带 `id`，不改变 `Last-Event-ID`；错误帧不输出堆栈或数据库原文。

---

## K. JWT 与长连接鉴权

- 复用现有 `decode_access_token` 与用户校验语义（禁用、`token_version`、锁定）。
- 新增 `get_sse_principal`：使用应用级 session factory 打开**短会话**校验后立即关闭，绝不把请求级 `AsyncSession` 带入整个流。
- 连接截止时间 = `min(access_token 到期时间, sse_max_connection_seconds)`；初始一次鉴权不会演变为无限期授权。Token 到期发送 `: token_expired` 后关闭，客户端刷新后携带 `Last-Event-ID` 重连。
- 流内周期性复核 `token_version`、`disabled`、`locked`；撤销/禁用会在一个 `sse_access_recheck_seconds` 周期内关闭连接。这比 REST 请求级校验更及时，但不宣称跨实例实时撤销。
- 不要求 JWT 放入 URL/Query/Last-Event-ID/Cookie；无 Token、无效/过期 Token、用户不存在、跨用户、Task/Run 归属错误均在响应头之前返回正常 JSON 错误。

---

## L. 心跳与轮询

| 配置 | 默认 | 校验 |
|---|---|---|
| `sse_poll_interval_seconds` | 1.0 | `> 0`，`<= 60` |
| `sse_heartbeat_interval_seconds` | 30.0（冻结契约） | `> 0`，`<= 300`，且 `>= poll` |
| `sse_access_recheck_seconds` | 30.0 | `> 0`，`<= 300`，且 `>= poll` |
| `sse_max_connections_per_user` | 5 | `1..100`（API.md / SECURITY.md 冻结 5） |
| `sse_max_connection_seconds` | 900 | `> 0`，`<= 86400` |
| `sse_event_batch_size` | 200 | `1..1000` |
| `sse_retry_milliseconds` | 3000 | `0..60000` |
| `sse_db_error_retries` | 3 | `0..20` |
| `sse_shutdown_grace_seconds` | 2.0 | `0..30` |

- 无新事件时使用可取消 `asyncio.sleep`，不紧凑循环、不持有行锁、不持续持有事务。
- 心跳不创建业务事件、不消耗序号、不改变游标、不写入 `task_events`。
- 数据库短暂不可用时指数退避有限重试；超过上限发送安全 `event: error`（`stream_unavailable`）后关闭，不泄露原始数据库错误。

---

## M. 慢客户端与资源控制

- 每次查询有界批次（默认 200），逐事件发送；不一次性加载全部历史，不使用无界内存 Queue。
- 单事件大小有界；终态回答 4000 字符、错误文本 500 字符、普通字符串 1000 字符。
- 每次查询与发送分离：查询完成、会话释放后才 `yield`，客户端读取缓慢不会延长数据库事务。
- 每用户 5 条并发连接；超出返回 `429`；连接槽位与 Agent Execution Semaphore 完全独立，SSE 不占用执行槽位。
- 连接关闭/断开：配额通过 `ConnectionLease` 幂等释放，绑定在 `SSEResponse.__call__` 的 finally，不依赖异步生成器被 GC 回收。
- 单次 `send` 具有明确上界：`SSEResponse` 对每次 ASGI `send()` 施加 `sse_send_timeout_seconds`（默认 10s）。独立 watchdog 在连接截止时间（token 到期 / 最大生命周期）或停机信号到达时取消整个响应任务；即使 `send()` 永久阻塞，生成器内部检查不运行，连接也有界终止。watchdog 比生成器截止时间晚 `0.5s`，给生成器机会先发送到期注释并正常关闭。
- 慢客户端保护为多层：有界批量/事件大小、单次发送超时、连接最大生命周期、每用户连接上限、独立 watchdog，以及服务端/代理超时。真实 TCP 慢客户端验收与确定性 ASGI send 阻塞故障注入分别记录，不混为一谈。
- 连接配额在响应生命周期结束时由 `ConnectionLease` 幂等释放；单次发送超时、截止时间、停机、客户端断开都不会泄漏槽位。

真实 HTTP 验收证据：5 条并发连接、第 6 条 429、真实 TCP 断开后服务端配额释放并可重建连接、慢读期间应用连接池检出数 `min=0 max=5 avg=1.20`（采样 20 次）。精确的“悬挂点零连接”由集成测试 `test_stream_releases_session_before_yielding`（`engine.pool.checkedout() == 0`）证明。

---

## N. Session 生命周期

- 认证依赖：独立短会话，校验后立即关闭，不经过 `get_db`。
- 事件查询服务：每个 `poll`/`check_access` 使用 `async with session_factory() as session`，查询结束即释放；不 commit、不修改业务状态。
- 发送事件、等待心跳、等待下一轮轮询期间均不持有数据库连接或事务。
- 连接断开/取消：`SSEResponse` 的 finally 同步释放配额，并尝试 `aclose()` 生成器；生成器内部 finally 再次幂等释放。
- 回归证据：`test_stream_releases_session_before_yielding` 在客户端消费事件的悬挂点断言连接池检出为 0；真实验收采样连接池有界。

---

## O. Terminal Event 一致性

- 终态事件只来自已成功提交的业务事务：`run_completed` / `run_failed` / `run_cancelled` 与 Task/Run 状态、`tasks.final_answer`、最终 assistant Message 在同一事务提交。
- 不从内存 `StageOutcome`、未提交状态、Graph 临时结果提前发送成功。
- 成功事件 `task_completed.final_answer` 使用同一事务写入的 `final_answer_preview`；测试 `test_terminal_payload_matches_persisted_message_and_creates_none` 断言其与已持久化 Message 内容一致，且重放不会新增消息。
- 终态读取竞态：空查询后读取状态；只有 `last_event_sequence <= scan_cursor` 才关闭，确保已提交但尚未发送的终态事件不会被提前关闭丢失。
- `waiting_approval` 不是终态：连接保持并正常心跳；审批决策与恢复事件通过后续持久化事件发送。
- SSE 只读取业务事实，不重复 Finalization、不重复生成答案/消息/终态事件；04-A 的确定性 UUID 与 COMMIT 歧义机制保持不变。

---

## P. Approval Event

- `approval_requested` 仅在审批事实持久化后公开；包含 `approval_id`、`tool_name`、`risk_level`，不含 `request_hash`、幂等键、租约/fencing。
- `approval_approved` / `approval_rejected` 来自审批决策事务；过期拒绝以 `approval_rejected` + `reason=expired` 表达。
- 审批决定成功不等于工具已执行；工具执行由 Runtime/Recovery 在租约与状态门禁下完成，SSE 不负责 Command resume。
- 用户只收到自己 Task 的审批事件；跨用户订阅在流开始前 404。
- 重复审批幂等返回既有决策，不会伪造重复业务事件。

---

## Q. 断开与 Shutdown

- 客户端主动断开/TCP 中断/`CancelledError`：停止轮询、释放会话、释放配额；不遗留后台任务，不继续向已断开客户端发送。
- SSE 断开不等于任务取消：验收中客户端在 `approval_requested` 后断开，Agent 在断开期间完成执行。
- 数据库暂时不可用：有限退避重试，仍失败则发送安全 `error` 帧并关闭。
- 应用停机：`SSEResponse` 生命周期结束时释放配额；`app.state.sse.request_shutdown()` 非阻塞通知所有流，`shutdown()` 有界等待（默认 2s，可配置），随后按既有顺序关闭 Runtime/Checkpointer/DB。
- 未为 SSE 引入无限等待阶段；Uvicorn 真实停机在验收中正常完成。

---

## R. 真实 HTTP 流式验收

脚本：`backend/scripts/verify_batch04b_sse.py`

- 真实 Uvicorn（`127.0.0.1` 临时端口）+ 真实 PostgreSQL 临时库 + Alembic + Checkpoint schema + 真实 JWT + 真实 LangGraph Runtime。
- Provider 为 `FakeProvider`；工具为 `calculator` 与验收用 `approval_tool`。**不代表真实千问 E2E**。
- 客户端使用 `httpx` 增量读取 `text/event-stream`；额外连接使用原始 TCP socket，真实关闭底层连接以验证服务端断开处理。
- 临时数据库唯一命名（`taskforge_04b_<hex>`），验收结束精确清理。

通过的 21 项检查：

1. 注册/登录，真实 JWT 鉴权；
2. 创建 Conversation/Task/Run，定位 SSE 端点；
3. 增量收到公开执行事件，内部预算/租约/验证事件未公开；
4. 工具调用事件与工具结果 API 的安全业务结果一致；
5. 成功终态事件、Task.final_answer 与唯一 assistant Message 一致；
6. 终态之后按 Last-Event-ID 重连不再重复发送终态；
7. 非法/越界 Last-Event-ID 在流开始前 400；
8. 客户端在 `approval_requested` 后主动断开；
9. 断开期间 Agent 继续执行，批准后任务完成；
10. Last-Event-ID 续传补发审批决策与后续事件，无内部事件泄露；
11. 重放事件 ID 稳定，重连不重复生成 assistant Message；
12. 拒绝终态通过 SSE 公开，失败任务不写 assistant Message；
13. 同一用户 5 条合法并发连接全部建立；
14. 第 6 条连接被 429 拒绝；
15. 慢客户端期间连接池检出数有界（本次运行 min=0, max=7, avg=1.25）；
16. 等待审批期间发送心跳，心跳不携带事件 ID；
17. 客户端真实断开后服务端配额释放并可重新建立连接；
18. 取消终态通过 SSE 公开，等待审批未被误判为任务结束；
19. 跨用户订阅在响应头之前 404；
20. 停机前建立活跃 SSE 连接（等待审批）；
21. 活跃 SSE 连接期间真实 SIGTERM 触发 Uvicorn graceful shutdown，并在 **0.02s** 内有界完成（信号钩子=True）。

> 确定性 ASGI `send` 阻塞、Token 到期、连接最大生命周期、客户端断开、配额恢复等故障路径由 `tests/unit/test_sse_response_lifecycle.py` 与 `tests/integration/test_sse_streaming_db.py` 故障注入覆盖；真实 TCP 慢读/断开由本脚本覆盖。二者不混称。

---

## S. 完整测试矩阵

| 矩阵 | 覆盖测试 |
|---|---|
| A. API 与认证 | `test_stream_requires_bearer_token`、`test_stream_rejects_invalid_and_expired_tokens`、`test_stream_enforces_run_ownership`、`test_terminal_history_replay_headers_and_filtering` |
| B. SSE 格式 | `test_format_event_preserves_utf8_and_escapes_injection`、`test_heartbeat_and_error_frames_do_not_change_event_id`、API Content-Type 断言 |
| C. 历史重放 | `test_last_event_id_resumes_strictly_after_cursor`、`test_stream_replays_across_batches_in_stable_order`、`test_last_event_id_resume_and_stable_replay`、`test_invalid_last_event_id_fails_before_streaming` |
| D. 并发与竞态 | `test_sequence_allocation_serializes_commit_order`、`test_history_then_realtime_handoff_has_no_loss_window`、`test_status_snapshot_after_empty_poll_fetches_terminal_event`、真实 TCP 断开验收 |
| E. 公开事件安全 | `test_internal_and_unknown_events_are_never_public`、`test_plan_and_step_events_are_summaries_not_raw_prompts`、`test_tool_failed_hides_internal_lease_error_code`、`test_terminal_completed_projects_answer_and_usage_only`、`test_missing_required_fields_are_dropped_not_fabricated`、`_assert_no_internal` |
| F. Terminal Event | `test_terminal_payload_matches_persisted_message_and_creates_none`、`test_terminal_failed_is_sanitized_and_terminal`、真实验收成功/失败/取消终态 |
| G. 生命周期 | `test_heartbeat_is_sent_without_changing_cursor`、`test_revoked_token_version_closes_idle_stream`、`test_shutdown_event_closes_stream_with_comment`、`test_database_errors_are_bounded_and_safe`、`test_stream_releases_session_before_yielding`、`test_sse_response_lifecycle.py`（send 阻塞/截止/停机/断开/配额恢复）、`test_sse_shutdown_hook.py`、连接配额单元测试、真实验收 429/心跳/活跃连接停机 |
| H. 公开投影失败 | `test_corrupt_public_event_emits_safe_error_and_continues`、`test_corrupt_terminal_event_closes_without_fake_success`、`test_missing_required_fields_are_dropped_not_fabricated` |
| I. 回归 | 原 561 项全部保留 + 04-B 新增 65 项 = **626 passed**；03-A/B/C/D、04-A、04-B 验收脚本 |

---

## T. 全量回归

| 命令 | 结果 |
|---|---|
| `uv lock --check` | `Resolved 102 packages` |
| `uv run pytest -q` | **626 passed in 241.00s**（原 561 全部保留） |
| `uv run ruff check app tests migrations scripts` | `All checks passed!` |
| `uv run ruff format --check app tests migrations scripts` | `199 files already formatted` |
| `uv run mypy app` | `Success: no issues found in 123 source files` |
| `uv run alembic check` | `No new upgrade operations detected` |
| `uv run python -m app.agent.checkpoint_cli check` | `checkpoint check: ok` |
| `git diff --check` | 退出码 0（仅 LF→CRLF 提示） |

验收脚本：

| 脚本 | 结果 |
|---|---|
| `verify_batch03a_runtime.py` | 10/10 PASS |
| `verify_batch03b_agent_graph.py` | 9/9 PASS |
| `verify_batch03c_verification.py` | 11/11 PASS |
| `verify_batch03d_approval_recovery.py` | 16/16 PASS |
| `verify_batch04a_public_api.py` | 17/17 PASS |
| `verify_batch04b_sse.py` | **21/21 PASS** |

`pytest` 退出阶段仍出现 pgserver `ValueError: I/O operation on closed file` 清理日志；出现在 `626 passed` 汇总之后，进程退出码为 0。与既有批次一致，不视为测试失败，也未隐藏真实失败。

---

## U. Migration / 依赖

- Alembic head 保持 `0003_runtime_domain`；无新增 Migration，未修改历史 Migration。
- 现有 `uk_task_events_run_sequence (run_id, sequence_number)` 足以支持游标查询，无需新增索引。
- `uv.lock` 保持 102 packages；无新增 Python 依赖。
- SSE 使用已有 Starlette/FastAPI `StreamingResponse`，未引入第三方 SSE 库。

---

## V. 安全边界及未关闭凭据事件

| 边界 | 结果 |
|---|---|
| SSE 认证 | Bearer JWT；无匿名绕过；不接受 URL/Query/Cookie Token |
| 用户隔离 | 查询统一 `Task.user_id` JOIN；跨用户 404 |
| 事件事实来源 | PostgreSQL `task_events`；无内存/Redis 作为唯一来源 |
| 公开数据 | 显式字段白名单；不序列化 ORM/原始 `event_data` |
| 内部信息 | 预算、attempt、租约/fencing、thread_id、request_hash、Checkpoint、Provider 原始响应均不公开 |
| 凭据 | 本轮未读取、打印、复制或传输真实凭据；未调用真实千问 |
| 生产 Runtime | 默认关闭；验收仅在隔离临时库显式注入 FakeProvider |
| 数据库 | 仅创建/删除本轮精确命名的临时库；原业务库未变更 |
| Git | 未执行 `add/commit/push/reset/clean` 等写操作 |
| 依赖/Migration | 无新增；冻结 ADR 未改 |

**独立未关闭事件**：此前 Qwen API Key 曾暴露于会话输出，用户暂时接受该风险。本轮未读取、未打印、未复制该值，未调用真实千问，也未将其记录为已完成轮换或已关闭。该事件继续保持**未关闭**，不因本报告而结案。

---

## W. 剩余风险

1. SSE 连接配额与事件通知均为单实例进程内语义，不具备跨进程全局配额或跨实例实时广播；多实例部署需要额外协调（未在本轮范围）。
2. 当前只有每用户 5 条上限，没有进程级总连接上限。多用户累计增长可能耗尽进程文件描述符/内存。**建议（待批准）**：增加可选 `TASKFORGE_SSE_MAX_TOTAL_CONNECTIONS`（0=不限制，建议生产 200 左右，与 `database_pool_size + max_overflow` 和系统 `ulimit -n` 对齐），超限返回 429。本轮不擅自冻结该全局数值。
3. 流内撤销/禁用检测延迟为 `sse_access_recheck_seconds`（默认 30s）；Access Token 到期仍是最长授权边界。不宣称跨实例实时 JWT 撤销。
4. `Last-Event-ID` 为 Run 级裸整数（冻结契约），无法密码学绑定到具体 Run；跨 Run 游标只可能造成自身漏读，不会泄露其他用户数据。
5. `task_completed.final_answer` 是同一事务持久化的 4000 字符预览；更长回答需通过授权 Task/Message 接口读取完整内容。
6. 未公开 `tool_call_uncertain`、`step_skipped`、`run_resumed` 等默认拒绝事件；这是安全优先的最小公开面，04-C 不应据此推断任务内部细节。
7. 单次 `send` 有 10s 上界，连接有 token/最大生命周期双重截止，并有独立 watchdog；但已进入网络缓冲区的数据无法撤回。客户端仍需按事件 ID 去重。
8. `pytest` 退出阶段 pgserver 日志噪音与既有批次相同，已记录时点与退出码，未误报为测试失败。
9. 工具副作用仍为 at-least-once + uncertain，不承诺外部副作用 exactly-once。

---

## X. 04-C 前端交接契约

| 项目 | 契约 |
|---|---|
| URL | `GET /api/v1/runs/{run_id}/stream`（仅 Run 级） |
| 读取方式 | 使用支持自定义 Header 的 **Fetch + ReadableStream**（或等价库）；原生 `EventSource` 不能设置 `Authorization` |
| 认证 | `Authorization: Bearer <access_token>`；**禁止**把 JWT 放入 URL/Query/Cookie |
| 请求头 | `Accept: text/event-stream`；重连携带 `Last-Event-ID: <number>` |
| 游标作用域 | 每个 Run 独立保存 `Last-Event-ID`；切换 Run 必须使用该 Run 自己的游标 |
| 事件 ID | Run 级整数 `sequence_number`；跨重启稳定；允许出现间隔（内部事件被过滤），不得把间隔当作丢包 |
| 事件类型 | `task_started`、`task_completed`、`task_failed`、`task_cancelled`、`step_started`、`step_completed`、`step_failed`、`tool_call_started`、`tool_call_completed`、`tool_call_failed`、`approval_requested`、`approval_approved`、`approval_rejected`、`plan_created`、`plan_updated`、`error` |
| 公开载荷 | 见本报告 G/H；不得依赖未列字段；`error` 可能是流级安全通知（如 `event_projection_failed`、`stream_unavailable`） |
| 心跳 | `: heartbeat` 注释；忽略之，不更新 `Last-Event-ID`，不当作业务事件 |
| UTF-8 / 分片 | 按 `\n\n` 分帧；使用流式 UTF-8 解码器处理跨 chunk 的半包/多字节字符；不要假设一次 read 等于一个完整事件 |
| 去重 | 按事件 ID 去重；传输允许重复投递 |
| 游标推进 | 只有成功解析并处理完该事件后，才把 `Last-Event-ID` 推进到该 ID |
| 断线重连 | 网络断开/心跳超时后，携带最后处理成功的事件 ID 重连；使用有界指数退避（如 1s→2s→4s，上限 30s） |
| Token 到期 | 服务端发送 `: token_expired` 后关闭；客户端刷新 Access Token 后携带 `Last-Event-ID` 重连，不清空游标 |
| 错误处理 | `401` 刷新/跳登录；`403` 账户不可用；`404` 资源不存在/无权限；`429` 降低并发或退避；其他 5xx 有界退避 |
| waiting_approval | 不是终态；保持连接并显示等待审批；继续接收 `approval_approved` / `approval_rejected` 与后续事件 |
| 终态关闭 | 收到 `task_completed` / `task_failed` / `task_cancelled` 并连接关闭后，停止自动重连 |
| 投影失败 | 收到 `error.event_type=event_projection_failed` 时提示客户端并停止自动重连；通过授权 Task/Run API 对账，避免无界重连 |
| 页面退出 | 用户离开页面/切换 Run 时主动 `AbortController.abort()` 关闭旧连接 |
| 并发限制 | 每用户 5 条；前端同一 Run 只保留一条连接，避免 429 |
| 完整回答 | `task_completed.final_answer` 最多 4000 字符预览；预览被截断或需要完整内容时，通过授权 Task/Message API 获取 |
| 安全 | 不把事件 payload 写入不安全日志；不展示内部错误类型之外的调试信息 |

本轮不实现前端 SSE Client、Vue 业务页面或审批页面。

---

## Y. 最终验收结论

**CLOSED（04-B 范围内全部强制门禁通过）**

- 正式 SSE 契约、JWT 用户隔离、PostgreSQL 唯一可靠事件来源、稳定事件 ID、Last-Event-ID 续传、历史/实时无缝衔接、公开白名单、内部事件隔离、心跳不改变游标、断开资源释放、慢客户端有界保护、SSE 不长期持有事务、活跃连接期间有界停机、公开投影失败显式通知、终态一致性与不重复消息、真实 HTTP 流式验收全部通过。
- 原 561 项测试全部保留并通过；04-B 新增 65 项，共 **626 passed**。
- 03-A/B/C/D 与 04-A 验收脚本全部通过；04-B 真实 HTTP 验收 21/21。
- 无新增 Migration/依赖；生产 Runtime 默认关闭；未调用真实千问；未执行 Git 写操作；未进入 04-C。
- 历史凭据事件继续**未关闭**，不作为本批次已处理事项，也不阻断本轮独立功能验收。

等待架构审查与用户手动 Git 归档。本批次到此停止，不自行进入 Batch 04-C。---

# Final Closure Review（SSE 归档前最终审查）

## Final Closure A. Git 基线与本轮审查变更

| 项目 | 结果 |
|---|---|
| 分支 | `main` |
| HEAD | `4687eb80b6277bb0326da359c386bb13f39f96e5`（未执行 Git 写操作） |
| 工作区 | 04-B 交付完整保留；本轮在其上追加修复与测试 |
| Alembic head | `0003_runtime_domain`，无新增 Migration |
| 依赖 | `uv.lock` 102 packages，无新增 |
| 生产 Runtime | 默认关闭 |

本轮 Final Closure 修复涉及的源码：

| 文件 | 修复 |
|---|---|
| `app/services/sse.py` | 单次 send 超时、连接 watchdog、统一 deadline、投影失败处理 |
| `app/services/event_query.py` | `InvalidPublicEvent` 与有序 `items`，区分内部/未知/损坏公开事件 |
| `app/services/public_event.py` | 公开事件类型判定、终态事件判定 |
| `app/api/runs.py` | 端点计算统一 deadline；send timeout 传入响应；响应构造失败释放配额 |
| `app/core/config.py` | 新增 `sse_send_timeout_seconds`（默认 10s，范围 0–300，且不超过最大连接生命周期） |
| `app/main.py` | Uvicorn SIGTERM/SIGINT 停机钩子（先唤醒 SSE，再调用原处理器） |
| `scripts/verify_batch04b_sse.py` | 活跃 SSE 连接期间真实 SIGTERM + Uvicorn graceful shutdown |
| 新增测试 | `tests/unit/test_sse_response_lifecycle.py`、`tests/unit/test_sse_shutdown_hook.py`；集成/API 追加投影失败、send 超时、配额失败路径测试 |

---

## Final Closure B. ASGI Send 与慢客户端保护（P1-01）

### B.1 审查结论：原实现存在真实缺陷

原实现只在异步生成器下一轮迭代时检查连接截止时间。Starlette 0.46.2 的
`StreamingResponse.stream_response()` 在 `await send(...)` 处等待；若客户端长期
不读且 TCP 缓冲已满，`send()` 可无限挂起，生成器则悬挂在 `yield`，**生成器内的
deadline/token/shutdown 检查不会运行**。仅凭“最大连接生命周期”字段不能保证
连接被终止。

### B.2 修复

`SSEResponse` 现在是具有独立硬上界的响应：

1. **单次发送上界**：`bounded_send()` 对每个 ASGI `send()` 施加
   `asyncio.wait_for(..., sse_send_timeout_seconds)`（默认 10s）。
2. **独立 watchdog**：`_watch_stop()` 等待“连接 deadline + 0.5s 宽限”或停机事件；
   触发时取消整个响应任务。deadline 宽限用于发送 `token_expired` /
   `connection_expired`；停机事件先唤醒生成器发送 `: server_shutdown`，并在
   不超过一个 SSE 轮询周期的有界宽限后仍由 watchdog 强制终止（见 FC-F3）。
3. **统一 deadline**：端点只计算一次 `min(token 到期, sse_max_connection_seconds)`，
   同时传给生成器与 watchdog，避免两套时间漂移。
4. **强制清理**：`__call__` 的 finally 取消/回收两个任务、幂等释放
   `ConnectionLease`、`aclose()` 生成器；`send` 超时后不再发送任何业务事件。
5. **无后台发送任务**：响应任务与 watchdog 都在 finally 中取消并 await。
6. **不改业务状态**：SSE 只读；超时/取消不修改 Task/Run、不取消 Agent。

新增配置：

| 配置 | 默认 | 范围 | 关系 |
|---|---|---|---|
| `TASKFORGE_SSE_SEND_TIMEOUT_SECONDS` | 10.0 | `>0, <=300` | 必须 `<= sse_max_connection_seconds` |

整体最坏连接生命周期 = `min(token 到期, sse_max_connection_seconds)`；
单次发送最坏等待 = `sse_send_timeout_seconds`。两者都不依赖生成器继续迭代。

### B.3 强制测试

| 场景 | 测试 | 证据类型 |
|---|---|---|
| ASGI send 正常返回 | `test_normal_send_completes_and_releases` | 确定性 ASGI 注入 |
| ASGI send 持续阻塞 | `test_send_timeout_bounds_permanently_blocked_send` | 确定性 ASGI 注入 |
| 发送期间客户端断开 | `test_client_disconnect_cancels_blocked_send` | 确定性 ASGI 注入 |
| 发送期间 Token 到期 | `test_token_expiry_deadline_is_selected_when_shorter` + watchdog | 确定性时间选择 + ASGI 注入 |
| 发送期间达到最大生命周期 | `test_max_connection_deadline_is_selected_when_shorter` + `test_connection_deadline_cancels_blocked_send` | 确定性 ASGI 注入 |
| 发送期间应用 Shutdown | `test_shutdown_cancels_blocked_send` | 确定性 ASGI 注入 |
| 发送超时后配额释放 | `test_send_timeout_bounds_permanently_blocked_send`、`test_lease_release_is_idempotent` | 真实 manager + ASGI 注入 |
| 重复清理不重复释放 | `test_lease_release_is_idempotent` | 真实 manager |
| 发送超时后重连不丢事件 | `test_send_timeout_releases_session_and_reconnect_replays` | 真 PostgreSQL + ASGI 注入 |
| 慢客户端不长期占用 DB 连接 | 同上（阻塞点 `engine.pool.checkedout() == 0`）+ 真实验收采样 | 真 PostgreSQL |

明确区分：

- **确定性 ASGI 故障注入**：上述 `RecordingSend` / `_BlockingSend` 永久阻塞，验证
  send 超时与 watchdog 的真实控制流，不是 mock 一个“超时结果”。
- **真实 TCP 慢客户端/断开**：`verify_batch04b_sse.py` 使用原始 TCP socket 不读、
  真实关闭底层连接，验证服务端断开与配额释放；真实运行中连接池检出数有界。

---

## Final Closure C. SSE 连接资源控制

- `SSEConnectionManager.acquire/release` 为同步、无 await 点的方法，在单线程事件
  循环内天然原子；第 6 条同用户连接返回 `429`。
- 认证失败、非法 `Last-Event-ID`、跨用户/不存在 Run 均在 `acquire` 之前返回，
  不占用配额；响应构造失败在 `runs.py` 的 `except` 中释放 lease（测试
  `test_response_construction_failure_releases_quota`）。
- 客户端真实断开：uvicorn 关闭 TCP 连接 → Starlette 取消/结束响应 →
  `SSEResponse` finally 幂等释放；真实验收验证关闭后可重建连接。
- 发送超时/截止/停机：watchdog 取消响应 → finally 释放；配额可立即恢复。
- 用户之间计数独立；SSE 不使用 Agent Execution Semaphore，也不修改执行准入。
- **进程级总连接上限**：当前只有每用户 5 条。多用户累计可能耗尽 fd/内存。
  建议（待批准）增加可选 `TASKFORGE_SSE_MAX_TOTAL_CONNECTIONS`（0=不限制，建议
  生产 200 左右，与连接池和 `ulimit -n` 对齐），超限返回 429。本轮不擅自冻结
  该全局数值。

---

## Final Closure D. Uvicorn 与 FastAPI Shutdown（P1-02）

### D.1 审查结论

Uvicorn 0.32.1 `Server.shutdown()` 的顺序是：停止接收 → 对现有连接调用
`connection.shutdown()` → 等待 `server_state.connections/tasks` → 才调用
`lifespan.shutdown()`。对活跃 HTTP 响应，`connection.shutdown()` 只设置
`keep_alive=False`，**不会关闭仍在流式发送的连接**。因此，如果只在 FastAPI
lifespan finally 里通知 SSE，Uvicorn 会先无限期等待活跃 SSE 连接，lifespan
shutdown 永远不执行——这是真实的停机互锁风险。

### D.2 修复

1. **应用层信号钩子**：lifespan startup 时，仅当当前 SIGTERM/SIGINT 处理器是
   Uvicorn 的 `handle_exit`（且运行在主线程）时，包装它：先
   `sse.request_shutdown()`，再调用原处理器。Uvicorn 开始等待连接之前，SSE
   流已收到停机信号，在一个轮询周期内发送 `: server_shutdown` 并关闭。
2. **非信号路径**：lifespan finally 仍然 `request_shutdown()`（非阻塞），随后
   `sse_manager.shutdown(timeout=2s)` 有界排空。它不会成为第二个完整等待周期。
3. **watchdog 兜底**：即使没有信号、客户端不读、send 阻塞，连接也会在
   deadline + 0.5s 或单次 send 超时后被取消，Uvicorn 的等待因此有界。
4. **服务端兜底**：真实验收的 Uvicorn 配置 `timeout_graceful_shutdown=20`；应用层
   应在远早于此完成。生产部署建议显式设置 `--timeout-graceful-shutdown`，作为
   最后一道边界。

### D.3 停机边界与最坏等待

| 层级 | 边界 | 说明 |
|---|---|---|
| 服务端 Uvicorn | `timeout_graceful_shutdown` | 超过后强制取消任务；验收设为 20s |
| SSE 连接 | `min(token 到期, sse_max_connection_seconds)` + 0.5s watchdog | 信号路径下实际约一个 poll（0.05s） |
| 单次 send | `sse_send_timeout_seconds` | 默认 10s |
| 应用 lifespan | coordinator `shutdown_timeout_seconds`（默认 30s）+ SSE drain 2s | 既有统一预算，未翻倍 |

### D.4 强制验证

| 场景 | 覆盖 |
|---|---|
| 无 SSE 连接停机 | 既有 03-A/03-D 验收 + 全量测试 |
| 有活跃 SSE 连接停机 | `_scenario_shutdown_with_active_stream`（真实验收） |
| 有审批等待 SSE 连接停机 | 同上，连接处于 `waiting_approval` |
| 多条 SSE 连接同时停机 | 每用户 5 条连接测试 + 停机场景 |
| ASGI send 阻塞时停机 | `test_shutdown_cancels_blocked_send`（ASGI 注入） |
| SSE 查询数据库期间停机 | 短会话查询 + watchdog；真实停机场景 |
| Agent Handler 与 SSE 同时运行停机 | 真实验收 Runtime + 活跃 SSE |
| Uvicorn 实际 graceful shutdown | 真实 SIGTERM，**0.02s 完成**，信号钩子=True |
| 停机后无新准入 | Uvicorn 停止监听 + `request_shutdown` 拒绝新连接（503） |
| 未确认退出不伪造关闭 | 既有 coordinator `confirmed/unconfirmed` 语义未改；SSE 仅释放自身配额 |

未修改既有租约、Fencing、Handler confirmed/unconfirmed 语义。

---

## Final Closure E. 公开事件投影失败处理（P1-03）

### E.1 分类

| 类别 | 处理 |
|---|---|
| A. 已知内部事件 | 安全过滤，`scan_cursor` 越过，不发送 |
| B. 未知/未批准事件 | 默认拒绝，安全过滤，`scan_cursor` 越过 |
| C. 正常公开事件 | 严格投影后发送，ID 为持久化序号 |
| D. 已批准公开但载荷损坏 | **不得静默当作 A/B**；发送 id-less 安全 `error` 通知，`scan_cursor` 越过，继续后续公开事件 |

### E.2 损坏事件行为

- 非终态损坏事件：发送
  `event: error\ndata: {"error_type":"event_projection_failed","message":"A persisted public event could not be projected"}`
  （无 `id`，不改变 `Last-Event-ID`），记录仅含 `sequence_number`/`event_type`
  的安全警告，继续处理后续公开事件。
- 终态损坏事件：发送同一安全 `error` 通知后**受控关闭**；绝不伪造
  `task_completed`，也不报告成功。客户端应通过授权 Task/Run API 对账。
- 不发送原始损坏载荷、内部异常或堆栈；不新增公开事件类型（`error` 是冻结契约
  已有类型）。
- 扫描位置已越过损坏事件，单连接内不会重复查询同一损坏事件；客户端重连时会
  再次收到该通知，04-C 必须以有界退避并在 `event_projection_failed` 时停止自动
  重连，避免无界循环。
- 序列化失败（例如超限）同样发送安全 `error` 后关闭，不继续发送。

### E.3 测试

- `test_corrupt_public_event_emits_safe_error_and_continues`：损坏事件之后合法
  公开事件仍发送；虚构敏感标记不进入帧或日志；重连仍可获取后续事件。
- `test_corrupt_terminal_event_closes_without_fake_success`：终态损坏只发送安全
  通知并关闭，绝不伪造成功。
- `test_internal_and_unknown_events_are_never_public`：A/B 类静默过滤。
- `test_missing_required_fields_are_dropped_not_fabricated`：不虚构缺失字段。

---

## Final Closure F. Event Sequence 与 Cursor

- `task_events.sequence_number` 仍由 `execution_runs.last_event_sequence` 在
  `SELECT ... FOR UPDATE` 行锁下分配；所有事件写入路径均经
  `TaskEventRepository.append_run_event`：
  - Runtime/Graph/工具/计划/验证/预算；
  - Recovery（接管失败/取消）；
  - Cancellation（`run_cancelled`，`allow_terminal=True`）；
  - Approval（请求/批准/拒绝/过期）；
  - Finalization（`run_completed`/`run_failed`/`assistant_message_created`）。
- 未发现绕过锁直接分配 sequence 的生产路径；`UNIQUE(run_id, sequence_number)`
  是最终兜底。
- 行锁保证低序号事务先提交；测试 `test_sequence_allocation_serializes_commit_order`
  证明第二个写入者阻塞、未提交前读者看不到任何事件。
- 事务回滚：序号递增与事件插入在同一事务，回滚一并回滚；不产生可跳过空洞。
- `Last-Event-ID` 验证：
  - 缺失 → 从 0 开始；
  - `0` → 从 0 开始；
  - 合法整数 → 从其后开始；
  - 负数/非数字/浮点/超 int32 → 400；
  - 大于当前 `last_event_sequence` → 400；
  - 内部事件造成的公开序号间隔 → 正常，不补假事件。
- 裸整数游标不能证明来自指定 Run；跨 Run 错误游标只影响该用户已授权 Run 的读取
  完整性，不会跨用户泄露。前端必须按 Run ID 独立保存游标。

---

## Final Closure G. Terminal Event 与关闭竞态

- 关闭条件统一为：状态为终态 **且** `last_event_sequence <= scan_cursor`。
- 状态读取发生在空事件查询之后；若状态已终态，同一终态事务提交的终态事件在随后
  快照中必然可见，因此不会提前关闭而丢失。
- `test_status_snapshot_after_empty_poll_fetches_terminal_event` 覆盖“空查询后
  终态提交”的竞态；`last_event_sequence > scan_cursor` 时继续读取而不是关闭。
- 终态事件位于下一批次、最后一批含内部事件、客户端在终态前断开、已终态重新订阅、
  COMMIT 后调用方见异常等场景由既有 Finalization/03-D 测试与 04-B 重放测试覆盖。
- `waiting_approval` 不是终态：连接保持并心跳；真实验收确认取消/审批终态正确。
- 终态事件只来自已提交业务事务；SSE 不创建消息、不执行 Finalization、不调用模型。

---

## Final Closure H. 最终答案预览契约

- `task_completed.final_answer` 来自同一终态事务持久化的
  `final_answer_preview = answer[:4000]`；不修改数据库 `tasks.final_answer`，不修改
  已持久化 Assistant Message。
- 4000 是**字符数**上限；SSE 另有 `MAX_SSE_EVENT_BYTES = 16384` 的 UTF-8 字节
  上限。中文/Unicode 截断后经 `json.dumps(ensure_ascii=False)` 仍合法序列化。
- 不把预览描述为完整答案；报告与 04-C 交接明确要求更长回答通过授权 Task/Message
  API 获取。
- 未新增 `truncated` 等公开字段（冻结契约未批准）。

---

## Final Closure I. JWT 到期及权限撤销

- 初始认证在响应头之前完成；短会话校验后立即关闭，不持有长期认证 Session。
- 连接 deadline 真实包含 Access Token 到期；watchdog 即使在 send 阻塞时也会在
  到期后取消连接。
- 流内每个 `sse_access_recheck_seconds`（默认 30s）复核 `token_version`、
  `disabled`、`locked`；不匹配/不可用即关闭，不再发送新事件。
- 权限复核数据库持续失败：有限重试后发送 `stream_unavailable` 并关闭（fail-closed，
  不放宽授权）。
- 不把 JWT 放入 URL；不使用 Cookie 认证。
- 已进入网络缓冲区的数据无法撤回；不宣称即时跨实例撤销。周期复核延迟为默认 30s。

---

## Final Closure J. Session / Connection 生命周期

- 每次 `poll`/`check_access` 使用独立短 `AsyncSession`；查询、批量补充、投影完成后
  释放连接，再执行网络发送。
- 真实 PostgreSQL 测试在客户端消费事件的悬挂点断言
  `engine.pool.checkedout() == 0`。
- 在 ASGI send 永久阻塞时，集成测试断言生成器悬挂于 `yield` 而连接池检出仍为 0。
- 客户端断开、send 超时、watchdog 取消、应用停机、批量投影异常均走 finally 清理；
  `ConnectionLease` 幂等，Session 不因异常路径长期持有。
- 未发现认证依赖或延迟加载导致的长期 Session 持有。

---

## Final Closure K. 公开事件安全

- 白名单与 `docs/API.md` / 冻结映射一致；内部预算、attempt、验证缓存、租约/
  generation/owner、Checkpoint、Provider 原始响应、request_hash、内部堆栈均不公开。
- 字符串、嵌套 JSON、错误信息、日志均按白名单字段重建；不直接序列化 ORM 或
  `task_events.event_data`。
- 工具参数/结果使用工具级结构化白名单；未知工具不返回结果。
- 损坏事件日志只记录序号与类型；测试使用虚构敏感标记验证其不进入帧或日志。

---

## Final Closure L. 测试覆盖矩阵

| 原 04-B 矩阵 | 实际覆盖（含 Final Closure 新增） |
|---|---|
| A. API 与认证 | 既有 API 测试 + `test_auth_and_cursor_failures_do_not_consume_quota`、`test_response_construction_failure_releases_quota` |
| B. SSE 格式 | 既有格式/注入测试 + send 超时/截止/断开生命周期测试 |
| C. 历史重放 | 既有游标/多批次/重连测试 + `test_send_timeout_releases_session_and_reconnect_replays` |
| D. 并发与事件竞态 | 既有 commit-order/历史实时衔接测试 + 真实 TCP 断开 |
| E. 公开事件安全 | 既有白名单测试 + `test_corrupt_public_event_emits_safe_error_and_continues` |
| F. Terminal Event | 既有终态一致性测试 + `test_corrupt_terminal_event_closes_without_fake_success` |
| G. 生命周期 | 既有心跳/撤销/停机/DB 错误测试 + `test_sse_response_lifecycle.py`、`test_sse_shutdown_hook.py`、活跃连接真实停机 |
| H. 回归 | 561 原有 + 65 新增 = **626 passed**；03-A/B/C/D、04-A、04-B |

---

## Final Closure M. 确认缺陷及成组修复

| 缺陷 | 根因 | 修复 | 回归 |
|---|---|---|---|
| P1-01 发送阻塞使生命周期检查失效 | 生成器悬挂在 `yield`，检查不运行 | 单次 send 超时 + 独立 watchdog + 统一 deadline | 8 项 ASGI 注入测试 + 集成 send 超时/连接池测试 |
| P1-02 活跃 SSE 阻塞 Uvicorn graceful shutdown | Uvicorn 先等连接、后跑 lifespan | SIGTERM/SIGINT 钩子先唤醒 SSE；watchdog 兜底；有界 drain | 真实验收 21 项中的活跃连接停机，0.02s |
| P1-03 损坏公开事件被静默跳过 | `project_event` 返回 None 与内部事件不可区分 | `InvalidPublicEvent` + id-less 安全 error + 终态受控关闭 | 投影失败单元/集成测试；虚构敏感标记 |
| 配额释放依赖生成器 finally | Starlette 不保证断开时立即 aclose | `ConnectionLease` 绑定 `SSEResponse.__call__` finally，幂等释放 | 真实 TCP 断开 + 配额恢复测试 |
| 响应构造失败可能泄漏配额 | acquire 后构造异常 | `except` 中释放 lease | `test_response_construction_failure_releases_quota` |

修复按根因成组完成，未使用零散补丁；未修改冻结架构或公开 API。

---

## Final Closure N. 全量测试与真实验收

| 命令 | 结果 |
|---|---|
| `uv lock --check` | `Resolved 102 packages` |
| `uv run pytest -q` | **626 passed in 241.00s** |
| `uv run ruff check app tests migrations scripts` | `All checks passed!` |
| `uv run ruff format --check app tests migrations scripts` | `199 files already formatted` |
| `uv run mypy app` | `Success: no issues found in 123 source files` |
| `uv run alembic check` | `No new upgrade operations detected` |
| `checkpoint_cli check` | `checkpoint check: ok` |
| `git diff --check` | 退出码 0 |

验收脚本（全部重新执行）：

| 脚本 | 结果 |
|---|---|
| 03-A | 10/10 PASS |
| 03-B | 9/9 PASS |
| 03-C | 11/11 PASS |
| 03-D | 16/16 PASS |
| 04-A | 17/17 PASS |
| 04-B | **21/21 PASS** |

04-B 真实验收新增的证据是**真实 TCP + 真实 Uvicorn + 真实 SIGTERM**：活跃
`waiting_approval` SSE 连接存在时触发 graceful shutdown，0.02s 完成，信号钩子=True，
配额归零。确定性 ASGI send 阻塞、Token 到期、最大生命周期、send 超时等路径由
故障注入测试覆盖；二者在报告中分开陈述。

---

## Final Closure O. Migration / 依赖

- 无新增 Migration；历史 Migration 未修改；Alembic head 仍为 `0003_runtime_domain`。
- 无新增 Python 依赖；`uv.lock` 102 packages。
- 新增配置 `sse_send_timeout_seconds`（默认 10s）属于应用配置，不是新的冻结资源上限。

---

## Final Closure P. 历史凭据事件及安全边界

- 本轮未读取、打印、复制或传输真实凭据；未调用真实千问。
- 历史 Qwen API Key 会话暴露事件继续**独立未关闭**；本报告不宣称已轮换或已关闭。
- 生产 Runtime 默认关闭；验收只在隔离临时库使用 FakeProvider。
- 未执行 Git 写操作；未进入 04-C。
- 公开事件、日志和测试数据均未包含真实秘密；测试使用虚构标记。

---

## Final Closure Q. 剩余风险

1. 每用户 5 条之外没有进程级总连接上限；建议待批准的可选全局配额（见 C）。
2. 单实例进程内配额/通知语义；不宣称跨实例广播或全局并发。
3. 流内撤销检测延迟默认 30s；已进入网络缓冲区的数据无法撤回。
4. `Last-Event-ID` 为裸整数；跨 Run 游标只影响自身已授权读取完整性。
5. 终态回答为 4000 字符预览；完整回答需授权 API。
6. 默认拒绝 `step_skipped`/`tool_call_uncertain`/`run_resumed`；前端不应推断内部细节。
7. 损坏公开事件通过 id-less `error` 通知；客户端必须停止自动重连并对账。
8. pgserver 退出日志噪音与既有批次相同，退出码 0，未误报失败。
9. 工具副作用仍为 at-least-once + uncertain。

---

## Final Closure R. 04-C 前端交接契约

以本报告 X 节为准；Final Closure 补充：

- 使用 Fetch + ReadableStream，不使用原生 `EventSource` 携带 JWT。
- 按 Run 独立保存游标；切换 Run 取消旧 `AbortController`。
- 忽略 `: heartbeat`；按 `\n\n` 分帧并处理跨 chunk 半包。
- 成功处理后推进 `Last-Event-ID`；按 ID 去重。
- 网络断开有界退避重连；`401` 刷新/跳登录；`429` 降低并发；`404` 停止。
- `waiting_approval` 保持连接；终态后停止自动重连。
- `event_projection_failed` / `stream_unavailable`：提示并通过授权 Task/Run API
  对账，停止无界重连。
- `task_completed.final_answer` 是预览；完整答案走授权 Task/Message API。

---

## Final Closure S. 最终归档结论

**CLOSED（04-B 范围内全部强制门禁通过）**

- P1-01 发送阻塞：真实 send 超时 + watchdog 硬上界，确定性 ASGI 注入与真实
  PostgreSQL 双重验证。
- P1-02 停机互锁：活跃 SSE 连接期间真实 SIGTERM + Uvicorn graceful shutdown
  0.02s 完成，无互锁、无伪关闭。
- P1-03 投影失败：损坏公开事件显式安全通知，不再静默丢失；损坏终态受控关闭，
  不伪造成功。
- 事件序号、游标、终态竞态、JWT 期限/复核、Session/连接释放、公开安全均保持正确。
- 原有 561 项 + 新增 65 项 = **626 passed**（S 节记录时点）；F1–F5 修复后最终
  为 **652 passed**，见 FC-H。03-A/B/C/D、04-A、04-B 全部通过。
- 无新增 Migration/依赖；生产 Runtime 默认关闭；未调用真实千问；未执行 Git 写操作；
  未进入 04-C。
- 历史凭据事件继续**未关闭**，不作为本批次已处理事项。

等待架构审查与用户手动 Git 归档。本批次到此停止。

---

# Final Closure Fix Round（F1–F5，2026-11-29）

本节记录归档前独立审查发现的 F1–F5 修复与重新验收结果；与上文冲突时以本节为准。
本轮仅处理 04-B，不进入 04-C；未执行 Git 写操作。

## FC-F. Git 基线与变更

| 项目 | 结果 |
|---|---|
| 分支 / HEAD | `main` / `4687eb80b6277bb0326da359c386bb13f39f96e5` |
| 暂存区 | 空；用户工作区变更完整保留 |
| 本轮修改 | `app/services/public_view.py`、`public_event.py`、`services/run.py`、`services/sse.py`、`api/runs.py`、`main.py`；测试/脚本/文档 |
| 依赖 / Migration | 无新增；`last_event_sequence` 为既有列 |

## FC-F1. 损坏的成功终态不再伪造 `task_completed`

- 根因：`public_final_answer()` 对缺失/非字符串返回 `""`；`RunStateService.finish_run`
  写入 `run_completed` 时未持久化 `final_answer_preview`（03-A 注入 Handler 路径可达）。
- 修复：
  - `public_final_answer()` 返回 `str | None`，空串/空白/非字符串一律 `None`。
  - `project_event()` 的 `run_completed` 在 preview 无效时返回 `None`，由
    `RunEventQueryService` 标记为 `InvalidPublicEvent`；流发送安全 `error` 后受控关闭。
  - `RunStateService.finish_run(status="completed")` 在写入前强制 `strip()` 后非空，
    否则抛 `ValueError`，不写 Task/Run 终态；合法答案在同一事务写入
    `final_answer_preview`（≤4000 字符）。
- 测试：缺失/null/空/空白/错误类型 5 种真实载荷 × 集成；`finish_run` 空回答拒绝
  与预览持久化；损坏终态断言不出现 `task_completed`。

## FC-F2. `task_failed.error_message` 与内部诊断分离

- 根因：投影层只截断 `failure_reason`，而该字段可能来自
  `f"{type(exc).__name__}: {str(exc)}"`、SQL/Provider 错误文本。
- 修复：`public_event.py` 新增按 `stage_outcome`（经安全码白名单）映射的
  `_PUBLIC_FAILURE_MESSAGES`；SSE 只发送稳定用户提示，原始原因仅留库内诊断。
- 测试：使用虚构标记 `FICTIONAL_SECRET_MARKER_F2`、SQL 片段、主机/端口断言不得
  出现在公开载荷；覆盖 7 个失败阶段与默认值。

## FC-F3. `: server_shutdown` 有界宽限与正常响应完成

- 根因：watchdog 在 shutdown 事件上立即取消响应，生成器通常来不及发送注释；
  Uvicorn 因响应未完成记录 ERROR。
- 修复：
  - `SSEStreamService` 的等待改为 shutdown-aware：停机事件立即唤醒轮询，回到
    循环顶部发送 `: server_shutdown` 后结束。
  - `SSEResponse` 新增 `shutdown_grace_seconds`：停机后最多等待一个 SSE 轮询周期；
    响应提前完成时 `asyncio.wait` 立即返回，不追加固定延迟；仍由 watchdog 兜底。
  - 端点传入 `TASKFORGE_SSE_POLL_INTERVAL_SECONDS` 作为宽限，不改变 Agent 停机预算。
- 测试：
  - 单元：宽限内送达注释并释放租约；生成器卡死时宽限有界。
  - 真实 HTTP（新增 `tests/integration/test_sse_shutdown_http.py`）：Uvicorn 下收到
    `: server_shutdown`，无 `without completing response`/`Exception in ASGI application`。
  - 04-B 真实验收：SIGTERM 必须 `__sse_shutdown_hook__` 为真，禁止回退；确认收到注释
    且响应正常完成。

## FC-F4. CORS 允许 `Last-Event-ID`

- `main.py` 的 CORS `allow_headers` 增加 `Last-Event-ID`；其他限制未放宽。
- 测试：OPTIONS 预检同时允许 `Authorization` 与 `Last-Event-ID`；未声明请求头仍 400。

## FC-F5. `response_failed` 可观测性

- `SSEResponse` 的 finally 只记录安全异常类型（如 `RuntimeError`），不记录异常消息、
  载荷、JWT 或请求内容；`send_timeout`/`deadline`/`shutdown` 继续记录原因。
- 测试：异常消息中的虚构标记不进入日志，`exception_type` 可见。

## FC-G. 新增/补充测试

- `tests/unit/test_public_event.py`：终态 preview 6 种损坏载荷；失败阶段稳定映射 8 项；
  敏感标记/诊断文本不泄露。
- `tests/unit/test_sse_response_lifecycle.py`：停机宽限送达注释、卡死有界、异常类型日志。
- `tests/api/test_sse_api.py`：CORS 预检允许与拒绝。
- `tests/integration/test_sse_streaming_db.py`：真实 `run_completed` 5 种损坏载荷。
- `tests/integration/test_coordinator_db.py`：`finish_run` 空回答拒绝、预览持久化。
- `tests/integration/test_sse_shutdown_http.py`：真实 Uvicorn 停机注释与响应完成。
- `scripts/verify_batch04b_sse.py`：真实信号钩子强制、停机注释、无未完成响应。
- 净增 26 个用例；原有用例未删除、未跳过、未弱化。

## FC-H. 完整门禁与实际结果

| 命令 | 实际结果 |
|---|---|
| `uv run pytest -q` | **652 passed in 239.16s**（626 + 26）；2 条 websockets DeprecationWarning；pgserver 退出日志噪音，退出码 0 |
| `uv run ruff check app tests migrations scripts` | All checks passed |
| `uv run ruff format --check app tests migrations scripts` | **200 files already formatted** |
| `uv run mypy app` | Success: no issues found in 123 source files |
| `uv run alembic check` | No new upgrade operations detected |
| `uv run python -m app.agent.checkpoint_cli check` | checkpoint check: ok |
| `uv lock --check` | Resolved 102 packages |
| 03-A | 10/10 PASS（临时库 `taskforge_03a_*`，已删除） |
| 03-B | 9/9 PASS（临时库已删除） |
| 03-C | 11/11 PASS（临时库已删除） |
| 03-D | 16/16 PASS（临时库已删除） |
| 04-A | 17/17 PASS（临时库已删除） |
| 04-B | **21/21 PASS**；真实 SIGTERM、`真实信号钩子=True`、收到 `: server_shutdown`、Uvicorn 无未完成响应错误；临时库 `taskforge_04b_*` 已删除 |

所有脚本使用唯一命名的隔离临时 PostgreSQL 库；未修改原 `taskforge` 业务库；未调用
真实千问；未消耗 API 余额。

## FC-I. 安全边界与残余风险

- 未读取/打印/复制真实凭据；历史 Qwen API Key 会话暴露事件继续**独立未关闭**。
- `failure_reason` 仍保存在数据库供运维诊断，但不进入公开事件；`step_failed` 等
  既有公开文本仍按原契约截断。
- 仍无进程级总连接上限（待批准的可选配置）；单实例语义；撤销检测默认 30s。
- 非信号（程序化）停机仍建议部署显式设置 `--timeout-graceful-shutdown`。
- 信号钩子依赖 Uvicorn 0.32 的 `handle_exit` 绑定方法；升级需回归。
- pgserver 退出日志噪音为既有现象，退出码 0。

## FC-J. 最终结论

**CLOSED（04-B 范围内）**

F1–F5 已按根因修复并由单元、真实 PostgreSQL、真实 Uvicorn HTTP 与真实 SIGTERM
重新验收；全量 652 项测试及 03-A/B/C/D、04-A、04-B 门禁全部通过。无新增依赖/
Migration；未执行 Git 写操作；未进入 04-C。等待架构审查与用户手动 Git 归档。
