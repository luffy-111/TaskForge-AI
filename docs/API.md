# TaskForge AI API 接口规范文档

| 项目 | 内容 |
|---|---|
| 文档版本 | v1.4.0 |
| 文档状态 | 正式基线（经架构审查修订） |
| 编制日期 | 2026-11-25 |
| 修订记录 | v1.4.0：Batch 04-A 增加 Run 步骤/工具查询、Approval 详情、最终 assistant Message 语义；token_usage 未知或部分缺失均为 null；审批跨用户 404。v1.3.0：Phase 02 Batch 01 校准——40904 幂等冲突、40901 会话上限、before/page 规则、成本未知语义（total_cost 可空 + cost_status）。v1.2.0：Run 级事件序号。v1.1.0：架构审查修复。 |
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
| 40401 | 资源不存在 |
| 40901 | 资源已存在（如邮箱已注册、会话数量超限） |
| 40902 | 任务状态不允许该操作 |
| 40904 | 幂等键已用于不同的规范化请求 |
| 42201 | 参数校验失败 |
| 42901 | 请求过于频繁 |
| 50001 | 服务器内部错误 |
| 50301 | 服务暂时不可用 |
| 50302 | 模型 Provider 未配置/不可用（Phase 02 起） |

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
| 409 | 邮箱已注册 |
| 422 | 参数校验失败 |

**错误码**：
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
| attachment_ids | list | 否 | 附件 ID 列表 |
| config | object | 否 | 执行配置 |
| config.max_tokens | int | 否 | 最大 Token 预算 |
| config.max_time_seconds | int | 否 | 最大执行时间 |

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
| 201 | 创建成功 |
| 400 | 参数无效 |
| 401 | 未认证 |
| 409 | 相同 Idempotency-Key 被用于不同请求 |
| 429 | 并发任务超限 |

**错误码**：
- 40904：Idempotency-Key 冲突（不同规范化请求）
- 42902：并发任务数超限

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
        "total_tokens": 5000,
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
    "total_tokens": 5000,
    "total_cost": null,
    "cost_status": "unknown",
    "created_at": "2026-11-25T10:00:00Z",
    "started_at": "2026-11-25T10:00:05Z",
    "completed_at": "2026-11-25T10:05:00Z"
  }
}
```

> 金额字段：`total_cost` 为 decimal 字符串（例如 `"0.123456"`）或 `null`，避免 JSON float 精度损失。`null` 必须结合 `cost_status` 解读；实际成本为 0 时返回 `"0.000000"` 且 `cost_status="actual"`，不得用 `null` 表示 0。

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
| 403 | 无权操作 |
| 404 | 任务不存在 |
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

### 5.3 获取执行事件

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
| Path | `/api/v1/runs/{id}/stream` |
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
data: {"task_id": "...", "timestamp": "2026-11-25T10:00:00Z"}

id: 2
event: step_started
data: {"step_id": "step_1", "name": "读取数据"}

id: 3
event: step_completed
data: {"step_id": "step_1", "result": {...}}

id: 4
event: task_completed
data: {"final_answer": "..."}
```

**SSE 事件类型**：

| 事件类型 | 说明 | 数据格式 |
|---|---|---|
| task_started | 任务开始 | {task_id, timestamp} |
| task_completed | 任务完成 | {final_answer, artifacts} |
| task_failed | 任务失败 | {error_message} |
| task_cancelled | 任务取消 | {reason} |
| step_started | 步骤开始 | {step_id, name} |
| step_completed | 步骤完成 | {step_id, result} |
| step_failed | 步骤失败 | {step_id, error} |
| tool_call_started | 工具调用开始 | {tool_name, params} |
| tool_call_completed | 工具调用完成 | {tool_name, result} |
| approval_requested | 审批请求 | {approval_id, tool_name, risk_level} |
| approval_approved | 审批通过 | {approval_id} |
| approval_rejected | 审批拒绝 | {approval_id, reason} |
| plan_created | 计划创建 | {plan} |
| plan_updated | 计划更新 | {plan} |
| error | 错误发生 | {error_type, message} |
| heartbeat | 心跳 | {timestamp} |

**断线重连**：

客户端重连时通过 `Last-Event-ID` Header 传递最后接收的事件 ID：

```
Last-Event-ID: 10
```

**重连流程（P1-013 修复：先订阅、再补历史、后切实时，消除丢失窗口）**：

```
1. 先建立实时订阅（Queue），此后产生的新事件全部入队
2. 按 Last-Event-ID 查询历史事件并推送（sequence_number > last_event_id）
3. 切换到实时队列继续推送；与历史事件重复的按 sequence_number 去重
4. 客户端以事件 ID 去重作为最后防线
```

若采用"先查历史、再建订阅"的顺序，两步之间产生的新事件会既不在历史结果中、也未被订阅捕获，导致丢失，故禁止该顺序。

```python
async def stream_events(
    run_id: str,
    last_event_id: int | None,
) -> AsyncIterator[ServerSentEvent]:
    # 1. 先建立订阅，新事件即刻入队
    queue = await sse_manager.subscribe(run_id)
    delivered = set()

    try:
        # 2. 补推历史事件（Run 级序号 > last_event_id）
        if last_event_id is not None:
            missed = await get_events_after(run_id, last_event_id)
            for event in missed:
                delivered.add(event.sequence_number)
                yield to_sse(event)

        # 3. 切换到实时队列，按序号去重
        while True:
            event = await queue.get()
            if event.sequence_number in delivered:
                continue
            delivered.add(event.sequence_number)
            yield to_sse(event)
    finally:
        await sse_manager.unsubscribe(run_id, queue)
```

