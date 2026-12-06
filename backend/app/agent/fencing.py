"""执行侧数据库栅栏原语（Batch 03-B）。

所有节点与计划持久化共用同一顺序：先锁定 ``execution_runs`` 行，再采样
``clock_timestamp()``。事务开始时间 ``now()`` 在行锁等待后可能已经过期，不能
用于租约有效性判断。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import cast

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.errors import LeaseLostError
from app.core.exceptions import NotFoundError
from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.repositories.execution_run import LeaseFence
from app.services.execution_authorization import lock_active_user_for_execution

EXECUTABLE_RUN_STATUSES: tuple[str, ...] = ("running",)


@dataclass(frozen=True)
class LockedRun:
    run: ExecutionRun
    db_now: datetime


async def _db_now(session: AsyncSession) -> datetime:
    return cast(datetime, (await session.execute(select(func.clock_timestamp()))).scalar_one())


async def lock_run_fenced(
    session: AsyncSession,
    *,
    run_id: uuid.UUID,
    task_id: uuid.UUID,
    user_id: uuid.UUID,
    fence: LeaseFence,
    allowed_statuses: tuple[str, ...] = EXECUTABLE_RUN_STATUSES,
) -> LockedRun:
    """锁定 Run 行并校验归属、owner、generation、状态与租约。

    The account gate is acquired before the Run row so a committed disable
    serializes ahead of any new execution-side write.
    """
    await lock_active_user_for_execution(session, user_id)
    row = (
        await session.execute(
            select(ExecutionRun, Task.user_id)
            .join(Task, Task.id == ExecutionRun.task_id)
            .where(ExecutionRun.id == run_id)
            .with_for_update(of=ExecutionRun)
        )
    ).one_or_none()
    if row is None:
        raise NotFoundError("Execution run not found")
    run: ExecutionRun = row[0]
    task_user_id: uuid.UUID = row[1]
    if run.task_id != task_id or task_user_id != user_id:
        raise NotFoundError("Execution run not found")
    if run.execution_owner != fence.owner or run.lease_generation != fence.generation:
        raise LeaseLostError("Lease fence no longer valid")
    if run.status not in allowed_statuses:
        raise LeaseLostError(f"Execution run is not executable: {run.status}")

    db_now = await _db_now(session)
    if run.lease_expires_at is None or run.lease_expires_at <= db_now:
        raise LeaseLostError("Execution lease has expired")
    return LockedRun(run=run, db_now=db_now)


async def check_run_active(
    session: AsyncSession,
    *,
    run_id: uuid.UUID,
    task_id: uuid.UUID,
    user_id: uuid.UUID,
    fence: LeaseFence,
) -> None:
    await lock_run_fenced(
        session,
        run_id=run_id,
        task_id=task_id,
        user_id=user_id,
        fence=fence,
    )
