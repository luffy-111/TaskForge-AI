"""Alembic 0003 migration tests against a real, isolated PostgreSQL database."""

from __future__ import annotations

import asyncio
import json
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

from app.core.idempotency import build_request_fingerprint

BACKEND_DIR = Path(__file__).resolve().parents[2]
TEST_SECRET = "migration-test-secret-0123456789abcdef"


def _raw(dsn: str) -> str:
    return dsn.replace("postgresql+asyncpg://", "postgresql://", 1)


def _upgrade(db_url: str, revision: str) -> None:
    env = os.environ.copy()
    env["DATABASE_URL"] = db_url
    env["JWT_SECRET_KEY"] = TEST_SECRET
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", revision],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"alembic upgrade {revision} failed:\n{result.stdout}\n{result.stderr}"
        )


def _alembic_check(db_url: str) -> None:
    env = os.environ.copy()
    env["DATABASE_URL"] = db_url
    env["JWT_SECRET_KEY"] = TEST_SECRET
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "check"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise AssertionError(f"alembic check failed:\n{result.stdout}\n{result.stderr}")


def _downgrade(db_url: str, revision: str) -> None:
    env = os.environ.copy()
    env["DATABASE_URL"] = db_url
    env["JWT_SECRET_KEY"] = TEST_SECRET
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "downgrade", revision],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"alembic downgrade {revision} failed:\n{result.stdout}\n{result.stderr}"
        )


@pytest_asyncio.fixture
async def scratch_db(pg_uri: str) -> AsyncIterator[str]:
    admin = await asyncpg.connect(_raw(pg_uri))
    name = f"tf_mig_{uuid.uuid4().hex[:12]}"
    await admin.execute(f'CREATE DATABASE "{name}"')
    db_url = make_url(pg_uri).set(database=name).render_as_string(hide_password=False)
    try:
        yield db_url
    finally:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


def test_alembic_check_ignores_external_checkpoint_tables(
    migrated_db: str, checkpoint_ready: str
) -> None:
    # The application startup schema and checkpoint_* tables must not appear as
    # autogenerate removals after the official setup() has run.
    _alembic_check(migrated_db)


