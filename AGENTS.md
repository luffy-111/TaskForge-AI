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

## 当前项目状态（2026-12-03）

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
  （READY，仅限 04-D-3-P；`TOKEN_HARD_CAP_NOT_PROVEN`）。04-D-3-P 已提交
  `ad54cab`（PREPARED，P-FR-01/P-FR-02 收口）。04-D-3-W 已由用户手动执行：运行
  01/02 均因真实 **401** 停止，运行 03 使用新 Standard API Key 完成 **Q1–Q3 PASS、
  Q6 PASS**；Q4/Q5 未执行。04-D-3-W 核心场景通过但**尚待最终验收收口，未 CLOSED**；
  认证根因仍为 `AUTHENTICATION_CAUSE_NOT_CONFIRMED`（不归因旧 Key）。验收包装层的
  事件循环资源缺陷与 HTTP 响应计量已修复并通过本地回归，同批次恢复机制已通过真实
  恢复验证。04-D-3-BROWSER-Q1-PREP 已完成（PREPARED），Q1 浏览器验收截图已归档为
  2026-11-30 上传、2026-12-02 重存的副本。运行 05 的 Q2 失败于
  `planning_failed:invalid_plan_json`；已确认验收装配 `qwen_max_output_tokens=512`
  为配置缺陷，04-D-3-R2-W 已恢复 4096、补齐 Provider 诊断/Q2/Q3 语义断言/确定性
  测试。后续运行 06 的 Q2 因验收 10 秒 ReadTimeout 失败
  （`planning_failed:provider_error:retry_budget_exhausted`，单次 attempt uncertain）；
  04-D-3-TR 已把验收 Timeout 统一为 **60 秒**、保留原始异常类型并导出 Evidence
  `attempts`（**REPAIR_PREPARED**），本轮真实 Qwen 调用 **0**。真实账本因 Run 06
  处于 `stopped`：12 attempts（9 confirmed / 2 failed / 1 uncertain），剩余
  **18 次 / 36,033 Token**；不得自动 resume、清除 uncertain 或重跑 Q2/Q3。
  Q4/Q5 未执行；不得自动执行 Q1/Q2/Q3/Q4/Q5、自动重试或进入 04-D-4。Token 方案 C
  已批准，硬上限仍为 `TOKEN_HARD_CAP_NOT_PROVEN`。04-D-3-BUDGET-INHERITANCE 与
  BUDGET-INHERITANCE-HARDENING 已归档（提交 `2d0321a`）；真实预算继承已执行：父批次
  `d3w-2026-12-01` 持久封印、12 条历史 Attempt 不变，子批次
  `d3w-2026-12-01-bi-01` 继承 **18 次 / 36,033 Token**。2026-12-03 运行
  `d3w-2026-12-01-07` 完成真实 Qwen Q2/Q3 验收：两项均 completed/PASS、
  failed_checks 0、replan 0，4 次模型调用全部 HTTP 200；子批次已用 4 次 /
  8,342 Token，剩余 **14 次 / 27,691 Token**，`batch_status=open`。Q4/Q5
  `NOT_EXECUTED`；Q6 仍为历史 API 级证据。04-D-3 已于 2026-12-03 由用户最终验收通过并正式 **CLOSED**；交付
  `docs/PHASE_02_BATCH_04D3_FINAL_ACCEPTANCE_REPORT.md`。Q4/Q5 接受为
  `NOT_EXECUTED`，Q6 为 API 级，Q3 无会话证据；`TOKEN_HARD_CAP_NOT_PROVEN` 与
  历史 Key 撤销未确认作为遗留风险保留；子批次保持 `open`，剩余 14 次 / 27,691
  名义 Token 不再用于本阶段。04-D-4 状态 **READY_TO_START**（仅记录既有计划，未实施）。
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
- 04-D-3-P 真实 Qwen 验收准备（2026-11-30，已提交 `ad54cab`）：新增
  `backend/scripts/acceptance_04d3/**`（SQLite 账本、原子预留、AttemptGuard 组合、
  Provider 包装、Transport 审计、隔离 Launcher、真实编排、本地受控 HTTP、资源保护）
  与 `backend/tests/acceptance_04d3/**` **58 项**无外部调用测试。P-FR-01 已实际启动
  真实临时 PostgreSQL、Alembic、官方 Checkpoint、真实 Graph/RunBudgetGuard、
  QwenProvider/Adapter、Uvicorn 与本地受控 HTTP，并验证启动失败清理、端口占用拒绝与
  凭据 fail-closed（本地端点固定合成 Key；非本地端点须显式授权且安全注入
  `TF_D3_QWEN_API_KEY`）；P-FR-02 以真实 DB 联合验证正常、内部重试、独立预算拒绝、
  Usage 缺失与账本重开计数，未使用兼容 AttemptGuard 替身。后端全量 **721 passed**
  （290.27s）、Ruff **223 files**、mypy 123、lock 102、Alembic
  `0003_runtime_domain`；未修改生产代码、公开 API、Schema、
  Migration、依赖、ADR、`.env` 或历史截图。Token 方案 C
  （`ESTIMATED_AUTHORIZED`：整批 30/60,000、单任务 6/20,000、计划 35,000、余量 25,000、
  Provider `max_retries=0`）已批准，但硬上限仍为 `TOKEN_HARD_CAP_NOT_PROVEN`。
  报告见 `docs/PHASE_02_BATCH_04D3_PREPARATION_REPORT.md`。
- 04-D-3-W 真实 Qwen 授权与入口（2026-11-30，工作区未提交）：用户已单独授权本次
  真实 Qwen 综合验收（`REAL_EXECUTION_AUTHORIZED=true` 仅限本批次），Token 仍为
  `ESTIMATED_AUTHORIZED` / `TOKEN_HARD_CAP_NOT_PROVEN`。新增
  `backend/scripts/acceptance_04d3/run_real.py`：启动前完成批次/账本/端口/策略门禁，
  用 Python `getpass` 不回显读取 Key，Key 仅进入本进程并在隔离服务启动前取出；
  PostgreSQL/Alembic/Checkpoint/前端子进程不继承 Key；支持 Q1-Q6 场景、
  Conversation/Message 与 Run/Step/ToolCall/ToolResult 证据落盘。场景文本与预算已
  对齐授权：Q1 5,000、Q2 8,000、Q3 8,000、Q6 0、Q4 9,000、Q5 5,000。
- 04-D-3-W 真实运行事故与恢复（2026-11-30）：批次 `d3w-2026-12-01`。运行
  `d3w-2026-12-01-01`（Task `de35b0ee-8174-485f-a98d-02295d756375`）与
  `d3w-2026-12-01-02`（Task `c4200c11-8ce9-4db7-a2b6-5352a46e9dfb`）均在首次
  `POST .../chat/completions` 返回 **401**，Task failed、`execution_blocked`、
  `replan_count=0`，批次两次 stopped。认证链路经合成 Key 与本地非本地判定端点
  验证，Authorization 精确匹配，**AUTHENTICATION_CAUSE_NOT_CONFIRMED**，不得归因
  旧 Key。`isolation.py` 已修复跨事件循环启动/关闭 Checkpoint/Database/Provider 的
  缺陷：资源在 Uvicorn 线程同一循环内启动与释放，`stop()` 仅信号/join 且幂等；
  旧 `responses_received` 重命名为 `http_responses_received`（401 计 1）。
  `resume_stopped()`/`--resume-stopped` 已通过两次真实恢复验证，保留首次失败与
  审计。运行 `d3w-2026-12-01-03` 使用新 Standard API Key 获得 HTTP 200，完成
  Q1（2,744 Token）、Q2（3,661）、Q3（3,859），Q6 PASS，均 `replan_count=0`；
  Q4/Q5 未执行。账本 `open`：8 次尝试、8 次 HTTP 响应、6 次 Usage 确认、剩余 22 次 /
  45,600 Token、unresolved 0。回归：验收专项 **58 passed**、后端全量 **721 passed**
  （290.27s）、Ruff **223 files**、mypy 123、lock 102、Alembic
  `0003_runtime_domain`；本轮真实 Qwen 新增调用 **0**。报告见
  `docs/PHASE_02_BATCH_04D3_INCIDENT_REPORT.md`；结论：核心场景 PASS，04-D-3-W
  待最终验收收口，未 CLOSED。
- 04-D-3-BROWSER-Q1-PREP（2026-11-30，工作区未提交）：新增
  `backend/scripts/acceptance_04d3/evidence.py` 完整 Evidence 导出（隔离 PostgreSQL
  中的 Task/Run/Plan/Steps/ToolCalls/ToolResults/Token/Message，`NullPool` 独立循环
  读取，脱敏无 Key/Authorization/原始响应）；`run_real.py` 增加 `--manual-review`
  （要求 `--start-frontend`），场景完成并写入 Evidence 后保留 Runtime/FastAPI/临时
  PostgreSQL/前端，输出服务 URL、独立验收账号、Task ID 与 Evidence 路径，按 Enter
  或 Ctrl+C 后清理；`isolation.py` 增加 `retain_on_stop`/`cleanup_retained()`、幂等
  `stop()`、Windows 前端进程树 `taskkill /T /F`，验收就绪改为 `/health/live` + 直接
  `SELECT 1`（避免应用第二 Checkpoint 连接池在负载下阻塞）。新增保留/正常退出/异常
  退出/证据完整性测试。验收专项 **60 passed**、后端全量 **723 passed**、Ruff
  **224 files**、mypy 123、lock 102、Alembic `0003_runtime_domain`；真实 Qwen
  调用 **0**，未修改生产代码/公开 API/Schema/Migration/依赖/ADR/`.env`/历史截图及
  真实账本/Evidence。报告见
  `docs/PHASE_02_BATCH_04D3_BROWSER_PREPARATION_REPORT.md`；状态 PREPARED，未
  CLOSED，未进入 04-D-4。
