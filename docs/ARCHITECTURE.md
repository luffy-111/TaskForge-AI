# TaskForge AI 系统架构设计文档

| 项目 | 内容 |
|---|---|
| 文档版本 | v1.5.0 |
| 文档状态 | 正式基线（经架构审查修订） |
| 编制日期 | 2026-11-25 |
| 修订记录 | v1.5.0（2026-11-30）：Batch 04-D-0 架构校准——SSE 改为 PostgreSQL `task_events` 轮询，明确非进程内广播；Recovery 补充启动+周期扫描；Semaphore 明确仅本进程槽位；补充 Batch 04-B/04-C-3 实现与生产审批工具边界。v1.4.0：Phase 02 Batch 04-C-1 前端技术栈校准——移除 Element Plus，确定 Vue 3 + Tailwind CSS + shadcn-vue/reka-ui，补充前端实现边界。v1.3.0：Phase 02 Batch 01 设计校准——Checkpoint 写入与 fence 校验同连接/同事务的原子方案、Checkpointer CLI 初始化、未知成本语义、Runtime 组合外键。v1.2.0：lease_generation fencing。v1.1.0：架构审查修复。 |
| 适用范围 | TaskForge AI 系统总体架构、模块职责、执行架构、模型接入架构 |

---

## 一、系统分层架构

### 1.1 分层总览

TaskForge AI 采用六层架构设计，各层职责明确，依赖方向自上而下：

```
┌─────────────────────────────────────────────────────────────┐
│                    Presentation Layer                        │
│              Vue 3 + TypeScript + Tailwind CSS               │
│                    + shadcn-vue / reka-ui                     │
│         （用户界面、状态管理、SSE 客户端、API 调用）            │
├─────────────────────────────────────────────────────────────┤
│                       API Layer                              │
│                     FastAPI Routers                          │
│         （请求校验、认证授权、响应格式化、SSE 端点）             │
├─────────────────────────────────────────────────────────────┤
│                    Application Layer                         │
│              Application Services / Use Cases                │
│         （业务逻辑编排、事务管理、DTO 转换、权限校验）            │
├─────────────────────────────────────────────────────────────┤
│                   Agent Runtime Layer                        │
│              LangGraph + 自定义节点 + State                  │
│         （任务规划、执行调度、状态管理、结果验证）                │
├─────────────────────────────────────────────────────────────┤
│                      Tool Layer                              │
│              Tool Registry + Tool Implementations            │
│         （工具抽象、参数校验、执行封装、结果标准化）               │
├─────────────────────────────────────────────────────────────┤
│                  Infrastructure Layer                        │
│    PostgreSQL + Redis + Milvus + Local FS + Model Provider   │
│         （数据持久化、缓存、向量存储、文件存储、模型调用）         │
└─────────────────────────────────────────────────────────────┘
```

### 1.2 各层职责详解

#### Presentation Layer（表现层）

- **技术栈**：Vue 3 + TypeScript strict + Tailwind CSS + shadcn-vue（reka-ui）+ Pinia + Axios + lucide-vue-next
- **核心职责**：
  - 用户界面渲染与交互
  - 客户端状态管理（Pinia Store）
  - API 请求封装与错误处理
  - SSE 实时事件接收与展示
  - 文件上传与下载（规划中，当前未实现）
  - 路由管理与权限控制

#### API Layer（接口层）

- **技术栈**：FastAPI + Pydantic v2
- **核心职责**：
  - HTTP 请求路由与参数校验
  - JWT 认证与权限验证
  - 请求/响应 DTO 定义与转换
  - SSE 端点管理
  - 统一异常处理与错误码返回
  - 请求限流与 CORS
  - 请求体大小与读取超时保护

#### Application Layer（应用层）

- **技术栈**：Python 3.11+ + SQLAlchemy 2.x Async
- **核心职责**：
  - 业务用例编排（CreateTask、CancelTask、ApproveTool 等）
  - 事务边界管理
  - DTO 与领域对象转换
  - 业务规则校验
  - 调用 Agent Runtime 触发执行

#### Agent Runtime Layer（Agent 运行时层）

- **技术栈**：LangGraph + LangChain Core + Pydantic
- **核心职责**：
  - Agent 状态图定义与执行
  - 任务规划与拆解
  - 工具选择与调用调度
  - 执行结果观察与验证
  - 计划调整与重规划
  - Checkpoint 保存与恢复
  - 长期记忆检索与写入（规划中，当前未实现）

#### Tool Layer（工具层）

- **技术栈**：Python 3.11+ + Pydantic v2
- **核心职责**：
  - 工具接口抽象（BaseTool）
  - 工具注册与发现（ToolRegistry）
  - 参数 Schema 校验
  - 工具执行封装（超时、重试、审计）
  - 执行结果标准化

#### Infrastructure Layer（基础设施层）

- **技术栈**：PostgreSQL + Redis + Milvus + Local FS + Qwen API
- **核心职责**：
  - 数据持久化（SQLAlchemy ORM + Alembic Migration）
  - 缓存与协调（Redis）
  - 向量存储与检索（Milvus）
  - 文件存储（本地文件系统 + 抽象接口）
  - 模型调用（Provider Adapter）

> 当前实现包含 PostgreSQL、Redis（readiness + 分布式请求限流）与 Qwen Provider。Milvus、
> 本地文件存储/Artifact 与长期记忆是冻结的目标能力，尚未接入；不得在项目状态中描述为已交付。

---

## 二、核心模块职责

### 2.1 FastAPI Application

| 属性 | 说明 |
|---|---|
| 模块路径 | `backend/app/main.py` |
| 核心职责 | 应用生命周期管理、中间件注册、路由挂载、异常处理 |
| 关键组件 | FastAPI App 实例、CORS 中间件、`BodyLimitMiddleware`、`IPRateLimitMiddleware`、认证依赖、用户级限流依赖 |
| 生命周期事件 | startup（安全校验、限流服务、数据库连接、恢复检查）、shutdown（限流/SSE/Runtime/DB 资源清理） |

**请求体保护**：`backend/app/core/body_limit.py` 的 `BodyLimitMiddleware` 是纯 ASGI 中间件，在 FastAPI 路由读取请求体之前按方法 + 路径执行 16 KiB / 64 KiB / 1 MiB / 8 KiB 分级限制，按实际读取字节数计数分块请求，并施加 10 秒空闲 / 60 秒总读取超时。超限与超时异常继承框架 `HTTPException`，经针对性 handler 返回 413/41301 与 408/40001；它不缓冲请求体、不改变 SSE 流式响应。路径匹配遵循 Starlette 的 `root_path` 语义；production 启动校验禁止关闭该保护。

**分布式限流**：`backend/app/ratelimit/` 提供异步 `RateLimitService`、策略注册表、独立 `redis.asyncio` 连接池、Redis Lua Fixed/Sliding Window 与 IP 前置中间件。Sliding 计数 Key 使用基于 Redis `TIME` 的绝对过期，覆盖下一窗口的加权参与期；熔断使用 generation + 尝试票据处理取消与迟到结果。中间件顺序为 `ServerError -> CORS -> BodyLimit -> IPRateLimit -> Exception -> Router`；IP 限流先于请求体读取和认证数据库查询，用户级限流在认证后、业务 Service 前执行。它不修改执行所有权、租约、Dispatcher 公平调度或 SSE 事件语义。

### 2.2 Application Services

| 属性 | 说明 |
|---|---|
| 模块路径 | `backend/app/services/` |
| 核心职责 | 业务用例实现、事务管理、领域规则校验 |
| 关键服务 | AuthService、ConversationService、TaskService、ApprovalService、FileService |
| 设计原则 | 每个服务对应一个聚合根；方法粒度对应用例；事务在 Service 层控制 |

### 2.3 Agent Runtime

| 属性 | 说明 |
|---|---|
| 模块路径 | `backend/app/agent/` |
| 核心职责 | Agent 状态图构建与执行、节点调度、状态管理 |
| 关键组件 | AgentGraph、AgentState、NodeFunctions、CheckpointManager、FencedAsyncPostgresSaver |
| 设计原则 | 状态不可变更新；节点纯函数化；副作用隔离到 Tool 层；执行侧 Checkpoint 写入必须与租约 fence 原子 |

