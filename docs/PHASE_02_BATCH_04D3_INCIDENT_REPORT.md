# TaskForge AI — Phase 02 / Batch 04-D-3-W 事故与恢复报告

| 项目 | 值 |
|---|---|
| 批次 | `d3w-2026-12-01` |
| 首次运行 | `d3w-2026-12-01-01`（401） |
| 第二次运行 | `d3w-2026-12-01-02`（401） |
| 恢复运行 | `d3w-2026-12-01-03`（200，核心场景通过） |
| 真实账本 | `D:\TaskForgeAcceptance\04d3\d3w.sqlite` |
| 当前账本状态 | `open` |
| 当前结论 | **核心场景 PASS；04-D-3-W 待最终验收收口，未 CLOSED** |

> 本文保留首次事故与两次恢复过程，不删除 BLOCKED 历史。运行 01/02 两次 401 期间
> （2026-11-30 19:30–20:21，北京时间）批次状态为 **BLOCKED**；运行 03 使用新
> Standard API Key 成功后，核心场景转为 PASS。不包含任何真实 API Key、
> Authorization Header 或 `.env` 内容。

## A. 完整真实运行记录

### A.1 运行 01 — 首次 401

| 项目 | 值 |
|---|---|
| 运行 | `d3w-2026-12-01-01` |
| Q1 Task | `de35b0ee-8174-485f-a98d-02295d756375` |
| Q1 Run | `d8b2863d-12cf-4067-ab86-80147bf6d73a` |
| 结果 | Task `failed`，`execution_blocked`，`replan_count=0` |
| HTTP | `POST .../chat/completions` → **401** |
| Q6 | PARTIAL |
| Q2 / Q3 | 未执行 |

### A.2 运行 02 — 第二次 401

| 项目 | 值 |
|---|---|
| 运行 | `d3w-2026-12-01-02` |
| Q1 Task | `c4200c11-8ce9-4db7-a2b6-5352a46e9dfb` |
| Q1 Run | `e49036bf-ec99-48ac-9a59-523a05a3d1a1` |
| 结果 | Task `failed`，`execution_blocked`，`replan_count=0` |
| HTTP | **401** |
| Q6 | PARTIAL |
| Q2 / Q3 | 未执行 |

第二次 401 发生在用户创建 Standard API Key 之前；其后账本再次进入 `stopped`，并通过
第二次显式恢复继续。

### A.3 运行 03 — 恢复成功

| 场景 | Task | Run | 状态 | replan_count | Prompt / Completion / Total |
|---|---|---|---|---|---|
| Q1 | `bb25926d-532c-4ffc-aa10-1d288862cb52` | `e7ce7216-1586-4878-91bc-fba24d815f4d` | `completed` | 0 | 2,079 / 665 / **2,744** |
| Q2 | `6954226a-9b5f-471f-afe2-865b2cbf2cbf` | `039dd5db-a89c-4ca3-8dc6-af5a5c22da63` | `completed` | 0 | 2,804 / 857 / **3,661** |
| Q3 | `e5b6d64b-4e48-4915-abd9-87ee663093b3` | `5b2b1730-2689-4707-a4fc-2c47cb7efa09` | `completed` | 0 | 2,943 / 916 / **3,859** |
| Q6 | 复用 Q1 Task | — | `PASS` | — | 0 额外模型调用 |

运行 03 的真实 HTTP 响应均为 **200 OK**，Provider 为 Qwen，端点为
`https://maas.qianwenaiapi.com/compatible-mode/v1/chat/completions`。
Q1–Q3 全部完成，Q6 的 USER/Assistant Message 校验通过。

## B. 401 认证链路与恢复结论

逐段核对链路：

`getpass` → 进程内 `TF_D3_QWEN_API_KEY` → `resolve_provider_key()` →
`SecretStr` → `Settings` → `build_provider()` → `QwenProvider` →
`OpenAICompatibleProtocolAdapter.build_headers()` → `Bearer <key>` → `AuditedTransport`。

代码事实：

- 非本地端点必须显式授权并使用安全输入的非空 Key；本地端点固定使用合成 Key。
- `Settings(_env_file=None, qwen_api_key=SecretStr(...))` 显式传值，不读取
  `backend/.env`。
- Adapter 只拼接一次 `Bearer `；Transport 不重建 Header。
- 端点与模型仍为历史确认值，未被验收配置覆盖。

新增本地非本地判定端点测试（`127.0.0.2`）证明合成 Key 精确进入真实 Provider，
Authorization 精确匹配，未误用合成 Key、未重复拼接、未被 Transport 丢弃。

结论：

- **401 根因仍未最终确认，`AUTHENTICATION_CAUSE_NOT_CONFIRMED`。**
- 不能武断归因于旧 Key；也不能从 401 推断用户输入错误。
- 用户新创建的 **Standard API Key 已通过真实 HTTP 200 验证**，Q1–Q3 全部完成。
- 旧 Key 是否失效、权限是否不同，仍属于用户侧凭据事实，不在本报告断言范围。
- 历史 Qwen Key 暴露事件仍未关闭。

