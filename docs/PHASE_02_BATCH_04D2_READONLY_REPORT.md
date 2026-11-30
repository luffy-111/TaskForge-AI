# Phase 02 · Batch 04-D-2-R — Agent 核心能力综合验收 · 只读预检报告

| 项目 | 内容 |
|---|---|
| 日期 | 2026-11-30 |
| 范围 | 只读源码审查、功能覆盖矩阵核对、04-D-2-W 动态验收方案设计 |
| 状态 | **READY（条件式）**：具备进入 04-D-2-W 的条件；不代表 Agent 综合功能已验收通过 |
| 本报告唯一写入 | `docs/PHASE_02_BATCH_04D2_READONLY_REPORT.md` |
| 本轮测试 | **未执行任何测试、构建、E2E 或服务启动**；下文计数均为历史验收证据 |

> 说明：本轮没有运行 pytest / Vitest / Playwright / build / ruff / mypy，也没有启动或停止
> 任何服务。所有“当前覆盖”均来自对实际源码与既有测试断言的静态核对，不冒充本轮动态结果。

---

## A. Git 基线与 04-D-1 归档状态

实际执行结果：

| 检查 | 结果 |
|---|---|
| `git branch --show-current` | `main` |
| `git rev-parse HEAD` | `2886cb2c3f0ba2791d84dd936bca2dae74d08bc3` |
| 父提交 | `0971bba85b61a5c6b8a05a2aa746a00142491551` |
| `git status --short` | 空（工作区干净） |
| `git diff --stat` | 空 |
| `git diff --cached --stat` | 空 |
| `git diff --check` | 无输出（无空白错误） |
| `git log -5 --oneline` | `2886cb2` / `0971bba` / `61ce6c2` / `4e5c7e8` / `262f760` |
| `backend/.env` | 未被跟踪（`git ls-files` 无结果） |

HEAD `2886cb2` 的提交内容确认：

- 04-D-1-W 的 CD-01 至 CD-08 生产代码、测试与文档已归档。
- FR-01 至 FR-04（迟到 `runLoop` 清理、abort 竞态、登出清理、截图 realpath）已包含。
- `docs/PHASE_02_BATCH_04D1_FINAL_REVIEW.md`、`04-D-1` 报告与 29 张 04-D-1 正式截图已入库。
- 未修改冻结 ADR；无 Migration/依赖变更。

历史验收基线（本轮未重跑）：

| 项目 | 历史值 |
|---|---|
| pytest | 656 passed |
| Vitest | 244 passed |
| Playwright | 31 passed（主套件 27 + Runtime 4） |
| Ruff | 200 files |
| mypy | 123 source files |
| Python 锁定依赖 | 102 packages |
| Alembic head | `0003_runtime_domain` |
| 04-C 历史截图 | 33 个文件哈希一致 |
| 04-D-1 最终专项复核 | APPROVED（未 CLOSED） |

本轮未执行 Git 写操作，未修改任何文件。

---

## B. 当前 Agent Runtime 真实架构

### B.1 执行主链路

```text
HTTP 创建 Task（事务：Task + 首个 Run + USER Message）
  → Coordinator/Dispatcher 从 PostgreSQL 领取 pending Run
  → 用户行锁 + 活动计数原子准入；进程内 Semaphore 仅本进程槽位
  → RunStateService.begin_execution：Run running + run_started
  → GraphExecutionHandler：
       RunBudgetGuard.initialize（预算/Deadline 账本）
       reconcile_stale_running（旧 generation 的 running 工具调用）
       LangGraph StateGraph(ainvoke)
         planning → plan_validation → execution → tool_dispatch/approval_gate
           → observation → (execution 循环)
           → verification → semantic_verification
           → finalize | replanning → plan_validation
  → 图外 FinalizationService（成功/失败终态，Task+Run+事件+最终 Message 同事务）
  → RecoveryService 周期扫描 pending/过期 running/已决策 waiting_approval
```

### B.2 事实来源与所有权

- 业务数据库是**唯一事实来源**：`execution_steps`、`tool_calls`、`tool_results`、
  `task_events`、`tasks.final_answer` 等；Graph State 仅是摘要
  （`backend/app/agent/nodes/observation.py:27-67`、`verification.py:454-635`）。
- 所有权：`execution_owner + lease_generation + lease_expires_at`；所有执行侧写入先
  `lock_run_fenced`（`backend/app/agent/plan_store.py:506-512` 等）。
- Checkpoint：`FencedAsyncPostgresSaver` 在**同一 psycopg 事务**内锁 Run 行、采样
  `clock_timestamp()`、校验 owner/generation/status/thread/lease 后再写
  （`backend/app/agent/checkpoint.py:241-300`）。
- Graph 节点不写 Task/Run 终态；终态只在图结束后由 `FinalizationService` 提交
  （`backend/app/agent/nodes/finalize.py:16-40`、`services/finalization.py:127-350`）。
- SSE 只读 `task_events`，经公开白名单投影；REST 是业务状态权威
  （`services/public_event.py:46-63`、`04-C-3` 已验收基础设施）。

### B.3 实际生产工具

| 工具 | 参数 | 风险 | 审批 | 幂等 | 外部副作用 | 超时 | 重试 |
|---|---|---|---|---|---|---|---|
| `calculator` | `expression: str`（1..256） | low | 否 | 是 | 否 | 2s | 3 |
| `get_current_time` | `timezone: str`（默认 UTC） | low | 否 | 是 | 否 | 2s | 3 |

Registry 只注册上述两个工具（`backend/app/tools/registry.py:64-67`），运行期不可动态注册。
`test_approval_tool` 只存在于 `frontend/tests/e2e/runtime_app.py` 的隔离装配。

### B.4 明确的能力边界

- **顺序执行**一个 ready step，不并行（`docs/PHASE_02_BATCH_03_DESIGN.md:545-550`；
  `plan_store.py:530-571`）。
- 计划中的 `tool_args` 是**预先规划的静态参数**；普通规划节点不读取前序工具结果。
  只有 **Replanner** 能读取历史工具结果并生成新计划的参数
  （`agent/replanner.py:169-213`）。当前没有“步骤间任意动态数据流/变量绑定”。
- 生产 Registry 没有 `requires_approval=True` 工具，生产环境无法自然触发审批链路。
- 真实 Qwen 不在本轮范围；FakeProvider 只验证确定性调用逻辑。

---

## C. A1 — Planner / DAG 覆盖矩阵

### C.1 Planner、Schema、Validator、Store 实际实现

