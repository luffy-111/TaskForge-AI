# TaskForge AI — Phase 02 / 04-D-3-BROWSER-Q1-PREP 报告

| 项目 | 值 |
|---|---|
| 阶段 | 04-D-3-BROWSER-Q1-PREP |
| 状态 | **PREPARED — 等待用户执行真实 Q1 浏览器验收** |
| 本轮真实 Qwen 调用 | **0 次** |
| 04-D-3-W | **未 CLOSED** |
| 04-D-4 | **未授权** |

## 1. Git 基线

| 项目 | 实际值 |
|---|---|
| 分支 | `main` |
| HEAD | `ad54cabe45e880e512fc20fdc30b10c1145451b1` |
| 工作区 | 前序验收工具/文档变更仍未提交；本轮新增验收工具、测试与本报告 |
| 本轮 Git 写操作 | 无 |
| 本轮真实 Qwen 调用 | 0 |

本轮未读取 `.env`、未输入/输出 API Key、未修改真实 SQLite 账本、未修改生产代码或历史截图。

## 2. 文件修改清单

新增：

- `backend/scripts/acceptance_04d3/evidence.py`
- `docs/PHASE_02_BATCH_04D3_BROWSER_PREPARATION_REPORT.md`

修改：

- `backend/scripts/acceptance_04d3/isolation.py`
- `backend/scripts/acceptance_04d3/run_real.py`
- `backend/tests/acceptance_04d3/test_launcher_orchestration.py`
- `backend/tests/acceptance_04d3/test_run_real.py`
- `AGENTS.md`

未修改 `backend/app`、`frontend/src`、公开 API、Schema、Migration、依赖、ADR、`.env`、历史截图或真实 evidence/账本。

## 3. 服务保留架构

### 3.1 人工验收模式

新增 `run_real --manual-review`：

- 必须同时提供 `--start-frontend`，否则启动前拒绝。
- 场景完成并写入完整 Evidence 后，保留 Runtime、FastAPI、临时 PostgreSQL、前端服务。
- 输出：
  - 前端地址 `http://127.0.0.1:<web_port>`
  - 后端地址 `http://127.0.0.1:<backend_port>`
  - 独立验收账号 email / 固定测试密码
  - Q1 Task ID
  - Evidence 路径
- 操作者在浏览器完成检查、截图后按 Enter。
- 按 Enter 后停止服务、删除本 run 临时数据库并清理资源。
- 在等待期间 Ctrl+C / EOF 会进入 `finally` 正常清理，不保留服务。
- 默认（不加 `--manual-review`）行为不变：运行结束立即自动清理。

### 3.2 保留与恢复

`start_isolated_services(..., retain_on_stop=True)` 为测试与诊断提供显式保留模式：

- `stop()` 停止 Uvicorn/PG/前端，但保留本 run 的临时数据目录与 manifest。
- `cleanup_retained()` 只删除本 run 精确拥有的目录与 manifest；重复调用明确报错。
- 测试验证保留目录可由 `pgserver.get_server()` 重新启动并查询 `tasks` 表，之后再清理。
- 默认 `retain_on_stop=False`，自动清理行为不变。

### 3.3 生命周期与进程树

- Uvicorn 线程拥有 Checkpoint、Database、Provider/httpx 的启动与关闭。
- `stop()` 幂等；线程 15 秒未退出时明确报错。
- 前端在 Windows 上通过 `taskkill /PID <pid> /T /F` 终止整个进程树，避免 npm 父进程退出后 Vite 子进程残留。
- 启动失败清理只处理本 run 拥有的资源。

### 3.4 启动就绪判定

验收启动使用 `/health/live` + 直接 `SELECT 1` 连接隔离 PostgreSQL，而不是依赖应用 `/health/ready`。原因：

- 验收装配同时存在 **执行所有权所属的 CheckpointManager** 与 FastAPI lifespan 自己的 CheckpointManager；`/health/ready` 会探测后者，在完整测试套件负载下可能长时间等待连接池，即使 ASGI 循环和数据库已就绪。
- 真实任务仍会完整使用 Runtime、Checkpoint、数据库和工具；`SELECT 1` 确认隔离数据库可用。
- 该调整只在验收工具中，不修改生产 readiness 语义。

## 4. Evidence 数据结构

`run_real` 现在写入完整 Evidence，而不是仅摘要：

