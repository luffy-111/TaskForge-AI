"""Graph-external terminal commit (Batch 03-D).

The graph never writes Task/Run terminal state. After the final checkpoint is
durable, this service re-reads the business database inside one transaction and
commits the terminal state only when the persisted facts still justify it.

A checkpoint lag, stale plan version, changed evidence, missing/late semantic
verification, a cancelled Task, or a lost lease all reject the commit. Commit
errors are reported as retryable rather than guessed; RecoveryService retries
the idempotent terminal补写 after re-acquiring the lease.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.manager import ExecutionContext, ExecutionOutcome
from app.agent.plan_store import PlanIdentity
from app.agent.stage import StageOutcome
from app.agent.verification import (
    DeterministicVerifier,
    VerificationReport,
    collect_verification_facts,
    verification_fingerprint,
)
from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.models.task_event import TaskEvent
from app.models.tool_call import ToolCall as ToolCallModel
from app.models.tool_result import ToolResult as ToolResultModel
from app.repositories.task_event import TaskEventRepository
from app.services.execution_authorization import lock_active_user_for_execution
from app.services.message_bridge import FinalMessageConflictError, MessageBridge

FinalizationStatus = Literal[
    "committed",
    "already_terminal",
    "waiting",
    "blocked",
    "rejected",
    "retryable",
]

MAX_FINAL_ANSWER_CHARS = 32_000
FAILURE_STAGES = frozenset(
    {
        "verification_failed",
        "invalid_plan",
        "replan_exhausted",
        "budget_exhausted",
        "deadline_exceeded",
        "execution_blocked",
        "incomplete",
    }
)
# A verified outcome whose persisted facts can no longer justify success is a
# permanent consistency conflict, not a transient infrastructure failure.
PERMANENT_CONFLICT_PREFIXES: tuple[str, ...] = (
    "plan_version_changed",
    "deterministic_verification_failed",
    "verification_event_missing",
    "verification_fingerprint_changed",
    "verification_report_invalid",
    "verification_report_not_passed",
    "verification_evidence_invalid",
    "verification_current_step_evidence_missing",
    "verification_tool_evidence_missing",
    "execution_deadline_missing",
    "verification_after_deadline",
)


@dataclass(frozen=True)
class FinalizationResult:
    status: FinalizationStatus
    reason: str | None = None
    plan_version: int | None = None

    @property
    def terminal(self) -> bool:
        return self.status in ("committed", "already_terminal", "blocked")


class FinalizationService:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory
        self._verifier = DeterministicVerifier(session_factory)

    async def finalize_outcome(
        self, context: ExecutionContext, outcome: ExecutionOutcome
    ) -> FinalizationResult:
        if outcome.status == "waiting_approval":
            return FinalizationResult(status="waiting")
        if outcome.status == "stage_completed":
            if outcome.stage_outcome == "verified":
                if not outcome.final_answer or outcome.plan_version is None:
                    return await self.finalize_failure(
                        context,
                        stage_outcome="execution_blocked",
                        failure_reason="verified_outcome_missing_answer_or_version",
                    )
                return await self.finalize_success(
                    context,
                    final_answer=outcome.final_answer,
                    plan_version=outcome.plan_version,
                )
            if outcome.stage_outcome in FAILURE_STAGES:
                return await self.finalize_failure(
                    context,
                    stage_outcome=outcome.stage_outcome,
                    failure_reason=outcome.failure_reason or f"graph_stage_{outcome.stage_outcome}",
                )
            return FinalizationResult(status="rejected", reason="unknown_stage_outcome")
        if outcome.status == "failed":
            return await self.finalize_failure(
                context,
                stage_outcome="execution_blocked",
                failure_reason=outcome.failure_reason or "execution_handler_failed",
            )
        return FinalizationResult(status="rejected", reason="legacy_outcome_not_finalizable")

    async def finalize_success(
        self,
        context: ExecutionContext,
        *,
        final_answer: str,
        plan_version: int,
    ) -> FinalizationResult:
        answer = final_answer.strip()
        if not answer or len(answer) > MAX_FINAL_ANSWER_CHARS:
            return await self.finalize_failure(
                context,
                stage_outcome="execution_blocked",
                failure_reason="invalid_final_answer",
            )
        try:
            async with self._session_factory() as session:
                locked = await self._lock_terminal(session, context)
                if locked is None:
                    return FinalizationResult(status="rejected", reason="task_or_run_missing")
                task, run, db_now = locked
                existing = self._terminal_state(task, run)
                if existing is not None:
                    return existing
                if (
                    task.status != "running"
                    or run.status != "running"
                    or not self._lease_valid(context, run, db_now)
                ):
                    return FinalizationResult(
                        status="rejected",
                        reason=f"non_running_or_stale_state:{task.status}/{run.status}",
                    )
                identity = PlanIdentity(
                    task_id=context.task_id,
                    run_id=context.run_id,
                    user_id=context.user_id,
                    fence=context.fence,
                )
                facts = await collect_verification_facts(session, identity)
                if facts.plan_version != plan_version:
                    return await self._blocked(
                        session, context, task, run, db_now, "plan_version_changed", plan_version
                    )
                deterministic = self._verifier.verify_facts(facts)
                if not deterministic.data_passed:
                    return await self._blocked(
                        session,
                        context,
                        task,
                        run,
                        db_now,
                        f"deterministic_verification_failed:{deterministic.status}",
                        facts.plan_version,
                    )
                fingerprint = verification_fingerprint(facts)
                event = await self._verification_event(session, run.id, plan_version)
                if event is None:
                    return await self._blocked(
                        session,
                        context,
                        task,
                        run,
                        db_now,
                        "verification_event_missing",
                        plan_version,
                    )
                data = event.event_data if isinstance(event.event_data, dict) else {}
                if data.get("input_fingerprint") != fingerprint:
                    return await self._blocked(
                        session,
                        context,
                        task,
                        run,
                        db_now,
                        "verification_fingerprint_changed",
                        plan_version,
                    )
                raw_report = data.get("report")
                try:
                    report = VerificationReport.model_validate(raw_report)
                except Exception:  # noqa: BLE001 - 损坏报告不得当作成功
                    return await self._blocked(
                        session,
                        context,
                        task,
                        run,
                        db_now,
                        "verification_report_invalid",
                        plan_version,
                    )
                if not (report.passed and report.semantic_checked and report.status == "passed"):
                    return await self._blocked(
                        session,
                        context,
                        task,
                        run,
                        db_now,
                        "verification_report_not_passed",
                        plan_version,
                    )
                issues = deterministic.catalog.validate(report.evidence, require_success=True)
                if issues:
                    return await self._blocked(
                        session,
                        context,
                        task,
                        run,
                        db_now,
                        "verification_evidence_invalid:" + "; ".join(issues[:3]),
                        plan_version,
                    )
                current_ids = {str(step.id) for step in facts.steps}
                if not any(ref.kind == "step" and ref.id in current_ids for ref in report.evidence):
                    return await self._blocked(
                        session,
                        context,
                        task,
                        run,
                        db_now,
                        "verification_current_step_evidence_missing",
                        plan_version,
                    )
                if any(step.tool_name is not None for step in facts.steps) and not any(
                    ref.kind == "tool_result" for ref in report.evidence
                ):
                    return await self._blocked(
                        session,
                        context,
                        task,
                        run,
                        db_now,
                        "verification_tool_evidence_missing",
                        plan_version,
                    )
                deadline = await self._deadline(session, run.id)
                if deadline is None:
                    return await self._blocked(
                        session,
                        context,
                        task,
                        run,
                        db_now,
                        "execution_deadline_missing",
                        plan_version,
                    )
                verification_at = _aware(event.created_at)
                if verification_at > deadline:
                    return await self._blocked(
                        session,
                        context,
                        task,
                        run,
                        db_now,
                        "verification_after_deadline",
                        plan_version,
                    )

                try:
                    final_message = await MessageBridge(session, task.user_id).create_final_message(
                        task=task,
                        run=run,
                        final_answer=answer,
                    )
                except FinalMessageConflictError:
                    return await self._blocked(
                        session,
                        context,
                        task,
                        run,
                        db_now,
                        "assistant_message_conflict",
                        plan_version,
                    )
                if final_message is not None and final_message.created:
                    message = final_message.message
                    await TaskEventRepository(session).append_run_event(
                        run_id=run.id,
                        event_type="assistant_message_created",
                        event_source="runtime",
                        event_data={
                            "task_id": str(task.id),
                            "message_id": str(message.id),
                            "conversation_id": str(message.conversation_id),
                            "source": "agent_final",
                        },
                        fence=context.fence,
                        allow_terminal=True,
                    )

                await TaskEventRepository(session).append_run_event(
                    run_id=run.id,
                    event_type="run_completed",
                    event_source="runtime",
                    event_data={
                        "task_id": str(task.id),
                        "plan_version": plan_version,
                        "input_fingerprint": fingerprint,
                        "final_answer_preview": answer[:4000],
                        "token_usage": run.token_usage,
                    },
                    fence=context.fence,
                    allow_terminal=True,
                )
                task.status = "completed"
                task.final_answer = answer
                task.failure_reason = None
                task.completed_at = db_now
                task.updated_at = db_now
                task.version += 1
                run.status = "completed"
                run.completed_at = db_now
                run.updated_at = db_now
                run.version += 1
                run.error_message = None
                run.execution_owner = None
                run.lease_expires_at = None
                await session.commit()
                return FinalizationResult(status="committed", plan_version=plan_version)
        except Exception as exc:  # noqa: BLE001 - COMMIT 结果不明确时只能重试补写
            return FinalizationResult(
                status="retryable",
                reason=f"terminal_commit_failed:{type(exc).__name__}",
                plan_version=plan_version,
            )

    async def finalize_failure(
        self,
        context: ExecutionContext,
        *,
        stage_outcome: StageOutcome,
        failure_reason: str,
    ) -> FinalizationResult:
        reason = (failure_reason or "execution_failed")[:2000]
        if stage_outcome not in FAILURE_STAGES:
            return FinalizationResult(status="rejected", reason="unknown_failure_stage")
        try:
            async with self._session_factory() as session:
                locked = await self._lock_terminal(session, context)
                if locked is None:
                    return FinalizationResult(status="rejected", reason="task_or_run_missing")
                task, run, db_now = locked
                existing = self._terminal_state(task, run)
                if existing is not None:
                    return existing
                if (
                    task.status != "running"
                    or run.status != "running"
                    or not self._lease_valid(context, run, db_now)
                ):
                    return FinalizationResult(
                        status="rejected",
                        reason=f"non_running_or_stale_state:{task.status}/{run.status}",
                    )
                await self._close_unresolved_tools(session, context, run.id, db_now)
                await TaskEventRepository(session).append_run_event(
                    run_id=run.id,
                    event_type="run_failed",
                    event_source="runtime",
                    event_data={
                        "task_id": str(task.id),
                        "stage_outcome": stage_outcome,
                        "failure_reason": reason,
                        "failure_reason_preview": reason[:4000],
                    },
                    fence=context.fence,
                    allow_terminal=True,
                )
                task.status = "failed"
                task.failure_reason = reason
                task.completed_at = db_now
                task.updated_at = db_now
                task.version += 1
                run.status = "failed"
                run.completed_at = db_now
                run.updated_at = db_now
                run.version += 1
                run.error_message = reason
                run.execution_owner = None
                run.lease_expires_at = None
                await session.commit()
                return FinalizationResult(status="committed")
        except Exception as exc:  # noqa: BLE001 - 恢复只补终态，不重跑工具
            return FinalizationResult(
                status="retryable",
                reason=f"failure_commit_failed:{type(exc).__name__}",
            )

    # --------------------------------------------------------------- internals
    async def _blocked(
        self,
        session: AsyncSession,
        context: ExecutionContext,
        task: Task,
        run: ExecutionRun,
        db_now: datetime,
        reason: str,
        plan_version: int,
    ) -> FinalizationResult:
        """Persist a definitive consistency conflict as a legal failed terminal.

        The frozen state machine has no separate "quarantined" status. A verified
        final checkpoint whose evidence can no longer justify success must not be
        retried forever. The conversion is recorded as `execution_blocked` with
        an explicit `finalization_blocked:` reason, never as completed.
        """
        failure_reason = f"finalization_blocked:{reason}"[:2000]
        await self._close_unresolved_tools(session, context, run.id, db_now)
        await TaskEventRepository(session).append_run_event(
            run_id=run.id,
            event_type="run_failed",
            event_source="system",
            event_data={
                "task_id": str(task.id),
                "stage_outcome": "execution_blocked",
                "blocked_permanent": True,
                "plan_version": plan_version,
                "failure_reason": failure_reason,
                "failure_reason_preview": failure_reason[:4000],
            },
            fence=context.fence,
            allow_terminal=True,
        )
        task.status = "failed"
        task.final_answer = None
        task.failure_reason = failure_reason
        task.completed_at = db_now
        task.updated_at = db_now
        task.version += 1
        run.status = "failed"
        run.completed_at = db_now
        run.updated_at = db_now
        run.version += 1
        run.error_message = failure_reason
        run.execution_owner = None
        run.lease_expires_at = None
        await session.commit()
        return FinalizationResult(status="blocked", reason=reason, plan_version=plan_version)

    async def _close_unresolved_tools(
        self,
        session: AsyncSession,
        context: ExecutionContext,
        run_id: uuid.UUID,
        db_now: datetime,
    ) -> None:
        """Never leave pending/running tool calls behind a failed terminal.

        A running call may already have produced an external side effect, so it
        becomes uncertain unless a committed result already exists (then that
        real outcome is repaired). A pending call never started and becomes
        failed.
        """
        calls = list(
            (
                await session.execute(
                    select(ToolCallModel)
                    .where(
                        ToolCallModel.run_id == run_id,
                        ToolCallModel.status.in_(("pending", "running")),
                    )
                    .order_by(ToolCallModel.created_at.asc(), ToolCallModel.id.asc())
                    .with_for_update()
                )
            )
            .scalars()
            .all()
        )
        for call in calls:
            latest = (
                await session.execute(
                    select(ToolResultModel)
                    .where(ToolResultModel.tool_call_id == call.id)
                    .order_by(ToolResultModel.attempt_number.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if latest is not None:
                status = {
                    "succeeded": "completed",
                    "failed": "failed",
                    "uncertain": "uncertain",
                }[latest.outcome]
                event_type = {
                    "completed": "tool_call_completed",
                    "failed": "tool_call_failed",
                    "uncertain": "tool_call_uncertain",
                }[status]
                attempt = latest.attempt_number
                error_type = latest.error_type
            else:
                attempt = 1
                if call.status == "running":
                    status = "uncertain"
                    event_type = "tool_call_uncertain"
                    error_type = "finalization_blocked_unknown_result"
                else:
                    status = "failed"
                    event_type = "tool_call_failed"
                    error_type = "finalization_blocked_never_started"
                result = ToolResultModel(
                    tool_call_id=call.id,
                    attempt_number=attempt,
                    outcome=status,
                    output_data=None,
                    error_type=error_type,
                    error_message=(
                        "verified terminal cannot be committed; " "tool resolved by finalization"
                    ),
                    execution_time_ms=None,
                    raw_response=None,
                )
                session.add(result)
            call.status = status
            call.completed_at = db_now
            call.updated_at = db_now
            await TaskEventRepository(session).append_run_event(
                run_id=run_id,
                event_type=event_type,
                event_source="system",
                event_data={
                    "tool_name": call.tool_name,
                    "logical_call_id": call.logical_call_id,
                    "attempt_number": attempt,
                    "error_type": error_type,
                    "finalization_blocked": True,
                },
                fence=context.fence,
                allow_terminal=True,
            )

    async def _lock_terminal(
        self, session: AsyncSession, context: ExecutionContext
    ) -> tuple[Task, ExecutionRun, datetime] | None:
        await lock_active_user_for_execution(session, context.user_id)
        task = (
            await session.execute(select(Task).where(Task.id == context.task_id).with_for_update())
        ).scalar_one_or_none()
        if task is None or task.user_id != context.user_id:
            return None
        run = (
            await session.execute(
                select(ExecutionRun)
                .where(
                    ExecutionRun.id == context.run_id,
                    ExecutionRun.task_id == context.task_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if run is None:
            return None
        db_now = (await session.execute(select(func.clock_timestamp()))).scalar_one()
        return task, run, db_now

    @staticmethod
    def _lease_valid(context: ExecutionContext, run: ExecutionRun, db_now: datetime) -> bool:
        return bool(
            run.execution_owner == context.fence.owner
            and run.lease_generation == context.fence.generation
            and run.lease_expires_at is not None
            and run.lease_expires_at > db_now
        )

    @staticmethod
    def _terminal_state(task: Task, run: ExecutionRun) -> FinalizationResult | None:
        # already_terminal 只做幂等短路。旧版本完成的 Task 可能没有
        # assistant Message，不据此补写、判定损坏或覆盖既有 final_answer。
        if task.status in ("completed", "failed", "cancelled") or run.status in (
            "completed",
            "failed",
            "cancelled",
        ):
            if task.status == run.status and task.status in ("completed", "failed"):
                return FinalizationResult(
                    status="already_terminal", reason=f"already_{task.status}"
                )
            return FinalizationResult(
                status="rejected",
                reason=f"terminal_conflict:{task.status}/{run.status}",
            )
        return None

    async def _verification_event(
        self, session: AsyncSession, run_id: uuid.UUID, plan_version: int
    ) -> TaskEvent | None:
        return (
            await session.execute(
                select(TaskEvent)
                .where(
                    TaskEvent.run_id == run_id,
                    TaskEvent.event_type == "verification_completed",
                    TaskEvent.event_data["plan_version"].astext == str(plan_version),
                )
                .order_by(TaskEvent.sequence_number.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def _deadline(self, session: AsyncSession, run_id: uuid.UUID) -> datetime | None:
        event = (
            await session.execute(
                select(TaskEvent)
                .where(
                    TaskEvent.run_id == run_id,
                    TaskEvent.event_type == "budget_initialized",
                )
                .order_by(TaskEvent.sequence_number.asc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if event is None or not isinstance(event.event_data, dict):
            return None
        raw = event.event_data.get("deadline_at")
        if not isinstance(raw, str):
            return None
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            return None
        return _aware(parsed)


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


__all__ = [
    "FinalizationResult",
    "FinalizationService",
    "FinalizationStatus",
    "MAX_FINAL_ANSWER_CHARS",
]
