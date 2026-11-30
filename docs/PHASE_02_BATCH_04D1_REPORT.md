# Phase 02 · Batch 04-D-1-W — 确定性基础设施验收与缺陷修复交付报告

| 项目 | 内容 |
|---|---|
| 批次 | Phase 02 · Batch 04-D-1-W |
| 阶段 | 确定性基础设施验收 + CD-01 至 CD-08 根因修复 |
| 日期 | 2026-11-30 |
| 最终状态 | **DELIVERED — 等待用户人工验收** |
| Git 基线 | `main` / `0971bba85b61a5c6b8a05a2aa746a00142491551` |
| 上游报告 | `docs/PHASE_02_BATCH_04D1_READONLY_REPORT.md`（保留，未修改） |
| Git 写操作 | 无 add / commit / push / reset / clean / restore / checkout |

---

## A. Git 开工基线

| 检查项 | 开工值 | 结果 |
|---|---|---|
| 分支 | `main` | 一致 |
| HEAD | `0971bba85b61a5c6b8a05a2aa746a00142491551` | 未变化 |
| 开工 `git status --short` | 仅 `?? docs/PHASE_02_BATCH_04D1_READONLY_REPORT.md` | 与交接一致 |
| `git diff --stat` / `--cached --stat` | 空 | 无既有变更 |
| `git diff --check` | 退出码 0 | 无 whitespace 错误 |
| 04-D-1-R 报告 | 保留原文，未覆盖 | 符合要求 |

> 本轮没有 Git 写操作；所有变更留在工作区，等待用户人工验收与手动归档。
> 04-D-0 的提交仍为 `0971bba`；04-D-1-W 尚未产生新提交。

---

## B. 实际授权修改范围

本轮按用户 04-D-1-W 指令修复 **CD-01 至 CD-08**，没有扩展到 CD-09 之后的项，也没有修改：

- 公开 API 契约、数据库 Schema、Alembic Migration、生产依赖。
- 冻结 ADR、历史 04-C-1/2/3 验收报告与历史截图。
- `backend/.env` 或任何凭据。
- 真实 Qwen / 真实业务数据库 / 8000/5173 本地服务。

实际修改分为三组：

| 组 | 内容 |
|---|---|
| Group A | E2E 截图隔离、运行归属、临时 PG 清理（CD-07/CD-08） |
| Group B | SSE/REST 终态代际、Run 选择、终态 Run 事件清理、SSE 超时（CD-01–CD-04） |
| Group C | 创建准入配置一致性、跨账号缓存清理（CD-05/CD-06） |

---

## C. Group A — 测试基础设施安全

### C.1 CD-07 历史截图保护

实现：

- 新增 `frontend/tests/e2e/screenshot.ts`：
  - 默认输出 `frontend/test-results/screenshots/<E2E_RUN_ID>/`。
  - 正式验收通过 `E2E_SCREENSHOT_DIR` 显式指定 `docs/screenshots/04-d/04-d-1/`。
  - 路径守卫拒绝 `docs/screenshots/04-c-*` 与仓库外路径；文件名只允许
    `[A-Za-z0-9._-]+.png`，防止路径穿越。
  - 除词法路径外，再对最近存在的祖先目录取 `realpath`：即使允许目录被
    symlink/junction 重定向到仓库外或 04-C 历史目录，也会拒绝。
  - 每次运行的默认目录带 `E2E_RUN_ID`，普通并发运行不共享输出目录。
- 四个 spec（`app.spec.ts`、`task-detail.spec.ts`、`runtime.spec.ts`、
  `runtime-approval.spec.ts`）全部改用该辅助模块，不再硬编码历史目录。
- `playwright.config.ts` 生成并传递 `E2E_RUN_ID` 给四个 webServer。

验证：

- 新增 `frontend/tests/unit/e2e-resource-ownership.spec.ts` 的截图路径用例：
  - 04-c-1/2/3 与 `..` 穿越全部拒绝。
  - 04-d 正式目录与 test-results 默认目录接受。
  - 两个 run id 默认目录不同。
  - 显式历史目录通过 env 注入仍被拒绝。
  - 允许目录被 junction 重定向到仓库外时拒绝（无权限环境跳过）。
- 正式 E2E 运行前后，历史截图 33 个文件 SHA-256 组合值保持一致：
  `13225b106cb61e315a02175a02a45d04db40a1fd225dac5c34800dd7c7e47c90`。
- 正式运行产生 `docs/screenshots/04-d/04-d-1/` 下 29 个 PNG 与
  `historical-sha256.json`；`git status --short docs/screenshots` 只显示该新目录。