- 04-D-3-R2-W INVALID_PLAN 成组根因修复（2026-12-02，工作区未提交）：
  - 运行 05 Q2（Task `f324b626-5803-4e21-a499-c1f8ad94f517` / Run
    `814cfe30-782d-429f-8d07-e43eef65380a`）真实失败于
    `planning_failed:invalid_plan_json`，Run Token `643 / 512 / 1155`，无
    Steps/ToolCalls/ToolResults。`DIRECT_FAILURE_CONFIRMED`。
  - 验收装配 `qwen_max_output_tokens=512` 与生产默认 4096 不一致，且 completion
    恰为 512；`ACCEPTANCE_CONFIGURATION_DEFECT_CONFIRMED`。运行 05 未保留原始输出与
    `finish_reason`，截断只是高置信度推断，`ROOT_CAUSE_NOT_CONFIRMED`。
  - 修复：验收默认/`run_real`/preflight/实际 HTTP `max_tokens`/`output_reserve`
    统一为 4096；`start_isolated_services()` 支持显式输出上限；本地低预算测试仍可
    显式 512；未修改生产 Settings、Planner JSON 契约或预算语义。
  - 新增 `ProviderDiagnostics`（attempt/task/run、fingerprint、max_output_tokens、
    stage、http_status、finish_reason、content_length/sha256、request_id、Usage、
    错误类别；`finish_reason=length` → `OUTPUT_TRUNCATED_REPORTED`），成功与失败均
    写入 Evidence，不保存原始响应/Header/Key。
  - 强化 Q2/Q3 语义断言（表达式与结果、双计算独立步骤、ToolCall/步骤表达式一致、
    依赖路径与执行顺序、时间 offset/ISO、最终回答证明、Token 一致性）并新增负向测试。
  - 门禁：验收专项 **98 passed**、后端全量 **761 passed**、Ruff **228 files**、
    mypy 123、lock 102、Alembic `0003_runtime_domain`、`git diff --check` 通过。
    生产代码/API/Schema/Migration/依赖/ADR/`.env` 未改；真实 Qwen 调用 **0**。
  - Q1 六张截图已按 SHA-256 一致归档到 `docs/screenshots/04-d/04-d-3/`；来源为
    2026-11-30 上传 ChatGPT、2026-12-02 重存的副本，不得宣称与已删除原图字节一致。
  - 真实账本只读核对：`open`，11 次 attempts（9 confirmed / 2 failed），
    `http_responses_received=11`，剩余 **19 次 / 41,772 Token**；Evidence 01–05
    哈希未变，R2 收口时 Evidence 06 尚不存在（Run 06 后已存在，见下一项），
    账本哈希未变。Q4/Q5 NOT_EXECUTED；
    `TOKEN_HARD_CAP_NOT_PROVEN`。报告见
    `docs/PHASE_02_BATCH_04D3_INVALID_PLAN_REPAIR_REPORT.md`；
    状态 **REPAIR_PREPARED — WAITING FOR REAL EXECUTION AUTHORIZATION**，
    04-D-3-W 未 CLOSED，04-D-4 未启动。
- 04-D-3-TR Provider Timeout 修复准备（2026-12-02，工作区未提交）：
  - Run 06 Q2（Task `6f34ad0b-7152-4775-8c5d-17f053ec9da9` / Run
    `844fcf89-015a-4f1b-b527-76a0b21729fe`）真实失败于
    `planning_failed:provider_error:retry_budget_exhausted`；账本记录原始
    `ReadTimeout`，单次 attempt 约 10.25 秒后 `uncertain`，`http_status=null`，
    `usage_confirmed` 不增加，批次 `stopped`（`provider_terminal_failure:
    retry_budget_exhausted`）。
  - 修复：验收 Timeout 统一为 **60 秒**（`REAL_QWEN_TIMEOUT_SECONDS`），
    `start_isolated_services()` 增加显式参数，Settings/httpx client/`run_real`/
    preflight 全部一致；`qwen_max_output_tokens=4096`、`qwen_max_retries=0` 不变；
    本地测试可显式使用 0.2 秒；未修改生产 Settings/Planner 300 秒/Run 1800 秒。
  - 诊断：分别保留 `transport_error_class`、`provider_error_class`、`timeout_phase`、
    `elapsed_ms`、`transport_started_at`、`transport_finished_at`；Timeout 分类为
    `PROVIDER_TIMEOUT`；Provider 归一化异常不再覆盖原始传输异常。
  - Evidence：新增 top-level `attempts`（白名单字段，含成功与失败 attempt）、
    `qwen_timeout_seconds`、`qwen_max_retries`；账本以 `mode=ro` 读取；不导出
    Key/Authorization/请求体/响应体。
  - 测试：新增 `tests/acceptance_04d3/test_timeout_repair.py` T01–T05 共 **13** 项；
    验收专项 **111 passed**、后端全量 **774 passed**、Ruff **229 files**、mypy 123、
    lock 102、Alembic `0003_runtime_domain`、`git diff --check` 通过；真实 Qwen 调用
    **0**。
  - 真实账本：`stopped`，12 attempts（9 confirmed / 2 failed / 1 uncertain），剩余
    **18 次 / 36,033 Token**；账本 SHA-256
    `8CEDAB6408B8A36D856A729A0D43235ED1125635E3F6D23F0D64E7CC47F19EAA`，mtime 仍为
    Run 06 停止时刻；Evidence 01–05 哈希未变，06 未修改
    （`BD8A4DEFFA4EED93011F6ED3B037EAE07945B801CB38E08717A8FB362D468FFE`）。
  - 报告见 `docs/PHASE_02_BATCH_04D3_TIMEOUT_REPAIR_REPORT.md`；状态
    **REPAIR_PREPARED — WAITING FOR REAL EXECUTION AUTHORIZATION**；不得自动 resume、
    清除 uncertain、重跑 Q2/Q3 或进入 04-D-4。
- 04-D-3-BUDGET-INHERITANCE 方案 C 准备（2026-12-02，工作区未提交）：
  - `AcceptanceLedger.inherit_remaining_budget()` 在同一 SQLite 账本内建立一次性
    子批次；父批次必须 `stopped`，且精确匹配已审查事实：12 attempts
    （9 confirmed / 2 failed / 1 uncertain）、confirmed 14,092 + failed 4,136 +
    uncertain 5,739 = 23,967，剩余 **18 次 / 36,033 Token**。
  - Uncertain 按已消耗继承（5,739 参与扣减），不退款、不删除、不重试；父批次
    12 条 attempt 永久只读保留。
  - 新表 `child_batches`（`parent_batch_id` UNIQUE）与 `inheritance_audit`
    （parent/child 均 UNIQUE；UPDATE/DELETE 触发器拒绝）；审计记录父/子批次、
    来源快照 SHA-256、继承 attempts/Tokens、uncertain 已消耗数、时间戳与
    `budget-inheritance-v2` 策略版本。
  - 继承在 `BEGIN IMMEDIATE` 单事务内完成校验、子批次插入与审计插入；并发/重启
    后数据库唯一约束保证只有一个成功；失败全部回滚。
  - `run_real` 可打开继承子批次，但要求审计记录与预算一致（任务上限 6 / 20,000、
    `ESTIMATED_AUTHORIZED` 已授权）；preflight 新增批次/任务预算与
    `parent_batch_id`。
  - 新增 `tests/acceptance_04d3/test_budget_inheritance.py` T01–T12 共 **13 passed**；
    验收专项 **124 passed**、后端全量 **787 passed**、Ruff **230 files**、mypy 123、
    lock 102、Alembic `0003_runtime_domain`、`git diff --check` 通过；真实 Qwen
    调用 **0**。
  - 真实账本 SHA-256 `8CEDAB6408B8A36D856A729A0D43235ED1125635E3F6D23F0D64E7CC47F19EAA`
    与 mtime 未变；Evidence 01–06 哈希未变；真实账本未执行继承。
  - 报告见 `docs/PHASE_02_BATCH_04D3_BUDGET_INHERITANCE_REPORT.md`；状态
    **PREPARED — WAITING FOR USER REVIEW**；不得自动继承、resume 父批次、清除
    uncertain、重跑 Q2/Q3 或进入 04-D-4。
