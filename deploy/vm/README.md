# TaskForge AI — Linux VM 基础设施部署

本目录提供 TaskForge AI 在 Linux 虚拟机上**独立的** PostgreSQL 与 Redis 实例，
与虚拟机上已有的 MySQL、共享 Redis（6379/6381/6382）、Milvus 完全隔离。

| 组件 | 容器名 | 镜像 | Host 端口 | Volume |
|---|---|---|---|---|
| PostgreSQL | `taskforge-postgres` | `postgres:16` | `192.168.82.100:5432` | `taskforge-postgres-data` |
| Redis | `taskforge-redis` | `redis:7` | `192.168.82.100:6383` | `taskforge-redis-data` |

- 仅绑定 VM 的 LAN 接口 `192.168.82.100`（由 `VM_BIND_IP` 控制），不绑定 `0.0.0.0`/公网。
- 独立 bridge 网络 `taskforge-net`。
- 均为 `restart: unless-stopped`，数据持久化到独立命名 Volume。
- **不会**创建、修改、重启或删除其他项目的容器与 Volume。

## 1. 准备

```bash
# 在虚拟机终端执行
cd /opt                      # 或任意部署目录
mkdir -p taskforge-vm && cd taskforge-vm
```

将仓库中的以下文件复制到该目录（或直接在此目录 `git clone` 仓库后 `cd deploy/vm`）：

- `docker-compose.yml`
- `.env.example` → 复制为 `.env`

```bash
cp .env.example .env
# 生成强随机密码（不提交到 Git）
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # PostgreSQL
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # Redis
# 编辑 .env，写入上面生成的两个密码
vi .env
chmod 600 .env
```

> 安全要求：`POSTGRES_PASSWORD` 与 `REDIS_PASSWORD` 必须不同且足够强。`.env` 权限设为 `600`。

## 2. 启动 / 停止

```bash
# 启动（后台）
docker compose -f docker-compose.yml --env-file .env up -d

# 查看状态（应看到 taskforge-postgres / taskforge-redis 为 healthy）
docker compose -f docker-compose.yml ps

# 停止（保留数据）
docker compose -f docker-compose.yml down

# 停止并删除容器但保留 Volume（数据仍在）
docker compose -f docker-compose.yml down --volumes=false
```

> 如需彻底删除 TaskForge 数据（**谨慎**，仅影响 TaskForge）：
> `docker compose -f docker-compose.yml down -v`

## 3. 健康检查

```bash
# 容器健康状态
docker inspect --format '{{.Name}} {{.State.Health.Status}}' taskforge-postgres taskforge-redis

# PostgreSQL 就绪
docker exec taskforge-postgres pg_isready -U taskforge -d taskforge

# PostgreSQL 连通查询
docker exec -e PGPASSWORD="$POSTGRES_PASSWORD" taskforge-postgres \
  psql -U taskforge -d taskforge -c "SELECT version();"

# Redis PING（需密码）
docker exec taskforge-redis redis-cli -a "$REDIS_PASSWORD" ping   # 期望 PONG
```

从宿主机（Windows）验证 TCP：

```powershell
Test-NetConnection 192.168.82.100 -Port 5432
Test-NetConnection 192.168.82.100 -Port 6383
```

> TCP 可达仅代表端口映射正常；应用层验收需完成下文“应用连接验证”。

## 4. 应用连接验证

在 Windows 开发机 `backend/` 目录：

```bash
# 1) 执行迁移（会创建表结构）
uv run alembic upgrade head

# 2) 启动后端并检查健康端点
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
# 另开终端：
curl http://127.0.0.1:8000/health/ready
# 期望：200 {"status":"ready","checks":{"postgres":"ok","redis":"ok"}}
```

`backend/.env` 需包含：

```dotenv
DATABASE_URL=postgresql+asyncpg://taskforge:<POSTGRES_PASSWORD>@192.168.82.100:5432/taskforge
REDIS_URL=redis://192.168.82.100:6383/0
# 注意：后端读取的是命名空间变量 TASKFORGE_REDIS_PASSWORD，而非通用 REDIS_PASSWORD。
# 宿主机/共享环境常已存在 REDIS_PASSWORD（属于其他项目），若不命名空间化会被误用。
TASKFORGE_REDIS_PASSWORD=<REDIS_PASSWORD>
```

> 变量区分：`deploy/vm/.env` 中的 `REDIS_PASSWORD` 用于容器 `--requirepass`；
> 后端 `backend/.env` 使用 `TASKFORGE_REDIS_PASSWORD`（两者值需一致）。

## 5. 数据备份与恢复

PostgreSQL：

```bash
# 备份（自定义格式）
docker exec -e PGPASSWORD="$POSTGRES_PASSWORD" taskforge-postgres \
  pg_dump -U taskforge -d taskforge -Fc -f /tmp/taskforge.dump
docker cp taskforge-postgres:/tmp/taskforge.dump ./taskforge-$(date +%Y%m%d).dump

# 恢复
docker cp ./taskforge-YYYYMMDD.dump taskforge-postgres:/tmp/restore.dump
docker exec -e PGPASSWORD="$POSTGRES_PASSWORD" taskforge-postgres \
  pg_restore -U taskforge -d taskforge --clean --if-exists /tmp/restore.dump
```

Redis（AOF 已开启；可手动触发快照）：

```bash
docker exec taskforge-redis redis-cli -a "$REDIS_PASSWORD" BGSAVE
# 数据位于 Volume：taskforge-redis-data（可对 Volume 做宿主机级快照/备份）
```

## 6. 故障排查

| 现象 | 排查 |
|---|---|
| 端口不通 | `docker compose ps`；确认容器绑定 `192.168.82.100:5432/6383`；检查 VM 防火墙 |
| `password authentication failed` | `.env` 中密码与 `backend/.env` 是否一致；密码特殊字符需 URL 编码 |
| Redis `NOAUTH` | 确认 `REDIS_PASSWORD` 与容器 `--requirepass` 一致 |
| 健康检查 unhealthy | `docker logs taskforge-postgres` / `docker logs taskforge-redis` |
| 端口被占用 | 确认 5432/6383 未被其他服务占用（当前 VM 上均空闲） |

## 7. 安全边界

- 仅绑定 LAN 接口，未暴露公网。
- 独立凭据，不复用其他项目 Redis 密码。
- `.env` 权限 `600` 且被 `.gitignore` 排除。
- 不触碰 `mysql8`、`redis`、`sales-pilot-*`、`milvus-*`。