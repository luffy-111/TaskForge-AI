"""Persistence for account lifecycle audit events and cancellation jobs."""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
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


__all__ = ["AccountLifecycleRepository", "UNFINISHED_JOB_STATUSES"]
