"""Batch 03-D real PostgreSQL 16 acceptance (no real Qwen calls).

Checks approval interrupt/resume, terminal finalization, rejection, cancellation,
stale tool reconciliation, recovery scan and final-checkpoint supplement.

Usage:
    uv run python scripts/verify_batch03d_approval_recovery.py
"""

from __future__ import annotations

import asyncio
import sys
import time
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any

if sys.platform == "win32":
    _selector_policy = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
    if _selector_policy is not None:
        asyncio.set_event_loop_policy(_selector_policy())

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from pydantic import BaseModel, ConfigDict  # noqa: E402
from scripts.verify_batch03b_agent_graph import (  # noqa: E402
    AcceptanceReport,
    RunFixture,
    _create_run,
    _create_temp_database,
    _drop_temp_database,
    _events,
    _handler,
    _plan_payload,
    _response,
    _run_module,
    _step_payload,
)
from sqlalchemy import func, select, text, update  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.agent.checkpoint import CheckpointManager  # noqa: E402
from app.agent.coordinator import ExecutionCoordinator  # noqa: E402
from app.agent.manager import ExecutionContext, ExecutionOutcome  # noqa: E402
from app.agent.plan_store import PlanIdentity  # noqa: E402
from app.agent.recovery import RecoveryService  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.core.database import Database  # noqa: E402
from app.core.exceptions import InvalidStateError  # noqa: E402
from app.models.approval import Approval  # noqa: E402
from app.models.execution_run import ExecutionRun  # noqa: E402
from app.models.task import Task  # noqa: E402
from app.models.task_event import TaskEvent  # noqa: E402
from app.models.tool_call import ToolCall  # noqa: E402
from app.providers.fake import FakeProvider  # noqa: E402
from app.repositories.execution_run import (  # noqa: E402
    ClaimedRun,
    ExecutionRunRepository,
)
from app.repositories.user import UserRepository  # noqa: E402
from app.services.approval import ApprovalService  # noqa: E402
from app.services.finalization import FinalizationService  # noqa: E402
from app.services.run import RunStateService  # noqa: E402
from app.services.task import TaskService  # noqa: E402
from app.services.tool_execution import (  # noqa: E402
    PlannedToolCall,
    ToolExecutionContext,
    ToolExecutionPolicy,
    ToolExecutionService,
)
from app.tools.base import BaseTool  # noqa: E402
from app.tools.registry import ToolRegistry  # noqa: E402
from app.tools.schemas import ToolContext, ToolDefinition, ToolResult  # noqa: E402


