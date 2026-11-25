# TaskForge AI 数据库设计文档

| 项目 | 内容 |
|---|---|
| 文档版本 | v1.3.0 |
| 文档状态 | 正式基线（经架构审查修订） |
| 编制日期 | 2026-11-25 |
| 修订记录 | v1.3.0：Phase 02 Batch 01 设计校准——未知成本语义（total_cost NULL + cost_status）、幂等指纹、Runtime 领域表与组合外键、工具结果 attempt 历史、审批参数绑定、活动 Run 部分唯一索引。v1.2.0：Run 级事件序号与 lease_generation。v1.1.0：架构审查修复。 |
| 适用范围 | TaskForge AI PostgreSQL 数据库设计、Milvus 向量存储设计、数据关系与索引设计 |

---

## 一、数据库设计原则

### 1.1 基础规范

| 规范项 | 要求 | 说明 |
|---|---|---|
| 主键类型 | UUID | 使用 UUID v4，由应用层生成 |
| 时间字段 | TIMESTAMPTZ | 所有时间字段使用带时区的时间戳 |
| 时间标准 | UTC | 统一使用 UTC 时间存储 |
| 创建时间 | created_at | 所有表必须包含，默认 now() |
| 更新时间 | updated_at | 需要更新的表包含，默认 now()，更新时自动刷新 |
| 软删除 | deleted_at | 需要软删除的表包含，NULL 表示未删除 |
| 字符集 | UTF-8 | 数据库和表统一使用 UTF-8 |
| 命名规范 | snake_case | 表名、字段名统一使用下划线命名 |

### 1.2 约束规范

| 约束类型 | 使用场景 | 示例 |
|---|---|---|
| PRIMARY KEY | 所有表 | id UUID PRIMARY KEY |
| FOREIGN KEY | 表间关联 | user_id UUID REFERENCES users(id) |
| UNIQUE | 业务唯一性 | email VARCHAR(255) UNIQUE |
| NOT NULL | 必填字段 | 核心业务字段必须 NOT NULL |
| CHECK | 枚举值校验 | status VARCHAR(20) CHECK (status IN (...)) |
| DEFAULT | 默认值 | status VARCHAR(20) DEFAULT 'pending' |

### 1.3 索引规范

| 索引类型 | 使用场景 | 命名规范 |
|---|---|---|
| 主键索引 | 自动创建 | pk_{table_name} |
| 外键索引 | 所有外键字段 | idx_{table}_{column} |
| 唯一索引 | 业务唯一字段 | uk_{table}_{column} |
| 复合索引 | 常用查询组合 | idx_{table}_{col1}_{col2} |
| 部分索引 | 条件查询优化 | idx_{table}_{column}_partial |
| GIN 索引 | JSONB 字段查询 | idx_{table}_{column}_gin |

### 1.4 JSONB 使用边界

**适合使用 JSONB 的场景**：
- 结构不固定的扩展属性（如 tool_params、metadata）
- 需要灵活查询的配置信息
- 第三方 API 原始响应存储

**不适合使用 JSONB 的场景**：
- 核心业务字段（如 user_id、status）
- 需要频繁更新的字段
- 需要强类型约束的字段
- 需要外键关联的字段

**JSONB 使用规范**：
- 必须定义 JSON Schema 进行应用层校验
- 常用查询路径建立 GIN 索引
- 避免深层嵌套（不超过 3 层）

### 1.5 用户数据隔离

| 隔离级别 | 实现方式 | 适用表 |
|---|---|---|
| 强制隔离 | user_id NOT NULL + 查询强制过滤 | conversations, tasks, artifacts |
| 关联隔离 | 通过关联表间接隔离 | messages, execution_runs |
| 共享数据 | 无 user_id，全局共享 | （首版无） |

**隔离实现要求**：
- 所有用户数据表必须包含 user_id 字段
- 所有查询必须包含 user_id 过滤条件
- 禁止仅依赖前端传递 user_id
- Repository 层强制注入 user_id 条件

### 1.6 事务边界

| 事务范围 | 说明 | 示例 |
|---|---|---|
| 单表操作 | 单条记录的 CRUD | 创建用户 |
| 多表关联 | 需要同时更新的关联表 | 创建任务 + 创建执行实例 |
| 状态变更 | 状态更新 + 事件记录 | 任务状态变更 + 写入事件 |
| 跨服务操作 | 避免跨服务分布式事务 | 文件存储失败时回滚数据库 |

**事务原则**：
- 事务尽可能小，避免长事务
- 不在事务中执行外部 API 调用
- 使用数据库事务保证强一致性
- 最终一致性通过补偿机制实现

### 1.7 删除策略

| 删除类型 | 使用场景 | 实现方式 |
|---|---|---|
| 物理删除 | 临时数据、过期数据 | DELETE FROM |
| 软删除 | 用户数据、审计数据 | UPDATE deleted_at |
| 级联删除 | 强关联子表 | ON DELETE CASCADE |
| 限制删除 | 有依赖的主表 | ON DELETE RESTRICT |

**首版删除策略**：
- users：软删除
- conversations：软删除
- tasks：软删除
- messages：物理删除（随会话级联）
- execution_runs：物理删除（随任务级联）
- artifacts：软删除
- task_events：物理删除（保留期后清理）

### 1.8 数据保留策略

| 数据类型 | 保留期限 | 清理方式 |
|---|---|---|
| 用户账号 | 永久 | 软删除后保留 |
| 会话消息 | 永久 | 用户主动删除 |
| 任务记录 | 永久 | 用户主动删除 |
| 执行事件 | 90 天 | 定期归档清理 |
| 工具调用日志 | 90 天 | 定期归档清理 |
| LangGraph Checkpoint | 30 天 | `adelete_thread`/`aprune` 清理，不手写删除 |
| Refresh Token | 过期后 7 天 | 定期清理 |
| 临时文件 | 30 天 | 定期清理 |

---

## 二、完整逻辑数据模型

### 2.1 实体清单

| 序号 | 表名 | 说明 | 核心关联 |
|---|---|---|---|
| 1 | users | 用户账号 | 所有业务表的归属 |
| 2 | refresh_sessions | Refresh Token 会话 | users |
| 3 | conversations | 对话会话 | users |
| 4 | messages | 对话消息 | conversations, users |
| 5 | tasks | 任务 | users, conversations |
| 6 | execution_runs | 执行实例 | tasks |
| 7 | execution_steps | 执行步骤 | execution_runs |
| 8 | tool_calls | 工具调用 | execution_runs, execution_steps |
| 9 | tool_results | 工具结果 | tool_calls |
| 10 | approvals | 审批记录 | tasks, execution_runs, users |
| 11 | task_events | 任务事件 | tasks, execution_runs |
| 12 | memories | 长期记忆元数据 | users |
| 13 | artifacts | 文件交付物 | users, tasks |

### 2.2 实体关系说明

```
users 1───* conversations 1───* messages
  │                              │
  │ 1───* tasks 1───* execution_runs 1───* execution_steps
  │         │              │                    │
  │         │              │ 1───* tool_calls 1───1 tool_results
  │         │              │
  │         │              └───* task_events
  │         │
  │         └───* approvals
  │
  │ 1───* artifacts
  │
  │ 1───* memories
  │
  │ 1───* refresh_sessions
```

---

## 三、每张表的详细定义

### 3.1 users（用户表）