### C.2 CD-08 临时数据库运行归属

实现：

- `run_backend.py` / `runtime_app.py` 每次运行要求合法的 `E2E_RUN_ID`
  （`[A-Za-z0-9._-]{1,80}`），临时目录为 `tf_e2e_pg_<run_id>_*`。
- 启动时写入 run manifest：
  `frontend/test-results/e2e-run-<run_id>-main.json` /
  `-runtime.json`，记录 `run_id`、`role`、`data_dir`、`db_url_file`、`backend_pid`。
- `cleanup.ts` 只读取本 run 的两个 manifest：
  - 校验 run id、role、规范化临时目录、目录名前缀、非符号链接。
  - 只对本 run 的 `data_dir` 执行 `pg_ctl -D <exact-dir> stop`，然后删除该目录。
  - 删除本 run 的 DB URL 文件与 manifest。
  - 不扫描临时目录、不按前缀批量删除、不按进程名终止 PostgreSQL/Node/Python。
  - 归属无法确认时只记录错误，不扩大删除范围。
- `global-teardown.ts` 只把 `E2E_RUN_ID` 传入清理函数；没有 run id 时 no-op。
- Python 启动脚本把 `_run_alembic()` 移入 `try/finally`；Alembic 失败会释放已创建的
  PG/Redis/临时目录/manifest。
- `seed_task_states.py` 支持 `E2E_DB_URL_FILE`，读取当前 run 的数据库 URL，不再依赖固定
  `.e2e-db-url`。

验证：

- `e2e-resource-ownership.spec.ts` 9 个用例通过：
  - 两个 run 的资源互不影响。
  - 当前 run 清理后，另一个 run 的目录仍存在。
  - 归属不符的 manifest 被拒绝，不删除外部目录。
  - 重复清理幂等；缺失 manifest no-op。
  - 符号链接/缺失目录不视为本 run 资源。
- 两轮完整 E2E 后，`%TEMP%` 下没有本轮的 `tf_e2e_pg_*` 残留；
  `frontend/test-results/e2e-run-*` 也没有残留 manifest。
- 观察到本轮之前已有的 `tf_pg_bbf0qdov` pytest 临时目录仍存在；它不是本轮 E2E
  资源，未擅自删除，作为残余环境项记录。

---

## D. Group B — SSE / REST 并发一致性

### D.1 CD-01 终态同步异步代际失效

根因：`finishTerminal` / `finalSync` 在 `await taskStore.syncLive()` 后没有校验连接
generation、Task、Run 身份；切换任务/Run 后旧流程仍可写 `active`、`status`、`errorMessage`。

修复：

- `finishTerminal(gen, expectedTaskId, expectedRunId)` 在 `await` 前后校验连接代际与
  Task/Run 身份；失效结果直接丢弃。
- `finalSync` 每次同步前后校验同一身份；旧流程不调用新任务的同步，也不释放新流程的锁。
- `refreshAccessToken(gen)` 在刷新返回后校验代际；旧连接的 401 刷新不能关闭新连接。
- 旧连接的清理只作用于自身；`stopInternal` 仍按代际递增并 abort 自己的 controller。
- `runLoop` 的 `finally` 仅在代际未变化且 controller 仍属于本次循环时清空共享
  controller / `openedAt`；迟到的旧循环不得让新连接失去可中止引用。

新增测试：

- `run-stream-store.spec.ts`：
  - `does not let a stale terminal sync close a newly selected run`
  - Run A 终态同步阻塞 → 切到 Run B → 释放 A → 断言 B 的 controller、状态、游标不受影响。
  - `does not let a stale loop clear the new connection controller`
    Run A 在切换瞬间退出 → 断言 Run B 的 signal 仍可被 `stop()` abort。
- 现有 `keeps bounded REST recovery when the terminal sync cannot confirm yet` 继续通过。

### D.2 CD-02 Run 选择回退

根因：慢 `refresh()` 在 `loadRuns` 返回时无条件设置 `selectedRunId = requestedRunId`，覆盖
用户在请求期间的新选择。

修复：

- 新增 `selectionRevision`。
- `openTask` / `selectRun` 递增选择代际；`refresh` 捕获发起时的 selection revision。
- `loadRuns` 可以更新 Run 列表，但 selection revision 已变化时不得写 `selectedRunId`、
  不得加载旧 Run。
- 用户明确选择仍是视图权威；`openTask` 的默认选择保留原策略。

新增测试：

- `keeps a user selection that lands while an older refresh is still loading`
  - 延迟 `refresh` 的 `listForTask`，期间 `selectRun('run-1')`，释放后断言仍为 `run-1`。

