# Phase 02 · Batch 04-D-0-R — 文档治理只读审查报告

| 项目 | 内容 |
|---|---|
| 批次 | Phase 02 · Batch 04-D-0-R |
| 阶段 | 文档治理只读审查 |
| 日期 | 2026-11-30 |
| 最终状态 | **READ-ONLY COMPLETE — 等待用户批准 04-D-0-W** |
| Git 基线 | `main` / `61ce6c2dc0bc5a842defebef3a701b492683eb79` |
| 写入范围 | 仅新增本报告；未修改任何既有文件 |
| 禁止项 | 未执行 Git 写操作；未启动/停止服务；未连接业务数据库；未调用真实 Qwen；未读取 `backend/.env` |

> 本报告只记录问题与建议，不实施修改。所有行号以当前 HEAD 文件为准。

---

## A. Git 基线与交付状态

### A.1 基线核对

| 检查项 | 实际结果 | 与预期 |
|---|---|---|
| 分支 | `main` | 一致 |
| HEAD | `61ce6c2dc0bc5a842defebef3a701b492683eb79` | 一致 |
| origin/main | 与 HEAD 一致 | 已同步 |
| 工作区 | clean，无暂存、无未暂存、无未跟踪文件（本报告生成前） | 一致 |
| 04-C-3 提交 | HEAD `61ce6c2`，父提交 `4e5c7e8`，61 文件 `+6463 / -235` | 已提交 |
| 04-C-3 架构审查 | `docs/PHASE_02_BATCH_04C3_ARCH_REVIEW.md` 已入库；结论 **APPROVED** | 已归档 |
| Git tag | 无 | — |
| 人工归档标记 | 仓库内无独立验收签名或 tag；以用户本轮确认为准 | 见 B 节 |
| `backend/.env` | 存在，被 `.gitignore:25` 忽略，未跟踪；本会话未读取、未修改 | 符合约束 |

### A.2 04-C-3 架构审查修复是否已提交

HEAD 中可确认 6 个 P1 修复标记：

| 编号 | HEAD 中的修复标记 | 位置 |
|---|---|---|
| P1-1 手动重试旧连接 | `retryNow` 先提升代际并 `abort()`；`onFrame` 校验代际 | `frontend/src/stores/runStream.ts:446`, `:658-659` |
| P1-2 心跳重置预算 | `STABLE_CONNECTION_MS = 10_000`；仅业务事件或稳定 ≥10s 重置 | `runStream.ts:62`, `:453` |
| P1-3 单一飞行锁卡死 | `openTask/refresh` 无条件释放 `refreshing/syncing/pendingSync` | `frontend/src/stores/taskDetail.ts:177-178`, `:403-405` |
| P1-4 终态同步失败 | `finalSync()` 返回确认结果；失败进入 `unavailable` 并有界恢复 | `runStream.ts:380-412` |
| P1-5 审批缓存跨账号 | 请求代际、加载前清空、Token 清空即 `reset()` | `frontend/src/stores/approvals.ts:295`, `:314-318` |
| P1-6 `token_expired` 无界刷新 | `tokenExpiredRefreshes > 2` 后进入 `auth_expired` | `runStream.ts:465-466` |

> HEAD 提交信息未单独写明“架构审查修复”，但内容已包含。历史审查基线 `4e5c7e8` 是审查时点，不是当前基线。

---

## B. 已确认的 04-C-3 正式验收状态

用户本轮指令明确：

> 04-C-3 人工验收通过，正式归档。

据此，本报告将 04-C-3 的**治理状态**记录为：

| 项 | 结论 |
|---|---|
| 人工视觉/交互验收 | **通过（用户 2026-11-30 确认）** |
| 架构审查 | **APPROVED（2026-11-29，HEAD 已包含修复）** |
| 正式归档 | **已确认（用户 2026-11-30 确认）** |
| 当前文档同步状态 | **尚未同步**：AGENTS、04-C-3 报告、FRONTEND_DESIGN 仍写“等待验收” |
| 独立安全事件 | 历史 Qwen API Key 会话暴露事件**继续未关闭**，不得宣称已轮换 |

仓库内没有独立的验收签名、release tag 或归档 commit；本结论来自用户本轮明确指令，不来自 Git 证据。04-D-0-W 应把该确认写入 AGENTS 与 04-C-3 报告，但不能据此推断其他历史批次也已验收。

---

