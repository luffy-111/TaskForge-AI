"""Integration tests: execution lease, fencing token, concurrency."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models.execution_run import ExecutionRun
from app.repositories.execution_run import ExecutionRunRepository
from app.repositories.task import TaskRepository
from app.repositories.user import UserRepository


async def _seed_run(session_factory: async_sessionmaker) -> uuid.UUID:
    async with session_factory() as session:
        user = await UserRepository(session).create(
            email=f"{uuid.uuid4()}@example.com", password_hash="h", nickname=None
        )
        task = await TaskRepository(session).create(user_id=user.id, objective="objective")
        run = await ExecutionRunRepository(session).create(
            task_id=task.id, run_number=1, thread_id=str(uuid.uuid4())
        )
        await session.commit()
        return run.id


async def test_second_acquisition_blocked_while_lease_valid(
    session_factory: async_sessionmaker,
) -> None:
    run_id = await _seed_run(session_factory)

    async with session_factory() as session:
        repo = ExecutionRunRepository(session)
        first = await repo.acquire_lease(run_id, owner="A", ttl_seconds=60)
        await session.commit()
    assert first is not None and first.generation == 1

    async with session_factory() as session:
        repo = ExecutionRunRepository(session)
        second = await repo.acquire_lease(run_id, owner="B", ttl_seconds=60)
        await session.commit()
    assert second is None

    async with session_factory() as session:
        run = (await session.execute(select(ExecutionRun))).scalar_one()
        assert run.execution_owner == "A"
        assert run.lease_expires_at is not None


async def test_release_allows_reacquisition_with_higher_generation(
    session_factory: async_sessionmaker,
) -> None:
    run_id = await _seed_run(session_factory)

    async with session_factory() as session:
        repo = ExecutionRunRepository(session)
        fence = await repo.acquire_lease(run_id, owner="A", ttl_seconds=60)
        assert fence is not None
        assert await repo.renew_lease(run_id, fence, ttl_seconds=120) is True
        assert await repo.release_lease(run_id, fence) is True
        await session.commit()

    async with session_factory() as session:
        repo = ExecutionRunRepository(session)
        fence2 = await repo.acquire_lease(run_id, owner="B", ttl_seconds=60)
        await session.commit()
    assert fence2 is not None and fence2.generation == 2


async def test_concurrent_acquisition_has_single_winner(
    session_factory: async_sessionmaker,
) -> None:
    run_id = await _seed_run(session_factory)

    async def try_acquire(owner: str) -> object:
        async with session_factory() as session:
            fence = await ExecutionRunRepository(session).acquire_lease(
                run_id, owner=owner, ttl_seconds=60
            )
            await session.commit()
            return fence

    fences = await asyncio.gather(try_acquire("A"), try_acquire("B"))
    assert sum(1 for fence in fences if fence is not None) == 1


async def test_stale_executor_is_fenced_out_after_takeover(
    session_factory: async_sessionmaker,
) -> None:
    run_id = await _seed_run(session_factory)

    async with session_factory() as session:
        repo = ExecutionRunRepository(session)
        stale = await repo.acquire_lease(run_id, owner="A", ttl_seconds=60)
        await session.commit()
    assert stale is not None

    # Simulate lease expiry (e.g. process crash) by forcing the deadline into the past.
    async with session_factory() as session:
        past = datetime.now(UTC) - timedelta(hours=1)
        await session.execute(
            update(ExecutionRun).where(ExecutionRun.id == run_id).values(lease_expires_at=past)
        )
        await session.commit()

    async with session_factory() as session:
        repo = ExecutionRunRepository(session)
        fresh = await repo.acquire_lease(run_id, owner="B", ttl_seconds=60)
        await session.commit()
    assert fresh is not None and fresh.generation == stale.generation + 1

    # Stale executor can no longer renew or mutate status.
    async with session_factory() as session:
        repo = ExecutionRunRepository(session)
        assert await repo.renew_lease(run_id, stale, ttl_seconds=60) is False
        assert await repo.update_status_fenced(run_id, stale, new_status="failed") is False
        assert await repo.update_status_fenced(run_id, fresh, new_status="running") is True
        await session.commit()