### 2.4 Planner

| 属性 | 说明 |
|---|---|
| 模块路径 | `backend/app/agent/nodes/planner.py` |
| 核心职责 | 分析任务目标、生成执行计划、拆解任务 DAG |
| 输入 | 任务目标、上下文、可用工具列表 |
| 输出 | 结构化执行计划（Plan 对象，包含 steps 和 dependencies） |
| 约束 | 计划步骤数上限 50；依赖关系必须无环 |

### 2.5 Executor

| 属性 | 说明 |
|---|---|
| 模块路径 | `backend/app/agent/nodes/executor.py` |
| 核心职责 | 调度执行计划中的步骤、调用工具、管理执行上下文 |
| 输入 | 当前待执行步骤、执行状态 |
| 输出 | 工具调用请求、步骤执行状态更新 |
| 约束 | 并行执行无依赖步骤；串行执行有依赖步骤 |

### 2.6 Verifier

| 属性 | 说明 |
|---|---|
| 模块路径 | `backend/app/agent/nodes/verifier.py` |
| 核心职责 | 独立验证执行结果是否满足完成标准 |
| 输入 | 执行结果、验收标准、上下文证据 |
| 输出 | 验证结果（passed/failed）、验证详情、失败原因 |
| 设计原则 | 基于客观证据验证；不依赖 LLM 自我声明；支持多种验证策略 |

### 2.7 Replanner

| 属性 | 说明 |
|---|---|
| 模块路径 | `backend/app/agent/nodes/replanner.py` |
| 核心职责 | 分析失败原因、生成调整后的执行计划 |
| 输入 | 失败原因、当前执行状态、历史执行记录 |
| 输出 | 调整后的执行计划 |
| 约束 | 重规划次数上限 3 次；新计划需重新校验 |

### 2.8 Memory Manager

| 属性 | 说明 |
|---|---|
| 模块路径 | `backend/app/agent/memory/manager.py` |
| 核心职责 | 短期上下文管理、长期记忆检索与写入 |
| 输入 | 当前上下文、检索查询、记忆内容 |
| 输出 | 相关记忆列表、记忆存储状态 |
| 存储后端 | PostgreSQL（元数据）+ Milvus（向量） |

### 2.9 Tool Registry

| 属性 | 说明 |
|---|---|
| 模块路径 | `backend/app/tools/registry.py` |
| 核心职责 | 工具注册、工具发现、工具元数据管理 |
| 关键功能 | register(tool)、get_tool(name)、list_tools()、validate_params() |
| 设计原则 | 白名单机制；Schema 驱动；风险等级标记 |

### 2.10 Provider Adapter

| 属性 | 说明 |
|---|---|
| 模块路径 | `backend/app/providers/` |
| 核心职责 | 模型调用抽象、统一请求/响应格式、错误分类 |
| 关键组件 | BaseProvider、QwenProvider、ProviderFactory |
| 设计原则 | 统一接口；平台差异隔离；Token 统计标准化 |

### 2.11 Checkpointer

| 属性 | 说明 |
|---|---|
| 模块路径 | LangGraph 内置 + `backend/app/agent/checkpoint.py` |
| 核心职责 | Agent 执行状态持久化、Checkpoint 保存与加载 |
| 存储后端 | PostgreSQL（通过 LangGraph PostgreSQL Checkpointer） |
| 设计原则 | 由 LangGraph 管理图状态；业务数据与图状态分离；初始化通过独立 CLI，普通启动只校验 |

### 2.12 Artifact Storage

| 属性 | 说明 |
|---|---|
| 模块路径 | `backend/app/storage/` |
| 核心职责 | 文件存储抽象、本地存储实现、对象存储预留 |
| 关键组件 | StorageInterface、LocalStorage、S3Storage（预留） |
| 设计原则 | 接口抽象；路径安全；用户隔离 |

---

## 三、核心架构图

### 3.1 系统总体架构图

```mermaid
graph TB
    subgraph Client["客户端"]
        Web["Vue 3 Web App"]
    end

    subgraph API["API Layer"]
        FastAPI["FastAPI Application"]
        Auth["JWT Auth Middleware"]
        SSE["SSE Endpoint"]
    end

    subgraph App["Application Layer"]
        AuthSvc["Auth Service"]
        ConvSvc["Conversation Service"]
        TaskSvc["Task Service"]
        ApprovalSvc["Approval Service"]
        FileSvc["File Service"]
    end

    subgraph Agent["Agent Runtime Layer"]
        Graph["LangGraph StateGraph"]
        Analyzer["Task Analyzer"]
        Planner["Planner"]
        Validator["Plan Validator"]
        Executor["Executor"]
        Observer["Observer"]
        Verifier["Verifier"]
        Replanner["Replanner"]
        Memory["Memory Manager"]
    end

    subgraph Tools["Tool Layer"]
        Registry["Tool Registry"]
        FileTool["File Tool"]
        CodeTool["Code Tool"]
        HttpTool["HTTP Tool"]
    end

    subgraph Infra["Infrastructure Layer"]
        PG[("PostgreSQL")]
        Redis[("Redis")]
        Milvus[("Milvus")]
        FS[("Local File System")]
        Qwen["Qwen AI Platform"]
    end

    Web --> FastAPI
    FastAPI --> Auth
    FastAPI --> SSE
    FastAPI --> AuthSvc
    FastAPI --> ConvSvc
    FastAPI --> TaskSvc
    FastAPI --> ApprovalSvc
    FastAPI --> FileSvc

    TaskSvc --> Graph
    Graph --> Analyzer
    Analyzer --> Planner
    Planner --> Validator
    Validator --> Executor
    Executor --> Observer
    Observer --> Verifier
    Verifier -->|Pass| Graph
    Verifier -->|Fail| Replanner
    Replanner --> Executor
    Executor --> Registry
    Registry --> FileTool
    Registry --> CodeTool
    Registry --> HttpTool
    Memory --> Milvus

    AuthSvc --> PG
    ConvSvc --> PG
    TaskSvc --> PG
    ApprovalSvc --> PG
    FileSvc --> PG
    FileSvc --> FS
    Graph --> PG
    TaskSvc --> Redis
    Executor --> Qwen
```

### 3.2 Agent 执行流程图

```mermaid
flowchart TD
    Start([START]) --> Analyze[TASK_ANALYSIS]
    Analyze --> Plan[PLANNING]
    Plan --> Validate[PLAN_VALIDATION]
    Validate -->|Valid| Execute[EXECUTION]
    Validate -->|Invalid| Plan
    Execute --> Observe[OBSERVATION]
    Observe --> Verify[VERIFICATION]
    Verify -->|Pass| Complete([COMPLETED])
    Verify -->|Fail| CheckReplan{Can Replan?}
    CheckReplan -->|Yes| Replan[REPLANNING]
    Replan --> Validate
    CheckReplan -->|No| Failed([FAILED])
    Execute -->|Need Approval| WaitApproval[WAITING_APPROVAL]
    WaitApproval -->|Approved| Execute
    WaitApproval -->|Rejected| Failed
    Execute -->|Cancelled| Cancelled([CANCELLED])
```

注：REPLANNING 后必须经过 PLAN_VALIDATION（P1-009），与 AGENT_DESIGN.md 3.1 一致。

### 3.3 核心模块依赖图

```mermaid
graph LR
    subgraph API_Layer
        Router["API Router"]
    end

    subgraph App_Layer
        TaskService["TaskService"]
        AuthService["AuthService"]
    end

    subgraph Agent_Layer
        AgentGraph["AgentGraph"]
        PlannerNode["Planner"]
        ExecutorNode["Executor"]
        VerifierNode["Verifier"]
    end

    subgraph Tool_Layer
        ToolRegistry["ToolRegistry"]
        BaseTool["BaseTool"]
    end

    subgraph Infra_Layer
        TaskRepo["TaskRepository"]
        QwenProvider["QwenProvider"]
        CheckpointSaver["CheckpointSaver"]
    end

    Router --> TaskService
    Router --> AuthService
    TaskService --> AgentGraph
    TaskService --> TaskRepo
    AgentGraph --> PlannerNode
    AgentGraph --> ExecutorNode
    AgentGraph --> VerifierNode
    ExecutorNode --> ToolRegistry
    ExecutorNode --> QwenProvider
    ToolRegistry --> BaseTool
    AgentGraph --> CheckpointSaver
```

