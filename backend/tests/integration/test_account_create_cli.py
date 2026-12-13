"""PostgreSQL integration tests for maintenance CLI `account create-user` (DEP-2B-1)."""

from __future__ import annotations

import io
import json
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.maintenance import (
    EXIT_INTERNAL,
    EXIT_OK,
    EXIT_PARTIAL,
    EXIT_STATE_CONFLICT,
    _validated_args,
    run_command,
)
from app.core.config import Settings
from app.models.account_lifecycle import AccountAuditEvent
from app.models.user import User
from app.repositories.account_lifecycle import AccountLifecycleRepository
from app.services.auth import AuthService


def test_create_user_rejects_plaintext_password_cli_flag() -> None:
    with pytest.raises(SystemExit) as excinfo:
        _validated_args(
            [
                "account",
                "create-user",
                "--email",
                "nope@example.com",
                "--password",
                "Secret1234",
                "--actor",
                "op",
                "--reason",
                "test",
            ]
        )
    assert excinfo.value.code == 2


async def test_create_user_dry_run_writes_nothing(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    email = f"dryrun-{uuid.uuid4().hex[:8]}@example.com"
    args = _validated_args(
        [
            "account",
            "create-user",
            "--email",
            email,
            "--nickname",
            "Dry User",
            "--actor",
            "operator-1",
            "--reason",
            "dry run check",
        ]
    )
    code, payload = await run_command(args, settings)
    assert code == EXIT_OK
    assert payload["mode"] == "dry_run"
    assert payload["ok"] is True
    assert payload["preview"] == {
        "email_exists": False,
        "would_create": True,
        "blocked_reason": None,
    }
    assert email not in json.dumps(payload)

    async with session_factory() as session:
        user = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
        audits = (await session.execute(select(AccountAuditEvent))).scalars().all()
        assert user is None
        assert audits == []


async def test_create_user_apply_persists_user_audit_and_allows_login(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    email = f"CreateUser-{uuid.uuid4().hex[:8]}@Example.COM"
    password = "StrongCliPassword99"
    monkeypatch.setattr("sys.stdin", io.StringIO(password + "\n"))

    args = _validated_args(
        [
            "account",
            "create-user",
            "--email",
            email,
            "--nickname",
            "Created Operator",
            "--actor",
            "operator-1",
            "--reason",
            "DEP-2B controlled onboarding",
            "--password-stdin",
            "--apply",
        ]
    )
    code, payload = await run_command(args, settings)
    assert code == EXIT_OK
    assert payload["mode"] == "apply"
    assert payload["ok"] is True
    serialized = json.dumps(payload)
    assert password not in serialized
    assert email.lower() not in serialized

    user_id = uuid.UUID(payload["result"]["user_id"])
    audit_id = uuid.UUID(payload["result"]["audit_event_id"])

    async with session_factory() as session:
        user = (await session.execute(select(User).where(User.id == user_id))).scalar_one()
        assert user.email == email.lower()
        assert user.status == "active"
        assert user.nickname == "Created Operator"

        audit = (
            await session.execute(select(AccountAuditEvent).where(AccountAuditEvent.id == audit_id))
        ).scalar_one()
        assert audit.action == "create_user"
        assert audit.actor_type == "cli"
        assert audit.actor_id == "operator-1"
        assert audit.user_id == user_id
        assert password not in (audit.reason or "")

        auth = AuthService(session, settings)
        login_res = await auth.login(email=email.lower(), password=password)
        assert login_res.user.id == user_id
        assert login_res.access_token


async def test_create_user_rejects_duplicate_invalid_and_weak_inputs(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    email = f"dup-{uuid.uuid4().hex[:8]}@example.com"
    good_pw = "ValidPass1234"

    monkeypatch.setattr("sys.stdin", io.StringIO(good_pw + "\n"))
    args_ok = _validated_args(
        [
            "account",
            "create-user",
            "--email",
            email,
            "--actor",
            "op",
            "--reason",
            "first",
            "--password-stdin",
            "--apply",
        ]
    )
    code1, _ = await run_command(args_ok, settings)
    assert code1 == EXIT_OK

    monkeypatch.setattr("sys.stdin", io.StringIO(good_pw + "\n"))
    code2, payload2 = await run_command(args_ok, settings)
    assert code2 == EXIT_STATE_CONFLICT
    assert payload2["ok"] is False
    assert payload2["error"]["type"] == "state_conflict"

    monkeypatch.setattr("sys.stdin", io.StringIO(good_pw + "\n"))
    args_bad_email = _validated_args(
        [
            "account",
            "create-user",
            "--email",
            "not-an-email",
            "--actor",
            "op",
            "--reason",
            "bad email",
            "--password-stdin",
            "--apply",
        ]
    )
    code3, payload3 = await run_command(args_bad_email, settings)
    assert code3 == EXIT_PARTIAL
    assert payload3["ok"] is False

    weak_pw = "onlyletters"
    monkeypatch.setattr("sys.stdin", io.StringIO(weak_pw + "\n"))
    args_weak_pw = _validated_args(
        [
            "account",
            "create-user",
            "--email",
            f"weak-{uuid.uuid4().hex[:8]}@example.com",
            "--actor",
            "op",
            "--reason",
            "weak pw",
            "--password-stdin",
            "--apply",
        ]
    )
    code4, payload4 = await run_command(args_weak_pw, settings)
    assert code4 == EXIT_PARTIAL
    assert payload4["ok"] is False
    assert weak_pw not in json.dumps(payload4)


async def test_create_user_rolls_back_user_if_audit_write_fails(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    email = f"rollback-{uuid.uuid4().hex[:8]}@example.com"
    monkeypatch.setattr("sys.stdin", io.StringIO("RollbackPass123\n"))

    async def _boom(
        self: AccountLifecycleRepository, event: AccountAuditEvent
    ) -> AccountAuditEvent:
        raise RuntimeError("simulated audit write failure")

    monkeypatch.setattr(AccountLifecycleRepository, "add_audit", _boom)

    args = _validated_args(
        [
            "account",
            "create-user",
            "--email",
            email,
            "--actor",
            "op",
            "--reason",
            "rollback test",
            "--password-stdin",
            "--apply",
        ]
    )
    code, payload = await run_command(args, settings)
    assert code == EXIT_INTERNAL
    assert payload["ok"] is False

    async with session_factory() as session:
        user = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
        assert user is None
