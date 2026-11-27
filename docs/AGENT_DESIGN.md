# TaskForge AI Agent 详细设计文档

| 项目 | 内容 |
|---|---|
| 文档版本 | v1.2.0 |
| 文档状态 | 正式基线（经架构审查修订） |
| 编制日期 | 2026-11-25 |
| 修订记录 | v1.2.0：Phase 02 Batch 01 校准——AsyncPostgresSaver 实际导入、“同连接/同事务”原子 fencing、工具结果 attempt/uncertain、审批 interrupt 真实语义、未知成本与 State 基础类型。v1.1.0：架构审查修复。 |
| 适用范围 | TaskForge AI Agent Runtime 架构、状态设计、执行工作流、工具协议、Checkpoint 与恢复机制 |

---

## 一、Agent 架构

### 1.1 架构总览

TaskForge AI 采用**单主 Agent + 多职责节点**架构。

**核心设计原则**：
- 单一主 Agent 负责整体任务协调
- 内部划分为多个职责明确的 LangGraph 节点
- 节点间通过共享状态（State）传递信息
- 初期不拆分独立服务，作为 LangGraph 节点运行

### 1.2 节点职责划分

| 节点名称 | 职责 | 输入 | 输出 |
|---|---|---|---|
| Task Analyzer | 分析任务目标，提取关键信息 | 用户任务描述 | 结构化任务理解 |
| Planner | 制定执行计划，拆解任务 DAG | 任务理解、可用工具 | 执行计划 |
| Plan Validator | 校验计划有效性 | 执行计划 | 校验结果 |
| Executor | 调度执行计划步骤 | 执行计划、当前状态 | 工具调用请求 |
| Observer | 观察工具执行结果 | 工具执行结果 | 观察结论 |
| Verifier | 独立验证执行结果 | 执行结果、验收标准 | 验证结果 |
| Replanner | 失败时调整执行计划 | 失败原因、历史记录 | 调整后计划 |
| Memory Manager | 管理短期和长期记忆 | 上下文、检索查询 | 相关记忆 |

### 1.3 节点交互关系

```
用户输入
    ↓
┌─────────────┐
│Task Analyzer│ → 提取目标、需求、验收标准
└──────┬──────┘
       ↓
┌─────────────┐
│   Planner   │ → 生成执行计划（DAG）
└──────┬──────┘
       ↓
┌─────────────┐
│Plan Validator│ → 校验计划（循环检测、工具可用性）
└──────┬──────┘
       ↓
┌─────────────┐     ┌─────────────┐
│   Executor  │ ←→ │Tool Registry│
└──────┬──────┘     └─────────────┘
       ↓
┌─────────────┐
│   Observer  │ → 分析工具结果
└──────┬──────┘
       ↓
┌─────────────┐
│   Verifier  │ → 验证结果（客观证据）
└──────┬──────┘
       ↓
    通过？──否──→ ┌─────────────┐
       │          │  Replanner  │ → 调整计划
      是           └──────┬──────┘
       │                 │
       ↓                 │
   完成输出 ←────────────┘
```

---

## 二、Agent State 设计

### 2.1 State 类型定义

使用 TypedDict 定义 LangGraph State，结合 Pydantic 定义结构化业务对象。

```python
from typing import TypedDict, Annotated, Literal
from operator import add
from pydantic import BaseModel, Field


# ============ Pydantic 业务对象 ============

class TaskStep(BaseModel):
    """任务步骤"""
    id: str
    name: str
    description: str
    tool_name: str | None = None
    tool_params: dict = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list)
    status: Literal["pending", "running", "completed", "failed", "skipped"] = "pending"
    result: dict | None = None
    error: str | None = None


class ExecutionPlan(BaseModel):
    """执行计划"""
    steps: list[TaskStep]
    acceptance_criteria: list[str]
    estimated_tokens: int | None = None


class ToolCallRecord(BaseModel):
    """工具调用记录（State 摘要，不是审计事实来源）"""
    id: str
    logical_call_id: str
    model_tool_call_id: str | None = None
    tool_name: str
    params: dict
    idempotency_key: str
    status: Literal["pending", "running", "completed", "failed", "timeout", "uncertain"]
    result: dict | None = None
    error: str | None = None
    execution_time_ms: int | None = None
    attempt_number: int = 0


class VerificationResult(BaseModel):
    """验证结果"""
    passed: bool
    details: list[str]
    evidence: dict = Field(default_factory=dict)
    failure_reason: str | None = None


class ApprovalRequest(BaseModel):
    """审批请求"""
    id: str
    tool_name: str
    params: dict
    risk_level: Literal["low", "medium", "high", "critical"]
    reason: str
    status: Literal["pending", "approved", "rejected"] = "pending"


class TokenUsage(BaseModel):
    """Token 使用统计"""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    def add(self, other: "TokenUsage") -> "TokenUsage":
        return TokenUsage(
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
            total_tokens=self.total_tokens + other.total_tokens,
        )


class ExecutionBudget(BaseModel):
    """执行预算"""
    max_tokens: int = 100000
    max_time_seconds: int = 1800
    max_replans: int = 3
    max_steps: int = 50        # 全局最大执行步数（P1-008）
    max_llm_calls: int = 30    # 全局最大 LLM 请求次数；含 Provider 重试（Batch 03 D01）


# ============ LangGraph State ============

class AgentState(TypedDict, total=False):
    """Agent 执行状态"""

    # ===== 标识信息 =====
    task_id: str
    run_id: str
    user_id: str
    thread_id: str

    # ===== 任务定义 =====
    objective: str
    requirements: list[str]
    acceptance_criteria: list[str]

    # ===== 计划相关 =====
    plan: ExecutionPlan | None
    # pending_steps 使用覆盖式 reducer（P1-007）：重规划时整体替换，防止新旧步骤混杂
    pending_steps: list[TaskStep]
    completed_steps: Annotated[list[TaskStep], add]
    current_step_id: str | None
    plan_version: int  # 计划版本号，每次重规划递增

    # ===== 执行记录 =====
    tool_calls: Annotated[list[ToolCallRecord], add]
    tool_results: Annotated[list[dict], add]
    observations: Annotated[list[str], add]

    # ===== 验证结果 =====
    verification_result: VerificationResult | None

    # ===== 控制计数 =====
    retry_count: int
    replan_count: int
    step_count: int      # 已执行步数（P1-008）
    llm_call_count: int  # 已发起 LLM 调用次数（P1-008）

    # ===== 失败信息 =====
    failure_reason: str | None

    # ===== 记忆 =====
    retrieved_memories: Annotated[list[dict], add]

    # ===== 审批 =====
    approval_request: ApprovalRequest | None

    # ===== Token 和预算 =====
    token_usage: TokenUsage
    execution_budget: ExecutionBudget

    # ===== 输出 =====
    final_answer: str | None
    artifact_ids: Annotated[list[str], add]

    # ===== 状态控制 =====
    status: Literal[
        "pending",
        "running",
        "waiting_approval",
        "completed",
        "failed",
        "cancelled",
    ]
    next_action: str | None
```

