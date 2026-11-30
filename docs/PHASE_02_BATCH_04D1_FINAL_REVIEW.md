# Phase 02 · Batch 04-D-1 — 归档前专项复核（Final Targeted Review）

- 日期：2026-11-30
- 范围：04-D-1-W 已交付变更的**只读归档前复核**；不进入 04-D-2，不新增功能。
- 结论：**APPROVED（未 CLOSED）**。复核中发现 CD-01 / CD-04 / CD-06 / CD-07 范围内
  4 处直接遗漏，已按原授权做最小成组修复与回归；修复后未发现 P0/P1 阻塞项。
- 本报告不替代用户人工验收，也不代表 Git 已归档。

---

## A. Git 基线与授权范围

| 项目 | 实际值 |
|---|---|
| 分支 | `main` |
| HEAD | `0971bba85b61a5c6b8a05a2aa746a00142491551` |
| 父提交 | `61ce6c2dc0bc5a842defebef3a701b492683eb79` |
| 工作区 | 31 个已跟踪文件修改 + 5 个未跟踪交付物 |
| 未跟踪 | `docs/PHASE_02_BATCH_04D1_READONLY_REPORT.md`、`docs/PHASE_02_BATCH_04D1_REPORT.md`、`docs/screenshots/04-d/`、`frontend/tests/e2e/screenshot.ts`、`frontend/tests/unit/e2e-resource-ownership.spec.ts` |
| Git 写操作 | 无（本次复核未 commit / branch / reset / push） |

授权范围核对：

- 生产代码仅限 04-D-1-W 已批准的 CD-01 至 CD-08 相关文件（后端创建准入 2 个文件、
  前端 8 个 Store/Transport/View 文件）；本次复核仅在这些文件内做最小补丁。
- 未修改 `docs/DECISIONS.md`、公开 API、Schema、Migration、Python/Node 依赖。
- 未读取、修改或输出 `backend/.env` 或任何密钥。
- 未调用真实千问；E2E 显式清除 `TASKFORGE_QWEN_*` 并使用 FakeProvider。
- 未进入 04-D-2，未新增功能、页面或生产审批工具。

本次复核新增的最小修复：

1. `frontend/src/stores/runStream.ts`：旧 `runLoop` 的代际清理不再清空新连接状态。
2. `frontend/src/stores/runStream.ts`：`sessionEpoch` 变化时无条件执行 logout 清理。
3. `frontend/src/lib/sse/transport.ts`：注册 abort 监听后再次检查已取消 signal。
4. `frontend/tests/e2e/screenshot.ts`：截图目录增加 `realpath` / junction 校验。

对应新增测试 4 个（详见 F 节）。

---

## B. CD-01 至 CD-08 专项复核结果

### CD-01 — 异步终态同步的所有权（原 P1）

| 检查点 | 证据 | 结论 |
|---|---|---|
| 终态同步 await 后校验 generation | `runStream.ts:383-410`（`finalSync`） | 通过 |
| 终态完成后校验 Task/Run 身份 | `runStream.ts:419-437`（`finishTerminal`） | 通过 |
| 401 刷新返回后校验代际 | `runStream.ts:369-381` | 通过 |
| 旧流程不关闭新连接 | 新增 `does not let a stale terminal sync close a newly selected run` | 通过 |
| 旧 `runLoop` 不得清空新 controller / `openedAt` | `runStream.ts:582-594`；新增 `does not let a stale loop clear the new connection controller` | **复核中发现遗漏，已修复** |
| 旧流程不得释放新单一飞行锁 | `taskDetail.ts` 使用 `syncToken`，只有最新同步释放 `syncing`；`runStream.stopInternal` 只 abort 自身 controller | 通过 |

修复说明：旧 `runLoop` 的 `finally` 原无条件执行 `controller = null; openedAt = null`。
当切换发生在旧连接 abort 之后、新 `runLoop` 已同步安装新 controller 之前，旧循环的
迟到 `finally` 会让新连接失去可中止引用，直到下一帧/75s 空闲超时才关闭。现仅在
`gen === generation` 且 `controller === currentController` 时清理；`openedAt` 也只由
当前代际清空。回归用例在未修复代码上失败、修复后通过（已人工验证）。

