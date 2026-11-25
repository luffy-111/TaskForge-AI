"""Integration tests: user persistence, uniqueness, refresh-session storage."""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import Settings
from app.core.exceptions import ConflictError
from app.core.security import hash_refresh_token
from app.models.refresh_session import RefreshSession
from app.models.user import User
from app.services.auth import AuthService


async def test_register_persists_hashed_password(
    session_factory: async_sessionmaker, settings: Settings
) -> None:
    async with session_factory() as session:
        service = AuthService(session, settings)
        user = await service.register(
            email="alice@example.com", password="Password123", nickname="Alice"
        )
        await session.commit()
        user_id = user.id

    async with session_factory() as session:
        row = await session.get(User, user_id)
        assert row is not None
        assert row.email == "alice@example.com"
        assert row.password_hash != "Password123"
        assert row.password_hash.startswith("$argon2")


async def test_duplicate_email_raises_conflict(
    session_factory: async_sessionmaker, settings: Settings
) -> None:
    async with session_factory() as session:
        service = AuthService(session, settings)
        await service.register(email="dup@example.com", password="Password123", nickname=None)
        await session.commit()

    async with session_factory() as session:
        service = AuthService(session, settings)
        with pytest.raises(ConflictError):
            await service.register(email="dup@example.com", password="Password123", nickname=None)


async def test_unique_index_enforced_at_database(
    session_factory: async_sessionmaker,
) -> None:
    async with session_factory() as session:
        session.add(User(email="idx@example.com", password_hash="h"))
        await session.commit()

    async with session_factory() as session:
        session.add(User(email="idx@example.com", password_hash="h"))
        with pytest.raises(IntegrityError):
            await session.commit()


async def test_refresh_session_stores_hash_only(
    session_factory: async_sessionmaker, settings: Settings
) -> None:
    async with session_factory() as session:
        service = AuthService(session, settings)
        await service.register(email="hash@example.com", password="Password123", nickname=None)
        await session.commit()

    async with session_factory() as session:
        service = AuthService(session, settings)
        result = await service.login(email="hash@example.com", password="Password123")
        await session.commit()

    async with session_factory() as session:
        rows = (await session.execute(select(RefreshSession))).scalars().all()
        assert len(rows) == 1
        stored = rows[0].token_hash
        assert stored == hash_refresh_token(result.refresh_token)
        assert result.refresh_token not in stored
        assert rows[0].rotated_at is None
        assert rows[0].revoked_at is None
