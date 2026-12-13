# TaskForge AI API 接口规范文档

| 项目 | 内容 |
|---|---|
| 文档版本 | v1.5.0 |
| 文档状态 | 正式基线（经架构审查修订） |
| 编制日期 | 2026-11-25 |
| 修订记录 | v1.5.0（2026-11-30）：Batch 04-D-0 契约校准——明确 `/runs/{id}/events` 与文件接口为规划中/未实现；SSE 改为 PostgreSQL 事件轮询、公开白名单与允许序号缺口；修正事件载荷示例、Task Token 汇总与审批示例。v1.4.0：Batch 04-A 增加 Run 步骤/工具查询、Approval 详情、最终 assistant Message 语义；token_usage 未知或部分缺失均为 null；审批跨用户 404。v1.3.0：Phase 02 Batch 01 校准——40904 幂等冲突、40901 会话上限、before/page 规则、成本未知语义（total_cost 可空 + cost_status）。v1.2.0：Run 级事件序号。v1.1.0：架构审查修复。 |
| 适用范围 | TaskForge AI REST API 和 SSE 接口规范 |

---

## 一、通用规范

### 1.1 基础信息

| 项目 | 内容 |
|---|---|
| Base URL | `/api/v1` |
| 请求格式 | JSON（Content-Type: application/json） |
| 响应格式 | JSON |
| 认证方式 | Bearer Token（JWT） |
| 时间格式 | ISO 8601（UTC） |
| 字符编码 | UTF-8 |

### 1.2 通用响应格式

**成功响应**：

```json
{
  "code": 0,
  "message": "success",
  "data": { ... }
}
```

**错误响应**：

```json
{
  "code": 40001,
  "message": "Invalid request parameters",
  "details": {
    "field": "email",
    "reason": "Invalid email format"
  }
}
```

### 1.3 错误码规范

| 错误码范围 | 说明 |
|---|---|
| 0 | 成功 |
| 40000-40099 | 客户端请求错误 |
| 40100-40199 | 认证错误 |
| 40300-40399 | 权限错误 |
| 40400-40499 | 资源不存在 |
| 40900-40999 | 资源冲突 |
| 42200-42299 | 参数校验错误 |
| 42900-42999 | 请求限流 |
| 50000-50099 | 服务器内部错误 |
| 50300-50399 | 服务不可用 |

**详细错误码**：

| 错误码 | 说明 |
|---|---|
| 40001 | 请求参数无效 |
| 40002 | 请求体格式错误 |
| 40101 | 未提供认证 Token |
| 40102 | Token 已过期 |
| 40103 | Token 无效 |
| 40104 | Refresh Token 已过期 |
| 40105 | 账号已被锁定 |
| 40301 | 无权访问该资源 |
| 40302 | 公开注册已关闭 |
| 40401 | 资源不存在 |
| 40901 | 资源已存在（如邮箱已注册、会话数量超限） |
| 40902 | 任务状态不允许该操作 |
| 40904 | 幂等键已用于不同的规范化请求 |
| 41301 | 请求体超过接口大小限制 |
| 42201 | 参数校验失败 |
| 42901 | 请求过于频繁 |
| 42902 | 同一用户同时执行的任务数已达上限 |
| 42903 | 同一用户待执行（Pending）任务数已达上限 |
| 42904 | 系统全局待执行（Pending）任务数已达上限 |
| 50001 | 服务器内部错误 |
| 50301 | 服务暂时不可用 |
| 50302 | （规划中，未实现）模型 Provider 未配置/不可用 |

### 1.4 分页规范

**请求参数**：

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| page | int | 1 | 页码，从 1 开始 |
| page_size | int | 20 | 每页数量，最大 100 |

**响应格式**：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "items": [...],
    "total": 100,
    "page": 1,
    "page_size": 20,
    "total_pages": 5
  }
}
```

### 1.5 认证 Header

```
Authorization: Bearer <access_token>
```

---

## 二、认证接口

### 2.1 用户注册

| 项目 | 内容 |
|---|---|
| HTTP Method | POST |
| Path | `/api/v1/auth/register` |
| 认证要求 | 无需认证 |
| 幂等要求 | 非幂等（重复注册返回冲突错误） |

**Request Schema**：

```json
{
  "email": "user@example.com",
  "password": "Password123",
  "nickname": "用户名"
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| email | string | 是 | 邮箱地址，需符合格式 |
| password | string | 是 | 密码，8-128 位，含字母和数字 |
| nickname | string | 否 | 昵称，最大 100 字符 |

**Response Schema**（201 Created）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": "550e8400-e29b-41d4-a716-446655440000",
    "email": "user@example.com",
    "nickname": "用户名",
    "created_at": "2026-11-25T10:00:00Z"
  }
}
```

**状态码**：

| 状态码 | 说明 |
|---|---|
| 201 | 注册成功 |
| 400 | 参数无效 |
| 403 | 公开注册已关闭 |
| 409 | 邮箱已注册 |
| 422 | 参数校验失败 |

**错误码**：
- 40302：公开注册已关闭
- 40901：邮箱已注册
- 42201：参数校验失败

### 2.2 用户登录

| 项目 | 内容 |
|---|---|
| HTTP Method | POST |
| Path | `/api/v1/auth/login` |
| 认证要求 | 无需认证 |
| 幂等要求 | 幂等 |

**Request Schema**：

```json
{
  "email": "user@example.com",
  "password": "Password123"
}
```

**Response Schema**（200 OK）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "access_token": "eyJhbGciOiJIUzI1NiIs...",
    "refresh_token": "dGhpcyBpcyBhIHJlZnJlc2g...",
    "token_type": "Bearer",
    "expires_in": 900,
    "user": {
      "id": "550e8400-e29b-41d4-a716-446655440000",
      "email": "user@example.com",
      "nickname": "用户名"
    }
  }
}
```

**状态码**：

| 状态码 | 说明 |
|---|---|
| 200 | 登录成功 |
| 400 | 参数无效 |
| 401 | 邮箱或密码错误 |
| 403 | 账号被锁定 |

**错误码**：
- 40105：账号已被锁定
- 40106：邮箱或密码错误

### 2.3 刷新 Token

| 项目 | 内容 |
|---|---|
| HTTP Method | POST |
| Path | `/api/v1/auth/refresh` |
| 认证要求 | 无需认证（使用 Refresh Token） |
| 幂等要求 | 非幂等（Refresh Token 轮换） |