class _EmptyParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _ApprovalTool(BaseTool):
    parameter_model = _EmptyParams

    def __init__(self) -> None:
        self.executed = 0
        self._definition = ToolDefinition(
            name="approval_tool",
            description="审批验收工具",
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


class _AcceptanceAdmission:
    def __init__(self) -> None:
        self.started: list[tuple[ClaimedRun, dict[str, Any] | None]] = []
        self.used = 0
        self.releases = 0

    async def try_acquire_execution_slot(self) -> bool:
        self.used += 1
        return True

    def release_execution_slot(self) -> None:
        self.releases += 1
        self.used -= 1

    async def start_with_slot(self, claimed: ClaimedRun, resume: dict[str, Any] | None) -> bool:
        self.started.append((claimed, resume))
        return True


class _ControlledAdmission:
    def __init__(self, *, allow: bool) -> None:
        self.allow = allow
        self.started: list[ClaimedRun] = []
        self.releases = 0

    async def try_acquire_execution_slot(self) -> bool:
        return self.allow

    def release_execution_slot(self) -> None:
        self.releases += 1

    async def start_with_slot(self, claimed: ClaimedRun, resume: dict[str, Any] | None) -> bool:
        if not self.allow:
            return False
        self.started.append(claimed)
        return True


class _FaultSession(AsyncSession):
    """Faults only the caller-visible result of a real PostgreSQL COMMIT."""

    fault: str = "none"

    async def commit(self) -> None:
        if _FaultSession.fault == "before":
            raise ConnectionError("injected failure before PostgreSQL COMMIT")
        await super().commit()
        if _FaultSession.fault == "after":
            raise ConnectionError("injected failure after PostgreSQL COMMIT")


async def _approval_run(
    *,
    settings: Settings,
    sessions: Any,
    checkpoints: CheckpointManager,
    report: AcceptanceReport,
    approve: bool,
) -> tuple[RunFixture, ExecutionContext, ExecutionOutcome]:
    fixture = await _create_run(sessions, "approval acceptance")
    tool = _ApprovalTool()
    provider = FakeProvider(
        [_response(_plan_payload([_step_payload("ask", tool_name="approval_tool", tool_args={})]))]
    )
    handler = _handler(
        settings=settings,
        sessions=sessions,
        checkpoints=checkpoints,
        provider=provider,
        registry=ToolRegistry([tool]),
    )
    first = await handler.run(fixture.context())
    assert first.status == "waiting_approval" and first.approval_id is not None
    assert tool.executed == 0

    async with sessions() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
        task = await session.get(Task, fixture.task_id)
        approval = await session.get(Approval, first.approval_id)
        call = (
            await session.execute(select(ToolCall).where(ToolCall.run_id == fixture.run_id))
        ).scalar_one()
    assert run is not None and run.status == "waiting_approval"
    assert task is not None and task.status == "waiting_approval"
    assert approval is not None and approval.status == "pending"
    assert call.status == "pending"
    event_types = [event.event_type for event in await _events(sessions, fixture.run_id)]
    assert "approval_requested" in event_types
    assert "tool_call_started" not in event_types
    report.ok("approval: interrupt persists waiting state without executing the tool")

    decision = await ApprovalService(session_factory=sessions).decide(
        first.approval_id,
        user_id=fixture.user_id,
        decision="approved" if approve else "rejected",
    )
    assert decision.status == ("approved" if approve else "rejected")

    async with sessions() as session:
        await session.execute(
            text(
                "UPDATE execution_runs SET lease_expires_at = clock_timestamp() "
                "- interval '5 seconds' WHERE id = :id"
            ),
            {"id": fixture.run_id},
        )
        await session.commit()
    async with sessions() as session:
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
    assert await RunStateService(sessions).begin_execution(claimed, resume_reason="approval")
    context = ExecutionContext(
        run_id=fixture.run_id,
        task_id=fixture.task_id,
        user_id=fixture.user_id,
        instance_id=fence.owner,
        fence=fence,
        shutdown_event=asyncio.Event(),
        resume={"approval_id": str(first.approval_id)},
    )
    outcome = await handler.run(context)
    if approve:
        assert outcome.status == "stage_completed" and outcome.stage_outcome == "verified"
        assert tool.executed == 1
        report.ok("approval: approved resume executes the tool exactly once")
    else:
        assert outcome.stage_outcome == "execution_blocked"
        assert tool.executed == 0
        report.ok("approval: rejected resume never executes the tool")
    return fixture, context, outcome


async def _finalization_checks(
    *,
    settings: Settings,
    sessions: Any,
    checkpoints: CheckpointManager,
    report: AcceptanceReport,
) -> None:
    fixture, context, outcome = await _approval_run(
        settings=settings,
        sessions=sessions,
        checkpoints=checkpoints,
        report=report,
        approve=True,
    )
    finalization = FinalizationService(sessions)
    result = await finalization.finalize_outcome(context, outcome)
    assert result.status == "committed"
    repeat = await finalization.finalize_outcome(context, outcome)
    assert repeat.status == "already_terminal"
    async with sessions() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
    assert task is not None and task.status == "completed" and task.final_answer
    assert run is not None and run.status == "completed" and run.execution_owner is None
    event_types = [event.event_type for event in await _events(sessions, fixture.run_id)]
    assert event_types.count("run_completed") == 1
    report.ok("finalization: verified checkpoint commits Task/Run terminal state once")

    rejected_fixture, rejected_context, rejected_outcome = await _approval_run(
        settings=settings,
        sessions=sessions,
        checkpoints=checkpoints,
        report=report,
        approve=False,
    )
    rejected = await finalization.finalize_outcome(rejected_context, rejected_outcome)
    assert rejected.status == "committed"
    async with sessions() as session:
        task = await session.get(Task, rejected_fixture.task_id)
        run = await session.get(ExecutionRun, rejected_fixture.run_id)
    assert task is not None and task.status == "failed"
    assert run is not None and run.status == "failed"
    report.ok("finalization: rejected approval becomes a controlled failed terminal state")


async def _cancel_check(
    *,
    sessions: Any,
    report: AcceptanceReport,
) -> None:
    fixture = await _create_run(sessions, "cancel acceptance")
    service = ToolExecutionService(
        session_factory=sessions,
        registry=ToolRegistry([_ApprovalTool()]),
        policy=ToolExecutionPolicy(approval_supported=True),
    )
    context = ToolExecutionContext(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        step_logical_id="cancel-step",
        plan_version=1,
    )
    prepared = await service.prepare_call(
        PlannedToolCall(logical_call_id="cancel-step", tool_name="approval_tool", arguments={}),
        context=context,
        fence=fixture.fence,
    )
    approval = await ApprovalService(session_factory=sessions).ensure_pending(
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
        title="审批",
        description="取消验收",
        step_logical_id="cancel-step",
    )
    async with sessions() as session:
        await TaskService(session, fixture.user_id).cancel(fixture.task_id)
        await session.commit()
    async with sessions() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
        call = await session.get(ToolCall, prepared.tool_call_id)
        row = await session.get(Approval, approval.id)
    assert run is not None and run.status == "cancelled"
    assert call is not None and call.status == "failed"
    assert row is not None and row.status == "rejected"
    report.ok("cancellation: Run cancelled, approval rejected, pending tool failed")


async def _recovery_check(
    *,
    settings: Settings,
    sessions: Any,
    report: AcceptanceReport,
) -> None:
    fixture = await _create_run(sessions, "recovery acceptance")
    tool = _ApprovalTool()
    service = ToolExecutionService(
        session_factory=sessions,
        registry=ToolRegistry([tool]),
        policy=ToolExecutionPolicy(approval_supported=True),
    )
    context = ToolExecutionContext(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        step_logical_id="recovery-step",
        plan_version=1,
    )
    prepared = await service.prepare_call(
        PlannedToolCall(logical_call_id="recovery-step", tool_name="approval_tool", arguments={}),
        context=context,
        fence=fixture.fence,
    )
    approvals = ApprovalService(session_factory=sessions)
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
        title="审批",
        description="恢复验收",
        step_logical_id="recovery-step",
    )
    await approvals.decide(approval.id, user_id=fixture.user_id, decision="approved")
    async with sessions() as session:
        await session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == fixture.run_id)
            .values(lease_expires_at=func.clock_timestamp() - text("interval '5 seconds'"))
        )
        await session.commit()
    admission = _AcceptanceAdmission()
    await RecoveryService(
        settings=settings,
        session_factory=sessions,
        instance_id="recovery-acceptance",
        approvals=approvals,
        admission=admission,
    ).scan_once()
    resumed = [item for item in admission.started if item[0].run_id == fixture.run_id]
    assert len(resumed) == 1 and resumed[0][1] is not None
    assert resumed[0][1]["status"] == "approved"
    report.ok("recovery: decided approval is taken over with a new lease generation")


