# Phase 03-A — 安全配置 Fail-Closed 加固报告

> 状态：**03-A 工程验收 = CLOSED（以本轮归档提交成功为前提）**。
> 原始 03-A 实施轮为 IMPLEMENTED；03-A-R1 修复数据库最终凭据、CORS 别名与测试
> `.env` 隔离；03-A-R2-FIX 修复 SQLAlchemy Fragment Query 解析差异与 `database_url`
> 序列化脱敏；03-A-R3 独立复核结论为 PASS。03-B = READY_TO_START。
> 外部凭据安全事件仍单独保留，未因代码归档而关闭。

## A. Git 基线

| 项目 | 实际值 |
|---|---|
| Branch | `main` |
| HEAD | `e7b21340b128f26910321b2161ef1115192cdc34` |
| 工作区 | 开工前干净；结束时保留本轮未提交变更 |
| 暂存区 | 开工前为空；结束时仍为空（未 `git add`） |

开工只读核验命令与结果：

```text
git branch --show-current  -> main
git rev-parse HEAD         -> e7b21340b128f26910321b2161ef1115192cdc34
git status --short         -> (empty)
git diff --cached --stat   -> (empty)
```

## B. 根因分析

P1-01 不是单点缺陷，而是四层配置链路同时失效：

1. **校验器被永久关闭**：`backend/app/core/config.py` 原 `_reject_default_secret_outside_dev`
   内含 `if value == _DEFAULT_SECRET and False:`，条件永远为假，字段校验从未执行。
2. **生产校验入口过窄**：`validate_for_production()` 只在 `environment in {"production","prod"}`
   时检查；而 `environment` 默认是 `development`，部署遗漏 `ENVIRONMENT` 时所有生产检查被跳过。
3. **存在公开默认 Secret**：`jwt_secret_key: str = _DEFAULT_SECRET`，仓库公开了可直接使用的
   HS256 签名密钥；`prod` 别名也没有被归一化，容易绕过字符串比较。
4. **数据库与 CORS 校验不足**：数据库只做 `startswith("postgresql+asyncpg://taskforge:taskforge@")`
   前缀判断，无法识别空密码、占位符、默认用户名；CORS 只按逗号拆分，没有 Origin 语法、
   协议、localhost/loopback、通配符、路径/查询/片段校验。
5. **启动时机本身正确但内容不足**：`backend/app/main.py` 的 lifespan 在打开资源前调用校验，
   但被调用的校验函数过弱；因此“开始服务前失败”的框架存在，却没有真正 fail-closed。

## C. 修复清单

| 文件 | 修改原因 | 实际行为变化 |
|---|---|---|
| `backend/app/core/config.py` | 统一安全配置校验入口 | 新增 `SecurityConfigurationError`；`ENVIRONMENT` 归一化并拒绝未知值；`JWT_SECRET_KEY` 改为 `SecretStr`；新增 `validate_security()` 覆盖 JWT/算法/CORS/生产数据库/debug；数据库校验改为检查 SQLAlchemy/asyncpg 最终生效凭据并拒绝凭据/连接目标 Query 覆盖；CORS 主机规范化覆盖尾点、loopback、unspecified 与 IPv4-mapped IPv6；保留 `validate_for_production()` 兼容别名 |
| `backend/app/core/security.py` | 适配 `SecretStr` | JWT 编码/解码通过 `get_secret_value()` 取密钥，签名行为不变 |
| `backend/app/main.py` | 启动 fail-closed | lifespan 第一行改为 `app_settings.validate_security()`，在任何 Database/Redis/Checkpoint 资源创建前执行 |
| `.env.example` | 避免示例诱导默认部署 | JWT Secret 留空并注明必须生成；补充 ENVIRONMENT 枚举、生产数据库与 CORS 约束说明 |
| `backend/tests/unit/test_settings.py` | 配置矩阵测试 | 覆盖 JWT、ENVIRONMENT、数据库、CORS、SecretStr、别名、弱值、错误信息不泄露 |
| `backend/tests/unit/test_startup_security.py` | 启动测试（新增） | 验证非法 JWT/CORS/DB/缺失 ENVIRONMENT 在 lifespan 顶部失败，且不构造 Database |
| `backend/tests/conftest.py` | 测试隔离 | 在导入 `app.main` 前固定 `ENVIRONMENT=test`、`JWT_SECRET_KEY`、关闭 Qwen、清空 Qwen Key，避免测试使用真实安全配置 |
| `backend/tests/unit/test_security.py` | 适配 `SecretStr` | JWT 反例测试改用 `get_secret_value()`，断言强度不变 |
| `backend/tests/api/test_sse_api.py` | 适配 `SecretStr` | 测试 Token 签名改用 `get_secret_value()`，认证语义不变 |

