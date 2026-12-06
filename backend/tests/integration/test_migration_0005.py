"""Alembic 0005 Refresh Session Family migration against real PostgreSQL."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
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
    name = f"tf_mig_{uuid.uuid4().hex[:12]}"
    await admin.execute(f'CREATE DATABASE "{name}"')
    db_url = make_url(pg_uri).set(database=name).render_as_string(hide_password=False)
    try:
        yield db_url
    finally:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


@pytest.mark.asyncio
async def test_0005_backfills_independent_families_and_invalidates_credentials(
    scratch_db: str,
) -> None:
    await asyncio.to_thread(_alembic, scratch_db, "upgrade", "0004_account_lifecycle")
    raw = _raw(scratch_db)
    conn = await asyncpg.connect(raw)
    user_active = uuid.uuid4()
    user_revoked = uuid.uuid4()
    session_unrevoked = uuid.uuid4()
    session_revoked = uuid.uuid4()
    old_revoked_at = datetime(2026, 1, 1, tzinfo=UTC)
    try:
        for user_id, version in ((user_active, 0), (user_revoked, 5)):
            await conn.execute(
                """
                INSERT INTO users (id, email, password_hash, status, email_verified,
                                   login_fail_count, token_version, created_at, updated_at)
                VALUES ($1, $2, 'hash', 'active', false, 0, $3, now(), now())
                """,
                user_id,
                f"migration-0005-{user_id.hex}@example.com",
                version,
            )
        for session_id, user_id, revoked_at in (
            (session_unrevoked, user_active, None),
            (session_revoked, user_revoked, old_revoked_at),
        ):
            await conn.execute(
                """
                INSERT INTO refresh_sessions
                    (id, user_id, token_hash, expires_at, revoked_at, created_at)
                VALUES ($1, $2, $3, now() + interval '1 day', $4, now())
                """,
                session_id,
                user_id,
                uuid.uuid4().hex,
                revoked_at,
            )
    finally:
        await conn.close()

    await asyncio.to_thread(_alembic, scratch_db, "upgrade", "head")
    await asyncio.to_thread(_alembic, scratch_db, "check")

    conn = await asyncpg.connect(raw)
    try:
        rows = await conn.fetch(
            "SELECT id, family_id, revoked_at FROM refresh_sessions ORDER BY id"
        )
        assert len(rows) == 2
        families = {row["family_id"] for row in rows}
        assert len(families) == 2
        assert all(row["family_id"] is not None for row in rows)
        assert all(row["family_id"] != row["id"] for row in rows)
        assert all(row["revoked_at"] is not None for row in rows)
        revoked_row = next(row for row in rows if row["id"] == session_revoked)
        assert revoked_row["revoked_at"] == old_revoked_at

        versions = {
            row["id"]: row["token_version"]
            for row in await conn.fetch("SELECT id, token_version FROM users")
        }
        assert versions == {user_active: 1, user_revoked: 6}

        indexdef = await conn.fetchval(
            "SELECT indexdef FROM pg_indexes "
            "WHERE indexname = 'idx_refresh_sessions_user_family_revoked'"
        )
        assert indexdef is not None
        assert "user_id" in indexdef and "family_id" in indexdef

        # The widened audit check accepts the new self-service action.
        await conn.execute(
            """
            INSERT INTO account_audit_events
                (id, user_id, actor_type, actor_id, action, reason,
                 old_status, new_status, old_token_version, new_token_version,
                 revoked_session_count, created_at)
            VALUES ($1, $2, 'self', $3, 'password_change', 'password change',
                    'active', 'active', 1, 2, 1, now())
            """,
            uuid.uuid4(),
            user_active,
            str(user_active),
        )
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_0005_downgrade_does_not_restore_sessions_or_token_version(
    scratch_db: str,
) -> None:
    await asyncio.to_thread(_alembic, scratch_db, "upgrade", "0004_account_lifecycle")
    raw = _raw(scratch_db)
    conn = await asyncpg.connect(raw)
    user_id = uuid.uuid4()
    session_id = uuid.uuid4()
    try:
        await conn.execute(
            """
            INSERT INTO users (id, email, password_hash, status, email_verified,
                               login_fail_count, token_version, created_at, updated_at)
            VALUES ($1, $2, 'hash', 'active', false, 0, 2, now(), now())
            """,
            user_id,
            f"migration-0005-down-{user_id.hex}@example.com",
        )
        await conn.execute(
            """
            INSERT INTO refresh_sessions
                (id, user_id, token_hash, expires_at, created_at)
            VALUES ($1, $2, $3, now() + interval '1 day', now())
            """,
            session_id,
            user_id,
            uuid.uuid4().hex,
        )
    finally:
        await conn.close()

    await asyncio.to_thread(_alembic, scratch_db, "upgrade", "head")
    conn = await asyncpg.connect(raw)
    try:
        await conn.execute(
            """
            INSERT INTO account_audit_events
                (id, user_id, actor_type, actor_id, action, reason,
                 old_status, new_status, old_token_version, new_token_version,
                 revoked_session_count, created_at)
            VALUES ($1, $2, 'self', $3, 'password_change', 'password change',
                    'active', 'active', 2, 3, 0, now())
            """,
            uuid.uuid4(),
            user_id,
            str(user_id),
        )
    finally:
        await conn.close()
    await asyncio.to_thread(_alembic, scratch_db, "downgrade", "0004_account_lifecycle")

    conn = await asyncpg.connect(raw)
    try:
        column = await conn.fetchval(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'refresh_sessions' AND column_name = 'family_id'"
        )
        assert column is None
        index = await conn.fetchval(
            "SELECT to_regclass('idx_refresh_sessions_user_family_revoked')"
        )
        assert index is None
        revoked_at = await conn.fetchval(
            "SELECT revoked_at FROM refresh_sessions WHERE id = $1", session_id
        )
        assert revoked_at is not None
        version = await conn.fetchval("SELECT token_version FROM users WHERE id = $1", user_id)
        assert version == 3

        # Immutable password_change audit history makes the wider check the
        # only safe downgrade outcome; it must not fail or delete audit rows.
        constraint = await conn.fetchval(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conname = 'ck_account_audit_action'"
        )
        assert "password_change" in constraint
        await conn.execute(
            """
            INSERT INTO account_audit_events
                (id, user_id, actor_type, actor_id, action, reason,
                 old_status, new_status, old_token_version, new_token_version,
                 revoked_session_count, created_at)
            VALUES ($1, $2, 'self', $3, 'password_change', 'password change',
                    'active', 'active', 3, 4, 0, now())
            """,
            uuid.uuid4(),
            user_id,
            str(user_id),
        )
    finally:
        await conn.close()