| 项目 | 实际实现 | 证据 |
|---|---|---|
| Planner 输入 | `objective`、`requirements`、Registry 工具定义、`max_steps`、`max_plan_bytes`；不可信数据分隔 | `agent/planner.py:141-177` |
| Planner 输出 | 严格 JSON object → `ExecutionPlan`；拒绝 Markdown/额外文本、原生 tool_calls、空响应、超长 | `planner.py:106-139` |
| Plan Schema | `PlanStep{id,name,description,tool_name,tool_args,depends_on,completion_criteria}` + `ExecutionPlan{steps,acceptance_criteria}`；`extra=forbid`、`frozen` | `agent/plan.py:55-136` |
| 服务端校验 | 步骤数 ≤50、ID 唯一/格式、自依赖、缺失依赖、Kahn 拓扑无环、工具注册、参数 Schema、risk/审批/外部副作用策略、计划大小 | `plan.py:175-361` |
| 计划持久化 | `persist_plan` 锁 Run + fence；单事务写全部步骤与 `plan_created/plan_updated`；同版本不同内容指纹冲突 | `agent/plan_store.py`；`tests/integration/test_plan_store_db.py:58-137` |
| 计划版本 | 服务端推进；重规划 `previous+1`；旧 pending → skipped；running 旧步骤拒绝重规划 | `plan_store.py`；`tests/integration/test_verification_and_plan_versions.py:309-377` |
| 旧计划复用 | planning/validation 以业务库最新版本为准，Checkpoint 旧版本被重载覆盖 | `nodes/planning.py`、`nodes/validation.py:29-43` |

### C.2 场景矩阵

| 编号 | 场景 | 现有测试/断言 | 覆盖级别 | 缺口 | 结论 |
|---|---|---|---|---|---|
| A1-01 | 合法多步骤计划 | `test_agent_plan.py::test_single_and_multi_step_plans_are_valid`；`test_agent_graph_db.py::test_multi_step_dag_executes_ready_steps_in_order` | 单元 + 真实 PG + 真实 Graph/FakeProvider | 依赖链仅 2 步 | 已覆盖 |
| A1-02 | 空计划 | `test_plan_rejects_invalid_types_and_empty_values`（`steps=[]` ValidationError） | 单元 | 无 Runtime 场景 | 已覆盖 Schema |
| A1-03 | 非法 JSON / Markdown | `test_planner_rejects_invalid_json_but_keeps_usage`、`...markdown_fences...` | 单元 | 无 | 已覆盖 |
| A1-04 | 重复 step ID | `test_plan_rejects_duplicate_step_ids` | 单元 | 无 | 已覆盖 |
| A1-05 | 不存在的依赖 | `test_validator_rejects_missing_dependency_and_unknown_tool` | 单元 | 无 Runtime 场景 | 已覆盖校验 |
| A1-06 | 循环依赖 | `test_validator_rejects_self_dependency_and_cycle` | 单元 | 无 Runtime 场景 | 已覆盖校验 |
| A1-07 | 非法工具名 | 同上；`test_planner_output_with_unknown_tool_is_rejected_by_validator` | 单元 | 无 | 已覆盖 |
| A1-08 | 非法工具参数 | `test_validator_rejects_invalid_tool_args`；two-phase `test_invalid_params_are_rejected_before_execution` | 单元 + PG | 无 Runtime 场景 | 已覆盖 |
| A1-09 | 步骤数量上限 | `test_plan_rejects_oversized_inputs`；`test_validator_rejects_step_limit...` | 单元 | 无 | 已覆盖 |
| A1-10 | 校验失败处理 | `test_invalid_plan_is_not_executed_and_planning_retries`；`test_persisted_invalid_plan_is_not_replanned_or_executed` | 真实 PG + Graph | 无 | 已覆盖 |
| A1-11 | 计划版本推进 | `test_failed_step_replans_advances_version_and_preserves_history`（v1/v2、replan_count=1） | 真实 PG + Graph | 无 | 已覆盖 |
| A1-12 | Replan 后旧计划 | 同测试 + `test_persist_replan_skips_pending_but_preserves_history` | 真实 PG + Graph | 无 | 已覆盖 |

### C.3 DAG 执行顺序

| 编号 | 场景 | 实际行为 | 现有证据 | 缺口 |
|---|---|---|---|---|
| A1-D1 | 无依赖步骤 | ready 集合按 `step_index` 升序取第一个 | `plan_store.py:530-571`；`test_tool_budget...` 含两个独立步骤但未断言顺序 | 无直接“多 ready 选择顺序”断言 |
| A1-D2 | 存在前置依赖 | 仅依赖全部 `completed` 才 ready | `test_multi_step...` 断言 `["one","two"]` 与 `step_started` 顺序 | 已覆盖 |
| A1-D3 | 多个前置依赖 | 代码要求所有依赖 completed；未找到多依赖执行场景 | `plan_store.py:540-550`；Validator 接受多依赖 | **缺口**（无执行测试） |
| A1-D4 | 前置失败后的后继 | `_propagate_failures` 递归置 `skipped` 并写事件 | `test_failed_step_skips_dependents_and_stops_controlled`（步骤 2 skipped，仅 1 次工具调用） | 已覆盖 |
| A1-D5 | 已完成步骤保留 | 重规划只 skip pending；completed 保留 | `test_persist_replan_skips_pending...` | 已覆盖 |
| A1-D6 | 已跳过步骤处理 | skipped 不重新执行；依赖 skipped 的后继继续传播 | 上述失败传播测试 + `_propagate_failures` | 已覆盖（单层） |
| A1-D7 | 多 ready 选择顺序 | 按 `step_index` 的最早者；**非并行** | 代码明确；无直接断言 | P2 覆盖缺口 |
| A1-D8 | Checkpoint 恢复不重复已完成步骤 | 业务库步骤/工具结果优先；已完成复用 | `test_completed_tool_is_reused_when_step_and_checkpoint_are_lost`、`test_plan_persisted_but_checkpoint_missing_is_reused` | 已覆盖 |

**结论**：Planner/Validator/Store 的严格性与拒绝路径充分；DAG 执行只缺“多前置依赖”和
“多个 ready step 选择顺序”的直接断言。建议 04-D-2-W 用一个 4 步计划覆盖：
`calc_a`、`calc_b`（均无依赖）、`time`（依赖 calc_a + calc_b）、`summary`（纯推理，依赖 time）。
断言步骤顺序为 `calc_a→calc_b→time→summary`，且无并行工具调用。

---

## D. A2 — 多工具执行与结果传递

### D.1 现有证据

| 检查点 | 实际实现/证据 | 结论 |
|---|---|---|
| 同一 Run 执行两种工具 | `test_multi_step_dag_executes_ready_steps_in_order`：calculator + get_current_time，2 条 tool_call | 已覆盖（真实 Graph + PG） |
| 参数校验 | Registry `validate_params`；`calculator` Pydantic；`get_current_time` 时区校验 | 已覆盖单元/集成 |
| Registry 查找 | `ToolRegistry.try_get/get`，未知工具拒绝并审计 | `test_unknown_tool_is_rejected_and_audited` |
| 工具调用持久化 | `tool_calls` 行、`tool_call_started/completed/failed` 事件 | `test_call_start_and_success_result_are_persisted` |
| ToolResult 持久化 | 独立 attempt 行，`tool_call_id + attempt_number` | `test_retry_preserves_failed_attempt_history`、two-phase 测试 |
| tool_call_id/attempt 关联 | `ToolExecutionResponse.attempt_number`；结果按 attempt 唯一 | 两阶段与 DB 测试 |
| ExecutionStep 与 ToolCall 关联 | 步骤 `output_data.tool_call_id/outcome/data`；Verifier 逐项比对 | `verification.py:375-406`；`test_completed_tool_evidence_passes_all_deterministic_checks` |
| 后续步骤使用先前结果 | **普通计划不支持动态绑定**；只有 Replanner 读取工具结果生成新计划 | `planner.py` 不含结果输入；`replanner.py:181-213` |
| 最终回答引用真实结果 | `build_verified_answer` 从 State 摘要生成；Finalization 重新收集 DB facts 并校验指纹/证据 | `finalize.py:76-107`；`finalization.py:143-330` |

