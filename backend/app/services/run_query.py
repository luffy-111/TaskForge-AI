"""带强制用户归属校验的只读 Run 查询服务。

归属始终通过 Task.user_id 解析；execution_runs/steps/tools 没有 user_id 列，
因此裸 UUID 绝不是授权机制。任何方法都不获取租约、不续约、不修改执行状态。
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError
from app.models.execution_run import ExecutionRun
from app.models.execution_step import ExecutionStep
from app.models.task import Task
from app.models.tool_call import ToolCall
from app.models.tool_result import ToolResult


class RunQueryService:
    def __init__(self, session: AsyncSession, user_id: uuid.UUID) -> None:
        self.session = session
        self.user_id = user_id

    async def list_runs_for_task(
        self, *, task_id: uuid.UUID, page: int, page_size: int
    ) -> tuple[list[ExecutionRun], int]:
        await self._require_task(task_id)
        total = int(
            (
                await self.session.execute(
                    select(func.count())
                    .select_from(ExecutionRun)
                    .where(ExecutionRun.task_id == task_id)
                )
            ).scalar_one()
        )
        rows = (
            await self.session.execute(
                select(ExecutionRun)
                .where(ExecutionRun.task_id == task_id)
                # 稳定排序：run_number，再以 UUID 兜底。
                .order_by(ExecutionRun.run_number.asc(), ExecutionRun.id.asc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).scalars()
        return list(rows.all()), total

    async def get_run(self, run_id: uuid.UUID) -> ExecutionRun:
        run = (
            await self.session.execute(
                select(ExecutionRun)
                .join(Task, Task.id == ExecutionRun.task_id)
                .where(
                    ExecutionRun.id == run_id,
                    Task.user_id == self.user_id,
                    Task.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if run is None:
            raise NotFoundError("Execution run not found")
        return run

    async def list_steps(
        self,
        *,
        run_id: uuid.UUID,
        plan_version: int | None,
        page: int,
        page_size: int,
    ) -> tuple[list[ExecutionStep], int]:
        await self.get_run(run_id)
        conditions = [ExecutionStep.run_id == run_id]
        if plan_version is not None:
            conditions.append(ExecutionStep.plan_version == plan_version)
        total = int(
            (
                await self.session.execute(
                    select(func.count()).select_from(ExecutionStep).where(*conditions)
                )
            ).scalar_one()
        )
        rows = (
            await self.session.execute(
                select(ExecutionStep)
                .where(*conditions)
                .order_by(
                    ExecutionStep.plan_version.asc(),
                    ExecutionStep.step_index.asc(),
                    ExecutionStep.id.asc(),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).scalars()
        return list(rows.all()), total

    async def list_tool_calls(
        self, *, run_id: uuid.UUID, page: int, page_size: int
    ) -> tuple[list[ToolCall], int]:
        await self.get_run(run_id)
        total = int(
            (
                await self.session.execute(
                    select(func.count()).select_from(ToolCall).where(ToolCall.run_id == run_id)
                )
            ).scalar_one()
        )
        rows = (
            await self.session.execute(
                select(ToolCall)
                .where(ToolCall.run_id == run_id)
                .order_by(ToolCall.created_at.asc(), ToolCall.id.asc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).scalars()
        return list(rows.all()), total

    async def list_tool_results(
        self,
        *,
        run_id: uuid.UUID,
        tool_call_id: uuid.UUID | None,
        page: int,
        page_size: int,
    ) -> tuple[list[tuple[ToolResult, str]], int]:
        await self.get_run(run_id)
        conditions = [ToolCall.run_id == run_id]
        if tool_call_id is not None:
            await self._require_tool_call(run_id, tool_call_id)
            conditions.append(ToolCall.id == tool_call_id)
        total = int(
            (
                await self.session.execute(
                    select(func.count())
                    .select_from(ToolResult)
                    .join(ToolCall, ToolCall.id == ToolResult.tool_call_id)
                    .where(*conditions)
                )
            ).scalar_one()
        )
        rows = (
            await self.session.execute(
                select(ToolResult, ToolCall.tool_name)
                .join(ToolCall, ToolCall.id == ToolResult.tool_call_id)
                .where(*conditions)
                .order_by(
                    ToolCall.created_at.asc(),
                    ToolResult.tool_call_id.asc(),
                    ToolResult.attempt_number.asc(),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).all()
        return [(row[0], row[1]) for row in rows], total

    async def _require_task(self, task_id: uuid.UUID) -> Task:
        task = (
            await self.session.execute(
                select(Task).where(
                    Task.id == task_id,
                    Task.user_id == self.user_id,
                    Task.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if task is None:
            raise NotFoundError("Task not found")
        return task

    async def _require_tool_call(self, run_id: uuid.UUID, tool_call_id: uuid.UUID) -> ToolCall:
        call = (
            await self.session.execute(
                select(ToolCall).where(
                    ToolCall.id == tool_call_id,
                    ToolCall.run_id == run_id,
                )
            )
        ).scalar_one_or_none()
        if call is None:
            raise NotFoundError("Tool call not found")
        return call


__all__ = ["RunQueryService"]
