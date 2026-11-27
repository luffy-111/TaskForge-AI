# Phase 02 · Batch 02 实施报告

| 项目 | 内容 |
|---|---|
| 批次 | Phase 02 · Batch 02 + Batch 02-D — Provider、工具层与真实千问协议接入 |
| 执行日期 | 2026-11-27 |
| 分支 / 基线 | `main` / `a51cf2f`（Batch 02 成果未提交；Batch 02-D 在同一工作区继续） |
| 最终状态 | **CLOSED** — 真实 qwen3.7-plus Tool Calling 两场景验收通过；真实 Usage 与 PostgreSQL 持久化证据齐全 |
| 范围边界 | 未进入 Batch 03；未实现完整 Agent Graph、Coordinator、调度、恢复扫描、心跳、审批 HTTP、SSE、Run API、Milvus、独立 Worker、消息队列 |

---

## A. Git 基线与变更范围

### A.1 开工基线

```text
git branch --show-current -> main
git rev-parse HEAD        -> a51cf2fb79bdef67c73922845d3001a5649a3b82
git log -5 --oneline      -> a51cf2f feat(agent): 建立运行时持久化与隔离式检查点基础设施
                             5e55f01 文档（运行时）：确立“第 2 阶段第 1 批次”的设计基准
                             89ac023 feat(api): 新增对话、消息及任务管理功能
                             ee5f0de feat(infra): integrate Linux VM PostgreSQL/Redis for TaskForge
                             4ba6c13 docs: sync design docs to v1.2.0 and add Batch 01 report
git status --short        -> 干净
git diff / git diff --cached -> 空
uv lock --check           -> 通过，102 packages
```

基础设施连接：

```text
PostgreSQL 192.168.82.100:5432 -> ok（使用 backend/.env 现有 TaskForge 配置）
Redis      192.168.82.100:6383 -> ok（TASKFORGE_REDIS_PASSWORD）
```

未修改其他项目数据库、Redis、Docker 容器或 Volume；未启动 Milvus。

基线回归：**144 passed**（87.27s），与 Batch 01 交付基线一致。

### A.2 本批次变更范围

新增：

- `backend/app/providers/{__init__,schemas,exceptions,base,qwen,factory,fake,openai_compatible}.py`
- `backend/app/tools/{__init__,schemas,exceptions,base,registry,calculator,current_time}.py`
- `backend/app/services/tool_execution.py`
- `backend/scripts/verify_qwen_tool_calling.py`
- `backend/tests/unit/test_provider_schemas.py`
- `backend/tests/unit/test_provider_qwen.py`
- `backend/tests/unit/test_provider_openai_compatible.py`
- `backend/tests/unit/test_tool_registry.py`
- `backend/tests/unit/test_calculator.py`
- `backend/tests/unit/test_current_time.py`
- `backend/tests/unit/test_tool_execution_helpers.py`
- `backend/tests/integration/test_tool_execution_db.py`
- `docs/PHASE_02_BATCH_02_REPORT.md`（本文件）

修改：

- `backend/app/core/config.py` — 新增 `TASKFORGE_QWEN_*` 配置、边界校验与 SecretStr
- `.env.example` — 写入已确认的非秘密配置（协议、Base URL、路径、模型、能力开关），API Key 为空
- `README.md`、`docs/PHASE_02_DESIGN.md`、`docs/AGENT_DESIGN.md`、`docs/ARCHITECTURE.md`、`docs/SECURITY.md`、`docs/DEVELOPMENT.md`

未修改：

- 冻结 ADR、历史 Migration、`app/models/*`、数据库表结构、前端业务代码
- 未新增公开业务 API

未执行：`git add`、`git commit`、`git push`、`git reset`、`git clean` 或任何历史改写。

---

## B. Provider 架构及关键实现位置

| 组件 | 位置 | 职责 |
|---|---|---|
| 中立 Schema | `app/providers/schemas.py` | `LLMRequest`、`LLMResponse`、`ChatMessage`、`ToolCall`、`ToolResponse`、`TokenUsage`、`ModelCapabilities`、`FinishReason` |
| 错误体系 | `app/providers/exceptions.py` | 认证、限流、超时、不可用、非法请求、非法响应、能力不支持、重试预算耗尽 |
| Provider 接口 | `app/providers/base.py` | `BaseProvider`、`ProtocolAdapter` |
| Qwen HTTP 实现 | `app/providers/qwen.py` | 端点、超时、有界重试、响应校验、Tool Call 解析、Usage、能力检查 |
| OpenAI Compatible Adapter | `app/providers/openai_compatible.py` | 已确认协议的请求/响应编解码、Usage 映射、Finish Reason 映射、HTTP 错误分类 |
| 工厂 | `app/providers/factory.py` | 已确认 Adapter 注册；未确认协议关闭式失败 |
| 测试替身 | `app/providers/fake.py` | 虚构测试协议、脚本化 HTTP、稳定 ID 生成、`FakeProvider`；不注册为生产 Adapter |

边界：

- Provider 只负责模型请求/响应适配。不执行工具、不修改 Task/Run 状态、不绕过预算、
  不自动审批、不访问业务数据库。
- 统一结构不包含数据库 ID、租约、密钥或 HTTP Client；平台原始响应不写入数据库。
- 本阶段只实现非流式调用，没有为未来流式能力堆叠空接口。

---

## C. 千问实际 API 协议、模型 ID 与能力

### C.1 Batch 02 开工时的检查结论

Batch 02 开工时检查了 `docs/`、`.env.example`、`backend/.env`、进程环境与仓库内
`qwen`/`dashscope`/`TASKFORGE_QWEN` 引用。当时**没有找到任何已确认的千问平台
接入信息**，`backend/.env` 中 `TASKFORGE_QWEN_*` 数量为 0；因此 Batch 02 初期只
实现 Provider 抽象与 FakeTransport，没有猜测协议。

### C.2 Batch 02-D 已确认参数

以下参数由项目架构设计方在 Batch 02-D 提供，作为正式接入依据：

| 项 | 确认结果 |
|---|---|
| API 协议 | OpenAI Compatible Chat Completions |
| Base URL | `https://maas.qianwenaiapi.com/compatible-mode/v1` |
| 请求路径 | `/chat/completions` |
| 鉴权 | `Authorization: Bearer <API_KEY>`；`Content-Type: application/json` |
| 主模型 / 工具模型 | `qwen3.7-plus`（本轮同一模型，不做复杂路由） |
| Function Calling | 支持 |
| 多工具调用 | 支持；即使请求 `parallel_tool_calls=false`，仍处理一次返回多个 tool_calls |
| 并行 Tool Calling | 接口参数支持；本轮设为 false，实际行为在真实验收中记录 |
| 流式响应 / 流式 Usage | 支持；本轮 `stream=false` |
| 结构化输出 | 依据模式与 Schema 能力确认，本轮不要求实现 |
| Tool Calling 格式 | OpenAI `tools[].function` / `message.tool_calls[].function` |
| `tool_call_id` | 平台必须返回非空字符串；缺失、空白、首尾空白、非字符串、超长或重复时拒绝响应 |
| `finish_reason` | stop / tool_calls / length / content_filter；未知值映射为受控 unknown |
| Token Usage | `usage.prompt_tokens` / `completion_tokens` / `total_tokens` |
| 真实测试凭据 | 用户后续在本地 `backend/.env` 配置；未写入仓库、未输出；真实验收已通过 |
| 价格配置 | 未提供；成本保持 NULL / unknown，不编造价格 |

### C.3 实际接入边界