### D.2 能力边界（重要）

- **不存在**“步骤 B 的 `tool_args` 引用步骤 A 的输出”这种动态数据流；计划参数是固定的
  JSON 值。模型在初次规划时看不到任何工具结果。
- 若要“根据前序结果决定后续参数”，当前唯一合法路径是：
  Verification 失败/语义验证要求重规划 → Replanner 在输入中收到
  `completed_steps` 与 `tool_results` → 生成新计划（`plan_version+1`）→ Executor 按新计划
  执行。该路径有真实 PG/Graph 测试（`test_failed_step_replans_advances_version...`），但
  不是任意数据流，也不是每个步骤之间都可重规划。
- 因此 04-D-2-W 的“依据已有执行证据完成的后续验证或推理步骤”应设计为**纯推理步骤 +
  语义 Verifier 引用工具证据**，不得宣称步骤之间传递了变量。

### D.3 建议综合场景（3–4 步）

```text
step calc       tool=calculator      args={"expression":"(128*36)+579"}   → 5187
step clock      tool=get_current_time args={"timezone":"UTC"}             depends_on=[calc]
step summarize  tool=null            depends_on=[calc, clock]             （纯推理）
acceptance_criteria: 结果 5187；时间存在；答案引用两条工具证据
```

- 断言：2 条 tool_calls（calculator、get_current_time）、2 条 succeeded ToolResult、
  `execution_steps[].output_data.tool_call_id` 指向真实调用；最终答案包含 5187 与 UTC 时间；
  语义验证 evidence 至少包含 1 条 `tool_result` 与当前步骤。
- 注意：`summarize` 的完成由 observation 写入 `{type:"reasoning", description}`，不是模型
  生成的自然语言推理；语义验证通过不代表推理内容由模型产生。

---

## E. A3 — 工具失败、重试与幂等性

### E.1 两阶段执行

| 阶段 | 实际行为 | 证据 |
|---|---|---|
| `prepare_call` | 校验 Run/fence/步骤/工具/参数/风险/外部副作用/审批策略；写 `pending`（`started_at=NULL`），**不写 started 事件、不执行** | `services/tool_execution.py:381-487` |
| `execute_prepared` | 重新锁 Run，校验 owner/generation/租约/Run 状态/审批；写 `running` + started 事件后，在事务外执行 | `tool_execution.py:572-697` |
| 结果回执 | 独立短事务写 ToolResult + 终态 + 事件；迟到成功降级 uncertain | `complete_call` `tool_execution.py:1051-1150` |
| 幂等键 | Run + 逻辑步骤 + 工具名 + 规范化参数；request_hash 不一致冲突 | `_resolve_request`、`test_same_idempotency_key_with_different_request_hash_is_rejected` |
| attempt | 独立结果行，后一次不覆盖前一次 | `test_retry_preserves_failed_attempt_history` |
| 重试上限 | 工具定义 `max_retries=3`；retry_count 持久化 | `tool_execution.py:1542-1580` |
| 已完成复用 | completed 直接返回持久化结果 | `test_execute_prepared_runs_once_and_reuses_completed_result` |
| 参数冲突 | 同逻辑调用不同参数拒绝 | `test_same_logical_call_with_changed_params_is_rejected` |
| 重复 started | 同 generation 未超时拒绝并发执行 | `test_concurrent_started_snapshot_execution_is_rejected` |
| uncertain | 超时/接管写 uncertain，不写成 failed | `test_timeout_is_recorded_as_uncertain_not_failed` |
| 非幂等 | 不自动重试 | `test_non_idempotent_uncertain_is_not_retried` |

### E.2 五类失败场景

| 场景 | 现有证据 | 真实依赖 | 故障注入 | 是否需要新 Runtime 场景 |
|---|---|---|---|---|
| A 可恢复失败→重试成功 | `test_retry_preserves_failed_attempt_history`（Provider 路径，`retry_failed=True`，attempt 2 成功） | PG | 需脚本化失败工具 | **需要**：Graph 计划路径当前不重试，只能重规划；建议测试工具 `flaky_test_tool`（仅隔离装配） |
| B 不可恢复→合法终态 | `test_failed_step_skips_dependents_and_stops_controlled`；`test_invalid_params_are_rejected_before_execution` | PG + Graph | 无需 | 已覆盖 |
| C 结果已存在→恢复复用 | `test_completed_tool_is_reused...`、`test_prepared_but_never_started_tool_call_is_safely_resumed` | PG + Checkpoint | 模拟崩溃/丢 Checkpoint | 已覆盖 |
| D uncertain 安全处理 | `test_uncertain_result_is_not_retried_automatically`、`test_reconcile_ignores_calls_of_current_generation` | PG | 超时 | 已覆盖（服务层） |
| E 旧代际迟到结果 | `test_stale_lease_cannot_write_result_and_takeover_reconciles`、`test_old_generation_and_expired_lease_are_rejected`、`test_late_completion_after_same_generation_retry_is_rejected` | PG | 接管/迟到写入 | 已覆盖；建议 Runtime 级迟到结果场景 |

**错误分类边界**：`failed` 是确定失败；`timeout/uncertain` 结果未知，非幂等工具不重试；
`ToolApprovalRequired` 等策略错误不进入重试。不得假定所有失败会重试。

---

## F. A4 — Verifier 与 Replanner

### F.1 确定性验证（数据库事实）

`DeterministicVerifier.verify_facts` 检查
（`backend/app/agent/verification.py:311-452`）：

1. 当前计划版本有步骤；2. 全部 terminal；3. 无 failed/skipped；
4. 已完成步骤依赖均已 completed 且存在；5. 工具步骤有 `completed` ToolCall +
   `succeeded` ToolResult；6. 步骤 `output_data` 与真实结果一致；7. 纯推理步骤有输出；
8. 无 pending/running/uncertain 调用；9. 无数据不一致；10. 空计划/未终态受控失败；
11. fence/租约丢失抛错，不伪造业务失败。

`VerificationReport.passed` 与 `status` 必须一致；通过时至少一条真实证据。
证据目录限定当前 Run/当前计划版本；其他 Run 的证据被拒绝
（`test_verifier_never_mixes_evidence_from_another_run`）。

### F.2 语义验证