### D.3 CD-03 终态 Run 视图残留

根因：切换到终态 Run 时 `syncStream` 只调用 `stop('unmount')`，不启动新流，也不清理可见
事件；`stopInternal('switch')` 的 `resetCursors=false` 保留了上一 Run 的事件与
`Last-Event-ID` 展示。

修复：

- `stopInternal('switch')` 清空 `recentEvents`、`pendingApprovalId`、`lastEventId`、
  `lastEventName`、`lastEventAt`；按 Run 隔离的 `cursors` 缓存保留。
- 新增 `showTerminalRun({taskId, runId})`：绑定当前终态 Run 上下文、清空可见事件、设为 ended。
- `TaskDetailView.syncStream` 对终态 Task/Run 使用 `showTerminalRun`，而不是仅 stop。
- `start()` 仍从 `cursors` 恢复目标 Run 的游标，不把旧 Run 游标带入新请求。

新增测试：

- `clears visible events and cursor when selecting a terminal run`
  - 活动 Run 接收事件后切到终态 Run，断言事件/游标/审批 id 清空，连接 abort；
  - 再启动新 Run，请求不带旧 Run 的 Last-Event-ID。

### D.4 CD-04 SSE 首字节与读空闲超时

实现：

- `transport.ts` 增加 `connectTimeoutMs`（默认 20s）与 `idleTimeoutMs`（默认 75s）。
- 内部 `AbortController` 合并调用方 signal 与超时；任何 body 字节（含 `: heartbeat`）
  重置 idle 计时。
- 首字节前使用 connect timeout；首字节后使用 idle timeout。
- 超时抛出独立 `SseTimeoutError`，不标记任务失败；由既有 `runLoop` 按网络失败进入有界退避。
- 超时后 `reader.cancel()`、`releaseLock()`、清理定时器；不推进游标。
- 旧连接的 timeout 定时器只绑定自己的 controller，不会中止新连接。
- `addEventListener` 与已 abort 的 signal 之间存在竞态；监听注册后再次检查
  `signal.aborted`，避免已取消的请求一直等到首字节超时。

新增测试（`sse-transport.spec.ts`，5 个）：
- 无 body 字节 → connect timeout。
- 已收到心跳后无数据 → idle timeout。
- 心跳持续到达 → 连接不超时；外部 abort → `SseAbortError`。
- 旧连接超时 → 新连接不受影响。
- 传入已 abort 的 signal → 不发起 fetch，直接拒绝。

> 真实浏览器 E2E 已验证真实 SSE 建连、`connection_expired`、`Last-Event-ID` 重连和终态；
> 半开/首字节超时采用受控流 + 假时钟的确定性单元测试，没有为了测试修改生产默认阈值。

---

## E. Group C — 用户隔离与配置一致性

### E.1 CD-05 用户并发限制硬编码

确认：

- `TaskService` 原使用 `MAX_EXECUTING_TASKS = 3`。
- `Settings.max_user_concurrent` 已存在且默认 3，Dispatcher/Recovery 的 DB 原子准入使用它。
- 两者表达同一业务限制；统一使用 Settings，保留默认 3、错误码、用户行锁和数据库原子准入。

修复：

- `TaskService(session, user_id, settings=None)` 使用 `settings.max_user_concurrent`；
  未传 Settings 的旧测试路径保留历史默认 3。
- `POST /api/v1/tasks` 传入应用 `Settings`。
- 不新增环境变量，不改公开 API、Schema 或 Migration。

新增测试（`test_tasks_db.py`）：
- `test_create_admission_uses_configured_user_limit`（limit=2，第 3 个被拒绝）。
- `test_create_admission_can_be_raised_above_three`（limit=5，第 5 个可创建）。
- `test_create_admission_is_per_user`（不同用户互不影响）。

### E.2 CD-06 跨账号缓存残留

修复：

- Auth Store 新增 `sessionEpoch`：登录 `setSession`、退出/失效 `clear` 递增；
  普通 access/refresh token 轮换不递增。
- TaskList、Dashboard、TaskDetail、Approvals、RunStream 监听 `sessionEpoch`：
  - 清理 items/summary/focus/审批列表/任务详情/实时事件等用户作用域数据。
  - 递增请求代际，旧请求返回不得写回新会话。
  - 停止旧轮询/连接；保留主题等非用户敏感配置。
- 原有 accessToken 清空监听保留，形成双保险。

新增测试：
- `task-list-store.spec.ts`：
  - 会话变化清空 items/total/hasLoaded；
  - 旧会话迟到响应不写回。
