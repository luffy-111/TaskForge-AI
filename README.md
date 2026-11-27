# TaskForge AI

通用型自主任务规划与执行智能体平台。

用户通过自然语言提交任务，Agent 自主理解目标、制定计划、选择工具、执行任务、验证结果，并在失败时调整计划，形成可追踪、可恢复、可验证的任务执行闭环。

## 当前阶段

**Phase 02 · Batch 02** — Qwen Provider、Tool Registry 与工具执行持久化。

本批次交付：

- Provider 中立模型：请求/响应、消息、Tool Call、Token Usage、Finish Reason
- 协议可插拔的 `QwenProvider`：可配置端点、超时、有界重试、错误分类、能力校验
- `FakeProtocolAdapter` / `FakeTransport`：不访问外网的确定性契约测试
- Tool Registry 白名单与严格 Pydantic 参数校验；风险等级由服务端定义
- 两个低风险工具：`calculator`（AST 白名单）与 `get_current_time`（zoneinfo + 可注入 Clock）
- 工具执行两阶段持久化：调用开始事务、执行、结果事务
- 幂等复用、参数指纹冲突拒绝、`uncertain` 语义、attempt 历史保留
- 全部执行侧写入复用 owner + lease_generation 原子 fencing
- Run 级工具事件（started / completed / failed / uncertain / rejected）
- 独立真实模型验证脚本 `backend/scripts/verify_qwen_tool_calling.py`（默认关闭）

**千问真实接入状态**：已确认平台为 OpenAI Compatible Chat Completions，Base URL
`https://maas.qianwenaiapi.com/compatible-mode/v1`，模型 `qwen3.7-plus`；仓库已实现并
注册 `openai_compatible` Adapter，并通过针对该端点的 32 项契约测试。真实模型
Tool Calling 两场景（Calculator 5187、Current Time UTC/Asia/Shanghai）已在本机环境
验收通过，状态为 **CLOSED**。API Key 只允许由用户在本地配置，不得写入仓库或聊天窗口。

**本批次不包含**：完整 Agent Graph、Execution Coordinator、自动调度、启动恢复、
租约心跳、审批 HTTP 流程、SSE、Run 查询 API、Planner/Replanner/Verifier、Milvus、
Embedding、Web Search、Python/Shell/文件/外部副作用工具、多 Agent、独立 Worker、
消息队列、前端 Agent 工作台。任务创建后仍保持 pending，不自动执行。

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
- [Phase 02 Batch 02 报告](docs/PHASE_02_BATCH_02_REPORT.md)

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
- 产品运行时模型：千问 AI 平台（本批次只完成 Provider 抽象与适配骨架）
- 单实例、单 Uvicorn Worker，进程内异步执行
- 进程内 Semaphore 不是跨进程全局并发控制

## 真实千问验证（显式 opt-in）

已确认协议：**OpenAI Compatible Chat Completions**。

| 项 | 值 |
|---|---|
| Base URL | `https://maas.qianwenaiapi.com/compatible-mode/v1` |
| 请求路径 | `/chat/completions` |
| 主模型 / 工具模型 | `qwen3.7-plus` |
| Tool Calling | 已确认支持 |
| 流式 / 思考模式 | 本轮关闭（`stream=false`、`enable_thinking=false`） |

`backend/.env` 已写入上述非秘密配置；**真实 API Key 只能由用户在本地填写**，
仓库中不包含任何密钥。

本地启用步骤：

1. 在 `backend/.env` 填写 `TASKFORGE_QWEN_API_KEY=<本地真实 Key>`；
2. 将 `TASKFORGE_QWEN_ENABLED=true`；
3. 将 `TASKFORGE_QWEN_INTEGRATION_TEST_ENABLED=true`；
4. 执行：

```bash
cd backend
uv run python scripts/verify_qwen_tool_calling.py
```

脚本验证数学计算与时间查询两个场景、ToolCall/ToolResult 真实持久化、工具结果
回传模型以及 Token Usage；最大 4 次模型调用 / 4 次工具调用；仅清理带
`qwen-verify-` 前缀的专属测试记录。本机已在用户配置真实 Key 后执行并通过，
批次状态为 **CLOSED**；真实验收默认仍由显式开关控制，日常测试不会调用真实模型。

## 测试

```bash
cd backend
uv run pytest
uv run ruff check .
uv run mypy app
```