| 检查点 | 实现 | 测试 |
|---|---|---|
| 严格 JSON Schema | `SemanticOutput` `extra=forbid`、长度/证据上限 | `test_semantic_verifier.py` 参数化用例 |
| 证据引用 | `EvidenceCatalog.validate`：ID 存在、属于当前 Run/计划、成功结果；target_achieved 必须有当前步骤证据，工具步骤必须引用成功 tool_result | `test_target_achieved_requires_current_step_and_tool_evidence`、`test_fabricated_or_other_run_evidence_is_rejected` |
| semantic_checked | 仅真正调用语义 Verifier 并成功生成报告才为 true | `semantic_verification.py:114-131` |
| replannable | 语义失败且 `replannable=true` 才进入重规划 | `test_semantic_failure_with_replannable_flag_enters_replanning` |
| 无效响应 | 非 JSON/非 object/Schema 不符/原生 tool_calls/矛盾输出 → `blocked`，不再调用 Verifier 修复 | 单元 + `test_invalid_semantic_evidence_blocks_without_extra_verifier_call` |
| 缓存与指纹 | `verification_completed` 事件 + `input_fingerprint`；重新校验 facts/证据后才复用 | `test_cached_verification_report_avoids_duplicate_llm_call`；`finalization.py:192-207` |
| Checkpoint 恢复复用 | 缓存报告经确定性校验与证据目录复核 | 同上 |

### F.3 Replanner

| 检查点 | 实现/测试 | 结论 |
|---|---|---|
| 触发条件 | 仅 `verification_result` 失败且 `replannable`；无报告/已通过 → `execution_blocked` | `nodes/replanning.py:22-31` |
| max_replans | `RunBudgetGuard.reserve_replan` + `execution_runs.replan_count`；超限 `replan_exhausted` | `test_replan_exhaustion_stops_with_explicit_stage_outcome`；`test_replan_counter_is_persistent_and_capped` |
| 原子版本更新 | `persist_replan` 单事务：旧 pending → skipped，completed/failed 保留，插入新版本 | `test_persist_replan_skips_pending_but_preserves_history` |
| 已完成步骤保留 | 同上，按 plan_version 分组断言 | 已覆盖 |
| 旧 pending 跳过 | 同上 + `plan_updated` 事件 | 已覆盖 |
| running 旧步骤 | 拒绝重规划（InvalidState） | `test_replan_rejects_running_old_step_and_version_jumps` |
| 新计划与历史证据 | Replanner 输入含 completed steps/tool results；新计划重新 Validator | `replanner.py:169-213`；`test_replanner_returns_candidate_without_control_fields` |
| 无效初始计划 | 未持久化可在预算内重规划；已持久化直接失败，不形成无 LLM 循环 | `test_persisted_invalid_plan_is_not_replanned_or_executed` |
| 连续无效重规划 | **只在单元层**验证拒绝；没有 Graph 级“连续非法重规划”场景 | 覆盖缺口 |
| 预算耗尽 | `replan_exhausted` / `budget_exhausted` | `test_replan_exhaustion...`、`test_llm_budget_exhaustion...` |
| 最终收敛 | 通过 → finalize；失败/耗尽 → 受控 failed stage | Graph 测试 |

### F.4 建议场景（04-D-2-W）

1. **重规划成功链**：v1 计划含 `calculator 1/0` → 确定性失败/replannable →
   Replanner 返回 v2 `calculator (128*36)+579` → 执行成功 → 语义验证引用 v2 工具证据 →
   Finalization completed。断言 `plan_version=2`、`replan_count=1`、v1 failed 保留、
   v2 completed、`plan_updated` 1 次、`run_completed` 1 次、最终答案引用 v2 结果。
2. **重规划耗尽**：max_replans=1，连续两次失败 → `replan_exhausted`，无 final_answer、
   无 completed，Task/Run 按真实策略 failed。
3. **连续非法重规划**：Replanner 连续返回非法 Schema/未知工具 → `invalid_plan`，
   不得放宽 Validator 或伪造成 completed。

---

## G. A5 — 人工审批

### G.1 完整链路证据

| 检查点 | 实现 | 现有测试 |
|---|---|---|
| 风险策略 | `ToolExecutionPolicy(approval_supported=True, allowed_risk=low/medium)`；外部副作用一律拒绝 | `test_approval_required_tool_is_fail_closed_without_started_event`；`test_high_risk_tool_is_rejected_by_policy` |
| ApprovalService | `ensure_pending` 幂等、绑定 `(run_id, tool_call_id, type)` + request_hash；只新建时置 waiting_approval | `test_approval_lifecycle_is_idempotent_and_bound_to_user` |
| 审批与 ToolCall 绑定 | 复合外键/request_hash 校验；参数变化不能复用 | `test_approval_is_bound_to_exact_request_hash_and_tool_call` |
| LangGraph interrupt | `interrupt({"approval_id",...})`；恢复后重跑节点但只读 DB 决策 | `test_approval_interrupt_resume_executes_once_and_finalizes` |
| Checkpoint | 中断时 Run `waiting_approval`，FencedSaver 允许写 | 同上；`test_checkpoint.py` |
| 用户批准 | 条件更新 pending→approved；工具执行前再次校验 request_hash/expiry | Runtime E2E 批准链 |
| 用户拒绝 | approved gate 不执行；`reject_prepared` 写 failed 审计；步骤 failed | `test_approval_rejection_resumes_to_controlled_failure`；Runtime E2E 拒绝链 |
| 审批到期 | `expire_due` 置 expired + `approval_rejected`；决策时过期也拒绝 | `test_expired_approval_is_rejected_by_expiry_scan`、`test_concurrent_approve_and_expiry_never_approve_after_deadline` |
| 重复决策/相反决策 | 同决策幂等返回；相反决策 `InvalidStateError`（409 语义） | `test_concurrent_approve_and_reject_have_exactly_one_winner` |
| 用户归属 | Task/Run/Approval 全部按 user_id 锁定；跨用户 404 | API 测试 + `test_approval_lifecycle...` |
| Recovery 恢复 | 已决策 waiting_approval → acquire + resume；pending 未过期继续等待 | `test_recovery_reconciles_orphan_and_resumes_decided_approval` |
| 恢复前授权复核 | `execute_prepared` 逐调用校验 approval 行/status/expiry/request_hash | `_check_approval_requirement`；two-phase 测试 |
| 只执行一次 | `execute_prepared` 幂等；completed 结果复用 | `test_execute_prepared_runs_once_and_reuses_completed_result` |

### G.2 Runtime E2E 已覆盖

`frontend/tests/e2e/runtime-approval.spec.ts`：

- 批准链：真实等待审批 → SSE live → Last-Event-ID 重连 → 审批中心批准 → Recovery →
  completed + 结构化最终回答；Token 240/60/300（04-C-3 验收）。
- 拒绝链：真实拒绝 → Task/Run failed、ToolResult `approval_rejected`。
- 运行中 SSE：真实 running → 终态事件。

### G.3 语义区分与缺口

- **批准成功 ≠ 工具已执行**：批准只写决策；执行需 `tool_dispatch` 通过 gate 后真实调用；
  工具失败/拒绝后的终态以 Runtime 持久化结果为准。
- 生产 Registry 无审批工具；验收使用隔离 `test_approval_tool`（medium、requires_approval、
  无外部副作用），不得修改生产风险等级或注册测试工具。
- 缺口：
  1. 审批**超时**只有 DB 测试，没有浏览器/HTTP E2E；
  2. 审批等待期间**用户取消**的浏览器综合场景（DB 有并发 approve vs cancel 测试）；
  3. 审批后、恢复前 Task/Run 状态被其他路径改变的 HTTP 级验证（DB 有部分）。
  建议 04-D-2-W 增加 1 个“审批超时 → failed”Runtime E2E；取消冲突可由 DB 测试 + 浏览器
  取消场景组合覆盖，不必重复全部组合。