async def _stale_tool_check(
    *,
    sessions: Any,
    report: AcceptanceReport,
) -> None:
    fixture = await _create_run(sessions, "stale tool acceptance")
    service = ToolExecutionService(
        session_factory=sessions,
        registry=ToolRegistry([_ApprovalTool()]),
        policy=ToolExecutionPolicy(approval_supported=True),
    )
    context = ToolExecutionContext(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        step_logical_id="stale-step",
        plan_version=1,
    )
    prepared = await service.prepare_call(
        PlannedToolCall(logical_call_id="stale-step", tool_name="approval_tool", arguments={}),
        context=context,
        fence=fixture.fence,
    )
    async with sessions() as session:
        await session.execute(
            update(ToolCall)
            .where(ToolCall.id == prepared.tool_call_id)
            .values(status="running", started_at=func.clock_timestamp())
        )
        await session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == fixture.run_id)
            .values(lease_expires_at=func.clock_timestamp() - text("interval '5 seconds'"))
        )
        await session.commit()
    async with sessions() as session:
        fence = await ExecutionRunRepository(session).acquire_lease(
            fixture.run_id, owner="takeover", ttl_seconds=60
        )
        assert fence is not None
        await session.commit()
    await service.reconcile_stale_running(context=context, fence=fence)
    async with sessions() as session:
        call = await session.get(ToolCall, prepared.tool_call_id)
    assert call is not None and call.status == "uncertain"
    event_types = [event.event_type for event in await _events(sessions, fixture.run_id)]
    assert "tool_call_uncertain" in event_types
    report.ok("reconciliation: stale running tool becomes uncertain, never failed")