### 3.4 数据流图

```mermaid
flowchart LR
    subgraph Input
        UserMsg["用户消息"]
        Files["上传文件"]
    end

    subgraph Processing
        TaskCreate["创建任务"]
        AgentExec["Agent 执行"]
        ToolCall["工具调用"]
        ResultVerify["结果验证"]
    end

    subgraph Storage
        TaskDB[("任务数据")]
        MsgDB[("消息数据")]
        EventDB[("事件数据")]
        VectorDB[("向量记忆")]
        FileStore[("文件存储")]
    end

    subgraph Output
        SSEEvent["SSE 事件"]
        FinalResult["最终结果"]
        Artifacts["交付文件"]
    end

    UserMsg --> TaskCreate
    Files --> FileStore
    TaskCreate --> TaskDB
    TaskCreate --> AgentExec
    AgentExec --> ToolCall
    ToolCall --> EventDB
    ToolCall --> ResultVerify
    ResultVerify --> FinalResult
    FinalResult --> MsgDB
    FinalResult --> Artifacts
    Artifacts --> FileStore
    AgentExec --> SSEEvent
    AgentExec --> VectorDB
```

### 3.5 任务恢复流程图

```mermaid
flowchart TD
    Start([服务启动 / Recovery 周期扫描]) --> Scan[扫描 PENDING / RUNNING / WAITING_APPROVAL]
    Scan --> Pending{PENDING?}
    Pending -->|是| Reschedule[重新提交调度]
    Pending -->|否| Running{RUNNING?}
    Running -->|租约未过期| Skip[跳过，仍有活跃执行者]
    Running -->|租约已过期 / 无 owner| Takeover[原子获取新租约]
    Takeover --> LoadCP[加载 Checkpoint]
    LoadCP --> CPValid{Checkpoint 有效?}
    CPValid -->|否| MarkFailed[标记 FAILED]
    CPValid -->|是| Resume[从 Checkpoint 恢复执行]
    Scan --> Waiting{WAITING_APPROVAL?}
    Waiting -->|审批 pending 且未过期| Keep[保持等待]
    Waiting -->|已决策 / 已过期| ResumeDecision[按决策恢复或终结]
    Waiting -->|审批缺失 / 不一致| FailInconsistent[标记 FAILED 并记录原因]
```

---

## 四、模型接入架构

### 4.1 Provider Adapter 设计

#### 4.1.1 架构目标

- 统一模型调用接口，隔离不同模型平台的 API 差异
- 支持多平台扩展（当前仅 Qwen，预留其他平台）
- 标准化 Token 统计和成本计算
- 统一的超时、重试、错误分类机制

#### 4.1.2 核心组件

```
┌─────────────────────────────────────────────────────────┐
│                    Provider Factory                      │
│  - create_provider(platform: str) -> BaseProvider       │
│  - 根据配置创建对应平台的 Provider 实例                    │
└─────────────────────────────────────────────────────────┘
                           │
           ┌───────────────┼───────────────┐
           ▼               ▼               ▼
    ┌────────────┐  ┌────────────┐  ┌────────────┐
    │ QwenProvider│  │  BaseProvider│  │ FutureProvider│
    │  (千问平台)  │  │   (抽象基类)  │  │   (预留)     │
    └────────────┘  └────────────┘  └────────────┘
```

#### 4.1.3 Base Provider 接口

```python
from abc import ABC, abstractmethod
from typing import AsyncIterator
from pydantic import BaseModel

class ModelRequest(BaseModel):
    """统一模型请求"""
    messages: list[dict[str, str]]
    model: str
    temperature: float = 0.7
    max_tokens: int | None = None
    tools: list[dict] | None = None
    tool_choice: str | None = None
    stream: bool = False
    timeout: float = 60.0

class ModelResponse(BaseModel):
    """统一模型响应"""
    content: str
    tool_calls: list[dict] | None = None
    finish_reason: str
    usage: TokenUsage
    model: str
    raw_response: dict | None = None

class TokenUsage(BaseModel):
    """Token 使用统计"""
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int

class BaseProvider(ABC):
    """模型 Provider 抽象基类"""

    @abstractmethod
    async def chat_completion(
        self,
        request: ModelRequest,
    ) -> ModelResponse:
        """同步聊天补全"""
        ...

    @abstractmethod
    async def chat_completion_stream(
        self,
        request: ModelRequest,
    ) -> AsyncIterator[ModelResponse]:
        """流式聊天补全"""
        ...

    @abstractmethod
    def count_tokens(self, text: str, model: str) -> int:
        """计算文本 Token 数"""
        ...

    @abstractmethod
    def get_model_pricing(self, model: str) -> ModelPricing:
        """获取模型定价"""
        ...
```

#### 4.1.4 Qwen Provider 实现要点

```python
class QwenProvider(BaseProvider):
    """千问 AI 平台 Provider"""

    def __init__(self, api_key: str, base_url: str):
        self.api_key = api_key
        self.base_url = base_url
        self.client = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=60.0,
        )

    async def chat_completion(
        self,
        request: ModelRequest,
    ) -> ModelResponse:
        # 1. 将统一请求转换为千问平台格式
        qwen_request = self._convert_request(request)

        # 2. 发送 HTTP 请求（带重试）
        response = await self._request_with_retry(qwen_request)

        # 3. 将千问响应转换为统一格式
        return self._convert_response(response, request.model)

    def _convert_request(self, request: ModelRequest) -> dict:
        """转换为千问平台请求格式"""
        # 注意：具体格式以千问平台实际 API 文档为准
        # 不同模型可能有不同的参数支持
        ...

    def _convert_response(self, response: dict, model: str) -> ModelResponse:
        """转换为统一响应格式"""
        ...
```

#### 4.1.5 统一请求/响应模型

**统一请求模型字段**：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| messages | list[dict] | 是 | 对话消息列表，role + content |
| model | str | 是 | 模型标识，如 qwen-plus、qwen-max |
| temperature | float | 否 | 采样温度，默认 0.7 |
| max_tokens | int | 否 | 最大生成 Token 数 |
| tools | list[dict] | 否 | 可用工具定义列表 |
| tool_choice | str | 否 | 工具选择策略 |
| stream | bool | 否 | 是否流式输出，默认 false |
| timeout | float | 否 | 请求超时时间（秒），默认 60 |

**统一响应模型字段**：

| 字段 | 类型 | 说明 |
|---|---|---|
| content | str | 生成文本内容 |
| tool_calls | list[dict] | 工具调用列表（如有） |
| finish_reason | str | 结束原因（stop/tool_calls/length） |
| usage | TokenUsage | Token 使用统计 |
| model | str | 实际使用的模型 |
| raw_response | dict | 原始平台响应（调试用） |

#### 4.1.6 Tool Calling 适配

不同模型平台的 Tool Calling 格式存在差异，适配策略：

```python
class ToolCallAdapter:
    """Tool Calling 格式适配器"""

    @staticmethod
    def to_platform_format(
        tools: list[ToolDefinition],
        platform: str,
    ) -> list[dict]:
        """将统一工具定义转换为平台格式"""
        if platform == "qwen":
            return QwenToolAdapter.convert(tools)
        raise ValueError(f"Unsupported platform: {platform}")

    @staticmethod
    def from_platform_response(
        response: dict,
        platform: str,
    ) -> list[ToolCall]:
        """将平台响应转换为统一工具调用格式"""
        if platform == "qwen":
            return QwenToolAdapter.parse_response(response)
        raise ValueError(f"Unsupported platform: {platform}")
```

