"""Real PostgreSQL checks for the 0004 account lifecycle migration."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.account_lifecycle import AccountAuditEvent, AccountLifecycleJob
from app.repositories.account_lifecycle import AccountLifecycleRepository
from app.repositories.user import UserRepository


async def _user(factory: async_sessionmaker[AsyncSession], email: str) -> uuid.UUID:
    async with factory() as session:
        user = await UserRepository(session).create(
            email=email, password_hash="not-used", nickname=None
        )
        await session.commit()
        return user.id


async def _audit(session: AsyncSession, user_id: uuid.UUID, version: int) -> AccountAuditEvent:
    return await AccountLifecycleRepository(session).add_audit(
        AccountAuditEvent(
            user_id=user_id,
            actor_type="cli",
            actor_id="operator",
            action="disable_user",
            old_status="active",
            new_status="disabled",
            old_token_version=version,
            new_token_version=version + 1,
        )
    )


@pytest.mark.asyncio
async def test_0004_tables_indexes_and_partial_unique_constraint(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        tables = set(
            (
                await session.execute(
                    text(
                        "SELECT to_regclass('account_audit_events'), "
                        "to_regclass('account_lifecycle_jobs')"
                    )
                )
            ).one()
        )
        assert tables == {"account_audit_events", "account_lifecycle_jobs"}

        indexdef = await session.scalar(
            text(
                "SELECT indexdef FROM pg_indexes " "WHERE indexname = 'uk_account_jobs_unfinished'"
            )
        )
        assert indexdef is not None
        assert "UNIQUE" in indexdef
        assert "WHERE" in indexdef
        assert "pending" in indexdef and "running" in indexdef and "failed" in indexdef

        constraints = {
            row[0]
            for row in (
                await session.execute(
                    text(
                        "SELECT conname FROM pg_constraint "
                        "WHERE conname LIKE 'ck_account_%' "
                        "OR conname = 'uk_account_jobs_audit_event'"
                    )
                )
            ).all()
        }
        assert constraints == {
            "ck_account_audit_actor_type",
            "ck_account_audit_action",
            "ck_account_audit_status",
            "ck_account_audit_token_version",
            "ck_account_audit_revoked_count",
            "ck_account_jobs_action",
            "ck_account_jobs_status",
            "ck_account_jobs_attempts",
            "ck_account_jobs_lease_generation",
            "uk_account_jobs_audit_event",
        }


@pytest.mark.asyncio
async def test_0004_partial_unique_allows_new_cycle_after_completion(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _user(session_factory, "migration-0004@example.com")
    async with session_factory() as session:
        repo = AccountLifecycleRepository(session)
        first = await _audit(session, user_id, 0)
        job = await repo.add_job(
            AccountLifecycleJob(user_id=user_id, audit_event_id=first.id, status="pending")
        )
        await session.commit()

    async with session_factory() as session:
        repo = AccountLifecycleRepository(session)
        second = await _audit(session, user_id, 1)
        with pytest.raises(IntegrityError):
            await repo.add_job(
                AccountLifecycleJob(user_id=user_id, audit_event_id=second.id, status="pending")
            )
        await session.rollback()

    async with session_factory() as session:
        row = (await session.execute(select(AccountLifecycleJob))).scalar_one()
        assert row.id == job.id
        row.status = "completed"
        row.completed_at = datetime.now(UTC)
        await session.commit()

    async with session_factory() as session:
        repo = AccountLifecycleRepository(session)
        third = await _audit(session, user_id, 2)
        await repo.add_job(
            AccountLifecycleJob(user_id=user_id, audit_event_id=third.id, status="pending")
        )
        await session.commit()

    async with session_factory() as session:
        rows = (await session.execute(select(AccountLifecycleJob))).scalars().all()
        assert len(rows) == 2


@pytest.mark.asyncio
async def test_0004_check_constraints_reject_invalid_audit_values(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _user(session_factory, "migration-0004-check@example.com")
    async with session_factory() as session:
        session.add(
            AccountAuditEvent(
                user_id=user_id,
                actor_type="invented",
                actor_id="operator",
                action="disable_user",
                old_status="active",
                new_status="disabled",
                old_token_version=0,
                new_token_version=1,
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()
