"""Alembic 0006 account job claim migration against real PostgreSQL."""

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
    name = f"tf_mig6_{uuid.uuid4().hex[:12]}"
    await admin.execute(f'CREATE DATABASE "{name}"')
    db_url = make_url(pg_uri).set(database=name).render_as_string(hide_password=False)
    try:
        yield db_url
    finally:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


async def _seed_job(db_url: str) -> tuple[uuid.UUID, uuid.UUID]:
    conn = await asyncpg.connect(_raw(db_url))
    user_id = uuid.uuid4()
    audit_id = uuid.uuid4()
    job_id = uuid.uuid4()
    try:
        await conn.execute(
            """
            INSERT INTO users (id, email, password_hash, status, email_verified,
                               login_fail_count, token_version, created_at, updated_at)
            VALUES ($1, $2, 'hash', 'disabled', false, 0, 1, now(), now())
            """,
            user_id,
            f"migration-0006-{user_id.hex}@example.com",
        )
        await conn.execute(
            """
            INSERT INTO account_audit_events
                (id, user_id, actor_type, actor_id, action, reason,
                 old_status, new_status, old_token_version, new_token_version,
                 revoked_session_count, created_at)
            VALUES ($1, $2, 'cli', 'operator', 'disable_user', 'migration',
                    'active', 'disabled', 0, 1, 0, now())
            """,
            audit_id,
            user_id,
        )
        await conn.execute(
            """
            INSERT INTO account_lifecycle_jobs
                (id, user_id, audit_event_id, action, status, attempts, created_at, updated_at)
            VALUES ($1, $2, $3, 'cancel_active_tasks', 'pending', 0, now(), now())
            """,
            job_id,
            user_id,
            audit_id,
        )
    finally:
        await conn.close()
    return user_id, job_id


@pytest.mark.asyncio
async def test_0006_backfills_claim_fields_and_indexes(scratch_db: str) -> None:
    await asyncio.to_thread(_alembic, scratch_db, "upgrade", "0005_refresh_session_family")
    _, job_id = await _seed_job(scratch_db)

    await asyncio.to_thread(_alembic, scratch_db, "upgrade", "head")
    await asyncio.to_thread(_alembic, scratch_db, "check")

    conn = await asyncpg.connect(_raw(scratch_db))
    try:
        row = await conn.fetchrow(
            "SELECT claimed_by, lease_generation, lease_expires_at, next_attempt_at "
            "FROM account_lifecycle_jobs WHERE id = $1",
            job_id,
        )
        assert row is not None
        assert row["claimed_by"] is None
        assert row["lease_generation"] == 0
        assert row["lease_expires_at"] is None
        assert row["next_attempt_at"] is not None

        indexes = {
            name: await conn.fetchval("SELECT indexdef FROM pg_indexes WHERE indexname = $1", name)
            for name in ("idx_account_jobs_due", "idx_account_jobs_lease")
        }
        assert indexes["idx_account_jobs_due"] is not None
        assert "next_attempt_at" in indexes["idx_account_jobs_due"]
        assert indexes["idx_account_jobs_lease"] is not None
        assert "lease_expires_at" in indexes["idx_account_jobs_lease"]

        constraint = await conn.fetchval(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conname = 'ck_account_jobs_lease_generation'"
        )
        assert constraint is not None and "lease_generation >= 0" in constraint

        # Reconciliation audits are accepted after the widened immutable check.
        await conn.execute(
            """
            INSERT INTO account_audit_events
                (id, user_id, actor_type, actor_id, action, reason,
                 old_status, new_status, old_token_version, new_token_version,
                 revoked_session_count, created_at)
            SELECT $1, user_id, 'system', 'reconciler', 'reconcile_disabled', 'historical',
                   'disabled', 'disabled', 1, 1, 0, now()
            FROM account_lifecycle_jobs WHERE id = $2
            """,
            uuid.uuid4(),
            job_id,
        )
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_0006_downgrade_drops_claim_fields_but_keeps_widened_audit_check(
    scratch_db: str,
) -> None:
    await asyncio.to_thread(_alembic, scratch_db, "upgrade", "0005_refresh_session_family")
    user_id, job_id = await _seed_job(scratch_db)
    await asyncio.to_thread(_alembic, scratch_db, "upgrade", "head")

    conn = await asyncpg.connect(_raw(scratch_db))
    try:
        await conn.execute(
            """
            INSERT INTO account_audit_events
                (id, user_id, actor_type, actor_id, action, reason,
                 old_status, new_status, old_token_version, new_token_version,
                 revoked_session_count, created_at)
            VALUES ($1, $2, 'system', 'reconciler', 'reconcile_disabled', 'historical',
                    'disabled', 'disabled', 1, 1, 0, now())
            """,
            uuid.uuid4(),
            user_id,
        )
    finally:
        await conn.close()

    await asyncio.to_thread(_alembic, scratch_db, "downgrade", "0005_refresh_session_family")

    conn = await asyncpg.connect(_raw(scratch_db))
    try:
        columns = {
            row["column_name"]
            for row in await conn.fetch(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'account_lifecycle_jobs'"
            )
        }
        assert "claimed_by" not in columns
        assert "lease_generation" not in columns
        assert "lease_expires_at" not in columns
        assert "next_attempt_at" not in columns
        assert await conn.fetchval("SELECT to_regclass('idx_account_jobs_due')") is None
        assert await conn.fetchval("SELECT to_regclass('idx_account_jobs_lease')") is None
        assert (
            await conn.fetchval(
                "SELECT count(*) FROM account_audit_events WHERE action = 'reconcile_disabled'"
            )
            == 1
        )
        constraint = await conn.fetchval(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conname = 'ck_account_audit_action'"
        )
        assert constraint is not None and "reconcile_disabled" in constraint
        assert (
            await conn.fetchval("SELECT count(*) FROM account_lifecycle_jobs WHERE id = $1", job_id)
            == 1
        )
    finally:
        await conn.close()
