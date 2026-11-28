"""Finalization COMMIT ambiguity fault injection against real PostgreSQL.

Injected exceptions happen around the real AsyncSession.commit() call. The
database still performs the actual COMMIT or rollback; only the caller-visible
result is faulted.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.agent.checkpoint import CheckpointManager
from app.core.config import Settings
from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.models.task_event import TaskEvent
from app.models.tool_call import ToolCall
from app.services.finalization import FinalizationService
from tests.conftest import make_settings
from tests.integration.test_agent_graph_db import (
    _create_run,
    _handler,
    _plan_payload,
    _response,
    _step_payload,
)


class _FaultSession(AsyncSession):
    fault: str = "none"

    async def commit(self) -> None:
        if _FaultSession.fault == "before":
            raise ConnectionError("injected failure before PostgreSQL COMMIT")
        await super().commit()
        if _FaultSession.fault == "after":
            raise ConnectionError("injected failure after PostgreSQL COMMIT")


class _UnavailableFactory:
    def __call__(self) -> Any:
        raise ConnectionError("database temporarily unavailable")


@pytest_asyncio.fixture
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


@pytest_asyncio.fixture
async def fault_engine(migrated_db: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(migrated_db, pool_size=2, max_overflow=2)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def fault_factory(
    fault_engine: AsyncEngine,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    _FaultSession.fault = "none"
    yield async_sessionmaker(fault_engine, expire_on_commit=False, class_=_FaultSession)
    _FaultSession.fault = "none"


async def _event_count(session: AsyncSession, run_id: uuid.UUID, event_type: str) -> int:
    return int(
        (
            await session.execute(
                select(func.count())
                .select_from(TaskEvent)
                .where(TaskEvent.run_id == run_id, TaskEvent.event_type == event_type)
            )
        ).scalar_one()
    )


async def _verified_outcome(
    *,
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
    objective: str,
) -> tuple[Any, Any]:
    from app.providers.fake import FakeProvider

    fixture = await _create_run(session_factory, objective=objective)
    scripted = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=scripted,
    )
    outcome = await handler.run(fixture.context())
    assert outcome.status == "stage_completed" and outcome.stage_outcome == "verified"
    return fixture, (outcome, scripted)


async def test_commit_failure_before_postgres_commit_rolls_back_and_recovers(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
    fault_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, payload = await _verified_outcome(
        graph_settings=graph_settings,
        checkpoint_manager=checkpoint_manager,
        session_factory=session_factory,
        objective="commit before",
    )
    outcome, scripted = payload

    _FaultSession.fault = "before"
    service = FinalizationService(fault_factory)
    result = await service.finalize_outcome(fixture.context(), outcome)
    assert result.status == "retryable"

    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
        completed = await _event_count(session, fixture.run_id, "run_completed")
        failed = await _event_count(session, fixture.run_id, "run_failed")
    assert task is not None and task.status == "running" and task.final_answer is None
    assert run is not None and run.status == "running"
    assert completed == 0 and failed == 0
    assert len(scripted.requests) == 1

    _FaultSession.fault = "none"
    retried = await service.finalize_outcome(fixture.context(), outcome)
    assert retried.status == "committed"
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
    assert task is not None and task.status == "completed" and task.final_answer
    assert run is not None and run.status == "completed"
    assert len(scripted.requests) == 1


async def test_commit_succeeded_but_caller_saw_error_is_already_terminal_on_retry(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
    fault_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, payload = await _verified_outcome(
        graph_settings=graph_settings,
        checkpoint_manager=checkpoint_manager,
        session_factory=session_factory,
        objective="commit after",
    )
    outcome, scripted = payload

    _FaultSession.fault = "after"
    service = FinalizationService(fault_factory)
    ambiguous = await service.finalize_outcome(fixture.context(), outcome)
    assert ambiguous.status == "retryable"

    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
        completed = await _event_count(session, fixture.run_id, "run_completed")
    assert task is not None and task.status == "completed"
    assert run is not None and run.status == "completed"
    assert task.final_answer is not None
    original_answer = task.final_answer
    assert completed == 1

    # Database temporarily unreachable: never guess, never write FAILED.
    unavailable = FinalizationService(_UnavailableFactory())  # type: ignore[arg-type]
    unavailable_result = await unavailable.finalize_outcome(fixture.context(), outcome)
    assert unavailable_result.status == "retryable"
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
    assert task is not None and task.status == "completed"
    assert run is not None and run.status == "completed"

    _FaultSession.fault = "none"
    retried = await service.finalize_outcome(
        fixture.context(), replace(outcome, final_answer="different answer")
    )
    assert retried.status == "already_terminal"
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        completed = await _event_count(session, fixture.run_id, "run_completed")
    assert task is not None and task.final_answer == original_answer
    assert completed == 1
    assert len(scripted.requests) == 1


async def test_permanent_conflict_never_leaves_running_tool_call_behind(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """A failed terminal must resolve every pending/running tool call."""
    fixture, payload = await _verified_outcome(
        graph_settings=graph_settings,
        checkpoint_manager=checkpoint_manager,
        session_factory=session_factory,
        objective="blocked with unresolved tool",
    )
    outcome, scripted = payload

    async with session_factory() as session:
        call = (
            await session.execute(select(ToolCall).where(ToolCall.run_id == fixture.run_id))
        ).scalar_one()
        assert call.status == "completed"
        call.status = "running"
        call.completed_at = None
        await session.commit()

    service = FinalizationService(session_factory)
    result = await service.finalize_outcome(fixture.context(), outcome)
    assert result.status == "blocked"

    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
        call = await session.get(ToolCall, call.id)
        completed_events = await _event_count(session, fixture.run_id, "run_completed")
        failed_events = await _event_count(session, fixture.run_id, "run_failed")
    assert task is not None and task.status == "failed"
    assert task.final_answer is None
    assert task.failure_reason is not None
    assert task.failure_reason.startswith("finalization_blocked:")
    assert run is not None and run.status == "failed"
    assert call is not None and call.status in ("completed", "failed", "uncertain")
    assert completed_events == 0 and failed_events == 1
    assert len(scripted.requests) == 1
