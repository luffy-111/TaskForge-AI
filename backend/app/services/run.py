"""Run/Task 状态同步服务（Batch 03-A）。

执行侧写入全部在短事务中完成，并校验数据库租约、owner 与 generation。
本模块不执行 Graph、工具或 LLM，也不处理取消/恢复的完整流程。
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from sqlalchemy import CursorResult, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.repositories.execution_run import ClaimedRun
from app.repositories.task_event import TaskEventRepository


async def _lock_run_state(session: AsyncSession, run_id: uuid.UUID) -> tuple[Any, Any]:
    """锁定 Run 行，并在获得锁之后采样数据库时间。"""
    row = (
        await session.execute(
            select(
                ExecutionRun.execution_owner,
                ExecutionRun.lease_generation,
                ExecutionRun.status,
                ExecutionRun.lease_expires_at,
            )
            .where(ExecutionRun.id == run_id)
            .with_for_update()
        )
    ).first()
    db_now = (await session.execute(select(func.clock_timestamp()))).scalar_one()
    return row, db_now


class RunStateService:
    """负责 Run/Task 的启动与成功/失败终态同步。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def start_run(self, claimed: ClaimedRun) -> bool:
        """pending -> running；Task 与 Run 在同一事务中更新。"""
        async with self._session_factory() as session:
            task_result = await session.execute(
                update(Task)
                .where(
                    Task.id == claimed.task_id,
                    Task.status == "pending",
                    Task.deleted_at.is_(None),
                )
                .values(
                    status="running",
                    started_at=func.clock_timestamp(),
                    updated_at=func.clock_timestamp(),
                    version=Task.version + 1,
                )
            )
            if not self._rowcount(task_result):
                await session.rollback()
                return False

            row, db_now = await _lock_run_state(session, claimed.run_id)
            if row is None:
                await session.rollback()
                return False
            owner, generation, run_status, expires_at = row
            if (
                owner != claimed.fence.owner
                or generation != claimed.fence.generation
                or run_status != "pending"
                or expires_at is None
                or expires_at <= db_now
            ):
                await session.rollback()
                return False

            run_result = await session.execute(
                update(ExecutionRun)
                .where(ExecutionRun.id == claimed.run_id)
                .values(
                    status="running",
                    started_at=db_now,
                    updated_at=db_now,
                    version=ExecutionRun.version + 1,
                )
            )
            if not self._rowcount(run_result):
                await session.rollback()
                return False

            await TaskEventRepository(session).append_run_event(
                run_id=claimed.run_id,
                event_type="run_started",
                event_source="runtime",
                event_data={"task_id": str(claimed.task_id)},
                fence=claimed.fence,
            )
            await session.commit()
            return True

    async def finish_run(
        self,
        claimed: ClaimedRun,
        *,
        status: Literal["completed", "failed"],
        final_answer: str | None = None,
        failure_reason: str | None = None,
    ) -> bool:
        """running -> completed/failed；图外 Runtime 在最后 checkpoint 后调用。"""
        if status not in {"completed", "failed"}:
            raise ValueError("finish_run only accepts completed or failed")

        async with self._session_factory() as session:
            task_values: dict[str, Any] = {
                "status": status,
                "completed_at": func.clock_timestamp(),
                "updated_at": func.clock_timestamp(),
                "version": Task.version + 1,
            }
            if status == "completed":
                task_values["final_answer"] = final_answer
            else:
                task_values["failure_reason"] = failure_reason

            task_result = await session.execute(
                update(Task)
                .where(
                    Task.id == claimed.task_id,
                    Task.status == "running",
                    Task.deleted_at.is_(None),
                )
                .values(**task_values)
            )
            if not self._rowcount(task_result):
                await session.rollback()
                return False

            row, db_now = await _lock_run_state(session, claimed.run_id)
            if row is None:
                await session.rollback()
                return False
            owner, generation, run_status, expires_at = row
            if (
                owner != claimed.fence.owner
                or generation != claimed.fence.generation
                or run_status != "running"
                or expires_at is None
                or expires_at <= db_now
            ):
                await session.rollback()
                return False

            run_values: dict[str, Any] = {
                "status": status,
                "completed_at": db_now,
                "updated_at": db_now,
                "version": ExecutionRun.version + 1,
            }
            if status == "failed":
                run_values["error_message"] = failure_reason
            run_result = await session.execute(
                update(ExecutionRun).where(ExecutionRun.id == claimed.run_id).values(**run_values)
            )
            if not self._rowcount(run_result):
                await session.rollback()
                return False

            await TaskEventRepository(session).append_run_event(
                run_id=claimed.run_id,
                event_type="run_completed" if status == "completed" else "run_failed",
                event_source="runtime",
                event_data={
                    "task_id": str(claimed.task_id),
                    "failure_reason": failure_reason,
                },
                fence=claimed.fence,
                allow_terminal=True,
            )
            await session.commit()
            return True

    async def release_claim(self, claimed: ClaimedRun) -> bool:
        """启动失败时释放尚未使用的租约；不改变 Run 状态。"""
        from app.repositories.execution_run import ExecutionRunRepository

        async with self._session_factory() as session:
            released = await ExecutionRunRepository(session).release_lease(
                claimed.run_id, claimed.fence
            )
            await session.commit()
            return released

    @staticmethod
    def _rowcount(result: Any) -> bool:
        return bool(result.rowcount) if isinstance(result, CursorResult) else False
