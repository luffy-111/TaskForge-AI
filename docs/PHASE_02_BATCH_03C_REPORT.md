# Phase 02 / Batch 03 / 03-C 实施报告

| 项目 | 内容 |
|---|---|
| 批次 | 03-C：确定性 Verifier、受限语义 Verifier、Replanner、持久化全局预算与 Deadline |
| 实施日期 | 2026-11-28 |
| 开工基线 | `HEAD=2b26f7d13d314c982ef159e80eb4abf383e62a43` |
| 最终状态 | **CLOSED**（03-C 范围内验收通过；收尾审查无阻断性缺陷；生产 Runtime 仍默认关闭） |
| 收尾审查 | 2026-11-28，见第二十五节“最终归档前审查（Final Closure Review）” |
| 本批不包含 | ApprovalService、interrupt/resume、完整取消、RecoveryService、Task/Run 终态提交、公开 API/SSE |
| Migration / 依赖 | 无新增 Migration；无新增依赖；`uv.lock` 102 packages |

---

## A. Git 基线与变更范围

- 开工 `HEAD=2b26f7d`（03-B 最终成果），`git status` 仅包含 03-C 工作树变更；
  本轮未执行任何 Git 写操作（无 `add/commit/push/reset/clean/checkout`）。
- 未修改冻结 ADR、历史 Migration、`.env`、密钥、ShopPilot 或现有 `taskforge` 数据。
- 所有真实 PostgreSQL 验收脚本均创建唯一临时数据库，结束后 `DROP ... WITH (FORCE)`；
  验收完成后确认无 `taskforge_03a_/03b_/03c_` 残留库，基础 `taskforge` 库仍存在。
- 未调用真实千问；所有 Provider 测试使用 `FakeProvider` 或 `FakeTransport`，
  不发起外网请求，不消耗模型余额。

新增（核心）：

```text
backend/app/core/execution_errors.py
backend/app/agent/stage.py
backend/app/agent/verification.py
backend/app/agent/semantic_verifier.py
backend/app/agent/replanner.py
backend/app/agent/nodes/verification.py
backend/app/agent/nodes/semantic_verification.py
backend/app/agent/nodes/replanning.py
backend/scripts/verify_batch03c_verification.py
backend/tests/support/graph_provider.py
backend/tests/unit/test_provider_attempt_guard.py
backend/tests/unit/test_semantic_verifier.py
backend/tests/unit/test_replanner.py
backend/tests/integration/test_run_budget_persistent.py
backend/tests/integration/test_verification_and_plan_versions.py
backend/tests/integration/test_agent_graph_verification.py
docs/PHASE_02_BATCH_03C_REPORT.md
```

修改：`budget.py`、`graph.py`、`runtime.py`、`plan_store.py`、`planner.py`、
`state.py`、`manager.py`、`nodes/*`、`providers/{base,fake,qwen}.py`、
`services/tool_execution.py`、`tools/exceptions.py`，以及为 03-C 流程校准的既有测试和
03-B 验收脚本。数据库 Schema、Alembic head（`0003_runtime_domain`）与依赖均未改变。

---

## B. 本批设计映射

| 冻结要求 | 实现位置 |
|---|---|
| 确定性验证先于 LLM，只信 PostgreSQL | `verification.py::DeterministicVerifier` |
| LLM 语义验证受限、严格 JSON | `semantic_verifier.py` |
| 结构化 Verification Report | `verification.py::VerificationReport` |
| 服务端校验 evidence ID | `EvidenceCatalog.validate`、`SemanticVerifier._validate_evidence` |
| Replanner 与版本推进 | `replanner.py`、`PlanStore.persist_replan` |
| `plan_version+1`、旧计划保留、completed 不重写 | `persist_replan` 原子事务 |
| 持久化全局预算、跨 Checkpoint/接管不重置 | `RunBudgetGuard` + `task_events` |
| Provider 每次真实 HTTP 尝试先预占预算 | `QwenProvider` + `AttemptGuard` |
| 30 次上限、第 31 次不发 HTTP | `RunBudgetGuard.before_attempt` |
| 全局 Deadline 持久化、不因恢复/重规划重置 | `budget_initialized` 事件 + DB 时间 |
| 失败分类与图路由 | `stage.py`、`nodes/*`、`graph.py` |
| 基于真实证据的 Finalize，无额外 LLM | `nodes/finalize.py::build_verified_answer` |
| 不写 Task/Run 终态（03-D 负责） | `manager.py` 保持 `stage_completed` 非终态 |

---

## C. 确定性 Verifier

`DeterministicVerifier.verify()` 在一个锁定 Run 的短事务中收集事实，随后全部基于
数据库判定，不读取 Checkpoint State：

1. 当前计划版本存在步骤（以 `execution_steps.plan_version = max(plan_version)` 为准）。
2. 当前版本所有步骤均为 terminal（completed/failed/skipped）。
3. 不存在 failed/skipped；任一失败步骤产生 `step_failed:<logical_id>[:error]` 且
   `replannable=True`（仅在无数据不一致/未解决调用时）。
4. 已完成步骤的依赖均已完成，且依赖行存在。
5. 需要工具的已完成步骤存在成功的 `tool_calls(status=completed)` 与
   `tool_results(outcome=succeeded)`。
