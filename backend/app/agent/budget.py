"""Batch 03-C 持久化全局执行预算与 Deadline。

预算事实写入 PostgreSQL（append-only ``task_events`` 与 ``execution_runs`` 字段），
因此跨节点重执行、Checkpoint 丢失、进程重启和 generation 接管都不会重置。
所有写入先锁定 Run 行并校验 fence；外部 HTTP/工具等待期间不持有数据库事务。
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.fencing import lock_run_fenced
from app.agent.plan_store import PlanIdentity
from app.agent.state import ExecutionBudget, TokenUsage
from app.core.config import Settings
from app.core.execution_errors import (
    BudgetExceededError,
    BudgetPersistenceError,
    DeadlineExceededError,
    ReplanExhaustedError,
)
from app.models.task_event import TaskEvent
from app.providers.base import AttemptGuard, AttemptPermit
from app.providers.schemas import TokenUsage as ProviderTokenUsage
from app.repositories.task_event import TaskEventRepository

BudgetReason = str | None

BUDGET_INIT_EVENT = "budget_initialized"
LLM_RESERVED_EVENT = "llm_attempt_reserved"
LLM_CONFIRMED_EVENT = "llm_attempt_confirmed"
REPLAN_STARTED_EVENT = "replan_started"

# Frozen once per Run inside ``budget_initialized``. A later application
# configuration change must never widen a Run that is already in flight.
BUDGET_LIMIT_FIELDS: tuple[str, ...] = (
    "max_steps",
    "max_llm_calls",
    "max_tool_calls",
    "max_tool_calls_per_step",
    "max_tokens",
    "max_replans",
    "max_time_seconds",
)


def build_execution_budget(settings: Settings) -> ExecutionBudget:
    return ExecutionBudget(
        max_tokens=settings.max_tokens,
        max_time_seconds=settings.task_timeout_seconds,
        max_replans=settings.max_replans,
        max_steps=settings.max_steps,
        max_llm_calls=settings.max_llm_calls,
        max_tool_calls=settings.max_tool_calls,
        max_tool_calls_per_step=settings.max_tool_calls_per_step,
    )


def execution_budget_from_limits(limits: GraphLimits) -> ExecutionBudget:
    """Project the per-Run effective limits into serializable Agent State."""
    return ExecutionBudget(
        max_tokens=limits.max_tokens,
        max_time_seconds=limits.max_time_seconds,
        max_replans=limits.max_replans,
        max_steps=limits.max_steps,
        max_llm_calls=limits.max_llm_calls,
        max_tool_calls=limits.max_tool_calls,
        max_tool_calls_per_step=limits.max_tool_calls_per_step,
    )


@dataclass(frozen=True)
class GraphLimits:
    """Graph 级硬上限；与 State 中冻结的执行预算互为补充。"""

    max_steps: int
    max_llm_calls: int
    max_tool_calls: int
    max_tool_calls_per_step: int
    max_tokens: int
    max_replans: int
    max_time_seconds: int
    graph_recursion_limit: int
    step_timeout_seconds: float

    @classmethod
    def from_settings(cls, settings: Settings) -> GraphLimits:
        return cls(
            max_steps=settings.max_steps,
            max_llm_calls=settings.max_llm_calls,
            max_tool_calls=settings.max_tool_calls,
            max_tool_calls_per_step=settings.max_tool_calls_per_step,
            max_tokens=settings.max_tokens,
            max_replans=settings.max_replans,
            max_time_seconds=settings.task_timeout_seconds,
            graph_recursion_limit=settings.graph_recursion_limit,
            step_timeout_seconds=settings.step_timeout_seconds,
        )


def state_token_usage(state: Any) -> TokenUsage:
    value = state.get("token_usage") if isinstance(state, dict) else None
    if isinstance(value, TokenUsage):
        return value
    return TokenUsage.model_validate(value or {})


def state_budget(state: Any) -> ExecutionBudget:
    value = state.get("execution_budget") if isinstance(state, dict) else None
    return ExecutionBudget.model_validate(value or {})


def _counted_tool_calls(state: Any) -> int:
    if not isinstance(state, dict):
        return 0
    ids = {
        str(item.get("tool_call_id"))
        for item in state.get("tool_calls", [])
        if isinstance(item, dict) and item.get("tool_call_id")
    }
    return len(ids)


def llm_budget_reason(state: Any, limits: GraphLimits) -> BudgetReason:
    if int(state.get("llm_call_count", 0)) >= limits.max_llm_calls:
        return "budget_exceeded:max_llm_calls"
    usage = state_token_usage(state)
    if usage.usage_reported:
        total = usage.total_or_none()
        if total is not None and total >= limits.max_tokens:
            return "budget_exceeded:max_tokens"
    # Usage 未知时不能假装 Token 预算已被精确执行；仍受 LLM 次数上限约束。
    return None


def step_budget_reason(state: Any, limits: GraphLimits) -> BudgetReason:
    if int(state.get("step_count", 0)) >= limits.max_steps:
        return "budget_exceeded:max_steps"
    return None


def tool_budget_reason(state: Any, limits: GraphLimits) -> BudgetReason:
    if _counted_tool_calls(state) >= limits.max_tool_calls:
        return "budget_exceeded:max_tool_calls"
    return None


@dataclass(frozen=True)
class BudgetSnapshot:
    """Persistent budget facts used by verification and node-level guards."""

    deadline_at: datetime
    db_now: datetime
    llm_attempts_reserved: int
    llm_attempts_confirmed: int
    token_usage: TokenUsage
    max_llm_calls: int
    max_tokens: int
    replan_count: int
    max_replans: int

    @property
    def deadline_exceeded(self) -> bool:
        return self.db_now >= self.deadline_at

    @property
    def llm_exhausted(self) -> bool:
        return self.llm_attempts_reserved >= self.max_llm_calls

    @property
    def token_exhausted(self) -> bool:
        total = self.token_usage.total_or_none()
        return total is not None and total >= self.max_tokens

    @property
    def semantic_available(self) -> bool:
        return not self.deadline_exceeded and not self.llm_exhausted and not self.token_exhausted

    @property
    def replan_available(self) -> bool:
        return (
            not self.deadline_exceeded
            and not self.llm_exhausted
            and not self.token_exhausted
            and self.replan_count < self.max_replans
        )


class _PurposeAttemptGuard:
    """A purpose-tagged view over the Run-scoped persistent guard."""

    def __init__(self, guard: RunBudgetGuard, purpose: str) -> None:
        self._guard = guard
        self._purpose = purpose

    async def before_attempt(self, timeout_seconds: float) -> AttemptPermit:
        return await self._guard.before_attempt(self._purpose, timeout_seconds)

    async def after_attempt(
        self,
        permit: AttemptPermit,
        usage: ProviderTokenUsage,
        *,
        request_id: str | None = None,
    ) -> None:
        await self._guard.after_attempt(permit, usage, request_id=request_id)

    async def after_failed_attempt(self, permit: AttemptPermit, error: BaseException) -> None:
        await self._guard.after_failed_attempt(permit, error)


class RunBudgetGuard:
    """PostgreSQL-backed execution budget and deadline guard for one Run.

    Budget facts are append-only ``task_events`` rows and ``execution_runs``
    fields, so they survive node re-execution, checkpoint loss, process restart
    and lease-generation takeover:

    - ``llm_attempt_reserved`` is the authoritative consumed-attempt ledger;
    - ``llm_attempt_confirmed`` distinguishes requests that actually reached the
      Provider from conservative reservations (crash before send);
    - ``budget_initialized`` pins the global deadline;
    - ``execution_runs.replan_count`` is the authoritative replan counter;
    - ``execution_runs.token_usage`` accumulates known/unknown Usage.

    All mutations lock ``execution_runs`` first and then sample
    ``clock_timestamp()``. No database transaction is held while waiting for
    HTTP or tools.
    """

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        identity: PlanIdentity,
        limits: GraphLimits,
    ) -> None:
        self._session_factory = session_factory
        self._identity = identity
        self._limits = limits
        self._effective_limits: GraphLimits | None = None
        self._deadline_at: datetime | None = None

    @property
    def effective_limits(self) -> GraphLimits:
        """Per-Run limits loaded from the persistent ledger (never widened)."""
        return self._effective_limits or self._limits

    def view(self, purpose: str) -> AttemptGuard:
        return cast(AttemptGuard, _PurposeAttemptGuard(self, purpose))

    async def initialize(self) -> datetime:
        async with self._session_factory() as session:
            locked = await lock_run_fenced(
                session,
                run_id=self._identity.run_id,
                task_id=self._identity.task_id,
                user_id=self._identity.user_id,
                fence=self._identity.fence,
            )
            deadline = await self._ensure_deadline(session, locked, create=True)
            try:
                await session.commit()
            except Exception as exc:
                await session.rollback()
                raise BudgetPersistenceError(
                    "failed to persist execution deadline initialization"
                ) from exc
        self._deadline_at = deadline
        return deadline

    async def deadline(self) -> datetime:
        if self._deadline_at is not None:
            return self._deadline_at
        return await self.initialize()

    async def snapshot(self) -> BudgetSnapshot:
        async with self._session_factory() as session:
            locked = await lock_run_fenced(
                session,
                run_id=self._identity.run_id,
                task_id=self._identity.task_id,
                user_id=self._identity.user_id,
                fence=self._identity.fence,
            )
            deadline = await self._ensure_deadline(session, locked, create=False)
            limits = self.effective_limits
            reserved = await self._count_events(session, LLM_RESERVED_EVENT)
            confirmed = await self._count_events(session, LLM_CONFIRMED_EVENT)
            usage = self._read_usage(locked.run.token_usage)
            snapshot = BudgetSnapshot(
                deadline_at=deadline,
                db_now=locked.db_now,
                llm_attempts_reserved=reserved,
                llm_attempts_confirmed=confirmed,
                token_usage=usage,
                max_llm_calls=limits.max_llm_calls,
                max_tokens=limits.max_tokens,
                replan_count=locked.run.replan_count,
                max_replans=limits.max_replans,
            )
            await session.rollback()
            return snapshot

    async def assert_available(self, purpose: str) -> BudgetSnapshot:
        snapshot = await self.snapshot()
        if snapshot.deadline_exceeded:
            raise DeadlineExceededError(f"execution deadline exceeded before {purpose}")
        if snapshot.llm_exhausted:
            raise BudgetExceededError(
                f"LLM attempt budget exhausted before {purpose}",
                scope="llm",
            )
        if snapshot.token_exhausted:
            raise BudgetExceededError(
                f"token budget exhausted before {purpose}",
                scope="tokens",
            )
        return snapshot

    async def assert_not_expired(self, purpose: str) -> BudgetSnapshot:
        """Check only the global deadline; tool execution does not need LLM budget."""
        snapshot = await self.snapshot()
        if snapshot.deadline_exceeded:
            raise DeadlineExceededError(f"execution deadline exceeded before {purpose}")
        return snapshot

    async def before_attempt(self, purpose: str, timeout_seconds: float) -> AttemptPermit:
        if timeout_seconds <= 0:
            raise DeadlineExceededError("no positive request timeout remains")
        async with self._session_factory() as session:
            locked = await lock_run_fenced(
                session,
                run_id=self._identity.run_id,
                task_id=self._identity.task_id,
                user_id=self._identity.user_id,
                fence=self._identity.fence,
            )
            deadline = await self._ensure_deadline(session, locked, create=True)
            limits = self.effective_limits
            if locked.db_now >= deadline:
                await session.rollback()
                raise DeadlineExceededError("execution deadline exceeded")
            reserved = await self._count_events(session, LLM_RESERVED_EVENT)
            if reserved >= limits.max_llm_calls:
                await session.rollback()
                raise BudgetExceededError(
                    f"LLM attempt budget exhausted ({reserved}/{limits.max_llm_calls})",
                    scope="llm",
                )
            usage = self._read_usage(locked.run.token_usage)
            total = usage.total_or_none()
            if total is not None and total >= limits.max_tokens:
                await session.rollback()
                raise BudgetExceededError(
                    f"token budget exhausted ({total}/{limits.max_tokens})",
                    scope="tokens",
                )

            attempt_number = reserved + 1
            attempt_id = str(uuid.uuid4())
            await TaskEventRepository(session).append_run_event(
                run_id=self._identity.run_id,
                event_type=LLM_RESERVED_EVENT,
                event_source="agent",
                event_data={
                    "attempt_id": attempt_id,
                    "attempt_number": attempt_number,
                    "purpose": purpose,
                },
                fence=self._identity.fence,
            )
            try:
                await session.commit()
            except Exception as exc:
                await session.rollback()
                # COMMIT 结果不明确时不得发送 HTTP；已提交的预占按保守消耗处理。
                raise BudgetPersistenceError("failed to persist LLM attempt reservation") from exc

        remaining = max(0.0, (deadline - locked.db_now).total_seconds())
        effective_timeout = min(float(timeout_seconds), remaining)
        if effective_timeout <= 0:
            raise DeadlineExceededError("execution deadline exceeded before request send")
        return AttemptPermit(
            attempt_id=attempt_id,
            attempt_number=attempt_number,
            timeout_seconds=effective_timeout,
            deadline_monotonic=time.monotonic() + remaining,
            purpose=purpose,
        )

    async def after_attempt(
        self,
        permit: AttemptPermit,
        usage: ProviderTokenUsage,
        *,
        request_id: str | None = None,
    ) -> None:
        async with self._session_factory() as session:
            locked = await lock_run_fenced(
                session,
                run_id=self._identity.run_id,
                task_id=self._identity.task_id,
                user_id=self._identity.user_id,
                fence=self._identity.fence,
            )
            await self._validate_reservation(session, permit, expect_unconfirmed=True)
            deadline = await self._ensure_deadline(session, locked, create=False)
            # Persist the real Usage even for a late response, but never let a
            # response that arrived after the global deadline re-enter a success
            # path. The caller receives a deterministic deadline termination.
            deadline_exceeded = locked.db_now >= deadline
            current = self._read_usage(locked.run.token_usage)
            merged = current.add(TokenUsage.from_provider(usage))
            locked.run.token_usage = merged.model_dump(mode="json")
            await TaskEventRepository(session).append_run_event(
                run_id=self._identity.run_id,
                event_type=LLM_CONFIRMED_EVENT,
                event_source="agent",
                event_data={
                    "attempt_id": permit.attempt_id,
                    "attempt_number": permit.attempt_number,
                    "purpose": permit.purpose,
                    "outcome": "succeeded",
                    "request_id": (request_id or "")[:255] or None,
                    "usage_reported": usage.usage_reported,
                    "late_after_deadline": deadline_exceeded,
                },
                fence=self._identity.fence,
            )
            try:
                await session.commit()
            except Exception as exc:
                await session.rollback()
                raise BudgetPersistenceError(
                    "failed to persist LLM attempt confirmation and Usage"
                ) from exc
        if deadline_exceeded:
            raise DeadlineExceededError(
                "execution deadline exceeded before accepting model response"
            )

    async def after_failed_attempt(self, permit: AttemptPermit, error: BaseException) -> None:
        async with self._session_factory() as session:
            await lock_run_fenced(
                session,
                run_id=self._identity.run_id,
                task_id=self._identity.task_id,
                user_id=self._identity.user_id,
                fence=self._identity.fence,
            )
            await self._validate_reservation(session, permit, expect_unconfirmed=True)
            await TaskEventRepository(session).append_run_event(
                run_id=self._identity.run_id,
                event_type=LLM_CONFIRMED_EVENT,
                event_source="agent",
                event_data={
                    "attempt_id": permit.attempt_id,
                    "attempt_number": permit.attempt_number,
                    "purpose": permit.purpose,
                    "outcome": "failed",
                    "error_code": str(getattr(error, "code", type(error).__name__))[:100],
                },
                fence=self._identity.fence,
            )
            try:
                await session.commit()
            except Exception as exc:
                await session.rollback()
                raise BudgetPersistenceError(
                    "failed to persist failed LLM attempt confirmation"
                ) from exc

    async def reserve_replan(self) -> int:
        async with self._session_factory() as session:
            locked = await lock_run_fenced(
                session,
                run_id=self._identity.run_id,
                task_id=self._identity.task_id,
                user_id=self._identity.user_id,
                fence=self._identity.fence,
            )
            deadline = await self._ensure_deadline(session, locked, create=True)
            limits = self.effective_limits
            if locked.db_now >= deadline:
                await session.rollback()
                raise DeadlineExceededError("execution deadline exceeded before replanning")
            if locked.run.replan_count >= limits.max_replans:
                current_replans = locked.run.replan_count
                await session.rollback()
                raise ReplanExhaustedError(
                    "replan budget exhausted " f"({current_replans}/{limits.max_replans})"
                )
            locked.run.replan_count += 1
            replan_number = locked.run.replan_count
            await TaskEventRepository(session).append_run_event(
                run_id=self._identity.run_id,
                event_type=REPLAN_STARTED_EVENT,
                event_source="agent",
                event_data={
                    "replan_number": replan_number,
                    "max_replans": limits.max_replans,
                },
                fence=self._identity.fence,
            )
            try:
                await session.commit()
            except Exception as exc:
                await session.rollback()
                raise BudgetPersistenceError("failed to persist replan reservation") from exc
        return replan_number

    async def _ensure_deadline(
        self,
        session: AsyncSession,
        locked: Any,
        *,
        create: bool,
    ) -> datetime:
        event = (
            await session.execute(
                select(TaskEvent)
                .where(
                    TaskEvent.run_id == self._identity.run_id,
                    TaskEvent.event_type == BUDGET_INIT_EVENT,
                )
                .order_by(TaskEvent.sequence_number.asc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if event is not None:
            data = event.event_data if isinstance(event.event_data, dict) else {}
            raw = data.get("deadline_at")
            if not isinstance(raw, str):
                raise BudgetPersistenceError("budget_initialized event lacks deadline_at")
            try:
                parsed = datetime.fromisoformat(raw)
            except ValueError as exc:
                raise BudgetPersistenceError("invalid persisted execution deadline") from exc
            if parsed.tzinfo is None:
                raise BudgetPersistenceError("persisted execution deadline lacks timezone")
            # Budget values are frozen at first initialization. An application
            # restart with a larger configured limit must not widen this Run.
            self._effective_limits = self._limits_from_event(data)
            return parsed.astimezone(UTC)

        anchor = cast(datetime, locked.run.started_at or locked.db_now)
        if anchor.tzinfo is None:
            anchor = anchor.replace(tzinfo=UTC)
        deadline = anchor.astimezone(UTC) + timedelta(seconds=self._limits.max_time_seconds)
        if create:
            await TaskEventRepository(session).append_run_event(
                run_id=self._identity.run_id,
                event_type=BUDGET_INIT_EVENT,
                event_source="runtime",
                event_data={
                    "deadline_at": deadline.isoformat(),
                    "max_time_seconds": self._limits.max_time_seconds,
                    "limits": self._limits_payload(self._limits),
                },
                fence=self._identity.fence,
            )
        self._effective_limits = self._limits
        return deadline

    def _limits_from_event(self, data: dict[str, object]) -> GraphLimits:
        """Load per-Run limits; malformed ledgers fail closed instead of widening."""
        raw = data.get("limits")
        if raw is None:
            # Events written before the 03-C closure review froze only the
            # deadline. They cannot be retroactively widened safely, so use the
            # current server limits (the Run is still bounded by its deadline).
            return self._limits
        if not isinstance(raw, dict):
            raise BudgetPersistenceError("budget_initialized event has invalid limits")
        overrides: dict[str, int] = {}
        for field in BUDGET_LIMIT_FIELDS:
            value = raw.get(field)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise BudgetPersistenceError(f"budget_initialized event has invalid limit: {field}")
            overrides[field] = value
        try:
            return replace(self._limits, **overrides)
        except TypeError as exc:  # pragma: no cover - defensive
            raise BudgetPersistenceError("invalid persisted execution budget") from exc

    @staticmethod
    def _limits_payload(limits: GraphLimits) -> dict[str, int]:
        return {field: int(getattr(limits, field)) for field in BUDGET_LIMIT_FIELDS}

    async def _count_events(self, session: AsyncSession, event_type: str) -> int:
        value = (
            await session.execute(
                select(func.count())
                .select_from(TaskEvent)
                .where(
                    TaskEvent.run_id == self._identity.run_id,
                    TaskEvent.event_type == event_type,
                )
            )
        ).scalar_one()
        return int(value)

    async def _validate_reservation(
        self,
        session: AsyncSession,
        permit: AttemptPermit,
        *,
        expect_unconfirmed: bool,
    ) -> None:
        reservation = (
            await session.execute(
                select(TaskEvent.event_data)
                .where(
                    TaskEvent.run_id == self._identity.run_id,
                    TaskEvent.event_type == LLM_RESERVED_EVENT,
                    TaskEvent.event_data["attempt_id"].astext == permit.attempt_id,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if reservation is None:
            raise BudgetPersistenceError("LLM attempt permit has no persisted reservation")
        data = reservation if isinstance(reservation, dict) else {}
        # The permit must describe the same reservation; a forged or stale
        # attempt number/purpose must not be confirmed under another attempt ID.
        if (
            data.get("attempt_number") != permit.attempt_number
            or data.get("purpose") != permit.purpose
        ):
            raise BudgetPersistenceError("LLM attempt permit does not match its reservation")
        if expect_unconfirmed:
            confirmed = (
                await session.execute(
                    select(TaskEvent.id)
                    .where(
                        TaskEvent.run_id == self._identity.run_id,
                        TaskEvent.event_type == LLM_CONFIRMED_EVENT,
                        TaskEvent.event_data["attempt_id"].astext == permit.attempt_id,
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            if confirmed is not None:
                raise BudgetPersistenceError("LLM attempt was already confirmed")

    @staticmethod
    def _read_usage(value: object) -> TokenUsage:
        try:
            return TokenUsage.model_validate(value or {})
        except Exception as exc:  # noqa: BLE001 - 损坏的账本必须受控失败
            raise BudgetPersistenceError("execution_runs.token_usage is invalid") from exc
