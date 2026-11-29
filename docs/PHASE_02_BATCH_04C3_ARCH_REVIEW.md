# Phase 02 · Batch 04-C-3 归档前最终架构审查

| 项目 | 内容 |
|---|---|
| 审查日期 | 2026-11-29 |
| 审查基线 | `main` / `4e5c7e8bb5544042f50985db2e1b3e39d0bbabf3` |
| 审查范围 | SSE Transport/Parser、生命周期与并发、游标与重放、SSE/REST 一致性、审批、最终回答、耗时、测试完整性、安全隔离 |
| 审查方式 | 先只读审查并统一列出问题；仅对确认存在的前端根因做最小修复与覆盖性回归 |
| 后端变更 | 无（生产 API / Schema / Migration / 依赖均未修改） |
| 真实千问 | 未调用；未读取真实 API Key |
| 最终结论 | **APPROVED**（修复后） |

---

## A. Git 基线

| 检查项 | 结果 |
|---|---|
| 分支 | `main` |
| 实际 HEAD | `4e5c7e8bb5544042f50985db2e1b3e39d0bbabf3` |
| 审查开始时工作区 | 04-C-3 前端、测试、文档与截图未提交变更 |
| `git status --short -- backend` | 空 |
| 后端依赖 / Migration | 未变化；Alembic head `0003_runtime_domain` |
| Git 写操作 | 无 add / commit / push / reset / clean / restore / checkout |
| 本地真实 Qwen Runtime 配置 | 未修改；`backend/.env` 未覆盖 |

---

## B. 全量审查范围

- `src/lib/sse/parser.ts`、`src/lib/sse/transport.ts`
- `src/stores/runStream.ts`、`src/stores/taskDetail.ts`、`src/stores/approvals.ts`
- `src/lib/finalAnswer.ts`、`src/lib/format.ts`、`src/lib/markdown.ts`
- `StructuredFinalAnswer.vue`、`FinalAnswerCard.vue`、`TaskApprovalCard.vue`、
  `ApprovalDecisionDialog.vue`、`ApprovalsView.vue`、`TaskDetailView.vue`、
  `RealtimeStatus.vue`、`RealtimeEvents.vue`
- 后端 SSE / 事件查询 / 审批 / Finalize 的实际契约（只读）
- 04-C-2 归档测试基线与当前 04-C-3 测试的对照

---

## C. P0 / P1 / P2 问题清单

### P0

未发现 P0。没有远程可利用的认证绕过、XSS、数据破坏或后端契约级缺陷。

### P1

#### P1-1 手动重试可并存两条 SSE 连接，旧连接继续写状态

- 文件/行号：`src/stores/runStream.ts:647`（`retryNow`）、`:445`（`onFrame`）
- 根因：`retryNow` 只提升代际并新建连接，未中止旧 `controller`；`onFrame` 直接交给
  `handleFrame`，未校验代际。旧连接仍可继续送达帧并修改游标/事件面板。
- 触发：用户点击“重试”，或连接状态异常时手动重试。
- 影响：两条连接并存、重复刷新、旧 Run 帧污染新连接状态；与服务端每用户连接上限叠加。
- 测试覆盖：修复前无；修复后新增“manual retry aborts old connection and ignores late frames”。
- 修复：`retryNow` 先 `generation += 1`、`controller.abort()`；`onFrame` 包装为
  `gen === generation ? handleFrame(frame) : 'stop'`；`onOpen` 同样拒绝旧代际。

#### P1-2 心跳/短暂连接重置重连预算，形成无界重连

- 文件/行号：`src/stores/runStream.ts:62`、注释分支、`onOpen`
- 根因：任何注释帧（含 `heartbeat`）都会 `failures = 0`；每次连接成功也立即重置。
  “连上 → 心跳 → 断开”的抖动可无限重连。
- 触发：服务端/代理周期性断开，或连接在发送心跳后立即结束。
- 影响：无界重连与请求放大；用户看到长期 `reconnecting` 而不降级。
- 测试覆盖：修复前无；修复后新增“does not reset the reconnect budget on heartbeats alone”。
- 修复：移除注释/`onOpen` 的预算重置；仅在新业务事件或连接稳定存活 ≥10 秒
  （`STABLE_CONNECTION_MS`）后重置；最多 6 次、退避 1–15 秒。

