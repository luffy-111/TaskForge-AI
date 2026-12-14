# TaskForge AI 开发规范文档

开工和授权边界见[根目录协作入口](../AGENTS.md)。本页维护实现约束和验证命令，
不记录当前批次、线上版本或一次性的真实调用额度。变更历史以 Git 和对应报告为准。
代码片段仅说明做法；模块名、配置、依赖和脚本以目标提交中的实现及锁文件为准。

## 一、目录结构

| 位置 | 职责 |
|---|---|
| `backend/app/api/`、`schemas/` | HTTP 路由、认证依赖、请求与响应模型 |
| `backend/app/services/`、`repositories/`、`models/` | 编排与事务、数据隔离、数据库模型 |
| `backend/app/agent/`、`providers/` | LangGraph 执行与恢复、模型适配 |
| `backend/app/core/`、`backend/migrations/` | 配置与基础设施、版本化数据库变更 |
| `frontend/src/`、`frontend/mock/` | 页面与状态（§4）、仅用于开发预览的中间件 |
| `backend/tests/`、`frontend/tests/` | 测试与隔离装配；正式证据不要写回测试目录 |
| `deploy/vm/`、`deploy/prod/` | 开发虚拟机与生产部署，环境和凭据不可混用 |
| `docs/` | ADR、设计、操作手册与阶段验收报告 |

## 二、Python 规范

### 2.1 基础要求

使用 uv 管理 `.venv`。在 `backend/` 用 `uv sync --locked --extra dev` 准备开发依赖。
当前 Python 支持范围为 `>=3.11,<3.13`；以 [pyproject.toml](../backend/pyproject.toml)
及 [uv.lock](../backend/uv.lock) 为准，不复制第二份依赖清单或另建 requirements 文件。

### 2.2 配置来源

依赖、构建、Ruff、mypy 和 pytest 直接读取项目配置。变更依赖时同步审查锁文件；
只改文档或执行测试不更新锁文件。

### 2.3 Ruff 规范

