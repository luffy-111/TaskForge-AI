"""Capacity-test fixtures backed by an isolated temporary PostgreSQL database.

Each test gets a dedicated database inside the session-scoped ``pgserver``
cluster. The database is migrated with the real Alembic CLI, initialised with
the real Checkpoint CLI, cleaned by run-specific user prefix, and dropped at
teardown. Shared business tables are never truncated.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from app.core.database import Database
from tests.capacity.support.db import (
    CapacityRun,
    cleanup_capacity_users,
    postgres_server_version,
    provision_capacity_database,
)
from tests.capacity.support.loadgen import new_capacity_run_id


@pytest.fixture
def capacity_run_id() -> str:
    return new_capacity_run_id()


@pytest_asyncio.fixture
async def capacity_database(pg_uri: str) -> AsyncIterator[Database]:
    async with provision_capacity_database(pg_uri) as database:
        yield database


@pytest_asyncio.fixture
async def capacity_postgres_version(capacity_database: Database) -> str:
    return await postgres_server_version(capacity_database)


@pytest_asyncio.fixture
async def capacity_run(
    capacity_run_id: str,
    capacity_database: Database,
    capacity_postgres_version: str,
) -> AsyncIterator[CapacityRun]:
    run = CapacityRun(
        run_id=capacity_run_id,
        user_prefix=f"capacity-{capacity_run_id}",
        database=capacity_database,
        postgres_version=capacity_postgres_version,
    )
    try:
        yield run
    finally:
        await cleanup_capacity_users(capacity_database, run.user_prefix)
