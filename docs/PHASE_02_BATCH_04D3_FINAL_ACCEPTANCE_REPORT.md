# TaskForge AI — Phase 02 / 04-D-3 最终验收报告

| 项目 | 值 |
|---|---|
| 阶段 | 04-D-3 真实 Qwen 综合验收与最终收口 |
| 状态 | **CLOSED**（2026-12-03 用户最终验收通过） |
| 最终验收运行 | `d3w-2026-12-01-07`（2026-12-03） |
| 真实预算批次 | 父 `d3w-2026-12-01` → 子 `d3w-2026-12-01-bi-01` |
| Token 硬上限 | `TOKEN_HARD_CAP_NOT_PROVEN` |
| 04-D-4 | **READY_TO_START**（仅记录既有计划，未实施） |

> 本报告只基于只读核验：未调用真实 Qwen，未读取 `.env`/API Key，未修改真实账本、
> 历史 Evidence、验收工具或生产代码，未执行 Git 写操作。真实 Qwen 的 4 次调用发生在
> Run 07 执行当时；本轮收口核验的真实 Qwen 调用为 **0**。

## 0. 正式关闭状态（2026-12-03）

| 阶段 | 状态 |
|---|---|
| 04-D-3-P | **CLOSED** |
| 04-D-3-W | **CLOSED** |
| 04-D-3-R2-W | **CLOSED** |
| 04-D-3-TR | **CLOSED** |
| 04-D-3-BUDGET-INHERITANCE | **CLOSED** |
| 04-D-3-BUDGET-INHERITANCE-HARDENING | **CLOSED** |
| 04-D-3-BUDGET-INHERITANCE-EXECUTION | **CLOSED** |
| 04-D-3-MANDATORY-ACCEPTANCE | **PASS** |
| 04-D-3 | **CLOSED** |
| 04-D-4 | **READY_TO_START** |

历史阶段状态、事故事实与原始验收证据全部保留，不改写历史记录。

## 1. 04-D-3 工程目标

04-D-3 的目标是以**真实千问运行时**验证 TaskForge AI 的单主 Agent 执行链路，而不是
仅以 FakeProvider 证明确定性：

- 真实 Planner 生成可执行计划，真实工具（`calculator`、`get_current_time`）产生可核验结果；
- 多步骤计划具备依赖关系，工具调用 / 步骤 / 结果 / 最终回答之间保持持久化一致性；
- 在真实 Provider 下验证 Token 计量、重试边界、超时、预算准入与恢复语义；
- 以 PostgreSQL + LangGraph Checkpoint + 审批/恢复/SSE 架构为事实来源，验证证据可追溯；
- 在不承诺“外部工具副作用 exactly-once”、不宣称 Token 硬上限的前提下，给出可审计的
  验收结论。

## 2. 全部场景最终矩阵

| 场景 | 最终状态 | 证据来源 | 验证类型 |
|---|---|---|---|
| Q1 | **PASS** | Evidence 04（Run `699cc888-0aeb-4d99-8c1d-17d79208e414`，Token 2,673）+ 6 张真实浏览器截图 | 真实 Qwen + 真实浏览器 |
| Q2 | **PASS** | Evidence 07（Run `a47b3628-1981-41ab-b86b-ce0e57400708`，4,494 Token） | 真实 Qwen（API 证据） |
| Q3 | **PASS** | Evidence 07（Run `41b4fd00-15d9-4549-938d-9f7adfa6b971`，3,848 Token） | 真实 Qwen（API 证据） |
| Q4 | **OPTIONAL / NOT_EXECUTED** | 无 | — |
| Q5 | **OPTIONAL / NOT_EXECUTED** | 无 | — |
| Q6 | **PASS（API 级）** | Evidence 03（Task `bb25926d-532c-4ffc-aa10-1d288862cb52`）与 Evidence 04（Task `a85c8915-4e35-4450-86c2-555f080370e3`）中的 Q6 | 历史真实 Qwen API 证据，未扩大为独立浏览器验收 |

验证类型区分：

- **真实模型验证**：Q1（Run 04）、Q2/Q3（Run 07）、Q6（历史 API）。
- **FakeProvider 确定性验证**：04-C-3 / 04-D-1 / 04-D-2 的隔离 E2E（SSE、审批、恢复、
  取消、跨账号隔离等），不消耗真实 Qwen 额度。
- **真实浏览器验证**：Q1 的 6 张截图（见第 5 节）；Q2/Q3 本轮为 API 证据，未新增浏览器截图。