**Request Schema**：

```json
{
  "refresh_token": "dGhpcyBpcyBhIHJlZnJlc2g..."
}
```

**Response Schema**（200 OK）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "access_token": "eyJhbGciOiJIUzI1NiIs...",
    "refresh_token": "bmV3IHJlZnJlc2ggdG9rZW4...",
    "token_type": "Bearer",
    "expires_in": 900
  }
}
```

**状态码**：

| 状态码 | 说明 |
|---|---|
| 200 | 刷新成功 |
| 401 | Refresh Token 无效或过期 |

**错误码**：
- 40103：Token 无效
- 40104：Refresh Token 已过期

### 2.4 用户登出

| 项目 | 内容 |
|---|---|
| HTTP Method | POST |
| Path | `/api/v1/auth/logout` |
| 认证要求 | 需要认证 |
| 幂等要求 | 幂等 |

**Request Schema**：

```json
{
  "refresh_token": "dGhpcyBpcyBhIHJlZnJlc2g..."
}
```

**Response Schema**（200 OK）：

```json
{
  "code": 0,
  "message": "success",
  "data": null
}
```

**状态码**：

| 状态码 | 说明 |
|---|---|
| 200 | 登出成功 |
| 401 | 未认证 |

---

## 三、会话接口

### 3.1 获取会话列表

| 项目 | 内容 |
|---|---|
| HTTP Method | GET |
| Path | `/api/v1/conversations` |
| 认证要求 | 需要认证 |
| 幂等要求 | 幂等 |

**Request Parameters**：

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| page | int | 否 | 页码，默认 1 |
| page_size | int | 否 | 每页数量，默认 20 |

**Response Schema**（200 OK）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "items": [
      {
        "id": "550e8400-e29b-41d4-a716-446655440000",
        "title": "对话标题",
        "message_count": 10,
        "last_message_at": "2026-11-25T10:00:00Z",
        "created_at": "2026-11-25T09:00:00Z",
        "updated_at": "2026-11-25T10:00:00Z"
      }
    ],
    "total": 50,
    "page": 1,
    "page_size": 20,
    "total_pages": 3
  }
}
```

**状态码**：

| 状态码 | 说明 |
|---|---|
| 200 | 成功 |
| 401 | 未认证 |

### 3.2 创建会话

| 项目 | 内容 |
|---|---|
| HTTP Method | POST |
| Path | `/api/v1/conversations` |
| 认证要求 | 需要认证 |
| 幂等要求 | 非幂等 |

**Request Schema**：

```json
{
  "title": "新对话"
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| title | string | 否 | 会话标题，默认"新对话" |

**Response Schema**（201 Created）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": "550e8400-e29b-41d4-a716-446655440000",
    "title": "新对话",
    "created_at": "2026-11-25T10:00:00Z"
  }
}
```

**状态码**：

| 状态码 | 说明 |
|---|---|
| 201 | 创建成功 |
| 401 | 未认证 |
| 409 | 会话数量达到上限（100） |

**错误码**：
- 40901：会话数量达到上限

### 3.3 获取会话详情

| 项目 | 内容 |
|---|---|
| HTTP Method | GET |
| Path | `/api/v1/conversations/{id}` |
| 认证要求 | 需要认证 |
| 幂等要求 | 幂等 |
| 权限要求 | 仅可访问自有会话 |

**Response Schema**（200 OK）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": "550e8400-e29b-41d4-a716-446655440000",
    "title": "对话标题",
    "message_count": 10,
    "created_at": "2026-11-25T09:00:00Z",
    "updated_at": "2026-11-25T10:00:00Z"
  }
}
```

**状态码**：

| 状态码 | 说明 |
|---|---|
| 200 | 成功 |
| 401 | 未认证 |
| 403 | 无权访问 |
| 404 | 会话不存在 |

### 3.4 获取会话消息

| 项目 | 内容 |
|---|---|
| HTTP Method | GET |
| Path | `/api/v1/conversations/{id}/messages` |
| 认证要求 | 需要认证 |
| 幂等要求 | 幂等 |
| 权限要求 | 仅可访问自有会话 |

**Request Parameters**：

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| page | int | 否 | 页码，默认 1 |
| page_size | int | 否 | 每页数量，默认 50 |
| before | string | 否 | 游标：获取此时间之前的消息；存在时仅允许 page=1 |

**Response Schema**（200 OK）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "items": [
      {
        "id": "660e8400-e29b-41d4-a716-446655440001",
        "role": "user",
        "content": "你好",
        "content_type": "text",
        "created_at": "2026-11-25T09:30:00Z"
      },
      {
        "id": "770e8400-e29b-41d4-a716-446655440002",
        "role": "assistant",
        "content": "你好！有什么可以帮助你的？",
        "content_type": "markdown",
        "created_at": "2026-11-25T09:30:05Z"
      }
    ],
    "total": 100,
    "page": 1,
    "page_size": 50,
    "total_pages": 2
  }
}
```

**状态码**：

| 状态码 | 说明 |
|---|---|
| 200 | 成功 |
| 401 | 未认证 |
| 403 | 无权访问 |
| 404 | 会话不存在 |
| 422 | page>1 与 before 同时使用 |

**规则（v1.3.0）**：`before` 存在时仅允许 `page=1`；`page>1 + before` 返回 422，避免“先过滤再分页”的歧义。

> Batch 04-A 起，带有 `conversation_id` 的 Task 成功完成时，由终态事务写入恰好一条
> `role=assistant`、`content_type=markdown` 的最终消息；失败/取消不写最终消息。
> 无 Conversation 的历史/新任务不自动创建 Conversation。最终消息身份由 Task 派生，
> 重复终态提交/恢复不会追加第二条。

---

## 四、任务接口

### 4.1 创建任务

| 项目 | 内容 |
|---|---|
| HTTP Method | POST |
| Path | `/api/v1/tasks` |
| 认证要求 | 需要认证 |
| 幂等要求 | 支持幂等（通过 Idempotency-Key Header） |

**Request Headers**：

```
Idempotency-Key: 550e8400-e29b-41d4-a716-446655440000
```

**Request Schema**：

