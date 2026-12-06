# Phase 03-C — 账号生命周期与数据治理设计

**阶段**：Stage 02 / Batch C-0  
**状态**：**DESIGN_COMPLETE — READY_FOR_OWNER_APPROVAL**  
**日期**：2026-12-06  
**基线**：`main` / `cdb86a4936b860202de1a1bc790d45a5753415ff`  
**范围**：C-A 账号状态、C-B Token/Session、C-C 禁用任务治理、C-D 删除与保留、C-E 维护机制  
**性质**：架构候选设计，不实施生产代码

> 本文是候选设计，不是已冻结规范。所有策略、保留期限、API 与 Schema 提案均需负责人批准；不得将本文中的“建议”表述为既有契约。

---

## A. Git 基线与正式契约依据

### A.1 基线

| 项目 | 值 |
|---|---|
| Branch | `main` |
| HEAD | `cdb86a4936b860202de1a1bc790d45a5753415ff` |
| 工作区 | Clean |
| 暂存区 | Empty |
| 本轮代码/迁移/依赖变更 | 无 |
| 本轮 Git 写操作 | 无 |

### A.2 正式依据

| 文档 | 可依据内容 | 限制 |
|---|---|---|
| `docs/REQUIREMENTS.md:90-101` | FR-001：注册、登录、Access 15 分钟、Refresh 7 天、轮换、哈希存储、失败 5 次锁定 15 分钟 | 没有禁用、注销、保留执行的操作级需求 |
| `docs/SECURITY.md:82-216` | Refresh 轮换宽限、盗用撤销、`token_version`、登出、过期清理 | 部分描述尚未实现，不能当作已交付事实 |
| `docs/SECURITY.md:998-1003` | 禁用账号不参与新 Pending Claim；历史任务保留；历史 Pending 计入容量 | Batch 03-B-C 的实现说明，不是完整账号生命周期契约 |
| `docs/DATABASE.md:106-126` | 软删除、级联、数据保留表 | 设计目标；当前无执行机制 |
| `docs/API.md:127-307` | 注册/登录/刷新/登出契约 | 无禁用、删除、密码修改、强制下线 API |
| `docs/DECISIONS.md:419-476` | ADR-008：JWT + Refresh、轮换、撤销 | 冻结认证架构 |
| `docs/DECISIONS.md:853-855` | 前端 Token 只存内存，不实现 HttpOnly Cookie | 冻结前端 Token 存储边界 |

### A.3 已确认的实际版本/接口

```text
langgraph                         1.2.24
langgraph-checkpoint              4.3.2
langgraph-checkpoint-postgres     3.2.1
psycopg                           3.3.9
sqlalchemy                        2.0.58
```

当前 Checkpoint 官方接口已确认：

- `AsyncPostgresSaver.adelete_thread(thread_id: str) -> None`
- `AsyncPostgresSaver.aprune(thread_ids: Sequence[str], *, strategy: str = "keep_latest") -> None`
- `AsyncPostgresSaver.adelete_for_runs(run_ids: Sequence[str]) -> None`，但其文档警告 DeltaChannel 状态可能被破坏；本设计优先使用按 thread 的官方删除。

**不得直接对 Checkpoint 内部表执行不受控 SQL 删除。**

---

## B. Phase 03-C 正式候选范围

### B.1 候选批次

| 批次 | 候选目标 |
|---|---|
| **C-A** | 账号状态机、状态变更 CLI、原子账号级会话撤销、审计 |
| **C-B** | Refresh-only logout、Session Family、密码修改/强制下线、Refresh Session 清理、前端认证错误分级 |
| **C-C** | 禁用账号的安全任务取消、容量释放、Runtime/Recovery/Approval 协调 |
| **C-D** | Conversation/Task 软删除、幂等保护、数据保留执行、SSE 历史过期、Checkpoint 安全清理 |
| **C-E** | 独立维护 CLI、外部调度边界、Dry Run/Apply、可观测性与故障恢复 |

### B.2 明确不纳入

- RBAC、公开管理员 HTTP API、管理员角色模型。
- 邮件找回密码、短信、MFA。
- 用户自助注销、自动硬删除账号。
- Celery、MQ、独立 Worker、多实例调度。
- 对已关闭 Phase 03-A / 03-B 实现的无关重构。
- 实际数据删除、真实 Redis/Qwen/业务数据库操作（本轮仅设计）。

---

## C. 账号状态转换矩阵

### C.1 状态语义

| 状态 | 语义 | 时间性 | 认证/任务效果 |
|---|---|---|---|
| `active` | 正常账号 | 持续 | 可登录、刷新、访问、创建任务 |
| `locked` | 临时登录锁定 | `locked_until` 到期或成功登录解除 | 默认仅阻止新登录；若选择“锁定即暂停会话”，需负责人明确 |
| `disabled` | 永久禁用（直到显式启用） | 无自动到期 | 拒绝 REST/SSE/刷新；会话被撤销；活动任务由 C-C 取消 |
| `deleted_at` | 软删除/注销墓碑 | 终端，设计上不自动恢复 | 所有访问拒绝；未来若恢复必须单独决策 |

**区分**：

- `locked` 是自动的、可恢复的登录保护，不等同于永久禁用。
- `disabled` 是管理员/维护操作产生的账号状态，必须与 token_version、Refresh Session、任务治理联动。
- `deleted_at` 是数据生命周期墓碑；本轮**不提供自助注销或自动硬删除**，仅保留未来扩展语义。

### C.2 允许的转换