- 04-D-3-BUDGET-INHERITANCE-HARDENING（2026-12-02，工作区未提交）：
  - P2-1：`run_real` 只要 `ledger.is_inherited` 就无条件执行完整继承审计；子批次
    打开时也由 `AcceptanceLedger._open_existing()` 校验，缺失/不匹配即 fail-closed。
  - P2-2：父批次固定 `d3w-2026-12-01`；Snapshot 覆盖父 meta、预算、全部 Attempt
    字段、分类、继承额度与 Output Reserve 4096；打开、reserve、真实执行前均重算
    SHA-256 并比较。
  - P2-3：继承审计行即持久封印；`reserve`、`resume_stopped`、`stop`、
    `assert_real_execution_allowed` 均拒绝已继承父批次，不依赖 uncertain 是否存在。
  - P2-4：移除 `expectations` 参数；只允许固定父批次，禁止 child-as-parent 与
    child → grandchild 链式继承。
  - P2-5：`child_batches` 增加预算/身份字段 UPDATE 触发器与 DELETE 触发器；继承
    验证要求四个保护触发器存在；child、审计、父来源与预算三者一致。
  - P2-6：`run_real` 真实模式只允许
    `D:\TaskForgeAcceptance\04d3\d3w.sqlite`，禁止 `--init-ledger`，必须打开继承
    子批次；loopback 测试夹具不受真实路径限制。
  - P2-7：新增 `test_budget_inheritance_hardening.py` H01–H15（含 H08b）**16
    passed**；继承 + hardening **29 passed**、验收全量 **140 passed**、后端全量
    **803 passed**（此前一次 801 passed / 1 flaky，单独重跑通过，最终复跑通过）；
    Ruff **231 files**、mypy 123、lock 102、Alembic `0003_runtime_domain`。
  - 真实 Qwen 调用 **0**、真实账本读写 **0**、生产代码修改 **0**、Git 写操作 **0**。
  - 报告见 `docs/PHASE_02_BATCH_04D3_BUDGET_INHERITANCE_HARDENING_REPORT.md`；状态
    **REPAIR_PREPARED — WAITING FOR USER REVIEW**；不得自动继承、resume 父批次、
    清除 uncertain、重跑 Q2/Q3 或进入 04-D-4。
- 04-D-3-FINAL-CLOSURE（2026-12-03，工作区未提交）：真实预算继承与 Run 07 Q2/Q3
  真实 Qwen 验收完成：子批次 `d3w-2026-12-01-bi-01` 继承 18 次 / 36,033 Token；
  Run `d3w-2026-12-01-07` 的 Q2/Q3 均 completed/PASS、failed_checks 0、replan 0，
  4 次模型调用全部 HTTP 200；已用 4 次 / 8,342 Token，剩余 **14 次 / 27,691 Token**，
  `batch_status=open`。预算继承审计与父批次 Snapshot 重算一致；父批次 12 条历史
  Attempt、recovery_log 与 Evidence 01–06 哈希均未变。Q4/Q5 `NOT_EXECUTED`；
  Q6 仍为历史 API 级证据。真实 Qwen 调用 4 次（本轮收口核验 0 次）；真实账本只读
  核验；无 Git 写操作；无生产代码修改。报告见
  `docs/PHASE_02_BATCH_04D3_FINAL_ACCEPTANCE_REPORT.md`；状态 **CLOSED**（2026-12-03
  用户最终验收通过）；04-D-4 状态 **READY_TO_START**（未实施）。
- 04-D-3 正式关闭（2026-12-03，工作区未提交）：用户接受最终收口核验报告并批准关闭。
  最终状态：04-D-3-P / 04-D-3-W / 04-D-3-R2-W / 04-D-3-TR /
  04-D-3-BUDGET-INHERITANCE / 04-D-3-BUDGET-INHERITANCE-HARDENING /
  04-D-3-BUDGET-INHERITANCE-EXECUTION = **CLOSED**；
  04-D-3-MANDATORY-ACCEPTANCE = **PASS**；04-D-3 = **CLOSED**；
  04-D-4 = **READY_TO_START**。历史阶段状态、事故事实与原始证据保留，不改写。
  04-D-4 既有冻结范围为产品体验与视觉优化（`docs/DEVELOPMENT.md` 04-D 阶段规划、
  `docs/FRONTEND_DESIGN.md` 十三节）：视觉一致性精修、最终回答多场景兼容、SSE 长时
  稳定性、失败/恢复与取消/审批冲突等体验收尾；仅记录既有计划，不设计新架构、不修改
  前后端代码、不启动 04-D-4。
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
- Phase 03-A 安全配置 Fail-Closed（2026-12-04，工作区未提交）：修复 JWT 默认密钥校验
  失效；`ENVIRONMENT` 必须显式配置（development/test/production，`prod` 归一化为
  production）；JWT Secret 改为 `SecretStr` 并拒绝空值、仓库默认值、占位符、少于 32
  UTF-8 字节或字符多样性不足的值；production 拒绝默认数据库用户名、默认/占位/空密码，
  CORS 仅允许显式 HTTPS 且禁止 localhost/loopback/unspecified、通配符、凭据、路径、
  查询与片段；lifespan 在打开任何数据库/Redis/Checkpoint 资源前调用
  `validate_security()`。报告见 `docs/PHASE_03_A_CONFIG_HARDENING_REPORT.md`。
- Phase 03-A-R1 独立复核问题修复（2026-12-04，工作区未提交）：修复生产数据库凭据
  Query 覆盖绕过——校验改用 SQLAlchemy/asyncpg 最终连接参数，并拒绝
  `user`/`username`/`password`/`passfile`/`host`/`hostaddr`/`port`/`database`/
  `dbname`/`dsn`/`service` Query 覆盖（含编码键名、大小写、空值与重复参数）；CORS
  主机校验增加尾点规范化、IPv4/IPv6 loopback、unspecified 与 IPv4-mapped IPv6；
  测试进程通过 `Settings.model_config["env_file"] = None` 隔离本地 `.env`，显式
  `_env_file=` 仍可用。门禁：专项 **80 + 7 passed**、后端全量 **878 passed**
  （624.47s）、Ruff 232 files、mypy 123、lock 102、`git diff --check` 通过。
  原始 03-A 与 R1 状态均为 **未 CLOSED**，当前
  **REPAIR_COMPLETE — READY_FOR_INDEPENDENT_REVIEW**，等待用户验收与独立归档。
  现有本地 `.env` 若仍使用默认 JWT Secret 或省略 `ENVIRONMENT`，启动将按设计失败，
  需显式配置后再运行。
- Phase 03-A-R2-FIX（2026-12-04，工作区未提交）：修复 SQLAlchemy Fragment Query
  解析差异——生产环境拒绝 DATABASE_URL 字面量 `#`，用 `make_url()` 的 `query` 检查
  全部键（含编码/大小写/空值/重复/列表），并使用 asyncpg dialect 最终参数校验
  user/password；补充 `#?host/port/database/user/password` 回归与真实 Dialect 断言。
  `Settings.database_url` 改为 `database_url_secret: SecretStr`（repr/str/model_dump
  不含密码），保留 `database_url` 兼容属性与 `model_copy` 兼容；新增脱敏测试。
  专项 **99 passed**、全量 **890 passed**（611.84s）、Ruff 232 files、mypy 123、lock 102、
  `git diff --check` 通过。子进程 `.env` 隔离复核结论为 P3，未扩大修改范围。
  当前 **REPAIR_COMPLETE — READY_FOR_INDEPENDENT_REVIEW（未 CLOSED）**。
- Phase 03-A-R3 独立复核与最终归档（2026-12-04）：R3 专项 **99 passed**；历史全量
  **890 passed**（611.84s）未重跑；Ruff / Format / mypy / lock / `git diff --check`
  通过。独立验证 Fragment Query（`#?host/port/database/user/password`）均被拒绝，
  SQLAlchemy 2.0.58 / asyncpg 0.30.0 Dialect 最终参数与启动前失败顺序一致；
  `database_url_secret` 的 repr/str/model_dump/model_dump_json 不含密码，
  `Settings(database_url=...)`、环境别名、兼容属性、`model_copy`、SQLAlchemy URL
  对象及 Database 初始化均通过；JWT、环境、CORS、启动校验无回归。
  阶段状态：**03-A-R1 = CLOSED、03-A-R2-FIX = CLOSED、03-A-R3 = PASS、
  03-A 工程验收 = CLOSED（以本轮归档提交成功为前提）、03-B = READY_TO_START**。
  外部凭据安全事件独立保留：R3 兼容性探测曾意外触发默认 dotenv 加载，终端出现环境
  URL；URL 是否包含真实凭据及凭据轮换状态尚待用户确认；不得重新读取/搜索/输出该
  URL，不得宣称凭据事件已关闭。遗留 P3：子进程 dotenv 隔离、管理员 CLI/
  `--lifespan off`、兼容属性与序列化取舍、README/SECURITY.md 文档债。
- Phase 03-B Batch A1 HTTP 请求体保护（2026-12-05，工作区未提交）：新增纯 ASGI
  `backend/app/core/body_limit.py` 的 `BodyLimitMiddleware`，在 FastAPI 读取请求体前按
  方法 + 路径执行默认限制：认证 16 KiB、普通请求/未知路由 64 KiB、任务创建 1 MiB、
  会话创建 8 KiB、审批决策 8 KiB；`Content-Length` 快速拒绝，分块传输按实际字节累计；
  读取空闲超时 10 秒、总超时 60 秒；重复/非法 `Content-Length`、TE+CL、非 chunked
  传输编码、非 identity 内容编码返回 400/40001；超限返回 413/41301；HTTP/1.x 带
  `Connection: close`，HTTP/2 不发送。`TaskCreate.config` 新增 64 KiB 序列化大小、
  深度 8、节点 1000、对象键 200、数组 100、字符串 16384、拒绝 NaN/Infinity 校验；
  深层嵌套与非法 UTF-8 JSON 返回 400/40001 而不是 500。中间件顺序为
  `ServerError -> CORS -> BodyLimit -> Exception -> Router`，不缓冲/拼接请求体，
  SSE 与流式响应不变。新增单元 **34**、ASGI 集成 **5**、Uvicorn 实际 HTTP framing
  **3**、API 集成 **15** 测试；后端全量 **947 passed**（632.41s）；Ruff、mypy
  **124 files**、`uv lock --check` 102、`git diff --check` 通过。当前
  **IMPLEMENTATION_COMPLETE — WAITING FOR USER REVIEW（未 CLOSED）**；A2 Redis
  分布式限流未实现，slowapi 仍为进程内限流；未修改认证/JWT/数据库 Schema/Runtime/
  Worker/调度/依赖；04-D-4 未启动。
