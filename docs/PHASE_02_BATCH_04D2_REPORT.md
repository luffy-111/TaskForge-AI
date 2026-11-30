# Phase 02 · Batch 04-D-2-W — Agent 核心能力综合验收报告

| 项目 | 内容 |
|---|---|
| 日期 | 2026-11-30 |
| 状态 | **APPROVED — 等待用户人工验收与手动归档，未 CLOSED** |
| 基线 | `main` / `2886cb2c3f0ba2791d84dd936bca2dae74d08bc3` |
| 真实 Qwen | **0 次调用**；全部 FakeProvider / 测试专用 Provider |
| 生产代码 | 未修改 |

---

## A. Git 开工基线

| 检查 | 结果 |
|---|---|
| 分支 | `main` |
| HEAD | `2886cb2c3f0ba2791d84dd936bca2dae74d08bc3` |
| 开工工作区 | 仅 `?? docs/PHASE_02_BATCH_04D2_READONLY_REPORT.md` |
| `git diff --stat` / `--cached` / `--check` | 空 |
| 历史报告 | 04-D-2-R 报告保留原文，未修改 |

未执行 Git 写操作；未进入 04-D-3。

---

## B. 实际修改文件与授权边界

### B.1 修改/新增（全部在测试白名单）

- `backend/tests/integration/test_agent_graph_db.py`：复杂 DAG、双工具闭环。
- `backend/tests/integration/test_agent_graph_verification.py`：非法重规划有界失败。
- `backend/tests/integration/test_approval_recovery_finalization_db.py`：审批超时、同进程新 owner/generation 接管恢复、非法重规划终态提交。
- `frontend/tests/e2e/runtime_app.py`：测试专用多步骤计划、运行中取消阻塞 Provider。
- `frontend/tests/e2e/runtime-capstone.spec.ts`（新增）：多步骤 + Conversation/Message。
- `frontend/tests/e2e/runtime-cancel.spec.ts`（新增）：running 取消浏览器 E2E。
- `backend/tests/integration/test_coordinator_db.py`：取消后 Handler 退出与单进程槽位释放。
- `frontend/tests/e2e/cleanup.ts`：仅对**本 run 精确目录**在 Windows 句柄释放窗口内做有界重试。
- `frontend/tests/unit/final-answer.spec.ts`：多工具/多步骤结构化回答。
- `docs/PHASE_02_BATCH_04D2_REPORT.md`（本报告）。
- `docs/screenshots/04-d/04-d-2/**`（3 PNG）。
- `AGENTS.md`：阶段与交接记录。

### B.2 未修改

- `backend/app/**`、`frontend/src/**` 生产代码。
- 公开 API、Schema、Alembic Migration、生产依赖、冻结 ADR。
- 生产 Tool Registry / 风险等级 / 审批策略。
- `backend/.env`、历史报告与 04-C / 04-D-1 截图。
- Playwright 配置（无需新增端口或项目）。

---

## C. 多步骤 DAG 验收（A1）

新增 `test_complex_dag_executes_multiple_ready_steps_and_multi_dependencies_in_order`
（真实 PostgreSQL + 真实 LangGraph + FakeProvider）：

计划：

```text
calc_a (calculator 1+1)       无依赖
calc_b (calculator 2+2)       无依赖
calc_c (calculator 3+3)       depends_on [calc_a, calc_b]
summary (纯推理)              depends_on [calc_c]
```

实际断言：

| 验收点 | 结果 |
|---|---|
| 合法计划接受并持久化 | plan_version=1，4 个 ExecutionStep |
| 多个 ready step 顺序 | `step_started` 顺序 `calc_a → calc_b → calc_c → summary` |
| 依赖未满足不提前执行 | `step_index` 2 的 calc_c 在 a/b 完成后才 started |
| 多前置依赖 | calc_c 的 `depends_on` 指向 a/b 两个真实 UUID |
| 已完成不重复 | 每个步骤只出现一次 started/completed，3 次工具调用 |
| ExecutionStep 与调用一致 | 前 3 步 `output_data.tool_call_id` 等于真实 ToolCall UUID |
| plan_version | 1 |
| 终态 | `stage_completed` + `verified`；Task/Run 由真实 Finalization 在 Runtime E2E 中 completed |