## 3. 真实模型执行证据

Run 07（`d3w-2026-12-01-07`）真实模型调用 **4 次，全部 HTTP 200**，`finish_reason=stop`，
`classification=OUTPUT_STOP_REPORTED`：

| 场景 | 阶段 | HTTP | Prompt | Completion | Total |
|---|---|---|---:|---:|---:|
| Q2 | planner | 200 | 643 | 628 | 1,271 |
| Q2 | semantic_verifier | 200 | 2,756 | 467 | 3,223 |
| Q3 | planner | 200 | 631 | 491 | 1,122 |
| Q3 | semantic_verifier | 200 | 2,292 | 434 | 2,726 |
| **合计** | | | **6,322** | **2,020** | **8,342** |

- Q2 Run Token：`3,399 / 1,095 / 4,494`；Q3 Run Token：`2,923 / 925 / 3,848`。
- 运行配置：`qwen_max_output_tokens=4096`、`qwen_timeout_seconds=60.0`、
  `qwen_max_retries=0`；证据顶层 `error=null`、`token_hard_cap_proven=false`、
  `real_execution_authorized=true`。
- Evidence 07 SHA-256：
  `C1FCAB47CAE4423E98F4E09C8772FCB447EFBB09ACFD3E039C86DBEB716C968D`（107,183 bytes）。

## 4. Run 07 语义验收证据

### 4.1 Q2（Task `7c0280d2-2874-4797-8c1b-27e3dc2c5ce6`）

- 计划版本 1，4 个步骤：`calc_addition` → `calc_multiplication` → `calc_division` →
  `verify_and_summarize`；依赖为 `calc_multiplication←calc_addition`、
  `verify_and_summarize←{calc_multiplication, calc_division}`，图为无环。
- 实际 calculator 调用 **3 次**（非 2 次）：`24 + 18 = 42`、`(24 + 18) * 7 = 294`、
  `144 / 12 = 12.0`。任务要求的两个结果 **294 与 12** 位于两个独立计算步骤，汇总步骤
  通过依赖关系同时引用两者。
- ToolCall / ToolResult / Step 关联：3 个 tool call 均 `completed`，3 个 tool result 均
  `succeeded`，`execution_time_ms` 分别为 0；`logical_call_id` 与步骤一一对应。
- 最终回答为 `03-c-verified` 结构化 JSON，`verification.status=passed`，
  `unmet_criteria=[]`，引用 tool_result `e563681c…`（294）与 `5931b659…`（12.0）。
- 验收结果：`verdict=PASS`，`failed_checks=[]`；25 项检查全部通过，包括
  `two_calculator_calls`（消息为 “succeeded calculator calls: 3”）、
  `calculator_calls_on_distinct_steps`、`summary_depends_on_both_calculations`。

### 4.2 Q3（Task `2b98a43a-9de7-426a-8c61-b5346bb35f0e`）

- 计划版本 1，3 个步骤：`calc_multiply`、`get_time_shanghai` → `verify_and_summarize`；
  汇总步骤依赖两个前置步骤。
- 同一 Run 包含两类工具：`calculator`（`365*24 = 8760`）与 `get_current_time`
  （`timezone=Asia/Shanghai`，`iso8601=2026-12-03T20:50:51.723168+08:00`，
  `utc_iso8601=2026-12-03T12:50:51.723168+00:00`，`utc_offset_seconds=28800`）。
- 时间格式与 UTC Offset：本地 ISO 偏移 28,800 秒（+08:00），UTC ISO 偏移 0，
  两者表示同一时刻（`delta=0.0` 秒）。
- 最终回答引用 tool_result `5547503e…`（8760）与 `5f985797…`（时间），
  `verification.status=passed`，`unmet_criteria=[]`。
- 验收结果：`verdict=PASS`，`failed_checks=[]`；25 项检查全部通过。

### 4.3 公共执行证据

- Task / Run 终态：Q2、Q3 均 `completed`，`retry_count=0`、`replan_count=0`；
  `completed_at` 与 `final_answer` 均存在。
- 真实模型与 HTTP：4 次调用、4 次 HTTP 200（见第 3 节）。
- Token Usage：Run 级 `token_usage` 与 Provider Diagnostics 逐次 Usage 之和一致（8,342）。
- Provider 诊断：4 条记录均含 `http_status=200`、`finish_reason=stop`、
  `max_output_tokens=4096`、无 `error_class`/`transport_error_class`/`timeout_phase`。
- 最终事务提交证据：Task/Run `completed_at`、`final_answer`、验收 `task_completed`/
  `run_completed` 均通过。
