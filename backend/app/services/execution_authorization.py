"""Account-state execution authorization (Phase 03-C C-C).

``lock_active_user_for_execution`` takes a shared row lock on ``users`` before
any Task/Run lock. A disable transaction takes ``users FOR UPDATE`` first, so
the two serialize without introducing a Task/Run -> User reverse wait:

- execution gate acquired first: disable waits until the short execution
  transaction commits; that permission is ordered before the disable;
- disable committed first: the gate observes ``disabled`` and refuses.

The caller must invoke the helper before locking Task, Run, ToolCall or
Approval in the same transaction.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.errors import LeaseLostError
from app.core.exceptions import NotFoundError
from app.models.user import User


class AccountExecutionBlockedError(LeaseLostError):
    """The account is disabled/deleted, so no new execution permission is valid."""


async def lock_active_user_for_execution(session: AsyncSession, user_id: uuid.UUID) -> None:
    row = (
        await session.execute(
            select(User.status, User.deleted_at)
            .where(User.id == user_id)
            .with_for_update(read=True)
        )
    ).first()
    if row is None:
        # Entity ownership checks translate an unknown user into NotFound; the
        # gate must not turn a deliberately wrong UUID into a 500.
        raise NotFoundError("Execution user not found")
    if row.deleted_at is not None or row.status == "disabled":
        # Only the administrative disable/delete lifecycle blocks execution.
        # A temporary credential lock ("locked") is handled by authentication
        # and, consistently with pending claims, does not terminate existing
        # work.
        raise AccountExecutionBlockedError("account is not active for execution")


__all__ = ["AccountExecutionBlockedError", "lock_active_user_for_execution"]
