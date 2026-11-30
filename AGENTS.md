# AGENTS.md — TaskForge AI 协作约定

本文件面向所有在此仓库工作的 AI 编码代理（含 Claude Code）。

## 必读文档

实施任何代码前，先阅读 `docs/` 下的设计文档，其中：

- `docs/ARCHITECTURE.md`、`docs/FRONTEND_DESIGN.md`、`docs/DATABASE.md`、`docs/AGENT_DESIGN.md` 为当前基线。
- `docs/DECISIONS.md` 中的 ADR 为冻结决策，未经批准不得修改。
- 前端批次交接与验收证据见 `docs/PHASE_02_BATCH_04C3_REPORT.md` 与
  `docs/PHASE_02_BATCH_04C3_ARCH_REVIEW.md`；文档治理证据见
  `docs/PHASE_02_BATCH_04D0_READONLY_REPORT.md` 与 `docs/PHASE_02_BATCH_04D0_REPORT.md`。

## 开工前检查

```bash
git branch --show-current
git status
git log --oneline -5
```

## 硬性约束

1. **不修改冻结决策**：Python Only、FastAPI、LangGraph、千问运行时、PostgreSQL、Redis、Milvus、JWT+Refresh、进程内执行、单主 Agent、Checkpointer。
2. **不擅自引入**：独立 Worker、Kafka、RabbitMQ、Celery、多 Agent、Java。
3. **进程内 Semaphore 不是跨进程并发控制**：不得在文档或代码注释中宣称其具备全局并发语义。
4. **安全**：不提交 `.env`、密钥、Token；密码用 Argon2；Refresh Token 只存哈希；不信任客户端 user_id。
5. **可靠性语义**：系统提供 at-least-once 调度 + 幂等去重，不承诺外部工具副作用 exactly-once。
6. **测试必须真实执行**：不得删除或跳过失败测试，不得用 mock 掩盖数据库集成问题。
7. **破坏性 Git 操作**：禁止未经确认的 `git reset --hard`、`git clean`、强制推送。

## 前端约束（ADR-014）

1. 技术栈：Vue 3 + TypeScript strict + Vite + Pinia + Vue Router + Tailwind CSS +
   shadcn-vue/reka-ui + lucide-vue-next。**禁止 Element Plus 与 `el-*` 组件。**
2. 界面文案统一简体中文；后端枚举保持英文，经 `src/lib/labels.ts` 集中映射。
3. access/refresh Token 只存内存；禁止写入 localStorage/sessionStorage。
   唯一允许的主题持久化键为 `taskforge.theme`。
4. 不实现 HttpOnly Cookie，不修改后端认证架构。
5. 真实 API 优先；不得伪造指标、演示数据或“执行中/已完成”状态。
   `Task.total_tokens` 不更新，不得当作真实 Token 汇总展示。
6. Mock 只在 `npm run dev:mock` 的 Vite dev middleware 生效，不得进入生产 bundle。
7. 页面后续批次不得自行进入；04-D 各阶段必须逐阶段批准。04-D-1-W 已获授权并完成
   CD-01 至 CD-08 修复；归档前专项复核见
   `docs/PHASE_02_BATCH_04D1_FINAL_REVIEW.md`，结论 APPROVED，未 CLOSED。
   未获新授权不得进入 04-D-3 或修改生产架构。
8. 前端门禁：`npm ci && npm run type-check && npm run lint && npm run format:check &&
   npm run test && npm run build && npm run test:e2e`。

## 工程规范

- Python 3.11+，uv 管理依赖；Ruff + mypy(strict) + pytest。
- 异步优先：SQLAlchemy Async、httpx.AsyncClient。
- 数据库：UUID 主键、TIMESTAMPTZ、UTC；事务边界在 Service 层。
- 目录结构以 `docs/DEVELOPMENT.md` 为准。

## 完成标准

每批任务完成后提供：变更清单、测试命令与结果、安全边界核对、未完成项与风险。

## 当前项目状态（2026-11-30）

