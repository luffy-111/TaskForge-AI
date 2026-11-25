# Phase 01 · Batch 01 实施报告

| 项目 | 内容 |
|---|---|
| 文档版本 | v1.1.0 |
| 状态 | 已完成（Linux VM 基础设施接入后复核） |
| 完成日期 | 2026-11-25 |
| 范围 | 工程基础设施与核心认证系统（Batch 01-A ~ 01-D） |

---

## A. Git 基线

| 项目 | 内容 |
|---|---|
| 分支 | `main` |
| 初始基线提交 | `e77aab0` chore: initialize repository baseline with design docs |
| 初始提交内容 | `.gitignore`、`.env.example`、`README.md`、`AGENTS.md`、`docs/`（9 份文档） |
| 本轮最终工作区 | 干净（所有变更已提交） |
| 破坏性操作 | 无（未执行 reset/clean/checkout） |

修改文件清单见本文末尾"附录：变更清单"。

---

## B. 工程环境

| 工具 | 版本 |
|---|---|
| Python | 3.11.9 |
| uv | 0.13.1 |
| Node.js | 24.15.0 |
| npm | 11.12.1 |
| pnpm | 未安装（改用 npm） |
| Docker | **不可用**（`docker` 命令不存在，无守护进程） |
| PostgreSQL（本地/远程） | 不可达；测试使用嵌入式 PostgreSQL 16.2（`pgserver`） |
| Redis | 用户环境提供 `192.168.82.100:6379`，连通验证成功 |

### 后端锁定版本（uv.lock）

| 依赖 | 版本 |
|---|---|
| fastapi | 0.115.14 |
| uvicorn | 0.32.1 |
| pydantic | 2.14.4 |
| pydantic-settings | 2.16.3 |
| email-validator | 2.4.0 |
| sqlalchemy | 2.0.58 |
| alembic | 1.20.1 |
| asyncpg | 0.30.0 |
| redis | 5.3.1 |
| python-jose | 3.5.0 |
| argon2-cffi | 23.1.0 |
| httpx | 0.28.1 |
| slowapi | 0.1.10 |
| python-multipart | 0.0.34 |
| pytest | 8.4.2 |
| pytest-asyncio | 0.24.0 |
| ruff | 0.8.6 |
| mypy | 1.20.2 |
| pgserver（dev，测试用） | 0.1.4 |

### 前端锁定版本（package-lock.json）

| 依赖 | 版本 |
|---|---|
| vue | 3.5.46 |
| vue-router | 4.6.5 |
| pinia | 2.3.1 |
| element-plus | 2.14.8 |
| axios | 1.21.1 |
| vite | 5.4.21 |
| typescript | 5.6.3 |
| vue-tsc | 2.2.12 |
| @vitejs/plugin-vue | 5.2.4 |

锁文件：`backend/uv.lock`、`frontend/package-lock.json`（均已生成并纳入版本控制）。

---

## C. 数据库

### Migration

| 项 | 内容 |
|---|---|
| 文件 | `backend/migrations/versions/9bdda43b6634_initial_schema.py` |
| revision | `9bdda43b6634` |
| 可逆性 | 已验证：`upgrade head → downgrade base → upgrade head` 全部成功 |
| 执行方式 | Alembic async env，URL 来自 `DATABASE_URL` |

### 实际创建的表

| 表 | 说明 |
|---|---|
| users | 用户账号（含 token_version） |
| refresh_sessions | Refresh Token 哈希、轮换、撤销 |
| conversations | 最小会话表（tasks.conversation_id 外键所需） |
| tasks | 任务（含 version 乐观锁、idempotency_key） |
| execution_runs | 执行实例（租约、栅栏、Run 级事件序号、乐观锁） |
| task_events | 追加式事件（UNIQUE(run_id, sequence_number)） |

### 关键约束

- `users`：`status` CHECK、`login_fail_count >= 0`、部分唯一索引 `uk_users_email ... WHERE deleted_at IS NULL`
- `tasks`：状态 CHECK、`UNIQUE(user_id, idempotency_key)`、用户/状态/时间索引（部分索引）
- `execution_runs`：`UNIQUE(task_id, run_number)`、`UNIQUE(thread_id)`、`lease_generation >= 0`、`last_event_sequence >= 0`、状态 CHECK
- `task_events`：`UNIQUE(run_id, sequence_number)`、按 run/task/type/time 索引
- `refresh_sessions`：`UNIQUE(token_hash)`

### 执行租约与栅栏（fencing）