| 当前 | 动作 | 执行者 | 结果 | token_version | Refresh Session | 任务 |
|---|---|---|---|---|---|---|
| active | 登录失败达阈值 | 自动 | locked | 不变 | 默认不撤销（除非锁定策略选择会话暂停） | 既有任务按现状 |
| locked | 锁定到期/登录成功 | 自动 | active | 不变 | 不变 | Pending 仍可调度（既有语义，P3） |
| active/locked | `disable-user` | 受信任 CLI | disabled | +1 | 全部撤销 | 创建取消 job，C-C 处理 |
| disabled | `enable-user` | 受信任 CLI | active | +1（确保旧 Access 不复活） | 不恢复 | 不恢复已取消任务；新任务可创建 |
| active/disabled | `revoke-user-sessions` | 受信任 CLI | 状态不变 | +1 | 全部撤销 | 不变 |
| active | 修改密码 | 已认证用户 | active | +1 | 全部撤销 | 既有任务继续/按 C-C 策略 |
| active/disabled | 强制下线 | 受信任 CLI | 状态不变 | +1 | 全部撤销 | 不变 |
| 任意非 deleted | 账号软删除（未来） | 管理员，另行批准 | `deleted_at` 设置 | +1 | 全部撤销 | 另行策略 |
| deleted_at | 任何普通操作 | — | 拒绝 | — | — | — |

### C.3 幂等语义

| 操作 | 幂等定义 |
|---|---|
| `disable-user` | 已经 disabled：返回 unchanged，不重复递增版本、不重复撤销；已 deleted：拒绝 |
| `enable-user` | 已经 active：返回 unchanged；disabled → active 递增一次版本；已 deleted：拒绝 |
| `revoke-user-sessions` | 每次调用都确保所有未撤销 Session 被撤销；重复调用不报错；版本递增语义需固定为“每次有效请求递增”或“仅在存在活动 Session 时递增”，由负责人决定 |
| `password-change` | 旧密码错误则无副作用；成功则原子更新哈希、撤销全部 Session、递增版本 |
| `cancel-user-work` job | 同一用户/动作只允许一个未完成 job；已取消任务再次处理为 no-op |

### C.4 状态变更审计

新增账号级审计表 `account_audit_events`，不要复用 `task_events`：

```text
id UUID PK
user_id UUID FK users
actor_type TEXT          -- cli / self / system
actor_id TEXT            -- CLI operator id 或 user id；不得存 Token
action TEXT              -- disable/enable/revoke_sessions/password_change/cancel_work
old_status TEXT
new_status TEXT
token_version_before INT
token_version_after INT
revoked_session_count INT
reason TEXT NULL
created_at TIMESTAMPTZ
```

不记录密码、Refresh Token 明文、JWT、IP 之外的敏感内容；IP/UA 如需要应单独按安全策略保存。

---

## D. Token / Session 生命周期及并发轮换设计

### D.1 当前基础

- Access Token 15 分钟，`sub/iat/exp/jti/type/tv`。
- Refresh Token 随机 opaque，SHA-256 哈希存储，7 天。
- 当前轮换使用 RefreshSession 行锁和 10 秒宽限。
- 当前登出要求有效 Access Token，这是 P1 缺陷。
- 当前没有 Session Family；旧 Refresh Token 轮换后，Logout 无法撤销后继会话。

### D.2 Refresh-only Logout 契约

**新契约**：

```text
POST /api/v1/auth/logout
Body: { "refresh_token": "..." }
认证要求: 不需要 Access Token
成功: 200 { code: 0, data: null }（有效、已撤销、已过期、不存在均返回同样的成功信封）
```

安全设计：

1. 只接受 Refresh Token；不通过过期 Access Token 恢复普通 API 访问权限。
2. Refresh Token 哈希后查找 Session Family；只撤销该 Family，不扩大到全部设备。
3. 有效 Token：撤销 Family 内所有未撤销 Session；返回 200。
4. 已撤销/已过期/不存在 Token：返回同样的 200，不返回 `revoked: true/false` 等可区分信号；限流仍生效。
5. 不信任客户端 user_id；只信任 token hash。
6. 前端在 Access Token 缺失/过期时仍调用 logout；网络失败不得显示“服务端已撤销成功”，应显示“本地已退出，服务端撤销未确认”。
7. 端点使用 A2 现有刷新/认证 IP 限流；不得新增无界重试。
8. 单设备登出只撤销当前 Family；全部设备由独立的 `revoke-user-sessions`/强制下线执行。

### D.3 Session Family

新增 `refresh_sessions.family_id`：

- 登录创建新 Family（`family_id = 新 UUID`）。
- 每次轮换创建的新 Session 继承旧 Session 的 `family_id`。
- Logout 查找 Token 对应 Session，撤销整个 Family 的所有未撤销行。
- 已轮换旧 Token 也能撤销其后继，解决“只撤销旧行”的问题。
- 现有历史行迁移时 `family_id = id`；迁移前已形成的轮换链无法自动重建，兼容边界必须文档化。
- Family 只用于会话链，不是用户级全部会话。

### D.4 并发与锁

统一锁序（详见 E）：

1. 读取 Refresh Token 对应 Session 的 `user_id`（不加锁）。
2. `SELECT users ... FOR UPDATE`。
3. `SELECT refresh_sessions ... FOR UPDATE`，复检 Token Hash、Family、状态、过期。
4. 校验账号状态。
5. 轮换/撤销/写审计。
6. Commit。

这样与账号状态变更（User → RefreshSession）一致，避免反向锁序。

### D.5 密码修改与强制下线

**密码修改（候选）**：

