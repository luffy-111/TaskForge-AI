"""Real PostgreSQL tests for C-A account lifecycle atomicity and races."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import app.services.task as task_service_module
from app.core.config import Settings
from app.core.exceptions import (
    InvalidCredentialsError,
    InvalidStateError,
    InvalidTokenError,
)
from app.core.security import hash_password, hash_refresh_token
from app.models.account_lifecycle import AccountAuditEvent, AccountLifecycleJob
from app.models.refresh_session import RefreshSession
from app.models.task import Task
from app.models.user import User
from app.repositories.account_lifecycle import AccountLifecycleRepository
from app.repositories.refresh_session import RefreshSessionRepository
from app.repositories.user import UserRepository
from app.schemas.task import TaskCreate
from app.services.account_lifecycle import AccountLifecycleService
from app.services.auth import AuthService
from app.services.task import TaskService

PASSWORD = "Password123"


async def _create_user(
    factory: async_sessionmaker[AsyncSession],
    email: str,
    *,
    status: str = "active",
    deleted: bool = False,
) -> uuid.UUID:
    async with factory() as session:
        user = await UserRepository(session).create(
            email=email, password_hash=hash_password(PASSWORD), nickname=None
        )
        user.status = status
        if deleted:
            user.deleted_at = datetime.now(UTC)
        await session.commit()
        return user.id


async def _add_refresh_session(
    factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID
) -> str:
    raw = f"refresh-{uuid.uuid4()}"
    async with factory() as session:
        await RefreshSessionRepository(session).create(
            user_id=user_id,
            token_hash=hash_refresh_token(raw),
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
        await session.commit()
    return raw


async def _count(factory: async_sessionmaker[AsyncSession], model: type[object]) -> int:
    async with factory() as session:
        return int((await session.execute(select(func.count()).select_from(model))).scalar_one())


async def _user(factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID) -> User:
    async with factory() as session:
        row = await UserRepository(session).get_by_id_any(user_id)
        assert row is not None
        return row


async def _session_rows(
    factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID
) -> list[RefreshSession]:
    async with factory() as session:
        result = await session.execute(
            select(RefreshSession)
            .where(RefreshSession.user_id == user_id)
            .order_by(RefreshSession.created_at)
        )
        return list(result.scalars().all())


async def _audit_rows(
    factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID
) -> list[AccountAuditEvent]:
    async with factory() as session:
        result = await session.execute(
            select(AccountAuditEvent)
            .where(AccountAuditEvent.user_id == user_id)
            .order_by(AccountAuditEvent.created_at)
        )
        return list(result.scalars().all())


async def _jobs(
    factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID
) -> list[AccountLifecycleJob]:
    async with factory() as session:
        result = await session.execute(
            select(AccountLifecycleJob)
            .where(AccountLifecycleJob.user_id == user_id)
            .order_by(AccountLifecycleJob.created_at)
        )
        return list(result.scalars().all())


async def _disable(
    factory: async_sessionmaker[AsyncSession],
    user_id: uuid.UUID,
    *,
    operation_id: str | None = None,
) -> None:
    async with factory() as session:
        await AccountLifecycleService(session).disable_user(
            user_id,
            actor_id="operator",
            reason="test",
            operation_id=operation_id,
        )
        await session.commit()


async def _complete_jobs(factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID) -> None:
    async with factory() as session:
        jobs = list(
            (
                await session.execute(
                    select(AccountLifecycleJob).where(
                        AccountLifecycleJob.user_id == user_id,
                        AccountLifecycleJob.status == "pending",
                    )
                )
            )
            .scalars()
            .all()
        )
        for job in jobs:
            job.status = "completed"
            job.completed_at = datetime.now(UTC)
        await session.commit()


@pytest.mark.asyncio
async def test_disable_atomically_revokes_sessions_audits_and_queues_job(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory, "disable@example.com")
    await _add_refresh_session(session_factory, user_id)
    await _add_refresh_session(session_factory, user_id)

    async with session_factory() as session:
        result = await AccountLifecycleService(session).disable_user(
            user_id, actor_id="cli-operator", reason="security incident"
        )
        await session.commit()

    user = await _user(session_factory, user_id)
    sessions = await _session_rows(session_factory, user_id)
    audits = await _audit_rows(session_factory, user_id)
    jobs = await _jobs(session_factory, user_id)

    assert result.changed is True
    assert user.status == "disabled"
    assert user.token_version == 1
    assert all(row.revoked_at is not None for row in sessions)
    assert len(audits) == 1
    audit = audits[0]
    assert audit.actor_id == "cli-operator"
    assert audit.reason == "security incident"
    assert audit.action == "disable_user"
    assert audit.old_status == "active"
    assert audit.new_status == "disabled"
    assert audit.old_token_version == 0
    assert audit.new_token_version == 1
    assert audit.revoked_session_count == 2
    assert result.revoked_session_count == 2
    assert result.audit_event_id == audit.id
    assert len(jobs) == 1
    assert jobs[0].status == "pending"
    assert jobs[0].audit_event_id == audit.id
    assert result.job_id == jobs[0].id


@pytest.mark.asyncio
async def test_repeated_disable_is_noop_and_does_not_duplicate_job_or_version(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory, "repeat-disable@example.com")
    await _disable(session_factory, user_id)

    async with session_factory() as session:
        result = await AccountLifecycleService(session).disable_user(
            user_id, actor_id="operator", reason="again"
        )
        await session.commit()

    assert result.changed is False
    assert result.replayed is False
    assert (await _user(session_factory, user_id)).token_version == 1
    assert await _count(session_factory, AccountAuditEvent) == 1
    assert await _count(session_factory, AccountLifecycleJob) == 1


@pytest.mark.asyncio
async def test_operation_id_replay_returns_original_audit_and_job(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory, "replay@example.com")
    await _disable(session_factory, user_id, operation_id="op-disable-1")

    async with session_factory() as session:
        result = await AccountLifecycleService(session).disable_user(
            user_id, actor_id="operator", reason="same operation", operation_id="op-disable-1"
        )
        await session.commit()

    assert result.replayed is True
    assert result.changed is False
    assert result.old_token_version == 0
    assert result.new_token_version == 1
    assert (await _user(session_factory, user_id)).token_version == 1
    assert await _count(session_factory, AccountAuditEvent) == 1
    assert await _count(session_factory, AccountLifecycleJob) == 1


@pytest.mark.asyncio
async def test_superseded_operation_id_is_rejected_instead_of_replaying_stale_state(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory, "replay-stale@example.com")
    await _disable(session_factory, user_id, operation_id="op-cycle-1")
    await _complete_jobs(session_factory, user_id)

    async with session_factory() as session:
        await AccountLifecycleService(session).enable_user(
            user_id, actor_id="operator", reason="cycle", operation_id="op-cycle-2"
        )
        await session.commit()
    await _disable(session_factory, user_id, operation_id="op-cycle-3")

    async with session_factory() as session:
        with pytest.raises(InvalidStateError):
            await AccountLifecycleService(session).disable_user(
                user_id,
                actor_id="operator",
                reason="stale replay",
                operation_id="op-cycle-1",
            )


@pytest.mark.asyncio
async def test_operation_id_cannot_be_reused_for_a_different_action(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory, "replay-mismatch@example.com")
    await _disable(session_factory, user_id, operation_id="op-shared")

    with pytest.raises(InvalidStateError):
        async with session_factory() as session:
            await AccountLifecycleService(session).enable_user(
                user_id,
                actor_id="operator",
                reason="wrong action",
                operation_id="op-shared",
            )


@pytest.mark.asyncio
async def test_enable_refused_while_unfinished_job_exists(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory, "enable-blocked@example.com")
    await _disable(session_factory, user_id)

    with pytest.raises(InvalidStateError):
        async with session_factory() as session:
            await AccountLifecycleService(session).enable_user(
                user_id, actor_id="operator", reason="too early"
            )

    assert (await _user(session_factory, user_id)).status == "disabled"


@pytest.mark.asyncio
async def test_enable_does_not_restore_sessions_and_allows_a_second_disable_cycle(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory, "enable@example.com")
    await _add_refresh_session(session_factory, user_id)
    await _disable(session_factory, user_id)
    await _complete_jobs(session_factory, user_id)

    async with session_factory() as session:
        result = await AccountLifecycleService(session).enable_user(
            user_id, actor_id="operator", reason="resolved"
        )
        await session.commit()

    user = await _user(session_factory, user_id)
    sessions = await _session_rows(session_factory, user_id)
    assert result.changed is True
    assert user.status == "active"
    assert user.token_version == 2
    assert all(row.revoked_at is not None for row in sessions)

    await _disable(session_factory, user_id)
    jobs = await _jobs(session_factory, user_id)
    audits = await _audit_rows(session_factory, user_id)
    assert len(jobs) == 2
    assert jobs[-1].status == "pending"
    assert [job.status for job in jobs].count("pending") == 1
    assert [event.action for event in audits] == [
        "disable_user",
        "enable_user",
        "disable_user",
    ]
    assert (await _user(session_factory, user_id)).token_version == 3


@pytest.mark.asyncio
async def test_deleted_account_rejects_every_lifecycle_action(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory, "deleted@example.com", deleted=True)

    for action in ("disable_user", "enable_user", "revoke_user_sessions"):
        with pytest.raises(InvalidStateError):
            async with session_factory() as session:
                service = AccountLifecycleService(session)
                await getattr(service, action)(user_id, actor_id="operator", reason="not allowed")


@pytest.mark.asyncio
async def test_disabled_cannot_be_enabled_from_locked_state(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory, "locked-enable@example.com", status="locked")

    with pytest.raises(InvalidStateError):
        async with session_factory() as session:
            await AccountLifecycleService(session).enable_user(
                user_id, actor_id="operator", reason="not disabled"
            )


@pytest.mark.asyncio
async def test_disable_locked_account_clears_lockout(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory, "locked-disable@example.com", status="locked")
    async with session_factory() as session:
        user = await UserRepository(session).get_by_id_any(user_id)
        assert user is not None
        user.locked_until = datetime.now(UTC) + timedelta(minutes=15)
        user.login_fail_count = 5
        await session.commit()

    await _disable(session_factory, user_id)
    user = await _user(session_factory, user_id)
    assert user.status == "disabled"
    assert user.locked_until is None


@pytest.mark.asyncio
async def test_revoke_sessions_keeps_status_and_invalidates_access_version(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory, "revoke@example.com")
    await _add_refresh_session(session_factory, user_id)

    async with session_factory() as session:
        result = await AccountLifecycleService(session).revoke_user_sessions(
            user_id, actor_id="operator", reason="forced logout"
        )
        await session.commit()

    user = await _user(session_factory, user_id)
    sessions = await _session_rows(session_factory, user_id)
    audits = await _audit_rows(session_factory, user_id)
    assert result.changed is True
    assert user.status == "active"
    assert user.token_version == 1
    assert all(row.revoked_at is not None for row in sessions)
    assert audits[0].action == "revoke_sessions"
    assert audits[0].old_status == "active"
    assert audits[0].new_status == "active"
    assert audits[0].revoked_session_count == 1


@pytest.mark.asyncio
async def test_audit_insert_failure_rolls_back_the_whole_disable(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory, "audit-rollback@example.com")
    await _add_refresh_session(session_factory, user_id)

    async with session_factory() as session:
        with pytest.raises(DBAPIError):
            await AccountLifecycleService(session).disable_user(
                user_id, actor_id="x" * 201, reason="too long actor"
            )
        await session.rollback()

    user = await _user(session_factory, user_id)
    sessions = await _session_rows(session_factory, user_id)
    assert user.status == "active"
    assert user.token_version == 0
    assert all(row.revoked_at is None for row in sessions)
    assert await _count(session_factory, AccountAuditEvent) == 0
    assert await _count(session_factory, AccountLifecycleJob) == 0


@pytest.mark.asyncio
async def test_job_insert_failure_rolls_back_audit_and_state(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = await _create_user(session_factory, "job-rollback@example.com")
    await _add_refresh_session(session_factory, user_id)

    async with session_factory() as session:
        service = AccountLifecycleService(session)

        async def fail_job(job: AccountLifecycleJob) -> AccountLifecycleJob:
            raise RuntimeError("job insert failed")

        monkeypatch.setattr(service.lifecycle, "add_job", fail_job)
        with pytest.raises(RuntimeError):
            await service.disable_user(user_id, actor_id="operator", reason="job failure")
        await session.rollback()

    user = await _user(session_factory, user_id)
    sessions = await _session_rows(session_factory, user_id)
    assert user.status == "active"
    assert user.token_version == 0
    assert all(row.revoked_at is None for row in sessions)
    assert await _count(session_factory, AccountAuditEvent) == 0
    assert await _count(session_factory, AccountLifecycleJob) == 0


@pytest.mark.asyncio
async def test_partial_unique_index_allows_only_one_unfinished_job(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory, "job-unique@example.com")
    async with session_factory() as session:
        repo = AccountLifecycleRepository(session)
        first = await repo.add_audit(
            AccountAuditEvent(
                user_id=user_id,
                actor_type="cli",
                actor_id="operator",
                action="disable_user",
                old_status="active",
                new_status="disabled",
                old_token_version=0,
                new_token_version=1,
            )
        )
        await repo.add_job(
            AccountLifecycleJob(user_id=user_id, audit_event_id=first.id, status="pending")
        )
        await session.commit()

    async with session_factory() as session:
        repo = AccountLifecycleRepository(session)
        second = await repo.add_audit(
            AccountAuditEvent(
                user_id=user_id,
                actor_type="cli",
                actor_id="operator",
                action="disable_user",
                old_status="active",
                new_status="disabled",
                old_token_version=1,
                new_token_version=2,
            )
        )
        with pytest.raises(IntegrityError):
            await repo.add_job(
                AccountLifecycleJob(user_id=user_id, audit_event_id=second.id, status="pending")
            )
        await session.rollback()

    async with session_factory() as session:
        job = (
            await session.execute(
                select(AccountLifecycleJob).where(AccountLifecycleJob.user_id == user_id)
            )
        ).scalar_one()
        job.status = "completed"
        job.completed_at = datetime.now(UTC)
        await session.commit()

    async with session_factory() as session:
        repo = AccountLifecycleRepository(session)
        third = await repo.add_audit(
            AccountAuditEvent(
                user_id=user_id,
                actor_type="cli",
                actor_id="operator",
                action="disable_user",
                old_status="active",
                new_status="disabled",
                old_token_version=2,
                new_token_version=3,
            )
        )
        await repo.add_job(
            AccountLifecycleJob(user_id=user_id, audit_event_id=third.id, status="pending")
        )
        await session.commit()

    assert await _count(session_factory, AccountLifecycleJob) == 2


@pytest.mark.asyncio
async def test_login_racing_disable_rechecks_status_under_the_user_lock(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = await _create_user(session_factory, "login-race@example.com")
    entered = asyncio.Event()
    release = asyncio.Event()

    async with session_factory() as login_session:
        auth = AuthService(login_session, settings)
        original = auth.users.get_by_id_for_update

        async def gated(uid: uuid.UUID) -> User | None:
            entered.set()
            await release.wait()
            return await original(uid)

        monkeypatch.setattr(auth.users, "get_by_id_for_update", gated)
        task = asyncio.create_task(auth.login(email="login-race@example.com", password=PASSWORD))
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            await _disable(session_factory, user_id)
        finally:
            release.set()

        with pytest.raises(InvalidCredentialsError):
            await asyncio.wait_for(task, timeout=5)

    assert (await _user(session_factory, user_id)).status == "disabled"
    assert await _count(session_factory, RefreshSession) == 0


@pytest.mark.asyncio
async def test_refresh_racing_disable_fails_before_rotation(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = await _create_user(session_factory, "refresh-race@example.com")
    raw_refresh = await _add_refresh_session(session_factory, user_id)
    entered = asyncio.Event()
    release = asyncio.Event()

    async with session_factory() as refresh_session:
        auth = AuthService(refresh_session, settings)
        original = auth.users.get_by_id_for_update

        async def gated(uid: uuid.UUID) -> User | None:
            entered.set()
            await release.wait()
            return await original(uid)

        monkeypatch.setattr(auth.users, "get_by_id_for_update", gated)
        task = asyncio.create_task(auth.refresh(raw_refresh_token=raw_refresh))
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            await _disable(session_factory, user_id)
        finally:
            release.set()

        with pytest.raises(InvalidTokenError):
            await asyncio.wait_for(task, timeout=5)

    sessions = await _session_rows(session_factory, user_id)
    assert len(sessions) == 1
    assert sessions[0].revoked_at is not None
    assert sessions[0].rotated_at is None


@pytest.mark.asyncio
async def test_replay_of_rotated_token_after_disable_issues_nothing(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    user_id = await _create_user(session_factory, "reuse-disable@example.com")
    raw_refresh = await _add_refresh_session(session_factory, user_id)
    async with session_factory() as session:
        row = (
            await session.execute(
                select(RefreshSession).where(
                    RefreshSession.token_hash == hash_refresh_token(raw_refresh)
                )
            )
        ).scalar_one()
        row.rotated_at = datetime.now(UTC) - timedelta(hours=1)
        await session.commit()

    await _disable(session_factory, user_id)

    async with session_factory() as session:
        with pytest.raises(InvalidTokenError):
            await AuthService(session, settings).refresh(raw_refresh_token=raw_refresh)

    assert await _count(session_factory, RefreshSession) == 1


@pytest.mark.asyncio
async def test_failed_login_racing_disable_cannot_overwrite_status(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = await _create_user(session_factory, "failure-race@example.com")
    entered = asyncio.Event()
    release = asyncio.Event()

    async with session_factory() as login_session:
        auth = AuthService(login_session, settings)
        original = auth.users.register_login_failure

        async def gated(uid: uuid.UUID, *, max_failures: int, lockout_minutes: int) -> int:
            entered.set()
            await release.wait()
            return await original(uid, max_failures=max_failures, lockout_minutes=lockout_minutes)

        monkeypatch.setattr(auth.users, "register_login_failure", gated)
        task = asyncio.create_task(
            auth.login(email="failure-race@example.com", password="WrongPassword1")
        )
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            await _disable(session_factory, user_id)
        finally:
            release.set()

        with pytest.raises(InvalidCredentialsError):
            await asyncio.wait_for(task, timeout=5)

    user = await _user(session_factory, user_id)
    assert user.status == "disabled"
    assert user.login_fail_count == 0


@pytest.mark.asyncio
async def test_task_admission_racing_disable_rechecks_under_the_user_lock(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = await _create_user(session_factory, "admission-race@example.com")
    entered = asyncio.Event()
    release = asyncio.Event()

    original = task_service_module.acquire_user_admission_row_lock

    async def gated(session: AsyncSession, uid: uuid.UUID, *, timeout_seconds: float) -> bool:
        entered.set()
        await release.wait()
        return await original(session, uid, timeout_seconds=timeout_seconds)

    monkeypatch.setattr(task_service_module, "acquire_user_admission_row_lock", gated)

    async def create() -> None:
        async with session_factory() as session:
            try:
                await TaskService(session, user_id, settings).create(
                    TaskCreate(objective="must not be created"), None
                )
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    async with session_factory() as disable_db:
        await AccountLifecycleService(disable_db).disable_user(
            user_id, actor_id="operator", reason="race"
        )
        task = asyncio.create_task(create())
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            await disable_db.commit()
        finally:
            release.set()

        with pytest.raises(InvalidTokenError):
            await asyncio.wait_for(task, timeout=10)

    assert (await _user(session_factory, user_id)).status == "disabled"
    assert await _count(session_factory, Task) == 0
