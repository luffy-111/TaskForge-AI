"""Deterministic-ish password-change concurrency matrix (Phase 03-C C-B)."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.exceptions import InvalidCredentialsError, InvalidTokenError
from app.models.refresh_session import RefreshSession
from app.models.user import User
from app.repositories.user import UserRepository
from app.services.account_lifecycle import AccountLifecycleService
from app.services.auth import AuthService


async def _register_login(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings, email: str
) -> tuple[str, str]:
    async with session_factory() as session:
        await AuthService(session, settings).register(
            email=email, password="Password123", nickname=None
        )
        await session.commit()
    async with session_factory() as session:
        result = await AuthService(session, settings).login(email=email, password="Password123")
        await session.commit()
    return result.access_token, result.refresh_token


async def _user_id(
    session_factory: async_sessionmaker[AsyncSession],
) -> tuple[uuid.UUID, str]:
    async with session_factory() as session:
        user = (await session.execute(select(User))).scalar_one()
        return user.id, user.password_hash


async def _change(session_factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID) -> str:
    async with session_factory() as session:
        user = await UserRepository(session).get_by_id(user_id)
        assert user is not None
        try:
            await AccountLifecycleService(session).change_password(
                user,
                old_password="Password123",
                new_password="NewPassword456",
                expected_token_version=0,
            )
            await session.commit()
            return "changed"
        except (InvalidCredentialsError, InvalidTokenError):
            await session.rollback()
            return "rejected"


async def _assert_no_live_sessions(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        rows = (await session.execute(select(RefreshSession))).scalars().all()
        assert rows
        assert all(row.revoked_at is not None for row in rows)


@pytest.mark.asyncio
async def test_password_change_races_refresh(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    _, refresh = await _register_login(session_factory, settings, "race-refresh@example.com")
    user_id, _ = await _user_id(session_factory)

    async def refresh_once() -> str:
        async with session_factory() as session:
            try:
                await AuthService(session, settings).refresh(raw_refresh_token=refresh)
                await session.commit()
                return "refreshed"
            except InvalidTokenError:
                await session.rollback()
                return "invalid"

    outcomes = await asyncio.gather(_change(session_factory, user_id), refresh_once())
    assert "changed" in outcomes
    async with session_factory() as session:
        user = await UserRepository(session).get_by_id(user_id)
        assert user is not None
        assert user.token_version == 1
    await _assert_no_live_sessions(session_factory)


@pytest.mark.asyncio
async def test_password_change_races_login(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    email = "race-login@example.com"
    await _register_login(session_factory, settings, email)
    user_id, _ = await _user_id(session_factory)

    async def login_once() -> str:
        async with session_factory() as session:
            try:
                await AuthService(session, settings).login(email=email, password="Password123")
                await session.commit()
                return "logged_in"
            except InvalidCredentialsError:
                await session.rollback()
                return "rejected"

    outcomes = await asyncio.gather(_change(session_factory, user_id), login_once())
    assert "changed" in outcomes
    async with session_factory() as session:
        user = await UserRepository(session).get_by_id(user_id)
        assert user is not None
        assert user.token_version == 1
    await _assert_no_live_sessions(session_factory)


@pytest.mark.asyncio
async def test_password_change_races_disable(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    await _register_login(session_factory, settings, "race-disable@example.com")
    user_id, _ = await _user_id(session_factory)

    async def disable() -> None:
        async with session_factory() as session:
            await AccountLifecycleService(session).disable_user(
                user_id, actor_id="operator", reason="concurrency test"
            )
            await session.commit()

    await asyncio.gather(_change(session_factory, user_id), disable())
    async with session_factory() as session:
        user = await UserRepository(session).get_by_id(user_id)
        assert user is not None
        assert user.status == "disabled"
        assert user.token_version >= 1
    await _assert_no_live_sessions(session_factory)


@pytest.mark.asyncio
async def test_password_change_races_forced_logout(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    await _register_login(session_factory, settings, "race-revoke@example.com")
    user_id, _ = await _user_id(session_factory)

    async def revoke() -> None:
        async with session_factory() as session:
            await AccountLifecycleService(session).revoke_user_sessions(
                user_id, actor_id="operator", reason="concurrency test"
            )
            await session.commit()

    outcomes = await asyncio.gather(_change(session_factory, user_id), revoke())
    async with session_factory() as session:
        user = await UserRepository(session).get_by_id(user_id)
        assert user is not None
        if "changed" in outcomes:
            # Password acquired the User lock first; forced logout then bumped
            # the version a second time.
            assert user.token_version == 2
        else:
            # Forced logout committed first and invalidated the password
            # request's expected token version before it acquired the lock.
            assert user.token_version == 1
    await _assert_no_live_sessions(session_factory)
