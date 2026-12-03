# TaskForge AI — Phase 02 / 04-D-3 预算继承安全加固报告

| 项目 | 值 |
|---|---|
| 阶段 | 04-D-3-BUDGET-INHERITANCE-HARDENING |
| 状态 | **REPAIR_PREPARED — WAITING FOR USER REVIEW** |
| 本轮真实 Qwen 调用 | **0 次** |
| 真实账本读取 / 写入 | **0 / 0** |
| 04-D-3-W | **未 CLOSED** |
| 04-D-4 | **未启动、未授权** |
| Token 硬上限 | `TOKEN_HARD_CAP_NOT_PROVEN` |

> 本轮只修改验收工具、验收测试、验收文档与 `AGENTS.md`；未修改生产代码、公开
> API、Schema、Migration、依赖、ADR、`.env`、真实账本、真实 Evidence、历史截图，
> 未执行任何 Git 写操作。

## A. Git 基线与工作区变化

| 项目 | 实际值 |
|---|---|
| 分支 | `main` |
| HEAD | `f14256a6a095e3cc6918b1641e2f21ab7a5b62ee` |
| 开工工作区 | 5 个预期交付文件，暂存区为空 |
| 前序交付 | 仍存在，未归档；未覆盖、未回滚 |
| 本轮 Git 写操作 | 无 |

本轮修改/新增：

- `backend/scripts/acceptance_04d3/ledger.py`
- `backend/scripts/acceptance_04d3/run_real.py`
- `backend/tests/acceptance_04d3/support.py`
- `backend/tests/acceptance_04d3/test_budget_inheritance_hardening.py`（新增）
- `docs/PHASE_02_BATCH_04D3_BUDGET_INHERITANCE_HARDENING_REPORT.md`（新增）
- `AGENTS.md`（阶段状态与交接）
- 既有 `test_budget_inheritance.py` 仅调整 T07 的父批次身份断言以匹配固定来源

## B. P2-1 至 P2-7 修复明细

### P2-1：继承审计无条件执行

`run_real.py:154-159`：只要 `ledger.is_inherited` 为真，必须调用
`ledger.verify_inheritance()`；不再由 `ledger.policy != policy` 决定。`open_existing()`
本身也在构造子批次实例时执行同一验证（`ledger.py:349-359`）。

验证失败在打开账本阶段即抛出 `AcceptanceLedgerError`，`run_real` 包装为
`GateError`，发生在服务启动与凭据读取之前。

### P2-2：父批次身份与 Snapshot Hash

- 唯一批准父批次：`APPROVED_PARENT_BATCH_ID = "d3w-2026-12-01"`（`ledger.py:50`）；
- `inherit_remaining_budget()` 在打开账本前拒绝其他父批次（`ledger.py:1162-1163`）；
- 父批次必须是主批次，不能是 `child_batches` 行（`ledger.py:1186-1189`）；
- Snapshot 覆盖父批次 meta、原始预算、每条 Attempt 的 ID/状态/Reservation/Usage/
  Failed/Uncertain 分类、最终继承额度与 Output Reserve（`ledger.py:978-1068`）；
- 打开子批次、reserve、真实执行前均重新计算并比较（`ledger.py:1085-1140`、
  `ledger.py:585-586`、`ledger.py:1405-1412`）；
- Hash 不一致立即拒绝；旧版本审计因 `inheritance_policy_version` 不匹配同样拒绝。

### P2-3：父批次封印

继承审计行（`inheritance_audit.parent_batch_id`）即持久化封印标识，进程重启后仍然
有效。以下路径均拒绝已继承父批次：

| 路径 | 位置 | 行为 |
|---|---|---|
| 新预留 | `ledger.py:533-536` | `AcceptanceBudgetRejected("... sealed ...")` |
| `resume_stopped()` | `ledger.py:889-891` | `AcceptanceLedgerError("... sealed ...")` |
| `stop()` | `ledger.py:875-878` | 拒绝再次修改已封印批次 |
| `assert_real_execution_allowed()` | `ledger.py:1405-1412` | 拒绝真实执行 |

封印不依赖 `uncertain` 是否存在；即使未来没有 unresolved attempt，父批次仍不可恢复。
父批次 Attempt 与 Evidence 不被继承流程修改。

