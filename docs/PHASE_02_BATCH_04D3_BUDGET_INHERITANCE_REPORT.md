# TaskForge AI — Phase 02 / 04-D-3 预算继承准备报告

| 项目 | 值 |
|---|---|
| 阶段 | 04-D-3-BUDGET-INHERITANCE（方案 C 准备） |
| 状态 | **PREPARED — WAITING FOR USER REVIEW** |
| 本轮真实 Qwen 调用 | **0 次** |
| 04-D-3-W | **未 CLOSED** |
| 04-D-4 | **未启动、未授权** |
| Token 硬上限 | `TOKEN_HARD_CAP_NOT_PROVEN` |

> 本轮只修改验收工具与验收测试，并在同一 SQLite 账本内增加一次性的子批次继承
> 机制。未修改生产代码、公开 API、Schema、Migration、依赖、ADR、`.env`、真实账本、
> 历史 Evidence 或历史截图，未执行任何 Git 写操作。

## A. Git 基线与工作区

| 项目 | 实际值 |
|---|---|
| 分支 | `main` |
| HEAD | `f14256a6a095e3cc6918b1641e2f21ab7a5b62ee`（04-D-3-TR） |
| 工作区 | `M backend/scripts/acceptance_04d3/ledger.py`、`M .../run_real.py`、`?? backend/tests/acceptance_04d3/test_budget_inheritance.py` |
| 本轮 Git 写操作 | 无 |

前序 R2-W（`5efcab2`）与 TR（`f14256a`）提交保持不变。本轮新增内容全部位于验收
工具与验收测试，未触碰生产目录。

## B. 方案 C 的执行语义

方案 C 在同一 SQLite 账本文件内建立**新的独立子批次**，而不是恢复或重开已停止的父
批次：

- 父批次 `d3w-2026-12-01` 永久保持 `stopped`，其 12 条 attempt 记录只读保留；
- 子批次使用新 `batch_id`、新预算上限、新的 attempt 记录空间；
- 父批次的 `uncertain` 预留按**已消耗**计入父批次，不退款、不删除、不重试；
- 子批次只能继承一次，由数据库唯一约束与审计表共同保证；
- 子批次可正常 `open_existing`、预留、确认、停止，使用原有预算检查代码路径。

继承是显式的 Python 调用，不是自动行为：

```python
AcceptanceLedger.inherit_remaining_budget(
    ledger_path,
    parent_batch_id="d3w-2026-12-01",
    child_batch_id="d3w-2026-12-01-bi-01",
)
```

本轮未在真实账本上执行该调用，也未提供自动 CLI 参数。

## C. 预算计算与来源校验

`InheritanceExpectations` 固定了已审查父批次的精确事实，任一不符即 fail-closed：

| 项目 | 固定值 |
|---|---|
| 父批次 attempt 上限 / Token 上限 | 30 / 60,000 |
| 单任务 attempt / Token 上限 | 6 / 20,000 |
| 总 attempt 数 | 12 |
| confirmed / failed / uncertain | 9 / 2 / 1 |
| confirmed 实际 Token | 14,092 |
| failed 预留 Token | 4,136 |
| uncertain 预留 Token（按已消耗） | 5,739 |
| 剩余 attempts | 18 |
| 剩余 Token | 60,000 − 23,967 = **36,033** |

校验内容：

1. 父批次必须存在且 `batch_status = stopped`；
2. Token 策略必须为 `ESTIMATED_AUTHORIZED` 且显式授权；
3. 父批次预算基线必须为 30 / 60,000，任务基线 6 / 20,000；
4. 每条记录 `total_reserve == input_reserve + output_reserve`；
5. confirmed 必须有 `usage_status = reported` 且 `total_tokens ≤ total_reserve`；
6. failed 不得携带已确认 usage；uncertain 必须有原因且不得携带 usage；
7. 不允许除 confirmed / failed / uncertain 外的任何状态；
8. 数量、Token 合计、剩余预算必须与上表完全一致。