- 会话及消息证据：Q2 有 1 个 Conversation（`b816ff4a-00d6-41f4-8741-8725ef6cc3ae`）与
  2 条 Message（user/assistant）；**Q3 无 Conversation/Message 记录**
  （`conversation_id=null`、`messages=[]`）。这是归档 runner 的设计：仅首个被选中的
  场景附加 Conversation（`isolation.py:722-733`，本次首个为 Q2），且 Q6 合成只适用于
  Q1/Q3 conversation 场景；因此 Q3 的会话证据不作为本轮必选证据。
- 临时隔离服务退出与资源清理：Evidence 07 未导出独立的资源清理字段；`error=null`
  表示归档 runner 未记录清理失败（`run_real.py:426-430` 会把清理异常写入 `error`）。
  本轮未重新启动服务，故无法进一步核验进程级清理细节。

## 5. 真实浏览器截图归档索引

目录：`docs/screenshots/04-d/04-d-3/`（6 个文件；该目录无独立 manifest，索引由当前文件哈希生成）。

| 文件 | 字节 | SHA-256 |
|---|---:|---|
| `q1-run-status.png` | 203,048 | `1AA51C939F8A20F8A12CA69AECC36C2EA404EC066102F32BA3A4529F03FAE564` |
| `q1-steps-and-tool-call.png` | 224,420 | `5CED2A18A452AD450B3FD3088EEE60CE1AA956D152EB40EC0F4CB460BDE3FB21` |
| `q1-task-detail-overview.png` | 142,634 | `B5AFE21A8392C3C80583B96F1FF099E7AB10E5787C0515F7CA2210240770D74A` |
| `q1-token-and-final-answer.png` | 211,775 | `3CA258CAD5957B06C3407484011A9DF403067ACD2826C8360BB80D398077FEB6` |
| `q1-tool-call-io-5187.png` | 281,534 | `2A50462BD7398A4D41FA4FBC041CD5E5AB6C4F8EFE9D04AB29AE1335FC110ABA` |
| `q1-validation-and-tool-result.png` | 273,311 | `F1A3E35D7C5E5622C295E5EA7DCC3125BACF9DC719520D4E6900416B5A921F47` |

来源说明：按既有记录，这些截图是 2026-11-30 上传、2026-12-02 重存的副本；不宣称与
已删除原图字节一致。截图用于 Q1 真实浏览器验收的可视证据，不能替代后端持久化证据。

## 6. 历史认证失败、Invalid Plan、Timeout 事件及修复结果

| 事件 | 事实 | 处理结果 |
|---|---|---|
| Run 01 / 02：首次 `POST …/chat/completions` 返回 **401** | Task failed、批次 stopped；`AUTHENTICATION_CAUSE_NOT_CONFIRMED`，未归因旧 Key | 使用新 Standard API Key 后 Run 03 获得 HTTP 200；认证根因仍未确认 |
| Run 05：Q2 `planning_failed:invalid_plan_json` | Run Token `643/512/1,155`；验收装配 `qwen_max_output_tokens=512` 与生产默认 4096 不一致（`ACCEPTANCE_CONFIGURATION_DEFECT_CONFIRMED`） | 04-D-3-R2-W 恢复 4096，补齐 Provider 诊断、Q2/Q3 语义断言与确定性测试；生产 Settings/Planner 未改 |
| Run 06：Q2 `planning_failed:provider_error:retry_budget_exhausted` | 10 秒 `ReadTimeout`，单次 attempt `uncertain`，Usage 未确认；批次 stopped，12 attempts（9/2/1），剩余 18 / 36,033 | 04-D-3-TR 统一验收 Timeout 为 60 秒、`max_retries=0`、保留原始异常类型与 Evidence `attempts`；uncertain 5,739 按已消耗保留，不退款、不重试 |
| 预算继承 | 父批次 stopped 且封印；子批次一次性继承 18 / 36,033 | `budget-inheritance-v2`：固定父批次、Snapshot SHA-256、持久封印、子批次预算字段不可变、真实账本路径绑定、禁止 `--init-ledger` |

## 7. 预算继承与最终预算核算

继承审计（只读核验）：

- `child_batches` 恰好 1 条；`inheritance_audit` 恰好 1 条；
- 父 `d3w-2026-12-01` → 子 `d3w-2026-12-01-bi-01`；
- `inherited_attempts=18`、`inherited_tokens=36,033`、
  `uncertain_attempts_carried_as_consumed=1`；
