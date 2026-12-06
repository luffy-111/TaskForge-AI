"""Isolated PostgreSQL provisioning helpers for capacity tests (03-B E-1).

A dedicated database is created inside the session-scoped ``pgserver`` cluster,
migrated with the real Alembic CLI, initialised with the real Checkpoint CLI,
and dropped at teardown. Nothing here connects to a developer/production
database, truncates shared tables, or reads a real ``.env`` file.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import asyncpg
from sqlalchemy import make_url, text
from sqlalchemy.dialects.postgresql.asyncpg import PGDialect_asyncpg
from sqlalchemy.engine import URL

from app.core.config import Settings
from app.core.database import Database
from tests.conftest import BACKEND_DIR, TEST_SECRET, make_settings

logger = logging.getLogger(__name__)

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_CAPACITY_DB_PATTERN = re.compile(r"^tf_cap_[0-9a-f]{12}$")
_IS_WINDOWS = os.name == "nt"


def _local_socket_query_host(url: URL) -> str | None:
    """Return an allowed pgserver Unix-socket query host, if present.

    ``pgserver`` on POSIX reports ``postgresql://...?host=<socket_dir>``. That is
    a local IPC path, not a network host. On Windows the same test cluster uses
    TCP loopback and no query, so every query is rejected there. On POSIX only a
    single ``host`` key whose value is an existing absolute directory is
    accepted; every other query key or value remains fail-closed.
    """
    query = url.query
    if not query:
        return None
    if _IS_WINDOWS or set(query) != {"host"}:
        raise ValueError("capacity tests reject URL query parameters")
    value = query.get("host")
    if not isinstance(value, str) or not value or "\x00" in value or "," in value:
        raise ValueError("capacity tests reject URL query parameters")
    if not os.path.isabs(value) or not os.path.isdir(value):
        raise ValueError("capacity tests reject URL query parameters")
    return value


def assert_loopback_database_url(database_url: str) -> None:
    """Fail closed unless the effective URL target is local PostgreSQL."""
    url = make_url(database_url)
    if url.get_backend_name() != "postgresql":
        raise ValueError("capacity tests require PostgreSQL")
    socket_host = _local_socket_query_host(url)
    host = (url.host or "").lower()
    if socket_host is None:
        if host not in _LOOPBACK_HOSTS:
            raise ValueError("capacity tests only permit loopback PostgreSQL")
    elif host:
        # A socket path and an authority host are two different targets.
        raise ValueError("capacity tests reject ambiguous database targets")
    if not url.database:
        raise ValueError("capacity tests require an explicit database name")

    # Validate the target the driver will actually use, not just the surface URL.
    _args, kwargs = PGDialect_asyncpg().create_connect_args(url)
    effective_host = str(kwargs.get("host") or "")
    hostaddr = kwargs.get("hostaddr")
    if hostaddr not in (None, ""):
        raise ValueError("capacity tests reject hostaddr overrides")
    if socket_host is None:
        if effective_host.lower() not in _LOOPBACK_HOSTS:
            raise ValueError("capacity tests only permit loopback PostgreSQL")
    elif effective_host != socket_host:
        raise ValueError("capacity tests reject a rewritten socket target")
    if not str(kwargs.get("database") or url.database or ""):
        raise ValueError("capacity tests require an explicit database name")


def _asyncpg_dsn(database_url: str) -> str:
    return make_url(database_url).set(drivername="postgresql").render_as_string(hide_password=False)


def _database_url(database_url: str, database_name: str) -> str:
    return make_url(database_url).set(database=database_name).render_as_string(hide_password=False)


def _run_alembic(database_url: str) -> None:
    env = os.environ.copy()
    env["DATABASE_URL"] = database_url
    env["ENVIRONMENT"] = "test"
    env["JWT_SECRET_KEY"] = TEST_SECRET
    env["TASKFORGE_DISABLE_DOTENV"] = "1"
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"capacity alembic upgrade failed:\n{result.stdout}\n{result.stderr}")


def _run_checkpoint_setup(database_url: str) -> None:
    env = os.environ.copy()
    env["DATABASE_URL"] = database_url
    env["ENVIRONMENT"] = "test"
    env["JWT_SECRET_KEY"] = TEST_SECRET
    env["TASKFORGE_DISABLE_DOTENV"] = "1"
    result = subprocess.run(
        [sys.executable, "-m", "app.agent.checkpoint_cli", "setup"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"capacity checkpoint setup failed:\n{result.stdout}\n{result.stderr}")


def capacity_settings(database_url: str) -> Settings:
    """Return production-shaped settings for the capacity engine."""
    return make_settings(
        database_url,
        database_pool_size=20,
        database_max_overflow=10,
        database_pool_timeout_seconds=3.0,
        database_statement_timeout_seconds=5.0,
        database_lock_timeout_seconds=2.0,
    )


@asynccontextmanager
async def provision_capacity_database(pg_uri: str) -> AsyncIterator[Database]:
    """Create, migrate, use and drop one dedicated capacity database."""
    assert_loopback_database_url(pg_uri)
    database_name = f"tf_cap_{uuid.uuid4().hex[:12]}"
    if not _CAPACITY_DB_PATTERN.fullmatch(database_name):
        raise RuntimeError("capacity database name did not match the dedicated pattern")
    admin_dsn = _asyncpg_dsn(pg_uri)

    admin = await asyncpg.connect(admin_dsn)
    try:
        await admin.execute(f'CREATE DATABASE "{database_name}"')
    finally:
        await admin.close()

    capacity_url = _database_url(pg_uri, database_name)
    assert_loopback_database_url(capacity_url)
    database: Database | None = None
    body_error: BaseException | None = None
    try:
        await asyncio.to_thread(_run_alembic, capacity_url)
        await asyncio.to_thread(_run_checkpoint_setup, capacity_url)
        database = Database(capacity_settings(capacity_url))
        yield database
    except BaseException as exc:
        body_error = exc
        raise
    finally:
        cleanup_errors: list[BaseException] = []
        if database is not None:
            try:
                await database.dispose()
            except BaseException as exc:
                cleanup_errors.append(exc)
                logger.error(
                    "capacity_database_dispose_failed error_type=%s",
                    type(exc).__name__,
                )
        try:
            admin = await asyncpg.connect(admin_dsn)
            try:
                await admin.execute(f'DROP DATABASE IF EXISTS "{database_name}" WITH (FORCE)')
            finally:
                await admin.close()
        except BaseException as exc:
            cleanup_errors.append(exc)
            logger.error(
                "capacity_database_drop_failed database=%s error_type=%s",
                database_name,
                type(exc).__name__,
            )
        if cleanup_errors and body_error is None:
            for error in cleanup_errors:
                if isinstance(
                    error,
                    asyncio.CancelledError | KeyboardInterrupt | SystemExit | GeneratorExit,
                ):
                    raise error
            raise RuntimeError("capacity database cleanup failed") from cleanup_errors[0]


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def cleanup_capacity_users(database: Database, user_prefix: str) -> int:
    """Delete only users created by this capacity run; FK cascades remove children."""
    pattern = f"{_escape_like(user_prefix)}-%"
    async with database.session_factory() as session:
        result = await session.execute(
            text("DELETE FROM users WHERE email LIKE :pattern ESCAPE '\\'"),
            {"pattern": pattern},
        )
        await session.commit()
        return int(result.rowcount or 0)


async def postgres_server_version(database: Database) -> str:
    async with database.engine.connect() as connection:
        value = await connection.execute(text("SHOW server_version"))
        return str(value.scalar_one())


@dataclass(frozen=True, slots=True)
class CapacityRun:
    """Per-test identity and isolated database handle."""

    run_id: str
    user_prefix: str
    database: Database
    postgres_version: str

    def user_email(self, user_index: int) -> str:
        return f"{self.user_prefix}-u{user_index:04d}@example.com"


__all__ = [
    "CapacityRun",
    "assert_loopback_database_url",
    "capacity_settings",
    "cleanup_capacity_users",
    "postgres_server_version",
    "provision_capacity_database",
]
