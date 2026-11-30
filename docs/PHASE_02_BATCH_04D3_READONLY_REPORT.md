# Phase 02 · Batch 04-D-3-R — 真实 Qwen 综合验收 · 只读准入预检报告

| 项目 | 内容 |
|---|---|
| 日期 | 2026-11-30 |
| 状态 | **READY（仅限进入 04-D-3-P 准备阶段）** |
| Token 预算状态 | **TOKEN_HARD_CAP_NOT_PROVEN** |
| 04-D-3-W | **不放行**；须先完成 P 并取得用户单独授权 |
| 真实 Qwen 调用 | **0 次** |
| 本轮写入 | 仅本报告 |

---

## A. Git 基线及 04-D-2 归档状态

| 检查 | 实际结果 |
|---|---|
| 分支 | `main` |
| HEAD | `1b6ed2988c8583cdf7d8287c8e79027a53109a10` |
| 最新提交 | `test(agent)：完成确定性运行时验收及证据归档` |
| 前序提交 | `2886cb2`、`0971bba`、`61ce6c2`、`4e5c7e8` |
| 工作区 | 干净；`git status --short`、`git diff --stat`、`git diff --cached --stat`、`git diff --check` 均为空 |
| 04-D-2 | 已提交并归档；E-1 至 E-6 证据收口已包含在 HEAD |
| `backend/.env` | 未跟踪；由 `.gitignore:25` 忽略；本轮未读取 |

历史门禁仍为：后端 **661 passed**、Vitest **246 passed**、Playwright **34 passed**、
Ruff 200 files、mypy 123 files、`uv lock` 102 packages、Alembic head
`0003_runtime_domain`。04-D-2 收口新增 2 个后端测试，预计下一次全量为 663；
**本轮未运行全量，不宣称 663 passed**。E-1/E-5/E-6 专项 3 passed、E-5 复跑 1 passed
仍为已归档历史结果。

---

## B. 真实 Qwen Provider 架构

| 层 | 文件 / 函数 | 事实 |
|---|---|---|
| Runtime 装配 | `backend/app/agent/runtime.py:102-132` | `GraphExecutionHandler` 创建 Planner、SemanticVerifier、Replanner，共用同一个 `BaseProvider` |
| 生产装配 | `backend/app/agent/runtime_factory.py:38-68` | `build_runtime_components` 校验 Provider 就绪后调用 `build_provider(settings)`，再创建真实 Handler |
| Provider 工厂 | `backend/app/providers/factory.py:83-125` | 仅登记 `openai_compatible`；配置缺失、协议未确认或 Adapter 不存在时 fail-closed |
| Provider | `backend/app/providers/qwen.py:56-254` | 有界重试 HTTP Provider；Base URL、路径、模型、Key 全部来自显式配置 |
| Adapter | `backend/app/providers/openai_compatible.py` | 只负责线上格式：Bearer、messages/tools/tool_calls、`stream=false`、`enable_thinking=false`、usage 解析 |
| 契约 | `backend/app/providers/base.py` | `BaseProvider.chat_completion` 与 `AttemptGuard`；控制面异常不得被 Provider 重试 |
| 配置 | `backend/app/core/config.py:195-256` | 无真实默认值；`TASKFORGE_QWEN_*` 全部由环境显式提供 |

### B.1 配置来源

| 项 | 来源 | 当前默认 |
|---|---|---|
| 协议 | `TASKFORGE_QWEN_API_PROTOCOL` | 空；必须显式 `openai_compatible` |
| Base URL | `TASKFORGE_QWEN_BASE_URL` | 空；仓库模板为 `https://maas.qianwenaiapi.com/compatible-mode/v1` |
| Chat Path | `TASKFORGE_QWEN_CHAT_PATH` | 空；模板为 `/chat/completions` |
| 模型 | `TASKFORGE_QWEN_MODEL` | 空；历史/模板为 `qwen3.7-plus` |
| API Key | `TASKFORGE_QWEN_API_KEY`（`SecretStr`） | 空 |
| Tool Calling | `TASKFORGE_QWEN_TOOL_CALLING` | `None`（未确认，绝不默认 True） |
| 并行工具 | `TASKFORGE_QWEN_PARALLEL_TOOL_CALLS` | `false` |
| 超时 | `TASKFORGE_QWEN_TIMEOUT_SECONDS` | `60.0` |
| Provider 重试 | `TASKFORGE_QWEN_MAX_RETRIES` | `3` |
| 单次输出 | `TASKFORGE_QWEN_MAX_OUTPUT_TOKENS` | `4096` |
| 工具模型 | `TASKFORGE_QWEN_TOOL_MODEL` | 配置存在，但当前 Runtime 未使用（单模型路由） |

模型 ID、Base URL、路径与 Key 均无生产硬编码；`qwen3.7-plus` 与历史端点只出现在
`.env.example`、测试与文档中。工厂与启动门禁在缺项时拒绝启动，不会静默使用其他模型。

### B.2 协议兼容性

