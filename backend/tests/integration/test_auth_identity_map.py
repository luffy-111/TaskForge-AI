"""Deterministic identity-map freshness and auth concurrency tests (C-A-R-FIX).

Each test uses a real isolated PostgreSQL database, independent AsyncSession
instances/connections and explicit asyncio Events as gates. The tests target
the C-A lock-order paths where a prior ORM load can leave stale attributes in
the SQLAlchemy identity map.

Prefix expectations (run before the fix):
- T1, T2, T3, T4, T5 demonstrate failures caused by stale locked-state reads.
- T6 documents that Task Admission uses a scalar status query and is not
  affected by the same root cause.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import app.services.task as task_service_module
from app.core.config import Settings
from app.core.exceptions import (
    AccountLockedError,
    InvalidCredentialsError,
    InvalidTokenError,
    TokenReuseDetectedError,
)
from app.core.security import hash_password, hash_refresh_token
from app.models.account_lifecycle import AccountLifecycleJob
from app.models.refresh_session import RefreshSession
from app.models.task import Task
from app.models.user import User
from app.repositories.user import UserRepository
from app.schemas.task import TaskCreate
from app.services.account_lifecycle import AccountLifecycleService
from app.services.auth import AuthService
from app.services.task import TaskService
from tests.conftest import make_settings

PASSWORD = "Password123"
NEW_PASSWORD = "NewPassword123"


async def _create_user(
    factory: async_sessionmaker[AsyncSession],
    email: str,
    *,
    password: str = PASSWORD,
) -> uuid.UUID:
    async with factory() as session:
        user = await UserRepository(session).create(
            email=email,
            password_hash=hash_password(password),
            nickname=None,
        )
        await session.commit()
        return user.id


async def _login(
    factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    email: str,
    *,
    password: str = PASSWORD,
) -> str:
    async with factory() as session:
        result = await AuthService(session, settings).login(email=email, password=password)
        await session.commit()
        return result.refresh_token


async def _user(factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID) -> User:
    async with factory() as session:
        user = await UserRepository(session).get_by_id_any(user_id)
        assert user is not None
        return user


async def _sessions(
    factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID
) -> list[RefreshSession]:
    async with factory() as session:
        result = await session.execute(
            select(RefreshSession)
            .where(RefreshSession.user_id == user_id)
            .order_by(RefreshSession.created_at, RefreshSession.id)
        )
        return list(result.scalars().all())


async def _session_for_token(
    factory: async_sessionmaker[AsyncSession], raw_token: str
) -> RefreshSession:
    async with factory() as session:
        return (
            await session.execute(
                select(RefreshSession).where(
                    RefreshSession.token_hash == hash_refresh_token(raw_token)
                )
            )
        ).scalar_one()


async def _gate_user_lock(
    auth: AuthService, entered: asyncio.Event, release: asyncio.Event
) -> None:
    original = auth.users.get_by_id_for_update

    async def gated(uid: uuid.UUID) -> User | None:
        entered.set()
        await release.wait()
        return await original(uid)

    auth.users.get_by_id_for_update = gated  # type: ignore[method-assign]


@pytest.mark.asyncio
async def test_locked_user_read_does_not_discard_pending_session_changes(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """populate_existing must not clobber a legal pending ORM modification.

    The lock query autoflushes pending changes before re-reading the row, so
    the flushed value is the value observed under the lock.
    """
    user_id = await _create_user(session_factory, "pending-change@example.com")
    async with session_factory() as session:
        repo = UserRepository(session)
        user = await repo.get_by_id_any(user_id)
        assert user is not None
        user.nickname = "pending-nickname"
        locked = await repo.get_by_id_for_update(user_id)
        assert locked is user
        assert locked.nickname == "pending-nickname"
        await session.commit()

    fresh = await _user(session_factory, user_id)
    assert fresh.nickname == "pending-nickname"


@pytest.mark.asyncio
async def test_t1_login_cannot_bypass_concurrent_temporary_lockout(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    user_id = await _create_user(session_factory, "t1-login-lock@example.com")
    entered = asyncio.Event()
    release = asyncio.Event()

    async with session_factory() as login_session:
        auth = AuthService(login_session, settings)
        await _gate_user_lock(auth, entered, release)
        task = asyncio.create_task(auth.login(email="t1-login-lock@example.com", password=PASSWORD))
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            async with session_factory() as lock_session:
                repo = UserRepository(lock_session)
                for _ in range(settings.login_max_failures):
                    await repo.register_login_failure(
                        user_id,
                        max_failures=settings.login_max_failures,
                        lockout_minutes=settings.login_lockout_minutes,
                    )
                await lock_session.commit()
        finally:
            release.set()

        with pytest.raises(AccountLockedError):
            await asyncio.wait_for(task, timeout=5)

    user = await _user(session_factory, user_id)
    assert user.status == "locked"
    assert user.locked_until is not None
    assert user.locked_until > datetime.now(UTC)
    assert await _sessions(session_factory, user_id) == []


@pytest.mark.asyncio
async def test_t2_login_rejects_a_password_hash_changed_after_verification(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    user_id = await _create_user(session_factory, "t2-password-change@example.com")
    entered = asyncio.Event()
    release = asyncio.Event()

    async with session_factory() as login_session:
        auth = AuthService(login_session, settings)
        await _gate_user_lock(auth, entered, release)
        task = asyncio.create_task(
            auth.login(email="t2-password-change@example.com", password=PASSWORD)
        )
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            async with session_factory() as change_session:
                user = await UserRepository(change_session).get_by_id_any(user_id)
                assert user is not None
                user.password_hash = hash_password(NEW_PASSWORD)
                await change_session.commit()
        finally:
            release.set()

        with pytest.raises(InvalidCredentialsError):
            await asyncio.wait_for(task, timeout=5)

    assert await _sessions(session_factory, user_id) == []
    new_refresh = await _login(
        session_factory,
        settings,
        "t2-password-change@example.com",
        password=NEW_PASSWORD,
    )
    assert new_refresh
    assert len(await _sessions(session_factory, user_id)) == 1


@pytest.mark.asyncio
async def test_t3_concurrent_refresh_within_grace_uses_fresh_rotated_at(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    user_id = await _create_user(session_factory, "t3-grace@example.com")
    first_refresh = await _login(session_factory, settings, "t3-grace@example.com")
    entered = asyncio.Event()
    release = asyncio.Event()
    observed: list[datetime | None] = []

    async with session_factory() as session_a, session_factory() as session_b:
        auth_a = AuthService(session_a, settings)
        auth_b = AuthService(session_b, settings)
        await _gate_user_lock(auth_b, entered, release)
        original_session_lock = auth_b.refresh_sessions.get_by_hash_for_update

        async def observed_lock(token_hash: str) -> RefreshSession | None:
            row = await original_session_lock(token_hash)
            observed.append(row.rotated_at if row is not None else None)
            return row

        auth_b.refresh_sessions.get_by_hash_for_update = observed_lock  # type: ignore[method-assign]
        task_b = asyncio.create_task(auth_b.refresh(raw_refresh_token=first_refresh))
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            result_a = await auth_a.refresh(raw_refresh_token=first_refresh)
            await session_a.commit()
            rotated_a = (await _session_for_token(session_factory, first_refresh)).rotated_at
            assert rotated_a is not None
        finally:
            release.set()

        result_b = await asyncio.wait_for(task_b, timeout=5)
        await session_b.commit()

    final = await _session_for_token(session_factory, first_refresh)
    assert result_a.refresh_token != first_refresh
    assert result_b.refresh_token != first_refresh
    assert observed == [rotated_a]
    assert final.rotated_at == rotated_a
    assert len(await _sessions(session_factory, user_id)) == 3


@pytest.mark.asyncio
async def test_t3_concurrent_refresh_outside_grace_enters_reuse_detection(
    session_factory: async_sessionmaker[AsyncSession],
    migrated_db: str,
) -> None:
    settings = make_settings(migrated_db, refresh_rotation_grace_seconds=0)
    user_id = await _create_user(session_factory, "t3-theft@example.com")
    first_refresh = await _login(session_factory, settings, "t3-theft@example.com")
    entered = asyncio.Event()
    release = asyncio.Event()
    observed: list[datetime | None] = []

    async with session_factory() as session_a, session_factory() as session_b:
        auth_a = AuthService(session_a, settings)
        auth_b = AuthService(session_b, settings)
        await _gate_user_lock(auth_b, entered, release)
        original_session_lock = auth_b.refresh_sessions.get_by_hash_for_update

        async def observed_lock(token_hash: str) -> RefreshSession | None:
            row = await original_session_lock(token_hash)
            observed.append(row.rotated_at if row is not None else None)
            return row

        auth_b.refresh_sessions.get_by_hash_for_update = observed_lock  # type: ignore[method-assign]
        task_b = asyncio.create_task(auth_b.refresh(raw_refresh_token=first_refresh))
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            await auth_a.refresh(raw_refresh_token=first_refresh)
            await session_a.commit()
            await asyncio.sleep(0.02)
        finally:
            release.set()

        with pytest.raises(TokenReuseDetectedError):
            await asyncio.wait_for(task_b, timeout=5)

    assert observed and observed[0] is not None
    user = await _user(session_factory, user_id)
    assert user.token_version == 1
    sessions = await _sessions(session_factory, user_id)
    assert len(sessions) == 2
    assert all(row.revoked_at is not None for row in sessions)


@pytest.mark.asyncio
async def test_t4_forced_logout_is_not_bypassed_by_an_inflight_refresh(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    user_id = await _create_user(session_factory, "t4-revoke@example.com")
    first_refresh = await _login(session_factory, settings, "t4-revoke@example.com")
    entered = asyncio.Event()
    release = asyncio.Event()

    async with session_factory() as refresh_session:
        auth = AuthService(refresh_session, settings)
        await _gate_user_lock(auth, entered, release)
        task = asyncio.create_task(auth.refresh(raw_refresh_token=first_refresh))
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            async with session_factory() as lifecycle:
                await AccountLifecycleService(lifecycle).revoke_user_sessions(
                    user_id, actor_id="operator", reason="t4"
                )
                await lifecycle.commit()
        finally:
            release.set()

        with pytest.raises(InvalidTokenError):
            await asyncio.wait_for(task, timeout=5)

    user = await _user(session_factory, user_id)
    sessions = await _sessions(session_factory, user_id)
    assert user.token_version == 1
    assert len(sessions) == 1
    assert sessions[0].revoked_at is not None


@pytest.mark.asyncio
async def test_t5_enable_does_not_revive_an_inflight_revoked_refresh(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    user_id = await _create_user(session_factory, "t5-enable@example.com")
    first_refresh = await _login(session_factory, settings, "t5-enable@example.com")
    entered = asyncio.Event()
    release = asyncio.Event()

    async with session_factory() as refresh_session:
        auth = AuthService(refresh_session, settings)
        await _gate_user_lock(auth, entered, release)
        task = asyncio.create_task(auth.refresh(raw_refresh_token=first_refresh))
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            async with session_factory() as lifecycle:
                service = AccountLifecycleService(lifecycle)
                await service.disable_user(user_id, actor_id="operator", reason="t5")
                await lifecycle.commit()
            async with session_factory() as lifecycle:
                job = (await lifecycle.execute(select(AccountLifecycleJob))).scalar_one()
                job.status = "completed"
                job.completed_at = datetime.now(UTC)
                await lifecycle.commit()
            async with session_factory() as lifecycle:
                await AccountLifecycleService(lifecycle).enable_user(
                    user_id, actor_id="operator", reason="t5"
                )
                await lifecycle.commit()
        finally:
            release.set()

        with pytest.raises(InvalidTokenError):
            await asyncio.wait_for(task, timeout=5)

    user = await _user(session_factory, user_id)
    sessions = await _sessions(session_factory, user_id)
    assert user.status == "active"
    assert user.token_version == 2
    assert len(sessions) == 1
    assert sessions[0].revoked_at is not None

    new_refresh = await _login(session_factory, settings, "t5-enable@example.com")
    assert new_refresh
    assert len(await _sessions(session_factory, user_id)) == 2


@pytest.mark.asyncio
async def test_t6_task_admission_reads_fresh_disabled_status_after_lock(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = await _create_user(session_factory, "t6-admission@example.com")
    entered = asyncio.Event()
    release = asyncio.Event()
    original_lock = task_service_module.acquire_user_admission_row_lock

    async def gated(session: AsyncSession, uid: uuid.UUID, *, timeout_seconds: float) -> bool:
        entered.set()
        await release.wait()
        return await original_lock(session, uid, timeout_seconds=timeout_seconds)

    monkeypatch.setattr(task_service_module, "acquire_user_admission_row_lock", gated)

    async def create_task() -> None:
        async with session_factory() as session:
            try:
                await TaskService(session, user_id, settings).create(
                    TaskCreate(objective="must not be created"), None
                )
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    async with session_factory() as disable_session:
        await AccountLifecycleService(disable_session).disable_user(
            user_id, actor_id="operator", reason="t6"
        )
        task = asyncio.create_task(create_task())
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            await disable_session.commit()
        finally:
            release.set()

        with pytest.raises(InvalidTokenError):
            await asyncio.wait_for(task, timeout=10)

    assert (await _user(session_factory, user_id)).status == "disabled"
    async with session_factory() as session:
        count = (await session.execute(select(func.count()).select_from(Task))).scalar_one()
        assert count == 0
