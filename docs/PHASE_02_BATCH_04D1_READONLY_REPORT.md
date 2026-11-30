# Phase 02 · Batch 04-D-1-R — 确定性基础设施验收只读预检报告

| 项目 | 内容 |
|---|---|
| 批次 | Phase 02 · Batch 04-D-1-R |
| 阶段 | 确定性基础设施验收 · 只读预检 |
| 日期 | 2026-11-30 |
| 最终状态 | **PARTIAL — 可条件进入 04-D-1-W，但不能宣称全量 READY** |
| Git 基线 | `main` / `0971bba85b61a5c6b8a05a2aa746a00142491551` |
| 上游交付 | `docs/PHASE_02_BATCH_04D0_REPORT.md`（04-D-0-W，已提交） |
| 本轮写入 | 仅本报告；无代码、测试、Migration、依赖、冻结文档修改 |
| 测试执行 | **无**。本轮为静态源码/测试审查与验收方案设计，不执行任何测试 |

---

## A. 结论摘要

### A.1 本轮做了什么

- 只读核对当前 Git 基线、04-D-0-W 提交内容与工作区状态。
- 只读审查 F1–F8 对应的生产代码、现有测试与测试装配。
- 设计 04-D-1-W 的覆盖矩阵、补测清单、文件白名单、执行顺序与通过标准。
- 未修改任何文件（本报告除外），未运行 pytest / Vitest / Playwright，未启动或停止服务，
  未连接业务数据库，未读取 `backend/.env`，未调用真实千问，未执行 Git 写操作。

### A.2 结论

**PARTIAL。**

理由如下：

1. F1、F2、F4、F5、F6 的核心实现与测试证据总体成立，具备进入 04-D-1-W 做确定性回归
   与测试基础设施修复的条件。
2. 静态审查确认了若干**产品代码缺陷**，其中至少一项为 P1：
   - **CD-01（P1）**：前端 `finishTerminal` / `finalSync` 在 `await` 后不校验
     `generation`/Task/Run 身份；终态同步期间切换任务或 Run，旧流程可能把新连接的
     `active` 置为 false 并覆盖新连接状态。
   - **CD-02（P2）**：`refresh()` 在途时用户切换 Run，迟到的刷新会把 `selectedRunId`
     回退到旧 Run。
   - **CD-03（P2）**：切换到终态 Run 时不启动新流，也不清理上一 Run 的事件面板与
     `Last-Event-ID`。
   - **CD-04（P2）**：SSE 客户端没有读空闲超时/首字节超时，半开连接可长期显示 live。
   - **CD-05（P2）**：创建任务侧并发上限硬编码 3，不读取 `MAX_USER_CONCURRENT`。
3. 04-D-0 交接给 04-D-1-W 的写入白名单只允许测试、测试夹具、必要的 Playwright 配置、
   04-D-1 报告与 `docs/screenshots/04-d/04-d-1/**`，**不允许修改生产代码**。因此上述
   产品缺陷不能在 04-D-1-W 内修复；04-D-1-W 只能补回归测试、修复测试基础设施，并在
   报告中明确“测试失败/待修复项”，或停下来申请新的生产代码修复授权。
4. F6 存在一项必须在任何 E2E 执行前修复的测试基础设施问题：当前 E2E 会直接覆盖
   Git 跟踪的 04-C-1/04-C-2/04-C-3 历史截图（`docs/screenshots` 共 33 个跟踪文件）。
   在截图输出隔离完成前，04-D-1-W 不得运行全量 Playwright。

因此：**不是 BLOCKED**（04-D-1-W 可以开始测试基础设施与回归补测），
**也不是 READY**（存在 P1 生产缺陷，且白名单不允许修复）。准确定位为
**PARTIAL：条件进入 04-D-1-W；全量确定性验收需另批生产代码修复授权。**

### A.3 本轮未做

- 未执行 `uv run pytest`、`npm run test`、`npm run test:e2e`。
- 未执行任何故障注入、浏览器操作、真实 HTTP 长连接测试。
- 未验证任何“运行时行为”；本报告中的“通过/覆盖”均为**静态判读**，不是动态验收结果。

---

## B. Git 基线核对

| 检查项 | 实际值 | 判定 |
|---|---|---|
| 分支 | `main` | 与交接一致 |
| HEAD | `0971bba85b61a5c6b8a05a2aa746a00142491551` | 04-D-0-W 提交 |
| HEAD 父提交 | `61ce6c2dc0bc5a842defebef3a701b492683eb79` | 04-C-3 提交 |
| 工作区 | `git status --short` 为空 | 干净 |
| 暂存区 | `git diff --cached --stat` 为空 | 无暂存变更 |
| whitespace | `git diff --check` 退出码 0 | 无新增 whitespace 错误 |
| `.env` | `backend/.env` 被 `.gitignore` 忽略，未跟踪 | 未读取、未修改 |

04-D-0-W 提交 `0971bba` 共 9 个文件：

- `AGENTS.md`、`README.md`
- `docs/API.md`、`docs/ARCHITECTURE.md`、`docs/DEVELOPMENT.md`
- `docs/FRONTEND_DESIGN.md`、`docs/PHASE_02_BATCH_04C3_REPORT.md`
- `docs/PHASE_02_BATCH_04D0_READONLY_REPORT.md`、`docs/PHASE_02_BATCH_04D0_REPORT.md`

### B.1 必须记录的文档漂移

`AGENTS.md:61-63` 仍记录旧基线 `61ce6c2...`，并写着“04-D-0-W 的文档修改尚未提交”。
实际当前 HEAD 为 `0971bba`，04-D-0-W 已提交，工作区干净。

- 这是**文档漂移**，不是 Git 状态异常。
- 本轮按用户指令**不修改 AGENTS.md**；04-D-1-W 也不得擅自修改。
- 后续如需修正，应由用户单独批准文档治理变更。

---

## C. 审查范围、方法与证据等级

### C.1 已读文档

- `AGENTS.md`、`README.md`
- `docs/ARCHITECTURE.md`、`docs/FRONTEND_DESIGN.md`、`docs/DATABASE.md`、
  `docs/AGENT_DESIGN.md`、`docs/API.md`、`docs/SECURITY.md`、`docs/DEVELOPMENT.md`
- `docs/DECISIONS.md`（冻结 ADR，仅读）
- `docs/PHASE_02_DESIGN.md`、`docs/PHASE_02_BATCH_03_DESIGN.md`
- `docs/PHASE_02_BATCH_04C2_REPORT.md`、`docs/PHASE_02_BATCH_04C3_REPORT.md`、
  `docs/PHASE_02_BATCH_04C3_ARCH_REVIEW.md`
- `docs/PHASE_02_BATCH_04D0_READONLY_REPORT.md`、`docs/PHASE_02_BATCH_04D0_REPORT.md`

> `docs/PHASE_02_DESIGN.md` 的 §18 仍保留旧的内存 Queue/订阅 SSE 模型；当前实现以
> `backend/app/services/sse.py` 的 PostgreSQL `task_events` 轮询为准。本报告不把旧设计
> 当作实现证据。

### C.2 已读源码与测试

生产代码重点：

- 认证/隔离：`backend/app/api/deps.py`、`backend/app/api/auth.py`、
  `backend/app/services/auth.py`、`backend/app/core/security.py`
- 任务/取消：`backend/app/services/task.py`、`backend/app/repositories/task.py`、
  `backend/app/api/tasks.py`、`backend/app/agent/manager.py`
- 并发/租约：`backend/app/agent/coordinator.py`、`backend/app/agent/recovery.py`、
  `backend/app/repositories/execution_run.py`、`backend/app/repositories/user.py`、
  `backend/app/agent/fencing.py`、`backend/app/agent/checkpoint.py`
- SSE 后端：`backend/app/api/runs.py`、`backend/app/services/sse.py`、
  `backend/app/services/event_query.py`、`backend/app/services/public_event.py`
- 前端：`frontend/src/lib/sse/transport.ts`、`frontend/src/stores/runStream.ts`、
  `frontend/src/stores/taskDetail.ts`、`frontend/src/stores/approvals.ts`、
  `frontend/src/stores/auth.ts`、`frontend/src/views/TaskDetailView.vue`
- 测试装配：`backend/tests/conftest.py`、`frontend/playwright.config.ts`、
  `frontend/tests/e2e/run_backend.py`、`frontend/tests/e2e/runtime_app.py`、
  `frontend/tests/e2e/cleanup.ts`、`frontend/tests/e2e/global-teardown.ts`

### C.3 覆盖等级定义

| 等级 | 含义 |
|---|---|
| **L0 无覆盖** | 没有对应测试，或测试路径不会进入该分支 |
| **L1 单元** | Vitest / pytest 纯函数或 mock 层，不连接真实数据库 |
| **L2 API/ASGI + 真实 PostgreSQL** | `httpx.ASGITransport` 进程内 HTTP，真实 pgserver PostgreSQL |
| **L3 真实 PostgreSQL 集成** | Service/Repository 层真实数据库、真实事务/锁/租约 |
| **L4 真实 HTTP** | 真实 socket/uvicorn/httpx 网络连接 |
| **L5 浏览器 E2E** | Playwright + 真实隔离前后端 + 真实数据库 |
| **部分** | 一个场景跨多个层级，但存在明确缺口 |

> 覆盖等级是“现有测试能证明什么”，不是“本轮已经执行并通过”。
> 历史基线中的 652 pytest / 220 Vitest / 30 Playwright 是 04-C-3 证据，
> 本轮未重跑，不能当作 04-D-1-W 的当前结果。

---

## D. F1 用户隔离与权限安全

### D.1 覆盖矩阵