---

## H. A6 — Checkpoint 与 Recovery

### H.1 Checkpoint

| 检查点 | 实现 | 测试 |
|---|---|---|
| FencedAsyncPostgresSaver | `checkpoint.py:142-300` | `test_checkpoint.py` |
| aput / aput_writes | 同事务 fence + 官方 saver 写入 | `test_aput_and_aput_writes_persist`、`test_aput_writes_uses_same_fence` |
| thread 标识 | Run 行 `thread_id` 必须匹配 | `test_thread_isolation_and_forbidden_management` |
| owner/generation | 行锁后校验 | `test_owner_and_generation_mismatch_reject_writes` |
| Run 状态/租约 | 只允许 running/waiting_approval 且 lease 未过期 | `test_expired_lease_and_terminal_run_reject_writes` |
| 同事务 fencing | 锁 Run → clock_timestamp → 校验 → 写 checkpoint，同一 psycopg 事务 | `test_fence_rechecks_lease_after_waiting_for_row_lock`、`test_inflight_write_blocks_takeover...` |

### H.2 Recovery 场景

| 场景 | 实现/测试 | 覆盖 |
|---|---|---|
| orphan pending | `_reconcile_orphan_pending`；`test_recovery_reconciles_orphan_and_resumes_decided_approval` | 已覆盖 |
| running 过期租约 | 扫描 + acquire + resume；`test_recovery_takes_over_expired_running_and_skips_pending_approval` | 已覆盖 |
| waiting_approval 已决策 | 恢复 resume；pending 未过期不抢占 | 同上 |
| 执行步骤中断 | 从业务库步骤/Checkpoint 继续；`test_completed_tool_is_reused...` | 已覆盖 |
| ToolResult 已持久化、Checkpoint 未提交 | 复用结果；`test_prepared_but_never_started...`、`test_completed_tool_is_reused...` | 已覆盖 |
| Checkpoint 已提交、终态事务未完成 | 只补写终态；`test_verified_final_checkpoint_can_be_supplemented_after_deadline`、`test_recovery_after_final_checkpoint_only_supplements_terminal_state` | 已覆盖 |
| finalization commit ambiguity | `test_finalization_commit_ambiguity.py` 三个场景（COMMIT 前回滚、COMMIT 后重试 already_terminal、永久冲突关闭残留调用） | 已覆盖 |
| stale owner | fence 拒绝旧写入 | `test_lease.py`、`test_checkpoint.py` |
| 新 generation 恢复 | generation 递增；旧执行者拒绝 | `test_new_generation_can_resume_a_completed_checkpoint`、`test_old_generation_cannot_resume_graph` |
| 已完成工具不重复执行 | 业务库/结果复用 | 已覆盖 |
| 非幂等 uncertain | 不自动重试，等待策略/审批 | `test_non_idempotent_uncertain_is_not_retried`、reconcile 测试 |
| 已终态不重新领取 | `claim_next_pending` 只取 pending；终态不在扫描 | `test_coordinator_db.py` |

### H.3 评估

- Batch 03-D 的恢复证据已覆盖**单节点/服务层**的全部关键矩阵，且使用真实 PostgreSQL。
- 尚无“跨多个 Agent 节点的综合恢复”（例如重规划后中断 + 工具结果已写 + Checkpoint
  未写 + 新 generation 恢复）的单一测试；各环节分别覆盖。建议 04-D-2-W 增加 1 个
  **跨节点恢复**场景，不要重复已有服务层测试。
- 进程崩溃模拟只能在独立测试进程；04-D-2-W 不得停止用户真实服务。

---

## I. A7 — 模型预算与 Deadline

### I.1 持久化账本

| 事实 | 位置 |
|---|---|
| 全局期限 | 首个 `task_events(budget_initialized)` 的 `deadline_at` |
| 已预占尝试 | 追加式 `llm_attempt_reserved` |
| 已确认尝试 | 追加式 `llm_attempt_confirmed`（成功/失败） |
| 累计 Usage | `execution_runs.token_usage` JSONB |
| 重规划 | `execution_runs.replan_count` |
| 已执行步骤 | `execution_steps.started_at IS NOT NULL` |
| 工具调用 | `tool_calls` 行数（同事务检查） |

`RunBudgetGuard.before_attempt`：锁 Run → fence/状态/租约 → DB 时间 → Deadline/LLM/Token
检查 → 写 reservation → commit → 返回 permit；commit 异常不得发送 HTTP
（`agent/budget.py:335-397`）。`after_attempt` 确认 + 合并 Usage；`after_failed_attempt`
确认失败不合合并 Usage（`budget.py:399-479`）。

### I.2 Provider HTTP 尝试

- QwenProvider 在**每次**实际 HTTP 尝试（首次与内部重试）前调用 `before_attempt`，
  成功/失败后分别确认（`backend/app/providers/qwen.py:140-190`）。
- 测试：`test_guard_reserves_before_first_send_and_each_retry`、
  `test_thirty_attempts_allowed_and_thirty_first_is_never_sent`、
  `test_retry_wait_is_capped_by_permit_deadline`。
- 预留次数 ≠ 平台成功计费次数：失败尝试也消耗 reservation；Provider 内部重试按真实
  HTTP attempt 计数，但平台是否计费由外部决定。

### I.3 Deadline

| 检查点 | 实现 |
|---|---|
| 期限来源 | 首次 `budget_initialized`：`execution_runs.started_at + max_time_seconds`；恢复/接管不重置 |
| 跨进程判断 | 行锁后 DB `clock_timestamp()` |
| 本地等待 | `time.monotonic()` 派生的 `deadline_monotonic` |
| 模型调用前 | `before_attempt` 拒绝 |
| 工具准备/执行 | `ToolExecutionService._lock_run` / `_deadline_exceeded` |
| 重规划前 | `replanning_node` 检查 |
| 迟到模型响应 | Usage 照实写入，但 `after_attempt` 抛 DeadlineExceeded，不进入成功路径 |
| 审批 | `expires_at = min(now+TTL, deadline)` |
| 最终 Checkpoint 后 | 只补写终态，可晚于 Deadline |

测试：`test_deadline_is_initialized_once_and_never_reset`、
`test_late_model_response_is_recorded_but_cannot_continue_success`、
`test_global_deadline_prevents_new_model_and_tool_calls`、
`test_verified_final_checkpoint_can_be_supplemented_after_deadline`。

### I.4 Usage 缺失

- Provider 缺失 Usage → `usage_reported=False`、计数 None；预算的 Token 检查只在
  `total` 已知时生效（`budget.py:358-365`、`llm_budget_reason`）。
- 因此 Usage 缺失时，系统仍会继续后续模型调用，仅受 `max_llm_calls` 限制；这不足以满足
  04-D-3 “usage 缺失即停止后续调用”的验收要求，需要额外控制（见 J）。

---

## J. 04-D-3 预算执行机制预检

### J.1 当前已强制执行的限制（A 类）