### CD-02 — Run 选择回退（原 P2）

| 检查点 | 证据 | 结论 |
|---|---|---|
| 用户选择优先 | `taskDetail.ts:102,346-401,403-408,452-458,589-593` `selectionRevision` | 通过 |
| 迟到 refresh 只更新列表 | `loadRuns` 在 `selectionAtStart !== selectionRevision` 时返回 | 通过 |
| URL 指定 Run 归属校验 | `loadRun` 校验 `task_id`，不静默回退 | 通过 |
| 终态 Run / 缺失 Run | `selectRun` 同样提升代际；404 保留错误而非跳转 | 通过 |
| 回归 | `keeps a user selection that lands while an older refresh is still loading` | 通过 |

### CD-03 — 终态 Run 视图残留（原 P2）

| 检查点 | 证据 | 结论 |
|---|---|---|
| 终态 Run 不建 SSE | `TaskDetailView.vue:104-106` → `showTerminalRun` | 通过 |
| 清除可见事件 / Last-Event 展示 | `runStream.ts:643-672,693-701` | 通过 |
| 按 Run 游标隔离保留 | `stopInternal('switch', false)` 保留 `cursors`，仅清可见缓存 | 通过 |
| 新连接不携带旧游标 | `start()` 从当前 Run 的 `cursors` 恢复；新增用例断言 `lastEventId=null` | 通过 |
| 回归 | `clears visible events and cursor when selecting a terminal run` | 通过 |

### CD-04 — SSE 首字节 / 读空闲超时（原 P2）

| 检查点 | 证据 | 结论 |
|---|---|---|
| 首字节 20s | `transport.ts:13,120-155`；headers 未返回同样受计时 | 通过 |
| 读空闲 75s | `transport.ts:14,200-247`；任何字节（含心跳）重置 | 通过 |
| 服务端心跳 30s | `backend/app/core/config.py:114-119`，75s 为 2.5 倍窗口 | 通过 |
| 定时器清理 | 内外 `finally` 均 `clearTimer()`；只绑定自身 controller | 通过 |
| 超时复用有界重连 | `SseTimeoutError` 落入 `runLoop` 通用退避；不推进游标、不标记任务失败 | 通过 |
| 旧定时器不中止新连接 | 每次 `consumeSseStream` 独立 controller；新增用例 | 通过 |
| 外部 signal 竞态 | 监听注册后再次检查 `aborted`；新增用例 | **复核中发现遗漏，已修复** |
| 后台节流 | 隐藏页面 `paused`，可见后新代际重连；不并发双循环 | 通过 |
| ping/pong 预算 | 心跳不重置重连预算；稳定 ≥10s 才重置 | 通过 |
| 回归 | 5 个 transport 用例 | 通过 |

> 这些用例是**受控 ReadableStream + 假时钟**的确定性单元测试，不是真实网卡/防火墙
> 半开注入。生产默认阈值不为测试修改。

### CD-05 — 用户并发限制配置（原 P2）

| 检查点 | 证据 | 结论 |
|---|---|---|
| 创建准入读取 Settings | `backend/app/services/task.py:43-56,74`；`api/tasks.py:28-30` | 通过 |
| 默认值仍为 3 | `backend/app/core/config.py:64` | 通过 |
| 用户行锁 + 原子准入不变 | `create()` 先 `lock_user`，再 `count_executing`；未改 Dispatcher/Recovery 准入 | 通过 |
| 计数语义 | `repositories/task.py:16,144-154`：`running` + `waiting_approval`；`pending` 不计入 | 与原实现一致，本轮未改 |
| 错误码 / API / Schema | `TaskConcurrencyLimitError` 未变；无新增字段/迁移 | 通过 |
| 回归 | 3 个 DB 用例：limit=2 拒绝、limit=5 可达、跨用户隔离 | 通过 |

说明：冻结合同只写“活动 Run/Task 计数”，未要求创建准入计入 `pending`。本轮统一的是
配置来源，不改变既有状态集合；`pending` 任务不占创建额度这一语义保持原样，记录为
待 04-D-2/后续确认的产品语义（非本轮回归）。