- Phase 03-B Batch A1-R-FIX（2026-12-05，工作区未提交）：修复 A1-R 的 P1-01 与
  P2-01 至 P2-04。`BodyLimitExceeded` / `BodyLimitTimeout` 改为继承 Starlette
  `HTTPException`，利用 FastAPI 对 `HTTPException` 的重抛机制，由针对性 handler
  返回真实 FastAPI 路由的 **413/41301** 与 **408/40001**，并保留 HTTP/1.x
  `Connection: close`、HTTP/2 不发该头。`root_path` 按 Starlette
  `get_route_path` 语义剥离合法路径段前缀，Auth/Task/Conversation/Approval 限额
  不再错配。移除全局 `RecursionError` / `UnicodeDecodeError` handler：深层 JSON、
  非法 UTF-8 仍由 FastAPI 解析边界返回 400/40001，业务层同名异常回到 500/50001。
  请求体超时配置改为有限正数（拒绝 0/负数/NaN/Infinity），production 下
  `BODY_LIMIT_ENABLED=false` 在启动安全校验阶段 fail-closed；development/test 仍可
  显式关闭。补充 `.env.example` 的 `BODY_LIMIT_*` / `BODY_READ_*`，更新 API/
  SECURITY/ARCHITECTURE 文档，明确 413/408/400/422、root_path、保护范围与
  TaskCreate.config 64 KiB 仅针对客户端 config 字段。新增真实 `create_app()`
  分块/超时/断连/SSE `Content-Length: 0` 回归及配置启动测试；专项 **230 passed**
  （74.46s，含既有 A1 回归）；后端全量 **986 passed**（651.14s）。当前
  **REPAIR_COMPLETE — READY_FOR_INDEPENDENT REVIEW（未 CLOSED）**；A2 未实现，
  04-D-4 未启动。
- Phase 03-B Batch A1 最终归档（2026-12-05）：A1-R2 独立复核 **PASS**；A1-R-FIX
  **CLOSED**；A1 工程验收 **CLOSED**（以本轮归档提交成功为前提）；
  03-B-A2 **READY_TO_START**。最终验收证据：A1 初版全量 **947 passed**；A1-R-FIX
  专项 **230 passed**、全量 **986 passed**（5 warnings，exit 0）；A1-R2 独立专项
  **188 passed**（3 warnings）；Ruff / Format **238 files** / mypy **124 source
  files** / `uv lock` **102 packages** / `git diff --check` 通过；P0/P1 = 0，
  无阻断归档的 P2。剩余边界：1) 子进程默认 dotenv 加载尚未实现完全隔离，不得
  宣称所有子进程均未读取真实配置文件；2) 测试实际 PostgreSQL、JWT、Qwen 配置由
  测试环境变量覆盖；3) 反向代理和网关级完整 wire 保护尚未实现；4)
  `TaskCreate.config` 64 KiB 限制不覆盖合并后的 `attachment_ids`；5) HTTP/2 仅
  ASGI 层验证；6) `pgserver` GBK 解码线程告警未修复；7) `--lifespan off` 的启动
  安全边界仍然存在；8) Phase 03-A 的独立凭据安全事件未关闭，不得覆盖其历史记录。
- Phase 03-B Batch A2 Redis 分布式限流（2026-12-05，工作区未提交）：新增
  `backend/app/ratelimit/` 异步限流包（策略、身份规范化、独立 Redis 连接池、Lua
  Fixed/Sliding Window、熔断、IP 前置中间件、用户依赖、响应头）。旧
  `app/core/ratelimit.py`、slowapi 装饰器与 `app.state.limiter` 已移除（slowapi
  依赖仍保留在依赖清单），认证端点迁移到新 IP 限流器，不存在双限流器；中间件顺序为
  `ServerError -> CORS -> BodyLimit -> IPRateLimit -> Exception -> Router`。用户级
  限流在认证后执行；Task Create/Conversation Create/Approval Decision Fail-Closed，
  Run Query/SSE Connect/Task Cancel/Logout Fail-Open；生产环境禁止关闭
  `RATE_LIMIT_ENABLED`。新增子进程 dotenv 隔离入口
  `TASKFORGE_DISABLE_DOTENV` 与哨兵测试。A2-IT 在用户提供的隔离 Redis 7.4.11
  （容器 `taskforge-a2-redis-test`，label `purpose=taskforge-a2-acceptance`，
  Windows `127.0.0.1:16384`）执行真实集成。独立复核 A2-R 发现并保留两项 P1：
  Sliding Window Key TTL 仅 `window+grace`，上一窗口在下一窗口第 5 秒提前过期，
  可提前获得完整配额；半开探测被取消时 `CancelledError` 绕开成功/失败路径，
  永久占用唯一探测资格。A2-R-FIX 已修复：Sliding 使用 Redis `TIME` 计算的
  `PEXPIREAT` 绝对过期（当前 Key 覆盖下一窗口 + grace），Fixed 保持窗口 + grace；
  熔断引入 generation + `_AttemptTicket`，旧 generation 迟到结果被忽略，半开取消
  确定性地重新进入有界 Open 并释放槽位；异常分类仅将 Redis 连接/超时/响应错误、
  内建超时与 `OSError` 视为基础设施故障，脚本/结构异常单独计数，`AttributeError`
  等程序缺陷不被 Fail-Open 掩盖；`redis_url` 改为 `SecretStr`（`REDIS_URL`、
  构造、`model_copy` 兼容，repr/model_dump 不含密码）；失败/恢复测试使用唯一
  prefix fixture，测试后无残留 Key。真实 Redis：**20 passed**（0 skipped），
  含 Sliding 参与期限、60s 生产窗口期限、半开取消后真实恢复。门禁：
  后端统一全量 **1111 passed / 0 skipped**（719.04s，真实 Redis 同进程执行）、
  A2 专项 **210 passed**、A1 + tests/api **155 passed**；
  Ruff / Format **255 files**、mypy **132 source files**、lock **102 packages**、
  `git diff --check` 通过；前端沿用同工作树 Vitest **34 files / 271 passed** 与
  build 证据。A2-R2 独立复核：真实 Redis **20 passed**、聚焦专项 **151 passed**，
  TTL 按 Redis TIME 精确验证允许 6 次且 `remaining` 与公式一致；结论 PASS。
  证据边界：两客户端为同进程独立连接池；故障恢复用 loopback TCP 代理，未停止/
  重启 Redis 容器；半开取消测试的取消点位于确定性 gate；测试后 DBSIZE=0。
  报告见 `docs/PHASE_03_B_BATCH_A2_REPORT.md`；阶段状态：
  **A2-IT = CLOSED、A2-R-FIX = CLOSED、A2-R2 = PASS、A2 工程验收 = CLOSED**
  （以归档提交成功为前提），**03-B-B = READY_TO_START**。临时 Redis 容器由用户
  在归档后手动清理。
- Phase 03-B Batch B Pending 队列容量与事务准入（2026-12-05，工作区未提交）：
  - 新增 `backend/app/core/admission.py`：PostgreSQL 事务级
    `pg_advisory_xact_lock` 全局准入锁 + 用户行锁，均为有界 `lock_timeout`
    （默认 2 秒），SQLSTATE `55P03` 映射为 `503/50301`；锁序固定为
    全局准入锁 → 用户行锁，Dispatcher `claim_next_pending` 不取全局锁。
  - 新增 Settings：`MAX_USER_PENDING_TASKS=10`、`MAX_GLOBAL_PENDING_TASKS=100`、
    `TASK_ADMISSION_LOCK_TIMEOUT_SECONDS=2`；正整数，用户上限不得大于全局上限；
    无关闭开关，production 不能通过非法配置放宽准入。
  - `TaskService.create()` 将容量检查与 Task/首个 Run/可选 USER Message 写入放在
    同一事务；合法幂等重放先于容量判断（同 Key 同指纹返回既有 Task、不占容量、
    不因执行中/Pending 已满被 429；同 Key 不同指纹仍 `40904`）；并发同 Key 只创建
    一组记录。
  - Pending 与执行中是独立口径：用户执行中上限仍为 3、本进程 Semaphore 5 未变；
    新增错误码 `42903`（用户 Pending）、`42904`（全局 Pending），保留
    `42901`/`42902`/`40904`；任务创建锁超时为 `503/50301`，不伪造 429 或
    `Retry-After`。容量随 Task 离开 `pending` 自然释放，无计数器；历史超限数据
    不迁移、不强制取消，仍可执行/取消。
  - `ConversationService.create()` 在计数前锁定用户行，修复同一用户并发创建的
    “先 COUNT 后 INSERT”竞争；仍保留 `40901` 与既有 active/deleted/archived 语义。
  - 新增真实 PostgreSQL 集成测试 13 项与真实 FastAPI API 测试 7 项；前端新增
    42903/42904 中文映射与断言。门禁：新增集成 + API **20 passed**；任务/会话 API +
    Settings 回归 **133 passed**；后端全量 **1119 passed / 20 skipped**（693.61s，
    exit 0；跳过项为未提供测试 Redis 的真实 Redis 集成套件）；Ruff / Format **258 files**、
    mypy **133 source files**、lock **102 packages**、`git diff --check` 通过；
    前端 Vitest **34 files / 271 passed**，type-check / lint / format:check / build
    通过。未修改 Schema/Migration、依赖/`uv.lock`、A2 算法与熔断、Agent Graph、
    Checkpoint Fencing、租约/Recovery 核心、Dispatcher 公平调度、JWT、历史证据；
    未调用真实 Qwen，未读取真实 `.env`，未连接真实业务 PostgreSQL/Redis，未执行
    Git 写操作，未进入 03-B-C。
  - 报告见 `docs/PHASE_03_B_BATCH_B_REPORT.md`；实施阶段状态为
    **IMPLEMENTATION_COMPLETE — READY_FOR_INDEPENDENT_REVIEW（未 CLOSED）**。
  - B-R 独立复核：聚焦专项 **138 passed**（32.66s，exit 0）、前端聚焦 **1 file /
    16 passed**、Ruff / Format（**258 files**）/ mypy（**133 source files**）/
    lock（**102 packages**）/ `git diff --check` 全部通过；P0 = 0、P1 = 0、无阻断
    归档的 P2；结论 **ARCHIVE_READY**。未重跑 1119 项全量，保留实施阶段证据。
  - 最终归档：**Batch B Implementation = CLOSED、Batch B-R = PASS、Batch B 工程验收
    = CLOSED（以本轮归档提交成功为前提）、03-B-C = READY_TO_START**。剩余 P2/P3
    见报告 N 节；READ COMMITTED 为后续生产部署门禁，前 3 项 P2 归入 03-B-D 资源与
    数据库等待边界治理，全局容量压测归入 03-B-E。