未修改 Agent Graph、Planner、Executor、Verifier、Coordinator、Recovery、Tool Registry、
Tool Execution、SSE、Approval、Finalization、API 契约、Schema、Migration、前端代码、
`pyproject.toml` 或 `uv.lock`。

### C.1 Settings 实例化位置审查

| 位置 | 处理 |
|---|---|
| `backend/app/main.py` | 唯一生产 HTTP 启动入口；lifespan 首行 `validate_security()` |
| `backend/app/run.py` | 通过 `get_settings()` 构造，再由 `app.main:app` 的 lifespan 校验 |
| `backend/app/agent/checkpoint_cli.py` | 管理员 CLI；只读 settings，不提供 HTTP 服务 |
| `backend/migrations/env.py` | 只取 `database_url`；不启动应用 |
| `backend/tests/conftest.py` | 固定 `environment=test` 与测试 Secret；导入 `app.main` 前隔离环境变量，并设置 `Settings.model_config["env_file"] = None` 阻断本地 `.env` 发现；显式 `_env_file=` 仍可用 |
| `backend/tests/unit/test_settings.py` / `test_startup_security.py` | 全部显式 `_env_file=None`；敏感缺失用 `monkeypatch.delenv` 构造 |
| `backend/tests/unit/test_security.py`、`test_provider_*.py`、`backend/tests/integration/test_tasks_db.py` | 已显式传入测试 Secret |
| `backend/tests/unit/test_checkpoint_config.py` | 只测试 Checkpoint 配置解析，不启动应用、不调用 `validate_security()` |
| `backend/scripts/acceptance_04d3/isolation.py` | 已显式传入 `JWT_SECRET` 与 `environment="test"` |
| `backend/scripts/verify_batch*.py` | 手工验收脚本；不属于自动测试或 HTTP 启动入口 |

## D. 配置矩阵

| 配置项 | development | test | production |
|---|---|---|---|
| `ENVIRONMENT` | 必须显式；`dev` 归一化为 development | 必须显式 | 必须显式；`prod` 归一化为 production |
| 未配置 ENVIRONMENT | 启动失败（`ENVIRONMENT must be explicitly configured`） | 同左 | 同左 |
| 未知 ENVIRONMENT | 构造时拒绝 | 拒绝 | 拒绝 |
| `JWT_SECRET_KEY` | 必须显式；拒绝空、仓库默认、占位符、<32 UTF-8 字节、字符多样性 <4 | 同左；可使用测试专用固定值 | 同左；无任何弱密钥例外 |
| `JWT_ALGORITHM` | 仅 HS256/384/512，大小写归一化 | 同左 | 同左 |
| 数据库凭据 | 允许默认 localhost 凭据 | 允许隔离测试凭据 | 以 SQLAlchemy/asyncpg 最终连接参数校验用户名/密码；拒绝默认用户名 `taskforge`、默认/占位密码、空密码、非 PostgreSQL URL；拒绝通过 `user`/`username`/`password`/`passfile`/`host`/`hostaddr`/`port`/`database`/`dbname`/`dsn`/`service` Query 参数覆盖身份或连接目标；允许 `ssl`、`connect_timeout` 等非凭据参数；不校验 localhost 主机 |
| CORS | 允许 http 与 localhost；拒绝 `*`/`null`/畸形/凭据/路径/查询/片段 | 同 development | 仅显式 HTTPS；拒绝 localhost/loopback/unspecified（含尾点、IPv4/IPv6、IPv4-mapped IPv6）、`*`、`null`、凭据、路径/查询/片段、畸形 Origin；允许空列表（同源部署）；合法公网 DNS 尾点与公网 IPv6 不受影响 |
| `DEBUG` | 允许 | 允许 | 拒绝 `true` |
| 启动行为 | lifespan 顶部校验；失败则不打开资源；记录 `non_production_security_profile` 显著告警 | 同左 | lifespan 顶部校验；失败则不打开资源 |

说明：

