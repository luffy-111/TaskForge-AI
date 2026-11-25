"""工具结果持久化基础：每次物理尝试独立一行。"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.tool_result import ToolResult


class ToolResultRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        *,
        tool_call_id: uuid.UUID,
        attempt_number: int,
        outcome: str,
        output_data: dict[str, object] | None = None,
        error_type: str | None = None,
        error_message: str | None = None,
        execution_time_ms: int | None = None,
        raw_response: dict[str, object] | None = None,
    ) -> ToolResult:
        result = ToolResult(
            tool_call_id=tool_call_id,
            attempt_number=attempt_number,
            outcome=outcome,
            output_data=output_data,
            error_type=error_type,
            error_message=error_message,
            execution_time_ms=execution_time_ms,
            raw_response=raw_response,
        )
        self.session.add(result)
        await self.session.flush()
        return result

    async def list_for_call(self, tool_call_id: uuid.UUID) -> list[ToolResult]:
        result = await self.session.execute(
            select(ToolResult)
            .where(ToolResult.tool_call_id == tool_call_id)
            .order_by(ToolResult.attempt_number.asc())
        )
        return list(result.scalars().all())

    async def get_latest(self, tool_call_id: uuid.UUID) -> ToolResult | None:
        result = await self.session.execute(
            select(ToolResult)
            .where(ToolResult.tool_call_id == tool_call_id)
            .order_by(ToolResult.attempt_number.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()