**事件序号语义（v1.2.0）**：
- `task_events.sequence_number` 为 **Run 级**单调递增序号（由 `execution_runs.last_event_sequence` 原子分配），同一 Run 内连续且唯一。
- Run 级 SSE（`/runs/{id}/stream`）推送该 Run 的事件，事件 ID 使用 Run 级序号，序号连续。
- 断线重连查询使用 `run_id = ? AND sequence_number > ?`。
- 客户端仍应以"序号递增 + 事件 ID 去重"保证顺序与幂等。

**心跳机制**：
- 每 30 秒发送一次心跳事件
- 保持连接活跃
- 客户端可据此检测连接状态

**实现状态（Phase 02 Batch 04-B，2026-11-29）**：

> 本节仅记录实现状态，不修改上方冻结契约。

- 已实现 `GET /api/v1/runs/{id}/stream`（仅 Run 级；不提供 Task 级 SSE）。
- 事件 `id` 为 `task_events.sequence_number`（Run 级、持久化、跨重启稳定）；历史重放使用 `run_id = ? AND sequence_number > ?`，不依赖任何进程内通知或内存队列。
- 公开事件采用显式白名单；`budget_initialized`、`llm_attempt_reserved`、`llm_attempt_confirmed`、`replan_started`、`verification_completed`、`run_resumed`、`step_skipped`、`tool_call_uncertain`、`assistant_message_created` 等内部事件不公开；未知事件默认不公开。公开载荷由专用字段模型重建，绝不直接序列化 `task_events.event_data`。
- 心跳采用 SSE 注释 `: heartbeat`（PHASE_02_DESIGN 18.4 明确允许 `: heartbeat` 或 `event: heartbeat`）；不携带 `id`/`event`/`data`，不消耗序号，不改变 `Last-Event-ID`。默认间隔 30 秒，可由 `TASKFORGE_SSE_HEARTBEAT_INTERVAL_SECONDS` 配置。
- 终态事件发送并排空后关闭连接；Access Token 到期在流内发送 `: token_expired` 后关闭，客户端刷新 Token 后携带 `Last-Event-ID` 重连；应用停机时生成器立即被唤醒，在不超过一个 `TASKFORGE_SSE_POLL_INTERVAL_SECONDS` 的有界宽限内发送 `: server_shutdown` 并正常结束；若发送被阻塞，则由响应 watchdog 有界终止。
- `task_completed` 要求持久化的 `final_answer_preview` 非空且为字符串；缺失、空白或类型损坏按损坏公开终态处理：发送无 `id` 的 `event: error`（`error_type=event_projection_failed`）后受控关闭，绝不投影为空答案的成功终态。
- `task_failed.error_message` 只暴露按 `stage_outcome` 映射的稳定用户提示；原始 `failure_reason`（可能含异常/数据库/Provider 诊断）仅保存在数据库，不进入 SSE。
- CORS 允许 `Authorization` 与 `Last-Event-ID` 同时用于跨域预检，其他未声明请求头仍被拒绝；不存在的 `Last-Event-ID` 语义不变。
- 每用户最多 5 条并发 SSE 连接（HTTP 429 超出）；SSE 连接与 Agent 执行 Semaphore 相互独立，不占用执行槽位。
- 不提供跨实例实时广播；数据库为唯一可靠事件来源，单实例进程内通知仅用于缩短等待时间。
- 终态 `task_completed` 的 `final_answer` 来自同一终态事务持久化的截断预览（最多 4000 字符）；完整回答由授权 Task/Message 接口读取。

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
          "tool_name": "calculator",
          "logical_call_id": "approval-step",
          "risk_level": "medium",
          "parameters": {"expression": "2+2"}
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

## 七、文件接口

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
| 执行 | GET | /api/v1/runs/{id}/events | 是 | 执行事件 |
| 执行 | GET | /api/v1/runs/{id}/steps | 是 | 执行步骤 |
| 执行 | GET | /api/v1/runs/{id}/tool-calls | 是 | 工具调用 |
| 执行 | GET | /api/v1/runs/{id}/tool-results | 是 | 工具结果 |
| 执行 | GET | /api/v1/runs/{id}/stream | 是 | SSE 事件流 |
| 审批 | GET | /api/v1/approvals | 是 | 待审批列表 |
| 审批 | GET | /api/v1/approvals/{id} | 是 | 审批详情 |
| 审批 | POST | /api/v1/approvals/{id}/approve | 是 | 批准审批 |
| 审批 | POST | /api/v1/approvals/{id}/reject | 是 | 拒绝审批 |
| 文件 | POST | /api/v1/files | 是 | 上传文件 |
| 文件 | GET | /api/v1/artifacts/{id} | 是 | 文件信息 |
| 文件 | GET | /api/v1/artifacts/{id}/download | 是 | 下载文件 |

---

## 九、附录

### 9.1 Rate Limiting

| 接口类型 | 限制 |
|---|---|
| 认证接口 | 5 次/分钟/IP |
| 常规 API | 60 次/分钟/用户 |
| 文件上传 | 10 次/分钟/用户 |
| SSE 连接 | 5 个并发连接/用户 |

### 9.2 请求大小限制

| 类型 | 限制 |
|---|---|
| 请求体 | 1MB |
| 文件上传 | 50MB |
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