## C. 每份文档的问题、行号与建议

### C.1 AGENTS.md

| 编号 | 行号 | 问题 | 建议修改 | 风险 |
|---|---|---|---|---|
| A-01 | `AGENTS.md:59-60` | 仍称基线为 `4e5c7e8`，并称 04-C-3 “尚未提交” | 改为 `main / 61ce6c2...`，工作区 clean；04-C-3 已提交 | 高：后续代理会按错误基线开工 |
| A-02 | `AGENTS.md:11` | 前端交接仍指向 `PHASE_02_BATCH_04C1_REPORT.md` | 改为 04-C-3 报告 + 架构审查；可保留 04-C-1 作为历史 | 中：交接入口过期 |
| A-03 | `AGENTS.md:61-63` | 04-C-3 仍写“已交付，等待人工验收”；04-A 写“已完成”，与 04-A 报告 `PARTIAL` 不一致；04-C-1.1 写“已验收并提交”，与其报告“DELIVERED，未 CLOSED”不一致 | 04-C-3 改为“2026-11-30 用户验收通过并正式归档”；04-A/04-C-1.1 保留事实并标注“历史状态待核实”，不得擅自改 CLOSED | 高：伪造验收记录风险 |
| A-04 | `AGENTS.md:42` | “TaskDetail/SSE/审批页面等待明确指令”已过期；这些页面已在 04-C-2/04-C-3 交付 | 改为“04-D 各阶段不得自行进入；04-D-0/1 需逐阶段批准” | 中：会误导后续代理重复等待 |
| A-05 | `AGENTS.md:57` | 状态日期仍为 2026-11-29 | 改为 2026-11-30 | 低 |
| A-06 | `AGENTS.md:118-119` | 仍写“Batch 04-D 尚未开始；必须等待人工验收 04-C-3” | 改为“04-D-0-R 已完成；等待批准 04-D-0-W；04-D-1 及其后逐阶段批准” | 高：当前阶段入口错误 |
| A-07 | `AGENTS.md:57-121` | 缺少 04-D 执行顺序、真实 Qwen 预算冻结、审批验收路径决策、FakeProvider/真实 Qwen 隔离的 04-D 约束 | 新增 04-D 小节：阶段顺序、预算（单任务 6 次/20k Token；整批 30 次/60k Token）、真实 Qwen 仅在 04-D-3 单独授权、04-D-1/2 全 FakeProvider | 中：后续执行可能越级或超预算 |
| A-08 | `AGENTS.md:70-117` | 04-C-3 语义与门禁齐全，但缺少当前 Runtime/Recovery/Approval/SSE 的简明架构事实与“生产 Registry 无审批工具”这一关键限制 | 增加“当前架构事实”小节，明确 Dispatcher/Recovery/租约/fencing、SSE 数据库轮询、生产仅 calculator/current_time、审批工具仅测试装配 | 中：04-D 规划会误判审批可验收性 |
| A-09 | `AGENTS.md:23-29` | 硬性约束本身正确，应保留；不要在治理更新中弱化 Semaphore 非全局、at-least-once、安全边界 | 保留原文；新增内容不得与之冲突 | 高：冻结约束被稀释 |

### C.2 README.md