- `dashboard-store.spec.ts`：会话变化清空 summary/recent/focus/initialized。
- `auth-store.spec.ts`：登录/退出改变 sessionEpoch，普通 refresh 不改变。
- Playwright `app.spec.ts`：
  - `switching accounts never shows the previous account private tasks`
  - A 登录并加载任务 → 退出 → 延迟 B 的列表请求 → 登录 B → B 请求返回前不显示 A 的任务；
    最终显示 B 的空态。真实浏览器、真实隔离后端。

---

## F. CD-01 至 CD-08 逐项结果

| ID | 原级别 | 根因/修复 | 回归证据 | 结果 |
|---|---|---|---|---|
| CD-01 | P1 | 终态同步 await 后缺少 generation/Task/Run 复核；旧 runLoop 的 finally 无条件清空共享 controller | `run-stream-store.spec.ts` 新旧 Run 终态同步与迟到循环用例 | 已修复 |
| CD-02 | P2 | 慢 refresh 覆盖用户 Run 选择 | `task-detail-store.spec.ts` 延迟 refresh + selectRun 用例 | 已修复 |
| CD-03 | P2 | 终态 Run 切换保留上一 Run 事件/游标展示 | `run-stream-store.spec.ts` 终态 Run 清空用例 | 已修复 |
| CD-04 | P2 | 客户端无首字节/读空闲超时 | `sse-transport.spec.ts` 5 个超时/心跳/隔离用例 | 已修复 |
| CD-05 | P2 | 创建准入硬编码 3 | `test_tasks_db.py` 3 个配置/用户隔离用例 | 已修复 |
| CD-06 | P2→P1 | 登录/退出未清理用户作用域 Store | 前端 Store 用例 + 真实浏览器跨账号用例 | 已修复 |
| CD-07 | P2 | E2E 覆盖历史 04-C 截图 | 10 个截图/资源归属用例；33 文件哈希不变 | 已修复 |
| CD-08 | P2 | 按全局前缀清理临时 PG，无运行归属 | 9 个资源所有权用例；两轮 E2E 无残留 | 已修复 |

---

## G. F1–F8 动态验收矩阵

> 结果来自本轮实际执行；未执行项明确标注。所有“通过”均指本轮命令退出码 0 或断言通过。