- “未配置 ENVIRONMENT 时启动失败”是显式安全策略，不是静默默认 development；
  构造 Settings 仍保留 development 默认值以兼容既有单元测试，但任何真实启动路径
  必须通过 `validate_security()`。
- 生产数据库用户名 `taskforge` 与密码 `taskforge` 属于仓库公开默认值，均拒绝。
- 生产 CORS 留空表示同源部署，不强制引入跨域配置。
- 错误消息只描述规则，不包含 Secret、数据库密码、完整 URL 或 Origin 中的凭据。

## E. 测试结果

> 下表为 03-A 实施轮历史结果；03-A-R1 修复后的最终结果见 R1-F。

| 命令 | 结果 |
|---|---|
| `uv run --locked pytest tests/unit/test_settings.py tests/unit/test_startup_security.py -q` | **55 passed**，exit 0 |
| `uv run --locked pytest tests/unit/test_security.py tests/unit/test_checkpoint_config.py tests/api/test_auth_api.py tests/integration/test_refresh_flow.py tests/api/test_sse_api.py -q` | **41 passed**，exit 0 |
| `uv run --locked pytest -q`（全量） | **853 passed, 2 warnings in 613.84s**，exit 0；2 个 warning 均为 `websockets.legacy`/`uvicorn` 第三方 DeprecationWarning，与本次修改无关 |
| `uv run --locked ruff check .` | All checks passed，exit 0 |
| `uv run --locked ruff format --check .` | 232 files already formatted，exit 0 |
| `uv run --locked mypy app` | Success: no issues found in 123 source files |
| `uv lock --check` | Resolved 102 packages，exit 0 |
| `git diff --check` | 通过（仅 LF/CRLF 提示，无空白错误） |

测试覆盖矩阵要点：

- JWT：未配置、空、默认、占位符、<32 字节、低多样性、32 字节 ASCII、多字节 UTF-8、
  SecretStr 不泄露、非 HMAC 算法拒绝。
- ENVIRONMENT：缺失、development、test、production、`prod`/`dev` 别名、未知值。
- 数据库：默认用户名、默认密码、空密码、占位密码、合法凭据、畸形 URL、错误信息不泄露。
- CORS：通配符、通配主机、HTTP、localhost/127.0.0.1/::1、凭据、路径、查询、片段、
  合法 HTTPS、空列表、development/test 本地来源、混合列表。
- 启动：非法 JWT/CORS/DB/缺失 ENVIRONMENT 均在 lifespan 首行失败；测试通过 monkeypatch
  记录 Database 构造，确认失败发生在任何数据库资源构造之前。
- 安全回归：既有 JWT 编解码、Access Token 校验、Refresh 轮换/重用检测、token_version、
  登录/登出、认证依赖与 CORS 预检测试全部保持通过；未削弱既有断言。

## F. 安全核验

- 审查与实施过程未打开、输出、复制或修改真实 `.env`；测试使用 `_env_file=None` 的显式
  Settings。03-A 原始实施轮中，测试进程导入 `app.main` 时仍会触发既有 `get_settings()`
  读取本地 `.env` 的非安全字段；R1 已通过 `Settings.model_config["env_file"] = None`
  隔离 ambient `.env`。`backend/tests/conftest.py` 在导入前固定
  `ENVIRONMENT`/`JWT_SECRET_KEY`/Qwen 开关并清空 Qwen API Key，因此测试不会使用
  真实 Secret/Key，未输出任何值，也未建立数据库、Redis 或 Provider 连接。
- 未修改 PostgreSQL Schema 或 Alembic Migration。
- 未调用真实千问，未访问 04-D-3 真实 SQLite 账本或历史 Evidence。
- 未启动真实业务服务，未连接真实业务数据库/Redis。
- 未修改 Agent Graph、Planner、Executor、Verifier、Coordinator、Recovery、Tool、
  SSE、Approval、Finalization 或前端代码。
- 未修改真实数据、历史截图或历史报告。
- 未执行任何 Git 写操作；工作区保留本轮变更，暂存区为空。

## G. 剩余风险

1. **显式校验入口**：`validate_security()` 不是 Settings 构造副作用；新增任何绕过
   `create_app`/lifespan 的启动路径必须自行调用，否则不会自动 fail-closed。当前唯一
   生产启动入口 `app.main.create_app` 已在 lifespan 首行调用。