- 已实现并登记真实 `openai_compatible` Adapter（见 Batch 02-D 章节 B）。
- Base URL、路径、模型、鉴权与能力均来自显式配置；未内置未确认默认值。
- 真实网络调用已在用户授权与本地 Key 配置后执行，且仅发往已确认端点；证据见 J、Q 章。
- 契约测试使用 MockTransport，请求 URL 为已确认官方端点，但不产生网络流量。
- `.env.example` 使用已确认的非秘密配置；API Key 为空占位符。
- `TASKFORGE_QWEN_TOOL_MODEL` 与主模型相同；本批次没有 Agent Graph，实际请求使用
  主模型。

---

## D. Tool Registry 与工具定义

### D.1 注册表行为

- `ToolRegistry` 启动时构建，运行期只读。
- 重复注册抛 `ToolAlreadyRegistered`；未知名称抛 `ToolNotFound`；提供 `try_get`。
- 只按名称查找已注册实例，**不根据模型输出动态导入任何 Python 模块**。
- `definitions()` 返回冻结的 `ToolDefinition`；模型无法修改风险、审批、超时、幂等
  能力或外部副作用声明。
- `provider_definitions()` 只向模型发送名称、描述与输入 JSON Schema，不下发风险等级、
  审批要求或超时。
- 参数校验使用工具绑定的严格 Pydantic 模型（`extra="forbid"`），不直接信任模型 JSON。

### D.2 首版工具

| 工具 | 参数 | 风险 | 审批 | 幂等 | 外部副作用 | 超时 | 重试上限 |
|---|---|---|---|---|---|---|---|
| `calculator` | `expression: str`（1–256） | low | 否 | 是 | 否 | 2s | 3 |
| `get_current_time` | `timezone: str = "UTC"`（1–100） | low | 否 | 是 | 否 | 2s | 3 |

未提供 `python_execute`、Shell、文件、HTTP、数据库或任何外部副作用工具。

---

## E. Calculator 安全实现

实现位置：`app/tools/calculator.py`。

- 使用 `ast.parse(..., mode="eval")` + AST 白名单递归求值；**不使用** `eval`、`exec`
  或 `compile` 后执行。
- 允许节点/运算符：数字常量、`+ - * / // %`、整数指数 `**`、一元正负号、括号
  （括号不产生 AST 节点，但参与语法结构）。
- 拒绝：名称、属性、下标、函数调用、导入、字符串、布尔、比较、推导式、Lambda、
  条件表达式及任何未列入白名单的节点。
- 限制：
  - 表达式长度 ≤ 256
  - AST 节点数 ≤ 100
  - AST 递归深度 ≤ 20
  - 指数绝对值 ≤ 100，且指数必须是整数
  - 数值绝对值 ≤ 1e12
- 拒绝：除零、非有限值（`inf`/`NaN`）、超大中间/最终值、超深嵌套、超复杂表达式。
- 数值语义：整数运算精确；`/`、浮点常量使用 IEEE-754 double；输出明确
  `precision=exact_integer|float64`。不宣称财务级精确计算。
- 失败返回结构化 `ToolResult(outcome="failed", error_type=...)`，不抛未捕获异常。

测试覆盖：正常计算、优先级、负数、除零、非法语法、超长输入、深度/节点超限、
超大值、非有限值、导入/调用/属性/变量/列表/比较等恶意表达式。

---

## F. Current Time 实现

实现位置：`app/tools/current_time.py`。

- 使用 `zoneinfo.ZoneInfo`，支持 `UTC` 与有效 IANA 时区。
- 返回 `timezone`、`iso8601`、`utc_iso8601`、`utc_offset_seconds`；时间始终带明确
  UTC 偏移。
- 拒绝无效时区、空白、绝对路径、反斜杠与 `..` 路径穿越。
- Clock 可注入；默认 `datetime.now(UTC)`。naive Clock 返回值按 UTC 解释。
- 测试使用固定 Clock，不依赖真实时间。
- `supports_idempotency=true` 表示“可安全重复调用”，不表示返回值恒定；工具执行服务
  对已持久化成功的逻辑调用复用原结果，测试证明 Clock 只被调用一次。
- Windows 上 `tzdata` 已随环境安装并锁定（`uv.lock` 中存在），测试通过。

---

## G. 工具持久化、幂等和 uncertain 语义

实现位置：`app/services/tool_execution.py`。

### G.1 事务边界

1. **调用开始事务**：锁定 `execution_runs` 行，校验归属/状态/租约/fence，创建或认领
   `tool_calls`，写 `tool_call_started` 事件，提交。
2. **工具执行**：在数据库事务之外，使用 `asyncio.timeout`。
3. **结果持久化事务**：重新锁定并校验 fence，写入 `tool_results` 的一次物理 attempt，
   更新 `tool_calls` 终态，写完成/失败/未知事件，提交。

新调用在开始事务中直接以 `running` 提交，不产生可观察的 `pending` 中间态。`pending`
状态仍保留在表结构中，供未来恢复路径或外部插入使用。该简化的安全性：开始事务提交前
崩溃则没有调用记录也不会执行工具；提交后崩溃则留下 `running`，由恢复对账转为
`uncertain`。事务边界与“执行前必须已持久化调用记录”的要求保持。

### G.2 幂等

- Run 内键：`sha256(run_id | step_logical_id | tool_name | canonical_json(params))`。
- `request_hash = sha256(tool_name | tool_version | canonical_json(params))` 与审批绑定。
- 已成功调用直接复用持久化结果，不重新执行。
- 失败调用默认返回缓存失败；只有显式 `retry_failed=True`、工具幂等且重试预算未耗尽
  时才认领新的 attempt。
- 相同幂等键/逻辑调用 ID 命中不同 `request_hash` 时抛出
  `ToolIdempotencyConflict`，不静默复用。
- 不同物理 attempt 写入独立 `tool_results` 行，`(tool_call_id, attempt_number)` 唯一，
  不覆盖历史。
- 每个 `PreparedToolCall` 记录认领时的 `retry_count`；`complete_call` 校验该认领令牌，
  防止同一 generation 内超时重试后的迟到旧 attempt 覆盖新 attempt。

### G.3 状态与 uncertain

| 状态 | 语义 | 恢复策略 |
|---|---|---|
| `pending` | 已登记、未开始 | 可认领；当前路径不产生可观察中间态 |
| `running` | 已开始、结果未知 | 同 generation 未超时拒绝重复；超时/旧 generation 转 uncertain |
| `completed` | 明确成功 | 复用结果 |
| `failed` | 明确失败 | 默认复用；显式重试且幂等/预算允许时新增 attempt |
| `timeout` | 客户端等待超时 | 归入 uncertain，不按 failed 自动重试 |
| `uncertain` | 结果未知 | 幂等工具可有界重试；非幂等工具不自动重试 |

工具超时、取消、租约接管均写 `uncertain`，不写 `failed`；`tool_results.outcome` 是
权威结果。测试覆盖成功、失败、超时、非幂等 uncertain 不重试、接管 uncertain 等。

### G.4 审计事件

- 事件类型：`tool_call_started`、`tool_call_completed`、`tool_call_failed`、
  `tool_call_uncertain`、`tool_call_rejected`。
- 使用 Run 级原子序号（`execution_runs.last_event_sequence` + 行锁），不引入 Task 级
  序号；未实现 SSE。
- 事件与业务写入同一事务；不记录完整参数、Provider 原始响应或密钥。

### G.5 拒绝路径