| 面 | 场景 | 证据 | 结果 |
|---|---|---|---|
| F1 | 未认证/无效 token 拒绝 | `test_auth_api.py`、`test_tasks_api.py`、`test_sse_api.py` | 通过 |
| F1 | Task/Conversation/Message/Run/Step/Tool/Approval 跨用户隔离 | 后端 API + DB 集成测试 | 通过 |
| F1 | 跨用户 404（浏览器） | `task-detail.spec.ts` | 通过 |
| F1 | Token 只存内存、主题唯一持久化 | `auth-store.spec.ts`、`app.spec.ts` | 通过 |
| F1 | 账号 A→退出→账号 B 不显示 A 私有任务 | 新增 Playwright 用例 | 通过 |
| F1 | JWT 刷新/退出/版本失效 | `test_auth_api.py`、`test_refresh_flow.py`、`test_security.py` | 通过 |
| F2 | pending 取消/重复取消 409 | `test_tasks_api.py`、`test_tasks_db.py` | 通过 |
| F2 | running/waiting_approval 取消、审批/工具/终局竞争 | `test_approval_recovery_finalization_db.py`、`test_coordinator_db.py` | 通过（DB 集成） |
| F2 | 本地 coordinator 取消分支 | 新增 `test_cancel_invokes_local_coordinator_when_present` | 通过 |
| F2 | 前端取消确认、409 不伪装 | `task-detail-view.spec.ts`、`task-detail-store.spec.ts`、E2E | 通过 |
| F3 | 用户行锁原子准入、并发 claim、饱和隔离 | `test_coordinator_db.py` | 通过 |
| F3 | 进程槽位/失败释放/停机预算 | `test_coordinator_db.py` | 通过 |
| F3 | Recovery 槽位/租约/并发 | `test_coordinator_db.py`、`test_approval_recovery_finalization_db.py` | 通过 |
| F3 | lease/fencing/Checkpoint | `test_lease.py`、`test_checkpoint.py` | 通过 |
| F3 | `max_user_concurrent` 创建准入 | 新增 3 个 DB 用例 | 通过 |
| F3 | SSE 每用户配额/释放 | `test_sse_connection_manager.py`、`test_sse_api.py` | 通过（pytest HTTP 429 仍未单测，见 P） |
| F4 | 真实 SSE 建连/历史重放/Last-Event-ID | `test_sse_streaming_db.py`、Runtime E2E | 通过 |
| F4 | connection_expired / server_shutdown / token_expired | ASGI + 真实 HTTP shutdown + Runtime E2E | 通过 |
| F4 | 心跳、重复事件、ID 缺口、损坏事件 | `test_sse_streaming_db.py`、`test_public_event.py` | 通过 |
| F4 | 前端 401/403/404/400、退避、去重 | `run-stream-store.spec.ts`、`sse-transport.spec.ts` | 通过 |
| F4 | 首字节/读空闲超时、半开控制流 | 新增 5 个 transport 用例 | 通过（受控流，非真实网络注入） |
| F4 | 终态 REST 确认、旧终态不关闭新连接 | `run-stream-store.spec.ts` 新增用例 + Runtime E2E | 通过 |
| F5 | 最新 Run/多 Run/历史 Run 选择 | `run-selection.spec.ts`、`task-detail-store.spec.ts`、E2E | 通过 |
| F5 | Token 只来自选中 Run，null≠0 | `token-usage-card.spec.ts`、`task-detail-view.spec.ts`、E2E | 通过 |
| F5 | 最终回答只来自 completed Task，结构化回退 | `final-answer.spec.ts`、组件测试、E2E | 通过 |
| F5 | SSE 实体通过 REST 合并，无伪造 | `run-stream-store.spec.ts`、Runtime E2E | 通过 |
| F5 | 分页合并、迟到响应、404 清理 | `task-detail-store.spec.ts`（分页/迟到）；404 清理仍为残余 P3 | 部分（见 P） |
| F6 | 临时 PG / FakeProvider / 测试审批工具 | `run_backend.py`、`runtime_app.py`、E2E | 通过 |
| F6 | 运行归属/并发资源隔离 | 新增 9 个资源所有权用例 | 通过 |
| F6 | 历史截图不变 | 33 文件哈希前后一致 | 通过 |
| F6 | E2E 后无临时集群残留 | `%TEMP%` 只读核对 | 通过（本轮资源） |
| F7 | 半开/无首字节/读空闲超时 | 受控流 + 假时钟 4 个用例 | 通过（单元级） |
| F8 | 终态同步跨代际隔离 | 新增 Run 切换用例 | 通过 |
| F8 | refresh/selectRun 不回退 | 新增延迟 refresh 用例 | 通过 |
| F8 | 终态 Run 事件清理 | 新增终态 Run 用例 | 通过 |
| F8 | 跨账号缓存隔离 | Store 用例 + 真实浏览器 | 通过 |

---

## H. PostgreSQL / Checkpoint 集成验收

| 命令 | 结果 |
|---|---|
| `uv run pytest -q` | **656 passed, 2 warnings**, exit 0，约 210s |
| 真实数据库 | 会话级 pgserver 临时 PostgreSQL，真实 Alembic `upgrade head` |
| Checkpoint | `test_checkpoint.py` 使用真实 LangGraph PostgreSQL Checkpointer 与 fencing |
| 租约/围栏 | `test_lease.py`、`test_coordinator_db.py`、`test_event_sequence.py` |
| 取消/审批/终局 | `test_approval_recovery_finalization_db.py` |
| SSE DB 流 | `test_sse_streaming_db.py`、`test_sse_shutdown_http.py` |

说明：

- 2 个 warning 来自 `websockets.legacy`/`uvicorn` 的第三方弃用提示，不影响结果。
- pytest 结束后 pgserver 清理日志出现一次
  `ValueError: I/O operation on closed file`（`pgserver/postgres_server.py`），发生在
  pytest 汇总之后，进程退出码仍为 0；属于既有测试基础设施日志问题，未掩盖测试失败。
- 本轮没有新增 Migration；Alembic head 仍为 `0003_runtime_domain`。

---

## I. 真实 HTTP / Browser E2E 验收

| 命令 | 结果 |
|---|---|
| `npm run test:e2e -- --project=chromium` | **27 passed**（含新增跨账号隔离用例） |
| `npm run test:e2e -- --project=runtime` | **4 passed**（FakeProvider + 真实 Runtime/审批链） |

环境：

- 主套件 8100/5273；Runtime 套件 8101/5274。
- 真实 pgserver PostgreSQL、真实 Alembic、真实 FastAPI；Runtime 套件真实 Checkpoint、
  LangGraph、ApprovalService、RecoveryService；仅外部模型替换为 `RuntimeFakeProvider`。