### 2.2 状态合并规则

LangGraph 使用 Reducer 函数合并并行节点的状态更新。

**Reducer 类型**：

| Reducer | 使用场景 | 行为 |
|---|---|---|
| 默认（覆盖） | 单值字段 | 后写入的值覆盖先写入的值 |
| add | 列表字段 | 将新列表追加到现有列表 |
| 自定义 | 特殊合并逻辑 | 根据业务规则合并 |

**状态字段合并策略**：

| 字段 | Reducer | 说明 |
|---|---|---|
| task_id, run_id, user_id, thread_id | 覆盖 | 标识信息，不应变更 |
| objective, requirements, acceptance_criteria | 覆盖 | 任务定义，初始化后不变 |
| plan | 覆盖 | 计划更新时整体替换 |
| pending_steps | **覆盖** | **重规划时整体替换（P1-007），禁止 add 导致新旧步骤混杂** |
| completed_steps | add | 完成步骤追加（历史记录） |
| current_step_id | 覆盖 | 当前步骤指针 |
| plan_version | 覆盖 | 重规划时递增 |
| tool_calls | add | 工具调用记录追加 |
| tool_results | add | 工具结果追加 |
| observations | add | 观察结论追加 |
| verification_result | 覆盖 | 最新验证结果 |
| retry_count, replan_count | 覆盖 | 计数器 |
| step_count, llm_call_count | 覆盖 | 全局预算计数（P1-008） |
| failure_reason | 覆盖 | 最新失败原因 |
| retrieved_memories | add | 检索记忆追加 |
| approval_request | 覆盖 | 最新审批请求 |
| token_usage | 自定义 | Token 累加 |
| execution_budget | 覆盖 | 预算配置 |
| final_answer | 覆盖 | 最终答案 |
| artifact_ids | add | 交付文件追加 |
| status | 覆盖 | 状态机 |
| next_action | 覆盖 | 下一步动作 |

**Token Usage 自定义 Reducer**：

```python
def token_usage_reducer(
    current: TokenUsage | None,
    update: TokenUsage | None,
) -> TokenUsage:
    """Token 使用量累加"""
    if current is None:
        return update or TokenUsage()
    if update is None:
        return current
    return current.add(update)
```

**并行节点状态合并注意事项**：

1. **避免覆盖冲突**：并行节点不应同时更新同一单值字段
2. **列表字段使用 add**：确保并行节点追加的数据不丢失（仅限历史记录类字段）
3. **计数器使用覆盖**：计数器应在单节点中更新，或使用原子操作
4. **状态一致性**：关键状态变更应在单个节点中完成
5. **pending_steps 例外（P1-007）**：pending_steps 是当前待执行队列，重规划必须整体替换；completed_steps 等历史记录才使用 add

**全局预算强制检查（P1-008）**：

每个节点入口必须执行预算检查，超限立即终止（FAILED），防止节点间无限循环：

```python
def check_budget(state: AgentState) -> None:
    budget = state["execution_budget"]
    if state["step_count"] >= budget.max_steps:
        raise BudgetExceeded("Max execution steps reached")
    if state["llm_call_count"] >= budget.max_llm_calls:
        raise BudgetExceeded("Max LLM calls reached")
    if state["replan_count"] >= budget.max_replans:
        raise BudgetExceeded("Max replans reached")
    if state["token_usage"].total_tokens >= budget.max_tokens:
        raise BudgetExceeded("Token budget exhausted")
```

说明：
- `step_count` 在每次进入 EXECUTION 步骤时递增；`llm_call_count` 在每次调用 Provider 时递增。
- PLANNING ↔ PLAN_VALIDATION、VERIFICATION ↔ REPLANNING 之间的循环同样消耗步数与 LLM 配额，不能依赖 replan_count 单独限制。
- 预算检查失败属于确定性的内部终止，不涉及外部副作用确认问题。

### 2.3 状态快照示例

```json
{
  "task_id": "550e8400-e29b-41d4-a716-446655440000",
  "run_id": "660e8400-e29b-41d4-a716-446655440001",
  "user_id": "770e8400-e29b-41d4-a716-446655440002",
  "thread_id": "thread_880e8400",
  "objective": "分析销售数据并生成报告",
  "requirements": ["读取 CSV 文件", "计算统计指标", "生成图表"],
  "acceptance_criteria": ["报告包含所有必需指标", "图表正确生成"],
  "plan": {
    "steps": [
      {
        "id": "step_1",
        "name": "读取数据",
        "tool_name": "file_read",
        "status": "completed"
      },
      {
        "id": "step_2",
        "name": "分析数据",
        "tool_name": "python_execute",
        "status": "running"
      }
    ]
  },
  "current_step_id": "step_2",
  "retry_count": 0,
  "replan_count": 0,
  "token_usage": {
    "prompt_tokens": 1500,
    "completion_tokens": 800,
    "total_tokens": 2300
  },
  "status": "running"
}
```