- 当前 Git 基线：`main` / `2886cb2c3f0ba2791d84dd936bca2dae74d08bc3`（04-D-1-W 修复
  提交，父提交 `0971bba85b61a5c6b8a05a2aa746a00142491551`）。04-D-2-W 的测试、文档与
  截图变更尚未提交；工作区若出现相关变更，属于本轮未提交交付物，不得误报为已产生新提交。
- 批次状态：
  - Phase 02 Batch 01–04-B 已完成；04-B 报告口径为 CLOSED（范围内）。
  - Batch 04-C-1、04-C-1.1、04-C-2 报告口径为 DELIVERED/已交付；其中 04-C-1.1
    报告明确“DELIVERED，未 CLOSED”，04-C-2 的最终人工归档状态未在本轮确认。
    历史 04-A 报告为 PARTIAL（凭据暴露待轮换），不得擅自改为 CLOSED。
  - Batch 04-C-3 已由用户于 2026-11-30 确认人工验收通过并正式归档；架构审查为
    APPROVED。
- 04-C-3 门禁（2026-11-29，当前 HEAD 已包含）：type-check / lint / format:check 通过；
  Vitest **32 files / 220 passed**；Playwright **30 passed**（主套件 26 + 真实
  Runtime/FakeProvider 4）；build 通过；生产 bundle 无 Element Plus/Mock；
  后端 `uv run pytest -q` **652 passed**、Ruff 200 files、mypy 123 files、
  `uv lock --check` 102 packages、Alembic head `0003_runtime_domain`；
  `git status --short -- backend` 为空。
- 04-C-3 范围：Run 级 SSE（Fetch + ReadableStream + Last-Event-ID）、SSE/REST 权威同步、
  公开实时事件面板、审批中心（列表/详情/批准/拒绝）、任务详情 HITL、结构化最终回答
  三层展示、精度感知时长与文案精简。无后端生产代码/Migration/Python 依赖变更；
  测试专用审批工具只存在于隔离 E2E 装配；未调用真实千问。
- 当前架构事实（后续批次必须沿用）：
  - 单实例、单 Uvicorn worker、FastAPI 进程内异步执行。`asyncio.Semaphore` 默认 5，
    只限制**本进程**执行槽位，不是跨进程全局并发控制；用户级并发由 PostgreSQL 用户行锁 +
    活动 Run/Task 计数原子准入（默认每用户 3）。
  - Dispatcher 从 PostgreSQL 领取 pending Run；`execution_owner`、`lease_generation`、
    `lease_expires_at` 是执行所有权；所有执行侧写入按 owner + generation fence。
  - LangGraph PostgreSQL Checkpointer 保存图状态；业务数据库是事实来源；执行侧
    Checkpoint 写入与 fence 校验在同一事务/同一连接内完成。
  - `RecoveryService` 启动后按 `TASKFORGE_RECOVERY_SCAN_INTERVAL_SECONDS`（默认 15s）
    周期扫描 PENDING、租约过期的 RUNNING、WAITING_APPROVAL；审批过期由
    `ApprovalService.expire_due()` 处理。恢复失败不得伪造终态。
  - SSE 只读 PostgreSQL `task_events`；服务端按 `sequence_number > Last-Event-ID` 轮询，
    经公开事件白名单投影为 SSE；不依赖进程内广播或内存队列；REST 是业务状态权威。
  - 生产 Tool Registry 只有 `calculator` 与 `get_current_time`，均 low risk 且
    `requires_approval=False`；`test_approval_tool` 仅存在于隔离 E2E 装配，不进入生产。
    因此生产环境当前无法自然触发人工审批链路。