**注意事项**：
- 千问平台不同模型（qwen-plus、qwen-max、qwen-turbo）的 Tool Calling 能力可能不同
- 部分模型可能不支持并行工具调用
- 具体 API 地址、模型标识和参数以实际平台接口验证为准
- 需要在实现时根据实际平台文档调整适配逻辑

#### 4.1.7 超时与重试机制

```python
class RetryConfig(BaseModel):
    """重试配置"""
    max_retries: int = 3
    base_delay: float = 1.0
    max_delay: float = 30.0
    exponential_base: float = 2.0
    retryable_errors: list[str] = [
        "rate_limit_exceeded",
        "timeout",
        "server_error",
        "network_error",
    ]

class ProviderError(Exception):
    """Provider 错误基类"""
    def __init__(
        self,
        message: str,
        error_type: str,
        retryable: bool = False,
        status_code: int | None = None,
    ):
        self.message = message
        self.error_type = error_type
        self.retryable = retryable
        self.status_code = status_code

class ErrorType:
    """错误类型分类"""
    AUTHENTICATION = "authentication_error"      # 认证失败，不可重试
    PERMISSION = "permission_error"               # 权限不足，不可重试
    INVALID_REQUEST = "invalid_request_error"     # 请求无效，不可重试
    RATE_LIMIT = "rate_limit_exceeded"            # 限流，可重试
    TIMEOUT = "timeout"                           # 超时，可重试
    SERVER_ERROR = "server_error"                 # 服务器错误，可重试
    NETWORK_ERROR = "network_error"               # 网络错误，可重试
    UNKNOWN = "unknown_error"                     # 未知错误
```

**重试策略**：
- 指数退避：delay = min(base_delay * (2 ^ attempt), max_delay)
- 最大重试次数：3 次
- 仅对可重试错误进行重试
- 记录重试日志

#### 4.1.8 Token 统计

```python
class TokenTracker:
    """Token 使用追踪器"""

    def __init__(self):
        self.records: list[TokenUsageRecord] = []

    def record(
        self,
        task_id: str,
        run_id: str,
        model: str,
        usage: TokenUsage,
    ) -> None:
        """记录一次模型调用的 Token 使用"""
        ...

    def get_task_total(self, task_id: str) -> TokenUsage:
        """获取任务总 Token 消耗"""
        ...

    def estimate_cost(self, model: str, usage: TokenUsage) -> Decimal:
        """估算成本"""
        pricing = self.get_model_pricing(model)
        return (
            usage.prompt_tokens * pricing.input_price
            + usage.completion_tokens * pricing.output_price
        ) / 1000  # 假设定价为每千 Token
```

---

## 五、进程内执行架构

### 5.1 架构定位

**已冻结决策**：FastAPI 进程内异步执行。

**重要说明**：
- 进程内异步执行 ≠ 持久化任务队列
- asyncio 后台任务不具备崩溃恢复能力
- 不假设 asyncio 任务可以跨进程执行
- FastAPI BackgroundTasks 不是持久化任务队列，不能用于任务执行

**首版执行模式**：
- 单实例部署
- 有界并发控制
- 持久化状态 + 启动/周期恢复扫描
- 多实例和独立 Worker 作为后续演进方案

### 5.2 asyncio 执行管理

#### 5.2.1 执行管理器

**设计约束（审查修订）**：
- 本进程执行槽位只由 Semaphore 负责；`running_tasks` 字典仅用于取消跟踪。用户级并发
  准入由 PostgreSQL 用户行锁 + 活动 Run/Task 计数完成，不由 Semaphore 决定。
- 每个执行必须先在数据库**获取执行所有权（租约）**后才能运行，内存状态不作为所有权依据。
- 提交策略（Batch 03 校准）：Dispatcher 在 Semaphore 槽位可用后领取 pending Run；不因本地槽位暂满而拒绝已持久化的 Run。Semaphore 只约束本进程，不是数据库所有权。
- 公平选择（Batch 03-B-C）：Dispatcher 与 Recovery 共用一个进程内用户级轮转环；每轮在 PostgreSQL 中选出每个合格用户的最佳 Pending Run，再按环顺序选择用户。成功 COMMIT 后该用户移到环尾；失败候选不推进公平状态。环只保留当前合格用户，进程重启后允许重置，不提供跨进程/跨实例公平性。

```python
class ExecutionManager:
    """执行管理器：管理进程内任务执行"""

    def __init__(self, max_concurrent: int = 5, instance_id: str = ""):
        self.max_concurrent = max_concurrent
        self.semaphore = asyncio.Semaphore(max_concurrent)
        self.running_tasks: dict[str, asyncio.Task] = {}  # 仅用于取消跟踪
        self.instance_id = instance_id  # 本进程实例标识，用于执行所有权
        self._shutdown = False

    async def submit_task(
        self,
        task_id: str,
        run_id: str,
        coro: Coroutine,
    ) -> str:
        """提交任务执行（调用前必须已通过 acquire_lease 获取执行权）"""
        if self._shutdown:
            raise RuntimeError("ExecutionManager is shutting down")

        # 伪代码：真实 Dispatcher 在本地槽位可用后领取 pending Run。
        # 不得用 semaphore.locked() 判断跨进程所有权或数据库并发准入。
        exec_task = asyncio.create_task(
            self._execute_with_semaphore(task_id, run_id, coro)
        )
        self.running_tasks[run_id] = exec_task
        return run_id

    async def _execute_with_semaphore(
        self,
        task_id: str,
        run_id: str,
        coro: Coroutine,
    ) -> None:
        """在信号量控制下执行，执行期间维持心跳续约"""
        async with self.semaphore:
            heartbeat = asyncio.create_task(self._heartbeat_loop(run_id))
            try:
                await coro
            except asyncio.CancelledError:
                await self._handle_cancellation(task_id, run_id)
                raise
            except Exception as e:
                await self._handle_failure(task_id, run_id, e)
                raise
            finally:
                heartbeat.cancel()
                await self._release_lease(run_id)
                self.running_tasks.pop(run_id, None)

    async def _heartbeat_loop(self, run_id: str, interval: float = 15.0) -> None:
        """心跳续约：防止租约过期被其他实例接管"""
        while True:
            await asyncio.sleep(interval)
            await renew_lease(run_id, self.instance_id, ttl_seconds=60)

    async def cancel_task(self, run_id: str) -> bool:
        """取消任务"""
        if run_id in self.running_tasks:
            self.running_tasks[run_id].cancel()
            return True
        return False
```

**执行所有权与租约（P0-002 修复）**：

execution_runs 表新增字段（见 DATABASE.md 3.6）：
- `execution_owner`：当前持有执行权的实例 ID
- `lease_expires_at`：租约过期时间
- `heartbeat_at`：最近心跳时间
- `lease_generation`：栅栏令牌，每次获取租约递增
- `last_event_sequence`：Run 级事件序号分配器

```python
async def acquire_lease(run_id: str, instance_id: str, ttl_seconds: int = 60) -> LeaseFence | None:
    """原子获取执行权。只有租约空闲（无 owner 或已过期）才能获取成功。

    返回 None 表示该 Run 正被其他执行上下文持有，禁止重复执行。
    每次获取递增 lease_generation（fencing token）：旧执行者的后续写入
    必须携带 (owner, generation) 校验，从而在接管后被迫失效。
    """
    result = await session.execute(
        update(ExecutionRun)
        .where(ExecutionRun.id == run_id)
        .where(
            or_(
                ExecutionRun.execution_owner.is_(None),
                ExecutionRun.lease_expires_at.is_(None),
                ExecutionRun.lease_expires_at < func.now(),
            )
        )
        .values(
            execution_owner=instance_id,
            lease_expires_at=func.now() + timedelta(seconds=ttl_seconds),
            heartbeat_at=func.now(),
            lease_generation=ExecutionRun.lease_generation + 1,
        )
        .returning(ExecutionRun.lease_generation)
    )
    generation = result.scalar_one_or_none()
    return LeaseFence(instance_id, generation) if generation is not None else None
```