---

## 三、执行工作流

### 3.1 工作流定义

```mermaid
flowchart TD
    START([START]) --> TASK_ANALYSIS[TASK_ANALYSIS<br/>任务分析]
    TASK_ANALYSIS --> PLANNING[PLANNING<br/>规划]
    PLANNING --> PLAN_VALIDATION[PLAN_VALIDATION<br/>计划校验]
    PLAN_VALIDATION -->|Valid| EXECUTION[EXECUTION<br/>执行]
    PLAN_VALIDATION -->|Invalid| PLANNING
    EXECUTION --> OBSERVATION[OBSERVATION<br/>观察]
    OBSERVATION --> VERIFICATION[VERIFICATION<br/>验证]
    VERIFICATION -->|Pass| COMPLETED([COMPLETED])
    VERIFICATION -->|Fail| CHECK_REPLAN{可重规划?}
    CHECK_REPLAN -->|Yes| REPLANNING[REPLANNING<br/>重规划]
    REPLANNING --> PLAN_VALIDATION
    CHECK_REPLAN -->|No| FAILED([FAILED])
    EXECUTION -->|Need Approval| WAITING_APPROVAL[WAITING_APPROVAL<br/>等待审批]
    WAITING_APPROVAL -->|Approved| EXECUTION
    WAITING_APPROVAL -->|Rejected| FAILED
    EXECUTION -->|Cancelled| CANCELLED([CANCELLED])
```

**工作流修正说明（P1-009）**：REPLANNING 之后必须经过 PLAN_VALIDATION 再进入 EXECUTION，禁止重规划结果绕过校验直接执行。所有节点入口均执行全局预算检查（见 2.2 节）。

**Batch 03 校准（D09）**：`task_analysis` 合并入 `PLANNING`，由一次结构化规划完成目标理解、
约束提取、信息整理与 DAG 生成；不设独立 analysis 节点。Batch 03 的节点与路由以
`docs/PHASE_02_BATCH_03_DESIGN.md` 为准。

### 3.2 节点详细设计

#### 3.2.1 TASK_ANALYSIS 节点

> Batch 03 校准（D09）：该节点已合并入 PLANNING，以下内容保留为历史设计说明；
> Batch 03 不单独发起 TASK_ANALYSIS LLM 调用。

**职责**：分析用户任务，提取结构化信息

**输入**：用户原始任务描述

**处理逻辑**：
1. 调用 LLM 分析任务目标
2. 提取关键需求列表
3. 识别验收标准
4. 检索相关长期记忆
5. 判断任务可行性

**输出**：
```python
{
    "objective": "明确的任务目标",
    "requirements": ["需求1", "需求2"],
    "acceptance_criteria": ["标准1", "标准2"],
    "retrieved_memories": [...],
    "status": "running",
}
```

**Prompt 模板**：
```
你是一个任务分析专家。请分析以下任务，提取关键信息。

任务描述：{user_input}

请以 JSON 格式输出：
{
  "objective": "简洁明确的任务目标",
  "requirements": ["具体需求列表"],
  "acceptance_criteria": ["可验证的验收标准"],
  "complexity": "low/medium/high",
  "estimated_steps": 数字
}
```

#### 3.2.2 PLANNING 节点

**职责**：制定执行计划，拆解任务 DAG

**输入**：任务分析结果、可用工具列表

**处理逻辑**：
1. 根据任务目标生成执行步骤
2. 确定步骤间依赖关系
3. 为每个步骤选择合适工具
4. 估算 Token 消耗
5. 生成执行计划

**输出**：
```python
{
    "plan": ExecutionPlan(
        steps=[...],
        acceptance_criteria=[...],
    ),
    "pending_steps": [...],
}
```

**DAG 生成规则**：
- 每个步骤必须有唯一 ID
- 依赖关系必须无环
- 无依赖的步骤可并行执行
- 步骤数上限 50 个

#### 3.2.3 PLAN_VALIDATION 节点

**职责**：校验执行计划有效性

**校验项**：
1. **循环依赖检测**：使用拓扑排序检测环
2. **工具可用性**：检查所有工具是否在 Registry 中
3. **参数完整性**：检查必需参数是否提供
4. **依赖有效性**：检查依赖的步骤 ID 是否存在
5. **预算合理性**：估算 Token 是否在预算内

**输出**：
- 校验通过：`{"status": "running", "next_action": "execute"}`
- 校验失败：`{"status": "running", "next_action": "replan", "failure_reason": "..."}`

#### 3.2.4 EXECUTION 节点

**职责**：调度执行计划中的步骤

**处理逻辑**：
1. 获取当前可执行步骤（依赖已满足）
2. 检查是否需要审批
3. 调用工具执行
4. 记录工具调用
5. 更新步骤状态

**并行执行**：
- 识别无依赖的步骤组
- 使用 asyncio.gather 并行执行
- 并行度受限于执行配置

**审批处理**：
```python
if step_requires_approval(step):
    return {
        "status": "waiting_approval",
        "approval_request": ApprovalRequest(...),
        "next_action": "wait_approval",
    }
```

#### 3.2.5 OBSERVATION 节点

**职责**：观察工具执行结果，提取关键信息

**处理逻辑**：
1. 解析工具执行结果
2. 提取关键数据
3. 识别异常或错误
4. 生成观察结论

