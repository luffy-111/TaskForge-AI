"""C-D soft-delete API contracts with real PostgreSQL."""

from __future__ import annotations

import asyncio
import uuid

from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.conversation import Conversation
from app.models.execution_run import ExecutionRun
from app.models.message import Message
from app.models.task import Task
from app.models.task_event import TaskEvent
from app.models.tool_call import ToolCall
from app.repositories.conversation import ConversationRepository


async def _auth(client: AsyncClient) -> tuple[dict[str, str], uuid.UUID]:
    email = f"delete-{uuid.uuid4().hex[:8]}@example.com"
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


async def _conversation(client: AsyncClient, headers: dict[str, str], title: str) -> str:
    response = await client.post("/api/v1/conversations", json={"title": title}, headers=headers)
    assert response.status_code == 201
    return str(response.json()["data"]["id"])


async def _task(
    client: AsyncClient,
    headers: dict[str, str],
    *,
    conversation_id: str | None = None,
    key: str | None = None,
) -> str:
    headers2 = dict(headers)
    if key:
        headers2["Idempotency-Key"] = key
    payload = {"objective": "soft delete target"}
    if conversation_id:
        payload["conversation_id"] = conversation_id
    response = await client.post("/api/v1/tasks", json=payload, headers=headers2)
    assert response.status_code == 201, response.text
    return str(response.json()["data"]["id"])


async def _make_terminal(
    factory: async_sessionmaker[AsyncSession], task_id: str, *, status: str = "completed"
) -> None:
    async with factory() as session:
        task = await session.get(Task, uuid.UUID(task_id))
        run = (
            await session.execute(
                select(ExecutionRun).where(ExecutionRun.task_id == uuid.UUID(task_id))
            )
        ).scalar_one()
        assert task is not None
        task.status = status
        task.final_answer = "kept final answer" if status == "completed" else None
        run.status = status
        await session.commit()


