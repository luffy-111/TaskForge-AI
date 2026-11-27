"""Real PostgreSQL checkpoint tests, including atomic lease fencing.

Every test uses the genuine psycopg pool and LangGraph saver against pgserver.
No memory saver is used as a substitute.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any, TypedDict

import asyncpg
import psycopg
import pytest
import pytest_asyncio
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.graph import END, START, StateGraph
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.agent.checkpoint import (
    CheckpointBusyError,
    CheckpointDisabledError,
    CheckpointFenceError,
    CheckpointManager,
    CheckpointSchemaError,
    CheckpointThreadMismatchError,
)
from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.repositories.execution_run import ExecutionRunRepository, LeaseFence
from app.repositories.user import UserRepository
from tests.conftest import make_settings


class CounterState(TypedDict, total=False):
    value: int


def _counter_graph(saver: Any) -> Any:
    builder = StateGraph(CounterState)
    builder.add_node("inc", lambda state: {"value": int(state.get("value", 0)) + 1})
    builder.add_edge(START, "inc")
    builder.add_edge("inc", END)
    return builder.compile(checkpointer=saver)


def _config(thread_id: str, checkpoint_id: str | None = None) -> dict[str, Any]:
    configurable: dict[str, Any] = {"thread_id": thread_id, "checkpoint_ns": ""}
    if checkpoint_id:
        configurable["checkpoint_id"] = checkpoint_id
    return {"configurable": configurable}


def _checkpoint(value: int) -> Any:
    checkpoint = empty_checkpoint()
    checkpoint["channel_values"] = {"value": value}
    checkpoint["channel_versions"] = {"value": 1}
    return checkpoint


@pytest_asyncio.fixture
async def empty_database(pg_uri: str) -> AsyncIterator[str]:
    """An isolated database with no business or checkpoint schema."""
    raw_admin = pg_uri.replace("postgresql+asyncpg://", "postgresql://", 1)
    admin = await asyncpg.connect(raw_admin)
    name = f"tf_empty_{uuid.uuid4().hex[:12]}"
    await admin.execute(f'CREATE DATABASE "{name}"')
    db_url = make_url(pg_uri).set(database=name).render_as_string(hide_password=False)
    try:
        yield db_url
    finally:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


async def test_missing_schema_fails_startup_without_ddl(empty_database: str) -> None:
    manager = CheckpointManager(make_settings(empty_database, checkpoint_pool_min_size=1))
    with pytest.raises(CheckpointSchemaError, match="checkpoint_cli setup"):
        await manager.start()
    # Failed startup closes the pool instead of leaving a half-open manager.
    with pytest.raises(CheckpointDisabledError):
        _ = manager.pool
    conn = await asyncpg.connect(_raw(empty_database))
    try:
        assert await conn.fetchval("SELECT to_regclass('checkpoints')") is None
    finally:
        await conn.close()


async def test_setup_on_startup_is_explicit_and_idempotent(empty_database: str) -> None:
    settings = make_settings(
        empty_database,
        checkpoint_pool_min_size=1,
        checkpoint_setup_on_startup=True,
    )
    manager = CheckpointManager(settings)
    await manager.start()
    try:
        await manager.check()
        await manager.setup()
    finally:
        await manager.close()
    conn = await asyncpg.connect(_raw(empty_database))
    try:
        for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
            assert await conn.fetchval("SELECT to_regclass($1)", table) is not None
    finally:
        await conn.close()


def _raw(dsn: str) -> str:
    return dsn.replace("postgresql+asyncpg://", "postgresql://", 1)


@pytest_asyncio.fixture
async def checkpoint_manager(
    migrated_db: str, checkpoint_ready: str
) -> AsyncIterator[CheckpointManager]:
    settings = make_settings(
        migrated_db,
        checkpoint_pool_min_size=1,
        checkpoint_pool_max_size=4,
        checkpoint_lock_timeout_seconds=2,
        checkpoint_statement_timeout_seconds=10,
    )
    manager = CheckpointManager(settings)
    await manager.start()
    try:
        yield manager
    finally:
        await manager.close()


async def _create_run(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    status: str = "running",
    ttl_seconds: int = 60,
    owner: str = "worker-a",
) -> tuple[uuid.UUID, str, LeaseFence]:
    async with session_factory() as session:
        user = await UserRepository(session).create(
            email=f"cp-{uuid.uuid4().hex}@example.com", password_hash="h", nickname=None
        )
        task = Task(user_id=user.id, objective="checkpoint test", status="pending")
        session.add(task)
        await session.flush()
        run = ExecutionRun(
            task_id=task.id,
            run_number=1,
            thread_id=f"tf-{task.id}-{uuid.uuid4()}",
            status=status,
        )
        session.add(run)
        await session.flush()
        fence = await ExecutionRunRepository(session).acquire_lease(
            run.id, owner=owner, ttl_seconds=ttl_seconds
        )
        assert fence is not None
        await session.commit()
        return run.id, run.thread_id, fence


async def _count(engine: AsyncEngine, table: str, thread_id: str) -> int:
    async with engine.connect() as conn:
        result = await conn.execute(
            text(f"SELECT count(*) FROM {table} WHERE thread_id = :thread_id"),  # noqa: S608
            {"thread_id": thread_id},
        )
        return int(result.scalar_one())


async def test_manager_requires_start_before_pool_use(migrated_db: str) -> None:
    manager = CheckpointManager(make_settings(migrated_db))
    with pytest.raises(CheckpointDisabledError):
        _ = manager.pool


async def test_enabled_manager_verifies_schema_and_handles_lifecycle(
    migrated_db: str, checkpoint_ready: str
) -> None:
    manager = CheckpointManager(make_settings(migrated_db, checkpoint_pool_min_size=1))
    await manager.start()
    await manager.check()
    await manager.close()
    await manager.close()


async def test_setup_is_idempotent_and_serialised(migrated_db: str, checkpoint_ready: str) -> None:
    settings = make_settings(migrated_db, checkpoint_pool_min_size=1, checkpoint_pool_max_size=2)
    managers = [CheckpointManager(settings), CheckpointManager(settings)]
    for manager in managers:
        await manager.start()
    try:
        await asyncio.gather(*(manager.setup() for manager in managers))
        await asyncio.gather(*(manager.setup() for manager in managers))
        async with managers[0].pool.connection() as conn:
            row = await (
                await conn.execute("SELECT count(*) AS n FROM checkpoint_migrations")
            ).fetchone()
            assert row is not None and row["n"] > 0
    finally:
        for manager in managers:
            await manager.close()


async def test_real_graph_checkpoint_roundtrip_and_reopen(
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
    engine: AsyncEngine,
    migrated_db: str,
) -> None:
    run_id, thread_id, fence = await _create_run(session_factory)
    saver = checkpoint_manager.fenced(run_id=run_id, thread_id=thread_id, fence=fence)
    graph = _counter_graph(saver)
    result = await graph.ainvoke({"value": 0}, _config(thread_id))
    assert result["value"] == 1
    assert await _count(engine, "checkpoints", thread_id) >= 1
    assert await _count(engine, "checkpoint_writes", thread_id) >= 1

    # New manager, new pool, same fence: state must come from PostgreSQL.
    settings = make_settings(migrated_db, checkpoint_pool_min_size=1)
    reopened = CheckpointManager(settings)
    await reopened.start()
    try:
        reader = reopened.fenced(run_id=run_id, thread_id=thread_id, fence=fence)
        tuple_ = await reader.aget_tuple(_config(thread_id))
        assert tuple_ is not None
        assert tuple_.checkpoint["channel_values"]["value"] == 1
    finally:
        await reopened.close()


async def test_aput_and_aput_writes_persist(
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
    engine: AsyncEngine,
) -> None:
    run_id, thread_id, fence = await _create_run(session_factory)
    saver = checkpoint_manager.fenced(run_id=run_id, thread_id=thread_id, fence=fence)
    metadata = {"source": "loop", "step": 1, "parents": {}}
    next_config = await saver.aput(_config(thread_id), _checkpoint(7), metadata, {"value": 1})
    await saver.aput_writes(next_config, [("value", "written")], "task-1")

    stored = await saver.aget_tuple(next_config)
    assert stored is not None
    assert stored.checkpoint["channel_values"]["value"] == 7
    assert any(write[1] == "value" for write in stored.pending_writes)


async def test_thread_isolation_and_forbidden_management(
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    run_id, thread_id, fence = await _create_run(session_factory)
    saver = checkpoint_manager.fenced(run_id=run_id, thread_id=thread_id, fence=fence)
    await saver.aput(_config(thread_id), _checkpoint(1), {"source": "loop", "step": 0}, {})

    other = _config(f"other-{uuid.uuid4()}")
    with pytest.raises(CheckpointThreadMismatchError):
        await saver.aget_tuple(other)
    with pytest.raises(CheckpointThreadMismatchError):
        await saver.aget(other)
    with pytest.raises(CheckpointThreadMismatchError):
        await saver.aget_delta_channel_history(config=other, channels=["value"])
    with pytest.raises(CheckpointThreadMismatchError):
        async for _ in saver.alist(None):
            pass
    with pytest.raises(PermissionError):
        await saver.adelete_thread(thread_id)
    with pytest.raises(PermissionError):
        await saver.aprune([thread_id])
    with pytest.raises(PermissionError):
        await saver.adelete_for_runs(["run"])
    with pytest.raises(PermissionError):
        await saver.acopy_thread(thread_id, "x")
    with pytest.raises(PermissionError):
        saver.setup()
    with pytest.raises(PermissionError):
        saver.put({}, {}, {}, {})


async def test_expired_lease_and_terminal_run_reject_writes(
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    run_id, thread_id, fence = await _create_run(session_factory)
    saver = checkpoint_manager.fenced(run_id=run_id, thread_id=thread_id, fence=fence)

    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE execution_runs SET lease_expires_at = now() - interval '1 second' "
                "WHERE id = :id"
            ),
            {"id": run_id},
        )
        await session.commit()
    with pytest.raises(CheckpointFenceError, match="expired"):
        await saver.aput(_config(thread_id), _checkpoint(1), {"source": "loop", "step": 0}, {})

    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE execution_runs SET status = 'completed', "
                "lease_expires_at = now() + interval '1 hour' WHERE id = :id"
            ),
            {"id": run_id},
        )
        await session.commit()
    with pytest.raises(CheckpointFenceError, match="not active"):
        await saver.aput(_config(thread_id), _checkpoint(2), {"source": "loop", "step": 0}, {})


async def test_owner_and_generation_mismatch_reject_writes(
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    run_id, thread_id, fence = await _create_run(session_factory)
    wrong_owner = checkpoint_manager.fenced(
        run_id=run_id,
        thread_id=thread_id,
        fence=LeaseFence(owner="worker-b", generation=fence.generation),
    )
    with pytest.raises(CheckpointFenceError, match="owner"):
        await wrong_owner.aput(
            _config(thread_id), _checkpoint(1), {"source": "loop", "step": 0}, {}
        )

    wrong_generation = checkpoint_manager.fenced(
        run_id=run_id,
        thread_id=thread_id,
        fence=LeaseFence(owner=fence.owner, generation=fence.generation + 1),
    )
    with pytest.raises(CheckpointFenceError, match="generation"):
        await wrong_generation.aput(
            _config(thread_id), _checkpoint(1), {"source": "loop", "step": 0}, {}
        )


async def test_takeover_first_then_old_writer_rejected(
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    run_id, thread_id, fence = await _create_run(session_factory)
    saver = checkpoint_manager.fenced(run_id=run_id, thread_id=thread_id, fence=fence)

    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE execution_runs SET execution_owner = 'worker-b', "
                "lease_generation = lease_generation + 1, "
                "lease_expires_at = now() + interval '1 hour' WHERE id = :id"
            ),
            {"id": run_id},
        )
        await session.commit()

    with pytest.raises(CheckpointFenceError, match="owner|generation"):
        await saver.aput(_config(thread_id), _checkpoint(1), {"source": "loop", "step": 0}, {})


async def _wait_until_any_row_lock_waiter(engine: AsyncEngine) -> None:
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
    raise AssertionError("checkpoint write did not block on the execution run row lock")


async def test_fence_rechecks_lease_after_waiting_for_row_lock(
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
    engine: AsyncEngine,
    migrated_db: str,
) -> None:
    """Checkpoint 事务在行锁等待中跨过租约过期，必须拒绝写入。"""
    run_id, thread_id, fence = await _create_run(session_factory)
    saver = checkpoint_manager.fenced(run_id=run_id, thread_id=thread_id, fence=fence)
    admin = await asyncpg.connect(migrated_db.replace("postgresql+asyncpg://", "postgresql://", 1))
    try:
        await admin.execute("BEGIN")
        await admin.execute("SELECT id FROM execution_runs WHERE id = $1 FOR UPDATE", run_id)
        write_task = asyncio.create_task(
            saver.aput(_config(thread_id), _checkpoint(21), {"source": "loop", "step": 0}, {})
        )
        await _wait_until_any_row_lock_waiter(engine)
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
            raise AssertionError("lease did not expire while checkpoint write was blocked")
        await admin.execute("COMMIT")
        with pytest.raises(CheckpointFenceError, match="expired"):
            await asyncio.wait_for(write_task, timeout=10)
    finally:
        await admin.close()

    assert await _count(engine, "checkpoints", thread_id) == 0


async def _wait_until_lock_waiting(engine: AsyncEngine, pid: int) -> None:
    for _ in range(500):
        async with engine.connect() as conn:
            result = await conn.execute(
                text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"),
                {"pid": pid},
            )
            row = result.first()
        if row is not None and row[0] == "Lock":
            return
        await asyncio.sleep(0.01)
    raise AssertionError("takeover did not block on the execution run row lock")


async def test_inflight_write_blocks_takeover_then_stale_writer_rejected(
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
    engine: AsyncEngine,
    migrated_db: str,
) -> None:
    """Deterministic barrier: observe pg_stat_activity waiting on the row lock."""
    run_id, thread_id, fence = await _create_run(session_factory)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def hook() -> None:
        entered.set()
        await release.wait()

    saver = checkpoint_manager.fenced(
        run_id=run_id, thread_id=thread_id, fence=fence, fence_hook=hook
    )
    write_task = asyncio.create_task(
        saver.aput(_config(thread_id), _checkpoint(11), {"source": "loop", "step": 0}, {})
    )
    await asyncio.wait_for(entered.wait(), timeout=10)

    raw_dsn = migrated_db.replace("postgresql+asyncpg://", "postgresql://", 1)
    takeover_conn = await asyncpg.connect(raw_dsn)
    takeover_pid = int(await takeover_conn.fetchval("SELECT pg_backend_pid()"))
    takeover_task = asyncio.create_task(
        takeover_conn.execute(
            "UPDATE execution_runs SET execution_owner = 'worker-b', "
            "lease_generation = lease_generation + 1, "
            "lease_expires_at = now() + interval '1 hour' WHERE id = $1",
            run_id,
        )
    )
    try:
        await _wait_until_lock_waiting(engine, takeover_pid)
        assert not write_task.done()
        release.set()
        await asyncio.wait_for(write_task, timeout=10)
        await asyncio.wait_for(takeover_task, timeout=10)
    finally:
        release.set()
        if not takeover_task.done():
            takeover_task.cancel()
        await takeover_conn.close()

    # Linearisation: the fenced write committed before takeover completed.
    assert await _count(engine, "checkpoints", thread_id) == 1
    with pytest.raises(CheckpointFenceError, match="owner|generation"):
        await saver.aput(_config(thread_id), _checkpoint(12), {"source": "loop", "step": 1}, {})


async def test_aput_writes_uses_same_fence(
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    run_id, thread_id, fence = await _create_run(session_factory)
    saver = checkpoint_manager.fenced(run_id=run_id, thread_id=thread_id, fence=fence)
    config = _config(thread_id, checkpoint_id=str(uuid.uuid4()))
    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE execution_runs SET execution_owner = 'worker-b', "
                "lease_generation = lease_generation + 1, "
                "lease_expires_at = now() + interval '1 hour' WHERE id = :id"
            ),
            {"id": run_id},
        )
        await session.commit()
    with pytest.raises(CheckpointFenceError):
        await saver.aput_writes(config, [("value", "x")], "task-1")


async def test_write_failure_rolls_back_official_saver_rows(
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
    engine: AsyncEngine,
) -> None:
    run_id, thread_id, fence = await _create_run(session_factory)
    saver = checkpoint_manager.fenced(run_id=run_id, thread_id=thread_id, fence=fence)

    async with engine.begin() as conn:
        await conn.execute(
            text(
                """
                CREATE OR REPLACE FUNCTION tf_force_checkpoint_failure()
                RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    RAISE EXCEPTION 'forced checkpoint failure';
                END;
                $$
                """
            )
        )
        await conn.execute(
            text(
                "CREATE TRIGGER tf_force_checkpoint_failure_trg "
                "BEFORE INSERT ON checkpoints FOR EACH ROW "
                "EXECUTE FUNCTION tf_force_checkpoint_failure()"
            )
        )
    try:
        with pytest.raises(psycopg.errors.RaiseException, match="forced checkpoint failure"):
            await saver.aput(_config(thread_id), _checkpoint(9), {"source": "loop", "step": 0}, {})
        assert await _count(engine, "checkpoints", thread_id) == 0
        assert await _count(engine, "checkpoint_blobs", thread_id) == 0
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                text("DROP TRIGGER IF EXISTS tf_force_checkpoint_failure_trg ON checkpoints")
            )
            await conn.execute(text("DROP FUNCTION IF EXISTS tf_force_checkpoint_failure()"))


async def test_busy_fence_maps_to_retryable_error(
    session_factory: async_sessionmaker[AsyncSession],
    migrated_db: str,
) -> None:
    run_id, thread_id, fence = await _create_run(session_factory)
    settings = make_settings(
        migrated_db,
        checkpoint_pool_min_size=1,
        checkpoint_pool_max_size=2,
        checkpoint_lock_timeout_seconds=1,
        checkpoint_statement_timeout_seconds=10,
    )
    manager = CheckpointManager(settings)
    await manager.start()
    raw_dsn = migrated_db.replace("postgresql+asyncpg://", "postgresql://", 1)
    blocker = await asyncpg.connect(raw_dsn)
    try:
        async with blocker.transaction():
            await blocker.execute("SELECT 1 FROM execution_runs WHERE id = $1 FOR UPDATE", run_id)
            saver = manager.fenced(run_id=run_id, thread_id=thread_id, fence=fence)
            with pytest.raises(CheckpointBusyError):
                await saver.aput(
                    _config(thread_id), _checkpoint(3), {"source": "loop", "step": 0}, {}
                )
    finally:
        await blocker.close()
        await manager.close()
