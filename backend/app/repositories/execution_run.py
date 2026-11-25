"""Execution run persistence: lease acquisition, fencing, optimistic locking."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import CursorResult, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.execution_run import ExecutionRun


def _now() -> datetime:
    return datetime.now(UTC)


ACTIVE_RUN_STATUSES = ("pending", "running", "waiting_approval")
TERMINAL_RUN_STATUSES = ("completed", "failed", "cancelled")


@dataclass(frozen=True)
class LeaseFence:
    """Proof of execution ownership. Passed to every execution-side write."""

    owner: str
    generation: int


class ExecutionRunRepository:
    def __init__(self, session: AsyncSession, user_id: uuid.UUID | None = None) -> None:
        self.session = session
        self.user_id = user_id

    async def create(
        self,
        *,
        task_id: uuid.UUID,
        run_number: int,
        thread_id: str,
        run_id: uuid.UUID | None = None,
    ) -> ExecutionRun:
        run = ExecutionRun(
            id=run_id or uuid.uuid4(),
            task_id=task_id,
            run_number=run_number,
            thread_id=thread_id,
            status="pending",
        )
        self.session.add(run)
        await self.session.flush()
        return run

    async def create_initial(self, *, task_id: uuid.UUID) -> ExecutionRun:
        """Create run_number=1 with a server-generated, globally unique thread_id."""
        run_id = uuid.uuid4()
        return await self.create(
            task_id=task_id,
            run_number=1,
            thread_id=f"tf-{task_id}-{run_id}",
            run_id=run_id,
        )

    async def get_by_id(self, run_id: uuid.UUID) -> ExecutionRun | None:
        result = await self.session.execute(select(ExecutionRun).where(ExecutionRun.id == run_id))
        return result.scalar_one_or_none()

    async def acquire_lease(
        self,
        run_id: uuid.UUID,
        *,
        owner: str,
        ttl_seconds: int,
    ) -> LeaseFence | None:
        """Atomically claim an idle/expired run. Returns the new fence or None.

        The condition UPDATE is atomic in PostgreSQL: only one concurrent caller
        can transition an idle/expired lease, and each acquisition increments
        lease_generation so stale holders are fenced out of later writes.
        """
        now = _now()
        result = await self.session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == run_id)
            .where(
                ExecutionRun.status.in_(ACTIVE_RUN_STATUSES),
                or_(
                    ExecutionRun.execution_owner.is_(None),
                    ExecutionRun.lease_expires_at.is_(None),
                    ExecutionRun.lease_expires_at < now,
                ),
            )
            .values(
                execution_owner=owner,
                lease_expires_at=now + timedelta(seconds=ttl_seconds),
                heartbeat_at=now,
                lease_generation=ExecutionRun.lease_generation + 1,
                version=ExecutionRun.version + 1,
                updated_at=now,
            )
            .returning(ExecutionRun.lease_generation)
        )
        generation = result.scalar_one_or_none()
        if generation is None:
            return None
        return LeaseFence(owner=owner, generation=generation)

    async def renew_lease(self, run_id: uuid.UUID, fence: LeaseFence, *, ttl_seconds: int) -> bool:
        now = _now()
        result = await self.session.execute(
            update(ExecutionRun)
            .where(
                ExecutionRun.id == run_id,
                ExecutionRun.execution_owner == fence.owner,
                ExecutionRun.lease_generation == fence.generation,
                ExecutionRun.status.in_(ACTIVE_RUN_STATUSES),
            )
            .values(heartbeat_at=now, lease_expires_at=now + timedelta(seconds=ttl_seconds))
        )
        return bool(cast(CursorResult[Any], result).rowcount)

    async def release_lease(self, run_id: uuid.UUID, fence: LeaseFence) -> bool:
        result = await self.session.execute(
            update(ExecutionRun)
            .where(
                ExecutionRun.id == run_id,
                ExecutionRun.execution_owner == fence.owner,
                ExecutionRun.lease_generation == fence.generation,
            )
            .values(execution_owner=None, lease_expires_at=None, updated_at=_now())
        )
        return bool(cast(CursorResult[Any], result).rowcount)

    async def update_status_fenced(
        self,
        run_id: uuid.UUID,
        fence: LeaseFence,
        *,
        new_status: str,
        expected_from: str | None = None,
    ) -> bool:
        """Execution-side status change, guarded by the lease fence.

        Returns False if the lease was taken over (stale executor) or expired
        and reassigned; such writes must be discarded by the caller.
        """
        result = await self.session.execute(
            update(ExecutionRun)
            .where(
                ExecutionRun.id == run_id,
                ExecutionRun.execution_owner == fence.owner,
                ExecutionRun.lease_generation == fence.generation,
                ExecutionRun.status.in_(ACTIVE_RUN_STATUSES),
                *([ExecutionRun.status == expected_from] if expected_from is not None else []),
            )
            .values(status=new_status, version=ExecutionRun.version + 1, updated_at=_now())
        )
        return bool(cast(CursorResult[Any], result).rowcount)

    async def get_active_by_task(self, task_id: uuid.UUID) -> ExecutionRun | None:
        result = await self.session.execute(
            select(ExecutionRun).where(
                ExecutionRun.task_id == task_id,
                ExecutionRun.status.in_(ACTIVE_RUN_STATUSES),
            )
        )
        return result.scalar_one_or_none()

    async def cancel_active_for_task(self, task_id: uuid.UUID) -> ExecutionRun | None:
        """Cancel the task's active run in the caller's transaction."""
        result = await self.session.execute(
            select(ExecutionRun)
            .where(
                ExecutionRun.task_id == task_id,
                ExecutionRun.status.in_(ACTIVE_RUN_STATUSES),
            )
            .with_for_update()
        )
        run = result.scalar_one_or_none()
        if run is None:
            return None
        now = _now()
        run.status = "cancelled"
        run.completed_at = now
        run.version += 1
        run.updated_at = now
        await self.session.flush()
        return run

    async def update_status_optimistic(
        self,
        run_id: uuid.UUID,
        *,
        new_status: str,
        expected_version: int,
    ) -> bool:
        result = await self.session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == run_id, ExecutionRun.version == expected_version)
            .values(status=new_status, version=ExecutionRun.version + 1, updated_at=_now())
        )
        return bool(cast(CursorResult[Any], result).rowcount)
