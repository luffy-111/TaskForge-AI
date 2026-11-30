# Phase 02 · Batch 04-D-0-W — 文档治理交付报告

| 项目 | 内容 |
|---|---|
| 批次 | Phase 02 · Batch 04-D-0-W |
| 阶段 | 文档治理实施 |
| 日期 | 2026-11-30 |
| 最终状态 | **DELIVERED — 等待用户人工验收** |
| 上游报告 | `docs/PHASE_02_BATCH_04D0_READONLY_REPORT.md` |
| Git 基线 | `main` / `61ce6c2dc0bc5a842defebef3a701b492683eb79` |
| Git 写操作 | 无 add / commit / push / reset / clean / restore / checkout |

---

## A. Git 基线

| 检查项 | 结果 |
|---|---|
| 分支 | `main` |
| HEAD | `61ce6c2dc0bc5a842defebef3a701b492683eb79` |
| origin/main | 与 HEAD 一致 |
| 开工工作区 | 仅有上一阶段新增的 `docs/PHASE_02_BATCH_04D0_READONLY_REPORT.md`（未跟踪） |
| 本阶段变更 | 7 个既有文档修改 + 本报告新增；未触碰代码、测试、Migration、依赖、截图 |
| Git 写操作 | 无 |

> 文档修改尚未提交；不得把本报告或工作区变更描述为已产生新提交。

---

## B. 修改文件清单

| 文件 | 变更性质 |
|---|---|
| `AGENTS.md` | 更新基线、04-C-3 验收状态、历史状态口径、架构事实、04-D 路线与预算 |
| `README.md` | 重写为当前真实项目状态、能力、边界、架构、启动/测试/文档入口 |
| `docs/API.md` | v1.5.0；SSE 契约校准；规划接口标注；Task Token/审批示例修正 |
| `docs/ARCHITECTURE.md` | v1.5.0；SSE 轮询、Recovery、Semaphore 语义校准；新增 04-B/04-C-3 补充 |
| `docs/DEVELOPMENT.md` | v1.7.0；目录树与 Settings 说明校准；04-D 规划与截图目录 |
| `docs/FRONTEND_DESIGN.md` | 仅状态行：04-C-3 已验收、04-D 当前阶段 |
| `docs/PHASE_02_BATCH_04C3_REPORT.md` | 状态更新 + 追加 2026-11-30 正式验收记录 |
| `docs/PHASE_02_BATCH_04D0_REPORT.md` | 本报告（新增） |

未修改：`docs/DECISIONS.md`、`docs/PHASE_02_BATCH_04D0_READONLY_REPORT.md`、
后端/前端生产代码、测试、Migration、依赖、`.env`、历史截图。

---

## C. 各文档修复内容

### C.1 AGENTS.md

- 基线改为 `main / 61ce6c2`；明确 04-D-0-W 文档变更尚未提交。
- 04-C-3 改为“用户 2026-11-30 验收通过并正式归档”。
- 04-A、04-C-1.1、04-C-2 的历史状态按各自报告口径保留，并标注“待核实/未在本轮确认”，
  未擅自改为 CLOSED。
- 补充当前架构事实：
  - Dispatcher、数据库租约、`lease_generation` fencing。
  - Recovery 启动 + 15s 周期扫描。
  - SSE 从 PostgreSQL `task_events` 轮询，不使用进程内广播。
  - 进程内 Semaphore 仅本进程槽位；用户级并发由数据库行锁准入。
  - 生产 Tool Registry 仅 `calculator` / `get_current_time`，无审批工具。
- 增加 04-D 执行顺序与真实 Qwen 预算冻结。
- 明确 FakeProvider/真实 Qwen 证据链独立，不得混用。
- 保留历史 Qwen API Key 安全事件为未关闭。

### C.2 README.md

- 当前阶段更新为 04-C-3 已验收、04-D-0 文档治理。
- 新增“已实现能力”与“尚未实现/明确边界”两节，避免把 Milvus、知识库、文件 API、
  多 Agent/Worker/队列、生产部署写成已完成。
- 补充实际架构、Runtime 三道启动门禁、Windows/Linux 启动、前端启动、测试门禁、
  E2E 隔离端口、真实 Qwen opt-in 与预算。