6. 步骤 `output_data` 的 `tool_call_id/outcome/data` 与真实工具结果一致。
7. 纯推理步骤具有非空 output。
8. 不存在 pending/running/uncertain 工具调用；存在则 `blocked`。
9. 当前计划版本内没有数据不一致；否则 `inconsistent_data`。
10. 未终态步骤 → `incomplete`；空计划 → `inconsistent_data`。
11. 运行必须仍处于当前 owner/generation/租约；否则 `LeaseLostError` 向外传播，
    绝不伪造成业务失败。

验证使用数据库状态而非 State；其他 Run 的步骤/工具结果不会进入 EvidenceCatalog。

---

## D. 受限语义 Verifier

- 系统提示含固定标记 `TASKFORGE_SEMANTIC_VERIFIER_V1`，只输出单个严格 JSON object。
- 输入仅包括：目标、验收标准、当前计划步骤摘要、历史已完成步骤、工具调用/结果摘要、
  证据目录 UUID 列表；不包含密钥或完整外部文本。
- 输出模型 `SemanticOutput`：`status/summary/unmet_criteria/failure_reason/evidence/
  replannable/answer_basis`，`extra="forbid"`、长度上限、证据最多 50 条。
- 拒绝：原生 Tool Calling、空响应、超 128 KiB、非 JSON、非 object、Schema 不符、
  伪造/其他 Run 的 evidence、未成功工具证据、`target_achieved` 无当前计划步骤、
  有工具步骤但未引用成功 `tool_result`。
- 语义验证调用使用 `budget.view("verifier")`，与 Planner/Replanner 共享同一持久化
  预算；超时、Provider 错误、预算/期限/租约异常均受控处理，不重试验证器本身。
- 确定性检查失败时语义验证不会运行；模型的“完成”结论不能覆盖确定性失败。

---

## E. 验证报告与缓存

- `VerificationReport` 为服务端拥有的严格模型：`passed` 必须与 `status="passed"`
  一致，通过时必须至少引用一条真实证据。
- 报告以 `verification_completed` 事件追加到 `task_events`（含 plan_version、
  status、passed、完整报告），单条上限 64 KiB。
- 缓存只用于避免“验证完成但最后 Checkpoint 写入失败”时重复调用 Verifier；
  复用前重新执行确定性验证并重新校验证据目录，损坏/过期/其他版本报告按不存在处理。
- 语义验证异常与预算/期限阻断不写成功缓存。

---

## F. Replanner 与计划版本

- `Replanner.replan()` 输入：目标、验收标准、当前计划、已完成步骤及真实输出、
  工具结果、失败报告、剩余 LLM/时间预算、可用工具、`max_steps`。
- 输出仅为候选 `ExecutionPlan`；模型不能输出 `plan_version`、风险、审批、预算、
  owner/generation、timeout 等控制字段。
- 服务端再次执行 `PlanValidator`；非法依赖、循环、未知工具、参数 Schema 错误均拒绝。
- 版本推进只允许 `PlanStore.persist_replan(plan_version=previous+1)`；单事务内：
  - 锁定 Run 并校验 fence/状态；
  - 旧版本中 pending 步骤原子标记 `skipped`（原因 `superseded_by_replan`）并写事件；
  - 旧版本 completed/failed 步骤及工具证据原样保留；
  - 存在 running 旧步骤时拒绝重规划（数据不一致，不静默跳过）；
  - 插入新版本步骤与 `plan_updated` 事件。
- `execution_runs.replan_count` 为权威计数；`max_replans=3`，耗尽后受控结束。
- 重规划本身经 `budget.reserve_replan()` 预占并写入 `replan_started`；重规划 LLM 调用
  同样经过 Provider attempt guard，共享 30 次预算。
- 所有循环均受 `max_replans`、LLM/Token 预算、Deadline、步骤/工具预算与 LangGraph
  `recursion_limit` 约束，无手写无界循环。

---

## G. 持久化全局预算

预算事实直接复用现有表，无 Migration：

| 事实 | 持久化位置 |
|---|---|
| 全局期限 | 首个 `task_events(budget_initialized)` 中的 `deadline_at` |
| 已预占 LLM 尝试 | 追加式 `task_events(llm_attempt_reserved)` |
| 已确认（成功/失败）尝试 | 追加式 `task_events(llm_attempt_confirmed)` |
| 累计 Usage | `execution_runs.token_usage`（JSONB） |
| 重规划次数 | `execution_runs.replan_count` |
| 已执行步骤数 | `execution_steps.started_at IS NOT NULL` |
| 工具调用预算 | `tool_calls` 行计数（同一事务内检查） |

`RunBudgetGuard.before_attempt()` 的顺序：

1. 锁定 `execution_runs` 行并校验 owner/generation/Run 状态/租约；
2. 采样数据库 `clock_timestamp()`；
3. 校验 Deadline、LLM 次数、Token 预算；
4. 追加 `llm_attempt_reserved` 并提交；
5. 返回含 `attempt_id/attempt_number/timeout/deadline_monotonic/purpose` 的许可；
6. 只有提交成功后才允许发送 HTTP。提交异常/结果不明 → `BudgetPersistenceError`，
   绝不发送请求；已提交的预占按保守消耗处理，不退款。