| 编号 | 行号 | 问题 | 建议修改 | 风险 |
|---|---|---|---|---|
| R-01 | `README.md:7-33` | 仍停留在 Phase 02 Batch 02；称“本批次不包含 SSE、前端、Agent Graph、Coordinator、审批”等，与当前实现相反；称任务创建后仍 pending、不自动执行 | 重写“当前阶段/已交付能力/未实现能力”；明确 Runtime 开启时会自动调度执行 | 高：项目入口严重误导 |
| R-02 | `README.md:35-50` | 文档链接只到 Batch 01/02，缺少 03-A~D、04-A~C-3、架构审查、04-D 报告 | 增加完整文档索引，或链接到 `docs/` 目录与最新报告 | 中：交接入口不完整 |
| R-03 | `README.md:87-92` | 架构边界仍写“LangGraph（后续阶段）”“本批次只完成 Provider 抽象与适配骨架” | 改为当前事实：LangGraph Runtime、Dispatcher、Recovery、Checkpoint、SSE、审批已实现；单实例/进程内 Semaphore 不变 | 高：对外架构描述过期 |
| R-04 | `README.md:94-124` | 真实千问章节只描述 Batch 02 的 `verify_qwen_tool_calling.py`，未说明当前 Runtime 全链路验收、04-D 预算和显式授权边界 | 增加当前真实 Qwen 验收事实（2130/679/2809，2 次调用/1 次工具）、FakeProvider 独立证据、04-D 预算与“仅 04-D-3 授权后调用” | 中：可能误以为日常测试会调用真实模型 |
| R-05 | `README.md:126-133` | 测试章节只有后端 pytest，缺少前端门禁与 E2E；未说明隔离端口与 FakeProvider | 增加 `npm ci/type-check/lint/format:check/test/build/test:e2e`，说明 8100/8101/5273/5274 与 pgserver | 中：新成员无法复现门禁 |
| R-06 | `README.md:59` vs `:106`, `:111` | 快速开始复制到根 `.env`，后文却写 `backend/.env`；两种路径在当前 Settings 下都可能生效，但文档不一致 | 统一为 `backend/.env`（与 04-C-2/04-C-3 验收一致），或明确两者加载顺序 | 低：配置位置混淆 |
| R-07 | `README.md` 全文 | 未写 04-D 当前阶段与治理边界 | 增加“04-D 逐阶段执行、04-D-0/1 不调用真实 Qwen” | 低 |

### C.3 docs/API.md

| 编号 | 行号 | 问题 | 建议修改 | 风险 |
|---|---|---|---|---|
| P-01 | `docs/API.md:774-811`, `:1347` | 将 `GET /api/v1/runs/{id}/events` 描述为有效接口并列入汇总；实际路由不存在 | 明确标注“规划中/未实现”，并从“接口汇总”移除或标注；保留历史说明 | 高：客户端会按不存在的接口开发 |
| P-02 | `docs/API.md:1220-1328`, `:1356-1358` | `/files`、`/artifacts/{id}`、`/artifacts/{id}/download` 均未实现，但作为正式接口文档化并列入汇总 | 整节标注“规划中/未实现”，或移到附录“未来接口”；不要删除历史设计 | 高：误导文件能力已存在 |
| P-03 | `docs/API.md:883-920` | 用“先订阅内存 Queue、再补历史、再切实时”描述 SSE；实际是 PostgreSQL `task_events` 轮询，无进程内队列/订阅 | 用数据库轮询重写：`sequence_number > cursor` → 投影白名单 → SSE 帧；删除 Queue 伪代码或标注“已废弃设计” | 高：与实现和同文档 `:938` 自相矛盾 |
| P-04 | `docs/API.md:837-873` | SSE 示例与事件表字段过期：`task_started` 实际含 `run_id/started_at`，`task_completed` 实际含 `usage`（无 `artifacts`），`step_completed` 实际无 `result`，`tool_call_started` 实际无 `params`；`heartbeat` 实际是注释帧，不是 event | 用 `backend/app/schemas/event.py` 的字段模型更新示例/表；明确 heartbeat 为 `: heartbeat` 注释 | 高：客户端按错误载荷解析 |
| P-05 | `docs/API.md:923-924` | 写“同一 Run 内连续且唯一”“事件 ID 序号连续”；公开流经白名单过滤后 ID 有正常缺口 | 改为“数据库序号单调递增；公开流允许缺口；客户端只按递增去重，不得要求连续” | 高：与 AGENTS/FRONTEND_DESIGN 冲突 |
| P-06 | `docs/API.md:946` | 写“单实例进程内通知仅用于缩短等待时间”；实际 SSE 只轮询数据库，无进程内通知 | 删除该句，或改为“实现不依赖进程内通知；数据库是唯一可靠来源” | 中：与 `:938` 矛盾 |
| P-07 | `docs/API.md:540`, `:542-543` | 文档称 `attachment_ids` 为附件、`config.max_tokens/max_time_seconds` 为执行预算；实际 `attachment_ids` 只存入 `config`，无附件实体；执行预算取服务端 Settings，不取任务 config | 标注当前行为：附件仅保留引用、尚未落实体；任务 config 不覆盖执行预算 | 中：用户会误以为可控制预算/附件 |
| P-08 | `docs/API.md:603`, `:637` | 示例把 `Task.total_tokens` 写成 5000；实际创建后不更新，前端也不展示 | 示例改为 0，并注明“任务级 Token 汇总当前不更新；真实用量看 Run.token_usage” | 中：与 FRONTEND_DESIGN 的契约事实冲突 |
| P-09 | `docs/API.md:678` | 取消任务列出 403“无权操作”；实际跨用户资源统一 404，避免泄露存在性 | 改为 404（跨用户/不存在），保留 409 状态冲突 | 低：权限语义不一致 |
| P-10 | `docs/API.md:86` | 列出 50302“模型 Provider 未配置/不可用”；代码中无对应 `AppError` 公开错误码，Provider 异常主要进入执行失败/内部诊断 | 标注为规划错误码，或与真实执行失败映射统一 | 低：错误码表存在空项 |
| P-11 | `docs/API.md:5-8` | 版本仍为 v1.4.0，修订记录止于 Batch 04-A；未记录 04-B SSE 实现、04-C-3 审批/SSE 客户端契约 | 增加 v1.5.0 修订记录，说明 04-B/04-C-3 校准；保持实际契约 | 中：文档版本不可信 |
| P-12 | `docs/API.md:1099-1112` | 审批示例使用 `calculator` + `risk_level=medium`；生产 `calculator` 为 low risk、无需审批 | 改用通用示例或明确“测试审批工具仅存在于隔离 E2E 装配” | 中：误导审批可触发条件 |

