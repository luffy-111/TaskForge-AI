"""Test fixtures backed by a real embedded PostgreSQL (pgserver).

No database behaviour is mocked: migrations run via Alembic in a subprocess and
integration tests execute against a genuine PostgreSQL 16 instance.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pgserver
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings

BACKEND_DIR = Path(__file__).resolve().parents[1]
TABLES = "task_events, execution_runs, messages, tasks, conversations, refresh_sessions, users"

TEST_SECRET = "test-secret-key-0123456789abcdef0123456789abcdef"


@pytest.fixture(scope="session")
def pg_uri() -> Iterator[str]:
    """Start one embedded PostgreSQL cluster for the whole test session."""
    data_dir = tempfile.mkdtemp(prefix="tf_pg_")
    server = pgserver.get_server(data_dir)
    raw_uri = server.get_uri()
    async_uri = raw_uri.replace("postgresql://", "postgresql+asyncpg://", 1)
    try:
        yield async_uri
    finally:
        server.cleanup()
        shutil.rmtree(data_dir, ignore_errors=True)


@pytest.fixture(scope="session")
def migrated_db(pg_uri: str) -> str:
    """Apply Alembic migrations to the test database (proves migrations run)."""
    env = os.environ.copy()
    env["DATABASE_URL"] = pg_uri
    env["JWT_SECRET_KEY"] = TEST_SECRET
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"alembic upgrade failed:\n{result.stdout}\n{result.stderr}")
    return pg_uri


@pytest_asyncio.fixture
async def engine(migrated_db: str) -> AsyncIterator[AsyncEngine]:
    eng = create_async_engine(migrated_db, pool_size=10, max_overflow=10)
    try:
        yield eng
    finally:
        await eng.dispose()


@pytest_asyncio.fixture
async def clean_db(engine: AsyncEngine) -> AsyncIterator[None]:
    """Truncate all application tables; used by DB-backed tests for isolation."""
    async with engine.begin() as conn:
        from sqlalchemy import text

        await conn.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
    yield


@pytest_asyncio.fixture
async def session_factory(engine: AsyncEngine, clean_db: None) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


def make_settings(db_url: str, **overrides: object) -> Settings:
    base: dict[str, object] = {
        "database_url": db_url,
        "redis_url": "redis://localhost:6379/0",
        "jwt_secret_key": TEST_SECRET,
        "environment": "test",
        "rate_limit_enabled": False,
        "debug": False,
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


@pytest.fixture
def settings(migrated_db: str) -> Settings:
    return make_settings(migrated_db)


@pytest_asyncio.fixture
async def client(
    migrated_db: str, settings: Settings, clean_db: None
) -> AsyncIterator[AsyncClient]:
    from app.main import create_app

    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            yield ac
