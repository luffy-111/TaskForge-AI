"""C-D retention services against real PostgreSQL and Checkpoint storage."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from langgraph.checkpoint.base import empty_checkpoint
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.checkpoint import CheckpointManager
from app.core.config import Settings
from app.models.approval import Approval
from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.models.task_event import TaskEvent
from app.models.tool_call import ToolCall
from app.models.tool_result import ToolResult
from app.repositories.user import UserRepository
from app.services.retention import (
    CHECKPOINT_RETENTION_DAYS,
    EVENT_RETENTION_DAYS,
    TOOL_LOG_RETENTION_DAYS,
    CheckpointRetentionService,
    EventRetentionService,
    ToolLogRetentionService,
)
from tests.conftest import make_settings


@pytest.fixture
def retention_settings(migrated_db: str) -> Settings:
    return make_settings(
        migrated_db,
        checkpoint_pool_min_size=1,
        checkpoint_pool_max_size=4,
        checkpoint_lock_timeout_seconds=2,
        checkpoint_statement_timeout_seconds=10,
    )


@pytest_asyncio.fixture
async def checkpoints(
    retention_settings: Settings, checkpoint_ready: str
) -> AsyncIterator[CheckpointManager]:
    manager = CheckpointManager(retention_settings)
    await manager.start()
    try:
        yield manager
    finally:
        await manager.close()


def _old(days: int) -> datetime:
    return datetime.now(UTC) - timedelta(days=days)


async def _seed_run(
    factory: async_sessionmaker[AsyncSession],
    *,
    terminal: bool = True,
    age_days: int = 0,
    events: int = 0,
    tools: int = 0,
    approval_linked: int = 0,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, list[uuid.UUID]]:
    async with factory() as session:
        user = await UserRepository(session).create(
            email=f"ret-{uuid.uuid4().hex}@example.com", password_hash="h", nickname=None
        )
        status = "completed" if terminal else "running"
        task = Task(
            user_id=user.id,
            objective="retention",
            status=status,
            final_answer="kept answer" if terminal else None,
        )
        session.add(task)
        await session.flush()
        run = ExecutionRun(
            task_id=task.id,
            run_number=1,
            thread_id=f"tf-ret-{uuid.uuid4()}",
            status=status,
            last_event_sequence=events,
            completed_at=_old(age_days) if terminal else None,
            token_usage={"total_tokens": 10},
        )
        session.add(run)
        await session.flush()
        for sequence in range(1, events + 1):
            session.add(
                TaskEvent(
                    task_id=task.id,
                    run_id=run.id,
                    event_type="plan_created",
                    event_source="runtime",
                    event_data={"step": sequence},
                    sequence_number=sequence,
                )
            )
        call_ids: list[uuid.UUID] = []
        for index in range(tools + approval_linked):
            call = ToolCall(
                run_id=run.id,
                logical_call_id=f"call-{index}",
                tool_name="calculator",
                request_hash=f"{index + 1:064x}",
                input_params={"expression": "1+1"},
                status="completed",
                risk_level="low",
                requires_approval=False,
                started_at=_old(age_days + 1),
                completed_at=_old(age_days + 1),
            )
            session.add(call)
            await session.flush()
            session.add(
                ToolResult(
                    tool_call_id=call.id,
                    attempt_number=1,
                    outcome="succeeded",
                    output_data={"result": 2},
                )
            )
            call_ids.append(call.id)
            if index >= tools:
                session.add(
                    Approval(
                        task_id=task.id,
                        run_id=run.id,
                        user_id=user.id,
                        tool_call_id=call.id,
                        approval_type="tool",
                        title="approval",
                        risk_level="low",
                        request_hash=call.request_hash,
                        status="approved",
                        decided_at=datetime.now(UTC),
                        expires_at=datetime.now(UTC) + timedelta(days=1),
                    )
                )
        await session.commit()
        return user.id, task.id, run.id, call_ids


@pytest.mark.asyncio
async def test_event_retention_advances_floor_and_keeps_core_records(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _, task_id, old_run, _ = await _seed_run(
        session_factory, age_days=EVENT_RETENTION_DAYS + 1, events=3
    )
    _, _, recent_run, _ = await _seed_run(session_factory, age_days=1, events=2)
    _, _, active_run, _ = await _seed_run(session_factory, terminal=False, events=2)

    service = EventRetentionService(session_factory)
    dry = await service.run(apply=False, batch_size=10, max_batches=5)
    assert dry.dry_run and dry.eligible >= 1 and dry.deleted == 0
    async with session_factory() as session:
        assert (
            await session.execute(select(func.count()).select_from(TaskEvent))
        ).scalar_one() == 7

    stats = await service.run(apply=True, batch_size=10, max_batches=5)
    assert stats.deleted >= 1 and stats.deleted_rows >= 3
    async with session_factory() as session:
        old = await session.get(ExecutionRun, old_run)
        recent = await session.get(ExecutionRun, recent_run)
        active = await session.get(ExecutionRun, active_run)
        task = await session.get(Task, task_id)
        old_count = (
            await session.execute(
                select(func.count()).select_from(TaskEvent).where(TaskEvent.run_id == old_run)
            )
        ).scalar_one()
    assert old is not None and old.event_history_floor == 4 and old.last_event_sequence == 3
    assert old_count == 0
    assert recent is not None and recent.event_history_floor == 0
    assert active is not None and active.event_history_floor == 0
    assert task is not None and task.final_answer == "kept answer"

    again = await service.run(apply=True, batch_size=10, max_batches=5)
    assert again.deleted == 0


@pytest.mark.asyncio
async def test_tool_retention_preserves_approval_linked_logs_and_marks_counts(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _, _, run_id, calls = await _seed_run(
        session_factory,
        age_days=TOOL_LOG_RETENTION_DAYS + 1,
        tools=1,
        approval_linked=1,
    )
    service = ToolLogRetentionService(session_factory)
    dry = await service.run(apply=False)
    assert dry.eligible >= 1 and dry.deleted == 0
    async with session_factory() as session:
        assert (await session.execute(select(func.count()).select_from(ToolCall))).scalar_one() == 2

    stats = await service.run(apply=True)
    assert stats.deleted >= 1 and stats.deleted_rows >= 1
    async with session_factory() as session:
        run = await session.get(ExecutionRun, run_id)
        remaining = list(
            (await session.execute(select(ToolCall).where(ToolCall.run_id == run_id)))
            .scalars()
            .all()
        )
        results = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(ToolResult)
                    .where(ToolResult.tool_call_id == calls[-1])
                )
            ).scalar_one()
        )
    assert run is not None
    assert run.tool_logs_cleared_at is not None
    assert run.tool_logs_cleared_count == 1
    assert run.tool_logs_retained_count == 1
    assert len(remaining) == 1 and remaining[0].id == calls[-1]
    assert results == 1

    again = await service.run(apply=True)
    assert again.deleted == 0


@pytest.mark.asyncio
async def test_tool_retention_all_retained_and_no_tools(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _, _, retained_run, _ = await _seed_run(
        session_factory, age_days=TOOL_LOG_RETENTION_DAYS + 1, approval_linked=1
    )
    _, _, empty_run, _ = await _seed_run(session_factory, age_days=TOOL_LOG_RETENTION_DAYS + 1)
    await ToolLogRetentionService(session_factory).run(apply=True, max_batches=10)
    async with session_factory() as session:
        retained = await session.get(ExecutionRun, retained_run)
        empty = await session.get(ExecutionRun, empty_run)
    assert retained is not None
    assert retained.tool_logs_cleared_count == 0 and retained.tool_logs_retained_count == 1
    assert empty is not None and empty.tool_logs_cleared_at is None


@pytest.mark.asyncio
async def test_tool_retention_progresses_past_zero_tool_runs(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Marker-less zero-tool runs must not pin the oldest-first scan."""
    for _ in range(3):
        await _seed_run(session_factory, age_days=TOOL_LOG_RETENTION_DAYS + 30)
    _, _, tool_run, _ = await _seed_run(
        session_factory, age_days=TOOL_LOG_RETENTION_DAYS + 1, tools=1
    )
    stats = await ToolLogRetentionService(session_factory).run(
        apply=True, batch_size=1, max_batches=2
    )
    assert stats.deleted == 1
    async with session_factory() as session:
        run = await session.get(ExecutionRun, tool_run)
        remaining = (
            await session.execute(
                select(func.count()).select_from(ToolCall).where(ToolCall.run_id == tool_run)
            )
        ).scalar_one()
    assert run is not None and run.tool_logs_cleared_at is not None
    assert run.tool_logs_cleared_count == 1
    assert remaining == 0