async def _verified_outcome(
    *,
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    checkpoints: CheckpointManager,
    objective: str,
) -> tuple[RunFixture, ExecutionOutcome, FakeProvider]:
    fixture = await _create_run(sessions, objective)
    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    handler = _handler(
        settings=settings,
        sessions=sessions,
        checkpoints=checkpoints,
        provider=provider,
    )
    outcome = await handler.run(fixture.context())
    assert outcome.status == "stage_completed" and outcome.stage_outcome == "verified"
    return fixture, outcome, provider


async def _slot_before_lease_check(
    *,
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    report: AcceptanceReport,
) -> None:
    fixture = await _create_run(sessions, "recovery slot acceptance")
    async with sessions() as session:
        await session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == fixture.run_id)
            .values(lease_expires_at=func.clock_timestamp() - text("interval '5 seconds'"))
        )
        await session.commit()
    async with sessions() as session:
        before = (
            await session.execute(
                select(
                    ExecutionRun.execution_owner,
                    ExecutionRun.lease_generation,
                    ExecutionRun.lease_expires_at,
                ).where(ExecutionRun.id == fixture.run_id)
            )
        ).one()
    admission = _ControlledAdmission(allow=False)
    recovery = RecoveryService(
        settings=settings,
        session_factory=sessions,
        instance_id="recovery-acceptance",
        approvals=ApprovalService(session_factory=sessions),
        admission=admission,
    )
    await recovery.scan_once()
    assert not admission.started
    async with sessions() as session:
        after = (
            await session.execute(
                select(
                    ExecutionRun.execution_owner,
                    ExecutionRun.lease_generation,
                    ExecutionRun.lease_expires_at,
                ).where(ExecutionRun.id == fixture.run_id)
            )
        ).one()
    assert after == before
    admission.allow = True
    await recovery.scan_once()
    assert len(admission.started) == 1 and admission.started[0].run_id == fixture.run_id
    async with sessions() as session:
        taken = (
            await session.execute(
                select(ExecutionRun.execution_owner, ExecutionRun.lease_generation).where(
                    ExecutionRun.id == fixture.run_id
                )
            )
        ).one()
    assert taken.execution_owner == "recovery-acceptance"
    assert taken.lease_generation == before.lease_generation + 1
    report.ok("recovery: no lease change when no local slot; slot release then takeover")


async def _commit_ambiguity_check(
    *,
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    checkpoints: CheckpointManager,
    report: AcceptanceReport,
) -> None:
    engine = create_async_engine(settings.database_url, pool_size=2, max_overflow=2)
    fault_factory = async_sessionmaker(engine, expire_on_commit=False, class_=_FaultSession)
    try:
        fixture, outcome, provider = await _verified_outcome(
            settings=settings,
            sessions=sessions,
            checkpoints=checkpoints,
            objective="commit before acceptance",
        )
        _FaultSession.fault = "before"
        service = FinalizationService(fault_factory)
        before = await service.finalize_outcome(fixture.context(), outcome)
        assert before.status == "retryable"
        async with sessions() as session:
            task = await session.get(Task, fixture.task_id)
            run = await session.get(ExecutionRun, fixture.run_id)
            completed = await _count_events(sessions, fixture.run_id, "run_completed")
        assert task is not None and task.status == "running" and task.final_answer is None
        assert run is not None and run.status == "running"
        assert completed == 0

        _FaultSession.fault = "none"
        retried = await service.finalize_outcome(fixture.context(), outcome)
        assert retried.status == "committed"
        assert len(provider.requests) == 1
        report.ok("terminal: real COMMIT failure before commit rolls back and retry succeeds")

        fixture, outcome, provider = await _verified_outcome(
            settings=settings,
            sessions=sessions,
            checkpoints=checkpoints,
            objective="commit after acceptance",
        )
        _FaultSession.fault = "after"
        ambiguous = await service.finalize_outcome(fixture.context(), outcome)
        assert ambiguous.status == "retryable"
        async with sessions() as session:
            task = await session.get(Task, fixture.task_id)
            run = await session.get(ExecutionRun, fixture.run_id)
        assert task is not None and task.status == "completed" and task.final_answer
        assert run is not None and run.status == "completed"
        original_answer = task.final_answer
        _FaultSession.fault = "none"
        repeated = await service.finalize_outcome(
            fixture.context(), replace(outcome, final_answer="different answer")
        )
        assert repeated.status == "already_terminal"
        async with sessions() as session:
            task = await session.get(Task, fixture.task_id)
            completed = await _count_events(sessions, fixture.run_id, "run_completed")
        assert task is not None and task.final_answer == original_answer
        assert completed == 1 and len(provider.requests) == 1
        report.ok("terminal: COMMIT succeeded but caller saw error; retry is idempotent")
    finally:
        _FaultSession.fault = "none"
        await engine.dispose()