`after_attempt()` 在短事务内确认尝试、合并 Usage（已知/未知分别计数）、写
`llm_attempt_confirmed`；`after_failed_attempt()` 确认失败但不合并 Usage。重复确认、
无预占的许可均被拒绝。

---

## H. Provider HTTP 尝试闸门

- `BaseProvider.chat_completion(..., attempt_guard=...)` 为统一扩展点；
  `AttemptPermit` 与 `AttemptGuard` 定义在 `providers/base.py`。
- `QwenProvider` 在**每次**真实 HTTP 尝试（首次与内部重试）前调用
  `before_attempt`；成功/失败后分别 `after_attempt/after_failed_attempt`。
- 预算、期限、租约、停机、持久化异常都不是 `ProviderError`，因此不会进入重试分支，
  也不会被 `RetryBudgetExhaustedError` 包装。
- 重试等待被 `permit.deadline_monotonic` 截断；请求超时同样被剩余期限截断。
- 默认注入的 httpx 传输未启用自动重试；每次实际发送与一次 guard 预占一一对应。
- `FakeProvider` 遵循相同边界，供 Graph 测试使用；测试替身不会绕过预算。
- 30 次可达；第 31 次 `before_attempt` 抛 `BudgetExceededError`，HTTP 传输计数保持 30。

---

## I. 全局 Deadline

- 期限只在首次 `budget_initialized` 时基于 `execution_runs.started_at + max_time_seconds`
  计算并持久化；后续恢复、重规划、进程重启、generation 接管均复用同一事件。
- 跨进程/跨实例判断使用数据库时间（行锁后 `clock_timestamp()`）；本地等待使用
  `time.monotonic()` 派生的 `deadline_monotonic`，二者不互相替代。
- 模型调用、工具准备/执行、重规划、语义验证前均检查期限；期限后不再新发起模型或
  工具请求。
- 已发出但结果不确定的工具调用保持 `uncertain`，不自动重试；由 03-D 对账。

---

## J. 失败分类与路由

`StageOutcome`（进程内结果，非 Task/Run 状态）：

```text
verified | verification_failed | invalid_plan | replan_exhausted |
budget_exhausted | deadline_exceeded | execution_blocked | incomplete |
completed (legacy) | failed (legacy)
```

- 确定性失败：可重规划且额度可用 → `replanning`；否则按报告与预算映射到
  `verification_failed/incomplete/execution_blocked/replan_exhausted/deadline_exceeded/
  budget_exhausted`。
- 语义失败：可重规划时同样进入 replanning；非法/虚构证据、非法 JSON、Provider 错误
  属于 `blocked`，不通过重规划“修复”，直接受控结束。
- LLM/Token/工具/步骤预算耗尽 → `budget_exhausted`；期限 → `deadline_exceeded`。
- 租约丢失/停机/取消继续向上抛出，不写业务失败，也不伪造成完成。
- 只有存在 `passed=True` 的 VerificationReport 且 `final_answer` 非空时才返回
  `verified`；旧 03-B Checkpoint 的 `stage_completed` 不会被当成已验证成功。

---

## K. LangGraph 路由

```text
START → planning → plan_validation → execution → tool_dispatch →
        observation → verification → semantic_verification → finalize → END
                                   ↘ replanning → plan_validation
```

- `verification` 只做确定性检查；通过后进入 `semantic_verification`。
- `semantic_verification` 优先复用有效缓存报告；无缓存时最多一次 LLM 调用。
- `replanning` 成功必须回到 `plan_validation`，不能直接执行未校验计划。
- 所有条件边均显式枚举；无隐式 fallback 到写成功路径。
- 图递归上限、Replan 上限、预算与 Deadline 共同防止无界循环。

---

## L. Finalize

- 仅当 VerificationReport 通过时生成 `final_answer`；否则返回失败阶段与原因。
- 答案由 State 中真实完成的步骤与工具结果确定性序列化（最多 32,000 字符），
  不调用额外模型、不编造结果。
- 答案包含验证状态、证据 ID、检查项、验收标准与“语义验证不是形式化证明”的说明。
- Finalize 不写 Task/Run 终态、不修改工具证据；Run 在最后 Checkpoint 写入时仍为
  `running`，满足 FencedSaver 要求。

---

## M. Checkpoint、恢复与接管

- 计划复用：Checkpoint 丢失但业务库已有计划时，planning 不再调用 LLM。
- 已完成工具：步骤/Checkpoint 丢失时依据 `tool_calls/tool_results` 复用，不重复副作用。
- 验证缓存：验证完成后 Checkpoint 写入失败，恢复时重新校验数据库证据并复用报告，
  不重复 Verifier 调用。
- 预算/期限：恢复与 generation 接管不重置 `task_events` 账本、`replan_count` 或
  `token_usage`；旧 fence 的所有写入被拒绝。
- 旧版本计划：Replanner 只追加新版本；旧 completed/failed 行与证据保留；pending 行
  原子 skipped，不会与当前版本混合验证。

---

## N. Fencing 与生命周期