2. **本地 `.env` 行为变化**：若现有 `.env` 仍使用默认 JWT Secret、省略 `ENVIRONMENT`
   或使用 `taskforge:taskforge` 生产凭据，应用会按设计拒绝启动。需要显式更新本地配置；
   本轮未读取或修改该文件。
3. **管理员 CLI**：`alembic` 与 `checkpoint_cli` 只读取 `database_url`，不调用
   `validate_security()`；它们不提供 HTTP 服务，本批次未将其纳入启动校验。
4. **密钥强度定义**：当前拒绝空/默认/占位符/<32 UTF-8 字节/字符多样性 <4；这不是
   密码学熵评估，也不阻止操作者选择其他结构弱但长度足够的密钥。
5. **CORS 精确匹配**：生产 Origin 必须无尾斜杠、无路径/查询/片段；现有合法跨域配置
   若包含尾斜杠需要调整。同源部署可留空。
6. **JWT 算法范围**：仅允许 HMAC（HS256/384/512），不引入 RSA/EC；与现有 HS256 架构一致。
7. **测试隔离边界（03-A-R1 已修复）**：原始实施轮中，测试进程导入 `app.main` 时，
   既有 `get_settings()` 仍可能读取本地 `.env` 的非安全字段；R1 已通过
   `Settings.model_config["env_file"] = None` 隔离 ambient `.env`，显式
   `_env_file=` 仍可用。历史描述保留，当前状态见 R1-D。
8. **文档漂移**：`docs/SECURITY.md` 的示例仍写 `jwt_secret_key: str`；本批次未获授权
   修改该文档，后续文档批次应同步为 `SecretStr` 与 `validate_security()` 口径。
9. **未覆盖**：本轮只做安全配置，不涉及 03-B 的限流/请求体/部署工件；前端与 E2E 未重跑。

## H. 最终状态

**03-A = REPAIR_COMPLETE — READY_FOR_INDEPENDENT_REVIEW（未 CLOSED）**。

原始 03-A 实施轮为 IMPLEMENTED；03-A-R1 已修复独立复核发现的 P1-01（数据库 Query
凭据覆盖）、P2-01（CORS loopback/unspecified 别名）与 P2-02（测试读取本地 `.env`
非安全字段）。所有本轮必要后端门禁已通过；由于最终执行纪律要求等待用户审查与
独立归档授权，本轮不标记 CLOSED、不执行 Git 归档、不进入 03-B。

## 附：本轮变更文件清单

```text
 M .env.example
 M AGENTS.md
 M backend/app/core/config.py
 M backend/app/core/security.py
 M backend/app/main.py
 M backend/tests/api/test_sse_api.py
 M backend/tests/conftest.py
 M backend/tests/unit/test_security.py
 M backend/tests/unit/test_settings.py
?? backend/tests/unit/test_startup_security.py
?? docs/PHASE_03_A_CONFIG_HARDENING_REPORT.md
```

---

# Phase 03-A-R1 — 独立复核问题修复

> 状态：**REPAIR_COMPLETE — READY_FOR_INDEPENDENT_REVIEW（未 CLOSED）**。
> 本轮只修复复核确认的问题，不执行 Git 归档，不修改运行时/API/Schema/Migration/
> 前端/依赖/锁文件，不读取真实 `.env`，不连接真实数据库/Redis，不调用真实千问。

## R1-A. 修复前问题与归属

| 编号 | 问题 | 复核结论 |
|---|---|---|
| P1-01 | `DATABASE_URL` 的 `?user=` / `?password=` 覆盖 userinfo，校验只看 userinfo，实际 asyncpg 使用 query 值 | 已复现，阻塞归档 |
| P2-01 | 生产 CORS 接受 `https://localhost.`、`https://127.0.0.1.`、`https://0.0.0.0` 等别名 | 确认 |
| P2-02 | 测试进程导入 `app.main` 时仍可能读取本地 `.env` 的非安全字段 | 确认 |

## R1-B. P1-01 根因与修复

根因是“校验对象 ≠ 实际连接对象”：原逻辑只读取 `urlsplit()` 的 userinfo；SQLAlchemy
asyncpg dialect 的 `create_connect_args()` 会把 URL Query 合并进最终连接参数，且
`user`/`password` Query 可覆盖 userinfo。

修复位于 `backend/app/core/config.py` 的 `_validate_production_database_credentials()`：

1. 使用 `sqlalchemy.make_url()` 解析 URL。
2. 使用当前安装版本的 `PGDialect_asyncpg().create_connect_args()` 取得最终生效的
   `user`/`password`。
