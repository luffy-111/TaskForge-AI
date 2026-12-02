# TaskForge AI — Phase 02 / 04-D-3-R2-W INVALID_PLAN 成组根因修复报告

| 项目 | 值 |
|---|---|
| 阶段 | 04-D-3-R2-W |
| 状态 | **REPAIR_PREPARED — WAITING FOR REAL EXECUTION AUTHORIZATION** |
| 本轮真实 Qwen 调用 | **0 次** |
| 04-D-3-W | **未 CLOSED** |
| 04-D-4 | **未启动、未授权** |
| Token 硬上限 | `TOKEN_HARD_CAP_NOT_PROVEN` |

> 本报告描述真实验收层（`backend/scripts/acceptance_04d3/**` 与其测试）的缺陷修复与
> 证据补齐，不修改生产代码、生产 Planner JSON 契约、公开 API、Schema、Migration、
> 依赖、ADR、`.env`、历史 Evidence、真实账本或历史截图。

## A. Git 基线（开工指纹）

| 项目 | 实际值 |
|---|---|
| 分支 | `main` |
| HEAD | `ad54cabe45e880e512fc20fdc30b10c1145451b1` |
| 开工时已修改文件 | 15 个 |
| 开工时未跟踪文件/目录 | 10 个（含 3 份 04-D-3 报告与 `docs/screenshots/04-d/04-d-3/`） |
| 本轮 Git 写操作 | 无（未 add / commit / push / reset / clean / restore / checkout） |

开工检查时工作区已包含前序 04-D-3 交付物（`assertions.py`、`diagnostics.py`、
`evidence.py`、`run_real.py` 及其测试、事件/浏览器准备报告与截图目录）。本轮完整保留
这些交付物，只在其上补齐缺陷修复、测试与文档，未回滚或覆盖用户既有修改。

> 与本轮任务书预估的“11 个已修改 / 7 个未跟踪”不同，实际为 15 个已修改 / 10 个
> 未跟踪；以实际工作区为准，未清理任何既有交付物。

## B. 真实失败事实与证据边界

### B.1 直接失败

运行 `d3w-2026-12-01-05` 的 Q2：

| 项目 | 值 |
|---|---|
| Task | `f324b626-5803-4e21-a499-c1f8ad94f517` |
| Run | `814cfe30-782d-429f-8d07-e43eef65380a` |
| Task/Run 终态 | `failed` / `failed` |
| failure_reason | `planning_failed:invalid_plan_json` |
| replan_count | 0 |
| Run token_usage | input 643 / output **512** / total **1155** |
| Steps / ToolCalls / ToolResults | 全部为空 |
| Evidence | `D:\TaskForgeAcceptance\04d3\evidence\d3w-2026-12-01-05.json` |

生产调用链事实（代码级）：

`Planner.plan()` → `Provider.chat_completion()` → `json.loads(response.content)`。
`app/agent/planner.py` 在 `json.loads` 抛错时抛出 `PlannerError("invalid_plan_json")`，
最终由 finalize 记录为 `planning_failed:invalid_plan_json`。消费端没有执行任何工具，
也没有进入 PlanValidator。

**结论：`DIRECT_FAILURE_CONFIRMED`**（真实调用返回 `HTTP 200`，但响应内容不是可解析
JSON，直接导致规划失败）。

### B.2 配置缺陷

真实验收装配在运行 05 时使用 `qwen_max_output_tokens=512`；生产 Settings 默认输出
上限为 **4096**。运行 05 的 `completion_tokens` 恰好为 **512**，等于验收装配上限。
运行 03 中同一 Q2 请求指纹（planner）在 4096 上限下返回 `completion_tokens=491` 并
成功。

**结论：`ACCEPTANCE_CONFIGURATION_DEFECT_CONFIRMED`**（验收装配使用 512 是已证实的
配置缺陷；不是生产默认值）。

### B.3 根因证据边界

运行 05 的 Evidence 生成于 Provider 诊断字段加入之前，**未保留原始模型输出、
`finish_reason`、内容哈希或平台 `request_id`**。因此：