- 预算、计划、工具、验证缓存的每个写事务都先 `lock_run_fenced`，校验
  owner/generation/Run 状态/数据库租约。
- 旧 generation 在租约接管后调用预算/验证/计划服务 → `LeaseLostError`。
- 停机/取消继续以 `asyncio.CancelledError`/`GraphShutdownError` 向上传播；不写
  `run_failed/run_completed`，不释放租约，不伪造阶段结果。
- Manager 仍只记录 `ExecutionOutcome.stage_outcome`，不写 Task/Run 终态。

---

## O. 安全边界

- 未提交 `.env`、密钥、Token；未输出 API Key。
- Provider 错误继续经过既有脱敏逻辑；验证/重规划提示不包含密钥。
- 证据 ID 必须属于当前 Run；`EvidenceCatalog` 是服务端允许列表，模型无法创建证据。
- 模型不能修改预算、期限、审批、owner/generation 或版本推进。
- 未新增外部副作用工具、公开 API、SSE、多 Agent、Worker/MQ、Milvus。
- 未执行 Git 写操作；未修改冻结 ADR。

---

## P. 测试矩阵 A-J

| 组 | 场景 | 测试 |
|---|---|---|
| A | 确定性通过、失败、未终态、缺证据、未解决调用、依赖、版本、跨 Run 隔离 | `test_verification_and_plan_versions.py` |
| B | 语义通过、目标未达成、证据不足 | `test_semantic_verifier.py` |
| C | 伪造/其他 Run/失败工具证据、当前计划约束、严格 JSON/Schema/超时 | `test_semantic_verifier.py` |
| D | 重规划候选、非法候选、版本推进、旧步骤保留/skipped、running 拒绝、耗尽 | `test_replanner.py`、`test_verification_and_plan_versions.py`、`test_agent_graph_verification.py` |
| E | 预算初始化、持久化、并发最后额度、Token/步骤/Tool 预算、恢复/接管不重置 | `test_run_budget_persistent.py`、`test_agent_graph_verification.py` |
| F | 每次 HTTP 预占、30/31、重试、控制面异常不重试、确认失败不发请求 | `test_provider_attempt_guard.py` |
| G | Deadline 持久化、过期阻断、重试等待截断 | `test_run_budget_persistent.py`、`test_agent_graph_verification.py`、`test_provider_attempt_guard.py` |
| H | Usage 已知/未知/部分/合法零/不双计/Checkpoint | `test_agent_state.py`、`test_agent_graph_db.py`、03-C 脚本 |
| I | Verified/失败/重规划/预算/期限/非法证据路由，Run 保持非终态 | `test_agent_graph_verification.py` |
| J | 真实 PostgreSQL + 真实 LangGraph + 真实工具 + Checkpoint 验收 | `verify_batch03c_verification.py`（11 项） |

既有 408 项测试全部保留并真实执行；未删除、未跳过、未用 mock 隐藏数据库集成。
为适配新行为只做了必要校准：图结构新增节点/路由；图测试的自动语义验证替身产生
第 2 次带 Usage 的 LLM 调用；失败传播用例显式 `max_replans=0` 以保持原“失败即止”
断言范围，重规划成功/耗尽另设专门用例。

---

## Q. 测试与静态检查结果

全部在 `backend/` 执行：

```text
uv lock --check                                  → Resolved 102 packages
uv run pytest -q --no-header                     → 490 passed in 162.26s
uv run ruff check app tests migrations scripts   → All checks passed
uv run ruff format --check app tests migrations scripts → 164 files already formatted
uv run mypy app                                  → Success: no issues found in 105 source files
uv run alembic check                             → No new upgrade operations detected
uv run python -m app.agent.checkpoint_cli check  → checkpoint check: ok
```

03-C 初次交付新增 68 项测试（408 → 476）；最终收尾审查新增 14 项回归测试，
最终 490 项全部真实执行。未删除、跳过或弱化原有 476 项测试。

---

## R. VM PostgreSQL 验收

| 脚本 | 结果 |
|---|---|
| `scripts/verify_batch03a_runtime.py` | 10/10 PASS |
| `scripts/verify_batch03b_agent_graph.py` | 9/9 PASS |
| `scripts/verify_batch03c_verification.py` | 11/11 PASS |

03-C 脚本覆盖：预算/期限持久化、30/31 次、并发最后额度、generation 接管、Provider
30 次真实 HTTP 与第 31 次不发、Deadline 阻断、Usage 已知/未知不伪造零、确定性 +
语义证据校验与虚构证据拒绝、重规划历史保留、图内失败→重规划→verified。

每个脚本使用唯一临时数据库并执行 Alembic + Checkpoint setup；结束后删除。验收后
确认无临时库残留，基础 `taskforge` 库未被修改/TRUNCATE。

---

## S. 剩余风险与限制

1. 语义验证是受限模型的判断，不是形式化正确性证明；最终 Task/Run 成功仍需 03-D
   图外终态提交策略。
2. 工具外部副作用仍不承诺 exactly-once；系统提供 at-least-once 调度、幂等与
   uncertain 对账，03-D 负责完整取消/恢复。