- 未注册工具 → 不执行，写 `failed` 审计 + `tool_call_rejected`。
- 非法参数 → 不执行，写 `failed` 审计 + `tool_call_rejected`。
- `requires_approval=true` 且本轮无审批链路 → 拒绝执行，写 `failed` 审计；
  **不模拟审批成功**。
- `high`/`critical` 风险（默认策略只允许 low/medium）→ 拒绝执行。
- `has_external_side_effects=true`（默认策略 `allow_external_side_effects=False`）
  → 拒绝执行，即使风险等级为 low。测试用外部副作用工具验证了该路径。

---

## H. Fencing 并发安全证据

真实 PostgreSQL 集成测试（`tests/integration/test_tool_execution_db.py`）覆盖：

1. `test_stale_lease_cannot_write_result_and_takeover_reconciles`
   - 旧 fence 创建 running 调用 → 新 owner 接管（generation +1）→ 旧执行者写结果被
     `LeaseConflictError` 拒绝，`tool_results` 为空。
   - 新执行者 `reconcile_stale_running` 把旧 running 调用写为 `uncertain`
     （`lease_taken_over`）。
   - 新执行者以新 generation 重试同一幂等调用，成功写入 attempt 2；
     `tool_calls.lease_generation` 更新为新 generation。
2. `test_reconcile_ignores_calls_of_current_generation`
   - 同一 generation 的 running 调用不会被恢复流程擅自改写。
3. `test_terminal_run_rejects_execution_writes`
   - Run 进入 cancelled 后，结果写入被 `InvalidStateError` 拒绝。
4. `test_expired_lease_rejects_result_write`
   - 租约过期但尚未接管时，写入被 `LeaseConflictError` 拒绝。
5. `test_events...` / `test_event_sequences_stay_contiguous_under_concurrency`
   - 两路并发调用的事件序号仍为连续 1..4，无重复、无空洞。
6. `test_concurrent_identical_calls_execute_only_once`
   - 同一幂等键的并发 `begin_call` 只有一个成功，另一个被拒绝；完成后再次调用复用
     持久化结果。
7. `test_result_transaction_failure_leaves_call_running`
   - 结果事务失败时调用保持 running、无结果行；由恢复对账转为 uncertain。
8. `test_start_transaction_failure_leaves_no_call`
   - 开始事务失败时没有 `tool_calls` 残留。
9. `test_cross_run_step_association_is_rejected`
   - 跨 Run 的 `step_id` 被拒绝。
10. `test_run_identity_mismatch_is_not_found`
    - 错误 user_id / task_id 返回 NotFound，不泄露存在性。
11. `test_late_completion_after_same_generation_retry_is_rejected`
    - 同一 generation 内超时重试后，迟到的旧 attempt 因 `retry_count` 认领令牌不匹配
      被 `LeaseConflictError` 拒绝，不能覆盖新认领；新 attempt 正常写入结果。

所有执行侧写入均通过 `SELECT ... FOR UPDATE` 锁定 `execution_runs` 行后校验
`(execution_owner, lease_generation)`、活动状态与数据库租约有效期，不是“独立 SELECT
后无条件写入”。

**证明边界**：证明的是工具记录与 Run 状态写入相对于租约接管是原子的；不证明外部工具
副作用 exactly-once。系统仍承诺 at-least-once 调度 + 幂等去重 + uncertain 语义。

---

## I. FakeTransport 契约测试

`tests/unit/test_provider_qwen.py` 使用 `FakeTransport`（httpx.MockTransport）脚本化
响应，不访问外网。覆盖：

- 普通文本响应、Tool Calling 单调用/多调用/正文+调用
- 消息序列转换、请求端点与 Header、最大输出 Token
- 缺失、空白、首尾空白、非字符串或超长 `tool_call_id` → `InvalidResponseError`，不重试、不自行生成协议 ID
- 重复 ID → 拒绝
- 非法 JSON 参数、非 object 参数 → `InvalidResponseError`，不重试
- 缺失 Usage → `usage_reported=false`，所有计数为 NULL，不写成 0
- 认证失败 401 → `AuthenticationError`，只请求一次
- 限流 429 + `Retry-After` → 有界退避后成功；`Retry-After` 受最大退避上限约束
- 5xx → 重试；超时 → 重试；重试预算耗尽 → `RetryBudgetExhaustedError`
- 非 JSON 成功响应、Schema 不符响应 → `InvalidResponseError`
- Tool Calling 能力未确认 → 在 HTTP 之前抛 `UnsupportedCapabilityError`
- 输出 Token 超过能力 → `InvalidRequestError`
- 客户端关闭、缺失配置、工厂关闭式失败
- 错误消息不包含 API Key

---

## J. 真实模型 Tool Calling 验证

**已执行并通过，状态 CLOSED。**

Batch 02-D 已确认协议、Base URL、请求路径、模型 ID 与能力（见 C.2），实现真实
`openai_compatible` Adapter。用户随后在本地 `backend/.env` 配置真实 API Key，并授权
有界真实模型测试。

执行命令：

```bash
cd backend
uv run python scripts/verify_qwen_tool_calling.py
-> EXIT=0
```

结果：

- Calculator 场景：模型两轮调用，自主发起 1 次 calculator Tool Call，工具结果 5187，
  持久化 1 条 ToolCall / 1 条 ToolResult / 2 条 Run 事件，Usage input=1081、
  output=86、total=1167，最终回答包含 5187。
- Current Time 场景：模型三轮调用，自主发起 2 次 get_current_time Tool Call
  （UTC 与 Asia/Shanghai），持久化 2 条 ToolCall / 2 条 ToolResult / 4 条 Run 事件，
  Usage input=1886、output=259、total=2145，最终回答说明 8 小时时差。
- 两个场景均为 `finish_reasons=['tool_calls', ..., 'stop']`，无 length、content_filter、
  error 或 unknown。
- 两个场景均在 4 次模型调用 / 4 次工具调用预算内；请求超时与重试预算未放宽。
- 验证数据在证据打印后按用户级联清理，未删除其他业务数据。

首次执行曾因**验证脚本自身的 Usage 累加缺陷**被误判为未上报 Usage；真实平台实际返回
了 Usage。修复缺陷并补充 Usage 语义回归测试后重跑通过（最终 10 项）。详见 Q 章。

**真实调用证据与数据库 ID 见 Q 章。**

---

## K. Token Usage 与成本语义

- `TokenUsage` 包含 `input_tokens`、`output_tokens`、`total_tokens`、`usage_reported`
  与平台附加计数 `extra`。
- 缺失 Usage → `usage_reported=false`，所有计数为 `None`；**不等于 0**。
- `total_or_none()` 只在输入/输出都已知时推导总量。
- 本批次未实现价格配置与成本计算：`TASKFORGE_QWEN_PRICING_JSON` 未落地，`tasks.total_cost`
  继续遵循 Batch 01 语义（未知为 NULL + `cost_status=unknown`），不使用 0 表示未知。
- 真实 Usage 已记录：Calculator 场景 1081 / 86 / 1167；Current Time 场景 1886 / 259 / 2145。
  两场景合计 input=2967、output=345、total=3312。
- 首次失败尝试的 Usage 因验证脚本缺陷被丢弃，未记录；不得估算或补造该次用量。
- Provider 重试可能带来额外 Token 费用，已通过 `max_retries` 与最大退避上界约束。

---

## L. 全量回归测试

### L.1 命令与结果

```bash
cd backend
uv lock --check                          -> Resolved 102 packages
uv run pytest -q                         -> 308 passed in 105.31s
uv run ruff check app tests migrations scripts -> All checks passed
uv run ruff format --check app tests migrations scripts -> 114 files already formatted
uv run mypy app                          -> Success: no issues found in 76 source files
uv run alembic check                     -> No new upgrade operations detected
uv run python -m app.agent.checkpoint_cli check -> checkpoint check: ok
```