**输出**：
```python
{
    "observations": ["观察结论1", "观察结论2"],
    "tool_results": [...],
    "completed_steps": [...],
}
```

#### 3.2.6 VERIFICATION 节点

**职责**：独立验证执行结果

**验证策略**：
1. **结构化结果验证**：检查结果是否符合 Schema
2. **文件存在性验证**：检查预期文件是否生成
3. **数据计算验证**：验证计算结果正确性
4. **来源验证**：验证数据来源可靠性

**输出**：
```python
{
    "verification_result": VerificationResult(
        passed=True/False,
        details=[...],
        evidence={...},
    ),
}
```

**验证失败处理**：
- 记录失败原因
- 判断是否需要重规划
- 更新状态

#### 3.2.7 REPLANNING 节点

**职责**：根据失败原因调整执行计划

**处理逻辑**：
1. 分析失败原因
2. 识别可调整的步骤
3. 生成替代方案
4. 更新执行计划

**约束**：
- 重规划次数上限 3 次
- 达到上限后标记任务失败
- **重规划输出必须经 PLAN_VALIDATION 校验后才能执行（P1-009）**

**输出**：
```python
{
    "plan": updated_plan,
    "replan_count": current_count + 1,
    "plan_version": current_version + 1,
    "pending_steps": new_steps,  # 覆盖式替换，不追加（P1-007）
    "next_action": "plan_validation",
}
```

---

## 四、动态规划

### 4.1 任务 DAG 设计

**DAG 结构**：

```python
class TaskDAG(BaseModel):
    """任务有向无环图"""
    nodes: dict[str, TaskStep]  # step_id -> TaskStep
    edges: list[tuple[str, str]]  # (from_step, to_step)

    def get_ready_steps(self) -> list[TaskStep]:
        """获取可执行的步骤（依赖已完成）"""
        ...

    def get_parallel_groups(self) -> list[list[TaskStep]]:
        """获取可并行执行的步骤组"""
        ...

    def detect_cycle(self) -> bool:
        """检测是否存在循环依赖"""
        ...

    def topological_sort(self) -> list[str]:
        """拓扑排序"""
        ...
```

### 4.2 节点状态

| 状态 | 说明 | 可转换到 |
|---|---|---|
| pending | 等待执行 | running, skipped |
| running | 正在执行 | completed, failed |
| completed | 执行完成 | （终态） |
| failed | 执行失败 | （终态） |
| skipped | 被跳过 | （终态） |

### 4.3 执行顺序

**拓扑排序执行**：
1. 计算 DAG 拓扑排序
2. 按层级执行，同层无依赖可并行
3. 每步执行后更新依赖状态
4. 动态获取下一批可执行步骤

### 4.4 并行执行

**并行策略**：
```python
async def execute_parallel_steps(
    steps: list[TaskStep],
    max_parallel: int = 3,
) -> list[StepResult]:
    """并行执行步骤"""
    semaphore = asyncio.Semaphore(max_parallel)

    async def execute_with_limit(step):
        async with semaphore:
            return await execute_step(step)

    results = await asyncio.gather(
        *[execute_with_limit(step) for step in steps],
        return_exceptions=True,
    )
    return results
```

**并行限制**：
- 最大并行度：3（可配置）
- 资源密集型工具限制并行
- 有副作用的工具串行执行

### 4.5 失败传播

**失败处理策略**：

| 失败类型 | 传播策略 | 说明 |
|---|---|---|
| 单步骤失败 | 尝试重规划 | 不影响其他独立步骤 |
| 关键步骤失败 | 终止执行 | 后续步骤无法继续 |
| 并行组部分失败 | 等待其他完成 | 收集所有结果后决策 |
| 依赖失败 | 跳过依赖步骤 | 标记为 skipped |

**失败传播规则**：
```python
def propagate_failure(dag: TaskDAG, failed_step_id: str) -> None:
    """传播失败状态到依赖步骤"""
    dependent_steps = dag.get_dependents(failed_step_id)
    for step in dependent_steps:
        step.status = "skipped"
        # 递归传播
        propagate_failure(dag, step.id)
```

### 4.6 循环检测

**检测算法**：
```python
def detect_cycle(dag: TaskDAG) -> list[str] | None:
    """使用 DFS 检测循环依赖"""
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {node: WHITE for node in dag.nodes}
    parent = {}

    def dfs(node) -> list[str] | None:
        color[node] = GRAY
        for neighbor in dag.get_dependencies(node):
            if color[neighbor] == GRAY:
                # 找到环
                cycle = [neighbor, node]
                current = node
                while current != neighbor:
                    current = parent[current]
                    cycle.append(current)
                return cycle
            if color[neighbor] == WHITE:
                parent[neighbor] = node
                result = dfs(neighbor)
                if result:
                    return result
        color[node] = BLACK
        return None

    for node in dag.nodes:
        if color[node] == WHITE:
            result = dfs(node)
            if result:
                return result
    return None
```

### 4.7 重新规划

**重规划触发条件**：
- 工具执行失败且可重试
- 验证结果不通过
- 计划校验失败

**重规划策略**：
1. **局部调整**：仅调整失败步骤及其依赖
2. **全局重规划**：重新生成整个计划
3. **工具替换**：使用替代工具完成相同目标

**重规划限制**：
- 最大重规划次数：3
- 重规划后需重新校验
- 保留原计划作为审计记录

---

## 五、工具协议

### 5.1 统一 Tool Interface

