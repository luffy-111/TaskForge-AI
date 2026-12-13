# TaskForge AI — 生产部署运行手册（Oracle Osaka ARM64）

> 适用形态：单实例、单 Uvicorn Worker、内网 SSH 隧道访问（Windows → VMISS Tokyo → Oracle Osaka `127.0.0.1:8081`）。
> 隔离原则：与同机既有 ShopPilot AI 完全隔离（独立目录、独立 Compose Project、独立网络与数据卷），绝不触碰 `/opt/shoppilot` 或其任何容器、镜像、卷与网络。
> 安全约束：不开放公网 80/443/5432/6379/8000；不修改 UFW；不修改 OCI Security List。

---

## P0 上线门禁：历史凭据安全事件轮换要求

**Phase 03-A / 04-A 历史外部凭据安全事件尚未关闭。**

在正式接入生产流量（或启用真实 Qwen 模型调用）前，负责人**必须**独立完成以下全部四类凭据的全新生成与历史凭据轮换，并书面确认旧凭据已失效或吊销：

1. **Qwen API Key（`TASKFORGE_QWEN_API_KEY`）**：吊销历史 Key，签发新的生产专用 Key。
2. **PostgreSQL 生产凭据（`POSTGRES_USER`、`POSTGRES_PASSWORD`、`DATABASE_URL`）**：禁止使用 `taskforge` 用户名或任何历史/本地密码。
3. **Redis 生产密码（`TASKFORGE_REDIS_PASSWORD`）**：生成独立强随机密码，不得复用其他项目密码。
4. **JWT 签名密钥（`JWT_SECRET_KEY`）**：生成全新 `>= 32` UTF-8 字节的高熵随机密钥。

> 严禁复制本地开发 `.env`、历史测试凭据或模板占位符到生产环境。

---

## 1. 服务器目录准备

在大阪服务器（`dev-server-osaka`，`ubuntu` 用户）上准备独立目录：

```bash
sudo mkdir -p /opt/taskforge /srv/backups/taskforge
sudo chown ubuntu:ubuntu /opt/taskforge /srv/backups/taskforge
chmod 750 /opt/taskforge /srv/backups/taskforge
```

将目标归档版本的仓库代码同步至 `/opt/taskforge`（不得修改 `/opt/shoppilot`）。

---

## 2. 生产环境变量配置

复制生产模板（绝不提交真实 `.env`）：

```bash
cd /opt/taskforge
cp deploy/prod/.env.example deploy/prod/.env
chmod 600 deploy/prod/.env
```

关键配置核对：

- `ENVIRONMENT=production`、`DEBUG=false`
- `BODY_LIMIT_ENABLED=true`、`RATE_LIMIT_ENABLED=true`
- `CORS_ORIGINS=`（同源部署留空）
- `POSTGRES_USER` 必须为非 `taskforge` 的专用生产用户名，且与 `DATABASE_URL` 完全一致
- `DATABASE_URL` 主机为 `postgres:5432`，不得附带 `user`/`password`/`host`/`port`/`dbname` 等覆盖类 Query 参数，不得包含 `#` 片段
- `REDIS_URL=redis://redis:6379/0`，密码**仅**通过 `TASKFORGE_REDIS_PASSWORD` 配置（通用 `REDIS_PASSWORD` 会被忽略且无法通过生产启动安全校验）
- `TASKFORGE_CHECKPOINT_SETUP_ON_STARTUP=false`（保持关闭，由第 6 步显式初始化）
- `TASKFORGE_RUNTIME_ENABLED` 与 `TASKFORGE_QWEN_ENABLED`：在完成历史 Key 轮换并填入新 `TASKFORGE_QWEN_API_KEY` 前，可先保持 `TASKFORGE_QWEN_ENABLED=false`、`TASKFORGE_RUNTIME_ENABLED=false` 完成基础设施与认证冒烟，再显式开启

---

## 3. 密钥生成及权限设置

