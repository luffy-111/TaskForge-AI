"""Integration tests: execution lease, fencing token, concurrency."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import asyncpg
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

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


async def _wait_until_row_lock_waiter(engine: AsyncEngine) -> int:
    """等待并返回正在等待执行行锁的会话 pid，不依赖固定 sleep 猜测。"""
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
            return int(pid)
        await asyncio.sleep(0.01)
    raise AssertionError("session did not block on the execution run row lock")


async def _expire_lease_while_waiter_blocked(
    admin: asyncpg.Connection,
    engine: AsyncEngine,
    run_id: uuid.UUID,
) -> None:
    """在写者已阻塞后，将租约截止时间设到稍后，并等它真正过期再释放行锁。"""
    await _wait_until_row_lock_waiter(engine)
    await admin.execute(
        "UPDATE execution_runs SET lease_expires_at = clock_timestamp() + interval '0.05 seconds' "
        "WHERE id = $1",
        run_id,
    )
    for _ in range(500):
        expired = await admin.fetchval(
            "SELECT clock_timestamp() > lease_expires_at FROM execution_runs WHERE id = $1",
            run_id,
        )
        if expired:
            break
        await asyncio.sleep(0.005)
    else:
        raise AssertionError("lease did not expire while the writer was blocked")
    await admin.execute("COMMIT")


async def test_renew_after_lock_wait_uses_time_after_lock(
    session_factory: async_sessionmaker, engine: AsyncEngine, migrated_db: str
) -> None:
    """事务开始后等待行锁、等待期间租约过期：续约必须失败。

    回归 P2-01：使用事务开始时间 now() 会把已过期租约错误续约。
    """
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

        async def renew() -> bool:
            async with session_factory() as session:
                result = await ExecutionRunRepository(session).renew_lease(
                    run_id, fence, ttl_seconds=60
                )
                await session.commit()
                return result

        renew_task = asyncio.create_task(renew())
        await _expire_lease_while_waiter_blocked(admin, engine, run_id)
        renewed = await asyncio.wait_for(renew_task, timeout=10)
    finally:
        await admin.close()

    assert renewed is False


async def test_fenced_status_write_after_lock_wait_uses_time_after_lock(
    session_factory: async_sessionmaker, engine: AsyncEngine, migrated_db: str
) -> None:
    """状态写入同样必须在获得行锁后重新判断租约，而不是使用事务开始时间。"""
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

        async def write_status() -> bool:
            async with session_factory() as session:
                result = await ExecutionRunRepository(session).update_status_fenced(
                    run_id, fence, new_status="failed", expected_from="pending"
                )
                await session.commit()
                return result

        write_task = asyncio.create_task(write_status())
        await _expire_lease_while_waiter_blocked(admin, engine, run_id)
        written = await asyncio.wait_for(write_task, timeout=10)
    finally:
        await admin.close()

    assert written is False
    async with session_factory() as session:
        run = await session.get(ExecutionRun, run_id)
        assert run is not None and run.status == "pending"
