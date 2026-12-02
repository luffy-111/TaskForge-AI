# TaskForge AI — Phase 02 / 04-D-3 Provider Timeout 修复准备报告

| 项目 | 值 |
|---|---|
| 阶段 | 04-D-3-TR（Provider Timeout Repair Preparation） |
| 状态 | **REPAIR_PREPARED — WAITING FOR REAL EXECUTION AUTHORIZATION** |
| 本轮真实 Qwen 调用 | **0 次** |
| 04-D-3-W | **未 CLOSED** |
| 04-D-4 | **未启动、未授权** |
| Token 硬上限 | `TOKEN_HARD_CAP_NOT_PROVEN` |

> 本轮仅修改验收工具、诊断、Evidence 导出与对应测试；未修改生产代码、公开 API、
> Schema、Migration、依赖、ADR、`.env`、真实账本或历史 Evidence。

## A. Git 基线和工作区状态

| 项目 | 实际值 |
|---|---|
| 分支 | `main` |
| HEAD | `ad54cabe45e880e512fc20fdc30b10c1145451b1` |
| 开工工作区 | 17 个已修改文件、11 项未跟踪内容 |
| 与上一轮报告对比 | 一致 |
| 本轮 Git 写操作 | 无 |

开工时已存在前序 R2-W 交付物，本轮未回滚、未清理、未覆盖。新增文件：
`backend/tests/acceptance_04d3/test_timeout_repair.py` 与本报告。

## B. 修改文件清单

验收工具：

- `backend/scripts/acceptance_04d3/isolation.py`
- `backend/scripts/acceptance_04d3/transport.py`
- `backend/scripts/acceptance_04d3/diagnostics.py`
- `backend/scripts/acceptance_04d3/evidence.py`
- `backend/scripts/acceptance_04d3/run_real.py`
- `backend/scripts/acceptance_04d3/guard.py`

测试：

- `backend/tests/acceptance_04d3/test_run_real.py`
- `backend/tests/acceptance_04d3/test_launcher_orchestration.py`
- `backend/tests/acceptance_04d3/test_timeout_repair.py`（新增）

文档：

- `docs/PHASE_02_BATCH_04D3_TIMEOUT_REPAIR_REPORT.md`（本文件）
- `AGENTS.md`（仅阶段状态与交接信息）

`provider.py`、`support.py`、`test_provider.py`、`test_assertions.py` 已检查，本轮无
必要修改。未修改 `backend/app/**`、`frontend/**`、`policy.py`、`ledger.py`、
`local_qwen.py`、`scenarios.py`。

## C. 60 秒 Timeout 配置链路

验收常量（`isolation.py:61-64`）：

```python
REAL_QWEN_TIMEOUT_SECONDS = 60.0
REAL_QWEN_MAX_RETRIES = 0
```

| 环节 | 实际值/位置 |
|---|---|
| `start_isolated_services(..., qwen_timeout_seconds=60.0)` | `isolation.py:279-300` |
| `Settings(..., qwen_timeout_seconds=60.0)` | `isolation.py:379-383` |
| `Settings(..., qwen_max_retries=0)` | `isolation.py:380` |
| `httpx.AsyncClient(timeout=httpx.Timeout(60.0))` | `isolation.py:395-400` |
| `QwenProvider` 逐请求 timeout | `app/providers/qwen.py:144-150, 200-205` |
| Permit timeout = `min(60, Run 剩余 deadline)` | `app/agent/budget.py:387-397` |
| `run_real` 显式传递 | `run_real.py:302-310` |
| Preflight 输出 | `run_real.py:266-281` |
| `IsolatedServices.provider_timeout_seconds` | `isolation.py:474-482` |

Preflight 现在包含：

- `qwen_max_output_tokens: 4096`
- `qwen_timeout_seconds: 60.0`
- `qwen_max_retries: 0`

本地确定性测试可显式传入较小值（T02 使用 0.2 秒），不影响真实验收默认 60 秒。
`httpx.Timeout(60.0)` 是 connect/read/write/pool 各阶段各 60 秒，不是整个请求
总时限；Planner 300 秒与 Run 1800 秒未修改。

配置一致性由测试固定：

- `Settings.model_fields["qwen_timeout_seconds"].default == REAL_QWEN_TIMEOUT_SECONDS`
- `Settings.model_fields["qwen_max_retries"].default == 3`（生产默认保持不变）
- `start_isolated_services` 签名默认值 == 60.0
- 成功真实本地栈断言 `services.provider_timeout_seconds == 60.0`、
  `provider_max_retries == 0`
- T02 以 0.2 秒实际触发 ReadTimeout，证明 permit timeout 确实传入 HTTP。

## D. 原始异常保留机制

`ProviderDiagnostics` 新增并保持独立：

| 字段 | 说明 |
|---|---|
| `transport_error_class` | 传输层首次原始异常类型（ReadTimeout 等），只写一次 |
| `provider_error_class` | Provider 归一化后的类型（ProviderTimeoutError） |
| `timeout_phase` | `connect` / `read` / `write` / `pool` / null |
| `elapsed_ms` | `time.monotonic()` 计算的传输耗时 |
| `transport_started_at` | UTC ISO 8601 |
| `transport_finished_at` | UTC ISO 8601 |
| `classification` | Timeout 记录为 **`PROVIDER_TIMEOUT`** |

