# Phase 02 · Batch 04-D-3-P — 真实 Qwen 验收准备与独立预算控制报告

| 项目 | 内容 |
|---|---|
| 日期 | 2026-11-30 |
| 状态 | **PREPARED — 等待用户审查；不进入 04-D-3-W** |
| 真实 Qwen 调用 | **0 次** |
| TOKEN_HARD_CAP | **TOKEN_HARD_CAP_NOT_PROVEN** |
| REAL_EXECUTION_AUTHORIZED | **false** |
| 04-D-3-W | **未授权，未执行** |

---

## A. Git 开工基线

| 检查 | 实际结果 |
|---|---|
| 分支 | `main` |
| HEAD | `1b6ed2988c8583cdf7d8287c8e79027a53109a10` |
| 开工工作区 | 仅 `?? docs/PHASE_02_BATCH_04D3_READONLY_REPORT.md` |
| `git diff --stat` / `--cached` / `--check` | 空 |
| 04-D-3-R 报告 | 保留原文，未修改 |
| Git 写操作 | 无 |

本轮结束工作区新增：`backend/scripts/acceptance_04d3/**`、
`backend/tests/acceptance_04d3/**`、本报告；`AGENTS.md` 仅更新阶段交接。

---

## B. 实际修改文件

### B.1 新增验收工具（`backend/scripts/acceptance_04d3/`）

| 文件 | 职责 |
|---|---|
| `__init__.py` | 包标记与测试策略构造辅助 |
| `policy.py` | 预算策略、错误类型、冻结限额 |
| `ledger.py` | SQLite 账本、原子预留、Usage 确认、指标、fail-closed |
| `estimator.py` | 完整请求的启发式 Token 估算（明确非上界） |
| `context.py` | Task/Run 身份与当前 attempt 的 ContextVar |
| `guard.py` | `AcceptanceAttemptGuard`：包装既有 `RunBudgetGuard` |
| `provider.py` | `AcceptanceBudgetedProvider`：包装真实 `QwenProvider` |
| `transport.py` | `AuditedTransport`：实际发送边界校验与计数 |
| `handler.py` | `AcceptanceExecutionHandler`：绑定执行身份 |
| `launcher.py` | 隔离环境校验、dry-run、真实模式 fail-closed 门禁 |
| `scenarios.py` | Q1-Q6 目标与计划预算 |
| `resources.py` | `E2E_RUN_ID`、目录归属、截图路径保护 |
| `isolation.py` | 隔离 pgserver/Alembic/Checkpoint/Redis 替身/Uvicorn 编排、readiness、Q1-Q6 调度辅助、清理 |
| `local_qwen.py` | 本地受控 OpenAI 兼容 HTTP 服务与独立请求计数（非千问） |

### B.2 新增测试（`backend/tests/acceptance_04d3/`）

- `support.py`
- `test_ledger.py`
- `test_provider.py`
- `test_transport.py`
- `test_launcher.py`
- `test_runtime_integration.py`（P-FR-02）
- `test_launcher_orchestration.py`（P-FR-01）

### B.3 未修改

`backend/app/**`、`frontend/src/**`、公开 API、生产 Tool Registry、数据库 Schema、
Alembic Migration、生产依赖、冻结 ADR、`backend/.env`、历史报告与截图。

---

## C. 独立预算控制架构

```text
AcceptanceExecutionHandler
  → current_identity(batch/task/run)
  → 真实 GraphExecutionHandler（生产实现）
      → Planner / Verifier / Replanner
          → AcceptanceBudgetedProvider（包装真实 QwenProvider）
              → AcceptanceAttemptGuard（包装既有 RunBudgetGuard.view）
                  → SQLite：检查 → 原子预留 → 提交
                  → 内层 RunBudgetGuard.before_attempt
              → 真实 OpenAICompatibleProtocolAdapter
              → httpx.AsyncClient
                  → AuditedTransport（最后一道发送边界）
                      → 真实 AsyncHTTPTransport / MockTransport
```

分层职责：

| 层 | 职责 | 不负责 |
|---|---|---|
| `RunBudgetGuard` | 单 Run 次数、Deadline、已知 Usage 门槛 | 批次账本、Token 预留、跨任务停止 |
| `AcceptanceAttemptGuard` | 批次/任务 HTTP 次数、Token 估算预留、Usage 确认 | 构造 HTTP 请求 |
| `AcceptanceBudgetedProvider` | 绑定身份、模型白名单、组合 guard | 重建 Provider 协议 |
| `AuditedTransport` | 核对 reservation/URL/model/method、实际发送计数 | 预算决策 |
| SQLite 账本 | 原子检查/预占/确认、重启继承、fail-closed | 平台账单 |