| 字段名 | 类型 | NULL | 默认值 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | UUID | NO | gen_random_uuid() | PK | 用户唯一标识 |
| email | VARCHAR(255) | NO | - | UK, NOT NULL | 登录邮箱，唯一 |
| password_hash | VARCHAR(255) | NO | - | NOT NULL | 密码哈希（bcrypt/Argon2） |
| nickname | VARCHAR(100) | YES | NULL | - | 用户昵称 |
| avatar_url | VARCHAR(500) | YES | NULL | - | 头像 URL |
| status | VARCHAR(20) | NO | 'active' | CHECK | 账号状态：active/disabled/locked |
| email_verified | BOOLEAN | NO | false | - | 邮箱是否已验证 |
| last_login_at | TIMESTAMPTZ | YES | NULL | - | 最后登录时间 |
| login_fail_count | INTEGER | NO | 0 | - | 连续登录失败次数 |
| locked_until | TIMESTAMPTZ | YES | NULL | - | 锁定截止时间 |
| token_version | INTEGER | NO | 0 | - | Access Token 版本号（撤销用） |
| created_at | TIMESTAMPTZ | NO | now() | - | 创建时间 |
| updated_at | TIMESTAMPTZ | NO | now() | - | 更新时间 |
| deleted_at | TIMESTAMPTZ | YES | NULL | - | 软删除时间 |

**索引**：
- uk_users_email ON (email) WHERE deleted_at IS NULL
- idx_users_status ON (status) WHERE deleted_at IS NULL

**约束**：
- CHECK (status IN ('active', 'disabled', 'locked'))
- CHECK (login_fail_count >= 0)

**token_version 说明（P1-012）**：修改密码、Token 盗用、强制下线时递增，Access Token 携带 `tv` 声明与此字段比对，不一致即拒绝，实现已签发 Token 的即时失效（详见 SECURITY.md 1.5）。

---

### 3.2 refresh_sessions（Refresh Token 会话表）

| 字段名 | 类型 | NULL | 默认值 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | UUID | NO | gen_random_uuid() | PK | 会话唯一标识 |
| user_id | UUID | NO | - | FK(users.id) | 关联用户 |
| token_hash | VARCHAR(255) | NO | - | UK, NOT NULL | Refresh Token 哈希值 |
| device_info | VARCHAR(500) | YES | NULL | - | 设备信息 |
| ip_address | INET | YES | NULL | - | 登录 IP |
| user_agent | TEXT | YES | NULL | - | 浏览器 UA |
| expires_at | TIMESTAMPTZ | NO | - | NOT NULL | 过期时间 |
| rotated_at | TIMESTAMPTZ | YES | NULL | - | Token 轮换时间 |
| revoked_at | TIMESTAMPTZ | YES | NULL | - | 撤销时间 |
| created_at | TIMESTAMPTZ | NO | now() | - | 创建时间 |

**索引**：
- uk_refresh_sessions_token_hash ON (token_hash)
- idx_refresh_sessions_user_id ON (user_id)
- idx_refresh_sessions_expires_at ON (expires_at)

**说明**：
- Refresh Token 哈希存储，不存明文
- 支持 Token 轮换，旧 Token 标记 rotated_at
- 支持主动撤销，标记 revoked_at
- 过期后定期清理

---

### 3.3 conversations（会话表）

| 字段名 | 类型 | NULL | 默认值 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | UUID | NO | gen_random_uuid() | PK | 会话唯一标识 |
| user_id | UUID | NO | - | FK(users.id) | 归属用户 |
| title | VARCHAR(500) | NO | '新对话' | NOT NULL | 会话标题 |
| summary | TEXT | YES | NULL | - | 会话摘要 |
| message_count | INTEGER | NO | 0 | - | 消息数量（冗余统计） |
| last_message_at | TIMESTAMPTZ | YES | NULL | - | 最后消息时间 |
| metadata | JSONB | YES | NULL | - | 扩展元数据 |
| created_at | TIMESTAMPTZ | NO | now() | - | 创建时间 |
| updated_at | TIMESTAMPTZ | NO | now() | - | 更新时间 |
| deleted_at | TIMESTAMPTZ | YES | NULL | - | 软删除时间 |

**索引**：
- idx_conversations_user_id ON (user_id) WHERE deleted_at IS NULL
- idx_conversations_user_updated ON (user_id, updated_at DESC) WHERE deleted_at IS NULL

---

### 3.4 messages（消息表）

| 字段名 | 类型 | NULL | 默认值 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | UUID | NO | gen_random_uuid() | PK | 消息唯一标识 |
| conversation_id | UUID | NO | - | 组合 FK(conversations.id, user_id) | 关联会话 |
| user_id | UUID | NO | - | FK(users.id) | 归属用户（冗余） |
| task_id | UUID | YES | NULL | 组合 FK(tasks.id, user_id) | 关联 Task（任务创建/最终回答消息） |
| role | VARCHAR(20) | NO | - | CHECK | 角色：user/assistant/system |
| content | TEXT | NO | - | NOT NULL | 消息内容 |
| content_type | VARCHAR(20) | NO | 'text' | CHECK | 内容类型：text/markdown |
| token_count | INTEGER | YES | NULL | - | Token 数量 |
| metadata | JSONB | YES | NULL | - | 扩展元数据（附件、引用等） |
| created_at | TIMESTAMPTZ | NO | now() | - | 创建时间 |

**索引**：
- idx_messages_conversation_id ON (conversation_id)
- idx_messages_conversation_created ON (conversation_id, created_at ASC)
- idx_messages_conversation_created_id ON (conversation_id, created_at ASC, id ASC)
- idx_messages_user_id ON (user_id)
- idx_messages_task_id ON (task_id) WHERE task_id IS NOT NULL
- uk_messages_task_user_message ON (task_id) UNIQUE WHERE task_id IS NOT NULL AND role = 'user'

**约束**：
- CHECK (role IN ('user', 'assistant', 'system'))
- CHECK (content_type IN ('text', 'markdown'))
- FOREIGN KEY (conversation_id, user_id) REFERENCES conversations(id, user_id) ON DELETE CASCADE
- FOREIGN KEY (task_id, user_id) REFERENCES tasks(id, user_id) ON DELETE SET NULL (task_id)

**一致性说明（v1.3.0）**：
- `messages.user_id` 必须等于 `conversations.user_id`，由组合外键强制，不再只靠应用层。
- 一个 Task 最多一条 `role='user'` 消息，由 `uk_messages_task_user_message` 强制；历史消息 `task_id` 为 NULL，不静默删除。
- task 被物理删除时只清空 `messages.task_id`，消息正文保留；会话删除仍级联删除消息。

---

### 3.5 tasks（任务表）