实现要点：

- `transport.py:63-104` 在发送前记录开始时间，异常/成功返回时记录结束时间与耗时；
- 异常路径先写账本（原始类型），再写诊断；
- `guard.py:151-154` 使用 `record_provider_failure()`，只设置
  `provider_error_class`，不再覆盖 `transport_error_class`；
- `diagnostics.py` 保留既有 `record_failure()` 以兼容历史测试；
- 不保存原始响应、请求体、Header、API Key 或环境变量。

## E. Evidence 新增字段

`Evidence` 顶层新增：

- `qwen_timeout_seconds`
- `qwen_max_retries`
- `attempts` 数组

`attempts` 仅导出白名单字段：

`attempt_id`、`status`、`error_class`、`uncertain_reason`、`input_reserve`、
`output_reserve`、`total_reserve`、`created_at`、`updated_at`、`elapsed_ms`、
`transport_error_class`、`provider_error_class`、`timeout_phase`。

实现位置：`evidence.py:260-333`。账本以 SQLite `mode=ro` 打开；通过本次进程诊断中的
attempt_id 精确选择记录，因为 `attempts.run_id` 保存的是执行 Run UUID，而不是
验收 `--run-id`。成功与失败 attempt 均导出；历史 Evidence 01–06 未修改。

## F. T01–T05 测试矩阵

| 编号 | 覆盖 | 测试 |
|---|---|---|
| T01 | MockTransport 四类超时分类、原始类型、elapsed、Usage 不增加、uncertain、无第二次 HTTP、无凭据 | `test_t01_mock_transport_timeout_classification`（4 参数） |
| T02 | LocalQwenServer 真实 socket ReadTimeout（0.2s 超时 / 1.0s 延迟）、单请求、ReadTimeout、phase=read、elapsed≥200ms、uncertain=1、批次 stopped、无 Q3、无 Usage | `test_t02_local_socket_read_timeout` |
| T03 | Planner 外层超时 → `planner_timeout`，非 ProviderTimeoutError，无 HTTP | `test_t03_planner_timeout_is_not_provider_timeout` |
| T04 | `max_retries=0` 一次 HTTP；`max_retries=1`（429）两次 HTTP、独立预留；超时 uncertain 阻止重试且不退款；Task/Batch attempt 上限不可绕过；output_reserve 始终 4096 | `test_t04_max_retries_zero_sends_one_http`、`test_t04_max_retries_one_sends_two_http_with_independent_reserves`、`test_t04_timeout_uncertain_blocks_retry_before_second_http`、`test_t04_retry_cannot_bypass_attempt_budget`（2 参数） |
| T05 | 默认 60/0/4096 一致性、签名默认值、请求 `max_tokens` 与预算 `output_reserve` 一致、成功 attempt elapsed | `test_t05_default_timeout_and_retry_constants_match_production`、`test_t05_request_max_tokens_matches_output_reserve` |

补充：

- `test_main_local_end_to_end_uses_hidden_input` 增加 preflight 60/0/4096、
  Evidence attempts（成功）与 attempt_id 关联断言；
- `test_pfr01_launcher_starts_real_stack_and_cleans_up` 增加默认 timeout 与
  max_retries 断言；
- 历史断言（Q2/Q3 语义、截断诊断、Markdown 围栏、PlanValidator、预算）全部保留。

## G. 专项测试结果

| 命令 | 结果 |
|---|---|
| `uv run pytest tests/acceptance_04d3/test_timeout_repair.py -q` | **13 passed**（20.22s） |

## H. 后端全量测试结果

| 命令 | 结果 |
|---|---|
| `uv run pytest tests/acceptance_04d3 -q` | **111 passed**（315.40s） |
| `uv run pytest -q` | **774 passed**（555.05s） |

开工基线：后端 761、验收 98；本轮新增 13 项，全部通过，无删除或跳过。

## I. Ruff / mypy / lock / Alembic / diff

| 检查 | 结果 | 退出码 |
|---|---|---|
| `uv run ruff check .` | All checks passed（229 files） | 0 |
| `uv run ruff format --check .` | 229 files already formatted | 0 |
| `uv run mypy app` | Success，123 source files | 0 |
| `uv lock --check` | Resolved 102 packages | 0 |
| `uv run alembic heads` | `0003_runtime_domain (head)` | 0 |
| `git diff --check` | 通过（仅 LF/CRLF 提示） | 0 |

说明：上述结果为最终修改完成后的串行执行结果。

## J. 真实 Qwen 调用次数

**0 次。** 全部测试使用 MockTransport、本地受控 HTTP、临时 SQLite 账本与临时隔离
PostgreSQL；未连接真实千问平台，未读取 `.env` 或 API Key。

## K. 真实账本和历史 Evidence 保护核验

真实账本：