按项目配置检查和格式化，含导入排序与异步规则。只检查时不用 `--fix`，验收命令见 [§7](#verify)。

### 2.4 mypy 规范

启用 strict；函数必须标注类型，不返回未受约束的 Any。

### 2.5 异步编程规范

**规范要点**：

1. **统一使用 asyncio**
   - 不混用 threading 和 asyncio
   - 使用 async/await 语法

2. **数据库操作**
   - 使用 SQLAlchemy Async
   - 所有数据库操作必须 async

3. **HTTP 请求**
   - 使用 httpx.AsyncClient
   - 不使用 requests

4. **文件操作**
   - 使用 aiofiles 进行异步文件操作
   - 大文件操作在线程池中执行

5. **并发控制**
   - 使用 asyncio.Semaphore 控制并发
   - 使用 asyncio.gather 并行执行
   - 注意异常处理

   **示例**：

```python
import asyncio
from sqlalchemy.ext.asyncio import AsyncSession

async def get_user_tasks(
    session: AsyncSession,
    user_id: UUID,
) -> list[Task]:
    """获取用户任务（异步）"""
    result = await session.execute(
        select(Task).where(Task.user_id == user_id)
    )
    return list(result.scalars().all())

async def execute_steps_parallel(
    steps: list[TaskStep],
    max_parallel: int = 3,
) -> list[StepResult]:
    """并行执行步骤"""
    semaphore = asyncio.Semaphore(max_parallel)

    async def execute_with_limit(step: TaskStep) -> StepResult:
        async with semaphore:
            return await execute_step(step)

    results = await asyncio.gather(
        *[execute_with_limit(step) for step in steps],
        return_exceptions=True,
    )

    # 处理异常
    for i, result in enumerate(results):
        if isinstance(result, Exception):
            logger.error(f"Step {steps[i].id} failed: {result}")

    return results
```

### 2.6 类型注解规范

**规范要点**：

1. **所有函数必须有类型注解**
2. **使用现代类型语法**（Python 3.11+）
3. **Pydantic 模型优先**
4. **避免使用 Any**

**示例**：

```python
from typing import Literal
from uuid import UUID
from pydantic import BaseModel

# 使用现代类型语法
def get_user(user_id: UUID) -> User | None:
    ...

# 使用 Literal 限定值
def set_status(
    task_id: UUID,
    status: Literal["pending", "running", "completed"],
) -> None:
    ...

# Pydantic 模型
class TaskCreate(BaseModel):
    objective: str
    conversation_id: UUID | None = None
    config: dict | None = None

# 避免 Any
def process_data(data: dict) -> ProcessedData:  # 好
    ...

def process_data(data: Any) -> Any:  # 避免
    ...
```

### 2.7 配置管理

配置实现位于 `backend/app/core/config.py` 的 `Settings`（Pydantic Settings）：

- `env_file=(".env", "../.env")`，相对 `backend/` 工作目录解析；环境变量优先级更高。
- 密钥字段使用 `SecretStr`（如 Qwen API Key、JWT Secret），不得打印或写入日志。
- 关键配置组：
  - 数据库/Redis：`DATABASE_URL`、`REDIS_URL`、`TASKFORGE_REDIS_PASSWORD`。
  - 认证：`JWT_SECRET_KEY`、`JWT_ALGORITHM`、`ACCESS_TOKEN_EXPIRE_MINUTES`、
    `REFRESH_TOKEN_EXPIRE_DAYS`。
  - Runtime：`TASKFORGE_RUNTIME_ENABLED`、`TASKFORGE_RECOVERY_ENABLED`、
    `TASKFORGE_DISPATCHER_INTERVAL_SECONDS`、`TASKFORGE_RECOVERY_SCAN_INTERVAL_SECONDS`。
  - 执行预算：`TASKFORGE_MAX_STEPS`、`TASKFORGE_MAX_LLM_CALLS`、
    `TASKFORGE_MAX_TOOL_CALLS`、`TASKFORGE_MAX_TOOL_CALLS_PER_STEP`、
    `TASKFORGE_MAX_REPLANS`、`TASKFORGE_MAX_TOKENS`、`TASK_TIMEOUT_SECONDS`。
  - 审批：`TASKFORGE_APPROVAL_TTL_SECONDS`。
  - SSE：`TASKFORGE_SSE_*`（轮询、心跳、每用户连接上限、最长连接、发送超时等）。
  - Checkpoint：`TASKFORGE_CHECKPOINT_ENABLED`、`TASKFORGE_CHECKPOINT_SETUP_ON_STARTUP`
    与连接池/超时配置。
  - Qwen：`TASKFORGE_QWEN_*`（ENABLED、API_PROTOCOL、BASE_URL、CHAT_PATH、API_KEY、
    MODEL、TOOL_CALLING、TIMEOUT、MAX_RETRIES、MAX_OUTPUT_TOKENS）。
- 仓库/生产默认：Runtime `false`、Recovery `false`、Qwen `false`、Checkpoint `true`。
- Windows 启动使用 `uv run python -m app.run`（Selector 事件循环）；Linux 使用 `uvicorn`。
- 不得在文档或代码中写入真实 Key；本机配置使用未跟踪的 `.env`。

### 2.8 Linux VM 开发环境连接

以下是开发环境示例，不是生产地址或连接许可。开发机的 PostgreSQL 与 Redis 由 Linux 虚拟机（下列地址为文档示例，执行前请替换为实际地址：`192.0.2.10`）提供，使用**独立实例**，与 VM 上其他项目隔离。

| 组件 | 容器 | 地址 | 凭据来源 |
|---|---|---|---|
| PostgreSQL | `taskforge-postgres`（postgres:16） | `192.0.2.10:5432`，库/用户 `taskforge` | `deploy/vm/.env` 的 `POSTGRES_PASSWORD` |
| Redis | `taskforge-redis`（redis:7） | `192.0.2.10:6383` | `deploy/vm/.env` 的 `REDIS_PASSWORD` |

部署与运维见 `deploy/vm/README.md`（启动、停止、健康检查、备份）。

`backend/.env`（**不提交**）关键配置：

```dotenv
DATABASE_URL=postgresql+asyncpg://taskforge:<POSTGRES_PASSWORD>@192.0.2.10:5432/taskforge
REDIS_URL=redis://192.0.2.10:6383/0
TASKFORGE_REDIS_PASSWORD=<REDIS_PASSWORD>
```

**变量命名约束（重要）**：

- 后端**只读取 `TASKFORGE_REDIS_PASSWORD`**，不读取通用 `REDIS_PASSWORD`。
- 原因：共享开发机/VM 环境常已为其他项目设置 `REDIS_PASSWORD`（环境变量优先级高于 `.env`），若使用通用名会静默连接错误实例并在认证时失败。
- `deploy/vm/.env` 中的 `REDIS_PASSWORD` 仅用于容器 `--requirepass`，与后端变量值必须一致。

**Checkpointer 初始化（独立命令，不在每次启动执行 DDL）**：

```bash
cd backend
uv run python -m app.agent.checkpoint_cli setup   # 幂等；advisory lock 防并发
uv run python -m app.agent.checkpoint_cli check   # 只读校验
```

`checkpoint_*` 表由 LangGraph 官方 `setup()` 管理，不写入 Alembic。应用启动默认只校验表存在；本地开发可显式设置 `TASKFORGE_CHECKPOINT_SETUP_ON_STARTUP=true`。

**Windows 测试注意**：psycopg 异步模式不支持 `ProactorEventLoop`；测试/CLI 在 Windows 上使用 `WindowsSelectorEventLoopPolicy`。Windows 本地启动后端请使用 `uv run python -m app.run`（在创建事件循环前设置策略）；Linux 生产使用标准 `uvicorn app.main:app`。

**验收分层**（不可将 TCP 可达等同于连接成功）：

1. 容器健康：`docker inspect ... .State.Health.Status` 为 `healthy`。
2. 端口映射：容器仅绑定 `192.0.2.10:5432/6383`。
3. Windows TCP：`分别执行 Test-NetConnection 192.0.2.10 -Port 5432 和 Test-NetConnection 192.0.2.10 -Port 6383（使用实际开发 VM 地址）`。
4. 应用认证：通过已授权的测试库连接核验；不要用写入型迁移探测连通性。
5. 运行时：`GET /health/ready` 返回 `postgres: ok` 与 `redis: ok`。

**Qwen Provider 配置（协议示例）**：先核对[授权及凭据门禁](../AGENTS.md)。配置存在不代表授权。

- 所有变量使用 `TASKFORGE_QWEN_*` 专属命名空间，不读取其他项目的 `OPENAI_API_KEY`、
  `DASHSCOPE_API_KEY` 或 `ANTHROPIC_*`。
- 已确认接入：
  - `TASKFORGE_QWEN_API_PROTOCOL=openai_compatible`
  - `TASKFORGE_QWEN_BASE_URL=https://maas.qianwenaiapi.com/compatible-mode/v1`
  - `TASKFORGE_QWEN_CHAT_PATH=/chat/completions`
  - `TASKFORGE_QWEN_MODEL=qwen3.7-plus`
  - `TASKFORGE_QWEN_TOOL_MODEL=qwen3.7-plus`
  - `TASKFORGE_QWEN_TOOL_CALLING=true`
  - `TASKFORGE_QWEN_PARALLEL_TOOL_CALLS=false`
- 默认 `TASKFORGE_QWEN_ENABLED=false`。本地填写真实
  `TASKFORGE_QWEN_API_KEY` 后，再将 `TASKFORGE_QWEN_ENABLED=true` 即可让 Runtime 使用
  真实模型；`TASKFORGE_QWEN_INTEGRATION_TEST_ENABLED=true` 仅用于显式集成测试，
  不是 Runtime 启动的必要条件。
- 真实请求只允许发往上述已确认官方端点；HTTP 客户端默认不跟随重定向，避免凭据
  转发。API Key 只从 `TASKFORGE_QWEN_API_KEY` 读取，不写入日志、异常或数据库。
- 真实模型验证默认关闭；普通 pytest 不访问外网、不消耗模型余额。

**本地 Runtime 启用（仅限另行批准的真实 Qwen 验收）**：

Runtime 默认关闭（`TASKFORGE_RUNTIME_ENABLED=false`）。仅在本地 `backend/.env`
（Git 忽略，不提交）追加：

```dotenv
TASKFORGE_RUNTIME_ENABLED=true
TASKFORGE_RECOVERY_ENABLED=true
```

不得修改 `.env.example`、`config.py` 或部署默认值。`Settings` 的
`env_file=(".env", "../.env")` 相对工作目录解析，因此必须在 `backend/` 目录启动。

启动门禁（`app/agent/runtime_factory.py` 的 `build_runtime_components`）：

1. `TASKFORGE_RUNTIME_ENABLED=true`；
2. `TASKFORGE_CHECKPOINT_ENABLED=true`（默认），且 `checkpoints`、`checkpoint_blobs`、
   `checkpoint_writes`、`checkpoint_migrations` 四张表存在（`checkpoint_cli check`）；
3. Provider 就绪：`TASKFORGE_QWEN_ENABLED=true`、`openai_compatible` Adapter 已注册、
   Base URL / Chat Path / Model / Tool Calling 已配置、API Key 非空。

任一条件不满足即 fail-closed：不创建 Coordinator、不启动 Dispatcher、不领取任务。
`runtime_enabled=false` 时任务仍可创建为 pending，但绝不假装执行。

Windows 正式启动命令（必须使用 `app.run` 设置 Selector 事件循环）：

```powershell
cd backend
uv run python -m app.agent.checkpoint_cli check   # 只读校验
uv run python -m app.run
```

Linux 仅本地开发示例；生产按[部署手册](DEPLOYMENT_RUNBOOK.md)执行，勿用此命令代替：

```bash
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

启动成功判据：日志 `application_started` 中 `runtime_enabled=true`；
`GET /health/ready` 返回 `postgres: ok`、`redis: ok`、`checkpoint: ok`。

历史模型调用与浏览器证据见 [04-C-2 报告](PHASE_02_BATCH_04C2_REPORT.md)。
不同 Provider、Run、阶段的用量不得合并或沿用。最终回答展示见 §4.10。

**工具层约定（Batch 02）**：

- Provider 只负责模型调用；工具执行、持久化、幂等与 fencing 在
  `app/services/tool_execution.py`。
- 新增工具只需实现 `BaseTool` 并注册到 `ToolRegistry`，不修改 Provider 核心。
- 工具风险等级、审批要求、超时、幂等能力与外部副作用声明由服务端
  `ToolDefinition` 冻结定义，模型参数中的同名字段会被 `extra="forbid"` 拒绝。

---

## 三、数据库规范

### 3.1 SQLAlchemy 2.x Async 规范

主键使用 UUID；时间戳用 TIMESTAMPTZ，统一 UTC。

**模型定义**：

```python
from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import ForeignKey, String, Text, DateTime
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

class Base(DeclarativeBase):
    """基础模型"""
    pass

class User(Base):
    """用户模型"""
    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    email: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        nullable=False,
    )
    password_hash: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )
    nickname: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=datetime.utcnow,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