### C.4 docs/ARCHITECTURE.md

| 编号 | 行号 | 问题 | 建议修改 | 风险 |
|---|---|---|---|---|
| AR-01 | `docs/ARCHITECTURE.md:1104-1147` | 5.9 仍描述“写入 task_events → 推送到 SSE 连接管理器 → 广播”；实际是服务端轮询 PostgreSQL，无广播 | 重写为：`task_events` append-only → `SSEStreamService` 按游标轮询 → HTTP SSE 帧 → 前端 Fetch/ReadableStream；明确无进程内广播、无跨实例广播 | 高：架构图与实现相反 |
| AR-02 | `docs/ARCHITECTURE.md:1007-1062` | 5.7 只描述“应用启动恢复检查”；实际 `RecoveryService` 启动后每 15s 周期扫描，并处理 orphan pending、租约过期、WAITING_APPROVAL 决策 | 改为“启动 + 周期恢复”；补充三类 Run、租约接管、审批决策、孤儿 pending；说明恢复不写假失败 | 中：遗漏实际 Recovery 语义 |
| AR-03 | `docs/ARCHITECTURE.md:433-455` | 3.5 恢复流程图只扫描 RUNNING，且把恢复后失败直接 MarkFailed；与 5.7 三状态覆盖不一致 | 更新流程图覆盖 PENDING/RUNNING/WAITING_APPROVAL；标注 Checkpoint/租约/审批决策 | 中：图与文字不一致 |
| AR-04 | `docs/ARCHITECTURE.md:756`, `:900`, `:907` | 写“并发控制只由 Semaphore 负责”“全局最大并发任务数”；实际用户级准入由 PostgreSQL 用户行锁 + 活动计数，Semaphore 只限本进程槽位 | 改为“本进程执行槽位由 Semaphore 控制；用户级并发由数据库行锁准入；Semaphore 不是跨进程全局控制” | 高：违反 AGENTS 硬性约束的表述风险 |
| AR-05 | `docs/ARCHITECTURE.md:781-784` | 示例代码用 `semaphore.locked()` “超限拒绝”，与 Dispatcher 先等槽位再领取、以及数据库准入不一致；注释称“接口示意”但仍易误读 | 删除该拒绝分支或标注“伪代码，真实实现见 coordinator/repository” | 中：开发者可能照抄错误并发逻辑 |
| AR-06 | `docs/ARCHITECTURE.md:1330`, `:1355` | Batch 02/04-C-1 历史补充仍写“本批次未实现 SSE/恢复扫描”“SSE 仅预留类型”；当前已实现 04-B/04-C-3，但文档无对应实现补充 | 增加“Batch 04-B/04-C-3 实现校准”小节；保留历史批次文字并明确“仅代表当时批次” | 中：读者可能误以为 SSE 未实现 |
| AR-07 | `docs/ARCHITECTURE.md:5-8` | 版本 v1.4.0，修订记录止于 04-C-1；未记录 04-B SSE、04-C-2/04-C-3 前端与审批实现 | 增加修订记录与实现补充 | 中：版本与当前实现不匹配 |
| AR-08 | `docs/ARCHITECTURE.md:43`, `:106-111` | 将 Milvus、文件存储、长期记忆列为基础设施技术栈，但当前完全未接入 | 标注“目标架构/未实现”，避免与 README 的当前能力混淆 | 低：设计文档可保留目标，但需状态标注 |

