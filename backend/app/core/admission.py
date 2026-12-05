"""PostgreSQL transaction-scoped admission locks (Batch 03-B-B/D).

The global pending-queue capacity check must be atomic across users. A user row
lock is not enough: different users hold different rows while competing for the
same global quota. We therefore serialize new-task admission with a PostgreSQL
transaction-level advisory lock, so the count and the insert share one
transaction and one connection, and the lock is released automatically by
COMMIT/ROLLBACK.

Batch 03-B-D adds an overall admission business budget. The critical section
from the global lock wait through the Task/Run/Message writes has a monotonic
deadline, and the remaining budget is applied as transaction-local
``statement_timeout`` and ``lock_timeout``. The budget is not an unconditional
hard deadline for an already-issued COMMIT; an uncertain commit remains an
uncertain commit and is never replayed automatically.

The lock is only held for the short admission transaction and never while
calling Redis, Qwen, or running Agent work.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db_errors import is_lock_timeout
from app.core.exceptions import ServiceUnavailableError
from app.models.user import User

# Stable, project-specific constant. Never derive lock identifiers from
# Python's hash(), which is randomized per process.
ADMISSION_LOCK_NAMESPACE = 0x54464200  # "TFB\0"
GLOBAL_TASK_ADMISSION_KEY = 1


@dataclass(frozen=True)
class TaskAdmissionBudget:
    """Monotonic business budget for the admission critical section."""

    deadline: float
    default_lock_timeout_seconds: float
    statement_timeout_seconds: float

    def remaining_seconds(self) -> float:
        return max(0.0, self.deadline - time.monotonic())

    def _remaining_milliseconds(self) -> int:
        remaining_ms = int(self.remaining_seconds() * 1000)
        if remaining_ms < 1:
            raise ServiceUnavailableError("Task admission is temporarily unavailable")
        return remaining_ms

    async def apply(self, session: AsyncSession) -> int:
        """Apply the remaining budget to this transaction; return remaining ms.

        ``set_config(..., true)`` is transaction-local. It is reset by
        COMMIT/ROLLBACK and cannot leak into a later pooled transaction.
        """
        return await self.apply_lock_wait(
            session,
            lock_timeout_seconds=self.default_lock_timeout_seconds,
        )

    async def apply_lock_wait(
        self,
        session: AsyncSession,
        *,
        lock_timeout_seconds: float,
    ) -> int:
        """Apply min(requested lock wait, remaining budget) transaction-locally."""
        remaining_ms = self._remaining_milliseconds()
        lock_ms = max(1, min(int(round(lock_timeout_seconds * 1000)), remaining_ms))
        statement_ms = max(1, min(int(round(self.statement_timeout_seconds * 1000)), remaining_ms))
        await session.execute(
            text("SELECT set_config('lock_timeout', :value, true)").bindparams(value=f"{lock_ms}ms")
        )
        await session.execute(
            text("SELECT set_config('statement_timeout', :value, true)").bindparams(
                value=f"{statement_ms}ms"
            )
        )
        return remaining_ms


async def begin_task_admission_budget(
    session: AsyncSession,
    *,
    total_seconds: float,
    default_lock_timeout_seconds: float,
    statement_timeout_seconds: float,
) -> TaskAdmissionBudget:
    budget = TaskAdmissionBudget(
        deadline=time.monotonic() + max(0.001, float(total_seconds)),
        default_lock_timeout_seconds=max(0.001, float(default_lock_timeout_seconds)),
        statement_timeout_seconds=max(0.001, float(statement_timeout_seconds)),
    )
    await budget.apply(session)
    return budget


async def _set_lock_timeout(session: AsyncSession, timeout_seconds: float) -> None:
    timeout_ms = max(1, int(round(timeout_seconds * 1000)))
    await session.execute(
        text("SELECT set_config('lock_timeout', :value, true)").bindparams(value=f"{timeout_ms}ms")
    )


async def acquire_global_task_admission_lock(
    session: AsyncSession, *, timeout_seconds: float
) -> None:
    """Acquire the global admission advisory lock with a bounded wait.

    ``lock_timeout`` is set transaction-locally for this connection only. It is
    deliberately *not* reset to zero after acquisition: the following user row
    lock and business writes must remain bounded. The caller applies the
    remaining overall admission budget before subsequent statements.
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
        if is_lock_timeout(exc):
            raise ServiceUnavailableError("Task admission is temporarily unavailable") from exc
        raise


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
        if is_lock_timeout(exc):
            raise ServiceUnavailableError("Task admission is temporarily unavailable") from exc
        raise
    return result.scalar_one_or_none() is not None


__all__ = [
    "ADMISSION_LOCK_NAMESPACE",
    "GLOBAL_TASK_ADMISSION_KEY",
    "TaskAdmissionBudget",
    "acquire_global_task_admission_lock",
    "acquire_user_admission_row_lock",
    "begin_task_admission_budget",
]