```json
{
  "batch_id": "...",
  "run_id": "...",
  "captured_at": "...",
  "scenarios": [
    {
      "scenario_id": "Q1",
      "objective": "...",
      "task_id": "...",
      "status": "completed",
      "final_answer": "...",
      "task": { "...": "..." },
      "run": {
        "id": "...",
        "status": "completed",
        "replan_count": 0,
        "token_usage": { "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0 }
      },
      "steps": [ { "plan_version": 1, "step_index": 0, "...": "..." } ],
      "tool_calls": [ { "tool_name": "calculator", "...": "..." } ],
      "tool_results": [ { "outcome": "succeeded", "...": "..." } ],
      "conversation": { "...": "..." },
      "messages": [ { "role": "user|assistant", "content": "...", "...": "..." } ],
      "database": {
        "task": { "...": "..." },
        "run": { "...": "..." },
        "plans": [
          {
            "plan_version": 1,
            "acceptance_criteria": [ "..." ],
            "steps": [ "..." ]
          }
        ],
        "steps": [ "..." ],
        "tool_calls": [ "..." ],
        "tool_results": [ "..." ],
        "messages": [ "..." ],
        "source": "isolated_postgresql"
      }
    }
  ],
  "ledger": { "...": "..." },
  "error": null,
  "token_hard_cap_proven": false,
  "real_execution_authorized": true
}
```

字段说明：

- Task/Run 状态、Token、final_answer 同时来自 REST 摘要与隔离 PostgreSQL。
- Plan 由隔离数据库中的 `execution_steps` 按 `plan_version`/`step_index` 重建，包含 `acceptance_criteria`、tool_name/tool_args、depends_on、completion_criteria；标记 `source=isolated_postgresql`，不伪造缺失字段。
- Steps 按执行顺序保存；ToolCalls/ToolResults 按时间与 attempt 排序。
- 若场景产生 Conversation，保存 USER/Assistant Message 正文与时间。
- 不保存 API Key、Authorization Header、请求头、Provider 原始响应、隐藏推理、`raw_response` 或 `metadata_`。
- Evidence 在人工暂停前写入，避免等待期间异常导致证据丢失。

Evidence 读取使用独立 `NullPool` async engine，在调用事件循环内创建和释放，避免复用 Uvicorn 线程所属连接池造成跨循环错误。

## 5. 自动化测试结果

| 检查 | 结果 |
|---|---|
| 验收专项 | **60 passed** |
| 后端全量 | **723 passed, 11 warnings, 328.55s** |
| Ruff | **224 files**，check/format 通过 |
| mypy | **123 source files**，无问题 |
| `uv lock --check` | 102 packages |
| Alembic head | `0003_runtime_domain` |
| 真实 Qwen 调用 | **0** |

新增/覆盖测试：

- 默认清理模式：正常任务后删除数据目录、manifest、释放端口、线程退出。
- 保留模式：`retain_on_stop=True` 停止服务但保留目录；PG 可从原目录重启并查询；`cleanup_retained()` 精确删除；重复清理报错。
- 正常人工验收：`--manual-review` + 前端，Evidence 写入完整 Task/Run/Plan/Steps/ToolCalls/ToolResults/Token/Message，登录信息输出到终端。
- 异常退出：暂停时 `KeyboardInterrupt`，仍完成服务停止、端口释放、Evidence 保留。
- 重复清理：`stop()` 连续调用安全。
- 证据完整性/脱敏：断言无 `TF_D3_QWEN_API_KEY`、`Authorization`、`sk-`。
- 端口冲突及启动失败：既有测试继续通过。
- 生命周期：Uvicorn 线程退出、前端进程树终止、数据库实际使用后关闭。

## 6. 安全审查

- API Key 仅由 `getpass` 进入当前进程，启动隔离服务前从环境取出；子进程不继承。
- 本轮没有真实 Key 输入，未读取 `.env`。
- Evidence 不包含认证头、Key、请求头或 Provider 原始响应。
- 测试账号密码是固定验收专用值，仅输出到人工终端，不写入 Evidence；截图不得包含登录密码。
- 前端进程树使用本 run 的 Popen PID；不按端口扫描或批量终止其他进程。
- 历史 Qwen Key 暴露事件仍未关闭；本轮不宣称旧 Key 已撤销。

## 7. 浏览器人工验收操作步骤

前提：用户已单独授权一次真实 Q1 浏览器验收，并准备新 Standard API Key。

1. 在独立 PowerShell 终端启动下方命令。
2. 输入 Key（不回显）。
3. 等待脚本输出 `manual_review` JSON，记录前端地址、账号、Task ID、Evidence 路径。
4. 打开前端地址，使用输出账号登录。
5. 进入 TaskList，确认真实 Q1 Task 可见。
6. 打开 TaskDetail，检查：
   - Task 状态 `completed`
   - Run 状态与 `replan_count`
   - Steps 顺序与状态
   - ToolCall/ToolResult：calculator、结果 5187
   - Token Usage 来自该 Run 的真实 `token_usage`
   - 最终回答完整显示
   - 结构化 JSON 结果安全渲染（如适用）
   - Light/Dark 主题