生产 Provider、Adapter、图、工具、Finalization 均保持真实实现。

---

## D. Provider / AttemptGuard 注入链路

| 步骤 | 实际代码 |
|---|---|
| 真实 Provider | `backend/app/providers/qwen.py:56-254` |
| 真实 Adapter | `backend/app/providers/openai_compatible.py` |
| 构造入口 | `backend/app/providers/factory.py:83-125`（支持 `http_client` 注入） |
| Runtime 组装 | `backend/app/agent/runtime_factory.py:38-68` |
| Handler 组装 | `backend/app/agent/runtime.py:102-132` |
| 三处调用 | `nodes/planning.py:59`、`nodes/replanning.py:93`、`nodes/semantic_verification.py:63` |
| HTTP 尝试 | `QwenProvider.chat_completion` 循环 `max_retries + 1`，每次 `before_attempt` 后 `_attempt` |

注入方式：

1. 验收 Launcher 使用 `build_provider(settings, http_client=audited_client)` 构造真实
   `QwenProvider`；
2. 用 `AcceptanceBudgetedProvider` 包装；
3. 用 `AcceptanceExecutionHandler` 包装真实 `GraphExecutionHandler`；
4. 通过既有 `RuntimeComponents` / `create_app(runtime_components=...)` 装配。

未重新实现 Provider；未修改 `QwenProvider`、Adapter、`RunBudgetGuard`。

### D.1 预留顺序

```text
AcceptanceAttemptGuard.before_attempt:
  1. 估算完整请求
  2. SQLite BEGIN IMMEDIATE → 检查 → INSERT reserved → COMMIT
  3. 调用内层 RunBudgetGuard.before_attempt
  4. 设置 current_attempt ContextVar
  5. 返回 permit
```

若第 3 步拒绝，账本标记 `not_sent`（本地证据：尚未进入 Transport），仍保守计入
尝试次数与 Token 预留；不发送 HTTP。若第 2 步拒绝，直接抛出
`AcceptanceBudgetRejected`（继承生产 `BudgetExceededError`），Provider 不会重试。

---

## E. Transport 发送边界

`AuditedTransport` 在每个 `handle_async_request` 中校验：

| 检查 | 行为 |
|---|---|
| 存在当前 attempt reservation | 否则 `unregistered_transport_request`，拒绝 |
| 账本身份一致 | 否则拒绝 |
| 方法为 POST | 否则拒绝 |
| URL 等于授权端点 | 否则拒绝并停止批次 |
| body 为 JSON 且 `model` 等于白名单 | 否则拒绝并停止 |
| reservation 状态为 `reserved` | `mark_sent` 原子改为 `sent`；重复使用拒绝 |
| 真实发送 | `self.transport_attempts += 1` 后调用内层 Transport |
| 响应 | 记录 HTTP 状态 |
| 3xx | 标记 `redirect_rejected`、停止批次、抛出；不跟随 |
| 内层异常 | 标记 `uncertain`，不退款 |
| 未登记请求 | 不发送，增加 blocked 计数 |

`follow_redirects=False`、`trust_env=False` 由验收客户端设置，避免代理/重定向把
Authorization 带离目标端点。

---

## F. SQLite 账本及原子预留

### F.1 表结构

`meta` 单行：

- `batch_id`、`schema_version`、`batch_status`、`stop_reason`
- `token_policy`、`token_policy_authorized`
- `batch_attempt_limit`、`task_attempt_limit`
- `batch_token_limit`、`task_token_limit`
- `blocked_attempts`

`attempts`：

- `attempt_id`、`batch_id`、`task_id`、`run_id`、`purpose`
- `request_fingerprint`
- `status`、`http_status`
- `input_reserve`、`output_reserve`、`total_reserve`
- `prompt_tokens`、`completion_tokens`、`total_tokens`
- `usage_status`、`error_class`、`uncertain_reason`
- `created_at`、`updated_at`

不保存 API Key、Authorization、请求/响应正文、隐藏推理或用户私有内容。

### F.2 原子操作

```text
BEGIN IMMEDIATE
  batch identity / status
  unresolved attempts
  task attempts + batch attempts
  task tokens + batch tokens
  INSERT attempt (reserved)
COMMIT
→ inner RunBudgetGuard
→ ContextVar
→ Transport
```

