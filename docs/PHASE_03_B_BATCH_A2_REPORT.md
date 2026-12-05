# Phase 03-B Batch A2 — Redis 分布式 API 限流

## 1. 基线

- Branch：`main`
- Baseline HEAD：`e20a99c37be26502a21d5b10b554bdf44a7bedcd`
- Phase 03-A / 03-B-A1：CLOSED
- 本轮 A2 + A2-IT 变更：未提交；暂存区为空；未执行 Git add / commit / push
- A2-IT 仅连接用户提供的独立隔离测试 Redis（`redis://127.0.0.1:16384/0`）；未连接任何开发/生产 Redis，未调用真实千问，未读取真实 `.env`

## 2. 实现架构

新增 `backend/app/ratelimit/` 异步限流包：

- `policies.py`：策略注册表、IP/用户策略解析、与 Starlette 一致的 `root_path` 路径语义。
- `identity.py`：ASGI client IP 规范化（IPv4/IPv6/IPv4-mapped IPv6）与稳定 subject hash。
- `decision.py`：`RateLimitDecision` 与 `RateLimitUnavailable`。
- `backend.py`：独立 `redis.asyncio` 客户端/连接池、Fixed/Sliding Window Lua、SCRIPT LOAD/EVALSHA、NOSCRIPT 单次重载。
- `service.py`：异步 `RateLimitService`、失败/降级决策、进程级熔断与恢复、失败日志限频。
- `middleware.py`：认证前 IP 纯 ASGI 限流与响应头注入。
- `deps.py`：认证后用户级限流依赖。
- `headers.py`：`X-RateLimit-*` 与 `Retry-After`。

接入点：

- `backend/app/main.py`：启动/关闭限流服务、CORS `expose_headers`、中间件顺序与 429/503 处理。
- `backend/app/api/deps.py`：`get_current_user`、`get_sse_principal` 认证成功后调用用户级限流。
- `backend/app/core/config.py`：A2 配置、有限值/有界连接池/key prefix 校验、production fail-closed、子进程 dotenv 隔离入口。
- `backend/app/api/auth.py`：移除 slowapi 装饰器；登录/注册/刷新由新 IP 限流器保护。
- `backend/app/core/ratelimit.py`：旧 slowapi 单例模块已删除，避免与 `app.ratelimit` 包形成歧义导入路径；slowapi 依赖包仍保留在依赖清单中，本批次不删除依赖。

中间件顺序：

```text
ServerError -> CORS -> BodyLimit -> IPRateLimit -> Exception -> Router
     -> Authentication -> UserRateLimitDependency -> Service
```

- IP 限流在 FastAPI 读取请求体、Argon2、认证数据库查询之前执行。
- 用户级限流在认证成功之后、业务 Service 之前执行。
- SSE 只在建立连接时扣减一次；心跳与事件轮询不扣减。
- 未在模块 import 阶段建立 Redis 网络连接；客户端在 `validate_security()` 通过后创建。
- 正常关闭、启动失败与异常退出均通过 `finally` 关闭限流客户端；关闭顺序为限流 → Redis → 数据库。
- 会话边界：`get_current_user` 使用请求级 DB Session，Redis 决策有界（默认 ≤ 250ms）期间该 Session 保持打开，但不启动新事务、不改变 Task/Run/Approval/Conversation 事务原子性；`get_sse_principal` 在短会话关闭后才执行 Redis 决策，避免长连接持有 Session。

## 3. 策略映射及实际限额

| 策略 | 算法 | 默认配额 | 维度 | Redis 故障 |
|---|---|---:|---|---|
| Login | Fixed Window | 5/min | IP | Fail-Closed |
| Register | Fixed Window | 5/min | IP | Fail-Closed |
| Refresh | Fixed Window | 30/min | IP | Fail-Closed |
| 普通 IP 粗限流 | Fixed Window | 300/min | IP | Fail-Open |
| 普通已认证 API | Sliding Window Counter | 60/min | 用户 | Fail-Open |
| Task Create | Sliding Window Counter | 10/min | 用户 | Fail-Closed |
| Conversation Create | Sliding Window Counter | 10/min | 用户 | Fail-Closed |
| Approval Decision | Sliding Window Counter | 30/min | 用户 | Fail-Closed |
| Run Query | Sliding Window Counter | 120/min | 用户 | Fail-Open |
| SSE Connect | Fixed Window | 10/min | 用户 | Fail-Open |

