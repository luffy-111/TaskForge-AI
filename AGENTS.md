# AGENTS.md — TaskForge AI 协作约定

本文件面向所有在此仓库工作的 AI 编码代理（含 Claude Code）。

## 必读文档

实施任何代码前，先阅读 `docs/` 下的设计文档，其中：

- `docs/ARCHITECTURE.md`、`docs/FRONTEND_DESIGN.md`、`docs/DATABASE.md`、`docs/AGENT_DESIGN.md` 为当前基线。
- `docs/DECISIONS.md` 中的 ADR 为冻结决策，未经批准不得修改。
- 前端批次交接与验收证据见 `docs/PHASE_02_BATCH_04C1_REPORT.md`。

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
7. 页面后续批次不得自行进入；TaskDetail/SSE/审批页面等待明确指令。
8. 前端门禁：`npm ci && npm run type-check && npm run lint && npm run format:check &&
   npm run test && npm run build && npm run test:e2e`。

## 工程规范

- Python 3.11+，uv 管理依赖；Ruff + mypy(strict) + pytest。
- 异步优先：SQLAlchemy Async、httpx.AsyncClient。
- 数据库：UUID 主键、TIMESTAMPTZ、UTC；事务边界在 Service 层。
- 目录结构以 `docs/DEVELOPMENT.md` 为准。

## 完成标准

每批任务完成后提供：变更清单、测试命令与结果、安全边界核对、未完成项与风险。

## 当前项目状态（2026-11-29）

- 当前基线：`main` / `262f76034346063ff2937fdd3efa2a3b29cbac43`（用户已提交
  04-C-1.1）；工作区保留 Batch 04-C-2 前端、测试、文档与截图变更，尚未提交。
- 已完成：Phase 02 Batch 01–04-A；Batch 04-B 已 Final Closure 验收为 **CLOSED**；
  Batch 04-C-1、04-C-1.1 已验收并提交；Batch 04-C-2 已交付，真实 Qwen 验收结果已通过
  报告审查，等待用户人工视觉验收与手动归档。
- 04-C-2 门禁：`npm ci` 440 packages；type-check/lint/format:check 通过；
  Vitest **24 files / 148 passed**；Playwright **27 passed**（主套件 26 + 真实 Runtime 1）；
  build 通过；生产 bundle 无 Element Plus/Mock；后端 `uv run pytest -q` **652 passed**、
  Ruff 200 files、mypy 123 files、`uv lock --check` 102 packages、
  Alembic head `0003_runtime_domain`；`git status --short -- backend` 为空。
- 04-C-2 范围：TaskDetail（`/tasks/:taskId`、`/tasks/:taskId/runs/:runId`）、Run 历史切换、
  多计划版本执行步骤、工具输入/输出与重试、Run 级 Token Usage、最终回答安全渲染、
  执行日志任务选择页、登录页视觉完善。仅 REST 历史视图；无 SSE、无审批决策、
  无后端生产代码/Migration/Python 依赖变更。
- 04-C-2 关键语义（后续批次必须沿用）：
  - 最新 Run = 最大 `run_number`，不是列表第一项；用户选中的历史 Run 不被轮询切回；
    URL 中的 Run 必须校验 `RunDetail.task_id === Task.id`。
  - 任务/Run 切换与卸载必须用 `AbortController` 取消旧请求，并以代际计数拒绝迟到响应。
  - 工具结果只按 `tool_call_id` + `attempt_number` 关联；不按工具名猜测；分页显式
    显示“已加载 X / Y”，不宣称第一页是完整历史。
  - Token 仅展示选中 Run 的 `token_usage`；`null` 显示未知、真实 0 保留 0；
    不使用 `Task.total_tokens`，不估算费用。
  - 最终回答仅来自 completed 任务的 `final_answer`；`markdown-it` 使用 `html:false`、
    链接白名单、图片不加载，`v-html` 只接收 `lib/markdown.ts` 的输出。
  - 执行日志是 REST 历史视图，不是 SSE 实时事件流；审批记录无任务过滤，不伪造关联。
- 04-C-2 FakeProvider 执行验收：独立 8001 后端启用真实 FastAPI + PostgreSQL + Runtime +
  Checkpoint + calculator，仅用确定性 FakeProvider 替代外部模型；真实任务执行至
  completed，工具输出 5187，Run/Step/ToolCall/ToolResult/Token/最终回答持久化，
  由 5174 前端通过 REST 展示；未调用千问。该验收 Token 为 **240 / 60 / 300**，
  不得与真实 Qwen 验收的 Token 混用。
- 04-C-2 真实 Qwen 全链路验收（2026-11-29，已通过报告审查）：
  - 本地 `.env` 启用：`TASKFORGE_RUNTIME_ENABLED=true`、
    `TASKFORGE_RECOVERY_ENABLED=true`；仅本地未跟踪文件，生产/仓库默认仍为 false。
  - 启动门禁：Runtime 开关、`TASKFORGE_CHECKPOINT_ENABLED` + 四张 checkpoint 表、
    Provider ready（`openai_compatible` Adapter 已注册，Base URL / Chat Path / Model /
    Tool Calling 已配置，API Key 非空）；任一不满足则 fail-closed，不得绕过。
  - Windows 正式启动：`cd backend && uv run python -m app.run`（Selector 事件循环）；
    必须在 `backend/` 目录启动才能加载 `backend/.env`。
  - 真实模型：`qwen3.7-plus`；模型调用 **2** 次、工具调用 **1** 次、输入 Token **2130**、
    输出 Token **679**、总 Token **2809**、calculator 结果 **5187**。
  - 持久化：Task `b785d025-e936-4985-9040-c41a5db10e2d` completed；Run
    `c9292a00-1d02-4f0f-b123-d60a7fa0c711` completed、`lease_generation=1`；2 条
    ExecutionStep；1 条 ToolCall（calculator）；1 条 ToolResult（succeeded）。
  - 真实浏览器验收：任务详情展示已完成、calculator、5187、步骤名称、Run Token 2809、
    最终回答；`pageerror`/`console.error` 均为 0；截图
    `docs/screenshots/04-c-2/real-qwen-execution-light.png`。
  - 旧 pending Task `e760001c…` / Run `4f540803…` 在启用前通过应用层
    `TaskService.cancel()` 取消（非公开 Cancel API），避免二次真实执行。
  - 已知限制：真实 `final_answer` 仍为结构化 JSON 文本，前端按安全文本渲染；
    本轮不修改，需后续批次单独决策。
  - `backend/.env` 受 Git 忽略且未暂存；未读取/输出 API Key 值。
- 下一阶段：Batch 04-C-3（Run 级 SSE 客户端与审批批准/拒绝交互）**尚未开始**，
  必须等待用户验收 04-C-2 后的明确指令。
- 独立未关闭安全事件：历史 Qwen API Key 会话暴露事件继续未关闭，不得宣称已轮换或已关闭。
- 冻结决策保持不变，详见 `docs/DECISIONS.md`。
