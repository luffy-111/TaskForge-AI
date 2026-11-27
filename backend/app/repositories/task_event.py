"""Append-only task events with atomic per-run sequence allocation."""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import InvalidStateError, LeaseConflictError, NotFoundError
from app.models.execution_run import ExecutionRun
from app.models.task_event import TaskEvent
from app.repositories.execution_run import TERMINAL_RUN_STATUSES, LeaseFence


class TaskEventRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def append_run_event(
        self,
        *,
        run_id: uuid.UUID,
        event_type: str,
        event_source: str,
        event_data: dict[str, object] | None = None,
        fence: LeaseFence | None = None,
        allow_terminal: bool = False,
    ) -> TaskEvent:
        """Allocate the next per-run sequence and append the event atomically.

        The execution_runs row is locked FOR UPDATE, so concurrent appends to the
        same run serialize and receive distinct, gap-free sequence numbers.
        When a fence is supplied, a stale executor is rejected.
        """
        result = await self.session.execute(
            select(ExecutionRun).where(ExecutionRun.id == run_id).with_for_update()
        )
        run = result.scalar_one_or_none()
        if run is None:
            raise NotFoundError("Execution run not found")

        if fence is not None and (
            run.execution_owner != fence.owner or run.lease_generation != fence.generation
        ):
            raise LeaseConflictError("Lease fence no longer valid")
        if fence is not None:
            # 行锁已经获取；必须使用锁后的数据库时间，事务开始时间 now() 不可靠。
            db_now = (await self.session.execute(select(func.clock_timestamp()))).scalar_one()
            if run.lease_expires_at is None or run.lease_expires_at <= db_now:
                raise LeaseConflictError("Execution lease has expired")
        if not allow_terminal and run.status in TERMINAL_RUN_STATUSES:
            raise InvalidStateError("Cannot append execution events to a terminal run")

        run.last_event_sequence += 1
        sequence_number = run.last_event_sequence

        event = TaskEvent(
            task_id=run.task_id,
            run_id=run.id,
            event_type=event_type,
            event_source=event_source,
            event_data=event_data,
            sequence_number=sequence_number,
        )
        self.session.add(event)
        await self.session.flush()
        return event

    async def list_for_run(self, run_id: uuid.UUID, *, after_sequence: int = 0) -> list[TaskEvent]:
        result = await self.session.execute(
            select(TaskEvent)
            .where(TaskEvent.run_id == run_id, TaskEvent.sequence_number > after_sequence)
            .order_by(TaskEvent.sequence_number.asc())
        )
        return list(result.scalars().all())