实际 Router 映射（逐端点核验）：

| 端点 | IP 层 | 用户层 |
|---|---|---|
| `POST /api/v1/auth/register` | `auth_register` | 不适用（未认证） |
| `POST /api/v1/auth/login` | `auth_login` | 不适用 |
| `POST /api/v1/auth/refresh` | `auth_refresh` | 不适用 |
| `POST /api/v1/auth/logout` | `ip_default` | `user_default`（Fail-Open） |
| `POST /api/v1/tasks` | `ip_default` | `task_create` |
| `GET /api/v1/tasks`、`GET /api/v1/tasks/{id}` | `ip_default` | `user_default` |
| `POST /api/v1/tasks/{id}/cancel` | `ip_default` | `user_default`（Fail-Open） |
| `POST /api/v1/conversations` | `ip_default` | `conversation_create` |
| 其他 Conversation / Message 查询 | `ip_default` | `user_default` |
| `POST /api/v1/approvals/{id}/approve|reject` | `ip_default` | `approval_decision` |
| 其他 Approval 查询 | `ip_default` | `user_default` |
| `GET /api/v1/tasks/{id}/runs`、`GET /api/v1/runs/{id}` / `steps` / `tool-calls` / `tool-results` | `ip_default` | `run_query` |
| `GET /api/v1/runs/{id}/stream` | `ip_default` | `sse_connect` |
| 未知 `/api/v1/*` | `ip_default` | `user_default`（认证后）或仅 IP（未认证） |
| `/health/*`、`OPTIONS` 预检 | 不接入 | 不接入 |

- 专用策略替代普通用户策略，单请求不会同时消耗普通与专用额度。
- 认证端点使用自身 IP 策略，不重复消耗普通 IP 粗限流。
- SSE 并发上限每用户 5 条保持不变，与本批次建立频率限制相互独立。

## 4. Redis Lua 原子性与窗口算法

- Fixed Window：Lua 内读取 Redis `TIME`、计算窗口、读取计数、判断剩余、允许时 `INCR`、设置有限 `PEXPIRE`、返回决策。
- Sliding Window Counter：Lua 内读取当前窗口 `:cur:{window}` 与上一窗口 `:cur:{window-1}` 的计数及加权比例，允许时更新当前窗口。Key 使用基于同一 Redis `TIME` 的 `PEXPIREAT` 绝对过期：当前 Key 保留到下一窗口结束 + grace，上一窗口 Key 保留到当前窗口结束 + grace。
- 返回 `allowed / limit / remaining / reset_at_ms / retry_after_ms`；`remaining` 不为负。
- 窗口权威时间来自 Redis `TIME`，不使用应用实例本地时钟。
- Fixed Window 允许窗口交界突发；Sliding Window Counter 是近似计数器，不表述为精确滑动窗口日志。
- Sliding Retry-After 根据加权计数下一次可能通过的时间估算（含边界等待与衰减等待），不假设下一窗口边界一定通过。
- Key：`tf:rl:{environment}:v1:{policy}:{dimension}:{subject_hash}`；subject 仅保存 SHA-256 截断哈希，不写 JWT、Refresh Token、密码、请求体或原始标识。
- 正常限流不使用 `KEYS`/`SCAN`，不执行 `FLUSHDB`/`FLUSHALL`；所有计数 key 有有限 TTL。
- 支持 `SCRIPT LOAD` / `EVALSHA`；仅 `NOSCRIPT` 允许单次重载后执行；连接失败/超时不无条件重试，避免重复扣减。
- 已知限制：`test_rate_limit_redis.py` 的清理逻辑使用 `SCAN` 仅删除本轮唯一 prefix，属于测试清理，不用于正常请求限流。

## 5. 限流身份与可信代理

- 已认证用户只使用认证依赖返回并校验过的 `User.id`；不读取请求体/Query `user_id`、自定义身份 Header 或未校验 JWT `sub`。
- IP 只使用 ASGI `scope["client"]`；规范化 IPv4、IPv6、IPv4-mapped IPv6；无有效地址时固定为 `unknown`。
- 不手动信任 `X-Forwarded-For`；测试验证不同 `X-Forwarded-For` 不改变限流身份。
- `app/run.py` 未修改。Uvicorn 默认 `proxy_headers=True` 且仅信任 `127.0.0.1` 代理；本批次未扩大信任范围，正式反向代理信任链留待部署工程化。