- 文档索引更新到 04-C-2、04-C-3、架构审查、04-D-0 报告。
- 保留 at-least-once、Token 内存、无 HttpOnly Cookie、历史凭据事件等安全边界。

### C.3 docs/API.md

- 版本升为 v1.5.0，增加 04-D-0 契约校准修订记录。
- `GET /runs/{id}/events` 标注“规划中，未实现”，从正式接口汇总移到 8.2。
- 文件接口整节标注“规划中，未实现”，从正式接口汇总移到 8.2。
- SSE 正式端点统一为 `GET /api/v1/runs/{run_id}/stream`。
- 删除内存 Queue/订阅重连算法，改为 PostgreSQL `task_events` 轮询、公开白名单投影、
  `Last-Event-ID` 恢复游标。
- 事件 ID 语义改为“数据库内连续唯一，公开流允许缺口；客户端不得要求连续”。
- 心跳改为 SSE 注释帧 `: heartbeat`，不再列为事件。
- 事件示例与字段表按 `backend/app/schemas/event.py` 更新。
- 修正 `Task.total_tokens` 示例为 0，并注明不更新、真实用量看 Run。
- 修正 `attachment_ids` / `config.max_tokens` / `config.max_time_seconds` 当前行为。
- 取消任务跨用户改为 404。
- 审批示例改用 `example_approval_tool`，并注明生产无审批工具。
- 502/50302 中未实现的 Provider 错误码标注“规划中”。

### C.4 docs/ARCHITECTURE.md

- 版本升为 v1.5.0，增加 04-D-0 校准修订记录。
- 3.5 恢复流程图覆盖 PENDING / RUNNING / WAITING_APPROVAL，不再只扫描 RUNNING。
- 5.2 明确 Semaphore 只限制本进程槽位；删除 `locked()` 超限拒绝伪代码。
- 5.7 改为“Recovery：启动检查与周期扫描”，补充 orphan pending、租约接管、
  审批决策、`expire_due`、每批候选有界、失败不伪造终态。
- 5.9 改为“SSE 事件推送（PostgreSQL 轮询）”，明确数据库为唯一可靠来源、
  无进程内广播/队列、公开白名单、ID 缺口、心跳注释、连接资源上限。
- 8.2/9.3 历史“未实现 SSE”表述增加“仅代表当时批次”的交叉引用。
- 新增第十节“Batch 04-B / 04-C-3 实现补充”：事件、审批/HITL、前端、生产边界。
- 基础设施层的 Milvus、文件存储、长期记忆标注“规划中/未接入”。

### C.5 docs/DEVELOPMENT.md

- 版本升为 v1.7.0。
- 目录树替换为当前实际结构：`core/config.py`、真实 models/services/repositories/
  agent 文件、`migrations/`、`tests/{unit,api,integration,support}`、前端
  stores/lib/sse/views、实际 deploy 结构；删除不存在的 `files.py`、`storage/`、
  `utils/`、`alembic/`、`models/memory.py`、`CLAUDE.md` 等。
- 2.7 配置说明改为实际 `Settings`：`env_file=(".env","../.env")`、`SecretStr`、
  Runtime/Recovery/预算/SSE/Approval/Checkpoint/Qwen 配置组。
- 5.6 E2E 增加 04-D 阶段规划、FakeProvider/真实 Qwen 隔离、预算上限。
- 截图目录增加 `docs/screenshots/04-d/`，明确不得覆盖历史批次。
- 7.5 后端测试命令改为 `uv run pytest -q`。
- Agent Test 示例路径改为实际存在的测试文件参考，并标注为风格示意。

### C.6 docs/FRONTEND_DESIGN.md

仅修改状态行：

- 文档状态：04-C-3 基线（已验收；04-D 增量见 AGENTS）。
- 1.2 明确 04-D 已获指令，功能开发/真实 Qwen 需逐阶段批准。
- 第十三章更新 04-C-3 已归档、04-D 阶段顺序。

未修改视觉设计、主题策略、组件架构、技术栈或技术章节。

### C.7 docs/PHASE_02_BATCH_04C3_REPORT.md