3. 预算预占采用“提交成功后才发送、已提交不退款”的保守语义；进程在提交后、发送前
   崩溃会消耗一次额度。
4. 进程内 Semaphore 仍只代表本地执行槽位，不是跨进程并发控制。
5. Token Usage 未知时不能证明 Token 预算已被精确执行；系统只对已知 Usage 判定，
   并继续受 LLM 次数上限约束。
6. 03-C 不提供生产 Runtime 自动装配、公开 API、SSE 或最终助手消息。

---

## T. 03-D 交接条件

03-D 必须完成：

- 图外终态提交：仅 `verified` 且答案非空时写 Task/Run `completed` 与 `final_answer`；
  验证失败写明确失败；写终态失败需可靠补写且不得重跑外部副作用。
- ApprovalService 与 interrupt/resume；工具不确定状态对账。
- 完整取消路径（审批等待 + running 工具 uncertain）与优雅停机收尾。
- RecoveryService 扫描、租约接管与终态补写。
- 在解禁生产 Runtime 前，替换 03-B/03-C 的 `stage_completed` 过渡语义并完成 E2E
  真实 PostgreSQL 验收。

---

## U. 最终结论

**CLOSED**：03-C 的确定性验证、受限语义验证、证据服务端校验、结构化验证报告、
Replanner 与版本推进、持久化全局预算、Provider HTTP 尝试闸门、全局 Deadline、
失败分类/路由、基于真实证据的 Finalize 均已实现并通过单元、集成、真实 PostgreSQL
验收与全量回归。无新增 Migration/依赖，无真实模型调用，未写 Task/Run 终态，生产
Runtime 继续默认关闭。

本批到此停止；03-D 未开始。---

## 二十五、最终归档前审查（Final Closure Review，2026-11-28）

本轮仅对 03-C 归档前做最终正确性、安全性与持久化审查；未进入 03-D，未实现
ApprovalService / RecoveryService，未开放生产 Runtime，未新增公开 API、SSE、
Migration 或依赖，未调用真实千问，未执行任何 Git 写操作。

### A. Git 基线与变更范围

- `branch=main`，`HEAD=2b26f7d13d314c982ef159e80eb4abf383e62a43`（以实际检查为准）。
- 工作区保留 03-C 全部成果；本轮在其上增加收尾修复与 14 项回归测试。
- 本轮修改：
  - `app/agent/budget.py`、`app/agent/runtime.py`、`app/agent/verification.py`、
    `app/agent/semantic_verifier.py`；
  - `app/agent/nodes/{execution,finalize,planning,semantic_verification,validation}.py`；
  - 测试 `test_run_budget_persistent.py`、`test_verification_and_plan_versions.py`、
    `test_agent_graph_verification.py`、`test_semantic_verifier.py`，
    新增 `tests/unit/test_plan_version_guard.py`。
- 未修改冻结 ADR、历史 Migration、`.env`、密钥、ShopPilot 或 `taskforge` 业务库；
  无新增 Migration，Alembic head 仍为 `0003_runtime_domain`；无新增依赖。

### B. 事件式持久化预算

- 预算事实仍为 append-only `task_events` + `execution_runs` 字段，查询使用
  `count(*)` 全量统计，不读取最近 N 条、不分页、不依赖 Checkpoint 计数。
- `budget_initialized` 现在同时冻结每个 Run 的 `max_steps / max_llm_calls /
  max_tool_calls / max_tool_calls_per_step / max_tokens / max_replans /
  max_time_seconds`。后续读取以事件中的值为权威；应用配置变化不会放宽在途 Run。
- 同一 Run 的初始化由 `execution_runs` 行锁串行化，事件只写一次；恢复与
  generation 接管复用同一期限与同一额度。
- 并发最后一个额度由行锁串行化：两个并发请求恰好一个成功。
- 预占不退款；确认失败/重复确认被拒绝；确认时会校验
  `attempt_id + attempt_number + purpose` 与预占事件一致，防止同 ID 冲突静默覆盖。
- 旧 generation 的预算写入由 `lock_run_fenced` 拒绝；控制面异常不被包装为
  Provider 可重试异常。
- 已知边界：本轮之前写入的、没有 `limits` 字段的 `budget_initialized` 事件无法
  追溯冻结额度，只能回退到当前服务端配置；该路径仅可能存在于未发布的 03-C 数据。
- 已知边界：`task_events` 目前没有归档/清理实现；未来实现清理时必须保留在途 Run
  的 `budget_initialized / llm_attempt_reserved / llm_attempt_confirmed` 事实，
  否则会重置预算。该要求已列入 03-D/运维门禁（见 P 节）。

### C. Provider HTTP attempt 闸门

- Planner、Semantic Verifier、Replanner 的每次真实 HTTP 尝试都经过
  `RunBudgetGuard.before_attempt`；包括首次请求、超时重试、429/5xx 重试与
  Provider 内部重试。
- 第 30 次允许，第 31 次在任何 HTTP 发送前抛出 `BudgetExceededError`；
  `FakeTransport`/`MockTransport` 计数证明不存在绕过。
- `BudgetExceeded / DeadlineExceeded / LeaseLost / BudgetPersistence /
  CancelledError` 都不是 `ProviderError`，不会进入重试分支。