- 04-C-3 关键语义（后续批次必须沿用）：
  - SSE 只连接当前选中且非终态 Run；切换/卸载/退出/Token 清空/终态必须
    `AbortController.abort()`，并以代际计数拒绝迟到帧；历史终态 Run 只用 REST。
  - 手动重试必须先中止旧连接并提升代际；旧连接迟到帧不得写入新状态。
  - 游标仅在事件成功处理后推进；重放/重复 id 不重复生成实体；每 Run 游标上限 20，
    最近事件内存上限 100；事件展示缓存随 Run 切换/游标重置清空；事件 ID 不连续属正常。
  - 重连失败预算只在新业务事件或连接稳定 ≥10 秒后重置；心跳/短暂连上立即 EOF
    不得重置预算；`token_expired` 刷新最多 2 次，避免无界重连或刷新风暴。
  - 断线不代表任务失败：SSE 只改变实时状态，任务/Run/步骤/工具/Token/最终回答仍以
    REST 为准；终态事件必须由 REST 确认后才显示“已结束”，确认失败保留有界刷新；
    不得用 SSE 预览冒充完整 `final_answer` 或用 SSE 计算 Token。
  - 重连使用 `Last-Event-ID` 与有界指数退避（1–15 秒、最多 6 次）；401 单飞刷新一次，
    403/404 停止，429/503 有界重试，400 游标重置一次；区分 `token_expired` /
    `connection_expired` / `server_shutdown` / `event_projection_failed`。
  - 审批列表无 task/run 过滤；仅按 SSE `approval_id`（校验 `task_id`）或限定页扫描并
    按 `task_id` 关联，禁止按工具名/时间/顺序猜测归属；审批 DTO 没有 `run_id`。
    退出登录必须清空审批缓存；切换任务/记录必须清空旧缓存并拒绝迟到响应。
  - 批准/拒绝必须显式确认、禁止自动批准与重复提交；409 重新拉取；网络中断导致结果
    未知时必须重新读取权威状态；批准成功不等于工具已执行；拒绝后的
    Task/Run/ToolResult 状态以真实 Runtime 持久化结果为准。
  - 结构化最终回答仅在可识别且合法时分层渲染（任务结果 / 验证摘要 / 原始 JSON），
    不硬编码 calculator/5187，不生成替代性散文；未知格式回退安全 Markdown。
  - Token 仍只来自选中 Run 的 `token_usage`；最终回答仍只来自 completed Task 的
    `final_answer`；Markdown 安全边界不变。
- 04-C-3 FakeProvider + 真实 Runtime 验收：隔离 8101 后端 / 5274 前端；真实 FastAPI +
  PostgreSQL + Checkpoint + LangGraph interrupt/resume + ApprovalService +
  RecoveryService，仅外部模型由确定性 Provider 替代；测试专用 `test_approval_tool`
  （medium risk、requires_approval、无外部副作用）只在该装配注册。真实链路验证：
  SSE live → `connection_expired` → `Last-Event-ID` 重连去重 → 审批中心批准 →
  Recovery 恢复 → completed + 结构化最终回答；另一条真实拒绝链 → Task/Run failed、
  ToolResult `approval_rejected`。该验收 Token 为 **240 / 60 / 300**。
- 04-C-2 FakeProvider 验收 Token **240 / 60 / 300**、真实 Qwen 验收 Token
  **2130 / 679 / 2809**、04-C-3 FakeProvider 验收 Token **240 / 60 / 300** 是相互
  独立的证据链，不得混用。04-C-2 真实 Qwen 事实继续有效：`qwen3.7-plus`、2 次模型
  调用、1 次 calculator、结果 5187；本地 `.env` 启用 `TASKFORGE_RUNTIME_ENABLED=true`
  与 `TASKFORGE_RECOVERY_ENABLED=true`，生产/仓库默认仍为 false；Windows 启动命令为
  `cd backend && uv run python -m app.run`；Provider/Checkpoint 门禁 fail-closed；
  旧 pending 任务通过应用层 `TaskService.cancel()` 取消（非公开 Cancel API）；
  真实 `final_answer` 仍为结构化 JSON 文本，前端按安全文本/结构化视图渲染。
- 04-C-3 归档前架构审查（2026-11-29）：**APPROVED**；未发现 P0，修复 6 个 P1
  （重复连接/迟到帧、心跳重置预算、单一飞行锁卡死、终态同步无恢复、审批缓存跨账号、
  `token_expired` 无界刷新）与 8 个 P2；详见
  `docs/PHASE_02_BATCH_04C3_ARCH_REVIEW.md`。审查后前端 220 个 Vitest、30 个
  Playwright 全部通过，后端 652 个测试未受影响。