```bash
cd frontend
npm run type-check                       -> 通过
npm run build                            -> 通过（仅 Vite chunk >500kB 提示，非错误）
```

说明：pytest 进程退出后，pgserver 在 atexit 中打印一条 `I/O operation on closed file`
日志；发生在全部测试完成与结果汇总之后，退出码为 0，不影响测试结果或数据库状态。

### L.2 测试构成

- 基线：144 passed（未删除、未跳过、未弱化）
- Batch 02 新增 122 项：
  - Provider Schema：14
  - Provider Qwen 契约/重试/错误/资源关闭：32
  - Tool Registry：7
  - Calculator：31
  - Current Time：8
  - 工具执行输出边界/错误截断：5
  - 真实 PostgreSQL 工具执行：25
- Batch 02-D 契约测试：29 项；最终审查补充严格 Tool Call ID 拒绝用例后为 32 项
- Usage 累加回归测试：10 项（含零 Token、全部缺失、部分缺失与互斥计数语义）
- 总数：144 + 122 + 32 + 10 = **308 passed**。
- 最终工具执行集成测试单独复跑（含统一 ToolResponse 断言）：**25 passed（35.62s）**。

### L.3 真实千问测试

已执行并通过（见 J、Q）。普通自动化回归不访问外网；真实验收由
`TASKFORGE_QWEN_INTEGRATION_TEST_ENABLED` 显式控制，验收后已恢复为 `false`。

### L.4 敏感信息扫描

- `backend/.env` 未被 Git 跟踪；仓库中无 `.env`、`credentials`、`secret` 文件被跟踪。
- `TASKFORGE_QWEN_API_KEY` 在源码、测试与文档中只作为变量名或空占位符出现；真实值仅
  存在于未跟踪的本地 `backend/.env`，未输出、未写入报告。
- 测试使用固定假值（如 `test-key-do-not-log`）；脚本示例使用
  `verification-placeholder`，均非真实凭据。
- 未发现 `ANTHROPIC_AUTH_TOKEN`、`ANTHROPIC_API_KEY`、`DASHSCOPE_API_KEY` 或
  `OPENAI_API_KEY` 被读取；文档中的这些名称仅用于声明禁止读取。
- 未发现 `sk-` 形式的长 Token 或 Authorization 头被写入源码、测试或文档。

---

## M. 数据库及 Checkpointer 状态

- 本批次**没有新增 Migration**；`alembic check` 显示无新升级操作。
- VM 开发库当前版本仍为 `0003_runtime_domain`。
- `python -m app.agent.checkpoint_cli check` 返回 `checkpoint check: ok`。
- 未修改 LangGraph checkpoint 表结构或存储格式。
- 未启动 Milvus；未修改 VM 容器、Volume 或其他项目数据库。
- 真实集成测试使用 pgserver 的真实 PostgreSQL 16，TRUNCATE 应用表并清理 checkpoint
  数据表，不依赖 SQLite 或 mock。

---

## N. 剩余问题及风险分级

| 编号 | 问题 | 等级 | 说明 / 缓解 |
|---|---|---|---|
| R-02-01 | API Key 仅保留在用户本地 | 低 | 已由用户本地配置；未进入仓库、日志或报告。真实验收后保留 Key 与 Provider 配置 |
| R-02-02 | 真实模型 Tool Calling 已验证 | 已关闭 | qwen3.7-plus 两场景通过；证据见 J、Q 章 |
| R-02-03 | 真实 Usage 已验证，成本未计算 | 低 | Usage 已记录（合计 total=3312）；无价格配置，成本保持 NULL / unknown |
| R-02-04 | 新调用不产生可观察 `pending` 中间态 | 低 | 开始事务直接提交 `running`；崩溃窗口由恢复对账覆盖，安全性不降低 |
| R-02-05 | 未实现 Coordinator/恢复扫描/心跳 | 中 | 属 Batch 03；当前 `reconcile_stale_running` 只提供工具层对账能力 |
| R-02-06 | 未实现审批执行链路 | 中 | 审批工具一律拒绝执行，不模拟成功；审批 API 属后续批次 |
| R-02-07 | 未实现 SSE/Run API | 低 | 后续 Batch 04；事件已按 Run 级序号持久化 |
| R-02-08 | 超时后的工具副作用可能已发生 | 中（设计内） | 统一 uncertain；幂等工具可有界重试，非幂等不自动重试 |
| R-02-09 | 同一逻辑调用在超时后可能重复执行 | 中（at-least-once） | 仅幂等工具有界重试；不宣称 exactly-once |
| R-02-10 | Windows 控制台中文输出可能显示为乱码 | 低 | 仅影响脚本终端显示，不影响异常类型、日志字段或数据库内容 |
| R-02-11 | 跨 Run 幂等复用未实现 | 低 | `cross_run_idempotency_key` 保留 NULL；当前只做 Run 内复用，避免在无 Coordinator 时引入跨 Run 结果映射歧义。该列与查询索引已预留，Batch 03 可按需接入 |

---

## O. 最终验收结论

**CLOSED。**

已完成：

- Provider 抽象、严格 Schema、错误分类、有界重试、能力校验、关闭式配置失败
- 千问 HTTP Provider 骨架与确定性 FakeTransport 契约测试
- **真实 OpenAI Compatible Adapter 实现与注册**，以及针对已确认端点的 32 项契约测试
- Tool Registry、Calculator、Current Time 与全部安全测试
- 工具调用两阶段持久化、幂等、参数冲突拒绝、uncertain、attempt 历史
- owner + lease_generation 原子 fencing 与真实 PostgreSQL 并发证据
- Run 级工具事件与连续序号
- 全量自动化回归、静态检查、迁移与 Checkpointer 检查、前端回归
- 文档同步与真实模型验证脚本
- 真实 qwen3.7-plus Tool Calling 两场景验收、真实 Token Usage 与数据库持久化证据

不得把尚未实现的完整 Agent Graph 描述为完整 Agent Runtime 已完成。按任务边界，本轮
停止在工作区，未执行任何 Git 提交、推送或历史修改，也未进入 Batch 03。

---

## P. Batch 02-D 收尾验收（A–M）

### P.A Git 基线

```text
git branch --show-current -> main
git rev-parse HEAD        -> a51cf2fb79bdef67c73922845d3001a5649a3b82
git log --oneline -5      -> a51cf2f feat(agent): 建立运行时持久化与隔离式检查点基础设施
                             5e55f01 文档（运行时）：确立“第 2 阶段第 1 批次”的设计基准
                             89ac023 feat(api): 新增对话、消息及任务管理功能
                             ee5f0de feat(infra): integrate Linux VM PostgreSQL/Redis for TaskForge
                             4ba6c13 docs: sync design docs to v1.2.0 and add Batch 01 report
git status --short        -> 包含 Batch 02 / Batch 02-D 未提交变更
```

- 未切换分支、未改写历史；未执行 `git add`、`git commit`、`git push`、`git reset`、
  `git clean` 或 `git checkout` 覆盖。
- `backend/.env` 未被 Git 跟踪（`.gitignore:25` 规则 `.env`）。

### P.B Adapter 实现文件