| 字段名 | 类型 | NULL | 默认值 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | UUID | NO | gen_random_uuid() | PK | 任务唯一标识 |
| user_id | UUID | NO | - | FK(users.id) | 归属用户 |
| conversation_id | UUID | YES | NULL | 组合 FK(conversations.id, user_id) | 关联会话（可选） |
| title | VARCHAR(500) | YES | NULL | - | 任务标题 |
| objective | TEXT | NO | - | NOT NULL | 任务目标描述 |
| status | VARCHAR(20) | NO | 'pending' | CHECK | 任务状态 |
| priority | INTEGER | NO | 0 | - | 优先级 |
| config | JSONB | YES | NULL | - | 执行配置 |
| acceptance_criteria | JSONB | YES | NULL | - | 验收标准 |
| final_answer | TEXT | YES | NULL | - | 最终答案 |
| failure_reason | TEXT | YES | NULL | - | 失败原因 |
| total_tokens | INTEGER | NO | 0 | CHECK >= 0 | 总 Token 消耗 |
| total_cost | DECIMAL(10,6) | YES | NULL | CHECK NULL OR >= 0 | 总成本；NULL 表示未知 |
| cost_status | VARCHAR(20) | NO | 'unknown' | CHECK | unknown/unpriced/estimated/actual |
| idempotency_key | VARCHAR(255) | YES | NULL | - | 客户端幂等键 |
| idempotency_fingerprint | VARCHAR(64) | YES | NULL | CHECK 长度 64 | 规范化请求 SHA-256 |
| version | INTEGER | NO | 0 | - | 乐观锁版本号 |
| started_at | TIMESTAMPTZ | YES | NULL | - | 开始执行时间 |
| completed_at | TIMESTAMPTZ | YES | NULL | - | 完成时间 |
| created_at | TIMESTAMPTZ | NO | now() | - | 创建时间 |
| updated_at | TIMESTAMPTZ | NO | now() | - | 更新时间 |
| deleted_at | TIMESTAMPTZ | YES | NULL | - | 软删除时间 |

**索引**：
- idx_tasks_user_id ON (user_id) WHERE deleted_at IS NULL
- idx_tasks_user_status ON (user_id, status) WHERE deleted_at IS NULL
- idx_tasks_user_created ON (user_id, created_at DESC) WHERE deleted_at IS NULL
- idx_tasks_status ON (status) WHERE deleted_at IS NULL
- uk_tasks_id_user ON (id, user_id) UNIQUE —— 供 messages/approvals 组合外键引用

**约束**：
- CHECK (status IN ('pending', 'running', 'waiting_approval', 'completed', 'failed', 'cancelled'))
- CHECK (total_tokens >= 0)
- CHECK (total_cost IS NULL OR total_cost >= 0)
- CHECK (cost_status IN ('unknown', 'unpriced', 'estimated', 'actual'))
- CHECK ((cost_status IN ('unknown', 'unpriced') AND total_cost IS NULL) OR (cost_status IN ('estimated', 'actual') AND total_cost IS NOT NULL))
- CHECK (idempotency_fingerprint IS NULL OR length(idempotency_fingerprint) = 64)
- UNIQUE (user_id, idempotency_key) WHERE idempotency_key IS NOT NULL
- FOREIGN KEY (conversation_id, user_id) REFERENCES conversations(id, user_id) ON DELETE SET NULL (conversation_id)

**成本语义（v1.3.0）**：
- `total_cost IS NULL, cost_status='unknown'`：尚未计算或 Provider 未返回 usage。
- `total_cost IS NULL, cost_status='unpriced'`：无价格配置。
- `total_cost >= 0, cost_status='estimated'`：按价格配置估算。
- `total_cost >= 0, cost_status='actual'`：平台实际计费；实际为 0 时必须为 0，不得用 NULL 表示 0。
- 金额一律 NUMERIC/Decimal，不使用 float。

**幂等语义（v1.3.0）**：
- `idempotency_fingerprint` 覆盖 objective、conversation_id、最终 config（含附件引用），键排序、紧凑 JSON、SHA-256。
- 同 key 不同指纹必须拒绝，不能静默复用旧 Task。

---

### 3.6 execution_runs（执行实例表）

字段与 v1.2.0 相同，新增以下约束/索引：

| 字段名 | 类型 | NULL | 默认值 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | UUID | NO | gen_random_uuid() | PK | 执行实例唯一标识 |
| task_id | UUID | NO | - | FK(tasks.id) | 关联任务 |
| run_number | INTEGER | NO | 1 | NOT NULL | 执行序号 |
| thread_id | VARCHAR(255) | NO | - | UK, NOT NULL | LangGraph Thread ID |
| status | VARCHAR(20) | NO | 'pending' | CHECK | 执行状态 |
| current_step_id | UUID | YES | NULL | - | 当前执行步骤 ID |
| retry_count | INTEGER | NO | 0 | CHECK >= 0 | 重试次数 |
| replan_count | INTEGER | NO | 0 | CHECK >= 0 | 重规划次数 |
| token_usage | JSONB | YES | NULL | - | Token 使用统计 |
| error_message | TEXT | YES | NULL | - | 错误信息 |
| execution_owner | VARCHAR(100) | YES | NULL | - | 执行权持有实例 ID |
| lease_expires_at | TIMESTAMPTZ | YES | NULL | - | 租约过期时间 |
| heartbeat_at | TIMESTAMPTZ | YES | NULL | - | 最近心跳 |
| lease_generation | INTEGER | NO | 0 | CHECK >= 0 | 栅栏令牌 |
| last_event_sequence | INTEGER | NO | 0 | CHECK >= 0 | Run 级事件序号分配器 |
| version | INTEGER | NO | 0 | - | 乐观锁 |
| started_at / completed_at | TIMESTAMPTZ | YES | NULL | - | 时间 |
| created_at / updated_at | TIMESTAMPTZ | NO | now() | - | 时间 |

**约束/索引（v1.3.0 增量）**：
- UNIQUE (task_id, run_number)
- UNIQUE (thread_id)
- UNIQUE (id, task_id) —— 供 approvals/task_events 组合外键引用
- `uk_execution_runs_active_task`：UNIQUE (task_id) WHERE status IN ('pending','running','waiting_approval')
- `idx_execution_runs_recovery`：(status, lease_expires_at) WHERE status IN ('pending','running','waiting_approval')
- 活动状态严格为 `pending/running/waiting_approval`；不存在 planning/verifying/replanning/cancelling 等额外状态。

**执行所有权说明（P0-002，v1.3.0 补充）**：
- 获取租约必须同时限制活动状态；终态 Run 不可重新获取。
- `lease_generation` 在每次获取时递增；执行侧所有写入必须校验 `(execution_owner, lease_generation)`。
- Checkpoint 写入的 fence 校验与写入必须在同一 psycopg 连接/事务内，并对 execution_runs 行 `FOR UPDATE`；详见 ARCHITECTURE.md 5.8 与 PHASE_02_DESIGN 9.4。

---

### 3.7 execution_steps（执行步骤表）

| 字段名 | 类型 | NULL | 默认值 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | UUID | NO | gen_random_uuid() | PK | 步骤唯一标识 |
| run_id | UUID | NO | - | FK(execution_runs.id) | 关联执行实例 |
| logical_id | VARCHAR(100) | NO | - | - | 逻辑步骤 ID（如 step_1） |
| plan_version | INTEGER | NO | 1 | CHECK >= 1 | 计划版本 |
| step_index | INTEGER | NO | - | CHECK >= 0 | 步骤序号 |
| step_type | VARCHAR(50) | NO | - | NOT NULL | 步骤类型 |
| name | VARCHAR(200) | NO | - | NOT NULL | 步骤名称 |
| description | TEXT | YES | NULL | - | 步骤描述 |
| status | VARCHAR(20) | NO | 'pending' | CHECK | pending/running/completed/failed/skipped |
| input_data | JSONB | YES | NULL | - | 输入数据 |
| output_data | JSONB | YES | NULL | - | 输出数据 |
| depends_on | UUID[] | YES | NULL | - | 依赖步骤 ID 数组 |
| attempt_count | INTEGER | NO | 0 | CHECK >= 0 | 物理尝试次数 |
| last_attempt_at | TIMESTAMPTZ | YES | NULL | - | 最近尝试时间 |
| error_message | TEXT | YES | NULL | - | 错误信息 |
| started_at | TIMESTAMPTZ | YES | NULL | - | 开始时间 |
| completed_at | TIMESTAMPTZ | YES | NULL | - | 完成时间 |
| created_at | TIMESTAMPTZ | NO | now() | - | 创建时间 |
| updated_at | TIMESTAMPTZ | NO | now() | - | 更新时间 |