#### P1-3 TaskDetail 单一飞行标记在代际切换后卡死

- 文件/行号：`src/stores/taskDetail.ts:391`（`openTask`）、`:468`（refresh finally）、
  `:556`（syncLive finally）
- 根因：`syncing`/`refreshing` 只在 `gen === generation` 时释放。任务切换或手动刷新
  提升代际后，旧请求的 finally 不释放，后续 SSE 同步只设置 `pendingSync` 并永久返回。
- 触发：SSE 同步在途时切换任务/点击刷新；或刷新在途时切换任务。
- 影响：新任务的实时同步失效；手动刷新被永久挡住，只能整页重载。
- 测试覆盖：修复前无；修复后新增“releases the sync guard when a manual refresh
  supersedes an in-flight sync”。
- 修复：单一飞行锁无条件释放；`openTask` 启动时清空 `refreshing/syncing/pendingSync`；
  只有代际仍有效时才写回数据或排队下一次同步。

#### P1-4 终态事件后最终同步失败仍宣称“已结束”，且无自动恢复

- 文件/行号：`src/stores/runStream.ts:401`（`finishTerminal`）
- 根因：终态事件到达后先置 `ended` 再同步；`finalSync` 失败时不区分状态，页面可能
  长期展示过期非终态数据，且 `ended` 会停止校准轮询。
- 触发：终态事件到达时 REST 短暂不可用/超时。
- 影响：最终回答、Token、工具结果缺失，用户误以为执行已完整结束。
- 测试覆盖：修复前无；修复后新增“keeps bounded REST recovery when the terminal sync
  cannot confirm yet”。
- 修复：`finalSync` 返回是否确认终态；确认后才 `ended`；未确认进入 `unavailable`
  并保留有界 5 秒 REST 刷新，直到权威终态确认后自动停止；终态下“重试”只重做 REST。

#### P1-5 审批缓存跨账号/跨任务残留与响应竞态

- 文件/行号：`src/stores/approvals.ts:126-198`（`loadTaskApproval`）、`:314`（auth watch）
- 根因：加载前不清空 `taskApproval`，且无请求代际；退出登录不清理审批 Store。
- 触发：等待审批页切换任务；快速连续打开不同审批；退出后另一账号登录。
- 影响：短暂展示上一任务/上一账号的审批标题、风险与公开请求数据；迟到响应可覆盖新记录。
- 测试覆盖：修复前无；修复后新增“clears the cached task approval immediately and ignores
  stale responses”“clears cached approvals when the session token is removed”。
- 修复：三类请求均加代际；加载开始立即清空对应缓存；仅当前代际写回；
  `accessToken` 清空时 `reset()`；列表/详情同样拒绝迟到响应。

#### P1-6 `token_expired` 刷新无上限

- 文件/行号：`src/stores/runStream.ts:464`
- 根因：每次 `token_expired` 注释都刷新并立即重连，不计入失败预算。
- 触发：服务端/代理持续判定 Token 过期或时钟异常。
- 影响：刷新风暴与无界重连。
- 测试覆盖：修复后新增“bounds repeated token_expired refreshes instead of looping forever”。
- 修复：每个连接周期最多 2 次 `token_expired` 刷新，超出进入 `auth_expired`。

### P2

