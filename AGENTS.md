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