**索引/约束**：
- UNIQUE (run_id, plan_version, step_index)
- UNIQUE (run_id, plan_version, logical_id)
- UNIQUE (id, run_id) —— 供 tool_calls 组合外键引用
- idx_execution_steps_run_status ON (run_id, status)
- idx_execution_steps_run_plan ON (run_id, plan_version)
- CHECK (status IN ('pending','running','completed','failed','skipped'))

**逻辑步骤与物理尝试**：
- 一行代表一个逻辑步骤的某个计划版本；`attempt_count` 记录物理尝试次数，`last_attempt_at` 记录最近一次尝试。
- 重规划创建新 `plan_version` 的行，旧版本保留并置 skipped；禁止覆盖旧行。
- `depends_on` 无数据库外键（数组限制），由 Plan Validator 校验：同一 Run、同一 plan_version、存在、无环。

---

### 3.8 tool_calls（工具调用表）

| 字段名 | 类型 | NULL | 默认值 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | UUID | NO | gen_random_uuid() | PK | 逻辑调用 ID |
| run_id | UUID | NO | - | FK(execution_runs.id) | 关联执行实例 |
| step_id | UUID | YES | NULL | 组合 FK(execution_steps.id, run_id) | 关联执行步骤 |
| logical_call_id | VARCHAR(100) | NO | - | - | 同一 Run 内稳定的逻辑调用 ID |
| model_tool_call_id | VARCHAR(255) | YES | NULL | - | 模型返回调用 ID（非全局唯一） |
| tool_name | VARCHAR(100) | NO | - | NOT NULL | 工具名称 |
| tool_version | VARCHAR(20) | YES | NULL | - | 工具版本 |
| request_hash | VARCHAR(64) | NO | - | CHECK 长度 64 | 工具名+版本+参数 SHA-256 |
| idempotency_key | VARCHAR(255) | YES | NULL | - | Run 内幂等键 |
| cross_run_idempotency_key | VARCHAR(255) | YES | NULL | - | 跨 Run 幂等键 |
| input_params | JSONB | NO | - | NOT NULL | 输入参数 |
| status | VARCHAR(20) | NO | 'pending' | CHECK | 调用状态 |
| retry_count | INTEGER | NO | 0 | CHECK 0 <= retry_count <= max_retries | 重试次数 |
| max_retries | INTEGER | NO | 3 | CHECK >= 0 | 最大重试 |
| retry_policy | JSONB | YES | NULL | - | 重试策略 |
| timeout_seconds | INTEGER | NO | 60 | CHECK > 0 | 超时 |
| risk_level | VARCHAR(20) | NO | 'low' | CHECK | 调用时快照 |
| requires_approval | BOOLEAN | NO | false | - | 调用时快照 |
| supports_idempotency | BOOLEAN | NO | true | - | 调用时快照 |
| lease_generation | INTEGER | NO | 0 | CHECK >= 0 | 创建时 generation（审计） |
| started_at | TIMESTAMPTZ | YES | NULL | - | 开始时间 |
| completed_at | TIMESTAMPTZ | YES | NULL | - | 完成时间 |
| created_at | TIMESTAMPTZ | NO | now() | - | 创建时间 |
| updated_at | TIMESTAMPTZ | NO | now() | - | 更新时间 |

**索引/约束**：
- uk_tool_calls_idempotency_key ON (idempotency_key) UNIQUE WHERE idempotency_key IS NOT NULL
- uk_tool_calls_run_logical ON (run_id, logical_call_id) UNIQUE
- uk_tool_calls_id_run_hash ON (id, run_id, request_hash) UNIQUE —— 供 approvals 绑定参数
- idx_tool_calls_cross_run_key ON (cross_run_idempotency_key) WHERE cross_run_idempotency_key IS NOT NULL
- idx_tool_calls_run_id / step_id / tool_name / status
- CHECK (status IN ('pending','running','completed','failed','timeout','uncertain'))
- CHECK (risk_level IN ('low','medium','high','critical'))
- CHECK (length(request_hash) = 64)

**标识与幂等作用域（v1.3.0）**：
- `model_tool_call_id` 来自模型，可能重复/为空，不能作为数据库唯一键。
- `logical_call_id` 由服务端生成，同一逻辑调用在重试时稳定；参数变化必须新建调用行与幂等键。
- `idempotency_key = sha256(run_id + step.logical_id + tool_name + canonical_params)`。
- `cross_run_idempotency_key = sha256(task_id + step.logical_id + tool_name + canonical_params)`，仅幂等工具生成。
- 历史调用只增不改；不允许覆盖旧 input_params/status 证据。

**组合外键**：
- FOREIGN KEY (step_id, run_id) REFERENCES execution_steps(id, run_id) ON DELETE SET NULL (step_id)

---

### 3.9 tool_results（工具结果表）

| 字段名 | 类型 | NULL | 默认值 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | UUID | NO | gen_random_uuid() | PK | 结果唯一标识 |
| tool_call_id | UUID | NO | - | FK(tool_calls.id) | 关联逻辑调用 |
| attempt_number | INTEGER | NO | - | CHECK >= 1 | 第几次物理尝试 |
| outcome | VARCHAR(20) | NO | - | CHECK | succeeded/failed/uncertain |
| output_data | JSONB | YES | NULL | - | 输出数据 |
| error_type | VARCHAR(50) | YES | NULL | - | 错误类型 |
| error_message | TEXT | YES | NULL | - | 错误信息 |
| execution_time_ms | INTEGER | YES | NULL | CHECK >= 0 | 执行耗时（毫秒） |
| raw_response | JSONB | YES | NULL | - | 原始响应 |
| created_at | TIMESTAMPTZ | NO | now() | - | 创建时间 |

**索引/约束**：
- UNIQUE (tool_call_id, attempt_number) —— 每次尝试独立一行
- idx_tool_results_outcome ON (outcome)
- idx_tool_results_created ON (created_at)
- CHECK (outcome IN ('succeeded','failed','uncertain'))

**语义（v1.3.0）**：
- `succeeded`：明确成功。
- `failed`：明确失败；不代表外部副作用一定未发生。
- `uncertain`：结果未知（超时、崩溃、记录失败、网络中断）；必须保留，不得统一归为 failed。
- 重试不得覆盖旧结果；后续 attempt 使用新的 `attempt_number`。

---

### 3.10 approvals（审批记录表）