| 项 | 源码行为 | 证据/待验证 |
|---|---|---|
| OpenAI 兼容 chat/completions | `build_payload` 生成 `model/messages/stream/enable_thinking/max_tokens` | Batch 02 真实调用已通过 |
| `stream=false` | Adapter 构造时强制 `stream=False`；传入 true 直接拒绝 | 已实现 |
| `enable_thinking` | 固定 `False` | 已实现；平台是否仍产生隐藏推理 Token 未证明 |
| `tool_choice` | 有工具时 `request.tool_choice or "auto"` | 已实现 |
| `parallel_tool_calls` | 固定 `False` | Batch 02 记录平台仍可能一次返回多个 tool_calls |
| 结构化 JSON | 仅提示词约束，不是平台原生 structured output | 模型输出仍按严格 Pydantic Schema 校验 |
| Planner/Verifier/Replanner Schema | 分别为 `ExecutionPlan`、`SemanticOutput`、`ExecutionPlan` 严格校验 | 非法 JSON/Schema 受控失败，不重试同一响应 |
| `max_tokens` | 请求参数，默认 4096；不能超过声明能力 | 平台是否对所有可计费生成 Token 生效未证明 |
| `finish_reason` | 允许集合；未知映射 `unknown`，不静默当 stop | 已实现 |
| Usage | `prompt/completion/total`；缺失返回 unreported，不伪造 0 | 已实现 |
| 工具调用 ID | 必须非空、无首尾空白、≤255、无重复；不接受模型生成补全 | 已实现 |

历史真实调用只证明了实际使用过的请求组合；未使用的可选参数不能视为已确认平台能力。

---

## C. 实际 HTTP 尝试调用链

```text
Task/Run 被 Coordinator 领取
  → GraphExecutionHandler.run
  → planning / replanning / semantic_verification 节点
  → Planner.plan / Replanner.replan / SemanticVerifier.verify
  → provider.chat_completion(request, attempt_guard=RunBudgetGuard.view(purpose))
  → QwenProvider.chat_completion
      → adapter.build_payload() 一次
      → adapter.build_headers() 一次
      → for attempt in 1..(max_retries + 1):
          attempt_guard.before_attempt()        # 持久化预占
          httpx.AsyncClient.post(json=payload)  # 一次实际 HTTP 尝试
          attempt_guard.after_attempt() 或 after_failed_attempt()
  → httpx.AsyncHTTPTransport → 实际网络
```

| 检查项 | 实际实现 |
|---|---|
| 精确入口 | `QwenProvider.chat_completion`（`qwen.py:117-189`） |
| 单次 HTTP | `QwenProvider._attempt`（`qwen.py:191-230`）→ `AsyncClient.post` |
| 每次尝试预占 | `before_attempt` 在 `_attempt` 之前（`qwen.py:142-150`） |
| 请求序列化 | `adapter.build_payload`（`openai_compatible.py:118-134`），重试复用同一 payload |
| 请求头 | `adapter.build_headers`（`openai_compatible.py:111-116`）；Bearer Key |
| HTTP Client | 构造时创建 `httpx.AsyncClient(timeout=..., follow_redirects=False)`；可注入 |
| Client 生命周期 | Provider 拥有时 `aclose()`；RuntimeComponents 关闭 Handler 时关闭 |
| redirects | **关闭**；不会把 Authorization 跟随到其他主机 |
| transport 重试 | httpx 默认 transport 不重试；代码未配置 transport retries |
| Provider 重试 | `attempts = max_retries + 1`，默认 **4 次实际 HTTP**/逻辑调用 |
| 其他 HTTP 路径 | 生产 Runtime 中模型调用仅经上述 Provider；工具无网络调用 |

### C.1 关键结论

**一次 Provider 逻辑调用最多对应 `max_retries + 1` 次实际 HTTP 尝试**，默认 4 次。
现有 `RunBudgetGuard` 已按“每次 HTTP 尝试”预占，而不是按逻辑方法调用计数；证据：
`test_guard_reserves_before_first_send_and_each_retry`、
`test_thirty_attempts_allowed_and_thirty_first_is_never_sent`。

因此真实“实际 HTTP 尝试”可通过 `TASKFORGE_MAX_LLM_CALLS` 在单 Run 内限制为 6；
但该预算**不包含**批次级账本，也不预留 Token 上界。

---

## D. Adapter 重试、Usage 与错误语义

### D.1 重试分类

| 错误 | 源码映射 | 是否重试 |
|---|---|---|
| 401/403 | `AuthenticationError` | 否 |
| 400/404/409/422 | `InvalidRequestError` | 否 |
| 408 | `ProviderTimeoutError` | 是 |
| 429 | `RateLimitError` | 是；`Retry-After` 有界 |
| 5xx | `ProviderUnavailableError` | 是 |
| 连接/读取/写入超时 | `ProviderTimeoutError` | 是 |
| 其他 HTTP 状态 | `InvalidResponseError` | 否 |
| 非法 JSON/缺字段/Schema 不符 | `InvalidResponseError` | 否 |
| 预算/期限/租约/停机/持久化异常 | 控制面异常（非 `ProviderError`） | 否；Provider 不会吞掉或重试 |
| 重试耗尽 | `RetryBudgetExhaustedError` | 不再重试 |

退避：`base=1s` 指数增长，封顶 30s；`Retry-After` 优先且有界；若
`AttemptPermit.deadline_monotonic` 剩余时间更短，等待被压缩到剩余时间。