Runtime 层同一场景（`multi-step DAG ...` Playwright）验证 Task/Run completed、
4 个步骤顺序、3 个 calculator 结果 `[2,4,6]`、Run token_usage=300。

---

## D. 多工具综合验收（A2）

新增 `test_two_production_tools_share_one_run_and_final_answer_uses_real_results`：

- 同一 Run：`calculator (128*36)+579 → 5187`，随后 `get_current_time(UTC)`
  （固定 Clock 2026-01-02T03:04:05Z），最后纯推理步骤。
- 两种工具均经正式 Registry 与参数 Schema。
- 2 条 ToolCall（calculator、get_current_time），2 条 succeeded ToolResult。
- 步骤 `output_data` 的 `tool_call_id`、`attempt_number`、`data` 与 ToolResult 一致。
- `outcome.final_answer` 同时包含 `5187` 与真实 UTC 时间；没有额外模型调用。
- Runtime E2E 多步骤场景另外验证 3 次 calculator、结果 `[2,4,6]`、Token 300。

**能力边界**：两种工具之间没有动态参数绑定；后续步骤的 `tool_args` 是计划中的静态值。
只有 Replanner 能读取历史工具结果生成新计划。

---

## E. 工具失败、重试及幂等性（A3）

复用并核对既有 Batch 03 证据：

| 场景 | 证据 | 结论 |
|---|---|---|
| A 可重试错误后成功 | `test_retry_preserves_failed_attempt_history`（Provider 路径，`retry_failed=True`，attempt=2 成功） | 已覆盖（DB） |
| B 不可恢复错误 | `test_failed_step_skips_dependents_and_stops_controlled`；`test_invalid_params_are_rejected_before_execution` | 已覆盖 |
| C 已完成结果恢复复用 | `test_completed_tool_is_reused_when_step_and_checkpoint_are_lost`；新增 generation takeover 恢复测试 | 已覆盖 |
| D uncertain 安全策略 | `test_uncertain_result_is_not_retried_automatically`；`test_non_idempotent_uncertain_is_not_retried` | 已覆盖 |
| E 旧代际迟到结果 | `test_stale_lease_cannot_write_result_and_takeover_reconciles`；`test_old_generation_and_expired_lease_are_rejected` | 已覆盖 |

分类：

- **Provider 重试**：QwenProvider 内部 HTTP 重试，每次 attempt 经持久化预算。
- **Tool Retry**：Provider 工具路径的显式 `retry_failed=True` + 幂等 + max_retries；
  计划路径**不自动重试** failed/uncertain，返回终态或进入重规划。
- **Replan**：计划失败的恢复路径，消耗 `replan_count` 与 LLM/预算，不伪装成工具重试。

---

## F. Verifier / Replanner（A4）

复用 Batch 03-C 证据：

- 确定性验证覆盖计划版本、全部 terminal、依赖、成功 ToolCall+ToolResult、
  output 一致性、未解决调用、空计划、fence。
- 语义验证严格 JSON、证据 ID 属于当前 Run/计划、target_achieved 必须引用当前步骤
  与成功 tool_result；确定性失败时语义验证不运行。
- 重规划成功链：`test_failed_step_replans_advances_version_and_preserves_history`
  （v1 failed 保留、v2 completed、replan_count=1、plan_updated=1）。
- 语义失败可重规划：`test_semantic_failure_with_replannable_flag_enters_replanning`。
- 耗尽：`test_replan_exhaustion_stops_with_explicit_stage_outcome`。
- 原子版本/旧 pending skip/running 拒绝：`test_persist_replan_skips_pending_but_preserves_history`、
  `test_replan_rejects_running_old_step_and_version_jumps`。

---

## G. 连续非法重规划验收

新增 `test_invalid_replanner_output_stops_without_overwriting_persisted_plan`：

流程：v1 计划执行失败 → 允许重规划 → Replanner 返回**合法 JSON、未知工具**的候选 →
服务端 Validator 拒绝 → `invalid_plan` → finalize(失败意图)。

实际断言（按真实错误处理规则，不预设 3 次）：