async def _permanent_conflict_check(
    *,
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    checkpoints: CheckpointManager,
    report: AcceptanceReport,
) -> None:
    fixture, outcome, provider = await _verified_outcome(
        settings=settings,
        sessions=sessions,
        checkpoints=checkpoints,
        objective="permanent conflict acceptance",
    )
    async with sessions() as session:
        event = (
            await session.execute(
                select(TaskEvent).where(
                    TaskEvent.run_id == fixture.run_id,
                    TaskEvent.event_type == "verification_completed",
                )
            )
        ).scalar_one()
        event.event_data = {**event.event_data, "input_fingerprint": "0" * 64}
        await session.commit()

    service = FinalizationService(sessions)
    blocked = await service.finalize_outcome(fixture.context(), outcome)
    assert blocked.status == "blocked"
    async with sessions() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
        failed_event = (
            await session.execute(
                select(TaskEvent).where(
                    TaskEvent.run_id == fixture.run_id,
                    TaskEvent.event_type == "run_failed",
                )
            )
        ).scalar_one()
    assert task is not None and task.status == "failed" and task.final_answer is None
    assert task.failure_reason is not None
    assert task.failure_reason.startswith("finalization_blocked:")
    assert run is not None and run.status == "failed"
    assert failed_event.event_data.get("blocked_permanent") is True
    assert await _count_events(sessions, fixture.run_id, "run_completed") == 0
    assert await _count_events(sessions, fixture.run_id, "run_failed") == 1

    admission = _ControlledAdmission(allow=True)
    recovery = RecoveryService(
        settings=settings,
        session_factory=sessions,
        instance_id="recovery-acceptance",
        approvals=ApprovalService(session_factory=sessions),
        admission=admission,
    )
    await recovery.scan_once()
    repeated = await service.finalize_outcome(fixture.context(), outcome)
    assert repeated.status == "already_terminal" and not admission.started
    assert await _count_events(sessions, fixture.run_id, "run_failed") == 1
    assert len(provider.requests) == 1
    report.ok("permanent conflict: durable failed terminal, no retry loop, no rerun")


async def _cancel_terminal_race_check(
    *,
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    checkpoints: CheckpointManager,
    report: AcceptanceReport,
) -> None:
    fixture, outcome, _provider = await _verified_outcome(
        settings=settings,
        sessions=sessions,
        checkpoints=checkpoints,
        objective="cancel terminal race acceptance",
    )
    service = FinalizationService(sessions)

    async def finalize() -> Any:
        return await service.finalize_outcome(fixture.context(), outcome)

    async def cancel() -> str:
        async with sessions() as session:
            try:
                await TaskService(session, fixture.user_id).cancel(fixture.task_id)
                await session.commit()
                return "cancelled"
            except InvalidStateError:
                await session.rollback()
                return "not_cancellable"

    results = await asyncio.gather(finalize(), cancel(), return_exceptions=True)
    assert not any(isinstance(result, BaseException) for result in results)
    async with sessions() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
    assert task is not None and run is not None
    assert task.status == run.status and task.status in ("completed", "cancelled")
    completed = await _count_events(sessions, fixture.run_id, "run_completed")
    cancelled = await _count_events(sessions, fixture.run_id, "run_cancelled")
    assert (completed, cancelled) in ((1, 0), (0, 1))
    report.ok("race: cancellation and terminal commit serialize, never both")