@pytest.mark.asyncio
async def test_checkpoint_retention_uses_official_delete_and_marks_success(
    session_factory: async_sessionmaker[AsyncSession],
    checkpoints: CheckpointManager,
) -> None:
    _, _, run_id, _ = await _seed_run(session_factory, terminal=False)
    async with session_factory() as session:
        run = await session.get(ExecutionRun, run_id)
        task = await session.get(Task, run.task_id)
        assert run is not None and task is not None
        fence_owner, generation = "ret-worker", 1
        run.execution_owner = fence_owner
        run.lease_generation = generation
        run.lease_expires_at = datetime.now(UTC) + timedelta(minutes=5)
        await session.commit()
        thread_id = run.thread_id
    from app.repositories.execution_run import LeaseFence

    saver = checkpoints.fenced(
        run_id=run_id,
        thread_id=thread_id,
        fence=LeaseFence(owner=fence_owner, generation=generation),
    )
    checkpoint = empty_checkpoint()
    checkpoint["channel_values"] = {"value": 1}
    checkpoint["channel_versions"] = {"value": 1}
    await saver.aput(
        {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}},
        checkpoint,
        {"source": "loop", "step": 0},
        {"value": 1},
    )
    async with session_factory() as session:
        run = await session.get(ExecutionRun, run_id)
        task = await session.get(Task, run.task_id)
        assert run is not None and task is not None
        run.status = "completed"
        run.completed_at = _old(CHECKPOINT_RETENTION_DAYS + 1)
        run.execution_owner = None
        run.lease_expires_at = None
        task.status = "completed"
        task.final_answer = "kept"
        await session.commit()

    service = CheckpointRetentionService(session_factory, checkpoints)
    dry = await service.run(apply=False)
    assert dry.eligible >= 1
    stats = await service.run(apply=True)
    assert stats.deleted >= 1
    async with session_factory() as session:
        run = await session.get(ExecutionRun, run_id)
    assert run is not None and run.checkpoint_deleted_at is not None
    from app.agent.checkpoint import CheckpointFenceError

    with pytest.raises(CheckpointFenceError):
        await saver.aput(
            {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}},
            checkpoint,
            {"source": "loop", "step": 1},
            {"value": 2},
        )
    async with checkpoints.pool.connection() as conn:
        count = await (
            await conn.execute(
                "SELECT count(*) AS n FROM checkpoints WHERE thread_id = %s", (thread_id,)
            )
        ).fetchone()
    assert count is not None and count["n"] == 0

    # Official delete is idempotent even after the business marker exists.
    await checkpoints.delete_thread(thread_id)
    again = await service.run(apply=True)
    assert again.deleted == 0