- Provider 请求恰好 2 次（初始计划 + 一次重规划），无无界循环。
- `plan_updated`=0，步骤只有 v1 的 `bad`，状态 failed；不存在 ghost 步骤。
- `replan_started`=1，`replan_count`=1。
- `final_answer=None`，Task/Run 保持 running（图外终态尚未提交），无 run_failed/run_completed。
- 已持久化合法计划未被非法候选覆盖。

### G.1 图外终态提交证据（E-5）

新增 `test_invalid_replan_outcome_finalizes_to_failed_without_success`
（真实 PostgreSQL + 真实 Graph + Checkpoint + 正式 `FinalizationService`）：

- 同一非法重规划结果先由 Graph 返回 `invalid_plan`，图内不写终态；断言
  `run_failed=0`、`run_completed=0`、Provider 恰 2 次请求。
- 图外 `FinalizationService.finalize_outcome()` 提交失败终态：Task/Run failed、
  `final_answer=None`、`failure_reason` 含 `invalid_replan`。
- 仅 v1 `bad` 保留且 failed；无 ghost；`plan_updated=0`；ToolCall 仅 1 条。
- 终态事件与权威状态一致：`run_failed=1`、`run_completed=0`、Task/Run 均为 failed。

该测试证明终态由 Graph 外部 Handler/Runtime 完成，未把终态提交塞回 Graph。

---

## H. 人工审批及超时（A5）

既有证据继续有效：

- 批准链/拒绝链 Runtime E2E（SSE → 审批中心 → Recovery → completed/failed）。
- 审批 interrupt/resume、request_hash 绑定、重复/相反决策、并发 approve/reject、
  取消与审批竞争、expiry scan。

新增 `test_approval_timeout_resumes_to_controlled_failure_without_execution`
（真实 Graph + 真实 PG + 真实 Checkpoint + 正式 ApprovalService）：

1. `approval_ttl_seconds=1`，Graph 进入 waiting_approval，审批 pending，工具未执行。
2. 不直接改审批行；等待真实 `expires_at` 后调用 `ApprovalService.expire_due()`。
3. 审批 → expired，`approval_rejected(status=expired)`。
4. 新 generation resume：approval_gate 读取 DB，拒绝执行，写入 failed 审计。
5. Finalization 提交 failed：Task/Run failed、final_answer=None、tool.executed=0。
6. 断言：`tool_call_started`=0、`approval_approved`=0、`approval_rejected`=1、
   `run_failed`=1、`run_completed`=0；ToolResult error_type=`approval_expired`。

**边界**：这是 Graph/DB/Checkpoint 级超时链，不是 HTTP/浏览器超时 E2E；生产默认
1800s TTL 未被修改。

---

## I. 同进程新 owner/generation 接管恢复（A6，generation takeover）

新增 `test_new_generation_recovers_from_lost_checkpoint_without_rerunning_tools`：

真实组件：真实 PostgreSQL、真实 LangGraph Checkpoint、真实 `GraphExecutionHandler`、
真实 `ExecutionRunRepository.acquire_lease` 租约接管；仅外部 LLM 由 FakeProvider 替换。
租约过期通过 SQL 更新 `lease_expires_at` 模拟；**未执行独立进程崩溃或跨机器恢复**。

1. 真实 Graph 完成 2 步计划（calculator + get_current_time），工具结果已持久化。
2. 删除该 Run 的全部 checkpoint（模拟窗口 A）。
3. 将旧 lease 置过期，`acquire_lease(owner="recovery-worker")` 得到新 generation。
4. 新 generation 从 planning/validation 重新读取业务库计划，execution 无 ready step，
   verification 复用业务证据与验证缓存。
5. 断言：
   - 新执行者 `execution_owner=recovery-worker`，`lease_generation > 旧值`。
   - 工具调用数/结果 attempt 数不变，Clock 只调用 1 次——**不重复执行已完成工具**。
   - `budget_initialized`=1，`llm_attempt_reserved/confirmed` 数量不变——预算不重置。
   - Task/Run 保持 running，无 run_completed/run_failed；最终由图外层补写。
   - 全部 2 个步骤仍 completed。

---

## J. 模型预算与 Deadline（A7）

复用既有证据并补充恢复不变量：

- `RunBudgetGuard.before_attempt`：锁 Run + fence + deadline + LLM/Token 检查 →
  持久化 reservation → commit 后才允许 HTTP。