### P2-4：固定 Expectations，禁止链式继承

- 删除 `expectations` 参数（`ledger.py:1141-1149`），调用方无法传入放宽后的期望；
- 固定事实：30 / 60,000 / 12 attempts / 9 confirmed / 14,092 / 4,136 / 5,739 /
  18 / 36,033 / 单任务 6 / 20,000 / Output Reserve 4,096；
- 父批次必须是 `d3w-2026-12-01` 主批次，`child_batches` 不能作为父批次；
- 固定事实与实际账本不一致时拒绝。

测试注入通过 monkeypatch 插入函数实现，不通过真实执行入口的参数。

### P2-5：子批次不可变与审计绑定

新增触发器（`ledger.py:389-470`）：

- `child_batches_immutable_fields`：禁止 UPDATE 预算/身份字段；
- `child_batches_no_delete`：禁止 DELETE 子批次；
- 原有 `inheritance_audit_no_update` / `inheritance_audit_no_delete` 保留。

验证时检查四个触发器全部存在，缺失即拒绝（`ledger.py:968-976`）。
`verify_inheritance()` 同时校验 child 行、审计行、父批次 meta、Snapshot Hash、
继承额度、任务上限、Token 策略与 uncertain 计数。`reserve` 与真实执行前再次验证。

威胁边界：

- **正常应用 API**：受上述封印、验证与触发器保护；
- **SQLite 数据库约束**：UNIQUE、触发器、事务提供持久保护；
- **文件系统/直接 DDL**：拥有 SQLite 文件写权限者可以删除触发器、重建表或改写
  数据；本轮不声称应用层能抵御此类操作者。Snapshot Hash 可发现普通数据篡改，但
  不能替代文件权限、操作系统账户或外部审计。

### P2-6：真实账本路径绑定

- 固定真实账本：`D:\TaskForgeAcceptance\04d3\d3w.sqlite`
  （`run_real.py:41`）；
- `_validate_paths()` 规范化并比较路径（`run_real.py:85-103`）；
- 真实模式（非 loopback Provider）拒绝其他路径、相对路径与路径别名；
- 真实模式禁止 `--init-ledger`（`run_real.py:296-298`、`run_real.py:140-141`）；
- 真实模式要求打开继承子批次，父批次或其他账本直接停止（`run_real.py:163-165`）；
- 测试使用 `tmp_path` + loopback 本地 Provider，不触发真实路径门禁。

### P2-7：回归测试

新增 `test_budget_inheritance_hardening.py` H01–H15（含 H08b）：见 G 节。

## C. Snapshot 设计与验证机制

Snapshot 为 canonical JSON（`sort_keys=True`、紧凑分隔符、UTF-8、无 ASCII 转义）：

```text
parent_batch_id
source（父批次 meta 全字段）
attempts（按 created_at, attempt_id 排序的全部字段）
counts（confirmed / failed / uncertain）
confirmed_tokens / failed_reserve_tokens / uncertain_reserve_tokens
effective_tokens
remaining_attempts / remaining_tokens
output_reserve = 4096
inheritance_policy_version = budget-inheritance-v2
```

SHA-256 保存至 `inheritance_audit.source_snapshot_hash`。打开子批次、reserve 前、
真实执行前均从当前 SQLite 重新构建并比较；父批次历史 Attempt 被修改、删除或替换
都会导致分类校验失败或 Hash 不一致。

## D. 父批次封印机制

封印状态存于 `inheritance_audit`，不新增可变 meta 字段。审计行有 UNIQUE + 不可变
触发器，进程重启后继续生效。`reserve`、`resume_stopped`、`stop`、
`assert_real_execution_allowed` 均先检查封印；父批次不能通过普通 stop/resume 流程
重新激活。

## E. Expectations 固定机制

`InheritanceExpectations` 仍作为内部固定数据类，但不再是公开参数。`inherit_remaining_budget()`
只接受 `path`、`parent_batch_id`、`child_batch_id`；父批次固定为
`d3w-2026-12-01`。H06 以 `TypeError` 验证不能传入 `expectations`，并固定校验
18 / 36,033 / 23,967 / 4,096。

## F. 真实账本路径门禁