```json
{
  "objective": "分析销售数据并生成报告",
  "conversation_id": "550e8400-e29b-41d4-a716-446655440000",
  "attachment_ids": ["770e8400-e29b-41d4-a716-446655440002"],
  "config": {
    "max_tokens": 100000,
    "max_time_seconds": 1800
  }
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| objective | string | 是 | 任务目标描述，最大 16000 字符 |
| conversation_id | string | 否 | 关联会话 ID |
| attachment_ids | list | 否 | 附件 ID 列表；当前仅保存引用，附件实体与文件 API 尚未实现 |
| config | object | 否 | 执行配置；当前原样持久化，不覆盖服务端执行预算 |
| config.max_tokens | int | 否 | 当前仅保存，**不驱动**执行预算；真实预算由服务端 Settings 决定 |
| config.max_time_seconds | int | 否 | 当前仅保存，**不驱动**执行超时；真实超时由服务端 Settings 决定 |

> 当前执行预算与超时由服务端 `Settings` 冻结，客户端 `config` 不能提高或降低。
> 附件实体、文件上传/下载与 Artifact 存储尚未实现；`attachment_ids` 只写入 Task.config。

**准入与幂等语义（Batch 03-B-B）**：

- `Idempotency-Key` 的作用域为**同一用户**；不同用户使用相同 Key 互不影响。
- Pending（`status=pending`）与执行中（`running` + `waiting_approval`）是两套独立上限：
  同一用户 Pending 默认 10（`MAX_USER_PENDING_TASKS`），系统全局 Pending 默认 100
  （`MAX_GLOBAL_PENDING_TASKS`）；执行中用户上限仍默认 3（`MAX_USER_CONCURRENT`）。
- 业务容量拒绝优先级固定为：执行中上限 `42902` → 用户 Pending 上限 `42903` →
  全局 Pending 上限 `42904`。
- 合法幂等重放与幂等冲突判断先于上述容量判断：相同 Key 且规范化请求一致时返回既有
  Task（仍为 `201`），不新建 Task/Run/Message，不占用新容量，也不会因执行中或 Pending
  已满返回 429；相同 Key 对应不同请求返回 `409` / `40904`。
- 容量检查与 Task/首个 Run/可选 USER Message 写入在同一数据库事务内完成；全局准入使用
  PostgreSQL 事务级 advisory lock，锁等待超时返回 `503` / `50301`，不是容量 429。
  Batch 03-B-D 起，数据库连接池获取超时、语句/锁等待超时与连接不可用同样返回
  `503` / `50301`；准入整体业务预算默认 8 秒，超时后回滚未提交写入。
- A2 用户级限流在业务幂等与准入判断之前执行，因此 `429` / `42901` 仍可能先于上述业务
  错误返回。
- Pending 容量拒绝返回真实业务错误，不伪造限流额度头或 `Retry-After`。

**Response Schema**（201 Created）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": "880e8400-e29b-41d4-a716-446655440003",
    "objective": "分析销售数据并生成报告",
    "status": "pending",
    "created_at": "2026-11-25T10:00:00Z"
  }
}
```

**状态码**：

| 状态码 | 说明 |
|---|---|
| 201 | 创建成功（含合法幂等重放） |
| 400 | 参数无效 |
| 401 | 未认证 |
| 409 | 相同 Idempotency-Key 被用于不同请求 |
| 429 | 执行中并发、用户 Pending 或全局 Pending 超限，或 A2 限流 |
| 503 | 准入锁/数据库资源等待超时，或服务暂时不可用 |

**错误码**：
- 40904：Idempotency-Key 冲突（不同规范化请求）
- 42901：A2 用户级请求限流
- 42902：同一用户执行中任务数超限
- 42903：同一用户 Pending 任务数超限
- 42904：系统全局 Pending 任务数超限
- 50301：全局准入锁/数据库资源等待超时，或服务暂时不可用

### 4.2 获取任务列表

| 项目 | 内容 |
|---|---|
| HTTP Method | GET |
| Path | `/api/v1/tasks` |
| 认证要求 | 需要认证 |
| 幂等要求 | 幂等 |

**Request Parameters**：

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| status | string | 否 | 状态过滤 |
| page | int | 否 | 页码 |
| page_size | int | 否 | 每页数量 |

**Response Schema**（200 OK）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "items": [
      {
        "id": "880e8400-e29b-41d4-a716-446655440003",
        "objective": "分析销售数据并生成报告",
        "status": "completed",
        "total_tokens": 0,
        "created_at": "2026-11-25T10:00:00Z",
        "completed_at": "2026-11-25T10:05:00Z"
      }
    ],
    "total": 30,
    "page": 1,
    "page_size": 20,
    "total_pages": 2
  }
}
```

> `Task.total_tokens` 当前创建后不更新，通常保持 0；它**不是**真实任务级 Token 汇总。
> 真实模型用量读取选中 Run 的 `token_usage`。

### 4.3 获取任务详情

| 项目 | 内容 |
|---|---|
| HTTP Method | GET |
| Path | `/api/v1/tasks/{id}` |
| 认证要求 | 需要认证 |
| 幂等要求 | 幂等 |
| 权限要求 | 仅可访问自有任务 |

**Response Schema**（200 OK）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": "880e8400-e29b-41d4-a716-446655440003",
    "objective": "分析销售数据并生成报告",
    "status": "completed",
    "final_answer": "报告已生成...",
    "total_tokens": 0,
    "total_cost": null,
    "cost_status": "unknown",
    "created_at": "2026-11-25T10:00:00Z",
    "started_at": "2026-11-25T10:00:05Z",
    "completed_at": "2026-11-25T10:05:00Z"
  }
}
```

> 金额字段：`total_cost` 为 decimal 字符串（例如 `"0.123456"`）或 `null`，避免 JSON float 精度损失。`null` 必须结合 `cost_status` 解读；实际成本为 0 时返回 `"0.000000"` 且 `cost_status="actual"`，不得用 `null` 表示 0。
>
> `Task.total_tokens` 字段存在但当前不更新（通常为 0）；不要将其展示为任务全生命周期 Token。
> Run 级真实用量见 `GET /api/v1/runs/{id}` 的 `token_usage`。

### 4.4 取消任务

| 项目 | 内容 |
|---|---|
| HTTP Method | POST |
| Path | `/api/v1/tasks/{id}/cancel` |
| 认证要求 | 需要认证 |
| 幂等要求 | 幂等 |
| 权限要求 | 仅可取消自有任务 |