## 6. 故障策略、超时与熔断

- Redis I/O 默认 100ms；连接池默认 10；单次决策有界预算 `2 × I/O timeout + 50ms`。
- 不进行请求重试放大；故障期间不会让每个请求无限等待。
- 连续失败达到阈值（默认 5）后熔断；打开默认 5 秒；半开探测并发默认 1；成功自动关闭熔断。
- 熔断使用进程内 `generation` + 尝试票据：旧 generation 的成功/失败不会改变新熔断状态；半开探测取消会释放资格并重新进入有界 Open；状态转换同步执行，不在锁内等待 Redis I/O。
- Fail-Closed：认证、Task Create、Conversation Create、Approval Decision 及资源创建类操作返回 `503/50301`，不返回伪造的 429。
- Fail-Open：普通读、Run Query、SSE Connect、Task Cancel、Logout、普通 IP 粗限流只跳过限流计数；认证、权限、任务状态机与资源保护仍执行；不返回伪造的 `X-RateLimit-*`。
- 不实现本地内存限流回退；进程级计数器不表述为分布式配额。
- 失败日志限频，仅记录策略名、异常类型与熔断状态；不打印 subject、Redis URL 或凭据。

## 7. 错误契约与响应头

- 限流拒绝：`429 / 42901`，与任务并发限制 `42902` 语义独立。
- Redis Fail-Closed：`503 / 50301`。
- 保持既有 `401xx`、`403`、`41301`、`408 / 40001`、`42201`、`42902` 语义。
- 所有限流 429 使用真实计算的 `Retry-After`（向上取整、至少 1 秒）。
- 成功响应：认证端点与未认证请求展示 IP 层额度；已认证请求展示用户层额度（用户层覆盖 IP 层展示）。
- 429 响应展示实际拒绝策略对应的额度；CORS `expose_headers` 允许浏览器读取 `X-RateLimit-*` 与 `Retry-After`。
- Fail-Open 不输出伪造额度头；不暴露 Redis key、用户标识或内部异常详情。

## 8. 测试

### 8.1 单元与真实 FastAPI API 测试

- `tests/unit/test_rate_limit_policies.py`：策略限额/算法/故障模式、IP/用户策略解析、`root_path` 与尾斜杠、未知路径。
- `tests/unit/test_rate_limit_identity.py`：IPv4/IPv6/IPv4-mapped 规范化、无效 client 固定身份、稳定哈希。
- `tests/unit/test_rate_limit_service.py`：允许/拒绝、Fail-Open/Fail-Closed、超时、熔断打开/半开/恢复、取消传播、禁用、NOSCRIPT、响应头计算。
- `tests/api/test_rate_limit_api.py`：真实 FastAPI + 中间件/依赖链（决策后端使用确定性替身）：
  - 认证前 IP 限流早于请求体解析（Login/Register/Refresh）；
  - Task Create / Conversation Create / Approval Decision 专用策略；
  - Run Query 120 与 SSE Connect 10；
  - Task Cancel / Logout 使用普通策略并 Fail-Open；
  - Fail-Closed 返回 503/50301 且不写业务数据；
  - 成功/拒绝响应头、CORS 暴露头；
  - 无效 JWT 只经过 IP 层；`X-Forwarded-For` 不改变身份；
  - 禁用限流不输出头；A1 分块超限仍返回 413/41301。
- `tests/unit/test_settings.py`、`tests/unit/test_startup_security.py`：默认限额、配置校验、production/prod 禁止关闭限流、启动前失败顺序、子进程 dotenv 哨兵。
- `tests/conftest.py`：测试进程设置 `TASKFORGE_DISABLE_DOTENV=1`。

### 8.2 真实 Redis 隔离集成测试（A2-IT）

测试环境（用户提供，仅限本轮）：

- 容器 `taskforge-a2-redis-test`，label `purpose=taskforge-a2-acceptance`
- Redis **7.4.11** standalone；容器端口 6379 → VM loopback 16384 → Windows `127.0.0.1:16384`，DB 0
- 初始 `DBSIZE=0`，与 TaskForge / ShopPilot 现有 Redis 隔离；地址未写入 `.env` 或生产配置
- 每次测试使用唯一 prefix，只删除该 prefix 下的 key；未执行 FLUSHDB/FLUSHALL