- 512 次 completion 与 512 输出上限一致、以及与成功运行 491 的对比，构成
  **高置信度截断推断**；
- 但不能严格证明非法 JSON 的具体形态（是否被截断、截断位置、是否另有格式问题）；
- 运行 05 的 `finish_reason` 从未被记录，**不得事后补写**。

**结论：`ROOT_CAUSE_NOT_CONFIRMED`**。本报告不把截断推断写成已证实事实，也不修改
历史 Evidence 01–05 来“补证”。

## C. 修复范围

### C.1 输出上限

| 项目 | 修复后 |
|---|---|
| 验收常量 | `REAL_QWEN_MAX_OUTPUT_TOKENS = 4096`（`policy.py`） |
| `start_isolated_services()` | 默认使用 `REAL_QWEN_MAX_OUTPUT_TOKENS`；支持显式传入 |
| `run_real` | 显式传入 4096 |
| preflight | 输出实际 `qwen_max_output_tokens` |
| Provider HTTP `max_tokens` | 4096（与 preflight 一致） |
| `AttemptGuard.output_reserve` | 等于真实请求 `max_tokens`（4096） |
| 生产 Settings 默认值 | **未修改**（仍为 4096） |
| 本地低预算测试 | 可显式使用 512 |

一致性由测试固定：

- `Settings.model_fields["qwen_max_output_tokens"].default == REAL_QWEN_MAX_OUTPUT_TOKENS`；
- 真实本地栈中 `server.requests[*].max_tokens`、ledger `output_reserve`、preflight
  `qwen_max_output_tokens` 三者一致；
- 显式 512 的确定性测试保持有效。

不存在“降低预留以绕过预算门禁”的改动：`output_reserve` 始终等于真实请求上限。

### C.2 预算准入核对（4096）

真实账本既有 attempts 的 planner 输入预留约为 1,556–1,642 Token。按 4096 输出预留：

- Q2 planner：约 1,642 + 4,096 = 5,738；
- Q2 verifier：约 3,473 + 4,096 = 7,569；
- 单个 Q2（planner + verifier）最坏预留约 13.3k < 单任务 20,000；
- 当前批次剩余 41,772 Token / 19 次，Q2 + Q3 的最坏预留约 26–27k，可在剩余额度内；
- 实际结算使用平台 Usage，远低于预留。

以上为**当前估算预算下的准入判断**，不是执行保证；若真实 Usage 超预留或 Usage 缺失，
账本仍按既有规则 fail-closed 停止。不得把“预计 4 次/6 次请求”当作保证。

## D. Provider 诊断

新增验收级 `ProviderDiagnostics`，只记录受控元数据，不保存原始响应、请求/响应体、
Header、API Key 或环境变量内容。每次调用记录：

- `attempt_id`、`task_id`、`run_id`
- `request_fingerprint`
- `max_output_tokens` 与 `request_max_output_tokens`
- `stage`（`planner` / `replanner` / `semantic_verifier` / `unknown`）
- `http_status`
- `finish_reason`（缺失时为 `unknown`）
- `content_length`、`content_sha256`
- `request_id`
- Usage（input/output/total/usage_reported）
- `error_class`
- 验收级分类：`OUTPUT_TRUNCATED_REPORTED`（`finish_reason=length`）、
  `OUTPUT_FILTERED_REPORTED`、`OUTPUT_STOP_REPORTED`、`PROVIDER_ERROR`

诊断与 ledger Attempt 通过同一个 `attempt_id` 关联；传输层在收到 HTTP 响应时记录状态，
Provider 包装层在响应返回后记录内容元数据，失败路径同样记录错误类别。Evidence 顶层
`provider_diagnostics` 在成功与失败场景都会导出。

示例（字段结构，非真实内容）：