**Response Schema**（200 OK）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": "880e8400-e29b-41d4-a716-446655440003",
    "status": "cancelled"
  }
}
```

**状态码**：

| 状态码 | 说明 |
|---|---|
| 200 | 取消成功 |
| 401 | 未认证 |
| 404 | 任务不存在或不属于当前用户（跨用户统一 404） |
| 409 | 任务已结束，无法取消 |

**错误码**：
- 40902：任务状态不允许取消

---

## 五、执行接口

### 5.1 获取任务执行历史

| 项目 | 内容 |
|---|---|
| HTTP Method | GET |
| Path | `/api/v1/tasks/{id}/runs` |
| 认证要求 | 需要认证 |
| 幂等要求 | 幂等 |
| 权限要求 | 仅可访问自有任务 |

**Request Parameters**：

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| page | int | 否 | 页码，默认 1 |
| page_size | int | 否 | 每页数量，默认 20，最大 100 |

**Response Schema**（200 OK）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "items": [
      {
        "id": "990e8400-e29b-41d4-a716-446655440004",
        "run_number": 1,
        "status": "completed",
        "retry_count": 0,
        "replan_count": 1,
        "started_at": "2026-11-25T10:00:05Z",
        "completed_at": "2026-11-25T10:05:00Z"
      }
    ],
    "total": 1,
    "page": 1,
    "page_size": 20,
    "total_pages": 1
  }
}
```

排序：`run_number` 升序，相同值以 Run UUID 升序兜底。

### 5.2 获取执行详情

| 项目 | 内容 |
|---|---|
| HTTP Method | GET |
| Path | `/api/v1/runs/{id}` |
| 认证要求 | 需要认证 |
| 幂等要求 | 幂等 |
| 权限要求 | 仅可访问自有执行 |

**Response Schema**（200 OK）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": "990e8400-e29b-41d4-a716-446655440004",
    "task_id": "880e8400-e29b-41d4-a716-446655440003",
    "run_number": 1,
    "status": "completed",
    "retry_count": 0,
    "replan_count": 1,
    "token_usage": {
      "prompt_tokens": 3000,
      "completion_tokens": 2000,
      "total_tokens": 5000
    },
    "started_at": "2026-11-25T10:00:05Z",
    "completed_at": "2026-11-25T10:05:00Z"
  }
}
```

> `token_usage` 字段名沿用本契约（`prompt_tokens` / `completion_tokens` /
> `total_tokens`），内部映射自持久化 `input_tokens` / `output_tokens`。平台未上报
> Usage 时三个值均为 `null`，不得写成 0；只要存在未上报调用，累计计数即不完整，
> 三个值同样返回 `null`，不得把已知下界伪装成完整累计值。合法零 Token 返回 `0`。
> 没有任何模型调用时 `token_usage` 可为 `null`。不公开调用次数、预算事件或 attempt 计数。

### 5.3 获取执行事件（规划中，未实现）

> **当前不可调用。** 本接口仅为规划说明，服务端未注册 `/runs/{id}/events` 路由。
> 当前正式实时接口是 5.4 的 `GET /api/v1/runs/{run_id}/stream`。

| 项目 | 内容 |
|---|---|
| HTTP Method | GET |
| Path | `/api/v1/runs/{id}/events` |
| 认证要求 | 需要认证 |
| 幂等要求 | 幂等 |
| 权限要求 | 仅可访问自有执行 |

**Request Parameters**：

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| after_sequence | int | 否 | 获取此序号之后的事件 |
| limit | int | 否 | 返回数量限制 |

**Response Schema**（200 OK）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "items": [
      {
        "id": "aa0e8400-e29b-41d4-a716-446655440005",
        "event_type": "step_started",
        "event_source": "executor",
        "sequence_number": 5,
        "event_data": {"step_id": "step_1"},
        "created_at": "2026-11-25T10:01:00Z"
      }
    ],
    "total": 20
  }
}
```

### 5.4 SSE 实时事件流

| 项目 | 内容 |
|---|---|
| HTTP Method | GET |
| Path | `/api/v1/runs/{run_id}/stream` |
| 认证要求 | 需要认证 |
| 幂等要求 | 幂等 |
| 权限要求 | 仅可访问自有执行 |

**Request Headers**：

```
Accept: text/event-stream
Last-Event-ID: 10
```

**Response**：

```
Content-Type: text/event-stream
Cache-Control: no-cache
Connection: keep-alive

id: 1
event: task_started
data: {"task_id":"...","run_id":"...","started_at":"2026-11-25T10:00:00Z"}

id: 2
event: plan_created
data: {"plan_version":1,"step_count":2}

id: 3
event: step_started
data: {"step_id":"...","logical_id":"calculate","plan_version":1,"attempt_count":1,"name":"计算"}

id: 4
event: tool_call_started
data: {"tool_name":"calculator","logical_call_id":"calculate","attempt_number":1}

id: 5
event: tool_call_completed
data: {"tool_name":"calculator","logical_call_id":"calculate","attempt_number":1,"duration_ms":12,"result":{"expression":"(128 * 36) + 579","value":5187}}

id: 6
event: step_completed
data: {"step_id":"...","logical_id":"calculate","attempt_count":1,"name":"计算"}

id: 7
event: task_completed
data: {"final_answer":"...","usage":{"prompt_tokens":120,"completion_tokens":30,"total_tokens":150}}
```

> 示例中的 id 为便于阅读连续编号；实际公开流经过内部事件过滤，**id 允许出现缺口**。
> 客户端只按 `id` 单调递增去重，不得要求连续。

**SSE 事件类型**（以 `backend/app/schemas/event.py` 的公开字段模型为准）：

| 事件类型 | 说明 | 数据字段 |
|---|---|---|
| task_started | 任务开始 | task_id, run_id, started_at |
| plan_created | 计划创建 | plan_version, step_count |
| plan_updated | 计划更新 | plan_version, previous_version?, step_count |
| step_started | 步骤开始 | step_id, logical_id, plan_version?, attempt_count, name? |
| step_completed | 步骤完成 | step_id, logical_id, attempt_count, name? |
| step_failed | 步骤失败 | step_id, logical_id, attempt_count, name?, error_message? |
| tool_call_started | 工具调用开始 | tool_name, logical_call_id, attempt_number |
| tool_call_completed | 工具调用完成 | tool_name, logical_call_id, attempt_number, duration_ms?, result? |
| tool_call_failed | 工具调用失败 | tool_name, logical_call_id, attempt_number, error_type? |
| approval_requested | 审批请求 | approval_id, tool_name?, risk_level? |
| approval_approved | 审批通过 | approval_id |
| approval_rejected | 审批拒绝 | approval_id, reason? |
| task_completed | 任务完成 | final_answer, usage?（usage 含 prompt/completion/total） |
| task_failed | 任务失败 | error_type, error_message |
| task_cancelled | 任务取消 | reason |
| error | 流级错误 | error_type, message |