- `after_attempt/after_failed_attempt` 确认 attempt、合并已知 Usage；重复/错误编号拒绝。
- `test_thirty_attempts_allowed_and_thirty_first_is_never_sent`；
  `test_guard_reserves_before_first_send_and_each_retry`；
  `test_retry_wait_is_capped_by_permit_deadline`。
- 恢复：新增测试断言 `budget_initialized`/reserved/confirmed 不变；既有
  `test_generation_takeover_keeps_budget_and_deadline_but_fences_old_guard`、
  `test_persisted_budget_limits_never_widen_on_restart`。
- Deadline：`test_global_deadline_prevents_new_model_and_tool_calls`、
  `test_late_model_response_is_recorded_but_cannot_continue_success`、
  `test_verified_final_checkpoint_can_be_supplemented_after_deadline`。
- 工具/重规划前 Deadline 检查在节点/Service 内；未修改生命周期。

Provider 内部重试使用本地 MockTransport/单元测试；**未请求真实千问地址**。

---

## K. 04-D-3 预算准入交接

### K.1 当前可执行限制

- 单 Run `max_llm_calls`（默认 30，env 可设 6）。
- 单 Run `max_tokens`（默认 100000，env 可设 20000）；**仅 Usage 已知时**在每次
  调用前检查。
- 单次 Provider 输出上限 `qwen_max_output_tokens`（默认 4096，请求参数）。
- `max_steps`、`max_tool_calls`、`max_tool_calls_per_step`、`max_replans`、Deadline。

### K.2 仅事后统计/未强制

- 整批 30 次实际模型调用：**无系统账本**；预算按 Run 记账。
- 整批 60,000 Token：**无系统账本**。
- 单任务 20,000 Token：可通过进程级 env 实现，但不是单任务对象上的独立限制；
  且是“下一次调用前检查”，单次可越过上限。
- Usage 缺失时不会停止后续调用（仅受调用次数限制）。

### K.3 04-D-3 准入条件（必须在验收包装层实现）

**真实 Qwen 预算（冻结，须单独授权）**

1. 单 Run 最多 6 次实际模型调用。
2. 单任务最多 20,000 Token。
3. 整批最多 30 次实际 HTTP 尝试。
4. 整批最多 60,000 Token。
5. 每次真实 HTTP 尝试前检查整批调用预算（跨 Run），并做保守预留：输入 Token
   估算 + 输出上限预留。
6. 失败/不确定尝试也占用预算。
7. Usage 缺失或预算账本不确定时停止后续调用。
8. 不把预留次数/本地估算当作平台实际计费。
9. 无法严格证明 Token 上限时，不得宣称 60k 硬上限已经实现。

**验收环境与凭据**

10. 使用独立验收数据库，不复用业务数据库。
11. 使用独立测试账号。
12. 验收环境与业务环境隔离。
13. 凭据安全：不读取或输出真实 API Key。
14. 日志与截图脱敏。
15. 历史凭据暴露事件仍未关闭，不得宣称已轮换或已关闭。

本轮未实现包装层，真实 Qwen 调用 0 次。

---

## L. Finalize 与 Assistant Message（A8）

### L.1 结构性证据

- Finalize 仅当 `passed && semantic_checked` 生成确定性 JSON，≤32,000 字符。
- Finalization 重新收集 DB facts、校验 plan_version/fingerprint/evidence/Deadline，
  在 Task+Run+Message 同一事务提交。
- MessageBridge：Task 派生确定性 UUID；Task/Conversation 归属一致；重复/并发只一条；
  失败/取消不写；Conversation 删除不重建。

### L.2 新增 API + 浏览器联合验收

`conversation task writes USER and deterministic ASSISTANT messages`：

1. 真实 Conversation API 创建会话。
2. 真实 Task API 创建带 `conversation_id` 的任务。
3. 真实 Runtime + FakeProvider 执行至 completed。
4. Message API 返回恰好 2 条：USER（objective/text）+ ASSISTANT（markdown）。
5. Assistant 内容 == `Task.final_answer`；重复读取 ID 不变。
6. 浏览器打开真实 TaskDetail，`data-final-answer=present` 与结构化结果可见。
7. 截图：`04-d-2-assistant-message-light.png`。

**准确称谓**：API + 浏览器联合验收；没有真实 Conversation 页面，未新增页面，也未伪造
消息列表 UI。