7. 截图保存到 `docs/screenshots/04-d/04-d-3/`；不得覆盖 04-C、04-D-1、04-D-2 历史截图。
8. 截图不得包含 Key、Authorization、登录密码。
9. 回到终端按 Enter；脚本停止服务并删除临时数据库。
10. 保留 Evidence 与截图，供人工收口。

## 8. 本轮真实 Qwen 调用次数

**0 次。** 所有测试使用本地受控 HTTP 服务与合成 Key。

## 9. 后续真实 Q1 执行命令

仅在用户明确授权后执行：

```powershell
cd D:\Project\task-forge-ai\backend
uv run python -m scripts.acceptance_04d3.run_real `
  --batch-id d3w-2026-12-01 `
  --run-id d3w-2026-12-01-04 `
  --ledger 'D:\TaskForgeAcceptance\04d3\d3w.sqlite' `
  --scenarios Q1 `
  --start-frontend `
  --manual-review
```

说明：

- 账本当前 `open`，不使用 `--init-ledger`，不使用 `--resume-stopped`。
- 预计 2 次 HTTP / 约 2.7k 实际 Token；名义计划 2 次 / 5,000。
- 执行前剩余预算 22 次 / 45,600 Token；预算硬上限仍为单任务 6 次 / 20,000。
- 结束后证据写入 `D:\TaskForgeAcceptance\04d3\evidence\d3w-2026-12-01-04.json`。
- 不得自动执行 Q2/Q3/Q6（沿用已有 PASS），不得执行 Q4/Q5。

## 10. 剩余风险

1. **人工截图依赖操作者**：自动测试验证了暂停、服务保留与 Evidence，但不能代替真实浏览器截图。
2. **硬杀进程**：Task Manager/强杀绕过 `finally`，可能残留临时 PG 目录；正常异常与 Ctrl+C 已覆盖。manifest 可用于定位本 run 目录，需人工按精确路径清理。
3. **历史遗留 Vite 进程**：修复前失败测试在 5350–5354、5370–5374 留下 Vite 子进程；本轮无权终止，未擅自处理。新代码已通过进程树终止避免再发生；建议用户按精确 PID/端口清理。
4. **新一轮预算消耗**：Q1 浏览器重跑会产生新的真实调用；预计约 2.7k Token，仍以平台账单为准。
5. **未验证 Q4/Q5**：真实 Replanning 与无工具推理仍是明确能力边界。
6. **04-D-3-W 未 CLOSED**：需浏览器证据、用户人工验收与明确收口决定。
7. **`TOKEN_HARD_CAP_NOT_PROVEN`**：方案 C 仍为估算预算。

## 结论

**PREPARED。** 服务保留、完整 Evidence、人工暂停与安全清理已实现并通过本地测试；真实 Q1 浏览器验收尚未执行，真实 Qwen 调用 0 次。等待用户审查并单独授权执行 Q1 浏览器验收；不得自动进入 04-D-4。

## 11. 后续：Q1 截图归档与 INVALID_PLAN 修复（2026-12-02）

本节只追加记录，不修改前文的准备阶段结论。

- Q1 人工浏览器验收截图已于 2026-12-02 归档到 `docs/screenshots/04-d/04-d-3/`：
  `q1-task-detail-overview.png`、`q1-run-status.png`、
  `q1-token-and-final-answer.png`、`q1-validation-and-tool-result.png`、
  `q1-steps-and-tool-call.png`、`q1-tool-call-io-5187.png`。
- 这 6 张是 2026-11-30 验收时上传至 ChatGPT、后于 2026-12-02 重新保存的副本；
  未能与已删除的本地最初原图做字节级比对。复制前后 SHA-256 一致，未裁剪/压缩/重编码。
- 后续运行 `d3w-2026-12-01-05` 的 Q2 因 `planning_failed:invalid_plan_json` 失败；
  已确认验收装配 `qwen_max_output_tokens=512` 为配置缺陷并修复为 4096，同时新增
  Provider 诊断、Q2/Q3 语义断言与确定性测试。
- 本轮真实 Qwen 调用 **0**；账本仍 `open`（19 次 / 41,772 Token）；Q2/Q3 的 4096
  真实验收等待单独授权；Q4/Q5 未执行。
- 详见 `docs/PHASE_02_BATCH_04D3_INVALID_PLAN_REPAIR_REPORT.md`。
- 04-D-3-W 仍未 CLOSED，04-D-4 未启动。