### C.5 docs/DEVELOPMENT.md

| 编号 | 行号 | 问题 | 建议修改 | 风险 |
|---|---|---|---|---|
| D-01 | `docs/DEVELOPMENT.md:17-210` | Monorepo 目录树严重过期：`app/config.py`（实际 `core/config.py`）、`dependencies.py`（实际 `api/deps.py`）、`files.py`/`schemas/file.py`/`services/file.py` 不存在、`models/execution.py`/`tool.py`/`event.py`/`memory.py`/`artifact.py` 不存在、`agent/memory/`/`storage/`/`utils/` 不存在、`alembic/`（实际 `migrations/`）、`tests/agent/`（实际无此目录）、`CLAUDE.md`（实际只有 AGENTS.md）、deploy 的 Dockerfile/nginx 不存在、前端 views/stores/lib 列表不完整 | 用当前实际结构重写目录树；列出现有 models/services/agent 文件；删除不存在目录；补充 `frontend/src/lib/sse`、`stores/runStream` 等 | 高：开发者按错误目录工作 |
| D-02 | `docs/DEVELOPMENT.md:438-480` | Settings 示例过期：`env_file=".env"`（实际 `(".env","../.env")`）、`qwen_api_key: str`（实际 `SecretStr`）、无 Runtime/Recovery/SSE/Approval/预算字段、含不存在的 `storage_base_path/max_file_size` | 按 `backend/app/core/config.py` 更新示例；不在文档写真实 Key | 中：配置理解错误 |
| D-03 | `docs/DEVELOPMENT.md:1258-1269` | E2E 说明更新到 04-C-3，但未包含 04-D 阶段规划、预算冻结、审批验收路径、04-D 截图目录 | 增加 04-D-1~04-D-5 规划；明确 04-D-1/2 全 FakeProvider、真实 Qwen 仅 04-D-3 单独授权；预算上限 | 中：04-D 执行缺少规范 |
| D-04 | `docs/DEVELOPMENT.md:1278` | 截图目录只列 `04-c-1/04-c-2/04-c-3`；04-D 若沿用会覆盖历史截图 | 增加 `docs/screenshots/04-d/04-d-1/` 等独立目录；明确禁止覆盖旧批次 | 中：历史验收证据被覆盖 |
| D-05 | `docs/DEVELOPMENT.md:1443` | 后端测试命令写 `pytest`；项目规范/门禁使用 `uv run pytest -q` | 统一为 `uv run pytest -q`；保留 Ruff/mypy 命令 | 低：环境不一致 |
| D-06 | `docs/DEVELOPMENT.md:916` | 写 Vue Router 4.6；`package.json` 为 `^4.5.0`，锁文件可能更高 | 以 `package-lock.json` 实际锁定版本为准 | 低 |
| D-07 | `docs/DEVELOPMENT.md` 全文 | 未明确 04-D 文档治理与功能开发边界（04-D-0 只改文档；04-D-1 只改测试） | 增加阶段边界与允许文件白名单 | 中：范围蔓延 |

### C.6 docs/FRONTEND_DESIGN.md

| 编号 | 行号 | 问题 | 建议修改 | 风险 |
|---|---|---|---|---|
| F-01 | `docs/FRONTEND_DESIGN.md:36` | 写“Batch 04-D 需等待明确指令”；用户已下达 04-D 执行指令并进入 04-D-0-R | 改为“04-D 已获指令；04-D-0 文档治理进行中；功能开发逐阶段批准” | 中：与当前阶段冲突 |
| F-02 | `docs/FRONTEND_DESIGN.md:643-645` | 写“04-C-3 已交付，等待验收；未获指令不得进入 04-D”；04-D 仍未开始 | 改为“04-C-3 已由用户 2026-11-30 验收并归档；04-D-0 进行中”；保留 04-D 范围描述 | 中：交接入口过期 |
| F-03 | `docs/FRONTEND_DESIGN.md:6` | 文档状态仍是“04-C-3 基线”，未记录 04-C-3 正式验收 | 可加“04-C-3 已验收；04-D 增量见 AGENTS” | 低 |
| F-04 | `docs/FRONTEND_DESIGN.md` 全文 | 技术内容与 HEAD 基本一致；主要问题是治理状态，不是架构描述 | 仅改状态行；不重写技术章节 | 低 |
| F-05 | 文件白名单 | 该文件不在 04-D-0-W 允许修改列表 | 需用户批准扩展白名单，或仅在 AGENTS/04-C-3 报告中记录验收，接受该文件短暂过期 | 中：不扩展则文档仍冲突 |