- `test_approval_tool` 只在隔离装配注册；生产 Registry 未变。
- 未调用真实 Qwen；未触碰 8000/5173。

正式截图：

- `E2E_SCREENSHOT_DIR=../docs/screenshots/04-d/04-d-1`
- 生成 29 个 PNG，全部位于 04-d/04-d-1；没有写入 04-c-1/2/3。

---

## J. 前端完整回归

| 命令 | 结果 |
|---|---|
| `npm run type-check` | 通过，0 错误 |
| `npm run lint` | 通过，0 warning（`--max-warnings 0`） |
| `npm run format:check` | 通过，所有匹配文件符合 Prettier |
| `npm run test` | **33 files / 244 passed** |
| `npm run build` | 通过；生产 bundle 生成成功 |
| bundle 扫描 | `dist` 无 Element Plus / ElementPlus / Mock 命中 |

新增/修改的前端测试：

- `run-stream-store.spec.ts`：+3（CD-01 终态同步/迟到循环、CD-03 终态 Run 清理）。
- `sse-transport.spec.ts`：+5（CD-04 首字节/空闲超时、心跳、新旧连接隔离、已取消 signal）。
- `task-detail-store.spec.ts`：+1（CD-02）。
- `task-list-store.spec.ts`：+2、`dashboard-store.spec.ts`：+1、`auth-store.spec.ts`：+1
  （CD-06）。
- `e2e-resource-ownership.spec.ts`：+10（CD-07 截图边界含 junction、CD-08 资源归属）。
- `app.spec.ts`：+1 真实浏览器跨账号用例。

---

## K. 后端完整回归

| 命令 | 结果 |
|---|---|
| `uv run pytest -q` | **656 passed**（历史 652 + 新增 4） |
| `uv run ruff check app tests migrations scripts` | 通过 |
| `uv run ruff format --check app tests migrations scripts` | 200 files already formatted |
| `uv run mypy app` | 123 source files，无问题 |
| `uv lock --check` | 102 packages，通过 |
| `uv run alembic heads` | `0003_runtime_domain` |

新增后端测试：

- `test_tasks_db.py`：3 个 `max_user_concurrent` 创建准入用例。
- `test_tasks_api.py`：1 个 `cancel_local` 调用用例。

未修改：Alembic Migration、数据库 Schema、生产依赖、公开 API。

---

## L. 测试环境隔离与清理证据

- 每次 Playwright 运行由配置生成唯一 `E2E_RUN_ID`，并传给 Python webServer。
- 两个 Python 启动器在创建临时目录后立即写 manifest；正常退出删除 manifest 与目录。
- `cleanup.ts` 只读取本 run 的 manifest；没有目录扫描/前缀批量删除。
- 单元验证覆盖：
  - 两个 run 的资源隔离；
  - 清理 A 不影响 B；
  - 归属不符的 manifest 拒绝删除；
  - 重复清理幂等；
  - 缺失 manifest no-op；
  - 符号链接/缺失目录拒绝。
- 两轮完整 E2E 后：
  - `%TEMP%/tf_e2e_pg_*` 无本轮残留；
  - `frontend/test-results/e2e-run-*` 无残留；
  - `docs/screenshots/04-c-*` 哈希不变。
- 仍观察到旧的 `%TEMP%/tf_pg_bbf0qdov`（pytest 侧历史残留）；不是本轮 E2E 资源，
  未删除，记录为残余环境项。

---

## M. 历史截图完整性验证

| 项目 | 值 |
|---|---|
| 历史截图文件数 | 33（04-c-1 / 04-c-2 / 04-c-3） |
| 运行前 SHA-256 组合值 | `13225b106cb61e315a02175a02a45d04db40a1fd225dac5c34800dd7c7e47c90` |
| 运行后 SHA-256 组合值 | `13225b106cb61e315a02175a02a45d04db40a1fd225dac5c34800dd7c7e47c90` |
| 是否修改历史截图 | **否** |
| 正式新截图 | `docs/screenshots/04-d/04-d-1/` 下 29 个 PNG + `historical-sha256.json` |
| `git status --short docs/screenshots` | 仅 `?? docs/screenshots/04-d/` |

---

## N. 安全检查

| 检查项 | 结果 |
|---|---|
| `.env` / 凭据 | 未读取、未修改、未输出 |
| 真实 Qwen | 未调用；E2E 显式 `qwen_enabled=False`，FakeProvider |
| 生产审批工具 | 未新增；`test_approval_tool` 只在隔离装配 |
| Token 持久化 | 未新增；仍只存内存，主题键唯一 |
| 公开 API / Schema / Migration | 未修改 |
| 生产依赖 | 未修改；`uv.lock` 102 packages 未变 |
| 历史验收截图 | 未修改，哈希一致 |
| 8000/5173 服务 | 未启动/停止/复用 |
| Git 写操作 | 无 |
| 历史 Qwen Key 事件 | 继续未关闭，未宣称已轮换 |

