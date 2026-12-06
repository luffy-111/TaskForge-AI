"""Durable disabled-account cancellation job consumption (Phase 03-C C-C).

Both Recovery and the maintenance CLI use this service; cancellation itself is
the existing ``TaskService.cancel`` path, one short transaction per Task. Job
claims are fenced by ``(claimed_by, lease_generation)`` so a crashed or stale
worker cannot complete a job after another worker has taken it over.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.exceptions import InvalidStateError, NotFoundError
from app.models.account_lifecycle import AccountAuditEvent, AccountLifecycleJob
from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.models.user import User
from app.repositories.account_lifecycle import (
    UNFINISHED_JOB_STATUSES,
    AccountLifecycleRepository,
)
from app.repositories.user import UserRepository
from app.services.task import TaskService

CancelCallback = Callable[[uuid.UUID], object] | Callable[[uuid.UUID], Awaitable[object]]
ACTIVE_TASK_STATUSES = ("pending", "running", "waiting_approval")
CANCEL_REASON = "account_disabled"


@dataclass(frozen=True, slots=True)
class JobRunResult:
    job_id: uuid.UUID
    user_id: uuid.UUID
    outcome: str
    tasks_cancelled: int
    active_tasks_remaining: int
    active_runs_remaining: int
    error: str | None = None


@dataclass(slots=True)
class JobBatchStats:
    dry_run: bool
    jobs_due: int
    jobs_claimed: int = 0
    jobs_completed: int = 0
    jobs_requeued: int = 0
    jobs_failed: int = 0
    tasks_cancelled: int = 0
    results: list[JobRunResult] = field(default_factory=list)

    def as_payload(self) -> dict[str, object]:
        return {
            "dry_run": self.dry_run,
            "jobs_due": self.jobs_due,
            "jobs_claimed": self.jobs_claimed,
            "jobs_completed": self.jobs_completed,
            "jobs_requeued": self.jobs_requeued,
            "jobs_failed": self.jobs_failed,
            "tasks_cancelled": self.tasks_cancelled,
            "results": [
                {
                    "job_id": str(item.job_id),
                    "user_id": str(item.user_id),
                    "outcome": item.outcome,
                    "tasks_cancelled": item.tasks_cancelled,
                    "active_tasks_remaining": item.active_tasks_remaining,
                    "active_runs_remaining": item.active_runs_remaining,
                    "error": item.error,
                }
                for item in self.results
            ],
        }


@dataclass(frozen=True, slots=True)
class ReconcileStats:
    dry_run: bool
    candidates: int
    created: int
    skipped: int
    user_ids: tuple[uuid.UUID, ...]
    remaining: int = 0
    has_more: bool = False

    def as_payload(self) -> dict[str, object]:
        return {
            "dry_run": self.dry_run,
            "candidates": self.candidates,
            "created": self.created,
            "skipped": self.skipped,
            "remaining": self.remaining,
            "has_more": self.has_more,
            "user_ids": [str(user_id) for user_id in self.user_ids],
        }


class AccountLifecycleJobService:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
        owner: str,
        cancel_callback: CancelCallback | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._owner = owner
        self._cancel_callback = cancel_callback

    async def run(
        self,
        *,
        apply: bool,
        job_id: uuid.UUID | None = None,
        user_id: uuid.UUID | None = None,
        max_jobs: int | None = None,
    ) -> JobBatchStats:
        max_jobs = max_jobs or self._settings.account_job_max_jobs_per_run
        async with self._session_factory() as session:
            due = await AccountLifecycleRepository(session).count_due_jobs(
                job_id=job_id, user_id=user_id
            )
            await session.rollback()
        stats = JobBatchStats(dry_run=not apply, jobs_due=due)
        if not apply:
            return stats

        for _ in range(max_jobs):
            claimed = await self._claim(job_id=job_id, user_id=user_id)
            if claimed is None:
                break
            stats.jobs_claimed += 1
            result = await self._process(claimed)
            stats.results.append(result)
            stats.tasks_cancelled += result.tasks_cancelled
            if result.outcome == "completed":
                stats.jobs_completed += 1
            elif result.outcome == "requeued":
                stats.jobs_requeued += 1
            else:
                stats.jobs_failed += 1
        return stats

    async def _claim(
        self, *, job_id: uuid.UUID | None, user_id: uuid.UUID | None
    ) -> AccountLifecycleJob | None:
        async with self._session_factory() as session:
            claimed = await AccountLifecycleRepository(session).claim_next_job(
                owner=self._owner,
                lease_seconds=self._settings.account_job_lease_seconds,
                job_id=job_id,
                user_id=user_id,
            )
            if claimed is None:
                await session.rollback()
                return None
            await session.commit()
            return claimed[0]

    async def _process(self, job: AccountLifecycleJob) -> JobRunResult:
        cancelled = 0
        try:
            user_active = await self._user_is_disabled(job.user_id)
            if not user_active:
                await self._fail(
                    job,
                    "account is no longer disabled; refusing to cancel work",
                )
                return await self._result(job, "failed", cancelled, error="user_not_disabled")

            task_ids = await self._active_task_ids(
                job.user_id, self._settings.account_job_task_batch_size
            )
            for task_id in task_ids:
                if not await self._renew(job):
                    return await self._result(job, "failed", cancelled, error="job_lease_lost")
                if await self._cancel_task(job.user_id, task_id):
                    cancelled += 1
            if not await self._renew(job):
                return await self._result(job, "failed", cancelled, error="job_lease_lost")

            completed = await self._complete_if_idle(job)
            if completed.outcome == "completed":
                return await self._result(
                    job, "completed", cancelled, active_tasks=0, active_runs=0
                )
            return JobRunResult(
                job_id=completed.job_id,
                user_id=completed.user_id,
                outcome=completed.outcome,
                tasks_cancelled=cancelled,
                active_tasks_remaining=completed.active_tasks_remaining,
                active_runs_remaining=completed.active_runs_remaining,
                error=completed.error,
            )
        except Exception as exc:  # noqa: BLE001 - job failure must be durable
            await self._fail(job, f"{type(exc).__name__}: {str(exc)[:500]}")
            return await self._result(job, "failed", cancelled, error=type(exc).__name__)

    async def _user_is_disabled(self, user_id: uuid.UUID) -> bool:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(User.status, User.deleted_at).where(User.id == user_id)
                )
            ).first()
            await session.rollback()
        return bool(row and row.status == "disabled" and row.deleted_at is None)

    async def _active_task_ids(self, user_id: uuid.UUID, limit: int) -> list[uuid.UUID]:
        async with self._session_factory() as session:
            ids = list(
                (
                    await session.execute(
                        select(Task.id)
                        .where(
                            Task.user_id == user_id,
                            Task.deleted_at.is_(None),
                            Task.status.in_(ACTIVE_TASK_STATUSES),
                        )
                        .order_by(Task.created_at.asc(), Task.id.asc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            await session.rollback()
            return ids

    async def _remaining(self, user_id: uuid.UUID) -> tuple[int, int]:
        async with self._session_factory() as session:
            tasks = int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(Task)
                        .where(
                            Task.user_id == user_id,
                            Task.deleted_at.is_(None),
                            Task.status.in_(ACTIVE_TASK_STATUSES),
                        )
                    )
                ).scalar_one()
            )
            runs = int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(ExecutionRun)
                        .join(Task, Task.id == ExecutionRun.task_id)
                        .where(
                            Task.user_id == user_id,
                            Task.status.in_(ACTIVE_TASK_STATUSES),
                            ExecutionRun.status.in_(ACTIVE_TASK_STATUSES),
                        )
                    )
                ).scalar_one()
            )
            await session.rollback()
            return tasks, runs

    async def _cancel_task(self, user_id: uuid.UUID, task_id: uuid.UUID) -> bool:
        run_id: uuid.UUID | None = None
        async with self._session_factory() as session:
            service = TaskService(session, user_id, self._settings)
            try:
                await service.cancel(task_id, cancel_reason=CANCEL_REASON)
                run_id = service.last_cancelled_run_id
                await session.commit()
            except (InvalidStateError, NotFoundError):
                await session.rollback()
                return False
            except Exception:
                await session.rollback()
                raise
        if run_id is not None and self._cancel_callback is not None:
            result = self._cancel_callback(run_id)
            if isinstance(result, Awaitable):
                await result
        return True

    async def _renew(self, job: AccountLifecycleJob) -> bool:
        async with self._session_factory() as session:
            renewed = await AccountLifecycleRepository(session).renew_lease(
                job.id,
                owner=self._owner,
                generation=job.lease_generation,
                lease_seconds=self._settings.account_job_lease_seconds,
            )
            await session.commit()
            return renewed

    async def _complete_if_idle(self, job: AccountLifecycleJob) -> JobRunResult:
        async with self._session_factory() as session:
            locked = (
                await session.execute(
                    select(AccountLifecycleJob)
                    .where(AccountLifecycleJob.id == job.id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if (
                locked is None
                or locked.status != "running"
                or locked.claimed_by != self._owner
                or locked.lease_generation != job.lease_generation
            ):
                await session.rollback()
                return JobRunResult(
                    job_id=job.id,
                    user_id=job.user_id,
                    outcome="failed",
                    tasks_cancelled=0,
                    active_tasks_remaining=0,
                    active_runs_remaining=0,
                    error="job_lease_lost",
                )
            tasks, runs = await self._remaining_in_session(session, job.user_id)
            if tasks == 0 and runs == 0:
                db_now = await AccountLifecycleRepository(session).db_now()
                locked.status = "completed"
                locked.claimed_by = None
                locked.lease_expires_at = None
                locked.completed_at = db_now
                locked.last_error = None
                locked.updated_at = db_now
                await session.commit()
                return JobRunResult(
                    job_id=job.id,
                    user_id=job.user_id,
                    outcome="completed",
                    tasks_cancelled=0,
                    active_tasks_remaining=0,
                    active_runs_remaining=0,
                )
            db_now = await AccountLifecycleRepository(session).db_now()
            locked.status = "pending"
            locked.claimed_by = None
            locked.lease_expires_at = None
            locked.next_attempt_at = db_now
            locked.updated_at = db_now
            await session.commit()
            return JobRunResult(
                job_id=job.id,
                user_id=job.user_id,
                outcome="requeued",
                tasks_cancelled=0,
                active_tasks_remaining=tasks,
                active_runs_remaining=runs,
            )

    async def _remaining_in_session(
        self, session: AsyncSession, user_id: uuid.UUID
    ) -> tuple[int, int]:
        tasks = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Task)
                    .where(
                        Task.user_id == user_id,
                        Task.deleted_at.is_(None),
                        Task.status.in_(ACTIVE_TASK_STATUSES),
                    )
                )
            ).scalar_one()
        )
        runs = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(ExecutionRun)
                    .join(Task, Task.id == ExecutionRun.task_id)
                    .where(
                        Task.user_id == user_id,
                        Task.status.in_(ACTIVE_TASK_STATUSES),
                        ExecutionRun.status.in_(ACTIVE_TASK_STATUSES),
                    )
                )
            ).scalar_one()
        )
        return tasks, runs

    async def _requeue(self, job: AccountLifecycleJob) -> None:
        async with self._session_factory() as session:
            await AccountLifecycleRepository(session).requeue_job(
                job.id,
                owner=self._owner,
                generation=job.lease_generation,
            )
            await session.commit()

    async def _fail(self, job: AccountLifecycleJob, error: str) -> None:
        backoff = min(
            self._settings.account_job_retry_backoff_seconds * (2 ** min(job.attempts, 8)),
            self._settings.account_job_max_backoff_seconds,
        )
        async with self._session_factory() as session:
            db_now = await AccountLifecycleRepository(session).db_now()
            await AccountLifecycleRepository(session).fail_job(
                job.id,
                owner=self._owner,
                generation=job.lease_generation,
                error=error,
                retry_at=db_now + timedelta(seconds=backoff),
            )
            await session.commit()

    async def _result(
        self,
        job: AccountLifecycleJob,
        outcome: str,
        cancelled: int,
        *,
        active_tasks: int = 0,
        active_runs: int = 0,
        error: str | None = None,
    ) -> JobRunResult:
        return JobRunResult(
            job_id=job.id,
            user_id=job.user_id,
            outcome=outcome,
            tasks_cancelled=cancelled,
            active_tasks_remaining=active_tasks,
            active_runs_remaining=active_runs,
            error=error,
        )


class DisabledAccountReconciler:
    """Create auditable cancellation jobs for historical disabled accounts."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings

    async def run(
        self,
        *,
        apply: bool,
        actor_id: str,
        reason: str,
        batch_size: int = 50,
        max_batches: int = 10,
    ) -> ReconcileStats:
        candidates = await self._candidate_ids(batch_size * max_batches)
        if not apply:
            total = await self._candidate_count()
            remaining = max(0, total - len(candidates))
            return ReconcileStats(
                dry_run=True,
                candidates=len(candidates),
                created=0,
                skipped=0,
                user_ids=tuple(candidates),
                remaining=remaining,
                has_more=remaining > 0,
            )

        created = 0
        skipped = 0
        processed: list[uuid.UUID] = []
        for user_id in candidates:
            if len(processed) >= batch_size * max_batches:
                break
            if await self._reconcile_one(user_id, actor_id=actor_id, reason=reason):
                created += 1
            else:
                skipped += 1
            processed.append(user_id)
        remaining = await self._candidate_count()
        return ReconcileStats(
            dry_run=False,
            candidates=len(candidates),
            created=created,
            skipped=skipped,
            user_ids=tuple(processed),
            remaining=remaining,
            has_more=remaining > 0,
        )

    async def _candidate_ids(self, limit: int) -> list[uuid.UUID]:
        async with self._session_factory() as session:
            unfinished = (
                select(AccountLifecycleJob.id)
                .where(
                    AccountLifecycleJob.user_id == User.id,
                    AccountLifecycleJob.status.in_(UNFINISHED_JOB_STATUSES),
                )
                .exists()
            )
            ids = list(
                (
                    await session.execute(
                        select(User.id)
                        .where(
                            User.status == "disabled",
                            User.deleted_at.is_(None),
                            ~unfinished,
                        )
                        .order_by(User.id.asc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            await session.rollback()
            return ids

    async def _candidate_count(self) -> int:
        """Count disabled accounts still needing a cancellation job."""
        async with self._session_factory() as session:
            unfinished = (
                select(AccountLifecycleJob.id)
                .where(
                    AccountLifecycleJob.user_id == User.id,
                    AccountLifecycleJob.status.in_(UNFINISHED_JOB_STATUSES),
                )
                .exists()
            )
            count = int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(User)
                        .where(
                            User.status == "disabled",
                            User.deleted_at.is_(None),
                            ~unfinished,
                        )
                    )
                ).scalar_one()
            )
            await session.rollback()
            return count

    async def _reconcile_one(self, user_id: uuid.UUID, *, actor_id: str, reason: str) -> bool:
        async with self._session_factory() as session:
            users = UserRepository(session)
            user = await users.get_by_id_for_update(user_id)
            if user is None or user.status != "disabled" or user.deleted_at is not None:
                await session.rollback()
                return False
            repo = AccountLifecycleRepository(session)
            if await repo.count_unfinished_jobs(user.id) > 0:
                await session.rollback()
                return False
            audit = await repo.add_audit(
                AccountAuditEvent(
                    user_id=user.id,
                    actor_type="cli",
                    actor_id=actor_id,
                    action="reconcile_disabled",
                    reason=reason,
                    old_status="disabled",
                    new_status="disabled",
                    old_token_version=user.token_version,
                    new_token_version=user.token_version,
                    revoked_session_count=0,
                )
            )
            await repo.add_job(
                AccountLifecycleJob(
                    user_id=user.id,
                    audit_event_id=audit.id,
                    action="cancel_active_tasks",
                    status="pending",
                    payload={"source": "reconcile_disabled", "version": 1},
                )
            )
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                return False
            return True


__all__ = [
    "AccountLifecycleJobService",
    "CancelCallback",
    "DisabledAccountReconciler",
    "JobBatchStats",
    "JobRunResult",
    "ReconcileStats",
]