- 顶部状态改为 `CLOSED / ARCHIVED`，注明用户 2026-11-30 验收并归档，保留原 DELIVERED
  状态指向 Z.4。
- 追加 `AA. 正式验收记录（2026-11-30）`：
  - 人工验收通过；验收日期 2026-11-30；正式归档。
  - 架构审查 APPROVED。
  - 归档提交 `61ce6c2`。
  - 本轮无新增技术测试，沿用 220 Vitest / 30 Playwright / 652 pytest 证据。
  - 不推断其他历史批次的归档状态。
- 未修改交付范围、测试数字、技术证据或 Z.4 历史结论。

---

## D. 04-C-3 正式验收记录

| 项目 | 内容 |
|---|---|
| 人工验收 | 通过（用户确认） |
| 验收日期 | 2026-11-30 |
| 正式归档 | 用户已验收并正式归档 |
| 架构审查 | APPROVED（2026-11-29） |
| 归档提交 | `61ce6c2dc0bc5a842defebef3a701b492683eb79` |
| 新增测试 | 无；沿用 2026-11-29 证据 |
| 未关闭安全事件 | 历史 Qwen API Key 会话暴露事件继续未关闭 |

---

## E. API 契约核对结果

| 核对项 | 结果 |
|---|---|
| 正式接口数量 | 文档 8.1 共 **22** 条；实际 `app/api` 共 **24** 个路由（含 `/health/live`、`/health/ready` 两个根路径） |
| 规划接口 | 文档 8.2 共 **4** 条：`/runs/{id}/events` + 3 个文件接口；均标注未实现 |
| SSE 路径 | 文档统一为 `GET /api/v1/runs/{run_id}/stream`；实际路由一致 |
| SSE 事件字段 | 按 `backend/app/schemas/event.py` 更新：task_started、plan_created/updated、step_*、tool_call_*、approval_*、task_completed/failed/cancelled、error |
| Last-Event-ID | 明确为 Run 级恢复游标；公开流允许 ID 缺口 |
| 心跳 | 明确为 `: heartbeat` 注释帧，不携带 id/event/data |
| 内部事件 | 明确白名单过滤；不直接序列化 `task_events.event_data` |
| Task Token | 示例改为 0，注明 `Task.total_tokens` 不更新；真实用量看 Run |
| 审批示例 | 改用 `example_approval_tool`，注明生产无审批工具 |
| 文件/非 SSE 事件接口 | 保留设计说明，但与正式接口分表，不作为当前可调用 API |

---

## F. 架构描述核对结果

| 核对项 | 文档描述 | 实际实现 |
|---|---|---|
| SSE 数据源 | PostgreSQL `task_events` 轮询 | `app/services/sse.py` + `event_query.py` 从 DB 轮询 |
| 进程内广播 | 明确不存在 | 无 Queue/PubSub 事件广播；`SSEConnectionManager` 只管配额/停机 |
| 游标 | `sequence_number > Last-Event-ID` | `runs.py` 校验游标，`SSEStreamService` 按游标读取 |
| 公开事件 | 白名单投影，ID 允许缺口 | `PUBLIC_EVENT_TYPES` + `public_event.py` |
| 并发 | Semaphore 仅本进程槽位；用户级 DB 行锁 | `coordinator.py` + `execution_run.py` |
| 租约/fencing | `execution_owner + lease_generation` | `fencing.py`、`checkpoint.py`、repository fenced 写入 |
| Recovery | 启动 + 15s 周期扫描；三类 Run | `recovery.py::_loop/scan_once` |
| Checkpoint | LangGraph PG Checkpointer + 同事务 fence | `FencedAsyncPostgresSaver` |
| Approval | 决策后 Recovery 恢复；批准不等于执行 | `approval.py` + `recovery.py` + `approval_gate.py` |
| 生产审批工具 | 仅 calculator/current_time，无审批工具 | `build_default_registry()` |

---

## G. 文档质量门禁