- 使用标准库 `sqlite3`，`timeout=5s`，`BEGIN IMMEDIATE` 串行化写事务。
- 并发最后额度测试证明仅一个预留成功。
- 拒绝路径保留 `blocked_attempts` 计数。
- 已停止批次、未解析 attempt、schema 不匹配、损坏文件全部 fail-closed。
- `mark_sent` 只允许 `reserved → sent`；同一 reservation 不可复用。
- 失败/超时/不确定保留 `total_reserve`；不自动退款。
- 只有可信完整 Usage 才用实际值替换预留。
- 重启读取同一文件与同一 `batch_id`，不重置既有尝试与 Token。

---

## G. HTTP 尝试计量语义

| 指标 | 含义 | 与平台关系 |
|---|---|---|
| `reserved_attempts` | 已写入账本的尝试（含 `not_sent`） | 可能大于实际发送 |
| `transport_started_attempts` | Transport 已开始处理的请求 | 不等于供应商已接收 |
| `responses_received` | 收到 HTTP 响应的尝试 | 不等于计费确认 |
| `usage_confirmed_attempts` | Usage 完整且已确认 | 不等于平台账单 |
| `uncertain_attempts` | reserved/uncertain/timeout/usage_missing/invalid/over_reserve | 需人工处理 |
| `blocked_attempts` | 本地拒绝、未发送 | 不产生网络流量 |

报告与验收证据必须保留这些区别，不得把预留次数写成实际平台计费。

---

## H. Token 估算策略及局限

- 算法标识：`utf8_bytes_div_3_safety_factor_v1`。
- 覆盖完整 `LLMRequest`：system/user/assistant 消息、tools、JSON Schema、其他字段。
- 输入估算：序列化后 UTF-8 字节数 / 3 × 1.25（向上取整）。
- 输出预留：平台 `max_tokens`（默认 4096 或测试 512）。
- 明确标注为估算，不是保守数学上界。

局限：

- 不是 `qwen3.7-plus` Tokenizer；
- 不覆盖平台消息模板、特殊 Token、隐藏推理 Token、供应商额外注入；
- 字节比例可能低估；
- `max_tokens` 是否覆盖全部可计费生成 Token 未证明；
- 因此 **TOKEN_HARD_CAP_NOT_PROVEN**。

用户可选方案：

- A：可证明的更保守字节上界（可能减少场景）；
- B：取得平台可靠 Token 计数证据；
- C：书面批准带安全余量的估算预算。

未获批准前，账本默认 `STRICT_UNPROVEN`；Launcher 真实模式 fail-closed。

---

## I. Usage 确认及不确定状态

| 情况 | 账本动作 | 后续 |
|---|---|---|
| 完整合法 Usage | 确认实际值，释放差额 | 继续（若其他预算允许） |
| Usage 缺失/null | `usage_missing`，停止批次，保留全额预留 | 后续拒绝 |
| 非法字段（负数/布尔/非整数） | Provider/账本拒绝，停止 | 后续拒绝 |
| total ≠ input+output | `usage_invalid`，停止 | 后续拒绝 |
| 只有 total | 接收 total；input/output 保留 None | 后续继续 |
| 只有 input/output | 推导 total | 后续继续 |
| 实际 > 预留 | `over_reserve`，停止 | 本次失败，后续拒绝 |
| 累计 > 名义预算 | `over_reserve`，停止 | 后续拒绝 |
| 重复确认相同 Usage | `already_confirmed`，不重复计数 | 允许 |
| 重复确认不同 Usage | 拒绝 | 停止 |

原则：未知 Usage 不退款；停止调用不能撤回已发生的平台计费。

---

## J. 重启继承与 fail-closed

- 账本文件与 `acceptance_batch_id` 固定；同一文件不能创建第二个 batch。
- 重启后通过 `open_existing` 读取 meta 与 attempts；剩余次数/Token 继续扣减。
- `reserved`/`sent`/`uncertain`/`usage_missing`/`usage_invalid`/`over_reserve`
  会阻止新预留与自动恢复。
- 文件损坏、无 meta、schema 不匹配、未知策略：拒绝打开/调用。
- 已停止批次：拒绝新预留。
- 删除账本文件不能“重置”正式 batch；新路径必须使用新的固定 batch_id 且属于新的
  授权范围（正式验收不得用新 batch 规避旧账本）。
- 进程在发送前/发送后/确认前退出：保守保留预留，重启后不自动继续。

---

## K. 隔离 Runtime 环境

设计（本轮只做 Launcher 门禁，不启动服务）：