| ID | 模块 | 优先级 | 目标 | 生产代码位置 | 现有测试（文件::函数） | 现有断言 | 覆盖等级 | 缺失覆盖 | 建议测试方法 | 真实依赖 | 需新增测试 | 需生产修复 | 通过标准 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| F1-01 | REST 认证 | P0 | 未认证访问受保护端点必须 401 | `backend/app/api/deps.py:62-83`；各 API 路由 | `backend/tests/api/test_tasks_api.py::test_requires_authentication`；`test_auth_api.py::test_logout_requires_authentication` | 401；错误码 40101 | L2 | 未逐一覆盖所有端点 | 参数化遍历受保护路由 | ASGI + PG | 否 | 否 | 所有受保护端点无 token 均 401 |
| F1-02 | Token 校验 | P0 | 无效/过期/token_version 不符必须拒绝 | `backend/app/api/deps.py:49-59`；`backend/app/core/security.py` | `test_auth_api.py::test_token_version_invalidates_access_token`；`test_security.py::test_expired_token_rejected`、`test_tampered_token_rejected`；`test_sse_api.py::test_stream_rejects_invalid_and_expired_tokens` | 401/40102/40103；SSE 401 | L2 + L1 | disabled 用户、locked 用户 REST/SSE 复核无测试 | 新增状态矩阵测试 | ASGI + PG | 是 | 否 | 无效 token 全部 401；账户状态变更后旧 token 被拒 |
| F1-03 | Task 列表/详情 | P0 | 用户只能看到自己的 Task | `backend/app/repositories/task.py:53-58,114-142`；`backend/app/api/tasks.py` | `test_tasks_api.py::test_list_and_detail_isolation`；`test_tasks_db.py::test_task_detail_isolation` | owner total=2；他人 detail 404/40401；不存在 404 | L2 + L3 | 无 | 保持 | ASGI + PG | 否 | 否 | 跨用户统一 404，列表不含他人数据 |
| F1-04 | Task 取消 | P0 | 不能取消他人任务 | `backend/app/repositories/task.py:156-181`；`backend/app/services/task.py:132-139` | `test_tasks_api.py::test_cross_user_cancel_denied`；`test_tasks_db.py::test_cross_user_cancel_rejected` | 404/40401；原任务仍 pending | L2 + L3 | 无 | 保持 | ASGI + PG | 否 | 否 | 跨用户取消 404，目标状态不变 |
| F1-05 | Conversation/Message | P0 | 会话与消息按用户隔离 | `backend/app/repositories/conversation.py`；`backend/app/services/message.py`；`backend/app/api/conversations.py` | `test_conversations_api.py::test_list_only_own_and_paginate`、`test_detail_and_cross_user_denied`、`test_messages_endpoint_and_isolation`；`test_messages_db.py::test_message_cross_user_isolation` | owner/other 列表数不同；跨用户 404/40401 | L2 + L3 | 无 | 保持 | ASGI + PG | 否 | 否 | 跨用户会话/消息 404；列表只含本人 |
| F1-06 | Run/Step/ToolCall/ToolResult | P0 | 子资源归属沿 Task 解析 | `backend/app/services/run_query.py:22-188`；`backend/app/api/runs.py:89-217` | `test_runs_api.py::test_run_list_and_detail_are_user_scoped`、`test_steps_are_public_safe_and_scoped`、`test_tool_calls_and_results_hide_internal_fields` | 他人 Run/Step/Tool 404；内部字段不泄露；跨 Run tool_call_id 404 | L2 + L3 | 无 | 保持 | ASGI + PG | 否 | 否 | 任一父资源不属于当前用户即 404 |
| F1-07 | Approval | P0 | 审批列表/详情/决策按用户隔离且脱敏 | `backend/app/services/approval_query.py:31-81`；`backend/app/services/approval.py:317-447`；`backend/app/api/approvals.py` | `test_approvals_api.py::test_list_and_decision_are_user_scoped_and_sanitized`、`test_cancelled_task_cannot_be_approved` | attacker total=0；approve 404/40401；request_data 无 hash/内部字段 | L2 + L3 | 无 | 保持 | ASGI + PG | 否 | 否 | 跨用户不可见、不可决策；响应字段白名单 |
| F1-08 | SSE 认证/归属 | P0 | 认证、归属、游标校验在响应头之前 | `backend/app/api/runs.py:230-255`；`backend/app/services/event_query.py:99-137`；`backend/app/services/sse.py:346-355` | `test_sse_api.py::test_stream_requires_bearer_token`、`test_stream_enforces_run_ownership`、`test_invalid_last_event_id_fails_before_streaming` | 401/404/400；未建立流 | L2 | 403 locked、disabled 中途复核无 pytest | 新增 403/账户状态测试 | ASGI + PG | 是 | 否 | 未授权请求不返回 SSE 头、不占配额 |
| F1-09 | 浏览器跨用户 | P0 | 真实浏览器中他人 Task/Run 返回 404 | `backend/app/services/run_query.py`；前端 `taskDetail.ts:203` | `frontend/tests/e2e/task-detail.spec.ts:238` | 他人 task/run/steps 404 | L5 | 无 | 保持 | 浏览器 + 真实前后端 | 否 | 否 | E2E 跨用户全部 404，页面显示无权限态 |
| F1-10 | Token 存储 | P0 | access/refresh 只存内存；仅主题可持久化 | `frontend/src/stores/auth.ts:7-41`；`frontend/src/lib/theme.ts` | `frontend/tests/unit/auth-store.spec.ts:53`；`frontend/tests/e2e/app.spec.ts:90` | localStorage/sessionStorage 无 auth token；唯一键 `taskforge.theme` | L1 + L5 | 无 | 保持 | 浏览器 | 否 | 否 | 刷新页面回登录；Storage 无 token |
| F1-11 | 账号切换缓存 | P1 | 退出/切换账号后旧账号列表与工作台数据不得继续展示 | `frontend/src/stores/taskList.ts:118-133`；`frontend/src/stores/dashboard.ts:194-215`；`frontend/src/views/TaskList.vue:41`；`frontend/src/views/HomeView.vue:33` | **无** | taskList 有 `reset()` 但视图只调用 `stop()`；dashboard 无 `reset()` | L0 | 退出后旧 items/summary 仍留在 Pinia | 登录 A → 加载列表/工作台 → 退出 → 登录 B → 断言新请求返回前不显示 A 数据 | 浏览器或组件 | 是 | **是（CD-06）** | 账号切换后无旧账号数据残留 |
| F1-12 | 幂等键跨用户 | P1 | 两个用户使用相同 Idempotency-Key 不得互相命中 | `backend/app/models/task.py:50`；`backend/app/services/task.py:80-93` | 无跨用户用例；仅 `test_tasks_api.py::test_idempotency_key_returns_same_task` | 同用户同 key 返回同一任务 | L0 | 跨用户同 key 未测 | 两个用户同 key 创建，断言两个不同 Task | ASGI + PG | 是 | 否 | 幂等作用域严格为 `(user_id, key)` |
| F1-13 | 退出登录归属 | P1 | 用户 A 不能用 B 的 refresh token 撤销 B 的会话 | `backend/app/api/auth.py:88-98`；`backend/app/services/auth.py:177-181` | **无** | `logout` 注入 `current_user` 但未传给 service；仅按 hash 撤销 | L0 | 跨用户撤销未测 | A 登录后拿 B 的 refresh 调 logout，断言 B 会话仍有效或返回 401/404 | ASGI + PG | 是 | **是（CD-12）** | refresh token 只能由所属用户撤销 |

### D.2 F1 结论

- 资源归属主路径覆盖扎实：Task、Conversation、Message、Run、Step、ToolCall、ToolResult、
  Approval、SSE 均有跨用户 404/空列表断言。
- 前端 token 只存内存、主题键唯一，已有单元与 E2E 证据。
- 主要缺口在**账号切换缓存清理**、**幂等键跨用户作用域**、**logout 的 refresh token 归属校验**。
- 未发现“信任客户端 user_id”的入口；API 层没有接收 `user_id` 的请求字段。

---

## E. F2 任务取消与状态收敛

### E.1 覆盖矩阵

| ID | 模块 | 优先级 | 目标 | 生产代码位置 | 现有测试（文件::函数） | 现有断言 | 覆盖等级 | 缺失覆盖 | 建议测试方法 | 真实依赖 | 需新增测试 | 需生产修复 | 通过标准 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| F2-01 | 取消入口 | P0 | pending 任务取消成功；重复取消 409 | `backend/app/services/task.py:132-144`；`backend/app/repositories/task.py:156-181`；`backend/app/api/tasks.py:66-80` | `test_tasks_api.py::test_cancel_pending_and_repeat`；`test_tasks_db.py::test_cancel_pending_then_repeat`、`test_cancel_invalid_state_rejected` | 200 cancelled；第二次 409/40902；completed_at 非空 | L2 + L3 | 无 | 保持 | ASGI + PG | 否 | 否 | 首次取消成功，重复/终态 409 |
| F2-02 | 取消 Run | P0 | running/pending Run 一并 cancelled；执行侧不能补写终态 | `backend/app/repositories/execution_run.py:376-396` | `test_coordinator_db.py::test_cancelled_run_cannot_be_finished_by_executor` | task/run 均 cancelled；finish completed/failed 均 False；0 个 run_completed/run_failed | L3 | 无 HTTP 层 running 取消 | 用真实 coordinator + HTTP cancel 补测 | PG + ASGI/HTTP | 是 | 否 | Task/Run 同终态；执行侧写入被拒 |
| F2-03 | 取消审批 | P0 | waiting_approval 取消时 pending approval 变 rejected | `backend/app/services/task.py:162-194` | `test_approval_recovery_finalization_db.py::test_cancel_rejects_pending_approval_and_marks_running_uncertain`；`test_approvals_api.py::test_cancelled_task_cannot_be_approved` | approval rejected；reason=`task cancelled`；approve 409 | L3 + L2 | 无 | 保持 | PG + ASGI | 否 | 否 | 审批不可再决策；事件一致 |
| F2-04 | 取消工具调用 | P0 | pending→failed；running→uncertain；写 ToolResult | `backend/app/services/task.py:195-235` | `test_cancel_rejects_pending_approval_and_marks_running_uncertain` | pending failed；running uncertain；1 个 tool_call_uncertain | L3 | 已有 succeeded 结果再取消未单测 | 补“已有 success 结果 + 再取消” | PG | 是 | 否 | 取消不覆盖已完成结果；uncertain 不被当成功 |
| F2-05 | 并发取消 | P0 | 并发取消只有一个赢家 | `backend/app/repositories/task.py:156-181` | `test_tasks_db.py::test_concurrent_cancel_single_winner` | 结果集合 `["cancelled","rejected"]` | L3 | 无 | 保持 | PG | 否 | 否 | 恰好一个成功，一个 409 |
| F2-06 | 取消 vs 审批 | P0 | approve/reject/expiry 与 cancel 竞争只有一个合法结果 | `backend/app/services/approval.py:317-447` | `test_concurrent_approve_and_reject_have_exactly_one_winner`；`test_concurrent_approve_and_user_cancel_leave_cancelled_state`；`test_concurrent_approve_and_expiry_never_approve_after_deadline` | task/run cancelled；approval 为 approved/rejected；0 个 tool_call_started；1 个 run_cancelled | L3 | 无 | 保持 | PG | 否 | 否 | 只有一个决策生效；取消优先收敛 |
| F2-07 | 取消 vs 终局 | P0 | cancel 与 finalization 只有一个合法终态 | `backend/app/services/finalization.py:557-606` | `test_cancel_and_finalization_race_has_one_legal_terminal_state`；`test_cancel_and_terminal_race_keeps_message_consistent` | task/run 同态；completed 有 final_answer + run_completed=1；cancelled 有 run_cancelled=1 | L3 | 无 | 保持 | PG | 否 | 否 | 不出现 completed/cancelled 混态 |
| F2-08 | 取消 vs 工具成功 | P0 | 取消与工具完成竞争不得把 uncertain 写成 success | `backend/app/services/tool_execution.py`；`backend/app/services/task.py:195-235` | `test_cancel_racing_running_tool_never_overwrites_success_fact`；`test_late_tool_result_is_persisted_uncertain_not_success` | cancelled；call completed 或 uncertain；uncertain 时无 succeeded result | L3 | 无 | 保持 | PG | 否 | 否 | 外部结果未知时保持 uncertain |
| F2-09 | 本地取消 | P1 | 有 coordinator 时取消应触发本地停止 | `backend/app/api/tasks.py:74-79`；`backend/app/agent/coordinator.py:181-183`；`backend/app/agent/manager.py:134-146` | **无** | 全仓无 `cancel_local` 测试；`client` fixture 默认 `runtime_enabled=False`，`coordinator=None` | L0 | HTTP 取消从未进入本地取消分支 | 注入 fake coordinator，断言 `cancel_local(run_id)` 被调用；无 coordinator 时 200 | ASGI + fake | 是 | 否（测试）/ 是（时序，CD-09） | 本地取消仅 best-effort，DB 仍权威 |
| F2-10 | 步骤收敛 | P1 | 取消/失败后不得留下 running/pending Step | `backend/app/services/task.py:195-235`；`backend/app/services/finalization.py:465-555` | **无** | 取消只关闭 ToolCall；ExecutionStep 未被收敛 | L0 | `/runs/{id}/steps` 可能长期返回 running | 取消/失败后断言 steps 全部终态 | PG + API | 是 | **是（CD-10）** | 终态 Task/Run 下无 running/pending Step |
| F2-11 | 前端取消 | P1 | 前端只显式确认后取消；409 不伪装成功 | `frontend/src/stores/taskDetail.ts:698-715`；`frontend/src/views/TaskDetailView.vue:144-158` | `frontend/tests/components/task-detail-view.spec.ts:309`；`frontend/tests/unit/task-detail-store.spec.ts:300`；`frontend/tests/e2e/task-detail.spec.ts:182` | 只弹确认；409 显示失败；E2E 真实 pending 取消 | L1 + L5 | running/waiting_approval UI 取消未覆盖 | 新增真实 Runtime 取消 E2E | 浏览器 + FakeProvider | 是 | 否 | 确认后取消；失败不伪装；状态以 REST 为准 |
| F2-12 | HTTP running 取消 | P1 | 真实 HTTP 取消 running/waiting_approval 全链路 | `backend/app/api/tasks.py`；`backend/app/services/task.py` | **无** | 仅 pending API 取消与 DB 层 running 取消 | L0 | 无 HTTP + 真实执行组合 | 隔离 8101 + FakeProvider 取消运行中任务 | 浏览器/HTTP + PG | 是 | 否 | Task/Run/审批/工具/事件全部收敛 |

