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


async def test_create_user_request_id_idempotency_and_conflict_matrix(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.account_lifecycle import AccountLifecycleService

    req_id = f"req-create-{uuid.uuid4().hex[:10]}"
    email_a = f"IdemUser-{uuid.uuid4().hex[:8]}@Example.COM"
    email_b = f"other-{uuid.uuid4().hex[:8]}@example.com"
    pw = "IdemPass1234"

    # 1. First apply succeeds
    monkeypatch.setattr("sys.stdin", io.StringIO(pw + "\n"))
    args1 = _validated_args(
        [
            "account",
            "create-user",
            "--email",
            email_a,
            "--nickname",
            "FirstNick",
            "--actor",
            "op-1",
            "--reason",
            "ticket-100",
            "--request-id",
            req_id,
            "--password-stdin",
            "--apply",
        ]
    )
    code1, payload1 = await run_command(args1, settings)
    assert code1 == EXIT_OK
    assert payload1["ok"] is True
    assert payload1["result"]["changed"] is True
    assert payload1["result"]["replayed"] is False
    created_user_id = payload1["result"]["user_id"]
    created_audit_id = payload1["result"]["audit_event_id"]

    # 2. Same request-id + same email (different casing) & same params -> idempotent replay
    monkeypatch.setattr("sys.stdin", io.StringIO(pw + "\n"))
    args_replay = _validated_args(
        [
            "account",
            "create-user",
            "--email",
            email_a.lower(),
            "--nickname",
            "FirstNick",
            "--actor",
            "op-1",
            "--reason",
            "ticket-100",
            "--request-id",
            req_id,
            "--password-stdin",
            "--apply",
        ]
    )
    code_r, payload_r = await run_command(args_replay, settings)
    assert code_r == EXIT_OK
    assert payload_r["ok"] is True
    assert payload_r["result"]["changed"] is False
    assert payload_r["result"]["replayed"] is True
    assert payload_r["result"]["user_id"] == created_user_id
    assert payload_r["result"]["audit_event_id"] == created_audit_id

    # Verify only 1 user & 1 audit event exist
    async with session_factory() as session:
        users = (
            (await session.execute(select(User).where(User.email == email_a.lower())))
            .scalars()
            .all()
        )
        audits = (
            (
                await session.execute(
                    select(AccountAuditEvent).where(AccountAuditEvent.operation_id == req_id)
                )
            )
            .scalars()
            .all()
        )
        assert len(users) == 1
        assert len(audits) == 1

    # 3. Same request-id + different email -> EXIT_STATE_CONFLICT
    monkeypatch.setattr("sys.stdin", io.StringIO(pw + "\n"))
    args_diff_email = _validated_args(
        [
            "account",
            "create-user",
            "--email",
            email_b,
            "--nickname",
            "FirstNick",
            "--actor",
            "op-1",
            "--reason",
            "ticket-100",
            "--request-id",
            req_id,
            "--password-stdin",
            "--apply",
        ]
    )
    code_de, payload_de = await run_command(args_diff_email, settings)
    assert code_de == EXIT_STATE_CONFLICT
    assert payload_de["ok"] is False

    # 4. Same request-id + different business parameter (nickname) -> EXIT_STATE_CONFLICT
    monkeypatch.setattr("sys.stdin", io.StringIO(pw + "\n"))
    args_diff_param = _validated_args(
        [
            "account",
            "create-user",
            "--email",
            email_a.lower(),
            "--nickname",
            "ChangedNick",
            "--actor",
            "op-1",
            "--reason",
            "ticket-100",
            "--request-id",
            req_id,
            "--password-stdin",
            "--apply",
        ]
    )
    code_dp, payload_dp = await run_command(args_diff_param, settings)
    assert code_dp == EXIT_STATE_CONFLICT
    assert payload_dp["ok"] is False

    # 5. Different request-id + existing email -> EXIT_STATE_CONFLICT (email already registered)
    monkeypatch.setattr("sys.stdin", io.StringIO(pw + "\n"))
    args_dup_email = _validated_args(
        [
            "account",
            "create-user",
            "--email",
            email_a.upper(),
            "--actor",
            "op-1",
            "--reason",
            "ticket-101",
            "--request-id",
            f"req-dup-{uuid.uuid4().hex[:10]}",
            "--password-stdin",
            "--apply",
        ]
    )
    code_dup, payload_dup = await run_command(args_dup_email, settings)
    assert code_dup == EXIT_STATE_CONFLICT
    assert payload_dup["ok"] is False

    # 6. Different request-id + different email -> succeeds
    monkeypatch.setattr("sys.stdin", io.StringIO(pw + "\n"))
    args_other = _validated_args(
        [
            "account",
            "create-user",
            "--email",
            email_b,
            "--actor",
            "op-1",
            "--reason",
            "ticket-102",
            "--request-id",
            f"req-other-{uuid.uuid4().hex[:10]}",
            "--password-stdin",
            "--apply",
        ]
    )
    code_other, payload_other = await run_command(args_other, settings)
    assert code_other == EXIT_OK
    assert payload_other["result"]["changed"] is True

    # 7. Request-id already used by another lifecycle action (disable_user) -> EXIT_STATE_CONFLICT
    disable_req_id = f"req-disable-{uuid.uuid4().hex[:10]}"
    async with session_factory() as session:
        svc = AccountLifecycleService(session)
        await svc.disable_user(
            uuid.UUID(created_user_id),
            actor_id="op-1",
            reason="disable-test",
            operation_id=disable_req_id,
        )
        await session.commit()

    monkeypatch.setattr("sys.stdin", io.StringIO(pw + "\n"))
    args_cross_action = _validated_args(
        [
            "account",
            "create-user",
            "--email",
            f"third-{uuid.uuid4().hex[:8]}@example.com",
            "--actor",
            "op-1",
            "--reason",
            "reuse-disable-id",
            "--request-id",
            disable_req_id,
            "--password-stdin",
            "--apply",
        ]
    )
    code_ca, payload_ca = await run_command(args_cross_action, settings)
    assert code_ca == EXIT_STATE_CONFLICT
    assert payload_ca["ok"] is False


async def test_email_normalization_consistent_across_cli_register_and_login(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.exceptions import ConflictError
    from app.services.auth import AuthService

    suffix = uuid.uuid4().hex[:8]
    mixed = f"Alice.{suffix}@Example.COM"
    lower = mixed.lower()
    upper = mixed.upper()
    pw = "CasePass1234"

    # CLI creates with mixed case -> persisted as canonical lowercase
    monkeypatch.setattr("sys.stdin", io.StringIO(pw + "\n"))
    args = _validated_args(
        [
            "account",
            "create-user",
            "--email",
            mixed,
            "--actor",
            "op-norm",
            "--reason",
            "norm test",
            "--password-stdin",
            "--apply",
        ]
    )
    code, payload = await run_command(args, settings)
    assert code == EXIT_OK
    assert payload["ok"] is True

    async with session_factory() as session:
        auth = AuthService(session, settings)
        # All three casing variants log into the exact same account
        for variant in (mixed, lower, upper):
            login_res = await auth.login(email=variant, password=pw)
            assert login_res.user.email == lower
        # Case-variant registration is rejected as duplicate
        for variant in (mixed, lower, upper):
            with pytest.raises(ConflictError):
                await auth.register(email=variant, password=pw, nickname=None)