在大阪服务器受信任终端中本地生成强随机密钥（使用 URL-safe 字符集，避免 `DATABASE_URL` 转义问题）：

```bash
python3 -c 'import secrets; print("JWT_SECRET_KEY=" + secrets.token_urlsafe(48))'
python3 -c 'import secrets; print("POSTGRES_PASSWORD=" + secrets.token_urlsafe(32))'
python3 -c 'import secrets; print("TASKFORGE_REDIS_PASSWORD=" + secrets.token_urlsafe(32))'
```

将生成结果写入 `/opt/taskforge/deploy/prod/.env`，确保：

- `DATABASE_URL` 中的用户名、密码、库名与 `POSTGRES_USER`、`POSTGRES_PASSWORD`、`POSTGRES_DB` 一致；
- 文件权限严格为 `600`（`ls -l /opt/taskforge/deploy/prod/.env` 显示 `-rw-------`）；
- 不在 shell 历史、工单、聊天或日志中留存明文密钥。

---

## 4. 构建镜像并启动 PostgreSQL / Redis

先构建生产镜像并仅启动数据库与缓存：

```bash
cd /opt/taskforge
docker compose -f deploy/prod/docker-compose.yml --env-file deploy/prod/.env build
docker compose -f deploy/prod/docker-compose.yml --env-file deploy/prod/.env up -d postgres redis
```

等待两者均达到 `healthy`：

```bash
docker compose -f deploy/prod/docker-compose.yml ps
```

---

## 5. 数据库 Migration

在启动 Backend 前，先执行 Alembic 迁移至最新 Head（`0007_data_retention`）：

```bash
cd /opt/taskforge
docker compose -f deploy/prod/docker-compose.yml --env-file deploy/prod/.env \
  run --rm --no-deps backend alembic upgrade head
```

确认迁移版本：

```bash
docker compose -f deploy/prod/docker-compose.yml --env-file deploy/prod/.env \
  run --rm --no-deps backend alembic current
```

预期输出包含 `0007_data_retention (head)`。

---

## 6. LangGraph Checkpoint 初始化

> **重要说明**：生产默认 `TASKFORGE_CHECKPOINT_SETUP_ON_STARTUP=false`，应用启动时只校验 Checkpoint Schema 是否存在，**不会自动建表**。必须先完成第 5 步数据库 Migration 和本步骤 Checkpoint Schema 初始化，再正式启动 Backend，否则 Backend 启动与 `/health/ready` 将 fail-closed 拒绝服务。

执行官方 Checkpoint 建表 CLI：

```bash
cd /opt/taskforge
docker compose -f deploy/prod/docker-compose.yml --env-file deploy/prod/.env \
  run --rm --no-deps backend python -m app.agent.checkpoint_cli setup
```

---

## 7. 启动 Backend

```bash
cd /opt/taskforge
docker compose -f deploy/prod/docker-compose.yml --env-file deploy/prod/.env up -d backend
```

确认 Backend 进入 `healthy` 状态（单进程、单 Worker、`lifespan` 启用）：

```bash
docker compose -f deploy/prod/docker-compose.yml ps backend
```

---

## 8. 启动 Nginx（Edge / Vue 3 前端）

```bash
cd /opt/taskforge
docker compose -f deploy/prod/docker-compose.yml --env-file deploy/prod/.env up -d edge
docker compose -f deploy/prod/docker-compose.yml ps
```

---

## 9. 健康检查与安全边界验收

在大阪服务器本机执行：