- 预算 COMMIT 不明确时抛出 `BudgetPersistenceError` 且不发送 HTTP；已提交的预占
  按保守消耗处理，不退款。该“提交后、发送前崩溃会消耗一次额度”的窗口无法消除，
  已在报告中明确记录。
- 默认 httpx 传输未启用自动重试；每次实际发送与一次 guard 预占一一对应。

### D. Usage 正确性

- 合法零、全部未知、部分未知、失败响应、未发起请求分别处理；未知 Usage 不写 0。
- `execution_runs.token_usage` 在 Run 行锁内做 JSONB 合并；同一 attempt 重复确认
  被拒绝，不会重复累计。
- 只有已知 `total_tokens`（或 input+output 均已知）才参与 Token 预算判断；
  部分未知时无法证明 Token 预算已精确执行，但仍受 LLM 次数硬上限约束。
- 不得将 30 次请求上限等同于精确 Token/费用上限；本轮没有价格配置，也不伪造成本。
- 失败响应/解析失败无法获得 Usage 时不伪造 0；已确认的实际 Usage 在正常成功
  路径写入账本；确认写入本身失败时按受控失败处理，不宣称已计费。

### E. Verifier 缓存与证据一致性

- `verification_completed` 缓存现在同时绑定 Run、`plan_version` 与服务端计算的
  `input_fingerprint`（SHA-256，覆盖目标、验收标准、当前/历史完成步骤、步骤输出、
  工具调用与工具结果状态）。
- 缓存命中前仍重新执行确定性验证并重新校验证据目录；指纹不匹配、证据失效、
  报告损坏、状态不一致时一律视为未命中并重新验证。
- 只有 `semantic_checked=True` 的通过报告才可复用/作为成功依据；确定性检查通过
  但没有语义验证的报告不能进入 Finalize。
- 语义验证声明 `target_achieved` 但携带 `unmet_criteria` 或 `failure_reason` 的
  自相矛盾输出被拒绝为受控阻断。
- 证据查询不再使用 200 条分页上限；工具调用与结果按 `created_at, id` 稳定排序，
  避免晚到的成功结果被截断后误判为缺证。
- 未解决的 `pending/running/uncertain` 工具调用按 Run 范围检查（包括历史完成步骤
  的证据调用），不得被模型描述为成功。
- 语义验证仍是受限模型判断，不是形式化正确性证明；“至少一条真实证据”不代表
  每条验收标准都有形式化证明；该边界保留并如实记录。

### F. Replanner 与逻辑操作身份

- 新版本只通过 `PlanStore.persist_replan` 原子推进：锁定 Run、校验 fence、
  旧 pending 置 `skipped`、旧 completed/failed 与证据保留、running 旧步骤拒绝。
- 同一 `plan_version` 的不同内容拒绝覆盖；并发重规划由 Run 行锁串行化，只有一个
  版本推进成功。
- `logical_call_id` 包含 `plan_version`，但幂等键只包含 `run_id + step_logical_id +
  tool_name + params`，因此不能仅靠版本变化获得新的外部副作用执行资格；也不能
  靠重新构造 `logical_call_id` 绕过已有幂等键。
- 不同逻辑步骤或不同参数产生不同幂等键；相同逻辑步骤 + 相同工具 + 相同参数视为
  同一逻辑操作。若 Replanner 重新列出已完成步骤，当前实现会复用旧记录并在确定性
  验证阶段以数据不一致阻断，而不是重复执行或伪造成功。
- 当前生产工具均无外部副作用；未来接入外部副作用工具前，必须增加更严格的逻辑
  操作映射/审批门禁，不得仅依赖当前幂等键。本轮不提前实现新工具体系。

### G. 重规划计数

- `execution_runs.replan_count` 是权威计数，按“重规划请求发起”递增，而不是只按
  成功提交的新版本计数。
- 非法候选、Schema 校验失败、持久化冲突、Checkpoint 写入失败后的重试、generation
  接管后的再次重规划都会消耗额度；节点重复执行不会获得免费重规划。
- `max_replans=3`；达到上限后 `reserve_replan` 拒绝且不再调用 Replanner。
- 普通 planning 节点不能绕过重规划上限：无持久化计划时的重复规划受 LLM 次数与
  步骤预算约束；已持久化计划不允许被 planning 静默覆盖。

### H. Deadline 与迟到操作

- Deadline 只在首次 `budget_initialized` 时基于 `execution_runs.started_at +
  max_time_seconds` 计算并持久化；恢复、进程重启、generation 接管、新计划版本均
  复用同一事件。
- 所有判断先锁 Run，再采样数据库 `clock_timestamp()`；本地等待使用
  `time.monotonic()` 派生的期限，二者不互相替代。
- Provider 单次请求超时与重试等待均被剩余期限截断；期限后不再发起新请求。
- 工具在期限后不得启动；工具结果在期限后才完成时，`complete_call` 拒绝持久化成功，
  调用保持 running/由恢复流程转 uncertain，不伪造远端操作已撤销。
- 模型响应在期限后才到达时，仍持久化真实 Usage 与确认事件（标记
  `late_after_deadline=true`），但随后抛出 `DeadlineExceededError`，不得进入
  Finalize/verified 成功路径。
