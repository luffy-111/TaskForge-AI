"""Real PostgreSQL tests for the trusted account maintenance CLI."""

from __future__ import annotations

import argparse
import json
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.maintenance import (
    EXIT_NOT_FOUND,
    EXIT_OK,
    _validated_args,
    run_command,
)
from app.core.config import Settings
from app.models.account_lifecycle import AccountAuditEvent, AccountLifecycleJob
from app.models.user import User
from app.repositories.account_lifecycle import AccountLifecycleRepository
from app.repositories.user import UserRepository


async def _create_user(factory: async_sessionmaker[AsyncSession], email: str) -> uuid.UUID:
    async with factory() as session:
        user = await UserRepository(session).create(
            email=email, password_hash="not-used", nickname=None
        )
        await session.commit()
        return user.id


async def _user(factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID) -> User:
    async with factory() as session:
        user = await UserRepository(session).get_by_id_any(user_id)
        assert user is not None
        return user


def _args(
    user_id: uuid.UUID, command: str = "disable-user", *, apply: bool = False
) -> argparse.Namespace:
    argv = [
        "account",
        command,
        "--user-id",
        str(user_id),
        "--actor",
        "operator",
        "--reason",
        "cli test",
    ]
    if apply:
        argv.append("--apply")
    return _validated_args(argv)


@pytest.mark.asyncio
async def test_cli_dry_run_reports_plan_without_writing(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    user_id = await _create_user(session_factory, "cli-dry@example.com")
    code, payload = await run_command(_args(user_id), settings)

    assert code == EXIT_OK
    assert payload["mode"] == "dry_run"
    assert payload["ok"] is True
    assert payload["preview"]["would_change"] is True
    assert (await _user(session_factory, user_id)).status == "active"
    async with session_factory() as session:
        assert (await session.execute(select(AccountAuditEvent))).scalar_one_or_none() is None
        assert (await session.execute(select(AccountLifecycleJob))).scalar_one_or_none() is None


@pytest.mark.asyncio
async def test_cli_apply_disable_persists_audit_and_job(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    user_id = await _create_user(session_factory, "cli-apply@example.com")
    code, payload = await run_command(_args(user_id, apply=True), settings)

    assert code == EXIT_OK
    assert payload["mode"] == "apply"
    assert payload["result"]["changed"] is True
    assert payload["result"]["new_status"] == "disabled"
    user = await _user(session_factory, user_id)
    assert user.status == "disabled"
    assert user.token_version == 1
    async with session_factory() as session:
        audit = (await session.execute(select(AccountAuditEvent))).scalar_one()
        job = (await session.execute(select(AccountLifecycleJob))).scalar_one()
    assert audit.actor_id == "operator"
    assert audit.reason == "cli test"
    assert job.status == "pending"


@pytest.mark.asyncio
async def test_cli_dry_run_blocks_enable_while_job_is_unfinished(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    user_id = await _create_user(session_factory, "cli-enabledry@example.com")
    async with session_factory() as session:
        repo = AccountLifecycleRepository(session)
        audit = await repo.add_audit(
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
            AccountLifecycleJob(user_id=user_id, audit_event_id=audit.id, status="pending")
        )
        user = await UserRepository(session).get_by_id_any(user_id)
        assert user is not None
        user.status = "disabled"
        await session.commit()

    code, payload = await run_command(_args(user_id, "enable-user"), settings)
    assert code == EXIT_OK
    assert payload["preview"]["blocked_reason"] == "unfinished cancellation job"
    assert payload["preview"]["would_change"] is False


@pytest.mark.asyncio
async def test_cli_reports_not_found_without_traceback(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    code, payload = await run_command(_args(uuid.uuid4(), apply=True), settings)
    assert code == EXIT_NOT_FOUND
    assert payload["ok"] is False
    assert payload["error"]["type"] == "not_found"


@pytest.mark.asyncio
async def test_cli_output_contains_no_credentials_or_pii(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    user_id = await _create_user(session_factory, "cli-safe@example.com")
    _, payload = await run_command(_args(user_id, apply=True), settings)
    rendered = json.dumps(payload, ensure_ascii=False)
    for forbidden in (
        "cli-safe@example.com",
        "not-used",
        "password",
        "access_token",
        "refresh_token",
    ):
        assert forbidden not in rendered.lower()


@pytest.mark.asyncio
async def test_cli_apply_enable_after_completed_job(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    user_id = await _create_user(session_factory, "cli-enable@example.com")
    apply_args = _args(user_id, apply=True)
    disable_code, _ = await run_command(apply_args, settings)
    assert disable_code == EXIT_OK

    async with session_factory() as session:
        job = (await session.execute(select(AccountLifecycleJob))).scalar_one()
        job.status = "completed"
        job.completed_at = datetime.now(UTC)
        await session.commit()

    code, payload = await run_command(_args(user_id, "enable-user", apply=True), settings)
    assert code == EXIT_OK
    assert payload["result"]["new_status"] == "active"
    assert (await _user(session_factory, user_id)).status == "active"