| 文件 | 变更 |
|---|---|
| `backend/app/providers/openai_compatible.py` | 新增真实 `OpenAICompatibleProtocolAdapter`；协议编解码、Usage 映射、Finish Reason 映射、HTTP 错误分类 |
| `backend/app/providers/factory.py` | `_CONFIRMED_ADAPTERS` 登记 `openai_compatible`；按 Settings 构造 Adapter；`FakeProtocolAdapter` 不进入生产注册表 |
| `backend/app/providers/qwen.py` | 错误信息中的 API Key 脱敏；默认 HTTP Client 禁止跟随重定向 |
| `backend/app/providers/exceptions.py` | 新增 `redact_provider_error`，同时清理消息与参数中的密钥 |
| `backend/app/providers/__init__.py` | 导出新 Adapter |
| `backend/tests/unit/test_provider_openai_compatible.py` | 当前 32 项契约测试（含严格 Tool Call ID 拒绝用例；MockTransport，不访问外网） |

实现边界：

- 不引入 OpenAI SDK 或其他新依赖；继续复用 `QwenProvider` 的 HTTP 生命周期、超时、
  重试、错误重试预算与能力检查。
- 未改动数据库模型、迁移、前端业务代码或公开 API。
- 未使用流式调用；构造函数显式拒绝 `stream=true`。
- 未内置 Base URL、模型 ID 或密钥；全部来自配置。

### P.C 接口配置（非秘密值）

`.env.example` 与本地 `backend/.env` 均已写入以下已确认值；本地 `.env` 保留了原有
DB / Redis / JWT 配置，未被覆盖。

| 变量 | 值 | 说明 |
|---|---|---|
| `TASKFORGE_QWEN_ENABLED` | `false` | 本地无 Key，保持关闭以避免配置校验失败 |
| `TASKFORGE_QWEN_API_PROTOCOL` | `openai_compatible` | 已确认协议 |
| `TASKFORGE_QWEN_BASE_URL` | `https://maas.qianwenaiapi.com/compatible-mode/v1` | 已确认端点 |
| `TASKFORGE_QWEN_CHAT_PATH` | `/chat/completions` | 已确认路径 |
| `TASKFORGE_QWEN_API_KEY` | 已由用户本地配置 | 未写入仓库、未输出；本轮验收后保留 |
| `TASKFORGE_QWEN_MODEL` | `qwen3.7-plus` | 主模型 |
| `TASKFORGE_QWEN_TOOL_MODEL` | `qwen3.7-plus` | 工具模型，与主模型相同 |
| `TASKFORGE_QWEN_TOOL_CALLING` | `true` | 已确认支持 |
| `TASKFORGE_QWEN_PARALLEL_TOOL_CALLS` | `false` | 本轮不主动请求并行 |
| `TASKFORGE_QWEN_TIMEOUT_SECONDS` | `60` | 请求超时 |
| `TASKFORGE_QWEN_MAX_RETRIES` | `3` | 有界重试预算 |
| `TASKFORGE_QWEN_MAX_OUTPUT_TOKENS` | `4096` | 最大输出 Token |
| `TASKFORGE_QWEN_INTEGRATION_TEST_ENABLED` | `false`（验收后恢复） | 真实验收默认关闭 |

真实 API Key 检查结果：`backend/.env` 中存在用户本地配置的 Key（存在性检查为 true，
未打印值）。未读取、未复制其他项目密钥，未要求用户在聊天窗口提供密钥。真实验收结束
后将 `TASKFORGE_QWEN_INTEGRATION_TEST_ENABLED` 恢复为 `false`，保留 Key 与正常 Provider
配置。

### P.D 模型能力

| 能力 | 状态 |
|---|---|
| Function Calling | 已确认支持；请求使用 OpenAI `tools[].function` |
| 多 Tool Call | 已确认支持；响应按顺序解析全部 `tool_calls` |
| 并行 Tool Calling | 接口参数支持；本轮发送 `parallel_tool_calls=false`，真实行为未验证 |
| 流式响应 | 平台支持；本轮不启用，`stream=false` |
| 流式 Usage | 平台支持；本轮不启用 |
| 结构化输出 | 未要求实现 |
| Tool Call ID | 平台必须返回非空字符串；缺失、空白、首尾空白、非字符串、超长或重复均拒绝；不在协议层生成 ID |
| Finish Reason | `stop` / `length` / `tool_calls` / `content_filter`；`function_call` 归一为 `tool_calls`；未知值 → `unknown` |
| Usage | `prompt_tokens` → `input_tokens`，`completion_tokens` → `output_tokens`，`total_tokens` 保留；缺失 → `usage_reported=false` |

### P.E 契约测试结果

```bash
cd backend
uv run pytest -q tests/unit/test_provider_openai_compatible.py
-> 32 passed
```

覆盖：

- 请求 URL、`Authorization: Bearer`、`Content-Type`、`Accept`
- 请求 JSON 包络：`model`、`messages`、`stream=false`、`enable_thinking=false`、
  `max_tokens`；无工具时不发送 `tools` 字段
- 文本响应、单 Tool Call、多 Tool Call 顺序、`content=null` + Tool Calls
- assistant 工具调用编码与 tool 消息回传编码
- `tool_choice` 与 `parallel_tool_calls` 转发
- 非法参数 JSON、非 object 参数、不支持的调用类型 → 拒绝
- 缺失、空白、首尾空白、非字符串或超长 ID → 拒绝；重复 ID → 拒绝
- Usage 缺失、完整映射、嵌套明细不重复计数
- `finish_reason=length` 保留、未知值受控映射
- 400 / 401 不重试；429 有界 `Retry-After` 重试；5xx 与超时重试；重试预算耗尽
- 400 响应体回显密钥时脱敏为 `[REDACTED]`
- 默认真实验收关闭；工厂只构造已确认协议；未确认协议仍关闭式失败
- 默认 HTTP Client 不跟随重定向

### P.F Calculator 真实验证

**已执行并通过。** 真实链路：用户任务 → Qwen `qwen3.7-plus` → 模型自主发起
calculator Tool Call → 工具执行 → PostgreSQL 持久化 → Tool Message 回传 → Qwen 最终
回答。工具真实结果 5187，最终回答包含 5187。完整数据库 ID、Usage 与事件序号见 Q 章。

### P.G Current Time 真实验证

**已执行并通过。** 模型在两次独立轮次中自主选择 `get_current_time`，分别获取 UTC 与
`Asia/Shanghai`；工具结果偏移为 0 与 28800 秒，两者相差约 2 秒；最终回答明确说明
8 小时时差，与工具证据一致。完整证据见 Q 章。

### P.H PostgreSQL 审计状态

- 真实验收在清理前读取并打印了 Task / Run / ToolCall / ToolResult 尝试记录 / Run 事件
  序号；两类数据均已真实持久化（Calculator 1+1+2，Current Time 2+2+4）。
- 验证结束后按 `qwen-verify-*` 用户级联清理专属数据，未删除用户通过 Apifox 创建的
  其他业务数据。
- 自动化集成测试使用真实 PostgreSQL 16（pgserver）：**25 passed**，覆盖两阶段持久化、
  幂等、参数冲突、`uncertain`、attempt 历史、Run 事件与 fencing。
- `alembic check` → `No new upgrade operations detected`；本批次无新迁移。
- 开发库版本仍为 `0003_runtime_domain`；checkpoint 检查返回 `checkpoint check: ok`。

### P.I 实际 Token Usage

真实 Usage 已记录：Calculator input=1081、output=86、total=1167；Current Time
input=1886、output=259、total=2145；合计 input=2967、output=345、total=3312。
首次失败尝试的 Usage 因脚本缺陷被丢弃，未估算、未补造。成本无价格配置，保持
NULL / `unknown`。

### P.J 全量回归结果