```json
{
  "attempt_id": "<与 ledger attempts.attempt_id 相同>",
  "task_id": "<uuid|null>",
  "run_id": "<uuid|null>",
  "request_fingerprint": "<sha256>",
  "max_output_tokens": 4096,
  "request_max_output_tokens": 4096,
  "stage": "planner",
  "http_status": 200,
  "finish_reason": "length",
  "content_length": 1234,
  "content_sha256": "<sha256>",
  "request_id": "平台返回且安全时记录，否则 null",
  "usage": {
    "input_tokens": 643,
    "output_tokens": 512,
    "total_tokens": 1155,
    "usage_reported": true
  },
  "error_class": null,
  "classification": "OUTPUT_TRUNCATED_REPORTED",
  "created_at": "..."
}
```

边界：

- `finish_reason=stop` **不**代表 JSON 合法；
- 无法可靠识别的阶段记为 `unknown`；
- 不保存原始模型文本；
- 历史 Evidence 01–05 保持原样，格式兼容（新字段只对后续 Evidence 生效）；
- 生产 Provider 返回值与 Runtime 行为未改变。

## E. Q2 / Q3 语义验收断言

### E.1 Q2

除 Task/Run/Token 一致性外，必须同时满足：

- 两个成功的 calculator 调用；
- 表达式分别对应 `(24+18)×7` 与 `144÷12`，求值分别为 294 与 12；
- 294 与 12 来自 calculator 的持久化 ToolResult，而非任意文本；
- 两个 calculator 调用关联到**不同**计算步骤；
- ToolCall 的 `step_id` 指向真实步骤，工具名与表达式和该步骤一致
  （新增：步骤 `tool_args.expression` 与 ToolCall `input_params.expression` 一致，
  可识别两个调用互换步骤的伪关联）；
- 总结步骤通过直接或可验证的传递依赖路径覆盖两个计算步骤；
- 总结步骤在两个计算步骤完成后开始；
- 依赖目标存在、无环、执行顺序不早于依赖完成；
- 最终回答链接两个 ToolResult，或同时引用两个表达式与结果数值；
- Run `token_usage` 的 total = input + output。

### E.2 Q3

- calculator 成功且表达式为 `365×24`、结果为 8760；
- `get_current_time` 成功；
- `timezone=Asia/Shanghai`；
- `utc_offset_seconds=28800`；
- `iso8601` 可解析，offset 为 +08:00；
- `utc_iso8601` 可解析且 offset 为 0，与本地时间表示同一时刻；
- 最终回答引用 8760 与时间信息；
- Task/Run 与 Token Usage 一致。

### E.3 新增负向测试

- 两个 calculator 调用**互换**步骤（工具名相同但表达式与步骤不一致）→ FAIL；
- 正确数字出现在非 calculator 的 ToolResult → FAIL；
- 仅存在任意依赖边但总结未依赖两个计算步骤 → PARTIAL；
- 294 来自错误表达式 → FAIL；
- ToolCall 关联错误步骤 → FAIL；
- 时间可解析但 offset 错误 → FAIL；
- Task completed 但缺少工具证据 → FAIL；
- 最终回答只有数字、无表达式或 ToolResult 链接 → PARTIAL。

未降低原有验收标准；未增加场景专用生产逻辑。

## F. 确定性测试矩阵（F.1–F.19）

