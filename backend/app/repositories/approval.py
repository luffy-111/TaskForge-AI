"""审批持久化访问（查询、创建与决策由 Service 层约束）。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.approval import Approval


class ApprovalRepository:
    def __init__(self, session: AsyncSession, user_id: uuid.UUID | None = None) -> None:
        self.session = session
        self.user_id = user_id

    async def create(
        self,
        *,
        task_id: uuid.UUID,
        run_id: uuid.UUID,
        user_id: uuid.UUID,
        approval_type: str,
        title: str,
        risk_level: str,
        request_hash: str,
        expires_at: datetime,
        tool_call_id: uuid.UUID | None = None,
        description: str | None = None,
        request_data: dict[str, object] | None = None,
        status: str = "pending",
        created_at: datetime | None = None,
    ) -> Approval:
        approval = Approval(
            task_id=task_id,
            run_id=run_id,
            user_id=user_id,
            tool_call_id=tool_call_id,
            approval_type=approval_type,
            title=title,
            description=description,
            risk_level=risk_level,
            request_data=request_data,
            request_hash=request_hash,
            status=status,
            expires_at=expires_at,
            **({"created_at": created_at, "updated_at": created_at} if created_at else {}),
        )
        self.session.add(approval)
        await self.session.flush()
        return approval

    async def get_for_tool_call(
        self,
        *,
        run_id: uuid.UUID,
        tool_call_id: uuid.UUID,
        approval_type: str = "tool",
        for_update: bool = False,
    ) -> Approval | None:
        stmt = select(Approval).where(
            Approval.run_id == run_id,
            Approval.tool_call_id == tool_call_id,
            Approval.approval_type == approval_type,
        )
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def latest_for_run(
        self, run_id: uuid.UUID, *, approval_type: str = "tool"
    ) -> Approval | None:
        result = await self.session.execute(
            select(Approval)
            .where(Approval.run_id == run_id, Approval.approval_type == approval_type)
            .order_by(Approval.created_at.desc(), Approval.id.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def get_by_id(self, approval_id: uuid.UUID) -> Approval | None:
        stmt = select(Approval).where(Approval.id == approval_id)
        if self.user_id is not None:
            stmt = stmt.where(Approval.user_id == self.user_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_pending(self, *, limit: int = 100) -> list[Approval]:
        stmt = select(Approval).where(Approval.status == "pending")
        if self.user_id is not None:
            stmt = stmt.where(Approval.user_id == self.user_id)
        result = await self.session.execute(stmt.order_by(Approval.created_at.asc()).limit(limit))
        return list(result.scalars().all())