| 编号 | 问题 | 文件 | 处理 |
|---|---|---|---|
| P2-1 | 切换 Run 后 `recentEvents` 未清空，事件面板会显示上一 Run 的事件 | `runStream.ts` `start` | 已修复：start/游标重置/卸载清空 |
| P2-2 | 400 游标重置后历史事件重放会造成事件面板重复 | `runStream.ts` 400 分支、`pushRecent` | 已修复：清空缓存 + 按 id 去重 |
| P2-3 | 同一事件块内的 `retry:` 字段被忽略 | `runStream.ts` `handleFrame` | 已修复：事件帧的 retry 也调整退避基准 |
| P2-4 | 审批提交网络中断后不核对真实状态 | `approvals.ts` `decide` | 已修复：重新读取；已生效则按权威状态确认，否则报失败 |
| P2-5 | `isSafeLink` 允许 `/\evil.example`（浏览器可能规范化为协议相对 URL） | `lib/markdown.ts:46` | 已修复：站内路径包含反斜杠即拒绝；新增测试 |
| P2-6 | 错误响应体用 `response.text()` 全量读取；非 SSE 成功响应未取消 body | `lib/sse/transport.ts:47`、`:128` | 已修复：4096 字节有界读取 + 取消并释放 reader |
| P2-7 | 终态同步失败时“重试”按钮因 `terminalSeen` 直接返回 null | `runStream.ts` `retryNow` | 已修复：终态下重试只执行 REST 同步 |
| P2-8 | 真实 Finalize 超长回答截断后的 JSON 必须回退 | `lib/finalAnswer.ts` | 无代码缺陷；补充截断 JSON 回退测试 |

---

## D. SSE 并发与生命周期审查

| 场景 | 结论 |
|---|---|
| 重复挂载 | `syncStream` 对同一 Run 已有非 idle/ended 连接时直接返回；`start` 先停旧连接 |
| Task 切换 | `watch(taskId)` 停止连接 → `openTask` 提升代际；旧帧被代际拒绝 |
| Run 切换 | URL 变更触发 `selectRun`；`syncStream` 只在选中 Run 生效；历史终态 Run 不建流 |
| 用户退出 | `auth.accessToken` 监听停止并清空游标/事件；审批 Store 同步 reset |
| Token 刷新 | 401 单飞一次；`token_expired` 最多 2 次；刷新失败进入 `auth_expired` |
| 页面隐藏/恢复 | 隐藏中止连接并 `paused`；恢复提升代际后从游标重连 |
| 组件卸载 | `stream.reset()` 中止、清空事件/游标；`store.reset()` 使在途请求失效 |
| 终态停止 | 收到终态事件后停止；REST 确认终态才 `ended`，否则有界恢复 |
| 旧连接迟到事件 | `onFrame`/`onOpen` 代际检查；手动重试显式中止旧 controller |
| 多次连接失败 | 6 次上限；心跳/短暂 EOF 不重置；`server_shutdown` 使用更长基准 |

---

## E. 游标、去重与重试审查

- 服务端合法范围：`^[0-9]{1,10}$` 且 ≤ 2,147,483,647；客户端使用同一上限。
- 游标仅在事件成功解析并处理后推进；非法 JSON/非法 ID/idless 业务事件不推进。
- 正常事件 ID 跳跃被接受，不要求连续；未知公开事件忽略但仍推进，避免重放阻塞。
- 400 游标非法：只重置一次，清空事件缓存；再次 400 停止并切换 REST。
- 重放/重复 ID 忽略；事件面板按 id 去重；业务实体永远来自 REST 合并，不重复生成。
- 每 Run 游标有界（20）；被淘汰的 Run 再次选中时从 0 重放。此路径只重建展示事件，
  业务状态仍以 REST 为准，**不宣称完全无损事件重放**。
- `event_projection_failed`：停止连接、显示“实时记录可能不完整”、立即拉取 REST，
  不补造缺失事件。
- 心跳不再重置预算；正常业务事件是进展，可重置预算。

---

## F. SSE / REST 权威一致性审查

| 竞态 | 结论 |
|---|---|
| A. 初始 REST 未返回，SSE 已有事件 | 视图等待 `openTask` 完成后才建流；不存在先建流后初始化 |
| B. REST 期间切换 Task/Run | AbortController + 代际；迟到响应不写回 |
| C. 连续事件触发 400 ms 防抖 | 单定时器合并；终态事件清除定时器并立即同步 |
| D. 防抖 REST 失败但游标已推进 | 错误可见，fallback/校准轮询继续；终态另有最终同步 |
| E. 终态事件后最终同步超时 | 不再错误 `ended`；进入 `unavailable` + 有界 REST 刷新 |
| F. SSE EOF 但 REST 非终态 | 按退避重连，不把 EOF 当任务结束 |
| G. 降级轮询与自动重连并存 | fallback 5 秒；SSE `live` 后停止 fast，仅 30 秒校准 |
| H. 审批批准后旧 REST 快照迟到 | 单一飞行 + `pendingSync` 顺序执行；旧快照不会成为最终状态 |
| I. 终态事件与未完成防抖同时存在 | 终态同步立即执行，随后 `finalSync` 确认 |

