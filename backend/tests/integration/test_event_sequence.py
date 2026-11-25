"""Integration tests: per-run event sequence atomicity and fencing."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.exceptions import LeaseConflictError
from app.models.execution_run import ExecutionRun
from app.models.task_event import TaskEvent
from app.repositories.execution_run import ExecutionRunRepository
from app.repositories.task import TaskRepository
from app.repositories.task_event import TaskEventRepository
from app.repositories.user import UserRepository


async def _seed_run(session_factory: async_sessionmaker) -> uuid.UUID:
    async with session_factory() as session:
        user = await UserRepository(session).create(
            email=f"{uuid.uuid4()}@example.com", password_hash="h", nickname=None
        )
        task = await TaskRepository(session).create(user_id=user.id, objective="o")
        run = await ExecutionRunRepository(session).create(
            task_id=task.id, run_number=1, thread_id=str(uuid.uuid4())
        )
        await session.commit()
        return run.id


async def test_sequential_sequence_numbers(session_factory: async_sessionmaker) -> None:
    run_id = await _seed_run(session_factory)
    async with session_factory() as session:
        repo = TaskEventRepository(session)
        for _ in range(3):
            await repo.append_run_event(
                run_id=run_id, event_type="step_started", event_source="executor"
            )
        await session.commit()
        events = await repo.list_for_run(run_id)
    assert [e.sequence_number for e in events] == [1, 2, 3]


async def test_concurrent_appends_are_unique_and_contiguous(
    session_factory: async_sessionmaker,
) -> None:
    run_id = await _seed_run(session_factory)

    async def append_batch(count: int) -> None:
        async with session_factory() as session:
            repo = TaskEventRepository(session)
            for _ in range(count):
                await repo.append_run_event(
                    run_id=run_id, event_type="tool_call_started", event_source="executor"
                )
            await session.commit()

    await asyncio.gather(append_batch(5), append_batch(5))

    async with session_factory() as session:
        events = await TaskEventRepository(session).list_for_run(run_id)
        sequences = [e.sequence_number for e in events]
    assert sequences == list(range(1, 11))
    assert len(set(sequences)) == 10


async def test_duplicate_sequence_rejected_by_unique_constraint(
    session_factory: async_sessionmaker,
) -> None:
    run_id = await _seed_run(session_factory)
    async with session_factory() as session:
        await TaskEventRepository(session).append_run_event(
            run_id=run_id, event_type="a", event_source="s"
        )
        await session.commit()

    async with session_factory() as session:
        run = (await session.execute(select(ExecutionRun))).scalar_one()
        session.add(
            TaskEvent(
                task_id=run.task_id,
                run_id=run_id,
                event_type="dup",
                event_source="s",
                sequence_number=1,
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()


async def test_stale_fence_cannot_append_events(
    session_factory: async_sessionmaker,
) -> None:
    run_id = await _seed_run(session_factory)

    async with session_factory() as session:
        stale = await ExecutionRunRepository(session).acquire_lease(
            run_id, owner="A", ttl_seconds=60
        )
        await session.commit()
    assert stale is not None

    async with session_factory() as session:
        past = datetime.now(UTC) - timedelta(hours=1)
        await session.execute(
            update(ExecutionRun).where(ExecutionRun.id == run_id).values(lease_expires_at=past)
        )
        await session.commit()

    async with session_factory() as session:
        fresh = await ExecutionRunRepository(session).acquire_lease(
            run_id, owner="B", ttl_seconds=60
        )
        await session.commit()
    assert fresh is not None

    async with session_factory() as session:
        with pytest.raises(LeaseConflictError):
            await TaskEventRepository(session).append_run_event(
                run_id=run_id,
                event_type="x",
                event_source="s",
                fence=stale,
            )
        await session.rollback()

    async with session_factory() as session:
        event = await TaskEventRepository(session).append_run_event(
            run_id=run_id, event_type="x", event_source="s", fence=fresh
        )
        await session.commit()
        assert event.sequence_number == 1