### CD-06 — 跨账号用户作用域缓存（原 P2→P1）

| 检查点 | 证据 | 结论 |
|---|---|---|
| `sessionEpoch` 登录/退出递增 | `auth.ts:15,25-42` | 通过 |
| 普通 Token 刷新不递增 | `applyTokens` 不修改 epoch；`auth-store.spec.ts` 用例 | 通过 |
| TaskList | `taskList.ts:124-143`：清 items/total 标志，`requestId += 1` | 通过 |
| Dashboard | `dashboard.ts:199-219`：清 summary/recent/focus，停止轮询 | 通过 |
| TaskDetail | `taskDetail.ts:794-809`：停止轮询、abortAll、clearAll（generation+1） | 通过 |
| Approvals | `approvals.ts:294-326`：清列表/详情/任务审批，三个请求计数递增 | 通过 |
| RunStream | `runStream.ts:782-791`：无条件 logout 清理任务/Run 身份、事件、游标 | **复核中补强** |
| 迟到旧响应不写回 | 各 Store 请求代际守卫；`task-list-store.spec.ts` 两个用例 | 通过 |
| 新账号失败不显示旧数据 | 清理发生在登录成功前（epoch 变化），失败仅显示错误态 | 通过 |
| 主题保留 | 仅 `taskforge.theme`；`theme` Store 不监听 epoch | 通过 |
| 其他用户作用域缓存 | `health` Store 仅为服务健康状态，不含用户数据；无其他 Pinia 用户缓存 | 通过 |
| 真实浏览器 | `switching accounts never shows the previous account private tasks` | 通过（最终干净运行） |

补强说明：原 `runStream` 的 `sessionEpoch` 监听只在 `active || status !== 'idle'` 时
清理。用户手动停止后状态为 `idle`，此时退出登录会留下旧 Task/Run 身份与按 Run 游标。
现改为 epoch 变化即执行 logout 清理，并新增用例覆盖。

### CD-07 — 截图写入边界（原 P2）

| 检查点 | 证据 | 结论 |
|---|---|---|
| 历史截图只读 | `screenshot.ts:52-85` 拒绝 `docs/screenshots/04-c-*` | 通过 |
| 普通运行隔离 | 默认 `frontend/test-results/screenshots/<E2E_RUN_ID>` | 通过 |
| 正式验收显式路径 | 仅 `docs/screenshots/04-d/**` 或 test-results | 通过 |
| 路径穿越 | 文件名限定 `[A-Za-z0-9._-]+.png`；目录必须在仓库内 | 通过 |
| symlink/junction | 最近存在祖先取 `realpath`，重定向到仓库外或 04-C 即拒绝 | **复核中发现遗漏，已修复** |
| 并发运行独立 | 默认目录带唯一 run id；新增用例 A/B 不同 | 通过 |
| 回归 | 10 个截图/资源归属用例；33 个历史文件逐文件哈希一致 | 通过 |

### CD-08 — 临时资源运行归属（原 P2）

| 检查点 | 证据 | 结论 |
|---|---|---|
| 唯一 run id | `playwright.config.ts:12-14` 生成 `run-<ts>-<uuid12>`，传给 4 个 webServer | 通过 |
| 目录与 manifest 绑定 | `run_backend.py:181-198,211-217`；`runtime_app.py:321-350` | 通过 |
| 启动失败本地清理 | 两个启动器的 `finally` 删除自身目录/db-url/manifest | 通过 |
| 只清理本 run | `cleanup.ts:118-161` 只读本 run 的 main/runtime manifest | 通过 |
| manifest 归属校验 | `run_id` / `role` / `data_dir` 必须匹配 | 通过 |
| 目录所有权 | 前缀 `tf_e2e_pg_<runid>_` + 非 symlink + realpath 位于 tmp | 通过 |
| 无批量删除 | 无目录扫描、无前缀批删、无进程名 kill；`pg_ctl -D <exact>` | 通过 |
| 缺失/损坏 manifest | 缺失 no-op；格式/归属错误只记录错误，不扩大范围 | 通过 |
| 幂等 | 重复清理返回空结果；新增用例 | 通过 |
| 不删除历史残留 | `tf_pg_bbf0qdov`（pytest 侧）保持原状 | 通过 |