### D.2 超时

- httpx 超时同时覆盖连接/读取/写入，单次 `timeout_seconds` 可被 Run Deadline 缩小。
- Planner/Replanner/Verifier 外层另有 `asyncio.timeout(step_timeout_seconds)`。
- 超时只说明客户端放弃等待；**平台是否已处理并计费不可知**，必须按“可能已发送”保守处理。

### D.3 Usage 语义

| 平台响应 | Provider `TokenUsage` | 聚合 State 语义 |
|---|---|---|
| `usage` 缺失 / `null` | `usage_reported=False`，三个计数 `None` | 计入 `calls_without_usage`；后续累计仍然未知 |
| `prompt/completion/total` 全 null | unreported，不当作 0 | 同上 |
| 合法 0 | `usage_reported=True`，计数 0 | 真实 0，可累计 |
| total 缺失但 input/output 已知 | 推导 `total = input + output` | 可累计 |
| 只有 total | input/output 为 None | `total_or_none` 可用；聚合时缺失字段保持 None |
| 负数/布尔/非整数 | `InvalidResponseError` | 响应被拒绝 |
| total 与 input+output 不一致 | **当前不校验** | 采用平台 total；一致性缺口 |

`TokenUsage.add` 中任一计数为 `None` 时，合并结果对应计数保持 `None`；
`usage_reported` 变为 False。结果是：**一旦发生 Usage 缺失，后续 Run 级 Token 预算
检查即失效**，只剩余 LLM 次数限制。

### D.4 日志脱敏

- Provider 错误在离开前用 `redact_provider_error` 替换 API Key。
- 平台错误消息只截取前 200 字符；不回显完整响应体或请求头。
- 结构化日志 `JsonFormatter` 对顶层 `api_key`/`authorization`/`token` 等键输出 `***`；
  **嵌套字典不递归脱敏**。
- `httpx` 默认不记录请求头；本轮未配置 httpx DEBUG。
- 验收仍须增加显式测试：异常、日志、trace、截图均不含 Key 或 Authorization。

---

## E. 现有 Run 级预算控制能力

### E.1 五类概念必须分开

| 概念 | 当前事实 |
|---|---|
| A. 业务 Run 级预算 | `RunBudgetGuard` + `task_events` + `execution_runs`，按 Run 冻结 |
| B. 单次 Provider 逻辑调用 | `QwenProvider.chat_completion` 一次；内部可重试 |
| C. 实际出站 HTTP 尝试 | `_attempt` 每次；每次调用 `before_attempt` 预占 |
| D. 平台确认的 Usage | `execution_runs.token_usage`，来自响应 `usage` |
| E. 平台实际账单 | **系统不可见**；本地账本不能等同平台账单 |

### E.2 Run 级机制

| 机制 | 实现位置 | 语义 |
|---|---|---|
| `budget_initialized` | `budget.py:520-571` | 首次冻结 Deadline 与限额；之后进程配置不能放宽 |
| `llm_attempt_reserved` | `budget.py:351-386` | 每次实际 HTTP 前追加；提交成功才允许发送 |
| `llm_attempt_confirmed` | `budget.py:399-479` | 成功/失败确认；重复确认拒绝 |
| `max_llm_calls` | `budget.py:352-357` | 计数 `llm_attempt_reserved`；包含 Provider 内部重试 |
| `max_steps` / `max_tool_calls` / `max_replans` | 节点与 `PlanStore` | 与本问题独立，仍生效 |
| Deadline | `budget.py:335-397` | DB 时钟判定；HTTP 等待期间不持事务 |
| Usage 累计 | `execution_runs.token_usage` | 只累加已知值；缺失永不为 0 |
| 恢复继承 | `budget_initialized` + 事件账本 | Checkpoint 丢失/重启/接管不重置 |
| Token 准入 | `budget.py:358-365` | **只在已知 total ≥ max_tokens 时**拒绝下一次调用 |
| 预占 Token 上界 | **不存在** | 只预占次数，不预占输入/输出 Token |

### E.3 单任务 6 次实际 HTTP 是否可强制

可以，在验收进程设置 `TASKFORGE_MAX_LLM_CALLS=6`：Provider 每次实际 HTTP 前都调用
`before_attempt`，第 7 次在发送前抛 `BudgetExceededError`。但：

- 该 6 次覆盖 Planner + Verifier + Replanner 全部模型调用与内部重试；
- 不是“6 次逻辑调用”；
- 默认 `qwen_max_retries=3` 时，一次逻辑调用可消耗 4 次；
- 没有 Token 预留或批次级共享。

---

## F. 独立预算包装层方案比较

| 方案 | 覆盖 Provider 内部重试 | 读取实际序列化请求 | 发送前预留 | 关联 Task/Run | 绕过风险 | 生产侵入 |
|---|---|---|---|---|---|---|
| A. Provider 外层包装（仅包 `chat_completion`） | 否（若只计数逻辑调用） | 仅 LLMRequest | 可在调用前 | 需上下文 | 低 | 无 |
| A+. Provider 包装 + 包装 `AttemptGuard` | **是**（每次 guard 调用=每次 HTTP） | LLMRequest 可复刻 Adapter 序列化 | 是 | 需 contextvar | 低 | 无 |
| B. HTTP Client / Transport 包装 | 是（最底层） | 是（真实 body bytes） | 是 | 需 contextvar | 最低 | 无（`http_client` 注入已支持） |
| C. 独立验收代理进程 | 是 | 是 | 是 | 代理层需身份 | 中（另一凭据路径） | 需部署/端口/证书 |
| D. 其他现有 DI | `build_provider(http_client=...)` 已支持 B；`create_app(runtime_components=...)` 支持替换 Handler | 视方案 | 视方案 | 视方案 | 视方案 | 无 |