| 限制 | 是否强制 | 机制 |
|---|---|---|
| 单 Run 最大 LLM 调用次数 | **是** | `TASKFORGE_MAX_LLM_CALLS`（默认 30），每次 attempt 前检查 reservation |
| 单 Run Token 上限 | **部分** | `TASKFORGE_MAX_TOKENS`（默认 100000）；仅在 Usage 已知且累计 ≥ 上限时阻止下一次调用 |
| 单 Run 最大步骤/工具/重规划 | 是 | `max_steps`、`max_tool_calls`、`max_replans` |
| Provider 单次输出 Token | 是（请求参数） | `TASKFORGE_QWEN_MAX_OUTPUT_TOKENS`（默认 4096）→ `max_tokens` |
| Deadline | 是 | DB 时间 + 持久化 deadline |

### J.2 仅有事后统计/非目标限制（B 类）

- 单任务 6 次调用：**不是**独立产品限制；只能把进程级 `TASKFORGE_MAX_LLM_CALLS` 设为 6。
- 单任务 20,000 Token：只能设置进程级 `TASKFORGE_MAX_TOKENS=20000`；且不是严格单次
  硬上限：第 N 次调用返回后可能超过 20,000，阻止的是第 N+1 次。
- 整批 30 次调用、60,000 Token：**没有任何系统账本**；`RunBudgetGuard` 按 Run 记账，
  新 Run/重试会得到新预算。
- Provider 内部重试消耗 `max_llm_calls`，但 6 次/20k 若按“模型调用”理解，需明确是否
  包含内部 HTTP 重试（当前预算按 HTTP attempt 计，不是按逻辑调用）。
- Usage 缺失：**不会**停止后续调用；只记录未知。

### J.3 需要 04-D-3 额外实现/授权（C 类）

1. **单任务预算包装层**：在隔离验收进程中设置 `TASKFORGE_MAX_LLM_CALLS=6`、
   `TASKFORGE_MAX_TOKENS=20000`（冻结到首个 Run），或新增测试专用 Provider 包装器，
   在每次调用前读取**跨 Run**账本。
2. **整批预算**：需要独立验收脚本维护 30 次/60,000 Token 的批级账本；不得宣称系统
   已内置。
3. **Usage 缺失即停止**：需要在验收 Provider 包装器/调用前检查中实现“本次 usage 未
   返回则拒绝后续调用”，或新增生产预算逻辑（后者属于生产代码变更，须单独授权）。
4. **调用前/后核算**：验收脚本在每次真实请求前检查剩余预算，请求后按实际 usage 记账；
   预留与确认分离，不得把 reservation 当平台计费。
5. **建议**：04-D-3 使用单任务、单 Run、最小场景；禁止重试/重规划放大调用；预算以
   Provider 包装层的硬拒绝为准，不以事后统计为准。

---

## K. A8 — 最终回答与 Assistant Message

### K.1 Finalize 与终态

| 检查点 | 实现/测试 | 结论 |
|---|---|---|
| final_answer Schema | 确定性 JSON：stage/objective/verification/acceptance_criteria/completed_steps/tool_results；≤32,000 字符，超长截断并标记 | `nodes/finalize.py:76-107` |
| 生成条件 | 仅 `VerificationReport.passed && semantic_checked`；否则 final_answer=None | `finalize.py:21-40` |
| 验证证据 | 引用 report.checks/evidence/answer_basis；不额外调用模型 | 同上 |
| 工具结果/用户目标 | 来自 State 摘要；Finalization 再用 DB facts 复核 | `finalization.py:143-330` |
| Task/Run 终态事务 | Task+Run+final_answer+run_completed 同事务；owner/lease 清理 | `finalization.py:324-350` |
| 失败/取消 | 不写 final_answer、不写 assistant Message | `finalization.py:352-470`；`test_failure_does_not_create_assistant_message` |
| 重复 Finalization | `already_terminal`，不重复事件/消息 | `test_commit_succeeded_but_caller_saw_error...` |
| FinalMessageConflictError | 确定性 UUID 被占用/内容不一致/多个历史消息 → 阻断终态 | `message_bridge.py:51-117`；`test_final_message_db.py` |

### K.2 Assistant Message

- 确定性 UUID：`uuid5(namespace, "task:<task_id>")`（`message_bridge.py:42-48`）。
- 仅在 `task.conversation_id != None` 且 Conversation 未删除时创建；同一事务。
- 内容 = final_answer[:32000]，`content_type=markdown`；metadata 记 task_id/run_id/source，
  超长才记 truncated（当前 final_answer 上限同为 32000，正常不触发）。
- 失败/取消不写；重复/并发只有一条；历史一致消息复用；Conversation 删除不重建。
- 测试：`test_success_creates_one_final_message_in_terminal_transaction`、
  `test_failure_does_not_create_assistant_message`、`test_concurrent_finalization_creates_exactly_one_message`、
  `test_deleted_conversation_does_not_block_terminal_commit` 等。

### K.3 当前产品边界（重要）

- 前端 `TaskCreateDialog.vue:79` 创建任务时**不传 conversation_id**；`TaskService.create`
  仅在请求带 conversation_id 时写 USER Message。因此当前 UI 创建的任务**没有
  Conversation、也不会生成最终 assistant Message**；`final_answer` 仍持久化并展示。
- 这是 Batch 04-A 已知边界（“已有 Conversation 时桥接最终消息”），不是本轮新缺陷；
  若 04-D-2-W 要验收最终 Message，必须通过 API 创建 Conversation + Task，不能依赖
  当前 UI 创建路径。
- 长回答：finalize 截断到 ≤32,000；SSE `final_answer` 仅为最多 4,000 字符预览，
  完整回答必须读 Task 详情（API 契约 v1.5.0）。前端结构化解析失败回退 Markdown。

### K.4 前端兼容性

| 组件/逻辑 | 覆盖 |
|---|---|
| `StructuredFinalAnswer` / `FinalAnswerCard` / `MarkdownContent` / `JsonViewer` / `TokenUsageCard` | 组件测试 + E2E |
| 合法结构化 JSON / 未知 Schema / 非法 JSON | `final-answer.spec.ts`、`final-answer-card.spec.ts`、`structured-final-answer.spec.ts` |
| 单/多工具、多步骤、重规划后结果 | 结构解析按数组渲染；E2E 有 calculator 与审批工具，但没有多步骤/重规划浏览器最终回答 |
| 失败/取消/历史 Run | E2E/Task 详情组件测试 |
| 不硬编码 calculator/5187 | 代码无硬编码；测试用 5187 仅作为真实结果断言 |

缺口：没有“重规划后多版本最终回答”的浏览器证据；建议 04-D-2-W 的 Group B 场景补一个
FakeProvider 重规划后展示断言（可复用 Runtime E2E）。

---

## L. A9 — running 取消真实 Runtime E2E 设计（04-D-2-W 必验）

### L.1 现状

- DB 层已有：取消 pending/running/waiting_approval、审批 rejected、running 工具
  uncertain、取消 vs 完成/审批/迟到结果竞争（`test_approval_recovery_finalization_db.py`、
  `test_coordinator_db.py`）。
- HTTP API 仅有 pending 任务取消 E2E（`task-detail.spec.ts:181-200`）。
- **没有**“HTTP + 真实 Runtime + 浏览器取消 running Task”的完整 E2E（04-D-1 遗留项）。

### L.2 设计