```

### 3.2 Alembic Migration 规范

**Migration 原则**：
- 所有 Schema 变更必须通过 Migration
- Migration 必须可回滚
- Migration 文件必须审查
- 生产环境执行前必须备份

**常用命令**（仅限已核实的隔离开发库；真实数据库写入需独立授权、备份和恢复计划）：

```bash
# 创建 Migration
alembic revision --autogenerate -m "add users table"

# 执行 Migration
alembic upgrade head

# 回滚
alembic downgrade -1

# 查看历史
alembic history
```

### 3.3 Session 生命周期

**Session 管理**：

```python
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

engine = create_async_engine(
    settings.database_url,
    pool_size=settings.database_pool_size,
    pool_pre_ping=True,
)

async_session_maker = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)

async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """获取数据库 Session"""
    async with async_session_maker() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
```

### 3.4 Repository / Service 职责

**Repository 职责**：
- 数据访问操作（CRUD）
- 查询构建
- 用户隔离过滤

**用户隔离的两种 Repository 模式（P2-008 修复）**：

`BaseRepository` 的直接 `user_id` 过滤**只适用于含 user_id 字段的表**（conversations、tasks、artifacts 等）。对于 execution_runs、execution_steps、tool_calls、messages 等**无 user_id 字段的关联表**，必须通过 JOIN 关联到归属表过滤：

```python
# 模式一：直接隔离（表含 user_id）
class TaskRepository(BaseRepository):
    def _apply_user_filter(self, query):
        return query.where(Task.user_id == self.user_id)