**栅栏校验（fencing）**：所有执行侧写入（`update_status_fenced`、`renew_lease`、事件追加）都必须以 `execution_owner = :me AND lease_generation = :my_generation` 为条件。仅存在 `version` 字段**不足以**提供该保证：旧执行者可以持有旧 `version` 并在接管后以新读取值写入；而 `lease_generation` 在接管时单调递增，使旧执行者的栅栏条件永久失败。

**优雅停机（P1-016 修复）**：

```python
    async def shutdown(self, timeout: float = 30.0) -> None:
        """优雅关闭：停止接收 → 等待窗口 → 释放租约 → 状态交由启动恢复接管"""
        self._shutdown = True  # 1. 停止接收新任务

        if self.running_tasks:
            # 2. 等待窗口期，让任务尽量到达安全点
            await asyncio.wait(self.running_tasks.values(), timeout=timeout)

            # 3. 取消剩余任务；数据库中 RUNNING 状态保持不变，
            #    由周期恢复扫描按租约过期后接管，不在这里强行标记终态
            for task in self.running_tasks.values():
                task.cancel()

        # 4. 释放本实例持有的全部租约，使恢复检查可立即接管
        await release_leases_by_owner(self.instance_id)
```

**停机语义说明**：
- 优雅停机与进程崩溃走**同一套恢复路径**（租约过期 + 启动检查），不区分对待。
- 停机时被取消的工具调用按 P0-003 的模糊结果策略处理，不盲目重试。
- **Batch 03 冻结决策 D05 覆盖上文示例中的 `release_leases_by_owner`**：停机不提前释放
  仍可能被旧执行者使用的租约；Run 保持非终态，租约 TTL 过期后由恢复扫描接管。
  任何实现都不得把停机路径写成按 owner 批量释放租约。

#### 5.2.2 有界并发控制

| 配置项 | 默认值 | 说明 |
|---|---|---|
| max_concurrent_tasks | 5 | 本进程最大执行槽位数 |
| max_user_concurrent | 3 | 单用户最大并发任务数 |
| max_user_pending_tasks | 10 | 单用户待执行（Pending）任务准入上限 |
| max_global_pending_tasks | 100 | 系统全局待执行（Pending）任务准入上限 |
| database_pool_size / max_overflow | 20 / 10 | SQLAlchemy 业务连接池容量（有界） |
| database_pool_timeout_seconds | 3 | 业务连接池获取上界 |
| database_statement_timeout_seconds | 5 | 业务连接默认语句上界 |
| database_lock_timeout_seconds | 2 | 业务连接默认锁等待上界 |
| task_admission_transaction_timeout_seconds | 8 | 准入临界区业务预算 |
| checkpoint pool min / max / timeout | 1 / 6 / 3 | 独立 psycopg Checkpoint 池 |
| sse_max_connections_per_user / global | 5 / 30 | 进程内 SSE 连接联合准入 |
| task_timeout | 1800 | 单任务最大执行时间（秒） |
| step_timeout | 300 | 单步骤最大执行时间（秒） |
| tool_timeout | 60 | 单工具调用超时时间（秒） |

**并发控制实现**：
- 本进程执行槽位：asyncio.Semaphore（仅本进程，不是跨进程/全局并发控制）
- 用户并发：PostgreSQL 用户行锁 + 活动 Run/Task 计数原子准入（Batch 03）；Redis 只做缓存/健康检查，不参与执行权判定
- Pending 准入（Batch 03-B-B）：`pg_advisory_xact_lock` 全局准入锁串行化“容量检查 + Task/Run/Message 写入”，随后获取用户行锁；锁序为全局准入锁 → 用户行锁，Dispatcher 的公平领取 `claim_pending_candidate` 只取用户行锁，不存在反向锁序；原 `claim_next_pending` 仅保留为非生产 FIFO 兼容入口。事务级 `lock_timeout` 超时（SQLSTATE 55P03）返回 `503/50301`。
- 公平调度（Batch 03-B-C）：
  - 候选查询在 PostgreSQL 中以 `DISTINCT ON (Task.user_id)` 选出每个合格用户的最佳 Pending Run；
    合格条件包括 Run pending、Task 活跃且未删除、无有效租约、用户未禁用/未删除、
    用户活动执行数低于 `max_user_concurrent`。查询上限为
    `max(256, max_global_pending_tasks + max_concurrent_tasks + max_user_concurrent)`。
  - 用户内部顺序保持 `Task.priority ASC, ExecutionRun.created_at ASC, ExecutionRun.id ASC`；
    用户之间按进程内轮转环选择。环初始顺序取候选的 priority/created_at 顺序，成功领取后
    用户移到环尾；无合格候选的用户离开环，新合格用户从环尾进入。环大小不超过当前候选
    用户数，不使用 Python `hash()`。
  - 候选选择只是提示：最终领取仍必须获得用户行锁，复检用户禁用状态、活动执行数、
    Task 活跃状态、Run pending 状态与有效租约，并使用既有 fence/generation 更新租约；
    同一 Run 不可能被两个合法领取者同时成功。
  - Dispatcher 仍先获得本进程 Semaphore 槽位；一次领取最多进行有界次数的跨用户重选，
    不因单个候选竞争失败而停止整轮；没有合格候选时才释放槽位并按既有间隔轮询。
  - Recovery 的正常 Pending Claim 复用同一公平领取入口与轮转状态；过期租约接管、
    Running/Waiting Approval 恢复和终态修复不进入公平轮转，也不被公平性延迟。
  - 禁用/软删除用户不会被新 Pending Claim 领取；其历史 Task/Run 保留，Batch B Pending
    容量统计不变，因此仍可能占用全局 Pending 名额（账号生命周期治理的遗留项）。
- PostgreSQL 资源保护（Batch 03-B-D）：
  - 业务 SQLAlchemy Engine 显式使用 `READ COMMITTED`，不依赖服务器默认隔离级别；
    连接池 `pool_size=20`、`max_overflow=10`、`pool_timeout=3s`，均为有限值。
  - 业务连接默认 `statement_timeout=5s`、`lock_timeout=2s`；连接建立超时与池获取
    超时同样有界。超时只影响业务池，不套用到 Alembic、Checkpoint 或管理操作。
  - Task 准入整体业务预算默认 8 秒，用单调时钟覆盖全局锁等待、用户行锁、COUNT、
    INSERT、外键检查与 Message 写入；每次数据库操作组前将剩余预算作为事务局部
    `statement_timeout` / `lock_timeout` 应用。获取锁后不再把 `lock_timeout` 恢复为 0。
    这是操作级预算，不是严格整体 wall-clock 硬截止：同一组内多条 SQL 可分别消耗
    该语句超时，整体耗时可能超过 8 秒；已发出 COMMIT 的结果不确定时不得自动重放
    非幂等创建。
  - 连接池耗尽、锁/语句等待、死锁、内建 socket/操作 `TimeoutError` 与已确认的连接
    失效（含 asyncpg 直接抛出的 socket `ConnectionError`）映射为 `503/50301`；仅凭
    `OperationalError` / `InterfaceError` 类型或隐式 `__context__` 不构成瞬时资源证据。
    内建 `TimeoutError` 在分类函数中视为瞬时；裸异常若绕过 SQLAlchemy 数据库异常
    包装，仍按既有通用异常边界处理。SQLSTATE 只从可信驱动异常（`psycopg.Error`、
    `asyncpg.PostgresError`）或 SQLAlchemy `DBAPIError.orig` 的真实驱动异常提取，
    并校验五位大写字母数字格式；任意异常上同名属性或任意 `orig` 属性不被信任。
    完整性错误、编程错误和非资源型数据库错误保持 500，不被伪装成 503，也不做
    无条件事务重试。`57014` 只按查询取消分类，不推断一定是 statement_timeout。