```bash
# 1. 存活与就绪探针（通过 Edge 反代）
curl -fsS http://127.0.0.1:8081/health/live
curl -fsS http://127.0.0.1:8081/health/ready

# 2. 确认生产 API 文档在 Edge 与 Backend 双层全部关闭（均应返回真实 HTTP 404，而非 SPA index.html）
for p in /docs /docs/ /redoc /redoc/ /openapi.json; do
  code=$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:8081${p}")
  echo "edge ${p} -> HTTP ${code}"
done
docker compose -f deploy/prod/docker-compose.yml --env-file deploy/prod/.env exec -T backend \
  python -c "
import urllib.request, urllib.error
for p in ('/docs', '/redoc', '/openapi.json'):
    try:
        urllib.request.urlopen('http://127.0.0.1:8000' + p, timeout=4)
        raise SystemExit(f'UNEXPECTED 200 on {p}')
    except urllib.error.HTTPError as e:
        print(f'backend {p} -> HTTP {e.code}')
        assert e.code == 404
"

# 3. 确认 TaskForge 仅暴露 127.0.0.1:8081，PG/Redis/Backend 无宿主机端口映射
ss -lntup | grep -E ':(8081|5432)\b'
docker compose -f deploy/prod/docker-compose.yml ps
```

预期：
- `/health/ready` 返回 HTTP `200`，`postgres`、`redis`、`checkpoint` 均为 `"ok"`；
- `/docs`、`/redoc`、`/openapi.json` 均为 HTTP `404`；
- 宿主机仅见 `127.0.0.1:8081`（不见 `0.0.0.0:8081` 或 `:5432`），`docker compose ps` 中 `postgres`/`redis`/`backend` 均无宿主机端口映射。

---

## 10. SSH 隧道访问

不开放公网端口。在 Windows 本机通过既有 SSH 中转别名 `osaka-via-tokyo`（Windows → VMISS Tokyo → Oracle Osaka）将大阪 `127.0.0.1:8081` 映射至本机（例如 `127.0.0.1:18081`）：

```powershell
ssh -N -L 127.0.0.1:18081:127.0.0.1:8081 osaka-via-tokyo
```

随后在本机浏览器访问 `http://127.0.0.1:18081/`。

---

## 11. 数据备份

使用仓库自带脚本手工执行（本阶段不自动安装 cron 或 systemd timer）：

```bash
chmod +x /opt/taskforge/deploy/prod/scripts/backup-postgres.sh
/opt/taskforge/deploy/prod/scripts/backup-postgres.sh
```

脚本特性：
- `umask 077`（备份文件仅属主可读）；
- 密码不出现在宿主机命令行参数中；
- 写临时文件并经 `gzip -t` 校验后原子重命名为 `/srv/backups/taskforge/taskforge-<UTC时间戳>.sql.gz`，同时输出 `.sha256`；
- 自动清理超过 `RETENTION_DAYS`（默认 14 天）的历史备份。

---

## 12. 数据恢复

> 恢复前请先校验 SHA-256，并在停服窗口内操作。

```bash
cd /opt/taskforge
BACKUP_FILE="/srv/backups/taskforge/taskforge-<TIMESTAMP>.sql.gz"

# 1. 校验完整性
sha256sum -c "${BACKUP_FILE}.sha256"

# 2. 停止应用流量与后台 Runtime
docker compose -f deploy/prod/docker-compose.yml --env-file deploy/prod/.env stop edge backend

# 3. 恢复至 PostgreSQL
gunzip -c "${BACKUP_FILE}" | docker compose -f deploy/prod/docker-compose.yml --env-file deploy/prod/.env \
  exec -T postgres sh -lc 'PGPASSWORD="$POSTGRES_PASSWORD" psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'

# 4. 校验迁移与 Checkpoint 状态后重启
docker compose -f deploy/prod/docker-compose.yml --env-file deploy/prod/.env \
  run --rm --no-deps backend alembic current
docker compose -f deploy/prod/docker-compose.yml --env-file deploy/prod/.env up -d backend edge
```

---

## 13. 更新与回滚

### 标准更新流程

1. 先执行第 11 步备份数据库。
2. 在 `/opt/taskforge` 检出目标版本提交，核对 `deploy/prod/.env.example` 是否有新增必需项。
3. 重新构建镜像：`docker compose -f deploy/prod/docker-compose.yml --env-file deploy/prod/.env build`。
4. 如有新迁移，先停 `edge` / `backend`，执行 `alembic upgrade head` 与（如有变更）`checkpoint_cli setup`。
5. 启动 `backend` 并等待 `healthy`，再启动 `edge` 执行第 9 步验收。

