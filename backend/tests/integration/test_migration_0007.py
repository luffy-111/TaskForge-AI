"""Alembic 0007 retention metadata migration against real PostgreSQL."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio
from sqlalchemy.engine import make_url

BACKEND_DIR = Path(__file__).resolve().parents[2]
TEST_SECRET = "migration-test-secret-0123456789abcdef"


def _raw(dsn: str) -> str:
    return dsn.replace("postgresql+asyncpg://", "postgresql://", 1)


def _alembic(db_url: str, *arguments: str) -> None:
    env = os.environ.copy()
    env["DATABASE_URL"] = db_url
    env["JWT_SECRET_KEY"] = TEST_SECRET
    env["ENVIRONMENT"] = "test"
    env["TASKFORGE_DISABLE_DOTENV"] = "1"
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *arguments],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"alembic {' '.join(arguments)} failed:\n{result.stdout}\n{result.stderr}"
        )


@pytest_asyncio.fixture
async def scratch_db(pg_uri: str) -> AsyncIterator[str]:
    admin = await asyncpg.connect(_raw(pg_uri))
    name = f"tf_mig7_{uuid.uuid4().hex[:12]}"
    await admin.execute(f'CREATE DATABASE "{name}"')
    db_url = make_url(pg_uri).set(database=name).render_as_string(hide_password=False)
    try:
        yield db_url
    finally:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


async def _seed(db_url: str) -> tuple[uuid.UUID, uuid.UUID]:
    conn = await asyncpg.connect(_raw(db_url))
    user_id, task_id, run_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    try:
        await conn.execute(
            """
            INSERT INTO users (id, email, password_hash, status, email_verified,
                               login_fail_count, token_version, created_at, updated_at)
            VALUES ($1, $2, 'hash', 'active', false, 0, 0, now(), now())
            """,
            user_id,
            f"migration-0007-{user_id.hex}@example.com",
        )
        await conn.execute(
            """
            INSERT INTO tasks (id, user_id, objective, status, priority, total_tokens,
                               cost_status, version, created_at, updated_at)
            VALUES ($1, $2, 'retention', 'completed', 0, 0, 'unknown', 0, now(), now())
            """,
            task_id,
            user_id,
        )
        await conn.execute(
            """
            INSERT INTO execution_runs
                (id, task_id, run_number, thread_id, status, retry_count, replan_count,
                 lease_generation, last_event_sequence, version, completed_at,
                 created_at, updated_at)
            VALUES ($1, $2, 1, $3, 'completed', 0, 0, 0, 3, 0, now(), now(), now())
            """,
            run_id,
            task_id,
            f"tf-mig7-{uuid.uuid4()}",
        )
    finally:
        await conn.close()
    return task_id, run_id


@pytest.mark.asyncio
async def test_0007_adds_retention_defaults_and_index(scratch_db: str) -> None:
    await asyncio.to_thread(_alembic, scratch_db, "upgrade", "0006_account_job_claim")
    _, run_id = await _seed(scratch_db)
    await asyncio.to_thread(_alembic, scratch_db, "upgrade", "head")
    await asyncio.to_thread(_alembic, scratch_db, "check")

    conn = await asyncpg.connect(_raw(scratch_db))
    try:
        row = await conn.fetchrow(
            "SELECT event_history_floor, checkpoint_deleted_at, tool_logs_cleared_at, "
            "tool_logs_cleared_count, tool_logs_retained_count "
            "FROM execution_runs WHERE id = $1",
            run_id,
        )
        assert row is not None
        assert row["event_history_floor"] == 0
        assert row["checkpoint_deleted_at"] is None
        assert row["tool_logs_cleared_at"] is None
        assert row["tool_logs_cleared_count"] == 0
        assert row["tool_logs_retained_count"] == 0
        index = await conn.fetchval(
            "SELECT indexdef FROM pg_indexes WHERE indexname = 'idx_execution_runs_terminal_completed'"
        )
        assert index is not None and "completed_at" in index
        for name in (
            "ck_execution_runs_event_history_floor",
            "ck_execution_runs_tool_history_counts",
        ):
            assert (
                await conn.fetchval(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = $1",
                    name,
                )
                is not None
            )
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_0007_downgrade_drops_metadata_but_keeps_run_rows(scratch_db: str) -> None:
    await asyncio.to_thread(_alembic, scratch_db, "upgrade", "0006_account_job_claim")
    task_id, run_id = await _seed(scratch_db)
    await asyncio.to_thread(_alembic, scratch_db, "upgrade", "head")
    await asyncio.to_thread(_alembic, scratch_db, "downgrade", "0006_account_job_claim")
    conn = await asyncpg.connect(_raw(scratch_db))
    try:
        columns = {
            row["column_name"]
            for row in await conn.fetch(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'execution_runs'"
            )
        }
        assert "event_history_floor" not in columns
        assert "checkpoint_deleted_at" not in columns
        assert "tool_logs_cleared_at" not in columns
        assert "tool_logs_cleared_count" not in columns
        assert "tool_logs_retained_count" not in columns
        assert await conn.fetchval("SELECT count(*) FROM execution_runs WHERE id = $1", run_id) == 1
        assert await conn.fetchval("SELECT count(*) FROM tasks WHERE id = $1", task_id) == 1
    finally:
        await conn.close()
