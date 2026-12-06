"""Bounded physical retention cleanup for Refresh Sessions (Phase 03-C C-B)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.maintenance import EXIT_OK, _validated_args, run_command
from app.core.config import Settings
from app.models.refresh_session import RefreshSession
from app.repositories.refresh_session import RefreshSessionRepository
from app.repositories.user import UserRepository
from app.services.refresh_session_retention import (
    RefreshSessionRetentionService,
    RetentionConfigurationError,
)


async def _user(factory: async_sessionmaker[AsyncSession]) -> uuid.UUID:
    async with factory() as session:
        user = await UserRepository(session).create(
            email="retention@example.com", password_hash="not-used", nickname=None
        )
        await session.commit()
        return user.id


async def _session(
    factory: async_sessionmaker[AsyncSession],
    user_id: uuid.UUID,
    *,
    expires_at: datetime,
    revoked: bool = False,
) -> uuid.UUID:
    async with factory() as session:
        row = await RefreshSessionRepository(session).create(
            user_id=user_id,
            token_hash=uuid.uuid4().hex,
            expires_at=expires_at,
        )
        if revoked:
            row.revoked_at = datetime.now(UTC)
        await session.commit()
        return row.id


async def _remaining(factory: async_sessionmaker[AsyncSession]) -> set[uuid.UUID]:
    async with factory() as session:
        return set((await session.execute(select(RefreshSession.id))).scalars().all())


@pytest.mark.asyncio
async def test_dry_run_counts_only_rows_expired_at_least_seven_days(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _user(session_factory)
    now = datetime.now(UTC)
    old = await _session(session_factory, user_id, expires_at=now - timedelta(days=8))
    await _session(session_factory, user_id, expires_at=now - timedelta(days=7))
    await _session(session_factory, user_id, expires_at=now - timedelta(days=1))
    await _session(session_factory, user_id, expires_at=now + timedelta(days=1))
    await _session(
        session_factory,
        user_id,
        expires_at=now + timedelta(days=1),
        revoked=True,
    )

    async with session_factory() as session:
        stats = await RefreshSessionRetentionService(session).run(apply=False, now=now)

    assert stats.dry_run is True
    assert stats.eligible_total == 1
    assert stats.deleted == 0
    assert stats.batches == 0
    assert old in await _remaining(session_factory)


@pytest.mark.asyncio
async def test_apply_physically_deletes_only_eligible_rows(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _user(session_factory)
    now = datetime.now(UTC)
    old = await _session(session_factory, user_id, expires_at=now - timedelta(days=8))
    boundary = await _session(session_factory, user_id, expires_at=now - timedelta(days=7))
    unexpired = await _session(session_factory, user_id, expires_at=now + timedelta(days=1))

    async with session_factory() as session:
        stats = await RefreshSessionRetentionService(session).run(apply=True, now=now)

    remaining = await _remaining(session_factory)
    assert stats.deleted == 1
    assert stats.batches == 1
    assert old not in remaining
    assert boundary in remaining
    assert unexpired in remaining

    # Idempotent second run deletes nothing.
    async with session_factory() as session:
        again = await RefreshSessionRetentionService(session).run(apply=True, now=now)
    assert again.deleted == 0
    assert again.eligible_total == 0
    assert again.exhausted is True


@pytest.mark.asyncio
async def test_batches_are_bounded_and_exhaustion_is_reported(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _user(session_factory)
    now = datetime.now(UTC)
    for _ in range(5):
        await _session(session_factory, user_id, expires_at=now - timedelta(days=9))

    async with session_factory() as session:
        service = RefreshSessionRetentionService(session)
        first = await service.run(apply=True, now=now, batch_size=2, max_batches=1)
        assert first.deleted == 2
        assert first.batches == 1
        assert first.exhausted is False

        second = await service.run(apply=True, now=now, batch_size=2, max_batches=10)
        assert second.deleted == 3
        assert second.exhausted is True

    async with session_factory() as session:
        assert (await session.execute(select(RefreshSession))).scalars().all() == []


@pytest.mark.asyncio
async def test_retention_window_below_seven_days_and_bad_bounds_are_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        service = RefreshSessionRetentionService(session)
        for days in (0, 1, 6):
            with pytest.raises(RetentionConfigurationError):
                await service.run(apply=False, retention_days=days)
        with pytest.raises(RetentionConfigurationError):
            await service.run(apply=False, batch_size=0)
        with pytest.raises(RetentionConfigurationError):
            await service.run(apply=False, max_batches=0)


@pytest.mark.asyncio
async def test_skip_locked_rows_are_left_for_a_later_run(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _user(session_factory)
    now = datetime.now(UTC)
    locked = await _session(session_factory, user_id, expires_at=now - timedelta(days=9))
    other = await _session(session_factory, user_id, expires_at=now - timedelta(days=8))

    async with session_factory() as holder:
        await holder.execute(
            select(RefreshSession).where(RefreshSession.id == locked).with_for_update()
        )
        async with session_factory() as worker:
            stats = await RefreshSessionRetentionService(worker).run(
                apply=True, now=now, batch_size=10
            )
        await holder.rollback()

    remaining = await _remaining(session_factory)
    assert stats.deleted == 1
    assert stats.exhausted is False
    assert locked in remaining
    assert other not in remaining

    async with session_factory() as session:
        final = await RefreshSessionRetentionService(session).run(
            apply=True, now=now, batch_size=10
        )
    assert final.deleted == 1
    assert final.exhausted is True
    assert await _remaining(session_factory) == set()


@pytest.mark.asyncio
async def test_cli_defaults_to_dry_run_and_apply_is_explicit(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    user_id = await _user(session_factory)
    old = await _session(session_factory, user_id, expires_at=datetime.now(UTC) - timedelta(days=8))

    dry_args = _validated_args(["retention", "refresh-sessions"])
    code, payload = await run_command(dry_args, settings)
    assert code == EXIT_OK
    assert payload["mode"] == "dry_run"
    assert payload["stats"]["eligible_total"] == 1
    assert payload["stats"]["deleted"] == 0
    assert old in await _remaining(session_factory)

    apply_args = _validated_args(["retention", "refresh-sessions", "--apply"])
    code, payload = await run_command(apply_args, settings)
    assert code == EXIT_OK
    assert payload["mode"] == "apply"
    assert payload["stats"]["deleted"] == 1
    assert old not in await _remaining(session_factory)

    serialized = str(payload).lower()
    for forbidden in ("token", "hash", "password", "authorization"):
        assert forbidden not in serialized


def test_cli_rejects_cutoff_below_seven_days(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        _validated_args(["retention", "refresh-sessions", "--retention-days", "6"])
    assert "retention days must be between 7 and 3650" in capsys.readouterr().err
