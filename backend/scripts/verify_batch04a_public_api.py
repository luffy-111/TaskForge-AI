"""Batch 04-A 真实 PostgreSQL + HTTP 验收（FakeProvider，不调用真实千问）。

覆盖：注册/登录、Conversation、Task、Runtime 自动执行、Run/Step/Tool API、
最终 assistant Message、Approval 列表/批准/拒绝、跨用户隔离、OpenAPI。
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path
from typing import Any

if sys.platform == "win32":
    _selector_policy = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
    if _selector_policy is not None:
        asyncio.set_event_loop_policy(_selector_policy())

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from httpx import ASGITransport, AsyncClient  # noqa: E402
from scripts.verify_batch03b_agent_graph import (  # noqa: E402
    AcceptanceReport,
    _create_temp_database,
    _drop_temp_database,
    _handler,
    _plan_payload,
    _response,
    _run_module,
    _step_payload,
)
from scripts.verify_batch03d_approval_recovery import _ApprovalTool  # noqa: E402

from app.agent.checkpoint import CheckpointManager  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.core.database import Database  # noqa: E402
from app.main import create_app  # noqa: E402
from app.providers.fake import FakeProvider  # noqa: E402
from app.tools.registry import ToolRegistry, build_default_registry  # noqa: E402


async def _auth(client: AsyncClient, prefix: str) -> tuple[dict[str, str], str]:
    email = f"{prefix}-{uuid.uuid4().hex[:10]}@example.com"
    register = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "Password123", "nickname": "验收"},
    )
    assert register.status_code == 201, register.text
    login = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "Password123"}
    )
    assert login.status_code == 200, login.text
    data = login.json()["data"]
    return {"Authorization": f"Bearer {data['access_token']}"}, data["user"]["id"]


async def _create_conversation(client: AsyncClient, headers: dict[str, str]) -> str:
    response = await client.post(
        "/api/v1/conversations", json={"title": "验收会话"}, headers=headers
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]["id"]  # type: ignore[no-any-return]


async def _create_task(
    client: AsyncClient, headers: dict[str, str], *, conversation_id: str, objective: str
) -> str:
    response = await client.post(
        "/api/v1/tasks",
        json={"objective": objective, "conversation_id": conversation_id},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]["id"]  # type: ignore[no-any-return]


async def _task(client: AsyncClient, headers: dict[str, str], task_id: str) -> dict[str, Any]:
    response = await client.get(f"/api/v1/tasks/{task_id}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["data"]  # type: ignore[no-any-return]


async def _wait_task(
    client: AsyncClient,
    headers: dict[str, str],
    task_id: str,
    expected: set[str],
    *,
    wait_seconds: float = 25,
) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + wait_seconds
    while True:
        data = await _task(client, headers, task_id)
        if data["status"] in expected:
            return data
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(f"task {task_id} did not reach {expected}: {data['status']}")
        await asyncio.sleep(0.1)


async def _pending_approval(
    client: AsyncClient, headers: dict[str, str], task_id: str, *, wait_seconds: float = 15
) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + wait_seconds
    while True:
        response = await client.get(
            "/api/v1/approvals",
            params={"status": "pending", "page_size": 100},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        for item in response.json()["data"]["items"]:
            if item["task_id"] == task_id:
                return item  # type: ignore[no-any-return]
        if asyncio.get_running_loop().time() >= deadline:
            detail = await _task(client, headers, task_id)
            print("DEBUG approval timeout task:", detail)
            raise AssertionError("approval did not appear")
        await asyncio.sleep(0.1)


async def _run_normal(
    settings: Settings,
    checkpoints: CheckpointManager,
    database: Database,
    report: AcceptanceReport,
) -> None:
    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    handler = _handler(
        settings=settings,
        sessions=database.session_factory,
        checkpoints=checkpoints,
        provider=provider,
        registry=build_default_registry(),
    )
    app = create_app(settings, execution_handler=handler)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            spec = (await client.get("/openapi.json")).json()
            for path in (
                "/api/v1/tasks/{task_id}/runs",
                "/api/v1/runs/{run_id}",
                "/api/v1/runs/{run_id}/steps",
                "/api/v1/runs/{run_id}/tool-calls",
                "/api/v1/runs/{run_id}/tool-results",
                "/api/v1/approvals",
                "/api/v1/approvals/{approval_id}",
                "/api/v1/approvals/{approval_id}/approve",
                "/api/v1/approvals/{approval_id}/reject",
            ):
                assert path in spec["paths"], path
            assert "HTTPBearer" in spec["components"]["securitySchemes"]
            report.ok("OpenAPI 注册新增路由与 JWT Security")

            headers, _ = await _auth(client, "normal")
            attacker, _ = await _auth(client, "attacker")
            conversation_id = await _create_conversation(client, headers)
            task_id = await _create_task(
                client, headers, conversation_id=conversation_id, objective="计算 1+1"
            )
            finished = await _wait_task(client, headers, task_id, {"completed"})
            assert finished["final_answer"]
            report.ok("注册/登录/Conversation/Task；Runtime 自动执行到 completed")
            assert (await client.get(f"/api/v1/tasks/{task_id}/runs")).status_code == 401
            report.ok("Run API 无 JWT 返回 401")

            runs = await client.get(f"/api/v1/tasks/{task_id}/runs", headers=headers)
            assert runs.status_code == 200
            run_id = runs.json()["data"]["items"][0]["id"]
            detail = await client.get(f"/api/v1/runs/{run_id}", headers=headers)
            assert detail.status_code == 200
            run_detail = detail.json()["data"]
            assert run_detail["status"] == "completed" and run_detail["task_id"] == task_id
            assert "thread_id" not in str(run_detail)
            assert "execution_owner" not in str(run_detail)
            report.ok("Run 列表/详情分页与内部调度字段隔离")
            assert (
                await client.get(
                    f"/api/v1/tasks/{task_id}/runs",
                    params={"page_size": 101},
                    headers=headers,
                )
            ).status_code == 422
            report.ok("非法分页参数返回 422")

            steps = await client.get(f"/api/v1/runs/{run_id}/steps", headers=headers)
            assert steps.status_code == 200 and steps.json()["data"]["total"] >= 1
            assert "input_data" not in str(steps.json()["data"]["items"])
            report.ok("Step 查询与内部计划字段隔离")
            calls = await client.get(f"/api/v1/runs/{run_id}/tool-calls", headers=headers)
            assert calls.status_code == 200 and calls.json()["data"]["total"] >= 1
            call_item = calls.json()["data"]["items"][0]
            assert call_item["tool_name"] == "calculator"
            assert "request_hash" not in str(call_item)
            results = await client.get(f"/api/v1/runs/{run_id}/tool-results", headers=headers)
            assert results.status_code == 200 and results.json()["data"]["total"] >= 1
            assert results.json()["data"]["items"][0]["output"] is not None
            assert "raw_response" not in str(results.json()["data"]["items"])
            report.ok("ToolCall/ToolResult 查询与白名单脱敏")

            messages = await client.get(
                f"/api/v1/conversations/{conversation_id}/messages",
                params={"page_size": 100},
                headers=headers,
            )
            assert messages.status_code == 200
            assistant = [
                item for item in messages.json()["data"]["items"] if item["role"] == "assistant"
            ]
            assert len(assistant) == 1
            assert assistant[0]["content"] == finished["final_answer"]
            assert assistant[0]["content_type"] == "markdown"
            report.ok("最终 assistant Message 唯一且与 final_answer 一致")

            for path in (
                f"/api/v1/tasks/{task_id}/runs",
                f"/api/v1/runs/{run_id}",
                f"/api/v1/runs/{run_id}/steps",
                f"/api/v1/runs/{run_id}/tool-calls",
                f"/api/v1/runs/{run_id}/tool-results",
            ):
                denied = await client.get(path, headers=attacker)
                assert denied.status_code == 404, (path, denied.status_code)
            report.ok("跨用户 Run/Step/Tool 访问全部 404")
            _ = provider


async def _run_approval(
    settings: Settings,
    checkpoints: CheckpointManager,
    database: Database,
    report: AcceptanceReport,
) -> None:
    approval_tool = _ApprovalTool()
    approval_response = _response(
        _plan_payload([_step_payload("ask", tool_name="approval_tool", tool_args={})])
    )
    # 同一应用执行“批准”和“拒绝”两个任务，各需要一份规划响应。
    provider = FakeProvider([approval_response, approval_response])
    handler = _handler(
        settings=settings,
        sessions=database.session_factory,
        checkpoints=checkpoints,
        provider=provider,
        registry=ToolRegistry([approval_tool]),
    )
    app = create_app(settings, execution_handler=handler)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            headers, _ = await _auth(client, "approval")
            conversation_id = await _create_conversation(client, headers)

            approved_task = await _create_task(
                client, headers, conversation_id=conversation_id, objective="审批通过任务"
            )
            approval = await _pending_approval(client, headers, approved_task)
            assert approval["request_data"].get("tool_name") == "approval_tool"
            assert "request_hash" not in str(approval["request_data"])
            assert approval_tool.executed == 0
            detail = await client.get(f"/api/v1/approvals/{approval['id']}", headers=headers)
            assert detail.status_code == 200
            assert detail.json()["data"]["status"] == "pending"
            report.ok("Approval 详情查询返回最小披露字段")
            report.ok("Approval 列表只读、最小披露，待审批工具未执行")

            attacker, _ = await _auth(client, "approval-attacker")
            attacker_list = await client.get("/api/v1/approvals", headers=attacker)
            assert attacker_list.status_code == 200
            assert attacker_list.json()["data"]["total"] == 0
            denied = await client.post(
                f"/api/v1/approvals/{approval['id']}/approve", headers=attacker
            )
            assert denied.status_code == 404
            report.ok("跨用户 Approval 不可见且不能决策")
            approved = await client.post(
                f"/api/v1/approvals/{approval['id']}/approve",
                json={"reason": "验收批准"},
                headers=headers,
            )
            assert approved.status_code == 200, approved.text
            assert approved.json()["data"]["status"] == "approved"
            # HTTP 决策本身不执行工具，恢复由 Runtime/Recovery 完成。
            assert approval_tool.executed == 0
            report.ok("批准接口持久化决策但不直接执行工具")
            repeated = await client.post(
                f"/api/v1/approvals/{approval['id']}/approve", headers=headers
            )
            assert repeated.status_code == 200
            assert repeated.json()["data"]["status"] == "approved"
            report.ok("重复批准幂等返回 approved")
            finished = await _wait_task(client, headers, approved_task, {"completed"})
            assert approval_tool.executed == 1
            messages = await client.get(
                f"/api/v1/conversations/{conversation_id}/messages",
                params={"page_size": 100},
                headers=headers,
            )
            assistant = [
                item for item in messages.json()["data"]["items"] if item["role"] == "assistant"
            ]
            assert len(assistant) == 1
            assert assistant[0]["content"] == finished["final_answer"]
            report.ok("批准后 Runtime/Recovery 恢复执行并写最终消息")

            rejected_task = await _create_task(
                client, headers, conversation_id=conversation_id, objective="审批拒绝任务"
            )
            rejected_approval = await _pending_approval(client, headers, rejected_task)
            rejected = await client.post(
                f"/api/v1/approvals/{rejected_approval['id']}/reject",
                json={"reason": "验收拒绝"},
                headers=headers,
            )
            assert rejected.status_code == 200
            assert rejected.json()["data"]["status"] == "rejected"
            assert approval_tool.executed == 1
            report.ok("拒绝接口持久化决策且未直接执行工具")
            await _wait_task(client, headers, rejected_task, {"failed"})
            assert approval_tool.executed == 1
            messages = await client.get(
                f"/api/v1/conversations/{conversation_id}/messages",
                params={"page_size": 100},
                headers=headers,
            )
            assistant = [
                item for item in messages.json()["data"]["items"] if item["role"] == "assistant"
            ]
            assert len(assistant) == 1
            report.ok("拒绝不执行工具、任务 failed、无最终 assistant 消息")


async def main() -> int:
    base_settings = Settings()
    report = AcceptanceReport()
    temp_name: str | None = None
    checkpoints: CheckpointManager | None = None
    database: Database | None = None
    try:
        temp_name, temp_url = await _create_temp_database(base_settings)
        print(f"INFO temporary database created: {temp_name}")
        _run_module("alembic", "upgrade", "head", database_url=temp_url)
        _run_module("app.agent.checkpoint_cli", "setup", database_url=temp_url)
        settings = base_settings.model_copy(
            update={
                "database_url": temp_url,
                "runtime_enabled": True,
                "recovery_enabled": True,
                "recovery_scan_interval_seconds": 0.1,
                "dispatcher_interval_seconds": 0.05,
                "lease_ttl_seconds": 3,
                "lease_heartbeat_seconds": 1.0,
                "shutdown_timeout_seconds": 10,
                "checkpoint_pool_min_size": 1,
                "checkpoint_pool_max_size": 4,
                "checkpoint_lock_timeout_seconds": 5,
                "checkpoint_statement_timeout_seconds": 30,
                "rate_limit_enabled": False,
                "log_level": "WARNING",
            }
        )
        checkpoints = CheckpointManager(settings)
        await checkpoints.start()
        database = Database(settings)
        await database.check()

        await _run_normal(settings, checkpoints, database, report)
        await _run_approval(settings, checkpoints, database, report)
        report.ok(f"acceptance checks passed: {len(report.checks)}")
        return 0
    except Exception as exc:  # noqa: BLE001 - 验收脚本必须显式失败
        print(f"FAIL {type(exc).__name__}: {exc}")
        return 1
    finally:
        if database is not None:
            await database.dispose()
        if checkpoints is not None:
            await checkpoints.close()
        if temp_name is not None:
            await _drop_temp_database(base_settings, temp_name)
            print(f"INFO temporary database dropped: {temp_name}")


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