```python
from abc import ABC, abstractmethod
from pydantic import BaseModel
from typing import Any


class ToolDefinition(BaseModel):
    """工具定义"""
    name: str
    description: str
    parameters_schema: dict  # JSON Schema
    returns_schema: dict  # JSON Schema
    permission_required: str | None = None
    risk_level: Literal["low", "medium", "high", "critical"] = "low"
    timeout_seconds: int = 60
    supports_idempotency: bool = True
    requires_approval: bool = False
    max_retries: int = 3


class ToolResult(BaseModel):
    """工具单次物理尝试结果"""
    outcome: Literal["succeeded", "failed", "uncertain"]
    attempt_number: int = Field(ge=1)
    data: Any = None
    error_type: str | None = None
    error_message: str | None = None
    execution_time_ms: int | None = None
    metadata: dict = Field(default_factory=dict)


class BaseTool(ABC):
    """工具基类"""

    @property
    @abstractmethod
    def definition(self) -> ToolDefinition:
        """返回工具定义"""
        ...

    @abstractmethod
    async def execute(
        self,
        params: dict,
        context: ToolContext,
    ) -> ToolResult:
        """执行工具"""
        ...

    async def validate_params(self, params: dict) -> None:
        """校验参数"""
        # 使用 JSON Schema 校验
        ...

    def generate_idempotency_key(
        self,
        run_id: str,
        step_id: str,
        params: dict,
    ) -> str:
        """生成幂等键"""
        import hashlib
        content = f"{run_id}:{step_id}:{self.definition.name}:{params}"
        return hashlib.sha256(content.encode()).hexdigest()
```

### 5.2 工具定义字段说明

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| name | str | 是 | 工具唯一名称 |
| description | str | 是 | 工具功能描述（用于 LLM 理解） |
| parameters_schema | dict | 是 | 输入参数 JSON Schema |
| returns_schema | dict | 是 | 返回结果 JSON Schema |
| permission_required | str | 否 | 所需权限标识 |
| risk_level | str | 是 | 风险等级：low/medium/high/critical |
| timeout_seconds | int | 是 | 执行超时时间 |
| supports_idempotency | bool | 是 | 是否支持幂等 |
| requires_approval | bool | 是 | 是否需要人工审批 |
| max_retries | int | 是 | 最大重试次数 |

### 5.3 工具风险等级

| 风险等级 | 说明 | 审批要求 | 示例 |
|---|---|---|---|
| low | 只读操作，无副作用 | 不需要 | 文件读取、数据查询 |
| medium | 有限副作用，可逆 | 可选 | 文件写入、数据处理 |
| high | 显著副作用，不可逆 | 必须 | 文件删除、外部 API 调用 |
| critical | 高危操作，影响系统 | 必须 | 代码执行、系统命令 |

### 5.4 内置工具列表（首版）

| 工具名称 | 风险等级 | 说明 |
|---|---|---|
| file_read | low | 读取文件内容 |
| file_write | medium | 写入文件 |
| file_list | low | 列出目录文件 |
| python_execute | critical | 执行 Python 代码（需隔离） |
| http_request | high | 发送 HTTP 请求 |
| data_parse | low | 解析结构化数据 |

---

## 六、Verifier 设计

### 6.1 验证架构

```
┌─────────────────────────────────────────┐
│              Verifier                   │
│                                         │
│  ┌─────────┐ ┌─────────┐ ┌─────────┐   │
│  │Structure│ │  File   │ │  Data   │   │
│  │Verifier │ │Verifier │ │Verifier │   │
│  └─────────┘ └─────────┘ └─────────┘   │
│                                         │
│  ┌─────────┐ ┌─────────┐               │
│  │ Source  │ │ Custom  │               │
│  │Verifier │ │Verifier │               │
│  └─────────┘ └─────────┘               │
└─────────────────────────────────────────┘
```

### 6.2 验证类型

#### 6.2.1 结构化结果验证

**验证目标**：检查结果数据结构是否符合预期

```python
class StructureVerifier:
    """结构化结果验证器"""

    def verify(
        self,
        result: dict,
        expected_schema: dict,
    ) -> VerificationResult:
        """验证结果结构"""
        errors = []
        # 使用 JSON Schema 校验
        ...
        return VerificationResult(
            passed=len(errors) == 0,
            details=errors,
        )
```

#### 6.2.2 文件存在性验证

**验证目标**：检查预期文件是否正确生成

```python
class FileVerifier:
    """文件验证器"""

    def verify(
        self,
        expected_files: list[str],
        check_content: bool = False,
    ) -> VerificationResult:
        """验证文件存在性和内容"""
        for file_path in expected_files:
            if not os.path.exists(file_path):
                return VerificationResult(
                    passed=False,
                    failure_reason=f"File not found: {file_path}",
                )
            if check_content and os.path.getsize(file_path) == 0:
                return VerificationResult(
                    passed=False,
                    failure_reason=f"File is empty: {file_path}",
                )
        return VerificationResult(passed=True)
```

#### 6.2.3 数据计算验证

**验证目标**：验证计算结果的正确性

```python
class DataVerifier:
    """数据验证器"""

    def verify(
        self,
        computed_value: Any,
        expected_value: Any,
        tolerance: float = 0.001,
    ) -> VerificationResult:
        """验证计算结果"""
        if isinstance(computed_value, (int, float)):
            if abs(computed_value - expected_value) > tolerance:
                return VerificationResult(
                    passed=False,
                    failure_reason=f"Value mismatch: {computed_value} != {expected_value}",
                )
        elif computed_value != expected_value:
            return VerificationResult(
                passed=False,
                failure_reason=f"Value mismatch",
            )
        return VerificationResult(passed=True)
```

#### 6.2.4 来源验证

**验证目标**：验证数据来源的可靠性

```python
class SourceVerifier:
    """来源验证器"""

    def verify(
        self,
        data: dict,
        required_sources: list[str],
    ) -> VerificationResult:
        """验证数据来源"""
        actual_sources = data.get("sources", [])
        missing = set(required_sources) - set(actual_sources)
        if missing:
            return VerificationResult(
                passed=False,
                failure_reason=f"Missing sources: {missing}",
            )
        return VerificationResult(passed=True)
```

