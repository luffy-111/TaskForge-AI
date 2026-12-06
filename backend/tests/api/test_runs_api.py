"""Run / Step / ToolCall / ToolResult API 验收（认证、隔离、分页、脱敏）。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.execution_run import ExecutionRun
from app.repositories.execution_step import ExecutionStepRepository
from app.repositories.tool_call import ToolCallRepository
from app.repositories.tool_result import ToolResultRepository

TASKS = "/api/v1/tasks"
RUNS = "/api/v1/runs"


async def _auth(client: AsyncClient) -> tuple[dict[str, str], uuid.UUID]:
    email = f"runs-{uuid.uuid4().hex[:8]}@example.com"
    assert (
        await client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": "Password123", "nickname": "u"},
        )
    ).status_code == 201
    login = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "Password123"}
    )
    assert login.status_code == 200
    data = login.json()["data"]
    return {"Authorization": f"Bearer {data['access_token']}"}, uuid.UUID(data["user"]["id"])


async def _create_task(
    client: AsyncClient, headers: dict[str, str], objective: str = "查询验收"
) -> uuid.UUID:
    response = await client.post(TASKS, json={"objective": objective}, headers=headers)
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["data"]["id"])


async def _run_for_task(
    session_factory: async_sessionmaker[AsyncSession], task_id: uuid.UUID
) -> ExecutionRun:
    async with session_factory() as session:
        run = (
            await session.execute(select(ExecutionRun).where(ExecutionRun.task_id == task_id))
        ).scalar_one()
        session.expunge(run)
        return run


async def _seed_tools(
    session_factory: async_sessionmaker[AsyncSession],
    run_id: uuid.UUID,
    *,
    expression: str = "1+1",
) -> tuple[uuid.UUID, uuid.UUID]:
    """创建一个 calculator 调用及结果，再创建一个 pending 的 time 调用。"""
    async with session_factory() as session:
        calls = ToolCallRepository(session)
        first = await calls.create(
            run_id=run_id,
            logical_call_id="calc-step",
            tool_name="calculator",
            request_hash="a" * 64,
            input_params={"expression": expression, "internal_secret": "hidden"},
            status="completed",
            risk_level="low",
        )
        second = await calls.create(
            run_id=run_id,
            logical_call_id="time-step",
            tool_name="get_current_time",
            request_hash="b" * 64,
            input_params={"timezone": "UTC"},
            status="pending",
            risk_level="low",
        )
        results = ToolResultRepository(session)
        await results.create(
            tool_call_id=first.id,
            attempt_number=1,
            outcome="succeeded",
            output_data={
                "expression": expression,
                "value": 2,
                "value_type": "int",
                "display": "2",
                "precision": "exact_integer",
                "internal_debug": "hidden",
            },
            execution_time_ms=3,
            raw_response={"provider": "hidden"},
        )
        await results.create(
            tool_call_id=first.id,
            attempt_number=2,
            outcome="failed",
            error_type="invalid_expression",
            error_message="controlled failure",
            execution_time_ms=1,
        )
        await session.commit()
        return first.id, second.id


async def test_run_list_and_detail_are_user_scoped(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    owner, _ = await _auth(client)
    attacker, _ = await _auth(client)
    task_id = await _create_task(client, owner)
    run = await _run_for_task(session_factory, task_id)

    response = await client.get(f"{TASKS}/{task_id}/runs", headers=owner)
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["total"] == 1 and data["total_pages"] == 1
    assert data["items"][0]["id"] == str(run.id)
    assert data["items"][0]["run_number"] == 1

    detail = await client.get(f"{RUNS}/{run.id}", headers=owner)
    assert detail.status_code == 200
    body = detail.json()["data"]
    assert body["task_id"] == str(task_id)
    assert body["status"] == "pending"
    assert body["token_usage"] is None
    assert set(body) == {
        "id",
        "task_id",
        "run_number",
        "status",
        "retry_count",
        "replan_count",
        "token_usage",
        "started_at",
        "completed_at",
        "tool_history_status",
    }

    assert (await client.get(f"{TASKS}/{task_id}/runs", headers=attacker)).status_code == 404
    assert (await client.get(f"{RUNS}/{run.id}", headers=attacker)).status_code == 404
    assert (await client.get(f"{RUNS}/{uuid.uuid4()}", headers=owner)).status_code == 404
    assert (await client.get(f"{TASKS}/{uuid.uuid4()}/runs", headers=owner)).status_code == 404
    assert (await client.get(f"{RUNS}/{run.id}")).status_code == 401
    assert (
        await client.get(
            f"{RUNS}/{run.id}",
            headers={"Authorization": "Bearer not-a-valid-token"},
        )
    ).status_code == 401


async def test_run_pagination_limits_and_stable_fields(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    headers, _ = await _auth(client)
    task_id = await _create_task(client, headers)
    bad_page = await client.get(f"{TASKS}/{task_id}/runs", params={"page": 0}, headers=headers)
    assert bad_page.status_code == 422
    bad_size = await client.get(
        f"{TASKS}/{task_id}/runs", params={"page_size": 101}, headers=headers
    )
    assert bad_size.status_code == 422
    page = await client.get(
        f"{TASKS}/{task_id}/runs", params={"page": 1, "page_size": 1}, headers=headers
    )
    assert page.status_code == 200
    assert page.json()["data"]["page_size"] == 1


async def test_token_usage_never_fabricates_zero(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    headers, _ = await _auth(client)
    task_id = await _create_task(client, headers)
    run = await _run_for_task(session_factory, task_id)

    async with session_factory() as session:
        row = await session.get(ExecutionRun, run.id)
        assert row is not None
        row.token_usage = {
            "input_tokens": 10,
            "output_tokens": 5,
            "total_tokens": 15,
            "usage_reported": True,
            "calls_with_usage": 1,
            "calls_without_usage": 0,
            "extra": {},
        }
        await session.commit()
    known = (await client.get(f"{RUNS}/{run.id}", headers=headers)).json()["data"]["token_usage"]
    assert known == {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    async with session_factory() as session:
        row = await session.get(ExecutionRun, run.id)
        assert row is not None
        row.token_usage = {
            "usage_reported": False,
            "calls_with_usage": 0,
            "calls_without_usage": 2,
        }
        await session.commit()
    unknown = (await client.get(f"{RUNS}/{run.id}", headers=headers)).json()["data"]["token_usage"]
    assert unknown == {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}

    async with session_factory() as session:
        row = await session.get(ExecutionRun, run.id)
        assert row is not None
        row.token_usage = {
            "input_tokens": 10,
            "output_tokens": 5,
            "total_tokens": 15,
            "usage_reported": False,
            "calls_with_usage": 1,
            "calls_without_usage": 1,
            "extra": {},
        }
        await session.commit()
    partial = (await client.get(f"{RUNS}/{run.id}", headers=headers)).json()["data"]["token_usage"]
    assert partial == {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}

    async with session_factory() as session:
        row = await session.get(ExecutionRun, run.id)
        assert row is not None
        row.token_usage = {
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "usage_reported": True,
            "calls_with_usage": 1,
            "calls_without_usage": 0,
            "extra": {},
        }
        await session.commit()
    zero = (await client.get(f"{RUNS}/{run.id}", headers=headers)).json()["data"]["token_usage"]
    assert zero == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}


async def test_steps_are_public_safe_and_scoped(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    owner, _ = await _auth(client)
    attacker, _ = await _auth(client)
    task_id = await _create_task(client, owner)
    run = await _run_for_task(session_factory, task_id)
    async with session_factory() as session:
        steps = ExecutionStepRepository(session)
        await steps.create(
            run_id=run.id,
            logical_id="second",
            plan_version=1,
            step_index=1,
            step_type="tool",
            name="第二步",
            status="completed",
            input_data={"secret": "hidden"},
        )
        await steps.create(
            run_id=run.id,
            logical_id="first",
            plan_version=1,
            step_index=0,
            step_type="reasoning",
            name="第一步",
            status="pending",
        )
        await session.commit()

    response = await client.get(f"{RUNS}/{run.id}/steps", headers=owner)
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["total"] == 2
    assert [item["logical_id"] for item in data["items"]] == ["first", "second"]
    assert set(data["items"][0]) == {
        "id",
        "logical_id",
        "plan_version",
        "step_index",
        "step_type",
        "name",
        "description",
        "status",
        "attempt_count",
        "error_message",
        "started_at",
        "completed_at",
    }
    filtered = await client.get(f"{RUNS}/{run.id}/steps", params={"plan_version": 2}, headers=owner)
    assert filtered.json()["data"]["total"] == 0
    assert (await client.get(f"{RUNS}/{run.id}/steps", headers=attacker)).status_code == 404
    assert (await client.get(f"{RUNS}/{uuid.uuid4()}/steps", headers=owner)).status_code == 404


async def test_tool_calls_and_results_hide_internal_fields(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    owner, _ = await _auth(client)
    attacker, _ = await _auth(client)
    task_id = await _create_task(client, owner)
    run = await _run_for_task(session_factory, task_id)
    call_id, pending_id = await _seed_tools(session_factory, run.id)

    calls = await client.get(f"{RUNS}/{run.id}/tool-calls", headers=owner)
    assert calls.status_code == 200
    items = calls.json()["data"]["items"]
    by_logical = {item["logical_call_id"]: item for item in items}
    assert by_logical["calc-step"]["status"] == "completed"
    assert by_logical["time-step"]["status"] == "pending"
    first = by_logical["calc-step"]
    assert set(first) == {
        "id",
        "tool_name",
        "tool_version",
        "logical_call_id",
        "status",
        "risk_level",
        "requires_approval",
        "retry_count",
        "input",
        "started_at",
        "completed_at",
    }
    assert first["input"] == {"expression": "1+1"}
    assert "request_hash" not in str(first)
    assert "hidden" not in str(first)

    results = await client.get(f"{RUNS}/{run.id}/tool-results", headers=owner)
    assert results.status_code == 200
    result_items = results.json()["data"]["items"]
    assert len(result_items) == 2
    assert result_items[0]["output"] == {
        "expression": "1+1",
        "value": 2,
        "value_type": "int",
        "display": "2",
        "precision": "exact_integer",
    }
    assert result_items[1]["error_type"] == "invalid_expression"
    assert set(result_items[0]) == {
        "id",
        "tool_call_id",
        "attempt_number",
        "outcome",
        "output",
        "error_type",
        "error_message",
        "execution_time_ms",
        "created_at",
    }
    assert "hidden" not in str(result_items)

    filtered = await client.get(
        f"{RUNS}/{run.id}/tool-results",
        params={"tool_call_id": str(call_id)},
        headers=owner,
    )
    assert filtered.json()["data"]["total"] == 2

    # 其他 Run 的合法 tool_call_id 不能作为本 Run 的过滤条件。
    other_task = await _create_task(client, owner, "other")
    other_run = await _run_for_task(session_factory, other_task)
    other_call, _ = await _seed_tools(session_factory, other_run.id)
    wrong = await client.get(
        f"{RUNS}/{run.id}/tool-results",
        params={"tool_call_id": str(other_call)},
        headers=owner,
    )
    assert wrong.status_code == 404
    assert (await client.get(f"{RUNS}/{run.id}/tool-calls", headers=attacker)).status_code == 404
    assert (
        await client.get(
            f"{RUNS}/{run.id}/tool-results",
            params={"tool_call_id": str(uuid.uuid4())},
            headers=owner,
        )
    ).status_code == 404
    assert pending_id != call_id


async def test_tool_status_expressions_cover_all_states(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    owner, _ = await _auth(client)
    task_id = await _create_task(client, owner)
    run = await _run_for_task(session_factory, task_id)
    async with session_factory() as session:
        calls = ToolCallRepository(session)
        for index, status in enumerate(("pending", "running", "completed", "failed", "uncertain")):
            await calls.create(
                run_id=run.id,
                logical_call_id=f"state-{index}",
                tool_name="calculator",
                request_hash=f"{index:064x}",
                input_params={"expression": str(index)},
                status=status,
            )
        await session.commit()

    response = await client.get(f"{RUNS}/{run.id}/tool-calls", headers=owner)
    assert response.status_code == 200
    statuses = [item["status"] for item in response.json()["data"]["items"]]
    assert set(statuses) == {"pending", "running", "completed", "failed", "uncertain"}


async def test_read_apis_never_acquire_or_renew_lease(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    headers, _ = await _auth(client)
    task_id = await _create_task(client, headers, "只读租约")
    run = await _run_for_task(session_factory, task_id)
    async with session_factory() as session:
        row = await session.get(ExecutionRun, run.id)
        assert row is not None
        row.execution_owner = "observer"
        row.lease_generation = 7
        row.lease_expires_at = datetime.now(UTC) + timedelta(minutes=5)
        await session.commit()
        before = (row.execution_owner, row.lease_generation, row.lease_expires_at)

    assert (await client.get(f"/api/v1/tasks/{task_id}/runs", headers=headers)).status_code == 200
    assert (await client.get(f"/api/v1/runs/{run.id}", headers=headers)).status_code == 200
    for suffix in ("steps", "tool-calls", "tool-results"):
        assert (
            await client.get(f"/api/v1/runs/{run.id}/{suffix}", headers=headers)
        ).status_code == 200
    async with session_factory() as session:
        row = await session.get(ExecutionRun, run.id)
    assert row is not None
    assert (row.execution_owner, row.lease_generation, row.lease_expires_at) == before


async def test_run_history_pagination_orders_by_run_number(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    headers, _ = await _auth(client)
    task_id = await _create_task(client, headers, "多 Run 历史")
    async with session_factory() as session:
        for number in (2, 3):
            session.add(
                ExecutionRun(
                    task_id=task_id,
                    run_number=number,
                    thread_id=f"tf-{task_id}-{number}-{uuid.uuid4()}",
                    status="failed",
                )
            )
        await session.commit()

    first = await client.get(
        f"/api/v1/tasks/{task_id}/runs",
        params={"page": 1, "page_size": 2},
        headers=headers,
    )
    assert first.status_code == 200
    data = first.json()["data"]
    assert data["total"] == 3 and data["total_pages"] == 2
    assert [item["run_number"] for item in data["items"]] == [1, 2]
    second = await client.get(
        f"/api/v1/tasks/{task_id}/runs",
        params={"page": 2, "page_size": 2},
        headers=headers,
    )
    assert [item["run_number"] for item in second.json()["data"]["items"]] == [3]
