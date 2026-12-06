"""Persistence for account lifecycle audit events and cancellation jobs."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import cast

from sqlalchemy import CursorResult, and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.account_lifecycle import AccountAuditEvent, AccountLifecycleJob

UNFINISHED_JOB_STATUSES = ("pending", "running", "failed")


class AccountLifecycleRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_audit_by_operation_id(self, operation_id: str) -> AccountAuditEvent | None:
        result = await self.session.execute(
            select(AccountAuditEvent).where(AccountAuditEvent.operation_id == operation_id)
        )
        return result.scalar_one_or_none()

    async def add_audit(self, event: AccountAuditEvent) -> AccountAuditEvent:
        self.session.add(event)
        await self.session.flush()
        return event

    async def add_job(self, job: AccountLifecycleJob) -> AccountLifecycleJob:
        self.session.add(job)
        await self.session.flush()
        return job

    async def count_unfinished_jobs(self, user_id: uuid.UUID) -> int:
        result = await self.session.execute(
            select(func.count())
            .select_from(AccountLifecycleJob)
            .where(
                AccountLifecycleJob.user_id == user_id,
                AccountLifecycleJob.status.in_(UNFINISHED_JOB_STATUSES),
            )
        )
        return int(result.scalar_one())

    async def latest_job_for_user(self, user_id: uuid.UUID) -> AccountLifecycleJob | None:
        result = await self.session.execute(
            select(AccountLifecycleJob)
            .where(AccountLifecycleJob.user_id == user_id)
            .order_by(AccountLifecycleJob.created_at.desc(), AccountLifecycleJob.id.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def get_job_by_audit_event(self, audit_event_id: uuid.UUID) -> AccountLifecycleJob | None:
        result = await self.session.execute(
            select(AccountLifecycleJob).where(AccountLifecycleJob.audit_event_id == audit_event_id)
        )
        return result.scalar_one_or_none()

    async def db_now(self) -> datetime:
        return cast(
            datetime,
            (await self.session.execute(select(func.clock_timestamp()))).scalar_one(),
        )

    async def claim_next_job(
        self,
        *,
        owner: str,
        lease_seconds: int,
        job_id: uuid.UUID | None = None,
        user_id: uuid.UUID | None = None,
    ) -> tuple[AccountLifecycleJob, datetime] | None:
        """Claim one due job; expired running leases are reclaimable."""
        db_now = await self.db_now()
        conditions = [
            or_(
                and_(
                    AccountLifecycleJob.status.in_(("pending", "failed")),
                    AccountLifecycleJob.next_attempt_at <= db_now,
                ),
                and_(
                    AccountLifecycleJob.status == "running",
                    or_(
                        AccountLifecycleJob.lease_expires_at.is_(None),
                        AccountLifecycleJob.lease_expires_at <= db_now,
                    ),
                ),
            )
        ]
        if job_id is not None:
            conditions.append(AccountLifecycleJob.id == job_id)
        if user_id is not None:
            conditions.append(AccountLifecycleJob.user_id == user_id)
        stmt = (
            select(AccountLifecycleJob)
            .where(*conditions)
            .order_by(
                AccountLifecycleJob.created_at.asc(),
                AccountLifecycleJob.id.asc(),
            )
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        job = (await self.session.execute(stmt)).scalar_one_or_none()
        if job is None:
            return None
        job.status = "running"
        job.claimed_by = owner
        job.lease_generation += 1
        job.lease_expires_at = db_now + timedelta(seconds=lease_seconds)
        job.attempts += 1
        job.started_at = job.started_at or db_now
        job.updated_at = db_now
        await self.session.flush()
        return job, db_now

    async def renew_lease(
        self,
        job_id: uuid.UUID,
        *,
        owner: str,
        generation: int,
        lease_seconds: int,
    ) -> bool:
        db_now = await self.db_now()
        result = await self.session.execute(
            update(AccountLifecycleJob)
            .where(
                AccountLifecycleJob.id == job_id,
                AccountLifecycleJob.status == "running",
                AccountLifecycleJob.claimed_by == owner,
                AccountLifecycleJob.lease_generation == generation,
            )
            .values(
                lease_expires_at=db_now + timedelta(seconds=lease_seconds),
                updated_at=db_now,
            )
        )
        return bool(cast(CursorResult[object], result).rowcount)

    async def complete_job(
        self,
        job_id: uuid.UUID,
        *,
        owner: str,
        generation: int,
    ) -> bool:
        db_now = await self.db_now()
        result = await self.session.execute(
            update(AccountLifecycleJob)
            .where(
                AccountLifecycleJob.id == job_id,
                AccountLifecycleJob.status == "running",
                AccountLifecycleJob.claimed_by == owner,
                AccountLifecycleJob.lease_generation == generation,
            )
            .values(
                status="completed",
                claimed_by=None,
                lease_expires_at=None,
                completed_at=db_now,
                last_error=None,
                updated_at=db_now,
            )
        )
        return bool(cast(CursorResult[object], result).rowcount)

    async def requeue_job(
        self,
        job_id: uuid.UUID,
        *,
        owner: str,
        generation: int,
    ) -> bool:
        db_now = await self.db_now()
        result = await self.session.execute(
            update(AccountLifecycleJob)
            .where(
                AccountLifecycleJob.id == job_id,
                AccountLifecycleJob.status == "running",
                AccountLifecycleJob.claimed_by == owner,
                AccountLifecycleJob.lease_generation == generation,
            )
            .values(
                status="pending",
                claimed_by=None,
                lease_expires_at=None,
                next_attempt_at=db_now,
                updated_at=db_now,
            )
        )
        return bool(cast(CursorResult[object], result).rowcount)

    async def fail_job(
        self,
        job_id: uuid.UUID,
        *,
        owner: str,
        generation: int,
        error: str,
        retry_at: datetime,
    ) -> bool:
        db_now = await self.db_now()
        result = await self.session.execute(
            update(AccountLifecycleJob)
            .where(
                AccountLifecycleJob.id == job_id,
                AccountLifecycleJob.status == "running",
                AccountLifecycleJob.claimed_by == owner,
                AccountLifecycleJob.lease_generation == generation,
            )
            .values(
                status="failed",
                claimed_by=None,
                lease_expires_at=None,
                next_attempt_at=retry_at,
                last_error=error[:2000],
                updated_at=db_now,
            )
        )
        return bool(cast(CursorResult[object], result).rowcount)

    async def count_due_jobs(
        self,
        *,
        job_id: uuid.UUID | None = None,
        user_id: uuid.UUID | None = None,
    ) -> int:
        db_now = await self.db_now()
        stmt = (
            select(func.count())
            .select_from(AccountLifecycleJob)
            .where(
                or_(
                    and_(
                        AccountLifecycleJob.status.in_(("pending", "failed")),
                        AccountLifecycleJob.next_attempt_at <= db_now,
                    ),
                    and_(
                        AccountLifecycleJob.status == "running",
                        or_(
                            AccountLifecycleJob.lease_expires_at.is_(None),
                            AccountLifecycleJob.lease_expires_at <= db_now,
                        ),
                    ),
                )
            )
        )
        if job_id is not None:
            stmt = stmt.where(AccountLifecycleJob.id == job_id)
        if user_id is not None:
            stmt = stmt.where(AccountLifecycleJob.user_id == user_id)
        return int((await self.session.execute(stmt)).scalar_one())


__all__ = ["AccountLifecycleRepository", "UNFINISHED_JOB_STATUSES"]