### E.2 F2 结论

- 取消的数据库语义、并发竞争、审批/工具/终局收敛测试质量较高，主要路径均使用真实
  PostgreSQL 与真实事务锁。
- 明确缺口：
  - `cancel_local` 分支完全无测试，HTTP 取消测试从未装配 coordinator。
  - 取消/失败不关闭 ExecutionStep，终态任务仍可能展示“运行中步骤”。
  - 没有 HTTP 层“取消 running/waiting_approval + 真实 Runtime”的 E2E。
- `cancel_local` 在请求级事务 commit 之前调用，而代码注释写“after the DB commit”，
  时序与注释不符；当前依赖 Run 行锁与终态栅栏保证安全，但属于应修正的语义问题。

---

## F. F3 并发准入与资源释放

### F.1 覆盖矩阵

| ID | 模块 | 优先级 | 目标 | 生产代码位置 | 现有测试（文件::函数） | 现有断言 | 覆盖等级 | 缺失覆盖 | 建议测试方法 | 真实依赖 | 需新增测试 | 需生产修复 | 通过标准 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| F3-01 | 创建准入 | P0 | 同一用户活动执行数不超过 `max_user_concurrent` | `backend/app/services/task.py:30,61-64` | **无** | 硬编码 `MAX_EXECUTING_TASKS=3`；不读取 `Settings.max_user_concurrent` | L0 | 配置调高/调低均无法影响创建侧 | 并发创建 4 个 executing，断言第 4 个 429；再把配置设为 5 断言创建可达 5 | ASGI + PG | 是 | **是（CD-05）** | 创建侧与 Settings 一致 |
| F3-02 | 领取准入 | P0 | Dispatcher 在用户行锁下原子领取 | `backend/app/repositories/execution_run.py:262-365`；`backend/app/agent/coordinator.py:279-293` | `test_coordinator_db.py::test_claim_is_unique_and_sets_owner_and_generation`、`test_concurrent_claims_have_one_winner` | owner/gen=1；第二次 None；并发恰 1 个成功 | L3 | 无 | 保持 | PG | 否 | 否 | 同一 Run 只能被一个 owner 领取 |
| F3-03 | 用户饱和隔离 | P0 | 一个用户饱和不阻塞其他用户 | `backend/app/repositories/execution_run.py:278-331` | `test_coordinator_db.py::test_user_admission_is_atomic_and_does_not_block_other_users`、`test_claimed_pending_run_does_not_shadow_other_users` | 同一用户前 3 个被领取，第 4 个 pending；其他用户可领取 | L3 | 无 | 保持 | PG | 否 | 否 | 饱和用户不影响其他用户 |
| F3-04 | 进程槽位 | P0 | Semaphore 只限制本进程槽位 | `backend/app/agent/coordinator.py:70,185-211` | `test_coordinator_db.py::test_dispatcher_respects_process_slots` | `max_concurrent_tasks=1` 时只启动 1 个，另一个 pending | L3 | 默认 5 无断言 | 补默认值与 5 槽位边界 | PG | 是 | 否 | 进程内并发不超过配置 |
| F3-05 | 槽位释放 | P0 | claim 失败、start 失败、停机窗口不泄漏槽位 | `backend/app/agent/coordinator.py:241-277` | `test_dispatcher_backs_off_on_claim_failure`、`test_dispatcher_releases_slot_when_manager_start_fails`、`test_dispatcher_does_not_start_handler_after_stop_during_claim` | 槽位恢复；handler 0 调用；Run 保持 pending | L3 | 无 | 保持 | PG | 否 | 否 | 异常路径槽位回到基线 |
| F3-06 | Recovery 槽位 | P0 | 无本地槽位不得获取租约/领取 | `backend/app/agent/recovery.py:226-292` | `test_recovery_holds_no_lease_until_a_local_slot_is_available`、`test_recovery_without_slot_does_not_acquire_lease_or_claim_pending`、`test_recovery_slot_released_after_claim_failure_and_after_start_failure` | owner/gen/expiry 不变；acquire/release 次数精确；释放后可领取 | L3 | 无 | 保持 | PG | 否 | 否 | Recovery 不越权占租约 |
| F3-07 | 并发恢复 | P0 | 两个恢复者竞争同一 Run 只有一个成功 | `backend/app/agent/recovery.py`；`backend/app/repositories/execution_run.py` | `test_approval_recovery_finalization_db.py::test_two_recovery_workers_race_for_the_same_run` | 仅一个 start；generation+1 | L3 | 无 | 保持 | PG | 否 | 否 | 只有一个恢复者获得租约 |
| F3-08 | 停机预算 | P0 | 单一停机预算；未确认 Handler 不伪造 clean | `backend/app/agent/coordinator.py:121-179`；`backend/app/agent/manager.py:332-400` | `test_shutdown_uses_single_budget_and_reports_unconfirmed_handler`、`test_coordinator_shutdown_includes_recovery_in_the_single_budget` | unconfirmed={run_id}；clean=False；二次 stop 快速返回 | L3 | lifespan 不 clean 时拒绝关闭无断言 | 补 lifespan 资源关闭断言 | PG | 是 | 否 | 未确认执行不被宣称已停止 |
| F3-09 | 租约/fencing | P0 | 所有执行写入按 owner+generation fence | `backend/app/agent/fencing.py`；`backend/app/agent/checkpoint.py`；`backend/app/services/run.py` | `test_lease.py` 全组；`test_checkpoint.py` 全组；`test_event_sequence.py::test_stale_fence_cannot_append_events` | 旧 fence renew/写/事件/checkpoint 均被拒；锁等待后重采 DB 时间 | L3 | 无 | 保持 | PG + Checkpoint | 否 | 否 | 过期/旧 generation 写入全部失败 |
| F3-10 | waiting_approval 计数 | P1 | waiting_approval 计入用户活动上限 | `backend/app/repositories/execution_run.py:238-256,278-313` | 无直接“3 个 waiting_approval 阻塞第 4 个”用例 | 代码计入；`test_recovery_takes_over_expired_running_and_skips_pending_approval` 只验证恢复不抢 pending | L3 部分 | 准入层直接断言缺失 | 构造 3 个 waiting_approval + 1 个 pending，断言 pending 不被领取 | PG | 是 | 否 | waiting_approval 占用用户并发额度 |
| F3-11 | 终态租约字段 | P2 | 终态应释放 owner/lease 字段 | `backend/app/services/finalization.py:341-342,404-405`；`backend/app/repositories/execution_run.py:376-396`；`backend/app/services/run.py:250-266` | 无 lease 字段清空断言 | finalization 清空；cancel 与旧 finish_run 不清空 | L3 部分 | cancel/旧 finish 路径字段残留 | 取消后断言 owner/lease_expires_at 为 NULL | PG | 是 | **是（CD-11）** | 终态 Run 不保留有效 lease 字段 |
| F3-12 | 活动计数一致性 | P2 | 活动计数与候选查询使用同一 Task 过滤条件 | `backend/app/repositories/execution_run.py:238-256` 对比 `:278-313` | **无** | 候选过滤 Task status/deleted；`_count_active_for_user` 只按 user_id | L0 | 终态/删除 Task 上的 running Run 可能占用额度 | 注入不一致数据，断言计数/恢复行为 | PG | 是 | 待定（PR-06） | 计数与候选语义一致，不产生幽灵占用 |
| F3-13 | SSE 配额 | P1 | 每用户最多 5 条 SSE；释放可复用 | `backend/app/services/sse.py:81-132`；`backend/app/api/runs.py:250-267` | `test_sse_connection_manager.py::test_per_user_limit_is_enforced_and_released`、`test_limit_boundaries` | 超限拒绝；release 幂等；边界 1/5/100 | L1 | 无 pytest HTTP 429 | 建 5 条流后第 6 条断言 429/42901 | ASGI + PG | 是 | 否 | 第 6 条 429；关闭后配额归零 |

### F.2 F3 结论

- 数据库租约、generation fencing、用户行锁准入、Dispatcher/Recovery 槽位所有权、
  停机预算的实现与测试证据很强，未发现 P0/P1 并发数据错误。
- 明确问题：
  - **CD-05**：创建侧硬编码 3，`MAX_USER_CONCURRENT` 在创建路径无效。
  - **CD-11**：取消与旧 `finish_run` 不清空 lease 字段（容量不泄漏，但字段语义不完整）。
  - **PR-06**：`_count_active_for_user` 与候选查询的 Task 过滤条件不一致，理论上可被
    不一致数据造成“幽灵占用”。
- 进程内 Semaphore 与 SSE 配额均为单进程语义；当前单实例/单 worker 约束下成立，
  多 worker 部署会成倍放大，文档不得宣称全局并发。

---

## G. F4 SSE 断线与恢复

### G.1 覆盖矩阵