| 项 | 设计 |
|---|---|
| PostgreSQL | 独立临时 `pgserver`，目录 `tf_e2e_pg_<E2E_RUN_ID>_*` |
| Alembic | 真实 `0003_runtime_domain` |
| Checkpoint | 真实官方 PostgreSQL Checkpointer |
| Runtime | 真实 Coordinator / Dispatcher / Graph / Tools / Finalization |
| 数据库 | 名称必须以 `tf_e2e_` 或 `tf_d3_` 开头 |
| Redis | 现有进程内最小 RESP 替身仅用于 readiness；**非真实 Redis 验收** |
| 端口 | 后端 `8102`、前端 `5275`；拒绝 8000/5173/8100/8101/5273/5274 |
| 用户 | 每次运行独立测试账号 |
| 环境文件 | `Settings(_env_file=None)`，不读取 `backend/.env` |
| 资源 | 继承 `E2E_RUN_ID`、manifest、realpath/junction 校验、定向清理 |
| 截图 | 仅 `docs/screenshots/04-d/04-d-3/`；拒绝 04-C/04-D-1/04-D-2 |

Launcher 默认 dry-run；真实模式必须同时满足第 M 节全部条件。

---

## L. 凭据管理

- 04-D-3-P 全部使用合成 Key（测试值），不读取真实凭据。
- 真实模式设计为仅从进程环境读取专用 `TF_D3_QWEN_API_KEY`；不读 `.env`、不写命令行。
- Launcher `public_dict()` 不输出 Key；只输出 `api_key_configured` 的布尔状态。
- Provider/Adapter 错误经 `redact_provider_error` 脱敏；测试断言 Key 不出现在异常与日志。
- 账本不存 Key/Authorization/正文。
- Playwright trace/截图在 W 阶段必须核对；本轮未生成真实截图。
- 历史 Qwen API Key 暴露事件仍未关闭；不得宣称已轮换。

---

## M. 真实模式准入门禁

`validate_environment(real_mode=True)` 必须全部满足：

1. 固定合法 `batch_id`；
2. 隔离数据库（`tf_e2e_`/`tf_d3_`）；
3. 隔离端口；
4. 模型 `qwen3.7-plus`；
5. 端点 `https://maas.qianwenaiapi.com/compatible-mode/v1`；
6. Chat Path `/chat/completions`；
7. 协议 `openai_compatible`；
8. Token 策略已明确授权（非 `STRICT_UNPROVEN`）；
9. `TF_D3_REAL_EXECUTION_AUTHORIZED=true`；
10. 专用 Key 已配置；
11. 账本存在、批次一致、无未解析 attempt、未停止；
12. 无未授权模型/URL/重定向。

本轮 `REAL_EXECUTION_AUTHORIZED=false`，`--real` 始终退出 2，不发起调用。

---

## N. T01-T20 测试结果及额外测试

全部测试不访问真实千问，使用真实 SQLite/事务、真实 Qwen Adapter、MockTransport、
本地 HTTP 服务与合成 Usage。完整后端回归 **703 passed** 已包含以下测试。

| 编号 | 测试 | 结果 |
|---|---|---|
| T01 | 正常预留、发送、Usage 确认 | `test_t01_reserve_send_confirm_and_usage` 通过 |
| T02 | 单任务第 7 次拒绝 | `test_t02_seventh_task_attempt_is_rejected_before_insert` 通过 |
| T03 | 整批第 31 次拒绝 | `test_t03_thirty_first_batch_attempt_is_rejected` 通过 |
| T04 | 单任务 Token 预留超限 | `test_t04_task_token_reservation_limit` 通过 |
| T05 | 整批 Token 预留超限 | `test_t05_batch_token_reservation_limit` 通过 |
| T06 | Provider 内部重试逐次计数 | `test_t06_provider_internal_retries_are_counted_per_http` 通过（3 次 HTTP） |
| T07 | 并发最后额度 | `test_t07_concurrent_last_attempt_reserves_exactly_one` 通过 |
| T08 | Usage 缺失阻止后续 | `test_t08_missing_usage_stops_later_calls` 通过 |
| T09 | 超时不退款/停止 | `test_t09_timeout_is_not_refunded_and_stops` 通过 |
| T10 | 重复确认幂等 | `test_t10_duplicate_confirm_is_idempotent` 通过 |
| T11 | 非法 Usage 停止 | `test_t11_inconsistent_usage_stops_batch` 通过 |
| T12 | 实际 Usage 超预留 | `test_t12_actual_usage_over_reservation_stops` 通过 |
| T13 | 重启继承/新 batch 拒绝 | `test_t13_restart_inherits_budget_and_rejects_new_batch` 通过 |
| T14 | 账本损坏 fail-closed | `test_t14_corrupt_ledger_fails_closed` 通过 |
| T15 | 未确认 attempt 阻止继续 | `test_t15_unresolved_attempt_blocks_resume` 通过 |
| T16 | 预算拒绝不发送 HTTP | `test_t16_task_budget_rejection_sends_no_http` 通过 |
| T17 | 日志/异常脱敏 | `test_t17_provider_error_does_not_expose_api_key` 通过 |
| T18 | 模型/URL/重定向拒绝 | `test_request_model_outside_allowlist...`、`test_url_mismatch...`、`test_redirect_is_not_followed` 通过 |
| T19 | 独立环境与真实模式门禁 | `test_t19_dry_run_environment_and_gate_rejections`、`test_strict_and_unresolved_ledgers_block_real_mode` 通过 |
| T20 | 截图与资源所有权 | `test_t20_resource_ownership_and_screenshot_guard` 通过 |