---

## C. 测试资源所有权与安全复核

- 运行身份：`E2E_RUN_ID` 由 Playwright 配置生成（时间戳 + 12 位 UUID），Python 启动器
  与前端截图辅助都只接受 `[A-Za-z0-9._-]{1,80}`；缺失/非法直接失败，不进入清理。
- 清单：先写 `.json.tmp` 再原子 `replace`；PG 启动前写入，进程启动后补 PID；硬杀场景
  由 global teardown 读取清单精确清理。
- 目录：`mkdtemp(prefix="tf_e2e_pg_<runid>_")`；清理要求 basename 前缀匹配、`lstat`
  非符号链接、`realpath` 位于系统临时目录内。不同 run id 的目录天然不同。
- 进程：仅对清单中的精确 `data_dir` 执行 `pg_ctl -D <dir> stop`；不扫描进程表、不按
  名称结束进程，因此不会误停其他 run 或用户服务。
- 失败语义：停止/删除失败只写入 `errors` 并保留现场，不扩大到其他路径；缺失 manifest
  视为无资源可清理（no-op），绝不按前缀扫描。
- 截图：默认目录含 run id；正式目录显式白名单；历史 04-C 词法 + realpath 双重拒绝；
  junction 用例验证重定向到仓库外会被拒绝。
- 已知边界（不阻塞）：
  1. `isOwnedDataDir` 使用 `startsWith` 前缀；若另一 run 的 id 以本 run id + `_` 开头，
     且伪造了本 run 的 manifest，理论上可命中。manifest 是本机测试产物，不属于远程
     攻击面；run id 含 12 位随机 UUID，实际碰撞概率可忽略。
  2. `db_url_file` 的删除范围仅限 manifestRoot 内的词法路径；`rmSync` 对符号链接删除
     链接本身而非目标。未做 realpath，但影响范围被 test-results 限制。
  3. 硬杀 Playwright 时若 teardown 也未执行，仍可能留下本 run 目录；这是进程被强杀的
     固有限制，不属于“清理扩大范围”。
- 实测：最终多轮 E2E 后 `%TEMP%/tf_e2e_pg_*` 无残留；`frontend/test-results` 下无
  manifest / db-url 残留；历史 `tf_pg_bbf0qdov` 未删除。

---

## D. 用户会话隔离复核

- 清理触发：`login()` / `register` 后 `setSession`，`logout` / 刷新失败 / 手动 `clear`
  递增 `sessionEpoch`；`applyTokens`（普通 access/refresh 轮换）不递增。
- 五个用户作用域 Store 全部监听 epoch：TaskList、Dashboard、TaskDetail、Approvals、
  RunStream。清理内容包括列表/汇总/详情/Run/步骤/工具/审批/实时事件/按 Run 游标，
  并递增请求代际或 abort 在途请求。
- 旧请求迟到：TaskList/Dashboard 使用 `requestId`，TaskDetail 使用 `generation` +
  `syncToken` + `runGeneration`，Approvals 使用三个请求计数器，RunStream 使用连接
  `generation`；迟到结果不得写入新会话。
- SSE：登出 abort 当前连接并清空任务/Run 身份与游标；`accessToken` 清空监听保留为
  第二道保险。手动停止后登出的场景已补强。
- 审批：登出清空列表/详情/任务审批与提交中状态；旧决策迟到响应在缓存已清空后不会
  生成旧账号数据。
- 非用户作用域：Health Store 只保存服务健康状态；Theme Store 只持久化
  `taskforge.theme`，不随账号清理。未发现其他用户数据缓存。
- 真实浏览器证据：账号 A 登录并加载任务 → 退出 → B 登录（列表请求人为延迟 700ms）
  → B 列表返回前不显示 A 的任务 → 最终显示 B 的空态。

---

## E. 既有测试覆盖完整性