---

## O. 修改文件清单

### O.1 生产代码（授权范围内）

- `backend/app/api/tasks.py`：创建路由传入 Settings。
- `backend/app/services/task.py`：创建准入使用 `max_user_concurrent`，保留默认 3。
- `frontend/src/lib/sse/transport.ts`：首字节/读空闲超时。
- `frontend/src/stores/runStream.ts`：终态同步代际、终态 Run 清理、sessionEpoch。
- `frontend/src/stores/taskDetail.ts`：Run 选择代际、sessionEpoch。
- `frontend/src/stores/taskList.ts`：sessionEpoch 清理。
- `frontend/src/stores/dashboard.ts`：sessionEpoch 清理与 reset。
- `frontend/src/stores/auth.ts`：sessionEpoch。
- `frontend/src/stores/approvals.ts`：sessionEpoch 清理。
- `frontend/src/views/TaskDetailView.vue`：终态 Run 使用 `showTerminalRun`。

### O.2 测试与测试基础设施

- `backend/tests/api/test_tasks_api.py`
- `backend/tests/integration/test_tasks_db.py`
- `frontend/tests/e2e/screenshot.ts`（新增）
- `frontend/tests/e2e/cleanup.ts`
- `frontend/tests/e2e/global-teardown.ts`
- `frontend/tests/e2e/run_backend.py`
- `frontend/tests/e2e/runtime_app.py`
- `frontend/tests/e2e/seed_task_states.py`
- `frontend/tests/e2e/app.spec.ts`
- `frontend/tests/e2e/task-detail.spec.ts`
- `frontend/tests/e2e/runtime.spec.ts`
- `frontend/tests/e2e/runtime-approval.spec.ts`
- `frontend/tests/unit/e2e-resource-ownership.spec.ts`（新增）
- `frontend/tests/unit/run-stream-store.spec.ts`
- `frontend/tests/unit/sse-transport.spec.ts`
- `frontend/tests/unit/task-detail-store.spec.ts`
- `frontend/tests/unit/task-list-store.spec.ts`
- `frontend/tests/unit/dashboard-store.spec.ts`
- `frontend/tests/unit/auth-store.spec.ts`
- `frontend/playwright.config.ts`

### O.3 文档与截图

- `AGENTS.md`
- `docs/DEVELOPMENT.md`
- `docs/FRONTEND_DESIGN.md`（仅状态与 04-D 增量）
- `docs/PHASE_02_BATCH_04D1_REPORT.md`（本报告）
- `docs/screenshots/04-d/04-d-1/**`（30 个文件：29 PNG + 1 个 SHA-256 JSON）
- 保留未修改：`docs/PHASE_02_BATCH_04D1_READONLY_REPORT.md`

---

## P. 未解决缺陷与风险

以下均**不阻塞本轮交付**，但需在 04-D-2/后续批次处理：

1. **F2 HTTP 层 running 取消**：本轮新增了 `cancel_local` 调用测试，并沿用现有 DB 层
   running/审批/终局竞争测试；没有新增“HTTP + 真实 Runtime 取消运行中任务”的浏览器
   E2E。状态机与 fencing 已由 DB 集成覆盖。
2. **F4 pytest HTTP 429/503/403**：SSE 连接上限/停机/锁定账户的 HTTP 状态码仍主要由
   单元测试与手工脚本覆盖；本轮没有新增 pytest 级真实 HTTP 断言。
3. **F7 真实网络故障注入**：CD-04 使用受控 ReadableStream + 假时钟验证首字节/读空闲
   超时；没有用真实网卡/防火墙制造半开连接。生产默认阈值未为测试修改。
4. **F1 logout 的 refresh token 归属校验**：仍是只读报告中的 CD-12（P3），本轮未修改
   `AuthService.logout`；不影响现有登录/退出主路径，但属于纵深防御缺口。
5. **CD-09 取消时序注释**：`cancel_local` 仍在请求级 commit 之前调用；本轮未改此生产
   时序（不在 CD 授权范围），仅记录残余风险。
6. **CD-10/11/12/13 等 P3**：取消/失败未关闭 ExecutionStep、取消不清 lease 字段、
   run 404 旧数据保留、TaskList/Dashboard 旧响应等，仍按只读报告 P 节保留。