执行结果（2026-12-05）：

- 原有 4 项真实 Redis 测试：**4 passed**，最终状态不再是 skipped
- 新增 13 项真实矩阵/故障/API 测试；合计 **17 passed**（35.42s），无 skip、无 error
- 未设置环境变量时 17 项全部 skipped；仅当 `TASKFORGE_TEST_REDIS_URL` + `TASKFORGE_TEST_REDIS_ALLOW=1` 同时存在才执行；拒绝 6379/6383

覆盖矩阵：

- Fixed Window：N 次允许、N+1 拒绝；两个客户端共享限额；窗口轮转后重新允许；固定窗口交界允许 2×limit 突发；TTL 有限（PTTL > 0）且到期后 key 消失、计数恢复。
- Sliding Window Counter：当前窗口计数、上一窗口加权衰减、跨多个空窗口恢复、拒绝后按 Retry-After 等待即可重新允许、`remaining` 非负、拒绝请求不额外扣减。
- 原子性：4 个独立客户端、40 并发、limit 12 → 恰好 12 次允许，无丢失计数，SCRIPT LOAD/EVALSHA 并发无错误状态。
- NOSCRIPT：仅在本轮独占实例执行 `SCRIPT FLUSH`，随后自动重载并继续计数。
- Key/TTL/命名空间：key 含 environment 段，不含原始 IP/用户；不同 IP、用户、策略、维度互相隔离；过期后恢复计数。
- 故障与恢复：真实 connection refused（关闭端口）下 Fail-Open 无伪造头、Fail-Closed 抛出不可用；真实 socket timeout（只接受不应答的本地 TCP 服务）有界；熔断打开后不再访问后端；半开探测仅一次；通过本地 TCP 代理中断到真实 Redis 的连接后，同一服务恢复成功并用真实响应头继续计数直到限额拒绝。
- 真实 FastAPI + 真实 Redis：Login IP 限额第三次 `429/42901`、Retry-After ≥ 1、配额头正确；Task Create 1/min 下用户 A 首次 201、再次 429 且无业务写入，用户 B 仍可 201；普通用户策略设为 1/min 时 Run Query 仍连续两次通过且显示 120/min，未被 60/min 策略提前截断。

真实 Redis 验收发现并修复的算法缺陷：

- Sliding Window Lua 原实现读取 `:prev:{window-1}`，而写入的是 `:cur:{window}`，上一窗口计数永远为 0，加权衰减实际失效。
- 真实 Redis 测试暴露该问题（衰减窗口 `remaining` 与预期不符）；修复为读取 `:cur:{window-1}`，并新增单元回归锁定 key family。修复后 17 项真实测试与全量回归通过。

证据边界：

- “两客户端共享”是同一进程、各自连接池；不是两个独立进程，也不是多实例部署容量验收。
- 故障恢复使用 loopback TCP 代理模拟网络中断，未停止或重启 Redis 容器，未执行服务级重启恢复。
- 未执行多区域、Cluster、Sentinel 或真实网关故障验证。

## 9. 子进程 dotenv 隔离

- `Settings.__init__` 在未显式传入 `_env_file` 且 `TASKFORGE_DISABLE_DOTENV` 为真时设置 `_env_file=None`；显式 `_env_file=` 仍优先。
- `redis_url` 改为 `redis_url_secret: SecretStr`，`REDIS_URL` 环境变量、构造参数与 `model_copy` 保持兼容；实际 Redis 客户端使用未掩码值，repr/model_dump 不含密码。
- 该环境变量可被 Alembic、Checkpoint CLI、Uvicorn loopback 与 Redis 测试子进程继承，避免子进程加载开发者 `.env`。
- 新增子进程回归：在临时目录放置哨兵 `.env`，验证启用隔离时不加载、未启用时加载；未读取、未修改真实 `.env`。

## 10. 质量门禁

A2-R-FIX 最终源码（2026-12-05，未提交；含 TTL、熔断、异常分类、Redis Secret 修复）：