- 字段：`execution_owner`、`lease_expires_at`、`heartbeat_at`、`lease_generation`、`version`。
- 获取：条件 UPDATE（owner 为空或租约过期），成功返回 `LeaseFence(owner, generation)`，同时 `lease_generation += 1`。
- **栅栏校验**：`update_status_fenced`、`renew_lease`、事件追加均要求 `execution_owner = :me AND lease_generation = :my_generation`。仅 `version` 不足以阻止旧执行者复活写入，`lease_generation` 在接管时单调递增使其永久失效。
- 测试证明：并发获取仅一个成功；租约过期接管后旧持有者 renew/改状态/写事件全部失败。

### 乐观锁

- `tasks.version`、`execution_runs.version`。
- 条件更新 `WHERE version = :expected`；冲突时返回 False。
- 测试证明：正常更新成功、旧版本被拒绝、并发更新仅一个成功。

### 事件序号

- Run 级序号，`execution_runs.last_event_sequence` 在 `SELECT ... FOR UPDATE` 锁内递增，与事件插入同一事务。
- `UNIQUE(run_id, sequence_number)` 兜底。
- 测试证明：顺序追加为 1..N；两写者并发各追加 5 条得到无重复、连续的 1..10；重复序号触发数据库唯一约束。

---

## D. 认证

| 项 | 验证结果 |
|---|---|
| 注册 | 201 + 统一响应封装；邮箱唯一（409/40901）；弱密码 422/42201 |
| 登录 | 200 + 双 Token；错误密码 401/40106；连续失败 5 次后锁定（403/40105） |
| Access Token | Bearer 校验；过期/篡改/类型错误均拒绝；payload 含 `tv` |
| Refresh Token | 仅存 SHA-256 哈希；轮换成功；登出后刷新失败 |
| 重放检测 | 超出宽限期复用已轮换 Token → 撤销全部会话 + `token_version += 1` |
| 并发刷新 | 行锁串行化；宽限期内并发刷新均成功，无误判盗用 |
| Logout | 需要认证；撤销 Refresh Token；接口幂等 |
| token_version 撤销 | 递增后旧 Access Token 立即失效（401/40103） |
| 密码哈希 | Argon2（`$argon2` 前缀），含随机盐 |

---

## E. 测试

| 范围 | 命令 | 用例数 | 通过 | 失败 | 未执行 |
|---|---|---|---|---|---|
| 单元（Settings） | `uv run pytest tests/unit/test_settings.py -q` | 5 | 5 | 0 | — |
| 单元（密码/JWT） | `uv run pytest tests/unit/test_security.py -q` | 7 | 7 | 0 | — |
| 集成（用户/唯一性/哈希存储） | `uv run pytest tests/integration/test_users_db.py -q` | 4 | 4 | 0 | — |
| 集成（刷新/重放/并发/登出） | `uv run pytest tests/integration/test_refresh_flow.py -q` | 4 | 4 | 0 | — |
| 集成（租约/栅栏/并发） | `uv run pytest tests/integration/test_lease.py -q` | 4 | 4 | 0 | — |
| 集成（乐观锁） | `uv run pytest tests/integration/test_optimistic_lock.py -q` | 2 | 2 | 0 | — |
| 集成（事件序号/并发/栅栏） | `uv run pytest tests/integration/test_event_sequence.py -q` | 4 | 4 | 0 | — |
| API（认证全链路） | `uv run pytest tests/api/test_auth_api.py -q` | 11 | 11 | 0 | — |
| **合计** | `uv run pytest -q` | **41** | **41** | **0** | — |

静态检查：

- `uv run ruff check .` → All checks passed
- `uv run ruff format --check .` → 50 files already formatted
- `uv run mypy app` → Success: no issues found in 35 source files

前端：

- `npm run type-check` → 通过
- `npm run build` → 通过（产物 `frontend/dist/`）

**未执行项及原因**：

- Docker Compose 启动验证：Windows 宿主机无 Docker；已改由 Linux VM 上的独立 compose（`deploy/vm/docker-compose.yml`）完成，见"Linux VM 基础设施接入"章节。
- Playwright E2E：本批次未引入业务页面，不适用。
- ESLint：未配置（任务允许"如项目配置"）。

---

## F. 运行验证

实际启动 Uvicorn（嵌入式 PostgreSQL 16.2 + 环境提供的 Redis）：