| # | 要求 | 覆盖测试 |
|---|---|---|
| 1 | 真实验收默认 4096 | `test_real_output_cap_matches_production_default`、`test_pfr01_launcher_starts_real_stack_and_cleans_up` |
| 2 | 显式 512 仍有效 | `test_explicit_512_output_cap_is_preserved_for_low_budget_tests` |
| 3 | preflight / HTTP / 预算预留一致 | `test_main_local_end_to_end_uses_hidden_input`、`test_pfr01_launcher_starts_real_stack_and_cleans_up` |
| 4 | 本地返回 `finish_reason=length` + 截断 JSON | `test_main_truncated_q2_exports_diagnostics_and_skips_q3` |
| 5 | Q2 失败终态正常提交 | 同上（Task/Run failed、final_answer null、evidence 落盘） |
| 6 | Evidence 导出截断诊断 | 同上（`OUTPUT_TRUNCATED_REPORTED`、`content_sha256`） |
| 7 | 截断 Q2 后不创建 Q3 | 同上（scenarios 仅 Q2） |
| 8 | 截断不自动重试 | 同上（HTTP 1 次、attempts 1 条） |
| 9 | `finish_reason=stop` 但非法 JSON 仍拒绝 | `test_main_invalid_json_with_stop_still_rejects_and_skips_q3` |
| 10 | Markdown 围栏仍被严格 JSON 拒绝 | `test_main_markdown_fenced_plan_is_rejected_by_strict_json`（新增） |
| 11 | PlanValidator 依赖/工具参数校验不变 | `test_invalid_plan_dependency_and_tool_args_are_rejected_without_tool_execution`（新增） |
| 12 | 合法 Q2 三步骤计划通过 | `test_main_q2_q3_valid_local_plans_pass_in_order` |
| 13 | Q2 PASS 后 Q3 才开始 | 同上（场景顺序与不同 Task ID） |
| 14 | Q3 合法双工具执行通过 | 同上 |
| 15 | Evidence 与验收断言一致 | 同上 + `test_assertions.py` 全组 |
| 16 | 诊断字段与 Attempt 精确关联 | `test_main_local_end_to_end_uses_hidden_input`（attempt_id 集合相等）、`test_diagnostics.py` |
| 17 | Evidence 脱敏 | `test_diagnostics_never_store_raw_content`、`test_main_*` 断言无 Key/Authorization/`sk-` |
| 18 | 4096 正常结算与预算不足 fail-closed | `test_real_4096_output_reserve_settles_against_reported_usage`、`test_4096_output_reserve_fails_closed_when_task_budget_is_insufficient`（新增） |
| 19 | Usage 缺失 / 不确定传输 / 历史失败预留规则 | `test_usage_missing_keeps_reservation_and_stops`、`test_t09_timeout_is_not_refunded_and_stops`、`test_pfr02_missing_usage_stops_before_verifier` |

所有测试使用临时账本或本地受控 HTTP，未写入真实历史账本，未调用真实 Qwen。

## G. 全量质量门禁

| 检查 | 结果 |
|---|---|
| `uv run pytest tests/acceptance_04d3 -q` | **98 passed**（299.72s） |
| `uv run pytest -q` | **761 passed**（534.64s） |
| `uv run ruff check .` | All checks passed（228 files） |
| `uv run ruff format --check .` | 228 files already formatted |
| `uv run mypy app` | Success，123 source files |
| `uv lock --check` | Resolved 102 packages |
| Alembic head | `0003_runtime_domain` |
| `git diff --check` | 通过（仅有 LF/CRLF 提示，无空白错误） |
| 生产代码 / API / Schema / Migration / 依赖 / ADR | 未修改 |
| 历史 Evidence 01–05 哈希 | 未改变 |
| 真实账本哈希 | 未改变 |
| 历史截图 | 未改变 |
| `.env` | 未读取、未修改 |
| 真实 Qwen 调用 | 0 |
| 本轮测试临时资源 | 已清理（见 I.4） |

说明：HEAD 基线为 736 passed；开工时工作区已含 +19 个未提交验收测试（专项 73 → 92）；
本轮新增 6 个（92 → 98），全量 736 → 761。新增测试全部通过，未删除或跳过任何失败测试。

## H. Q1 浏览器截图归档