7. **pytest 临时集群残留**：旧的 `tf_pg_bbf0qdov` 未删除；本轮 E2E 资源已按归属清理。
8. **pgserver 清理日志**：pytest 结束后出现一次关闭文件日志错误，不影响退出码/断言；
   属于既有测试依赖行为。
9. **平台**：E2E 仍只在 Windows + 从 `frontend` 启动的路径下验证；跨平台未验证。
10. **Runtime E2E 连接时长**：`runtime_app.py` 仍使用 `sse_max_connection_seconds=6`，小于
    客户端 `STABLE_CONNECTION_MS=10_000`；本轮 4 个 Runtime 用例通过，但该配置会持续累计
    重连失败预算，属于既有测试时序风险，后续可调大。
11. **F5 终态快照原子性**：`syncLive` 仍先写 Task 再加载 Run/Step；终态 Task + 旧 Run 的
    短暂混排未新增生产修复，仅由现有 E2E/单元覆盖正常路径。该风险在 04-D-1-R 中列为 PR-09。

---

## Q. 文档更新与 04-D-2 交接

已更新：

- `AGENTS.md`：当前基线、04-D-1-W 状态、CD-01–08 修复摘要、最新门禁与后续顺序。
- `docs/DEVELOPMENT.md`：E2E run id、manifest 清理、截图输出目录、04-D 状态。
- `docs/FRONTEND_DESIGN.md`：文档状态、04-D-1-W 前端增量与测试数量。
- 本报告。

保留：

- `docs/PHASE_02_BATCH_04D1_READONLY_REPORT.md` 原文。
- 冻结 ADR、历史报告、历史截图。

04-D-2 交接：

- 进入 04-D-2 前需用户单独批准。
- 04-D-2 使用 FakeProvider / 真实 Runtime，不调用真实 Qwen。
- 重点：功能验收、审批路径、失败/重规划、多 Run/多 plan、F2 HTTP running 取消、
  F4 HTTP 429/503/403、F5 分页/404 清理、F7 真实网络故障注入。
- 生产 API/Schema/Migration/依赖继续不变。

---

## R. 最终结论

**DELIVERED — 等待用户人工验收，未 CLOSED。**

本轮完成：

- CD-01 至 CD-08 的根因修复与回归测试。
- F1–F8 确定性基础设施验收：后端 656 passed、前端 Vitest 244 passed、
  Playwright 31 passed。
- 历史截图 33 文件哈希前后一致；正式截图隔离到 04-d/04-d-1。
- E2E 运行归属/清理验证；无本轮临时 PG 残留。
- 未调用真实 Qwen，未修改 API/Schema/Migration/依赖/历史截图/凭据。

残余项已在 P 节明确列出；其中 F2 HTTP running、F4 HTTP 429/503/403、F7 真实网络注入
属于后续验收增强，不是本轮已复现的产品缺陷。等待用户人工验收与手动 Git 归档。

---

**报告结束。未进入 04-D-2。**
---

## S. 归档前专项复核补记（2026-11-30）

归档前只读专项复核新增 `docs/PHASE_02_BATCH_04D1_FINAL_REVIEW.md`，并发现三处
CD-01/CD-04/CD-07 范围内的直接遗漏，已做最小成组修复与回归：

- CD-01：旧 `runLoop` 的 `finally` 无条件清空共享 controller / `openedAt`，可能让
  新连接在下一帧或超时前无法被 `stop()` 中止；现仅在代际未变化且 controller 仍属于
  本循环时清理，并新增 `does not let a stale loop clear the new connection controller`。
- CD-04：`AbortSignal` 在预检查与 `addEventListener` 之间 abort 的竞态；注册监听后
  再次检查 `signal.aborted`，并新增“已取消 signal 不发起 fetch”用例。
- CD-07：截图目录守卫原仅做词法检查；现对最近存在的祖先取 `realpath`，拒绝
  junction/symlink 把允许目录重定向到仓库外或 04-C 历史目录，并新增 junction 用例。
- CD-06 补强：`runStream` 监听 `sessionEpoch` 时无条件执行 logout 清理，确保手动停止
  后退出登录也会清空任务/Run 身份与按 Run 游标；新增对应用例。

复核后门禁：后端 656 passed；Vitest 33 文件 / 244 用例；Playwright 31 passed；
历史截图 33 个文件逐文件哈希与 `historical-sha256.json` 一致。详细结论见
`docs/PHASE_02_BATCH_04D1_FINAL_REVIEW.md`。状态仍为 **DELIVERED，未 CLOSED**。