> 心跳不是事件：服务端发送 SSE 注释帧 `: heartbeat`，不携带 `id/event/data`，不消耗序号。
> `task_completed.final_answer` 是持久化的截断预览（最多 4000 字符）；完整回答必须读取
> 授权 Task 详情。当前生产 Tool Registry 没有 `requires_approval=True` 的工具，审批事件
> 只会在隔离 E2E 装配的 `test_approval_tool` 场景出现。

**断线重连**：

客户端重连时通过 `Last-Event-ID` Header 传递最后接收的事件 ID：

```
Last-Event-ID: 10
```

**重连流程（当前实现：PostgreSQL 事件轮询）**：

1. 客户端携带 `Last-Event-ID: <sequence_number>` 重连。
2. 服务端在发送响应头之前校验 Run 归属，并校验游标不超过 `execution_runs.last_event_sequence`。
3. `SSEStreamService` 从 PostgreSQL `task_events` 查询 `sequence_number > cursor`，按批次推送。
4. 公开投影白名单过滤内部事件；被过滤的数据库事件不会出现在流中，因此公开 id 允许跳号。
5. 客户端只按 id 单调递增去重；断线后从最后成功处理的 id 继续。
6. 终态事件发送并排空后关闭连接；REST 仍是终态与业务状态的权威来源。

> 当前实现不依赖进程内订阅、内存 Queue、Redis Pub/Sub 或跨实例广播。
> PostgreSQL 是唯一可靠事件来源；进程内 `SSEConnectionManager` 只管理每用户连接配额与停机协调。

**事件序号语义（2026-11-30 校准）**：
- `task_events.sequence_number` 为 **Run 级**单调递增序号（由 `execution_runs.last_event_sequence` 原子分配），数据库内连续且唯一。
- 公开 SSE 只包含 `PUBLIC_EVENT_TYPES` 白名单事件；内部事件被过滤，因此客户端看到的 **id 允许缺口**。
- 断线重连查询使用 `run_id = ? AND sequence_number > ?`；`Last-Event-ID` 是恢复游标，不是业务状态。
- 客户端按 id 单调递增去重，**不得要求连续**，也不得用 SSE 预览拼装完整业务实体。

**心跳机制**：
- 服务端发送 SSE 注释帧 `: heartbeat`，默认每 30 秒一次。
- 注释帧不携带 `id/event/data`，不消耗序号，不改变 `Last-Event-ID`。
- 客户端据此判断连接存活；心跳本身不推进业务游标。

**实现状态（2026-11-30 校准）**：

> 本节与当前代码一致；若上方历史契约文字与本节冲突，以本节为准。

- 已实现 `GET /api/v1/runs/{run_id}/stream`（仅 Run 级；不提供 Task 级 SSE）。
- 事件 `id` 为 `task_events.sequence_number`（Run 级、持久化、跨重启稳定）；历史重放使用 `run_id = ? AND sequence_number > ?`。
- 服务端从 PostgreSQL 轮询事件，**不依赖进程内通知、内存队列、Redis Pub/Sub 或跨实例广播**；数据库是唯一可靠事件来源。
- 公开事件采用显式白名单；`budget_initialized`、`llm_attempt_reserved`、`llm_attempt_confirmed`、`replan_started`、`verification_completed`、`run_resumed`、`step_skipped`、`tool_call_uncertain`、`assistant_message_created` 等内部事件不公开；未知事件默认不公开。公开载荷由专用字段模型重建，绝不直接序列化 `task_events.event_data`。
- 心跳采用 SSE 注释 `: heartbeat`；不携带 `id`/`event`/`data`，不消耗序号，不改变 `Last-Event-ID`。默认间隔 30 秒，可由 `TASKFORGE_SSE_HEARTBEAT_INTERVAL_SECONDS` 配置。
- 终态事件发送并排空后关闭连接；Access Token 到期在流内发送 `: token_expired` 后关闭，客户端刷新 Token 后携带 `Last-Event-ID` 重连；连接达到最长时限发送 `: connection_expired`；应用停机发送 `: server_shutdown` 并正常结束。
- `task_completed` 要求持久化的 `final_answer_preview` 非空且为字符串；缺失、空白或类型损坏按损坏公开终态处理：发送无 `id` 的 `event: error`（`error_type=event_projection_failed`）后受控关闭，绝不投影为空答案的成功终态。
- `task_failed.error_message` 只暴露按 `stage_outcome` 映射的稳定用户提示；原始 `failure_reason`（可能含异常/数据库/Provider 诊断）仅保存在数据库，不进入 SSE。
- CORS 允许 `Authorization` 与 `Last-Event-ID` 同时用于跨域预检；不存在的 `Last-Event-ID` 语义不变。
- 每用户最多 5 条并发 SSE 连接（HTTP 429 超出），进程全局默认最多 30 条（HTTP 503 /
  `50301` 超出）；最长连接 900 秒；SSE 连接与 Agent 执行 Semaphore 相互独立，不占用执行槽位。
  用户级与全局容量在 HTTP 200 前联合检查，拒绝不产生部分注册。
- 全局容量拒绝或服务停机返回 `503` / `50301`，客户端按既有限流/重连策略有界重连并以
  REST 对账；不得当作 Task 执行失败。SSE 每次数据库轮询使用短 Session，空闲与心跳不
  长期占用数据库连接。
- 终态 `task_completed` 的 `final_answer` 来自同一终态事务持久化的截断预览（最多 4000 字符）；完整回答由授权 Task 接口读取。
- 当前生产 Tool Registry 只有 `calculator` 与 `get_current_time`，均不需要审批；`approval_requested/approved/rejected` 只会出现在隔离 E2E 装配的 `test_approval_tool` 场景。

### 5.5 获取执行步骤

| 项目 | 内容 |
|---|---|
| HTTP Method | GET |
| Path | `/api/v1/runs/{id}/steps` |
| 认证要求 | 需要认证 |
| 幂等要求 | 幂等 |
| 权限要求 | 仅可访问自有执行 |