任一校验失败均抛出 `AcceptanceLedgerError`，事务回滚，不产生子批次或审计记录。

## D. Uncertain 的处理

`uncertain` 是“请求可能已经到达 Provider，但 Usage 无法确认”的状态。方案 C 不尝试
消除这种不确定性：

- 父批次 `uncertain` 记录保持 `status = uncertain`、`total_tokens = NULL`；
- 其 5,739 Token 预留作为**已消耗**参与剩余预算计算；
- 不生成退款记录，不存在退款表；
- 子批次从 18 次 / 36,033 Token 开始，而不是 19 次 / 41,772；
- 审计记录字段 `uncertain_attempts_carried_as_consumed = 1` 明确表达这一处理。

因此，如果该 uncertain 请求实际未被计费，真实可用额度只会更宽裕，但账本永远按更
保守的口径执行。`TOKEN_HARD_CAP_NOT_PROVEN` 仍然成立。

## E. 一次性继承与审计

新增两张表（`_ensure_inheritance_schema`）：

`child_batches`：

- `batch_id` 主键；
- `parent_batch_id` **UNIQUE NOT NULL**（数据库级一次性保证）；
- `schema_version`、`batch_status`、`stop_reason`；
- 继承后的四项预算上限与授权标记；
- `blocked_attempts`、`created_at`、`updated_at`。

`inheritance_audit`（append-only）：

- `parent_batch_id` UNIQUE、`child_batch_id` UNIQUE；
- `source_snapshot_hash`：对父批次 meta + 12 条 attempt + 分类合计 + 剩余预算做
  canonical JSON 的 SHA-256；
- `inherited_attempts`、`inherited_tokens`；
- `uncertain_attempts_carried_as_consumed`；
- `inheritance_timestamp`；
- `inheritance_policy_version = "budget-inheritance-v1"`。

`BEFORE UPDATE` 与 `BEFORE DELETE` 触发器直接 `RAISE(ABORT)`，审计行不可修改、
不可删除。历史审计不会被覆盖或重写。

## F. 并发与事务原子性

继承在单个 SQLite 连接上执行：

1. `_ensure_inheritance_schema` 幂等建表；
2. `BEGIN IMMEDIATE` 取得写锁（`busy_timeout=5000`）；
3. 在同一事务内完成父批次校验、重复检查、子批次插入、审计插入；
4. 全部成功才 `COMMIT`；任一异常 `ROLLBACK`。

duplicate 检查覆盖：审计表 parent/child、`child_batches` parent/child、主批次
identity、以及子批次是否已有 attempt。数据库 UNIQUE 约束是最终防线；`IntegrityError`
统一映射为 `AcceptanceLedgerConflict("parent budget was already inherited")`。

两个并发进程/线程只有一个能提交；另一个在锁释放后看到唯一约束冲突并被拒绝。进程
重启后，已提交的继承仍然存在，再次继承同样被拒绝。

## G. 子批次运行时行为

`_open_existing` 在请求 `batch_id` 不等于主批次时查询 `child_batches`，并构造带
`parent_batch_id` 的 `AcceptanceLedger`。此后：

- `reserve`、`confirm`、`fail`、`mark_not_sent`、`metrics`、`stop` 全部按子批次
  `batch_id` 过滤；
- 预算上限、任务上限、阻塞状态、`blocked_attempts` 写入 `child_batches` 行；
- `assert_real_execution_allowed` 读取子批次状态与 Token 策略；
- 主批次的 attempt 与预算不会被修改。

`run_real.py` 的 `_open_ledger` 已适配：当账本策略与默认方案 C 策略不同但
`ledger.is_inherited` 为真时，要求存在审计记录，并核对其
`inherited_attempts` / `inherited_tokens` 与账本策略一致、任务上限为 6 / 20,000、
Token 策略为 `ESTIMATED_AUTHORIZED` 且已授权；否则 `GateError`。Preflight 新增输出
`batch_attempt_limit`、`batch_token_limit`、`task_attempt_limit`、
`task_token_limit`、`parent_batch_id`。

