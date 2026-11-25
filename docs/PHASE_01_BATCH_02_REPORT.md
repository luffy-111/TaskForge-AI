# Phase 01 · Batch 02 实施报告

| 项目 | 内容 |
|---|---|
| 文档版本 | v1.0.0 |
| 状态 | 已完成 |
| 完成日期 | 2026-11-25 |
| 范围 | 会话、消息、任务管理与用户资源隔离（后端业务 API） |

---

## 1. Git 基线及最终状态

| 项 | 内容 |
|---|---|
| 分支 | `main` |
| 本轮起点 | `ee5f0de` feat(infra): integrate Linux VM PostgreSQL/Redis for TaskForge |
| 工作区（开始时） | 干净 |
| 本轮提交 | 见提交历史（`feat(api): ...`） |
| 破坏性操作 | 无 |

设计文档版本（复核）：REQUIREMENTS v1.0.0、ARCHITECTURE v1.2.0、DATABASE v1.2.0、AGENT_DESIGN v1.1.0、API v1.2.0、SECURITY v1.2.0、DEVELOPMENT v1.1.0、DECISIONS v1.0.0。

## 2. 新增与修改文件

**后端新增**
- `app/models/message.py`
- `app/schemas/conversation.py`、`app/schemas/task.py`
- `app/repositories/conversation.py`、`app/repositories/message.py`
- `app/services/conversation.py`、`app/services/message.py`、`app/services/task.py`
- `app/api/conversations.py`、`app/api/tasks.py`
- `app/core/pagination.py`
- `migrations/versions/0002_messages.py`
- 测试：`tests/integration/test_{conversations,messages,tasks}_db.py`、`tests/api/test_{conversations,tasks}_api.py`

**后端修改**
- `app/api/router.py`（挂载新路由）
- `app/core/exceptions.py`（新增 42902 并发任务上限）
- `app/models/__init__.py`（导出 Message）
- `app/repositories/task.py`（分页、取消、幂等创建、执行中计数）
- `tests/conftest.py`（TRUNCATE 覆盖 messages）

**前端**
- `src/types/api.ts`（会话/消息/任务/分页类型）
- `src/api/conversations.ts`、`src/api/tasks.ts`

**文档**
- `docs/PHASE_01_BATCH_02_REPORT.md`（本文件）

## 3. Migration 版本

| 项 | 内容 |
|---|---|
| 新迁移 | `0002_messages` |
| down_revision | `9bdda43b6634` |
| 内容 | 新建 `messages` 表（列、CHECK、FK、4 个索引） |
| 执行 | 已在 Linux VM PostgreSQL 16 上 `upgrade head` 成功 |
| 历史迁移 | 未修改已应用的历史迁移 |

## 4. 数据库实际 Schema（VM 实测）

`messages`（9 列）：

| 列 | 类型 | NULL |
|---|---|---|
| id | uuid | NO (PK) |
| conversation_id | uuid | NO (FK conversations.id, CASCADE) |
| user_id | uuid | NO (FK users.id, CASCADE) |
| role | varchar(20) | NO（CHECK user/assistant/system） |
| content | text | NO |
| content_type | varchar(20) | NO，默认 text（CHECK text/markdown） |
| token_count | integer | YES |
| metadata | jsonb | YES |
| created_at | timestamptz | NO |

索引：`messages_pkey`、`idx_messages_conversation_id`、`idx_messages_conversation_created`、`idx_messages_conversation_created_id`（稳定分页：conversation_id, created_at, id）、`idx_messages_user_id`。
约束：`ck_messages_role`、`ck_messages_content_type`、两个外键、主键。

`conversations`：复核为完整结构（10 列），无需扩展迁移。`tasks`：复核完整（20 列，含 conversation_id、config、version、idempotency_key）。

## 5. Conversation API 验收