- `inheritance_policy_version=budget-inheritance-v2`；
- `source_snapshot_hash=a1159433a184cdd8cfee358dfb5fbad9d18191b8661fd003c9273e93119b657d`；
- 四个保护触发器与三处唯一约束存在；`verify_inheritance()` 重算与审计记录一致；
  官方接口调用前后账本 SHA 不变（只读）。

最终账本（`D:\TaskForgeAcceptance\04d3\d3w.sqlite`，mode=ro + `query_only=ON`）：

| 项目 | 数值 |
|---|---:|
| 父批次历史 Attempt | 12（9 confirmed / 2 failed / 1 uncertain） |
| 父批次已确认 Usage | 14,092 |
| 父批次 Failed Reserve | 4,136 |
| 父批次 Uncertain Reserve | 5,739 |
| 父批次有效占用 | 23,967 |
| 子批次新增 Attempt | 4（全部 confirmed） |
| 子批次 HTTP 响应 | 4 |
| 子批次 Usage Confirmed | 4 |
| 子批次 Uncertain / Unresolved | 0 / 0 |
| 子批次新增 Usage | 8,342 |
| 子批次剩余预算 | **14 次 / 27,691 Token** |
| 子批次状态 | `open` |
| 全生命周期累计预留 | 16 次（30 − 16 = 14 次剩余） |
| 全生命周期已确认 Usage | 22,434（14,092 + 8,342） |
| 历史失败/不确定预留 | 9,875（4,136 + 5,739） |
| 全生命周期有效占用 | 32,309 |
| 剩余名义 Token | **27,691**（60,000 − 32,309） |

文件与历史完整性：

- 继承后账本 `integrity_check=ok`；当前账本 SHA-256
  `B8C657203025EDC2428272B27084124DB6D4EB5CA78D6AFD4CBD1803433221B2`（继承前为
  `8CEDAB…`，预期变化）；
- 继承前备份 `backups\d3w.pre-inheritance.20261203-204405.sqlite` 仍为 `8CEDAB…`；
- 父批次 meta / 12 条 Attempt / recovery_log 快照哈希均与继承前一致；
- Evidence 01–06 六个文件 SHA-256 全部未变；Evidence 07 为本次新增。

## 8. 历史自动化测试证据

以下为历史执行结果，本轮未重复执行全量测试：

| 批次 | 结果 |
|---|---|
| 04-C-3 | Vitest 32 files / 220 passed；Playwright 30 passed；后端 652 passed |
| 04-D-1-W | 后端 656 passed；Vitest 33 / 244；Playwright 27 + 4 = 31；type-check/lint/format/build 通过 |
| 04-D-2-W | 后端 661 passed（收口前）；Vitest 33 / 246；Playwright 27 + 7 = 34；收口专项 3 + 1 passed |
| 04-D-3-P | 验收专项 58 passed；后端 721 passed；Ruff 223 files |
| 04-D-3-W | 验收专项 58 passed；后端 721 passed；Ruff 223 files |
| 04-D-3-BROWSER-Q1-PREP | 验收专项 60 passed；后端 723 passed；Ruff 224 files |
| 04-D-3-R2-W | 验收专项 98 passed；后端 761 passed；Ruff 228 files |
| 04-D-3-TR | 验收专项 111 passed；后端 774 passed；Ruff 229 files |
| 04-D-3-BUDGET-INHERITANCE | 验收专项 124 passed；后端 787 passed；Ruff 230 files |
| 04-D-3-BUDGET-INHERITANCE-HARDENING | 继承 + hardening 29 passed；验收全量 140 passed；后端 **803 passed**（此前一次 801 / 1 flaky `httpx.ReadError`，单独重跑通过，最终复跑通过）；Ruff 231 files、mypy 123、lock 102、Alembic `0003_runtime_domain` |
| 归档前最终门禁 | 重跑两个继承专项 13 + 16 passed；`git diff --check` 通过 |

## 9. 已知风险和未验证范围

1. **`TOKEN_HARD_CAP_NOT_PROVEN`**：18 / 36,033 为名义/估算预算，不是真实 Token 硬上限。
2. **Q4 / Q5 NOT_EXECUTED**：覆盖范围明确受限，不由本轮补做。
3. **历史暴露 API Key 的撤销状态未确认**：不得宣称已轮换或已关闭。
4. **真实验收不是生产环境稳定性或压力测试**：单实例、单 worker、低并发场景。
5. **Q6 为 API 级验证**：未扩大为独立浏览器验收。
6. **子批次仍 `open`**：剩余 14 次 / 27,691 Token 暂不再使用，需单独授权。
7. **Q3 无 Conversation/Message 证据**：归档 runner 仅给首个选中场景附加会话；不影响
   Q3 工具与最终回答证据。
