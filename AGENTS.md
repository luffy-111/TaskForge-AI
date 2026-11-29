# AGENTS.md — TaskForge AI 协作约定

本文件面向所有在此仓库工作的 AI 编码代理（含 Claude Code）。

## 必读文档

实施任何代码前，先阅读 `docs/` 下的八份设计文档，其中：

- `docs/ARCHITECTURE.md`、`docs/DATABASE.md`、`docs/AGENT_DESIGN.md` 为 v1.1.0（经架构审查修订）。
- `docs/DECISIONS.md` 中的 ADR 为冻结决策，未经批准不得修改。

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

## 工程规范

- Python 3.11+，uv 管理依赖；Ruff + mypy(strict) + pytest。
- 异步优先：SQLAlchemy Async、httpx.AsyncClient。
- 数据库：UUID 主键、TIMESTAMPTZ、UTC；事务边界在 Service 层。
- 目录结构以 `docs/DEVELOPMENT.md` 为准。

## 完成标准

每批任务完成后提供：变更清单、测试命令与结果、安全边界核对、未完成项与风险。

## 当前项目状态（2026-11-29）

- 当前基线：`main` / `4687eb80b6277bb0326da359c386bb13f39f96e5`；工作区保留 04-B 交付变更，尚未提交。
- 已完成：Phase 02 Batch 01–04-A；Batch 04-B（SSE & Durable Event Replay）已按 Final Closure Fix Round F1–F5 修复并验收为 **CLOSED**。
- 04-B 门禁：`uv run pytest -q` → 652 passed；Ruff 200 files；mypy 123 files；Alembic/checkpoint/uv lock 均通过；03-A/B/C/D、04-A、04-B 真实验收全部通过。
- 04-B 关键语义：仅 Run 级 SSE；PostgreSQL 为唯一可靠事件源；Run 级持久化序号 + `Last-Event-ID`；公开事件白名单；每用户 5 条连接；`server_shutdown`/`token_expired` 注释；损坏公开事件安全通知且损坏终态不伪造成功。
- 下一阶段：Batch 04-C 尚未开始；04-B 交接契约见 `docs/PHASE_02_BATCH_04B_REPORT.md` 的 X / Final Closure R 节。
- 独立未关闭安全事件：历史 Qwen API Key 会话暴露事件继续未关闭，不得宣称已轮换或已关闭。
- 冻结决策保持不变，详见 `docs/DECISIONS.md`。
