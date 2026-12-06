"""Startup/periodic recovery scan (Batch 03-D).

Recovery never steals a valid lease, never resets budgets or deadlines and never
writes FAILED merely because a process restarted. It only acts on:

- pending Run whose Task is terminal/cancelled/deleted (orphan reconciliation);
- pending/running Run with no owner or an expired lease (lease takeover);
- waiting_approval Run whose approval is decided/expired (or inconsistent).

After a takeover, ``ExecutionManager.start`` transitions the Run to running and
the existing handler resumes from the checkpoint. A final checkpoint is only
supplemented with the graph-external terminal commit; nodes/tools are not
re-executed because the graph has no remaining next node.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, Protocol

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.scheduling import FairScheduler, claim_fair_pending
from app.core.config import Settings
from app.models.approval import Approval
from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.models.user import User
from app.repositories.execution_run import (
    MAX_PENDING_CANDIDATE_USERS,
    ClaimedRun,
    ExecutionRunRepository,
)
from app.repositories.task_event import TaskEventRepository
from app.services.account_lifecycle_jobs import AccountLifecycleJobService
from app.services.approval import ApprovalService

logger = logging.getLogger(__name__)

ACTIVE_TASK_STATUSES = ("pending", "running", "waiting_approval")


class RecoveryAdmission(Protocol):
    """Local execution capacity + start primitive shared with the Dispatcher.

    A slot is process-local capacity only; database ownership is acquired
    strictly after a slot has been obtained. ``start`` assumes the caller still
    owns one slot and must not release it; on False the caller releases exactly
    once. On True the Manager's task-done callback owns the release.
    """

    async def try_acquire_execution_slot(self) -> bool: ...

    def release_execution_slot(self) -> None: ...

    async def start_with_slot(self, claimed: ClaimedRun, resume: dict[str, Any] | None) -> bool: ...


class RecoveryService:
    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        instance_id: str,
        approvals: ApprovalService,
        admission: RecoveryAdmission,
        account_jobs: AccountLifecycleJobService | None = None,
        scheduler: FairScheduler | None = None,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._instance_id = instance_id
        self._approvals = approvals
        self._admission = admission
        self._account_jobs = account_jobs
        self._scheduler = scheduler or FairScheduler()
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def attach_scheduler(self, scheduler: FairScheduler) -> None:
        """Share the Dispatcher's process-local rotation for pending claims."""
        if self._task is not None:
            raise RuntimeError("cannot replace the scheduler after Recovery started")
        self._scheduler = scheduler

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._loop(), name="tf-recovery")

    async def stop(self) -> None:
        task, self._task = self._task, None
        self._stop.set()
        if task is not None and not task.done():
            task.cancel()
        if task is not None:
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _loop(self) -> None:
        interval = self._settings.recovery_scan_interval_seconds
        while not self._stop.is_set():
            try:
                await self.scan_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 单次扫描失败不得终止恢复循环
                logger.exception("recovery_scan_failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
            except TimeoutError:
                continue

    async def scan_once(self) -> None:
        if self._stop.is_set():
            return
        # Cancellation jobs run before lease takeover so a disabled account's
        # active work reaches terminal state instead of being re-leased.
        if self._account_jobs is not None:
            try:
                await self._account_jobs.run(
                    apply=True,
                    max_jobs=self._settings.account_job_max_jobs_per_run,
                )
            except Exception:  # noqa: BLE001 - recovery must keep scanning
                logger.exception("account_job_scan_failed")
        await self._approvals.expire_due()
        # Pure database reconciliation never starts a handler and therefore does
        # not consume an execution slot. It must not change execution ownership.
        await self._reconcile_orphan_pending()
        await self._recover_leased_candidates()
        await self._recover_pending()

    async def _reconcile_orphan_pending(self) -> None:
        async with self._session_factory() as session:
            rows = list(
                (
                    await session.execute(
                        select(ExecutionRun.id)
                        .join(Task, Task.id == ExecutionRun.task_id)
                        .where(
                            ExecutionRun.status == "pending",
                            or_(
                                Task.deleted_at.is_not(None),
                                Task.status.not_in(ACTIVE_TASK_STATUSES),
                            ),
                        )
                        .order_by(ExecutionRun.created_at.asc(), ExecutionRun.id.asc())
                        .limit(20)
                    )
                )
                .scalars()
                .all()
            )
            await session.rollback()
        for run_id in rows:
            await self._reconcile_orphan(run_id)

    async def _reconcile_orphan(self, run_id: uuid.UUID) -> None:
        async with self._session_factory() as session:
            run = (
                await session.execute(
                    select(ExecutionRun).where(ExecutionRun.id == run_id).with_for_update()
                )
            ).scalar_one_or_none()
            if run is None or run.status != "pending":
                await session.rollback()
                return
            task = await session.get(Task, run.task_id)
            if task is None:
                await session.rollback()
                return
            if task.deleted_at is None and task.status in ACTIVE_TASK_STATUSES:
                await session.rollback()
                return
            db_now = (await session.execute(select(func.clock_timestamp()))).scalar_one()
            run.status = "cancelled" if task.status == "cancelled" else "failed"
            run.completed_at = db_now
            run.updated_at = db_now
            run.version += 1
            run.execution_owner = None
            run.lease_expires_at = None
            run.error_message = (
                "task cancelled before execution"
                if run.status == "cancelled"
                else "task reached a terminal state before execution"
            )
            await TaskEventRepository(session).append_run_event(
                run_id=run.id,
                event_type=("run_cancelled" if run.status == "cancelled" else "run_failed"),
                event_source="system",
                event_data={
                    "reason": "orphan_pending_run",
                    "task_status": task.status,
                    "task_deleted": task.deleted_at is not None,
                },
                allow_terminal=True,
            )
            await session.commit()

    def _actionable_leased_candidates(self) -> Any:
        """Candidates that may need a handler, without pending approval waits.

        Rows waiting for an unexpired pending approval are excluded in SQL so a
        long approval queue cannot starve later running/decided candidates by
        occupying the fixed scan limit.
        """
        pending_approval = (
            select(Approval.id)
            .where(
                Approval.run_id == ExecutionRun.id,
                Approval.approval_type == "tool",
                Approval.status == "pending",
                Approval.expires_at > func.clock_timestamp(),
            )
            .exists()
        )
        return (
            select(
                ExecutionRun.id,
                ExecutionRun.task_id,
                Task.user_id,
                ExecutionRun.status,
            )
            .join(Task, Task.id == ExecutionRun.task_id)
            .join(User, User.id == Task.user_id)
            .where(
                User.status != "disabled",
                User.deleted_at.is_(None),
                or_(
                    ExecutionRun.status == "running",
                    and_(
                        ExecutionRun.status == "waiting_approval",
                        ~pending_approval,
                    ),
                ),
                Task.status.in_(ACTIVE_TASK_STATUSES),
                Task.deleted_at.is_(None),
                or_(
                    ExecutionRun.execution_owner.is_(None),
                    ExecutionRun.lease_expires_at.is_(None),
                    ExecutionRun.lease_expires_at <= func.clock_timestamp(),
                ),
            )
            .order_by(ExecutionRun.created_at.asc(), ExecutionRun.id.asc())
            .limit(20)
        )

    async def _recover_leased_candidates(self) -> None:
        async with self._session_factory() as session:
            rows = list((await session.execute(self._actionable_leased_candidates())).all())
            await session.rollback()

        for run_id, task_id, user_id, status in rows:
            resume: dict[str, Any] | None = None
            if status == "waiting_approval":
                decision = await self._waiting_decision(run_id, user_id)
                if not isinstance(decision, dict):
                    if decision == "inconsistent":
                        await self._fail_inconsistent(run_id, "waiting_approval_without_approval")
                    continue
                resume = decision

            # Slot first: a scan without local execution capacity must not touch
            # execution_owner, lease_generation or lease_expires_at.
            if not await self._admission.try_acquire_execution_slot():
                return
            accepted = False
            try:
                claimed = await self._takeover(run_id, task_id, user_id)
                if claimed is not None:
                    accepted = await self._admission.start_with_slot(claimed, resume)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 恢复失败留待下次租约
                logger.exception(
                    "recovery_takeover_failed",
                    extra={"extra_fields": {"run_id": str(run_id)}},
                )
            finally:
                if not accepted:
                    self._admission.release_execution_slot()

    async def _recover_pending(self) -> None:
        """Use the Dispatcher's atomic admission/claim for pending Runs."""
        while True:
            if not await self._admission.try_acquire_execution_slot():
                return
            accepted = False
            try:
                claimed = await self._claim_pending()
                if claimed is None:
                    return
                accepted = await self._admission.start_with_slot(claimed, None)
                if not accepted:
                    # Manager failed to start; pending claim keeps its lease per
                    # the 03-A claim-to-handler crash window.
                    return
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 恢复失败留待下次扫描
                logger.exception("recovery_pending_claim_failed")
                return
            finally:
                if not accepted:
                    self._admission.release_execution_slot()

    async def _claim_pending(self) -> ClaimedRun | None:
        # Same fair selector and final PostgreSQL re-check as the Dispatcher;
        # Recovery must not bypass rotation with a separate FIFO claim.
        return await claim_fair_pending(
            session_factory=self._session_factory,
            scheduler=self._scheduler,
            owner=self._instance_id,
            ttl_seconds=self._settings.lease_ttl_seconds,
            max_user_concurrent=self._settings.max_user_concurrent,
            candidate_limit=max(
                MAX_PENDING_CANDIDATE_USERS,
                self._settings.max_global_pending_tasks
                + self._settings.max_concurrent_tasks
                + self._settings.max_user_concurrent,
            ),
        )

    async def _takeover(
        self,
        run_id: uuid.UUID,
        task_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> ClaimedRun | None:
        """Acquire a specific expired/no-owner running/waiting Run.

        The caller already owns a local slot. User-level admission is not
        re-applied here because these Runs are already active; pending Runs use
        ``claim_next_pending`` under the user row lock.
        """
        async with self._session_factory() as session:
            fence = await ExecutionRunRepository(session).acquire_lease(
                run_id,
                owner=self._instance_id,
                ttl_seconds=self._settings.lease_ttl_seconds,
            )
            if fence is None:
                await session.rollback()
                return None
            await session.commit()
        return ClaimedRun(
            run_id=run_id,
            task_id=task_id,
            user_id=user_id,
            fence=fence,
        )

    async def _waiting_decision(
        self, run_id: uuid.UUID, user_id: uuid.UUID
    ) -> dict[str, Any] | str:
        async with self._session_factory() as session:
            approval = (
                await session.execute(
                    select(Approval)
                    .where(Approval.run_id == run_id, Approval.approval_type == "tool")
                    .order_by(Approval.created_at.desc(), Approval.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            db_now = (await session.execute(select(func.clock_timestamp()))).scalar_one()
            if approval is None:
                await session.rollback()
                return "inconsistent"
            snapshot = {
                "approval_id": str(approval.id),
                "tool_call_id": (str(approval.tool_call_id) if approval.tool_call_id else None),
                "status": approval.status,
            }
            status = approval.status
            expires_at = approval.expires_at
            await session.rollback()
        if status == "pending":
            if expires_at <= db_now:
                return {
                    "approval_id": snapshot["approval_id"],
                    "status": "expired",
                }
            return "skip"
        return snapshot

    async def _fail_inconsistent(self, run_id: uuid.UUID, reason: str) -> None:
        async with self._session_factory() as session:
            seed = (
                await session.execute(select(ExecutionRun.task_id).where(ExecutionRun.id == run_id))
            ).scalar_one_or_none()
            if seed is None:
                await session.rollback()
                return
            task = (
                await session.execute(select(Task).where(Task.id == seed).with_for_update())
            ).scalar_one_or_none()
            if task is None:
                await session.rollback()
                return
            run = (
                await session.execute(
                    select(ExecutionRun).where(ExecutionRun.id == run_id).with_for_update()
                )
            ).scalar_one_or_none()
            if run is None or run.status != "waiting_approval":
                await session.rollback()
                return
            db_now = (await session.execute(select(func.clock_timestamp()))).scalar_one()
            run.status = "failed"
            run.completed_at = db_now
            run.updated_at = db_now
            run.version += 1
            run.error_message = reason
            run.execution_owner = None
            run.lease_expires_at = None
            if task.status in ACTIVE_TASK_STATUSES:
                task.status = "failed"
                task.failure_reason = reason
                task.completed_at = db_now
                task.updated_at = db_now
                task.version += 1
            await TaskEventRepository(session).append_run_event(
                run_id=run.id,
                event_type="run_failed",
                event_source="system",
                event_data={"reason": reason},
                allow_terminal=True,
            )
            await session.commit()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()


__all__ = ["RecoveryService"]