### L.3 多形态最终回答

新增 Vitest：多工具/多步骤结构化 JSON 保留全部 completed_steps/tool_results/evidence；
未知 Schema、非法 JSON、截断 JSON 回退安全文本；不硬编码 calculator/5187。

---

## M. running 取消真实浏览器 E2E（A9）

`running Task is cancelled from the browser and late execution cannot succeed`：

1. 独立用户浏览器登录 → 页面创建任务（objective 选中测试专用阻塞 Provider）。
2. Provider 在 planning 处 `await Event`；Task/Run 真实进入 running。
3. 浏览器 TaskDetail 显示 running，SSE `data-sse-status=live`，`task_started` 已渲染。
4. 点击“取消任务”→ 确认 → 真实 `POST /tasks/{id}/cancel`。
5. REST 轮询 Task/Run = cancelled；`final_answer=None`。
6. SSE 结束，页面显示“已取消”/“执行已结束，已停止实时连接”。
7. 等待 1.5s 后再次确认 Task/Run 仍 cancelled、无成功终态——旧执行流程未提交 completed。
8. 新普通 calculator 任务完成，证明进程槽位未被泄漏。
9. 截图：`04-d-2-running-cancelled-light.png`。

- 取消不撤回已发出的模型请求；不宣称外部副作用回滚。
- 未使用 sleep 猜测 running；running 由 REST 轮询 + SSE live 确认。
- 终态 `task_cancelled` 公开事件到达后，前端按 CD-03 清理终态 Run 的可见事件缓存，
  因此 UI 不再展示该事件卡片；以 REST 终态 + SSE 结束状态为权威。

### M.1 Handler 退出、槽位释放与旧代际终态联合证据（E-6）

- 新增 `test_cancelled_handler_exit_releases_single_process_slot`
  （`test_coordinator_db.py`，真实 PostgreSQL + 真实 `ExecutionCoordinator`，
  单槽位 `max_concurrent_tasks=1`，仅 Handler 为可控测试替身）：
  取消 Task/Run 后调用 `manager.cancel_local(run_id)`；断言 Handler 协程 `exited`
  事件触发、`active_run_ids` 清空、`available_slots` 恢复为 1。使用
  `asyncio.wait_for` + 有界轮询，不使用任意 sleep 推断退出。
- 既有 `test_cancelled_run_cannot_be_finished_by_executor`：取消后迟到的
  `finish_run(completed/failed)` 均返回 False，Task/Run 保持 cancelled，
  无 `run_completed` / `run_failed`。
- 联合结论：Handler 已退出、本进程槽位已释放、旧执行代际不能提交成功终态，
  三层均有真实数据库/Coordinator 证据；未修改生产默认并发配置。

---

## N. SSE 与 REST 综合闭环（A10）

| 事件 | 证据 |
|---|---|
| task_started | 取消 E2E 渲染断言；public_event 单元测试 |
| plan_created / plan_updated | public_event 单元；重规划 Graph 测试的 plan_updated 事件 |
| step_started/completed/failed | DAG/失败传播测试的事件断言 |
| tool_call_started/completed/failed | 工具两阶段测试；public_event 投影测试 |
| approval_requested/approved/rejected | 审批 DB/Graph 测试 + Runtime E2E |
| task_completed/failed/cancelled | Finalization/取消测试 + Runtime E2E |

- 内部事件（`verification_completed`、`llm_attempt_*` 等）不在 `PUBLIC_EVENT_TYPES`，
  不会被公开。
- SSE 事件 ID 单调、允许缺口；REST 是业务状态权威；最终回答读 Task API；Token 读 Run
  `token_usage`；SSE 预览不当作完整回答。
- 不重复 04-D-1 传输基础设施测试。

---

## O. A1–A10 动态验收矩阵