```text
POST /api/v1/auth/password
认证: 需要有效 Access Token
Body: { old_password, new_password }
```

事务内：

1. 锁 User。
2. 校验旧密码；失败返回统一错误，不泄露。
3. 更新 Argon2 哈希。
4. 撤销全部 Refresh Session。
5. 递增 token_version。
6. 写账号审计。
7. Commit。

**强制下线（候选 CLI）**：

```text
maintenance account revoke-user-sessions --user-id ... --actor ... --reason ...
```

不新增管理员 HTTP API/RBAC。CLI 使用受信任数据库凭据。

### D.6 Refresh Session 清理

候选规则：

- 文档目标：过期后 7 天清理。
- 只处理 `expires_at < now_utc - 7 days`。
- 不删除未过期 Session。
- 不删除活动 Family 的当前未过期 Session。
- 轮换链中旧行在过期+7 天后可清理；盗用检测依赖的宽限窗口已远早于该时间。
- 默认 Dry Run；实际 Apply 需负责人批准。
- 删除或标记策略由负责人决定；若保留审计，采用软标记并有独立归档，不得把“标记”称为“清理”。

### D.7 滑动有效期、绝对期限、每用户上限

当前每次轮换都重新计算 `expires_at = now + 7 days`，属于滑动有效期。设计分析：

| 选项 | 优点 | 代价 |
|---|---|---|
| 保持滑动 7 天 | 与现有行为兼容 | 活跃会话可无限延续；无绝对终止 |
| 增加 Family `absolute_expires_at` | 强制重新登录 | 需要 Migration；用户体验变化 |
| 每用户 Session/Family 上限 | 控制爆炸半径 | 需要决定超限策略（拒绝登录/淘汰最旧/提示） |

**本轮不冻结数值**；若采用，需负责人给出上限/绝对期限及超限 UX。

### D.8 前端认证错误分级

| 情况 | 行为 |
|---|---|
| 401/403 确定性认证失败（401/40103、40302） | 清除内存 Token，显示会话失效/账号禁用，停止受保护请求 |
| 429 限流 | 保留 Token，显示可重试/稍后；不谎报登出 |
| 503 服务不可用 | 保留 Token，显示服务暂不可用；按有界退避重试 |
| 网络失败/超时 | 保留 Token；显示连接失败；不得伪造服务端撤销 |
| Logout 网络失败 | 本地可清除，但必须提示“服务端撤销未确认”，不能显示完全成功 |
| 403 账号锁定 | 作为认证/账号状态错误处理，不得静默保留“已登录”UI |

受保护资源仍 fail-closed：无法确认会话时不得继续显示私有数据。

---

## E. 统一事务和锁顺序矩阵

### E.1 全局锁序

建议统一为：

```text
Account lifecycle:     User -> RefreshSession -> Audit/Job
Refresh rotation:      User -> RefreshSession
Logout:                RefreshSession (family rows) [不取 User 锁]
Task creation:         Global admission advisory -> User -> Task/Run
Dispatcher/Recovery:   User -> Run
Task cancellation:     Task -> Run -> ToolCall -> Approval
Approval decision:     Task -> Run -> ToolCall -> Approval
Approval expiry:       Run -> Approval
Conversation delete:   User -> Conversation -> active Task check
Task delete:           User -> Task
```

**禁止**在持有 Task/Run/Tool/Approval 锁时反向获取 User 锁，或持有 RefreshSession 锁时等待 User 锁。

### E.2 操作矩阵

| 操作 | 事务内 | 事务外/异步 |
|---|---|---|
| disable-user | User 锁；状态；撤销 Session；token_version；审计；取消 job | 执行 C-C 任务取消；不得持有 User 锁等待模型/工具 |
| enable-user | User 锁；状态；token_version；审计 | 不恢复 Session；不恢复任务 |
| revoke-user-sessions | User 锁；撤销 Session；token_version；审计 | 无 |
| password-change | User 锁；验旧密码；更新哈希；撤销 Session；token_version；审计 | 无 |
| refresh rotation | User 锁；RefreshSession 锁；轮换 | 无外部 I/O |
| logout | RefreshSession 锁；撤销 Family | 无 |
| task cancel | Task/Run/ToolCall/Approval 锁；终态写入 | coordinator.cancel_local；不等待外部副作用 |
| account cancel job | 每个 Task 短事务 | 批间释放锁；可重试 |
| delete conversation/task | User 锁；资源锁；活动状态检查；软删除 | 无 |
| retention cleanup | 每批短事务/官方 Checkpoint 接口 | 批间释放；Dry Run |

### E.3 “立即失效”的边界

1. **事务提交后的新请求**：认证读取新状态/新 `token_version`，立即拒绝。
2. **已通过认证、尚未提交的在途请求**：
   - 任务创建/调度在 User 行锁下复检禁用状态；
   - 已进入 Runtime 的在途模型/工具调用不会被数据库锁强行中断；
   - 取消 job 尽力协作式停止，不承诺已发生外部副作用的回滚。
3. **已有 SSE**：在 `sse_access_recheck_seconds` 内关闭；不是实时推送撤销；不伪造终态。
4. **Finalization 竞争**：若终态已真实提交，取消 job 不重写为 cancelled；若业务要求“禁用绝不产生 completed”，必须增加用户状态检查并调整锁序，属于负责人决策。

### E.4 死锁结论

- Account lifecycle 不获取 Task/Approval 锁；任务取消由独立 job 执行。
- Refresh rotation 与 disable 使用相同的 User → RefreshSession 顺序。
- Task cancellation 与 Approval decision 使用相同的 Task → Run → ToolCall → Approval 顺序。
- 不新增“持有 Task 锁后获取 User 锁”的路径。
- 任何新路径必须通过锁序测试和高并发集成测试，不能只靠代码审查。