- Phase 03-B Batch C 多用户公平调度（2026-12-05，工作区未提交）：
  - 新增 `backend/app/agent/scheduling.py`：进程内用户级轮转环 `FairScheduler` +
    `claim_fair_pending`，Dispatcher 与 Recovery 共享同一状态；环仅保留当前合格用户，
    成功 COMMIT 后移到环尾，失败候选不推进，重启允许重置。
  - `ExecutionRunRepository.list_pending_candidates` 用 PostgreSQL
    `DISTINCT ON (Task.user_id)` 选出每用户最佳 Pending Run；合格条件包含 Run pending、
    Task 活跃、无有效租约、用户非禁用/非软删除、用户活动执行数低于上限；上限为
    `max(256, max_global_pending_tasks + max_concurrent_tasks + max_user_concurrent)`。
  - 用户内保持 `priority, created_at, id` 顺序；跨用户按轮转选择。`claim_pending_candidate`
    仍先锁用户行、复检禁用/容量/Task/Run/租约，再按 owner+generation fence 领取；
    锁序 users → execution_runs 不变。
  - 每次公平领取最多 8 次有界跨用户重选；饱和/取消/竞争失败/禁用候选不阻塞其他用户；
    无候选时释放槽位按既有间隔轮询；全局槽位 5、用户执行上限 3 不变。
  - Recovery 正常 Pending Claim 改用共享公平入口；过期租约接管、Running/Waiting
    Approval 恢复与终态修复不进入公平轮转。
  - 禁用/软删除用户不被新 Pending Claim 领取；历史 Task/Run 保留，Pending 容量仍按
    Batch B 口径计算，剩余容量问题保留给账号生命周期治理。
  - 新增单元测试 8 项、真实 PostgreSQL 调度测试 13 项、FakeProvider/受控 Handler
    Runtime 测试 8 项（合计 **29 passed**）；后端全量 **1148 passed / 20 skipped**
    （687.22s，exit 0；20 项 skipped 为 A2 真实 Redis opt-in 套件，不得表述为本轮
    PASS）；Ruff / Format **262 files**、mypy **134 source files**、lock
    **102 packages**、`git diff --check` 通过；前端未修改，沿用历史 Vitest
    **34 files / 271 passed** 与 build 证据。未修改 Schema/Migration、依赖、A1/A2、
    Batch B 契约、Agent Graph/Planner/Verifier、Provider 预算、Checkpoint/Lease 核心、
    历史证据或前端 UI；未调用真实 Qwen，未读取真实 `.env`，未执行 Git 写操作。
  - 报告见 `docs/PHASE_03_B_BATCH_C_REPORT.md`；实施阶段状态为
    **IMPLEMENTATION_COMPLETE — READY_FOR_INDEPENDENT_REVIEW（复核前）**。
  - 最终归档（2026-12-05）：Batch C-R 独立复核 **PASS**（Batch C 专项 **29 passed** /
    29.99s；Coordinator + Approval/Recovery/Finalization + Batch B 聚焦 **76 passed** /
    52.19s；Graph Handler Runtime 关闭/取消 **6 passed** / 15.53s；Ruff / Format
    **262 files** / mypy **134 source files** / lock **102 packages** /
    `git diff --check` 通过；P0 = 0、P1 = 0、无阻断归档的 P2）。**Batch C
    Implementation = CLOSED、Batch C-R = PASS、Batch C 工程验收 = CLOSED（以本轮
    归档提交成功为前提）、03-B-D = READY_TO_START**。C-R 未重跑 1148 项全量；
    前端历史 Vitest **34 files / 271 passed** 与 build 证据保留。剩余 P2/P3 见报告
    P 节；未执行 Git Push，未进入 03-B-D。
- Phase 03-B Batch D 运行时资源隔离（2026-12-05，工作区未提交）：
  - D1：业务 Engine 显式 READ COMMITTED；池 20+10、获取 3s；连接默认
    `statement_timeout=5s` / `lock_timeout=2s`；准入整体业务预算 8s，事务局部
    应用剩余预算，获取锁后不再把 `lock_timeout` 归零。连接池/锁/语句/连接故障
    分类为 503/50301，完整性/程序错误不被伪装。
  - D2：Checkpoint 池默认 1/6/3s；`CheckpointBusyError` 不再继承
    `CheckpointFenceError`；PoolTimeout/锁等待 → Busy，owner/generation/lease/
    status/thread → Fence。Runtime 将 Busy 作为 `RuntimeResourceBusyError` 停止当前
    尝试，不写终态、不重跑图/工具/模型，保留租约等待 Recovery；真实 Fence 仍为
    `LeaseLostError`。
  - D3：新增 `TASKFORGE_SSE_MAX_GLOBAL_CONNECTIONS=30`；每用户 5 与全局 30 在同一
    临界区联合准入，全局拒绝 503/50301、用户上限 429/42901，均在 HTTP 200 前；
    一次性 lease 幂等释放，SSE 每次查询使用短 Session，不占用 Runtime 槽位。
  - 新增真实测试：D1 12 项、D2 11 项、D3 SSE 单元/API/真实 Uvicorn 以及 Settings；
    修复前全量 `uv run --locked pytest -q` **1194 passed / 20 skipped / 2 warnings**
    （722.54s，exit 0）；Ruff / Format **266 files**、mypy **135 source files**、
    lock **102 packages**、`git diff --check` 通过。20 项 skipped 为 A2 真实 Redis
    opt-in，未计为 passed。
  - 状态 **CLOSED（随 Batch D 最终归档，2026-12-06）**；
    未修改 Schema/Migration、依赖、A1/A2/B/C 核心契约、Agent Graph、Provider 预算、
    Checkpoint Fencing、Lease 核心、历史证据或前端；未调用真实 Qwen，未读取真实
    `.env`，未执行 Git 写操作，未进入 03-B-E。
- Phase 03-B Batch D-R-FIX（2026-12-05，工作区未提交）：
  - P1-01：Checkpoint psycopg 池的每个连接通过 `configure` 应用会话级 PostgreSQL
    `statement_timeout` / `lock_timeout`；`aget_tuple` / `aget` / `alist` / delta 读取、
    `check()` 的真实表读取与 `setup()` 的 advisory lock 等待均受服务端超时约束；
    `close()` 使用有界池关闭。fenced 写路径继续使用事务局部更严格超时；真实
    `ACCESS EXCLUSIVE` 锁竞争下读/管理路径按 1 秒级 `lock_timeout` 返回
    `CheckpointBusyError`，释放锁后恢复；连接池可继续使用。
  - P1-02：数据库异常分类不再仅凭 `OperationalError` / `InterfaceError` 类型或隐式
    `__context__` 判定瞬时资源故障；仅接受 pool timeout、明确 SQLSTATE、
    SQLAlchemy `connection_invalidated` 和 asyncpg socket `ConnectionError`。
    `ValueError(context=OperationalError)`、非资源型 `OperationalError` 按普通
    业务失败处理；真实连接拒绝/终止仍返回有界 503。D-R2-FIX 进一步把 SQLSTATE
    收紧为可信驱动异常来源，见下条。
  - P2-01：`checkpoint_lock_timeout_seconds`（1–60）与
    `checkpoint_statement_timeout_seconds`（1–300）增加构造期上限；GUC 配置错误
    不伪装为 Busy。
  - 新增 checkpoint 资源专项 **9 passed**、异常分类专项 **23 passed**、Runtime
    非资源/上下文终态测试和真实 socket 拒绝 API 503/普通错误 500 测试；聚焦回归
    **378 passed**（另有 close/API 分类测试单独通过）；最终全量
    `uv run --locked pytest -q` **1243 passed / 20 skipped / 3 warnings**
    （728.32s，exit 0）；Ruff / Format **268 files**、mypy **135 source files**、
    lock **102 packages**、`git diff --check` 通过。20 项 skipped 为 A2 真实 Redis
    opt-in，未计为 passed。
  - 状态 **CLOSED（随 Batch D 最终归档，2026-12-06）**；
    未执行 Git 写操作，未进入 03-B-E。