- 已知边界：已缓存且指纹匹配的验证报告在恢复后可以复用；这表示工作在期限内已完成
  且结论已被持久化，不视为迟到响应。工具自身的执行超时仍按工具定义，不会因为
  期限更短而提前取消，但结果无法在期限后写成成功。

### I. Graph 路由与 Finalize

- 路由显式枚举：planning → plan_validation → execution → tool_dispatch →
  observation → verification → semantic_verification → finalize；失败可进入
  replanning 并必须重新经过 plan_validation。
- 不存在无界循环：replan 上限、LLM 次数、步骤/工具预算、Deadline 与
  `recursion_limit` 共同约束。
- 安全错误（非法证据、非法 JSON、控制面异常、预算/期限）不进入自动重规划或成功
  Finalize。
- Finalize 只使用通过确定性 + 语义验证且 `semantic_checked=True` 的报告生成答案，
  不额外调用模型，不编造证据；图内不写 Task/Run 终态。
- Runtime 只信任 State 中服务端生成并校验过的 `VerificationReport` 与显式
  `StageOutcome`；模型文本中的 “verified/completed” 不能改变 Runtime 结论。
- Checkpoint 落后于业务库最新计划版本时，plan_validation/execution 回到 planning
  重新加载最新计划，禁止用旧版本继续执行；业务库无计划时重新从版本 1 开始。
- 已知边界：Finalize 的答案序列化自 State 中的真实完成步骤/工具结果；若 Checkpoint
  丢失，答案摘要可能少于数据库中已完成的历史步骤，但验证结论与证据 ID 仍来自
  数据库事实。该边界由 03-D 终态提交策略处理。

### J. Fencing / Shutdown 回归

- 预算、验证缓存、计划推进、工具调用与 Checkpoint 的所有写事务都先锁
  `execution_runs` 并校验 owner/generation/状态/租约；锁顺序一致（Run → 业务行 →
  `task_events`），未在持有数据库行锁时等待 LLM 或工具。
- 旧 generation 调用预算、验证缓存或计划服务会得到 `LeaseLostError`；验证缓存
  保存阶段不再吞掉该异常。
- 取消/停机/租约丢失继续向上传播，不写业务成功/失败，不提前释放租约。
- 工具执行前重新确认 fence、Run 状态与（如适用）审批；已完成工具只复用结果。
- 03-A/03-B 的 DB 时钟、心跳、停机单一预算、Handler 退出确认等机制未被削弱。

### K. 生产隔离

- `runtime_enabled` 默认 false；`create_app` 未自动装配 `GraphExecutionHandler`，
  `runtime_enabled=true` 时仍要求显式注入 Handler，否则 fail-closed。
- `FakeProvider` 只存在于测试路径，不进入生产默认装配；普通 pytest 不调用真实千问。
- 未新增公开 API、SSE、Worker/MQ、多 Agent 或 Milvus；未泄露凭据；`.env` 未被
  Git 跟踪。
- 生产 Runtime 门禁在 03-D 完整验收前继续关闭。

### L. 已确认缺陷与修复

本轮确认并成组修复以下问题（均有针对性回归测试）：

1. **预算配置可在重启后放宽**：`RunBudgetGuard` 只使用当前 Settings，未读取
   Run 初始化时冻结的额度。修复为在 `budget_initialized` 中冻结全部预算字段，
   guard、State、GraphServices、PlanValidator 统一使用 effective limits。
2. **语义验证失败永远不能触发重规划**：`report_from_semantic` 错误地要求
   `deterministic.replannable`（确定性通过时为 False）。修复为使用
   `semantic.replannable`，同时要求确定性数据通过。
3. **验证缓存缺少输入指纹**：仅按 `plan_version` 复用。修复为服务端
   `input_fingerprint`，指纹不匹配必须重新验证。
4. **证据查询 200 条截断**：晚到的成功调用/结果可能被截断，导致合法证据被判缺失。
   修复为去掉分页上限并使用稳定排序。
5. **验证缓存保存吞掉租约丢失**：`except Exception` 把 `LeaseLostError` 当成缓存
   写失败。修复为显式向上抛出。
6. **语义输出自相矛盾仍可通过**：`target_achieved` 同时带未满足条件/失败原因。
   修复为拒绝该输出。
7. **确认事件未校验 attempt 身份**：同一 `attempt_id` 的不同 attempt_number/purpose
   可被确认。修复为核对预占事件。
8. **Checkpoint 可能回退计划版本**：plan_validation/execution 未检查业务库最新版本。
   修复为版本守卫；业务库无计划时 planning 固定从版本 1 开始。
9. **迟到模型响应可能进入成功路径**：期限后到达的语义通过响应仍可 Finalize。
   修复为确认 Usage 后抛出 `DeadlineExceededError`，不返回响应。
10. **历史证据步骤的未解决调用被忽略**：修复为 Run 范围检查全部证据调用。
11. **通过报告未要求语义验证标记**：缓存复用、Finalize 与 Runtime 均要求
    `semantic_checked=True`，防止确定性单独通过被当成成功。