---

## F. 禁用用户任务取消及恢复方案

### F.1 策略

候选：**安全取消**，不是无限冻结。

- Pending：取消 Task/Run，释放 Pending 容量。
- Running：协作式取消；不伪造终态；运行中的工具结果标记 uncertain。
- Waiting Approval：取消 Task/Run；关联 pending Approval 置为 rejected，并写事件。
- Lease：沿用 owner/generation fencing；取消后执行侧迟到写入被 fence 拒绝。
- 已完成 Tool Result：保留，不删除。
- 外部副作用：不假设可回滚；只记录 uncertain/实际结果。
- SSE：既有周期复核关闭流并释放配额。
- 重新启用：不自动恢复已取消任务。

### F.2 两阶段设计

**阶段 1：原子账号事务**

同一事务：

1. `SELECT users ... FOR UPDATE`。
2. 状态转换（disable/enable/revoke）。
3. `UPDATE refresh_sessions SET revoked_at=UTC WHERE user_id=... AND revoked_at IS NULL`。
4. `token_version` 递增（按动作）。
5. 写 `account_audit_events`。
6. 若为 disable，插入唯一的 `account_lifecycle_jobs`（action=`cancel_active_tasks`，status=pending）。
7. Commit。

此事务不获取 Task/Run/Tool/Approval 锁，不等待模型或工具。

**阶段 2：可恢复任务调和**

- CLI 或现有 Recovery 的维护扩展以有界批次处理 job。
- 每个 Task 使用短事务调用既有 `TaskService.cancel` 语义：
  - Task 状态 pending/running/waiting_approval → cancelled；
  - Run 活动行 → cancelled；
  - pending ToolCall → failed，running ToolCall → uncertain；
  - pending Approval → rejected；
  - 写 run events；
  - 本地 coordinator 取消信号在提交后发出。
- Job 状态：pending → running → completed/failed；可重试；`FOR UPDATE SKIP LOCKED`（单实例仍安全）。
- 崩溃后：job 仍 pending/running；下一次 CLI/Recovery 调和继续；任务取消幂等。
- 不通过过滤 Pending COUNT 掩盖容量；取消后的 Task/Run 真实离开 pending。

### F.3 并发场景

| 场景 | 设计结果 |
|---|---|
| 禁用 vs 新任务创建 | 创建事务在 User 锁下复检 disabled；禁用先提交则拒绝，创建先提交则 job 取消新任务 |
| 禁用 vs Pending Claim | Claim 在 User 锁下复检；禁用先提交则不可领取；Claim 先成功则 job 取消 Run |
| 禁用 vs Tool Call | 不能中断已在执行的外部调用；标记 uncertain；保留实际结果；不谎报回滚 |
| 禁用 vs Finalization | 真实终态可能先提交；job 不重写 terminal；若要禁用绝对优先，需额外状态门禁（K 决策） |
| 禁用 vs Approval Decision | 在途决策可能提交；job 随后取消；已批准但未执行的工具不再执行（Run 被取消） |
| 禁用 vs Recovery Takeover | Recovery 接管 running/waiting 不检查用户状态；job 取消后 fence/status 阻止继续；需验证接管竞争 |
| 禁用提交后、取消前崩溃 | job 持久化；恢复扫描或 CLI 继续；不依赖进程内内存 |

### F.4 禁止事项

- 不持有数据库事务锁等待模型/工具结束。
- 不承诺外部工具副作用即时回滚或 exactly-once。
- 不把 Running 直接改写为 completed/failed 伪造终态。
- 不删除历史 Task/Run；只做取消和状态记录。
- 不修改 Pending COUNT 查询来“隐藏”未取消任务。

---

## G. 删除与数据保留策略矩阵

### G.1 删除 API

| 资源 | 候选 API | 行为 |
|---|---|---|
| Conversation | `DELETE /api/v1/conversations/{id}` | 仅本人；有活动 Task 时 409/40902；软删除 `deleted_at`；重复删除 204；列表/详情不可见；消息保留但不可通过已删除会话读取 |
| Task | `DELETE /api/v1/tasks/{id}` | 仅本人；活动状态拒绝 409/40902；软删除；终态保留 Run/Event/Tool 证据；重复删除 204 |
| 账号 | 不提供自助注销/自动硬删除 | 未来单独批准；本轮只设计 `deleted_at` 语义 |
| 消息 | 不单独提供 DELETE | 随会话软删除隐藏；硬删除能力不提供 |

**活动 Task**：`pending/running/waiting_approval` 不允许删除；不得隐式强制终止 Runtime。

### G.2 幂等

- 已软删除 Task 保留原唯一约束 `(user_id, idempotency_key)`。
- 同 Key 同 fingerprint 重放：返回明确的 `40905 TASK_DELETED`（候选）或负责人指定的终态错误；不得创建新 Task。
- 同 Key 不同 fingerprint：仍返回 `40904`。
- 不返回已删除 Task 的正文；不返回其他用户数据。
- 本轮不引入独立 Idempotency Tombstone 表；硬删除必须另行设计。

### G.3 保留矩阵