## C. 异步资源关闭修复

首次事故暴露的验收包装层缺陷：

1. Checkpoint 在主线程的临时事件循环中 `start()`，Uvicorn 在另一线程/循环中使用。
2. `stop()` 在 Uvicorn 循环关闭后，用新的 `asyncio.run()` 关闭 Provider、httpx、
   Checkpoint、Database。

修复：

- Checkpoint 启动、Uvicorn 服务、Provider/httpx/Checkpoint/Database 关闭全部在
  Uvicorn 线程的同一事件循环内完成。
- `stop()` 只负责 `should_exit`、线程 join、前端/Redis/PG 替身清理与本 run 目录
  删除，不再跨循环关闭异步资源。
- `stop()` 幂等；启动失败清理仅在线程未启动时关闭异步资源。
- 线程 15 秒未退出时明确报错，不伪装清理成功。

回归覆盖正常任务、401 失败、启动失败、重复清理、真实 DB 使用后关闭、Uvicorn 线程
退出；全量测试不再出现 `Future attached to a different loop` 或
`Event loop is closed`。运行 03 在修复后的装配中完成。

## D. HTTP 响应计量修复

旧 `responses_received` 只统计成功解析且带 Usage 的响应，导致首次 401 已收到 HTTP
响应却显示 0。

修复后：

- **`http_responses_received`** 统计所有 `http_status IS NOT NULL` 的尝试，401/429/5xx/
  3xx 均计入。
- `usage_confirmed_attempts` 只统计成功确认 Usage 的尝试。
- 运行 03 evidence 显示 8 次 HTTP 响应、6 次 Usage 确认，与 8 条 attempts 完全一致：
  2 条 401 failed + 6 条 200 confirmed。

## E. 实际修改文件

- `backend/scripts/acceptance_04d3/isolation.py`
- `backend/scripts/acceptance_04d3/ledger.py`
- `backend/scripts/acceptance_04d3/run_real.py`
- `backend/scripts/acceptance_04d3/local_qwen.py`
- `backend/tests/acceptance_04d3/test_ledger.py`
- `backend/tests/acceptance_04d3/test_runtime_integration.py`
- `backend/tests/acceptance_04d3/test_launcher_orchestration.py`
- `backend/tests/acceptance_04d3/test_run_real.py`
- `docs/PHASE_02_BATCH_04D3_INCIDENT_REPORT.md`
- `docs/PHASE_02_BATCH_04D3_PREPARATION_REPORT.md`（状态同步）
- `AGENTS.md`

未修改 `backend/app`、`frontend/src`、公开 API、Schema、Migration、依赖、ADR、
`.env`、历史截图或真实 evidence。

## F. 本地回归结果

| 检查 | 结果 |
|---|---|
| 验收专项 | **58 passed** |
| 后端全量 | **721 passed, 9 warnings, 290.27s** |
| Ruff | **223 files** |
| mypy | **123 source files** |
| `uv lock --check` | 102 packages |
| Alembic head | `0003_runtime_domain` |
| 本轮真实 Qwen 新增调用 | **0** |

## G. 真实账本只读核对

使用 SQLite `mode=ro` 打开，未写回、未恢复、未退款：

| 字段 | 值 |
|---|---|
| batch_id | `d3w-2026-12-01` |
| batch_status | `open` |
| reserved_attempts | 8 |
| transport_started_attempts | 8 |
| http_responses_received | 8 |
| usage_confirmed_attempts | 6 |
| uncertain_attempts | 0 |
| blocked_attempts | 0 |
| batch_remaining_attempts | 22 |
| batch_remaining_tokens | 45,600 |
| unresolved_attempts | 0 |
| token_hard_cap_proven | false |

Attempts：

- 2 条 401 failed：各预留 2,068，`usage_status=not_applicable`。
- 6 条 200 confirmed：Q1 934 + 1,810；Q2 1,134 + 2,527；Q3 1,132 + 2,727。
- 已确认实际 Usage 合计 **10,264**。
- 2 条失败预留合计 **4,136**。
- 有效占用 14,400 = 60,000 − 45,600，三者一致。

首次 401 记录、第二次 401 记录、两条 recovery_log、运行 01/02/03 evidence 均保留；
未覆盖历史文件。Evidence 与 SQLite 二进制扫描未发现 `sk-`、`Bearer`、
`Authorization`、`TF_D3_QWEN_API_KEY` 或 `api_key` 模式；未输出任何凭据。

## H. 同批次恢复机制与真实验证

`AcceptanceLedger.resume_stopped()`：