# 模式二：JOIN 关联隔离（表无 user_id，经 tasks 关联）
class RunRepository:
    def __init__(self, session: AsyncSession, user_id: UUID):
        self.session = session
        self.user_id = user_id

    async def get_by_id(self, run_id: UUID) -> ExecutionRun | None:
        result = await self.session.execute(
            select(ExecutionRun)
            .join(Task, ExecutionRun.task_id == Task.id)
            .where(ExecutionRun.id == run_id, Task.user_id == self.user_id)
        )
        return result.scalar_one_or_none()

class ToolCallRepository:
    """tool_calls 经 execution_runs → tasks 两级关联隔离"""
    async def list_by_run(self, run_id: UUID, user_id: UUID) -> list[ToolCall]:
        result = await self.session.execute(
            select(ToolCall)
            .join(ExecutionRun, ToolCall.run_id == ExecutionRun.id)
            .join(Task, ExecutionRun.task_id == Task.id)
            .where(ToolCall.run_id == run_id, Task.user_id == user_id)
        )
        return list(result.scalars().all())
```

**禁止**对无 user_id 字段的表套用 `BaseRepository._apply_user_filter`（会因属性不存在而报错或漏检）。

**Service 职责**：
- 业务逻辑编排
- 事务管理
- 调用多个 Repository
- 调用外部服务

**示例**：

```python
# Repository
class TaskRepository:
    def __init__(self, session: AsyncSession, user_id: UUID):
        self.session = session
        self.user_id = user_id

    async def get_by_id(self, task_id: UUID) -> Task | None:
        result = await self.session.execute(
            select(Task).where(
                Task.id == task_id,
                Task.user_id == self.user_id,
                Task.deleted_at.is_(None),
            )
        )
        return result.scalar_one_or_none()

# Service
class TaskService:
    def __init__(
        self,
        task_repo: TaskRepository,
        run_repo: RunRepository,
        agent_service: AgentService,
    ):
        self.task_repo = task_repo
        self.run_repo = run_repo
        self.agent_service = agent_service

    async def create_task(
        self,
        data: TaskCreate,
    ) -> Task:
        # 创建任务
        task = await self.task_repo.create(data)

        # 创建执行实例
        run = await self.run_repo.create(task.id)

        # 触发 Agent 执行
        await self.agent_service.start_execution(run.id)

        return task
```

### 3.5 事务边界

**事务原则**：
- 事务在 Service 层控制
- 事务尽可能小
- 不在事务中执行外部 API 调用

**示例**：

```python
async def approve_and_resume(
    self,
    approval_id: UUID,
    decision: ApprovalDecision,
) -> None:
    """审批并恢复执行"""
    async with self.session.begin():
        # 更新审批状态
        approval = await self.approval_repo.get_by_id(approval_id)
        approval.status = decision.status
        approval.decided_at = datetime.utcnow()

        # 更新任务状态
        task = await self.task_repo.get_by_id(approval.task_id)
        task.status = "running"

        # 记录事件
        await self.event_repo.create(
            task_id=task.id,
            event_type="approval_approved",
            event_data={"approval_id": str(approval_id)},
        )

    # 事务外：恢复 Agent 执行
    await self.agent_service.resume(task.id)
```

### 3.6 数据库测试

**测试策略**：
- 使用独立测试数据库
- 每个测试用例使用事务回滚
- 使用 Factory 创建测试数据

**示例（P2-009 修复：engine 生命周期与测试隔离）**：

```python
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

@pytest.fixture(scope="session")
async def db_engine():
    """Session 级 engine，测试结束后释放连接"""
    engine = create_async_engine(TEST_DATABASE_URL)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)  # 清理表结构
    await engine.dispose()  # 防止连接泄漏

@pytest.fixture
async def db_session(db_engine) -> AsyncGenerator[AsyncSession, None]:
    """Function 级事务回滚，保证测试间数据隔离"""
    async_session = async_sessionmaker(db_engine, class_=AsyncSession)
    async with async_session() as session:
        async with session.begin():
            yield session
            await session.rollback()  # 每个测试回滚，互不影响

@pytest.fixture
async def test_user(db_session: AsyncSession) -> User:
    """创建测试用户"""
    user = User(
        email="test@example.com",
        password_hash="hashed_password",
    )
    db_session.add(user)
    await db_session.flush()  # flush 而非 commit，保持事务可回滚
    return user