3. 对最终生效用户名/密码执行与 userinfo 相同的默认值、占位符、空值检查。
4. 在解析前检查原始 Query（`parse_qsl(..., keep_blank_values=True)`），拒绝会覆盖
   身份或连接目标的参数：`user`、`username`、`password`、`passfile`、`host`、
   `hostaddr`、`port`、`database`、`dbname`、`dsn`、`service`。
5. Query 键名经百分号解码、去空白、大小写折叠后比较；重复键直接拒绝；空值也拒绝。
6. 保留 `ssl`、`connect_timeout` 等非凭据 Query 参数，避免破坏正常生产配置。
7. 错误信息只描述规则，不输出 URL、用户名或密码。

有效连接参数验证证据（本地、无网络）：

| URL 场景 | asyncpg 最终生效值 | 校验结果 |
|---|---|---|
| 强 userinfo + `?user=taskforge` | `user=taskforge` | 拒绝：default username |
| 强 userinfo + `?password=taskforge` | `password=taskforge` | 拒绝：default/placeholder password |
| 强 userinfo + `?password=t%61skforge` | `password=taskforge` | 拒绝：default/placeholder password |
| 强 userinfo + `?user=` / `?password=` | userinfo 生效，但存在覆盖参数 | 拒绝：query parameters |
| `?user=a&user=b` | dialect 得到重复值 | 拒绝：repeat |
| `?host=evil` / `?port=6543` / `?database=other` | 改变连接目标 | 拒绝：query parameters |
| 强 userinfo + `?ssl=require&connect_timeout=10` | 凭据不变，TLS 参数保留 | 通过 |

## R1-C. P2-01 CORS 主机规范化

`_is_unsafe_cors_host()` 先去除尾随点并小写化，再：

- 拒绝 `localhost` 与 `*.localhost`（含 `localhost.`、`sub.localhost.`）。
- 使用 `ipaddress` 拒绝 IPv4/IPv6 `is_loopback`。
- 拒绝 IPv4/IPv6 `is_unspecified`（`0.0.0.0`、`::`）。
- 对 IPv6 `ipv4_mapped` 地址继续检查映射后的 IPv4 地址
  （`::ffff:127.0.0.1`、`::ffff:0.0.0.0`）。
- 合法公网 DNS 尾点（`https://example.com.`）与公网 IPv6（`https://[2001:db8::1]`）
  保持通过；不做 DNS 解析。

测试矩阵已加入 `test_settings.py` 的负向参数化与正向用例。

## R1-D. P2-02 测试环境隔离

`backend/tests/conftest.py` 在导入 `app.main` 前将
`Settings.model_config["env_file"] = None`，使整个测试进程不再发现开发者本地
`.env` / `../.env`；安全字段仍由进程环境变量固定。需要验证文件加载的测试显式传入
`_env_file=<临时路径>`，不受影响。

隔离证据（临时目录内人为放置 `.env`，无真实 `.env` 读取）：

```text
APP_TITLE TaskForge AI
SETTINGS_APP_NAME TaskForge AI
EXPLICIT_ENV_FILE ambient-dotenv
```

即：`app.main` 与 `get_settings()` 未加载临时目录中的 ambient `.env`；显式
`_env_file=` 仍可加载。新增测试同时覆盖 ambient 忽略、`get_settings()` 与显式文件加载。

## R1-E. 新增/修改文件（R1 增量）

```text
 M AGENTS.md
 M backend/app/core/config.py
 M backend/tests/conftest.py
 M backend/tests/unit/test_settings.py
 M backend/tests/unit/test_startup_security.py   # 03-A 新增，Git 仍显示 ??
 M docs/PHASE_03_A_CONFIG_HARDENING_REPORT.md
```

未修改 `backend/app/core/database.py`：修复集中在配置校验层，实际连接代码保持原样；
`backend/app/main.py` 的 fail-closed 顺序保持不变。

## R1-F. 测试与门禁

| 命令 | 结果 |
|---|---|
| `uv run --locked pytest tests/unit/test_settings.py tests/unit/test_startup_security.py -q` | **80 passed** |
| `uv run --locked pytest tests/unit/test_security.py -q` | **7 passed** |
| `uv run --locked pytest -q`（全量） | **878 passed, 2 warnings in 624.47s**，exit 0 |
| `uv run --locked ruff check .` | All checks passed |
| `uv run --locked ruff format --check .` | 232 files already formatted |
| `uv run --locked mypy app` | Success: no issues found in 123 source files |
| `uv lock --check` | Resolved 102 packages |
| `git diff --check` | 通过（仅 LF/CRLF 提示） |