源目录 `D:\TaskForgeAcceptance\04d3\browser-screenshots\` 的 6 个文件按只读审查映射
原样复制到 `docs/screenshots/04-d/04-d-3/`，未裁剪、未压缩、未重新编码、未删除源文件。
复制前后 SHA-256 逐文件一致：

| 源文件（完整名） | 目标文件 | 字节 | SHA-256 |
|---|---|---:|---|
| `ChatGPT 图像 2026年12月2日 13_08_10.png` | `q1-task-detail-overview.png` | 142,634 | `B5AFE21A8392C3C80583B96F1FF099E7AB10E5787C0515F7CA2210240770D74A` |
| `ChatGPT 图像 2026年12月2日 13_08_23.png` | `q1-run-status.png` | 203,048 | `1AA51C939F8A20F8A12CA69AECC36C2EA404EC066102F32BA3A4529F03FAE564` |
| `ChatGPT 图像 2026年12月2日 13_08_29.png` | `q1-token-and-final-answer.png` | 211,775 | `3CA258CAD5957B06C3407484011A9DF403067ACD2826C8360BB80D398077FEB6` |
| `ChatGPT 图像 2026年12月2日 13_08_37.png` | `q1-validation-and-tool-result.png` | 273,311 | `F1A3E35D7C5E5622C295E5EA7DCC3125BACF9DC719520D4E6900416B5A921F47` |
| `ChatGPT 图像 2026年12月2日 13_08_45.png` | `q1-steps-and-tool-call.png` | 224,420 | `5CED2A18A452AD450B3FD3088EEE60CE1AA956D152EB40EC0F4CB460BDE3FB21` |
| `ChatGPT 图像 2026年12月2日 13_08_54.png` | `q1-tool-call-io-5187.png` | 281,534 | `2A50462BD7398A4D41FA4FBC041CD5E5AB6C4F8EFE9D04AB29AE1335FC110ABA` |

来源边界（必须保留）：

- 这些截图是 **2026-11-30 Q1 人工浏览器验收时上传至 ChatGPT、后于 2026-12-02 重新
  保存的截图副本**；
- 已删除的本地最初原图已无法访问，**不得宣称**本次副本与其字节级一致；
- 截图底部 ChatGPT 浮层不影响 Task 状态、Run、Steps、ToolCall/ToolResult、Token 与
  最终回答等关键验收字段；
- 目标目录此前无同名文件；不存在覆盖既有历史截图或哈希不一致的情况；
- Q6 仍为 **API 级 PASS**，未提供独立浏览器证据。

## I. 真实账本与历史 Evidence 保护（只读）

### I.1 账本状态（SQLite `mode=ro`，未写回）

| 字段 | 值 |
|---|---|
| batch_id | `d3w-2026-12-01` |
| batch_status | `open` |
| reserved_attempts | 11 |
| transport_started_attempts | 11 |
| http_responses_received | 11 |
| usage_confirmed_attempts | 9 |
| uncertain_attempts | 0 |
| blocked_attempts | 0 |
| unresolved_attempts | 0 |
| batch_remaining_attempts | 19 |
| batch_remaining_tokens | 41,772 |

Attempts：9 条 `confirmed` + 2 条 `failed`（两次 401）。未使用 `--init-ledger`，未恢复
已 open 批次，未重置预算，未关闭批次。

### I.2 Evidence

- 01–05 存在；**06 不存在**（已确认）。
- 01–05 的 SHA-256 在开工与收工两次读取中完全一致。
- Evidence 05 缺少 `provider_diagnostics`，这是该文件生成时诊断尚未实现的客观边界；
  按禁止事项未修改历史 Evidence。

| Evidence | SHA-256 |
|---|---|
| 01 | `EEF2ACE5E7D3C18BD91D183BBB1513F7DD8B95CB1ACB72FF2BA652EFB01C0E84` |
| 02 | `BF43E65EAF0BDB5B8C08EEEADC96324BC9DDD03717191BDB4E44B2CD20D5E4B1` |
| 03 | `039329D1AA439798F704C661F4754A761816C7E63976C37F35FD061C99D95A16` |
| 04 | `2D95908E6F2DE0347EDAD025A4E7F9A8E33150E7205EBB7272C0382986432ACC` |
| 05 | `3DED0294B98EAB09002320E41BAE123AB7189286A5711017528E14F55B83A8E2` |

真实账本 `d3w.sqlite` 收工 SHA-256 仍为
`258F6BFE77BE0B82BC79B84D1EFBEA07AA12342268BB40DB518F0704FB8257A6`，与开工一致。

### I.3 历史截图

`docs/screenshots/04-d/04-d-3/` 为本轮新增归档；未触碰 04-C / 04-D-1 / 04-D-2 历史
截图。

### I.4 临时资源

测试使用临时 PostgreSQL 与临时账本，均在仓库外；本轮发现并清理了 1 个测试遗留的
`%TEMP%\tf_e2e_pg_runreal-*` 目录（无 postgres 进程占用）。仓库内测试日志已删除。

## J. 未解决风险与证据边界

1. **`ROOT_CAUSE_NOT_CONFIRMED`**：运行 05 未保留原始输出与 `finish_reason`，
   截断仍是高置信度推断，不是已证实事实。
2. **Q2/Q3 真实结果仍未知**：4096 修复后的真实 Qwen Q2/Q3 尚未执行，本轮 0 次调用。
3. **`TOKEN_HARD_CAP_NOT_PROVEN`**：方案 C 仍为估算预算，硬上限未证明。
4. **输出上限可能仍不足**：若 4096 下模型仍输出截断或非法 JSON，新的诊断会记录
   `finish_reason`、内容长度/哈希与阶段，但从证据上仍不能恢复原始文本；届时需停止并
   由用户决定，不得自动提高上限、自动重试或修改生产契约。
5. **Q4/Q5 未执行**：真实重规划与无工具推理仍是能力边界。
6. **Q6 浏览器证据缺失**：Q6 仅 API 级 PASS。
7. **历史 Qwen Key 暴露事件**：仍未关闭；本轮不宣称旧 Key 已轮换或事件已关闭。
8. **历史 Evidence 05 诊断缺失**：不可追溯补齐；后续 Evidence 才有诊断字段。
9. **真实账本 attempts 表明旧预留均为 512**：历史 attempts 不能重算；新运行按 4096
   预留，账本会同时保留两种历史口径，报告不得混用。
10. **临时目录清理的 Windows 时序风险**：`shutil.rmtree(..., ignore_errors=True)` 在
    少量场景可能遗留目录；本轮已人工清理一个，建议后续观察。

## K. 下一次真实 Q2/Q3 验收命令（本轮不执行）

前提：用户单独授权本次真实 Qwen 调用；账本保持 `open`；不执行 Q1/Q4/Q5；不自动重试。

```powershell
cd D:\Project\task-forge-ai\backend
uv run python -m scripts.acceptance_04d3.run_real `
  --batch-id d3w-2026-12-01 `
  --run-id d3w-2026-12-01-06 `
  --ledger 'D:\TaskForgeAcceptance\04d3\d3w.sqlite' `
  --scenarios Q2,Q3