async def test_conversation_delete_is_idempotent_and_hides_messages(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    headers, _ = await _auth(client)
    conversation_id = await _conversation(client, headers, "待删除会话")
    assert (
        await client.get(f"/api/v1/conversations/{conversation_id}/messages", headers=headers)
    ).status_code == 200

    first = await client.delete(f"/api/v1/conversations/{conversation_id}", headers=headers)
    assert first.status_code == 204 and first.content == b""
    assert (
        await client.get(f"/api/v1/conversations/{conversation_id}", headers=headers)
    ).status_code == 404
    assert (
        await client.get(f"/api/v1/conversations/{conversation_id}/messages", headers=headers)
    ).status_code == 404
    listing = await client.get("/api/v1/conversations", headers=headers)
    assert listing.json()["data"]["total"] == 0
    again = await client.delete(f"/api/v1/conversations/{conversation_id}", headers=headers)
    assert again.status_code == 204

    async with session_factory() as session:
        row = await session.get(Conversation, uuid.UUID(conversation_id))
    assert row is not None and row.deleted_at is not None


async def test_conversation_delete_blocks_active_tasks_and_releases_when_terminal(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    headers, _ = await _auth(client)
    conversation_id = await _conversation(client, headers, "活动任务会话")
    task_id = await _task(client, headers, conversation_id=conversation_id)

    blocked = await client.delete(f"/api/v1/conversations/{conversation_id}", headers=headers)
    assert blocked.status_code == 409
    assert blocked.json()["code"] == 40902
    assert (
        await client.get(f"/api/v1/conversations/{conversation_id}", headers=headers)
    ).status_code == 200

    await _make_terminal(session_factory, task_id)
    allowed = await client.delete(f"/api/v1/conversations/{conversation_id}", headers=headers)
    assert allowed.status_code == 204
    # The historical Task remains independently visible.
    assert (await client.get(f"/api/v1/tasks/{task_id}", headers=headers)).status_code == 200


async def test_deleted_conversation_rejects_new_tasks_and_releases_quota(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    headers, user_id = await _auth(client)
    conversation_id = await _conversation(client, headers, "配额会话")
    assert (
        await client.delete(f"/api/v1/conversations/{conversation_id}", headers=headers)
    ).status_code == 204

    rejected = await client.post(
        "/api/v1/tasks",
        json={"objective": "must reject", "conversation_id": conversation_id},
        headers=headers,
    )
    assert rejected.status_code == 404
    async with session_factory() as session:
        count = int(
            (
                await session.execute(
                    select(func.count()).select_from(Task).where(Task.user_id == user_id)
                )
            ).scalar_one()
        )
    assert count == 0
    async with session_factory() as session:
        # Soft deletion must release the same active-conversation quota that
        # ConversationService.create() counts against.
        active = await ConversationRepository(session, user_id).count_active()
    assert active == 0


async def test_task_delete_contract_activity_cross_user_and_evidence(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    owner, _ = await _auth(client)
    attacker, _ = await _auth(client)
    task_id = await _task(client, owner)
    active = await client.delete(f"/api/v1/tasks/{task_id}", headers=owner)
    assert active.status_code == 409 and active.json()["code"] == 40902
    assert (await client.delete(f"/api/v1/tasks/{task_id}", headers=attacker)).status_code == 404

    await _make_terminal(session_factory, task_id)
    async with session_factory() as session:
        run_id = (
            await session.execute(
                select(ExecutionRun.id).where(ExecutionRun.task_id == uuid.UUID(task_id))
            )
        ).scalar_one()
        session.add(
            TaskEvent(
                task_id=uuid.UUID(task_id),
                run_id=run_id,
                event_type="run_completed",
                event_source="runtime",
                event_data={},
                sequence_number=1,
            )
        )
        await session.commit()

    deleted = await client.delete(f"/api/v1/tasks/{task_id}", headers=owner)
    assert deleted.status_code == 204 and deleted.content == b""
    assert (await client.get(f"/api/v1/tasks/{task_id}", headers=owner)).status_code == 404
    assert (await client.get(f"/api/v1/runs/{run_id}", headers=owner)).status_code == 404
    assert (await client.get(f"/api/v1/runs/{run_id}/steps", headers=owner)).status_code == 404
    assert (await client.get(f"/api/v1/runs/{run_id}/tool-calls", headers=owner)).status_code == 404
    listing = await client.get("/api/v1/tasks", headers=owner)
    assert listing.json()["data"]["total"] == 0
    again = await client.delete(f"/api/v1/tasks/{task_id}", headers=owner)
    assert again.status_code == 204

    async with session_factory() as session:
        task = await session.get(Task, uuid.UUID(task_id))
        run = await session.get(ExecutionRun, run_id)
        events = int(
            (
                await session.execute(
                    select(func.count()).select_from(TaskEvent).where(TaskEvent.run_id == run_id)
                )
            ).scalar_one()
        )
    assert task is not None and task.deleted_at is not None
    assert task.final_answer == "kept final answer"
    assert run is not None and run.status == "completed"
    assert events == 1


async def test_deleted_task_idempotency_replay_is_40905_and_no_duplicates(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    headers, user_id = await _auth(client)
    key = f"delete-key-{uuid.uuid4()}"
    conversation_id = await _conversation(client, headers, "删除幂等会话")
    task_id = await _task(client, headers, conversation_id=conversation_id, key=key)
    await _make_terminal(session_factory, task_id)
    assert (await client.delete(f"/api/v1/tasks/{task_id}", headers=headers)).status_code == 204

    replay = await client.post(
        "/api/v1/tasks",
        json={"objective": "soft delete target", "conversation_id": conversation_id},
        headers={**headers, "Idempotency-Key": key},
    )
    assert replay.status_code == 409 and replay.json()["code"] == 40905
    assert task_id not in replay.text

    conflict = await client.post(
        "/api/v1/tasks",
        json={"objective": "different objective"},
        headers={**headers, "Idempotency-Key": key},
    )
    assert conflict.status_code == 409 and conflict.json()["code"] == 40904

    async with session_factory() as session:
        tasks = int(
            (
                await session.execute(
                    select(func.count()).select_from(Task).where(Task.user_id == user_id)
                )
            ).scalar_one()
        )
        runs = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(ExecutionRun)
                    .join(Task, Task.id == ExecutionRun.task_id)
                    .where(Task.user_id == user_id)
                )
            ).scalar_one()
        )
        messages = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Message)
                    .where(Message.task_id == uuid.UUID(task_id))
                )
            ).scalar_one()
        )
    assert tasks == 1 and runs == 1
    assert messages == 1