额外测试：

- `test_unregistered_transport_request_is_rejected`
- `test_same_reservation_cannot_send_twice`
- `test_switching_task_or_run_does_not_reset_batch_budget`
- `test_usage_missing_keeps_reservation_and_stops`
- `test_local_http_service_counts_real_socket_send`（真实本地 HTTP 服务）
- `test_estimator_covers_complete_request_and_is_labelled`
- 未授权估算策略在 `test_t19...` 中断言

测试总数：**40 passed**（`tests/acceptance_04d3`；30 项 T01-T20 预算专项 +
5 项 P-FR-02 真实 Runtime 联合 + 5 项 P-FR-01 Launcher 编排与凭据门禁，46.49s）。

---

## O. Q1-Q6 准备情况

| 场景 | 准备内容 | 状态 |
|---|---|---|
| Q1 基础计算 | objective、calculator、5187 检查 | 已配置，未执行 |
| Q2 多步骤 | 两步依赖 objective；允许更简单合法方案 | 已配置，未执行 |
| Q3 多工具 | calculator + Asia/Shanghai 时间 | 已配置，未执行 |
| Q6 Conversation | 合并 Q1/Q3，0 额外调用 | 已配置，未执行 |
| Q4 重规划 | 可选；不注入非法响应 | 已配置，未执行 |
| Q5 无工具推理 | 可选；记录 reasoning 能力边界 | 已配置，未执行 |

计划预算：**13 次 HTTP / 35,000 Token 估算**；保留 **17 次 / 25,000** 余量。
计划不等于保证；所有实际尝试仍受统一账本控制。

---

## P. 完整回归门禁

| 命令 | 实际结果 |
|---|---|
| `uv run pytest -q` | **703 passed, 7 warnings in 251.72s**，exit 0 |
| `uv run ruff check app tests migrations scripts` | All checks passed |
| `uv run ruff format --check app tests migrations scripts` | **221 files** already formatted |
| `uv run mypy app` | **123 source files**，no issues |
| `uv lock --check` | **102 packages** |
| `uv run alembic heads` | `0003_runtime_domain (head)` |
| `git diff --check` | 通过（无输出） |

警告均为既有环境警告：Windows GBK 解码 pgserver 子进程输出（3 个测试）与
`websockets.legacy` DeprecationWarning（2 个测试）；无新失败。pytest 汇总后 pgserver
仍打印 `ValueError: I/O operation on closed file`，发生在汇总之后，未掩盖失败。

前端未修改：历史 Vitest **246**、Playwright **34**、type-check/lint/format/build 结果
保留；**本轮未重新运行前端测试**。

---

## Q. 历史截图及资源安全

| 检查 | 结果 |
|---|---|
| 04-C / 04-D-1 / 04-D-2 截图 | 未修改 |
| 04-D-3 截图 | 未生成（W 阶段） |
| 截图路径守卫 | 只允许 `docs/screenshots/04-d/04-d-3`，拒绝历史目录 |
| `E2E_RUN_ID` | 资源目录必须直接位于临时根，名称前缀匹配 |
| symlink/junction | `resolve()` + 直接父目录校验 |
| 清理 | 只删除本 run 精确目录；不扫描、不批删 |
| `tf_pg_bbf0qdov` | 未删除 |
| 临时资源 | 测试后无 `tf_e2e_pg_*` 残留 |
| 真实截图/凭据 | 无 |

---

## R. 未解决问题

