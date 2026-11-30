# TaskForge AI

通用型自主任务规划与执行智能体平台。

用户通过自然语言提交任务，Agent 自主理解目标、制定计划、选择工具、执行任务、验证结果，
并在失败时调整计划，形成可追踪、可恢复、可验证的任务执行闭环。

## 当前状态（2026-11-30）

- 当前 Git 基线：`main` / `61ce6c2dc0bc5a842defebef3a701b492683eb79`。
- Phase 02 Batch 04-C-3 已由用户于 2026-11-30 确认人工验收通过并正式归档；
  架构审查结论为 **APPROVED**。
- 当前进入 Batch 04-D 文档治理阶段（04-D-0）；04-D-0 文档治理已交付，等待用户验收；
  04-D-1 及后续阶段需逐阶段批准。
- Runtime 默认关闭（`TASKFORGE_RUNTIME_ENABLED=false`）；未显式启用时，创建任务只会
  生成 pending Task/Run，不会自动执行。

## 已实现能力

| 领域 | 当前实现 |
|---|---|
| Agent Runtime | LangGraph 状态图；规划、计划校验、执行、观察、确定性/语义验证、重规划、终态提交 |
| 任务规划 | 结构化 Planner + DAG 计划；计划版本与步骤持久化；失败时可重规划 |
| 工具 | 生产 Registry 仅 `calculator` 与 `get_current_time`；参数校验、超时、幂等、两阶段结果持久化 |
| 执行调度 | 单实例进程内 Dispatcher；PostgreSQL 租约、`lease_generation` fencing、心跳与限定并发 |
| 恢复 | `RecoveryService` 周期扫描 PENDING、租约过期的 RUNNING、WAITING_APPROVAL；从 Checkpoint 恢复 |
| Checkpoint | LangGraph PostgreSQL Checkpointer；执行侧写入与租约 fence 同事务校验 |
| 人工审批 | 审批持久化、批准/拒绝、超时、Recovery 恢复；生产工具当前无审批要求，审批链路只在隔离 E2E 装配验证 |
| 实时事件 | Run 级 SSE：`GET /api/v1/runs/{run_id}/stream`；PostgreSQL `task_events` 轮询、`Last-Event-ID` 续传、公开事件白名单 |
| 数据持久化 | PostgreSQL：Task / ExecutionRun / ExecutionStep / ToolCall / ToolResult / Approval / TaskEvent / Message 等 |
| REST API | 认证、会话、任务、Run、步骤、工具调用/结果、审批、健康检查 |
| 前端 | Vue 3 + TypeScript strict + Vite + Pinia + Vue Router + Tailwind CSS + reka-ui；工作台、任务列表、任务详情、审批中心、执行日志 |
| 前端实时 | Fetch + ReadableStream SSE 客户端；断线重连、去重、终态 REST 确认、审批 HITL |
| 安全 | JWT + Refresh、Argon2 密码哈希、Refresh Token 哈希存储；access/refresh Token 仅存内存 |

## 尚未实现 / 明确边界

- Milvus、Embedding、长期记忆：**未接入**；冻结决策保留，但当前无可调用实现。
- 知识库/RAG、文件上传/下载、Artifact 存储：**未实现**；`docs/API.md` 中相关接口已标注为规划中。
- 会话/消息页面：后端 API 已存在，前端仅提供 API 模块，尚无完整页面。
- Agent 管理页面：当前为占位页。
- 多 Agent、独立 Worker、Kafka/RabbitMQ/Celery、消息队列、分布式执行：**未引入**。
- 生产部署、监控告警、备份恢复演练：尚未形成生产就绪方案。
- 真实 `final_answer` 当前是结构化 JSON 文本，前端按安全文本/结构化视图渲染，
  不是自然语言散文；该限制需后续单独决策。
- 浏览器 E2E 目前仅覆盖 Chromium。
- `Task.total_tokens` / `total_cost` 创建后不更新；不要把它们当作真实任务级 Token/成本汇总。
  真实模型用量只在选中 Run 的 `token_usage` 中展示。

## 实际架构

```text
Vue 3 SPA
  └─ REST / SSE（Fetch + ReadableStream）
       └─ FastAPI
            ├─ API / Application Services
            ├─ ExecutionCoordinator + Dispatcher（单实例进程内）
            ├─ LangGraph Agent Runtime
            │    └─ PostgreSQL Checkpointer（FencedAsyncPostgresSaver）
            ├─ Tool Registry（calculator / get_current_time）
            ├─ ApprovalService / RecoveryService
            └─ PostgreSQL（业务事实来源）+ Redis（仅 readiness）
```

关键语义：

- 单实例、单 Uvicorn Worker、进程内异步执行。
- `asyncio.Semaphore` 只限制本进程执行槽位，**不是跨进程全局并发控制**；用户级并发由
  PostgreSQL 用户行锁 + 活动 Run/Task 计数原子准入。
- 数据库租约是执行所有权；执行侧写入必须携带 `execution_owner + lease_generation` 并通过 fence。
- SSE 不依赖进程内广播：服务端轮询 PostgreSQL `task_events`，按 `Last-Event-ID` 续传；
  REST 是 Task/Run/Step/Tool/Token/最终回答的权威来源。
- 系统提供 at-least-once 调度 + 幂等去重，不承诺外部工具副作用 exactly-once。

## 快速开始

### 后端

```bash
cd backend
uv sync --locked --extra dev
cp ../.env.example .env          # 本地配置；不要提交
uv run alembic upgrade head
uv run python -m app.agent.checkpoint_cli setup
uv run python -m app.run         # Windows：Selector 事件循环
```

