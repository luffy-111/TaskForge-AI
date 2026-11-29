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

- 当前基线：`main` / `2f9615cf2fd30b397e78f385eb04932b0b5a30bf`；工作区保留
  Batch 04-C-1 与 04-C-1.1 前端、测试、文档与截图变更，尚未提交。
- 已完成：Phase 02 Batch 01–04-A；Batch 04-B 已 Final Closure 验收为 **CLOSED**；
  Batch 04-C-1 已交付；Batch 04-C-1.1 已交付，等待用户界面与交互验收。
- 04-B 门禁：`uv run pytest -q` → 652 passed；Ruff 200 files；mypy 123 files；
  Alembic/checkpoint/uv lock 均通过；03-A/B/C/D、04-A、04-B 真实验收全部通过。
- 04-B 关键语义：仅 Run 级 SSE；PostgreSQL 为唯一可靠事件源；Run 级持久化序号 +
  `Last-Event-ID`；公开事件白名单；每用户 5 条连接；`server_shutdown`/`token_expired`
  注释；损坏公开事件安全通知且损坏终态不伪造成功。
- 04-C-1 门禁：`npm ci` 431 packages；Vitest **54 passed**；Playwright **5 passed**；
  type-check/lint/format/build 通过；生产 bundle 无 Element Plus/Mock；后端
  `uv run pytest -q` **652 passed**；`uv lock --check` 102 packages；无新增 Migration。
- 04-C-1 范围：Element Plus → Tailwind/shadcn-vue；App/DefaultLayout、Home、TaskList；
  浅色/深色/跟随系统主题；Token 仅内存；真实 API；中文界面；真实后端截图。
- 04-C-1.1 门禁：type-check/lint/format:check 通过；Vitest **85 passed**（14 files）；
  Playwright **15 passed**；build 通过；生产 bundle 无 Mock/Element Plus；
  `git status --short -- backend` 为空；后端生产代码、依赖与 Migration 未修改。
- 04-C-1.1 状态语义（后续批次必须沿用）：
  - KPI 使用“未完成任务”= pending + running + waiting_approval 三个互斥 total 之和；
    任一状态请求失败显示 “—”，不填 0；“待审批”为审批请求计数，独立展示，不相加。
  - 执行流程由 Task/Run/Step/ToolCall 派生；pending 只表示“等待调度”，不得显示
    执行中或高亮节点；无可靠阶段证据时只提示“Agent 正在执行”，不虚构当前节点。
  - `Task.completed_at` 在后端所有终态（completed/failed/cancelled）都会写入；
    前端统一列名“结束时间”，pending/running 显示 `—`，不得用 `created_at` 冒充。
  - 基础服务健康（`/health/ready`）与 Agent Runtime 分区展示；后端未公开 Runtime
    状态，前端显示“未提供”，不得由配置推断；Checkpoint disabled 不等于系统故障。
  - 工具调用空态必须区分未创建任务、待调度、执行中无调用、终态无记录、加载与失败；
    请求失败不得显示为“没有调用记录”。
- 下一阶段：Batch 04-C-2 **尚未开始**；TaskDetail、SSE 客户端、审批页面等必须等待
  用户验收 04-C-1.1 后的明确指令。
- 独立未关闭安全事件：历史 Qwen API Key 会话暴露事件继续未关闭，不得宣称已轮换或已关闭。
- 冻结决策保持不变，详见 `docs/DECISIONS.md`。
