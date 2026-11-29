"""审批只读查询：用户隔离与最小披露投影。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError, ValidationAppError
from app.models.approval import Approval
from app.models.task import Task
from app.models.tool_call import ToolCall
from app.services.public_view import public_approval_request_data

APPROVAL_STATUSES = frozenset({"pending", "approved", "rejected", "expired"})


@dataclass(frozen=True)
class ApprovalView:
    approval: Approval
    request_data: dict[str, object]


class ApprovalQueryService:
    def __init__(self, session: AsyncSession, user_id: uuid.UUID) -> None:
        self.session = session
        self.user_id = user_id

    async def get(self, approval_id: uuid.UUID) -> ApprovalView:
        approval = (
            await self.session.execute(
                select(Approval)
                .join(Task, Task.id == Approval.task_id)
                .where(
                    Approval.id == approval_id,
                    Approval.user_id == self.user_id,
                    Task.user_id == self.user_id,
                    Task.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if approval is None:
            raise NotFoundError("Approval not found")
        views = await self._views([approval])
        return views[0]

    async def list_page(
        self, *, status: str, page: int, page_size: int
    ) -> tuple[list[ApprovalView], int]:
        if status not in APPROVAL_STATUSES:
            raise ValidationAppError(f"Invalid approval status: {status}")
        conditions = [
            Approval.user_id == self.user_id,
            Task.user_id == self.user_id,
            Task.deleted_at.is_(None),
            Approval.status == status,
        ]
        total = int(
            (
                await self.session.execute(
                    select(func.count())
                    .select_from(Approval)
                    .join(Task, Task.id == Approval.task_id)
                    .where(*conditions)
                )
            ).scalar_one()
        )
        rows = (
            await self.session.execute(
                select(Approval)
                .join(Task, Task.id == Approval.task_id)
                .where(*conditions)
                .order_by(Approval.created_at.desc(), Approval.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).scalars()
        approvals = list(rows.all())
        return await self._views(approvals), total

    async def _views(self, approvals: list[Approval]) -> list[ApprovalView]:
        if not approvals:
            return []
        call_ids = {approval.tool_call_id for approval in approvals if approval.tool_call_id}
        calls: dict[uuid.UUID, ToolCall] = {}
        if call_ids:
            call_rows = (
                await self.session.execute(select(ToolCall).where(ToolCall.id.in_(call_ids)))
            ).scalars()
            calls = {call.id: call for call in call_rows.all()}

        views: list[ApprovalView] = []
        for approval in approvals:
            call = calls.get(approval.tool_call_id) if approval.tool_call_id else None
            stored = approval.request_data if isinstance(approval.request_data, dict) else {}
            tool_name = call.tool_name if call is not None else stored.get("tool_name")
            logical_call_id = (
                call.logical_call_id if call is not None else stored.get("logical_call_id")
            )
            request_data = public_approval_request_data(
                tool_name=tool_name if isinstance(tool_name, str) else None,
                logical_call_id=(logical_call_id if isinstance(logical_call_id, str) else None),
                risk_level=approval.risk_level,
                input_params=call.input_params if call is not None else None,
            )
            views.append(ApprovalView(approval=approval, request_data=request_data))
        return views


__all__ = ["APPROVAL_STATUSES", "ApprovalQueryService", "ApprovalView"]