| 字段名 | 类型 | NULL | 默认值 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | UUID | NO | gen_random_uuid() | PK | 审批唯一标识 |
| task_id | UUID | NO | - | 组合 FK | 关联任务 |
| run_id | UUID | NO | - | 组合 FK | 关联执行实例 |
| user_id | UUID | NO | - | 组合 FK | 审批人/任务所有者 |
| tool_call_id | UUID | YES | NULL | 组合 FK | 关联工具调用 |
| approval_type | VARCHAR(50) | NO | - | NOT NULL | 审批类型 |
| title | VARCHAR(200) | NO | - | NOT NULL | 审批标题 |
| description | TEXT | YES | NULL | - | 审批描述 |
| risk_level | VARCHAR(20) | NO | - | CHECK | 风险等级 |
| request_data | JSONB | YES | NULL | - | 请求数据快照 |
| request_hash | VARCHAR(64) | NO | - | CHECK 长度 64 | 参数绑定哈希 |
| status | VARCHAR(20) | NO | 'pending' | CHECK | pending/approved/rejected/expired |
| decision_reason | TEXT | YES | NULL | - | 审批意见 |
| expires_at | TIMESTAMPTZ | NO | - | CHECK > created_at | 过期时间 |
| decided_at | TIMESTAMPTZ | YES | NULL | - | 决策时间 |
| version | INTEGER | NO | 0 | CHECK >= 0 | 乐观锁 |
| created_at | TIMESTAMPTZ | NO | now() | - | 创建时间 |
| updated_at | TIMESTAMPTZ | NO | now() | - | 更新时间 |

**索引/约束**：
- UNIQUE (run_id, tool_call_id, approval_type) WHERE tool_call_id IS NOT NULL
- FOREIGN KEY (run_id, task_id) REFERENCES execution_runs(id, task_id) ON DELETE CASCADE
- FOREIGN KEY (task_id, user_id) REFERENCES tasks(id, user_id) ON DELETE CASCADE
- FOREIGN KEY (tool_call_id, run_id, request_hash) REFERENCES tool_calls(id, run_id, request_hash)
- CHECK (risk_level IN ('low','medium','high','critical'))
- CHECK (status IN ('pending','approved','rejected','expired'))
- CHECK ((status='pending' AND decided_at IS NULL) OR (status IN ('approved','rejected','expired') AND decided_at IS NOT NULL))
- CHECK (expires_at > created_at)
- CHECK (length(request_hash) = 64)
- idx_approvals_task_id / run_id / user_id
- idx_approvals_user_status ON (user_id, status)
- idx_approvals_status_expires ON (status, expires_at)

**参数绑定（v1.3.0）**：
- `request_hash` 必须等于对应 `tool_calls.request_hash`；参数变化后旧审批因组合外键不匹配而不能插入/生效。
- 审批必须绑定具体 ToolCall、Run、Task、User；跨 Run/跨用户关联由组合外键阻止。

---

### 3.11 task_events（任务事件表）

| 字段名 | 类型 | NULL | 默认值 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | UUID | NO | gen_random_uuid() | PK | 事件唯一标识 |
| task_id | UUID | NO | - | FK(tasks.id) | 关联任务 |
| run_id | UUID | YES | NULL | FK(execution_runs.id) | 关联执行实例 |
| event_type | VARCHAR(50) | NO | - | NOT NULL | 事件类型 |
| event_source | VARCHAR(50) | NO | - | NOT NULL | 事件来源（节点/工具/系统） |
| event_data | JSONB | YES | NULL | - | 事件数据 |
| sequence_number | INTEGER | NO | - | NOT NULL | 事件序号（任务内递增） |
| created_at | TIMESTAMPTZ | NO | now() | - | 创建时间 |

**索引**：
- idx_task_events_task_id ON (task_id)
- idx_task_events_task_sequence ON (task_id, sequence_number ASC)
- idx_task_events_run_id ON (run_id)
- idx_task_events_type ON (event_type)
- idx_task_events_created ON (created_at)

**约束**：
- UNIQUE (run_id, sequence_number) —— Run 级事件序号唯一（Batch 01 起）
- FOREIGN KEY (run_id, task_id) REFERENCES execution_runs(id, task_id) ON DELETE CASCADE —— 事件不得把 Run 与 Task 错配；`run_id` 为空的新事件在 Phase 02 禁止写入

**序号作用域（v1.2.0）**：
- `sequence_number` 为 **Run 级**单调递增序号，由 `execution_runs.last_event_sequence` 原子分配。
- Run 级 SSE 使用该序号，连续且无空洞（事务内分配与插入）。

**事件类型枚举**：
- task_created、task_started、task_completed、task_failed、task_cancelled
- run_started、run_completed、run_failed
- step_started、step_completed、step_failed
- tool_call_started、tool_call_completed、tool_call_failed
- approval_requested、approval_approved、approval_rejected
- plan_created、plan_updated、plan_validated
- memory_retrieved、memory_stored
- error_occurred

---

### 3.12 memories（长期记忆元数据表）

| 字段名 | 类型 | NULL | 默认值 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | UUID | NO | gen_random_uuid() | PK | 记忆唯一标识 |
| user_id | UUID | NO | - | FK(users.id) | 归属用户 |
| memory_type | VARCHAR(50) | NO | - | CHECK | 记忆类型 |
| content | TEXT | NO | - | NOT NULL | 记忆内容 |
| summary | VARCHAR(500) | YES | NULL | - | 记忆摘要 |
| source_type | VARCHAR(50) | YES | NULL | - | 来源类型 |
| source_id | UUID | YES | NULL | - | 来源 ID |
| embedding_model | VARCHAR(100) | YES | NULL | - | Embedding 模型 |
| vector_id | VARCHAR(255) | YES | NULL | - | Milvus 向量 ID |
| sync_status | VARCHAR(20) | NO | 'pending' | CHECK | 向量同步状态 |
| sync_retry_count | INTEGER | NO | 0 | - | 同步重试次数 |
| last_sync_error | TEXT | YES | NULL | - | 最近同步错误 |
| synced_at | TIMESTAMPTZ | YES | NULL | - | 最近同步成功时间 |
| metadata | JSONB | YES | NULL | - | 扩展元数据 |
| is_active | BOOLEAN | NO | true | - | 是否有效 |
| created_at | TIMESTAMPTZ | NO | now() | - | 创建时间 |
| updated_at | TIMESTAMPTZ | NO | now() | - | 更新时间 |

**索引**：
- idx_memories_user_id ON (user_id)
- idx_memories_user_type ON (user_id, memory_type)
- idx_memories_user_active ON (user_id, is_active)
- idx_memories_vector_id ON (vector_id)

**约束**：
- CHECK (memory_type IN ('preference', 'experience', 'knowledge', 'context'))
- CHECK (sync_status IN ('pending', 'synced', 'failed'))
- CHECK (sync_retry_count >= 0)

**同步状态机（P1-010）**：
- `pending`：待同步（新建或更新后）；`synced`：向量已写入 Milvus；`failed`：超过重试上限（10 次），需告警人工介入。
- 补偿任务按 `sync_status IN ('pending') AND sync_retry_count < 10` 扫描，避免无限重试。
- 删除方向复用同一状态机：软删除后标记 pending 待清理 Milvus 向量，同步成功后记录 synced_at。

---

### 3.13 artifacts（文件交付物表）