| 对象 | 时间起点 | 候选截止 | 资格/依赖 |
|---|---|---|---|
| Refresh Session | `expires_at` | 过期后 7 天 | 未过期不删；活动 Family 当前 Session 保护；轮换证据到期后可清理 |
| Task Events | 终态 `completed_at` | 终态后 90 天 | 仅 terminal Task/Run；活动/可恢复 Run 禁止；保留/更新 `event_history_floor` |
| Tool Logs | 终态 `completed_at` | 终态后 90 天 | 仅 terminal Run；Approval 仍引用 ToolCall 时保留必要关联记录，不能破坏 FK |
| Checkpoint | 终态 `completed_at` | 终态后 30 天 | 仅 terminal、无 lease、不可恢复 Run；官方 `adelete_thread`；活动 Run 禁止 |
| Approval | 创建/决定时间 | 默认保留审计 | 过期只改状态；不自动删除；如未来清理需单独审计决策 |
| Task/Run 核心记录 | 创建 | 保留 | 审计与幂等依据；不自动删除 |
| 附件/本地文件 | 未实现 | 未定义 | `attachment_ids` 仅为字符串引用；未来单独设计 |

### G.4 删除顺序与 FK

候选硬删除顺序（仅在另行批准硬删除后）：

```text
approvals? (审计优先保留)
  -> tool_results
  -> tool_calls
  -> execution_steps
  -> task_events
  -> execution_runs
  -> tasks / conversations
  -> users
```

- 当前 `approvals` 对 `tool_calls` 的 FK 没有 `ondelete`：不能先删 ToolCall；优先保留 Approval 关联记录，实际可清理范围会小于 90 天目标，必须如实报告。
- Checkpoint 无业务 FK：硬删除 Task/Run 前必须先按官方接口删除或建立 thread manifest；本轮不提供硬删除。
- 会话软删除不级联删除消息；若未来硬删除，messages CASCADE、tasks `conversation_id` SET NULL，必须另批决策。

### G.5 SSE 历史过期协议

问题：清理终态 Run 的 events 后，客户端可能带 `Last-Event-ID` 指向已清理区间；现有轮询在 `last_event_sequence > scan` 但无行时会持续等待。

设计：

1. `execution_runs` 增加 `event_history_floor INTEGER NOT NULL DEFAULT 0`（最小仍可读取的序号；无事件时可为最后序号+1）。
2. 清理事件时，在同一短事务内更新 floor，先更新 floor 再删除，或使用可重复的清理事务，保证不会出现“游标大于 floor 但无事件”的无限循环。
3. `RunAccess`/SSE 初始投影包含 floor。
4. `Last-Event-ID < floor` 时：
   - 返回显式 `event: history_expired`（或 SSE 注释帧 `: history_expired`），携带 `floor`；
   - 关闭流；
   - 前端收到后停止 SSE，使用 REST 读取 Task/Run/Tool 权威状态；
   - 不伪造 terminal event。
5. 活动 Run 永不清理 events；只有 terminal 且超过保留期的 Run 可清理。
6. 前端 `runStream` 识别 `history_expired`，清空事件缓存并按 REST 重新同步，禁止无限重连。

### G.6 Checkpoint 清理

**版本事实**：`langgraph-checkpoint-postgres 3.2.1`；`adelete_thread` 删除 thread 的所有 checkpoints/writes；`aprune(..., strategy="delete")` 也可按 thread 删除。`adelete_for_runs` 存在 DeltaChannel 警告，不作为首选。

设计：

- 只通过维护 CLI 的受信任 `AsyncPostgresSaver` 实例调用官方 `adelete_thread(thread_id)`；不通过执行侧 `FencedAsyncPostgresSaver`，不暴露 `_raw_saver` 到 app.state。
- 资格：Run 终态、`completed_at < cutoff`、无 lease、无 pending/running 状态、thread_id 非空。
- 以 `execution_runs` 为 thread manifest；不扫描未知 Checkpoint 内部表。
- 删除成功后写 `checkpoint_deleted_at`（候选列或独立 cleanup ledger）；失败可重试，删除操作需验证幂等。
- 业务数据库提交与 Checkpoint 删除不可能同一事务：先校验、后删除、再标记；崩溃后重试；不得删除活动/可恢复 Run。
- 现有硬删除 Task 路径不存在；若未来引入，必须先设计 thread manifest/先删 Checkpoint，避免孤儿。

---

## H. SSE 历史过期协议（汇总）

见 G.5。核心不变量：

- PostgreSQL `task_events` 仍是唯一事件来源；
- 活动 Run 不清理；
- 终态 Run 可清理，但必须有 floor；
- 游标低于 floor 返回显式过期信号；
- REST 是最终状态权威；
- 不伪造终态事件，不用 SSE 计算 Token；
- 前端停止无限重连，显示历史已过期并提供 REST 刷新。

---

## I. Checkpoint 安全清理方案（汇总）

见 G.6。核心约束：

1. 使用 `adelete_thread` 官方接口。
2. 仅 terminal、超过截止、无 lease 的 Run。
3. 以 `execution_runs.thread_id` 为清单。
4. 不直接删除 Checkpoint 表。
5. 失败/崩溃可重试；先验证后删除，再标记。
6. 不清理活动或可恢复 Run。
7. 现有无硬删除 Task 路径，孤儿风险先以“不产生孤儿”为约束；未来硬删除另行设计。

---

## J. 维护 CLI 与调度设计

### J.1 命令

```text
maintenance account disable-user --user-id ... --actor ... --reason ...
maintenance account enable-user  --user-id ... --actor ... --reason ...
maintenance account revoke-user-sessions --user-id ... --actor ...
maintenance account cancel-user-work --user-id ... --actor ...
maintenance jobs run [--apply]
maintenance retention refresh-sessions [--apply]
maintenance retention events [--apply]
maintenance retention tool-logs [--apply]
maintenance retention checkpoints [--apply]
maintenance approvals expire [--apply]
```

