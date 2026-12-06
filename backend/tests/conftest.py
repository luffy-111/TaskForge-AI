"""Test fixtures backed by a real embedded PostgreSQL (pgserver).

No database behaviour is mocked: migrations run via Alembic in a subprocess and
integration tests execute against a genuine PostgreSQL 16 instance.
"""

from __future__ import annotations

import asyncio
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

# psycopg's async connections require the selector loop on Windows. This must
# happen before pytest-asyncio creates the session event loop.
if sys.platform == "win32":
    _selector_policy = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
    if _selector_policy is not None:
        asyncio.set_event_loop_policy(_selector_policy())

BACKEND_DIR = Path(__file__).resolve().parents[1]
TABLES = (
    "account_lifecycle_jobs, account_audit_events, "
    "approvals, tool_results, tool_calls, execution_steps, task_events, "
    "execution_runs, messages, tasks, conversations, refresh_sessions, users"
)
CHECKPOINT_DATA_TABLES = "checkpoints, checkpoint_blobs, checkpoint_writes"

TEST_SECRET = "test-secret-key-0123456789abcdef0123456789abcdef"

# Test isolation: importing app.main builds a default app from get_settings(),
# which otherwise reads the developer's local .env. Pin the security-sensitive
# values before any test module imports app.main so no real secret/environment
# can influence the isolated test process.
os.environ["ENVIRONMENT"] = "test"
os.environ["JWT_SECRET_KEY"] = TEST_SECRET
os.environ["TASKFORGE_QWEN_ENABLED"] = "false"
os.environ["TASKFORGE_QWEN_API_KEY"] = ""
os.environ["TASKFORGE_DISABLE_DOTENV"] = "1"

# Make the whole test process independent of developer .env files. Tests that
# verify file loading still pass an explicit ``_env_file=`` path, which takes
# precedence over this class configuration.
Settings.model_config["env_file"] = None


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


@pytest.fixture(scope="session")
def checkpoint_ready(migrated_db: str) -> str:
    """Create LangGraph's checkpoint schema once via the real CLI."""
    env = os.environ.copy()
    env["DATABASE_URL"] = migrated_db
    env["JWT_SECRET_KEY"] = TEST_SECRET
    result = subprocess.run(
        [sys.executable, "-m", "app.agent.checkpoint_cli", "setup"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"checkpoint setup failed:\n{result.stdout}\n{result.stderr}")
    return migrated_db


@pytest_asyncio.fixture
async def engine(migrated_db: str) -> AsyncIterator[AsyncEngine]:
    eng = create_async_engine(migrated_db, pool_size=10, max_overflow=10)
    try:
        yield eng
    finally:
        await eng.dispose()


@pytest_asyncio.fixture
async def clean_db(engine: AsyncEngine, checkpoint_ready: str) -> AsyncIterator[None]:
    """Truncate all application tables; used by DB-backed tests for isolation."""
    async with engine.begin() as conn:
        from sqlalchemy import text

        await conn.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
        # checkpoint_migrations is intentionally preserved; data tables are cleared.
        await conn.execute(text(f"TRUNCATE {CHECKPOINT_DATA_TABLES} CASCADE"))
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
    return Settings(_env_file=None, **base)  # type: ignore[arg-type]


@pytest.fixture
def settings(migrated_db: str) -> Settings:
    return make_settings(migrated_db)


@pytest_asyncio.fixture
async def client(
    migrated_db: str, settings: Settings, clean_db: None, checkpoint_ready: str
) -> AsyncIterator[AsyncClient]:
    from app.main import create_app

    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            yield ac