| ID | 模块 | 优先级 | 目标 | 生产代码位置 | 现有测试（文件::函数） | 现有断言 | 覆盖等级 | 缺失覆盖 | 建议测试方法 | 真实依赖 | 需新增测试 | 需生产修复 | 通过标准 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| G-01 | 建连鉴权 | P0 | 认证/归属/游标校验在发送响应头之前 | `backend/app/api/runs.py:230-255`；`backend/app/services/event_query.py:99-137` | `test_sse_api.py::test_stream_requires_bearer_token`、`test_stream_enforces_run_ownership`、`test_invalid_last_event_id_fails_before_streaming` | 401/404/400；未建立流 | L2 | 403 locked、跨用户不占配额无断言 | 补 403 与 active_connections==0 | ASGI + PG | 是 | 否 | 未授权请求不返回 SSE 头、不占配额 |
| G-02 | 游标恢复 | P0 | `Last-Event-ID` 严格从游标之后重放 | `backend/app/services/event_query.py:139-234`；`backend/app/services/sse.py:357-500` | `test_sse_streaming_db.py::test_last_event_id_resumes_strictly_after_cursor`、`test_stream_replays_across_batches_in_stable_order`；`test_sse_api.py::test_last_event_id_resume_and_stable_replay` | 只返回游标之后；两次重放文本一致；顺序稳定 | L3 + L2 | 无 | 保持 | PG | 否 | 否 | 不重复、不丢事件、顺序稳定 |
| G-03 | 历史→实时切换 | P0 | 历史批次与实时轮询无丢失窗口 | `backend/app/services/sse.py:357-500` | `test_sse_streaming_db.py::test_history_then_realtime_handoff_has_no_loss_window`、`test_stream_releases_session_before_yielding` | 无丢失；每轮释放 Session | L3 | 无 | 保持 | PG | 否 | 否 | 切换窗口无漏事件、无长事务 |
| G-04 | 公开投影 | P0 | 只发送白名单事件；ID 缺口合法 | `backend/app/services/public_event.py:46-74`；`backend/app/schemas/event.py` | `test_public_event.py::test_internal_and_unknown_events_are_never_public`、`test_run_started_projects_only_whitelisted_fields`、`test_plan_and_step_events_are_summaries_not_raw_prompts`；`test_sse_streaming_db.py::test_public_projection_filters_internal_events_and_keeps_ids` | 内部事件不公开；ID 保留数据库序号允许缺口 | L1 + L3 | 无 | 保持 | PG | 否 | 否 | 不泄露内部字段；客户端不要求连续 |
| G-05 | 心跳 | P0 | 心跳是注释帧，不改变游标 | `backend/app/services/sse.py:36,484-494` | `test_sse_streaming_db.py::test_heartbeat_is_sent_without_changing_cursor`；`test_public_event.py::test_heartbeat_and_error_frames_do_not_change_event_id` | 心跳无 id；游标不变 | L3 + L1 | 前端心跳文案误标“最近事件” | 见 PR-10/D11 | PG | 是 | 否 | 心跳不推进游标、不重置重连预算 |
| G-06 | token 过期 | P0 | token 到期发送 `: token_expired` 并有界关闭 | `backend/app/services/sse.py:326-343,386-390` | `test_sse_api.py::test_token_expiry_bounds_long_lived_stream`；`test_sse_response_lifecycle.py::test_token_expiry_deadline_is_selected_when_shorter` | 响应含 `: token_expired`；选择更早截止 | L2 + L1 | 真实 HTTP token 过期未测 | 真实 HTTP 短 token 测试 | HTTP + PG | 是 | 否 | 到期帧送达后关闭 |
| G-07 | 连接上限 | P0 | 连接到期发送 `: connection_expired` | `backend/app/services/sse.py:326-343` | 仅 `test_max_connection_deadline_is_selected_when_shorter` | 截止点选择正确 | L1 | 无端到端帧测试 | 把 `max_connection_seconds` 设小，断言最后一帧 | ASGI + PG | 是 | 否 | 到期帧送达后关闭 |
| G-08 | 停机 | P0 | `: server_shutdown` 有界送达并释放配额 | `backend/app/services/sse.py:36-39,134-147,220-299`；`backend/app/main.py:37-74` | `test_sse_shutdown_http.py::test_server_shutdown_comment_is_delivered_over_real_http`；`test_sse_response_lifecycle.py::test_shutdown_grace_delivers_comment_and_releases_lease` | 真实 HTTP 收到 `: server_shutdown`；elapsed<5s；无 ASGI 异常 | L4 + L1 | 完整应用（认证+DB）停机未测 | 全应用 SIGTERM 测试 | HTTP + PG | 是 | 否 | 停机帧送达、连接释放 |
| G-09 | 发送超时 | P0 | 永久阻塞的 send 必须有界并释放 Session | `backend/app/services/sse.py:189-299` | `test_sse_response_lifecycle.py::test_send_timeout_bounds_permanently_blocked_send`、`test_connection_deadline_cancels_blocked_send`；`test_sse_streaming_db.py::test_send_timeout_releases_session_and_reconnect_replays` | 超时释放；重连只补后续 | L1 + L3 | 无 | 保持 | PG | 否 | 否 | 不永久占用连接 |
| G-10 | 损坏事件 | P0 | 损坏公开事件不得伪造成功/泄露 | `backend/app/services/event_query.py:198-211`；`backend/app/services/sse.py:434-467` | `test_sse_streaming_db.py::test_corrupt_public_event_emits_safe_error_and_continues`、`test_corrupt_terminal_event_closes_without_fake_success`、`test_completed_event_without_valid_preview_never_fabricates_success` | `event_projection_failed`；不泄露 secret；终态不伪造 | L3 | 无 | 保持 | PG | 否 | 否 | 损坏事件安全失败，不伪造终态 |
| G-11 | 配额 429/503 | P1 | 第 6 条 429；停机 503 | `backend/app/services/sse.py:109-152`；`backend/app/api/runs.py:250-254` | 仅单元 `test_per_user_limit...`；HTTP 429 只在手工脚本 | 单元拒绝；脚本覆盖 | L1 | 无 pytest HTTP 429/503 | 补 ASGI/HTTP 测试 | ASGI + PG | 是 | 否 | 429/42901 与 503/50301 正确 |
| G-12 | 客户端重连 | P0 | 有界退避、Last-Event-ID、去重、401/403/404/400 | `frontend/src/stores/runStream.ts:347-563` | `frontend/tests/unit/run-stream-store.spec.ts` 多个用例 | 退避 1–15s、最多 6 次；401 单飞；403/404 停止；400 重置一次；重复 id 不重复 | L1 | 429/503、server_shutdown、纯网络 reject、store 404 无用例 | 补完整错误矩阵 | Vitest | 是 | 否 | 所有分支有界且不伪造状态 |
| G-13 | 终态 REST 确认 | P0 | 终态事件后必须 REST 确认才显示结束 | `frontend/src/stores/runStream.ts:380-412`；`frontend/src/stores/taskDetail.ts` | `run-stream-store.spec.ts:179`、`:397`；`runtime-approval.spec.ts` | terminalSeen=true；未确认时 unavailable/fallback；E2E `data-sse-status=ended` | L1 + L5 | 无 | 保持 | 浏览器 | 否 | 否 | SSE 不单独宣称完成 |
| G-14 | 真实链路 | P0 | 浏览器真实 SSE → 断线 → Last-Event-ID → 审批 → 恢复 | `frontend/tests/e2e/runtime-approval.spec.ts`；`frontend/tests/e2e/runtime.spec.ts` | `runtime-approval.spec.ts:260` 三个用例；`runtime.spec.ts:31` | live；重连头 >0；DOM 无重复；审批/拒绝真实结果 | L5 | 无 | 保持 | 浏览器 + FakeProvider | 否 | 否 | 真实链路可恢复且状态真实 |
| G-15 | 终态同步换代 | P1 | 终态同步期间切换 Task/Run 不得覆盖新连接 | `frontend/src/stores/runStream.ts:380-412,421-423,456-459` | **无** | `finishTerminal`/`finalSync` await 后不校验 generation/task/run | L0 | 旧流程可置 `active=false`、覆盖新 status | 延迟 syncLive，切换 Task/Run，断言新流仍 live | Vitest + 浏览器 | 是 | **是（CD-01）** | 旧终态流程不得影响新连接 |
| G-16 | 终态 Run 切换 | P1 | 切到终态 Run 时清理事件面板/游标 | `frontend/src/stores/runStream.ts:610-639`；`frontend/src/views/TaskDetailView.vue:385-405` | **无** | `stopInternal('switch')` 的 `resetCursors=false`；终态 Run 不调用 `start` | L0 | 上一 Run 的事件/Last-Event-ID 残留 | 切到终态 Run，断言事件面板为空、Last-Event-ID 归零/隐藏 | Vitest + 组件 | 是 | **是（CD-03）** | 展示缓存严格绑定当前 Run |

### G.2 F4 结论

- 后端 SSE 的核心可靠性很强：PostgreSQL 唯一事件源、无进程内广播、严格游标、
  公开白名单、心跳注释、发送超时、停机帧、损坏事件安全失败、终态不伪造，均有
  真实 PostgreSQL 或真实 HTTP 证据。
- 前端重连、去重、退避、401/403/404/400 分支覆盖较好，04-C-3 的 6 个 P1 回归用例均存在。
- 明确缺口：
  - **CD-01** 终态同步跨代际覆盖（P1）。
  - **CD-03** 终态 Run 切换残留事件（P2）。
  - **CD-04** 客户端无读空闲/首字节超时（P2，见 F7）。
  - 429/503/server_shutdown/纯网络 reject/二次 400 等分支缺少 Vitest 用例。
  - pytest 层缺少真实 HTTP 的 429/503/403/connection_expired 与完整认证流测试
    （部分只在 `backend/scripts/verify_batch04b_sse.py` 手工脚本中覆盖）。

---

## H. F5 前后端数据一致性

### H.1 覆盖矩阵