- Phase 03-B Batch D-R2-FIX（2026-12-05，工作区未提交）：
  - 修复 R2-P2-1：SQLSTATE 仅从可信数据库驱动异常（`psycopg.Error`、
    `asyncpg.PostgresError`）或 SQLAlchemy `DBAPIError.orig` 的真实驱动异常提取；
    任意应用异常上的 `sqlstate` / `pgcode` 及任意 `orig` 均不被信任；SQLSTATE 校验
    为五位大写字母数字。普通 `OperationalError` / `InterfaceError`、隐式
    `__context__` 仍不构成资源证据，`connection_invalidated` 保持独立证据。
  - 新增/更新分类专项 **57 passed**，API 资源保护 **17 passed**，Runtime 资源隔离
    **14 passed**，Checkpoint 资源专项 **9 passed**；Checkpoint、Recovery、
    Approval、Finalization、Graph Handler、Batch B/C、A/A2/SSE 聚焦回归
    **135 + 167 passed**（命令间存在少量重复文件）。Ruff / Format **268 files**、
    mypy **135 source files**、lock **102 packages**、`git diff --check` 通过。
  - R2-P2-2 配置口径撤销：lock 1–60 秒、statement 1–300 秒、pool timeout 大于 0
    且最大 60 秒；未修改配置。本轮未重跑历史 1243 项全量；A2 真实 Redis 未重跑；
    未调用真实 Qwen；未执行 Git 写操作；未进入 Batch E。
  - 报告见 `docs/PHASE_03_B_BATCH_D_R2_FIX_REPORT.md`；状态
    **CLOSED（随 Batch D 最终归档，2026-12-06）**；D-R3 独立复核 **PASS /
    ARCHIVE_READY**，D-R3-P2-01（内建 `TimeoutError` 分类范围过宽）保留后续批次，
    未阻断归档。
- Phase 03-B Batch D 最终归档（2026-12-06）：
  - Batch D Implementation = **CLOSED**；Batch D-R2-FIX = **CLOSED**；D-R3 =
    **PASS / ARCHIVE_READY**；Batch D Engineering Acceptance = **CLOSED**；
    03-B-D = **CLOSED**；03-B-E = **READY_TO_START（尚未启动，等待负责人授权）**。
  - D-R3 独立复核：P0 = 0、P1 = 0、P2 = 1（D-R3-P2-01 内建 `TimeoutError` 分类
    范围过宽，非阻断，未在本轮修复）；P3 保留；核心安全、数据库资源保护、
    Checkpoint、Runtime、Recovery 回归通过；Ruff、Format、mypy、uv lock 全部通过。
  - 本轮未执行 Git Push，未启动 Batch E；历史报告、历史问题与原始修复记录保留。
- Phase 03-B Batch E 最终归档（2026-12-06）：
  - E-1 = **PASS**、E-2 = **PASS**、E-6 = **PASS**、Batch E = **ARCHIVE_READY** 已由
    独立复核确认；最终全量后端 **1329 passed / 20 skipped / 3 warnings**（683.66s，
    exit 0）；Ruff / Format **277 files**、mypy **135 source files**、lock
    **102 packages**、`git diff --check` 通过。20 项 skipped 为 A2 真实 Redis
    opt-in，未计为 passed。
  - 最终状态（以本次归档提交成功为生效条件）：**03-B-A1 = CLOSED、
    03-B-A2 = CLOSED、03-B-B = CLOSED、03-B-C = CLOSED、03-B-D = CLOSED、
    03-B-E = CLOSED、Phase 03-B = CLOSED、Phase 03-C = READY_TO_START
    （尚未启动）**。
  - 证据与保留：E-1/E-2/E-6 验收见 `docs/PHASE_03_B_BATCH_E_REPORT.md`，独立复核见
    `docs/PHASE_03_B_BATCH_E_REVIEW_REPORT.md`；本地容量结果 **1700 请求 / 300 成功 /
    1400 设计性拒绝** 不代表生产容量或 SLA 验收。E-3/E-4/E-5 未纳入本批次授权范围，
    未声称完成；POSIX 实机集成未执行；A2 真实 Redis 未在本轮重新运行；
    D-R3-P2-01 等历史风险保留；`backend/test-results/capacity/` 保持 Git 忽略。
- Phase 03-C C-0/C-A 最终归档（2026-12-06，本次提交生效）：
  - 阶段状态：Phase 03-C = **IN_PROGRESS**；C-0 = **CLOSED**；C-A Implementation =
    **COMPLETE**；C-A-R 历史 = **FAIL**（发现 P1-01/P1-02）；P1-01 = **CLOSED**；
    P1-02 = **CLOSED**；C-A-R-FIX = **PASS**；C-A = **CLOSED**；C-B =
    **READY_TO_START**；C-C/C-D/C-E = **NOT_STARTED**。历史 C-A-R FAIL 报告保留，
    不得改写成 PASS。CLOSED 均以本次正式归档提交成功为生效条件。
  - 根因（P1-01/P1-02）：SQLAlchemy Session Identity Map 在普通 ORM 查询后缓存实体；
    `SELECT ... FOR UPDATE` 取得 PostgreSQL 行锁时不会自动刷新已加载实体，导致登录
    锁内复检读取旧 `User.status/locked_until/password_hash`，Refresh 锁内复检读取旧
    `RefreshSession.revoked_at/rotated_at`。
  - 修复：`UserRepository.get_by_id_for_update` 与
    `RefreshSessionRepository.get_by_hash_for_update` 使用
    `.execution_options(populate_existing=True)`；`AuthService.login` 在锁前保存
    `verified_password_hash` 标量快照，锁后与最新哈希比较。未增加 commit、未全局修改
    Session 配置、未使用 `expire_all()`；合法未提交修改由 autoflush 保留。
  - 确定性测试：新增 `backend/tests/integration/test_auth_identity_map.py` T1–T6 及
    pending-change 回归；修复前 **6 failed / 1 passed**，修复后 **8 passed**；覆盖登录
    临时锁定、密码哈希变化、并发 Refresh 宽限期/盗用检测、强制下线、禁用/启用与在途
    Refresh、Task Admission 状态新鲜度。
  - 回归：C-A 聚焦 **91 passed**、Dispatcher/资源/迁移补充 **96 passed**；全量后端
    `uv run --locked pytest -q` **1377 passed / 20 skipped / 3 warnings**（764.38s，
    exit 0）；20 项 skipped 为 A2 真实 Redis opt-in，未计为 passed；3 warnings 为既有
    Starlette/websockets 弃用提示。
  - 认证锁序保持 `User -> RefreshSession -> Audit/Job`；Refresh 先无锁读取 owner，
    再锁 User，再锁 RefreshSession；未引入 `RefreshSession -> User` 反向等待。
  - Migration：`0004_account_lifecycle`（`0003_runtime_domain` 之后）新增
    `account_audit_events` 与 `account_lifecycle_jobs`；仅隔离 pgserver 验证，真实业务
    数据库未升级至 0004。
  - 禁用取消 Job：C-A 只创建 `pending` 的 `cancel_active_tasks` Job，C-C 尚未实现
    Job 消费/重试/Runtime 取消；存在未完成 Job（pending/running/failed）时禁止重新
    启用；历史已 disabled 用户尚未补建取消 Job，需 C-C reconciliation。
  - C-A 维护 CLI 已实现 Dry Run/显式 Apply，但尚不用于真实账号禁用；Refresh-only
    Logout、Session Family、密码修改 API、Job 消费、Runtime 治理、SSE history_expired、
    Checkpoint 删除、软删除与保留期清理均未实现，属 C-B/C-C/C-D/C-E。
  - 相关报告：`docs/PHASE_03_C_DESIGN.md`、`docs/PHASE_03_C_BATCH_A_REPORT.md`、
    `docs/PHASE_03_C_BATCH_A_REVIEW_REPORT.md`、
    `docs/PHASE_03_C_BATCH_A_R_FIX_REPORT.md`。本轮未 Push，未进入 C-B。