@pytest.mark.asyncio
async def test_checkpoint_retention_keeps_active_and_recent_threads(
    session_factory: async_sessionmaker[AsyncSession],
    checkpoints: CheckpointManager,
) -> None:
    _, _, recent_run, _ = await _seed_run(session_factory, age_days=CHECKPOINT_RETENTION_DAYS - 1)
    _, _, active_run, _ = await _seed_run(session_factory, terminal=False)
    stats = await CheckpointRetentionService(session_factory, checkpoints).run(apply=True)
    assert stats.deleted == 0
    async with session_factory() as session:
        recent = await session.get(ExecutionRun, recent_run)
        active = await session.get(ExecutionRun, active_run)
    assert recent is not None and recent.checkpoint_deleted_at is None
    assert active is not None and active.checkpoint_deleted_at is None


@pytest.mark.asyncio
async def test_event_retention_is_concurrency_safe(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    import asyncio

    runs = [(await _seed_run(session_factory, age_days=91, events=2))[2] for _ in range(3)]
    services = [EventRetentionService(session_factory) for _ in range(2)]
    results = await asyncio.gather(
        *(service.run(apply=True, max_batches=5) for service in services)
    )
    assert sum(item.deleted for item in results) == 3
    async with session_factory() as session:
        for run_id in runs:
            run = await session.get(ExecutionRun, run_id)
            assert run is not None and run.event_history_floor == 3


@pytest.mark.asyncio
async def test_checkpoint_retention_retries_after_delete_failure(
    session_factory: async_sessionmaker[AsyncSession],
    checkpoints: CheckpointManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.repositories.execution_run import LeaseFence

    _, _, run_id, _ = await _seed_run(session_factory, terminal=False)
    async with session_factory() as session:
        run = await session.get(ExecutionRun, run_id)
        assert run is not None
        run.execution_owner = "ret-fail"
        run.lease_generation = 1
        run.lease_expires_at = datetime.now(UTC) + timedelta(minutes=5)
        await session.commit()
        thread_id = run.thread_id
    saver = checkpoints.fenced(
        run_id=run_id,
        thread_id=thread_id,
        fence=LeaseFence(owner="ret-fail", generation=1),
    )
    checkpoint = empty_checkpoint()
    checkpoint["channel_values"] = {"value": 1}
    checkpoint["channel_versions"] = {"value": 1}
    await saver.aput(
        {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}},
        checkpoint,
        {"source": "loop", "step": 0},
        {"value": 1},
    )
    async with session_factory() as session:
        run = await session.get(ExecutionRun, run_id)
        task = await session.get(Task, run.task_id)
        assert run is not None and task is not None
        run.status = "completed"
        run.completed_at = _old(31)
        run.execution_owner = None
        run.lease_expires_at = None
        task.status = "completed"
        task.final_answer = "kept"
        await session.commit()

    original = checkpoints.delete_thread
    failing = True

    async def flaky(thread: str) -> None:
        if failing:
            raise RuntimeError("checkpoint temporarily unavailable")
        await original(thread)

    monkeypatch.setattr(checkpoints, "delete_thread", flaky)
    service = CheckpointRetentionService(session_factory, checkpoints)
    first = await service.run(apply=True)
    assert first.failed >= 1
    async with session_factory() as session:
        run = await session.get(ExecutionRun, run_id)
    assert run is not None and run.checkpoint_deleted_at is None

    failing = False
    second = await service.run(apply=True)
    assert second.deleted >= 1
    async with session_factory() as session:
        run = await session.get(ExecutionRun, run_id)
    assert run is not None and run.checkpoint_deleted_at is not None


@pytest.mark.asyncio
async def test_event_retention_transaction_failure_rolls_back_floor_and_rows(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _, _, run_id, _ = await _seed_run(session_factory, age_days=91, events=2)
    async with session_factory() as session:
        await session.execute(
            text(
                "CREATE OR REPLACE FUNCTION tf_block_event_delete() RETURNS trigger "
                "LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'blocked'; END; $$"
            )
        )
        await session.execute(
            text(
                "CREATE TRIGGER tf_block_event_delete BEFORE DELETE ON task_events "
                "FOR EACH ROW EXECUTE FUNCTION tf_block_event_delete()"
            )
        )
        await session.commit()
    try:
        stats = await EventRetentionService(session_factory).run(apply=True)
        assert stats.failed >= 1
        assert stats.failures
        assert stats.failed == len(stats.failures)
        assert all(
            item["resource_id"] == str(run_id)
            and item["category"] == "unexpected_error"
            and item["retryable"] is True
            for item in stats.failures
        )
        assert stats.as_payload()["failures_truncated"] is False
        async with session_factory() as session:
            run = await session.get(ExecutionRun, run_id)
            events = (
                await session.execute(
                    select(func.count()).select_from(TaskEvent).where(TaskEvent.run_id == run_id)
                )
            ).scalar_one()
        assert run is not None and run.event_history_floor == 0
        assert events == 2
    finally:
        async with session_factory() as session:
            await session.execute(
                text("DROP TRIGGER IF EXISTS tf_block_event_delete ON task_events")
            )
            await session.execute(text("DROP FUNCTION IF EXISTS tf_block_event_delete()"))
            await session.commit()


@pytest.mark.asyncio
async def test_tool_retention_transaction_failure_keeps_logs_and_marker(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _, _, run_id, _ = await _seed_run(session_factory, age_days=91, tools=1)
    async with session_factory() as session:
        await session.execute(
            text(
                "CREATE OR REPLACE FUNCTION tf_block_tool_delete() RETURNS trigger "
                "LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'blocked'; END; $$"
            )
        )
        await session.execute(
            text(
                "CREATE TRIGGER tf_block_tool_delete BEFORE DELETE ON tool_calls "
                "FOR EACH ROW EXECUTE FUNCTION tf_block_tool_delete()"
            )
        )
        await session.commit()
    try:
        stats = await ToolLogRetentionService(session_factory).run(apply=True)
        assert stats.failed >= 1
        assert stats.failures
        assert stats.failed == len(stats.failures)
        assert all(
            item["resource_id"] == str(run_id)
            and item["category"] == "unexpected_error"
            and item["retryable"] is True
            for item in stats.failures
        )
        async with session_factory() as session:
            run = await session.get(ExecutionRun, run_id)
            calls = (
                await session.execute(
                    select(func.count()).select_from(ToolCall).where(ToolCall.run_id == run_id)
                )
            ).scalar_one()
        assert run is not None and run.tool_logs_cleared_at is None
        assert calls == 1
    finally:
        async with session_factory() as session:
            await session.execute(text("DROP TRIGGER IF EXISTS tf_block_tool_delete ON tool_calls"))
            await session.execute(text("DROP FUNCTION IF EXISTS tf_block_tool_delete()"))
            await session.commit()