| 套件 | 04-C-3 基线 | 04-D-1 当前 | 变化 |
|---|---|---|---|
| 后端 pytest | 652 passed | 656 passed | +4（CD-05 ×3、local cancel ×1） |
| 前端 Vitest | 32 files / 220 passed | 33 files / 244 passed | +1 file / +24 用例 |
| Playwright | 30 passed | 31 passed | +1 真实浏览器跨账号用例 |

- 未删除、未跳过、未使用 `.only`；diff 中无删除既有 `it/test/expect/assert` 的痕迹。
- 新增 24 个 Vitest 用例分布：run-stream 4（CD-01 ×2、CD-03、CD-06）、
  sse-transport 5（CD-04）、task-detail 1（CD-02）、task-list 2、dashboard 1、
  auth 1（CD-06）、e2e-resource-ownership 10（CD-07/CD-08）。
- 新增 4 个后端用例均使用真实 PostgreSQL 与真实 Service/Repository；不是 mock 数据库。
- 新增 1 个 Playwright 用例运行真实隔离后端、真实登录/退出与真实 HTTP 延迟，不是
  组件级模拟。
- F1–F8 矩阵的层级区分保持：单元（受控流/假时钟）、DB 集成（真实 pgserver）、HTTP
  （ASGI/真实 uvicorn）、浏览器（Playwright）。受控 ReadableStream 超时用例明确标注为
  单元级，不宣称为真实网络故障注入。
- Redis 夹具：`run_backend.py` / `runtime_app.py` 内的进程内 RESP 服务器只处理
  PING 及连接握手类命令（AUTH/CLIENT/SELECT/SET 返回 `+OK`），不实现数据结构与
  持久化；Redis 不参与执行权/并发判定。文档与报告不得把它描述为真实 Redis。
- 数据库隔离：pytest 使用会话级 pgserver 临时实例并执行真实 Alembic；E2E 每个
  run 使用独立临时实例；未连接业务数据库。
- 千问隔离：E2E 环境显式设置 `TASKFORGE_QWEN_ENABLED=false` 并清除所有
  `TASKFORGE_QWEN_*` 继承变量；未调用真实 Qwen。

---

## F. 本次实际修复与回归结果

### F.1 复核中修复的 4 处直接遗漏

| 编号 | 问题 | 修复 | 回归测试 |
|---|---|---|---|
| FR-01 | 旧 `runLoop` 迟到 `finally` 清空新 controller / `openedAt` | 仅当前代际且 controller 属于本循环时清理 | `does not let a stale loop clear the new connection controller`（未修复时失败） |
| FR-02 | 已 abort 的 signal 在预检查后、监听注册前漏过 | 注册后再次检查 `signal.aborted` | `rejects before opening a fetch` |
| FR-03 | 手动停止后登出未清空 Task/Run 身份与按 Run 游标 | `sessionEpoch` 变化无条件 logout 清理 | `drops stream identity on logout even after a manual stop` |
| FR-04 | 截图目录仅词法校验，可被 junction/symlink 绕过 | 最近存在祖先 `realpath` 校验（仓库内且非 04-C） | `refuses a junction that redirects an allowed directory outside the repo`（无权限环境跳过） |

以上均属 CD-01/CD-04/CD-06/CD-07 的直接遗漏，未新增公开 API、Schema、Migration、
依赖或冻结决策变更。

### F.2 最终门禁（2026-11-30，工作区未提交）

| 命令 | 结果 |
|---|---|
| `uv run pytest -q` | **656 passed, 2 warnings**，exit 0，215s |
| `uv run ruff check .` | All checks passed |
| `uv run ruff format --check .` | 200 files already formatted |
| `uv run mypy app` | 123 source files，no issues |
| `uv lock --check` | 102 packages |
| `uv run alembic heads` | `0003_runtime_domain (head)` |
| `npm run type-check` | 通过 |
| `npm run lint` | 通过（`--max-warnings 0`） |
| `npm run format:check` | 通过 |
| `npm run test` | **33 files / 244 passed** |
| `npm run build` | 通过；bundle 无 Element Plus / Mock |
| `npm run test:e2e` | **31 passed**（主套件 27 + Runtime 4） |
| 历史截图 33 文件 | 逐文件 SHA-256 与 `historical-sha256.json` 全部一致 |