## H. T01–T12 测试矩阵

测试文件：`backend/tests/acceptance_04d3/test_budget_inheritance.py`。所有测试只使用
`tmp_path` 下的临时 SQLite，不读取真实账本、不访问 Evidence、不启动服务、不调用
Qwen。

| 编号 | 覆盖 | 结果 |
|---|---|---|
| T01 | 正常继承：18 次 / 36,033、uncertain=1、父子预算与任务预算、父批只读、审计 hash、子批可执行 | PASS |
| T02 | Uncertain 不退款、不删除、不算 usage；父批仍 unresolved=1；无退款表 | PASS |
| T03 | 同一父批次第二次继承被拒绝；仅 1 个子批次 / 1 条审计 | PASS |
| T04 | 两线程并发继承，恰好 1 个成功、1 个被拒绝 | PASS |
| T05 | 审计插入失败时回滚子批次与审计，父批状态和 attempt 不变 | PASS |
| T06 | 关闭并重开账本后继承仍有效，再继承仍被拒绝 | PASS |
| T07 | 父批次不存在、父子同名、非法 child id 均拒绝 | PASS |
| T08 | 父预算、Token 上限、confirmed usage、uncertain 预留、attempt 分类被篡改时均拒绝 | PASS |
| T09 | 非 SQLite 文件、无 meta 行、缺列审计表均 fail-closed | PASS |
| T10 | 子批批次/任务 Token 上限、单任务 6 次、批次 18 次边界；18 次后拒绝第 19 次 | PASS |
| T11 | 审计 UPDATE/DELETE 均被触发器拒绝，值保持 36,033 | PASS |
| T12 | 子批次插入失败时无部分写入，父批保持 stopped | PASS |

另有 1 项固定常量测试（`InheritanceExpectations` 剩余 18 / 36,033），合计
**13 passed**。

## I. 门禁结果

| 命令 | 结果 |
|---|---|
| `uv run pytest tests/acceptance_04d3/test_budget_inheritance.py -q` | **13 passed**（8.71s） |
| `uv run pytest tests/acceptance_04d3/test_budget_inheritance.py tests/acceptance_04d3/test_ledger.py tests/acceptance_04d3/test_run_real.py -q` | **48 passed**（184.86s） |
| `uv run pytest tests/acceptance_04d3 -q` | **124 passed**（337.65s） |
| `uv run pytest -q` | **787 passed**（571.00s） |
| `uv run ruff check .` | All checks passed（230 files） |
| `uv run ruff format --check .` | 230 files already formatted |
| `uv run mypy app` | Success，123 source files |
| `uv lock --check` | Resolved 102 packages |
| `uv run alembic heads` | `0003_runtime_domain (head)` |
| `git diff --check` | 通过（仅 LF/CRLF 提示） |

测试过程出现既有告警：`websockets` 弃用提示、`pgserver` 清理阶段日志流已关闭、
子进程读取线程 GBK 解码提示；均为前序批次已存在的测试基础设施告警，不影响结果，
本轮未修改相关代码。

## J. 真实账本与 Evidence 保护核验

真实账本 `D:\TaskForgeAcceptance\04d3\d3w.sqlite`：

- SHA-256：`8CEDAB6408B8A36D856A729A0D43235ED1125635E3F6D23F0D64E7CC47F19EAA`（未变）
- LastWriteTime：`2026-12-02T18:45:04.7709944+08:00`（未变）
- 大小：32,768 字节（未变）
- 本轮未打开、未继承、未 resume、未写审计。

Evidence 01–06 哈希全部与 TR 报告一致：