| 项 | 结果 |
|---|---|
| `GET /api/v1/conversations` 认证 | 未认证 401；已认证 200 |
| 列表仅返回本人会话 | 通过（用户 B 列表 total=0） |
| 按 updated_at 倒序 | 通过（写消息后该会话置顶） |
| 分页 | 通过（page/page_size，total/total_pages 正确） |
| `POST /api/v1/conversations` | 201，默认标题“新对话”，自定义标题去除首尾空白 |
| `GET /api/v1/conversations/{id}` | 200；他人会话 404；不存在 404 |
| 标题管理 | 创建时设置；首条消息自动生成标题（无新增 PATCH 接口，符合 API.md） |
| updated_at 维护 | 写入消息后同步更新，与 `last_message_at` 一致 |

## 6. Message API 验收

| 项 | 结果 |
|---|---|
| `GET /api/v1/conversations/{id}/messages` | 200，统一信封与分页字段 |
| 持久化 | 真实写入 PostgreSQL（integration 断言 DB 行） |
| 用户隔离 | 他人会话 404；消息查询同时附带 user_id 条件 |
| 角色/内容类型 | CHECK 约束 + 服务层校验 |
| 排序 | created_at 升序，同刻以 id 升序（稳定） |
| 游标 | `before` 返回更早消息（实测 total=2） |
| 并发写入 | 10 个并发写入：DB 消息数=10，会话 message_count=10，无丢失更新 |
| 会话统计 | message_count / last_message_at / updated_at 同一事务内维护 |
| 内容长度 | >32000 拒绝（42201）；空白拒绝 |
| 写入接口 | **本批次不新增**（API.md 无 POST messages）。消息写入由 `MessageService` 提供，供后续 Agent Runtime 使用，已通过集成测试 |

## 7. Task API 验收

| 项 | 结果 |
|---|---|
| `POST /api/v1/tasks` | 201，status=pending，objective 原文保存 |
| 事务 | 单请求事务，提交由 Session 依赖统一完成 |
| 不虚构执行 | 创建后 `execution_runs` 计数=0（API 与集成测试均断言） |
| 关联会话 | 本人会话可关联；他人会话 404 |
| 参数校验 | 空白/超长 objective → 422；非法会话 → 404 |
| `GET /api/v1/tasks` | 仅本人；status 过滤；分页；created_at 倒序 |
| `GET /api/v1/tasks/{id}` | 200；他人 404；不存在 404 |
| `POST /api/v1/tasks/{id}/cancel` | pending→cancelled 200，写 completed_at；重复取消 409/40902；他人取消 404 |
| 非法状态转换 | 已 completed 的任务取消 → InvalidStateError（集成测试） |
| 并发取消 | 两个并发请求恰好一个成功、一个 409（数据库条件更新串行化） |
| 幂等创建 | `Idempotency-Key` 顺序/并发均返回同一任务 id，仅一条记录 |
| 执行中上限 | 按 running/waiting_approval 计数，当前无运行任务故不触发；上限 3，超限 429/42902 |

## 8. 用户隔离测试

| 场景 | 结果 |
|---|---|
| A 读取 B 会话详情 | 404 / 40401 |
| A 读取 B 会话消息 | 404 / 40401 |
| A 查看 B 任务 | 404 / 40401 |
| A 取消 B 任务 | 404 / 40401（B 任务仍为 pending） |
| A 用 B 会话创建任务 | 404 / 40401 |
| 不存在的资源 | 404 / 40401 |
| 越权实现方式 | Repository 查询内嵌 `user_id` 条件；消息查询同时限定 conversation_id + user_id；不依赖 UUID 难以猜测 |

> 说明：跨用户访问统一返回 404（而非 403），避免泄露资源是否存在；API.md 同时允许 403/404。

## 9. PostgreSQL 集成测试（真实 PG 16）

| 文件 | 用例数 | 结果 |
|---|---|---|
| tests/integration/test_conversations_db.py | 6 | 通过 |
| tests/integration/test_messages_db.py | 6 | 通过 |
| tests/integration/test_tasks_db.py | 12 | 通过 |

覆盖：创建/列表/详情、分页、排序、更新时间、自动标题、跨用户拒绝、无效会话、并发消息写入、任务创建/查询/取消/非法转换/并发取消/幂等并发。

## 10. Batch 01 回归结果

