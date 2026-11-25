"""工具调用持久化基础（逻辑调用，不执行工具）。"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.models.tool_call import ToolCall


class ToolCallRepository:
    def __init__(self, session: AsyncSession, user_id: uuid.UUID | None = None) -> None:
        self.session = session
        self.user_id = user_id

    async def create(
        self,
        *,
        run_id: uuid.UUID,
        logical_call_id: str,
        tool_name: str,
        request_hash: str,
        input_params: dict[str, object],
        step_id: uuid.UUID | None = None,
        model_tool_call_id: str | None = None,
        tool_version: str | None = None,
        idempotency_key: str | None = None,
        cross_run_idempotency_key: str | None = None,
        status: str = "pending",
        retry_count: int = 0,
        max_retries: int = 3,
        retry_policy: dict[str, object] | None = None,
        timeout_seconds: int = 60,
        risk_level: str = "low",
        requires_approval: bool = False,
        supports_idempotency: bool = True,
        lease_generation: int = 0,
    ) -> ToolCall:
        call = ToolCall(
            run_id=run_id,
            step_id=step_id,
            logical_call_id=logical_call_id,
            model_tool_call_id=model_tool_call_id,
            tool_name=tool_name,
            tool_version=tool_version,
            request_hash=request_hash,
            idempotency_key=idempotency_key,
            cross_run_idempotency_key=cross_run_idempotency_key,
            input_params=input_params,
            status=status,
            retry_count=retry_count,
            max_retries=max_retries,
            retry_policy=retry_policy,
            timeout_seconds=timeout_seconds,
            risk_level=risk_level,
            requires_approval=requires_approval,
            supports_idempotency=supports_idempotency,
            lease_generation=lease_generation,
        )
        self.session.add(call)
        await self.session.flush()
        return call

    async def get_by_id(self, call_id: uuid.UUID) -> ToolCall | None:
        stmt = select(ToolCall).where(ToolCall.id == call_id)
        if self.user_id is not None:
            stmt = (
                stmt.join(ExecutionRun, ToolCall.run_id == ExecutionRun.id)
                .join(Task, ExecutionRun.task_id == Task.id)
                .where(Task.user_id == self.user_id)
            )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_idempotency_key(self, key: str) -> ToolCall | None:
        result = await self.session.execute(select(ToolCall).where(ToolCall.idempotency_key == key))
        return result.scalar_one_or_none()

    async def list_for_run(self, run_id: uuid.UUID) -> list[ToolCall]:
        stmt = select(ToolCall).where(ToolCall.run_id == run_id)
        if self.user_id is not None:
            stmt = (
                stmt.join(ExecutionRun, ToolCall.run_id == ExecutionRun.id)
                .join(Task, ExecutionRun.task_id == Task.id)
                .where(Task.user_id == self.user_id)
            )
        result = await self.session.execute(stmt.order_by(ToolCall.created_at.asc()))
        return list(result.scalars().all())