**Request Parameters**：

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| plan_version | int | 否 | 计划版本过滤，最小 1 |
| page | int | 否 | 页码，默认 1 |
| page_size | int | 否 | 每页数量，默认 20，最大 100 |

**Response Schema**（200 OK）：分页信封，`items` 为执行步骤：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "items": [
      {
        "id": "aa0e8400-e29b-41d4-a716-446655440005",
        "logical_id": "step-1",
        "plan_version": 1,
        "step_index": 0,
        "step_type": "tool",
        "name": "计算",
        "description": "执行计算",
        "status": "completed",
        "attempt_count": 1,
        "error_message": null,
        "started_at": "2026-11-25T10:00:05Z",
        "completed_at": "2026-11-25T10:01:00Z"
      }
    ],
    "total": 1,
    "page": 1,
    "page_size": 20,
    "total_pages": 1
  }
}
```

排序：`plan_version`、`step_index` 升序，相同值以 Step UUID 升序兜底。不返回
`input_data`、`output_data`、`depends_on` 等内部计划数据。

### 5.6 获取工具调用

| 项目 | 内容 |
|---|---|
| HTTP Method | GET |
| Path | `/api/v1/runs/{id}/tool-calls` |
| 认证要求 | 需要认证 |
| 幂等要求 | 幂等 |
| 权限要求 | 仅可访问自有执行 |

**Request Parameters**：`page`、`page_size`（默认 20，最大 100）。

**Response Schema**（200 OK）：分页信封，`items` 字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| id | UUID | ToolCall ID |
| tool_name | string | 工具名称 |
| tool_version | string/null | 工具版本 |
| logical_call_id | string | 逻辑调用 ID |
| status | string | pending/running/completed/failed/timeout/uncertain |
| risk_level | string | low/medium/high/critical |
| requires_approval | bool | 是否需要审批 |
| retry_count | int | 已重试次数 |
| input | object | 仅工具白名单参数 |
| started_at | datetime/null | 开始时间 |
| completed_at | datetime/null | 完成时间 |

不返回 `request_hash`、幂等键、lease/fence、模型 Tool Call ID 或原始参数。

### 5.7 获取工具执行结果

| 项目 | 内容 |
|---|---|
| HTTP Method | GET |
| Path | `/api/v1/runs/{id}/tool-results` |
| 认证要求 | 需要认证 |
| 幂等要求 | 幂等 |
| 权限要求 | 仅可访问自有执行 |

**Request Parameters**：

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| tool_call_id | UUID | 否 | 仅查询该 Run 下的指定调用 |
| page | int | 否 | 页码，默认 1 |
| page_size | int | 否 | 每页数量，默认 20，最大 100 |

**Response Schema**（200 OK）：分页信封，`items` 字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| id | UUID | ToolResult ID |
| tool_call_id | UUID | 对应 ToolCall |
| attempt_number | int | 物理尝试序号，从 1 开始 |
| outcome | string | succeeded/failed/uncertain |
| output | object/null | 工具白名单成功输出 |
| error_type | string/null | 受控错误类型 |
| error_message | string/null | 截断后的受控错误信息 |
| execution_time_ms | int/null | 执行耗时 |
| created_at | datetime | 创建时间 |

不返回 `raw_response`；`uncertain` 与 `failed` 必须保持区分。跨 Run 的
`tool_call_id`、跨用户 Run 均返回 404。

---

## 六、审批接口

### 6.1 获取待审批列表

| 项目 | 内容 |
|---|---|
| HTTP Method | GET |
| Path | `/api/v1/approvals` |
| 认证要求 | 需要认证 |
| 幂等要求 | 幂等 |

**Request Parameters**：

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| status | string | 否 | 状态过滤：pending/approved/rejected/expired，默认 pending |
| page | int | 否 | 页码，默认 1 |
| page_size | int | 否 | 每页数量，默认 20，最大 100 |

**Response Schema**（200 OK）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "items": [
      {
        "id": "bb0e8400-e29b-41d4-a716-446655440006",
        "task_id": "880e8400-e29b-41d4-a716-446655440003",
        "title": "执行计算",
        "description": "需要审批的计算",
        "risk_level": "medium",
        "request_data": {
          "tool_name": "example_approval_tool",
          "logical_call_id": "approval-step",
          "risk_level": "medium",
          "parameters": {"value": "example"}
        },
        "status": "pending",
        "expires_at": "2026-11-25T10:30:00Z",
        "created_at": "2026-11-25T10:00:00Z"
      }
    ],
    "total": 5,
    "page": 1,
    "page_size": 20,
    "total_pages": 1
  }
}
```

> 仅返回当前用户自有审批；跨用户记录不出现在列表。`request_data` 采用最小披露：
> 仅包含工具名、逻辑调用 ID、风险等级与已知工具的白名单参数，不返回
> `request_hash`、幂等键、租约/fencing 或完整内部参数。
>
> 示例仅说明审批字段，不代表生产工具。当前生产 Tool Registry 只有 `calculator` 与
> `get_current_time`，二者均为 low risk、`requires_approval=False`；审批链路只在隔离
> E2E 装配的 `test_approval_tool` 中验证。

### 6.2 批准审批

| 项目 | 内容 |
|---|---|
| HTTP Method | POST |
| Path | `/api/v1/approvals/{id}/approve` |
| 认证要求 | 需要认证 |
| 幂等要求 | 幂等 |
| 权限要求 | 仅可审批自有任务 |

**Request Schema**：

```json
{
  "reason": "代码安全，同意执行"
}
```

**Response Schema**（200 OK）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": "bb0e8400-e29b-41d4-a716-446655440006",
    "status": "approved",
    "decided_at": "2026-11-25T10:05:00Z"
  }
}
```

**状态码**：

| 状态码 | 说明 |
|---|---|
| 200 | 批准成功 |
| 401 | 未认证 |
| 404 | 审批不存在或不属于当前用户 |
| 409 | 审批已处理、已取消或已过期 |

### 6.3 拒绝审批

| 项目 | 内容 |
|---|---|
| HTTP Method | POST |
| Path | `/api/v1/approvals/{id}/reject` |
| 认证要求 | 需要认证 |
| 幂等要求 | 幂等 |
| 权限要求 | 仅可审批自有任务 |

**Request Schema**：

```json
{
  "reason": "代码存在风险，拒绝执行"
}
```

**Response Schema**（200 OK）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": "bb0e8400-e29b-41d4-a716-446655440006",
    "status": "rejected",
    "decided_at": "2026-11-25T10:05:00Z"
  }
}
```