```bash
backend:
  uv lock --check                 -> Resolved 102 packages
  uv run pytest -q                -> 308 passed
  uv run ruff check ...           -> All checks passed
  uv run ruff format --check ...  -> 114 files already formatted
  uv run mypy app                 -> Success: no issues found in 76 source files
  uv run alembic check            -> No new upgrade operations detected
  checkpoint_cli check            -> checkpoint check: ok

frontend:
  npm run type-check              -> 通过
  npm run build                   -> 通过（仅 chunk 大小提示）
```

测试总数：144 基线 + 122 Batch 02 + 32 Batch 02-D 契约 + 10 Usage 语义回归 =
**308 passed**。未删除、未跳过、未弱化任何测试。

### P.K 失败、重试与预算

- 首次真实执行：5 次模型调用 / 3 次工具调用；工具链路两场景均成功，但脚本错误地把
  Usage 判为缺失，退出码 1。根因是 `_add_usage` 以 `unreported` 作为初始累计值，
  导致首轮之后永远返回 unknown；平台实际返回了 Usage。
- 修复 `_add_usage` 后重跑：5 次模型调用 / 3 次工具调用，两场景通过，退出码 0。
- 每个场景均未超过 4 次模型调用 / 4 次工具调用；未放宽超时、输出 Token 或重试预算。
- 两次执行合计真实模型调用 10 次、工具调用 6 次；首次执行的 Usage 无法恢复。
- 请求重试：0 次；未触发 429、5xx 或超时。

### P.L 剩余问题

| 编号 | 问题 | 等级 | 说明 |
|---|---|---|---|
| R-02-D-01 | 首次执行的 Usage 丢失 | 低 | 脚本缺陷导致，未记录该次用量；不影响第二次验收证据 |
| R-02-D-02 | 并行 Tool Calling 真实行为未专门验证 | 低 | 本轮发送 `parallel_tool_calls=false`；单轮多调用解析有契约测试 |
| R-02-D-03 | 成本未计算 | 低 | 无价格配置，保持 NULL / unknown |
| R-02-D-04 | 缺失 `tool_call_id` 的协议处理 | 已关闭 | 审查后改为严格拒绝，不在协议层生成 ID；见 R 章 |
| R-02-D-05 | pgserver 退出时打印关闭日志错误 | 低 | 测试完成后 atexit 噪声，退出码 0，不影响结果 |

### P.M 最终验收状态

**CLOSED。**

- 真实协议 Adapter、工厂注册、配置与 32 项契约测试已完成。
- 真实 qwen3.7-plus 模型 Tool Calling 两场景通过：Calculator 5187，Current Time
  UTC / Asia/Shanghai 与 8 小时时差。
- 真实 Token Usage、PostgreSQL ToolCall/ToolResult/Run 事件与执行尝试记录均已获取。
- 验收后已将 `TASKFORGE_QWEN_INTEGRATION_TEST_ENABLED` 恢复为 `false`，保留本地 Key
  与正常 Provider 配置。
- 未执行任何 Git 提交、推送或历史修改；未进入 Batch 03。

---

## Q. 真实模型验收执行记录（2026-11-27）

### Q.1 Git 基线

```text
git branch --show-current -> main
git rev-parse HEAD        -> a51cf2fb79bdef67c73922845d3001a5649a3b82
git log --oneline -3      -> a51cf2f feat(agent): 建立运行时持久化与隔离式检查点基础设施
                             5e55f01 文档（运行时）：确立“第 2 阶段第 1 批次”的设计基准
                             89ac023 feat(api): 新增对话、消息及任务管理功能
```

任务描述给出的期望 HEAD 为 `e27fee6`，实际检查为 `a51cf2f`；按“以实际检查为准”记录。
工作区包含 Batch 02 未提交成果，全部保留。未执行任何 Git 写操作。

### Q.2 开工检查

- `TASKFORGE_QWEN_API_KEY`：存在（只检查存在性，未打印值）。
- `TASKFORGE_QWEN_ENABLED`：`true`（验收期间）。
- `TASKFORGE_QWEN_INTEGRATION_TEST_ENABLED`：`true`（验收期间），验收后恢复为 `false`。
- 模型：`qwen3.7-plus`；工具模型：`qwen3.7-plus`。
- Base URL 与此前确认值一致：`https://maas.qianwenaiapi.com/compatible-mode/v1`；
  路径 `/chat/completions`；协议 `openai_compatible`。
- PostgreSQL：`PostgreSQL 16` 连接成功。
- Redis：`PING` 成功。
- Checkpointer：`checkpoint check: ok`。
- 未读取其他项目凭据，未输出 Key、Authorization 头或完整请求体。

### Q.3 真实模型调用结果

最终执行（修复 Usage 累加缺陷后）：

```text
EXIT=0
[math] 2 轮: finish_reasons=['tool_calls', 'stop']
[time] 3 轮: finish_reasons=['tool_calls', 'tool_calls', 'stop']
```

- 模型自主选择工具；请求始终 `tool_choice=auto`，未强制指定工具。
- 未修改模型响应，未伪造 Tool Calling，未放宽结果断言。
- 两场景均通过工具执行服务持久化，未绕过 Fencing。
- 首次执行（退出码 1）的失败原因是验证脚本 `_add_usage` 缺陷，不是模型或平台；
  平台实际返回了 Usage。修复后补充 Usage 语义回归测试（当时 6 项，审查后累计 10 项）并重跑。

### Q.4 Calculator 验收证据

| 项 | 值 |
|---|---|
| Task ID | `7cf9170e-ff54-4546-b4cd-9abbea7c6f8f` |
| Run ID | `6fd8e0bd-700c-4407-a125-f73667bb118d` |
| 模型调用 | 2 次 |
| request_id | `chatcmpl-ac82941f-3e8e-9c46-baf3-30371a73b52e`、`chatcmpl-cc0f6511-c278-9f5a-a503-9a50205d5c6a` |
| finish_reason | `tool_calls` → `stop` |
| Tool Call ID（本地） | `1aea7a78-9719-4869-9af5-f65ea526df7b` |
| Tool Call ID（模型） | `call_59402d6b5ca54dc0b62a66df` |
| 工具名称 | `calculator` |
| 工具参数（工具结果回显） | `expression="(128 * 36) + 579"` |
| 工具状态 | `completed`；`retry_count=0`；attempt 1 `succeeded` |
| 工具结果 | `value=5187`、`value_type=int`、`precision=exact_integer`、`display="5187"` |
| 持久化 | ToolCall 1、ToolResult 1 |
| Run 事件 | `(1, tool_call_started)`、`(2, tool_call_completed)` |
| Token Usage | input=1081、output=86、total=1167 |
| 最终回答 | 根据计算工具的结果，(128 × 36) + 579 = **5187**。 |

### Q.5 Current Time 验收证据