| ID | 模块 | 优先级 | 目标 | 生产代码位置 | 现有测试（文件::函数） | 现有断言 | 覆盖等级 | 缺失覆盖 | 建议测试方法 | 真实依赖 | 需新增测试 | 需生产修复 | 通过标准 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| H-01 | 最新 Run 选择 | P0 | 按 `run_number` 选最新，不依赖接口首项 | `frontend/src/lib/runSelection.ts`；`frontend/src/stores/taskDetail.ts:184-201` | `frontend/tests/unit/run-selection.spec.ts`；`task-detail-store.spec.ts:158`、`:170` | 取最大 run_number；加载完全部分页 | L1 | 无 | 保持 | Vitest | 否 | 否 | 最新 Run 选择稳定 |
| H-02 | Run 归属 | P0 | Run 必须属于当前 Task | `frontend/src/stores/taskDetail.ts:292-341,486-545` | `task-detail-store.spec.ts:203` | 跨 Task Run 拒绝并显示错误 | L1 | 无 | 保持 | Vitest | 否 | 否 | 不展示其他 Task 的 Run |
| H-03 | SSE 实体合并 | P0 | SSE 只改实时状态，实体由 REST 合并 | `frontend/src/stores/runStream.ts:236-345`；`taskDetail.ts:486-574` | `run-stream-store.spec.ts:101`、`:121`、`:154`；`runtime-approval.spec.ts` | 重复 id 不重复；未知事件不造实体；DOM 无重复 | L1 + L5 | 无 | 保持 | Vitest + 浏览器 | 否 | 否 | 无 SSE 伪造实体 |
| H-04 | Token 展示 | P0 | 只用选中 Run 的 `token_usage`；null≠0 | `frontend/src/components/app/TokenUsageCard.vue`；`taskDetail.ts` | `frontend/tests/components/ui-components.spec.ts`；`task-detail-view.spec.ts`；`runtime.spec.ts` | Run#1 unknown、Run#2=150；真实 Run>0 | L1 + L5 | 无 | 保持 | 浏览器 | 否 | 否 | 不展示 Task.total_tokens |
| H-05 | 最终回答 | P0 | 只展示 completed Task 的 `final_answer`；结构化失败回退 Markdown | `frontend/src/lib/finalAnswer.ts`；`StructuredFinalAnswer.vue`；`FinalAnswerCard.vue` | `final-answer.spec.ts`；`task-detail-view.spec.ts`；`runtime-approval.spec.ts` | 仅 completed 且非空；非法 JSON 回退；拒绝链 final_answer=null | L1 + L5 | 无 | 保持 | 浏览器 | 否 | 否 | 不生成替代性散文 |
| H-06 | 分页合并 | P1 | `syncLive` 合并分页数据，不丢已加载历史 | `frontend/src/stores/taskDetail.ts:510-545` | 仅 `task-detail-store.spec.ts:269` 覆盖“加载更多步骤” | 追加分页；未覆盖 syncLive 合并 | L1 部分 | 无 `syncLive` 保留第 2 页的断言 | 预加载第 2 页，再 syncLive 返回第 1 页更新项，断言第 2 页仍在且更新项被替换 | Vitest | 是 | 否 | 合并而非重置；已加载历史不丢 |
| H-07 | 终态同步 | P0 | SSE 终态后 REST 确认；失败保留有界恢复 | `frontend/src/stores/runStream.ts:380-412`；`taskDetail.ts:440-480` | `run-stream-store.spec.ts:179`、`:397`；`runtime-approval.spec.ts` | 未确认不显示 ended；fallback 多次 syncLive | L1 + L5 | 无 | 保持 | Vitest/浏览器 | 否 | 否 | 终态只由 REST 确认 |
| H-08 | 快照原子性 | P1 | Task/Run/Step/Tool 不应长时间混用不同快照 | `frontend/src/stores/taskDetail.ts:486-574` | **无** | `task.value = detail` 先于 run/steps 加载；失败时可能保留旧 run | L0 | 终态 task + 旧 run 混排；终态后停止轮询可能不再恢复 | 让 run 请求失败/延迟，断言页面不长期混排或保留有界重试 | Vitest + 组件 | 是 | 待定（PR-09） | 终态任务不长期展示旧 Run 运行态 |
| H-09 | 404 清理 | P1 | 记录被删/权限撤销后不得继续展示旧数据 | `frontend/src/stores/taskDetail.ts:546-559` | `task-detail-store.spec.ts:291` 只覆盖 openTask 404 | task 404 视图被 `taskNotFound` 遮蔽；run 404 仅设 `runError`，不清 run/steps | L0 部分 | run 404 旧执行记录残留 | syncLive 返回 run 404，断言 run/steps/calls/results 清空 | Vitest | 是 | **是（CD-13）** | 404 后清空对应实体 |
| H-10 | 选中 Run 稳定性 | P1 | 刷新不得回退用户选中的 Run | `frontend/src/stores/taskDetail.ts:440-480,343-391` | `task-detail-store.spec.ts:192` 只覆盖顺序刷新 | 刷新后仍是 run-1 | L1 部分 | 慢 refresh + 快速 selectRun 竞态未测 | 延迟 refresh 的 loadRuns，期间 selectRun，断言选中不回退 | Vitest | 是 | **是（CD-02）** | 用户选择优先于迟到刷新 |
| H-11 | 审批关联 | P0 | 只用 SSE approval_id 或限定页扫描，不猜归属 | `frontend/src/stores/approvals.ts` | `approvals-store.spec.ts:85`、`:97`、`:111`；`runtime-approval.spec.ts` | task_id 匹配才关联；截断如实提示；真实批准/拒绝 | L1 + L5 | 无 | 保持 | Vitest + 浏览器 | 否 | 否 | 不按工具名/时间猜归属 |

### H.2 F5 结论

- 04-C-3 的核心一致性语义有测试支撑：实体来自 REST、Token 来自选中 Run、
  最终回答只来自 completed Task、审批关联不猜测、终态由 REST 确认。
- 缺失集中在**同步过程的原子性/竞态**：
  - **CD-02**：refresh 与 selectRun 竞争导致选中 Run 回退。
  - **CD-13**：run 404 后旧执行记录残留。
  - **PR-09**：`syncLive` 先写 Task 再加载 Run，终态 Task + 旧 Run 的混合快照可能在
    run 请求失败后长期保留，且终态会停止轮询。
  - `syncLive` 的分页合并缺少直接测试。

---

## I. F6 测试环境隔离与清理

### I.1 隔离事实

| 维度 | 实际状态 | 证据 | 判定 |
|---|---|---|---|
| 端口 | 主后端 8100、Runtime 8101、主前端 5273、Runtime 5274；绑定 `127.0.0.1` | `frontend/playwright.config.ts:5-10`；`frontend/tests/e2e/run_backend.py:29-32`；`runtime_app.py:54-57` | 与 8000/5173 隔离 |
| 复用服务 | 四个 `webServer` 均 `reuseExistingServer: false`；端口占用时拒绝启动 | `playwright.config.ts:45-79`；`run_backend.py:166-169`；`runtime_app.py:305-308` | 不接管已有服务 |
| PostgreSQL | 真实 pgserver 临时集群，真实 Alembic `upgrade head` | `run_backend.py:171-173,197`；`runtime_app.py:310-312,329`；`backend/tests/conftest.py:48-95` | 真实 PostgreSQL，非业务库 |
| Redis | 进程内最小 RESP 替身，仅支持 PING/OK；只用于 readiness | `run_backend.py:69-126`；`backend/app/api/health.py:34-40` | **不是真实 Redis 集成** |
| Provider | 主套件 Runtime/Qwen 关闭；Runtime 套件注入确定性 `RuntimeFakeProvider` | `run_backend.py:188-193`；`runtime_app.py:154-208` | 不调用真实 Qwen |
| 测试审批工具 | `test_approval_tool` 只在 `runtime_app.py` 的 `build_runtime_registry()` 注册 | `runtime_app.py:101-151` | 生产 Registry 不含 |
| pytest DB | 会话级 pgserver `tf_pg_`；`clean_db` 截断业务表与 checkpoint 数据表 | `backend/tests/conftest.py:39-43,48-59,107-116` | 测试间隔离成立 |
| pytest Redis | `make_settings` 默认 `redis://localhost:6379/0` | `backend/tests/conftest.py:124-134` | **默认指向本机真实 Redis** |
| pytest Qwen | 基类未显式 `qwen_enabled=False`；依赖宿主环境未配置 | `conftest.py:124-134` | 存在环境继承面 |
| 截图输出 | E2E 显式写入 `docs/screenshots/04-c-1`、`04-c-2`、`04-c-3`；33 个文件已被 Git 跟踪 | `app.spec.ts:7`；`task-detail.spec.ts:8`；`runtime.spec.ts:7`；`runtime-approval.spec.ts:7`；`git ls-files docs/screenshots` | **会覆盖历史验收截图** |
| 清理 | `cleanup.ts` 按全局前缀 `tf_e2e_pg_` 删除任意临时集群；无 run id | `cleanup.ts:6,12-38` | 无运行归属/并发保护 |
| 异常清理 | `_run_alembic()` 在 `try/finally` 之前；失败会泄漏 PG 集群/目录/Redis | `run_backend.py:197-238`；`runtime_app.py:329,357-363` | 异常路径缺口 |
| 全局 setup | 只有 `globalTeardown`；文档称“全局 setup/teardown” | `playwright.config.ts:15`；`docs/DEVELOPMENT.md:1121` | 文档与实现不一致 |
| API URL 覆盖 | spec 可由 `E2E_MAIN_API_URL`/`E2E_RUNTIME_API_URL` 指向任意地址，无守卫 | `app.spec.ts:5`；`task-detail.spec.ts:6`；`runtime.spec.ts:5`；`runtime-approval.spec.ts:5` | 可绕过隔离 |
| 残留观察 | 本机 `%TEMP%` 存在 `tf_pg_bbf0qdov` | 只读目录检查 | pytest 崩溃清理也有缺口 |

### I.2 F6 结论

- 默认隔离的核心边界成立：临时 PostgreSQL、FakeProvider、测试审批工具、
  专用端口、`reuseExistingServer=false`。
- Redis 只能表述为“PING 协议替身”，**不得宣称真实 Redis 集成**。
- 04-D-1-W 在任何 E2E 前必须先完成：
  1. 截图输出隔离到 `docs/screenshots/04-d/04-d-1/**`，并加“命中 04-c-* 即失败”的守卫。
  2. E2E 单实例锁/运行归属与 cleanup 只清理本 run 的临时集群。
  3. 环境变量白名单与 API URL 守卫，拒绝 8000/5173 或非预期地址。
  4. `globalSetup` 或启动前清理陈旧 `tf_e2e_pg_*`。
  5. `_run_alembic()` 移入 `try/finally` 或注册 `atexit` 清理。
- pytest 侧建议显式 `qwen_enabled=False`、`qwen_integration_test_enabled=False`，
  并把 Redis 改为不可达/专用替身，避免误连开发机。

---

## J. F7 SSE 半开连接风险

### J.1 静态事实

- 服务端心跳默认 30s，最长连接 900s，单次 send 上界 10s，并有 watchdog
  （`backend/app/core/config.py:108-137`；`backend/app/services/sse.py:326-343,484-494`；
  `backend/app/api/runs.py:283-304`）。
- 客户端 `consumeSseStream` 的 `fetch()` 与 `reader.read()` **没有读空闲超时、没有首字节超时**
  （`frontend/src/lib/sse/transport.ts:96-193`）。
- 心跳只更新 `lastEventAt`（`frontend/src/stores/runStream.ts:257`），没有任何 watchdog
  使用该时间。
- `AbortController` 可以取消挂起的 reader，但前提是外部主动 abort；半开连接没有外部触发。
- 终态 REST 校准只更新数据，不会主动 abort 当前 SSE 连接；`displayedRealtimeStatus`
  在 task/run 终态时直接显示 `ended`，可能掩盖底层仍为 `live` 的连接。

### J.2 风险矩阵