测试装配（仅 `frontend/tests/e2e/runtime_app.py` / 测试 Provider，不改生产）：

```text
BlockingRuntimeFakeProvider(BaseProvider):
  - 对 objective 前缀 BLOCK_RUN 的规划请求：先 set started_event，再 await release_event
  - 释放后返回合法 plan（calculator）
  - 永不使用 sleep 判定状态
```

步骤：

1. 独立测试用户通过浏览器登录，使用 UI 创建任务（objective 触发阻塞 Provider）。
2. 真实 Coordinator 领取 Run；轮询 REST 断言 `Task/Run = running`（不是 sleep）。
3. 浏览器通过 SSE 显示 live（`data-sse-status=live`，事件 id > 0）。
4. 点击“取消任务”→ 确认对话框 → 发送真实 `POST /tasks/{id}/cancel`。
5. 断言 Task/Run → cancelled；`run_cancelled` 事件恰好 1 次；
   `final_answer` 为空；无 `run_completed`；无 assistant Message。
6. 释放 Provider 的 `release_event`（模拟迟到结果）；断言无 completed、无成功工具结果
   被写成权威成功；旧 handler 的写入被 fence/终态拒绝。
7. 断言本地槽位释放：再创建一个普通 calculator 任务并完成（证明进程槽位未被泄漏）。
8. 断言 SSE 最终显示“已取消”，REST 详情一致；历史 Run 不被旧事件污染。

约束：

- 取消不保证撤回已发出的外部请求/计费；允许审计/Usage 保留。
- 不提前释放仍由 Handler 持有的槽位；不得用 sleep 猜测 running。
- 进程崩溃/强杀场景不在此 E2E；必要时用独立测试进程。
- 现有 `runtime_app.py` 的 `sse_max_connection_seconds=6` 与客户端稳定窗口 10s 的
  预算累计风险需在 W 中一并处理（调大或隔离该用例）。

### L.3 通过标准

Task/Run cancelled；`run_cancelled` 1 次；无 completed/final_answer/最终 Message；
迟到的工具结果不覆盖权威状态；槽位可再次使用；SSE/REST 一致；无 5xx；浏览器无 pageerror。

---

## M. A10 — SSE 与 Agent 状态综合闭环

### M.1 公开事件映射

`services/public_event.py:46-63` 实际白名单：

| 数据库事件 | 公开事件 |
|---|---|
| run_started | task_started |
| plan_created | plan_created |
| plan_updated | plan_updated |
| step_started/completed/failed | 同名 |
| tool_call_started/completed/failed | 同名 |
| approval_requested/approved/rejected | 同名 |
| run_completed/failed/cancelled | task_completed/failed/cancelled |
| error_occurred | error |

未列出的内部事件（含 `step_skipped`、`budget_initialized`、`llm_attempt_*`、
`verification_completed`、`assistant_message_created`）一律不公开；公开载荷只含白名单字段，
失败原因映射为固定安全文案（`public_event.py:96-114`）。

### M.2 覆盖

| 检查点 | 证据 | 结论 |
|---|---|---|
| 事件对应真实事务 | 各节点/服务在业务事务内 append；`test_event_sequence.py` | 已覆盖 |
| 序号单调、允许缺口 | `test_sequential_sequence_numbers`、`test_concurrent_appends_are_unique_and_contiguous`、`test_duplicate_sequence_rejected...` | 已覆盖 |
| 重规划后计划版本 | `plan_updated` 事件 + 前端多版本截图/组件 | 已覆盖（无浏览器重规划事件断言） |
| 工具多次尝试 | `tool_call_*` 带 attempt_number；前端实时事件面板 | 已覆盖（服务/组件） |
| 审批恢复状态 | Runtime E2E approval_requested/approved + resumed | 已覆盖 |
| 最终回答 REST 同步 | 04-C-3/04-D-1 SSE 终态需 REST 确认 | 已覆盖 |
| Token Usage | 终态投影 + Run token_usage | 已覆盖 |
| 失败/取消终态 | public_event 投影 + Runtime E2E failed | 已覆盖（取消无 Runtime E2E） |
| 历史 Run 隔离 | Store 按 Run 游标/事件缓存 | 已覆盖单元 |
| 不暴露内部推理 | 白名单 + `test_internal_and_unknown_events_are_never_public` | 已覆盖 |

### M.3 层级

- 第一层：确定性单元（public_event、runStream、parser）。
- 第二层：真实 PG/Checkpoint（事件序号、SSE DB 流）。
- 第三层：完整 Runtime + FakeProvider（Runtime E2E）。
- 第四层：真实 HTTP/SSE（`test_sse_shutdown_http.py`、Runtime E2E 的 SSE）。
- 第五层：浏览器关键链路（审批、恢复、最终回答）。

04-D-2-W 不重复 SSE 基础设施；只补 Agent 事件语义/重规划/取消的浏览器断言。

---

## N. 已确认缺陷清单

本轮只读审查**未确认到 P0/P1 产品缺陷**。未发现：

- 错误任务成功（Finalization 重新校验 DB facts/指纹/证据/Deadline）；
- 执行所有权绕过（所有写入 fence）；
- 重复副作用（两阶段 + 幂等 + uncertain）；
- 审批绕过（逐调用 gate + request_hash + expiry）；
- 预算失控（reservation 账本 + 30 次测试）；
- 关键数据泄露（公开白名单 + 最小披露）。

发现的均为**验收覆盖缺口/能力边界**，列入 O/P，不冒充产品缺陷。

---

## O. 潜在风险与当前能力边界

| 编号 | 风险/边界 | 级别 | 说明 |
|---|---|---|---|
| R-01 | 无 running 取消的真实浏览器 E2E | P1 验收缺口（非产品缺陷） | DB 状态机已覆盖；04-D-2-W 必补（A9） |
| R-02 | 审批超时/取消冲突无浏览器 E2E | P2 覆盖缺口 | DB 测试已有；建议补 1 个超时 Runtime E2E |
| R-03 | 无“多前置依赖/多 ready 顺序”执行断言 | P2 覆盖缺口 | 代码按 step_index 顺序；建议 4 步 DAG 场景 |
| R-04 | 无跨节点综合恢复测试 | P2 覆盖缺口 | 单环节均有 PG 测试；建议 1 个重规划+中断场景 |
| R-05 | 计划参数无动态结果绑定 | 能力边界（设计如此） | 只有 Replanner 读取历史结果；不得宣称任意数据流 |
| R-06 | 纯推理步骤无模型推理产出 | 能力边界/潜在语义弱化 | observation 写 description；语义 Verifier 决定是否通过 |
| R-07 | 最终回答超长截断可能破坏 JSON 结构 | P2/P3 | 前端回退 Markdown；不伪造内容 |
| R-08 | UI 创建任务无 Conversation → 无最终 Message | P2 产品完整性 | 设计仅对有 Conversation 的任务桥接；API 可验收 |
| R-09 | Usage 缺失时不停止后续调用 | P2 预算边界 | 04-D-3 需包装层；不得宣称 Token 硬限制 |
| R-10 | 预算按 Run，不按 Task/批 | 能力边界 | 重试/新 Run 重置；整批 30/60k 需外部账本 |
| R-11 | 创建准入不计 pending（04-D-1 记录） | P3 语义待确认 | 本轮不改变 |
| R-12 | Runtime E2E `sse_max_connection_seconds=6 < 10s` 稳定窗口 | P3 测试时序 | 4 个 Runtime 用例通过；建议 W 调大 |
| R-13 | `syncLive` 快照非原子 | P3（PR-09） | 终态短暂混排；既有覆盖正常路径 |
| R-14 | 历史 Qwen Key 事件 | 独立未关闭安全事件 | 不得宣称已轮换/关闭 |
| R-15 | 无真实 Qwen/真实网络故障注入 | 范围边界 | 04-D-3 单独授权；本轮不消耗预算 |