| 项 | 值 |
|---|---|
| Task ID | `46ec543c-94f4-41c6-96dc-38160a09af38` |
| Run ID | `f769bb84-1bdd-45a1-a4e0-f96c10e7f313` |
| 模型调用 | 3 次 |
| request_id | `chatcmpl-0b9e68e0-fbc3-99ef-b0c2-a64eb817534e`、`chatcmpl-42ebbb91-5019-942a-b4a6-31b0dce20be2`、`chatcmpl-7a455fb0-fc34-9f2c-923c-9b1c0f1b1bcb` |
| finish_reason | `tool_calls` → `tool_calls` → `stop` |
| 工具 1 | `get_current_time`，ID `e60219fc-8ee9-47e0-86c2-007c50209774`，模型 ID `call_f6f633b75fe34577969d44ab` |
| 工具 1 结果 | `timezone=UTC`，`iso8601=2026-11-27T09:41:57.017968+00:00`，`utc_offset_seconds=0` |
| 工具 2 | `get_current_time`，ID `1ef518d3-43ab-43fd-926d-a6da5dd723f0`，模型 ID `call_8663660ebeed487fa248d062` |
| 工具 2 结果 | `timezone=Asia/Shanghai`，`iso8601=2026-11-27T17:41:59.094003+08:00`，`utc_offset_seconds=28800` |
| 状态与尝试 | 均 `completed`；`retry_count=0`；attempt 1 `succeeded` |
| 持久化 | ToolCall 2、ToolResult 2 |
| Run 事件 | `(1, tool_call_started)`、`(2, tool_call_completed)`、`(3, tool_call_started)`、`(4, tool_call_completed)` |
| Token Usage | input=1886、output=259、total=2145 |
| 最终回答 | 明确给出 UTC 与 Asia/Shanghai 时间、偏移量 28800 秒，并说明 Asia/Shanghai 比 UTC 快 8 小时 |

两次时间查询相差约 2.076 秒，属于允许的秒级差异；UTC 与 Asia/Shanghai 的偏移正确。

### Q.6 PostgreSQL 工具持久化证据

- 证据在清理前直接从 PostgreSQL 读取，包含 Task / Run ID、ToolCall 主键、模型
  `tool_call_id`、工具名、状态、`retry_count`、尝试序号/结果、Run 事件序号。
- Calculator：1 条 ToolCall、1 条 ToolResult、2 条 Run 事件。
- Current Time：2 条 ToolCall、2 条 ToolResult、4 条 Run 事件。
- 验证结束后按 `qwen-verify-*` 用户级联清理；未删除其他业务数据。
- `alembic check`：无新迁移；开发库版本 `0003_runtime_domain`。
- 自动化集成测试（真实 PostgreSQL 16）：25 passed。

### Q.7 Token Usage

| 场景 | input | output | total |
|---|---|---|---|
| Calculator | 1081 | 86 | 1167 |
| Current Time | 1886 | 259 | 2145 |
| 合计 | 2967 | 345 | 3312 |

首次失败尝试的 Usage 被脚本缺陷丢弃，未记录、未估算。无价格配置，成本保持
NULL / `unknown`，不编造金额。

### Q.8 实际调用次数与预算

| 执行 | 模型调用 | 工具调用 | 结果 |
|---|---|---|---|
| 第 1 次（脚本缺陷） | 5 | 3 | EXIT=1，Usage 误判 |
| 第 2 次（修复后） | 5 | 3 | EXIT=0，两场景通过 |
| 合计 | 10 | 6 | — |

每个场景最大预算为 4 次模型调用 / 4 次工具调用，实际未超限；未扩大输出 Token、
超时或重试预算。请求重试 0 次。

### Q.9 新增或修改文件

- `backend/scripts/verify_qwen_tool_calling.py` — 增加清理前的数据库证据采集与打印；
  修复 `_add_usage` 初始累计值缺陷；审查后补充清理失败处理；保持原有校验标准与预算不变。
- `backend/app/providers/openai_compatible.py` — 审查后将缺失、空白、首尾空白、非字符串、
  超长 `tool_call_id` 一律拒绝，并包装为 `InvalidResponseError`；不再生成协议 ID。
- `backend/app/providers/schemas.py` — 更新 `ToolCall` 文档，明确生产适配器不得生成 ID。
- `backend/tests/unit/test_provider_openai_compatible.py` — 当前 32 项契约测试，新增严格
  Tool Call ID 拒绝用例。
- `backend/tests/unit/test_verify_qwen_usage.py` — 当前 10 项 Usage 语义回归测试。
- `backend/tests/conftest.py`、`tests/unit/{test_settings,test_security,test_provider_qwen}.py`
  — 测试构造 `Settings` 时使用 `_env_file=None`，避免单元测试读取开发者本地 `.env`。
  真实 Key 写入本地后，两个旧测试因读取 `.env` 而失败；这是测试隔离缺陷，不是产品缺陷。
- `docs/PHASE_02_BATCH_02_REPORT.md` — 本报告。
- `backend/.env`（未跟踪）— 验收后将 `TASKFORGE_QWEN_INTEGRATION_TEST_ENABLED`
  恢复为 `false`；保留用户 Key 与 Provider 配置，未写入仓库。
- `README.md`、`docs/PHASE_02_DESIGN.md` — 状态更新为 CLOSED。

### Q.10 回归测试结果

```bash
cd backend
uv lock --check                          -> Resolved 102 packages
uv run pytest -q                         -> 308 passed in 105.31s
uv run ruff check app tests migrations scripts -> All checks passed
uv run ruff format --check app tests migrations scripts -> 114 files already formatted
uv run mypy app                          -> Success: no issues found in 76 source files
uv run alembic check                     -> No new upgrade operations detected
uv run python -m app.agent.checkpoint_cli check -> checkpoint check: ok
```

前端本轮未修改，保留此前 `npm run type-check` 与 `npm run build` 通过证据。

首次修复后全量运行曾出现 2 项失败（`test_provider_configuration_status_reports_missing_fields`、
`test_integration_flag_requires_enabled_provider`）：真实 Key 写入本地 `.env` 后，这两个
单元测试读取了开发者本地配置。已让测试构造 `Settings` 时使用 `_env_file=None`，恢复
测试隔离后全量通过；没有删除、跳过或弱化断言。

### Q.11 剩余问题

| 编号 | 问题 | 等级 | 说明 |
|---|---|---|---|
| R-02-E-01 | 首次执行 Usage 丢失 | 低 | 脚本缺陷；未记录、未估算该次用量 |
| R-02-E-02 | 并行 Tool Calling 未专门验证 | 低 | 本轮 `parallel_tool_calls=false`；多调用解析有契约测试 |
| R-02-E-03 | 成本未计算 | 低 | 无价格配置，保持 NULL / unknown |
| R-02-E-04 | 缺失 `tool_call_id` 的协议处理 | 已关闭 | 已改为生产适配器严格拒绝；虚构测试协议保留独立行为 |
| R-02-E-05 | pgserver 退出日志噪声 | 低 | 测试完成后 atexit 输出，退出码 0 |

### Q.12 最终验收状态

**CLOSED。**

两个真实场景均通过，真实 Usage、工具持久化、执行尝试与 Run 事件证据齐全。真实 API
Key 未写入仓库、未输出；`TASKFORGE_QWEN_INTEGRATION_TEST_ENABLED` 已恢复为 `false`。
未执行 Git 写操作，未进入 Batch 03。

---

## R. 最终代码审查记录（归档前）

### R.A Git 提交来源与当前基线

```text
git branch --show-current -> main
git rev-parse HEAD        -> a51cf2fb79bdef67c73922845d3001a5649a3b82
git show -s a51cf2f       -> luffy-111, AuthorDate 2026-11-25 18:41:13 +0800,
                             CommitDate 2026-11-25 18:43:37 +0800
git merge-base HEAD e27fee6 -> 5e55f012c4329c331e763bbe1dd896c44db796fe
git rev-parse a51cf2f^{tree} e27fee6^{tree}
  -> 7d723c922902ac08b2109f165ea50baca58398b6（两者相同）
```

- `e27fee6` 存在，但**不是当前 HEAD 的祖先**；`a51cf2f` 与 `e27fee6` 的树完全相同。
- reflog 显示 `a51cf2f` 由 PyCharm Git 插件于 2026-11-25 18:43:37 改写自 `e27fee6`
  （英文提交信息改为中文）。这是本项目此前的提交操作，不是本轮修改。