| 编号 | 场景 | 新增/复用证据 | 真实组件 | 被替换 | 结果 |
|---|---|---|---|---|---|
| A1 | 复杂 DAG 顺序/多依赖 | 新增 Graph 测试 + Runtime 多步骤 E2E | PG/Graph/Checkpoint/Tools | LLM | 通过 |
| A2 | calculator + get_current_time 同 Run | 新增 Graph 测试 + Runtime E2E | PG/Graph/Tools | LLM | 通过 |
| A3 | 失败/重试/幂等/uncertain/旧代际 | 复用 Batch 03 DB 测试 | PG/Service | 工具参数 | 通过（计划路径不自动重试） |
| A4 | 合法重规划成功 | 复用 Graph 测试 | PG/Graph | LLM | 通过 |
| A5 | 审批超时 | 新增 Graph+PG 超时测试 | Graph/Approval/Checkpoint | LLM | 通过（非 HTTP） |
| A6 | 同进程新 generation 接管恢复 | 新增新 generation + 丢 checkpoint 测试 | PG/Checkpoint/Handler/Lease | LLM | 通过 |
| A7 | 预算/Deadline/恢复不变量 | 复用 + 新增恢复断言 | PG/预算账本 | LLM | 通过 |
| A8 | Conversation + Message | 新增 API+浏览器联合 | PG/Runtime/API/UI | LLM | 通过 |
| A9 | running 取消浏览器 E2E | 新增 Playwright | PG/Runtime/SSE/UI | LLM | 通过 |
| A10 | 公开事件 | 复用单元 + 新增 task_started | PG/SSE | LLM | 通过 |
| E-1 | 复杂 DAG 精确断言 | 修正 summary 输出与 step_completed 计数 | PG/Graph | LLM | 通过（专项） |
| E-5 | 非法重规划图外终态 | 新增 Finalization 集成测试 | PG/Graph/Checkpoint | LLM | 通过（专项） |
| E-6 | 取消后 Handler 退出/槽位释放 | 新增单槽位 Coordinator 测试 | PG/Coordinator | Handler | 通过（专项） |

---

## P. 后端及 PostgreSQL 专项结果

| 命令 | 结果 |
|---|---|
| `uv run pytest -q` | **661 passed, 2 warnings**，exit 0，216.77s |
| `uv run ruff check app tests migrations scripts` | 通过 |
| `uv run ruff format --check app tests migrations scripts` | 200 files already formatted |
| `uv run mypy app` | 123 source files，no issues |
| `uv lock --check` | 102 packages |
| `uv run alembic heads` | `0003_runtime_domain (head)` |

新增 5 个测试均真实执行：

- `test_complex_dag_executes_multiple_ready_steps_and_multi_dependencies_in_order`
- `test_two_production_tools_share_one_run_and_final_answer_uses_real_results`
- `test_invalid_replanner_output_stops_without_overwriting_persisted_plan`
- `test_approval_timeout_resumes_to_controlled_failure_without_execution`
- `test_new_generation_recovers_from_lost_checkpoint_without_rerunning_tools`

证据收口（E-1 至 E-6）新增 2 个测试：

- `test_invalid_replan_outcome_finalizes_to_failed_without_success`
- `test_cancelled_handler_exit_releases_single_process_slot`

本轮只执行 3 个专项测试（3 passed、14.67s）及 E-5 最终复跑
（1 passed、12.73s），并运行 Ruff check / format；**未重跑全量**，因此
**661 为收口前历史结果**，不宣称 663 已全量通过。

历史 656 → 661，无删除/跳过/弱化。

pytest 后 pgserver 仍打印 `ValueError: I/O operation on closed file` 日志；exit 0，
发生在汇总之后，未掩盖失败。

---

## Q. 前端及 Playwright 结果

| 命令 | 结果 |
|---|---|
| `npm run type-check` | 通过 |
| `npm run lint` | 通过（--max-warnings 0） |
| `npm run format:check` | 通过 |
| `npm run test` | **33 files / 246 passed** |
| `npm run build` | 通过 |
| bundle 扫描 | 无 Element Plus / Mock |
| `npm run test:e2e` | **34 passed**（chromium 27 + runtime 7），4.0m |

新增前端测试：

- Vitest `final-answer.spec.ts` +2（多工具/多步骤、失败/截断）。
- Playwright `runtime-capstone.spec.ts` 2 个。
- Playwright `runtime-cancel.spec.ts` 1 个。

正式截图（`E2E_SCREENSHOT_DIR=../docs/screenshots/04-d/04-d-2`）：

- `04-d-2-multi-step-dag-light.png`
- `04-d-2-assistant-message-light.png`
- `04-d-2-running-cancelled-light.png`