未修改 Batch 01 行为；完整套件回归：

```
uv run pytest -q
79 passed in ~31s
```

Batch 01 原 41 项（JWT、Refresh、token_version、租约、fencing、乐观锁、事件序号）全部保留并通过；Batch 02 新增 38 项。

## 11. Ruff / mypy / pytest

| 检查 | 命令 | 结果 |
|---|---|---|
| Ruff lint | `uv run ruff check .` | All checks passed |
| Ruff format | `uv run ruff format --check .` | 67 files already formatted |
| mypy | `uv run mypy app` | Success: no issues found in 46 source files |
| pytest | `uv run pytest -q` | 79 passed, 0 failed |
| 前端类型 | `npm run type-check` | 通过 |
| 前端构建 | `npm run build` | 通过 |

## 12. OpenAPI 接口清单

```
POST      /api/v1/auth/login
POST      /api/v1/auth/logout
POST      /api/v1/auth/refresh
POST      /api/v1/auth/register
GET,POST  /api/v1/conversations
GET       /api/v1/conversations/{conversation_id}
GET       /api/v1/conversations/{conversation_id}/messages
GET,POST  /api/v1/tasks
GET       /api/v1/tasks/{task_id}
POST      /api/v1/tasks/{task_id}/cancel
GET       /health/live
GET       /health/ready
```

与 API.md 第三章、第四章完全对应；未新增冲突接口。

### 真实 VM 端到端冒烟

在 Linux VM PostgreSQL/Redis 上启动 Uvicorn 实测：健康检查 `postgres/redis ok`；会话创建/列表/详情；跨用户详情 404；消息写入后自动标题与计数；消息跨用户 404；任务创建 pending、列表、详情、跨用户 404、取消 200、重复取消 409/40902。冒烟数据已清理。

## 13. 剩余问题

| 编号 | 问题 | 说明/建议 |
|---|---|---|
| R-01 | Task 级事件未写入 `task_events` | **设计冲突已分析**：现有 `task_events.sequence_number` 为 Run 级（NOT NULL，UNIQUE(run_id, sequence_number)），Task 级事件（run_id NULL）没有合法序号空间。为避免混用序号，本批次不写事件。建议后续新增 ADR：为 task 级事件引入 `tasks.last_event_sequence` + 部分唯一索引，或独立 activity 表 |
| R-02 | 消息写入无 HTTP 接口 | API.md 未定义 POST messages；本批次以 Service 层提供写入能力，待 Agent Runtime 使用。若产品需要人工发消息，应先在 API.md 定义接口 |
| R-03 | 会话数量上限（100）错误码 | REQUIREMENTS 要求上限；实现返回 409/40901，但 API.md 创建会话章节未列出该状态码。建议 API.md 补充 |
| R-04 | 附件仅保存引用 | `attachment_ids` 暂存于 task.config，附件实体表未落地（后续文件批次） |
| R-05 | 会话无更新/删除接口 | API.md 未定义；本批次未实现，标题管理限于创建时指定与首条消息自动生成 |
| R-06 | 任务 running 状态不可达 | 无 Agent Runtime，属预期；执行中并发上限当前恒不触发 |
| R-07 | `before` 游标与 page 并存语义 | 当前实现为“先按 before 过滤再分页”；大数据量下建议改为纯游标分页并更新 API.md |

## 14. 下一批次建议

1. **Phase 01 Batch 03**：实现执行域只读 API（runs/events）前置设计，或先落地任务事件方案（R-01）并补充 ADR。
2. 补充会话更新接口（标题重命名）到 API.md 后再实现，避免接口漂移。
3. 文件/附件实体（artifacts）与消息关联，使 `attachment_ids` 可校验。
4. 引入任务事件与 SSE 事件通道时，必须保持 Run 级序号语义不变。
5. 为业务 API 增加限流与审计日志（当前仅认证接口限流）。

---

**结论**：Batch 02 目标全部完成并通过真实 PostgreSQL 16 集成验证；未实现任何 Agent Runtime 能力；未修改 VM 基础设施与其他项目资源。本批次停止，不进入 Phase 02。