| 编号 | 问题 | 状态 |
|---|---|---|
| R-1 | Token 硬上限未证明 | **TOKEN_HARD_CAP_NOT_PROVEN**；用户已批准方案 C（估算+安全余量），但估算不构成硬上限 |
| R-2 | 真实 Qwen 未调用 | 0 次；W 未授权 |
| R-3 | ~~真实模式 Launcher 未实现实际服务启动~~ | **已解决**（P-FR-01）：真实 pgserver/Alembic/Checkpoint/Uvicorn/本地 HTTP 已实际启动并清理 |
| R-4 | ~~真实 RunBudgetGuard 组合未在新增测试中使用真实 DB~~ | **已解决**（P-FR-02）：真实 PostgreSQL/Checkpoint/RunBudgetGuard 联合验证，无兼容替身 |
| R-5 | Q5 无独立模型推理节点 | 能力边界；P 仅准备场景 |
| R-6 | 历史 Qwen Key 事件未关闭 | 不得宣称已轮换 |
| R-7 | 本地 HTTP 测试不是千问平台 | 仅验证发送边界；不得当作真实模型验收 |
| R-8 | 前端服务与截图未在 P-FR-01 实际执行 | Launcher 已实现 Vite 启动；W 前需在真实装配中验证 |

---

## S. 04-D-3-W 准入检查

| 门禁 | 状态 |
|---|---|
| A. P 无外部调用测试通过 | **通过**（40 项） |
| B. 全部实际 HTTP 受包装控制 | **通过**（P-FR-02 真实 Transport + 本地 HTTP 计数一致） |
| C. 单任务/整批次数可强制 | **通过**（6/30；真实 RunBudgetGuard 联合验证） |
| D. Token 保守上界或替代方案批准 | **方案 C 已批准；硬上限 NOT_PROVEN** |
| E. Usage 缺失/不确定阻止后续 | **通过**（真实 Runtime 集成场景） |
| F. 独立 DB/用户隔离 | **通过（本地）**；W 前仍需真实装配复核 |
| G. 凭据注入/日志脱敏 | **设计+合成测试通过**；真实 Key 注入未执行 |
| H. 不影响业务服务 | **通过（本地）**（动态端口；未触碰 8000/5173） |
| I. 用户明确授权真实调用 | **未授权（false）** |

W 仍被 I 阻塞；D 已按用户决策以方案 C 通过，但估算不构成严格 Token 上限。

---

## T. 最终结论

**PREPARED — 04-D-3-P 准备完成并通过最终准入收口，等待用户审查。**

- 独立预算包装层、SQLite 账本、Transport 审计、隔离启动器门禁、P-FR-01 Launcher
  实际编排与 P-FR-02 真实预算联合验收已完成。
- 无外部调用测试 **40 passed**（30 + P-FR-02 5 + P-FR-01 5）。
- 完整后端回归 **703 passed**（7 warnings，251.72s）；Ruff **221 files**；mypy 123；
  lock 102；Alembic `0003_runtime_domain`。
- Token 方案 C 已获用户批准；实际口径仍为 **TOKEN_HARD_CAP_NOT_PROVEN**。
- 未修改生产代码、公开 API、Schema、Migration、依赖、ADR 或 `.env`；未执行 Git 写操作。
- 真实 Qwen 调用 **0**；**REAL_EXECUTION_AUTHORIZED=false**；未进入 04-D-3-W；
  未标记 CLOSED。

必须单独记录：

- **TOKEN_HARD_CAP_NOT_PROVEN**
- **REAL_EXECUTION_AUTHORIZED=false**

即使全部准入测试通过，也必须停止并等待用户单独授权真实 Qwen 调用；不得自动进入
04-D-3-W。W 启动前仍需按 U.3 以不回显方式注入凭据，并完成前端装配与真实网络路径
复核。

---

## U. 最终准入收口记录（P-FR-01 / P-FR-02）

### U.0 用户决策与冻结配置

用户已明确批准 **Token 预算方案 C：带安全余量的估算预算**，凭据采用运行时安全输入
且不回显；本次仍不授权真实 Qwen 调用。

| 配置 | 值 |
|---|---|
| TOKEN_POLICY | `ESTIMATED_AUTHORIZED` |
| TOKEN_HARD_CAP | **TOKEN_HARD_CAP_NOT_PROVEN** |
| REAL_EXECUTION_AUTHORIZED | **false** |
| 整批 HTTP 尝试硬上限 | 30 |
| 单任务 HTTP 尝试硬上限 | 6 |
| 整批 Token 名义预算 | 60,000 |
| 单任务 Token 名义预算 | 20,000 |
| 计划 Token 用量 | 35,000 |
| Token 安全余量 | 25,000 |
| 正式验收 Provider max_retries | 0 |

用户接受估算预算无法保证实际 Token 严格不超限，但仍要求调用前预留、Usage 确认与
异常停止。`token_policy_authorized=true` 仅表示批准方案 C，不等于批准真实调用。