---

## R. 安全、资源清理与历史截图

| 检查 | 结果 |
|---|---|
| 04-C 历史截图 33 文件 | 逐文件 SHA-256 全部一致 |
| 04-D-1 历史截图 29 PNG | 全部被 Git 跟踪；逐个用 `git hash-object` 与 `HEAD` blob 比对，**0 处不一致**（本轮运行前后未改变） |
| 04-D-2 新截图 | 3 PNG，未覆盖历史目录 |
| 临时 PG 目录 | 最终运行后无 `tf_e2e_pg_*` 残留 |
| manifest / db-url | 无残留 |
| `tf_pg_bbf0qdov` | 未删除 |
| Redis | 进程内 RESP 替身（PING/握手），不是真实 Redis |
| 真实 Qwen | 0 次；无 API Key 读取/输出 |
| 生产审批工具 | 未新增；`test_approval_tool` 仅隔离装配 |
| Git 写操作 | 无 |

清理改进：`cleanup.ts` 仅对**本 run 精确目录**在 `EPERM/EBUSY/ENOTEMPTY` 时做
最多 10 次、每次 200ms 的重试；不扫描、不按前缀批删、不扩大到其他资源。

---

## S. 剩余缺陷、风险及能力边界

未发现 P0/P1 产品缺陷。

**FakeProvider 验收边界**：本轮 FakeProvider 验收验证的是确定性 Agent Runtime、
状态机、工具执行、持久化、审批与恢复机制，**不代表真实模型综合规划及语义能力
已经验收通过**。真实 Qwen 综合能力将在 04-D-3 单独验收。

| 编号 | 风险/边界 | 级别 | 说明 |
|---|---|---|---|
| S-1 | 审批超时未做 HTTP/浏览器 E2E | P2 覆盖 | Graph+PG+Checkpoint 已覆盖；生产 TTL 未改 |
| S-2 | 计划路径无工具级自动重试 | 能力边界 | 失败走重规划；Provider 路径 Tool Retry 有 DB 证据 |
| S-3 | 无步骤间动态数据绑定 | 能力边界 | 只有 Replanner 读取历史结果；已在场景中如实设计 |
| S-4 | 纯推理步骤输出为 description | 能力边界 | 无独立模型推理产出；语义 Verifier 决定通过 |
| S-5 | UI 创建任务无 Conversation | 能力边界 | A8 通过 API 创建 Conversation；未新增页面 |
| S-6 | Usage 缺失时 Token 预算不生效 | 预算边界 | 04-D-3 包装层必须补 |
| S-7 | 预算按 Run，不按 Task/批 | 预算边界 | 整批 30/60k 无系统账本 |
| S-8 | 最终回答超长截断可能破坏 JSON | P3 | 前端回退 Markdown，不伪造内容 |
| S-9 | Runtime E2E `sse_max_connection_seconds=6` | P3 测试时序 | 本轮 7 个 Runtime 用例通过 |
| S-10 | `syncLive` 快照非原子 | P3（PR-09） | 既有覆盖正常路径 |
| S-11 | 历史 Qwen Key 事件 | 独立未关闭安全事件 | 不得宣称已轮换/关闭 |

---

## T. 最终结论

**APPROVED — 等待用户人工验收与手动 Git 归档，未 CLOSED。**

强制验收结果：

- 复杂 DAG 顺序、多依赖、多工具、最终回答证据：通过。
- 合法重规划成功与连续非法重规划有界失败：通过。
- 非法重规划结果由图外 Finalization 收敛为 Task/Run failed：通过（E-5）。
- 审批超时 Runtime 链（Graph/DB/Checkpoint）：通过；HTTP 超时未新增，记录为 P2。
- 同进程新 generation 接管恢复 + 预算不重置 + 不重复工具：通过（generation takeover）。
- Conversation + Assistant Message API/浏览器联合：通过。
- running Task 浏览器取消 + Handler 退出 + 单进程槽位释放 + 旧代际不能提交成功：
  通过（E-6 联合证据）。
- 后端专项 3 passed、E-5 复跑 1 passed；Vitest 246、Playwright 34 为收口前历史结果；
  本轮未重跑全量，未宣称新的全量通过数。