**结论**：仅包装 Provider 逻辑方法不满足要求；推荐 **A+ 为主、B 为审计**。

---

## G. 推荐包装层设计及注入位置

### G.1 组成

```text
AcceptanceExecutionHandler（测试专用，包真实 GraphExecutionHandler）
  → 设置 contextvar(task_id, run_id, acceptance_batch_id)
  → 真实 GraphExecutionHandler.run
      → Planner/Verifier/Replanner
          → AcceptanceBudgetedProvider（包 QwenProvider，BaseProvider）
              → AcceptanceAttemptGuard（包 RunBudgetGuard.view）
                  → 预算账本 SQLite：检查 → 预占 → 提交
                  → 内层 RunBudgetGuard.before_attempt
              → QwenProvider → Adapter → httpx.AsyncClient（可选 AuditedTransport）
```

### G.2 关键点

1. **唯一入口**：验收 Launcher 只构造一个 `AcceptanceBudgetedProvider`；
   `AcceptanceExecutionHandler` 拒绝 `attempt_guard is None` 的调用，防止绕过。
2. **覆盖内部重试**：预算预占发生在包装后的 `AttemptGuard.before_attempt`；
   `QwenProvider` 每次实际 HTTP 都调用它，因此默认 4 次重试逐次计入。
3. **发送前预占**：账本事务提交成功后才调用内层 guard → 才发送 HTTP。
4. **身份关联**：`AcceptanceExecutionHandler` 在进入真实 Handler 前设置
   `ContextVar`；Provider 包装与 Transport 审计读取该上下文。若缺失则 fail-closed。
5. **响应 Usage**：包装 `after_attempt`，先校验/记账，再交给内层 guard；
   超预留、缺失、非法或不一致均按规则处理。
6. **失败/超时**：包装 `after_failed_attempt` 保留完整保守预留，不自动退款。
7. **传输审计**：验收 Launcher 通过现有 `build_provider(http_client=...)` 注入
   `AuditedTransport`：
   - 统计实际 `handle_async_request` 次数；
   - 校验存在活动预占上下文；
   - 记录 body 的 SHA-256 长度/指纹（**不保存正文**）；
   - 任何请求无预占上下文即拒绝发送；
   - `trust_env=False`，避免代理把 Authorization 带离目标主机。
8. **无生产修改**：使用现有 `build_provider(http_client=...)`、
   `GraphExecutionHandler`、`RuntimeComponents`、`create_app(..., runtime_components=...)`
   公共构造；包装层只存在于 `backend/scripts/acceptance_04d3/` 与测试装配。
9. **端点/模型白名单**：包装层在构造时校验模型 == `qwen3.7-plus`、Base URL host 与
   path 等于验收配置；其他模型/地址直接拒绝。
10. **拒绝异常**：预算拒绝使用现有 `app.core.execution_errors.BudgetExceededError`
    （非 `ProviderError`），因此 QwenProvider 不重试；节点映射
    `budget_exhausted` → Task/Run failed，SSE 显示合法失败。

---

## H. 预算账本与原子预留设计

### H.1 账本字段

| 字段 | 用途 |
|---|---|
| `acceptance_batch_id` | 整批唯一 ID，重启后复用 |
| `task_id` / `run_id` | 归属与按任务配额 |
| `attempt_id` | 每次实际 HTTP 尝试唯一 ID |
| `purpose` | planner/replanner/verifier |
| `requested_at` | 本地 UTC 时间 |
| `http_status` | reserved / sent / succeeded / failed / timeout / uncertain / not_sent |
| `input_reserve` | 输入 Token 保守上界 |
| `output_reserve` | 输出 Token 最大预留（`max_tokens`） |
| `total_reserve` | 两者之和 |
| `prompt_tokens` / `completion_tokens` / `total_tokens` | 平台实际 Usage |
| `usage_status` | reported / missing / invalid / over_reserve |
| `uncertain_reason` | 超时/断连/5xx/解析失败等 |
| `batch_remaining_attempts` / `batch_remaining_tokens` | 记录预留后剩余 |
| `task_remaining_attempts` / `task_remaining_tokens` | 同上 |
| `rejection_reason` | 预算拒绝原因 |

**禁止写入**：API Key、Authorization、Cookie、完整请求/响应正文、用户私密内容。
正文只保存长度与 SHA-256（可选，用于审计，不保存原文）。

### H.2 原子算法

SQLite（标准库 `sqlite3`，独立验收文件，不进入生产数据库/Migration）：