Linux 也可使用：

```bash
cd backend
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

健康检查：

- `GET /health/live` — 进程存活。
- `GET /health/ready` — PostgreSQL / Redis / Checkpoint schema 就绪。

Runtime 启动门禁（任一不满足即 fail-closed）：

1. `TASKFORGE_RUNTIME_ENABLED=true`；
2. `TASKFORGE_CHECKPOINT_ENABLED=true` 且 checkpoint 表已初始化；
3. Provider 配置就绪（`TASKFORGE_QWEN_ENABLED=true`、协议/端点/模型/Tool Calling/API Key 完整）。

### 前端

```bash
cd frontend
npm ci
npm run dev
```

Mock 仅用于开发预览：

```bash
npm run dev:mock
```

Mock 只作为 Vite dev middleware 运行，不进入生产 bundle；E2E 使用真实隔离后端。

## 测试

### 后端

```bash
cd backend
uv run pytest -q
uv run ruff check app tests migrations scripts
uv run ruff format --check app tests migrations scripts
uv run mypy app
uv lock --check
uv run alembic heads
```

### 前端

```bash
cd frontend
npm ci
npm run type-check
npm run lint
npm run format:check
npm run test
npm run build
npm run test:e2e
```

E2E 隔离环境：

| 服务 | 端口 |
|---|---:|
| 主 E2E 后端 | 8100 |
| Runtime E2E 后端（FakeProvider） | 8101 |
| 主 E2E 前端 | 5273 |
| Runtime E2E 前端 | 5274 |

Runtime E2E 使用真实 FastAPI、PostgreSQL、Checkpoint、LangGraph 与 Recovery/Approval；
仅外部模型替换为确定性 FakeProvider。测试不会调用真实 Qwen，也不会停止或复用
本地 8000/5173 服务。

## 真实千问验收（显式 opt-in）

已确认协议：OpenAI Compatible Chat Completions。

| 项 | 值 |
|---|---|
| Base URL | `https://maas.qianwenaiapi.com/compatible-mode/v1` |
| 请求路径 | `/chat/completions` |
| 主模型 | `qwen3.7-plus` |
| Tool Calling | 已确认支持 |
| 流式 / 思考模式 | 当前关闭（`stream=false`、`enable_thinking=false`） |

真实 API Key 只能由用户在本地未跟踪配置中填写，不得写入仓库、报告、截图或聊天窗口。
普通 pytest / Vitest / Playwright 不访问外网，不消耗模型额度。

现有真实 Qwen 证据（04-C-2，独立基线）：2 次模型调用、1 次 calculator、结果 5187、
Token **2130 / 679 / 2809**。04-C-2 FakeProvider 与 04-C-3 FakeProvider 的
**240 / 60 / 300** 是另一条独立证据链，禁止混用。

04-D 真实 Qwen 预算（仅在 04-D-3 单独授权后执行）：

- 单任务最多 6 次模型调用、20,000 Token；
- 整批最多 30 次模型调用、60,000 Token；
- 调用前检查、调用后核算；usage 无法确认或预算不足时停止。

## 文档

- [需求规格](docs/REQUIREMENTS.md)
- [系统架构](docs/ARCHITECTURE.md)
- [数据库设计](docs/DATABASE.md)
- [Agent 设计](docs/AGENT_DESIGN.md)
- [API 规范](docs/API.md)
- [安全设计](docs/SECURITY.md)
- [开发规范](docs/DEVELOPMENT.md)
- [架构决策](docs/DECISIONS.md)
- [前端设计](docs/FRONTEND_DESIGN.md)
- [Phase 02 设计](docs/PHASE_02_DESIGN.md)
- [Phase 02 Batch 04-C-2 报告](docs/PHASE_02_BATCH_04C2_REPORT.md)
- [Phase 02 Batch 04-C-3 报告](docs/PHASE_02_BATCH_04C3_REPORT.md)
- [Batch 04-C-3 架构审查](docs/PHASE_02_BATCH_04C3_ARCH_REVIEW.md)
- [Batch 04-D-0 只读审查](docs/PHASE_02_BATCH_04D0_READONLY_REPORT.md)
- [Batch 04-D-0 交付报告](docs/PHASE_02_BATCH_04D0_REPORT.md)

## 安全边界

- 不提交 `.env`、密钥或 Token；密码使用 Argon2；Refresh Token 只存哈希。
- access/refresh Token 只驻留前端内存；唯一允许的 Web Storage 键为 `taskforge.theme`。
- 不实现 HttpOnly Cookie，不修改 JWT + Refresh 认证架构。
- 不信任客户端 `user_id`；所有资源按认证用户作用域查询，跨用户统一 404。
- 系统提供 at-least-once 调度 + 幂等去重，不承诺外部工具副作用 exactly-once。
- 历史 Qwen API Key 会话暴露事件继续未关闭，不得宣称已轮换或已关闭。

## 冻结架构边界（v1）

- Python Only + FastAPI + LangGraph。
- 产品运行时模型：千问 AI 平台，通过独立 Provider Adapter 接入。
- PostgreSQL 主数据库；Redis 当前仅用于 health/readiness，后续协调属冻结演进方向；
  Milvus 为冻结的长期记忆选型，当前尚未接入。
- JWT + Refresh Token；进程内执行；单主 Agent；LangGraph Checkpointer。
- 不引入独立 Worker、Kafka、RabbitMQ、Celery、多 Agent 或 Java。
- 进程内 Semaphore 不是跨进程全局并发控制。