| ID | 场景 | 当前行为 | 影响 | 验证方法 | 结论 |
|---|---|---|---|---|---|
| F7-01 | 网络单向断开，TCP 未 RST | `reader.read()` 永久挂起；状态仍 live | 实时状态长期失真；占用服务端连接配额；用户看不到重连 | 故障注入代理/防火墙丢弃回程包 | **已确认客户端能力缺失** |
| F7-02 | 首字节不来（代理挂起/服务端排队） | `fetch()` 无超时，一直 connecting | 页面长期“正在连接” | 延迟响应的假服务器 | 同上 |
| F7-03 | 半开期间 REST 已看到终态 | 页面显示 ended，但 SSE 未 abort | 连接泄漏；配额不释放 | 浏览器 + 延迟流 + REST 终态 | 同上 |
| F7-04 | 页面隐藏 | `visibilitychange` 主动 abort 并 paused | 已有保护 | 现有 `run-stream-store` 用例 | 已覆盖 |
| F7-05 | 弱网/代理 60s 无字节 | 无超时，无法区分慢与死 | 无法有界恢复 | 延迟 60s 的流 | 同上 |

### J.3 建议修复（本轮不实现）

- 在 transport 增加 `connectTimeoutMs`（建议 15–20s）与 `idleTimeoutMs`
  （建议 45s，略大于 30s 心跳）。
- 任一字节（包括 `: heartbeat`）重置 idle 计时；超时后 `reader.cancel()`、
  `releaseLock()`、`parser.end()`，不推进游标。
- 超时映射为独立的 `SseIdleTimeoutError`，按网络失败计入现有 failures/退避，
  不重置预算；hidden/offline 时顺延，不误判。
- 重连前先看权威终态；若 Task/Run 已终态，直接 stop/ended，不再重连。
- 测试：永不 close 的 `ReadableStream` + 假时钟；断言 reject、reader cancelled、
  游标不变、带同一 Last-Event-ID 重连；hidden 不触发；预算累计。

### J.4 结论

**F7 是已确认的客户端健壮性缺陷（CD-04），不是仅理论风险。**
修复需要修改 `frontend/src/lib/sse/transport.ts` 与 `frontend/src/stores/runStream.ts`，
不在 04-D-1-W 白名单内，必须单独授权。

---

## K. F8 REST 迟到响应/状态闪烁风险

### K.1 已有保护

- `taskDetail` 有 `generation`、`taskAbort`/`runAbort`、`runGeneration`、`refreshToken`、
  `syncToken`、`pendingSync`，并在多数 await 后校验代际。
- `openTask` 中止旧请求并清空同步标记；`refresh`/`syncLive` 单飞。
- `approvals` 有列表/详情/任务审批三套 request 代际。
- `auth` 有 generation，logout 后迟到 refresh 被丢弃。
- 现有测试覆盖：旧 Task 请求迟到、手动刷新取代在途同步、审批迟到响应、auth 迟到刷新。

### K.2 风险矩阵

| ID | 场景 | 当前行为 | 影响 | 现有测试 | 结论 |
|---|---|---|---|---|---|
| F8-01 | 终态同步期间切换 Task/Run | 旧 `finishTerminal` 不校验代际，可能 `active=false` 并覆盖新 status | 新流静默失效/显示 ended/unavailable，跨 Task 状态污染 | **无** | **CD-01（P1）** |
| F8-02 | refresh 在途时切换 Run | 迟到 refresh 的 `loadRuns` 把 `selectedRunId` 回退到旧 Run | 用户选择被覆盖，URL 与选中 Run 不一致 | 仅顺序刷新用例 | **CD-02（P2）** |
| F8-03 | 切到终态 Run | 不调用 `start`，不清理事件/Last-Event-ID | 上一 Run 的事件与游标残留 | **无** | **CD-03（P2）** |
| F8-04 | `syncLive` 先写 Task 再加载 Run | Task 已终态、Run 仍旧；run 请求失败时混合快照保留 | 页面可能长期显示 completed Task + running Run | **无** | PR-09（P2 潜在） |
| F8-05 | run 404 | 仅设 `runError`，不清 run/steps/calls/results | 旧执行记录继续展示 | 仅 openTask 404 | **CD-13（P3）** |
| F8-06 | 每次 selectRun/refresh | `loadRun` 先清空 run/steps 再加载 | 短暂空面板/闪烁 | E2E 有切换用例 | P3 UX（可接受/可优化） |
| F8-07 | 路由从 `/runs/:runId` 回到 `/tasks/:id` | `watch(routeRunId)` 只处理 truthy，不处理 null | URL 无 Run 但页面仍选旧 Run | **无** | PR-16（P3） |
| F8-08 | projection_error/auth_expired 后 Task 终态 | `displayedRealtimeStatus` 直接返回 ended | 错误文案/重试按钮被“执行已结束”遮蔽 | E2E 只断言 ended | PR-20（P3） |
| F8-09 | 审批 reset 后旧 decide 完成 | `finally` 无条件清 `decidingId` | 可能清掉新账号/新决策的锁 | **无** | PR-18（P3） |
| F8-10 | auth clear 后新 refresh 启动 | 旧 finally 无条件清 `refreshPromise` | 短暂破坏单飞，可能重复刷新 | auth 部分用例 | PR-19（P3） |

### K.3 结论

F8 不是“所有迟到响应都会造成状态回退”；已有代际保护覆盖了多数路径。
但存在一个 P1 级连接生命周期缺陷（CD-01）和两个 P2 选择/展示缺陷（CD-02、CD-03），
以及一个终态混合快照风险（PR-09）。这些都需要生产代码修改与新增竞态测试。

---

## L. 已确认缺陷

> “已确认”指源码路径/行为可直接证明；不表示本轮已动态复现。
> 产品缺陷不能在 04-D-1-W 内修复，需单独授权。

| ID | 级别 | 影响域 | 缺陷 | 证据 | 建议修复 | 04-D-1-W 能否修复 |
|---|---|---|---|---|---|---|
| CD-01 | **P1** | 前端 SSE 生命周期 | 终态同步 `finishTerminal`/`finalSync` await 后不校验 generation/Task/Run；切换任务后旧流程可置 `active=false` 并覆盖新连接状态 | `frontend/src/stores/runStream.ts:380-412,421-423,456-459` | 所有 await 后校验 `gen===generation` 与 task/run 身份；只允许当前代际写状态 | 否（需生产修复授权） |
| CD-02 | P2 | 前端 Run 选择 | `refresh()` 在途时切换 Run，迟到刷新把 `selectedRunId` 回退到旧 Run | `frontend/src/stores/taskDetail.ts:440-480,343-391` | 增加 selection revision；写回前比较当前选择 | 否 |
| CD-03 | P2 | 前端实时展示 | 切到终态 Run 时不启动新流且不清理上一 Run 事件/Last-Event-ID | `frontend/src/stores/runStream.ts:610-639`；`TaskDetailView.vue:385-405` | `stopInternal('switch')` 清理展示缓存，或 View 仅在 runId 匹配时渲染 | 否 |
| CD-04 | P2 | 前端 SSE 健壮性 | 客户端无读空闲/首字节超时，半开连接长期 live | `frontend/src/lib/sse/transport.ts:96-193`；`runStream.ts:257` | connect/idle timeout + 有界重连 + 终态收敛 | 否 |
| CD-05 | P2 | 后端并发准入 | 创建任务硬编码 `MAX_EXECUTING_TASKS=3`，不读取 `MAX_USER_CONCURRENT` | `backend/app/services/task.py:30,61-64`；`config.py:64` | 统一使用 Settings 或明确常量语义 | 否 |
| CD-06 | P2 | 前端账号隔离 | TaskList/Dashboard 退出后不清空旧账号数据；TaskList 有 `reset()` 但视图只 `stop()`；Dashboard 无 `reset()` | `taskList.ts:118-133`；`dashboard.ts:194-215`；`TaskList.vue:41`；`HomeView.vue:33` | token 置空/登录代际变化时 reset；补账号切换测试 | 否 |
| CD-07 | P2 | 测试基础设施 | 全量 E2E 会覆盖 Git 跟踪的 04-C-1/2/3 历史截图 | `app.spec.ts:7`；`task-detail.spec.ts:8`；`runtime.spec.ts:7`；`runtime-approval.spec.ts:7`；33 个跟踪文件 | 输出固定到 `docs/screenshots/04-d/04-d-1/**` 并加路径守卫 | 是（测试代码） |
| CD-08 | P2 | 测试基础设施 | `cleanup.ts` 按全局前缀删除任意 `tf_e2e_pg_*`，无 run 归属/并发锁 | `cleanup.ts:6,12-38` | run id 前缀 + 单实例锁 + 只清理本 run | 是（测试代码） |
| CD-09 | P3 | 后端取消时序 | `cancel_local` 在请求级 commit 之前调用，注释却写“after the DB commit” | `api/tasks.py:74-79`；`api/deps.py:24-32` | commit 后回调/后台任务；修正注释 | 否 |
| CD-10 | P3 | 后端状态收敛 | 取消/失败不关闭 ExecutionStep；终态任务仍可能有 running/pending Step | `services/task.py:195-235`；`services/finalization.py:465-555` | 终态事务内收敛未完成 Step | 否 |
| CD-11 | P3 | 后端租约字段 | 取消与旧 `finish_run` 不清空 `execution_owner`/`lease_expires_at` | `repositories/execution_run.py:376-396`；`services/run.py:250-266` | 终态写入统一清空 lease 字段 | 否 |
| CD-12 | P3 | 后端授权 | logout 注入 `current_user` 但未校验 refresh token 归属 | `api/auth.py:88-98`；`services/auth.py:177-181` | 校验 session.user_id 与当前用户一致 | 否 |
| CD-13 | P3 | 前端 404 收敛 | `syncLive` 的 run 404 只设错误，不清 run/steps/calls/results；task 404 被视图遮蔽但 store 仍保留旧数据 | `taskDetail.ts:546-559`；`TaskDetailView.vue:257` | 404 时清空对应实体 | 否 |
| CD-14 | P3 | 测试基础设施 | `E2E_MAIN_API_URL`/`E2E_RUNTIME_API_URL` 可指向任意地址，无守卫 | `app.spec.ts:5` 等四个 spec | 拒绝 8000/5173/非 127.0.0.1:8100/8101 | 是（测试代码） |
| CD-15 | P3 | 文档/测试说明 | `runtime_app.py` 注释写 port 8001，实际 8101；DEVELOPMENT 称“全局 setup/teardown”，实际只有 teardown | `runtime_app.py:6,56`；`docs/DEVELOPMENT.md:1121` | 修正注释/文档或实现 globalSetup | 是（测试代码/文档） |

---

## M. 潜在风险