| 字段名 | 类型 | NULL | 默认值 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | UUID | NO | gen_random_uuid() | PK | 文件唯一标识 |
| user_id | UUID | NO | - | FK(users.id) | 归属用户 |
| task_id | UUID | YES | NULL | FK(tasks.id) | 关联任务（可选） |
| filename | VARCHAR(255) | NO | - | NOT NULL | 原始文件名 |
| storage_path | VARCHAR(500) | NO | - | NOT NULL | 存储路径 |
| file_size | BIGINT | NO | - | NOT NULL | 文件大小（字节） |
| mime_type | VARCHAR(100) | NO | - | NOT NULL | MIME 类型 |
| file_hash | VARCHAR(64) | YES | NULL | - | 文件哈希（SHA-256） |
| artifact_type | VARCHAR(50) | NO | - | CHECK | 文件类型 |
| is_public | BOOLEAN | NO | false | - | 是否公开 |
| expires_at | TIMESTAMPTZ | YES | NULL | - | 过期时间 |
| download_count | INTEGER | NO | 0 | - | 下载次数 |
| metadata | JSONB | YES | NULL | - | 扩展元数据 |
| created_at | TIMESTAMPTZ | NO | now() | - | 创建时间 |
| updated_at | TIMESTAMPTZ | NO | now() | - | 更新时间 |
| deleted_at | TIMESTAMPTZ | YES | NULL | - | 软删除时间 |

**索引**：
- idx_artifacts_user_id ON (user_id) WHERE deleted_at IS NULL
- idx_artifacts_task_id ON (task_id) WHERE deleted_at IS NULL
- idx_artifacts_user_created ON (user_id, created_at DESC) WHERE deleted_at IS NULL
- idx_artifacts_file_hash ON (file_hash)

**约束**：
- CHECK (artifact_type IN ('upload', 'generated', 'export'))
- CHECK (file_size >= 0)
- CHECK (download_count >= 0)

---

## 四、重点数据关系

### 4.1 Task、Execution Run、LangGraph Thread、Checkpoint 的区别

| 概念 | 说明 | 存储位置 | 生命周期 |
|---|---|---|---|
| Task | 用户提交的任务目标 | PostgreSQL tasks 表 | 用户创建到删除 |
| Execution Run | 任务的一次执行实例 | PostgreSQL execution_runs 表 | 任务执行期间 |
| LangGraph Thread | LangGraph 执行线程标识 | execution_runs.thread_id | Run 创建到结束 |
| Checkpoint | Agent 图状态快照 | PostgreSQL（LangGraph 管理） | 随 Thread 管理 |

**关系说明**：
- 一个 Task 可以有多个 Execution Run（重试、重新执行）
- 一个 Execution Run 对应一个明确的 LangGraph Thread
- Checkpoint 由 LangGraph PostgreSQL Checkpointer 自动管理
- 不重复设计自有图状态存储，直接使用 LangGraph 机制

### 4.2 数据流向

```
用户提交任务
    ↓
创建 Task 记录（status = pending）
    ↓
创建 ExecutionRun 记录（生成 thread_id）
    ↓
LangGraph 执行（自动创建 Checkpoint）
    ↓
执行过程中：
  - 更新 ExecutionRun 状态
  - 写入 ExecutionStep 记录
  - 写入 ToolCall / ToolResult 记录
  - 写入 TaskEvent 记录
  - LangGraph 自动保存 Checkpoint
    ↓
执行完成：
  - 更新 Task 最终状态
  - 更新 ExecutionRun 最终状态
  - 写入最终 TaskEvent
```

---

## 五、工具调用审计

### 5.1 审计数据模型

工具调用审计通过 tool_calls + tool_results 两张表实现：

```
tool_calls（调用记录）
  ├── 调用前：记录调用参数、幂等键、配置
  ├── 调用中：更新状态为 running
  └── 调用后：更新状态、记录完成时间

tool_results（结果记录）
  ├── 成功：记录输出数据、执行耗时
  └── 失败：记录错误类型、错误信息
```

### 5.2 幂等保护机制

**两级幂等键（P1-003）**：
```
Run 内：idempotency_key = hash(run_id + step.logical_id + tool_name + canonical_params)
跨 Run：cross_run_idempotency_key = hash(task_id + step.logical_id + tool_name + canonical_params)
        （仅对 supports_idempotency=true 的工具启用，用于重试/重规划去重）
```

**幂等执行流程**：
```
工具调用请求
    ↓
检查幂等键是否已存在
    ├─ 存在且 completed → 返回缓存结果
    ├─ 存在且 failed → 按重试策略处理
    ├─ 存在且 uncertain → 按幂等性分流（非幂等工具不自动重试）
    ├─ 存在且 running → 僵尸判定：超时未更新则回收为 uncertain，否则拒绝并发
    └─ 不存在 → 执行工具调用
                    ↓
                记录 tool_calls（pending → running）
                    ↓
                执行工具
                    ↓
                明确响应：completed / failed
                结果未知：uncertain（超时、记录失败、崩溃）
                    ↓
                插入本次 attempt 的 tool_results 并更新 tool_calls 状态（同一事务）
                每次尝试独立 attempt_number，不覆盖旧结果
```

**工具重试策略（P1-005）**：

`retry_policy` JSONB 字段结构：
```json
{
  "backoff": "exponential",
  "base_delay_seconds": 1.0,
  "max_delay_seconds": 30.0,
  "retryable_errors": ["timeout", "network_error", "rate_limit", "server_error"]
}
```

规则：
- 指数退避：`delay = min(base_delay * 2^attempt, max_delay)`。
- 参数校验错误、权限拒绝等**不可重试错误**直接 failed，不消耗重试次数。
- 工具超时归为 uncertain，不直接进入重试流程。

### 5.3 工具执行成功但数据库记录失败的恢复

**问题场景**：
工具执行成功，但写入 tool_results 或更新 tool_calls 状态时数据库失败。

**恢复策略（P0-003 修订：不盲目重试）**：

1. **调用前记录**：
   - 在执行工具前，先插入 tool_calls 记录（status = pending）
   - 如果插入失败，不执行工具

2. **执行后记录**：
   - 工具返回明确结果后，在同一事务中写入本次 attempt 的 tool_results 并更新 tool_calls 状态
   - 明确成功 → outcome=succeeded、status=completed；明确失败 → outcome=failed、status=failed
   - 结果未知 → outcome=uncertain、status=uncertain；不得归为 failed

3. **结果未知的处理**：
   - 崩溃/超时/记录失败导致结果未知的调用标记为 `uncertain`，**而非 failed**
   - 幂等工具：允许自动重试，通过 cross_run_idempotency_key 去重
   - 非幂等工具：禁止自动重试，进入人工确认队列或按预配置策略（跳过/终止）处理

4. **补偿机制**：
   ```python
   async def reconcile_tool_calls() -> None:
       """协调工具调用状态（不盲目重试）"""
       # 查找 running 且超过 timeout + 缓冲的僵尸调用
       stale_calls = await find_stale_running_calls()

       for call in stale_calls:
           result = await get_latest_tool_result(call.id)
           if result:
               # 已有结果：按 outcome 修复状态
               call.status = {
                   "succeeded": "completed",
                   "failed": "failed",
                   "uncertain": "uncertain",
               }[result.outcome]
           else:
               # 结果未知：转 uncertain，按幂等性分流
               call.status = 'uncertain'
               if not call.tool_supports_idempotency:
                   await enqueue_for_manual_review(call)
           await save(call)
   ```

---

## 六、任务事件

### 6.1 事件设计原则

| 原则 | 说明 |
|---|---|
| 追加式 | 事件只增不改，保证审计完整性 |
| 有序性 | 通过 sequence_number 保证任务内事件顺序 |
| 关联性 | 事件必须关联 task_id，可选关联 run_id |
| 可追溯 | 记录事件来源、事件数据、时间戳 |

