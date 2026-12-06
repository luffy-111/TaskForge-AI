"""Phase 03-C cross-module acceptance (C-A through C-D working together).

These tests exercise real isolated PostgreSQL, the real services, the real
FastAPI app for API flows, and the real Runtime graph with FakeProvider where
execution is required. No external model or real business service is used.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from httpx import AsyncClient
from langgraph.checkpoint.base import empty_checkpoint
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.checkpoint import CheckpointManager
from app.agent.coordinator import ExecutionCoordinator
from app.cli.maintenance import EXIT_OK, EXIT_STATE_CONFLICT, _validated_args, run_command
from app.core.config import Settings
from app.models.approval import Approval
from app.models.execution_run import ExecutionRun
from app.models.execution_step import ExecutionStep
from app.models.message import Message
from app.models.task import Task
from app.models.task_event import TaskEvent
from app.models.tool_call import ToolCall
from app.models.tool_result import ToolResult
from app.providers.fake import FakeProvider
from app.repositories.conversation import ConversationRepository
from app.services.finalization import FinalizationService
from app.services.retention import CHECKPOINT_RETENTION_DAYS
from tests.conftest import make_settings
from tests.integration.test_agent_graph_db import (
    _handler,
    _plan_payload,
    _response,
    _step_payload,
)
from tests.integration.test_retention_db import _old, _seed_run

REGISTER = "/api/v1/auth/register"
LOGIN = "/api/v1/auth/login"
REFRESH = "/api/v1/auth/refresh"
LOGOUT = "/api/v1/auth/logout"
PASSWORD = "/api/v1/auth/password"


@pytest.fixture
def cross_settings(migrated_db: str) -> Settings:
    return make_settings(
        migrated_db,
        checkpoint_pool_min_size=1,
        checkpoint_pool_max_size=4,
        checkpoint_lock_timeout_seconds=2,
        checkpoint_statement_timeout_seconds=10,
        dispatcher_interval_seconds=0.02,
        lease_heartbeat_seconds=0.5,
        max_concurrent_tasks=5,
        max_user_concurrent=3,
    )


@pytest_asyncio.fixture
async def checkpoints(
    cross_settings: Settings, checkpoint_ready: str
) -> AsyncIterator[CheckpointManager]:
    manager = CheckpointManager(cross_settings)
    await manager.start()
    try:
        yield manager
    finally:
        await manager.close()


async def _register(client: AsyncClient, email: str | None = None) -> str:
    address = email or f"cross-{uuid.uuid4().hex[:10]}@example.com"
    response = await client.post(
        REGISTER, json={"email": address, "password": "Password123", "nickname": "cross"}
    )
    assert response.status_code == 201, response.text
    return address


async def _login(client: AsyncClient, email: str, password: str = "Password123") -> dict:
    response = await client.post(LOGIN, json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _headers(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}"}


async def _create_conversation(client: AsyncClient, headers: dict[str, str]) -> str:
    response = await client.post(
        "/api/v1/conversations", json={"title": "跨模块验收"}, headers=headers
    )
    assert response.status_code == 201, response.text
    return str(response.json()["data"]["id"])


async def _create_task(
    client: AsyncClient,
    headers: dict[str, str],
    *,
    conversation_id: str | None = None,
    key: str | None = None,
) -> str:
    payload: dict[str, object] = {"objective": "跨模块计算 (128 * 36) + 579"}
    if conversation_id:
        payload["conversation_id"] = conversation_id
    headers2 = dict(headers)
    if key:
        headers2["Idempotency-Key"] = key
    response = await client.post("/api/v1/tasks", json=payload, headers=headers2)
    assert response.status_code == 201, response.text
    return str(response.json()["data"]["id"])


async def _run_id(factory: async_sessionmaker[AsyncSession], task_id: str) -> uuid.UUID:
    async with factory() as session:
        return (
            await session.execute(
                select(ExecutionRun.id).where(ExecutionRun.task_id == uuid.UUID(task_id))
            )
        ).scalar_one()


async def _wait_task(
    factory: async_sessionmaker[AsyncSession],
    task_id: str,
    *,
    expected: str = "completed",
    limit_seconds: float = 20.0,
) -> None:
    deadline = asyncio.get_running_loop().time() + limit_seconds
    while True:
        async with factory() as session:
            status = (
                await session.execute(select(Task.status).where(Task.id == uuid.UUID(task_id)))
            ).scalar_one()
        if status == expected:
            return
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"task did not reach {expected}: {status}")
        await asyncio.sleep(0.02)


async def _execute_with_fake_provider(
    settings: Settings,
    factory: async_sessionmaker[AsyncSession],
    checkpoints: CheckpointManager,
    task_id: str,
) -> None:
    provider = FakeProvider(
        [_response(_plan_payload([_step_payload("calc", tool_args={"expression": "128*36+579"})]))]
    )
    handler = _handler(
        graph_settings=settings,
        session_factory=factory,
        checkpoint_manager=checkpoints,
        provider=provider,
    )
    coordinator = ExecutionCoordinator(
        settings=settings,
        session_factory=factory,
        handler=handler,
        finalization=FinalizationService(factory),
    )
    await coordinator.start()
    try:
        await _wait_task(factory, task_id)
    finally:
        report = await coordinator.stop()
    assert report.clean


# --------------------------------------------------------------------- scenario A
@pytest.mark.asyncio
async def test_account_lifecycle_end_to_end(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    email = await _register(client)
    login = await _login(client, email)
    user_id = str(login["user"]["id"])
    headers = _headers(login["access_token"])
    task_id = await _create_task(client, headers)

    disable = _validated_args(
        [
            "account",
            "disable-user",
            "--user-id",
            user_id,
            "--actor",
            "cross-operator",
            "--reason",
            "cross-module acceptance",
            "--apply",
        ]
    )
    code, payload = await run_command(disable, settings)
    assert code == EXIT_OK and payload["result"]["job_id"] is not None
    first_job = payload["result"]["job_id"]

    # Disabled accounts cannot keep using old Access Tokens or create work.
    assert (await client.get("/api/v1/tasks", headers=headers)).status_code == 401
    assert (
        await client.post("/api/v1/tasks", json={"objective": "must fail"}, headers=headers)
    ).status_code == 401

    # An unfinished cancellation job blocks re-enable.
    enable = _validated_args(
        [
            "account",
            "enable-user",
            "--user-id",
            user_id,
            "--actor",
            "cross-operator",
            "--reason",
            "early enable",
            "--apply",
        ]
    )
    code, payload = await run_command(enable, settings)
    assert code == EXIT_STATE_CONFLICT

    dry_jobs = _validated_args(["jobs", "run", "--user-id", user_id])
    code, payload = await run_command(dry_jobs, settings)
    assert code == EXIT_OK and payload["stats"]["jobs_due"] == 1

    apply_jobs = _validated_args(["jobs", "run", "--user-id", user_id, "--apply"])
    code, payload = await run_command(apply_jobs, settings)
    assert code == EXIT_OK and payload["stats"]["jobs_completed"] == 1
    assert payload["stats"]["tasks_cancelled"] == 1
    async with session_factory() as session:
        task = await session.get(Task, uuid.UUID(task_id))
    assert task is not None and task.status == "cancelled"

    code, payload = await run_command(enable, settings)
    assert code == EXIT_OK
    assert payload["result"]["new_status"] == "active"

    # Old credentials stay invalid after re-enable; a fresh login works.
    assert (await client.get("/api/v1/tasks", headers=headers)).status_code == 401
    fresh = await _login(client, email)
    fresh_headers = _headers(fresh["access_token"])
    assert (await client.get("/api/v1/tasks", headers=fresh_headers)).status_code == 200
    new_task = await _create_task(client, fresh_headers)
    assert new_task

    # A new disable cycle is independent from the completed old job.
    code, payload = await run_command(disable, settings)
    assert code == EXIT_OK and payload["result"]["job_id"] != first_job
    second_job = payload["result"]["job_id"]
    code, _ = await run_command(apply_jobs, settings)
    assert code == EXIT_OK
    code, _ = await run_command(enable, settings)
    assert code == EXIT_OK
    async with session_factory() as session:
        job_ids = {
            str(row)
            for row in (
                await session.execute(
                    select(ExecutionRun.id).where(ExecutionRun.task_id == uuid.UUID(new_task))
                )
            ).scalars()
        }
    assert job_ids  # the fresh task keeps its initial Run
    assert second_job != first_job


# --------------------------------------------------------------------- scenario B
@pytest.mark.asyncio
async def test_auth_session_family_and_password_change(
    client: AsyncClient,
) -> None:
    email = await _register(client)
    first = await _login(client, email)
    second = await _login(client, email)

    rotated = await client.post(REFRESH, json={"refresh_token": first["refresh_token"]})
    assert rotated.status_code == 200
    rotated_data = rotated.json()["data"]
    assert rotated_data["refresh_token"] != first["refresh_token"]

    logout = await client.post(LOGOUT, json={"refresh_token": rotated_data["refresh_token"]})
    assert logout.status_code == 200
    # The first family is revoked; the second device family is untouched.
    assert (
        await client.post(REFRESH, json={"refresh_token": rotated_data["refresh_token"]})
    ).status_code == 401
    assert (
        await client.post(REFRESH, json={"refresh_token": second["refresh_token"]})
    ).status_code == 200
    assert (
        await client.post(REFRESH, json={"refresh_token": first["refresh_token"]})
    ).status_code == 401

    change = await client.post(
        PASSWORD,
        json={"old_password": "Password123", "new_password": "NewPassword456"},
        headers=_headers(second["access_token"]),
    )
    assert change.status_code == 200

    # Password change revokes every family and invalidates old Access Tokens.
    assert (
        await client.post(REFRESH, json={"refresh_token": second["refresh_token"]})
    ).status_code == 401
    assert (
        await client.get("/api/v1/tasks", headers=_headers(second["access_token"]))
    ).status_code == 401
    assert (
        await client.post(LOGIN, json={"email": email, "password": "Password123"})
    ).status_code == 401
    relogin = await _login(client, email, password="NewPassword456")
    assert relogin["access_token"]


# --------------------------------------------------------------------- scenario C
@pytest.mark.asyncio
async def test_delete_idempotency_after_fake_provider_execution(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    cross_settings: Settings,
    checkpoints: CheckpointManager,
) -> None:
    email = await _register(client)
    login = await _login(client, email)
    user_id = uuid.UUID(str(login["user"]["id"]))
    headers = _headers(login["access_token"])
    conversation_id = await _create_conversation(client, headers)
    key = f"cross-key-{uuid.uuid4()}"
    task_id = await _create_task(client, headers, conversation_id=conversation_id, key=key)

    await _execute_with_fake_provider(cross_settings, session_factory, checkpoints, task_id)
    run_id = await _run_id(session_factory, task_id)

    # An active task cannot be deleted.
    active_task = await _create_task(client, headers, conversation_id=conversation_id)
    blocked = await client.delete(f"/api/v1/tasks/{active_task}", headers=headers)
    assert blocked.status_code == 409 and blocked.json()["code"] == 40902
    assert (await client.delete(f"/api/v1/tasks/{active_task}", headers=headers)).status_code == 409
    # Clean up the active task through the real cancel path before conversation delete.
    assert (
        await client.post(f"/api/v1/tasks/{active_task}/cancel", headers=headers)
    ).status_code == 200

    async with session_factory() as session:
        before = await session.get(Task, uuid.UUID(task_id))
        events_before = int(
            (
                await session.execute(
                    select(func.count()).select_from(TaskEvent).where(TaskEvent.run_id == run_id)
                )
            ).scalar_one()
        )
        messages_before = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Message)
                    .where(Message.task_id == uuid.UUID(task_id))
                )
            ).scalar_one()
        )
    assert before is not None and before.status == "completed" and before.final_answer
    assert events_before > 0 and messages_before == 2
    async with session_factory() as session:
        user_messages_before = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Message)
                    .where(Message.task_id == uuid.UUID(task_id), Message.role == "user")
                )
            ).scalar_one()
        )
    assert user_messages_before == 1

    deleted = await client.delete(f"/api/v1/tasks/{task_id}", headers=headers)
    assert deleted.status_code == 204 and deleted.content == b""
    assert (await client.delete(f"/api/v1/tasks/{task_id}", headers=headers)).status_code == 204
    assert (await client.get(f"/api/v1/tasks/{task_id}", headers=headers)).status_code == 404
    assert (await client.get(f"/api/v1/runs/{run_id}", headers=headers)).status_code == 404
    assert (
        await client.get(f"/api/v1/runs/{run_id}/tool-calls", headers=headers)
    ).status_code == 404

    replay = await client.post(
        "/api/v1/tasks",
        json={
            "objective": "跨模块计算 (128 * 36) + 579",
            "conversation_id": conversation_id,
        },
        headers={**headers, "Idempotency-Key": key},
    )
    assert replay.status_code == 409 and replay.json()["code"] == 40905
    conflict = await client.post(
        "/api/v1/tasks",
        json={"objective": "different", "conversation_id": conversation_id},
        headers={**headers, "Idempotency-Key": key},
    )
    assert conflict.status_code == 409 and conflict.json()["code"] == 40904

    async with session_factory() as session:
        task = await session.get(Task, uuid.UUID(task_id))
        run = await session.get(ExecutionRun, run_id)
        events_after = int(
            (
                await session.execute(
                    select(func.count()).select_from(TaskEvent).where(TaskEvent.run_id == run_id)
                )
            ).scalar_one()
        )
        messages_after = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Message)
                    .where(Message.task_id == uuid.UUID(task_id))
                )
            ).scalar_one()
        )
        steps = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(ExecutionStep)
                    .where(ExecutionStep.run_id == run_id)
                )
            ).scalar_one()
        )
        tasks_for_key = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Task)
                    .where(Task.user_id == user_id, Task.id == uuid.UUID(task_id))
                )
            ).scalar_one()
        )
    assert task is not None and task.deleted_at is not None and task.final_answer
    assert run is not None and run.status == "completed"
    assert events_after == events_before and messages_after == messages_before == 2
    async with session_factory() as session:
        user_messages_after = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Message)
                    .where(Message.task_id == uuid.UUID(task_id), Message.role == "user")
                )
            ).scalar_one()
        )
    assert user_messages_after == 1
    assert steps > 0 and tasks_for_key == 1

    # Conversation quota is released once no active task remains.
    assert (
        await client.delete(f"/api/v1/conversations/{conversation_id}", headers=headers)
    ).status_code == 204
    async with session_factory() as session:
        assert await ConversationRepository(session, user_id).count_active() == 0


# --------------------------------------------------------------------- scenario D
@pytest.mark.asyncio
async def test_retention_cli_sse_and_rest_authority(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    email = await _register(client)
    login = await _login(client, email)
    headers = _headers(login["access_token"])
    task_id = await _create_task(client, headers)
    run_id = await _run_id(session_factory, task_id)
    async with session_factory() as session:
        task = await session.get(Task, uuid.UUID(task_id))
        run = await session.get(ExecutionRun, run_id)
        assert task is not None and run is not None
        task.status = "completed"
        task.final_answer = "kept answer"
        run.status = "completed"
        run.last_event_sequence = 2
        run.completed_at = _old(91)
        session.add_all(
            [
                TaskEvent(
                    task_id=task.id,
                    run_id=run.id,
                    event_type="plan_created",
                    event_source="runtime",
                    event_data={},
                    sequence_number=1,
                ),
                TaskEvent(
                    task_id=task.id,
                    run_id=run.id,
                    event_type="run_completed",
                    event_source="runtime",
                    event_data={},
                    sequence_number=2,
                ),
            ]
        )
        free_call = ToolCall(
            run_id=run.id,
            logical_call_id="free-call",
            tool_name="calculator",
            request_hash="a" * 64,
            input_params={"expression": "1+1"},
            status="completed",
            risk_level="low",
            requires_approval=False,
        )
        protected_call = ToolCall(
            run_id=run.id,
            logical_call_id="protected-call",
            tool_name="calculator",
            request_hash="b" * 64,
            input_params={"expression": "2+2"},
            status="completed",
            risk_level="low",
            requires_approval=False,
        )
        session.add_all([free_call, protected_call])
        await session.flush()
        session.add_all(
            [
                ToolResult(
                    tool_call_id=free_call.id,
                    attempt_number=1,
                    outcome="succeeded",
                    output_data={"result": 2},
                ),
                ToolResult(
                    tool_call_id=protected_call.id,
                    attempt_number=1,
                    outcome="succeeded",
                    output_data={"result": 4},
                ),
                Approval(
                    task_id=task.id,
                    run_id=run.id,
                    user_id=uuid.UUID(str(login["user"]["id"])),
                    tool_call_id=protected_call.id,
                    approval_type="tool",
                    title="approval",
                    risk_level="low",
                    request_hash=protected_call.request_hash,
                    status="approved",
                    decided_at=datetime.now(UTC),
                    expires_at=datetime.now(UTC) + timedelta(days=1),
                ),
            ]
        )
        await session.commit()

    # Dry Run must not change business state.
    dry_events = _validated_args(["retention", "events"])
    code, payload = await run_command(dry_events, settings)
    assert code == EXIT_OK and payload["mode"] == "dry_run"
    async with session_factory() as session:
        run = await session.get(ExecutionRun, run_id)
        assert run is not None and run.event_history_floor == 0
        assert (
            await session.execute(
                select(func.count()).select_from(TaskEvent).where(TaskEvent.run_id == run_id)
            )
        ).scalar_one() == 2

    code, payload = await run_command(_validated_args(["retention", "events", "--apply"]), settings)
    assert code == EXIT_OK and payload["stats"]["deleted"] >= 1
    code, payload = await run_command(
        _validated_args(["retention", "tool-logs", "--apply"]), settings
    )
    assert code == EXIT_OK
    async with session_factory() as session:
        run = await session.get(ExecutionRun, run_id)
        remaining = list(
            (await session.execute(select(ToolCall).where(ToolCall.run_id == run_id))).scalars()
        )
    assert run is not None and run.event_history_floor == 3
    assert len(remaining) == 1 and remaining[0].logical_call_id == "protected-call"

    # REST remains authoritative and reports the truthful tool history status.
    detail = await client.get(f"/api/v1/runs/{run_id}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["data"]["tool_history_status"] == "partial"
    task_detail = await client.get(f"/api/v1/tasks/{task_id}", headers=headers)
    assert task_detail.status_code == 200
    assert task_detail.json()["data"]["final_answer"] == "kept answer"

    # SSE reports finite history expiry with no fabricated terminal event.
    stream = await client.get(f"/api/v1/runs/{run_id}/stream", headers=headers)
    assert stream.status_code == 200
    assert "event: history_expired" in stream.text
    assert "task_completed" not in stream.text
    assert "task_failed" not in stream.text


@pytest.mark.asyncio
async def test_checkpoint_retention_cli_uses_official_delete(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    checkpoints: CheckpointManager,
) -> None:
    _, _, run_id, _ = await _seed_run(session_factory, terminal=False)
    async with session_factory() as session:
        run = await session.get(ExecutionRun, run_id)
        task = await session.get(Task, run.task_id)
        assert run is not None and task is not None
        run.execution_owner = "cross-ret"
        run.lease_generation = 1
        run.lease_expires_at = datetime.now(UTC) + timedelta(minutes=5)
        await session.commit()
        thread_id = run.thread_id
    from app.repositories.execution_run import LeaseFence

    saver = checkpoints.fenced(
        run_id=run_id,
        thread_id=thread_id,
        fence=LeaseFence(owner="cross-ret", generation=1),
    )
    checkpoint = empty_checkpoint()
    checkpoint["channel_values"] = {"value": 1}
    checkpoint["channel_versions"] = {"value": 1}
    await saver.aput(
        {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}},
        checkpoint,
        {"source": "loop", "step": 0},
        {"value": 1},
    )
    async with session_factory() as session:
        run = await session.get(ExecutionRun, run_id)
        task = await session.get(Task, run.task_id)
        assert run is not None and task is not None
        run.status = "completed"
        run.completed_at = _old(CHECKPOINT_RETENTION_DAYS + 1)
        run.execution_owner = None
        run.lease_expires_at = None
        task.status = "completed"
        task.final_answer = "kept"
        await session.commit()

    code, payload = await run_command(
        _validated_args(["retention", "checkpoints", "--apply"]), settings
    )
    assert code == EXIT_OK and payload["stats"]["deleted"] >= 1
    async with session_factory() as session:
        run = await session.get(ExecutionRun, run_id)
    assert run is not None and run.checkpoint_deleted_at is not None
    async with checkpoints.pool.connection() as conn:
        row = await (
            await conn.execute(
                "SELECT count(*) AS n FROM checkpoints WHERE thread_id = %s", (thread_id,)
            )
        ).fetchone()
    assert row is not None and row["n"] == 0

    # Repeating the maintenance command is idempotent.
    code, payload = await run_command(
        _validated_args(["retention", "checkpoints", "--apply"]), settings
    )
    assert code == EXIT_OK and payload["stats"]["deleted"] == 0


# --------------------------------------------------------------------- scenario E
@pytest.mark.asyncio
async def test_concurrent_job_consumers_cancel_once(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    email = await _register(client)
    login = await _login(client, email)
    user_id = str(login["user"]["id"])
    headers = _headers(login["access_token"])
    task_id = await _create_task(client, headers)
    code, _ = await run_command(
        _validated_args(
            [
                "account",
                "disable-user",
                "--user-id",
                user_id,
                "--actor",
                "cross-operator",
                "--reason",
                "concurrent consumption",
                "--apply",
            ]
        ),
        settings,
    )
    assert code == EXIT_OK

    args = _validated_args(["jobs", "run", "--user-id", user_id, "--apply"])
    first, second = await asyncio.gather(run_command(args, settings), run_command(args, settings))
    assert first[0] == EXIT_OK and second[0] == EXIT_OK
    assert first[1]["stats"]["tasks_cancelled"] + second[1]["stats"]["tasks_cancelled"] == 1
    async with session_factory() as session:
        task = await session.get(Task, uuid.UUID(task_id))
    assert task is not None and task.status == "cancelled"


@pytest.mark.asyncio
async def test_concurrent_retention_commands_delete_once(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    _, _, run_id, _ = await _seed_run(session_factory, age_days=91, events=3)
    args = _validated_args(["retention", "events", "--apply", "--batch-size", "5"])
    first, second = await asyncio.gather(run_command(args, settings), run_command(args, settings))
    assert first[0] == EXIT_OK and second[0] == EXIT_OK
    assert first[1]["stats"]["deleted_rows"] + second[1]["stats"]["deleted_rows"] == 3
    async with session_factory() as session:
        run = await session.get(ExecutionRun, run_id)
        count = (
            await session.execute(
                select(func.count()).select_from(TaskEvent).where(TaskEvent.run_id == run_id)
            )
        ).scalar_one()
    assert run is not None and run.event_history_floor == 4
    assert count == 0
