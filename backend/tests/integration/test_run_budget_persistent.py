"""Persistent Run budget/deadline facts across retries, checkpoints and takeovers."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.budget import (
    BUDGET_INIT_EVENT,
    LLM_CONFIRMED_EVENT,
    LLM_RESERVED_EVENT,
    REPLAN_STARTED_EVENT,
    GraphLimits,
    RunBudgetGuard,
)
from app.agent.errors import LeaseLostError
from app.agent.plan_store import PlanIdentity
from app.core.execution_errors import (
    BudgetExceededError,
    BudgetPersistenceError,
    DeadlineExceededError,
    ReplanExhaustedError,
)
from app.models.execution_run import ExecutionRun
from app.models.task_event import TaskEvent
from app.providers.exceptions import ProviderUnavailableError
from app.providers.schemas import TokenUsage as ProviderTokenUsage
from app.repositories.execution_run import ExecutionRunRepository
from tests.integration.test_agent_graph_db import _create_run


def _limits(**overrides: int) -> GraphLimits:
    base: dict[str, int] = {
        "max_steps": 50,
        "max_llm_calls": 30,
        "max_tool_calls": 100,
        "max_tool_calls_per_step": 10,
        "max_tokens": 100_000,
        "max_replans": 3,
        "max_time_seconds": 1800,
        "graph_recursion_limit": 256,
        "step_timeout_seconds": 30.0,
    }
    base.update(overrides)
    return GraphLimits(**base)  # type: ignore[arg-type]


def _identity(fixture) -> PlanIdentity:
    return PlanIdentity(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        fence=fixture.fence,
    )


async def _count(
    sessions: async_sessionmaker[AsyncSession], run_id: uuid.UUID, event_type: str
) -> int:
    async with sessions() as session:
        return int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(TaskEvent)
                    .where(
                        TaskEvent.run_id == run_id,
                        TaskEvent.event_type == event_type,
                    )
                )
            ).scalar_one()
        )


async def _run_fields(
    sessions: async_sessionmaker[AsyncSession], run_id: uuid.UUID
) -> dict[str, object]:
    async with sessions() as session:
        row = (
            await session.execute(
                select(
                    ExecutionRun.status,
                    ExecutionRun.replan_count,
                    ExecutionRun.token_usage,
                    ExecutionRun.lease_generation,
                ).where(ExecutionRun.id == run_id)
            )
        ).one_or_none()
        assert row is not None
        status, replan_count, token_usage, lease_generation = row
        return {
            "status": status,
            "replan_count": replan_count,
            "token_usage": dict(token_usage) if token_usage else None,
            "lease_generation": lease_generation,
        }


async def test_deadline_is_initialized_once_and_never_reset(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="deadline persistence")
    first = RunBudgetGuard(
        session_factory=session_factory, identity=_identity(fixture), limits=_limits()
    )
    deadline = await first.initialize()
    assert deadline == await first.deadline()

    # 新进程/新 Checkpoint 使用的新 Guard 必须复用同一持久化期限。
    second = RunBudgetGuard(
        session_factory=session_factory, identity=_identity(fixture), limits=_limits()
    )
    assert await second.deadline() == deadline
    second_snapshot = await second.snapshot()
    assert second_snapshot.deadline_at == deadline
    assert second_snapshot.llm_attempts_reserved == 0
    assert await _count(session_factory, fixture.run_id, BUDGET_INIT_EVENT) == 1


async def test_attempt_reservations_and_usage_survive_new_guard(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="budget persistence")
    guard = RunBudgetGuard(
        session_factory=session_factory, identity=_identity(fixture), limits=_limits()
    )
    await guard.initialize()
    permit = await guard.before_attempt("planner", 5.0)
    assert permit.attempt_number == 1
    await guard.after_attempt(
        permit,
        ProviderTokenUsage(input_tokens=3, output_tokens=2, total_tokens=5),
        request_id="req-1",
    )

    snapshot = await RunBudgetGuard(
        session_factory=session_factory, identity=_identity(fixture), limits=_limits()
    ).snapshot()
    assert snapshot.llm_attempts_reserved == 1
    assert snapshot.llm_attempts_confirmed == 1
    assert snapshot.token_usage.total_tokens == 5
    assert snapshot.token_usage.usage_reported is True

    run = await _run_fields(session_factory, fixture.run_id)
    token_usage = run["token_usage"]
    assert isinstance(token_usage, dict)
    assert token_usage["total_tokens"] == 5
    assert token_usage["calls_with_usage"] == 1

    async with session_factory() as session:
        events = list(
            (
                await session.execute(
                    select(TaskEvent)
                    .where(
                        TaskEvent.run_id == fixture.run_id,
                        TaskEvent.event_type.in_([LLM_RESERVED_EVENT, LLM_CONFIRMED_EVENT]),
                    )
                    .order_by(TaskEvent.sequence_number)
                )
            )
            .scalars()
            .all()
        )
    assert [event.event_type for event in events] == [
        LLM_RESERVED_EVENT,
        LLM_CONFIRMED_EVENT,
    ]
    assert events[0].event_data["attempt_id"] == permit.attempt_id
    assert events[1].event_data["request_id"] == "req-1"


async def test_duplicate_or_unreserved_confirmation_is_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="confirmation")
    guard = RunBudgetGuard(
        session_factory=session_factory, identity=_identity(fixture), limits=_limits()
    )
    permit = await guard.before_attempt("planner", 5.0)
    await guard.after_attempt(permit, ProviderTokenUsage.unreported())
    with pytest.raises(BudgetPersistenceError, match="already confirmed"):
        await guard.after_attempt(permit, ProviderTokenUsage.unreported())

    from app.providers.base import AttemptPermit

    unknown = AttemptPermit(
        attempt_id=str(uuid.uuid4()),
        attempt_number=99,
        timeout_seconds=5.0,
        deadline_monotonic=None,
        purpose="planner",
    )
    with pytest.raises(BudgetPersistenceError, match="no persisted reservation"):
        await guard.after_attempt(unknown, ProviderTokenUsage.unreported())
    assert await _count(session_factory, fixture.run_id, LLM_RESERVED_EVENT) == 1
    assert await _count(session_factory, fixture.run_id, LLM_CONFIRMED_EVENT) == 1


async def test_failed_attempt_is_confirmed_without_usage(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="failed attempt")
    guard = RunBudgetGuard(
        session_factory=session_factory, identity=_identity(fixture), limits=_limits()
    )
    permit = await guard.before_attempt("planner", 5.0)
    error = ProviderUnavailableError("upstream down")
    await guard.after_failed_attempt(permit, error)

    snapshot = await guard.snapshot()
    assert snapshot.llm_attempts_reserved == 1
    assert snapshot.llm_attempts_confirmed == 1
    assert snapshot.token_usage.total_tokens is None
    assert snapshot.token_usage.calls_without_usage == 0
    run = await _run_fields(session_factory, fixture.run_id)
    assert run["token_usage"] in (None, {})
    with pytest.raises(BudgetPersistenceError, match="already confirmed"):
        await guard.after_failed_attempt(permit, error)


async def test_llm_attempt_limit_is_strict_and_the_next_attempt_is_not_reserved(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="attempt limit")
    guard = RunBudgetGuard(
        session_factory=session_factory,
        identity=_identity(fixture),
        limits=_limits(max_llm_calls=2),
    )
    first = await guard.before_attempt("planner", 5.0)
    second = await guard.before_attempt("planner", 5.0)
    assert (first.attempt_number, second.attempt_number) == (1, 2)
    with pytest.raises(BudgetExceededError) as exc:
        await guard.before_attempt("verifier", 5.0)
    assert exc.value.scope == "llm"
    assert await _count(session_factory, fixture.run_id, LLM_RESERVED_EVENT) == 2


async def test_concurrent_last_slot_allows_exactly_one_reservation(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="concurrent budget")
    guards = [
        RunBudgetGuard(
            session_factory=session_factory,
            identity=_identity(fixture),
            limits=_limits(max_llm_calls=1),
        )
        for _ in range(2)
    ]
    results = await asyncio.gather(
        *(guard.before_attempt("planner", 5.0) for guard in guards),
        return_exceptions=True,
    )
    permits = [item for item in results if not isinstance(item, BaseException)]
    errors = [item for item in results if isinstance(item, BaseException)]
    assert len(permits) == 1
    assert len(errors) == 1 and isinstance(errors[0], BudgetExceededError)
    assert await _count(session_factory, fixture.run_id, LLM_RESERVED_EVENT) == 1


async def test_token_budget_blocks_next_attempt(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="token limit")
    guard = RunBudgetGuard(
        session_factory=session_factory,
        identity=_identity(fixture),
        limits=_limits(max_tokens=10),
    )
    permit = await guard.before_attempt("planner", 5.0)
    await guard.after_attempt(
        permit,
        ProviderTokenUsage(input_tokens=6, output_tokens=4, total_tokens=10),
    )
    with pytest.raises(BudgetExceededError) as exc:
        await guard.before_attempt("verifier", 5.0)
    assert exc.value.scope == "tokens"
    assert await _count(session_factory, fixture.run_id, LLM_RESERVED_EVENT) == 1


async def test_expired_deadline_blocks_before_reservation(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="deadline")
    guard = RunBudgetGuard(
        session_factory=session_factory,
        identity=_identity(fixture),
        limits=_limits(max_time_seconds=0),
    )
    with pytest.raises(DeadlineExceededError):
        await guard.before_attempt("planner", 5.0)
    with pytest.raises(DeadlineExceededError):
        await guard.assert_available("planner")
    with pytest.raises(DeadlineExceededError):
        await guard.assert_not_expired("execution")
    assert await _count(session_factory, fixture.run_id, LLM_RESERVED_EVENT) == 0
    assert (await guard.snapshot()).deadline_exceeded is True


async def test_replan_counter_is_persistent_and_capped(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="replans")
    guard = RunBudgetGuard(
        session_factory=session_factory,
        identity=_identity(fixture),
        limits=_limits(max_replans=2),
    )
    assert await guard.reserve_replan() == 1
    assert await guard.reserve_replan() == 2
    with pytest.raises(ReplanExhaustedError):
        await guard.reserve_replan()
    assert await _count(session_factory, fixture.run_id, REPLAN_STARTED_EVENT) == 2
    assert (await _run_fields(session_factory, fixture.run_id))["replan_count"] == 2

    takeover_guard = RunBudgetGuard(
        session_factory=session_factory,
        identity=_identity(fixture),
        limits=_limits(max_replans=2),
    )
    snapshot = await takeover_guard.snapshot()
    assert snapshot.replan_count == 2
    assert snapshot.replan_available is False


async def test_generation_takeover_keeps_budget_and_deadline_but_fences_old_guard(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="generation takeover")
    old_guard = RunBudgetGuard(
        session_factory=session_factory,
        identity=_identity(fixture),
        limits=_limits(),
    )
    deadline = await old_guard.initialize()
    permit = await old_guard.before_attempt("planner", 5.0)
    await old_guard.after_attempt(permit, ProviderTokenUsage.unreported())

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
        takeover = await ExecutionRunRepository(session).acquire_lease(
            fixture.run_id, owner="new-worker", ttl_seconds=60
        )
        assert takeover is not None
        await session.commit()

    from app.agent.plan_store import PlanIdentity

    new_identity = PlanIdentity(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        fence=takeover,
    )
    with pytest.raises(LeaseLostError):
        await old_guard.snapshot()

    new_guard = RunBudgetGuard(
        session_factory=session_factory, identity=new_identity, limits=_limits()
    )
    assert await new_guard.deadline() == deadline
    snapshot = await new_guard.snapshot()
    assert snapshot.llm_attempts_reserved == 1
    assert snapshot.llm_attempts_confirmed == 1
    next_permit = await new_guard.before_attempt("planner", 5.0)
    assert next_permit.attempt_number == 2
    assert await _count(session_factory, fixture.run_id, BUDGET_INIT_EVENT) == 1
    assert await _count(session_factory, fixture.run_id, LLM_RESERVED_EVENT) == 2


async def test_persisted_budget_limits_never_widen_on_restart(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="frozen budget")
    frozen = _limits(
        max_steps=2,
        max_llm_calls=1,
        max_tool_calls=3,
        max_tool_calls_per_step=1,
        max_tokens=7,
        max_replans=1,
    )
    first = RunBudgetGuard(
        session_factory=session_factory, identity=_identity(fixture), limits=frozen
    )
    await first.initialize()

    # Simulate a restart with a much larger application configuration.
    widened = RunBudgetGuard(
        session_factory=session_factory,
        identity=_identity(fixture),
        limits=_limits(
            max_steps=50,
            max_llm_calls=30,
            max_tool_calls=100,
            max_tool_calls_per_step=10,
            max_tokens=100_000,
            max_replans=3,
        ),
    )
    snapshot = await widened.snapshot()
    assert snapshot.max_llm_calls == 1
    assert snapshot.max_tokens == 7
    assert snapshot.max_replans == 1
    assert widened.effective_limits.max_steps == 2
    assert widened.effective_limits.max_tool_calls == 3
    assert widened.effective_limits.max_tool_calls_per_step == 1

    await widened.before_attempt("planner", 5.0)
    with pytest.raises(BudgetExceededError):
        await widened.before_attempt("planner", 5.0)

    async with session_factory() as session:
        event = (
            await session.execute(
                select(TaskEvent).where(
                    TaskEvent.run_id == fixture.run_id,
                    TaskEvent.event_type == BUDGET_INIT_EVENT,
                )
            )
        ).scalar_one()
    assert event.event_data is not None
    limits = event.event_data["limits"]
    assert isinstance(limits, dict)
    assert limits["max_llm_calls"] == 1
    assert limits["max_steps"] == 2


async def test_confirmation_must_match_the_reserved_attempt(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="permit identity")
    guard = RunBudgetGuard(
        session_factory=session_factory, identity=_identity(fixture), limits=_limits()
    )
    permit = await guard.before_attempt("planner", 5.0)
    forged = replace(permit, attempt_number=permit.attempt_number + 1)
    with pytest.raises(BudgetPersistenceError, match="does not match"):
        await guard.after_attempt(forged, ProviderTokenUsage.unreported())
    assert await _count(session_factory, fixture.run_id, LLM_CONFIRMED_EVENT) == 0

    # The genuine permit must still be confirmable; the forged one must not
    # have consumed or corrupted its reservation.
    await guard.after_attempt(permit, ProviderTokenUsage.unreported())
    assert await _count(session_factory, fixture.run_id, LLM_CONFIRMED_EVENT) == 1


async def test_late_model_response_is_recorded_but_cannot_continue_success(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="late response")
    guard = RunBudgetGuard(
        session_factory=session_factory,
        identity=_identity(fixture),
        limits=_limits(max_time_seconds=60),
    )
    await guard.initialize()
    permit = await guard.before_attempt("verifier", 5.0)

    # The HTTP attempt was legitimately reserved; force the persisted deadline
    # into the past to model a response arriving after it.
    async with session_factory() as session:
        event = (
            await session.execute(
                select(TaskEvent).where(
                    TaskEvent.run_id == fixture.run_id,
                    TaskEvent.event_type == BUDGET_INIT_EVENT,
                )
            )
        ).scalar_one()
        data = dict(event.event_data or {})
        data["deadline_at"] = (datetime.now(UTC) - timedelta(seconds=5)).isoformat()
        event.event_data = data
        await session.commit()

    with pytest.raises(DeadlineExceededError):
        await guard.after_attempt(
            permit,
            ProviderTokenUsage(input_tokens=2, output_tokens=3, total_tokens=5),
        )

    snapshot = await guard.snapshot()
    assert snapshot.deadline_exceeded is True
    assert snapshot.llm_attempts_confirmed == 1
    assert snapshot.token_usage.total_tokens == 5

    async with session_factory() as session:
        confirmed = (
            await session.execute(
                select(TaskEvent).where(
                    TaskEvent.run_id == fixture.run_id,
                    TaskEvent.event_type == LLM_CONFIRMED_EVENT,
                )
            )
        ).scalar_one()
    assert confirmed.event_data is not None
    assert confirmed.event_data["late_after_deadline"] is True