@pytest.mark.asyncio
async def test_0002_to_head_preserves_historical_data_and_constraints(
    scratch_db: str,
) -> None:
    await asyncio.to_thread(_upgrade, scratch_db, "0002_messages")
    user_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    task_id = uuid.uuid4()
    message_id = uuid.uuid4()
    key = "historical-key"
    objective = "历史任务"
    config = {"b": 2, "a": 1}
    expected_fingerprint = build_request_fingerprint(
        objective=objective, conversation_id=conversation_id, config=config
    )

    raw = _raw(scratch_db)
    conn = await asyncpg.connect(raw)
    try:
        await conn.execute(
            """
            INSERT INTO users (id, email, password_hash, status, email_verified,
                               login_fail_count, token_version, created_at, updated_at)
            VALUES ($1, $2, 'hash', 'active', false, 0, 0, now(), now())
            """,
            user_id,
            f"historical-{uuid.uuid4().hex}@example.com",
        )
        await conn.execute(
            """
            INSERT INTO conversations (id, user_id, title, message_count, created_at, updated_at)
            VALUES ($1, $2, 'historical', 1, now(), now())
            """,
            conversation_id,
            user_id,
        )
        await conn.execute(
            """
            INSERT INTO tasks (id, user_id, conversation_id, objective, status, priority,
                               config, total_tokens, total_cost, idempotency_key, version,
                               created_at, updated_at)
            VALUES ($1, $2, $3, $4, 'pending', 0, $5::jsonb, 0, 0, $6, 0, now(), now())
            """,
            task_id,
            user_id,
            conversation_id,
            objective,
            json.dumps(config),
            key,
        )
        await conn.execute(
            """
            INSERT INTO messages (id, conversation_id, user_id, role, content, content_type,
                                  created_at)
            VALUES ($1, $2, $3, 'user', 'history', 'text', now())
            """,
            message_id,
            conversation_id,
            user_id,
        )
    finally:
        await conn.close()

    await asyncio.to_thread(_upgrade, scratch_db, "head")

    conn = await asyncpg.connect(raw)
    try:
        task = await conn.fetchrow(
            "SELECT total_cost, cost_status, idempotency_fingerprint, status "
            "FROM tasks WHERE id = $1",
            task_id,
        )
        assert task is not None
        assert task["total_cost"] is None  # unknown, never fabricated as zero
        assert task["cost_status"] == "unknown"
        assert task["idempotency_fingerprint"] == expected_fingerprint
        assert task["status"] == "pending"
        assert await conn.fetchval("SELECT count(*) FROM execution_runs") == 0
        message = await conn.fetchrow("SELECT task_id FROM messages WHERE id = $1", message_id)
        assert message is not None and message["task_id"] is None

        for table in ("execution_steps", "tool_calls", "tool_results", "approvals"):
            assert await conn.fetchval("SELECT to_regclass($1)", table) is not None
        index_def = await conn.fetchval(
            "SELECT indexdef FROM pg_indexes WHERE indexname = 'uk_execution_runs_active_task'"
        )
        assert index_def is not None and "WHERE" in index_def
        constraints = {
            row["conname"]
            for row in await conn.fetch(
                "SELECT conname FROM pg_constraint WHERE conname = ANY($1::text[])",
                [
                    "fk_tasks_conversation_owner",
                    "fk_messages_conversation_owner",
                    "fk_messages_task_owner",
                    "fk_approvals_tool_call_params",
                    "fk_task_events_run_task",
                    "ck_tasks_cost_status",
                    "ck_tool_results_outcome",
                ],
            )
        }
        assert constraints == {
            "fk_tasks_conversation_owner",
            "fk_messages_conversation_owner",
            "fk_messages_task_owner",
            "fk_approvals_tool_call_params",
            "fk_task_events_run_task",
            "ck_tasks_cost_status",
            "ck_tool_results_outcome",
        }

        # Active-run uniqueness is enforced by the new partial unique index.
        run_a = uuid.uuid4()
        run_b = uuid.uuid4()
        await conn.execute(
            "INSERT INTO execution_runs (id, task_id, run_number, thread_id, status, "
            "retry_count, replan_count, lease_generation, last_event_sequence, version, "
            "created_at, updated_at) VALUES ($1, $2, 1, $3, 'pending', 0, 0, 0, 0, 0, now(), now())",
            run_a,
            task_id,
            f"tf-hist-{run_a}",
        )
        with pytest.raises(asyncpg.UniqueViolationError):
            await conn.execute(
                "INSERT INTO execution_runs (id, task_id, run_number, thread_id, status, "
                "retry_count, replan_count, lease_generation, last_event_sequence, version, "
                "created_at, updated_at) VALUES ($1, $2, 2, $3, 'pending', 0, 0, 0, 0, 0, now(), now())",
                run_b,
                task_id,
                f"tf-hist-{run_b}",
            )
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute("UPDATE tasks SET cost_status = 'invented' WHERE id = $1", task_id)
        await conn.execute("DELETE FROM execution_runs WHERE task_id = $1", task_id)
    finally:
        await conn.close()

    await asyncio.to_thread(_alembic_check, scratch_db)

    # Downgrade must be reversible and preserve the historical rows.
    await asyncio.to_thread(_downgrade, scratch_db, "0002_messages")

    conn = await asyncpg.connect(raw)
    try:
        task = await conn.fetchrow("SELECT total_cost FROM tasks WHERE id = $1", task_id)
        assert task is not None and task["total_cost"] is not None
        assert await conn.fetchval("SELECT to_regclass('execution_steps')") is None
        assert await conn.fetchval("SELECT to_regclass('approvals')") is None
        columns = {
            row["column_name"]
            for row in await conn.fetch(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name IN ('tasks', 'messages')"
            )
        }
        assert "cost_status" not in columns
        assert "idempotency_fingerprint" not in columns
        assert "task_id" not in {
            row["column_name"]
            for row in await conn.fetch(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'messages'"
            )
        }
    finally:
        await conn.close()

    await asyncio.to_thread(_upgrade, scratch_db, "head")
    conn = await asyncpg.connect(raw)
    try:
        task = await conn.fetchrow(
            "SELECT total_cost, cost_status, idempotency_fingerprint FROM tasks WHERE id = $1",
            task_id,
        )
        assert task is not None
        assert task["total_cost"] is None
        assert task["cost_status"] == "unknown"
        assert task["idempotency_fingerprint"] == expected_fingerprint
    finally:
        await conn.close()