- A2 专项（含新增 circuit/generation/Redis Secret 测试）：**210 passed**
- 真实 Redis 隔离集成（**20 项**，单独执行）：**20 passed**（57.48s）
- A1 四文件 + `tests/api`：**155 passed**
- 后端统一全量（真实 Redis 环境变量启用）：**1111 passed, 0 skipped, 2 warnings in 719.04s**，exit 0；20 项真实 Redis 测试在同一进程中实际执行
- `uv run --locked ruff check .`：All checks passed
- `uv run --locked ruff format --check .`：**255 files** already formatted
- `uv run --locked mypy app`：Success，**132 source files**
- `uv lock --check --offline`：**102 packages**
- `git diff --check`：通过（仅 LF/CRLF 转换提示，无空白错误）
- 前端：未修改；沿用同工作树 type-check / lint / format:check、Vitest **34 files / 271 passed**、production build 证据

生产实现发生修改，因此重新执行了完整后端回归；真实 Redis 测试在全量进程中实际执行。`pgserver` GBK 解码线程日志告警仍出现在测试进程退出后，未影响退出码。

## 11. 文档更新

- `docs/API.md` 9.1：新策略矩阵、响应头、故障语义。
- `docs/SECURITY.md` 7.2：异步 Redis/Lua 架构、策略矩阵、身份、Key、故障/熔断/错误契约。
- `docs/ARCHITECTURE.md`：Redis 角色、中间件顺序、限流包、生命周期。
- `.env.example`：全部 `RATE_LIMIT_*` 配置。
- `AGENTS.md`：A2 实施状态与边界。
- `frontend/src/lib/errors.ts`：补充 `41301` 文案；`42901`、`42902`、`50301` 已存在。

## 12. 精确文件清单

新增：

- `backend/app/ratelimit/__init__.py`
- `backend/app/ratelimit/backend.py`
- `backend/app/ratelimit/decision.py`
- `backend/app/ratelimit/deps.py`
- `backend/app/ratelimit/headers.py`
- `backend/app/ratelimit/identity.py`
- `backend/app/ratelimit/middleware.py`
- `backend/app/ratelimit/policies.py`
- `backend/app/ratelimit/service.py`
- `backend/tests/unit/test_rate_limit_policies.py`
- `backend/tests/unit/test_rate_limit_identity.py`
- `backend/tests/unit/test_rate_limit_service.py`
- `backend/tests/unit/test_rate_limit_circuit.py`
- `backend/tests/api/test_rate_limit_api.py`
- `backend/tests/integration/test_rate_limit_redis.py`
- `backend/tests/integration/test_rate_limit_redis_failure.py`
- `backend/tests/integration/test_rate_limit_api_redis.py`
- `backend/tests/integration/_rate_limit_redis_support.py`
- `docs/PHASE_03_B_BATCH_A2_REPORT.md`

修改：

- `.env.example`
- `AGENTS.md`
- `backend/app/api/auth.py`
- `backend/app/api/deps.py`
- `backend/app/core/config.py`
- `backend/app/main.py`
- `backend/tests/conftest.py`
- `backend/tests/unit/test_settings.py`
- `backend/tests/unit/test_startup_security.py`
- `docs/API.md`
- `docs/ARCHITECTURE.md`
- `docs/SECURITY.md`
- `frontend/src/lib/errors.ts`

删除：

- `backend/app/core/ratelimit.py`

未修改：数据库 Schema/Migration、Agent Graph、Planner/Executor/Verifier/Replanner、Checkpoint Fencing/租约、Dispatcher、Pending 队列、RunBudgetGuard、Provider 预算、JWT 契约、历史账本/Evidence/截图、`uv.lock`、生产依赖清单。

## 13. 剩余风险

- P0：无。
- P1：无；A2-R 的两项 P1 已修复并由 R2 独立复核确认为 PASS。
- 非阻断风险与证据边界：
  1. 单 Redis 实例、单逻辑库。
  2. 同进程多客户端原子性测试不等于完整多实例部署验收。
  3. 网络代理故障恢复不等于 Redis 容器或服务重启恢复。
  4. 半开取消真实测试的取消点位于确定性 gate，而非网络 I/O 中途。
  5. Sliding Window Counter 为近似算法，`weighted < limit` 存在取整偏差，不是精确滑动窗口日志。
  6. 用户级限流期间请求级 DB Session 有界持有（默认 ≤ 约 250ms）。
  7. 共享 NAT 下 IP 限额可能误伤。
  8. 熔断器为进程级，不是跨实例协调。
  9. slowapi 依赖保留，但已无正式调用路径。
  10. Redis URL 已实现 `SecretStr` 保护；既有 `redis_password` 普通 `str` 字段仍存在序列化暴露风险（未发现实际日志路径）。
  11. 前端 SSE 使用有界退避，尚未读取 `Retry-After`。
  12. HTTP/2 仅 ASGI 层验证。
  13. Phase 03-A 历史凭据安全事件未关闭。
  14. 尚未进行生产容量压力测试。