```text
BEGIN IMMEDIATE;
  SELECT batch_stop, unresolved_count, usage(...) FROM ledger;
  IF batch_stop OR unresolved_count > 0: ROLLBACK; raise BudgetExceeded;
  SELECT count/sum WHERE batch/task;
  IF attempts+1 > batch_limit/task_limit: ROLLBACK; raise BudgetExceeded;
  IF reserved_tokens + new_reserve > batch/token_limit: ROLLBACK; raise;
  IF any usage_status IN (missing, invalid, over_reserve): ROLLBACK; raise;
  INSERT attempt row (status=reserved);
COMMIT;
→ 允许发送
```

- `BEGIN IMMEDIATE` 串行化写事务；并发尝试只能有一个通过最后额度。
- 预占失败则绝不发送。
- 成功确认：更新实际 Usage，状态 confirmed；只有可信完整 Usage 才释放未用额度。
- 缺失/非法 Usage：保留完整 `total_reserve`，置 batch stop；后续调用拒绝。
- 实际 Usage > 预留：记录 breach，置 batch stop，当前调用按失败终止。
- 超时/断连/5xx/响应损坏：保留完整预留，标记 uncertain；不自动退款。
- 进程在发送前退出：保留 reservation（保守）；在发送后/确认前退出：同样保留；
  重启后读到 reserved/uncertain 即停止自动恢复。
- 账本损坏（schema/version/SQLite integrity/未知状态）：fail-closed，拒绝所有调用。

### H.3 并发边界

即便 04-D-3 串行执行，账本仍使用单写事务与 `BEGIN IMMEDIATE`；测试必须包含
两个并发预留争抢最后额度，断言只有一个成功、另一个不发送 HTTP。

---

## I. Token 保守估算与硬上限可行性

### I.1 现状

- 项目**没有** Tokenizer；`backend/uv.lock` 无 `tiktoken`、`tokenizers`、
  `transformers`、`sentencepiece`、DashScope/OpenAI SDK。
- `BaseProvider` 实际无 `calculate_tokens` 方法；架构文档中的相关描述与实现不一致。
- 现有预算只按“已知累计 Usage”检查，不预占 Token 上界。
- 请求上限：Planner/Replanner/Verifier 均允许最多 256 KiB 序列化 prompt；
  默认 `max_tokens=4096`。

### I.2 为什么不能声明严格上界

1. 没有与 `qwen3.7-plus` 精确匹配、经平台确认的 Tokenizer。
2. 无法覆盖完整 messages、tools JSON Schema、消息模板、角色标记与特殊 Token。
3. 无法证明平台无额外注入 Token、隐藏推理 Token 或其他不可控计费项。
4. 字符数/4、`len(text)`、只估算 objective、忽略系统 Prompt/工具定义均不是上界。
5. `max_tokens` 是否约束全部可计费生成 Token 未确认。
6. 仅依据上一次 Usage 预测下一次不是上界。
7. 不匹配模型的 Tokenizer 计数不能当作精确值。

可做的数学上界只有“UTF-8 字节数 ≥ 字节级 BPE token 数”这类弱上界，且还要加上
模板/特殊 Token；在 256 KiB prompt 下会远大于 60,000，无法支撑本批预算。

### I.3 结论

**TOKEN_HARD_CAP_NOT_PROVEN。**

未经用户明确批准，不得把 60k 严格预算降级为软预算，也不得宣称硬上限已实现。

### I.4 可选方案

| 方案 | 内容 | 代价 |
|---|---|---|
| A | 采用可证明的更保守字节上界，并据此减少场景/调用次数 | 场景可能只剩 Q1 |
| B | 取得平台可靠 Token 计数机制（官方 Tokenizer 或计数接口）的证据 | 需平台确认/额外调研 |
| C | 用户批准“带安全余量的估算预算”，明确它不是硬上限 | 预算语义降级，须书面批准 |

建议：在 04-D-3-P 先实现“硬次数 + 估算 Token + 超限停止”的账本；Token 语义由用户在
P 完成后选择 A/B/C，再决定 W 是否放行。

---

## J. Usage 缺失及不确定请求停止策略

| 情况 | 账本处理 | 后续调用 |
|---|---|---|
| 请求未发出（预占前失败） | 不创建尝试，或记录 not_sent | 允许（有可靠本地证据） |
| 预占提交失败 | 不发送；报 BudgetPersistenceError | 停止 |
| 发送前进程退出 | reservation 保留 | 重启后拒绝自动恢复 |
| 发送后超时 | 保留完整预留，uncertain | **停止** |
| 连接中断/传输失败 | 保留完整预留，uncertain | **停止** |
| HTTP 5xx | 保留完整预留；可标记 failed | 停止（除非用户批准的有限重试策略） |
| HTTP 429 | 同上；不自动无限重试 | 停止 |
| 响应 JSON 损坏 | 保留完整预留；invalid | 停止 |
| Usage 缺失/null | 保留完整预留；missing | **停止后续真实调用** |
| Usage 非法（负数/布尔/非整数） | 保留完整预留；invalid | 停止 |
| 实际 Usage > 预留 | 记录 breach；task/batch stop | 停止 |
| 重复确认同一 attempt | 幂等返回已有结果，不重复计费 | 允许 |
| 账本损坏/未知状态 | fail-closed | 全部停止 |

原则：**已发出的尝试不退款；未知/非法 Usage 不退款；只有可信完整 Usage 才释放差额。**