- Phase 03-C C-B 最终归档（2026-12-06，本次提交生效）：
  - 阶段状态：Phase 03-C = **IN_PROGRESS**；C-0 = **CLOSED**；C-A = **CLOSED**；
    C-B = **CLOSED**（以本次正式归档提交成功为生效条件）；C-C = **READY_TO_START**；
    C-D / C-E = **NOT_STARTED**。提交前 C-B 为 ARCHIVE_READY。
  - 基线 `main` / `6ce572f22993f3f3f73b01c6d0d766576f4d654a`；提交主题
    `安全（03-C-B）：完善认证会话生命周期与密码安全治理`；本轮未 Push、未 amend。
  - Session Family：登录新建 Family、轮换继承、不同登录/用户隔离；Refresh-only
    Logout 不要求 Access Token，有效/过期/已轮换/已撤销/不存在 Token 统一
    `200 {code:0}`，撤销该 Family，不递增 `token_version`；账号级操作仍撤销全部 Family。
  - `0005_refresh_session_family`：历史行回填独立 UUID（非 `family_id=id`），仅撤销未撤销
    会话并保留原 `revoked_at`，全量 `token_version + 1`，`family_id NOT NULL` 与
    `(user_id,family_id,revoked_at)` 索引，审计动作允许 `password_change`；迁移后所有
    历史用户必须重新登录；降级不恢复会话/版本，并保留不可变审计的加宽 CHECK；
    迁移前提 PostgreSQL ≥ 13（`gen_random_uuid()`）。
  - 密码修改：`POST /api/v1/auth/password`，Argon2、User 锁内复检状态/版本/哈希、
    撤销全部 Session、递增版本、写 `account_audit_events`，审计/撤销失败整体回滚；
    旧密码错误不泄露。密码修改与 Refresh/Login/Disable/强制下线使用 `User -> RefreshSession`
    锁序。
  - Refresh Session 保留：`maintenance retention refresh-sessions`，最短 7 天、Dry Run
    默认、显式 `--apply`、批大小/批数上限、稳定排序 + `SKIP LOCKED`、每批短事务、物理
    删除、结构化统计；无生产定时器。物理删除后历史 Token 不再能作为 Family 撤销入口。
  - 认证限流：Logout 使用 `auth_refresh` IP 策略；密码修改使用 Fail-Closed 用户策略
    （默认 5/分钟，`RATE_LIMIT_PASSWORD_CHANGE_PER_MINUTE`）。
  - 前端：Token 仍只存内存；Logout 只发 Refresh Token；瞬时 429/503/网络失败保留
    Refresh Token 并显示“本地已退出，服务端会话撤销未确认。”/无法确认登录状态；
    确定性 401/403 清理；重复登出合并与迟到结果防护；新增中文密码修改对话框、
    侧边栏入口、浅色/深色/移动端布局。
  - 测试证据：聚焦 **292 passed**（83.55s）；全量 **1410 passed / 20 skipped /
    3 warnings**（731.95s，exit 0；20 skipped 为 A2 真实 Redis opt-in，未计为 passed）；
    全量收集 1430 项，包含复核后新增 4 项密码并发测试（连续 5 次复跑通过）。前端
    Vitest **35 files / 281 passed**；Playwright **37 passed**（主套件 19 + 详情 11 +
    Runtime 7）；type-check / lint / format:check / build 通过；Ruff **296 files**、
    mypy **141 source files**、`uv lock` **102 packages**、Alembic head
    `0005_refresh_session_family`、`git diff --check` 通过。
  - 独立复核 **PASS**，P0 = 0、P1 = 0；P2-1（PostgreSQL ≥ 13 前提）已在报告声明；
    P2-2（密码并发矩阵）已由 4 项测试补齐。剩余 P3/边界见
    `docs/PHASE_03_C_BATCH_B_REPORT.md` L 节。
  - 未读取真实 `.env`，未连接真实业务 PostgreSQL/Redis，未调用真实 Qwen；未修改依赖/
    `uv.lock`、历史 Migration/ADR、真实配置或凭据；未实施 C-C。
  - 报告：`docs/PHASE_03_C_BATCH_B_REPORT.md`。
- Phase 03-C C-C 最终归档（2026-12-06，本次提交生效）：
  - 阶段状态：Phase 03-C = **IN_PROGRESS**；C-0 = **CLOSED**；C-A = **CLOSED**；
    C-B = **CLOSED**；C-C = **CLOSED**（以本次正式归档提交成功为生效条件）；
    C-D = **READY_TO_START**；C-E = **NOT_STARTED**。提交前 C-C 为 ARCHIVE_READY。
  - 基线 `main` / `f58ee2c24912fdeb09b5f4aafcd765835e7a0bc5`；提交主题
    `安全（03-C-C）：实现禁用账号任务取消与运行时执行授权治理`；本轮未 Push、未 amend。
  - Durable Job：`account_lifecycle_jobs` 由 Recovery 扫描与
    `python -m app.cli.maintenance jobs run` 消费；`claimed_by` +
    `lease_generation` + `lease_expires_at` fence，`next_attempt_at` 有界指数退避，
    `FOR UPDATE SKIP LOCKED` 领取，过期运行租约可被新 generation 接管；每批 Task 数、
    每次扫描作业数与租约/退避均有界。Job 完成条件为活动 Task 与活动 Run 均为 0；
    仍未完成时回到 `pending` 继续下一轮。失败为 `failed` 可重试，重新启用仍被阻止；
    当前没有 `dead` 终态，永久失败会持续阻止启用（保留风险）。
  - 取消语义：Pending Task/Run → cancelled；Running Run → cancelled；pending Approval
    → rejected（`decision_reason=account_disabled`）；pending ToolCall → failed（
    ToolResult failed）；running ToolCall → uncertain；`run_cancelled` 事件
    `reason=account_disabled`。已完成 Task/Run、既有 ToolResult、已批准 Approval
    保留，不删除证据；不承诺已发生外部副作用可回滚或 exactly-once。
  - Runtime 执行授权：`lock_active_user_for_execution` 先取 `users FOR SHARE`，再锁
    Task/Run；账号不存在 → `NotFoundError`，`disabled`/软删除 →
    `AccountExecutionBlockedError`（继承 `LeaseLostError`，执行侧停止且不写终态）；
    `locked`（临时凭据锁定）不终止已有执行，与 Pending Claim 口径一致。覆盖
    `start_run`/`begin_execution`/`finish_run`、`lock_run_fenced`（Plan/Budget/
    Verification/Runtime）、Tool prepare/execute/complete、Finalization、
    Approval ensure/decide、Checkpoint fenced 写入；Approval API 将禁用闸门映射为
    受控 409。锁序统一为 `User SHARE -> Task -> Run -> ToolCall -> Approval`，
    禁用事务先取 `users FOR UPDATE`，无 `Run -> User` 反向等待。
  - Recovery：`scan_once` 先消费账号取消 Job，再处理审批过期、orphan Pending 对账、
    过期租约接管与 Pending Claim；leased 候选与 Pending Claim 排除 `disabled`/软删除
    账号。禁用作业先于接管使活动 Run 进入 cancelled，避免被重新领取。
  - 0006 Migration：`0006_account_job_claim` 新增 `claimed_by`、`lease_generation`、
    `lease_expires_at`、`next_attempt_at`、due/lease 部分索引与
    `ck_account_jobs_lease_generation`；审计动作允许 `reconcile_disabled`；降级只移除
    0006 新增字段/索引并保留加宽的不可变审计 CHECK。Alembic head
    `0006_account_job_claim`；仅在隔离 pgserver 验证，真实业务数据库未升级。
  - 历史禁用治理：`account reconcile-disabled-users` 默认 Dry Run，显式 `--apply`，
    在 `users FOR UPDATE` 下复检状态与未完成 Job，写 `reconcile_disabled` 审计与
    pending Job；不伪造 `disable_user` 审计；唯一约束/`IntegrityError` 收敛重复执行。
    CLI `jobs run` 支持 `--job-id`/`--user-id`/`--max-jobs`，Dry Run 与 Apply 使用同一
    过滤条件；任一 Job 失败返回 `EXIT_PARTIAL=2`；本轮未对真实账号执行。
  - 测试证据：定向 C-C **195 passed**（48.85s）；审批/图运行时回归 **48 passed**
    （47.53s）；最终全量 `uv run --locked pytest -q` **1450 passed / 20 skipped /
    3 warnings**（806.37s，exit 0）；20 项 skipped 为 A2 真实 Redis opt-in，未计为
    passed；3 warnings 为既有 Starlette/websockets 弃用提示。Ruff check 通过、
    Format **295 files**、mypy **143 source files**、`uv lock --check` **102 packages**、
    Alembic head `0006_account_job_claim`、`git diff --check` 通过。
  - 首轮全量曾发现并修复 2 项回归：`test_migration_0004` 的 head 约束集合未纳入
    `ck_account_jobs_lease_generation`；错误用户 UUID 在工具执行入口被闸门转成
    `LeaseLost` 而非既有 `NotFoundError`。修复后针对性用例与最终全量均通过；中间
    失败状态作为历史事实保留，不改写。
  - 独立复核 **PASS_WITH_NO_P0_P1**；P0/P1 = 0；P2-1（`.env.example` 缺少
    `TASKFORGE_` 前缀）已修复。剩余 P3：未使用/重复作业辅助方法、无 `dead` 终态、
    无限重试阻止启用、`claim_next_job` 索引排序限制、依赖单活动 Run 不变量等，详见
    `docs/PHASE_03_C_BATCH_C_REPORT.md` N 节。报告：
    `docs/PHASE_03_C_BATCH_C_REPORT.md`。
  - 未读取真实 `.env`，未连接真实业务 PostgreSQL/Redis，未调用真实 Qwen；未禁用/
    启用/取消真实账号或任务；未执行真实业务数据库 Migration；未删除任务/工具/审批
    证据；未修改历史 Migration、依赖或 `uv.lock`；未实施 C-D/C-E；未 Push。
