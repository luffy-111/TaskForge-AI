# TaskForge AI

通用型自主任务规划与执行智能体平台。

用户通过自然语言提交任务，Agent 自主理解目标、制定计划、选择工具、执行任务、验证结果，并在失败时调整计划，形成可追踪、可恢复、可验证的任务执行闭环。

## 当前阶段

**Phase 01 · Batch 01** — 工程基础设施与核心认证系统。

本批次交付：

- Monorepo 工程骨架（backend / frontend / deploy / docs / scripts）
- Python 工程环境（uv + Ruff + mypy + pytest）
- FastAPI 基础框架（配置、异常、统一响应、健康检查、结构化日志）
- PostgreSQL + SQLAlchemy 2.x Async + Alembic
- 核心数据表：users、refresh_sessions、tasks、execution_runs、task_events
- 执行租约（execution_owner / lease_expires_at / heartbeat_at）+ 乐观锁（version）+ 原子事件序号
- JWT 双 Token 认证（注册 / 登录 / 刷新轮换 / 登出 / 撤销 / token_version）
- Vue 3 + Vite + TypeScript 前端骨架
- Docker Compose 开发环境（PostgreSQL + Redis）

**本批次不包含**：Agent Runtime、Tool Registry、Tool Calling、Milvus、Embedding、Checkpoint 恢复流程、千问接入。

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

## 快速开始

### 后端

```bash
cd backend
uv sync                      # 安装依赖（含 dev）
cp ../.env.example ../.env   # 按需修改
uv run alembic upgrade head  # 执行迁移
uv run uvicorn app.main:app --reload
```

健康检查：

- `GET /health/live` — 进程存活
- `GET /health/ready` — 依赖就绪（PostgreSQL / Redis）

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

> 说明：本轮实施环境未提供 Docker 与 PostgreSQL 服务，相关验证与已知限制见 `docs/PHASE_01_BATCH_01_REPORT.md`。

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