- 路径：`D:\TaskForgeAcceptance\04d3\d3w.sqlite`
- 收尾 SHA-256：`8CEDAB6408B8A36D856A729A0D43235ED1125635E3F6D23F0D64E7CC47F19EAA`
- LastWriteTime：`2026-12-02T18:45:04.7709944+08:00`（与 Run 06 停止时刻一致）
- 本轮仅以 `mode=ro` 读取；未写入，未 resume，未清除 uncertain。

Evidence：

| 文件 | SHA-256 |
|---|---|
| 01 | `EEF2ACE5E7D3C18BD91D183BBB1513F7DD8B95CB1ACB72FF2BA652EFB01C0E84` |
| 02 | `BF43E65EAF0BDB5B8C08EEEADC96324BC9DDD03717191BDB4E44B2CD20D5E4B1` |
| 03 | `039329D1AA439798F704C661F4754A761816C7E63976C37F35FD061C99D95A16` |
| 04 | `2D95908E6F2DE0347EDAD025A4E7F9A8E33150E7205EBB7272C0382986432ACC` |
| 05 | `3DED0294B98EAB09002320E41BAE123AB7189286A5711017528E14F55B83A8E2` |
| 06 | `BD8A4DEFFA4EED93011F6ED3B037EAE07945B801CB38E08717A8FB362D468FFE` |

01–05 与上一轮审查记录完全一致；06 未修改（仅读取）。

其他：

- 生产代码 / 公开 API / Schema / Migration / 依赖 / ADR：`git status` 为空；
- `.env`：未读取、未修改；
- 历史截图：未修改；
- 测试临时 `tf_e2e_pg_*` 目录：收尾检查为空；
- 未执行任何 Git 写操作。

## L. 未解决问题和风险

1. **真实 60 秒效果未验证**：本轮 0 次真实调用；60 秒是否足够完成 4096 非流式响应
   仍未知。
2. **生产错误分类仍掩盖超时**：`max_retries=0` 时 `RetryBudgetExhaustedError` 仍会
   把 `provider_timeout` 包装为 `retry_budget_exhausted`；本轮未修改生产代码。
3. **历史 Evidence 无法追溯**：01–06 缺少 `attempts`、`transport_error_class`、
   `timeout_phase`、`elapsed_ms`；本轮不修改历史文件。
4. **账本处于 stopped + uncertain=1**：不能自动 resume；是否人工处理或新开批次需
   用户决定。
5. **phase 映射依赖 httpx 异常类型**：Connect/Read/Write/Pool 为代码映射；其他网络
   异常记为 unknown。T01 使用 MockTransport，不是真实网络故障注入。
6. **T02 使用 0.2 秒人工超时**：验证了链路与诊断，不代表真实平台延迟。
7. **硬上限仍为 `TOKEN_HARD_CAP_NOT_PROVEN`**；方案 C 仍是估算预算。
8. **Q4/Q5 仍 NOT_EXECUTED**；Q6 仍仅 API 级 PASS。
9. **历史 Qwen Key 暴露事件仍未关闭**；本轮不宣称已轮换。
10. **60 秒 × 内部重试的边界**：本轮验收保持 `max_retries=0`；生产默认 3 次重试
    的最坏退避推演未在真实环境验证。

## M. 下一阶段交接建议

1. 用户审核本报告及代码差异。
2. 单独授权一次真实 Q2/Q3 验收；不得使用 `--init-ledger` 或 `--resume-stopped`。
   由于当前批次已 `stopped` 且存在 unresolved attempt，需先由用户决定账本处理方式
   （本轮不处理）。
3. 建议命令（仅在授权与账本状态明确后执行）：

```powershell
cd D:\Project\task-forge-ai\backend
uv run python -m scripts.acceptance_04d3.run_real `
  --batch-id d3w-2026-12-01 `
  --run-id d3w-2026-12-01-07 `
  --ledger 'D:\TaskForgeAcceptance\04d3\d3w.sqlite' `
  --scenarios Q2,Q3
```

4. 真实验收必须核对：
   - preflight `qwen_timeout_seconds=60.0`、`qwen_max_retries=0`、
     `qwen_max_output_tokens=4096`；
   - 若再次超时，Evidence 的 `attempts`、`provider_diagnostics` 必须包含原始
     `transport_error_class`、`timeout_phase`、`elapsed_ms`；
   - 账本 `reserved`、`transport_started`、`http_responses`、`uncertain`、
     `usage_confirmed` 自洽；
   - 失败时批次 stopped，不自动重试、不创建后续场景。
5. 不得自动进入 04-D-4，不得自动调用真实 Qwen。

## 结论

**REPAIR_PREPARED — WAITING FOR REAL EXECUTION AUTHORIZATION**

- 本轮真实 Qwen 调用：**0**
- `TOKEN_HARD_CAP_NOT_PROVEN` 仍成立
- 真实账本未修改
- 历史 Evidence 未修改
- 生产代码未修改
- 未执行 Git 写操作
- 04-D-3-W 未 CLOSED
- 04-D-4 未启动