**状态码**：同 6.2（200/401/404/409）。

### 6.4 获取审批详情

| 项目 | 内容 |
|---|---|
| HTTP Method | GET |
| Path | `/api/v1/approvals/{id}` |
| 认证要求 | 需要认证 |
| 幂等要求 | 幂等 |
| 权限要求 | 仅可访问自有审批 |

**Response Schema**（200 OK）：在 6.1 列表字段基础上增加：

| 字段 | 类型 | 说明 |
|---|---|---|
| decided_at | datetime/null | 决策时间；pending 为 null |
| decision_reason | string/null | 决策原因（已截断） |

跨用户/不存在返回 404；`request_data` 仍采用最小披露白名单。

---

## 七、文件接口（规划中，未实现）

> **当前不可调用。** 服务端未注册 `/api/v1/files`、`/api/v1/artifacts/{id}` 或
> `/api/v1/artifacts/{id}/download`。本节仅保留未来文件/Artifact 能力的设计说明；
> 当前 `TaskCreate.attachment_ids` 只写入 `Task.config`，不产生附件实体。

### 7.1 上传文件

| 项目 | 内容 |
|---|---|
| HTTP Method | POST |
| Path | `/api/v1/files` |
| 认证要求 | 需要认证 |
| 幂等要求 | 非幂等 |
| Content-Type | multipart/form-data |

**Request**：

```
POST /api/v1/files
Content-Type: multipart/form-data

file: <binary>
```

**Response Schema**（201 Created）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": "cc0e8400-e29b-41d4-a716-446655440007",
    "filename": "data.csv",
    "file_size": 10240,
    "mime_type": "text/csv",
    "created_at": "2026-11-25T10:00:00Z"
  }
}
```

**状态码**：

| 状态码 | 说明 |
|---|---|
| 201 | 上传成功 |
| 400 | 文件无效 |
| 401 | 未认证 |
| 413 | 文件过大 |

**错误码**：
- 41301：文件超过大小限制

### 7.2 获取文件信息

| 项目 | 内容 |
|---|---|
| HTTP Method | GET |
| Path | `/api/v1/artifacts/{id}` |
| 认证要求 | 需要认证 |
| 幂等要求 | 幂等 |
| 权限要求 | 仅可访问自有文件 |

**Response Schema**（200 OK）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": "cc0e8400-e29b-41d4-a716-446655440007",
    "filename": "data.csv",
    "file_size": 10240,
    "mime_type": "text/csv",
    "artifact_type": "upload",
    "download_count": 0,
    "created_at": "2026-11-25T10:00:00Z"
  }
}
```

### 7.3 下载文件

| 项目 | 内容 |
|---|---|
| HTTP Method | GET |
| Path | `/api/v1/artifacts/{id}/download` |
| 认证要求 | 需要认证 |
| 幂等要求 | 幂等 |
| 权限要求 | 仅可下载自有文件 |

**Response**：

```
HTTP/1.1 200 OK
Content-Type: text/csv
Content-Disposition: attachment; filename="data.csv"
Content-Length: 10240

<binary content>
```

**状态码**：

| 状态码 | 说明 |
|---|---|
| 200 | 下载成功 |
| 401 | 未认证 |
| 403 | 无权访问 |
| 404 | 文件不存在 |

---

## 八、接口汇总

### 8.1 当前正式接口

| 模块 | Method | Path | 认证 | 说明 |
|---|---|---|---|---|
| 认证 | POST | /api/v1/auth/register | 否 | 用户注册 |
| 认证 | POST | /api/v1/auth/login | 否 | 用户登录 |
| 认证 | POST | /api/v1/auth/refresh | 否 | 刷新 Token |
| 认证 | POST | /api/v1/auth/logout | 是 | 用户登出 |
| 会话 | GET | /api/v1/conversations | 是 | 会话列表 |
| 会话 | POST | /api/v1/conversations | 是 | 创建会话 |
| 会话 | GET | /api/v1/conversations/{id} | 是 | 会话详情 |
| 会话 | GET | /api/v1/conversations/{id}/messages | 是 | 会话消息 |
| 任务 | POST | /api/v1/tasks | 是 | 创建任务 |
| 任务 | GET | /api/v1/tasks | 是 | 任务列表 |
| 任务 | GET | /api/v1/tasks/{id} | 是 | 任务详情 |
| 任务 | POST | /api/v1/tasks/{id}/cancel | 是 | 取消任务 |
| 执行 | GET | /api/v1/tasks/{id}/runs | 是 | 执行历史 |
| 执行 | GET | /api/v1/runs/{id} | 是 | 执行详情 |
| 执行 | GET | /api/v1/runs/{id}/steps | 是 | 执行步骤 |
| 执行 | GET | /api/v1/runs/{id}/tool-calls | 是 | 工具调用 |
| 执行 | GET | /api/v1/runs/{id}/tool-results | 是 | 工具结果 |
| 执行 | GET | /api/v1/runs/{run_id}/stream | 是 | SSE 实时事件流 |
| 审批 | GET | /api/v1/approvals | 是 | 待审批列表 |
| 审批 | GET | /api/v1/approvals/{id} | 是 | 审批详情 |
| 审批 | POST | /api/v1/approvals/{id}/approve | 是 | 批准审批 |
| 审批 | POST | /api/v1/approvals/{id}/reject | 是 | 拒绝审批 |

### 8.2 规划中接口（未实现，当前不可调用）

| 模块 | Method | Path | 状态 | 说明 |
|---|---|---|---|---|
| 执行 | GET | /api/v1/runs/{id}/events | 规划中 | 非 SSE 事件查询；当前不存在 |
| 文件 | POST | /api/v1/files | 规划中 | 文件上传；当前不存在 |
| 文件 | GET | /api/v1/artifacts/{id} | 规划中 | 文件信息；当前不存在 |
| 文件 | GET | /api/v1/artifacts/{id}/download | 规划中 | 文件下载；当前不存在 |

---

## 九、附录

### 9.1 Rate Limiting

Batch 03-B-A2 起使用应用内异步限流服务 + Redis Lua，不使用 slowapi 同步 Redis 存储。旧 `app/core/ratelimit.py` 模块已移除，`app.ratelimit` 包是唯一限流实现。认证端点先执行 IP 限流，认证后执行用户级限流；专用业务策略替代普通用户策略，不会同时消耗普通额度。