- Checkpoint 故障隔离（Batch 03-B-D）：
  - 官方 psycopg 池独立于 SQLAlchemy，默认 `min_size=1`、`max_size=6`、
    `timeout=3s`；总连接上界为业务池 30 + Checkpoint 6（另加管理与测试连接）。
  - 每个池连接通过 `configure` 设置会话级 PostgreSQL `statement_timeout` 与
    `lock_timeout`；`aget_tuple` / `aget` / `alist` / delta 读取、`check()` 和
    `setup()` 的 SQL 与 advisory lock 等待均受服务端超时约束。fenced 写路径继续使用
    更严格的事务局部设置，COMMIT/ROLLBACK 后恢复会话默认值。
  - 池获取超时、锁/语句等待与连接不可用为 `CheckpointBusyError`；owner/generation/
    lease/thread/status 校验失败为 `CheckpointFenceError`。前者不是失去租约的证据，
    Runtime 停止当前尝试但不写终态；后者仍转为 `LeaseLostError`。
  - `check()` 在 schema 存在后执行一次真实表读取，使启动校验参与 relation lock 等待；
    `setup()` 的 advisory lock 等待同样有界。`close()` 使用有界池关闭。
  - fence 校验与官方 `aput`/`aput_writes` 仍在同一连接、同一事务、同一 Run 行锁内；
    资源故障处理不移动 fence 检查、不提前释放仍可能有效的租约。
- SSE 资源保护（Batch 03-B-D）：
  - 每用户 5 条、进程全局 30 条默认上限；用户级与全局计数在同一同步临界区联合
    准入，任一上限拒绝都不发生部分注册。全局拒绝返回 `503/50301`，用户上限保留
    `429/42901`；两者都先于 HTTP 200 与 SSE 响应建立。
  - 每条连接持有一次性 lease，响应/生成器/停机路径幂等释放；用户计数归零即清理
    用户状态。全局计数与 Runtime Semaphore 独立，SSE 不占用执行槽位。
  - SSE 每次数据库轮询使用短 Session，空闲与心跳期间不持有数据库连接；数据库不可用
    只产生有界错误/断开，不伪造 Task/Run 终态。
- 任务超时：asyncio.wait_for
- 工具超时：httpx timeout + asyncio.wait_for

> Pending 上限是准入限制，不是数据库绝对不变量：历史超限数据、Dispatcher 领取与 Recovery 均不因当前配置而被强制收敛。

### 5.3 任务生命周期

```
PENDING → RUNNING → COMPLETED
                 ↘ FAILED
                 ↘ CANCELLED
                 ↘ WAITING_APPROVAL → RUNNING（审批通过）
                                    ↘ FAILED（审批拒绝）
```

**状态定义**：

| 状态 | 说明 | 可转换到 |
|---|---|---|
| PENDING | 已创建，等待执行 | RUNNING, CANCELLED |
| RUNNING | 正在执行 | COMPLETED, FAILED, CANCELLED, WAITING_APPROVAL |
| WAITING_APPROVAL | 等待人工审批 | RUNNING, FAILED, CANCELLED |
| COMPLETED | 执行完成 | （终态） |
| FAILED | 执行失败 | （终态） |
| CANCELLED | 已取消 | （终态） |

### 5.4 执行超时

**多级超时控制**：

1. **任务级超时**：整个任务执行的最大时间
   - 默认 30 分钟
   - 可通过任务配置覆盖
   - 超时后标记任务为 FAILED，原因 TIMEOUT

2. **步骤级超时**：单个执行步骤的最大时间
   - 默认 5 分钟
   - 超时后触发重规划

3. **工具级超时**：单个工具调用的最大时间
   - 默认 60 秒
   - 超时后记录错误，可重试

**实现方式**：

```python
async def execute_with_timeout(
    coro: Coroutine,
    timeout: float,
    task_id: str,
) -> Any:
    """带超时的执行"""
    try:
        return await asyncio.wait_for(coro, timeout=timeout)
    except asyncio.TimeoutError:
        await record_timeout(task_id)
        raise TaskTimeoutError(f"Task {task_id} timed out after {timeout}s")
```

**超时语义（P1-006 修复）**：
- `asyncio.wait_for` 超时只取消**客户端等待**，不代表服务端未执行。HTTP 等外部工具在客户端超时后，服务端可能已受理并完成操作。
- 因此**工具调用超时必须归类为 `uncertain`（结果未知）**，按 5.10 的幂等性分流策略处理，禁止直接按 failed 重试。
- 任务级/步骤级超时属于内部执行预算控制，可安全标记失败并终止，不涉及外部副作用确认问题。

### 5.5 取消机制

**取消流程**：

1. 用户调用取消 API
2. 更新数据库任务状态为 CANCELLED
3. 向 ExecutionManager 发送取消信号
4. asyncio.Task.cancel() 取消执行任务
5. 执行上下文捕获 CancelledError
6. 清理执行资源
7. 记录取消审计日志
8. 推送 SSE 取消事件

**注意事项**：
- 正在执行的工具调用可能无法立即取消
- 需要处理取消时的数据一致性
- 取消后释放并发槽位

### 5.6 任务状态持久化

**持久化策略**：

| 数据 | 存储位置 | 持久化时机 |
|---|---|---|
| 任务基本信息 | PostgreSQL tasks 表 | 创建时、状态变更时 |
| 执行实例信息 | PostgreSQL execution_runs 表 | 创建时、状态变更时 |
| 执行步骤信息 | PostgreSQL execution_steps 表 | 步骤状态变更时 |
| Agent 图状态 | PostgreSQL（LangGraph Checkpointer） | 每个节点执行后 |
| 工具调用记录 | PostgreSQL tool_calls 表 | 调用前后 |
| 任务事件 | PostgreSQL task_events 表 | 事件发生时 |

**关键原则**：
- 业务状态与图状态分离
- 状态变更先写数据库，再推送事件
- 使用数据库事务保证一致性

### 5.7 Recovery：启动检查与周期扫描

**实现位置**：`app/agent/recovery.py`。`ExecutionCoordinator.start()` 启动 Recovery 循环；
启动后立即执行首轮 `scan_once()`，随后按 `TASKFORGE_RECOVERY_SCAN_INTERVAL_SECONDS`
（默认 15 秒）周期扫描。恢复不是只在应用启动时执行一次。

**恢复覆盖范围**：

| Run 状态 | 恢复动作 |
|---|---|
| PENDING | 先做孤儿协调：Task 已删除/终态时收敛 Run；其余通过 Dispatcher 的公平领取入口重新调度，并与 Dispatcher 共用进程内用户轮转状态；不做独立 FIFO 旁路。 |
| RUNNING | 仅在租约已过期或没有 owner 时原子接管；租约未过期说明仍有活跃执行者，跳过。接管后从 Checkpoint 恢复；无法恢复时标记 FAILED。 |
| WAITING_APPROVAL | 审批 pending 且未过期：跳过等待；已批准/已拒绝/已过期：携带决策快照恢复；审批缺失或不一致：FAILED 并记录原因。 |

**审批超时**：每轮先调用 `ApprovalService.expire_due()`，把到期 pending 审批持久化为
`expired` 并追加事件；审批超时采用“惰性判定 + 恢复扫描”双通道，不依赖进程内定时器。

**实现要点**：

- 恢复必须幂等可重入；重复扫描不得产生额外副作用。
- 本地执行槽位由 Semaphore 限制；没有本地槽位时，Recovery 不获取数据库租约，也不阻塞扫描。
- 接管必须使用 `execution_owner + lease_generation` 原子 fence；旧执行者的写入会被拒绝。
- 恢复失败不伪造终态；明确的孤儿/不一致才写 FAILED，其余留待下一轮。
- 每批候选有界（默认 20），避免长审批队列或大量 Run 阻塞后续扫描。
- 业务数据库是事实来源；Checkpoint 与业务冲突时以业务表为准。

### 5.8 Checkpoint 协调与原子 Fencing

**Checkpoint 与业务数据库的协调**：

| 职责 | LangGraph Checkpointer | 业务数据库 |
|---|---|---|
| 存储内容 | Agent 图状态（State） | 业务实体（Task、Run、Step） |
| 生命周期 | 随 Thread 管理 | 随业务实体管理 |
| 查询方式 | 通过 thread_id | SQL 查询 |
| 一致性 | 最终一致 | 强一致（事务） |