- 历史截图与 04-D-1 截图未改变；无 E2E 资源残留；真实 Qwen 0 次。

**能力边界**：FakeProvider 验收不代表真实模型综合规划及语义能力已经验收通过；
真实 Qwen 综合能力在 04-D-3 单独验收。04-D-3 的预算、独立数据库/账号、隔离环境、
凭据与日志脱敏准入条件见 K.3，均需在获得单独授权后先行实现。

未进入 04-D-3；未修改生产代码、公开 API、Schema、Migration、依赖或冻结 ADR；
未执行 Git 写操作。等待用户人工验收与手动归档。

---

## U. 证据收口记录（E-1 至 E-6）

| 项 | 处理结果 | 实际修改/证据 |
|---|---|---|
| E-1 | 已修复宽松断言 | `test_agent_graph_db.py`：summary 输出精确等于 `{"type":"reasoning","description":"执行步骤"}`，`error_message is None`；`step_completed` 恰 4 条且 logical_id 顺序为 `calc_a/calc_b/calc_c/summary`；移除 `__import__("uuid")`，改为直接比对 `str(call.id)`；保留 DAG 顺序、依赖、ToolCall 关联断言 |
| E-2 | 已改为准确术语 | 报告统一称“同进程新 owner/generation 接管恢复（generation takeover）”；I 节列明真实 PG/Checkpoint/Handler/Lease、SQL 模拟租约过期、未执行独立进程崩溃或跨机器恢复 |
| E-3 | 已补充边界 | S 节与 T 节明确：FakeProvider 验证确定性 Runtime/状态机/工具/持久化/审批/恢复，不代表真实模型综合规划及语义能力；真实 Qwen 在 04-D-3 单独验收 |
| E-4 | 已补齐准入清单 | K.3 增加 6/20k/30/60k 预算、调用前预留、失败尝试计入、Usage 缺失停止，以及独立验收数据库、独立测试账号、环境隔离、凭据安全、日志/截图脱敏、禁止读取输出真实 API Key、历史凭据事件未关闭 |
| E-5 | 已补充图外终态证据 | 新增 `test_invalid_replan_outcome_finalizes_to_failed_without_success`：Graph 返回 `invalid_plan` 时不写终态；图外 `FinalizationService` 提交 Task/Run failed、`final_answer=None`、failure_reason 含 `invalid_replan`；run_failed=1、run_completed=0、仅 v1 `bad`、无 ghost、2 次 Provider 请求 |
| E-6 | 已补充 Handler 退出/槽位证据 | 新增 `test_cancelled_handler_exit_releases_single_process_slot`：单槽位真实 Coordinator；取消后 `manager.cancel_local`，Handler 协程退出、`active_run_ids` 清空、`available_slots` 恢复 1；联合既有 `test_cancelled_run_cannot_be_finished_by_executor`（迟到 successfully 终态被拒绝） |

### U.1 实际专项测试结果

| 命令 | 结果 |
|---|---|
| 三个目标测试：E-1 + E-5 + E-6 | **3 passed, 2 warnings in 14.67s** |
| E-5 最终复跑 | **1 passed, 1 warning in 12.73s** |
| Ruff check（3 个修改文件） | All checks passed |
| Ruff format --check（3 个修改文件） | 3 files already formatted |

未重跑 Vitest / Playwright / 后端全量；历史结果仍为 Vitest 246、Playwright 34、
后端全量 661（收口前）。未调用真实 Qwen。

### U.2 仍然存在的能力边界

- 审批超时只有 Graph/DB/Checkpoint 证据，无 HTTP/浏览器超时 E2E。
- 无任意动态参数绑定；计划路径无工具级自动重试。
- “跨节点”实际为同进程新 generation takeover，非独立进程/跨机器。
- FakeProvider 不代表真实模型综合规划及语义能力。
- 单任务 20k、整批 30 次/60k Token 尚无系统级硬预算；04-D-3 包装层必须先实现。
- 历史 Qwen API Key 暴露事件仍未关闭。

### U.3 结论

**APPROVED** — E-1 至 E-6 已按授权收口；未修改生产代码、公开 API、Schema、
Migration、依赖、冻结 ADR、`.env` 或历史截图；未执行 Git 写操作。
等待用户人工验收与手动归档，未 CLOSED。

---

**报告结束。**