### J.2 通用参数

- `--dry-run` 默认；必须显式 `--apply` 才写入/删除。
- `--batch-size`、`--max-batches`、`--timeout`、`--sleep`。
- `--cutoff` UTC；默认由策略计算。
- `--json` 结构化统计；`--actor`、`--reason`。
- 退出码：0 成功；2 部分失败；3 锁竞争/超时；4 配置错误。
- Dry Run 输出将影响的行数/ID 范围/跳过原因，不输出 Token 或正文。

### J.3 事务/锁/恢复

- 每条批次独立 Session，不跨模型/工具调用持锁。
- 任务取消使用短事务；批间释放。
- Job 领取使用数据库锁；单实例可用 `pg_try_advisory_lock` 防重入，但不能宣称跨进程全局并发控制。
- 失败记录到 job/cleanup ledger，可重试；不无限重试。
- 所有截止时间使用 UTC 数据库时钟/`clock_timestamp()`，不依赖应用本地时间。
- 生产调度由部署阶段外部定时器调用 CLI；本轮不新增调度器/Celery/MQ。

### J.4 Approval 过期

- 认证/审批决策路径继续做懒过期判断，不依赖扫描及时性。
- 查询层应避免把逻辑已过期但仍为 `pending` 的行当作可操作项（候选：过滤/投影 expired）。
- 维护 CLI/Recovery 只负责持久化 `expired` 状态与事件；不破坏现有 Run→Approval 锁序。
- 是否常驻扫描独立于 Runtime，属于负责人决策。

---

## K. Schema / Migration 变更提案

### K.1 必须或高概率需要

| 变更 | 目的 | 兼容性 |
|---|---|---|
| `refresh_sessions.family_id UUID` | Session Family 撤销 | 新增列；历史行回填为 `id`；索引 `(user_id, family_id, revoked_at)` |
| `account_audit_events` | 账号状态/撤销审计 | 新表，无破坏 |
| `account_lifecycle_jobs` | 禁用后任务取消的可恢复性 | 新表；partial unique 防重复 pending job |
| `execution_runs.event_history_floor INT NOT NULL DEFAULT 0` | SSE 历史过期协议 | 新列默认 0，兼容旧客户端 |
| `tool_calls.created_at`/`execution_runs.completed_at` 索引 | 清理查询 | 新索引；需评估写入成本 |
| `execution_runs.checkpoint_deleted_at` 或 cleanup ledger | Checkpoint 清理幂等 | 新列/新表；无破坏 |

### K.2 可选，需负责人批准

- `refresh_sessions.absolute_expires_at`（绝对会话期限）。
- `refresh_sessions.revoked_reason`（审计）。
- 每用户 Refresh Session/Family 上限（配置或表字段）。

### K.3 迁移策略

1. 新增 nullable `family_id`。
2. 回填 `family_id = id`（历史行各自成 Family）。
3. 设置 NOT NULL；创建索引。
4. 新表先创建；不修改现有业务数据。
5. `event_history_floor` 默认 0。
6. 所有 Migration 必须可回滚/可前滚；上线前在隔离 PostgreSQL 验证。
7. 不删除 Checkpoint 表，不手写 Checkpoint 结构。

---

## L. API 与错误码变更提案

| 变更 | 提案 | 说明 |
|---|---|---|
| Logout | 取消 Access Token 依赖，接受 Refresh Token | 过期/缺失 Access 不再阻止撤销 |
| Logout 响应 | 统一 200（有效/无效/过期均不泄露状态） | 防枚举；A2 限流 |
| Password | `POST /auth/password`，校验旧密码 | 需要负责人批准范围 |
| Conversation delete | `DELETE /conversations/{id}`，204 | 软删除；活动 Task 409/40902 |
| Task delete | `DELETE /tasks/{id}`，204 | 软删除；活动状态 409/40902 |
| Deleted task replay | `40905 TASK_DELETED`（候选） | 不返回已删除任务；不新建 |
| Disabled account | `40302 ACCOUNT_DISABLED`（候选） | 前端显式处理；或继续 40103（需决策） |
| SSE history | `event: history_expired` + floor | 前端停止重连，REST 回退 |
| 现有错误 | 保留 40101-40106、40901-40904、42901-42904、50301 | 不改变既有语义 |

**Schema/API 变更均未实施。**

---

## M. C-A 至 C-E 实施计划及验收门禁

| 批次 | 实施内容 | 测试 | 退出条件 |
|---|---|---|---|
| **C-A** | 状态机、CLI disable/enable/revoke、审计表、User→Session 原子事务、Task admission 状态复检 | 单元状态矩阵；真实 PG 锁/并发；CLI 幂等；审计断言 | 重复操作幂等；禁用/启用/撤销后新请求按契约；无锁死；无直接 DB 依赖 |
| **C-B** | Refresh-only logout、Family Migration、密码修改、强制下线、Refresh 清理、前端错误分级 | 单元/真实 PG：剩余/过期/不存在/已轮换 Token；并发 logout/refresh；前端 Vitest | 单设备撤销只影响 Family；过期 Access 仍可登出；网络失败不谎报；清理限批 |
| **C-C** | 禁用 job、系统取消、Pending/Running/Waiting/Approval/Lease/SSE 协调、Recovery 兼容 | 真实 PG + FakeProvider Runtime；崩溃后 job 恢复；finalization/approval/claim 并发 | 取消不伪造终态；容量真实释放；外部副作用标 uncertain；重启后 job 可续 |
| **C-D** | Conversation/Task 软删除、幂等 40905、保留任务、SSE floor、Checkpoint CLI | 删除并发/级联/幂等；SSE 旧游标；Checkpoint 模拟删除；Dry Run | 活动资源拒绝删除；已删除不可见；旧 Key 不新建；无 SSE 无限循环；Checkpoint 不手删 |
| **C-E** | 维护 CLI、Job runner、Dry Run/Apply、批处理、锁/超时、指标、部署文档 | CLI 单元/集成；锁竞争；失败/重试；Dry Run；备份恢复演练 | 默认 Dry Run；Apply 明确；限批、幂等、可中止；无生产数据误删 |