| ID | 级别 | 影响域 | 风险 | 证据/说明 | 建议 |
|---|---|---|---|---|---|
| PR-01 | P2 | 认证 | refresh grace 内重放已旋转 token 会重新签发一对新 token；现有测试把它当作并发刷新的预期行为 | `services/auth.py:143-157`；`test_refresh_flow.py::test_concurrent_refresh_within_grace_both_succeed` | 明确安全取舍；如需更强重放检测，改为返回同一 successor 或缩短 grace |
| PR-02 | P2 | 前端账号隔离 | TaskList/Dashboard 的迟到响应不绑定账号代际；账号切换时旧响应可能先写回 | `taskList.ts:33-64`；`dashboard.ts` | 引入账号 generation，响应写回前校验 |
| PR-03 | P2 | 取消/恢复 | cancel 与 recovery `_takeover`/`_fail_inconsistent` 的竞态窗口；后者不校验 owner/lease | `recovery.py:139-179,357-400` | 恢复终态写入前复核 owner/generation/lease；补对抗测试 |
| PR-04 | P2 | 取消/本地执行 | 取消落在“Run 已 running、Manager 尚未注册 record”窗口时，`cancel_local` 返回 False，Handler 可能已发起外部调用 | `manager.py:140-146,148-200` | 在 `begin_execution` 前登记 record，或按 run_id 后置取消 |
| PR-05 | P2 | 审批过期 | 审批过期扫描只在 Recovery 挂载时运行；默认 `recovery_enabled=False` 的自定义 Runtime 可能长期停在 waiting_approval | `recovery.py:104-112`；`main.py:137-146`；`config.py:75` | 独立过期清理任务，或在文档明确前置条件 |
| PR-06 | P2 | 并发计数 | `_count_active_for_user` 不过滤 Task 状态/删除；候选查询过滤。异常数据可能造成幽灵占用 | `repositories/execution_run.py:238-256` 对比 `:278-313` | 统一过滤条件；注入不一致数据测试 |
| PR-07 | P2 | 部署 | SSE 每用户配额与 Agent Semaphore 均为进程内；多 worker/多副本会成倍放大 | `sse.py:81-88`；`coordinator.py:70` | 明确单实例/单 worker 约束；多 worker 需 DB/Redis 全局配额 |
| PR-08 | P2 | 账户状态 | `status='locked'` 且 `locked_until IS NULL` 被放行 | `deps.py:56-58`；`sse.py:346-355` | 明确永久锁定语义并补测试 |
| PR-09 | P2 | 前端一致性 | `syncLive` 非原子快照；Task 终态 + Run 旧态；run 请求失败后终态停止轮询，混合状态可能长期保留 | `taskDetail.ts:486-574,741-747` | 先完成子资源再提交快照，或终态失败保留有界重试/明确“数据未同步”提示 |
| PR-10 | P3 | 前端长连接 | `tokenExpiredRefreshes` 只在 start/retryNow 归零；长任务中多次自然过期可能被误判 auth_expired | `runStream.ts:158,465-476,586,665` | 在业务进展/稳定连接后重置或改为时间窗限流 |
| PR-11 | P3 | E2E 稳定性 | Runtime E2E `sse_max_connection_seconds=6` 小于客户端 `STABLE_CONNECTION_MS=10`，每次重连都累计失败预算 | `runtime_app.py:345-352`；`runStream.ts:62` | 调大连接时长或单独构造稳定连接重置用例 |
| PR-12 | P3 | pytest 环境 | `make_settings` 默认 Redis 指向本机 6379；未显式关闭 Qwen | `conftest.py:124-134` | 显式 `qwen_enabled=False`；Redis 改不可达/替身 |
| PR-13 | P3 | E2E 清理 | `_run_alembic()` 在 try/finally 之前；迁移失败泄漏 PG/Redis/目录 | `run_backend.py:197-238`；`runtime_app.py:329` | 移入 finally/atexit |
| PR-14 | P3 | E2E 清理 | 无 globalSetup；崩溃残留不会在下次启动前清理；已观察到 `tf_pg_bbf0qdov` | `playwright.config.ts:15`；`%TEMP%` 只读观察 | 增加 globalSetup/stale-run 清理 |
| PR-15 | P3 | 前端步骤展示 | 步骤按 plan_version 升序分页；大分页时“最新版本”可能是已加载的旧版本 | `repositories/execution_step.py:85-86`；`ExecutionTimeline.vue:102-105` | 服务端按最新版本优先或文案改为“已加载” |
| PR-16 | P3 | 前端路由 | `watch(routeRunId)` 只处理 truthy；从 `/runs/:runId` 回到 `/tasks/:id` 不恢复最新 Run | `TaskDetailView.vue:182-186` | route 无 run 时回退 latest 或提示 |
| PR-17 | P3 | 测试凭据 | 两套 E2E 脚本硬编码测试 JWT secret | `run_backend.py:33`；`runtime_app.py:58` | 仅测试有效；可改为随机注入 |
| PR-18 | P3 | 审批并发 | `decide` 的 `finally` 无条件清 `decidingId`；reset/换账号后旧请求可清新锁 | `approvals.ts:235-293` | 捕获 reset generation，仅当前代际清锁 |
| PR-19 | P3 | 认证单飞 | `auth.refreshSession` 的 `finally` 无条件清 `refreshPromise`；clear 后新刷新可能被旧 finally 清空 | `auth.ts:52-79,35-41` | 局部引用 + 仅当前 promise 清空 |
| PR-20 | P3 | 前端状态文案 | task/run 终态直接返回 ended，可能遮蔽 projection_error/auth_expired/unavailable 的错误与重试 | `TaskDetailView.vue:54-62`；`runStream.ts:727-741` | 终态只覆盖 label，不覆盖错误/重试语义 |

---

## N. 缺失测试与建议（按优先级）

### N.1 P0：04-D-1-W 开始前必须完成

1. **F6 截图输出隔离**
   - 四个 spec 的 `SCREENSHOT_DIR` 改为 `docs/screenshots/04-d/04-d-1`（或运行级输出目录）。
   - 增加路径守卫：目标命中 `docs/screenshots/04-c-*` 时直接失败。
   - 验收：运行 E2E 后 `git status --porcelain docs/screenshots` 只包含 04-d 新文件。

2. **F6 运行归属与并发保护**
   - 引入 E2E 单实例锁；临时集群前缀加入 run id；`cleanup.ts` 只清理本 run。
   - `.e2e-db-url` 包含 run id，并在 seed/cleanup 前校验归属。
   - 验收：并发第二次启动明确失败；teardown 不影响其他前缀目录。

3. **F6 环境变量与 URL 守卫**
   - 拒绝 `E2E_MAIN_API_URL`/`E2E_RUNTIME_API_URL` 指向 8000/5173 或非 `127.0.0.1:8100/8101`。
   - 启动脚本使用显式 env 白名单，清空 Qwen 凭据，显式关闭 Qwen/Runtime（主套件）。
   - pytest `make_settings` 显式 `qwen_enabled=False`、`qwen_integration_test_enabled=False`；
     Redis 改为不可达地址/替身。

4. **F6 清理时序**
   - `_run_alembic()` 移入 `try/finally`；记录 uvicorn PID/PG 目录；teardown 二次校验。
   - 增加 `globalSetup` 清理陈旧 `tf_e2e_pg_*`；不要吞掉 `pg_ctl stop`/删除失败。

### N.2 P1：04-D-1-W 核心补测

5. **F1 账号切换缓存**：登录 A → 加载列表/工作台 → 退出 → 登录 B → 新请求返回前不显示 A 数据。
6. **F1 幂等键跨用户**：两个用户同 key 创建两个 Task。
7. **F1 logout 归属**：A 用 B 的 refresh token 调 logout，B 会话不被撤销（或返回 401/404）。
8. **F2 本地取消分支**：注入 fake coordinator，断言 `cancel_local(run_id)` 被调用；无 coordinator 时 200。
9. **F2 HTTP running/waiting_approval 取消**：隔离 8101 + FakeProvider，断言 Task/Run/Approval/
   ToolCall/ToolResult/事件全部收敛。
10. **F2 步骤收敛**：取消/失败后 `/runs/{id}/steps` 无 running/pending。
11. **F3 创建并发上限**：`max_user_concurrent` 调高/调低时创建行为一致；第 4 个 executing 返回 429。
12. **F3 waiting_approval 计数**：3 个 waiting_approval 阻塞第 4 个 pending。
13. **F3 终态 lease 字段**：cancel/finish 后 owner/lease 为 NULL。
14. **F4 真实 HTTP 认证流**：真 uvicorn + 真 app + 真 DB，覆盖注册/登录/创建 Task/SSE 历史重放/
    Last-Event-ID/终态 EOF。
15. **F4 429/503/403/connection_expired**：pytest 层补齐。
16. **F4/F8 终态同步换代**：延迟 `syncLive`，切换 Task/Run，断言旧流程不影响新连接（CD-01）。
17. **F4/F5 终态 Run 切换清理**：断言事件面板/Last-Event-ID 不残留（CD-03）。
18. **F8 refresh/selectRun 竞态**：慢 refresh + 快速 selectRun，断言选中不回退（CD-02）。
19. **F5 syncLive 分页合并**：预加载第 2 页后 syncLive，断言历史不丢、更新项被替换。
20. **F5/F8 run 404 清理**：断言 run/steps/calls/results 清空（CD-13）。
21. **F7 半开/首字节超时**：永不 close 的流 + 假时钟；断言超时、取消 reader、游标不变、
    有界重连（需 CD-04 修复后）。

### N.3 P2：同批次建议

22. F3 默认配置断言（`max_concurrent_tasks=5`、`max_user_concurrent=3`、
    `sse_max_connections_per_user=5`、`lease_ttl_seconds=60`、`lease_heartbeat_seconds=15`、
    `sse_max_connection_seconds=900`）。
23. F4 前端 429/503/server_shutdown/纯网络 reject/二次 400/store 404 用例。
24. F4 真实 HTTP `: connection_expired` 帧与完整应用 SIGTERM。
25. F5 多 plan_version/多 attempt/大分页的“已加载/总数/最新版本”文案测试。
26. F8 路由从 `/runs/:runId` 回到 `/tasks/:id` 的选中 Run 行为。
27. F8 projection_error/auth_expired 与终态文案的优先级。
28. F1/F8 审批 decide 在 reset/账号切换后的迟到响应。
29. F1 auth refreshPromise 在 clear/重新登录后的单飞恢复。

---

## O. 04-D-1-W 文件白名单建议

### O.1 允许修改

| 路径 | 用途 |
|---|---|
| `backend/tests/**` | 新增/修改后端测试、测试夹具；不得改生产代码 |
| `frontend/tests/**` | Vitest、组件测试、Playwright spec、E2E 启动/清理脚本 |
| `frontend/playwright.config.ts` | 仅在必要时调整截图输出、端口/项目/超时；不得改变产品行为 |
| `docs/PHASE_02_BATCH_04D1_REPORT.md` | 04-D-1-W 交付报告（新增） |
| `docs/screenshots/04-d/04-d-1/**` | 本批次新增截图；不得覆盖 04-c-* |

### O.2 明确禁止

- `backend/app/**`、`frontend/src/**`：生产代码。
- `backend/migrations/**`、`backend/pyproject.toml`、`backend/uv.lock`、
  `frontend/package.json`、`frontend/package-lock.json`：Migration/依赖。
- `docs/DECISIONS.md`、`AGENTS.md`、`README.md`、`docs/ARCHITECTURE.md`、
  `docs/FRONTEND_DESIGN.md`、历史批次报告、历史截图。
- `.env`、任何凭据、Token、真实 API Key。
- Git 写操作（add/commit/push/reset/clean/restore/checkout）。

### O.3 条件规则

- 若某项测试必须修改生产代码才能通过，**停止**并在 04-D-1-W 报告中记录
  “需要单独生产代码修复授权”；不得在白名单外修改。