---

## K. 独立验收数据库与服务配置

| 项 | 建议 |
|---|---|
| PostgreSQL | `pgserver` 临时集群，独立 `tf_e2e_pg_<E2E_RUN_ID>_*` 目录；真实 Alembic `0003_runtime_domain`；真实 Checkpoint 初始化 |
| 业务数据库 | 不连接、不复用；不操作任何现有数据库 |
| 用户 | 每次运行创建唯一测试账号；不共享历史用户 |
| Redis | 现有进程内最小 RESP 替身仅满足 `/health/ready` 的 PING；**不是真实 Redis**，验收报告必须标注 |
| 后端端口 | 建议 `8102`（避开 8000/5173/8100/8101），启动前检查占用，拒绝复用 |
| 前端端口 | 建议 `5275`（代理 8102），不停止用户服务 |
| Runtime 设置 | `TASKFORGE_RUNTIME_ENABLED=true`、`CHECKPOINT_ENABLED=true`、`CHECKPOINT_SETUP_ON_STARTUP=true`、`RECOVERY_ENABLED=true`、`RATE_LIMIT_ENABLED=false` |
| 单 Run 限制 | `TASKFORGE_MAX_LLM_CALLS=6`、`TASKFORGE_MAX_TOKENS=20000`（Token 仅作 Run 级已知 Usage 门槛，不是硬上界） |
| Provider 重试 | 建议验收设 `TASKFORGE_QWEN_MAX_RETRIES=0`，使“逻辑调用=HTTP 尝试”；若保留重试，账本仍逐次计数但配额必须按 4 倍预留 |
| 资源所有权 | 继承 `E2E_RUN_ID`、manifest、realpath/junction 校验、当前 run 定向清理；不扫描、不按前缀批删 |
| 截图 | 正式路径 `docs/screenshots/04-d/04-d-3/`；不得覆盖 04-C/04-D-1/04-D-2 |

---

## L. 凭据安全及日志脱敏

| 要求 | 设计 |
|---|---|
| 凭据注入 | 04-D-3-W 仅从用户当前进程环境读取专用变量（建议 `TF_D3_QWEN_API_KEY`）；Launcher 使用 `Settings(_env_file=None)`，不读取 `backend/.env` |
| 禁止打印 | 启动日志只打印“已配置/未配置”，不打印 Key、Authorization、请求头 |
| 异常脱敏 | 复用 `redact_provider_error`；验收包装层异常不得携带 Key |
| HTTP 日志 | 不启用 httpx DEBUG；`Auth` 不进日志；验收测试断言捕获输出不含测试 Key |
| Playwright | 不记录 `Authorization`；trace 关闭或确认不含敏感头；截图前检查画面 |
| 报告 | 不记录真实 Key、完整请求/响应正文或用户私密内容 |
| 账本 | 不写 Key/Authorization/正文 |
| 历史事件 | Qwen API Key 暴露事件仍未关闭；不得宣称已轮换 |

04-D-3-P 全程使用假 Key/MockTransport/本地 HTTP，不读取真实凭据；只有 W 获得授权后
才由用户提供专用 Key。

---

## M. Q1 至 Q6 真实验收矩阵

| 场景 | Objective 设计 | 真实组件 | 核心检查 | 预算/说明 |
|---|---|---|---|---|
| Q1 基础计算 | 计算 `(128×36)+579`，使用 calculator，并给出最终结果 | 真实 Qwen + 真实 PG/Graph/Tool/Finalization | 合法计划、calculator 真实调用、结果 5187、Verifier 通过、Task/Run completed、最终回答与工具证据一致、Usage 可核对 | 优先；≤2 次 HTTP（plan+verifier） |
| Q2 多步骤 | 具有明确依赖的两步任务，如先计算再基于结果生成汇总；不要求固定计划文本 | 同上 | 至少 2 个真实步骤、依赖合法、顺序执行、每步证据持久化；若模型给出更简单合法方案，分别记录“目标完成”和“多步骤覆盖” | 优先；≤3 次 |
| Q3 多工具 | 计算 `(128×36)+579`，并获取 `Asia/Shanghai` 当前时间，分别给出结果 | 真实 calculator + get_current_time | 两种工具真实执行、参数合法、ToolCall/ToolResult 持久化、最终回答引用两者、Usage 累计 | 优先；≤3 次；不假设工具顺序 |
| Q4 失败/重规划 | 安全、可客观验证但可能触发纠错的任务；不注入非法响应、不制造假错误 | 真实模型 | 若首次完成：记录未触发重规划，**不宣称重规划已验收**；若真实触发：记录 replan_count、plan_version、ToolCall 证据与终态 | 第三优先；≤3 次；禁止无界重试 |
| Q5 无工具推理 | 简单逻辑题，不需要工具 | 真实模型 | Planner 是否生成合法 reasoning step；是否存在真实推理输出（当前仅步骤描述+确定性 finalize）；最终回答是否满足目标 | 第三优先；≤2 次；能力边界 |
| Q6 Conversation | 复用 Q1 或 Q3 的 Task，创建独立 Conversation 并关联 | 真实 API + 浏览器 | Task final_answer、Conversation 消息 `[user, assistant]`、assistant 内容一致、TaskDetail 可见 | 与 Q1/Q3 合并，**0 额外模型调用** |