- Phase 03-C C-D 最终归档（2026-12-06，本次提交生效）：
  - 阶段状态：Phase 03-C = **IN_PROGRESS**；C-0 = **CLOSED**；C-A = **CLOSED**；
    C-B = **CLOSED**；C-C = **CLOSED**；C-D = **CLOSED**（以本次正式归档提交成功为
    生效条件）；C-E = **READY_TO_START**。提交前 C-D 为 ARCHIVE_READY。
  - 基线 `main` / `8cac488d0231445bdb2e76f57157f4da4e06fbdc`；提交主题
    `治理（03-C-D）：实现资源软删除与历史执行数据保留机制`；本轮未 Push、未 amend。
  - Conversation / Task 软删除：`DELETE /api/v1/conversations/{id}` 与
    `DELETE /api/v1/tasks/{id}` 均返回 **204 无正文**；仅本人可见，跨用户/不存在
    统一 404；重复删除幂等 204；会话存在活动 Task → 409/40902；Task 仅终态可删，
    活动 → 409/40902；不隐式取消 Runtime，不改变已提交终态，不删除 Task/Run/
    Event/Tool/Approval/Checkpoint；会话删除后释放配额、隐藏列表/详情/消息并禁止
    新建 Task，历史 Task 仍可独立访问；Task 删除后列表/详情/Run/Step/Tool/
    Approval/SSE 及直接子资源访问全部隐藏。软删除不代表物理删除。
  - 幂等：保留 `(user_id, idempotency_key)`；同 Key 同 fingerprint 且原 Task 已删除
    → 409/40905 `TASK_DELETED`；不同 fingerprint → 40904；不创建第二组 Task/Run/
    USER Message；无 Tombstone 表、无键释放。
  - 保留策略：Task Events 与 Tool Logs 终态后 **90 天**、Checkpoint **30 天**；
    仅终态 Task/Run、`completed_at <= cutoff` 且租约释放；每 Run 短事务
    `FOR UPDATE SKIP LOCKED`。Events 先写 `event_history_floor =
    last_event_sequence + 1` 再删除同 Run 事件，保留核心记录/最终答案/序列分配器；
    Tool Logs 保留被 Approval 引用的 ToolCall 及其 ToolResult，不删除 Approval/
    不修改 FK，写 `tool_logs_cleared_at/count/retained_count`，Run 详情返回
    `tool_history_status`（available/partial/cleared/retained）；Checkpoint 仅通过
    官方 `AsyncPostgresSaver.adelete_thread` 删除，成功后才写
    `checkpoint_deleted_at`，失败可幂等重试，执行侧 fence 保留。零工具调用 Run
    不进入 Tool Logs 清理队列（避免队首饥饿）。
  - SSE：`execution_runs.event_history_floor` 清理后生效；无游标/低于 floor/等于
    floor 均有限关闭并返回 `history_expired`（无 `id`、不伪造终态事件），前端停止
    重连并回退 REST 权威状态；正常 Run（floor=0）语义不变。
  - 维护 CLI：`maintenance retention events|tool-logs|checkpoints`，默认 Dry Run，
    显式 `--apply`，批大小/批数有界，固定保留期，结构化统计，不输出凭据或内容；
    不配置生产定时器（调度属 C-E）。
  - 前端：Task 列表/详情与会话管理均二次确认；成功刷新权威数据，失败保留本地
    资源并显示后端错误；单飞与迟到响应防护；`40905` 中文映射；Tool 面板按
    `tool_history_status` 如实展示“从未调用/部分清理/全部清理/因审批保留”；
    `history_expired` 停止重连并 REST 同步。
  - Migration：`0007_data_retention`（`0006_account_job_claim` 之后）新增
    `event_history_floor`、`checkpoint_deleted_at`、`tool_logs_cleared_at`、
    `tool_logs_cleared_count`、`tool_logs_retained_count`、两个 CHECK 与终态
    `completed_at` 部分索引；升级/降级/`alembic check` 仅在隔离 pgserver 验证，
    真实业务数据库未升级至 0007。
  - 测试证据：定向 C-D **49 passed**（48.47s）；后端全量
    `uv run --locked pytest -q` **1474 passed / 20 skipped / 3 warnings**
    （766.84s，exit 0；20 项 skipped 为 A2 真实 Redis opt-in，未计为 passed）；
    Ruff check / Format **308 files**、mypy **144 source files**、`uv lock --check`
    **102 packages**、Alembic head `0007_data_retention`、`git diff --check` 通过；
    前端 Vitest **36 files / 288 passed**、Playwright **39 passed**、
    type-check / lint / format:check / build 通过。真实 FastAPI + PostgreSQL 联合
    验收与 Mock UI 测试分开记录，不扩大证据覆盖范围。
  - 独立复核 **PASS_WITH_NO_P0_P1**；P0/P1 = 0。P2-01（Tool Logs 零工具 Run 队首
    饥饿）已修复并新增回归；P3-03 部分修复（配额释放与 Message 不重复断言、
    `history_expired_frame` 导出），剩余边界保留；P3-04（前端删除迟到响应）已修复；
    P3-01（删除锁竞争未映射 503/50301）与 P3-02（保留服务静默吞异常，仅聚合
    `failed` 可见）作为残留风险保留。报告：
    `docs/PHASE_03_C_BATCH_D_REPORT.md`。
  - 边界：本轮归档不代表真实业务数据库已升级、已删除真实用户资源、已执行真实
    历史清理、已配置生产维护定时器、已完成 C-E 或生产部署验收。未读取真实
    `.env`，未连接真实业务 PostgreSQL/Redis，未调用真实 Qwen，未执行真实数据库
    Migration，未修改历史 Migration/依赖/`uv.lock`，未执行 Git Push，未进入 C-E。
- Phase 03-C C-E 与阶段最终归档（2026-12-06，本次提交生效）：
  - 最终阶段状态：Phase 03-A = **CLOSED**；Phase 03-B = **CLOSED**；
    C-0 = **CLOSED**；C-A = **CLOSED**；C-B = **CLOSED**；C-C = **CLOSED**；
    C-D = **CLOSED**；C-E = **CLOSED**；Phase 03-C = **CLOSED**（均以本次
    正式归档提交成功为生效条件）。
  - 项目状态：Project Development = **PAUSED**；Deployment = **DEFERRED**；
    Deployment Readiness = **NOT_YET_VALIDATED**。核心前后端与本阶段工程治理
    已完成，但未进行容器化及生产部署验收；暂停原因为负责人尚未购置优化线路
    中转服务器，部署阶段等待独立授权。
  - 基线 `main` / `a180b2be8d93565096046aa03de6a304480ba5f7`；提交主题
    `治理（03-C-E）：统一维护机制并完成账号与数据治理阶段验收`；本轮未 Push、
    未 amend。
  - C-E 交付：统一 Maintenance CLI 执行规范（9 个写命令默认 Dry Run、显式
    `--apply`、有界参数/锁等待/资源释放、固定保留期不可绕过）；统一
    `duration_ms`、`error.type/message/retryable` 与既有退出码
    （0/1/2/3/4，argparse 用法错误仍为 2 且无 JSON）；保留类失败摘要
    `failures`（最多 20 条，含 resource_id/category/retryable/batch）与
    `failures_truncated`，`failed > 0` 一律非零退出；reconcile 输出
    `remaining`/`has_more`；新增 `docs/MAINTENANCE_RUNBOOK.md`。
  - 跨模块联合验收新增 `backend/tests/integration/test_phase03c_cross_module.py`
    A–E：账号完整生命周期、Session Family/密码修改、FakeProvider 真实 Runtime
    执行后的软删除与 40905/40904、Events/Tool Logs 保留 + SSE
    `history_expired` + REST 权威 + 官方 Checkpoint 删除、并发 Job/清理与失败
    重试。使用真实隔离 PostgreSQL、真实 FastAPI/Service 与 FakeProvider，未用
    纯 Mock 替代关键事务。
  - 测试证据（最终代码树）：C-E 聚焦 **45 passed**（35.47s）、相关 API
    **50 passed**、后端全量 `uv run --locked pytest -q` **1486 passed /
    20 skipped / 3 warnings**（838.12s，exit 0；20 skipped 为 A2 真实 Redis
    opt-in，未计为 passed）；Ruff check / Format **309 files**、mypy
    **144 source files**、`uv lock --check --offline` **102 packages**、Alembic
    head `0007_data_retention`、`git diff --check` 通过。前端未修改，Vitest
    **36 files / 288 passed** 与 Playwright **39 passed** 为 C-D 历史证据，
    不是 C-E 新执行结果。
  - 独立复核 **PASS_WITH_NO_P0_P1**，P0/P1/P2 = 0；两项 P3 已修复：
    Checkpoint `has_more` 补 `thread_id IS NOT NULL` 候选条件；
    `retention refresh-sessions` 配置错误补 `retryable=false` 并统一文档语义。
  - 保留风险：Job 无 `dead` 终态；永久失败 Job 可能持续阻止账号启用；删除锁
    竞争尚未映射为 503；维护失败摘要最多 20 条；Phase 03-A 历史凭据事件尚未
    关闭；真实业务数据库尚未升级至 0007；真实业务数据维护尚未执行；生产部署与
    ARM64 兼容性尚未验收；其他已归档非阻断风险保留。P0/P1/P2 = 0 仅指本轮
    C-E 范围，不代表项目不存在任何安全风险。
  - 报告：`docs/PHASE_03_C_BATCH_E_REPORT.md`、`docs/PHASE_03_C_FINAL_REPORT.md`、
    `docs/MAINTENANCE_RUNBOOK.md`。
  - 未读取真实 `.env`，未连接真实业务 PostgreSQL/Redis，未调用真实 Qwen，未
    执行真实数据库 Migration，未清理真实业务数据，未操作远程服务器，未执行
    Git Push，未进入容器化或部署阶段。
- 冻结决策保持不变，详见 `docs/DECISIONS.md`。
