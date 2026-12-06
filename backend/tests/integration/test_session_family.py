"""Session Family behaviour and Refresh-only logout (Phase 03-C C-B)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.exceptions import InvalidTokenError
from app.core.security import hash_refresh_token
from app.models.refresh_session import RefreshSession
from app.models.user import User
from app.services.auth import AuthService


async def _register(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings, email: str
) -> None:
    async with session_factory() as session:
        await AuthService(session, settings).register(
            email=email, password="Password123", nickname=None
        )
        await session.commit()


async def _login(session_factory: async_sessionmaker[AsyncSession], settings: Settings, email: str):
    async with session_factory() as session:
        result = await AuthService(session, settings).login(email=email, password="Password123")
        await session.commit()
    return result


async def _sessions(
    session_factory: async_sessionmaker[AsyncSession],
) -> list[RefreshSession]:
    async with session_factory() as session:
        return list((await session.execute(select(RefreshSession))).scalars().all())


async def _user(session_factory: async_sessionmaker[AsyncSession]) -> User:
    async with session_factory() as session:
        return (await session.execute(select(User))).scalar_one()


@pytest.mark.asyncio
async def test_login_creates_independent_family_and_rotation_inherits_it(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    await _register(session_factory, settings, "family@example.com")
    first = await _login(session_factory, settings, "family@example.com")
    second = await _login(session_factory, settings, "family@example.com")

    async with session_factory() as session:
        rotated = await AuthService(session, settings).refresh(
            raw_refresh_token=first.refresh_token
        )
        await session.commit()

    rows = await _sessions(session_factory)
    assert len(rows) == 3
    by_hash = {row.token_hash: row for row in rows}
    first_row = by_hash[hash_refresh_token(first.refresh_token)]
    second_row = by_hash[hash_refresh_token(second.refresh_token)]
    successor = by_hash[hash_refresh_token(rotated.refresh_token)]
    assert first_row.family_id != second_row.family_id
    assert successor.family_id == first_row.family_id
    assert first_row.rotated_at is not None
    assert successor.revoked_at is None


@pytest.mark.asyncio
async def test_logout_with_rotated_token_revokes_successors_only_in_its_family(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    await _register(session_factory, settings, "family-logout@example.com")
    first = await _login(session_factory, settings, "family-logout@example.com")
    other = await _login(session_factory, settings, "family-logout@example.com")

    async with session_factory() as session:
        rotated = await AuthService(session, settings).refresh(
            raw_refresh_token=first.refresh_token
        )
        await session.commit()

    # The old token is already rotated; it must still identify and revoke the
    # family, including the successor that replaced it.
    async with session_factory() as session:
        await AuthService(session, settings).logout(raw_refresh_token=first.refresh_token)
        await session.commit()

    rows = await _sessions(session_factory)
    first_row = next(
        row for row in rows if row.token_hash == hash_refresh_token(first.refresh_token)
    )
    successor = next(
        row for row in rows if row.token_hash == hash_refresh_token(rotated.refresh_token)
    )
    other_row = next(
        row for row in rows if row.token_hash == hash_refresh_token(other.refresh_token)
    )
    assert first_row.revoked_at is not None
    assert successor.revoked_at is not None
    assert other_row.revoked_at is None
    assert (await _user(session_factory)).token_version == 0

    async with session_factory() as session:
        with pytest.raises(InvalidTokenError):
            await AuthService(session, settings).refresh(raw_refresh_token=rotated.refresh_token)
        with pytest.raises(InvalidTokenError):
            await AuthService(session, settings).refresh(raw_refresh_token=first.refresh_token)
        await session.rollback()

    # The independent device remains usable.
    async with session_factory() as session:
        still_valid = await AuthService(session, settings).refresh(
            raw_refresh_token=other.refresh_token
        )
        await session.commit()
    assert still_valid.refresh_token


@pytest.mark.asyncio
async def test_logout_accepts_expired_and_already_revoked_tokens_without_signal(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    await _register(session_factory, settings, "family-expired@example.com")
    first = await _login(session_factory, settings, "family-expired@example.com")
    other = await _login(session_factory, settings, "family-expired@example.com")

    async with session_factory() as session:
        rotated = await AuthService(session, settings).refresh(
            raw_refresh_token=first.refresh_token
        )
        await session.commit()

    # Expire the rotated ancestor but leave its successor unrevoked.
    async with session_factory() as session:
        row = (
            await session.execute(
                select(RefreshSession).where(
                    RefreshSession.token_hash == hash_refresh_token(first.refresh_token)
                )
            )
        ).scalar_one()
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()

    async with session_factory() as session:
        await AuthService(session, settings).logout(raw_refresh_token=first.refresh_token)
        await session.commit()

    rows = await _sessions(session_factory)
    successor = next(
        row for row in rows if row.token_hash == hash_refresh_token(rotated.refresh_token)
    )
    other_row = next(
        row for row in rows if row.token_hash == hash_refresh_token(other.refresh_token)
    )
    assert successor.revoked_at is not None
    assert other_row.revoked_at is None

    # A second logout with the same already-revoked token stays a silent no-op.
    async with session_factory() as session:
        await AuthService(session, settings).logout(raw_refresh_token=first.refresh_token)
        await session.commit()

    async with session_factory() as session:
        with pytest.raises(InvalidTokenError):
            await AuthService(session, settings).refresh(raw_refresh_token=rotated.refresh_token)
        await session.rollback()


@pytest.mark.asyncio
async def test_logout_nonexistent_token_is_a_no_op(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    async with session_factory() as session:
        await AuthService(session, settings).logout(raw_refresh_token="does-not-exist")
        await session.commit()
    assert await _sessions(session_factory) == []


@pytest.mark.asyncio
async def test_concurrent_logout_and_refresh_do_not_deadlock_or_resurrect(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    await _register(session_factory, settings, "family-race@example.com")
    login = await _login(session_factory, settings, "family-race@example.com")

    async def refresh_once() -> bool:
        async with session_factory() as session:
            try:
                await AuthService(session, settings).refresh(raw_refresh_token=login.refresh_token)
                await session.commit()
                return True
            except InvalidTokenError:
                await session.rollback()
                return False

    async def logout_once() -> None:
        async with session_factory() as session:
            await AuthService(session, settings).logout(raw_refresh_token=login.refresh_token)
            await session.commit()

    await asyncio.gather(refresh_once(), logout_once())
    rows = await _sessions(session_factory)
    assert rows
    assert all(row.revoked_at is not None for row in rows)


@pytest.mark.asyncio
async def test_families_never_cross_users(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    await _register(session_factory, settings, "family-a@example.com")
    await _register(session_factory, settings, "family-b@example.com")
    first = await _login(session_factory, settings, "family-a@example.com")
    second = await _login(session_factory, settings, "family-b@example.com")

    async with session_factory() as session:
        await AuthService(session, settings).logout(raw_refresh_token=first.refresh_token)
        await session.commit()

    rows = await _sessions(session_factory)
    first_row = next(
        row for row in rows if row.token_hash == hash_refresh_token(first.refresh_token)
    )
    second_row = next(
        row for row in rows if row.token_hash == hash_refresh_token(second.refresh_token)
    )
    assert first_row.family_id != second_row.family_id
    assert first_row.revoked_at is not None
    assert second_row.revoked_at is None

    async with session_factory() as session:
        rotated = await AuthService(session, settings).refresh(
            raw_refresh_token=second.refresh_token
        )
        await session.commit()
    assert rotated.refresh_token
