"""Account lifecycle maintenance CLI (Phase 03-C C-A).

Usage (from ``backend/``)::

    uv run python -m app.cli.maintenance account disable-user \\
        --user-id <uuid> --actor operator --reason "incident"

Dry Run is the default. Mutations require an explicit ``--apply``. The CLI
reuses :class:`AccountLifecycleService`; it never issues ad-hoc SQL. Output is
structured JSON containing no tokens, credentials, email addresses or request
bodies.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import sys
import time
import uuid
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any

from app.agent.checkpoint import CheckpointManager
from app.core.config import Settings, get_settings
from app.core.database import Database
from app.core.db_errors import is_transient_database_error
from app.core.exceptions import ConflictError, InvalidRequestError, InvalidStateError, NotFoundError
from app.services.account_lifecycle import (
    AccountLifecyclePreview,
    AccountLifecycleResult,
    AccountLifecycleService,
)
from app.services.account_lifecycle_jobs import (
    AccountLifecycleJobService,
    DisabledAccountReconciler,
)
from app.services.refresh_session_retention import (
    DEFAULT_BATCH_SIZE,
    DEFAULT_MAX_BATCHES,
    MIN_RETENTION_DAYS,
    RefreshSessionRetentionService,
    RetentionConfigurationError,
)
from app.services.retention import (
    CHECKPOINT_RETENTION_DAYS,
    EVENT_RETENTION_DAYS,
    TOOL_LOG_RETENTION_DAYS,
    CheckpointRetentionService,
    EventRetentionService,
    ToolLogRetentionService,
)

CLI_TIMEOUT_SECONDS = 30.0
CLI_JOBS_TIMEOUT_SECONDS = 300.0
MAX_ACTOR_LENGTH = 200
MAX_REASON_LENGTH = 2000
MAX_OPERATION_ID_LENGTH = 128

EXIT_OK = 0
EXIT_INTERNAL = 1
EXIT_PARTIAL = 2
EXIT_NOT_FOUND = 3
EXIT_STATE_CONFLICT = 4

COMMAND_ACTIONS = {
    "disable-user": "disable_user",
    "enable-user": "enable_user",
    "revoke-user-sessions": "revoke_sessions",
}


def _uuid_argument(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("user id must be a UUID") from exc


def _bounded_int(value: str, *, minimum: int, maximum: int, label: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"{label} must be an integer") from exc
    if not minimum <= parsed <= maximum:
        raise argparse.ArgumentTypeError(f"{label} must be between {minimum} and {maximum}")
    return parsed


def _bounded_text(value: str, *, maximum: int, label: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{label} must not be empty")
    if len(normalized) > maximum:
        raise ValueError(f"{label} must be at most {maximum} characters")
    return normalized


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli.maintenance",
        description="Trusted account lifecycle maintenance commands.",
    )
    subparsers = parser.add_subparsers(dest="namespace", required=True)
    account = subparsers.add_parser("account", help="Account lifecycle operations")
    actions = account.add_subparsers(dest="command", required=True)

    help_text = {
        "disable-user": "Disable an account, revoke its sessions and queue task cancellation.",
        "enable-user": "Re-enable a disabled account after its cancellation job finishes.",
        "revoke-user-sessions": "Revoke every refresh session and invalidate access tokens.",
    }
    for command in COMMAND_ACTIONS:
        action_parser = actions.add_parser(command, help=help_text[command])
        action_parser.add_argument("--user-id", required=True, type=_uuid_argument)
        action_parser.add_argument("--actor", required=True)
        action_parser.add_argument("--reason", required=True)
        action_parser.add_argument(
            "--request-id",
            default=None,
            help="Optional explicit idempotency boundary (max 128 characters).",
        )
        action_parser.add_argument(
            "--apply",
            action="store_true",
            help="Persist the change. Without this flag the command is a Dry Run.",
        )

    reconcile = actions.add_parser(
        "reconcile-disabled-users",
        help="Create auditable cancellation jobs for historical disabled accounts.",
    )
    create_user = actions.add_parser(
        "create-user",
        help="Create a user account with immutable audit (password via prompt or stdin).",
    )
    create_user.add_argument("--email", required=True)
    create_user.add_argument("--nickname", default=None)
    create_user.add_argument("--actor", required=True)
    create_user.add_argument("--reason", required=True)
    create_user.add_argument(
        "--request-id",
        default=None,
        help="Optional explicit idempotency boundary (max 128 characters).",
    )
    create_user.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read the account password from stdin (one line) instead of interactive getpass.",
    )
    create_user.add_argument(
        "--apply",
        action="store_true",
        help="Persist the account and audit event. Without this flag the command is a Dry Run.",
    )
    reconcile.add_argument("--actor", required=True)
    reconcile.add_argument("--reason", required=True)
    reconcile.add_argument(
        "--batch-size",
        type=lambda value: _bounded_int(value, minimum=1, maximum=500, label="batch size"),
        default=50,
    )
    reconcile.add_argument(
        "--max-batches",
        type=lambda value: _bounded_int(value, minimum=1, maximum=100, label="max batches"),
        default=10,
    )
    reconcile.add_argument(
        "--apply",
        action="store_true",
        help="Create jobs. Without this flag the command is a Dry Run.",
    )

    jobs = subparsers.add_parser("jobs", help="Durable account cancellation jobs")
    job_actions = jobs.add_subparsers(dest="command", required=True)
    job_run = job_actions.add_parser(
        "run",
        help="Process due cancel_active_tasks jobs; Dry Run by default.",
    )
    job_run.add_argument("--job-id", type=_uuid_argument, default=None)
    job_run.add_argument("--user-id", type=_uuid_argument, default=None)
    job_run.add_argument(
        "--max-jobs",
        type=lambda value: _bounded_int(value, minimum=1, maximum=100, label="max jobs"),
        default=5,
    )
    job_run.add_argument(
        "--apply",
        action="store_true",
        help="Claim and process jobs. Without this flag the command is a Dry Run.",
    )

    retention = subparsers.add_parser("retention", help="Bounded data retention operations")
    retention_actions = retention.add_subparsers(dest="command", required=True)
    refresh = retention_actions.add_parser(
        "refresh-sessions",
        help="Physically delete Refresh Sessions expired for at least seven days.",
    )
    refresh.add_argument(
        "--apply",
        action="store_true",
        help="Delete eligible rows. Without this flag the command is a Dry Run.",
    )
    refresh.add_argument(
        "--retention-days",
        type=lambda value: _bounded_int(
            value, minimum=MIN_RETENTION_DAYS, maximum=3_650, label="retention days"
        ),
        default=MIN_RETENTION_DAYS,
        help="Days after expiry before a row may be deleted (minimum 7).",
    )
    refresh.add_argument(
        "--batch-size",
        type=lambda value: _bounded_int(value, minimum=1, maximum=1_000, label="batch size"),
        default=DEFAULT_BATCH_SIZE,
        help="Maximum rows deleted per short transaction (1-1000).",
    )
    refresh.add_argument(
        "--max-batches",
        type=lambda value: _bounded_int(value, minimum=1, maximum=100, label="max batches"),
        default=DEFAULT_MAX_BATCHES,
        help="Maximum number of short transactions (1-100).",
    )

    for name, description, default_batch in (
        (
            "events",
            "Delete terminal Run events after 90 days and advance the SSE floor.",
            100,
        ),
        (
            "tool-logs",
            "Delete terminal Run tool logs after 90 days, preserving approval references.",
            100,
        ),
        (
            "checkpoints",
            "Delete terminal Run checkpoints after 30 days through the official saver API.",
            50,
        ),
    ):
        action = retention_actions.add_parser(name, help=description)
        action.add_argument(
            "--apply",
            action="store_true",
            help="Delete eligible rows. Without this flag the command is a Dry Run.",
        )
        action.add_argument(
            "--batch-size",
            type=lambda value: _bounded_int(value, minimum=1, maximum=1_000, label="batch size"),
            default=default_batch,
            help="Maximum objects processed per batch (1-1000).",
        )
        action.add_argument(
            "--max-batches",
            type=lambda value: _bounded_int(value, minimum=1, maximum=100, label="max batches"),
            default=10,
            help="Maximum number of batches (1-100).",
        )
    return parser


def _preview_payload(action: str, preview: AccountLifecyclePreview) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "user_id": str(preview.user_id),
        "status": preview.status,
        "deleted": preview.deleted,
        "active_sessions": preview.active_sessions,
        "unfinished_jobs": preview.unfinished_jobs,
        "would_change": False,
        "blocked_reason": None,
    }
    if preview.deleted:
        payload["blocked_reason"] = "deleted account cannot be changed"
        return payload
    if action == "disable_user":
        payload["would_change"] = preview.status != "disabled"
    elif action == "enable_user":
        if preview.unfinished_jobs > 0:
            payload["blocked_reason"] = "unfinished cancellation job"
        elif preview.status == "active":
            payload["would_change"] = False
        elif preview.status == "disabled":
            payload["would_change"] = True
        else:
            payload["blocked_reason"] = "only a disabled account can be enabled"
    else:
        payload["would_change"] = True
    return payload


def _result_payload(result: AccountLifecycleResult) -> dict[str, Any]:
    raw = asdict(result)
    raw["user_id"] = str(result.user_id)
    raw["audit_event_id"] = (
        str(result.audit_event_id) if result.audit_event_id is not None else None
    )
    raw["job_id"] = str(result.job_id) if result.job_id is not None else None
    return raw


def _internal_error(exc: BaseException) -> dict[str, object]:
    """Safe error projection for unexpected exceptions.

    Transient database failures are reported as retryable without exposing
    driver messages, SQL text, connection strings or credentials.
    """
    if is_transient_database_error(exc):
        return {
            "type": "database_unavailable",
            "message": "database temporarily unavailable",
            "retryable": True,
        }
    return {"type": "internal_error", "message": "operation failed", "retryable": False}


def _error_payload(action: str, mode: str, error: Exception) -> dict[str, Any]:
    message = str(error)
    if isinstance(error, NotFoundError):
        error_type = "not_found"
        retryable = False
    elif isinstance(error, InvalidStateError | ConflictError):
        error_type = "state_conflict"
        message = str(error)
        retryable = False
    elif isinstance(error, InvalidRequestError):
        error_type = "validation_error"
        message = str(error)
        retryable = False
    else:
        # Never echo database/driver details: they can contain connection or
        # schema information that is not appropriate for operator output.
        projected = _internal_error(error)
        error_type = str(projected["type"])
        message = str(projected["message"])
        retryable = bool(projected["retryable"])
    return {
        "command": action,
        "mode": mode,
        "ok": False,
        "error": {"type": error_type, "message": message, "retryable": retryable},
    }


def _exit_code(error: Exception) -> int:
    if isinstance(error, NotFoundError):
        return EXIT_NOT_FOUND
    if isinstance(error, InvalidStateError | ConflictError):
        return EXIT_STATE_CONFLICT
    if isinstance(error, InvalidRequestError):
        return EXIT_PARTIAL
    return EXIT_INTERNAL


def _read_secure_password(args: argparse.Namespace) -> str:
    """Obtain password without accepting plaintext CLI arguments."""
    if getattr(args, "password_stdin", False):
        raw = sys.stdin.readline()
        password = raw.rstrip("\r\n")
        if not password:
            raise InvalidRequestError("Password read from stdin must not be empty")
        return password
    if not sys.stdin.isatty():
        raise InvalidRequestError(
            "Interactive TTY required for password prompt; pass --password-stdin for piped input"
        )
    first = getpass.getpass("Password: ")
    second = getpass.getpass("Confirm password: ")
    if first != second:
        raise InvalidRequestError("Password confirmation does not match")
    if not first:
        raise InvalidRequestError("Password must not be empty")
    return first


async def _run_create_user(
    args: argparse.Namespace, settings: Settings
) -> tuple[int, dict[str, Any]]:
    mode = "apply" if args.apply else "dry_run"
    password: str | None = None
    if args.apply:
        try:
            password = _read_secure_password(args)
        except InvalidRequestError as exc:
            return _exit_code(exc), _error_payload("create_user", mode, exc)

    database = Database(settings)
    try:
        async with asyncio.timeout(CLI_TIMEOUT_SECONDS):
            async with database.session_factory() as session:
                service = AccountLifecycleService(session)
                try:
                    if not args.apply:
                        preview = await service.preview_create_user(
                            email=args.email,
                            nickname=args.nickname,
                        )
                        await session.rollback()
                        return EXIT_OK, {
                            "command": "create_user",
                            "mode": mode,
                            "ok": True,
                            "preview": {
                                "email_exists": preview.email_exists,
                                "would_create": preview.would_create,
                                "blocked_reason": preview.blocked_reason,
                            },
                        }

                    assert password is not None
                    result = await service.create_user(
                        email=args.email,
                        password=password,
                        nickname=args.nickname,
                        actor_id=args.actor,
                        reason=args.reason,
                        operation_id=getattr(args, "request_id", None),
                    )
                    await session.commit()
                    return EXIT_OK, {
                        "command": "create_user",
                        "mode": mode,
                        "ok": True,
                        "result": _result_payload(result),
                    }
                except Exception as exc:
                    await session.rollback()
                    return _exit_code(exc), _error_payload("create_user", mode, exc)
    except TimeoutError:
        return EXIT_INTERNAL, {
            "command": "create_user",
            "mode": mode,
            "ok": False,
            "error": {"type": "timeout", "message": "operation timed out", "retryable": True},
        }
    finally:
        await database.dispose()


async def _run_retention(
    args: argparse.Namespace, settings: Settings
) -> tuple[int, dict[str, Any]]:
    mode = "apply" if args.apply else "dry_run"
    database = Database(settings)
    try:
        async with asyncio.timeout(CLI_TIMEOUT_SECONDS):
            async with database.session_factory() as session:
                service = RefreshSessionRetentionService(session)
                try:
                    stats = await service.run(
                        apply=args.apply,
                        retention_days=args.retention_days,
                        batch_size=args.batch_size,
                        max_batches=args.max_batches,
                    )
                    if not args.apply:
                        await session.rollback()
                    return EXIT_OK, {
                        "command": "refresh_sessions_retention",
                        "mode": mode,
                        "ok": True,
                        "stats": stats.as_payload(),
                    }
                except RetentionConfigurationError as exc:
                    await session.rollback()
                    return EXIT_INTERNAL, {
                        "command": "refresh_sessions_retention",
                        "mode": mode,
                        "ok": False,
                        "error": {
                            "type": "configuration_error",
                            "message": str(exc),
                            "retryable": False,
                        },
                    }
                except Exception as exc:
                    await session.rollback()
                    return EXIT_INTERNAL, {
                        "command": "refresh_sessions_retention",
                        "mode": mode,
                        "ok": False,
                        "error": _internal_error(exc),
                    }
    except TimeoutError:
        return EXIT_INTERNAL, {
            "command": "refresh_sessions_retention",
            "mode": mode,
            "ok": False,
            "error": {"type": "timeout", "message": "operation timed out", "retryable": True},
        }
    finally:
        await database.dispose()


async def _run_retention_events(
    args: argparse.Namespace, settings: Settings
) -> tuple[int, dict[str, Any]]:
    mode = "apply" if args.apply else "dry_run"
    database = Database(settings)
    try:
        async with asyncio.timeout(CLI_JOBS_TIMEOUT_SECONDS):
            service = EventRetentionService(
                database.session_factory, retention_days=EVENT_RETENTION_DAYS
            )
            try:
                stats = await service.run(
                    apply=args.apply,
                    batch_size=args.batch_size,
                    max_batches=args.max_batches,
                )
                return (EXIT_PARTIAL if stats.failed else EXIT_OK), {
                    "command": "retention_events",
                    "mode": mode,
                    "ok": stats.failed == 0,
                    "stats": stats.as_payload(),
                }
            except Exception as exc:
                return EXIT_INTERNAL, {
                    "command": "retention_events",
                    "mode": mode,
                    "ok": False,
                    "error": _internal_error(exc),
                }
    except TimeoutError:
        return EXIT_INTERNAL, {
            "command": "retention_events",
            "mode": mode,
            "ok": False,
            "error": {"type": "timeout", "message": "operation timed out", "retryable": True},
        }
    finally:
        await database.dispose()


async def _run_retention_tool_logs(
    args: argparse.Namespace, settings: Settings
) -> tuple[int, dict[str, Any]]:
    mode = "apply" if args.apply else "dry_run"
    database = Database(settings)
    try:
        async with asyncio.timeout(CLI_JOBS_TIMEOUT_SECONDS):
            service = ToolLogRetentionService(
                database.session_factory, retention_days=TOOL_LOG_RETENTION_DAYS
            )
            try:
                stats = await service.run(
                    apply=args.apply,
                    batch_size=args.batch_size,
                    max_batches=args.max_batches,
                )
                return (EXIT_PARTIAL if stats.failed else EXIT_OK), {
                    "command": "retention_tool_logs",
                    "mode": mode,
                    "ok": stats.failed == 0,
                    "stats": stats.as_payload(),
                }
            except Exception as exc:
                return EXIT_INTERNAL, {
                    "command": "retention_tool_logs",
                    "mode": mode,
                    "ok": False,
                    "error": _internal_error(exc),
                }
    except TimeoutError:
        return EXIT_INTERNAL, {
            "command": "retention_tool_logs",
            "mode": mode,
            "ok": False,
            "error": {"type": "timeout", "message": "operation timed out", "retryable": True},
        }
    finally:
        await database.dispose()


async def _run_retention_checkpoints(
    args: argparse.Namespace, settings: Settings
) -> tuple[int, dict[str, Any]]:
    mode = "apply" if args.apply else "dry_run"
    database = Database(settings)
    checkpoints = CheckpointManager(settings)
    try:
        async with asyncio.timeout(CLI_JOBS_TIMEOUT_SECONDS):
            try:
                await checkpoints.start()
            except Exception:
                return EXIT_INTERNAL, {
                    "command": "retention_checkpoints",
                    "mode": mode,
                    "ok": False,
                    "error": {
                        "type": "configuration_error",
                        "message": "checkpoint unavailable",
                        "retryable": True,
                    },
                }
            try:
                service = CheckpointRetentionService(
                    database.session_factory,
                    checkpoints,
                    retention_days=CHECKPOINT_RETENTION_DAYS,
                )
                stats = await service.run(
                    apply=args.apply,
                    batch_size=args.batch_size,
                    max_batches=args.max_batches,
                )
                return (EXIT_PARTIAL if stats.failed else EXIT_OK), {
                    "command": "retention_checkpoints",
                    "mode": mode,
                    "ok": stats.failed == 0,
                    "stats": stats.as_payload(),
                }
            except Exception as exc:
                return EXIT_INTERNAL, {
                    "command": "retention_checkpoints",
                    "mode": mode,
                    "ok": False,
                    "error": _internal_error(exc),
                }
    except TimeoutError:
        return EXIT_INTERNAL, {
            "command": "retention_checkpoints",
            "mode": mode,
            "ok": False,
            "error": {"type": "timeout", "message": "operation timed out", "retryable": True},
        }
    finally:
        await checkpoints.close()
        await database.dispose()


async def _run_jobs(args: argparse.Namespace, settings: Settings) -> tuple[int, dict[str, Any]]:
    mode = "apply" if args.apply else "dry_run"
    database = Database(settings)
    try:
        async with asyncio.timeout(CLI_JOBS_TIMEOUT_SECONDS):
            service = AccountLifecycleJobService(
                session_factory=database.session_factory,
                settings=settings,
                owner=f"cli-maintenance:{uuid.uuid4()}",
            )
            try:
                stats = await service.run(
                    apply=args.apply,
                    job_id=args.job_id,
                    user_id=args.user_id,
                    max_jobs=args.max_jobs,
                )
                exit_code = EXIT_PARTIAL if stats.jobs_failed else EXIT_OK
                return exit_code, {
                    "command": "account_jobs_run",
                    "mode": mode,
                    "ok": stats.jobs_failed == 0,
                    "stats": stats.as_payload(),
                }
            except Exception as exc:
                return EXIT_INTERNAL, {
                    "command": "account_jobs_run",
                    "mode": mode,
                    "ok": False,
                    "error": _internal_error(exc),
                }
    except TimeoutError:
        return EXIT_INTERNAL, {
            "command": "account_jobs_run",
            "mode": mode,
            "ok": False,
            "error": {"type": "timeout", "message": "operation timed out", "retryable": True},
        }
    finally:
        await database.dispose()


async def _run_reconcile(
    args: argparse.Namespace, settings: Settings
) -> tuple[int, dict[str, Any]]:
    mode = "apply" if args.apply else "dry_run"
    database = Database(settings)
    try:
        async with asyncio.timeout(CLI_TIMEOUT_SECONDS):
            service = DisabledAccountReconciler(
                session_factory=database.session_factory,
                settings=settings,
            )
            try:
                stats = await service.run(
                    apply=args.apply,
                    actor_id=args.actor,
                    reason=args.reason,
                    batch_size=args.batch_size,
                    max_batches=args.max_batches,
                )
                return EXIT_OK, {
                    "command": "reconcile_disabled_users",
                    "mode": mode,
                    "ok": True,
                    "stats": stats.as_payload(),
                }
            except Exception as exc:
                return EXIT_INTERNAL, {
                    "command": "reconcile_disabled_users",
                    "mode": mode,
                    "ok": False,
                    "error": _internal_error(exc),
                }
    except TimeoutError:
        return EXIT_INTERNAL, {
            "command": "reconcile_disabled_users",
            "mode": mode,
            "ok": False,
            "error": {"type": "timeout", "message": "operation timed out", "retryable": True},
        }
    finally:
        await database.dispose()


async def run_command(args: argparse.Namespace, settings: Settings) -> tuple[int, dict[str, Any]]:
    """Execute one validated command and attach a uniform duration."""
    started = time.monotonic()
    exit_code, payload = await _dispatch_command(args, settings)
    payload.setdefault("duration_ms", round((time.monotonic() - started) * 1000, 2))
    return exit_code, payload


async def _dispatch_command(
    args: argparse.Namespace, settings: Settings
) -> tuple[int, dict[str, Any]]:
    """Execute one validated command against the configured database."""
    namespace = getattr(args, "namespace", None)
    if namespace == "retention":
        if args.command == "events":
            return await _run_retention_events(args, settings)
        if args.command == "tool-logs":
            return await _run_retention_tool_logs(args, settings)
        if args.command == "checkpoints":
            return await _run_retention_checkpoints(args, settings)
        return await _run_retention(args, settings)
    if namespace == "jobs":
        return await _run_jobs(args, settings)
    if namespace == "account" and args.command == "reconcile-disabled-users":
        return await _run_reconcile(args, settings)
    if namespace == "account" and args.command == "create-user":
        return await _run_create_user(args, settings)
    action = COMMAND_ACTIONS[args.command]
    mode = "apply" if args.apply else "dry_run"
    database = Database(settings)
    try:
        async with asyncio.timeout(CLI_TIMEOUT_SECONDS):
            async with database.session_factory() as session:
                service = AccountLifecycleService(session)
                try:
                    if not args.apply:
                        preview = await service.preview(args.user_id)
                        payload = {
                            "command": action,
                            "mode": mode,
                            "ok": True,
                            "preview": _preview_payload(action, preview),
                        }
                        await session.rollback()
                        return EXIT_OK, payload

                    result = await _apply(service, action, args)
                    await session.commit()
                    return EXIT_OK, {
                        "command": action,
                        "mode": mode,
                        "ok": True,
                        "result": _result_payload(result),
                    }
                except Exception as exc:
                    await session.rollback()
                    return _exit_code(exc), _error_payload(action, mode, exc)
    except TimeoutError:
        return EXIT_INTERNAL, {
            "command": action,
            "mode": mode,
            "ok": False,
            "error": {"type": "timeout", "message": "operation timed out", "retryable": True},
        }
    finally:
        await database.dispose()


async def _apply(
    service: AccountLifecycleService, action: str, args: argparse.Namespace
) -> AccountLifecycleResult:
    if action == "disable_user":
        return await service.disable_user(
            args.user_id,
            actor_id=args.actor,
            reason=args.reason,
            operation_id=getattr(args, "request_id", None),
        )
    if action == "enable_user":
        return await service.enable_user(
            args.user_id,
            actor_id=args.actor,
            reason=args.reason,
            operation_id=getattr(args, "request_id", None),
        )
    return await service.revoke_user_sessions(
        args.user_id,
        actor_id=args.actor,
        reason=args.reason,
        operation_id=getattr(args, "request_id", None),
    )


def _validated_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "namespace", None) in {"retention", "jobs"}:
        return args
    try:
        args.actor = _bounded_text(args.actor, maximum=MAX_ACTOR_LENGTH, label="actor")
        args.reason = _bounded_text(args.reason, maximum=MAX_REASON_LENGTH, label="reason")
        if getattr(args, "request_id", None) is not None:
            args.request_id = _bounded_text(
                args.request_id,
                maximum=MAX_OPERATION_ID_LENGTH,
                label="request id",
            )
    except ValueError as exc:
        parser.error(str(exc))
    return args


async def amain(argv: Sequence[str] | None = None) -> int:
    args = _validated_args(argv)
    exit_code, payload = await run_command(args, get_settings())
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str))
    return exit_code


def main(argv: Sequence[str] | None = None) -> int:
    if sys.platform == "win32":
        policy = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
        if policy is not None:
            asyncio.set_event_loop_policy(policy())
    return asyncio.run(amain(argv))


if __name__ == "__main__":
    raise SystemExit(main())
