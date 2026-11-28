"""执行步骤持久化基础。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.execution_run import ExecutionRun
from app.models.execution_step import ExecutionStep
from app.models.task import Task


class ExecutionStepRepository:
    def __init__(self, session: AsyncSession, user_id: uuid.UUID | None = None) -> None:
        self.session = session
        self.user_id = user_id

    async def create(
        self,
        *,
        run_id: uuid.UUID,
        logical_id: str,
        plan_version: int,
        step_index: int,
        step_type: str,
        name: str,
        description: str | None = None,
        status: str = "pending",
        input_data: dict[str, object] | None = None,
        depends_on: list[uuid.UUID] | None = None,
        step_id: uuid.UUID | None = None,
    ) -> ExecutionStep:
        step = ExecutionStep(
            id=step_id or uuid.uuid4(),
            run_id=run_id,
            logical_id=logical_id,
            plan_version=plan_version,
            step_index=step_index,
            step_type=step_type,
            name=name,
            description=description,
            status=status,
            input_data=input_data,
            depends_on=depends_on,
        )
        self.session.add(step)
        await self.session.flush()
        return step

    async def get_by_id(
        self, step_id: uuid.UUID, *, for_update: bool = False
    ) -> ExecutionStep | None:
        stmt = select(ExecutionStep).where(ExecutionStep.id == step_id)
        if self.user_id is not None:
            stmt = (
                stmt.join(ExecutionRun, ExecutionStep.run_id == ExecutionRun.id)
                .join(Task, ExecutionRun.task_id == Task.id)
                .where(Task.user_id == self.user_id)
            )
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_for_run(
        self,
        run_id: uuid.UUID,
        *,
        plan_version: int | None = None,
        for_update: bool = False,
    ) -> list[ExecutionStep]:
        stmt = select(ExecutionStep).where(ExecutionStep.run_id == run_id)
        if plan_version is not None:
            stmt = stmt.where(ExecutionStep.plan_version == plan_version)
        if self.user_id is not None:
            stmt = (
                stmt.join(ExecutionRun, ExecutionStep.run_id == ExecutionRun.id)
                .join(Task, ExecutionRun.task_id == Task.id)
                .where(Task.user_id == self.user_id)
            )
        stmt = stmt.order_by(
            ExecutionStep.plan_version.asc(),
            ExecutionStep.step_index.asc(),
        )
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def mark_started(self, step_id: uuid.UUID) -> None:
        step = await self.get_by_id(step_id, for_update=True)
        if step is None:
            return
        step.status = "running"
        step.attempt_count += 1
        step.last_attempt_at = datetime.now(UTC)
        step.started_at = step.started_at or datetime.now(UTC)
        await self.session.flush()