| 检查 | 命令/方法 | 结果 |
|---|---|---|
| 本地 Markdown 链接 | Python 扫描 `AGENTS.md`、`README.md`、`docs/*.md` 相对链接 | **15 条，0 缺失** |
| Markdown 格式 | `frontend/node_modules/.bin/prettier --check` | **7 个修改文档与本文档均报告格式差异；未修改的 3 个文档也失败**，说明是项目既有 docs 格式化基线，不是本轮引入。项目没有 docs Markdown 格式脚本；未运行 `--write`，避免重写历史/冻结文档 |
| 敏感信息扫描 | Python 扫描 `sk-`、API Key 赋值、Bearer Token 模式 | **0 命中** |
| Git whitespace | `git diff --check` | 退出码 **0** |
| Git 状态 | `git status --short` | 7 个文档修改 + 2 个未跟踪报告（04-D-0-R、04-D-0-W） |
| Git 差异统计 | `git diff --stat` | 仅白名单文档；无代码/测试/Migration/依赖 |
| 文档与代码交叉核对 | 路由、SSE schema、目录、Settings、Registry | 见 E/F 节 |

> Prettier 对 docs 的失败为既有基线问题。若要把 docs 纳入格式门禁，应单独批准并
> 分批格式化；本轮不扩大范围，不重写 04-C-3 历史报告或冻结文档。

---

## H. 安全检查

- 未修改 `backend/app` 生产代码。
- 未修改 `frontend/src` 生产代码。
- 未修改测试、Migration、依赖。
- 未读取/修改 `.env` 或任何凭据。
- 未访问真实业务数据库。
- 未调用真实 Qwen。
- 未覆盖历史截图。
- 未修改 `docs/DECISIONS.md` 冻结 ADR。
- 未执行 Git 写操作。
- 文档敏感模式扫描 0 命中；未输出任何 Key。
- 历史 Qwen API Key 事件继续未关闭，未宣称已轮换。

---

## I. 未解决事项

1. **Prettier docs 格式基线**：全项目 docs 未按 Prettier 格式化；本轮未扩大范围处理。
2. **历史验收状态**：04-A（PARTIAL）、04-B（范围内 CLOSED/归档待核实）、04-C-1
   （DELIVERED）、04-C-1.1（DELIVERED 未 CLOSED）、04-C-2（DELIVERED）仍需用户最终确认；
   本轮只确认 04-C-3。
3. **生产审批工具缺口**：生产 Registry 无 `requires_approval` 工具；04-D 审批验收路径
   仍需在 FakeProvider/真实 Qwen 测试装配/新增生产工具之间决策。
4. **规划接口**：`/runs/{id}/events` 与文件接口仍保留设计说明，未实现；已明确标注。
5. **历史凭据事件**：仍未关闭。
6. **真实 Qwen**：04-D-3 尚未授权，未调用。
7. **04-D-1**：尚未开始，需单独只读预检与批准。

---

## J. 04-D-1 交接说明

- 下一阶段：**04-D-1-R 确定性基础设施验收只读预检**。
- 04-D-1-R 只读，不修改代码、不新增测试、不启动/停止服务、不调用真实 Qwen。
- 重点范围：用户隔离、任务取消、并发/资源释放、SSE 断线与重连、前后端一致性。
- 复用现有隔离环境：8100/8101/5273/5274、pgserver 临时 PostgreSQL、FakeProvider。
- 04-D-1-W 才允许修改 `backend/tests/**`、`frontend/tests/**`、
  `frontend/playwright.config.ts`（仅必要）、测试夹具、04-D-1 报告与
  `docs/screenshots/04-d/04-d-1/**`。
- 04-D-1/04-D-2 不调用真实 Qwen；04-D-3 需单独授权并遵守预算冻结。
- 生产代码、公开 API、Schema、Migration、依赖与冻结 ADR 继续不变。

---

## K. 结论

**DELIVERED。**

本轮完成 04-D-0-W 文档治理：基线、04-C-3 验收状态、README、API/SSE 契约、架构描述、
开发规范与前端状态均已与当前 HEAD 代码对齐；规划接口已与正式接口分离；04-C-3 正式验收
记录已追加且未改写历史证据。

等待用户人工验收。未进入 04-D-1，未执行 Git 写操作，未修改生产代码/测试/Migration/
依赖/凭据，未调用真实 Qwen。