### U.1 P-FR-01 Launcher 实际运行证据

测试：`test_pfr01_launcher_starts_real_stack_and_cleans_up`（通过）。

实际启动组件：

- 真实临时 PostgreSQL（pgserver，`tf_e2e_pg_<run_id>_*`）。
- 真实 Alembic `upgrade head`（`0003_runtime_domain`）。
- 真实官方 Checkpoint CLI `setup`。
- 进程内最小 RESP 替身（**仅 readiness PING，不是真实 Redis 验收**）。
- 真实 `QwenProvider` + 真实 `OpenAICompatibleProtocolAdapter`，指向本地受控 HTTP
  服务（非千问）。
- `AcceptanceBudgetedProvider` + `AuditedTransport` + 真实 SQLite 账本。
- 真实 `GraphExecutionHandler`、`RuntimeComponents`、`create_app`、Uvicorn。
- 真实 `/health/ready` 返回 200 后才执行场景。

实际结果：

| 证据 | 值 |
|---|---|
| Q1 smoke Task | `completed` |
| final_answer | 非空且包含 `5187` |
| 本地 HTTP 服务实际请求数 | **2** |
| Transport 记录数 | **2** |
| SQLite reserved / confirmed | **2 / 2** |
| Task 步骤 | 1 个 `completed` |
| 端口 | 动态空闲端口（避开 8000/5173/8100/8101/5273/5274） |
| 清理 | 数据目录删除、manifest 删除、端口释放 |
| 启动失败清理 | `test_pfr01_start_failure_cleans_owned_resources` 通过；失败后本 run 目录被删除 |
| 占用端口 | `test_pfr01_refuses_occupied_port` 通过；不终止占用者 |
| 凭据门禁 | 本地端点固定合成 Key；非本地端点缺 `TF_D3_QWEN_API_KEY` 或未授权时启动前 fail-closed；本地端点忽略环境 Key（2 项测试通过） |

前端启动方法已实现（`_start_frontend`，Vite 5275，`VITE_API_PROXY_TARGET` 指向
8102），但本轮 P-FR-01 只执行后端 smoke；前端未实际启动，未生成截图。

Q1-Q6 调度：`run_scenario_plan()` 按 `SCENARIOS` 顺序创建真实 Task；Q6 作为 Q1/Q3
的验证步骤不单独建 Task；首个非 completed 即停止。P-FR-01 实际只执行 Q1 smoke。

### U.2 P-FR-02 真实预算联合证据

测试文件：`backend/tests/acceptance_04d3/test_runtime_integration.py`。

全部使用：真实 PostgreSQL、真实 Checkpoint、真实 Graph/RunBudgetGuard、真实
`AcceptanceBudgetedProvider`、真实 SQLite 账本、真实 Qwen Adapter、真实
`AuditedTransport`、本地受控 HTTP 服务。**无兼容 AttemptGuard 替身。**

| 场景 | 本地 HTTP | Transport | 账本 reserved | 账本 confirmed | Run 预算事件 | 终态 |
|---|---|---|---|---|---|---|
| 正常任务 A | 2 | 2 | 2 | 2 | 2 | Task/Run completed；final_answer 含 5187 |
| 内部重试 C | 3（1×429 + 2×成功） | 3 | 3 | 2 | 3 | verified |
| 独立预算拒绝 D | **1** | 1 | 1 | 0 | 1 | Task failed；第二次尝试未发送；replan_count=0 |
| Usage 缺失 E | **1** | 1 | 1 | 0 | 1 | Task failed；批次 stopped；verifier 未调用 |
| 重新打开账本 J | — | — | 2 | 2 | 2 | 计数与剩余 28 不变 |

计数解释：

- 正常任务有 2 次逻辑 Provider 调用（planner + verifier），各 1 次 HTTP，因此
  Run 级 `llm_attempt_reserved`、批级账本、Transport、本地服务计数均为 2。
- 内部重试场景第 1 次 HTTP 返回 429：Run 级与批级都记 1 次失败尝试，随后重试成功，
  再调用 verifier；因此三处计数均为 3，但 Usage 确认只有 2 次。
- 独立预算拒绝发生在第二次 `before_attempt`：本地服务只看到 1 次 HTTP；Run 预算
  事件也只有 1 次；账本 1 次；未产生第二次出站。
- 本地服务请求计数是独立交叉验证，不等同千问平台接收数或平台账单。
- `reserved_attempts` 包含未发送的保守预留；本轮拒绝场景没有新增预留。