async def test_conversation_delete_races_task_creation_without_leak(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    headers, user_id = await _auth(client)
    conversation_id = await _conversation(client, headers, "并发会话")
    conv_uuid = uuid.UUID(conversation_id)

    # Hold the Conversation row like the delete transaction does, then start a
    # Task creation that must wait on its locked re-read. The committed delete
    # makes the waiting creation observe deleted_at and return 404.
    async with session_factory() as blocker:
        await blocker.execute(
            select(Conversation).where(Conversation.id == conv_uuid).with_for_update()
        )
        create = asyncio.create_task(
            client.post(
                "/api/v1/tasks",
                json={"objective": "race", "conversation_id": conversation_id},
                headers=headers,
            )
        )
        await asyncio.sleep(0.3)
        row = await blocker.get(Conversation, conv_uuid)
        assert row is not None
        row.deleted_at = row.updated_at
        await blocker.commit()
        response = await asyncio.wait_for(create, timeout=10)
    assert response.status_code == 404
    async with session_factory() as session:
        count = int(
            (
                await session.execute(
                    select(func.count()).select_from(Task).where(Task.user_id == user_id)
                )
            ).scalar_one()
        )
    assert count == 0


async def test_run_detail_reports_cleared_tool_history(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    from datetime import UTC, datetime, timedelta

    from app.services.retention import ToolLogRetentionService

    headers, _ = await _auth(client)
    task_id = await _task(client, headers)
    await _make_terminal(session_factory, task_id)
    async with session_factory() as session:
        run = (
            await session.execute(
                select(ExecutionRun).where(ExecutionRun.task_id == uuid.UUID(task_id))
            )
        ).scalar_one()
        run.completed_at = datetime.now(UTC) - timedelta(days=91)
        call = ToolCall(
            run_id=run.id,
            logical_call_id="retained-call",
            tool_name="calculator",
            request_hash="e" * 64,
            input_params={"expression": "1+1"},
            status="completed",
            risk_level="low",
            requires_approval=False,
        )
        session.add(call)
        await session.commit()
        run_id = run.id
    stats = await ToolLogRetentionService(session_factory).run(apply=True)
    assert stats.deleted >= 1
    detail = await client.get(f"/api/v1/runs/{run_id}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["data"]["tool_history_status"] == "cleared"
    calls = await client.get(f"/api/v1/runs/{run_id}/tool-calls", headers=headers)
    assert calls.status_code == 200 and calls.json()["data"]["total"] == 0


async def test_conversation_delete_waits_for_inflight_finalization_then_succeeds(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    from app.models.user import User

    headers, user_id = await _auth(client)
    conversation_id = await _conversation(client, headers, "finalization race")
    task_id = await _task(client, headers, conversation_id=conversation_id)

    async with session_factory() as blocker:
        await blocker.execute(select(User).where(User.id == user_id).with_for_update(read=True))
        task = await blocker.get(Task, uuid.UUID(task_id))
        run = (
            await blocker.execute(
                select(ExecutionRun).where(ExecutionRun.task_id == uuid.UUID(task_id))
            )
        ).scalar_one()
        assert task is not None
        task.status = "completed"
        task.final_answer = "finished"
        run.status = "completed"
        deletion = asyncio.create_task(
            client.delete(f"/api/v1/conversations/{conversation_id}", headers=headers)
        )
        await asyncio.sleep(0.3)
        await blocker.commit()
        response = await asyncio.wait_for(deletion, timeout=10)
    assert response.status_code == 204
    async with session_factory() as session:
        conversation = await session.get(Conversation, uuid.UUID(conversation_id))
    assert conversation is not None and conversation.deleted_at is not None