```

说明：

- 不使用 `--init-ledger`，不使用 `--resume-stopped`；
- preflight 应显示 `qwen_max_output_tokens: 4096`；
- 预计最多 4 次 HTTP（Q2 planner+verifier、Q3 planner+verifier），但**不是执行保证**；
- 预留给 4096；实际以平台 Usage 结算；
- 若需要人工浏览器复核，仅在单独授权下追加 `--start-frontend --manual-review`；
- Evidence 将写入 `D:\TaskForgeAcceptance\04d3\evidence\d3w-2026-12-01-06.json`；
- 任一场景未 PASS 时，运行按既有语义停止，不自动进入后续场景。

## L. 结论

- 运行 05 Q2 的直接失败事实成立：`planning_failed:invalid_plan_json`；
- 验收装配 512 输出上限的配置缺陷已确认并修复为 4096；
- 截断仍是高置信度推断，根因未证实，证据边界已明确；
- Provider 诊断、Q2/Q3 语义断言与确定性测试已补齐；
- Q1 六张截图已按哈希一致归档，来源边界已注明；
- 真实账本与历史 Evidence 未被修改，本轮真实 Qwen 调用 0 次；
- **状态：`REPAIR_PREPARED — WAITING FOR REAL EXECUTION AUTHORIZATION`**；
- 04-D-3-W **未 CLOSED**，04-D-4 **未启动**。