- 只允许 `stopped` 批次。
- 必须完整确认 batch_id。
- 只允许 `provider_terminal_failure:` 原因。
- 存在未解决尝试、账本身份异常或其他安全停止原因时拒绝。
- 保留全部 attempts、预留、首次失败记录与剩余预算。
- 写入 `recovery_log` 审计行。

真实恢复记录：

| 序号 | 原停止原因 | 恢复前剩余 | 时间（UTC） |
|---|---|---|---|
| 1 | `provider_terminal_failure:authentication_error` | 29 次 / 57,932 | 2026-11-30T12:08:35Z |
| 2 | `provider_terminal_failure:authentication_error` | 28 次 / 55,864 | 2026-11-30T12:21:12Z |

运行 03 使用同一批次、同一账本、新 `run_id`，未使用 `--init-ledger`，未重置预算，
未覆盖 evidence。恢复机制已通过真实流程验证。

## I. 后续场景命令（不自动执行）

核心 Q1–Q3/Q6 已完成，**不得重复执行**。Q4/Q5 为可选探索，尚未执行，必须在用户
另行授权并核对剩余 22 次 / 45,600 Token 后，使用新的 `run_id` 单独启动：

```powershell
cd D:\Project\task-forge-ai\backend
uv run python -m scripts.acceptance_04d3.run_real `
  --batch-id d3w-2026-12-01 `
  --run-id d3w-2026-12-01-04 `
  --ledger 'D:\TaskForgeAcceptance\04d3\d3w.sqlite' `
  --scenarios Q4,Q5 `
  --start-frontend
```

不得使用 `--init-ledger`，不得恢复已 open 的批次，不得自动追加场景。

## J. 需要用户自行核实的事项

- Standard API Key 的长期有效期、配额与 `qwen3.7-plus` 权限。
- Q1–Q3 结果与千问平台账单是否一致；本地账本不是平台账单。
- 历史 Qwen Key 暴露事件仍未关闭，本次成功不表示旧 Key 已撤销。

## K. 结论

- **Q1：PASS**
- **Q2：PASS**
- **Q3：PASS**
- **Q6：PASS**
- **Q4 / Q5：NOT_EXECUTED**
- **04-D-3-W：核心场景通过，尚待最终验收收口，未 CLOSED**
- **04-D-4：未授权启动**
- 401 原因：**AUTHENTICATION_CAUSE_NOT_CONFIRMED**；新 Standard Key 已真实验证 200。
- 异步资源关闭：**已修复**。
- HTTP 响应计量：**已修复**。
- 同批次恢复：**已实现并通过真实恢复验证**。
- 真实账本：`open`，剩余 **22** 次 / **45,600** Token。
- `TOKEN_HARD_CAP_NOT_PROVEN`：方案 C 为估算预算，不是严格 Token 硬上限。
- 本轮真实 Qwen 新增调用：**0**。

完成后停止，等待用户人工验收；不得自动进入 04-D-4、不得执行 Q4/Q5、不得执行
Git 写操作。

## L. 后续：运行 05 与 04-D-3-R2-W 修复（2026-12-02）

本节只追加记录，不修改前文历史事实与账本口径。

- 后续运行 `d3w-2026-12-01-05` 执行 Q2 时，Task
  `f324b626-5803-4e21-a499-c1f8ad94f517` / Run
  `814cfe30-782d-429f-8d07-e43eef65380a` 失败：
  `failure_reason=planning_failed:invalid_plan_json`，`replan_count=0`，
  Run Token `643 / 512 / 1155`，无 Steps/ToolCalls/ToolResults。
- 直接失败：**`DIRECT_FAILURE_CONFIRMED`**（HTTP 200，但响应不是可解析 JSON）。
- 验收配置缺陷：**`ACCEPTANCE_CONFIGURATION_DEFECT_CONFIRMED`**（
  `qwen_max_output_tokens=512`，生产默认 4096，运行 05 completion=512）。
- 根因：**`ROOT_CAUSE_NOT_CONFIRMED`**（运行 05 未保留原始输出与 `finish_reason`；
  截断只是高置信度推断）。
- 04-D-3-R2-W 已把真实验收默认输出上限恢复为 4096，并补齐 Provider 诊断、Q2/Q3
  语义断言、确定性测试与 Q1 截图归档；本轮真实 Qwen 调用 **0**。
- 当前账本：`open`，11 次 attempts（9 confirmed / 2 failed），剩余
  **19 次 / 41,772 Token**。上文的 22 次 / 45,600 是运行 03 时的历史口径，不删除。
- Q4/Q5 仍为 **NOT_EXECUTED**；Q2/Q3 的 4096 真实验收仍等待单独授权。
- 详细证据、测试矩阵、截图 SHA-256 与下一次命令见
  `docs/PHASE_02_BATCH_04D3_INVALID_PLAN_REPAIR_REPORT.md`。
- 04-D-3-W **未 CLOSED**，04-D-4 **未启动**。