新增测试覆盖：Query 默认 user/password、空值、百分号编码键名/值、大小写变体、
重复键、host/port/database 覆盖、强 Query 凭据策略拒绝、SSL/timeout 正向、
CORS 尾点/IPv4/IPv6/IPv4-mapped/unspecified 矩阵、公网 FQDN/IPv6 正向、临时 `.env`
隔离与显式 `_env_file=` 回归。

## R1-G. 剩余风险

1. **文档债**：`docs/SECURITY.md` 仍写 `jwt_secret_key: str`；`README.md` 快速开始
   未提示生成 JWT Secret。按本轮边界未修改，留待独立文档批次。
2. **SQLAlchemy 版本语义**：有效连接参数验证依赖当前锁定的 SQLAlchemy/asyncpg
   dialect；已用原始 Query 拒绝作为防御纵深，降低未来 dialect 行为变化风险。
3. **管理员 CLI / `--lifespan off`**：不调用 `validate_security()`，属运行纪律边界，
   非 HTTP 生产入口。
4. **环境变量隔离范围**：测试进程仍继承开发者 shell 的非安全环境变量；本轮解决的是
   `.env` 文件发现，不是所有宿主环境变量。
5. **文档报告口径**：03-A 原始报告的历史 P1/P2 记录保留；R1 修复不改变 03-A 未
   CLOSED 的事实。

## R1-H. 最终状态

**03-A-R1 = REPAIR_COMPLETE — READY_FOR_INDEPENDENT_REVIEW（未 CLOSED）**。

原始 03-A 与 R1 均等待用户验收及独立归档授权；本轮不执行 Git 写操作，不进入 03-B。

---

# Phase 03-A-R2-FIX — 数据库连接安全修复

> 状态：**REPAIR_COMPLETE — READY_FOR_INDEPENDENT_REVIEW（未 CLOSED）**。
> 本轮处理 R2 已确认的 P1-01-R2（SQLAlchemy Fragment Query 绕过）与
> P2-01-R2（Settings 数据库密码序列化暴露），并复核 P2-02-R2 子进程隔离。
> 未执行 Git 写操作，未进入 03-B。

## R2F-A. Git 基线

| 项目 | 实际值 |
|---|---|
| Branch | `main` |
| HEAD | `e7b21340b128f26910321b2161ef1115192cdc34` |
| 暂存区 | 空 |
| 工作区 | 保留原 03-A/R1 的 9 个修改 + 2 个新增文件；本轮新增修改 config、测试、报告、AGENTS |

## R2F-B. P1-01-R2：Fragment Query 绕过修复

根因：SQLAlchemy 2.0.58 的 `URL._parse_url()` 会把 `#` 后面的 `?host=...` 继续
解析为 Query，而 `urlsplit().query` 把其视为 fragment。R1 只检查后者，导致
`#?host=evil` 可以绕过原始 Query 防御，最终 asyncpg 收到被覆盖的 host/port/database。

修复（`backend/app/core/config.py`）：

1. 生产环境遇到原始字面量 `#` 直接拒绝，禁止 Fragment 解析歧义；不删除、不重写 URL。
2. 使用 `make_url()` 作为权威解析入口，检查 `url.drivername`/`url.host`。
3. 遍历 SQLAlchemy `url.query` 的全部键，进行百分号解码、大小写归一化、空白裁剪。
4. 拒绝凭据/连接目标覆盖键：`user`、`username`、`password`、`passfile`、`host`、
   `hostaddr`、`port`、`database`、`dbname`、`dsn`、`service`。
5. 拒绝重复键、列表形式值、空值、残留 `%` 或控制字符的键。
6. 额外重新扫描原始 Query（已确认无 `#`），捕获 SQLAlchemy 丢弃的空值参数。
7. 使用 `PGDialect_asyncpg().create_connect_args()` 校验最终生效
   `user`/`password`；合法 `ssl`、`connect_timeout` 保留。
8. 所有错误消息只描述规则，不输出 URL、用户名或密码。

## R2F-C. 最终连接参数证据

