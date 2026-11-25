"""Integration tests: refresh rotation, replay detection, concurrency, logout."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import Settings
from app.core.exceptions import InvalidTokenError, TokenReuseDetectedError
from app.models.refresh_session import RefreshSession
from app.models.user import User
from app.services.auth import AuthService
from tests.conftest import make_settings


async def _register_and_login(
    session_factory: async_sessionmaker, settings: Settings
) -> tuple[str, str]:
    async with session_factory() as session:
        await AuthService(session, settings).register(
            email="flow@example.com", password="Password123", nickname=None
        )
        await session.commit()
    async with session_factory() as session:
        result = await AuthService(session, settings).login(
            email="flow@example.com", password="Password123"
        )
        await session.commit()
    return result.access_token, result.refresh_token


async def test_refresh_rotates_tokens(
    session_factory: async_sessionmaker, settings: Settings
) -> None:
    _, first_refresh = await _register_and_login(session_factory, settings)

    async with session_factory() as session:
        result = await AuthService(session, settings).refresh(raw_refresh_token=first_refresh)
        await session.commit()

    assert result.refresh_token != first_refresh
    async with session_factory() as session:
        rows = (await session.execute(select(RefreshSession))).scalars().all()
        rotated = [r for r in rows if r.rotated_at is not None]
        assert len(rotated) == 1


async def test_replay_outside_grace_detected(
    session_factory: async_sessionmaker, migrated_db: str
) -> None:
    settings = make_settings(migrated_db, refresh_rotation_grace_seconds=0)
    _, first_refresh = await _register_and_login(session_factory, settings)

    # First refresh rotates the token.
    async with session_factory() as session:
        await AuthService(session, settings).refresh(raw_refresh_token=first_refresh)
        await session.commit()

    # Reusing the rotated token outside the grace window is theft.
    async with session_factory() as session:
        with pytest.raises(TokenReuseDetectedError):
            await AuthService(session, settings).refresh(raw_refresh_token=first_refresh)
        await session.commit()

    async with session_factory() as session:
        user = (await session.execute(select(User))).scalar_one()
        assert user.token_version == 1
        sessions = (await session.execute(select(RefreshSession))).scalars().all()
        assert all(s.revoked_at is not None for s in sessions)


async def test_concurrent_refresh_within_grace_both_succeed(
    session_factory: async_sessionmaker, settings: Settings
) -> None:
    _, first_refresh = await _register_and_login(session_factory, settings)

    async def refresh_once() -> str:
        async with session_factory() as session:
            result = await AuthService(session, settings).refresh(raw_refresh_token=first_refresh)
            await session.commit()
            return result.refresh_token

    results = await asyncio.gather(refresh_once(), refresh_once())
    assert all(token for token in results)

    async with session_factory() as session:
        user = (await session.execute(select(User))).scalar_one()
        # No false theft: token_version unchanged, sessions not all revoked.
        assert user.token_version == 0


async def test_logout_revokes_refresh_token(
    session_factory: async_sessionmaker, settings: Settings
) -> None:
    _, refresh_token = await _register_and_login(session_factory, settings)

    async with session_factory() as session:
        await AuthService(session, settings).logout(raw_refresh_token=refresh_token)
        await session.commit()

    async with session_factory() as session:
        with pytest.raises(InvalidTokenError):
            await AuthService(session, settings).refresh(raw_refresh_token=refresh_token)