不得硬编码 Planner 响应；不得用 FakeProvider 冒充真实模型；不得为了覆盖 Q4 而要求
模型输出非法 JSON。

---

## N. 场景预算分配及执行顺序

冻结总量：整批 **30 次实际 HTTP / 60,000 Token**；单任务 **6 次 / 20,000 Token**。

| 顺序 | 场景 | 任务级尝试上限 | 任务级 Token 估算上限 | 备注 |
|---|---|---|---|---|
| 1 | Q1 | 2 | 6,000 | 必须成功；否则停止评估 |
| 2 | Q2 | 3 | 8,000 | 失败不重跑 |
| 3 | Q3 | 3 | 8,000 | 失败不重跑 |
| 4 | Q6 | 0 | 0 | 合并 Q1/Q3 |
| 5 | Q4（可选） | 3 | 8,000 | 仅剩余预算充足时 |
| 6 | Q5（可选） | 2 | 5,000 | 仅剩余预算充足时 |
| 合计 | — | **13** | **35,000** | 保留 17 次 / 25,000 作为失败与重试余量 |

- 所有任务共享同一个批次账本；切换用户/Run/重启不重置。
- 每个任务先由账本检查任务级与批次级剩余；不足则拒绝并停止后续场景。
- 失败场景同样消耗尝试和预留 Token。
- 不保证 Q4/Q5 能在预算内完成；预算不足时明确停止，不自动追加。
- 若保留 Provider 重试（默认 3），一次逻辑调用可能占 4 次，上述“尝试上限”仍按实际
  HTTP 计算；建议验收设 `max_retries=0` 简化可解释性。

---

## O. 04-D-3-P 测试矩阵（无真实网络）

| # | 测试 | 断言 |
|---|---|---|
| 1 | 正常调用预留及确认 | 发送前 1 条 reserved；返回后 confirmed；Usage 记账正确 |
| 2 | 单任务第 7 次尝试 | 第 6 次后下一次在发送前拒绝；transport 计数不增 |
| 3 | 整批第 31 次尝试 | 第 30 次后拒绝；不发送 |
| 4 | 单任务 Token 预留超限 | 检查+预占同一事务拒绝；不发送 |
| 5 | 整批 Token 预留超限 | 同上 |
| 6 | Provider 内部重试逐次统计 | `max_retries=3` + MockTransport 失败序列 → 4 条实际尝试、4 条预留 |
| 7 | 并发预留最后额度 | `asyncio.gather` 两个预留，仅一个成功；另一个不发送 |
| 8 | Usage 缺失后禁止后续 | 当前响应标记 missing；下一次 before_attempt 拒绝 |
| 9 | 请求超时不退款 | 预留保持；下一次拒绝或按规则停止 |
| 10 | 重复确认幂等 | 同一 attempt_id 第二次确认不重复累计 |
| 11 | 非法 Usage 拒绝 | 负数/布尔/非整数 → invalid；保留预留 |
| 12 | 实际 Usage 超预留 | 标记 breach；后续停止 |
| 13 | 脚本重启继承预算 | 新进程读取同一账本，剩余额度不重置 |
| 14 | 账本损坏 fail-closed | 截断/改 schema/未知状态 → 拒绝所有调用 |
| 15 | 不确定尝试阻止恢复 | reserved/uncertain 存在时 before_attempt 拒绝 |
| 16 | 预算拒绝不触发 HTTP 重试 | 拒绝为 BudgetExceededError；transport 计数 0 |
| 17 | 日志/异常脱敏 | 捕获输出不含测试 Key/Authorization |
| 18 | 非授权模型/地址拒绝 | 包装层构造或调用前拒绝 |
| 19 | 独立环境配置校验 | 非隔离 DB/端口/`_env_file` 误用时拒绝启动 |
| 20 | 历史截图及资源保护 | 不写 04-C/04-D-1/04-D-2；只清本 run manifest |

使用 FakeProvider、MockTransport、本地受控 HTTP 服务、独立临时 SQLite 账本；
明确区分 MockTransport 验证与真实网络验证。**04-D-3-P 真实 Qwen 调用必须为 0。**

---

## P. 04-D-3-P 建议修改白名单

优先评估独立目录，避免生产文件：

```text
backend/scripts/acceptance_04d3/**
  ├─ __init__.py
  ├─ budget_ledger.py            # SQLite 账本与原子预留
  ├─ budgeted_provider.py        # Provider + AttemptGuard 包装
  ├─ audited_transport.py        # httpx transport 审计
  ├─ acceptance_handler.py       # contextvar + 真实 Handler 包装
  ├─ launcher.py                 # 隔离 PG/Redis/端口/环境
  └─ run_scenarios.py            # Q1-Q6 执行与证据输出

backend/tests/acceptance_04d3/** 或 backend/tests/** 中直接相关测试
docs/PHASE_02_BATCH_04D3_PREPARATION_REPORT.md
AGENTS.md 阶段交接记录
```

必要的测试专用配置与凭据读取仅限上述目录；不修改 Provider、Runtime、公开 API、
Schema、Migration、依赖或生产默认值。若最终发现必须修改生产注入点，需另行批准。

