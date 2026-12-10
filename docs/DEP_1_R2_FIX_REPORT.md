# TaskForge AI — DEP-1-R2 最终问题修复报告

> 阶段：`DEP-1-R2 = PASS`；`DEP-1` 整体 = `PARTIAL`（待 DEP-2 在大阪 ARM64 服务器完成真实 Docker 构建与 `docker compose` 验收）。
> 基线：`main` / `ea0f314b3dce623801114ad3fd2e08e19b61145e`；暂存区为空；未执行任何 Git 写操作、远程 SSH 或容器运行。

---

## A. Git 基线与变更路径

- **Branch / HEAD**：`main` / `ea0f314b3dce623801114ad3fd2e08e19b61145e`
- **暂存区**：空（`git diff --cached --stat` 为空）
- **DEP-1-R2 实际修改路径**：
  - `frontend/nginx.conf`（关闭 `REV-P2-01`）
  - `backend/app/core/config.py`（关闭 `REV-P2-02`）
  - `deploy/prod/docker-compose.yml`（关闭 `REV-P2-03`）
  - `deploy/prod/.env.example`（同步 `REV-P2-02` 配置注释）
  - `docs/DEPLOYMENT_RUNBOOK.md`（更新双层 404 验收说明，并登记 `REV-P2-04` 公网 HTTPS 前置门禁）
  - `backend/tests/unit/test_settings.py`、`backend/tests/unit/test_startup_security.py`（补齐负向环境变量与静态部署契约断言）
  - `docs/DEP_1_R2_FIX_REPORT.md`（新增本报告）

---

## B. 三项 P2 修复详情

### 1. REV-P2-01：Edge Nginx 生产 API 文档路径显式 404

- **根因**：FastAPI 在生产环境已关闭 `/docs`、`/redoc`、`/openapi.json`，但 `frontend/nginx.conf` 原本未单独拦截这三个路径，导致请求落入 `location /` 的 SPA `try_files $uri $uri/ /index.html` 回退并返回 HTTP `200`。
- **修复**：在 `frontend/nginx.conf` 中新增最高优先级的精确匹配（`location = ...`），对 `/docs`、`/docs/`、`/docs/oauth2-redirect`、`/redoc`、`/redoc/`、`/openapi.json` 直接 `return 404;`，不触碰 `/api/`、`/health/`、SSE 正则 `^/api/v1/runs/[^/]+/stream$` 及既有 Vue Router 路由。同时更新 `docs/DEPLOYMENT_RUNBOOK.md` 第 9 节为 Edge + Backend 双层 404 验收。

### 2. REV-P2-02：Redis 生产密码环境变量严格限定 `TASKFORGE_REDIS_PASSWORD`

- **根因**：`Settings.model_config` 启用了 `populate_by_name=True`（其他带 `validation_alias` 字段的构造所必需），当底层字段名为 `redis_password` 时，Pydantic Settings 在未设置 `TASKFORGE_REDIS_PASSWORD` 的情况下会回退读取宿主环境或 `.env` 中的通用 `REDIS_PASSWORD`。
- **修复**：在不改动全局 `populate_by_name=True` 的前提下，将 `Settings` 底层字段命名为 `taskforge_redis_password`（`validation_alias="TASKFORGE_REDIS_PASSWORD"`、`repr=False`、`exclude=True`），使字段名与环境变量别名完全一致，彻底阻断从环境变量或 `.env` 回退读取 `REDIS_PASSWORD`；同时通过 `__init__`、`@property redis_password` 与 `model_copy` 保持 Python 调用侧 `redis_password` 完全兼容。

### 3. REV-P2-03：消除 Compose Redis 健康检查命令行密码暴露

- **根因**：`deploy/prod/docker-compose.yml` 原健康检查使用 `redis-cli -a "$$TASKFORGE_REDIS_PASSWORD" ping`，密码在短生命周期子进程 `argv` 中可见并伴随 CLI 告警。
- **修复**：改为 `REDISCLI_AUTH="$$TASKFORGE_REDIS_PASSWORD" redis-cli ping | grep -q PONG`，不通过 `redis-cli` 命令行参数传递明文密码，保持 `interval: 10s`、`timeout: 5s`、`retries: 10`、`--appendonly yes`、`--requirepass` 与持久化卷不变。

---

## C. REV-P2-04 延后治理说明

当前冻结部署形态为大阪 `127.0.0.1:8080` + SSH 隧道访问，不提供公网多用户访问，本轮不开启 `--proxy-headers`。已在 `docs/DEPLOYMENT_RUNBOOK.md` 第 15 节正式登记开放公网 HTTPS 前的必做安全门禁：

1. 启用 Uvicorn `--proxy-headers`；
2. 通过 `--forwarded-allow-ips` 严格限制可信反向代理 IP/CIDR（严禁 `--forwarded-allow-ips=*`）；
3. 验证外部客户端伪造 `X-Forwarded-For` / `X-Real-IP` 不可绕过或污染真实地址识别；
4. 验证 `IPRateLimitMiddleware` 按真实客户端 IP 独立限流生效。

---

## D. 测试与静态门禁

- **聚焦安全与部署契约测试**（本轮新执行）：`uv run --locked pytest tests/unit/test_settings.py tests/unit/test_startup_security.py -q` → **195 passed**（含仅设 `REDIS_PASSWORD` 时的 OS 环境/dotenv 负向拒绝测试、启动前 fail-closed 测试、Nginx 精确 404 静态断言、`REDISCLI_AUTH` 无 `-a` 断言）。
- **后端静态门禁**（本轮新执行）：`ruff check .` 通过、`ruff format --check .`（309 files）通过、`mypy app`（144 source files）通过。
- **部署静态校验**（本轮新执行）：Compose YAML 结构、`REDISCLI_AUTH`、端口与卷隔离、`nginx:1.30.9-alpine` 标签、3 处 `.dockerignore`、`git diff --check` 全部通过（本机无 Docker CLI，未伪造 `nginx -t` 或 `docker compose config` 实机执行）。
- **前端生产构建**（本轮新执行）：`cd frontend && npm run build` → **通过**（2701 modules，3.93s）。
- **后端全量测试**（DEP-1 历史证据，本轮未重跑）：**1510 passed / 20 skipped / 3 warnings**。

---

## E. 剩余风险

- **P0（上线门禁）**：Phase 03-A / 04-A 历史凭据安全事件仍未关闭，正式上线前须完成 Qwen API Key、PG 凭据、Redis 密码、`JWT_SECRET_KEY` 轮换并确认旧凭据吊销。
- **P1（待 DEP-2 实测）**：本机无 Docker CLI / Buildx，真实 `docker compose config`、`nginx -t` 与 `linux/arm64` 镜像构建待 DEP-2 在大阪服务器上机验证。
- **P2（延后门禁）**：`REV-P2-04`（公网 HTTPS 多用户暴露前的 `--proxy-headers` 与可信代理网段治理）及生产备份恢复实操演练。
- **P3（非阻断）**：Redis 生产密码最小长度策略增强、主/次版本基础镜像补丁或 digest 锁定、Edge 健康检查 `--spider` 微调。