依赖：

```text
C-0 决策
  -> C-A
      -> C-B
      -> C-C
  -> C-D
      -> C-E
```

C-B/C-C 可在 C-A 完成后并行；C-E 依赖 C-B/C-D 的可观测接口。

### M.1 候选代码/文件范围

| 批次 | 候选生产文件（均为未来实施清单，当前不存在或未修改） |
|---|---|
| C-A | `backend/app/services/account_lifecycle.py`（新）；`backend/app/models/account_audit.py`、`account_lifecycle_job.py`（新）；`backend/app/cli/maintenance.py`（新）；`backend/app/repositories/user.py`、`refresh_session.py`；`backend/app/core/admission.py`；`backend/app/api/deps.py` 错误映射；对应 Alembic Migration |
| C-B | `backend/app/api/auth.py`；`backend/app/services/auth.py`；`backend/app/schemas/auth.py`；`backend/app/models/refresh_session.py`；`backend/app/repositories/refresh_session.py`；`backend/app/services/account_lifecycle.py`；前端 `stores/auth.ts`、`api/auth.ts`、`api/client.ts`；`family_id` Migration |
| C-C | `backend/app/services/account_work_cancellation.py`（新）；`backend/app/agent/recovery.py`；`backend/app/agent/coordinator.py`；`backend/app/services/task.py`；`backend/app/repositories/task.py`、`execution_run.py`；`backend/app/services/approval.py` |
| C-D | `backend/app/services/conversation.py`、`task.py`；`backend/app/api/conversations.py`、`tasks.py`；相关 repositories；`backend/app/services/event_query.py`、`sse.py`；`backend/app/agent/checkpoint.py`；`backend/app/models/execution_run.py`；删除/保留相关 Migration |
| C-E | `backend/app/maintenance/`（新：runner、DRY RUN、统计、锁、retention 策略）；`backend/app/cli/maintenance.py`；`backend/app/core/config.py` 的维护配置；部署文档；不新增独立 Worker/MQ |

### M.2 测试矩阵

| 层级 | 候选测试 |
|---|---|
| 单元 | 状态机转换/幂等；Token Family 生成与撤销；清理资格/UTC 截止；SSE floor 判定；错误码映射 |
| 真实隔离 PostgreSQL | User/RefreshSession 锁序与并发；disable/refresh/logout/approval/claim 竞争；软删除并发；幂等 40905；cleanup 批处理/FK 顺序 |
| Runtime/FakeProvider | 禁用 Running/Waiting、Tool uncertain、Approval reject、Finalization 竞争、Recovery 接管、job 崩溃恢复 |
| Checkpoint | 隔离真实 PostgreSQL + 官方 `adelete_thread`；活动/终态/重复删除/Dry Run/失败重试；不直接 SQL |
| 前端 | Vitest：401/403/429/503/网络错误分级、Refresh-only logout、history_expired；Playwright：登录/会话过期/登出/历史过期 |
| 回归 | 现有全量后端、容量 L1/L2/L3、幂等、fencing、连接池、SSE/REST 权威同步、A2 真实 Redis opt-in（不混入普通门禁） |

### M.3 每个批次的退出条件

- **C-A**：状态转换、CLI、审计和锁序测试通过；无直接 DB 依赖；重复操作幂等。
- **C-B**：过期/缺失 Access 的 Logout 可撤销 Family；Refresh 清理不误删活动 Session；前端不谎报服务端撤销。
- **C-C**：禁用后活动任务按选择策略取消；容量真实释放；崩溃后 job 可恢复；不伪造终态。
- **C-D**：活动资源拒绝删除；已删除不可见；旧幂等键不新建；SSE 旧游标有明确过期协议；Checkpoint 只用官方接口。
- **C-E**：CLI 默认 Dry Run；Apply 显式；限批/幂等/可中止；失败可观测；无生产数据误删。

---

## N. 风险分级及未纳入范围

### N.1 风险分级

- **P0**：当前无；若直接实现事件/Checkpoint 清理而没有 floor/官方接口，可能升级为数据破坏风险。
- **P1**：过期 Access 无法登出；账号级撤销/禁用/删除操作缺失。
- **P2**：禁用任务容量、Refresh/事件/工具/Checkpoint 无保留执行、无删除 API、幂等/FK 清理冲突、Approval 过期依赖 Runtime、SSE 历史协议、前端瞬时错误处理。
- **P3**：锁定语义边界、审计/指标不足、JWT 硬化、邮箱规范化、Session metadata、文档漂移、附件未实现。

### N.2 未纳入

- RBAC/公开管理员 API。
- 自助注销、账号自动硬删除。
- 邮件/短信/MFA。
- 多实例调度、Celery/MQ/独立 Worker。
- 生产数据清理执行、真实 Qwen/Redis 操作。
- 与本设计无关的 Phase 03-A/B 重构。

### N.3 不能承诺的事项