真实 SQLAlchemy 2.0.58 / asyncpg 0.30.0（无网络、无连接）：

| URL 场景 | SQLAlchemy/asyncpg 最终参数 | 校验结果 |
|---|---|---|
| `#?host=evil&database=taskforge` | `host=evil`, `database=taskforge` | 拒绝：fragment |
| `#?port=6543` | `port=6543` | 拒绝：fragment |
| `#?database=other` | `database=other` | 拒绝：fragment |
| `#?user=taskforge` | `user=taskforge` | 拒绝：fragment |
| `#?password=taskforge` | `password=taskforge` | 拒绝：fragment |
| 可见 `?host=evil` / `?port=6543` / `?database=other` | 目标覆盖 | 拒绝：query parameters |
| 可见 `?user=taskforge` / `?password=taskforge` | 默认凭据 | 拒绝：默认凭据 |
| `%75ser` / `%2575ser` / `%252575ser` | 编码键 | 拒绝 |
| `?user=a&user=b` | 列表/重复 | 拒绝 |
| `?user=` / `?password=` | 空值 | 拒绝 |
| 强 userinfo 无 Query | 强凭据 | 通过 |
| `?ssl=require` / `?connect_timeout=10` | 合法参数 | 通过 |

测试同时使用真实 `make_url()`、`PGDialect_asyncpg().create_connect_args()`，未 mock
Dialect；启动测试通过 monkeypatch `Database` 证明 Fragment/Query 拒绝发生在数据库
资源构造之前。

## R2F-D. P2-01-R2：数据库密码脱敏

`Settings` 的数据库 URL 改为 SecretStr 存储：

```python
database_url_secret: SecretStr = Field(
    default=SecretStr("..."),
    validation_alias=AliasChoices("DATABASE_URL", "database_url"),
    repr=False,
    exclude=True,
)
```

同时提供 `database_url` 兼容属性（内部调用 `get_secret_value()`），保持现有
`Database`、Alembic、Checkpoint、验证脚本的调用链不变；`model_copy(update=
{"database_url": ...})` 由显式覆盖保持兼容。

验证结果：

- `repr(settings)`、`str(settings)` 不含数据库密码；
- `model_dump()`、`model_dump_json()` 不含 `database_url_secret` 或密码；
- `Settings(database_url=...)`、`DATABASE_URL` 环境别名、`settings.database_url`
  属性与 `model_copy` 均正常；
- 配置校验异常不包含完整 URL 或凭据。

## R2F-E. P2-02-R2：子进程隔离复核

`migrated_db` 与 `checkpoint_ready` 子进程显式设置 `DATABASE_URL` 为 pgserver 临时
测试库，并继承 `JWT_SECRET_KEY`、`TASKFORGE_QWEN_ENABLED=false`、
`TASKFORGE_QWEN_API_KEY=""`；Alembic 只读 `database_url`，Checkpoint CLI 只使用
Checkpoint/DB 配置，不使用 Redis/Qwen。子进程不继承 `Settings.model_config["env_file"]
= None`，可能读取 `.env` 的非安全字段，但未发现实际使用真实数据库、Redis 或 Qwen 的
风险，因此本轮不扩大修改范围，记录为 P3 测试隔离债务。

## R2F-F. CORS 回归

新增生产 Middleware 检查用例，确认 `create_app(settings)` 的 `CORSMiddleware`
`allow_origins` 与 `settings.cors_origins_list` 完全一致，`allow_origin_regex=None`，
`allow_credentials=True`；既有 localhost/loopback/unspecified 负向用例保持通过。
未启动真实服务，未做 DNS 查询。

## R2F-G. 测试与门禁

| 命令 | 结果 |
|---|---|
| 专项 `test_settings.py + test_startup_security.py + test_security.py` | **99 passed** |
| 全量 `uv run --locked pytest -q` | **890 passed, 2 warnings in 611.84s**，exit 0 |
| `uv run --locked ruff check .` | All checks passed |
| `uv run --locked ruff format --check .` | 232 files already formatted |
| `uv run --locked mypy app` | Success: no issues found in 123 source files |
| `uv lock --check` | Resolved 102 packages |
| `git diff --check` | 通过（仅 LF/CRLF 提示） |

## R2F-H. 剩余风险

1. **P3 子进程隔离**：Alembic/Checkpoint 子进程可能读取 `.env` 非安全字段；未发现
   真实数据库/Redis/Qwen 使用。