未发现需要修改冻结 ADR、数据库 Schema 或新增依赖的阻断问题。

### M. 新增测试与全量回归

本轮新增 14 项测试：

- 预算冻结/重启不放宽、确认身份校验、迟到响应不可继续成功；
- 语义矛盾输出拒绝、语义失败可重规划；
- 验证缓存指纹命中/不命中；
- 205 条调用后的晚到成功证据不被截断；
- 历史证据步骤未解决调用阻断；
- Checkpoint 落后时 plan_validation/execution 重新加载、无计划时从 v1 开始；
- 语义失败 → 重规划 → verified 的图级回归；
- 持久化额度覆盖变更后的 Settings；
- 验证缓存保存阶段租约丢失向上传播。

全量结果：

```text
uv run pytest -q --no-header                       → 490 passed in 162.26s
uv run ruff check app tests migrations scripts     → All checks passed
uv run ruff format --check app tests migrations scripts → 164 files already formatted
uv run mypy app                                    → Success: no issues found in 105 source files
uv run alembic check                               → No new upgrade operations detected
uv run python -m app.agent.checkpoint_cli check    → checkpoint check: ok
```

说明：pytest 进程退出时 `pgserver` 在清理阶段打印一次 “I/O operation on closed file”
日志（其清理器写已关闭日志流）；测试结果为 490 passed，无失败/跳过，属于测试夹具
清理噪音，不影响产品代码或数据库。

### N. VM 验收与清理结果

在 PostgreSQL 16.16 上重新执行全部真实数据库验收脚本：

| 脚本 | 结果 |
|---|---|
| `scripts/verify_batch03a_runtime.py` | 10/10 PASS |
| `scripts/verify_batch03b_agent_graph.py` | 9/9 PASS |
| `scripts/verify_batch03c_verification.py` | 11/11 PASS |

每个脚本使用唯一临时数据库并在结束后删除；验收后查询 `pg_database` 确认无
`taskforge_%` 临时库残留，基础 `taskforge` 库未被 TRUNCATE/修改；未触碰 ShopPilot，
未调用真实千问。

### O. 剩余风险

1. 语义验证是受限模型判断，不是形式化正确性证明；无法为每条验收标准生成形式化
   证据映射。
2. 工具外部副作用仍不承诺 exactly-once；系统提供 at-least-once 调度、幂等、
   uncertain 对账；03-D 负责完整取消/恢复。
3. 预算预占采用“提交成功后才发送、已提交不退款”的保守语义；提交后发送前崩溃会
   消耗一次额度。
4. `task_events` 归档/清理尚未实现；未来清理必须保留在途 Run 的预算事件，或迁移
   到独立持久账本。
5. 未来引入外部副作用工具时，当前“逻辑步骤 + 参数”的幂等映射不足以保证业务
   唯一性，必须新增更严格的操作身份/审批门禁。
6. Token Usage 未知/部分未知时只能依赖 LLM 次数上限；不能宣称精确 Token/费用上限。
7. Deadline 后已缓存的验证结论仍可复用；工具自身超时不会因剩余期限更短而提前取消，
   但其结果不能在期限后写成成功。
8. 进程内 Semaphore 仍只是本地槽位，不是跨进程并发控制。
9. 03-C 不提供生产 Runtime 自动装配、公开 API、SSE 或最终 assistant 消息。

### P. 03-D 强制接入条件

- 从可信的最终 Checkpoint 读取 `StageOutcome` 与服务端 `VerificationReport`；
  只有 `verified`、`semantic_checked=True`、`final_answer` 非空且计划版本仍为
  业务库最新版本时才允许成功终态。
- 终态事务内校验 Task/Run、owner、generation、租约、活动状态与验证证据指纹；
  禁止覆盖 cancelled 或终态。
- 处理取消与成功终态的竞态；条件更新失败必须整体回滚。
- 终态提交失败可安全补写；补写不得重新执行已完成工具或节点。
- COMMIT 结果不明确时通过数据库事实核对，不得盲目重放或伪造成功。
- 实现 ApprovalService/interrupt-resume、工具 uncertain 对账、完整取消路径、
  RecoveryService 与优雅停机收尾。
- 在解禁生产 Runtime 前替换 03-B/03-C 的 `stage_completed` 过渡语义，并完成 E2E
  真实 PostgreSQL 验收。
- 事件清理/SSE 公开范围必须排除内部预算/验证审计事件，或在公开发布前显式映射；
  清理必须保留在途 Run 的预算事实。
- 不新增最终 assistant Message，仍按 Batch 04 边界执行。

### Q. 最终归档结论

**CLOSED**：03-C 范围内确定性验证、受限语义验证、证据服务端校验、结构化验证报告、
Replanner 与版本推进、持久化全局预算、Provider HTTP 尝试闸门、全局 Deadline、
失败分类/路由与基于真实证据的 Finalize 均已实现；本轮收尾审查发现的 11 类缺陷已
全部成组修复并添加回归测试，490 项测试、静态检查与 PostgreSQL 16.16 验收全部通过。
无新增 Migration/依赖，无真实模型调用，未写 Task/Run 终态，生产 Runtime 继续默认
关闭。03-D 未开始；等待用户手动归档。