```
application_started environment=test execution_mode=single-instance/single-worker
GET /health/live   → 200 {"status":"alive"}
GET /health/ready  → 200 {"status":"ready","checks":{"postgres":"ok","redis":"ok"}}
OpenAPI paths: /api/v1/auth/{register,login,refresh,logout}, /health/{live,ready}
```

| 验证项 | 结果 |
|---|---|
| FastAPI 启动 | 通过 |
| Liveness | 通过（200） |
| Readiness（PG + Redis） | 通过（200，均 ok） |
| Alembic 迁移执行 | 通过（upgrade/downgrade/upgrade） |
| 前端构建 | 通过 |
| Docker Compose 启动 | 已通过（Linux VM 独立实例，见补充章节） |

---

## G. 架构一致性检查

| 检查项 | 结果 |
|---|---|
| Python Only / FastAPI / SQLAlchemy 2 Async / Pydantic v2 | 一致 |
| PostgreSQL + Alembic | 一致 |
| JWT + Refresh Token + 轮换 + 撤销 + token_version | 一致（SECURITY.md） |
| 用户隔离（服务端 user_id，不信任客户端） | 本批次仅认证接口；授权依赖待后续业务接口，认证已按用户校验 |
| 不返回内部堆栈、不记录敏感信息 | 全局异常返回 50001；日志脱敏 |
| 进程内执行声明 | 文档与日志标注单实例/单 Worker；未引入 Worker/MQ |
| 未引入 Kafka/RabbitMQ/Celery/多 Agent/Java | 一致 |
| LangGraph/千问/Milvus 未接入 | 一致（本批次范围外） |
| 数据库字段与文档 | 已对齐（文档升至 v1.2.0，见下） |

### 实施中处理的文档冲突与决策

1. **事件序号作用域**：本轮任务要求 **Run 级序号 + UNIQUE(run_id, sequence_number)**；DATABASE.md v1.1.0 原为 task 级。已按本轮明确指令实现 Run 级，并将 DATABASE.md/API.md 升至 v1.2.0 记录。
2. **栅栏语义**：仅有 `version` 无法阻止旧执行者接管后写入。新增 `lease_generation`（fencing token），更新 ARCHITECTURE.md/DATABASE.md。
3. **宽限期实现**：SECURITY.md 原描述"返回同一新 Token"需持久化明文，与"只存哈希"硬性要求冲突。实现为**安全再轮换**（宽限期内签发新 Token 对，不落明文），SECURITY.md 升至 v1.2.0 说明。
4. **conversations 表**：任务清单"至少"五表，但 `tasks.conversation_id` 外键需要该表，故按 DATABASE.md 定义补充最小实现。

以上均为实现层细节，未修改任何冻结 ADR。

---

## H. 剩余问题与风险

| 编号 | 内容 | 影响 | 建议 |
|---|---|---|---|
| R-01 | ~~本机无 Docker，Compose 未实机验证~~ **已解决**：Linux VM 独立任务栈已部署并验证（PostgreSQL/Redis/Alembic/Health） | 部署路径已端到端确认 | 保持 VM 容器常驻；后续批次补充服务监控 |
| R-02 | 前端 Refresh Token 仅存内存，刷新页面需重新登录 | 体验限制 | 后续批次实现 HttpOnly Cookie 刷新流程 |
| R-03 | 认证接口限流基于进程内存（slowapi），非跨进程 | 多实例时限额不共享 | 首版单实例可接受；多实例阶段迁移至 Redis 计数 |
| R-04 | 事件表 run_id 可空，本批次仅实现 Run 级追加路径 | 任务级（无 Run）事件暂无序号方案 | Agent Runtime 落地时统一事件归属 Run |
| R-05 | `tasks.status` 等业务表已建但无业务 API | 预期内（范围外） | Batch 02 起实现任务与会话接口 |
| R-06 | Embedding 模型（待定-001）、依赖版本细节（待定-002 已部分完成）、代码执行（待定-003） | 后续阶段阻塞项 | 按 DECISIONS.md 待定流程处理 |
| R-07 | 测试夹具依赖 `pgserver`（下载 PostgreSQL 二进制） | 离线环境无法跑集成测试 | CI 中使用 Docker PostgreSQL 服务替代 |

---

## Linux VM 基础设施接入（v1.1.0 补充）

### 部署结果

| 容器 | 镜像 | 绑定 | 状态 |
|---|---|---|---|
| `taskforge-postgres` | `postgres:16` | `192.168.82.100:5432` | healthy |
| `taskforge-redis` | `redis:7` | `192.168.82.100:6383` | healthy |

