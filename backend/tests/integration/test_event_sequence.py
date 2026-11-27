"""Integration tests: per-run event sequence atomicity and fencing."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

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


async def _wait_until_row_lock_waiter(engine: AsyncEngine) -> None:
    for _ in range(500):
        async with engine.connect() as conn:
            pid = (
                await conn.execute(
                    text(
                        """
                        SELECT pid FROM pg_stat_activity
                        WHERE datname = current_database()
                          AND wait_event_type = 'Lock'
                          AND pid <> pg_backend_pid()
                        LIMIT 1
                        """
                    )
                )
            ).scalar_one_or_none()
        if pid is not None:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("event append did not block on the execution run row lock")


async def test_event_fence_uses_time_after_row_lock(
    session_factory: async_sessionmaker,
    engine: AsyncEngine,
    migrated_db: str,
) -> None:
    """事件写入在行锁等待中跨过租约过期，必须拒绝。"""
    run_id = await _seed_run(session_factory)
    async with session_factory() as session:
        fence = await ExecutionRunRepository(session).acquire_lease(
            run_id, owner="A", ttl_seconds=60
        )
        assert fence is not None
        await session.commit()

    admin = await asyncpg.connect(migrated_db.replace("postgresql+asyncpg://", "postgresql://", 1))
    try:
        await admin.execute("BEGIN")
        await admin.execute("SELECT id FROM execution_runs WHERE id = $1 FOR UPDATE", run_id)

        async def append() -> None:
            async with session_factory() as session:
                await TaskEventRepository(session).append_run_event(
                    run_id=run_id,
                    event_type="run_started",
                    event_source="runtime",
                    fence=fence,
                )
                await session.commit()

        append_task = asyncio.create_task(append())
        await _wait_until_row_lock_waiter(engine)
        await admin.execute(
            "UPDATE execution_runs "
            "SET lease_expires_at = clock_timestamp() + interval '0.05 seconds' "
            "WHERE id = $1",
            run_id,
        )
        for _ in range(500):
            if await admin.fetchval(
                "SELECT clock_timestamp() > lease_expires_at FROM execution_runs WHERE id = $1",
                run_id,
            ):
                break
            await asyncio.sleep(0.005)
        else:
            raise AssertionError("lease did not expire while event append was blocked")
        await admin.execute("COMMIT")
        with pytest.raises(LeaseConflictError):
            await asyncio.wait_for(append_task, timeout=10)
    finally:
        await admin.close()

    async with session_factory() as session:
        events = await TaskEventRepository(session).list_for_run(run_id)
    assert events == []
