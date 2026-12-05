"""PostgreSQL transaction-scoped admission locks (Batch 03-B-B).

The global pending-queue capacity check must be atomic across users. A user row
lock is not enough: different users hold different rows while competing for the
same global quota. We therefore serialize new-task admission with a PostgreSQL
transaction-level advisory lock, so the count and the insert share one
transaction and one connection, and the lock is released automatically by
COMMIT/ROLLBACK.

The lock is only held for the short admission transaction and never while
calling Redis, Qwen, or running Agent work.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ServiceUnavailableError
from app.models.user import User

# Stable, project-specific constant. Never derive lock identifiers from
# Python's hash(), which is randomized per process.
ADMISSION_LOCK_NAMESPACE = 0x54464200  # "TFB\0"
GLOBAL_TASK_ADMISSION_KEY = 1


def _is_lock_timeout(exc: DBAPIError) -> bool:
    # PostgreSQL SQLSTATE 55P03: lock_not_available (lock_timeout fired).
    # SQLAlchemy wraps DBAPI errors, and the asyncpg dialect may expose the
    # original exception at a different depth; inspect the cause chain instead
    # of importing asyncpg (no py.typed marker).
    pending: list[object | None] = [getattr(exc, "orig", None)]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        if (
            getattr(current, "sqlstate", None) == "55P03"
            or getattr(current, "pgcode", None) == "55P03"
        ):
            return True
        pending.append(getattr(current, "__cause__", None))
        pending.append(getattr(current, "__context__", None))
    return False


async def _set_lock_timeout(session: AsyncSession, timeout_seconds: float) -> None:
    timeout_ms = max(1, int(round(timeout_seconds * 1000)))
    await session.execute(
        text("SELECT set_config('lock_timeout', :value, true)").bindparams(value=f"{timeout_ms}ms")
    )


async def _clear_lock_timeout(session: AsyncSession) -> None:
    await session.execute(text("SELECT set_config('lock_timeout', '0', true)"))


async def acquire_global_task_admission_lock(
    session: AsyncSession, *, timeout_seconds: float
) -> None:
    """Acquire the global admission advisory lock with a bounded wait.

    ``lock_timeout`` is set transaction-locally for this connection only and
    reset immediately after the advisory lock is acquired, so later row locks
    keep their existing semantics. A wait timeout aborts the transaction and is
    mapped to the existing 503/50301 contract instead of a fake capacity error.
    """
    await _set_lock_timeout(session, timeout_seconds)
    try:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(:namespace, :key)").bindparams(
                namespace=ADMISSION_LOCK_NAMESPACE,
                key=GLOBAL_TASK_ADMISSION_KEY,
            )
        )
    except DBAPIError as exc:
        if _is_lock_timeout(exc):
            raise ServiceUnavailableError("Task admission is temporarily unavailable") from exc
        raise
    await _clear_lock_timeout(session)


async def acquire_user_admission_row_lock(
    session: AsyncSession, user_id: uuid.UUID, *, timeout_seconds: float
) -> bool:
    """Lock the user row for admission with the same bounded wait.

    Returns ``False`` when the user does not exist. A lock timeout is mapped to
    503/50301 so a stuck admission cannot hold an API worker indefinitely.
    """
    await _set_lock_timeout(session, timeout_seconds)
    try:
        result = await session.execute(
            select(User.id).where(User.id == user_id, User.deleted_at.is_(None)).with_for_update()
        )
    except DBAPIError as exc:
        if _is_lock_timeout(exc):
            raise ServiceUnavailableError("Task admission is temporarily unavailable") from exc
        raise
    await _clear_lock_timeout(session)
    return result.scalar_one_or_none() is not None


__all__ = [
    "ADMISSION_LOCK_NAMESPACE",
    "GLOBAL_TASK_ADMISSION_KEY",
    "acquire_global_task_admission_lock",
    "acquire_user_admission_row_lock",
]