- 当前阶段：04-D-0-R / 04-D-0-W / 04-D-1-R / 04-D-2-R 已完成；04-D-1-W 已交付并
  通过归档前专项复核（APPROVED，未 CLOSED）；04-D-2-W 已交付并通过证据收口
  （APPROVED，未 CLOSED），等待用户人工验收与手动归档。04-D-3-R 只读预检已完成
  （READY，仅限 04-D-3-P；`TOKEN_HARD_CAP_NOT_PROVEN`）。**04-D-3-P 已完成准备并
  通过 P-FR-01/P-FR-02 最终准入收口（PREPARED），等待用户审查与单独的真实调用授权**；
  未进入 04-D-3-W，不得自行进入。Token 方案 C 与不回显凭据方式已批准，W 启动前仍须
  复核前端装配与真实网络路径。后续顺序：
  04-D-3-W 真实 Qwen 最小场景（须用户单独授权；不得自动进入）→
  04-D-4 视觉/体验 → 04-D-5 上线准备。
  04-D 待办见 `docs/PHASE_02_BATCH_04C3_REPORT.md` Z.2。
- 04-D-1-W 已确认缺陷修复（CD-01 至 CD-08）：
  - CD-01：`runStream` 终态 REST 同步绑定 generation + task/run 身份，旧同步不得关闭新连接。
  - CD-02：`refresh()` 增加选择代际，迟到刷新不得回退用户选中的 Run。
  - CD-03：切换终态 Run 时清除可见事件与 Last-Event 展示，按 Run 游标仍隔离保留。
  - CD-04：SSE transport 增加首字节 20s / 读空闲 75s 超时，复用既有有界重连。
  - CD-05：创建准入使用 `max_user_concurrent`，默认值保持 3；用户行锁与原子准入不变。
  - CD-06：登录/退出通过 `sessionEpoch` 清理 TaskList、Dashboard、TaskDetail、Approvals、
    RunStream 的用户作用域缓存；Token 刷新不触发清理。
  - CD-07：E2E 截图默认写入 `frontend/test-results/screenshots/<run_id>`，正式验收显式写
    `docs/screenshots/04-d/04-d-1/`；禁止写入 04-C 历史目录。
  - CD-08：E2E 每次运行生成 `E2E_RUN_ID`，临时 PG 目录与 manifest 绑定；清理只读取本 run
    的 manifest，不扫描或按前缀批量删除；清理失败只记录，不扩大范围。
- 04-D-1-W 门禁（2026-11-30，工作区未提交）：后端 `uv run pytest -q` **656 passed**；
  Ruff 200 files、mypy 123 files、`uv lock --check` 102 packages、Alembic head
  `0003_runtime_domain`；前端 Vitest **33 files / 244 passed**；Playwright
  **27 + 4 = 31 passed**（主套件含新增跨账号隔离用例，Runtime 套件不变）；type-check /
  lint / format:check / build 通过；历史截图 33 个文件逐文件 SHA-256 与
  `docs/screenshots/04-d/04-d-1/historical-sha256.json` 一致。
- 04-D-2-W Agent 核心能力综合验收（2026-11-30，工作区未提交）：新增 5 个后端
  PostgreSQL/Graph/Checkpoint 场景与 3 个真实 Runtime Playwright 场景；后端 **661 passed**
  （收口前），Vitest **33 files / 246 passed**，Playwright **27 + 7 = 34 passed**；
  04-D-2-R 的 A9 running 取消浏览器 E2E 已补齐；Conversation + 最终 Message 采用
  API + 浏览器联合验收；审批超时为 Graph/DB 级（未新增 HTTP 浏览器超时场景）；
  未调用真实 Qwen。证据收口 E-1 至 E-6 已完成：复杂 DAG 精确断言与 step_completed
  计数；恢复术语改为同进程新 owner/generation 接管（generation takeover）；补充
  FakeProvider 能力边界与 04-D-3 预算/隔离/凭据准入；新增非法重规划图外 Finalization
  终态测试与取消后 Handler 退出/单槽位释放测试。收口专项 3 passed + E-5 复跑 1 passed，
  Ruff 通过；未重跑全量，历史 661/246/34 不得表述为收口后新结果。归档前证据核对与
  收口后结论为 APPROVED（未 CLOSED）。