终态收敛：正常场景由 `FinalizationService` 在 Graph 外提交 completed；拒绝与
Usage 缺失场景提交 failed，`final_answer=None`，未触发重规划或无限重试。

### U.3 凭据注入操作说明（W 使用，本轮未执行）

本轮只使用合成 Key，并新增门禁：本地端点固定使用合成 Key；非本地端点必须同时满足
`real_execution_authorized=True`、账本 `assert_real_execution_allowed()` 通过、
且 `TF_D3_QWEN_API_KEY` 已由安全输入注入，否则 fail-closed。Key 不进入命令行参数、
日志、SQLite、报告或截图。

W 正式运行操作顺序：

```powershell
# 1. 交互式安全输入，不回显
$secure = Read-Host -AsSecureString "TF_D3_QWEN_API_KEY"
$env:TF_D3_QWEN_API_KEY = [Runtime.InteropServices.Marshal]::PtrToStringBSTR(
  [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
)
# 2. 固定批次/账本/运行标识；仅在用户单独批准后设置
$env:TF_D3_BATCH_ID = "d3w-2026-12-01"
$env:TF_D3_LEDGER_PATH = "D:\acceptance\04d3\d3w.sqlite"
$env:E2E_RUN_ID = "d3w-2026-12-01-01"
# 3. 先 dry-run（不读取 backend/.env、不调用 Qwen）
cd backend
uv run python -m scripts.acceptance_04d3.launcher --dry-run
```

W 实际启动命令（本轮不执行；需用户批准后由操作者运行）。当前 `launcher --real`
仍按设计返回 2，W 授权批次需先接通真实入口；以下为隔离编排的直接入口：

```powershell
cd backend
@'
import asyncio
import os
from pathlib import Path

from scripts.acceptance_04d3 import (
    ESTIMATED_AUTHORIZED,
    AcceptanceLedger,
    make_policy,
)
from scripts.acceptance_04d3.isolation import (
    run_scenario_plan,
    start_isolated_services,
)

batch_id = os.environ["TF_D3_BATCH_ID"]
ledger_path = Path(os.environ["TF_D3_LEDGER_PATH"])
if ledger_path.exists():
    AcceptanceLedger.open_existing(ledger_path, batch_id).close()
else:
    AcceptanceLedger.initialize(
        ledger_path,
        make_policy(batch_id, token_policy=ESTIMATED_AUTHORIZED, authorized=True),
    ).close()

services = start_isolated_services(
    run_id=os.environ["E2E_RUN_ID"],
    batch_id=batch_id,
    provider_base_url="https://maas.qianwenaiapi.com/compatible-mode/v1/chat/completions",
    backend_port=8102,
    web_port=5275,
    ledger_path=ledger_path,
    start_frontend=True,
    real_execution_authorized=True,
)
try:
    print(asyncio.run(run_scenario_plan("http://127.0.0.1:8102", ["Q1", "Q2", "Q3"])))
finally:
    services.stop()
'@ | uv run python -
```

Key 仅存在于 `TF_D3_QWEN_API_KEY` 进程环境，由 `resolve_provider_key()` 读取后立即封装
为 `SecretStr`；非本地端点缺少该变量时在启动阶段失败，不会发出 HTTP。

### U.4 04-D-3-W 准入逐项核对

| 门禁 | 状态 | 证据 |
|---|---|---|
| A. P 无外部调用测试 | **通过** | 40 项 |
| B. 全部 HTTP 受包装控制 | **通过** | Runtime + Transport + 本地服务三处计数一致 |
| C. 单任务/整批次数 | **通过** | 6/30 账本拒绝测试；真实 Run 预算事件一致 |
| D. Token 上界或替代方案 | **方案 C 已批准；NOT_PROVEN** | 用户接受估算限制 |
| E. Usage 缺失停止 | **通过** | Runtime 集成场景 |
| F. 独立 DB/用户 | **通过（本地）** | 真实 pgserver + 唯一账号 |
| G. 凭据/日志 | **设计+合成测试通过** | 无真实 Key；getpass 方案已定义 |
| H. 不影响业务服务 | **通过（本地）** | 动态隔离端口；未触碰 8000/5173 |
| I. 用户真实调用授权 | **false** | 未授权 |

### U.5 收口结论

- **PREPARED**：P-FR-01 编排与 P-FR-02 真实预算联合验证完成。
- **TOKEN_HARD_CAP_NOT_PROVEN**。
- **REAL_EXECUTION_AUTHORIZED=false**。
- 真实 Qwen 调用次数：**0**。
- 04-D-3-W 仍被用户真实调用授权（I）阻塞；方案 C 已批准但估算不构成硬上限。

---

**报告结束。**