async def _auto_scheduling_check(
    *,
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    checkpoints: CheckpointManager,
    report: AcceptanceReport,
) -> None:
    async with sessions() as session:
        user = await UserRepository(session).create(
            email=f"verify-{uuid.uuid4().hex}@example.com",
            password_hash="h",
            nickname=None,
        )
        task = Task(user_id=user.id, objective="auto scheduling acceptance", status="pending")
        session.add(task)
        await session.flush()
        run = ExecutionRun(
            task_id=task.id,
            run_number=1,
            thread_id=f"tf-{task.id}-{uuid.uuid4()}",
            status="pending",
        )
        session.add(run)
        await session.flush()
        task_id, run_id = task.id, run.id
        await session.commit()

    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    handler = _handler(
        settings=settings,
        sessions=sessions,
        checkpoints=checkpoints,
        provider=provider,
    )
    coordinator = ExecutionCoordinator(
        settings=settings.model_copy(
            update={
                "dispatcher_interval_seconds": 0.05,
                "max_concurrent_tasks": 2,
                "shutdown_timeout_seconds": 10,
            }
        ),
        session_factory=sessions,
        handler=handler,
        finalization=FinalizationService(sessions),
    )
    await coordinator.start()
    try:
        deadline = time.monotonic() + 20
        while True:
            async with sessions() as session:
                current = await session.get(Task, task_id)
            assert current is not None
            if current.status in ("completed", "failed", "cancelled"):
                break
            assert time.monotonic() < deadline, "auto scheduling did not reach a terminal state"
            await asyncio.sleep(0.05)
        shutdown = await coordinator.stop()
    finally:
        await coordinator.stop()
    assert shutdown.clean
    assert current.status == "completed" and current.final_answer
    async with sessions() as session:
        run = await session.get(ExecutionRun, run_id)
    assert run is not None and run.status == "completed" and run.execution_owner is None
    assert await _count_events(sessions, run_id, "run_completed") == 1
    assert len(provider.requests) == 1
    report.ok("runtime: dispatcher claims pending Run and commits verified terminal once")


async def _count_events(
    sessions: async_sessionmaker[AsyncSession], run_id: uuid.UUID, event_type: str
) -> int:
    return len(
        [event for event in await _events(sessions, run_id) if event.event_type == event_type]
    )


async def main() -> int:
    base_settings = Settings()
    report = AcceptanceReport()
    temp_name: str | None = None
    database: Database | None = None
    checkpoints: CheckpointManager | None = None
    try:
        temp_name, temp_url = await _create_temp_database(base_settings)
        print(f"INFO temporary database created: {temp_name}")
        _run_module("alembic", "upgrade", "head", database_url=temp_url)
        _run_module("app.agent.checkpoint_cli", "setup", database_url=temp_url)
        settings = base_settings.model_copy(
            update={
                "database_url": temp_url,
                "checkpoint_pool_min_size": 1,
                "checkpoint_pool_max_size": 4,
                "checkpoint_lock_timeout_seconds": 5,
                "checkpoint_statement_timeout_seconds": 30,
                "runtime_enabled": False,
            }
        )
        database = Database(settings)
        await database.check()
        async with database.engine.connect() as connection:
            version = (await connection.execute(text("show server_version"))).scalar_one()
        report.ok(f"database: PostgreSQL reachable, version={version}")
        checkpoints = CheckpointManager(settings)
        await checkpoints.start()
        sessions = database.session_factory
        await _finalization_checks(
            settings=settings, sessions=sessions, checkpoints=checkpoints, report=report
        )
        await _cancel_check(sessions=sessions, report=report)
        await _recovery_check(settings=settings, sessions=sessions, report=report)
        await _stale_tool_check(sessions=sessions, report=report)
        await _slot_before_lease_check(settings=settings, sessions=sessions, report=report)
        await _commit_ambiguity_check(
            settings=settings, sessions=sessions, checkpoints=checkpoints, report=report
        )
        await _permanent_conflict_check(
            settings=settings, sessions=sessions, checkpoints=checkpoints, report=report
        )
        await _cancel_terminal_race_check(
            settings=settings, sessions=sessions, checkpoints=checkpoints, report=report
        )
        await _auto_scheduling_check(
            settings=settings, sessions=sessions, checkpoints=checkpoints, report=report
        )
        report.ok(f"acceptance checks passed: {len(report.checks)}")
        return 0
    except Exception as exc:  # noqa: BLE001 - acceptance script must fail clearly
        print(f"FAIL {type(exc).__name__}: {exc}")
        return 1
    finally:
        if checkpoints is not None:
            await checkpoints.close()
        if database is not None:
            await database.dispose()
        if temp_name is not None:
            await _drop_temp_database(base_settings, temp_name)
            print(f"INFO temporary database dropped: {temp_name}")


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