- 04-D-3-P 真实 Qwen 验收准备（2026-11-30，工作区未提交）：新增
  `backend/scripts/acceptance_04d3/**`（SQLite 账本、原子预留、AttemptGuard 组合、
  Provider 包装、Transport 审计、隔离 Launcher、真实编排、本地受控 HTTP、资源保护）
  与 `backend/tests/acceptance_04d3/**` **40 项**无外部调用测试。P-FR-01 已实际启动
  真实临时 PostgreSQL、Alembic、官方 Checkpoint、真实 Graph/RunBudgetGuard、
  QwenProvider/Adapter、Uvicorn 与本地受控 HTTP，并验证启动失败清理、端口占用拒绝与
  凭据 fail-closed（本地端点固定合成 Key；非本地端点须显式授权且安全注入
  `TF_D3_QWEN_API_KEY`）；P-FR-02 以真实 DB 联合验证正常、内部重试、独立预算拒绝、
  Usage 缺失与账本重开计数，未使用兼容 AttemptGuard 替身。后端全量 **703 passed**
  （251.72s）、Ruff **221 files**、mypy 123、lock 102、Alembic
  `0003_runtime_domain`；未修改生产代码、公开 API、Schema、
  Migration、依赖、ADR、`.env` 或历史截图。用户已批准 Token 方案 C
  （`ESTIMATED_AUTHORIZED`：整批 30/60,000、单任务 6/20,000、计划 35,000、余量 25,000、
  Provider `max_retries=0`，调用前预留、Usage 确认、异常停止），但硬上限仍为
  `TOKEN_HARD_CAP_NOT_PROVEN`；凭据须以 `getpass`/SecureString 不回显注入，禁止写入
  命令行、日志、SQLite、报告或截图。`REAL_EXECUTION_AUTHORIZED=false`；真实 Qwen
  调用 0 次。报告见 `docs/PHASE_02_BATCH_04D3_PREPARATION_REPORT.md`；未进入
  04-D-3-W、未 CLOSED。
- 04-D-1 归档前专项复核（2026-11-30）：**APPROVED，未 CLOSED**；CD-01 至 CD-08
  逐项复核通过，额外修复：
  - CD-01：旧 `runLoop` 迟到 `finally` 不得清空新连接的 controller / `openedAt`。
  - CD-04：已 abort 的外部 signal 在监听注册后再次检查，避免空等首字节超时。
  - CD-06：`runStream` 在 `sessionEpoch` 变化时无条件 logout 清理（含按 Run 游标）。
  - CD-07：截图目录增加 `realpath` 校验，拒绝 junction/symlink 重定向到仓库外或 04-C。
  残余风险（F2 HTTP running 取消、F4 HTTP 429/503/403、F7 真实网卡故障注入、
  P3 技术债）不阻塞 04-D-2 规划，详见
  `docs/PHASE_02_BATCH_04D1_FINAL_REVIEW.md` G 节。
- 真实 Qwen 预算冻结（仅 04-D-3，且需单独授权）：单任务最多 6 次模型调用、20,000 Token；
  整批最多 30 次模型调用、60,000 Token；调用前检查、调用后核算；出现预算不足、
  usage 无法确认、重复执行风险或账本状态不确定时停止。04-D-1/04-D-2 全部使用
  FakeProvider，不消耗真实 Qwen 额度。
- 审批验收路径（04-D 待确认）：生产无 `requires_approval` 工具；默认使用隔离 E2E
  `test_approval_tool` + FakeProvider。若需要真实 Qwen 审批，优先在隔离装配中替换
  Provider（测试装配变更）；若要新增生产审批工具，属于后端生产代码变更，必须单独批准。
- 独立未关闭安全事件：历史 Qwen API Key 会话暴露事件继续未关闭，不得宣称已轮换或已关闭。
- 冻结决策保持不变，详见 `docs/DECISIONS.md`。