### C.7 docs/DECISIONS.md

| 编号 | 行号 | 问题 | 建议修改 | 风险 |
|---|---|---|---|---|
| DEC-01 | `docs/DECISIONS.md:459` | ADR-008 风险缓解列有“HttpOnly Cookie”；ADR-014 `:855` 又明确“不实现 HttpOnly Cookie” | **不修改冻结决策**；这是风险缓解示例与后续决策的差异，不是当前实现冲突 | 低：冻结文档，改动风险高 |
| DEC-02 | `docs/DECISIONS.md:860-861` | ADR-014 后续演进仍写“Batch 04-C-2 增加 TaskDetail/SSE”，现已完成 | 不修改；历史演进记录，不是当前契约 | 低 |
| DEC-03 | 全文 | 未发现需要新增 ADR 的 04-D 文档治理变更 | 04-D-0 不新增/修改 ADR；若未来引入生产审批工具，另行提出 ADR/变更申请 | 中：不得夹带架构决策 |

### C.8 docs/PHASE_02_BATCH_04C3_REPORT.md

| 编号 | 行号 | 问题 | 建议修改 | 风险 |
|---|---|---|---|---|
| C3R-01 | `docs/PHASE_02_BATCH_04C3_REPORT.md:8` | 最终状态仍为 `DELIVERED — 等待用户人工验收、架构审查与手动归档` | 记录为 `CLOSED / ARCHIVED — 用户 2026-11-30 确认人工验收通过并正式归档`；保留原 DELIVERED 为历史过程 | 中：不得改写历史证据 |
| C3R-02 | `:9` | 写“Batch 04-D 未开始；不得进入” | 可保留历史时点，或加注“2026-11-30 用户已批准进入 04-D-0-R” | 低 |
| C3R-03 | `:492-498` | 结论段仍写“等待用户人工验收、架构审查与手动归档；未进入 04-D” | **追加**“正式验收记录”章节；不要改写原结论与测试数字 | 中：改写会破坏审计链 |
| C3R-04 | `:14-26` | Git 基线记录为开工时 `4e5c7e8`、结束未提交；这是历史事实，不是当前状态 | 保留；如需说明最终提交，追加“后续由用户提交为 `61ce6c2`” | 低 |
| C3R-05 | `:104-107` | 240/60/300 与 2130/679/2809 的独立证据链说明正确 | 保留，不得合并 | 低 |

### C.9 docs/PHASE_02_BATCH_04C3_ARCH_REVIEW.md

| 编号 | 行号 | 问题 | 建议修改 | 风险 |
|---|---|---|---|---|
| C3AR-01 | `:11` | 结论 APPROVED；正确 | 不修改 | 低 |
| C3AR-02 | `:6`, `:20` | 审查基线 `4e5c7e8`；这是审查时点，不是过期错误 | 保留历史 | 低 |
| C3AR-03 | `:295-307` | 结尾仍写“等待用户人工视觉验收与手动归档” | 作为历史审查记录保留；最终验收状态记录在 04-C-3 报告与 AGENTS，不回写审查报告 | 低 |
| C3AR-04 | 文件白名单 | 不在 04-D-0-W 允许列表 | 不建议修改；若必须加一行交叉引用，需单独批准 | 低 |

---

## D. 跨文档冲突汇总