- `a51cf2f` 是 Batch 01 的运行时持久化与检查点提交；不包含 Batch 02 的 Provider、
  Tool、Tool Execution 或验证脚本。
- 本轮所有 Git 命令均为只读；未执行 add、commit、push、reset、clean 或历史改写。

### R.B 已提交和未提交变更清单

已提交（仅 `a51cf2f` 及更早 Batch 01 内容）：运行时模型、Repository、Checkpoint、
配置与健康检查等；**没有 Batch 02 文件**。

未提交（当前工作区）：

- 新增：`app/providers/*`、`app/tools/*`、`app/services/tool_execution.py`、
  `scripts/verify_qwen_tool_calling.py`、Batch 02 单元/集成测试、本报告。
- 修改：`.env.example`、`README.md`、`backend/app/core/config.py`、
  `backend/tests/{conftest.py,unit/test_security.py,unit/test_settings.py}`、
  `docs/{AGENT_DESIGN,ARCHITECTURE,DEVELOPMENT,PHASE_02_DESIGN,SECURITY}.md`。
- 暂存区为空；`git diff --check` 退出码 0（仅有平台 CRLF 提示，无空白错误）。
- 未发现与本批次无关的修改；`backend/.env` 未跟踪。

### R.C Tool Call ID 审查结论

审查文件：`openai_compatible.py`、Provider Schema、`tool_execution.py`、
`repositories/tool_call.py` 与相关测试。

修复后的实际行为：

| 输入 | 行为 |
|---|---|
| 缺失 `id` | `InvalidResponseError`，不重试 |
| `""` / 全空白 | `InvalidResponseError` |
| 首尾空白（如 `" call-1 "`） | `InvalidResponseError`，不静默裁剪 |
| 非字符串（数字、对象等） | `InvalidResponseError` |
| 超过 255 字符 | `InvalidResponseError`（不再泄漏 Pydantic 异常） |
| 同响应内重复 ID | `InvalidResponseError` |
| 合法非空 ID | 接受，`id_generated=False` |

- 生产适配器**不再生成** `gen-*` 协议 ID；`id_generated` 仅保留给虚构测试协议，
  `FakeProtocolAdapter` 不注册为生产 Adapter。
- 内部数据库主键仍为独立 UUID；`model_tool_call_id` 只保存平台返回的 ID；
  `logical_call_id` 由 Run、轮次、位置与模型 ID 派生，不冒充平台关联 ID。
- 工具消息回传使用平台原始 ID；不再可能出现“平台未返回 ID 却回传本地生成 ID”的
  情况。
- 幂等键与 `request_hash` 不依赖平台 ID 的生成逻辑；审计、恢复与重复检测不受影响。
- 影响范围仅在 Provider 协议边界；未修改数据库结构、Tool Execution 事务或 Fencing。

### R.D Usage 累计语义审查结论

`_add_usage` 现在区分：

| 状态 | 结果 |
|---|---|
| 尚未累计任何模型调用 | `None` |
| 首次已知 Usage | 直接采用 |
| 多次已知 Usage | 按计数逐项相加，保留 `extra` |
| 任一轮缺失 Usage | 整体 `unreported`，不把部分用量描述为完整总量 |
| 全部 Usage 未报告 | `None` / `unreported`，验收失败 |
| 合法零 Token | 保留 `0`，不被当作缺失 |
| 计数互不重叠、无法形成合法总量 | 保守降级为 `unreported` |

10 项回归测试覆盖上述语义；真实验收的 1081/86/1167 与 1886/259/2145 数据未受影响。

### R.E 验证脚本清理安全性

- `_cleanup` 只按本轮创建后保存在内存中的精确 `user_id` 删除用户，不按
  `qwen-verify-*` 名称前缀匹配；Task / Run / ToolCall / ToolResult / Event 通过外键
  级联清理。
- 脱敏证据（Task/Run ID、ToolCall ID、状态、尝试、事件序号、Usage）在清理前读取并
  打印；清理发生在 `finally` 中。
- 清理失败现在会被捕获，打印异常类型与截断消息，设置退出码 1，并继续关闭 Provider
  与数据库连接；不会静默忽略。
- 两名并发验证进程各自持有独立 `user_id`，不会互相删除对方数据。

### R.F 凭据安全性

- `backend/.env` 被 `.gitignore` 的 `.env` 规则忽略，`git ls-files` 为 0。
- Git 差异中的 `TASKFORGE_QWEN_API_KEY` 只有空占位符；未出现真实值。
- 源码、测试、日志、报告与提交中未发现 `sk-` 长 Token 或硬编码 Bearer。
- `TASKFORGE_QWEN_INTEGRATION_TEST_ENABLED=false`，普通 pytest 不访问真实模型。
- 正常 Provider 配置、模型与用户本地 Key 保留；未输出任何秘密值。

### R.G 已确认缺陷及修复

1. **协议 ID 生成缺陷（本轮修复）**：生产适配器此前在平台未返回 `tool_call_id` 时
   生成 `gen-*` 并回传，缺少平台协议依据。已改为严格拒绝，并补充缺失、空白、
   首尾空白、非字符串、超长与重复 ID 测试。
2. **异常类型泄漏（本轮修复）**：超长 ID 或非法名称此前可能抛出未包装的 Pydantic
   `ValidationError`；现在统一为 `InvalidResponseError`。
3. **清理失败处理（本轮修复）**：清理异常此前会跳过资源关闭；现在捕获、报告、
   设置非零退出码并继续关闭资源。
4. **Usage 互斥计数（本轮加固）**：无法构成合法总量时保守降级为 `unreported`。
5. 此前已修复：`_add_usage` 初始累计值缺陷、单元测试读取本地 `.env` 的隔离缺陷。

### R.H 最终测试结果

```bash
cd backend
uv lock --check                          -> Resolved 102 packages
uv run pytest -q                         -> 308 passed in 105.31s
uv run ruff check app tests migrations scripts -> All checks passed
uv run ruff format --check app tests migrations scripts -> 114 files already formatted
uv run mypy app                          -> Success: no issues found in 76 source files
uv run alembic check                     -> No new upgrade operations detected
uv run python -m app.agent.checkpoint_cli check -> checkpoint check: ok
```

本轮未发起真实模型请求，未消耗模型 API 余额。前端未修改，保留此前 type-check /
build 通过证据。

### R.I 剩余风险

| 编号 | 风险 | 等级 | 说明 |
|---|---|---|---|
| R-02-R-01 | 虚构测试协议仍会生成 ID | 低 | `FakeProtocolAdapter` 只用于测试，未注册为生产 Adapter |
| R-02-R-02 | `id_generated` 字段仍保留 | 低 | 生产路径恒为 `false`；Schema 文档已明确测试专用 |
| R-02-R-03 | 未拒绝 ID 中间空白 | 低 | 已拒绝首尾空白与非字符串；中间空白不属于本次协议确认范围 |
| R-02-R-04 | 未重新执行真实模型验收 | 低 | 本轮仅代码审查；改动位于响应校验，真实契约测试已覆盖 |
| R-02-R-05 | pgserver 退出日志噪声 | 低 | 测试完成后 atexit 输出，退出码 0 |

### R.J 归档结论

**允许正式归档 Batch 02。** 功能验收 CLOSED，协议 ID 与清理安全问题已修复，
308 项测试、静态检查、迁移与 Checkpointer 检查全部通过。归档提交仍需用户明确授权；
本轮未执行任何 Git 写操作，未进入 Batch 03。