### 6.3 验证流程

```
执行结果
    ↓
解析验收标准
    ↓
选择验证器
    ↓
执行验证
    ↓
验证通过？──否──→ 记录失败原因 → 触发重规划
    │
   是
    ↓
收集验证证据
    ↓
返回验证结果
```

### 6.4 验证结果处理

**验证通过**：
- 更新状态为 completed
- 生成最终答案
- 记录验证证据

**验证失败**：
- 记录失败原因
- 判断是否可重规划
- 可重规划：进入 REPLANNING
- 不可重规划：标记 FAILED

---

## 七、Memory 设计

### 7.1 记忆层次

| 层次 | 说明 | 存储位置 | 生命周期 |
|---|---|---|---|
| 短期对话上下文 | 当前会话的消息历史 | PostgreSQL messages | 会话期间 |
| 当前任务记忆 | 当前任务的执行状态和中间结果 | LangGraph State | 任务执行期间 |
| 用户长期记忆 | 用户偏好、历史经验 | Milvus + PostgreSQL | 长期保留 |
| 可复用知识记忆 | 通用知识和最佳实践 | Milvus + PostgreSQL | 长期保留 |

### 7.2 记忆类型

```python
class MemoryType:
    """记忆类型"""
    PREFERENCE = "preference"   # 用户偏好
    EXPERIENCE = "experience"   # 历史经验
    KNOWLEDGE = "knowledge"     # 可复用知识
    CONTEXT = "context"         # 上下文信息
```

### 7.3 记忆检索

**检索时机**：
- 任务分析阶段：检索相关经验和知识
- 规划阶段：检索类似任务的历史计划
- 执行阶段：检索相关上下文

**检索流程**：
```python
async def retrieve_memories(
    query: str,
    user_id: str,
    memory_types: list[str] | None = None,
    top_k: int = 5,
) -> list[Memory]:
    """检索相关记忆"""
    # 1. 生成查询向量
    query_embedding = await generate_embedding(query)

    # 2. Milvus 检索（强制用户隔离）
    results = await milvus_search(
        query_embedding=query_embedding,
        user_id=user_id,
        memory_types=memory_types,
        top_k=top_k,
    )

    # 3. 获取完整记忆内容
    memories = await get_memories_by_ids(results.ids)

    return memories
```

### 7.4 记忆写入

**写入时机**：
- 任务完成：保存成功经验和结果
- 用户反馈：保存用户偏好
- 显式请求：用户要求记住某些信息

**写入流程**：
```python
async def store_memory(
    content: str,
    user_id: str,
    memory_type: str,
    source_id: str | None = None,
) -> Memory:
    """存储记忆"""
    # 1. 写入 PostgreSQL
    memory = await create_memory_record(
        content=content,
        user_id=user_id,
        memory_type=memory_type,
        source_id=source_id,
    )

    # 2. 生成向量并写入 Milvus
    embedding = await generate_embedding(content)
    vector_id = await milvus_insert(
        memory_id=memory.id,
        user_id=user_id,
        embedding=embedding,
        memory_type=memory_type,
    )

    # 3. 更新向量 ID
    memory.vector_id = vector_id
    await save(memory)

    return memory
```

### 7.5 Milvus 使用边界

**Milvus 负责**：
- 向量相似度检索
- 大规模记忆存储
- 语义搜索

**PostgreSQL 负责**：
- 记忆元数据管理
- 用户权限控制
- 记忆内容存储
- 事务保证

**同步机制**：参考 DATABASE.md 第七章

---

## 八、Checkpoint 与恢复

### 8.1 Checkpoint 保存内容

LangGraph PostgreSQL Checkpointer 自动保存以下内容：

| 内容 | 说明 |
|---|---|
| Agent State | 完整的 AgentState 字典 |
| 当前节点 | 执行到哪个节点 |
| 下一步动作 | next_action 字段 |
| 时间戳 | Checkpoint 创建时间 |
| 元数据 | thread_id、checkpoint_id 等 |

**不保存的内容**（由业务数据库管理）：
- 任务基本信息（tasks 表）
- 执行实例信息（execution_runs 表）
- 工具调用详情（tool_calls / tool_results 表；每次 attempt 独立）
- 任务事件（task_events 表）
- 成本状态（tasks.cost_status；未知成本为 NULL，不写 0）

**Checkpoint 序列化约定（P2-002，v1.2.0 补充）**：

LangGraph PostgreSQL Checkpointer 默认使用 JSON 序列化。AgentState 中包含 Pydantic 对象（ExecutionPlan、TokenUsage、VerificationResult 等），必须保证可逆序列化：

1. 节点返回状态更新时，Pydantic 对象统一通过 `model_dump()` 转为字典后再写入 State；读取时使用 `model_validate()` 还原。
2. 自定义 Reducer（如 token_usage_reducer）必须同时兼容字典与 Pydantic 对象输入。
3. 禁止在 State 中存放不可 JSON 序列化的对象（数据库连接、HTTP Client、文件句柄、asyncio.Task 等）。
4. 实现阶段必须包含"State 序列化往返测试"：构造完整 State → 序列化 → 反序列化 → 断言等价。

### 8.2 Thread 生命周期

```
创建 Run
    ↓
生成 thread_id（UUID）
    ↓
初始化 LangGraph Thread
    ↓
执行过程中自动保存 Checkpoint
    ↓
Run 结束（完成/失败/取消）
    ↓
Thread 标记为结束
    ↓
Checkpoint 保留用于审计（可配置保留期）
```

### 8.3 Run 与 Thread 关联