- 独立 Volume：`taskforge-postgres-data`、`taskforge-redis-data`；独立网络 `taskforge-net`。
- 仅绑定 LAN 接口，未绑定 `0.0.0.0`/公网。
- 现有 `mysql8`、`redis`(6379)、`sales-pilot-redis-broker/checkpoint`(6381/6382)、Milvus 均未被创建、修改、重启或删除。

### 分层验证（TCP 可达 ≠ 连接成功）

| 层级 | 验证项 | 结果 |
|---|---|---|
| 容器运行 | `docker inspect .State.Health.Status` | healthy / healthy |
| 端口映射 | `docker ps` PORTS | `192.168.82.100:5432->5432`, `192.168.82.100:6383->6379` |
| Windows TCP | 5432 / 6383 | OPEN / OPEN |
| 应用认证（SQLAlchemy） | `SELECT version(), 1` | `PostgreSQL 16.16`, `1` |
| 应用认证（Redis） | `PING` / `SET` / `GET` | `True` / `ok` |
| Migration | `alembic upgrade head` | revision `9bdda43b6634`，7 张表 |
| FastAPI 健康 | `/health/ready` | 200 `postgres: ok, redis: ok` |
| 真实认证链路 | register → login → refresh(轮换) | 201 / 200 / 200，rotated=true |

冒烟测试用户已清理（`users` 计数恢复为 0）。

### 配置决策

- **Redis 凭据命名空间化**：宿主机已有全局 `REDIS_PASSWORD`（属于其他项目），且环境变量优先级高于 `.env`，导致首次连接使用错误密码。后端现只读取 `TASKFORGE_REDIS_PASSWORD`，避免与共享环境冲突；`deploy/vm/.env` 的 `REDIS_PASSWORD` 仅用于容器 `--requirepass`。
- `DATABASE_URL` 使用 `postgresql+asyncpg://`，未与其他项目冲突。
- 真实密码仅存在于被 Git 忽略的 `backend/.env` 与 `deploy/vm/.env`（权限 600），仓库仅含 `.env.example` 占位值。

### 已知限制 / 待办

- Redis 数据目录已启用 AOF；备份流程见 `deploy/vm/README.md`。
- Milvus 仍处未运行状态，本批次不涉及、未触碰。
- 生产化（TLS、备份自动化、监控告警）不在本批次范围。

---

## 结论

**Batch 01 范围内可验证项全部通过**：41/41 测试、ruff/mypy 干净、迁移可逆、Uvicorn 启动与健康检查正常、前端类型检查与构建通过。

**明确未验证项**：无（Docker Compose 已转由 Linux VM 完成验证）。Windows 宿主机的 Docker 仍不可用，但不再阻塞。

本批次到此停止，未进入 Phase 02，未接入千问，未实现 Agent Runtime/Planner/Executor/Verifier/Milvus。

---

## 附录：变更清单

### 新增（backend）

- `pyproject.toml`、`uv.lock`、`alembic.ini`
- `app/main.py`、`app/core/{config,logging,exceptions,responses,security,database,redis,ratelimit}.py`
- `app/api/{deps,health,auth,router}.py`
- `app/models/{base,user,refresh_session,conversation,task,execution_run,task_event}.py`
- `app/schemas/auth.py`
- `app/repositories/{base,user,refresh_session,task,execution_run,task_event}.py`
- `app/services/auth.py`
- `migrations/{env.py,script.py.mako}`、`migrations/versions/9bdda43b6634_initial_schema.py`
- `tests/conftest.py`、`tests/unit/*`、`tests/integration/*`、`tests/api/*`

### 新增（frontend）

- `package.json`、`package-lock.json`、`tsconfig*.json`、`vite.config.ts`、`index.html`、`.env.example`
- `src/{main.ts,App.vue,env.d.ts}`、`src/api/{client,auth}.ts`、`src/types/api.ts`、`src/stores/auth.ts`、`src/router/index.ts`、`src/layouts/DefaultLayout.vue`、`src/views/{LoginView,HomeView}.vue`

### 新增（其他）

- `deploy/docker-compose.yml`、`deploy/.env.example`
- `scripts/{dev,test,migrate}.sh`
- `docs/PHASE_01_BATCH_01_REPORT.md`（本文件）

### 修改

- `.gitignore`（npm 缓存）
- `docs/ARCHITECTURE.md` → v1.2.0
- `docs/DATABASE.md` → v1.2.0
- `docs/API.md` → v1.2.0
- `docs/SECURITY.md` → v1.2.0