- 真实 Provider（非 loopback）才启用路径绑定；loopback 测试夹具不受限制；
- 路径比较使用 `Path.resolve()` + `os.path.normcase`，拒绝 symlink（`is_symlink`）；
- 真实模式禁止新建账本与 `--init-ledger`；
- 真实模式必须打开已继承子批次，父批次被拒绝；
- 所有检查在 `getpass` 读取 Key 与服务启动之前完成。

## G. H01–H15 测试结果

| 编号 | 场景 | 结果 |
|---|---|---|
| H01 | 默认策略继承仍执行审计 | PASS |
| H02 | 错误父批次拒绝 | PASS |
| H03 | Snapshot Hash 不匹配拒绝 | PASS |
| H04 | 父批次继承后不能 resume | PASS |
| H05 | 父批次继承后不能新增 Attempt | PASS |
| H06 | Expectations 不能被任意放宽 | PASS |
| H07 | 禁止 child-as-parent | PASS |
| H08 | 子批次 UPDATE 被拒绝 | PASS |
| H09 | 子批次 DELETE 被拒绝 | PASS |
| H08b | 触发器缺失拒绝 | PASS |
| H10 | 审计记录与子批次预算不一致拒绝 | PASS |
| H11 | 错误账本路径拒绝 | PASS |
| H12 | `--init-ledger` 不能绕过继承门禁 | PASS |
| H13 | 继承关系重启后仍有效 | PASS |
| H14 | run_real 完整继承分支通过（本地 loopback + 临时栈） | PASS |
| H15 | 历史父批次 Attempt 不发生变化 | PASS |

## H. 全量质量门禁

| 命令 | 结果 |
|---|---|
| `uv run pytest tests/acceptance_04d3/test_budget_inheritance_hardening.py -q` | **16 passed** |
| 继承 + Hardening 专项 | **29 passed** |
| `uv run pytest tests/acceptance_04d3 -q` | **140 passed**（364.76s） |
| `uv run pytest -q` | **803 passed**（609.31s）；此前一次 801 passed / 1 flaky（`httpx.ReadError`），单独重跑通过，最终全量复跑通过 |
| `uv run ruff check .` | All checks passed（231 files） |
| `uv run ruff format --check .` | 231 files already formatted |
| `uv run mypy app` | Success，123 source files |
| `uv lock --check` | Resolved 102 packages |
| `uv run alembic heads` | `0003_runtime_domain (head)` |
| `git diff --check` | 通过（仅 LF/CRLF 提示） |

## I. 残余风险

1. **文件系统威胁**：SQLite 文件写权限可删除触发器或重建数据库；应用层不能抵御。
2. **真实账本尚未执行继承**：本轮 0 次真实账本读写；真实继承仍需单独授权。
3. **真实 Timeout 60 秒未验证**：沿用 04-D-3-TR 未验证项。
4. **真实路径门禁依赖 loopback 判定**：测试通过 loopback 豁免；生产 DNS/代理配置
   改变 Provider host 时需重新核对。
5. **Q4/Q5 仍 NOT_EXECUTED**；Q6 仍仅 API 级 PASS。
6. **`TOKEN_HARD_CAP_NOT_PROVEN`** 仍成立。
7. **历史 Qwen Key 暴露事件仍未关闭**；本轮不宣称已轮换。

## J. 下一阶段准入条件

1. 用户审查本报告与代码差异。
2. 真实继承前单独授权，且仅允许
   `D:\TaskForgeAcceptance\04d3\d3w.sqlite`；
3. 真实继承后核对审计父子关系、Snapshot Hash、18 / 36,033、uncertain=1；
4. 只有继承验证通过后，才可单独授权真实 Q2/Q3；
5. 不得自动 resume 父批次、不得清除 uncertain、不得进入 04-D-4。

## 结论

**REPAIR_PREPARED — WAITING FOR USER REVIEW**

- P2-1 至 P2-7 已实现并有测试覆盖；
- 父批次固定、Snapshot 绑定、持久封印、子批次不可变、真实路径门禁均已生效；
- 真实 Qwen 调用 **0**，真实账本读写 **0**，生产代码修改 **0**，Git 写操作 **0**；
- 04-D-3-W 未 CLOSED，04-D-4 未启动。