**协调机制**：
- 每个 Run 对应一个 thread_id；thread_id 由服务端生成，只从合法 Run 获取。
- 业务数据库记录 thread_id 关联。
- Checkpoint 用于恢复执行上下文；业务数据库用于查询和展示。
- 业务数据库是事实来源；Checkpoint 与业务冲突时以业务表为准。

**原子 Fencing（v1.3.0 修正）**：

仅“先查询租约、再调用官方 Checkpointer”存在 TOCTOU 窗口，禁止使用。执行侧写入必须：

1. 从独立 psycopg `AsyncConnectionPool` 取一个连接；
2. 开启显式事务，`SELECT ... FROM execution_runs WHERE id=? FOR UPDATE`；
3. 在同一事务内校验 `execution_owner`、`lease_generation`、`status IN ('running','waiting_approval')`、`lease_expires_at > now()`、`thread_id`；
4. 将官方 `AsyncPostgresSaver` 绑定到**同一个连接**，调用 `aput`/`aput_writes`；
5. 事务提交时 Checkpoint 与 fence 校验一起生效，异常时一起回滚。

接管操作（`UPDATE execution_runs ... lease_generation+1`）必须等待该行锁；因此线性化顺序只能是“旧写入 < 接管”或“接管 < 旧写入被拒绝”。`lock_timeout`/`statement_timeout` 必须有界，锁等待超时分类为可重试的 `CheckpointBusyError`。

**初始化**：
- `checkpoint_*` 表由官方 `AsyncPostgresSaver.setup()` 管理，不写入 Alembic。
- 使用 `python -m app.agent.checkpoint_cli setup` 独立初始化；advisory lock 防止并发初始化。
- 普通应用启动只校验表存在，不执行 DDL；`TASKFORGE_CHECKPOINT_SETUP_ON_STARTUP=true` 仅本地开发使用。

### 5.9 SSE 事件推送（PostgreSQL 轮询）

**实际链路**：

```
Agent 节点 / Application Service
    ↓ 追加事件
PostgreSQL task_events（append-only；Run 级 sequence_number）
    ↓ SSEStreamService 按 sequence_number > Last-Event-ID 轮询
公开事件白名单投影（schemas/event.py）
    ↓
HTTP text/event-stream
    ↓
前端 Fetch + ReadableStream（Bearer Header + Last-Event-ID）
```

**关键语义**：

- PostgreSQL 是唯一可靠事件来源；SSE **不是**进程内队列广播，也不依赖 Redis Pub/Sub。
- `Last-Event-ID` 是 Run 级恢复游标；服务端校验 Run 归属与游标上界后，从
  `task_events.sequence_number > cursor` 继续读取。
- 公开事件采用显式白名单。内部事件被过滤，因此客户端看到的 SSE `id` 允许出现缺口；
  客户端只按 id 单调递增去重，不得要求连续。
- 心跳是 SSE 注释帧 `: heartbeat`，不携带 `id/event/data`，不消耗序号。
- 连接生命周期发送 `: token_expired`、`: connection_expired`、`: server_shutdown`；
  终态事件排空后关闭连接。
- REST 是 Task/Run/Step/Tool/Token/最终回答的权威来源；SSE 只改变实时展示，
  不用 SSE 预览拼装完整 `final_answer`，也不用 SSE 计算 Token。
- 每用户最多 5 条并发连接（超出 HTTP 429），进程全局默认最多 30 条（超出
  `503/50301`）；单连接最长 900 秒；发送有超时上界。用户级与全局容量在返回
  HTTP 200 前联合检查，拒绝不产生部分注册。
- `SSEConnectionManager` 只管理每用户/全局连接配额与停机协调，不管理事件广播。
- 每条 SSE 数据库轮询使用短 Session，空闲等待与心跳不持有数据库连接；数据库不可用
  只产生有界错误/断开，不伪造终态。
- 单实例、无跨实例实时广播；不得宣称 SSE 具备跨进程全局能力。

### 5.10 风险与限制

**执行语义承诺（P0-003 修复，重要）**：

> 本系统提供 **at-least-once 调度 + 幂等去重**，**不承诺外部工具副作用的 exactly-once**。
> LangGraph Checkpointer 只能恢复图状态，无法回滚或确认外部系统已产生的副作用。

**工具模糊结果处理策略**：

工具调用结果只有两种**确定**状态：收到明确成功响应（completed）、收到明确失败响应（failed）。以下情况一律归为 **`uncertain`（结果未知）**，而非 failed：

| 场景 | 状态归类 | 恢复策略 |
|---|---|---|
| 工具执行成功但结果写入数据库失败 | uncertain | 按幂等性分流 |
| 客户端超时（服务端可能已受理） | uncertain | 按幂等性分流 |
| 进程崩溃时调用处于 running | uncertain | 按幂等性分流 |
| 明确返回业务失败/参数错误 | failed | 按重试策略处理 |

**按工具幂等性分流**：

| 工具属性 | uncertain 恢复策略 |
|---|---|
| 幂等工具（supports_idempotency=true） | 允许自动重试，通过幂等键去重 |
| 非幂等工具（supports_idempotency=false） | **禁止盲目重试**：进入人工确认队列，或按预配置策略（跳过/终止任务）处理 |
| 高风险非幂等工具 | 必须人工确认后才能继续 |

**进程崩溃风险**：
- 进程崩溃导致内存中执行任务丢失
- 缓解：Checkpoint 持久化 + 全状态启动/周期恢复扫描 + 执行租约
- 限制：正在执行的工具调用结果可能未知，按 uncertain 策略处理

**服务重启风险**：
- 重启期间新任务无法提交
- 缓解：优雅关闭（停止接收 → 释放租约 → 启动接管）
- 限制：长时间任务可能被强制终止，由恢复流程接管

**重复提交风险**：
- 客户端重试导致重复创建任务
- 缓解：Idempotency-Key + 数据库唯一约束（tasks.idempotency_key）

**重复副作用风险**：
- 工具调用可能产生副作用（如写文件、发请求）
- 缓解：两级幂等键 + 执行租约防重入 + uncertain 分流
- 明确：非幂等工具在结果未知时不自动重试

---

## 六、架构演进

### 6.1 演进路径

```
Phase 1: 单实例进程内执行（当前）
    ↓
Phase 2: 多实例 + 数据库协调
    ↓
Phase 3: 独立 Worker + 消息队列
    ↓
Phase 4: 分布式执行 + 服务网格
```

### 6.2 Phase 2: 多实例 + 数据库协调

**演进触发条件**：
- 单实例性能瓶颈
- 需要高可用部署

**核心变更**：
- 引入 Redis 分布式锁协调任务分配
- 数据库任务状态乐观锁
- 任务执行权竞争机制

**兼容性**：
- 现有代码基本不变
- 增加分布式协调层

### 6.3 Phase 3: 独立 Worker + 消息队列

**演进触发条件**：
- 任务执行时间增长
- 需要更可靠的执行保证
- 需要独立扩展执行能力

**核心变更**：
- 引入消息队列（如 Redis Streams、RabbitMQ）
- 独立 Worker 进程消费任务
- API 进程与 Worker 进程分离

**迁移策略**：
- 保持 ExecutionManager 接口不变
- 实现 QueueBasedExecutionManager
- 逐步迁移任务类型

### 6.4 演进原则

1. **接口稳定**：ExecutionManager 接口保持稳定
2. **渐进迁移**：支持多种执行模式共存
3. **向后兼容**：数据库 Schema 保持兼容
4. **可回滚**：每个阶段可独立回滚

---

## 七、附录

### 7.1 技术栈版本

| 组件 | 版本要求 | 说明 |
|---|---|---|
| Python | 3.11+ | 核心语言 |
| FastAPI | 0.109+ | Web 框架 |
| LangGraph | 1.2.x | Agent 编排（Phase 02 锁定） |
| LangChain Core | 1.8.x | 由 LangGraph 传递依赖 |
| SQLAlchemy | 2.0+ | ORM |
| Pydantic | 2.x | 数据校验 |
| PostgreSQL | 15+ | 主数据库 |
| Redis | 7+ | 缓存 |
| Milvus | 2.3+ | 向量数据库 |
| Vue | 3.5.x | 前端框架（04-C-1 锁定 3.5.46） |
| TypeScript | 5.6.x | 前端语言（strict） |
| Vite | 5.4.x | 前端构建 |
| Tailwind CSS | 3.4.x | 原子化样式 |
| shadcn-vue / reka-ui | 约定 / 2.12.x | 无样式可访问组件 |
| Pinia | 2.3.x | 客户端状态 |
| Axios | 1.x | REST 客户端 |
| Vitest / Playwright | 2.1.x / 1.65.x | 单元与 E2E |