```

---

## 四、前端规范

### 4.1 技术栈与基础约定

- Vue 3.5 + TypeScript 5.6 strict + `<script setup lang="ts">` + Vite 5.4。
- Pinia 2.3 + Vue Router 4.6；Axios 1.x；Tailwind CSS 3.4；shadcn-vue 约定 +
  reka-ui 2.12；lucide-vue-next；vue-sonner。
- **禁止使用 Element Plus** 或任何 `el-*` 组件。
- Props / Emits 必须显式类型化；禁止 `any`（ESLint `no-explicit-any: error`）。
- 组件名 PascalCase；文件与目录与组件名一致。
- 界面默认简体中文；后端枚举保持英文，通过 `src/lib/labels.ts` 集中映射。

### 4.2 目录职责

| 目录 | 职责 |
|---|---|
| `api/` | 端点与 DTO 解包；不包含页面状态 |
| `stores/` | Pinia 状态、轮询、并发/乱序保护 |
| `lib/` | 纯函数：标签、格式、错误、主题、派生阶段、轮询器、Markdown、Run 选择、工具结果关联 |
| `components/ui/` | 无业务语义的基础组件 |
| `components/app/` | 业务组件（状态徽章、任务创建、执行流程等） |
| `views/` | 路由页面，负责组合，不直接拼接 Axios |
| `types/` | 后端公开契约，字段使用 snake_case，与 API 一致 |

### 4.3 样式与 UI 组件

- 只使用 Tailwind 语义色（`bg-background`、`text-muted-foreground`、`border-border`），
  不硬编码设计色值；状态色使用 `success/warning/destructive/info`。
- CSS 变量定义在 `src/assets/main.css`；`tailwind.config.ts` 的 `darkMode: 'class'`。
- 基础组件使用 CVA 定义 variant/size；类名合并统一 `cn()`（clsx + tailwind-merge）。
- Dialog/Tooltip 等行为组件使用 reka-ui；必须提供可访问标题。
- 图标按钮必须有 `aria-label`；装饰性图标加 `aria-hidden="true"`。
- 状态展示统一使用 `StatusBadge`，不得直接输出英文枚举。

例如，任务状态交给 `StatusBadge`，不要把后端枚举直接插入普通 Badge。

### 4.4 Pinia 与轮询

- Store 使用 setup 语法，暴露只读状态与显式 action。
- 列表轮询统一使用 `createVisibilityPoller`：页面隐藏暂停，恢复可见立即刷新；
  `start()` 幂等，不得叠加定时器。
- 每次请求持有递增序号；只有最新请求可写入状态，防止乱序覆盖。
- 退出登录/重新登录使用代际计数，丢弃晚到的刷新结果。
- 轮询周期：Dashboard 15s、TaskList 10s、TaskDetail 5s、Health 30s。不得无界高频轮询。
- TaskDetail 在 Task 进入终态后停止自动刷新；手动刷新仍可用。
- 任务/Run 切换、组件卸载时必须通过 `AbortController` 取消旧请求；代际计数拒绝
  迟到响应，不得写入新页面状态。

### 4.5 Axios、认证与重试

- 基础路径 `/api/v1`；健康检查为根路径 `/health/*`，不走 Axios 认证实例。
- access/refresh token **仅保存在 Pinia 内存**，禁止写入 localStorage/sessionStorage。
- 401 使用单飞刷新；刷新失败调用一次全局登出回调。
- 自动重试仅限 GET/HEAD/OPTIONS，或携带 `Idempotency-Key` 的 POST；其他写操作
  提示用户重新提交，避免重复副作用。
- 登录、注册、刷新端点不得触发刷新递归。
- 后端原始 `message` 不直接展示；统一经 `src/lib/errors.ts` 映射为中文。
- 创建任务必须携带 UUID `Idempotency-Key`；重试复用，内容变更后重新生成。

### 4.6 主题

- 持久化键仅 `taskforge.theme`，值 `light|dark|system`。
- `index.html` 内联脚本在首屏前应用主题，防止闪烁。
- 系统主题监听只注册一次；`system` 模式随系统变化。
- 主题控件为可键盘操作的 radiogroup（Sun/Moon/Monitor）。
- 不持久化任何认证信息。

### 4.7 Mock 隔离

- `npm run dev:mock` 启动 Vite dev server 中间件 `mock/devApiPlugin.ts`。
- Mock 只存在于 dev server，不导入客户端模块，不进入生产 bundle。
- 顶栏显示“开发预览 · Mock 数据”。
- E2E 不使用 Mock，使用真实隔离后端。

### 4.8 前端门禁与 E2E 环境

统一命令见 [§7](#verify)。

`npm run test:e2e` 会启动：

1. 隔离的 pgserver PostgreSQL + Alembic（主套件，端口 **8100**）；
2. 仅用于就绪检查的进程内最小 Redis PING 服务；
3. Runtime / Qwen / Checkpoint / 限流关闭的 Uvicorn（主套件）；
4. Vite dev server（**5273**，代理 8100）；
5. 真实 Runtime + 真实 Checkpoint + 确定性 Provider 的隔离 Uvicorn（**8101**）；
6. 第二个 Vite dev server（**5274**，代理 8101，仅用于真实 Runtime 验收）。

端口均可用 `E2E_MAIN_BACKEND_PORT` / `E2E_RUNTIME_BACKEND_PORT` /
`E2E_MAIN_WEB_PORT` / `E2E_RUNTIME_WEB_PORT` 覆盖。专用端口用于避开本地正在运行的
真实 Qwen 开发服务（8000/5173），测试不会停止或复用这些服务。

真实 Runtime 套件不调用千问，也不修改生产代码；FakeProvider 只替代外部模型传输，
Agent 图、工具执行、审计持久化与终局提交均走真实实现。

此处只验证隔离装配。真实模型验收必须单独授权、单独记录，不加入自动化套件。

### 4.9 SSE 客户端（04-C-3 已实现）

- 仅 Run 级 `GET /api/v1/runs/{run_id}/stream`；只连接当前选中且非终态 Run。
- 使用 Fetch + ReadableStream（不是 EventSource），以支持 Bearer Header 与
  `Last-Event-ID`；Token 只在 Header，不进入 URL/存储/日志。
- 解析器支持 `id/event/data/retry/comment`、多行 data、LF/CRLF、BOM、跨 chunk 与
  UTF-8 边界；单事件 64 KiB、缓冲区 128 KiB 上限；EOF 半帧丢弃。
- 必须处理 `retry:`、`: heartbeat`、`: token_expired`、`: connection_expired`、
  `: server_shutdown`、事件 id 缺口与 `event_projection_failed`。
- 游标只在事件成功处理后推进；重复/重放 id 忽略；每 Run 游标上限 20，最近事件
  内存上限 100，不使用无界 ID 集合；切换 Run 与游标重置都清空事件展示缓存。
- 退避 1–15 秒、最多 6 次；失败预算只在新业务事件或连接稳定 ≥10 秒后重置，
  心跳/短暂连上立即 EOF 不重置；`token_expired` 刷新最多 2 次。
- 401 单飞刷新一次，403/404 停止，429/503 有界重试，400 游标重置一次；终态事件
  必须由 REST 确认后才显示“已结束”，确认失败则保留有界 5 秒刷新。
- 手动重试先中止旧连接并提升代际，旧流迟到帧不得写入新状态。
- 切换/卸载/退出/Token 清空/终态必须 `AbortController.abort()`，并以代际计数丢弃迟到帧。
- 终态确认同时校验 task、run 和连接代际。首字节 20 秒、读空闲 75 秒超时；
  遇到 `history_expired` 停止重连并回退 REST。
- SSE 只触发 REST 同步，不直接生成实体；不用 SSE 计算 Token 或拼装最终回答。

### 4.10 任务详情与执行记录（04-C-2）

- 路由：`/tasks/:taskId`、`/tasks/:taskId/runs/:runId`；同一 `TaskDetailView`。
- Run 列表按 `run_number` 选最新；用户选中的历史 Run 在刷新后保持。
- URL 中的 Run 必须校验归属；跨任务组合拒绝展示并给出错误。
- 执行步骤按 `plan_version` 分组，默认展开最新版本，历史版本保留。
- 工具结果只按 `tool_call_id` 关联；不按工具名或顺序猜测。
- Token 只展示选中 Run 的公开 `token_usage`；`null` ≠ 0。
- 不以 `Task.total_tokens` 或 `total_cost` 展示实时汇总。最终回答仅来自 completed Task 的
  `final_answer`；合法结构分任务结果、验证摘要和原始 JSON 三层，未知格式回退安全 Markdown，
  不用硬编码结果或生成替代文案。使用 `markdown-it`（`html:false` + 链接白名单 +
  图片不加载）渲染，`v-html` 只接收该受控输出。
- 分页区域必须显示“已加载 X / Y”；不得把第一页宣称为完整历史。
- 04-C-3 起本页叠加 SSE 实时状态；历史终态 Run 仍只用 REST 历史视图。

### 4.11 人工审批（04-C-3）

- 审批中心 `/approvals`：待审批/已批准/已拒绝/已过期四个标签页，服务端分页。
- 审批公开 DTO 没有 `run_id`；页面不得声称审批属于某个 Run。
- 列表没有任务过滤参数；任务详情只能按 SSE `approval_id`（校验 `task_id`）或限定页
  扫描关联，找不到时明确不猜测归属。
- 批准/拒绝必须二次确认，禁止自动批准与重复提交；409 后重新拉取详情。
- 网络中断导致提交结果未知时必须重新读取权威状态；退出登录清空审批缓存。
- 登录和退出隔离用户缓存，Token 刷新不清空会话；切换任务或记录清除旧缓存，并拒绝迟到响应。
- 批准成功不等于工具已执行；拒绝后的 Task/Run/ToolResult 状态以真实 Runtime 为准。
- 测试专用审批工具 `test_approval_tool`（medium risk、requires_approval、无外部副作用）
  只允许存在于 `frontend/tests/e2e/runtime_app.py` 的隔离装配，不得进入生产 Tool Registry。

## 五、测试规范

### 5.1 测试类型

| 测试类型 | 说明 | 工具 | 覆盖率目标 |
|---|---|---|---|
| Unit Test（后端） | 单元测试，测试独立函数/类 | pytest | ≥ 80% |
| Integration Test | 集成测试，测试模块间交互 | pytest + 真实 PostgreSQL | ≥ 60% |
| API Test | API 接口测试 | pytest + httpx | 主要接口 100% |
| Agent Test | Agent 逻辑测试 | pytest + FakeProvider | 核心流程 100% |
| Unit/Component（前端） | 纯函数、Store、组件 | Vitest + @vue/test-utils | 关键路径 |
| E2E Test | 端到端测试 | Playwright + 隔离后端 | 关键流程 |

### 5.2 Unit Test 规范

**命名规范**：
- 文件：`test_<module>.py`
- 函数：`test_<function>_<scenario>`

**示例**：

```python
# tests/unit/test_planner.py
import pytest
from app.agent.nodes.planner import PlannerNode

class TestPlannerNode:
    """Planner 节点测试"""

    def test_generate_plan_simple_task(self):
        """测试简单任务的计划生成"""
        planner = PlannerNode()
        result = planner.generate_plan("读取文件并总结内容")

        assert len(result.steps) == 2
        assert result.steps[0].tool_name == "file_read"

    def test_generate_plan_with_dependencies(self):
        """测试带依赖关系的计划生成"""
        ...

    def test_detect_cycle_in_plan(self):
        """测试循环依赖检测"""
        ...
```

### 5.3 Integration Test 规范

**测试范围**：
- 数据库操作
- Repository 层
- Service 层

**示例**：

```python
# tests/integration/test_task_service.py
import pytest
from app.services.task import TaskService

@pytest.mark.asyncio
class TestTaskService:
    """任务服务集成测试"""

    async def test_create_task_success(
        self,
        db_session: AsyncSession,
        test_user: User,
    ):
        """测试创建任务成功"""
        service = TaskService(db_session, test_user.id)
        task = await service.create_task(
            TaskCreate(objective="测试任务")
        )

        assert task.id is not None
        assert task.status == "pending"
        assert task.user_id == test_user.id

    async def test_create_task_concurrent_limit(
        self,
        db_session: AsyncSession,
        test_user: User,
    ):
        """测试并发任务限制"""
        ...
```

### 5.4 API Test 规范

**示例**：

```python
# tests/api/test_tasks.py
import pytest
from httpx import AsyncClient

@pytest.mark.asyncio
class TestTasksAPI:
    """任务 API 测试"""

    async def test_create_task(
        self,
        client: AsyncClient,
        auth_headers: dict,
    ):
        """测试创建任务"""
        response = await client.post(
            "/api/v1/tasks",
            json={"objective": "测试任务"},
            headers=auth_headers,
        )

        assert response.status_code == 201
        data = response.json()
        assert data["code"] == 0
        assert data["data"]["objective"] == "测试任务"

    async def test_get_task_unauthorized(
        self,
        client: AsyncClient,
    ):
        """测试未授权访问"""
        response = await client.get("/api/v1/tasks/some-id")
        assert response.status_code == 401
```

### 5.5 Agent Test 规范

**测试策略**：
- Mock LLM 调用
- 测试状态转换
- 测试工具调用
- 测试错误处理

**示例**：

```python
# 参考 tests/unit/test_graph_structure.py、tests/integration/test_graph_handler_runtime.py
# 以下为测试风格示意；实际构造使用 GraphExecutionHandler + FakeProvider。
import pytest
from unittest.mock import AsyncMock
from app.agent.graph import AgentGraph

@pytest.mark.asyncio
class TestAgentGraph:
    """Agent 图测试"""

    async def test_simple_execution_flow(
        self,
        mock_llm: AsyncMock,
    ):
        """测试简单执行流程"""
        graph = AgentGraph(llm=mock_llm)
        result = await graph.execute("简单任务")

        assert result.status == "completed"

    async def test_tool_failure_triggers_replan(
        self,
        mock_llm: AsyncMock,
        mock_tool: AsyncMock,
    ):
        """测试工具失败触发重规划"""
        mock_tool.execute.side_effect = Exception("工具失败")

        graph = AgentGraph(llm=mock_llm, tools=[mock_tool])
        result = await graph.execute("任务")

        assert result.replan_count > 0
```

### 5.6 E2E Test 规范

**工具**：Playwright 1.65（Chromium）

**隔离环境**：

- `tests/e2e/run_backend.py` 启动临时 pgserver PostgreSQL、执行 Alembic。
- 进程内最小 Redis RESP 服务仅响应 PING，用于 readiness 检查。
- 环境设置：`TASKFORGE_RUNTIME_ENABLED=false`、`TASKFORGE_QWEN_ENABLED=false`、
  `TASKFORGE_CHECKPOINT_ENABLED=false`、`RATE_LIMIT_ENABLED=false`。
- 不读取/调用真实千问，不消耗模型余额。
- 每个测试注册独立用户，不共享业务数据库。
- 每次运行生成唯一 `E2E_RUN_ID`；临时 PostgreSQL 目录为
  `tf_e2e_pg_<run_id>_*`，并在 `frontend/test-results/` 写入 run 归属 manifest。
- `globalTeardown` 只读取本 run 的 manifest 并停止/删除对应目录；不会扫描临时目录或按
  前缀批量删除，也不按进程名终止 PostgreSQL/Node/Python。运行归属无法确认时只记录错误。
- 04-C-2 增加真实 Runtime 套件：`runtime_app.py` 启用真实 Runtime、Checkpoint 与
  calculator，仅替换外部模型传输；`runtime.spec.ts` 轮询真实任务至 completed，校验
  持久化证据并由浏览器展示。禁止用直接改状态或 seed 冒充该验收。
- 04-C-3 增加真实审批链：`runtime_app.py` 追加测试专用 `test_approval_tool` 与
  `runtime-approval.spec.ts`；验证 SSE live、服务端连接到期后的 `Last-Event-ID` 重连、
  去重、UI 批准后 Recovery 恢复、结构化最终回答，以及真实拒绝链（failed +
  `approval_rejected`）。审批工具无外部副作用，只存在于隔离装配。
- 旧批次的授权、用量及未执行范围见 [04-D-3 最终验收](PHASE_02_BATCH_04D3_FINAL_ACCEPTANCE_REPORT.md)，
  该报告不授权任何新调用。真实测试不复用预算、不自动续跑；用量不明或余额不足即停。

**规范**：

- 使用 role/label 定位，不依赖易碎 CSS class。
- 认证 Token 不落盘：断言 localStorage 只有 `taskforge.theme`。
- 关键流程必须覆盖登录校验、主题持久化、任务创建/取消、移动端布局。
- 详情/执行记录必须覆盖历史 Run、多计划版本、工具尝试、Token 与最终回答。
- SSE 必须覆盖连接状态、`Last-Event-ID` 续传、去重、审批批准/拒绝与终态同步。
- 截图保存到 `docs/screenshots/04-c-1/`、`04-c-2/`、`04-c-3/` 的是历史验收证据，运行测试
  不得写入；04-D 使用 `docs/screenshots/04-d/<子批次>/`。默认 E2E 截图输出到
  `frontend/test-results/screenshots/<E2E_RUN_ID>/`；正式验收通过
  `E2E_SCREENSHOT_DIR=../docs/screenshots/04-d/04-d-1` 显式指定。截图目录守卫会拒绝
  `docs/screenshots/04-c-*`。截图必须来自真实运行后端；fullPage 截图前先回到顶部并等待
  瞬时 toast 消失，避免 fixed 元素被绘制在滚动位置；对话框使用视口截图。

**示例**：

```typescript
test('creates and cancels a real task', async ({ page, request }) => {
  const email = uniqueEmail('create')
  await registerUser(request, email)
  await loginUi(page, email)
  await page.getByRole('link', { name: /任务管理/ }).click()
  await page.getByRole('button', { name: '新建任务' }).first().click()
  await page.getByLabel('任务目标').fill('E2E 任务')
  await page.getByRole('button', { name: '创建任务' }).click()
  await expect(page.getByText('E2E 任务')).toBeVisible()
})
```

---

## 六、Git 规范

### 6.1 分支管理

从已确认的目标基线创建独立分支。默认向 `main` 提 PR；若本批另有目标，先确认基线。
不假定存在 `develop`。本地领先、远端已合并和生产已部署分别核对，不自动合并、推送或发布。

**分支命名**：

| 类型 | 格式 | 示例 |
|---|---|---|
| 功能 | feature/<描述> | feature/user-auth |
| 修复 | fix/<描述> | fix/login-error |
| 重构 | refactor/<描述> | refactor/task-service |
| 文档 | docs/<描述> | docs/api-spec |

### 6.2 Commit Message 规范

**格式**：

```
<type>(<scope>): <subject>

<body>

<footer>
```

**Type 类型**：

| 类型 | 说明 |
|---|---|
| feat | 新功能 |
| fix | Bug 修复 |
| docs | 文档变更 |
| style | 代码格式（不影响功能） |
| refactor | 重构 |
| test | 测试相关 |
| chore | 构建/工具变更 |

**示例**：

```
feat(auth): implement JWT refresh token rotation

- Add refresh token rotation on each refresh
- Store token hash instead of plain text
- Detect token reuse and revoke all sessions

Closes #123
```

### 6.3 变更审查

**审查要点**：
- 代码符合规范
- 测试覆盖充分
- 无安全漏洞
- 文档同步更新
- 无破坏性变更

### 6.4 禁止操作

| 禁止操作 | 说明 |
|---|---|
| git push --force | 禁止强制推送到共享分支 |
| git reset --hard | 禁止未确认的硬重置 |
| git clean -fd | 禁止未确认的清理 |
| 直接推送到 main | 必须通过 PR |
| 提交敏感信息 | 禁止提交密码、密钥 |

---

<a id="verify"></a>

## 七、验证与交接

开工、计划确认、冻结决策和交接格式统一见 [AGENTS.md](../AGENTS.md)。以下是验证入口，
不改变既有批次要求；专项测试用于快速定位，不替代正式验收。先检查实际使用的测试配置与隔离边界，
不打印真实配置值。所有命令从指定的工作目录运行，不串联相对目录切换。

| 改动 | 必做检查 |
|---|---|
| 纯文档 | 检查差异、相对链接、脚本名、目录与配置来源。没有实际执行的示例不能写成测试通过。 |
| 后端 | 先做受影响测试，再运行下方后端门禁。数据库、租约或恢复改动必须有隔离真实 PostgreSQL 证据。 |
| 前端 | 执行完整前端门禁；涉及 SSE、审批或登录时按 §4 和 §5.6 覆盖重连、重复提交和跨账号隔离。 |
| 跨端、API、登录或运行时行为 | 两端门禁并集，补充契约与端到端验证；涉及迁移时另验隔离升级、回滚、数据保留。 |
| 生产、维护、真实 Provider | 不包含在以上检查中。另行授权并遵循对应手册；缺少前提即停止并注明阻塞项。 |

**后端**（工作目录 `backend/`，依赖准备见 §2.1）：

```bash
uv lock --check
uv run --locked ruff check app tests migrations scripts
uv run --locked ruff format --check app tests migrations scripts
uv run --locked mypy app
uv run --locked alembic heads
uv run --locked pytest -q
```

**前端**（工作目录 `frontend/`，脚本见 [package.json](../frontend/package.json)）：

```bash
npm ci
npm run type-check
npm run lint
npm run format:check
npm run test
npm run build
npm run test:e2e
```

**记录实际结果**：给出执行位置、命令、通过 / 失败 / 跳过数、未跑原因和残余风险。
已有的 opt-in 用例（如真实 Redis）未启用要单列，不计作通过。失败先定位并修复，超出范围则报告，
不通过删测、注释、加 skip、降低断言或伪造状态换取绿灯。独立复核、人工签收、归档和部署分开记录。

---

## 八、参考文档

- REQUIREMENTS.md - 产品需求规格
- ARCHITECTURE.md - 系统架构设计
- DATABASE.md - 数据库设计
- AGENT_DESIGN.md - Agent 详细设计
- API.md - API 接口规范
- SECURITY.md - 安全设计
- DECISIONS.md - 架构决策记录
- FRONTEND_DESIGN.md - 前端设计文档