---

## P. 缺失测试与建议补充范围

按优先级（全部在 04-D-2-W 测试白名单内，除非另注明）：

1. **A9 running 取消完整 E2E**（浏览器 + HTTP + 真实 Runtime + FakeProvider barrier）。
2. **A2/A1 综合 4 步 DAG**：calculator + get_current_time + 多依赖 + 纯推理；
   覆盖多 ready 顺序、多前置依赖、两种工具同 Run、最终答案引用真实证据。
3. **A4 重规划成功链 + 耗尽 + 连续非法重规划**：
   - 成功链已有近似（单步失败→v2 成功）；补多步骤 + 最终答案/消息断言。
   - 连续非法重规划：Graph 级 `invalid_plan`，不进入无界循环。
4. **A5 审批超时 Runtime E2E**：approval TTL 极短 → expire_due → Recovery → failed；
   断言无工具执行、无 completed、approval_rejected(expired)。
5. **A6 跨节点恢复**：重规划后工具结果已持久化 + Checkpoint 丢失 + 新 generation；
   断言只补写/复用，不重复工具副作用。
6. **A10 重规划/取消的浏览器 SSE 断言**：plan_updated、run_cancelled、历史 Run 隔离。
7. **A8 最终 Message 验收**：通过 API 创建 Conversation + Task，断言 assistant Message
   与 final_answer 一致、确定性 UUID、重复 Finalization 不重复；失败/取消无消息。
8. **A3 可恢复失败重试（计划路径）**：若产品要求工具级重试，需明确是否允许在计划路径
   使用 `retry_failed`；当前 Graph 不重试，只能重规划。若只验收现状，记录为能力边界。
9. **A7 预算边界**：已有 30 次/Token/Deadline 测试充分；04-D-2 不必重复；04-D-3 用
   包装层。

---

## Q. 04-D-2-W 修改白名单（建议）

允许：

- `backend/tests/**`
- `frontend/tests/**`
- 测试专用 Provider/FakeProvider（`frontend/tests/e2e/runtime_app.py`、`backend/tests/support/**`）
- 测试专用工具与 Fixture（只在隔离装配注册）
- `docs/PHASE_02_BATCH_04D2_REPORT.md`
- `docs/screenshots/04-d/04-d-2/**`
- `AGENTS.md` 阶段交接

不允许（未经单独授权）：

- `backend/app/**` 生产代码；
- 生产 Tool Registry / 风险等级 / 审批策略；
- 公开 API、Schema、Migration、依赖、冻结 ADR；
- `.env`、密钥、真实 Qwen 配置；
- 04-C / 04-D-1 历史截图与报告。

若动态验收确认生产缺陷，提交单独授权清单：精确文件/行号、根因、触发条件、影响范围、
最小修复、回归测试、是否影响冻结设计。本轮**未提出**该清单。

---

## R. 动态验收执行顺序与精确命令

必须串行，禁止并行启动争用端口/资源的服务；失败先保留证据并分析。

### R.1 预备（只读/静态）

```bash
cd backend
uv run ruff check .
uv run ruff format --check .
uv run mypy app
uv lock --check
uv run alembic heads

cd ../frontend
npm run type-check
npm run lint
npm run format:check
```

### R.2 后端（串行）

```bash
cd backend
uv run pytest -q
```

预期历史基线 656；只允许增加，不得删除/跳过既有测试。

### R.3 前端单元/构建（串行）

```bash
cd frontend
npm run test
npm run build
```

生产 bundle 扫描：

```bash
grep -ril "element-plus\|elementplus" dist || true
grep -ril "dev:mock\|taskforge-mock" dist || true
```

### R.4 主 E2E

```bash
cd frontend
npm run test:e2e -- --project=chromium
```

### R.5 Runtime E2E（04-D-2-W 新增场景）

```bash
cd frontend
npm run test:e2e -- --project=runtime
```

新增 A9 场景必须使用独立 run id、独立临时 PG、独立端口；正式截图：

```bash
E2E_SCREENSHOT_DIR=../docs/screenshots/04-d/04-d-2 npm run test:e2e -- --project=runtime
```

普通运行截图仍写 `frontend/test-results/screenshots/<E2E_RUN_ID>`。

### R.6 清理核验

```bash
cd ../  # repo root
git status --short
ls "$TEMP" | grep tf_e2e_pg || true
```

- 不得删除 `tf_pg_bbf0qdov`。
- 不得覆盖 04-C / 04-D-1 截图。
- 失败时不得无原因重复执行直到偶然通过。

---

## S. 安全与环境隔离检查

| 检查项 | 结果 |
|---|---|
| 本轮文件写入 | 仅本报告 |
| 生产代码/测试/Migration/依赖 | 未修改 |
| 服务启停 | 无 |
| 业务数据库访问 | 无 |
| `.env` / 凭据读取或输出 | 无 |
| 真实 Qwen 调用 | 无；预算未消耗 |
| Git 写操作 | 无 |
| E2E 资源继承 | 沿用 04-D-1 的 `E2E_RUN_ID`/manifest/定向清理/截图隔离 |
| Redis 测试装配 | 进程内 RESP 替身（PING 及握手命令），**不是真实 Redis**；不参与执行权 |
| 生产审批工具 | 未新增；`test_approval_tool` 仅隔离装配 |
| 历史截图 | 未触碰 |

---

## T. 最终结论

**READY（条件式）— 可进入 04-D-2-W，但需按 Q/R 白名单与 R.4/R.5 串行门禁执行。**

理由：

- Agent Runtime 的真实实现完整：Planner/Validator/PlanStore、顺序 DAG、两阶段工具、
  Deterministic/Semantic Verifier、Replanner、审批 interrupt/resume、Recovery、
  Finalization、确定性最终回答与 Message，均有真实 PostgreSQL/Graph/FakeProvider 证据。
- 未确认 P0/P1 产品缺陷；不存在需要立即修改生产代码的阻塞项。
- 主要缺口是**验收覆盖**：A9 running 取消浏览器 E2E（04-D-2-W 必验）、多步骤/多工具
  综合场景、重规划成功/耗尽/非法链、审批超时 Runtime E2E、跨节点恢复、最终 Message
  API 验收。它们均可在测试白名单内完成。
- 能力边界必须如实记录：顺序执行而非并行 DAG；无步骤间动态数据绑定；生产无审批工具；
  Usage 缺失时 Token 预算不生效；预算按 Run 记账，整批预算需外部账本。

本轮到此停止；未进入 04-D-2-W，未运行任何测试，未执行 Git 写操作，等待用户正式授权。

---

**报告结束。**