### 回滚流程

1. 停止 `edge` 与 `backend`。
2. 切回上一个已验证提交并重新构建旧版本镜像。
3. 若升级包含破坏性 Schema 变更，按第 12 步从升级前备份恢复数据库（避免未经验证的在线 `alembic downgrade`）。
4. 重启 `backend` 与 `edge` 并复核 `/health/ready`。

---

## 14. 故障排查

| 现象 | 排查命令与常见原因 |
|---|---|
| Backend 启动即退出（`SecurityConfigurationError`） | `docker compose -f deploy/prod/docker-compose.yml logs --tail=100 backend`。常见原因：`.env` 中仍有占位符/默认密码、`POSTGRES_USER=taskforge`、`TASKFORGE_REDIS_PASSWORD` 为空、`JWT_SECRET_KEY` 不足 32 字节、`DEBUG=true` 或 `CORS_ORIGINS` 非 HTTPS |
| `/health/ready` 返回 `503` 且 `checkpoint: unavailable` | 未执行第 6 步 `python -m app.agent.checkpoint_cli setup`，或 `DATABASE_URL` 包含非法 libpq Query 参数 |
| SSE 实时流过早断开或延迟缓冲 | 检查 `frontend/nginx.conf` 中 `location ~ ^/api/v1/runs/[^/]+/stream$` 的 `proxy_buffering off` 与 `proxy_read_timeout 960s`；核对 `backend` 日志中 `sse` 项 |
| 账号禁用/数据保留维护 | 严禁直接修改业务表；通过 `docker compose -f deploy/prod/docker-compose.yml --env-file deploy/prod/.env exec backend python -m app.cli.maintenance ...` 执行（默认 Dry Run），详见 [docs/MAINTENANCE_RUNBOOK.md](./MAINTENANCE_RUNBOOK.md) |
| 容器优雅停机超时 | Backend `CMD` 配置 `--timeout-graceful-shutdown 40`，Compose `stop_grace_period: 50s`，确保大于 `TASKFORGE_SHUTDOWN_TIMEOUT_SECONDS=30` |

---

## 15. 公网 HTTPS 接入与安全治理方案（DEP-2B / REV-P2-04）

当前 DEP-2A 生产形态为**内网 `127.0.0.1:8081` + SSH 隧道访问**（`TASKFORGE_PROXY_HEADERS_ENABLED=false`、`TASKFORGE_PUBLIC_REGISTRATION_ENABLED=false`）。未来在 DEP-2B-2 接入公网域名 `task.wgqiang.com` 时，必须严格按以下修正后的多层安全边界实施：

### 15.1 目标链路（不经过 ShopPilot Native Nginx）

`Client -> Cloudflare (Full Strict) -> Tokyo Nginx (443) -> WireGuard wg0 (10.66.0.1 -> 10.66.0.2:8081) -> TaskForge Edge (172.28.240.10) -> FastAPI`

### 15.2 四项关键安全边界