**注意**：具体版本需经过兼容性验证后锁定。

### 7.2 参考文档

- REQUIREMENTS.md - 产品需求规格
- DATABASE.md - 数据库设计
- AGENT_DESIGN.md - Agent 详细设计
- API.md - API 接口规范
- SECURITY.md - 安全设计
- DEVELOPMENT.md - 开发规范
- DECISIONS.md - 架构决策记录
- FRONTEND_DESIGN.md - 前端设计文档

---

## 八、Batch 02 实现补充（2026-11-27）

### 8.1 Provider 分层

```text
app/providers/
├── schemas.py       # Provider 中立请求/响应/ToolCall/Usage
├── exceptions.py    # 错误分类、可重试性与凭据脱敏
├── base.py          # BaseProvider + ProtocolAdapter
├── openai_compatible.py  # 已确认的千问 OpenAI Compatible Adapter
├── qwen.py          # QwenProvider（传输/重试/校验，无内置协议默认值）
├── factory.py       # 配置诊断与受控 Adapter 注册
└── fake.py          # 虚构测试协议 + 脚本化 HTTP + 进程内 FakeProvider
```

- `BaseProvider` 只做模型调用；不执行工具、不修改 Task/Run、不访问业务数据库。
- `ProtocolAdapter` 是唯一了解平台线上格式的组件。`openai_compatible` 已按确认的
  千问协议实现并登记；其他未确认协议仍然关闭式失败，`FakeProtocolAdapter` 不登记为
  生产协议。
- `QwenProvider` 的端点、鉴权头、模型与能力全部由配置/Adapter 提供；默认连接超时、
  请求超时、最多 10 次重试、指数退避，并尊重平台返回的 `Retry-After`（受最大退避
  上限约束）。默认 HTTP 客户端不跟随重定向。
- 认证失败、非法请求、能力不支持不重试；限流、超时、5xx 可重试，但受有界预算约束。

### 8.2 工具层与执行服务

```text
app/tools/            # 契约、白名单、Calculator、Current Time
app/services/tool_execution.py
                      # 调用开始事务 → 工具执行 → 结果事务
```

- 工具执行服务复用 Batch 01 的 `tool_calls`、`tool_results`、`task_events`、
  `execution_runs.lease_generation`，不新增表或 Migration。
- 执行流程：身份/归属校验 → 租约与 fence 校验 → Registry 查找 → 参数 Schema 校验
  → 风险/审批策略 → 幂等查询 → 调用开始提交 → 执行 → 结果提交。
- 工具执行不持有数据库事务；结果写入与事件、调用终态在同一短事务中原子提交。
- 旧 generation 的 running 调用由接管者标记为 uncertain；旧执行者的写入被 fence
  拒绝。系统仍只承诺 at-least-once 调度 + 幂等去重，不承诺外部工具副作用
  exactly-once。
- 本批次未实现 Coordinator、完整 Agent Graph、审批 API、SSE、恢复扫描或心跳。
  （仅代表 Batch 02 时点；04-B 已实现 SSE，03-D 已实现 Recovery，见 §5.7、§5.9、§10。）

---

## 九、Batch 04-C-1 前端实现补充（2026-11-29）

### 9.1 表现层技术栈校准

- 移除 Element Plus 全局注册与样式；采用 Tailwind CSS 语义令牌、shadcn-vue 约定与
  reka-ui 无样式组件，lucide-vue-next 图标，vue-sonner 通知。
- 详见 `docs/FRONTEND_DESIGN.md` 与 `docs/DECISIONS.md` ADR-014。
- 构建仍为 Vite SPA；不引入 SSR、独立前端服务端或新的后端语言。

### 9.2 认证边界

- access/refresh token 仅驻留内存；不使用 localStorage/sessionStorage 保存凭据。
- 401 单飞刷新；认证恢复只自动重试 GET/HEAD/OPTIONS 或带 Idempotency-Key 的 POST。
- 不实现 HttpOnly Cookie，不修改后端 JWT + Refresh 架构。
- 页面刷新后需重新登录，这是当前明确行为而非缺陷。

### 9.3 数据契约

- 前端只消费已有真实 REST API；任务 Token 汇总与 `current_stage` 后端不存在，
  因此不展示或仅展示 Run 级真实 `token_usage`。
- 执行流程是 UI 派生视图，不是后端阶段字段。
- SSE 仅预留类型；04-C-1 不建立事件流连接。（04-C-3 已实现，见 §10。）
- 文档与实现的偏差记录在 `docs/FRONTEND_DESIGN.md` 第七章。

### 9.4 主题与 Mock

- 仅 `taskforge.theme` 持久化；首屏内联脚本防闪烁；系统主题监听只注册一次。
- Mock 仅作为 Vite dev middleware 在 `--mode mock` 下启用，不进入生产 bundle；
  E2E 使用真实隔离后端，不使用 Mock。

### 9.5 与冻结决策的关系

本补充不修改 Python Only、FastAPI、LangGraph、千问运行时、PostgreSQL、Redis、
Milvus、JWT+Refresh、进程内执行、单主 Agent、Checkpointer 等冻结决策。

---

## 十、Batch 04-B / 04-C-3 实现补充（2026-11-30）

### 10.1 事件与 SSE

- `task_events` 为 append-only 事件账本；`sequence_number` 由
  `execution_runs.last_event_sequence` 原子分配，Run 内唯一且单调递增。
- SSE 服务端从 PostgreSQL 轮询，不依赖进程内广播/队列；`Last-Event-ID` 是恢复游标。
- 公开事件白名单只投影安全字段；内部事件（预算、attempt、验证缓存、恢复调度等）不公开。
- 公开事件 ID 允许缺口；客户端只按 id 单调递增去重。
- 终态事件排空后关闭；连接到期/Token 到期/停机分别发送注释帧。

### 10.2 审批与 HITL

- `ApprovalService` 负责创建、批准、拒绝、超时与幂等决策；审批本身不执行工具。
- 决策后由 `RecoveryService` 原子接管 Run，从 Checkpoint 恢复；`approval_gate` 只读取
  数据库中的真实决策，不信任 resume 值。
- 批准成功只代表授权写入成功，不代表工具已执行；拒绝后的 Task/Run/ToolResult 以真实
  Runtime 持久化结果为准。
- 生产 Tool Registry 当前只有 `calculator` 与 `get_current_time`，二者
  `requires_approval=False`；`test_approval_tool` 仅存在于隔离 E2E 装配。

### 10.3 前端

- Vue 3 + TypeScript strict + Pinia + Vue Router + Tailwind CSS + reka-ui。
- Run 级 SSE 使用 Fetch + ReadableStream；AbortController + 代际计数拒绝迟到帧。
- 重连 1–15 秒、最多 6 次；失败预算只在新业务事件或稳定 ≥10 秒后重置；
  `token_expired` 最多刷新 2 次。
- 终态事件必须由 REST 确认后才显示“已结束”；断线不等于任务失败。
- Token 只来自选中 Run 的 `token_usage`；最终回答只来自 completed Task 的 `final_answer`。
- access/refresh Token 只存内存；唯一 Web Storage 键为 `taskforge.theme`。

### 10.4 生产边界

- 单实例、单 Uvicorn Worker；进程内 Semaphore 只限制本进程槽位。
- 数据库租约 + `lease_generation` 是执行所有权；不是跨进程信号量。
- SSE 无跨实例广播；Redis 用于 readiness 与请求限流，不参与事件分发或执行所有权判定。
- Milvus、长期记忆、文件/Artifact 存储尚未接入。