补充：
- 任务切换/刷新会释放单一飞行锁，避免后续同步永久排队。
- 不使用 SSE 预览拼装完整 `final_answer`；不重复计算 Token。
- 完整最终回答始终来自 `GET /tasks/{id}` 的权威字段。
- 终态同步失败有明确、可恢复的错误状态与“重试”动作。

---

## G. 审批与 Runtime 恢复审查

- 归属：只使用 SSE `approval_id`（校验 `task_id`）或有界 pending 扫描（10×100）；
  找不到时明确“不猜测归属”，不显示批准/拒绝按钮。
- Run 关联：审批 DTO 没有 `run_id`，界面不展示、不推断 Run 归属。
- 分页：最多 10 页 × 100 条；截断时如实提示“可能仍有更多记录”。
- 缓存：加载开始清空；请求代际拒绝迟到响应；退出登录清空；避免跨账号短暂泄露。
- 并发：
  - 重复提交：`decidingId` 同步占位，第二次直接拒绝。
  - 相反决策/已过期：服务端 409；前端重新拉取详情并提示。
  - 网络中断：重新读取权威状态；已生效按成功确认，未生效报失败。
  - 批准与取消并发：以后端 409/真实状态为准，前端不伪造成功。
- 文案：批准成功明确“不代表工具已执行”；拒绝后的终态以 Runtime 为准。
- 真实链路：E2E 使用真实 ApprovalService、LangGraph interrupt/resume、
  RecoveryService、PostgreSQL、Checkpoint；FakeProvider 仅替代外部模型。
- 生产工具风险等级未修改；测试专用 `test_approval_tool` 只在隔离装配注册。

---

## H. 最终回答与耗时审查

- 使用真实 Finalize schema（`stage=03-c-verified`、`verification`、`completed_steps`、
  `tool_results`）核对字段：`id/step_uuid/name/status/tool_name/output`、
  `tool_name/outcome/attempt_number/data` 全部被正确读取。
- 非法/未知/截断 JSON → 安全 Markdown 或纯文本回退；不丢弃有效原文。
- 验证摘要只使用后端字段（status/summary/checks/unmet_criteria/note），不生成
  额外自然语言结论；不硬编码 calculator/5187。
- 原始 JSON 展开与复制使用原文，不重建子集；结构化字段全部文本插值，无 `v-html`。
- 危险链接：http/https/mailto/站内路径/锚点白名单；`javascript:`/`data:`/`//evil`
  拒绝；新增 `/\evil` 拒绝。
- 任务级回答与选中 Run 明确区分；历史 Run 切换不改变任务级回答。
- 耗时：真实 0 保留；缺失/非法/负数 `—`；毫秒/秒/分钟/小时/天边界；仅当两端时间戳
  都有小数秒时才显示毫秒；不对秒级时间戳虚构毫秒。

---

## I. 既有测试覆盖完整性对照

| 基线 | 04-C-2 归档 | 04-C-3 初审 | 本次审查后 |
|---|---|---|---|
| Vitest | 148 | 210 | **220** |
| Playwright | 27（26 主 + 1 Runtime） | 30（26 主 + 4 Runtime） | **30（26 主 + 4 Runtime）** |
| 后端 pytest | 652 | 652 | **652** |

- 既有 148 个 Vitest 用例未删除、未 skip/only；修改仅限：
  - `task-detail-view.spec.ts`：终态任务不再启动轮询，新增活跃任务轮询用例，
    审批文案从“只读、不关联”更新为真实 `task_id` 关联；
  - 其余既有用例未改动。
- 既有 27 个 Playwright 用例组成可核对：
  - 主套件仍为 26 个；3 个断言按新语义更新（审批中心真实空态、真实 seed 审批卡片、
    执行日志新文案），无删除；
  - Runtime 套件由 1 个增至 4 个：保留 calculator 全链路，新增批准链、拒绝链、
    慢速执行 live/ended。