| 冲突 | 文档 A | 文档 B | 实际代码/事实 | 优先级 |
|---|---|---|---|---|
| 04-C-3 验收状态 | AGENTS/04-C-3 报告/FRONTEND_DESIGN 写“等待验收” | 用户本轮确认“验收通过、正式归档” | 用户确认优先；文档待同步 | 高 |
| SSE 架构 | API.md 5.4 队列算法、ARCHITECTURE 5.9 广播 | API.md `:938` 写“不依赖进程内通知/内存队列” | `app/services/sse.py` 从 PostgreSQL 轮询 | 高 |
| SSE 事件 ID 连续性 | API.md `:923-924` 写连续 | AGENTS `:79`、FRONTEND_DESIGN `:432-433` 写不连续正常 | 公开白名单过滤导致缺口 | 高 |
| SSE 载荷 | API.md `:837-873` 旧字段/ heartbeat event | `backend/app/schemas/event.py` 实际字段；heartbeat 为注释 | 以 schema 为准 | 高 |
| 不存在的端点 | API.md `/runs/{id}/events`、文件接口 | 实际路由表、FRONTEND_DESIGN `:450-452` | 未实现 | 高 |
| Semaphore 语义 | ARCHITECTURE `:756`, `:900`, `:907` 写“全局/只由 Semaphore” | AGENTS `:25` 写非跨进程；代码有数据库用户准入 | Semaphore 仅本进程槽位 | 高 |
| 恢复机制 | ARCHITECTURE 3.5/5.7 启动一次性 | `RecoveryService` 周期 15s 扫描 | 启动 + 周期 | 中 |
| 04-A 状态 | AGENTS `:61` 写“已完成” | 04-A 报告 `:13` 写 PARTIAL | 历史状态待核实 | 中 |
| 04-C-1.1 状态 | AGENTS `:62` 写“已验收并提交” | 04-C-1 报告 `:549-550` 写“DELIVERED，未 CLOSED” | 历史状态待核实 | 中 |
| README 当前阶段 | README `:9` 写 Batch 02 | HEAD 已是 04-C-3 | 严重过期 | 高 |

---

## E. 文档验收检查结果（本轮只读）

| 检查 | 命令/方法 | 结果 |
|---|---|---|
| 本地 Markdown 链接 | Python 扫描 `AGENTS.md`、`README.md`、`docs/*.md` 的相对链接 | 12 条，**0 缺失** |
| 链接完整性（内容层面） | 人工核对 | README 链接均有效，但**未覆盖** 03/04 批次报告；AGENTS 使用反引号路径，非 Markdown 链接 |
| Markdown 格式 | 检查项目脚本 | **无 docs Markdown lint/Prettier 脚本**；仅前端 `format:check`。未擅自运行全局格式化 |
| 敏感信息模式 | Python 扫描文档中的 `sk-`、API Key 赋值、Bearer Token 模式 | **0 命中**；未读取 `backend/.env` |
| Git whitespace | `git diff --check` | 退出码 **0** |
| 服务/数据库/Qwen | — | 未启动、未连接、未调用 |
| Git 写操作 | — | 无 add/commit/push/reset/clean/restore/checkout |

> 说明：敏感信息扫描只检查文档文本模式，不能证明历史截图或外部日志无凭据；历史 Qwen API Key 事件仍独立未关闭。

---

## F. 建议修改文件白名单（04-D-0-W）

### F.1 已批准范围

- `AGENTS.md`
- `README.md`
- `docs/API.md`
- `docs/ARCHITECTURE.md`
- `docs/DEVELOPMENT.md`
- `docs/PHASE_02_BATCH_04C3_REPORT.md`（仅追加正式验收状态，不改技术证据）
- 新增 `docs/PHASE_02_BATCH_04D0_REPORT.md`

### F.2 建议扩展批准

| 文件 | 原因 | 建议改动 |
|---|---|---|
| `docs/FRONTEND_DESIGN.md` | `:36` 与 `:643-645` 仍写 04-D 未开始/04-C-3 待验收，与当前指令冲突 | 仅改状态行；不改技术章节 |
| `docs/PHASE_02_BATCH_04C3_ARCH_REVIEW.md` | 结尾仍写等待验收 | **不建议改**；历史审查记录保留，验收状态写入 04-C-3 报告与 AGENTS 即可 |

### F.3 禁止修改

- `docs/DECISIONS.md`（冻结）
- 后端生产代码、公开 API、Schema、Migration、依赖
- 前端生产代码与测试（04-D-0 不涉及）
- 历史截图、`.env`、凭据
- 其他未列出的文档或文件

---

## G. 修改风险与缓解