### 6.2 事件顺序保证

**sequence_number 生成策略（v1.2.0：Run 级原子分配）**：
- 每个 Run 独立计数，从 1 开始递增
- **禁止使用 SELECT MAX + 1**（并发竞争）
- 通过锁定 execution_runs 行并递增 `last_event_sequence` 原子分配：

```python
async def append_run_event(run_id, event_type, event_source, event_data, fence=None):
    # 行锁串行化同一 Run 的并发追加
    run = await session.execute(
        select(ExecutionRun).where(ExecutionRun.id == run_id).with_for_update()
    )
    # 栅栏校验：旧执行者不得写入
    if fence and (run.execution_owner != fence.owner
                  or run.lease_generation != fence.generation):
        raise LeaseConflictError()

    run.last_event_sequence += 1
    seq = run.last_event_sequence

    event = TaskEvent(run_id=run_id, sequence_number=seq, ...)
    session.add(event)
    await session.flush()   # 同事务内分配与插入
    return event
```

**说明**：
- 序号分配与事件插入在同一事务中，Run 级序号连续无空洞。
- UNIQUE(run_id, sequence_number) 作为最终兜底约束。
- 并发测试需证明两写者不会获得相同序号（见 tests/integration/test_event_sequence.py）。

### 6.3 事件类型与关联对象

| 事件类型 | 关联对象 | 触发时机 |
|---|---|---|
| task_created | task | 任务创建 |
| task_started | task, run | 任务开始执行 |
| task_completed | task, run | 任务完成 |
| task_failed | task, run | 任务失败 |
| task_cancelled | task | 任务取消 |
| run_started | run | Run 开始 |
| run_completed | run | Run 完成 |
| step_started | step | 步骤开始 |
| step_completed | step | 步骤完成 |
| tool_call_started | tool_call | 工具调用开始 |
| tool_call_completed | tool_call | 工具调用完成 |
| approval_requested | approval | 审批请求 |
| approval_approved | approval | 审批通过 |
| approval_rejected | approval | 审批拒绝 |
| plan_created | plan | 计划创建 |
| plan_updated | plan | 计划更新 |
| error_occurred | error | 错误发生 |

---

## 七、Milvus 数据模型

### 7.1 Collection 设计

**Collection 名称**：`taskforge_memories`

| 字段名 | 类型 | 说明 |
|---|---|---|
| memory_id | VARCHAR(64) | 记忆唯一标识（对应 PostgreSQL memories.id） |
| user_id | VARCHAR(64) | 用户唯一标识（用于隔离过滤） |
| memory_type | VARCHAR(50) | 记忆类型 |
| embedding | FLOAT_VECTOR | 向量数据（维度待确认） |
| source_id | VARCHAR(64) | 来源 ID |
| created_at | INT64 | 创建时间戳（Unix 毫秒） |
| metadata | JSON | 扩展元数据 |

### 7.2 关键设计说明

**Embedding 模型**：
- 当前状态：**待确认**
- 向量维度：**不能提前猜测**，必须根据实际选用的 Embedding 模型确定
- 候选模型：待技术选型确认后补充

**用户隔离过滤**：
```python
# 检索时必须包含 user_id 过滤
search_params = {
    "anns_field": "embedding",
    "param": {"metric_type": "COSINE", "params": {"nprobe": 10}},
    "limit": top_k,
    "expr": f'user_id == "{user_id}"',  # 强制用户隔离
}
```

### 7.3 PostgreSQL 与 Milvus 同步机制

**同步策略**：

```
写入流程：
  1. 写入 PostgreSQL memories 表（获取 memory_id）
  2. 生成 Embedding 向量
  3. 写入 Milvus（memory_id 作为 vector_id）
  4. 更新 PostgreSQL memories.vector_id

失败补偿：
  - 如果 Milvus 写入失败，记录同步失败日志
  - 定期扫描 vector_id 为空的记录，重试同步
  - 支持手动触发同步
```

**删除策略**：
```
删除流程：
  1. 软删除 PostgreSQL memories（is_active = false）
  2. 从 Milvus 删除对应向量
  3. 如果 Milvus 删除失败，记录日志，定期重试
```

**更新策略**：
```
更新流程：
  1. 更新 PostgreSQL memories 内容
  2. 重新生成 Embedding
  3. 更新 Milvus 向量（upsert）
  4. 更新 PostgreSQL updated_at
```

### 7.4 同步失败补偿机制

```python
async def sync_memories_to_milvus() -> None:
    """同步记忆到 Milvus（补偿机制）"""
    # 查找未同步的记录
    unsynced = await find_memories_without_vector_id()

    for memory in unsynced:
        try:
            # 生成向量
            embedding = await generate_embedding(memory.content)

            # 写入 Milvus
            vector_id = await milvus_insert(
                memory_id=str(memory.id),
                user_id=str(memory.user_id),
                embedding=embedding,
                ...
            )

            # 更新 PostgreSQL
            memory.vector_id = vector_id
            await save(memory)

        except Exception as e:
            # 记录失败，下次重试
            await log_sync_failure(memory.id, str(e))
```

---

## 八、索引与查询设计

### 8.1 用户任务列表

**查询场景**：查询某用户的任务列表，支持状态过滤、分页、排序

```sql
SELECT * FROM tasks
WHERE user_id = :user_id
  AND deleted_at IS NULL
  AND (:status IS NULL OR status = :status)
ORDER BY created_at DESC
LIMIT :limit OFFSET :offset;
```

**使用索引**：idx_tasks_user_created

### 8.2 会话消息分页

**查询场景**：查询某会话的消息历史，按时间排序，支持分页

```sql
SELECT * FROM messages
WHERE conversation_id = :conversation_id
ORDER BY created_at ASC
LIMIT :limit OFFSET :offset;
```

**使用索引**：idx_messages_conversation_created

**优化**：对于大型会话，使用游标分页（cursor-based pagination）：
```sql
SELECT * FROM messages
WHERE conversation_id = :conversation_id
  AND created_at > :cursor
ORDER BY created_at ASC
LIMIT :limit;
```

### 8.3 执行历史

**查询场景**：查询任务的执行历史（Runs）

```sql
SELECT * FROM execution_runs
WHERE task_id = :task_id
ORDER BY run_number DESC;
```

**使用索引**：idx_execution_runs_task_number

### 8.4 待审批列表

**查询场景**：查询用户的待审批列表

```sql
SELECT * FROM approvals
WHERE user_id = :user_id
  AND status = 'pending'
  AND expires_at > now()
ORDER BY created_at DESC;
```

**使用索引**：idx_approvals_user_status

### 8.5 工具调用查询

**查询场景**：查询某次执行的工具调用记录

```sql
SELECT tc.*, tr.attempt_number, tr.outcome, tr.output_data, tr.execution_time_ms
FROM tool_calls tc
LEFT JOIN tool_results tr ON tc.id = tr.tool_call_id
WHERE tc.run_id = :run_id
ORDER BY tc.created_at ASC, tr.attempt_number ASC;
```

**使用索引**：idx_tool_calls_run_id + uk_tool_results_tool_call_id

### 8.6 任务事件查询

**查询场景**：查询某个 Run 的事件流，支持 SSE 断线重连

