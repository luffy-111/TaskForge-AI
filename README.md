# TaskForge AI

通用型自主任务规划与执行智能体平台。

用户通过自然语言提交任务，Agent 自主理解目标、制定计划、选择工具、执行任务、验证结果，并在失败时调整计划，形成可追踪、可恢复、可验证的任务执行闭环。

## 当前阶段

**Phase 02 · Batch 01** — 运行时领域与 PostgreSQL Checkpointer 基础设施。

本批次交付：

- 运行时数据模型：execution_steps、tool_calls、tool_results、approvals
- Task 创建时在同一事务创建首个 pending Run、USER Message；运行号与 thread_id 由服务端生成
- 活动 Run 唯一、跨表归属组合外键、工具多次 attempt 历史、审批参数哈希绑定
- 未知成本语义（`total_cost IS NULL` + `cost_status=unknown`），不伪造 0
- LangGraph 官方 `AsyncPostgresSaver` + 独立 psycopg 池
- 原子 Fence Checkpointer：租约校验与 `aput`/`aput_writes` 同连接同事务，并以 `execution_runs` 行锁串行化
- Agent State 基础类型（无租约、无密钥、无连接对象）
- 独立 `checkpoint_cli setup/check`；启动默认只校验、不执行 DDL

**本批次不包含**：Coordinator/执行循环、真实千问调用、Tool Registry、完整 Agent Graph、SSE、审批 API、Milvus/Embedding、Python 执行、多 Agent、独立 Worker、消息队列、前端页面。任务创建后仍保持 pending，不自动执行。

## 文档

设计基线见 `docs/`：

- [需求规格](docs/REQUIREMENTS.md)
- [系统架构](docs/ARCHITECTURE.md)
- [数据库设计](docs/DATABASE.md)
- [Agent 设计](docs/AGENT_DESIGN.md)
- [API 规范](docs/API.md)
- [安全设计](docs/SECURITY.md)
- [开发规范](docs/DEVELOPMENT.md)
- [架构决策](docs/DECISIONS.md)
- [架构审查](docs/ARCHITECTURE_REVIEW.md)
- [Phase 02 设计](docs/PHASE_02_DESIGN.md)
- [Phase 02 Batch 01 报告](docs/PHASE_02_BATCH_01_REPORT.md)

## 快速开始

### 后端

```bash
cd backend
uv sync --locked --extra dev   # 安装锁定依赖（含 dev）
cp ../.env.example ../.env     # 按需修改
uv run alembic upgrade head    # 业务表迁移
uv run python -m app.agent.checkpoint_cli setup  # 初始化 LangGraph checkpoint 表
uv run python -m app.run                       # Windows 本地开发（selector event loop）
# Linux 生产/开发也可使用：uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

健康检查：

- `GET /health/live` — 进程存活
- `GET /health/ready` — 依赖就绪（PostgreSQL / Redis / checkpoint schema）

### 前端

```bash
cd frontend
npm install
npm run dev
```

### 数据库与缓存（Docker Compose）

```bash
docker compose -f deploy/docker-compose.yml up -d
```

> 说明：开发环境的 PostgreSQL/Redis 由 Linux VM 提供；测试使用 pgserver 的真实 PostgreSQL 16。历史验证见 `docs/PHASE_01_BATCH_01_REPORT.md` 与本批次报告。

## 架构边界（v1 冻结）

- Python Only + FastAPI + LangGraph（后续阶段）
- 产品运行时模型：千问 AI 平台（本批次不接入）
- 单实例、单 Uvicorn Worker，进程内异步执行
- 进程内 Semaphore 不是跨进程全局并发控制

## 测试

```bash
cd backend
uv run pytest
uv run ruff check .
uv run mypy app
```