| 文件 | 风险 | 缓解 |
|---|---|---|
| `AGENTS.md` | 高：它是后续代理的最高优先级项目指令；错误编辑会影响所有后续工作 | 只改状态、交接、04-D 阶段与预算；保留全部硬性约束与冻结决策；修改后逐条对照本报告 |
| `README.md` | 中高：容易把未实现能力写成已完成 | 明确“未实现”清单：Milvus/长期记忆、知识库、文件 API、生产部署、多 Agent/Worker/消息队列；不写演示数据 |
| `docs/API.md` | 高：客户端契约文档；删除接口可能影响引用 | 优先“标注未实现/规划中”，不直接删除历史设计；SSE 以实际 schema 为准；保持错误码与实际 `AppError` 一致 |
| `docs/ARCHITECTURE.md` | 中：冻结架构图与历史批次记录 | 不重写冻结决策；增加“实现校准”章节；修正 5.9/5.7/5.2 的当前实现描述 |
| `docs/DEVELOPMENT.md` | 中：目录树与配置示例改动大，易引入新错误 | 以实际 `app/`、`frontend/src`、`tests/`、`migrations/` 为准逐项核对；命令以 `package.json`/`pyproject.toml` 为准 |
| `docs/PHASE_02_BATCH_04C3_REPORT.md` | 中：历史审计报告 | 只追加验收记录与状态，不改 Z.4 测试数字、结论与证据链 |
| `docs/FRONTEND_DESIGN.md` | 低：若获准，仅状态行 | 不改技术章节与截图证据 |
| 新 `04D0_REPORT.md` | 低：新文件，无生产影响 | 记录变更、门禁、未完成项与风险 |

---

## H. 无法确定的历史验收状态

| 批次 | 报告声明 | 仓库/其他证据 | 本报告结论 |
|---|---|---|---|
| 04-A | `PARTIAL`；凭据暴露，需轮换后归档（`:13`, `:664-674`） | commit `a8353a0` 存在；无轮换证据 | **不能改 CLOSED**；历史状态待核实，凭据事件仍未关闭 |
| 04-B | `CLOSED（04-B 范围内）`；等待手动 Git 归档（`:8`, `:955-961`） | 已提交；无独立归档标记 | 范围内 CLOSED；**归档状态待核实** |
| 04-C-1 | `DELIVERED`，等待界面/交互验收（`:8`） | 已提交；无独立验收记录 | **DELIVERED；验收状态待核实** |
| 04-C-1.1 | `DELIVERED，未 CLOSED`；是否关闭以用户验收为准（`:549-550`） | AGENTS `:62` 称“已验收并提交” | **状态冲突；不得擅自改 CLOSED**，待用户确认 |
| 04-C-2 | `DELIVERED`，等待界面/架构/真实执行验收（`:8`） | 真实 Qwen 验收 PASS；用户本轮只确认 04-C-3 | **DELIVERED；验收状态待核实** |
| 04-C-3 | `DELIVERED`，等待验收/归档 | 用户 2026-11-30 明确确认验收通过并归档 | **CLOSED / ARCHIVED（用户确认）** |
| 04-D | 尚未开始（历史） | 本轮进入 04-D-0-R | **04-D-0-R 完成；04-D-0-W 待批准** |

---

## I. 结论与 04-D-0-W 启动建议

### I.1 结论

1. Git 基线符合预期：`main / 61ce6c2`，工作区 clean，04-C-3 与架构审查均已提交。
2. 04-C-3 已由用户确认人工验收通过并正式归档；当前文档尚未同步，是 04-D-0-W 的首要修正对象。
3. 文档问题集中在：AGENTS/README 状态过期、API/ARCHITECTURE 的 SSE 架构与端点描述过期、DEVELOPMENT 目录树/配置示例过期、FRONTEND_DESIGN 状态过期。
4. 未发现需要修改 `DECISIONS.md` 的理由；冻结决策保持不变。
5. 未发现代码、Schema、Migration、依赖需要在本阶段修改。
6. 建议修改范围可控，但 `FRONTEND_DESIGN.md` 不在当前白名单，需用户决定是否扩展。

### I.2 进入 04-D-0-W 前需要用户确认

- [ ] 批准本报告的问题清单与建议。
- [ ] 是否扩展白名单到 `docs/FRONTEND_DESIGN.md`（仅状态行）。
- [ ] 04-C-3 报告采用“追加验收记录 + 状态更新”，保留原 DELIVERED/技术证据。
- [ ] API.md 的 `/runs/{id}/events` 与文件接口采用“标注未实现/规划中”而非直接删除。
- [ ] 04-D-0-W 不修改 `DECISIONS.md`、生产代码、测试、Migration、依赖或截图。

**本轮只读审查完成，停止并等待用户批准 04-D-0-W。**