- 无 `skip` / `only` / `fixme` / `todo`；无扩大 Mock 掩盖数据库或 Runtime 问题。
- 断线测试为服务端 `: connection_expired` 真实关闭连接，客户端携带
  `Last-Event-ID > 0` 重连；断言重连请求存在且无重复工具调用/事件。
- 批准与拒绝均走真实 Runtime + 正式服务；测试工具不进入生产 Tool Registry。

---

## J. 实际修复文件与回归结果

### J.1 修复文件

| 文件 | 修复 |
|---|---|
| `src/stores/runStream.ts` | 手动重试中止旧连接/代际守卫；心跳预算；终态确认与有界恢复；token_expired 上限；Run 事件缓存清理；retry 字段；终态重试 |
| `src/stores/taskDetail.ts` | 单一飞行锁无条件释放；openTask 清理排队；refresh 后处理 pendingSync |
| `src/stores/approvals.ts` | 请求代际、加载前清空、退出清理、未知结果核对 |
| `src/lib/sse/transport.ts` | 错误体有界读取；非 SSE body 取消 |
| `src/lib/markdown.ts` | 反斜杠站内链接拒绝 |
| `src/views/TaskDetailView.vue` | 卸载使用 `stream.reset()` 清空事件/游标 |
| 测试 | run-stream +4、approvals +4、task-detail +1、sse-transport +1、markdown/final-answer 断言增强 |

### J.2 回归门禁（修复后实际执行）

| 命令 | 结果 |
|---|---|
| `npm run type-check` | 通过 |
| `npm run lint` | 通过（0 warning） |
| `npm run format:check` | 通过 |
| `npm run test` | **32 files / 220 passed** |
| `npm run build` | 通过 |
| `npm run test:e2e` | **30 passed**（26 主 + 4 Runtime） |
| `uv run pytest -q` | **652 passed** |
| `uv run ruff check app tests migrations scripts` | 通过 |
| `uv run ruff format --check ...` | 通过 |
| `uv run mypy app` | 通过 |
| `uv lock --check` | 102 packages |
| `uv run alembic heads` | `0003_runtime_domain (head)` |
| `git diff --check` | 退出码 0（仅 CRLF 提示） |

---

## K. 剩余风险

| 风险 | 说明 |
|---|---|
| 无读空闲超时 | 浏览器 fetch 在极端半开连接下可能长时间等待；依赖服务端心跳与网络栈超时 |
| 终态确认失败的 fallback | 以 5 秒有界频率持续到权威终态确认或页面卸载；不会提高到高频轮询 |
| 审批关联有界 | 无 task/run 过滤；超过 1000 条 pending 时可能找不到，界面如实提示 |
| 旧快照短暂闪烁 | 极慢的旧 REST 响应可能短暂写回旧状态，随后由排队的权威同步纠正；不会成为最终状态 |
| 事件重放非无损 | 游标淘汰后从 0 重放只影响展示事件；业务状态始终由 REST 合并 |
| 仅 Chromium | 未覆盖 Firefox/WebKit |
| 真实 Qwen 未复测 | 本轮按约束未调用；04-C-2 真实 Qwen 证据为独立基线 |
| 历史凭据事件 | 继续独立未关闭，未宣称已轮换 |

---

## L. 最终结论

**APPROVED。**

本轮未发现 P0；发现并修复 6 个 P1（重复连接与迟到帧、心跳重置预算、单一飞行锁
卡死、终态同步失败无恢复、审批缓存跨账号/竞态、token_expired 无界刷新）及 8 个 P2
（事件缓存跨 Run、游标重置重复展示、retry 字段、未知审批结果、反斜杠链接、错误体
有界读取、终态重试、截断 JSON 回退测试）。

修复后前端 TypeScript / ESLint / Prettier / Vitest 220 / 生产构建 / Playwright 30
全部通过；后端 652 测试、Ruff、mypy、锁文件与 Alembic head 均未变化。未修改后端
生产代码、公开 API、Migration 或正式依赖；未调用真实千问；未执行 Git 写操作；
未进入 04-D。等待用户人工视觉验收与手动归档。