- 不承诺已发生的外部工具副作用可回滚。
- 不承诺禁用后所有在途请求立即停止；只承诺新请求与可恢复调和。
- 不承诺 Checkpoint 删除与业务数据强一致（跨存储边界）；只保证可重试/可观测。
- 不承诺 90 天工具日志目标在 Approval FK 仍存在时完全达成；必须报告实际可清理范围。

---

## O. 仍需负责人批准的决策

1. `disabled` 是“阻止新任务”还是“停止并取消所有活动任务”（本设计倾向安全取消，但需冻结）。
2. 禁用/删除是否必须撤销全部会话并递增 token_version；重新启用是否允许旧会话恢复（本设计建议不恢复）。
3. Logout 是否改为 Refresh-only；是否允许过期 Access Token 只做签名/Subject 验证。
4. 是否引入 Session Family；是否为历史轮换链做仅向前兼容（family=id）。
5. 是否增加绝对会话期限、每用户 Session/Family 上限；数值与超限 UX。
6. 密码修改/强制下线是否纳入 C-B；管理员操作是否只允许维护 CLI。
7. 禁用后 Finalization 已真实完成时，是否保留 completed（本设计倾向保留，不重写真实终态）。
8. Conversation/Task 软删除的活动资源策略、恢复窗口、删除后幂等键错误码。
9. 是否允许删除 Approval 关联的 ToolCall；若不允许，接受 90 天目标覆盖不足。
10. Checkpoint 清理的调度责任：维护 CLI、Recovery 扩展或外部定时器。
11. SSE 历史过期协议的具体帧格式/前端文案；终态事件是否保留。
12. 独立错误码 `40302`/`40905` 的最终编号与前端处理。
13. Approval 过期是否独立于 Runtime 常驻扫描，查询层如何投影逻辑过期。
14. 是否需要账号审计表之外的 IP/UA/操作者身份保留；PII 保留期限。

---

**最终状态：DESIGN_COMPLETE — READY_FOR_OWNER_APPROVAL**

本文件仅设计报告；未修改生产代码、Migration、依赖或 Git 状态，未连接真实数据库/Redis/Qwen，未执行任何数据清理。
---

## Owner Decisions（2026-12-06 冻结）

以下决策为负责人对 C-A 的正式授权，覆盖前文 O 节中的候选项；前文候选分析保留为历史记录，不因本节而删除或改写。未列入本节的 C-B/C-C/C-D/C-E 事项仍保持“未批准/待后续批次”状态。

1. **管理员入口**：只提供受信任的维护 CLI，不新增公开 Admin HTTP API、RBAC 或独立管理员认证体系。CLI 的 `--actor` 是审计声明，不是已认证身份。
2. **禁用语义**：禁用必须在同一账户事务中原子完成账户状态变更、撤销全部 Refresh Session、递增 `token_version`、写入审计，并创建一个可恢复的任务取消 Job；任一步失败整体回滚。C-A 只持久化 Job，不执行任务取消。
3. **重新启用**：启用只把 `disabled` 改为 `active`，不得恢复旧 Refresh Session、旧 Access Token 或已取消任务。
4. **启用前置条件**：存在未完成的禁用取消 Job 时禁止启用；Job 完成（或后续批次明确处理失败）后才允许。
5. **临时登录锁**：`locked` 仅表示登录失败锁定，不改变既有任务调度语义；不得把 `locked` 当作 `disabled` 的取消触发器。
6. **Logout**：C-B 将采用 Refresh-only Logout 与 Session Family；C-A 不实现该改造。
7. **Session Family 迁移**：C-B 迁移必须撤销旧会话并使旧 Access Token 失效；不得用 `family_id = id` 伪造历史轮换链。
8. **会话期限与上限**：当前不引入绝对会话期限或每用户 Session 上限。
9. **密码修改**：C-B 支持密码修改；不做忘记密码、邮件、短信或 MFA。
10. **禁用任务处理**：C-C 使用安全取消，保留真实终态与工具证据；不得把未知工具副作用伪装为已回滚。
11. **数据删除**：C-D 只软删除非活动 Conversation/Task；不做账户删除或硬删除。
12. **已删除任务的幂等键**：保留幂等键；相同 Key/指纹不得重新执行。候选错误码 `40905` 必须先确认可用性后再采用。
13. **保留期**：Refresh Session 过期后再保留 7 天；终态事件/工具日志保留 90 天；终态 Checkpoint 保留 30 天。
14. **活动资源保护**：活动或可恢复 Run 的数据永不清理；Approval 审计与必要 FK 记录保留。
15. **SSE 历史过期**：使用 `history_expired` 协议并回退 REST；不得用 SSE 预览替代权威状态。
16. **Checkpoint 删除**：只使用 LangGraph 官方删除接口。
17. **维护操作默认**：维护操作默认 Dry Run，必须显式 Apply；外部定时调度后续批次再定。
18. **禁用账户错误码**：继续使用既有认证错误码，不新增公开错误码来暴露账户禁用状态。
19. **审计内容**：审计不保存 IP、User-Agent 或 PII；只保存操作者声明、动作、原因、目标、状态迁移与撤销数量。
20. **架构边界**：不引入 RBAC、消息队列、Celery、独立 Worker 或多实例架构。

**C-A 授权范围**：账户状态机、原子会话撤销、认证事务/锁序修复、账户审计、持久化禁用取消 Job、受信任维护 CLI、最小必要 Migration，以及单元/API/真实隔离 PostgreSQL 并发测试。C-A 不实现 C-B 的 Refresh-only Logout/Session Family/密码 API，不实现 C-C 的 Job 消费或 Runtime 取消。