```python
class ExecutionRun:
    id: UUID
    task_id: UUID
    thread_id: str  # LangGraph Thread ID
    status: RunStatus
    ...

# 创建 Run 时
async def create_run(task: Task) -> ExecutionRun:
    thread_id = f"thread_{uuid.uuid4()}"
    run = ExecutionRun(
        task_id=task.id,
        thread_id=thread_id,
        status=RunStatus.PENDING,
    )
    await save(run)
    return run
```

### 8.4 中断和恢复

**中断类型**：

| 中断类型 | 原因 | 恢复方式 |
|---|---|---|
| 用户取消 | 用户主动取消 | 不可恢复，状态为 cancelled |
| 服务重启 | 服务部署或崩溃 | 从 Checkpoint 恢复 |
| 审批等待 | 需要人工审批 | 审批后恢复 |
| 超时中断 | 执行超时 | 标记失败，可重试 |

**恢复流程**：
```
服务启动
    ↓
扫描 status = running 的 Runs
    ↓
加载 Checkpoint（通过 thread_id）
    ↓
Checkpoint 有效？
    ├─ 是 → 恢复 State → 从下一节点继续执行
    └─ 否 → 标记 Run 为 failed
```

### 8.5 人工审批 Interrupt / Resume

**LangGraph Interrupt 机制（v1.2.0 实际 API）**：

```python
from langgraph.types import interrupt, Command

def approval_gate(state: AgentState) -> dict:
    approval = get_or_create_pending_approval(state)  # 幂等；同一 (run_id, tool_call_id, type) 唯一
    if approval.status == "pending":
        # 第一次调用抛出 GraphInterrupt；恢复后本节点从头重执行，
        # interrupt() 返回 Command(resume=...) 的值。
        decision = interrupt({
            "approval_id": approval.id,
            "tool_name": approval.tool_name,
            "risk_level": approval.risk_level,
        })
        return {"approval_request": {**approval.to_dict(), "decision": decision}}
    return {"approval_request": approval.to_dict()}

# 审批 API 提交后，Coordinator 获取租约并恢复：
await graph.ainvoke(
    Command(resume={"approval_id": approval_id, "status": "approved"}),
    {"configurable": {"thread_id": run.thread_id}},
)
```

关键约束：
- 节点在 `interrupt()` 前不得执行工具或产生不可重复副作用；恢复会从节点开头重执行。
- 审批创建必须幂等；审批表通过 `(run_id, tool_call_id, approval_type)` 唯一与 `request_hash` 绑定参数。
- 审批通过/拒绝后，Coordinator 必须先获取租约，再提交 resume。

### 8.6 重复工具调用防护

**防护机制**：

1. **幂等键检查**：
   ```python
   async def execute_tool_with_idempotency(
       tool: BaseTool,
       params: dict,
       run_id: str,
       step_id: str,
   ) -> ToolResult:
       # 生成幂等键
       idempotency_key = tool.generate_idempotency_key(run_id, step_id, params)

       # 检查是否已执行
       existing = await get_tool_call_by_key(idempotency_key)
       if existing and existing.status == "completed":
           return existing.result

       # 执行工具
       result = await tool.execute(params, context)

       # 记录结果
       await save_tool_call(idempotency_key, result)

       return result
   ```

2. **状态检查**：
   - 执行前检查步骤状态
   - 已完成的步骤不重复执行
   - 已失败的步骤根据策略重试

3. **Checkpoint 恢复去重**：
   - 恢复时检查 tool_calls 记录
   - 跳过已完成的工具调用
   - 从失败点继续执行

### 8.7 服务重启恢复

**恢复检查实现**：

```python
async def startup_recovery() -> None:
    """服务启动时的恢复检查"""
    logger.info("Starting recovery check...")

    # 查询中断的 Runs
    interrupted_runs = await find_runs_by_status(RunStatus.RUNNING)

    for run in interrupted_runs:
        try:
            await recover_run(run)
        except Exception as e:
            logger.error(f"Failed to recover run {run.id}: {e}")
            await mark_run_failed(run, str(e))

    logger.info("Recovery check completed")


async def recover_run(run: ExecutionRun) -> None:
    """恢复单个 Run"""
    # 加载 Checkpoint
    checkpointer = get_checkpointer()
    config = {"configurable": {"thread_id": run.thread_id}}

    checkpoint = await checkpointer.aget(config)
    if not checkpoint:
        raise RecoveryError("Checkpoint not found")

    # 恢复执行
    agent = get_agent_graph()
    async for event in agent.astream(None, config):
        await process_agent_event(run, event)
```

### 8.8 状态一致性

**一致性保证**：

| 层面 | 机制 | 说明 |
|---|---|---|
| 业务数据 | 数据库事务 | 状态变更使用事务 |
| 图状态 | Checkpoint | LangGraph 自动保存 |
| 事件数据 | 追加式写入 | 事件只增不改 |
| 跨层一致 | 最终一致 | 通过补偿机制 |

**状态同步策略**：
1. 业务状态变更先写数据库
2. 图状态由 LangGraph 自动管理
3. 定期对账检查状态一致性
4. 发现不一致时以业务数据库为准修复

---

## 九、附录

### 9.1 LangGraph 配置示例

