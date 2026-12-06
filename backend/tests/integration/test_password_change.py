"""Password change, account-wide revocation and audit (Phase 03-C C-B)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.exceptions import (
    AccountLockedError,
    InvalidCredentialsError,
    InvalidStateError,
    InvalidTokenError,
)
from app.core.security import verify_password
from app.models.account_lifecycle import AccountAuditEvent
from app.models.refresh_session import RefreshSession
from app.models.user import User
from app.repositories.account_lifecycle import AccountLifecycleRepository
from app.repositories.refresh_session import RefreshSessionRepository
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


async def _change(
    session_factory: async_sessionmaker[AsyncSession],
    user_id,
    *,
    old: str = "Password123",
    new: str = "NewPassword456",
    expected: int = 0,
):
    async with session_factory() as session:
        user = await UserRepository(session).get_by_id_any(user_id)
        assert user is not None
        result = await AccountLifecycleService(session).change_password(
            user,
            old_password=old,
            new_password=new,
            expected_token_version=expected,
        )
        await session.commit()
        return result


@pytest.mark.asyncio
async def test_password_change_updates_hash_revokes_sessions_and_audits(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    async with session_factory() as session:
        await AuthService(session, settings).register(
            email="password@example.com", password="Password123", nickname=None
        )
        await session.commit()
    for _ in range(2):
        async with session_factory() as session:
            await AuthService(session, settings).login(
                email="password@example.com", password="Password123"
            )
            await session.commit()
    async with session_factory() as session:
        user = (await session.execute(select(User))).scalar_one()
        user_id = user.id

    result = await _change(session_factory, user_id)

    async with session_factory() as session:
        user = await UserRepository(session).get_by_id(user_id)
        assert user is not None
        assert user.token_version == 1
        assert verify_password(user.password_hash, "NewPassword456")
        assert not verify_password(user.password_hash, "Password123")
        sessions = (await session.execute(select(RefreshSession))).scalars().all()
        assert len(sessions) == 2
        assert all(row.revoked_at is not None for row in sessions)
        audits = (
            (
                await session.execute(
                    select(AccountAuditEvent).where(AccountAuditEvent.action == "password_change")
                )
            )
            .scalars()
            .all()
        )
        assert len(audits) == 1
        audit = audits[0]
        assert audit.actor_type == "self"
        assert audit.actor_id == str(user_id)
        assert audit.old_token_version == 0
        assert audit.new_token_version == 1
        assert audit.revoked_session_count == 2
        assert "Password123" not in (audit.reason or "")
        assert "NewPassword456" not in (audit.reason or "")
        assert user.password_hash not in (audit.reason or "")

    assert result.new_token_version == 1
    assert result.revoked_session_count == 2

    # The old password cannot log in and the old refresh token is revoked.
    async with session_factory() as session:
        with pytest.raises(InvalidCredentialsError):
            await AuthService(session, settings).login(
                email="password@example.com", password="Password123"
            )
        await session.rollback()


@pytest.mark.asyncio
async def test_wrong_old_password_has_no_side_effects(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    _, refresh = await _register_login(session_factory, settings, "password-wrong@example.com")
    async with session_factory() as session:
        user = (await session.execute(select(User))).scalar_one()
        user_id, original_hash, version = user.id, user.password_hash, user.token_version

    with pytest.raises(InvalidCredentialsError):
        await _change(session_factory, user_id, old="WrongPassword1")

    async with session_factory() as session:
        user = await UserRepository(session).get_by_id(user_id)
        assert user is not None
        assert user.password_hash == original_hash
        assert user.token_version == version
        sessions = (await session.execute(select(RefreshSession))).scalars().all()
        assert all(row.revoked_at is None for row in sessions)
        assert (await session.execute(select(AccountAuditEvent))).scalars().all() == []

    async with session_factory() as session:
        rotated = await AuthService(session, settings).refresh(raw_refresh_token=refresh)
        await session.commit()
    assert rotated.refresh_token


@pytest.mark.asyncio
async def test_stale_expected_token_version_is_rejected_without_mutation(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    _, _ = await _register_login(session_factory, settings, "password-stale@example.com")
    async with session_factory() as session:
        user = (await session.execute(select(User))).scalar_one()
        user_id, original_hash = user.id, user.password_hash

    with pytest.raises(InvalidTokenError):
        await _change(session_factory, user_id, expected=99)

    async with session_factory() as session:
        user = await UserRepository(session).get_by_id(user_id)
        assert user is not None
        assert user.password_hash == original_hash
        assert user.token_version == 0
        sessions = (await session.execute(select(RefreshSession))).scalars().all()
        assert all(row.revoked_at is None for row in sessions)


@pytest.mark.asyncio
async def test_disabled_locked_and_deleted_accounts_cannot_change_password(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    _, _ = await _register_login(session_factory, settings, "password-state@example.com")
    async with session_factory() as session:
        user = (await session.execute(select(User))).scalar_one()
        user_id = user.id

    async with session_factory() as session:
        user = await UserRepository(session).get_by_id(user_id)
        assert user is not None
        user.status = "disabled"
        await session.commit()
    with pytest.raises(InvalidTokenError):
        await _change(session_factory, user_id)

    async with session_factory() as session:
        user = await UserRepository(session).get_by_id(user_id)
        assert user is not None
        user.status = "locked"
        user.locked_until = datetime.now(UTC) + timedelta(minutes=5)
        await session.commit()
    with pytest.raises(AccountLockedError):
        await _change(session_factory, user_id)

    async with session_factory() as session:
        user = await UserRepository(session).get_by_id(user_id)
        assert user is not None
        user.status = "active"
        user.locked_until = None
        user.deleted_at = datetime.now(UTC)
        await session.commit()
    with pytest.raises(InvalidStateError):
        await _change(session_factory, user_id)


@pytest.mark.asyncio
async def test_concurrent_password_changes_only_one_succeeds(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    _, _ = await _register_login(session_factory, settings, "password-race@example.com")
    async with session_factory() as session:
        user = (await session.execute(select(User))).scalar_one()
        user_id = user.id

    async def attempt(new_password: str) -> str:
        async with session_factory() as session:
            user = await UserRepository(session).get_by_id(user_id)
            assert user is not None
            try:
                await AccountLifecycleService(session).change_password(
                    user,
                    old_password="Password123",
                    new_password=new_password,
                    expected_token_version=0,
                )
                await session.commit()
                return "ok"
            except (InvalidCredentialsError, InvalidTokenError):
                await session.rollback()
                return "rejected"

    outcomes = await asyncio.gather(attempt("NewPassword456"), attempt("OtherPassword789"))
    assert sorted(outcomes) == ["ok", "rejected"]

    async with session_factory() as session:
        user = await UserRepository(session).get_by_id(user_id)
        assert user is not None
        assert user.token_version == 1
        audits = (
            (
                await session.execute(
                    select(AccountAuditEvent).where(AccountAuditEvent.action == "password_change")
                )
            )
            .scalars()
            .all()
        )
        assert len(audits) == 1
        winners = [
            password
            for password in ("NewPassword456", "OtherPassword789")
            if verify_password(user.password_hash, password)
        ]
        assert len(winners) == 1


@pytest.mark.asyncio
async def test_failed_session_revocation_rolls_back_password_and_audit(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _ = await _register_login(session_factory, settings, "password-rollback@example.com")
    async with session_factory() as session:
        user = (await session.execute(select(User))).scalar_one()
        user_id, original_hash = user.id, user.password_hash

    async def fail_revoke(self, user_id):  # noqa: ANN001
        raise RuntimeError("simulated revocation failure")

    monkeypatch.setattr(RefreshSessionRepository, "revoke_all_for_user", fail_revoke)

    with pytest.raises(RuntimeError):
        await _change(session_factory, user_id)

    async with session_factory() as session:
        user = await UserRepository(session).get_by_id(user_id)
        assert user is not None
        assert user.password_hash == original_hash
        assert user.token_version == 0
        assert (await session.execute(select(AccountAuditEvent))).scalars().all() == []


@pytest.mark.asyncio
async def test_failed_audit_write_rolls_back_every_password_change_effect(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, refresh = await _register_login(
        session_factory, settings, "password-audit-rollback@example.com"
    )
    async with session_factory() as session:
        user = (await session.execute(select(User))).scalar_one()
        user_id, original_hash = user.id, user.password_hash

    async def fail_audit(self, event):  # noqa: ANN001
        raise RuntimeError("simulated audit failure")

    monkeypatch.setattr(AccountLifecycleRepository, "add_audit", fail_audit)

    with pytest.raises(RuntimeError):
        await _change(session_factory, user_id)

    async with session_factory() as session:
        user = await UserRepository(session).get_by_id(user_id)
        assert user is not None
        assert user.password_hash == original_hash
        assert user.token_version == 0
        sessions = (await session.execute(select(RefreshSession))).scalars().all()
        assert all(row.revoked_at is None for row in sessions)
        assert (await session.execute(select(AccountAuditEvent))).scalars().all() == []

    async with session_factory() as session:
        rotated = await AuthService(session, settings).refresh(raw_refresh_token=refresh)
        await session.commit()
    assert rotated.refresh_token
