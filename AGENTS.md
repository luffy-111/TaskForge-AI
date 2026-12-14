# TaskForge AI 协作入口

在此仓库工作的人和编码代理共用这一份规范。这里只放长期约束，不追加阶段流水账。
历史报告说明当时做过什么，不代表当前分支、部署状态或本次授权。

## 开工：先确认改哪一份

1. 在仓库根目录运行下面的只读检查。核对目标分支、HEAD、工作区和上游差异。
   没有上游时标明「未关联」；远端跟踪引用不一定最新，不能把本地提交当作已推送。
   遇到他人改动或本地独有提交，保持原样；有重叠先协调，不覆盖、不擅自同步。
2. 对照本次授权和相关代码，说明范围、影响、验收方式。计划确认后再改；
   不跨阶段，不把历史的 READY、APPROVED、CLOSED 当作开工、合并或上线许可。
3. 按下表读取对应规范；跨模块取并集。冻结决策与新需求冲突时，先说明影响并取得批准，
   再更新 ADR；文档与实际实现不符时报告差异，不自行放宽安全约束。

```bash
git branch --show-current
git status --short --branch
git log --oneline -5
git branch -vv
```

| 要做什么 | 先看哪里 |
|---|---|
| 所有实现 | [冻结决策](docs/DECISIONS.md)、[开发规范](docs/DEVELOPMENT.md)中对应章节、受影响模块的代码和测试 |
| 后端、调度、恢复 | [架构](docs/ARCHITECTURE.md)、[Agent](docs/AGENT_DESIGN.md)、[数据库](docs/DATABASE.md) |
| 认证、数据隔离、API | [安全](docs/SECURITY.md)、[API](docs/API.md)、[账号和保留策略](docs/PHASE_03_C_FINAL_REPORT.md) |
| 前端、SSE、审批 | [前端设计](docs/FRONTEND_DESIGN.md)、开发规范 §4、[API](docs/API.md) |
| 部署、数据维护 | [部署手册](docs/DEPLOYMENT_RUNBOOK.md)、[维护手册](docs/MAINTENANCE_RUNBOOK.md)及对应阶段验收记录 |

## 不能省略的边界

- **权限与凭据**：不读取、搜索、输出或提交真实 `.env`、密钥、Token、凭据 URL；
  不追查历史泄露原文，不把新凭据独立生成当成旧凭据已撤销。按部署手册 P0 核验
  Qwen、PostgreSQL、Redis、JWT 四类凭据的轮换及旧凭据失效书面证据；缺任一项，
  不接入生产流量、不启用真实 Qwen。生产变更、真实数据写入及阶段推进须分别获批。
- **外部调用**：开发工具和运行时 Provider 隔离。普通测试不调用真实模型；真实调用须另有
  本批授权、环境与预算上限，调用前预留、调用后核算。余额不足或用量不明即停；
  不自动重试、继承旧预算、恢复账本或清除 uncertain。模拟与真实证据分开。
- **数据**：不信任客户端 `user_id`，按认证用户隔离，跨用户资源返回 404。密码用 Argon2，
  Refresh Token 仅存哈希。软删除不释放幂等键，不改历史迁移，不删审计或审批证据。
  维护默认 Dry Run；未评估影响、未获授权不得 `--apply`。与同机其他项目隔离。
- **后端**：Python + FastAPI、单实例单 Uvicorn worker、进程内单主 Agent、LangGraph、
  Qwen、PostgreSQL Checkpointer、Redis；Milvus 是冻结选型，不据此推断已接入。
  不擅自增加独立 Worker、Kafka、RabbitMQ、Celery、多 Agent 或 Java。Semaphore 仅限本进程；
  用户准入由数据库原子控制。执行写入校验 owner + generation，Checkpoint 与 fence
  在同连接同事务。保留过期租约恢复、审批超时和幂等去重；at-least-once 不保证外部副作用 exactly-once。
- **前端**：遵守 ADR-014，禁止 Element Plus / `el-*`。JWT + Refresh 不改为 Cookie；
  Token 只留内存，主题键仅 `taskforge.theme`。真实 API 优先，不伪造状态或用量。
  REST 是业务状态权威；SSE 按 Run 隔离并有界重连。审批必须显式确认，禁止自动批准。
  Mock 和测试审批工具不得进生产；新增生产审批工具须单独批准。

## 验收与交接

- 按[开发规范 §7](docs/DEVELOPMENT.md#verify)执行检查；代码要实测，不删、不跳过、不弱化失败断言，
  不用 Mock 替代数据库集成。缺环境、失败、未运行和通过分别记录。
- 遵守开发规范 §6：独立分支、关联变更成组提交、通过 PR 进入 main。禁止向共享分支强推；
  未经确认不硬重置、不清理工作树、不改写历史。不把合并当作部署。
- 交付只写：**改动与原因 / 实跑命令和结果 / 安全边界与未验项 / 下一步及所需批准**。
  批次证据写入对应报告，不在此处复制 SHA、测试数字、待办或授权记录。
  需要追溯旧规范时，可用 git log -- AGENTS.md；历史命令、报告状态和一次性许可不代表当前授权。
