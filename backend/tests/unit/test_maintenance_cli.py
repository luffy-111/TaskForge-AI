"""Unit tests for maintenance CLI parsing and Dry Run projections."""

from __future__ import annotations

import uuid

import pytest

from app.cli.maintenance import (
    _error_payload,
    _internal_error,
    _preview_payload,
    _result_payload,
    _validated_args,
    build_parser,
)
from app.core.exceptions import InvalidStateError, NotFoundError
from app.services.account_lifecycle import (
    AccountLifecyclePreview,
    AccountLifecycleResult,
)
from app.services.retention import RetentionStats


def _preview(
    status: str = "active", *, deleted: bool = False, jobs: int = 0
) -> AccountLifecyclePreview:
    return AccountLifecyclePreview(
        user_id=uuid.uuid4(),
        status=status,
        deleted=deleted,
        active_sessions=2,
        unfinished_jobs=jobs,
    )


def test_dry_run_is_the_default_and_apply_is_explicit() -> None:
    args = _validated_args(
        [
            "account",
            "disable-user",
            "--user-id",
            str(uuid.uuid4()),
            "--actor",
            "operator",
            "--reason",
            "test",
        ]
    )
    assert args.apply is False
    assert args.request_id is None

    applied = _validated_args(
        [
            "account",
            "revoke-user-sessions",
            "--user-id",
            str(uuid.uuid4()),
            "--actor",
            "operator",
            "--reason",
            "test",
            "--request-id",
            "op-1",
            "--apply",
        ]
    )
    assert applied.apply is True
    assert applied.request_id == "op-1"


@pytest.mark.parametrize(
    "argv",
    [
        [
            "account",
            "disable-user",
            "--user-id",
            "not-a-uuid",
            "--actor",
            "operator",
            "--reason",
            "test",
        ],
        [
            "account",
            "disable-user",
            "--user-id",
            "00000000-0000-0000-0000-000000000000",
            "--actor",
            "   ",
            "--reason",
            "test",
        ],
        [
            "account",
            "disable-user",
            "--user-id",
            "00000000-0000-0000-0000-000000000000",
            "--actor",
            "operator",
            "--reason",
            "x" * 2001,
        ],
        [
            "account",
            "disable-user",
            "--user-id",
            "00000000-0000-0000-0000-000000000000",
            "--actor",
            "operator",
            "--reason",
            "test",
            "--request-id",
            "x" * 129,
        ],
    ],
)
def test_invalid_arguments_exit_with_usage_error(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        _validated_args(argv)
    assert exc.value.code == 2


def test_dry_run_projection_for_disable_and_revoke() -> None:
    disable = _preview_payload("disable_user", _preview())
    assert disable["would_change"] is True
    assert disable["blocked_reason"] is None

    repeated = _preview_payload("disable_user", _preview("disabled"))
    assert repeated["would_change"] is False

    revoke = _preview_payload("revoke_sessions", _preview("locked"))
    assert revoke["would_change"] is True
    assert revoke["status"] == "locked"


def test_dry_run_projection_for_enable_states() -> None:
    blocked = _preview_payload("enable_user", _preview("disabled", jobs=1))
    assert blocked["would_change"] is False
    assert blocked["blocked_reason"] == "unfinished cancellation job"

    allowed = _preview_payload("enable_user", _preview("disabled", jobs=0))
    assert allowed["would_change"] is True

    active = _preview_payload("enable_user", _preview("active"))
    assert active["would_change"] is False

    locked = _preview_payload("enable_user", _preview("locked"))
    assert locked["blocked_reason"] == "only a disabled account can be enabled"


def test_deleted_account_is_blocked_for_every_action() -> None:
    for action in ("disable_user", "enable_user", "revoke_sessions"):
        payload = _preview_payload(action, _preview(deleted=True))
        assert payload["would_change"] is False
        assert payload["blocked_reason"] == "deleted account cannot be changed"


def test_result_serialization_contains_no_sensitive_fields() -> None:
    result = AccountLifecycleResult(
        user_id=uuid.uuid4(),
        action="disable_user",
        changed=True,
        old_status="active",
        new_status="disabled",
        old_token_version=0,
        new_token_version=1,
        revoked_session_count=3,
        audit_event_id=uuid.uuid4(),
        job_id=uuid.uuid4(),
    )
    payload = _result_payload(result)
    assert payload["user_id"] == str(result.user_id)
    assert payload["audit_event_id"] == str(result.audit_event_id)
    assert payload["job_id"] == str(result.job_id)
    forbidden = {"password", "password_hash", "access_token", "refresh_token", "email"}
    assert forbidden.isdisjoint(payload)


def test_parser_has_no_password_option() -> None:
    parser = build_parser()
    help_text = parser.format_help()
    assert "password" not in help_text.lower()


def test_internal_error_projection_never_echoes_driver_details() -> None:
    projected = _internal_error(RuntimeError("password=secret host=db"))
    assert projected == {
        "type": "internal_error",
        "message": "operation failed",
        "retryable": False,
    }
    timeout = _internal_error(TimeoutError("connection to db timed out"))
    assert timeout["type"] == "database_unavailable"
    assert timeout["retryable"] is True
    assert "db" not in str(timeout["message"])


def test_error_payload_distinguishes_not_found_and_state_conflict() -> None:
    missing = _error_payload("x", "apply", NotFoundError("missing"))
    assert missing["error"] == {
        "type": "not_found",
        "message": "missing",
        "retryable": False,
    }
    conflict = _error_payload("x", "dry_run", InvalidStateError("busy"))
    assert conflict["error"]["type"] == "state_conflict"
    assert conflict["error"]["retryable"] is False


def test_retention_failure_details_are_bounded() -> None:
    stats = RetentionStats(dry_run=False)
    for index in range(25):
        stats.record_failure(
            category="unexpected_error",
            retryable=True,
            resource_id=uuid.UUID(int=index + 1),
        )
    assert len(stats.failures) == 20
    assert stats.failures_truncated is True
    payload = stats.as_payload()
    assert len(payload["failures"]) == 20
    assert payload["failures_truncated"] is True