---

## Q. 04-D-3-W 正式准入条件

| 门禁 | 当前状态 | 说明 |
|---|---|---|
| A. P 无外部调用专项测试通过 | 待 P | 20 项测试须全过 |
| B. 全部实际 HTTP 受预算包装控制 | 设计可行，待实现 | A+Guard + Transport 审计 |
| C. 单任务/整批次数可强制执行 | 单 Run 可；批次待 P | `max_llm_calls=6` + SQLite 账本 |
| D. Token 保守上界已证明或替代方案获批 | **未满足** | `TOKEN_HARD_CAP_NOT_PROVEN`；需用户选择 A/B/C |
| E. Usage 缺失/不确定阻止后续 | 设计已定，待实现/测试 | 保留预留 + batch stop |
| F. 独立 DB 与用户隔离 | 设计可复用现有 E2E 所有权机制 | 待 Launcher |
| G. 凭据注入与日志脱敏 | 设计已定，待实现/测试 | 不读 `.env`；假 Key 测试 |
| H. 不影响真实业务服务 | 设计可行 | 8102/5275 + 独立 pgserver |
| I. 用户明确授权真实调用 | **未授权** | 本轮为只读预检 |

任一门禁不成立，不执行真实模型验收。D 是当前唯一硬阻塞；I 尚未发生。

---

## R. 已确认缺陷、风险与能力边界

| 编号 | 问题 | 级别 | 说明 |
|---|---|---|---|
| R-1 | Token 硬上限不可证明 | **P1/阻塞 W** | 无 Tokenizer、无平台计数证据；不得宣称 60k 硬上限 |
| R-2 | 默认 Provider 重试放大 HTTP 次数 | 预算风险 | 默认 `max_retries=3`；一次逻辑调用最多 4 次 HTTP |
| R-3 | Usage 缺失后 Run Token 预算失效 | P2 | `usage_reported=False` 后只受次数限制 |
| R-4 | total 与 input+output 不一致未校验 | P2 数据质量 | 采用平台 total；需包装层处理 |
| R-5 | 批级预算不存在 | P1/阻塞 | 现有仅 Run 级；新 Run 重置 |
| R-6 | 无 Token 预占 | P1/阻塞 | 仅事后累计检查；单次可越过剩余额度 |
| R-7 | 日志嵌套键不递归脱敏 | P2 | 包装层须自行保证不记录敏感嵌套 |
| R-8 | `httpx` 默认代理环境可改变出口 | P2 安全 | 验收须 `trust_env=False` |
| R-9 | 工具模型配置未使用 | 信息 | `TASKFORGE_QWEN_TOOL_MODEL` 当前无运行时效果 |
| R-10 | 架构文档 Tokenizer 描述与实现不符 | P3 文档 | 实际无 `calculate_tokens` |
| R-11 | Q5 无独立推理节点 | 能力边界 | reasoning step 只持久化描述；无独立模型推理输出 |
| R-12 | Q4 可能不触发重规划 | 能力边界 | 不得宣称真实重规划已验收 |
| R-13 | 历史凭据事件未关闭 | 独立安全事件 | 不得宣称已轮换 |

---

## S. 安全及操作边界核对

| 检查 | 结果 |
|---|---|
| 读取 `backend/.env` | 未读取 |
| 读取/输出真实 API Key | 未读取、未输出 |
| 调用真实 Qwen / 外部 HTTP | 未调用、未发起 |
| 操作业务数据库 | 未连接、未操作 |
| 启动/停止服务 | 未启动、未停止 |
| 运行测试 | 未运行 |
| 修改生产代码/API/Schema/Migration/依赖/ADR | 未修改 |
| 修改 AGENTS/历史截图 | 未修改 |
| Git 写操作 | 无 |
| 唯一新增文件 | 本报告 |
| 进入 04-D-3-P / W | 未进入 |

真实 Qwen 调用次数：**0**。

---

## T. 最终结论

### 结论

**READY（仅限进入 04-D-3-P 准备阶段）。**

- 已核实真实 Provider 调用链、Adapter 协议、Provider 内部重试、Usage 与日志脱敏。
- 已确认现有 Run 级预算能按实际 HTTP 尝试限制单 Run 为 6 次；批级 30 次与 Token
  账本必须由独立包装层补齐。
- 已给出最小、可测试、无生产侵入的 A+Guard + Transport 审计方案。
- 已设计独立 SQLite 账本、原子预留、Usage 缺失/不确定停止与重启继承。
- 已设计独立 PG/端口/用户/凭据/资源所有权方案。
- 已列出 Q1-Q6 矩阵、预算分配与 20 项 P 测试。

### Token 预算状态

**TOKEN_HARD_CAP_NOT_PROVEN。**

在用户明确选择方案 A/B/C 之前：
- 不得开始 04-D-3-W；
- 不得宣称 60,000 Token 硬上限已实现；
- 不得把软预算/估算预算写成严格上限。

### 04-D-3-W

**不放行。** 需先完成 04-D-3-P，满足 Q 节 A-I，其中 D 需用户书面选择 Token 方案、
I 需用户单独授权真实调用。READY 不代表已授权调用真实 Qwen。

---

**报告结束。**