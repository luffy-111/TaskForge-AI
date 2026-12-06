"""Real PostgreSQL tests for durable account cancellation jobs (C-C)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.exceptions import InvalidStateError
from app.models.account_lifecycle import AccountAuditEvent, AccountLifecycleJob
from app.models.approval import Approval
from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.models.task_event import TaskEvent
from app.models.tool_call import ToolCall
from app.models.tool_result import ToolResult
from app.repositories.account_lifecycle import AccountLifecycleRepository
from app.repositories.user import UserRepository
from app.schemas.task import TaskCreate
from app.services.account_lifecycle import AccountLifecycleService
from app.services.account_lifecycle_jobs import (
    AccountLifecycleJobService,
    DisabledAccountReconciler,
)
from app.services.task import TaskService


async def _user(factory: async_sessionmaker[AsyncSession], *, disabled: bool = False) -> uuid.UUID:
    async with factory() as session:
        user = await UserRepository(session).create(
            email=f"{uuid.uuid4()}@example.com", password_hash="h", nickname=None
        )
        if disabled:
            user.status = "disabled"
        await session.commit()
        return user.id


async def _task(
    factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    user_id: uuid.UUID,
    objective: str = "cancel me",
) -> tuple[uuid.UUID, uuid.UUID]:
    async with factory() as session:
        task, _ = await TaskService(session, user_id, settings).create(
            TaskCreate(objective=objective), None
        )
        await session.commit()
        run = (
            await session.execute(select(ExecutionRun).where(ExecutionRun.task_id == task.id))
        ).scalar_one()
        return task.id, run.id


async def _disable(factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID) -> uuid.UUID:
    async with factory() as session:
        result = await AccountLifecycleService(session).disable_user(
            user_id, actor_id="operator", reason="test disable"
        )
        await session.commit()
        assert result.job_id is not None
        return result.job_id


async def _job(factory: async_sessionmaker[AsyncSession], job_id: uuid.UUID) -> AccountLifecycleJob:
    async with factory() as session:
        row = await session.get(AccountLifecycleJob, job_id)
        assert row is not None
        return row


async def _task_status(
    factory: async_sessionmaker[AsyncSession], task_id: uuid.UUID
) -> tuple[str, str]:
    async with factory() as session:
        task = await session.get(Task, task_id)
        run = (
            await session.execute(select(ExecutionRun).where(ExecutionRun.task_id == task_id))
        ).scalar_one()
        assert task is not None
        return task.status, run.status


def _service(
    factory: async_sessionmaker[AsyncSession], settings: Settings, **overrides: object
) -> AccountLifecycleJobService:
    effective = settings.model_copy(update=overrides)
    return AccountLifecycleJobService(
        session_factory=factory,
        settings=effective,
        owner=f"test-{uuid.uuid4()}",
    )


@pytest.mark.asyncio
async def test_job_cancels_pending_tasks_and_completes(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    user_id = await _user(session_factory)
    task_id, run_id = await _task(session_factory, settings, user_id)
    job_id = await _disable(session_factory, user_id)

    service = _service(session_factory, settings)
    stats = await service.run(apply=True)

    assert stats.jobs_completed == 1
    assert stats.tasks_cancelled == 1
    assert await _task_status(session_factory, task_id) == ("cancelled", "cancelled")
    job = await _job(session_factory, job_id)
    assert job.status == "completed"
    assert job.claimed_by is None
    assert job.lease_expires_at is None
    assert job.completed_at is not None

    async with session_factory() as session:
        events = (
            (
                await session.execute(
                    select(TaskEvent).where(
                        TaskEvent.run_id == run_id, TaskEvent.event_type == "run_cancelled"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(events) == 1
        assert events[0].event_data["reason"] == "account_disabled"


@pytest.mark.asyncio
async def test_job_batches_requeue_without_duplicate_cancellation(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    user_id = await _user(session_factory)
    task_ids = [(await _task(session_factory, settings, user_id))[0] for _ in range(3)]
    job_id = await _disable(session_factory, user_id)

    service = _service(session_factory, settings, account_job_task_batch_size=1)
    first = await service.run(apply=True, max_jobs=1)
    assert first.jobs_requeued == 1
    assert first.tasks_cancelled == 1
    second = await service.run(apply=True, max_jobs=1)
    assert second.jobs_requeued == 1
    assert second.tasks_cancelled == 1
    third = await service.run(apply=True, max_jobs=1)
    assert third.jobs_completed == 1
    assert (await _job(session_factory, job_id)).status == "completed"

    async with session_factory() as session:
        events = (
            await session.execute(
                select(func.count())
                .select_from(TaskEvent)
                .where(TaskEvent.event_type == "run_cancelled")
            )
        ).scalar_one()
        assert int(events) == 3
        statuses = [(await session.get(Task, task_id)).status for task_id in task_ids]
        assert statuses == ["cancelled", "cancelled", "cancelled"]


@pytest.mark.asyncio
async def test_waiting_approval_cancel_closes_approval_and_tool_call(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    user_id = await _user(session_factory)
    task_id, run_id = await _task(session_factory, settings, user_id)
    now = datetime.now(UTC)
    async with session_factory() as session:
        task = await session.get(Task, task_id)
        run = await session.get(ExecutionRun, run_id)
        assert task is not None and run is not None
        task.status = "waiting_approval"
        run.status = "waiting_approval"
        call = ToolCall(
            run_id=run_id,
            logical_call_id="logical-1",
            tool_name="approval_tool",
            request_hash="a" * 64,
            input_params={},
            status="pending",
            risk_level="medium",
            requires_approval=True,
        )
        session.add(call)
        await session.flush()
        approval = Approval(
            task_id=task_id,
            run_id=run_id,
            user_id=user_id,
            tool_call_id=call.id,
            approval_type="tool",
            title="approval",
            risk_level="medium",
            request_hash="a" * 64,
            status="pending",
            expires_at=now + timedelta(minutes=30),
        )
        session.add(approval)
        await session.commit()
        call_id, approval_id = call.id, approval.id

    await _disable(session_factory, user_id)
    stats = await _service(session_factory, settings).run(apply=True)
    assert stats.tasks_cancelled == 1
    async with session_factory() as session:
        task = await session.get(Task, task_id)
        run = await session.get(ExecutionRun, run_id)
        call = await session.get(ToolCall, call_id)
        approval = await session.get(Approval, approval_id)
        assert task is not None and task.status == "cancelled"
        assert run is not None and run.status == "cancelled"
        assert call is not None and call.status == "failed"
        assert approval is not None and approval.status == "rejected"
        assert approval.decision_reason == "account_disabled"
        result = (
            await session.execute(select(ToolResult).where(ToolResult.tool_call_id == call_id))
        ).scalar_one()
        assert result.outcome == "failed"
        assert result.error_type == "account_disabled"


@pytest.mark.asyncio
async def test_expired_lease_is_reclaimed_with_new_generation(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    user_id = await _user(session_factory)
    task_id, _ = await _task(session_factory, settings, user_id)
    job_id = await _disable(session_factory, user_id)
    async with session_factory() as session:
        await AccountLifecycleRepository(session).claim_next_job(
            owner="crashed-worker", lease_seconds=1
        )
        await session.commit()
    async with session_factory() as session:
        await session.execute(
            update(AccountLifecycleJob)
            .where(AccountLifecycleJob.id == job_id)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()

    stats = await _service(session_factory, settings).run(apply=True)
    assert stats.jobs_completed == 1
    assert await _task_status(session_factory, task_id) == ("cancelled", "cancelled")
    job = await _job(session_factory, job_id)
    assert job.status == "completed"
    assert job.lease_generation == 2


@pytest.mark.asyncio
async def test_concurrent_consumers_do_not_double_cancel(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    user_id = await _user(session_factory)
    task_id, _ = await _task(session_factory, settings, user_id)
    await _disable(session_factory, user_id)

    async def consume() -> int:
        return (await _service(session_factory, settings).run(apply=True)).tasks_cancelled

    results = await asyncio.gather(consume(), consume())
    assert sum(results) == 1
    assert await _task_status(session_factory, task_id) == ("cancelled", "cancelled")
    async with session_factory() as session:
        assert (
            int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(TaskEvent)
                        .where(TaskEvent.event_type == "run_cancelled")
                    )
                ).scalar_one()
            )
            == 1
        )


@pytest.mark.asyncio
async def test_failure_sets_retryable_failed_with_backoff(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = await _user(session_factory)
    await _task(session_factory, settings, user_id)
    job_id = await _disable(session_factory, user_id)

    # The job service treats InvalidStateError as a benign race/no-op; force an
    # unexpected error instead.
    async def explode(self, task_id, *, cancel_reason="user_cancelled"):  # noqa: ANN001
        raise RuntimeError("forced failure")

    monkeypatch.setattr(TaskService, "cancel", explode)
    stats = await _service(session_factory, settings).run(apply=True)
    assert stats.jobs_failed == 1
    job = await _job(session_factory, job_id)
    assert job.status == "failed"
    assert job.last_error is not None and "forced failure" in job.last_error
    assert job.next_attempt_at > datetime.now(UTC)


@pytest.mark.asyncio
async def test_historical_disabled_reconciliation_is_bounded_and_idempotent(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    active_id = await _user(session_factory)
    disabled_id = await _user(session_factory)
    await _task(session_factory, settings, disabled_id, "historical")
    async with session_factory() as session:
        user = await UserRepository(session).get_by_id_any(disabled_id)
        assert user is not None
        user.status = "disabled"
        await session.commit()

    reconciler = DisabledAccountReconciler(session_factory=session_factory, settings=settings)
    dry = await reconciler.run(apply=False, actor_id="operator", reason="historical disabled")
    assert dry.candidates == 1
    assert dry.user_ids == (disabled_id,)
    async with session_factory() as session:
        assert (
            int(
                (
                    await session.execute(select(func.count()).select_from(AccountLifecycleJob))
                ).scalar_one()
            )
            == 0
        )

    applied = await reconciler.run(apply=True, actor_id="operator", reason="historical disabled")
    assert applied.created == 1
    again = await reconciler.run(apply=True, actor_id="operator", reason="historical disabled")
    assert again.created == 0 and again.skipped == 0
    async with session_factory() as session:
        audit = (
            await session.execute(
                select(AccountAuditEvent).where(
                    AccountAuditEvent.user_id == disabled_id,
                    AccountAuditEvent.action == "reconcile_disabled",
                )
            )
        ).scalar_one()
        assert audit.reason == "historical disabled"
        job = (
            await session.execute(
                select(AccountLifecycleJob).where(AccountLifecycleJob.user_id == disabled_id)
            )
        ).scalar_one()
        assert job.audit_event_id == audit.id
        # Active users were not touched.
        assert (
            await session.execute(
                select(AccountLifecycleJob).where(AccountLifecycleJob.user_id == active_id)
            )
        ).scalar_one_or_none() is None

    stats = await _service(session_factory, settings).run(apply=True)
    assert stats.jobs_completed == 1
    async with session_factory() as session:
        user = await UserRepository(session).get_by_id_any(disabled_id)
        assert user is not None and user.status == "disabled"


@pytest.mark.asyncio
async def test_re_enable_requires_completed_job_and_new_task_is_not_cancelled(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    user_id = await _user(session_factory)
    first_task, _ = await _task(session_factory, settings, user_id, "first")
    job_id = await _disable(session_factory, user_id)

    async with session_factory() as session:
        with pytest.raises(InvalidStateError):
            await AccountLifecycleService(session).enable_user(
                user_id, actor_id="operator", reason="too early"
            )
        await session.rollback()

    await _service(session_factory, settings).run(apply=True)
    assert (await _job(session_factory, job_id)).status == "completed"
    async with session_factory() as session:
        await AccountLifecycleService(session).enable_user(
            user_id, actor_id="operator", reason="job completed"
        )
        await session.commit()

    new_task, _ = await _task(session_factory, settings, user_id, "second")
    # The completed job is no longer due and cannot touch the new task.
    stats = await _service(session_factory, settings).run(apply=True)
    assert stats.jobs_claimed == 0
    status, _ = await _task_status(session_factory, new_task)
    assert status == "pending"
    first_status, _ = await _task_status(session_factory, first_task)
    assert first_status == "cancelled"


@pytest.mark.asyncio
async def test_approved_but_unexecuted_tool_is_closed_when_disabled(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    user_id = await _user(session_factory)
    task_id, run_id = await _task(session_factory, settings, user_id)
    now = datetime.now(UTC)
    async with session_factory() as session:
        task = await session.get(Task, task_id)
        run = await session.get(ExecutionRun, run_id)
        assert task is not None and run is not None
        task.status = "running"
        run.status = "running"
        call = ToolCall(
            run_id=run_id,
            logical_call_id="logical-approved",
            tool_name="approval_tool",
            request_hash="b" * 64,
            input_params={},
            status="pending",
            risk_level="medium",
            requires_approval=True,
        )
        session.add(call)
        await session.flush()
        approval = Approval(
            task_id=task_id,
            run_id=run_id,
            user_id=user_id,
            tool_call_id=call.id,
            approval_type="tool",
            title="approval",
            risk_level="medium",
            request_hash="b" * 64,
            status="approved",
            expires_at=now + timedelta(minutes=30),
            decided_at=now,
        )
        session.add(approval)
        await session.commit()
        call_id, approval_id = call.id, approval.id

    await _disable(session_factory, user_id)
    stats = await _service(session_factory, settings).run(apply=True)
    assert stats.tasks_cancelled == 1
    async with session_factory() as session:
        call = await session.get(ToolCall, call_id)
        approval = await session.get(Approval, approval_id)
        result = (
            await session.execute(select(ToolResult).where(ToolResult.tool_call_id == call_id))
        ).scalar_one()
    assert call is not None and call.status == "failed"
    assert call.started_at is None
    assert approval is not None and approval.status == "approved"
    assert result.outcome == "failed" and result.error_type == "account_disabled"


@pytest.mark.asyncio
async def test_completed_task_and_existing_tool_result_are_preserved(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    user_id = await _user(session_factory)
    completed_id, completed_run = await _task(session_factory, settings, user_id, "completed")
    pending_id, _ = await _task(session_factory, settings, user_id, "pending")
    async with session_factory() as session:
        task = await session.get(Task, completed_id)
        run = await session.get(ExecutionRun, completed_run)
        assert task is not None and run is not None
        task.status = "completed"
        task.final_answer = "kept answer"
        run.status = "completed"
        call = ToolCall(
            run_id=completed_run,
            logical_call_id="logical-done",
            tool_name="calculator",
            request_hash="c" * 64,
            input_params={"expression": "1+1"},
            status="completed",
            risk_level="low",
            requires_approval=False,
            started_at=datetime.now(UTC),
            completed_at=datetime.now(UTC),
        )
        session.add(call)
        await session.flush()
        session.add(
            ToolResult(
                tool_call_id=call.id,
                attempt_number=1,
                outcome="succeeded",
                output_data={"result": 2},
                execution_time_ms=1,
            )
        )
        await session.commit()
        result_id = call.id

    await _disable(session_factory, user_id)
    stats = await _service(session_factory, settings).run(apply=True)
    assert stats.tasks_cancelled == 1
    assert await _task_status(session_factory, pending_id) == ("cancelled", "cancelled")
    async with session_factory() as session:
        completed = await session.get(Task, completed_id)
        run = await session.get(ExecutionRun, completed_run)
        call = await session.get(ToolCall, result_id)
        result = (
            await session.execute(select(ToolResult).where(ToolResult.tool_call_id == result_id))
        ).scalar_one()
    assert completed is not None and completed.status == "completed"
    assert completed.final_answer == "kept answer"
    assert run is not None and run.status == "completed"
    assert call is not None and call.status == "completed"
    assert result.outcome == "succeeded"


@pytest.mark.asyncio
async def test_pending_capacity_is_released_after_job_and_re_enable(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    user_id = await _user(session_factory)
    first_task, _ = await _task(session_factory, settings, user_id, "first")
    job_id = await _disable(session_factory, user_id)
    await _service(session_factory, settings, account_job_task_batch_size=10).run(apply=True)
    assert (await _job(session_factory, job_id)).status == "completed"
    async with session_factory() as session:
        await AccountLifecycleService(session).enable_user(
            user_id, actor_id="operator", reason="capacity re-check"
        )
        await session.commit()

    tight = settings.model_copy(update={"max_user_pending_tasks": 1})
    async with session_factory() as session:
        task, _ = await TaskService(session, user_id, tight).create(
            TaskCreate(objective="after re-enable"), None
        )
        await session.commit()
        assert task.id != first_task


@pytest.mark.asyncio
async def test_stale_worker_generation_cannot_complete_or_renew_job(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    user_id = await _user(session_factory)
    job_id = await _disable(session_factory, user_id)
    async with session_factory() as session:
        first = await AccountLifecycleRepository(session).claim_next_job(
            owner="worker-a", lease_seconds=1
        )
        assert first is not None
        first_generation = first[0].lease_generation
        await session.commit()
    async with session_factory() as session:
        await session.execute(
            update(AccountLifecycleJob)
            .where(AccountLifecycleJob.id == job_id)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()
    async with session_factory() as session:
        second = await AccountLifecycleRepository(session).claim_next_job(
            owner="worker-b", lease_seconds=60
        )
        assert second is not None
        second_generation = second[0].lease_generation
        await session.commit()
    assert second_generation == first_generation + 1

    async with session_factory() as session:
        repo = AccountLifecycleRepository(session)
        assert (
            await repo.renew_lease(
                job_id, owner="worker-a", generation=first_generation, lease_seconds=60
            )
            is False
        )
        assert (
            await repo.complete_job(job_id, owner="worker-a", generation=first_generation) is False
        )
        assert (
            await repo.complete_job(job_id, owner="worker-b", generation=second_generation) is True
        )
        await session.commit()
    assert (await _job(session_factory, job_id)).status == "completed"


@pytest.mark.asyncio
async def test_approval_decision_is_refused_after_disable_and_job_wins(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    from app.services.approval import ApprovalService
    from app.services.execution_authorization import AccountExecutionBlockedError

    user_id = await _user(session_factory)
    task_id, run_id = await _task(session_factory, settings, user_id)
    now = datetime.now(UTC)
    async with session_factory() as session:
        task = await session.get(Task, task_id)
        run = await session.get(ExecutionRun, run_id)
        assert task is not None and run is not None
        task.status = "waiting_approval"
        run.status = "waiting_approval"
        call = ToolCall(
            run_id=run_id,
            logical_call_id="logical-race",
            tool_name="approval_tool",
            request_hash="d" * 64,
            input_params={},
            status="pending",
            risk_level="medium",
            requires_approval=True,
        )
        session.add(call)
        await session.flush()
        approval = Approval(
            task_id=task_id,
            run_id=run_id,
            user_id=user_id,
            tool_call_id=call.id,
            approval_type="tool",
            title="approval",
            risk_level="medium",
            request_hash="d" * 64,
            status="pending",
            expires_at=now + timedelta(minutes=30),
        )
        session.add(approval)
        await session.commit()
        approval_id = approval.id

    await _disable(session_factory, user_id)
    with pytest.raises(AccountExecutionBlockedError):
        await ApprovalService(session_factory=session_factory).decide(
            approval_id, user_id=user_id, decision="approved"
        )

    stats = await _service(session_factory, settings).run(apply=True)
    assert stats.tasks_cancelled == 1
    async with session_factory() as session:
        approval_row = await session.get(Approval, approval_id)
    assert approval_row is not None and approval_row.status == "rejected"
    assert approval_row.decision_reason == "account_disabled"


@pytest.mark.asyncio
async def test_recovery_scan_cancels_disabled_work_before_lease_takeover(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    from app.agent.recovery import RecoveryService
    from app.services.approval import ApprovalService

    class _NoAdmission:
        async def try_acquire_execution_slot(self) -> bool:
            return False

        def release_execution_slot(self) -> None:
            return None

        async def start_with_slot(self, claimed: object, resume: object) -> bool:
            raise AssertionError("disabled work must not be started")

    user_id = await _user(session_factory)
    task_id, run_id = await _task(session_factory, settings, user_id)
    job_id = await _disable(session_factory, user_id)
    async with session_factory() as session:
        await session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == run_id)
            .values(
                status="running",
                execution_owner="crashed-worker",
                lease_generation=1,
                lease_expires_at=datetime.now(UTC) - timedelta(seconds=5),
            )
        )
        await session.commit()

    recovery = RecoveryService(
        settings=settings,
        session_factory=session_factory,
        instance_id="recovery-c-c",
        approvals=ApprovalService(session_factory=session_factory),
        admission=_NoAdmission(),  # type: ignore[arg-type]
        account_jobs=_service(session_factory, settings),
    )
    await recovery.scan_once()

    assert await _task_status(session_factory, task_id) == ("cancelled", "cancelled")
    assert (await _job(session_factory, job_id)).status == "completed"