1. **Cloudflare 原始连接校验（A1）**：东京模板 [deploy/prod/nginx/tokyo-task.wgqiang.com.conf.example](../deploy/prod/nginx/tokyo-task.wgqiang.com.conf.example) 通过 `geo $realip_remote_addr $taskforge_cf_peer` 对**原始 TCP 对端 IP**（而非被 `real_ip` 改写后的 `$remote_addr`）校验 Cloudflare 官方 CIDR，非 Cloudflare 直连立即返回 `403`；仅对合法 Cloudflare 对端启用 `real_ip_header CF-Connecting-IP;` 并**覆写** `X-Forwarded-For $remote_addr`。
2. **Docker 端口与 `DOCKER-USER` 访问边界（A2）**：Docker 发布端口经 `nat PREROUTING` 与 `filter FORWARD` 绕过宿主机 UFW `INPUT`。因此 `10.66.0.2:8081:80` 仅存于显式 opt-in 覆盖文件 [deploy/prod/docker-compose.public-wg.yml](../deploy/prod/docker-compose.public-wg.yml) 中（默认不生效）；DEP-2B-2 启用时须同时配置大阪 UFW `wg0` 规则与 `DOCKER-USER` 链，仅放行来自 `wg0` 且源 IP 为 `10.66.0.1` 的包访问 Edge 80 端口，丢弃其他来源。
3. **Edge 可信来源最小化（A3）**：默认 [frontend/nginx.conf](../frontend/nginx.conf) 不信任任何代理、直接覆写 `X-Forwarded-For $remote_addr`，并通过大小写不敏感正则 `~*^10\.66\.0\.1:https$` 仅对原始对端 `10.66.0.1` 透传 `X-Forwarded-Proto: https`（其他来源或非法协议均 fail-closed 回退为 `$scheme`）。注意：若大阪 Docker 启用 `userland-proxy`，经 `wg0` 入站的连接在容器内看到的 `$realip_remote_addr` 可能被改写为网桥网关；本配置保持 fail-closed，**严禁**为兼容而无条件信任 Docker 网关 `172.x.x.1`。DEP-2B-2 实机须先抓包/查 Nginx 访问日志确认容器内实际对端 IP 为 `10.66.0.1`（必要时评估关闭 `userland-proxy` 或采用受控转发），确认后再挂载 [deploy/prod/nginx/edge-wg-realip.conf.example](../deploy/prod/nginx/edge-wg-realip.conf.example)。
4. **固定 Edge 单 IP 与网络切换（A4）**：`docker-compose.public-wg.yml` 为 `taskforge_internal` 分配独立 `/24` 子网 `172.28.240.0/24`（避开大阪既有 `172.17-172.20/16`）并固定 Edge 为单 IP `172.28.240.10`；Backend 通过 `TrustedProxyHeadersMiddleware` 仅信任 `TASKFORGE_FORWARDED_ALLOW_IPS=172.28.240.10`（启动时拒绝 `*`、`/16` 与 `0.0.0.0/0`），Uvicorn 保持 `--no-proxy-headers`。
   - **零数据卷损失网络切换**：先执行 `backup-postgres.sh` 备份 → `docker compose -f deploy/prod/docker-compose.yml down`（**严禁加 `-v`**，完整保留 `taskforge_pg_data` 与 `taskforge_redis_data`）→ `docker compose -f deploy/prod/docker-compose.yml -f deploy/prod/docker-compose.public-wg.yml --env-file deploy/prod/.env up -d`。
   - **快速回滚**：东京移除 `task.wgqiang.com.conf` 软链并 `nginx -t && systemctl reload nginx`；大阪执行 `down`（不加 `-v`）并仅以基础 `deploy/prod/docker-compose.yml up -d` 恢复纯 `127.0.0.1:8081` 模式。

### 15.3 公网注册治理与迁移

- 生产环境默认 `TASKFORGE_PUBLIC_REGISTRATION_ENABLED=false`，`POST /api/v1/auth/register` 返回 HTTP `403`（错误码 `40302`）。
- 升级至本版本后须执行 `alembic upgrade head`（升级至 `0008_account_create_audit`），再使用 `python -m app.cli.maintenance account create-user` 受控开户。

### 15.4 公网多层 SSE 验收计划（待 DEP-2B-2 实机验证）

- 心跳与超时对齐：`Backend 心跳 30s < Cloudflare 空闲 100s < Backend 最大连接 900s < Edge 960s = Tokyo 960s`；Cloudflare 需对 `/api/*` 关闭缓存与内容转换。
- 实机验收必须覆盖：公网 HTTPS 下实时事件首字节无缓冲到达、跨 100s 心跳保活不触发 524、主动断连后 `Last-Event-ID` 续传去重及 REST 权威同步。**在完成公网实机验证前，不得宣称公网 SSE 已通过验收。**