## 14. 状态历史

- A2-IT（2026-12-05）：**CLOSED**；17 项真实 Redis 测试通过。
- A2-R（2026-12-05）：**ARCHIVE_BLOCKED**；独立复核发现 P1-1 Sliding Window TTL 提前过期（可复现配额绕过）与 P1-2 半开探测取消永久占用探测资格。原始发现保留，不覆盖。
- A2-R-FIX（2026-12-05）：**CLOSED**；两项 P1 成组修复，统一全量 1111 passed / 0 skipped。
- A2-R2（2026-12-05）：**PASS**；独立真实 Redis 20 passed、聚焦专项 151 passed，TTL 按 Redis TIME 精确验证为允许 6 次、`remaining` 序列与公式一致。
- A2 工程验收：**CLOSED**（以本轮归档提交成功为前提）。
- 03-B-B：**READY_TO_START**。

## 15. A2-R-FIX 根因修复

- **P1-1 TTL**：Sliding Lua 改为 `PEXPIREAT`，当前 Key 绝对过期时间为
  `(window + 2) * window_ms + grace_ms`（完整覆盖下一窗口），上一窗口 Key 为
  `(window + 1) * window_ms + grace_ms`；Fixed Window 为
  `(window + 1) * window_ms + grace_ms`。仍使用同一 Redis `TIME`，更新与过期在同一
  Lua 内原子完成；访问只写固定绝对期限，不无限延长旧 Key。
- **P1-2 / P2-3 熔断**：引入 `generation` 与 `_AttemptTicket`（generation + half_open）。
  所有旧 generation 的成功/失败结果均被忽略；半开探测取消时同步重新打开熔断（有界
  Open 期限）并释放槽位；状态转换改为同步、无锁内 I/O，保证取消安全与至多一次完成。
- **P2-1 异常分类**：仅 `RedisError`（连接/超时/响应错误）、内建 `TimeoutError`、
  `OSError` 进入既定 Fail-Open/Fail-Closed；`RateLimitProtocolError`（脚本结构异常）
  单独计数并以 `protocol` 类别记录；`TypeError`/`AttributeError` 等程序缺陷不再被
  伪装为降级，清理 ticket 后原样抛出；`CancelledError` 始终传播。
- **P2-2 Redis URL**：`redis_url` 改为 `redis_url_secret: SecretStr`（排除 repr /
  model_dump），保留 `REDIS_URL` 环境变量、构造参数、属性访问、`model_copy` 兼容；
  实际客户端仍拿到未掩码值。假密码测试验证 repr/str/model_dump/model_dump_json 不泄露。
- **P3-1 测试清理**：失败/恢复测试新增唯一 prefix fixture，无论通过/失败/取消均只清理
  本轮 prefix；全部 Client、TCP 代理与服务在 finally 关闭。
- **新增回归**：
  - 真实 Redis 20 项（原 17 + Sliding TTL 参与期限、60s 生产窗口期限、半开取消后真实恢复）。
  - 单元新增 generation/ticket/cancellation/协议分类/Redis Secret 测试。
- 真实 Redis 结果：**20 passed，0 failed / 0 error / 0 skipped**（57.48s）；测试后
  `DBSIZE=0`，无残留 Key。
- 其他门禁：A2 专项 **210 passed**；A1 四文件 + `tests/api` **155 passed**；
  Ruff / Format（**255 files**）/ mypy（**132 source files**）/ `uv lock`（**102 packages**）
  / `git diff --check` 通过。全量统一回归结果见最终交付。

## 16. 最终状态

**CLOSED**

A2-IT 与 A2-R-FIX 均为 CLOSED；A2-R2 独立复核为 PASS；A2 工程验收 CLOSED
（以本轮归档提交成功为前提）；03-B-B **READY_TO_START**。A2-R 原始
ARCHIVE_BLOCKED 结论与两项 P1 发现保留，不覆盖历史。临时 Redis 容器由用户在归档后
手动清理；未进入 03-B-B。