| 接口类型 | 策略 | 配额 | 维度 | Redis 故障 |
|---|---|---|---|---|
| Login | Fixed Window | 5 次/分钟 | IP | Fail-Closed |
| Register | Fixed Window | 5 次/分钟 | IP | Fail-Closed |
| Refresh | Fixed Window | 30 次/分钟 | IP | Fail-Closed |
| 普通 IP 粗限流 | Fixed Window | 300 次/分钟 | IP | Fail-Open |
| Task Create | Sliding Window Counter | 10 次/分钟 | 用户 | Fail-Closed |
| Conversation Create | Sliding Window Counter | 10 次/分钟 | 用户 | Fail-Closed |
| Approval Decision | Sliding Window Counter | 30 次/分钟 | 用户 | Fail-Closed |
| Run Query | Sliding Window Counter | 120 次/分钟 | 用户 | Fail-Open |
| SSE Connect | Fixed Window | 10 次/分钟 | 用户 | Fail-Open |
| 其他已认证 API | Sliding Window Counter | 60 次/分钟 | 用户 | Fail-Open |

- Task Cancel、Logout 使用普通用户策略，Redis 故障时 Fail-Open，认证/权限/状态机仍正常执行。
- SSE 并发连接仍为每用户 5 条；建立频率与并发连接是两个独立限制。
- 健康检查不接入限流 Redis；CORS 合法预检不消耗业务配额。
- 限流拒绝：`429` / `42901`，返回真实计算的 `Retry-After`（向上取整且至少 1 秒），并返回 `X-RateLimit-Limit`、`X-RateLimit-Remaining`、`X-RateLimit-Reset`。
- Fail-Closed 的 Redis 故障：`503` / `50301`，不得返回伪造的 429。
- Fail-Open 只跳过限流计数，不绕过认证、权限、任务状态机或其他资源保护；此时不伪造 Redis 剩余额度响应头。
- IP 使用 ASGI `scope["client"]`，规范化 IPv4/IPv6/IPv4-mapped IPv6；不无条件信任 `X-Forwarded-For`。无有效 client 时使用固定降级身份。
- 计数器 key 不包含 JWT、Refresh Token、密码、请求体或原始用户标识；用户/IP 使用稳定哈希。
- Fixed Window 允许窗口交界突发；Sliding Window Counter 是近似计数器，不是精确滑动窗口日志。
- Redis 不可用时不会回退到本地内存计数器；本地计数器不能表述为分布式配额。
- production 不允许关闭 `RATE_LIMIT_ENABLED`；启动安全校验 fail-closed。development/test 可显式关闭。

> 文件上传限流与文件接口一样属于规划能力，当前没有可调用端点。

### 9.2 请求大小限制

Batch 03-B-A1 起，服务在 FastAPI 读取请求体之前执行纯 ASGI 请求体保护。默认限制如下（均可通过 `BODY_LIMIT_*` 配置覆盖）：

| 请求类型 | 方法与路径 | 请求体上限 |
|---|---|---|
| 认证 | `POST /api/v1/auth/register`、`/login`、`/refresh`、`/logout` | 16 KiB |
| 任务创建 | `POST /api/v1/tasks`（含尾斜杠） | 1 MiB |
| 会话创建 | `POST /api/v1/conversations`（含尾斜杠） | 8 KiB |
| 审批决策 | `POST /api/v1/approvals/{id}/approve`、`/reject` | 8 KiB |
| 其他请求与未知路由 | 任意方法 | 64 KiB |

`TaskCreate.config` 另有独立的结构约束（HTTP 请求体上限不能替代这些约束）：

| 约束 | 上限 |
|---|---|
| 序列化后 UTF-8 大小 | 64 KiB |
| 嵌套深度 | 8 |
| 节点总数 | 1000 |
| 单个对象键数量 | 200 |
| 单个数组元素数量 | 100 |
| 单个字符串长度 | 16384 字符 |
| 数字 | 仅有限值，拒绝 NaN 与 Infinity |

> 64 KiB 限制针对客户端提交的 `config` 字段。`attachment_ids` 在请求校验后合并进持久化配置，且当前不限制数量，因此最终持久化的配置对象不保证一定不超过 64 KiB。

**行为**：

- `Content-Length` 明确超限时在读取请求体前直接返回 `413` / `41301`。
- 分块传输（`Transfer-Encoding: chunked`）按实际读取字节数累计，超限同样返回 `413` / `41301`。
- 请求体读取超时为：空闲 10 秒、总计 60 秒；超时返回 `408` / `40001`。
- 重复或非法 `Content-Length`、同时出现 `Transfer-Encoding` 与 `Content-Length`、非 `chunked` 的传输编码、非 `identity` 的 `Content-Encoding` 返回 `400` / `40001`。当前不支持 gzip/br/deflate 等请求体压缩。
- 深层嵌套 JSON 与非法 UTF-8 JSON 返回 `400` / `40001`，不会变成 `500`。
- 请求体保护不缓冲、不拼接请求体，不改变 SSE 等流式响应；GET/HEAD/OPTIONS 无请求体的读取不受影响。
- 若服务通过 `root_path` 部署，限额按 Starlette Router 的实际路由路径匹配，`root_path` 前缀不会改变端点限额；非法或不匹配的字符串前缀不会被剥离。
- production 环境不允许设置 `BODY_LIMIT_ENABLED=false`，启动安全校验会 fail-closed；development/test 可显式关闭。
- 请求体限制是容量保护，不是请求频率限流；频率限流见 9.1。
- 对不读取请求体的 GET、未知路由和 CORS 预检，服务端只能可靠执行 `Content-Length` 声明检查；实际分块字节仅在业务路由读取请求体时累计。当前没有反向代理/网关层的完整 wire 级保护。

| 类型 | 限制 |
|---|---|
| 请求体 | 按上表按接口区分 |
| 文件上传（规划中，未实现） | 50MB |
| 消息内容 | 32000 字符 |
| 任务描述 | 16000 字符 |

### 9.3 参考文档

- REQUIREMENTS.md - 产品需求规格
- ARCHITECTURE.md - 系统架构设计
- DATABASE.md - 数据库设计
- AGENT_DESIGN.md - Agent 详细设计
- SECURITY.md - 安全设计
- DEVELOPMENT.md - 开发规范
- DECISIONS.md - 架构决策记录