```python
from langgraph.graph import StateGraph, END
from langgraph.checkpoint.postgres import PostgresSaver

def create_agent_graph() -> StateGraph:
    """创建 Agent 状态图"""

    # 创建图
    graph = StateGraph(AgentState)

    # 添加节点
    graph.add_node("task_analysis", task_analysis_node)
    graph.add_node("planning", planning_node)
    graph.add_node("plan_validation", plan_validation_node)
    graph.add_node("execution", execution_node)
    graph.add_node("observation", observation_node)
    graph.add_node("verification", verification_node)
    graph.add_node("replanning", replanning_node)

    # 设置入口
    graph.set_entry_point("task_analysis")

    # 添加边
    graph.add_edge("task_analysis", "planning")
    graph.add_edge("planning", "plan_validation")
    graph.add_conditional_edges(
        "plan_validation",
        lambda s: "execution" if s.get("plan_valid") else "planning",
    )
    graph.add_edge("execution", "observation")
    graph.add_edge("observation", "verification")
    graph.add_conditional_edges(
        "verification",
        route_after_verification,
        {
            "completed": END,
            "replanning": "replanning",
            "failed": END,
        },
    )
    # P1-009：重规划后必须经过计划校验
    graph.add_edge("replanning", "plan_validation")

    return graph


from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

async def get_checkpointer() -> AsyncPostgresSaver:
    """获取异步 Checkpointer（真实实现由 CheckpointManager 管理连接池）。

    执行侧不得直接使用该原始 Saver 写 Checkpoint；必须使用
    FencedAsyncPostgresSaver，使 fence 校验与写入处于同一事务。
    """
    ...
```

### 9.2 参考文档

- REQUIREMENTS.md - 产品需求规格
- ARCHITECTURE.md - 系统架构设计
- DATABASE.md - 数据库设计
- API.md - API 接口规范
- SECURITY.md - 安全设计
- DEVELOPMENT.md - 开发规范
- DECISIONS.md - 架构决策记录

---

## 十、Batch 02 实现校准（2026-11-27）

### 10.1 Provider 边界

- `app/providers/base.py` 定义 `BaseProvider` 与 `ProtocolAdapter`；Provider 只做模型
  请求/响应适配，不执行工具、不修改 Task/Run 状态、不绕过预算、不访问业务数据库。
- `app/providers/qwen.py` 的 `QwenProvider` 不内置 Base URL、鉴权 Header 或模型 ID；
  具体线上格式只能由已确认的 `ProtocolAdapter` 提供。
- 已确认 `openai_compatible` Adapter 已实现并登记；真实千问 Tool Calling 已通过 Batch 02 验收。
  `FakeProtocolAdapter` 仅用于虚构测试协议，不注册为生产 Adapter。
- Token Usage 缺失时 `usage_reported=False` 且所有计数为 `None`；不得用 0 表示未知。
- 认证失败、非法请求、能力不支持不重试；限流、超时、5xx 在 `max_retries` 有界预算内
  重试，重试可能产生 Token 费用。

### 10.2 工具契约

| 工具 | 参数 | 风险 | 审批 | 幂等 | 外部副作用 | 超时 | 重试上限 |
|---|---|---|---|---|---|---|---|
| `calculator` | `expression: str`（≤256） | low | 否 | 是 | 否 | 2s | 3 |
| `get_current_time` | `timezone: str = "UTC"` | low | 否 | 是 | 否 | 2s | 3 |

本轮 `ToolExecutionPolicy.allow_external_side_effects=False`：任何声明
`has_external_side_effects=true` 的工具一律拒绝执行，即使风险等级为 low。

- 工具能力快照在注册时冻结；模型参数使用 `extra="forbid"`，无法覆盖 `risk_level`、
  `requires_approval`、`supports_idempotency` 或 `timeout_seconds`。
- `calculator` 仅解析 AST 白名单：数字常量、`+ - * / // % **`、一元正负号、括号；
  拒绝名称、属性、下标、函数调用、导入、字符串、布尔、比较、推导式与任意代码执行。
  限制表达式长度 256、AST 节点 100、深度 20、指数绝对值 100、数值绝对值 1e12；
  拒绝除零、非有限结果与超大结果。整数运算精确，浮点运算为 IEEE-754 double，
  不宣称财务级精确计算。
- `get_current_time` 使用 `zoneinfo`，支持 UTC 与有效 IANA 时区，返回带明确偏移的
  ISO 8601；拒绝绝对路径与路径穿越。Clock 可注入以保证测试确定性。该工具
  `supports_idempotency=true` 表示可安全重复调用，不代表返回值恒定；已持久化成功的
  逻辑调用必须复用原结果，不能无条件重新取当前时间。

### 10.3 工具执行与持久化

1. `begin_call` 在行锁下校验 Run 归属、活动状态、租约有效期与
   `(execution_owner, lease_generation)`，创建或认领 `tool_calls`，写
   `tool_call_started` 事件后提交。
2. 工具在事务之外执行，受 `asyncio.timeout` 约束；超时归类为 `uncertain`。
3. `complete_call` 重新校验同一 fence，写入一次物理 attempt 的 `tool_results`，
   更新 `tool_calls` 终态并追加事件，提交。
4. 幂等键由 Run + 逻辑步骤 + 工具名 + 规范化参数生成；参数变化生成不同键与
   `request_hash`。若逻辑调用或幂等键命中不同 `request_hash`，抛出冲突，禁止复用。
5. 已成功的逻辑调用直接返回持久化结果；失败的调用默认返回缓存失败，只有显式
   `retry_failed=True` 且幂等、重试预算未耗尽时才认领新 attempt。
6. `uncertain` 与 `failed` 严格区分；独立 attempt 行保留历史，后一次不覆盖前一次。
7. 旧 generation 的 running 调用由接管者标记为 `uncertain`（`lease_taken_over`），
   旧执行者的结果写入因 fence 失败而被拒绝。
8. 未注册工具、非法参数、需要审批的工具、被策略禁止的风险等级均不执行；写入
   `failed` 审计与 `tool_call_rejected` 事件。本轮没有审批链路，绝不允许模拟审批成功。
9. 模型返回的 `tool_call_id` 只在单次响应内有效；逻辑调用 ID 由 Run、模型轮次、
   调用位置与模型 ID 派生，不作为跨 Run 全局标识。
