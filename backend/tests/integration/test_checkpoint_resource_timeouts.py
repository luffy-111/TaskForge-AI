"""Batch 03-B-D-R-FIX: real PostgreSQL bounds for every Checkpoint path."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import psycopg
import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.checkpoint import (
    CHECKPOINT_SETUP_ADVISORY_LOCK,
    CheckpointBusyError,
    CheckpointDisabledError,
    CheckpointManager,
    FencedAsyncPostgresSaver,
    build_libpq_conninfo,
)
from app.core.config import Settings
from tests.conftest import make_settings
from tests.integration.test_checkpoint import (
    _checkpoint,
    _config,
)
from tests.integration.test_checkpoint import (
    _create_run as _create_checkpoint_run,
)


@pytest.fixture
def timeout_settings(migrated_db: str) -> Settings:
    return make_settings(
        migrated_db,
        checkpoint_pool_min_size=1,
        checkpoint_pool_max_size=2,
        checkpoint_pool_timeout_seconds=1,
        checkpoint_lock_timeout_seconds=1,
        checkpoint_statement_timeout_seconds=2,
    )


@pytest_asyncio.fixture
async def bounded_manager(
    timeout_settings: Settings, checkpoint_ready: str
) -> AsyncIterator[CheckpointManager]:
    manager = CheckpointManager(timeout_settings)
    await manager.start()
    try:
        yield manager
    finally:
        await manager.close()


@asynccontextmanager
async def _table_lock(settings: Settings, tables: str) -> AsyncIterator[None]:
    conn = await AsyncConnection.connect(
        build_libpq_conninfo(settings.database_url), autocommit=True
    )
    try:
        await conn.execute("BEGIN")
        await conn.execute(f"LOCK TABLE {tables} IN ACCESS EXCLUSIVE MODE")  # noqa: S608
        yield
    finally:
        await conn.execute("ROLLBACK")
        await conn.close()


@asynccontextmanager
async def _setup_lock(settings: Settings) -> AsyncIterator[None]:
    conn = await AsyncConnection.connect(
        build_libpq_conninfo(settings.database_url), autocommit=True
    )
    try:
        await conn.execute("SELECT pg_advisory_lock(%s)", (CHECKPOINT_SETUP_ADVISORY_LOCK,))
        yield
    finally:
        await conn.execute("SELECT pg_advisory_unlock(%s)", (CHECKPOINT_SETUP_ADVISORY_LOCK,))
        await conn.close()


async def _seeded_saver(
    manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> tuple[Any, str]:
    run_id, thread_id, fence = await _create_checkpoint_run(session_factory)
    saver = manager.fenced(run_id=run_id, thread_id=thread_id, fence=fence)
    await saver.aput(
        _config(thread_id),
        _checkpoint(1),
        {"source": "loop", "step": 0},
        {},
    )
    stored = await saver.aget_tuple(_config(thread_id))
    assert stored is not None
    return saver, thread_id


async def test_pool_connections_have_server_side_defaults(
    bounded_manager: CheckpointManager,
) -> None:
    async with bounded_manager.pool.connection() as conn:
        statement = (await (await conn.execute("SHOW statement_timeout")).fetchone())[
            "statement_timeout"
        ]
        lock = (await (await conn.execute("SHOW lock_timeout")).fetchone())["lock_timeout"]
    assert statement == "2s"
    assert lock == "1s"


async def test_aget_tuple_read_is_bounded_and_recovers(
    bounded_manager: CheckpointManager,
    timeout_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    saver, thread_id = await _seeded_saver(bounded_manager, session_factory)
    config = _config(thread_id)
    async with _table_lock(timeout_settings, "checkpoints, checkpoint_blobs, checkpoint_writes"):
        started = time.monotonic()
        with pytest.raises(CheckpointBusyError):
            await asyncio.wait_for(saver.aget_tuple(config), timeout=5)
        assert time.monotonic() - started < 5
    assert await saver.aget_tuple(config) is not None
    # The same pool connection is reusable after the server-side timeout.
    await bounded_manager.check()


async def test_aget_read_is_bounded_and_recovers(
    bounded_manager: CheckpointManager,
    timeout_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    saver, thread_id = await _seeded_saver(bounded_manager, session_factory)
    config = _config(thread_id)
    async with _table_lock(timeout_settings, "checkpoints, checkpoint_blobs"):
        with pytest.raises(CheckpointBusyError):
            await asyncio.wait_for(saver.aget(config), timeout=5)
    checkpoint = await saver.aget(config)
    assert checkpoint is not None


async def test_alist_read_is_bounded_and_recovers(
    bounded_manager: CheckpointManager,
    timeout_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    saver, thread_id = await _seeded_saver(bounded_manager, session_factory)
    config = _config(thread_id)
    async with _table_lock(timeout_settings, "checkpoints, checkpoint_blobs"):
        iterator = saver.alist(config)
        try:
            with pytest.raises(CheckpointBusyError):
                await asyncio.wait_for(anext(iterator), timeout=5)
        finally:
            await iterator.aclose()
    items = [item async for item in saver.alist(config)]
    assert items


async def test_delta_history_read_is_bounded_and_recovers(
    bounded_manager: CheckpointManager,
    timeout_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    saver, thread_id = await _seeded_saver(bounded_manager, session_factory)
    stored = await saver.aget_tuple(_config(thread_id))
    assert stored is not None
    async with _table_lock(timeout_settings, "checkpoints, checkpoint_blobs"):
        with pytest.raises(CheckpointBusyError):
            await asyncio.wait_for(
                saver.aget_delta_channel_history(
                    config=stored.config,
                    channels=["value"],
                ),
                timeout=5,
            )
    result = await saver.aget_delta_channel_history(
        config=stored.config,
        channels=["value"],
    )
    assert isinstance(result, dict)


async def test_schema_check_is_bounded_and_recovers(
    bounded_manager: CheckpointManager,
    timeout_settings: Settings,
) -> None:
    async with _table_lock(timeout_settings, "checkpoints"):
        with pytest.raises(CheckpointBusyError):
            await asyncio.wait_for(bounded_manager.check(), timeout=5)
    await bounded_manager.check()


async def test_setup_advisory_lock_wait_is_bounded_and_recovers(
    bounded_manager: CheckpointManager,
    timeout_settings: Settings,
) -> None:
    async with _setup_lock(timeout_settings):
        with pytest.raises(CheckpointBusyError):
            await asyncio.wait_for(bounded_manager.setup(), timeout=5)
    await bounded_manager.setup()


async def test_close_is_bounded_and_releases_pool(
    timeout_settings: Settings, checkpoint_ready: str
) -> None:
    manager = CheckpointManager(timeout_settings)
    await manager.start()
    started = time.monotonic()
    await asyncio.wait_for(manager.close(), timeout=5)
    assert time.monotonic() - started < 5
    with pytest.raises(CheckpointDisabledError):
        _ = manager.pool


async def test_invalid_guc_is_not_reported_as_busy(
    bounded_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    run_id, thread_id, fence = await _create_checkpoint_run(session_factory)
    # Settings rejects this range, but a directly constructed saver proves a
    # server-side GUC programming error is not converted into CheckpointBusyError.
    saver = FencedAsyncPostgresSaver(
        bounded_manager.pool,
        run_id=run_id,
        thread_id=thread_id,
        fence=fence,
        lock_timeout_seconds=10**12,
        statement_timeout_seconds=10**12,
    )
    with pytest.raises(psycopg.errors.InvalidParameterValue):
        await saver.aput(
            _config(thread_id),
            _checkpoint(1),
            {"source": "loop", "step": 0},
            {},
        )
