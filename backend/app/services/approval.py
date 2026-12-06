"""Persistent approval state machine (Batch 03-D, no public HTTP API).

Approvals bind one exact ``(run_id, tool_call_id, approval_type)`` and the
request hash persisted on the tool call. The execution side may only create the
row while it owns the lease; the user control plane may decide it without an
execution lease. A decision never executes a tool and never resumes a graph by
itself: RecoveryService re-acquires the lease and resumes from the checkpoint.

Lock order is always Task -> Run -> ToolCall -> Approval for both approval
creation and user decisions. Cancellation uses the same order, which prevents
approval/cancel/finalization deadlocks.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.plan_store import PlanIdentity
from app.core.exceptions import InvalidStateError, NotFoundError
from app.core.execution_errors import DeadlineExceededError
from app.models.approval import Approval
from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.models.tool_call import ToolCall as ToolCallModel
from app.repositories.approval import ApprovalRepository
from app.repositories.task_event import TaskEventRepository
from app.services.execution_authorization import lock_active_user_for_execution

APPROVAL_TYPE_TOOL = "tool"
MAX_TITLE_CHARS = 200
MAX_DESCRIPTION_CHARS = 2000
MAX_REASON_CHARS = 2000

ApprovalDecision = Literal["approved", "rejected"]


@dataclass(frozen=True)
class ApprovalSnapshot:
    id: uuid.UUID
    task_id: uuid.UUID
    run_id: uuid.UUID
    user_id: uuid.UUID
    tool_call_id: uuid.UUID | None
    approval_type: str
    status: str
    request_hash: str
    expires_at: datetime
    decided_at: datetime | None
    decision_reason: str | None
    version: int


def approval_snapshot(approval: Approval) -> ApprovalSnapshot:
    return ApprovalSnapshot(
        id=approval.id,
        task_id=approval.task_id,
        run_id=approval.run_id,
        user_id=approval.user_id,
        tool_call_id=approval.tool_call_id,
        approval_type=approval.approval_type,
        status=approval.status,
        request_hash=approval.request_hash,
        expires_at=approval.expires_at,
        decided_at=approval.decided_at,
        decision_reason=approval.decision_reason,
        version=approval.version,
    )


class ApprovalService:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        approval_ttl_seconds: int = 1800,
    ) -> None:
        if approval_ttl_seconds <= 0:
            raise ValueError("approval_ttl_seconds must be > 0")
        self._session_factory = session_factory
        self._ttl_seconds = approval_ttl_seconds

    async def ensure_pending(
        self,
        identity: PlanIdentity,
        *,
        tool_call_id: uuid.UUID,
        request_hash: str,
        tool_name: str,
        risk_level: str,
        title: str,
        description: str | None,
        step_logical_id: str,
        deadline_at: datetime | None = None,
    ) -> ApprovalSnapshot:
        """Idempotently create the pending approval for one prepared tool call.

        When a row already exists this method only re-validates identity and
        binding; it never overwrites a decision and never moves a decided
        approval back to pending.
        """
        for _ in range(2):
            try:
                return await self._ensure_pending_once(
                    identity,
                    tool_call_id=tool_call_id,
                    request_hash=request_hash,
                    tool_name=tool_name,
                    risk_level=risk_level,
                    title=title,
                    description=description,
                    step_logical_id=step_logical_id,
                    deadline_at=deadline_at,
                )
            except IntegrityError:
                # A concurrent creator won the unique (run, tool_call, type)
                # race. Re-read the committed row and validate it.
                continue
        raise InvalidStateError("approval creation conflicted with another transaction")

    async def _ensure_pending_once(
        self,
        identity: PlanIdentity,
        *,
        tool_call_id: uuid.UUID,
        request_hash: str,
        tool_name: str,
        risk_level: str,
        title: str,
        description: str | None,
        step_logical_id: str,
        deadline_at: datetime | None,
    ) -> ApprovalSnapshot:
        async with self._session_factory() as session:
            await lock_active_user_for_execution(session, identity.user_id)
            task = (
                await session.execute(
                    select(Task)
                    .where(
                        Task.id == identity.task_id,
                        Task.user_id == identity.user_id,
                        Task.deleted_at.is_(None),
                    )
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if task is None:
                raise NotFoundError("Task not found for approval")
            run = (
                await session.execute(
                    select(ExecutionRun)
                    .where(
                        ExecutionRun.id == identity.run_id,
                        ExecutionRun.task_id == identity.task_id,
                    )
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if run is None:
                raise NotFoundError("Execution run not found for approval")
            db_now = (await session.execute(select(func.clock_timestamp()))).scalar_one()
            if (
                run.execution_owner != identity.fence.owner
                or run.lease_generation != identity.fence.generation
                or run.lease_expires_at is None
                or run.lease_expires_at <= db_now
                or run.status not in ("running", "waiting_approval")
            ):
                raise InvalidStateError("approval gate requires the current execution lease")
            if task.status not in ("pending", "running", "waiting_approval"):
                raise InvalidStateError("Task is not executable for approval")

            call = (
                await session.execute(
                    select(ToolCallModel).where(ToolCallModel.id == tool_call_id).with_for_update()
                )
            ).scalar_one_or_none()
            if call is None or call.run_id != identity.run_id:
                raise NotFoundError("Tool call not found for approval")
            if (
                call.request_hash != request_hash
                or call.logical_call_id != step_logical_id
                or call.tool_name != tool_name
                or not call.requires_approval
                or call.status != "pending"
            ):
                raise InvalidStateError("tool call no longer matches the approval request")

            repository = ApprovalRepository(session)
            existing = await repository.get_for_tool_call(
                run_id=identity.run_id,
                tool_call_id=tool_call_id,
                approval_type=APPROVAL_TYPE_TOOL,
                for_update=True,
            )
            created = existing is None
            if existing is None:
                if deadline_at is not None and deadline_at <= db_now:
                    raise DeadlineExceededError("execution deadline exceeded before approval")
                expires_at = db_now + timedelta(seconds=self._ttl_seconds)
                if deadline_at is not None and deadline_at < expires_at:
                    expires_at = deadline_at
                if expires_at <= db_now:
                    raise DeadlineExceededError("no approval window remains before deadline")
                approval = await repository.create(
                    task_id=identity.task_id,
                    run_id=identity.run_id,
                    user_id=identity.user_id,
                    tool_call_id=tool_call_id,
                    approval_type=APPROVAL_TYPE_TOOL,
                    title=title[:MAX_TITLE_CHARS],
                    description=(description or "")[:MAX_DESCRIPTION_CHARS] or None,
                    risk_level=risk_level,
                    request_hash=request_hash,
                    status="pending",
                    expires_at=expires_at,
                    request_data={
                        "tool_name": tool_name,
                        "logical_call_id": step_logical_id[:100],
                        "request_hash": request_hash,
                        "risk_level": risk_level,
                    },
                    created_at=db_now,
                )
            else:
                approval = existing
                if (
                    approval.request_hash != request_hash
                    or approval.task_id != identity.task_id
                    or approval.user_id != identity.user_id
                ):
                    raise InvalidStateError("persisted approval identity does not match")

            if approval.status == "pending":
                changed = False
                if run.status != "waiting_approval":
                    run.status = "waiting_approval"
                    run.version += 1
                    run.updated_at = db_now
                    changed = True
                if task.status != "waiting_approval":
                    task.status = "waiting_approval"
                    task.version += 1
                    task.updated_at = db_now
                    changed = True
                if created:
                    await TaskEventRepository(session).append_run_event(
                        run_id=identity.run_id,
                        event_type="approval_requested",
                        event_source="agent",
                        event_data={
                            "approval_id": str(approval.id),
                            "tool_call_id": str(tool_call_id),
                            "tool_name": tool_name,
                            "approval_type": APPROVAL_TYPE_TOOL,
                            "risk_level": risk_level,
                            "expires_at": approval.expires_at.isoformat(),
                        },
                        fence=identity.fence,
                    )
                elif changed:
                    # Repair an approval row whose waiting transition committed
                    # separately (legacy data only); no duplicate event.
                    pass
            snapshot = approval_snapshot(approval)
            await session.commit()
            return snapshot

    async def get(
        self,
        approval_id: uuid.UUID,
        *,
        user_id: uuid.UUID | None = None,
    ) -> ApprovalSnapshot | None:
        async with self._session_factory() as session:
            approval = await ApprovalRepository(session, user_id).get_by_id(approval_id)
            if approval is None:
                return None
            snapshot = approval_snapshot(approval)
            await session.rollback()
            return snapshot

    async def get_for_tool_call(
        self,
        *,
        run_id: uuid.UUID,
        tool_call_id: uuid.UUID,
        user_id: uuid.UUID | None = None,
    ) -> ApprovalSnapshot | None:
        async with self._session_factory() as session:
            approval = await ApprovalRepository(session, user_id).get_for_tool_call(
                run_id=run_id,
                tool_call_id=tool_call_id,
                approval_type=APPROVAL_TYPE_TOOL,
            )
            if approval is None:
                return None
            snapshot = approval_snapshot(approval)
            await session.rollback()
            return snapshot

    async def latest_for_run(
        self, run_id: uuid.UUID, *, user_id: uuid.UUID | None = None
    ) -> ApprovalSnapshot | None:
        async with self._session_factory() as session:
            approval = await ApprovalRepository(session, user_id).latest_for_run(run_id)
            if approval is None:
                return None
            snapshot = approval_snapshot(approval)
            await session.rollback()
            return snapshot

    async def decide(
        self,
        approval_id: uuid.UUID,
        *,
        user_id: uuid.UUID,
        decision: ApprovalDecision,
        reason: str | None = None,
    ) -> ApprovalSnapshot:
        if decision not in ("approved", "rejected"):
            raise ValueError("invalid approval decision")
        async with self._session_factory() as session:
            approval = await ApprovalRepository(session, user_id).get_by_id(approval_id)
            if approval is None:
                raise NotFoundError("Approval not found")
            # A decision is execution permission, not just a stored flag: a
            # committed disable must serialize ahead of it (User -> Task ->
            # Run, matching the execution-side gate). Ownership is checked
            # first so an unrelated user still receives NotFound.
            await lock_active_user_for_execution(session, user_id)
            task = (
                await session.execute(
                    select(Task)
                    .where(
                        Task.id == approval.task_id,
                        Task.user_id == user_id,
                        Task.deleted_at.is_(None),
                    )
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if task is None:
                raise NotFoundError("Approval not found")
            run = (
                await session.execute(
                    select(ExecutionRun)
                    .where(
                        ExecutionRun.id == approval.run_id,
                        ExecutionRun.task_id == approval.task_id,
                    )
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if run is None:
                raise NotFoundError("Approval not found")

            # 锁顺序保持 Task -> Run -> ToolCall -> Approval；
            # 工具调用行锁在决策前重新校验 request_hash。
            tool_call: ToolCallModel | None = None
            if approval.tool_call_id is not None:
                tool_call = (
                    await session.execute(
                        select(ToolCallModel)
                        .where(
                            ToolCallModel.id == approval.tool_call_id,
                            ToolCallModel.run_id == approval.run_id,
                        )
                        .with_for_update()
                    )
                ).scalar_one_or_none()
                if tool_call is None or tool_call.request_hash != approval.request_hash:
                    raise InvalidStateError("Approval no longer matches the tool call")

            locked = (
                await session.execute(
                    select(Approval)
                    .where(
                        Approval.id == approval_id,
                        Approval.user_id == user_id,
                        Approval.run_id == run.id,
                        Approval.task_id == task.id,
                    )
                    .with_for_update()
                    # 初始读取可能命中并发决策前的快照；拿到行锁后必须
                    # 用数据库当前值覆盖 identity map，否则会重复决策。
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            if locked is None:
                raise NotFoundError("Approval not found")
            db_now = (await session.execute(select(func.clock_timestamp()))).scalar_one()

            if locked.status != "pending":
                if locked.status == decision:
                    snapshot = approval_snapshot(locked)
                    await session.rollback()
                    return snapshot
                raise InvalidStateError("Approval has already been decided")

            active_statuses = ("pending", "running", "waiting_approval")
            if task.status not in active_statuses or run.status not in active_statuses:
                raise InvalidStateError("Task or Run is no longer active")
            if decision == "approved" and (tool_call is None or tool_call.status != "pending"):
                raise InvalidStateError("Tool call is no longer pending approval")

            if locked.expires_at <= db_now:
                locked.status = "expired"
                locked.decision_reason = "expired"
                locked.decided_at = db_now
                locked.version += 1
                locked.updated_at = db_now
                await TaskEventRepository(session).append_run_event(
                    run_id=locked.run_id,
                    event_type="approval_rejected",
                    event_source="system",
                    event_data={
                        "approval_id": str(locked.id),
                        "tool_call_id": (str(locked.tool_call_id) if locked.tool_call_id else None),
                        "status": "expired",
                        "reason": "expired",
                    },
                    allow_terminal=True,
                )
                snapshot = approval_snapshot(locked)
                await session.commit()
                return snapshot

            locked.status = decision
            locked.decision_reason = (reason or "")[:MAX_REASON_CHARS] or None
            locked.decided_at = db_now
            locked.version += 1
            locked.updated_at = db_now
            await TaskEventRepository(session).append_run_event(
                run_id=locked.run_id,
                event_type=("approval_approved" if decision == "approved" else "approval_rejected"),
                event_source="user",
                event_data={
                    "approval_id": str(locked.id),
                    "tool_call_id": str(locked.tool_call_id) if locked.tool_call_id else None,
                    "status": decision,
                    "reason": locked.decision_reason,
                },
                allow_terminal=True,
            )
            snapshot = approval_snapshot(locked)
            await session.commit()
            return snapshot

    async def expire_due(self, *, limit: int = 100) -> list[ApprovalSnapshot]:
        """Expire pending approvals whose TTL has elapsed.

        Rows are selected without a lock first, then each one is locked in
        Run -> Approval order so that a concurrent cancellation (Task -> Run ->
        Approval) cannot deadlock with expiry.
        """
        async with self._session_factory() as session:
            ids = list(
                (
                    await session.execute(
                        select(Approval.id)
                        .where(
                            Approval.status == "pending",
                            Approval.expires_at <= func.clock_timestamp(),
                        )
                        .order_by(Approval.expires_at.asc())
                        .limit(max(1, limit))
                    )
                )
                .scalars()
                .all()
            )
            await session.rollback()

        expired: list[ApprovalSnapshot] = []
        for approval_id in ids:
            async with self._session_factory() as session:
                seed = (
                    await session.execute(select(Approval.run_id).where(Approval.id == approval_id))
                ).scalar_one_or_none()
                if seed is None:
                    continue
                run = (
                    await session.execute(
                        select(ExecutionRun).where(ExecutionRun.id == seed).with_for_update()
                    )
                ).scalar_one_or_none()
                if run is None:
                    continue
                approval = (
                    await session.execute(
                        select(Approval)
                        .where(Approval.id == approval_id, Approval.status == "pending")
                        .with_for_update()
                    )
                ).scalar_one_or_none()
                if approval is None:
                    await session.rollback()
                    continue
                db_now = (await session.execute(select(func.clock_timestamp()))).scalar_one()
                if approval.expires_at > db_now:
                    await session.rollback()
                    continue
                approval.status = "expired"
                approval.decision_reason = "expired"
                approval.decided_at = db_now
                approval.version += 1
                approval.updated_at = db_now
                await TaskEventRepository(session).append_run_event(
                    run_id=approval.run_id,
                    event_type="approval_rejected",
                    event_source="system",
                    event_data={
                        "approval_id": str(approval.id),
                        "tool_call_id": (
                            str(approval.tool_call_id) if approval.tool_call_id else None
                        ),
                        "status": "expired",
                        "reason": "expired",
                    },
                    allow_terminal=True,
                )
                expired.append(approval_snapshot(approval))
                await session.commit()
        return expired