| 文件 | SHA-256 |
|---|---|
| 01 | `EEF2ACE5E7D3C18BD91D183BBB1513F7DD8B95CB1ACB72FF2BA652EFB01C0E84` |
| 02 | `BF43E65EAF0BDB5B8C08EEEADC96324BC9DDD03717191BDB4E44B2CD20D5E4B1` |
| 03 | `039329D1AA439798F704C661F4754A761816C7E63976C37F35FD061C99D95A16` |
| 04 | `2D95908E6F2DE0347EDAD025A4E7F9A8E33150E7205EBB7272C0382986432ACC` |
| 05 | `3DED0294B98EAB09002320E41BAE123AB7189286A5711017528E14F55B83A8E2` |
| 06 | `BD8A4DEFFA4EED93011F6ED3B037EAE07945B801CB38E08717A8FB362D468FFE` |

其他核验：

- 生产代码 / 公开 API / Schema / Migration / 依赖 / ADR / `.env`：未修改；
- 历史截图：未修改；
- 测试临时 `tf_e2e_pg_*` 目录：收尾检查为空；
- 真实 Qwen 调用：**0**；
- Git 写操作：**0**。

## K. 安全边界

- 继承代码不读取、不写入任何 API Key、Authorization、请求/响应体；
- 审计快照只包含账本内的批次元数据、attempt 预算字段、状态与时间戳；
- 真实账本路径不在仓库内；测试只操作 `tmp_path`；
- 继承不调用 Provider、不启动 Uvicorn/PostgreSQL/前端；
- 子批次继承后仍需通过 `ESTIMATED_AUTHORIZED` 授权与 `assert_real_execution_allowed`；
- 不因继承而宣称 `TOKEN_HARD_CAP_PROVEN`。

## L. 风险与未完成项

1. **未在真实账本上执行继承**：本轮按要求只验证合成账本；真实调用前需要用户明确
   授权的一次性继承操作。
2. **父批次 uncertain 永久保留**：这是有意设计；若后续要区分“实际计费/未计费”，
   需要新的证据链，不得回写历史。
3. **子批次没有独立 CLI 子命令**：目前通过 Python 调用
   `inherit_remaining_budget()`；是否增加受控 CLI 入口属于后续决策。
4. **`run_real.py` 的继承分支尚未被真实服务路径覆盖**：仅由单元测试和静态策略
   校验覆盖，本轮未启动真实栈。
5. **真实 Timeout 60 秒仍未验证**：沿用 04-D-3-TR 的未验证项。
6. **Q4/Q5 仍 NOT_EXECUTED**；Q6 仍仅 API 级 PASS。
7. **历史 Qwen Key 暴露事件仍未关闭**；本轮不宣称已轮换。
8. **硬上限仍为 `TOKEN_HARD_CAP_NOT_PROVEN`**：继承只保证按已审查估算执行。

## M. 下一阶段交接

1. 用户审查本报告与代码差异。
2. 若批准继续，需要先单独授权一次真实账本继承操作（父
   `d3w-2026-12-01` → 新子批次），并核对审计记录与剩余 18 / 36,033。
3. 继承成功后，才能单独授权真实 Q2/Q3 验收；不得自动 resume 父批次、不得清除
   uncertain、不得重跑 Q1/Q2/Q3。
4. 任何真实验收都必须核对 preflight 的继承预算与 `parent_batch_id`，并在 Evidence
   中保留 attempt 级诊断。
5. 不得自动进入 04-D-3 收口或 04-D-4。

## 结论

**PREPARED — WAITING FOR USER REVIEW**

- 新增一次性、数据库唯一约束、append-only 审计的预算继承机制；
- 父批次 12 次尝试 / 23,967 Token 的事实被精确校验；
- uncertain 按已消耗继承，不退款、不重试；
- 子批次获得 18 次 / 36,033 Token，任务上限 6 / 20,000；
- 13 项继承测试全部通过，后端全量 **787 passed**；
- 真实账本、Evidence、生产代码、`.env`、历史截图均未修改；
- 真实 Qwen 调用 **0**，Git 写操作 **0**；
- 04-D-3-W 未 CLOSED，04-D-4 未启动。