8. **Evidence 07 无独立资源清理字段**：仅能以 `error=null` 间接说明未记录清理失败。
9. **Q2 实际为 3 次 calculator 调用**（含中间加法 42），任务描述中的“两次”应理解为
   两个必选结果 294/12 分别落在独立步骤。
10. **文件系统威胁**：拥有 SQLite 写权限者可删除触发器/重建库；应用层不声称抵御。

## 10. 最终关闭建议

- Q1、Q2、Q3、Q6 的必选语义、Token、Provider 与预算证据均已只读核验通过；
- 父批次封印、继承审计、Snapshot 重算、四触发器与唯一约束均成立；
- Evidence 01–06 与历史父批次数据未变；
- 建议：**READY FOR FINAL CLOSURE**，由用户完成最终人工验收后再标记 CLOSED；
  本轮不提前标记 CLOSED。
- Q4/Q5 建议不再执行，记录为明确覆盖局限，等待用户接受该收口决定。

### 10.1 正式关闭决定（2026-12-03）

用户已接受本报告并正式批准关闭 Phase 02 Batch 04-D-3。接受事项：Q1/Q2/Q3/Q6
必选场景全部 PASS；Q4/Q5 为可选且 NOT_EXECUTED，不再执行；Q6 仅 API 级验收；
真实浏览器范围为 Q1；Q3 无 Conversation/Message 证据；真实模型验收不等于生产
稳定性或压力测试；`TOKEN_HARD_CAP_NOT_PROVEN`；历史暴露 API Key 撤销状态作为
独立安全遗留事项保留；子批次保持 `open`，剩余 14 次 / 27,691 名义 Token 不再用于
本阶段。

## 11. 04-D-4 阶段交接

- 04-D-3 已于 2026-12-03 正式 **CLOSED**；04-D-4 状态 **READY_TO_START**（未实施）。
- 04-D-4 既有冻结范围：产品体验与视觉优化（`docs/DEVELOPMENT.md` 04-D 阶段规划、
  `docs/FRONTEND_DESIGN.md` 十三节），包括视觉一致性精修、最终回答多场景兼容、
  SSE 长时稳定性、失败/恢复与取消/审批冲突、演示流程与上线准备的体验收尾。
- 本轮仅记录既有计划：不设计新架构，不修改前端或后端代码，不启动 04-D-4。
- 04-D-3 收口核验期间未启动、未授权 04-D-4；真实 Qwen 调用仅发生在 Run 07。
- 子批次 `d3w-2026-12-01-bi-01` 保持 `open`，剩余 14 次 / 27,691 名义 Token
  不再用于本阶段；不得 resume 父批次、不得退款 uncertain（5,739 已按消耗继承）、
  不得重新继承、不得关闭子批次（除非单独批准）。

## 附录 A. Evidence 01–07 冻结索引

| Evidence | 字节 | SHA-256 |
|---|---:|---|
| `d3w-2026-12-01-01.json` | 1,142 | `EEF2ACE5E7D3C18BD91D183BBB1513F7DD8B95CB1ACB72FF2BA652EFB01C0E84` |
| `d3w-2026-12-01-02.json` | 1,251 | `BF43E65EAF0BDB5B8C08EEEADC96324BC9DDD03717191BDB4E44B2CD20D5E4B1` |
| `d3w-2026-12-01-03.json` | 2,305 | `039329D1AA439798F704C661F4754A761816C7E63976C37F35FD061C99D95A16` |
| `d3w-2026-12-01-04.json` | 37,430 | `2D95908E6F2DE0347EDAD025A4E7F9A8E33150E7205EBB7272C0382986432ACC` |
| `d3w-2026-12-01-05.json` | 10,038 | `3DED0294B98EAB09002320E41BAE123AB7189286A5711017528E14F55B83A8E2` |
| `d3w-2026-12-01-06.json` | 12,421 | `BD8A4DEFFA4EED93011F6ED3B037EAE07945B801CB38E08717A8FB362D468FFE` |
| `d3w-2026-12-01-07.json` | 107,183 | `C1FCAB47CAE4423E98F4E09C8772FCB447EFBB09ACFD3E039C86DBEB716C968D` |

Evidence 01–06 为历史运行，Evidence 07 为 Q2/Q3 最终验收运行；以上为只读核验值。