- 若测试基础设施修复需要修改 `frontend/playwright.config.ts` 之外的配置文件，
  先说明必要性并取得批准。
- 新增测试不得使用 `skip`/`xfail` 掩盖失败；不得用 mock 掩盖真实数据库集成问题。
- 新增 E2E 不得写 `docs/screenshots/04-c-*`；不得启动/停止 8000/5173 的本地服务。

---

## P. 动态验收顺序

| 顺序 | 阶段 | 内容 | 门禁 |
|---:|---|---|---|
| 0 | 预检 | Git/端口/临时目录/工作区检查；确认无残留 E2E 进程 | 工作区干净；8100/8101/5273/5274 未被占用；无 `tf_e2e_pg_*`/`tf_pg_*` 残留（或已按归属清理） |
| 1 | F6 测试基础设施 | 截图隔离、run 锁、env/URL 守卫、globalSetup、alembic 清理 | 不运行 E2E 也能验证配置；`git status` 无截图变更 |
| 2 | F1 后端隔离 | 认证、Task/Conversation/Run/Approval/SSE 跨用户回归 | 全部 404/401；无客户端 user_id 信任 |
| 3 | F2 取消 | pending/running/waiting_approval 取消、审批/工具/终局竞态 | 唯一合法终态；无伪造成功 |
| 4 | F3 并发 | 创建准入、claim、channels/slots、Recovery、停机 | 活动数 ≤ 配置；槽位归零；无租约泄漏 |
| 5 | F4 后端 SSE | 游标/重放/心跳/发送超时/停机/损坏事件/真实 HTTP | 不重复、不丢、不伪造；配额释放 |
| 6 | F4/F5 前端单元/组件 | runStream、transport、taskDetail、approvals、组件 | 所有错误分支有界；实体来自 REST |
| 7 | F5/F8 竞态 | 终态同步换代、refresh/selectRun、404 清理、分页合并 | 旧响应不写回；选中 Run 不回退；无混合快照 |
| 8 | E2E 主套件 | 登录/任务/详情/取消/审批空态/错误态 | 30 个基线用例 + 新增用例通过；截图只写 04-d |
| 9 | E2E Runtime | FakeProvider 真实 Runtime + 审批批准/拒绝 + SSE 重连 | 真实链路通过；Token 证据独立记录；不调用 Qwen |
| 10 | F7/F8 故障注入 | 半开连接、首字节挂起、REST 终态、切换任务 | **需 CD-01/CD-04 修复授权后执行**；否则记录 BLOCKED |
| 11 | 全量门禁 | 后端/前端完整门禁 + git 核对 | 全部通过；仅白名单变更 |

---

## Q. 精确命令与通过标准

> 以下为 04-D-1-W 计划命令；**本轮 04-D-1-R 不执行**。

### Q.1 预检（只读）

```powershell
Set-Location D:\Project\task-forge-ai
git rev-parse HEAD
git branch --show-current
git status --short
git diff --check
Get-NetTCPConnection -LocalPort 8100,8101,5273,5274 -State Listen -ErrorAction SilentlyContinue
Get-ChildItem $env:TEMP -Directory -Filter 'tf_e2e_pg_*'
Get-ChildItem $env:TEMP -Directory -Filter 'tf_pg_*'
```

通过标准：

- HEAD 仍为预期基线；工作区只有 04-D-1-W 白名单变更。
- 8100/8101/5273/5274 无监听；8000/5173 的真实服务未被触碰。
- 临时目录无本仓库归属的残留；若有，按 run id 清理，不删无关目录。

### Q.2 后端定向测试

```powershell
Set-Location D:\Project\task-forge-ai\backend
uv run pytest -q `
  tests/api/test_tasks_api.py `
  tests/api/test_runs_api.py `
  tests/api/test_approvals_api.py `
  tests/api/test_sse_api.py `
  tests/api/test_auth_api.py `
  tests/api/test_conversations_api.py `
  tests/integration/test_tasks_db.py `
  tests/integration/test_coordinator_db.py `
  tests/integration/test_lease.py `
  tests/integration/test_approval_recovery_finalization_db.py `
  tests/integration/test_sse_streaming_db.py `
  tests/integration/test_sse_shutdown_http.py
```

通过标准：

- 0 failed、0 error、0 skipped（新增用例不得 skip/xfail）。
- 所有取消/审批/租约/SSE 断言通过。
- 新增 F3 创建上限测试在修复 CD-05 后通过；未修复时不得伪造通过。

### Q.3 后端完整门禁

```powershell
Set-Location D:\Project\task-forge-ai\backend
uv run pytest -q
uv run ruff check app tests migrations scripts
uv run ruff format --check app tests migrations scripts
uv run mypy app
uv lock --check
uv run alembic heads
```

通过标准：

- `pytest` 全部通过；数量不少于历史 652 + 新增。
- Ruff 0 错误；format check 通过；mypy strict 通过。
- `uv.lock` 未变化；Alembic head 仍为 `0003_runtime_domain`。

### Q.4 前端单元/组件

```powershell
Set-Location D:\Project\task-forge-ai\frontend
npx vitest run `
  tests/unit/run-stream-store.spec.ts `
  tests/unit/sse-transport.spec.ts `
  tests/unit/sse-parser.spec.ts `
  tests/unit/task-detail-store.spec.ts `
  tests/unit/approvals-store.spec.ts `
  tests/unit/auth-store.spec.ts `
  tests/unit/client.spec.ts `
  tests/components/task-detail-view.spec.ts
```

通过标准：

- 0 failed；新增竞态/超时/404 用例通过（需对应生产修复的先决条件）。
- 不出现未处理异常、未清理定时器、未释放 reader 的警告。

### Q.5 前端完整门禁

```powershell
Set-Location D:\Project\task-forge-ai\frontend
npm ci
npm run type-check
npm run lint
npm run format:check
npm run test
npm run build
```

通过标准：

- type-check 0 错误；lint 0 warning（`--max-warnings 0`）。
- format:check 通过；Vitest 全绿（历史 220 + 新增）。
- build 成功；生产 bundle 不含 Element Plus/Mock。

### Q.6 Playwright

```powershell
Set-Location D:\Project\task-forge-ai\frontend
npm run test:e2e -- --project=chromium
npm run test:e2e -- --project=runtime
```

通过标准：

- 主套件历史 26 + 新增全部通过；Runtime 历史 4 + 新增全部通过。
- 真实 SSE 重连、审批批准/拒绝、终态 REST 确认通过。
- 不调用真实 Qwen；Runtime 套件只使用 FakeProvider。
- 运行后：
  ```powershell
  Set-Location D:\Project\task-forge-ai
  git status --porcelain docs/screenshots
  ```
  只允许 `docs/screenshots/04-d/04-d-1/**` 新增；不得出现 `04-c-1`/`04-c-2`/`04-c-3` 修改。

### Q.7 最终核对

```powershell
Set-Location D:\Project\task-forge-ai
git status --short
git diff --stat
git diff --check
git rev-parse HEAD
```

通过标准：

- HEAD 未被 04-D-1-W 改写（除非用户明确要求提交）。
- 变更仅限白名单；无生产代码/测试以外文件。
- 无 `.env`、凭据、Token、截图覆盖。
- 报告列出：变更清单、测试命令与结果、安全边界核对、未完成项与风险。

---

## R. 安全边界核对与最终结论

### R.1 本轮安全边界

| 检查项 | 结果 |
|---|---|
| 写入文件 | 仅 `docs/PHASE_02_BATCH_04D1_READONLY_REPORT.md` |
| 生产代码 | 未修改 `backend/app/**`、`frontend/src/**` |
| 测试 | 未修改、未运行 |
| Migration/依赖 | 未修改 |
| `.env`/凭据 | 未读取、未输出、未修改 |
| 数据库 | 未连接业务库；未删除/修改记录 |
| 服务 | 未启动/停止 8000/5173/8100/8101/5273/5274 |
| 真实 Qwen | 未调用；未消耗额度 |
| 截图 | 未生成、未覆盖 |
| Git | 无 add/commit/push/reset/clean/restore/checkout |
| 历史安全事件 | 历史 Qwen API Key 会话暴露事件继续未关闭，未宣称已轮换 |

### R.2 最终判定

**PARTIAL。**

- 04-D-1-R 的只读预检已完成，F1–F8 的覆盖矩阵、缺陷/风险、补测建议、
  04-D-1-W 白名单、执行顺序与命令已给出。
- 04-D-1-W 可以**条件启动**：先修 F6 测试基础设施，再做 F1/F2/F4/F5 回归与补测。
- 但以下产品缺陷不在 04-D-1-W 白名单内，必须先取得单独生产代码修复授权，
  否则全量确定性验收无法通过：
  - **CD-01（P1）**：终态同步跨代际覆盖。
  - **CD-02/CD-03（P2）**：Run 选择回退、终态 Run 事件残留。
  - **CD-04（P2）**：SSE 客户端无读空闲/首字节超时。
  - **CD-05（P2）**：创建侧并发上限硬编码。
  - **CD-06（P2）**：账号切换缓存未清理。
- 在 CD-07/CD-08/CD-14 完成前，**不得运行全量 Playwright**，否则会覆盖历史截图、
  破坏证据链。

### R.3 下一步

等待用户对 04-D-1-R 的验收与对 04-D-1-W 的单独授权。

- 若批准 04-D-1-W：按 P 节顺序执行，仅修改 O 节白名单。
- 若要求先修复产品缺陷：另开生产代码修复批次，单独审查、单独门禁；
  不得把生产修复混入 04-D-1-W。
- 04-D-1-W 完成后，再决定是否进入 04-D-2（FakeProvider 功能验收）。

---

## 附录：关键证据索引

| 主题 | 关键位置 |
|---|---|
| 认证/隔离 | `backend/app/api/deps.py:49-122`；`backend/app/services/auth.py:127-185`；`backend/app/services/run_query.py:22-188`；`backend/app/services/approval_query.py:31-81` |
| 取消 | `backend/app/services/task.py:30,53-246`；`backend/app/repositories/task.py:15-16,156-181`；`backend/app/repositories/execution_run.py:376-396` |
| 并发/租约 | `backend/app/agent/coordinator.py:70,185-293`；`backend/app/agent/recovery.py:226-292`；`backend/app/repositories/execution_run.py:238-365` |
| SSE 后端 | `backend/app/api/runs.py:218-304`；`backend/app/services/sse.py:36-500`；`backend/app/services/event_query.py:99-234` |
| 前端 SSE | `frontend/src/lib/sse/transport.ts:96-193`；`frontend/src/stores/runStream.ts:224-412,414-563,610-639` |
| 前端一致性 | `frontend/src/stores/taskDetail.ts:343-574,698-747`；`frontend/src/stores/approvals.ts:215-320`；`frontend/src/views/TaskDetailView.vue:54-62,385-405` |
| 测试装配 | `backend/tests/conftest.py:39-153`；`frontend/playwright.config.ts:5-79`；`frontend/tests/e2e/run_backend.py:160-238`；`frontend/tests/e2e/runtime_app.py:305-363`；`frontend/tests/e2e/cleanup.ts:6-38` |

---

**报告结束。本轮未进入 04-D-1-W。**