补充说明：

- pytest 汇总后的 pgserver `ValueError: I/O operation on closed file` 仍是既有日志
  噪音，进程退出码 0，未掩盖断言失败。
- 复核过程中曾出现两次全量 E2E 瞬时失败（跨账号用例、cancelled 流水线快照）。两次都发生在
  与 pytest / Vitest / build 并发运行或 E2E 期间修改前端源码的时段；cancelled 失败现场为
  登录页，Vite HMR 整页重载会按设计清空内存 Token。停止并发负载与源码修改后，最终
  **串行干净运行 31/31 通过，exit 0**。结论：这是测试执行纪律/资源竞争问题，不是产品
  缺陷；后续运行 E2E 不得同时执行重负载命令或修改 `src/`。
- 正式截图（29 PNG）产生于 04-D-1-W 门禁运行；本次 4 处修复均不改变渲染路径/文案，
  未重新截图以避免破坏既有证据链。历史 04-C 截图未触碰。

---

## G. 残余风险与 04-D-2 交接

以下均不阻塞本批复核结论，需在 04-D-2 或后续批次处理：

1. **F2 HTTP + 真实 Runtime 的 running 取消浏览器 E2E**：现有 DB 集成覆盖取消/审批/
   终局竞争，但没有 HTTP 端点触发运行中取消的浏览器场景。
2. **F4 pytest 级 HTTP 429/503/403**：SSE 配额/停机/锁定账户的 HTTP 状态码仍主要由
   单元/ASGI 覆盖，未新增 pytest 真实 HTTP 断言。
3. **F7 真实网络故障注入**：CD-04 为受控流 + 假时钟；未用真实网卡/防火墙制造半开。
4. **P3 技术债**：CD-09 取消时序注释、CD-10/11 终态 lease 字段、CD-12 logout refresh
   归属、CD-13 run 404 旧数据等按只读报告保留。
5. **`syncLive` 快照非原子**（PR-09）：终态 Task 与旧 Run 的短暂混排仍由既有 E2E 覆盖
   正常路径，未新增生产修复。
6. **Runtime E2E 连接时长**（PR-11）：`runtime_app.py` 的 `sse_max_connection_seconds=6`
   小于客户端稳定窗口 10s；4 个 Runtime 用例通过，但会持续累计重连失败预算。
7. **TaskList.reset 不停止轮询**：reset 递增 requestId 并清数据，轮询器仍运行；不会
   泄露旧账号数据（响应代际被拒），但会多一次新账号请求。
8. **创建准入不计 `pending`**：保持既有 `running + waiting_approval` 语义；若产品要求
   待调度任务也占用户并发额度，需要单独确认，不在本轮改。
9. **pytest 临时集群残留**：`%TEMP%/tf_pg_bbf0qdov` 为既有残留，未删除。
10. **pgserver 关闭日志**：非影响项，见 F.2。
11. **历史 Qwen API Key 会话暴露事件**：继续未关闭，不得宣称已轮换或已关闭。
12. **平台**：仅在 Windows + 从 `frontend` 启动路径验证；跨平台未验证。

04-D-2 交接：进入前需用户单独批准；继续使用 FakeProvider / 真实 Runtime，不调用真实
Qwen；重点为 F2 HTTP running 取消、F4 HTTP 429/503/403、F5 分页/404 清理、F7 真实
网络故障注入；生产 API/Schema/Migration/依赖继续不变。

---

## H. 结论

**APPROVED — 归档前复核通过；未 CLOSED，等待用户人工验收与手动 Git 归档。**

- CD-01 至 CD-08 的交付实现与测试证据成立；复核中发现的 4 处直接遗漏已修复并取得
  回归证据。
- 未发现需要额外授权的公开 API / Schema / Migration / 依赖 / 冻结 ADR 变更。
- 未调用真实 Qwen，未读取 `.env`，未执行 Git 写操作，未进入 04-D-2。
- 残余风险见 G 节，均不构成 04-D-1 归档阻塞。