```sql
SELECT * FROM task_events
WHERE run_id = :run_id
  AND sequence_number > :last_event_id
ORDER BY sequence_number ASC
LIMIT :limit;
```

**使用索引**：idx_task_events_run_id + UNIQUE(run_id, sequence_number)（Run 级序号连续）

### 8.7 长期记忆检索

**查询场景**：检索用户相关的长期记忆

**Milvus 检索**：
```python
results = milvus.search(
    collection_name="taskforge_memories",
    query_vectors=[query_embedding],
    anns_field="embedding",
    param={"metric_type": "COSINE", "params": {"nprobe": 10}},
    limit=top_k,
    expr=f'user_id == "{user_id}" and memory_type == "{memory_type}"',
)
```

**PostgreSQL 补充查询**：
```sql
SELECT * FROM memories
WHERE id IN (:memory_ids)
  AND is_active = true;
```

---

## 九、数据库关系图

```mermaid
erDiagram
    users ||--o{ refresh_sessions : "has"
    users ||--o{ conversations : "owns"
    users ||--o{ tasks : "owns"
    users ||--o{ artifacts : "owns"
    users ||--o{ memories : "owns"
    users ||--o{ approvals : "approves"

    conversations ||--o{ messages : "contains"
    conversations ||--o{ tasks : "may_have"

    tasks ||--o{ execution_runs : "has"
    tasks ||--o{ approvals : "may_require"
    tasks ||--o{ task_events : "generates"
    tasks ||--o{ artifacts : "produces"

    execution_runs ||--o{ execution_steps : "contains"
    execution_runs ||--o{ tool_calls : "executes"
    execution_runs ||--o{ task_events : "generates"
    execution_runs ||--o{ approvals : "may_trigger"

    execution_steps ||--o{ tool_calls : "may_include"

    tool_calls ||--|| tool_results : "produces"
    tool_calls ||--o{ approvals : "may_require"

    users {
        uuid id PK
        varchar email UK
        varchar password_hash
        varchar nickname
        varchar status
        boolean email_verified
        timestamptz last_login_at
        int login_fail_count
        timestamptz locked_until
        timestamptz created_at
        timestamptz updated_at
        timestamptz deleted_at
    }

    refresh_sessions {
        uuid id PK
        uuid user_id FK
        varchar token_hash UK
        varchar device_info
        inet ip_address
        text user_agent
        timestamptz expires_at
        timestamptz rotated_at
        timestamptz revoked_at
        timestamptz created_at
    }

    conversations {
        uuid id PK
        uuid user_id FK
        varchar title
        text summary
        int message_count
        timestamptz last_message_at
        jsonb metadata
        timestamptz created_at
        timestamptz updated_at
        timestamptz deleted_at
    }

    messages {
        uuid id PK
        uuid conversation_id FK
        uuid user_id FK
        uuid task_id FK
        varchar role
        text content
        varchar content_type
        int token_count
        jsonb metadata
        timestamptz created_at
    }

    tasks {
        uuid id PK
        uuid user_id FK
        uuid conversation_id FK
        varchar title
        text objective
        varchar status
        int priority
        jsonb config
        jsonb acceptance_criteria
        text final_answer
        text failure_reason
        int total_tokens
        decimal total_cost
        varchar cost_status
        varchar idempotency_key
        varchar idempotency_fingerprint
        timestamptz started_at
        timestamptz completed_at
        timestamptz created_at
        timestamptz updated_at
        timestamptz deleted_at
    }

    execution_runs {
        uuid id PK
        uuid task_id FK
        int run_number
        varchar thread_id UK
        varchar status
        uuid current_step_id
        int retry_count
        int replan_count
        jsonb token_usage
        text error_message
        timestamptz started_at
        timestamptz completed_at
        timestamptz created_at
        timestamptz updated_at
    }

    execution_steps {
        uuid id PK
        uuid run_id FK
        varchar logical_id
        int plan_version
        int step_index
        varchar step_type
        varchar name
        text description
        varchar status
        jsonb input_data
        jsonb output_data
        uuid_array depends_on
        int attempt_count
        timestamptz last_attempt_at
        text error_message
        timestamptz started_at
        timestamptz completed_at
        timestamptz created_at
        timestamptz updated_at
    }

    tool_calls {
        uuid id PK
        uuid run_id FK
        uuid step_id FK
        varchar logical_call_id
        varchar model_tool_call_id
        varchar tool_name
        varchar tool_version
        varchar request_hash
        varchar idempotency_key UK
        varchar cross_run_idempotency_key
        jsonb input_params
        varchar risk_level
        boolean requires_approval
        boolean supports_idempotency
        varchar status
        int retry_count
        int max_retries
        int timeout_seconds
        timestamptz started_at
        timestamptz completed_at
        timestamptz created_at
    }

    tool_results {
        uuid id PK
        uuid tool_call_id FK
        int attempt_number
        varchar outcome
        jsonb output_data
        varchar error_type
        text error_message
        int execution_time_ms
        jsonb raw_response
        timestamptz created_at
    }

    approvals {
        uuid id PK
        uuid task_id FK
        uuid run_id FK
        uuid user_id FK
        uuid tool_call_id FK
        varchar approval_type
        varchar request_hash
        varchar title
        text description
        varchar risk_level
        jsonb request_data
        varchar request_hash
        varchar status
        text decision_reason
        timestamptz expires_at
        timestamptz decided_at
        int version
        timestamptz created_at
        timestamptz updated_at
    }

    task_events {
        uuid id PK
        uuid task_id FK
        uuid run_id FK
        varchar event_type
        varchar event_source
        jsonb event_data
        int sequence_number
        timestamptz created_at
    }

    memories {
        uuid id PK
        uuid user_id FK
        varchar memory_type
        text content
        varchar summary
        varchar source_type
        uuid source_id
        varchar embedding_model
        varchar vector_id
        jsonb metadata
        boolean is_active
        timestamptz created_at
        timestamptz updated_at
    }

    artifacts {
        uuid id PK
        uuid user_id FK
        uuid task_id FK
        varchar filename
        varchar storage_path
        bigint file_size
        varchar mime_type
        varchar file_hash
        varchar artifact_type
        boolean is_public
        timestamptz expires_at
        int download_count
        jsonb metadata
        timestamptz created_at
        timestamptz updated_at
        timestamptz deleted_at
    }
```

---

## 十、附录

### 10.1 数据库配置建议

```ini
# PostgreSQL 配置建议
max_connections = 100
shared_buffers = 256MB
effective_cache_size = 1GB
maintenance_work_mem = 64MB
checkpoint_completion_target = 0.9
wal_buffers = 16MB
default_statistics_target = 100
random_page_cost = 1.1
effective_io_concurrency = 200
work_mem = 4MB
min_wal_size = 1GB
max_wal_size = 4GB
```

### 10.2 连接池配置

```python
# SQLAlchemy 连接池配置
DATABASE_CONFIG = {
    "pool_size": 20,
    "max_overflow": 10,
    "pool_timeout": 30,
    "pool_recycle": 3600,
    "pool_pre_ping": True,
}
```

### 10.3 参考文档

- REQUIREMENTS.md - 产品需求规格
- ARCHITECTURE.md - 系统架构设计
- AGENT_DESIGN.md - Agent 详细设计
- API.md - API 接口规范
- SECURITY.md - 安全设计
- DEVELOPMENT.md - 开发规范
- DECISIONS.md - 架构决策记录
