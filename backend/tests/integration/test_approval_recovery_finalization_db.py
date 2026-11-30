"""Batch 03-D: approval, interrupt/resume, cancellation, recovery and finalization."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.agent.checkpoint import CheckpointManager
from app.agent.manager import ExecutionContext
from app.agent.plan import ExecutionPlan, PlanStep
from app.agent.plan_store import PlanIdentity, PlanStore
from app.agent.recovery import RecoveryService
from app.core.config import Settings
from app.core.exceptions import InvalidStateError, NotFoundError
from app.core.execution_errors import DeadlineExceededError
from app.models.approval import Approval
from app.models.execution_run import ExecutionRun
from app.models.execution_step import ExecutionStep
from app.models.task import Task
from app.models.task_event import TaskEvent
from app.models.tool_call import ToolCall as ToolCallModel
from app.models.tool_result import ToolResult as ToolResultModel
from app.providers.fake import FakeProvider
from app.repositories.execution_run import ClaimedRun, ExecutionRunRepository
from app.repositories.user import UserRepository
from app.services.approval import ApprovalService
from app.services.finalization import FinalizationService
from app.services.run import RunStateService
from app.services.task import TaskService
from app.services.tool_execution import (
    PlannedToolCall,
    ToolExecutionContext,
    ToolExecutionPolicy,
    ToolExecutionService,
)
from app.tools.base import BaseTool
from app.tools.calculator import CalculatorTool
from app.tools.exceptions import ToolApprovalRequired
from app.tools.registry import ToolRegistry
from app.tools.schemas import ToolContext, ToolDefinition, ToolResult
from tests.conftest import make_settings
from tests.integration.test_agent_graph_db import (
    _calls,
    _create_run,
    _delete_checkpoints,
    _handler,
    _plan_payload,
    _response,
    _results,
    _step_payload,
)


class _EmptyParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _ApprovalTool(BaseTool):
    parameter_model = _EmptyParams

    def __init__(self) -> None:
        self.executed = 0
        self._definition = ToolDefinition(
            name="approval_tool",
            description="审批测试工具",
            parameters_schema=_EmptyParams.model_json_schema(),
            risk_level="medium",
            requires_approval=True,
            supports_idempotency=True,
            timeout_seconds=5,
        )

    @property
    def definition(self) -> ToolDefinition:
        return self._definition

    async def execute(self, params: BaseModel, context: ToolContext) -> ToolResult:
        self.executed += 1
        return ToolResult(outcome="succeeded", data={"approved": True})


@pytest.fixture
def graph_settings(migrated_db: str) -> Settings:
    return make_settings(
        migrated_db,
        checkpoint_pool_min_size=1,
        checkpoint_pool_max_size=4,
        checkpoint_lock_timeout_seconds=2,
        checkpoint_statement_timeout_seconds=10,
    )


@pytest_asyncio.fixture
async def checkpoint_manager(
    graph_settings: Settings,
    checkpoint_ready: str,
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[CheckpointManager]:
    manager = CheckpointManager(graph_settings)
    await manager.start()
    try:
        yield manager
    finally:
        await manager.close()


async def _prepare_approval_call(
    session_factory: async_sessionmaker[AsyncSession],
    fixture: Any,
    *,
    logical_id: str,
    tool: _ApprovalTool,
) -> tuple[ToolExecutionService, ToolExecutionContext, Any]:
    service = ToolExecutionService(
        session_factory=session_factory,
        registry=ToolRegistry([tool]),
        policy=ToolExecutionPolicy(approval_supported=True),
    )
    context = ToolExecutionContext(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        step_logical_id=logical_id,
        plan_version=1,
    )
    prepared = await service.prepare_call(
        PlannedToolCall(logical_call_id=logical_id, tool_name=tool.definition.name, arguments={}),
        context=context,
        fence=fixture.fence,
    )
    assert prepared.phase == "prepared"
    return service, context, prepared


class _Admission:
    """Deterministic local-slot double for RecoveryService tests."""

    def __init__(self, *, capacity: int = 10, start_result: bool = True) -> None:
        self.capacity = capacity
        self.used = 0
        self.start_result = start_result
        self.acquires = 0
        self.releases = 0
        self.started: list[tuple[ClaimedRun, dict[str, Any] | None]] = []

    async def try_acquire_execution_slot(self) -> bool:
        if self.used >= self.capacity:
            return False
        self.used += 1
        self.acquires += 1
        return True

    def release_execution_slot(self) -> None:
        self.releases += 1
        self.used -= 1

    async def start_with_slot(self, claimed: ClaimedRun, resume: dict[str, Any] | None) -> bool:
        self.started.append((claimed, resume))
        return self.start_result


async def _count_events(
    session_factory: async_sessionmaker[AsyncSession], run_id: uuid.UUID, event_type: str
) -> int:
    async with session_factory() as session:
        return int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(TaskEvent)
                    .where(TaskEvent.run_id == run_id, TaskEvent.event_type == event_type)
                )
            ).scalar_one()
        )


async def test_approval_lifecycle_is_idempotent_and_bound_to_user(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="approval lifecycle")
    tool = _ApprovalTool()
    _, _, prepared = await _prepare_approval_call(
        session_factory, fixture, logical_id="approval-step", tool=tool
    )
    service = ApprovalService(session_factory=session_factory, approval_ttl_seconds=1800)
    identity = PlanIdentity(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        fence=fixture.fence,
    )
    approval = await service.ensure_pending(
        identity,
        tool_call_id=prepared.tool_call_id,
        request_hash=prepared.request_hash,
        tool_name="approval_tool",
        risk_level="medium",
        title="需要审批",
        description="测试",
        step_logical_id="approval-step",
    )
    assert approval.status == "pending"
    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
        task = await session.get(Task, fixture.task_id)
    assert run is not None and run.status == "waiting_approval"
    assert task is not None and task.status == "waiting_approval"
    assert await _count_events(session_factory, fixture.run_id, "approval_requested") == 1

    again = await service.ensure_pending(
        identity,
        tool_call_id=prepared.tool_call_id,
        request_hash=prepared.request_hash,
        tool_name="approval_tool",
        risk_level="medium",
        title="需要审批",
        description="测试",
        step_logical_id="approval-step",
    )
    assert again.id == approval.id
    assert await _count_events(session_factory, fixture.run_id, "approval_requested") == 1

    with pytest.raises(NotFoundError):
        await service.decide(approval.id, user_id=uuid.uuid4(), decision="approved")

    decided = await service.decide(approval.id, user_id=fixture.user_id, decision="approved")
    assert decided.status == "approved"
    assert (
        await service.decide(approval.id, user_id=fixture.user_id, decision="approved")
    ).status == "approved"
    with pytest.raises(InvalidStateError):
        await service.decide(approval.id, user_id=fixture.user_id, decision="rejected")

    async with session_factory() as session:
        task_service = TaskService(session, fixture.user_id)
        await task_service.cancel(fixture.task_id)
        await session.commit()
    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
        call = await session.get(ToolCallModel, prepared.tool_call_id)
    assert run is not None and run.status == "cancelled"
    assert call is not None and call.status == "failed"


async def test_cancel_rejects_pending_approval_and_marks_running_uncertain(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="cancel approval")
    tool = _ApprovalTool()
    _, _, pending = await _prepare_approval_call(
        session_factory, fixture, logical_id="cancel-pending", tool=tool
    )
    _, _, running = await _prepare_approval_call(
        session_factory, fixture, logical_id="cancel-running", tool=tool
    )
    approval = await ApprovalService(session_factory=session_factory).ensure_pending(
        PlanIdentity(
            task_id=fixture.task_id,
            run_id=fixture.run_id,
            user_id=fixture.user_id,
            fence=fixture.fence,
        ),
        tool_call_id=pending.tool_call_id,
        request_hash=pending.request_hash,
        tool_name="approval_tool",
        risk_level="medium",
        title="需要审批",
        description="测试",
        step_logical_id="cancel-pending",
    )
    async with session_factory() as session:
        await session.execute(
            update(ToolCallModel)
            .where(ToolCallModel.id == running.tool_call_id)
            .values(status="running", started_at=func.clock_timestamp())
        )
        await session.commit()

    async with session_factory() as session:
        await TaskService(session, fixture.user_id).cancel(fixture.task_id)
        await session.commit()

    async with session_factory() as session:
        pending_row = await session.get(ToolCallModel, pending.tool_call_id)
        running_row = await session.get(ToolCallModel, running.tool_call_id)
        approval_row = await session.get(Approval, approval.id)
        run = await session.get(ExecutionRun, fixture.run_id)
    assert pending_row is not None and pending_row.status == "failed"
    assert running_row is not None and running_row.status == "uncertain"
    assert approval_row is not None and approval_row.status == "rejected"
    assert approval_row.decision_reason == "task cancelled"
    assert run is not None and run.status == "cancelled"
    assert await _count_events(session_factory, fixture.run_id, "tool_call_uncertain") == 1
    assert await _count_events(session_factory, fixture.run_id, "run_cancelled") == 1


async def _resume_after_decision(
    session_factory: async_sessionmaker[AsyncSession], fixture: Any
) -> ClaimedRun:
    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE execution_runs SET lease_expires_at = clock_timestamp() "
                "- interval '5 seconds' WHERE id = :id"
            ),
            {"id": fixture.run_id},
        )
        await session.commit()
    async with session_factory() as session:
        fence = await ExecutionRunRepository(session).acquire_lease(
            fixture.run_id, owner="resume-worker", ttl_seconds=60
        )
        assert fence is not None
        await session.commit()
    claimed = ClaimedRun(
        run_id=fixture.run_id,
        task_id=fixture.task_id,
        user_id=fixture.user_id,
        fence=fence,
    )
    assert await RunStateService(session_factory).begin_execution(claimed, resume_reason="approval")
    return claimed


def _resumed_context(fixture: Any, claimed: ClaimedRun, approval_id: uuid.UUID) -> ExecutionContext:
    return ExecutionContext(
        run_id=fixture.run_id,
        task_id=fixture.task_id,
        user_id=fixture.user_id,
        instance_id=claimed.fence.owner,
        fence=claimed.fence,
        shutdown_event=fixture.shutdown_event,
        resume={"approval_id": str(approval_id)},
    )


async def test_approval_interrupt_resume_executes_once_and_finalizes(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="approval graph")
    tool = _ApprovalTool()
    provider = FakeProvider(
        [_response(_plan_payload([_step_payload("ask", tool_name="approval_tool", tool_args={})]))]
    )
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
        registry=ToolRegistry([tool]),
    )
    first = await handler.run(fixture.context())
    assert first.status == "waiting_approval", first
    assert first.approval_id is not None
    assert tool.executed == 0

    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
        task = await session.get(Task, fixture.task_id)
        approval = await session.get(Approval, first.approval_id)
        call = (
            await session.execute(
                select(ToolCallModel).where(ToolCallModel.run_id == fixture.run_id)
            )
        ).scalar_one()
    assert run is not None and run.status == "waiting_approval"
    assert task is not None and task.status == "waiting_approval"
    assert approval is not None and approval.status == "pending"
    assert call.status == "pending"
    call_id = call.id

    decided = await ApprovalService(session_factory=session_factory).decide(
        first.approval_id, user_id=fixture.user_id, decision="approved"
    )
    assert decided.status == "approved"

    claimed = await _resume_after_decision(session_factory, fixture)
    resumed_context = _resumed_context(fixture, claimed, first.approval_id)
    resumed = await handler.run(resumed_context)
    assert resumed.status == "stage_completed"
    assert resumed.stage_outcome == "verified"
    assert tool.executed == 1

    duplicate = await handler.run(resumed_context)
    assert duplicate.status == "stage_completed" and duplicate.stage_outcome == "verified"
    assert tool.executed == 1

    finalization = FinalizationService(session_factory)
    result = await finalization.finalize_outcome(resumed_context, resumed)
    assert result.status == "committed"
    again = await finalization.finalize_outcome(resumed_context, resumed)
    assert again.status == "already_terminal"

    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        final_run = await session.get(ExecutionRun, fixture.run_id)
        final_call = await session.get(ToolCallModel, call_id)
    assert task is not None and task.status == "completed" and task.final_answer
    assert (
        final_run is not None
        and final_run.status == "completed"
        and final_run.execution_owner is None
    )
    assert final_call is not None and final_call.status == "completed"
    assert await _count_events(session_factory, fixture.run_id, "run_completed") == 1


async def test_approval_rejection_resumes_to_controlled_failure(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="reject approval")
    tool = _ApprovalTool()
    provider = FakeProvider(
        [_response(_plan_payload([_step_payload("ask", tool_name="approval_tool", tool_args={})]))]
    )
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
        registry=ToolRegistry([tool]),
    )
    first = await handler.run(fixture.context())
    assert first.status == "waiting_approval", first
    assert first.approval_id is not None
    approval_id = first.approval_id
    await ApprovalService(session_factory=session_factory).decide(
        approval_id, user_id=fixture.user_id, decision="rejected", reason="no"
    )
    claimed = await _resume_after_decision(session_factory, fixture)
    resumed_context = _resumed_context(fixture, claimed, approval_id)
    resumed = await handler.run(resumed_context)
    assert resumed.status == "stage_completed"
    assert resumed.stage_outcome == "execution_blocked"
    assert tool.executed == 0
    result = await FinalizationService(session_factory).finalize_outcome(resumed_context, resumed)
    assert result.status == "committed"
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
    assert task is not None and task.status == "failed"
    assert run is not None and run.status == "failed"


async def test_recovery_reconciles_orphan_and_resumes_decided_approval(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    settings = make_settings("postgresql+asyncpg://unused/unused", recovery_scan_interval_seconds=1)
    approvals = ApprovalService(session_factory=session_factory)
    admission = _Admission()
    recovery = RecoveryService(
        settings=settings,
        session_factory=session_factory,
        instance_id="recovery-worker",
        approvals=approvals,
        admission=admission,
    )

    async with session_factory() as session:
        user = await UserRepository(session).create(
            email=f"orphan-{uuid.uuid4().hex}@example.com", password_hash="h", nickname=None
        )
        task = Task(user_id=user.id, objective="orphan", status="cancelled")
        session.add(task)
        await session.flush()
        run = ExecutionRun(
            task_id=task.id,
            run_number=1,
            thread_id=f"tf-{task.id}-{uuid.uuid4()}",
            status="pending",
        )
        session.add(run)
        await session.commit()
        orphan_run_id = run.id

    decided_fixture = await _create_run(session_factory, objective="recovery approval")
    tool = _ApprovalTool()
    _, _, prepared = await _prepare_approval_call(
        session_factory, decided_fixture, logical_id="recovery-approval", tool=tool
    )
    approval = await approvals.ensure_pending(
        PlanIdentity(
            task_id=decided_fixture.task_id,
            run_id=decided_fixture.run_id,
            user_id=decided_fixture.user_id,
            fence=decided_fixture.fence,
        ),
        tool_call_id=prepared.tool_call_id,
        request_hash=prepared.request_hash,
        tool_name="approval_tool",
        risk_level="medium",
        title="需要审批",
        description="测试",
        step_logical_id="recovery-approval",
    )
    await approvals.decide(approval.id, user_id=decided_fixture.user_id, decision="approved")
    async with session_factory() as session:
        await session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == decided_fixture.run_id)
            .values(lease_expires_at=func.clock_timestamp() - text("interval '5 seconds'"))
        )
        await session.commit()

    await recovery.scan_once()

    async with session_factory() as session:
        orphan = await session.get(ExecutionRun, orphan_run_id)
    assert orphan is not None and orphan.status == "cancelled"
    resumed = [
        (claimed, resume)
        for claimed, resume in admission.started
        if claimed.run_id == decided_fixture.run_id
    ]
    assert len(resumed) == 1
    assert resumed[0][1] is not None
    assert resumed[0][1]["approval_id"] == str(approval.id)
    assert resumed[0][1]["status"] == "approved"
    async with session_factory() as session:
        recovered_run = await session.get(ExecutionRun, decided_fixture.run_id)
    assert recovered_run is not None and recovered_run.status == "waiting_approval"


async def test_recovery_takes_over_expired_running_and_skips_pending_approval(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    settings = make_settings("postgresql+asyncpg://unused/unused", recovery_scan_interval_seconds=1)
    approvals = ApprovalService(session_factory=session_factory)
    admission = _Admission()
    recovery = RecoveryService(
        settings=settings,
        session_factory=session_factory,
        instance_id="recovery-worker",
        approvals=approvals,
        admission=admission,
    )

    running_fixture = await _create_run(session_factory, objective="running takeover")
    waiting_fixture = await _create_run(session_factory, objective="pending approval")
    tool = _ApprovalTool()
    _, _, prepared = await _prepare_approval_call(
        session_factory, waiting_fixture, logical_id="pending-approval", tool=tool
    )
    waiting_approval = await approvals.ensure_pending(
        PlanIdentity(
            task_id=waiting_fixture.task_id,
            run_id=waiting_fixture.run_id,
            user_id=waiting_fixture.user_id,
            fence=waiting_fixture.fence,
        ),
        tool_call_id=prepared.tool_call_id,
        request_hash=prepared.request_hash,
        tool_name="approval_tool",
        risk_level="medium",
        title="需要审批",
        description="测试",
        step_logical_id="pending-approval",
    )
    assert waiting_approval.status == "pending"
    async with session_factory() as session:
        await session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id.in_([running_fixture.run_id, waiting_fixture.run_id]))
            .values(lease_expires_at=func.clock_timestamp() - text("interval '5 seconds'"))
        )
        await session.commit()

    await recovery.scan_once()
    await recovery.scan_once()

    resumed_running = [
        resume for claimed, resume in admission.started if claimed.run_id == running_fixture.run_id
    ]
    assert resumed_running == [None]
    assert all(claimed.run_id != waiting_fixture.run_id for claimed, _resume in admission.started)
    async with session_factory() as session:
        still_pending = await session.get(Approval, waiting_approval.id)
    assert still_pending is not None and still_pending.status == "pending"


async def test_finalization_rejects_changed_verification_facts(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="finalization facts")
    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )
    outcome = await handler.run(fixture.context())
    assert outcome.status == "stage_completed"
    assert outcome.stage_outcome == "verified"

    async with session_factory() as session:
        step = (
            await session.execute(
                select(ExecutionStep).where(ExecutionStep.run_id == fixture.run_id)
            )
        ).scalar_one()
        step.description = (step.description or "") + " changed"
        await session.commit()

    result = await FinalizationService(session_factory).finalize_outcome(fixture.context(), outcome)
    assert result.status == "blocked"
    assert result.reason is not None and "verification" in result.reason
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
    assert task is not None and task.status == "failed"
    assert run is not None and run.status == "failed"
    assert await _count_events(session_factory, fixture.run_id, "run_completed") == 0
    assert await _count_events(session_factory, fixture.run_id, "run_failed") == 1

    # A definitive block is durable and terminal: repeated scans, including a
    # simulated service restart, must not acquire or start this Run again.
    settings = make_settings("postgresql+asyncpg://unused/unused")
    admission = _Admission()
    for _ in range(2):
        await RecoveryService(
            settings=settings,
            session_factory=session_factory,
            instance_id=f"blocked-scan-{uuid.uuid4().hex[:8]}",
            approvals=ApprovalService(session_factory=session_factory),
            admission=admission,
        ).scan_once()
    assert admission.started == []
    assert await _count_events(session_factory, fixture.run_id, "run_failed") == 1
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
    assert task is not None and task.failure_reason is not None
    assert task.failure_reason.startswith("finalization_blocked:")


async def test_final_checkpoint_with_old_plan_version_is_persistently_blocked(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="stale plan final checkpoint")
    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )
    outcome = await handler.run(fixture.context())
    assert outcome.stage_outcome == "verified" and outcome.plan_version == 1

    new_plan = ExecutionPlan(
        steps=[
            PlanStep(
                id="fresh",
                name="新计划",
                description="旧 Checkpoint 不得提交",
                tool_name=None,
                tool_args={},
                depends_on=[],
                completion_criteria=["完成"],
            )
        ],
        acceptance_criteria=["完成"],
    )
    identity = PlanIdentity(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        fence=fixture.fence,
    )
    await PlanStore(session_factory).persist_replan(
        identity, new_plan, plan_version=2, previous_version=1
    )

    result = await FinalizationService(session_factory).finalize_outcome(fixture.context(), outcome)
    assert result.status == "blocked"
    assert result.reason == "plan_version_changed"
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
    assert task is not None and task.status == "failed"
    assert run is not None and run.status == "failed"
    assert await _count_events(session_factory, fixture.run_id, "run_completed") == 0


async def test_one_inconsistent_run_does_not_block_other_recovery_candidates(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    settings = make_settings("postgresql+asyncpg://unused/unused")
    broken = await _create_run(session_factory, objective="broken waiting")
    async with session_factory() as session:
        await session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == broken.run_id)
            .values(
                status="waiting_approval",
                lease_expires_at=func.clock_timestamp() - text("interval '5 seconds'"),
            )
        )
        await session.execute(
            update(Task).where(Task.id == broken.task_id).values(status="waiting_approval")
        )
        await session.commit()
    _, _, pending_run_id = await _create_pending_active(
        session_factory, objective="healthy pending"
    )
    admission = _Admission()
    await RecoveryService(
        settings=settings,
        session_factory=session_factory,
        instance_id="mixed-recovery",
        approvals=ApprovalService(session_factory=session_factory),
        admission=admission,
    ).scan_once()
    assert [item[0].run_id for item in admission.started] == [pending_run_id]
    async with session_factory() as session:
        broken_run = await session.get(ExecutionRun, broken.run_id)
        broken_task = await session.get(Task, broken.task_id)
    assert broken_run is not None and broken_run.status == "failed"
    assert broken_task is not None and broken_task.status == "failed"


async def test_late_tool_result_is_persisted_uncertain_not_success(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from app.tools.registry import build_default_registry

    fixture = await _create_run(session_factory, objective="late tool")
    service = ToolExecutionService(
        session_factory=session_factory,
        registry=build_default_registry(),
    )
    context = ToolExecutionContext(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        step_logical_id="late-step",
        plan_version=1,
    )
    prepared = await service.prepare_call(
        PlannedToolCall(
            logical_call_id="late-step",
            tool_name="calculator",
            arguments={"expression": "1+1"},
        ),
        context=context,
        fence=fixture.fence,
    )
    late_context = ToolExecutionContext(
        task_id=context.task_id,
        run_id=context.run_id,
        user_id=context.user_id,
        step_logical_id=context.step_logical_id,
        plan_version=context.plan_version,
        deadline_at=datetime.now(UTC) - timedelta(seconds=5),
    )
    with pytest.raises(DeadlineExceededError):
        await service.complete_call(
            prepared,
            ToolResult(outcome="succeeded", data={"value": 2}),
            context=late_context,
            fence=fixture.fence,
            execution_time_ms=10,
        )
    async with session_factory() as session:
        call = await session.get(ToolCallModel, prepared.tool_call_id)
        results = list(
            (
                await session.execute(
                    select(ToolResultModel).where(
                        ToolResultModel.tool_call_id == prepared.tool_call_id
                    )
                )
            )
            .scalars()
            .all()
        )
        event = (
            await session.execute(
                select(TaskEvent).where(
                    TaskEvent.run_id == fixture.run_id,
                    TaskEvent.event_type == "tool_call_uncertain",
                )
            )
        ).scalar_one()
    assert call is not None and call.status == "uncertain"
    assert len(results) == 1 and results[0].outcome == "uncertain"
    assert results[0].error_type == "late_after_deadline"
    assert results[0].raw_response is not None
    assert results[0].raw_response["metadata"]["late_after_deadline"] is True
    assert results[0].raw_response["metadata"]["reported_outcome"] == "succeeded"
    assert event.event_data is not None and event.event_data["late_after_deadline"] is True


async def test_verified_final_checkpoint_can_be_supplemented_after_deadline(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="late finalization")
    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )
    outcome = await handler.run(fixture.context())
    assert outcome.stage_outcome == "verified"

    async with session_factory() as session:
        verification = (
            await session.execute(
                select(TaskEvent).where(
                    TaskEvent.run_id == fixture.run_id,
                    TaskEvent.event_type == "verification_completed",
                )
            )
        ).scalar_one()
        budget = (
            await session.execute(
                select(TaskEvent).where(
                    TaskEvent.run_id == fixture.run_id,
                    TaskEvent.event_type == "budget_initialized",
                )
            )
        ).scalar_one()
        data = dict(budget.event_data or {})
        data["deadline_at"] = verification.created_at.isoformat()
        budget.event_data = data
        await session.commit()

    claimed = await _resume_after_decision(session_factory, fixture)
    resumed_context = ExecutionContext(
        run_id=fixture.run_id,
        task_id=fixture.task_id,
        user_id=fixture.user_id,
        instance_id=claimed.fence.owner,
        fence=claimed.fence,
        shutdown_event=fixture.shutdown_event,
    )
    resumed = await handler.run(resumed_context)
    assert resumed.status == "stage_completed" and resumed.stage_outcome == "verified"
    result = await FinalizationService(session_factory).finalize_outcome(resumed_context, resumed)
    assert result.status == "committed"
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
    assert task is not None and task.status == "completed"
    assert run is not None and run.status == "completed"


async def test_recovery_after_final_checkpoint_only_supplements_terminal_state(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="final checkpoint")
    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )
    first = await handler.run(fixture.context())
    assert first.status == "stage_completed" and first.stage_outcome == "verified"
    assert len(provider.requests) == 1

    claimed = await _resume_after_decision(session_factory, fixture)
    resumed_context = ExecutionContext(
        run_id=fixture.run_id,
        task_id=fixture.task_id,
        user_id=fixture.user_id,
        instance_id=claimed.fence.owner,
        fence=claimed.fence,
        shutdown_event=fixture.shutdown_event,
    )
    resumed = await handler.run(resumed_context)
    assert resumed.status == "stage_completed" and resumed.stage_outcome == "verified"
    assert len(provider.requests) == 1
    result = await FinalizationService(session_factory).finalize_outcome(resumed_context, resumed)
    assert result.status == "committed"
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
    assert task is not None and task.status == "completed"
    assert run is not None and run.status == "completed"


async def test_expired_approval_is_rejected_by_expiry_scan(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="expiry")
    tool = _ApprovalTool()
    _, _, prepared = await _prepare_approval_call(
        session_factory, fixture, logical_id="expiry-step", tool=tool
    )
    service = ApprovalService(session_factory=session_factory, approval_ttl_seconds=1800)
    approval = await service.ensure_pending(
        PlanIdentity(
            task_id=fixture.task_id,
            run_id=fixture.run_id,
            user_id=fixture.user_id,
            fence=fixture.fence,
        ),
        tool_call_id=prepared.tool_call_id,
        request_hash=prepared.request_hash,
        tool_name="approval_tool",
        risk_level="medium",
        title="需要审批",
        description="测试",
        step_logical_id="expiry-step",
    )
    async with session_factory() as session:
        await session.execute(
            update(Approval)
            .where(Approval.id == approval.id)
            .values(
                created_at=func.clock_timestamp() - text("interval '1 hour'"),
                expires_at=func.clock_timestamp() - text("interval '1 second'"),
            )
        )
        await session.commit()

    expired = await service.expire_due()
    assert [item.id for item in expired] == [approval.id]
    async with session_factory() as session:
        row = await session.get(Approval, approval.id)
    assert row is not None and row.status == "expired" and row.decided_at is not None
    assert await _count_events(session_factory, fixture.run_id, "approval_rejected") == 1


async def test_stale_running_tool_reconciliation_is_uncertain_or_repairs_result(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="reconcile")
    from app.tools.registry import build_default_registry

    service = ToolExecutionService(
        session_factory=session_factory,
        registry=build_default_registry(),
    )
    context = ToolExecutionContext(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        step_logical_id="reconcile",
        plan_version=1,
    )
    first = await service.prepare_call(
        PlannedToolCall(
            logical_call_id="reconcile-1",
            tool_name="calculator",
            arguments={"expression": "1+1"},
        ),
        context=context,
        fence=fixture.fence,
    )
    second = await service.prepare_call(
        PlannedToolCall(
            logical_call_id="reconcile-2",
            tool_name="calculator",
            arguments={"expression": "2+2"},
        ),
        context=context,
        fence=fixture.fence,
    )
    async with session_factory() as session:
        await session.execute(
            update(ToolCallModel)
            .where(ToolCallModel.id.in_([first.tool_call_id, second.tool_call_id]))
            .values(
                status="running",
                started_at=func.clock_timestamp(),
                lease_generation=fixture.fence.generation,
            )
        )
        session.add(
            ToolResultModel(
                tool_call_id=second.tool_call_id,
                attempt_number=1,
                outcome="succeeded",
                output_data={"value": 4},
                error_type=None,
                error_message=None,
                execution_time_ms=1,
                raw_response=None,
            )
        )
        await session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == fixture.run_id)
            .values(lease_expires_at=func.clock_timestamp() - text("interval '5 seconds'"))
        )
        await session.commit()
    async with session_factory() as session:
        fence = await ExecutionRunRepository(session).acquire_lease(
            fixture.run_id, owner="takeover", ttl_seconds=60
        )
        assert fence is not None
        await session.commit()

    await service.reconcile_stale_running(context=context, fence=fence)
    async with session_factory() as session:
        first_row = await session.get(ToolCallModel, first.tool_call_id)
        second_row = await session.get(ToolCallModel, second.tool_call_id)
    assert first_row is not None and first_row.status == "uncertain"
    assert second_row is not None and second_row.status == "completed"
    assert await _count_events(session_factory, fixture.run_id, "tool_call_uncertain") == 1
    assert await _count_events(session_factory, fixture.run_id, "tool_call_completed") == 1


async def _create_pending_active(
    session_factory: async_sessionmaker[AsyncSession], *, objective: str
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    async with session_factory() as session:
        user = await UserRepository(session).create(
            email=f"pending-{uuid.uuid4().hex}@example.com", password_hash="h", nickname=None
        )
        task = Task(user_id=user.id, objective=objective, status="pending")
        session.add(task)
        await session.flush()
        run = ExecutionRun(
            task_id=task.id,
            run_number=1,
            thread_id=f"tf-{task.id}-{uuid.uuid4()}",
            status="pending",
        )
        session.add(run)
        await session.commit()
        return user.id, task.id, run.id


async def _waiting_approved_fixture(
    session_factory: async_sessionmaker[AsyncSession],
) -> tuple[Any, uuid.UUID]:
    fixture = await _create_run(session_factory, objective="slot recovery")
    approvals = ApprovalService(session_factory=session_factory)
    tool = _ApprovalTool()
    _, _, prepared = await _prepare_approval_call(
        session_factory, fixture, logical_id="slot-approval", tool=tool
    )
    approval = await approvals.ensure_pending(
        PlanIdentity(
            task_id=fixture.task_id,
            run_id=fixture.run_id,
            user_id=fixture.user_id,
            fence=fixture.fence,
        ),
        tool_call_id=prepared.tool_call_id,
        request_hash=prepared.request_hash,
        tool_name="approval_tool",
        risk_level="medium",
        title="需要审批",
        description="测试",
        step_logical_id="slot-approval",
    )
    await approvals.decide(approval.id, user_id=fixture.user_id, decision="approved")
    async with session_factory() as session:
        await session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == fixture.run_id)
            .values(lease_expires_at=func.clock_timestamp() - text("interval '5 seconds'"))
        )
        await session.commit()
    return fixture, approval.id


async def test_recovery_without_slot_does_not_acquire_lease_or_claim_pending(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    settings = make_settings("postgresql+asyncpg://unused/unused")
    approvals = ApprovalService(session_factory=session_factory)
    waiting_fixture, _ = await _waiting_approved_fixture(session_factory)
    _, _, pending_run_id = await _create_pending_active(session_factory, objective="pending")

    async with session_factory() as session:
        waiting_before = await session.get(ExecutionRun, waiting_fixture.run_id)
        pending_before = await session.get(ExecutionRun, pending_run_id)
    assert waiting_before is not None and pending_before is not None
    before = {
        "waiting": (
            waiting_before.execution_owner,
            waiting_before.lease_generation,
            waiting_before.lease_expires_at,
        ),
        "pending": (
            pending_before.execution_owner,
            pending_before.lease_generation,
            pending_before.lease_expires_at,
        ),
    }

    admission = _Admission(capacity=0)
    await RecoveryService(
        settings=settings,
        session_factory=session_factory,
        instance_id="no-slot",
        approvals=approvals,
        admission=admission,
    ).scan_once()

    async with session_factory() as session:
        waiting_after = await session.get(ExecutionRun, waiting_fixture.run_id)
        pending_after = await session.get(ExecutionRun, pending_run_id)
    assert waiting_after is not None and pending_after is not None
    assert (
        waiting_after.execution_owner,
        waiting_after.lease_generation,
        waiting_after.lease_expires_at,
    ) == before["waiting"]
    assert (
        pending_after.execution_owner,
        pending_after.lease_generation,
        pending_after.lease_expires_at,
    ) == before["pending"]
    assert admission.acquires == 0
    assert admission.releases == 0
    assert admission.started == []


async def test_recovery_slot_released_after_claim_failure_and_after_start_failure(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    settings = make_settings("postgresql+asyncpg://unused/unused")
    approvals = ApprovalService(session_factory=session_factory)

    # No candidate: claim returns None, slot must be returned exactly once.
    empty_admission = _Admission(capacity=1)
    await RecoveryService(
        settings=settings,
        session_factory=session_factory,
        instance_id="empty",
        approvals=approvals,
        admission=empty_admission,
    ).scan_once()
    assert empty_admission.acquires == 1
    assert empty_admission.releases == 1
    assert empty_admission.used == 0

    # Claim succeeds but Manager start fails: slot returned once, lease remains.
    fixture, _ = await _waiting_approved_fixture(session_factory)
    failing_admission = _Admission(capacity=1, start_result=False)
    await RecoveryService(
        settings=settings,
        session_factory=session_factory,
        instance_id="start-failure",
        approvals=approvals,
        admission=failing_admission,
    ).scan_once()
    assert failing_admission.acquires == 2
    assert failing_admission.releases == 2
    assert failing_admission.used == 0
    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
    assert run is not None and run.execution_owner == "start-failure"


async def test_two_recovery_workers_race_for_the_same_run(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    settings = make_settings("postgresql+asyncpg://unused/unused")
    approvals = ApprovalService(session_factory=session_factory)
    fixture, approval_id = await _waiting_approved_fixture(session_factory)
    admissions = [_Admission(capacity=1), _Admission(capacity=1)]
    recoveries = [
        RecoveryService(
            settings=settings,
            session_factory=session_factory,
            instance_id=f"recovery-{index}",
            approvals=approvals,
            admission=admissions[index],
        )
        for index in range(2)
    ]
    await asyncio.gather(*(recovery.scan_once() for recovery in recoveries))
    started = [item for admission in admissions for item in admission.started]
    matching = [item for item in started if item[0].run_id == fixture.run_id]
    assert len(matching) == 1
    assert matching[0][1] is not None
    assert matching[0][1]["approval_id"] == str(approval_id)
    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
    assert run is not None and run.lease_generation == fixture.fence.generation + 1


async def test_slot_released_then_recovery_claims_pending(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    settings = make_settings("postgresql+asyncpg://unused/unused")
    approvals = ApprovalService(session_factory=session_factory)
    _, _, pending_run_id = await _create_pending_active(session_factory, objective="slot later")
    admission = _Admission(capacity=0)
    recovery = RecoveryService(
        settings=settings,
        session_factory=session_factory,
        instance_id="later-slot",
        approvals=approvals,
        admission=admission,
    )
    await recovery.scan_once()
    assert admission.started == []
    admission.capacity = 1
    await recovery.scan_once()
    assert [item[0].run_id for item in admission.started] == [pending_run_id]


async def _pending_approval_fixture(
    session_factory: async_sessionmaker[AsyncSession], *, logical_id: str
) -> tuple[Any, Any, _ApprovalTool]:
    fixture = await _create_run(session_factory, objective=f"approval race {logical_id}")
    tool = _ApprovalTool()
    _, _, prepared = await _prepare_approval_call(
        session_factory, fixture, logical_id=logical_id, tool=tool
    )
    approval = await ApprovalService(session_factory=session_factory).ensure_pending(
        PlanIdentity(
            task_id=fixture.task_id,
            run_id=fixture.run_id,
            user_id=fixture.user_id,
            fence=fixture.fence,
        ),
        tool_call_id=prepared.tool_call_id,
        request_hash=prepared.request_hash,
        tool_name="approval_tool",
        risk_level="medium",
        title="需要审批",
        description="竞争测试",
        step_logical_id=logical_id,
    )
    return fixture, approval, tool


async def test_concurrent_approve_and_reject_have_exactly_one_winner(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, approval, _ = await _pending_approval_fixture(
        session_factory, logical_id="approve-reject"
    )
    service = ApprovalService(session_factory=session_factory)
    results = await asyncio.gather(
        service.decide(approval.id, user_id=fixture.user_id, decision="approved"),
        service.decide(approval.id, user_id=fixture.user_id, decision="rejected"),
        return_exceptions=True,
    )
    successes = [item for item in results if not isinstance(item, BaseException)]
    errors = [item for item in results if isinstance(item, BaseException)]
    assert len(successes) == 1
    assert len(errors) == 1 and isinstance(errors[0], InvalidStateError)
    async with session_factory() as session:
        row = await session.get(Approval, approval.id)
    assert row is not None and row.status == successes[0].status
    approved_events = await _count_events(session_factory, fixture.run_id, "approval_approved")
    rejected_events = await _count_events(session_factory, fixture.run_id, "approval_rejected")
    assert approved_events + rejected_events == 1


async def test_concurrent_approve_and_user_cancel_leave_cancelled_state(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, approval, _ = await _pending_approval_fixture(
        session_factory, logical_id="approve-cancel"
    )

    async def cancel() -> None:
        async with session_factory() as session:
            await TaskService(session, fixture.user_id).cancel(fixture.task_id)
            await session.commit()

    async def approve() -> Any:
        return await ApprovalService(session_factory=session_factory).decide(
            approval.id, user_id=fixture.user_id, decision="approved"
        )

    await asyncio.gather(cancel(), approve(), return_exceptions=True)
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
        row = await session.get(Approval, approval.id)
        call = (
            await session.execute(
                select(ToolCallModel).where(ToolCallModel.run_id == fixture.run_id)
            )
        ).scalar_one()
    assert task is not None and task.status == "cancelled"
    assert run is not None and run.status == "cancelled"
    assert row is not None and row.status in ("approved", "rejected")
    assert call.status == "failed"
    assert await _count_events(session_factory, fixture.run_id, "tool_call_started") == 0
    assert await _count_events(session_factory, fixture.run_id, "run_cancelled") == 1


async def test_approval_is_bound_to_exact_request_hash_and_tool_call(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, approval, tool = await _pending_approval_fixture(session_factory, logical_id="binding")
    await ApprovalService(session_factory=session_factory).decide(
        approval.id, user_id=fixture.user_id, decision="approved"
    )
    service = ToolExecutionService(
        session_factory=session_factory,
        registry=ToolRegistry([tool]),
        policy=ToolExecutionPolicy(approval_supported=True),
    )
    _, _, prepared = await _prepare_approval_call(
        session_factory, fixture, logical_id="binding", tool=tool
    )
    tampered = replace(prepared, request_hash="0" * 64)
    context = ToolExecutionContext(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        step_logical_id="binding",
        plan_version=1,
    )
    with pytest.raises(ToolApprovalRequired):
        await service.execute_prepared(tampered, context=context, fence=fixture.fence)
    # A new logical tool call with the same parameters must not inherit approval.
    _, _, fresh = await _prepare_approval_call(
        session_factory, fixture, logical_id="binding-new", tool=tool
    )
    with pytest.raises(ToolApprovalRequired):
        await service.execute_prepared(fresh, context=context, fence=fixture.fence)
    assert tool.executed == 0


async def test_cancel_and_finalization_race_has_one_legal_terminal_state(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="cancel finalization race")
    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )
    outcome = await handler.run(fixture.context())
    assert outcome.stage_outcome == "verified"

    async def cancel() -> None:
        async with session_factory() as session:
            await TaskService(session, fixture.user_id).cancel(fixture.task_id)
            await session.commit()

    async def finalize() -> Any:
        return await FinalizationService(session_factory).finalize_outcome(
            fixture.context(), outcome
        )

    await asyncio.gather(cancel(), finalize(), return_exceptions=True)
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
    assert task is not None and task.status in ("completed", "cancelled")
    assert run is not None and run.status == task.status
    if task.status == "completed":
        assert task.final_answer is not None
        assert await _count_events(session_factory, fixture.run_id, "run_completed") == 1
        assert await _count_events(session_factory, fixture.run_id, "run_cancelled") == 0
    else:
        assert await _count_events(session_factory, fixture.run_id, "run_completed") == 0
        assert await _count_events(session_factory, fixture.run_id, "run_cancelled") == 1


async def test_cancel_racing_running_tool_never_overwrites_success_fact(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from app.tools.registry import build_default_registry

    fixture = await _create_run(session_factory, objective="cancel tool race")
    service = ToolExecutionService(
        session_factory=session_factory, registry=build_default_registry()
    )
    context = ToolExecutionContext(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        step_logical_id="race-step",
        plan_version=1,
    )
    prepared = await service.prepare_call(
        PlannedToolCall(
            logical_call_id="race-step",
            tool_name="calculator",
            arguments={"expression": "1+1"},
        ),
        context=context,
        fence=fixture.fence,
    )
    async with session_factory() as session:
        await session.execute(
            update(ToolCallModel)
            .where(ToolCallModel.id == prepared.tool_call_id)
            .values(status="running", started_at=func.clock_timestamp())
        )
        await session.commit()

    async def cancel() -> None:
        async with session_factory() as session:
            await TaskService(session, fixture.user_id).cancel(fixture.task_id)
            await session.commit()

    async def complete() -> Any:
        return await service.complete_call(
            prepared,
            ToolResult(outcome="succeeded", data={"value": 2}),
            context=context,
            fence=fixture.fence,
        )

    await asyncio.gather(cancel(), complete(), return_exceptions=True)
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        call = await session.get(ToolCallModel, prepared.tool_call_id)
        results = list(
            (
                await session.execute(
                    select(ToolResultModel).where(
                        ToolResultModel.tool_call_id == prepared.tool_call_id
                    )
                )
            )
            .scalars()
            .all()
        )
    assert task is not None and task.status == "cancelled"
    assert call is not None and call.status in ("completed", "uncertain")
    if call.status == "uncertain":
        assert all(result.outcome != "succeeded" for result in results)
    assert await _count_events(session_factory, fixture.run_id, "run_cancelled") == 1


async def test_concurrent_approve_and_expiry_never_approve_after_deadline(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, approval, _ = await _pending_approval_fixture(
        session_factory, logical_id="approve-expire"
    )
    async with session_factory() as session:
        await session.execute(
            update(Approval)
            .where(Approval.id == approval.id)
            .values(
                created_at=func.clock_timestamp() - text("interval '1 hour'"),
                expires_at=func.clock_timestamp() - text("interval '1 second'"),
            )
        )
        await session.commit()
    service = ApprovalService(session_factory=session_factory)
    await asyncio.gather(
        service.decide(approval.id, user_id=fixture.user_id, decision="approved"),
        service.expire_due(),
        return_exceptions=True,
    )
    async with session_factory() as session:
        row = await session.get(Approval, approval.id)
    assert row is not None and row.status == "expired"
    assert await _count_events(session_factory, fixture.run_id, "approval_approved") == 0
    assert await _count_events(session_factory, fixture.run_id, "approval_rejected") == 1


async def test_approval_timeout_resumes_to_controlled_failure_without_execution(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """04-D-2 A5: real Graph interrupt, real expiry scan, no tool execution."""
    settings = graph_settings.model_copy(update={"approval_ttl_seconds": 1})
    fixture = await _create_run(session_factory, objective="审批超时 Runtime 验收")
    tool = _ApprovalTool()
    provider = FakeProvider(
        [_response(_plan_payload([_step_payload("ask", tool_name="approval_tool", tool_args={})]))]
    )
    handler = _handler(
        graph_settings=settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
        registry=ToolRegistry([tool]),
    )

    first = await handler.run(fixture.context())
    assert first.status == "waiting_approval", first
    assert first.approval_id is not None
    assert tool.executed == 0
    approval_id = first.approval_id

    async with session_factory() as session:
        approval = await session.get(Approval, approval_id)
        call = (
            await session.execute(
                select(ToolCallModel).where(ToolCallModel.run_id == fixture.run_id)
            )
        ).scalar_one()
    assert approval is not None and approval.status == "pending"
    assert call.status == "pending"

    # Do not mutate the approval row directly: wait for its real expires_at and
    # let the formal expiry service transition it.
    await asyncio.sleep(1.2)
    expired = await ApprovalService(session_factory=session_factory).expire_due()
    assert [item.id for item in expired] == [approval_id]

    async with session_factory() as session:
        approval = await session.get(Approval, approval_id)
        call = await session.get(ToolCallModel, call.id)
    assert approval is not None and approval.status == "expired"
    assert call is not None and call.status == "pending"

    claimed = await _resume_after_decision(session_factory, fixture)
    resumed_context = _resumed_context(fixture, claimed, approval_id)
    resumed = await handler.run(resumed_context)

    assert resumed.status == "stage_completed"
    assert resumed.stage_outcome == "execution_blocked"
    assert resumed.final_answer is None
    assert tool.executed == 0

    result = await FinalizationService(session_factory).finalize_outcome(resumed_context, resumed)
    assert result.status == "committed"

    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
        call = await session.get(ToolCallModel, call.id)
        approval = await session.get(Approval, approval_id)
    assert task is not None and task.status == "failed"
    assert task.final_answer is None
    assert run is not None and run.status == "failed"
    assert call is not None and call.status == "failed"
    assert approval is not None and approval.status == "expired"

    async with session_factory() as session:
        attempts = list(
            (
                await session.execute(
                    select(ToolResultModel)
                    .where(ToolResultModel.tool_call_id == call.id)
                    .order_by(ToolResultModel.attempt_number)
                )
            )
            .scalars()
            .all()
        )
    assert len(attempts) == 1
    assert attempts[0].outcome == "failed"
    assert attempts[0].error_type == "approval_expired"

    assert await _count_events(session_factory, fixture.run_id, "approval_requested") == 1
    assert await _count_events(session_factory, fixture.run_id, "approval_approved") == 0
    assert await _count_events(session_factory, fixture.run_id, "approval_rejected") == 1
    assert await _count_events(session_factory, fixture.run_id, "tool_call_started") == 0
    assert await _count_events(session_factory, fixture.run_id, "run_failed") == 1
    assert await _count_events(session_factory, fixture.run_id, "run_completed") == 0


async def test_new_generation_recovers_from_lost_checkpoint_without_rerunning_tools(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
    engine: AsyncEngine,
) -> None:
    """04-D-2 A6: complete tool evidence survives checkpoint loss and takeover."""
    fixed = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    clock_calls = 0

    def clock() -> datetime:
        nonlocal clock_calls
        clock_calls += 1
        return fixed

    from app.tools.current_time import CurrentTimeTool

    registry = ToolRegistry([CalculatorTool(), CurrentTimeTool(clock=clock)])
    fixture = await _create_run(session_factory, objective="跨节点恢复验收")
    provider = FakeProvider(
        [
            _response(
                _plan_payload(
                    [
                        _step_payload("calc", tool_args={"expression": "(128*36)+579"}),
                        _step_payload(
                            "clock",
                            tool_name="get_current_time",
                            tool_args={"timezone": "UTC"},
                            depends_on=["calc"],
                        ),
                    ]
                )
            )
        ]
    )
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
        registry=registry,
    )
    first = await handler.run(fixture.context())
    assert first.status == "stage_completed" and first.stage_outcome == "verified"
    assert clock_calls == 1

    calls_before = await _calls(session_factory, fixture.run_id)
    results_before = [await _results(session_factory, call.id) for call in calls_before]
    assert [call.tool_name for call in calls_before] == ["calculator", "get_current_time"]
    assert await _count_events(session_factory, fixture.run_id, "budget_initialized") == 1
    reserved_before = await _count_events(session_factory, fixture.run_id, "llm_attempt_reserved")
    confirmed_before = await _count_events(session_factory, fixture.run_id, "llm_attempt_confirmed")

    # Window A: business tool results are committed, but every checkpoint is lost.
    await _delete_checkpoints(engine, fixture.thread_id)
    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE execution_runs SET lease_expires_at = clock_timestamp() "
                "- interval '5 seconds' WHERE id = :id"
            ),
            {"id": fixture.run_id},
        )
        await session.commit()
    async with session_factory() as session:
        fence = await ExecutionRunRepository(session).acquire_lease(
            fixture.run_id, owner="recovery-worker", ttl_seconds=60
        )
        assert fence is not None
        await session.commit()
    assert fence.generation > fixture.fence.generation

    recovered_context = ExecutionContext(
        run_id=fixture.run_id,
        task_id=fixture.task_id,
        user_id=fixture.user_id,
        instance_id=fence.owner,
        fence=fence,
        shutdown_event=fixture.shutdown_event,
    )

    second_provider = FakeProvider([])
    recovered_handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=second_provider,
        registry=registry,
    )
    recovered = await recovered_handler.run(recovered_context)

    assert recovered.status == "stage_completed"
    assert recovered.stage_outcome == "verified"
    assert second_provider.requests == []
    assert clock_calls == 1

    calls_after = await _calls(session_factory, fixture.run_id)
    assert [call.id for call in calls_after] == [call.id for call in calls_before]
    assert [call.status for call in calls_after] == ["completed", "completed"]
    for call, before in zip(calls_after, results_before, strict=True):
        assert len(await _results(session_factory, call.id)) == len(before)

    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
        task = await session.get(Task, fixture.task_id)
        steps = list(
            (
                await session.execute(
                    select(ExecutionStep)
                    .where(ExecutionStep.run_id == fixture.run_id)
                    .order_by(ExecutionStep.step_index)
                )
            )
            .scalars()
            .all()
        )
    assert run is not None
    assert run.status == "running"
    assert run.execution_owner == "recovery-worker"
    assert run.lease_generation == fence.generation
    assert task is not None and task.status == "running"
    assert all(step.status == "completed" for step in steps)
    assert await _count_events(session_factory, fixture.run_id, "budget_initialized") == 1
    assert (
        await _count_events(session_factory, fixture.run_id, "llm_attempt_reserved")
        == reserved_before
    )
    assert (
        await _count_events(session_factory, fixture.run_id, "llm_attempt_confirmed")
        == confirmed_before
    )
    assert await _count_events(session_factory, fixture.run_id, "run_completed") == 0
    assert await _count_events(session_factory, fixture.run_id, "run_failed") == 0


async def test_invalid_replan_outcome_finalizes_to_failed_without_success(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """E-5: the graph-external Finalization commits the invalid replan outcome."""
    fixture = await _create_run(session_factory, objective="非法重规划终态提交")
    provider = FakeProvider(
        [
            _response(_plan_payload([_step_payload("bad", tool_args={"expression": "1/0"})])),
            # Replanner candidate is valid JSON but names an unknown tool.
            _response(
                _plan_payload([_step_payload("ghost", tool_name="ghost_tool", tool_args={})])
            ),
        ]
    )
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )

    outcome = await handler.run(fixture.context())
    assert outcome.stage_outcome == "invalid_plan"
    assert outcome.final_answer is None
    assert len(provider.requests) == 2
    # The Graph itself must not write a terminal state; Finalization does it.
    assert await _count_events(session_factory, fixture.run_id, "run_failed") == 0
    assert await _count_events(session_factory, fixture.run_id, "run_completed") == 0

    result = await FinalizationService(session_factory).finalize_outcome(fixture.context(), outcome)
    assert result.status == "committed"

    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
        steps = list(
            (
                await session.execute(
                    select(ExecutionStep)
                    .where(ExecutionStep.run_id == fixture.run_id)
                    .order_by(ExecutionStep.step_index)
                )
            )
            .scalars()
            .all()
        )
    assert task is not None and task.status == "failed"
    assert task.final_answer is None
    assert task.failure_reason is not None and "invalid_replan" in task.failure_reason
    assert run is not None and run.status == "failed"
    assert [step.logical_id for step in steps] == ["bad"]
    assert [step.plan_version for step in steps] == [1]
    assert steps[0].status == "failed"
    assert len(await _calls(session_factory, fixture.run_id)) == 1
    assert await _count_events(session_factory, fixture.run_id, "plan_updated") == 0
    assert await _count_events(session_factory, fixture.run_id, "run_failed") == 1
    assert await _count_events(session_factory, fixture.run_id, "run_completed") == 0