2. **P3 非标准 IPv4 CORS 表示**：`127.1`、`2130706433` 等被 Settings 接受，但浏览器
   WHATWG 会规范化，Starlette 精确匹配不会放行；未发现实际 CORS 绕过。
3. **P3 文档债**：`docs/SECURITY.md` 仍写 `jwt_secret_key: str`；README 快速开始未
   提示生成 JWT Secret；`.env.example` CORS 注释未提 unspecified。
4. **P3 管理员 CLI/`--lifespan off`**：不执行 `validate_security()`，属运行纪律边界。
5. **P3 测试覆盖**：子进程 `.env` 隔离与生产 Middleware Origin 的完整矩阵仍可加强。
6. **P2 说明**：`Settings.database_url` 属性会向显式调用方返回真实 URL（这是连接所需）；
   本轮保证的是 repr/str/model_dump 不泄露，不阻止业务代码主动读取。

## R2F-I. 最终状态

**03-A-R2-FIX = REPAIR_COMPLETE — READY_FOR_INDEPENDENT_REVIEW（未 CLOSED）**。

不执行 Git 归档，不进入 03-B；等待下一轮独立复核。

---

# Phase 03-A-R3 — 独立复核与最终归档

> 状态：**03-A-R3 = PASS**。本段是 R3 只读复核的最终记录；代码交付与外部凭据安全
> 事件分别记录，不得混淆。

## R3-A. 独立复核结论

- R3 专项：`test_settings.py + test_startup_security.py + test_security.py` **99 passed**。
- 历史全量（R2-FIX）：**890 passed, 2 warnings in 611.84s**；R3 未重跑全量。
- Ruff / Ruff Format / mypy / `uv lock --check` / `git diff --check` 均通过。
- Fragment Query 绕过已修复；SQLAlchemy 2.0.58 / asyncpg 0.30.0 最终连接参数验证
  显示 `#?host=evil` 在 Dialect 层会覆盖 host，但生产校验在资源初始化前拒绝。
- `database_url_secret` 的 repr/str/model_dump/model_dump_json 均不泄露密码；
  `Settings(database_url=...)`、环境变量别名、兼容属性、`model_copy`（含 SQLAlchemy
  URL 对象）与 Database 初始化均可工作。
- JWT、ENVIRONMENT、CORS、启动顺序无回归；CORS Middleware 与 Settings 使用同一
  `allow_origins` 列表，`allow_origin_regex=None`。

## R3-B. 最终阶段状态

| 阶段 | 状态 |
|---|---|
| 03-A-R1 | **CLOSED** |
| 03-A-R2-FIX | **CLOSED** |
| 03-A-R3 | **PASS** |
| 03-A 工程验收 | **CLOSED**（以本轮归档提交成功为前提） |
| 03-B | **READY_TO_START** |

## R3-C. 外部凭据安全事件（独立记录，未关闭）

- R3 兼容性探测曾出现一次未显式 `_env_file=None` 的 `Settings.model_validate`，
  意外触发默认 dotenv 加载；终端曾出现一个环境 URL。
- 该 URL 是否包含真实凭据及凭据轮换状态**尚待用户确认**。
- 不重新读取、搜索或输出该 URL；不得把该值写入提交、日志或文档。
- 该外部凭据安全事件**未关闭**，不得宣称已轮换或已关闭；代码归档成功不等于凭据
  安全事件关闭。

## R3-D. 遗留风险

1. 子进程 Alembic/Checkpoint 仍可能读取 `.env` 非安全字段（P3）。
2. 管理员 CLI 与 `uvicorn --lifespan off` 不执行启动校验（P3 运行纪律）。
3. `Settings.database_url` 兼容属性会向显式连接代码返回真实 URL；直接以
   `SecretStr` 赋值该属性会得到掩码字符串，属非标准赋值方式的兼容性边缘（P3）。
4. `model_dump()` 为脱敏排除数据库 URL，`Settings.model_validate(settings.model_dump())`
   不会恢复该字段；内部未发现此类 round-trip 调用（P3）。
5. `docs/SECURITY.md`、`README.md`、`.env.example` 存在文档债（P3）。
6. 非标准 IPv4 CORS 表示被 Settings 接受，但浏览器规范化后不会匹配精确 allowlist；
   未发现实际 CORS 绕过（P3）。

**03-A 工程验收 = CLOSED — 03-B = READY_TO_START。**