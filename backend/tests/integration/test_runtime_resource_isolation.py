"""Batch 03-B-D D2: checkpoint resource failures vs lease loss.

Uses the real psycopg checkpoint pool, LangGraph checkpoint schema and the real
GraphExecutionHandler/ExecutionManager/RecoveryService paths.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.checkpoint import (
    CheckpointBusyError,
    CheckpointFenceError,
    CheckpointManager,
)
from app.agent.coordinator import ExecutionCoordinator
from app.agent.errors import RuntimeResourceBusyError
from app.agent.manager import ExecutionContext, ExecutionManager
from app.agent.recovery import RecoveryService
from app.agent.runtime import GraphExecutionHandler
from app.core.config import Settings
from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.models.task_event import TaskEvent
from app.repositories.execution_run import ClaimedRun, ExecutionRunRepository, LeaseFence
from app.services.approval import ApprovalService
from app.services.run import RunStateService
from app.services.sse import AcquireResult, SSEConnectionManager
from tests.conftest import make_settings
from tests.integration.test_agent_graph_db import (
    _create_run,
    _handler,
    _plan_payload,
    _step_payload,
)
from tests.integration.test_checkpoint import (
    _checkpoint,
    _config,
)
from tests.integration.test_checkpoint import (
    _create_run as _create_checkpoint_run,
)
from tests.integration.test_graph_handler_runtime import _BlockingProvider


@pytest.fixture
def graph_settings(migrated_db: str) -> Settings:
    return make_settings(
        migrated_db,
        checkpoint_pool_min_size=1,
        checkpoint_pool_max_size=1,
        checkpoint_pool_timeout_seconds=0.2,
        checkpoint_lock_timeout_seconds=1,
        checkpoint_statement_timeout_seconds=10,
    )


@pytest_asyncio.fixture
async def checkpoint_manager(
    graph_settings: Settings, checkpoint_ready: str
) -> AsyncIterator[CheckpointManager]:
    manager = CheckpointManager(graph_settings)
    await manager.start()
    try:
        yield manager
    finally:
        await manager.close()


def test_busy_is_not_a_fence_subclass() -> None:
    assert not issubclass(CheckpointBusyError, CheckpointFenceError)


async def test_checkpoint_pool_exhaustion_is_busy_not_fence(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    run_id, thread_id, fence = await _create_checkpoint_run(session_factory)
    saver = checkpoint_manager.fenced(run_id=run_id, thread_id=thread_id, fence=fence)
    async with checkpoint_manager.pool.connection():
        with pytest.raises(CheckpointBusyError):
            await saver.aput(_config(thread_id), _checkpoint(1), {"source": "loop", "step": 0}, {})
        with pytest.raises(CheckpointBusyError):
            await saver.aget_tuple(_config(thread_id))
    # Pool release restores real checkpoint writes; no fabricated success.
    await saver.aput(_config(thread_id), _checkpoint(2), {"source": "loop", "step": 1}, {})
    stored = await saver.aget_tuple(_config(thread_id))
    assert stored is not None and stored.checkpoint["channel_values"]["value"] == 2


async def test_fake_provider_runtime_completes_with_active_sse_connections(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="runtime with SSE")
    provider = _BlockingProvider(payload=_plan_payload([_step_payload("calc")]))
    provider.release.set()
    handler: GraphExecutionHandler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,  # type: ignore[arg-type]
    )
    sse = SSEConnectionManager(max_connections_per_user=5, max_global_connections=30)
    users = [uuid.uuid4() for _ in range(3)]
    for user in users:
        assert sse.acquire(user) is AcquireResult.OK
    try:
        outcome = await asyncio.wait_for(handler.run(fixture.context()), timeout=30)
        assert outcome.status == "stage_completed"
        assert outcome.stage_outcome == "verified"
        assert sse.active_connections == 3
    finally:
        for user in users:
            sse.release(user)


async def test_handler_pool_exhaustion_is_resource_busy_and_keeps_run_non_terminal(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="checkpoint pool busy")
    handler: GraphExecutionHandler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=_BlockingProvider(),  # type: ignore[arg-type]
    )
    async with checkpoint_manager.pool.connection():
        with pytest.raises(RuntimeResourceBusyError):
            await asyncio.wait_for(handler.run(fixture.context()), timeout=10)

    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
        task = await session.get(Task, fixture.task_id)
        events = list(
            (await session.execute(select(TaskEvent).where(TaskEvent.run_id == fixture.run_id)))
            .scalars()
            .all()
        )
    assert run is not None and run.status == "running"
    assert run.execution_owner == fixture.fence.owner
    assert run.lease_generation == fixture.fence.generation
    assert task is not None and task.status == "running"
    assert all(event.event_type not in ("run_failed", "run_completed") for event in events)


class _BusyHandler:
    async def run(self, context: ExecutionContext) -> Any:
        raise RuntimeResourceBusyError("simulated checkpoint pool timeout")


class _PoolTimeoutHandler:
    async def run(self, context: ExecutionContext) -> Any:
        raise SQLAlchemyTimeoutError("simulated business pool timeout")


class _NonResourceOperationalHandler:
    async def run(self, context: ExecutionContext) -> Any:
        raise OperationalError(
            "SELECT 1",
            {},
            Exception("driver error without resource evidence"),
        )


class _FakeSqlstateHandler:
    async def run(self, context: ExecutionContext) -> Any:
        class FakeDriverError(Exception):
            sqlstate = "55P03"

        raise OperationalError(
            "SELECT 1",
            {},
            FakeDriverError("application failure with a fake sqlstate"),
        )


class _ContextValueErrorHandler:
    async def run(self, context: ExecutionContext) -> Any:
        try:
            raise OperationalError("SELECT 1", {}, Exception("connection lost"))
        except OperationalError:
            raise ValueError("application bug") from None


class _BlockingHandler:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def run(self, context: ExecutionContext) -> Any:
        self.started.set()
        await self.release.wait()
        raise RuntimeResourceBusyError("stopped after heartbeat check")


async def test_manager_does_not_finalize_on_resource_busy(
    migrated_db: str, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    settings = make_settings(migrated_db, lease_ttl_seconds=60)
    fixture = await _create_run(session_factory, objective="manager busy")
    claimed = ClaimedRun(
        run_id=fixture.run_id,
        task_id=fixture.task_id,
        user_id=fixture.user_id,
        fence=fixture.fence,
    )
    manager = ExecutionManager(
        session_factory=session_factory,
        run_state=RunStateService(session_factory),
        handler=_BusyHandler(),  # type: ignore[arg-type]
        instance_id="busy-worker",
        heartbeat_interval_seconds=60,
        lease_ttl_seconds=settings.lease_ttl_seconds,
    )
    record = await manager.start(claimed)
    assert record is not None and record.task is not None
    await asyncio.wait_for(record.task, timeout=10)
    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
        task = await session.get(Task, fixture.task_id)
        events = list(
            (await session.execute(select(TaskEvent).where(TaskEvent.run_id == fixture.run_id)))
            .scalars()
            .all()
        )
    assert run is not None and run.status == "running"
    assert task is not None and task.status == "running"
    assert all(event.event_type not in ("run_failed", "run_completed") for event in events)


async def test_manager_does_not_finalize_on_business_pool_timeout(
    migrated_db: str, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    settings = make_settings(migrated_db, lease_ttl_seconds=60)
    fixture = await _create_run(session_factory, objective="manager pool timeout")
    claimed = ClaimedRun(
        run_id=fixture.run_id,
        task_id=fixture.task_id,
        user_id=fixture.user_id,
        fence=fixture.fence,
    )
    manager = ExecutionManager(
        session_factory=session_factory,
        run_state=RunStateService(session_factory),
        handler=_PoolTimeoutHandler(),  # type: ignore[arg-type]
        instance_id="pool-timeout-worker",
        heartbeat_interval_seconds=60,
        lease_ttl_seconds=settings.lease_ttl_seconds,
    )
    record = await manager.start(claimed)
    assert record is not None and record.task is not None
    await asyncio.wait_for(record.task, timeout=10)
    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
        task = await session.get(Task, fixture.task_id)
        events = list(
            (await session.execute(select(TaskEvent).where(TaskEvent.run_id == fixture.run_id)))
            .scalars()
            .all()
        )
    assert run is not None and run.status == "running"
    assert task is not None and task.status == "running"
    assert all(event.event_type not in ("run_failed", "run_completed") for event in events)


@pytest.mark.parametrize(
    "handler",
    [
        _NonResourceOperationalHandler(),
        _ContextValueErrorHandler(),
        _FakeSqlstateHandler(),
    ],
    ids=[
        "non_resource_operational",
        "value_error_with_operational_context",
        "fake_sqlstate_operational",
    ],
)
async def test_manager_finalizes_non_transient_handler_failures(
    migrated_db: str,
    session_factory: async_sessionmaker[AsyncSession],
    handler: Any,
) -> None:
    settings = make_settings(migrated_db, lease_ttl_seconds=60)
    fixture = await _create_run(session_factory, objective="non-transient handler failure")
    claimed = ClaimedRun(
        run_id=fixture.run_id,
        task_id=fixture.task_id,
        user_id=fixture.user_id,
        fence=fixture.fence,
    )
    manager = ExecutionManager(
        session_factory=session_factory,
        run_state=RunStateService(session_factory),
        handler=handler,
        instance_id="non-transient-worker",
        heartbeat_interval_seconds=60,
        lease_ttl_seconds=settings.lease_ttl_seconds,
    )
    record = await manager.start(claimed)
    assert record is not None and record.task is not None
    await asyncio.wait_for(record.task, timeout=10)
    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
        task = await session.get(Task, fixture.task_id)
        events = list(
            (await session.execute(select(TaskEvent).where(TaskEvent.run_id == fixture.run_id)))
            .scalars()
            .all()
        )
    assert task is not None and task.status == "failed"
    assert task.failure_reason is not None
    assert run is not None and run.status == "failed"
    assert [event.event_type for event in events].count("run_failed") == 1
    assert "run_completed" not in [event.event_type for event in events]


async def test_heartbeat_pool_timeout_does_not_cancel_handler(
    migrated_db: str,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = make_settings(migrated_db, lease_ttl_seconds=60)
    fixture = await _create_run(session_factory, objective="heartbeat pool timeout")
    claimed = ClaimedRun(
        run_id=fixture.run_id,
        task_id=fixture.task_id,
        user_id=fixture.user_id,
        fence=fixture.fence,
    )

    async def _pool_timeout(*args: Any, **kwargs: Any) -> bool:
        raise SQLAlchemyTimeoutError("simulated heartbeat pool timeout")

    monkeypatch.setattr(ExecutionRunRepository, "renew_lease", _pool_timeout)
    handler = _BlockingHandler()
    manager = ExecutionManager(
        session_factory=session_factory,
        run_state=RunStateService(session_factory),
        handler=handler,  # type: ignore[arg-type]
        instance_id="heartbeat-worker",
        heartbeat_interval_seconds=0.01,
        lease_ttl_seconds=settings.lease_ttl_seconds,
    )
    record = await manager.start(claimed)
    assert record is not None and record.task is not None
    await asyncio.wait_for(handler.started.wait(), timeout=5)
    await asyncio.sleep(0.1)
    assert record.task.done() is False
    assert record.lease_lost is False
    handler.release.set()
    await asyncio.wait_for(record.task, timeout=10)


async def test_coordinator_releases_execution_slot_on_resource_busy(
    migrated_db: str, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    settings = make_settings(migrated_db, max_concurrent_tasks=2, lease_ttl_seconds=60)
    fixture = await _create_run(session_factory, objective="slot busy")
    claimed = ClaimedRun(
        run_id=fixture.run_id,
        task_id=fixture.task_id,
        user_id=fixture.user_id,
        fence=fixture.fence,
    )
    coordinator = ExecutionCoordinator(
        settings=settings,
        session_factory=session_factory,
        handler=_BusyHandler(),  # type: ignore[arg-type]
    )
    assert await coordinator.try_acquire_execution_slot()
    assert coordinator.available_slots == 1
    started = await coordinator.start_with_slot(claimed, None)
    assert started is True
    record = coordinator.manager._records.get(fixture.run_id)
    assert record is not None and record.task is not None
    await asyncio.wait_for(record.task, timeout=10)
    await _wait_until_slot(coordinator)
    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
    assert run is not None and run.status == "running"


async def _wait_until_slot(coordinator: ExecutionCoordinator) -> None:
    for _ in range(200):
        if coordinator.available_slots == coordinator.settings.max_concurrent_tasks:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("execution slot was not released")


class _RecordingAdmission:
    def __init__(self) -> None:
        self.claimed: ClaimedRun | None = None
        self.resume: dict[str, Any] | None = None

    async def try_acquire_execution_slot(self) -> bool:
        return True

    async def start_with_slot(self, claimed: ClaimedRun, resume: dict[str, Any] | None) -> bool:
        self.claimed = claimed
        self.resume = resume
        return True

    def release_execution_slot(self) -> None:
        return None


async def test_expired_lease_after_resource_busy_is_taken_over_by_recovery(
    migrated_db: str, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    settings = make_settings(
        migrated_db,
        recovery_scan_interval_seconds=0.05,
        lease_ttl_seconds=60,
    )
    fixture = await _create_run(session_factory, objective="recovery after busy")
    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE execution_runs SET lease_expires_at = clock_timestamp() "
                "- interval '5 seconds' WHERE id = :id"
            ),
            {"id": fixture.run_id},
        )
        await session.commit()

    admission = _RecordingAdmission()
    recovery = RecoveryService(
        settings=settings,
        session_factory=session_factory,
        instance_id="recovery-test",
        approvals=ApprovalService(
            session_factory=session_factory,
            approval_ttl_seconds=settings.approval_ttl_seconds,
        ),
        admission=admission,  # type: ignore[arg-type]
    )
    await recovery.scan_once()
    assert admission.claimed is not None
    assert admission.claimed.run_id == fixture.run_id
    assert admission.resume is None
    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
    assert run is not None
    assert run.execution_owner == "recovery-test"
    assert run.lease_generation == fixture.fence.generation + 1


async def test_real_fence_failure_is_still_lease_lost(
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    run_id, thread_id, fence = await _create_checkpoint_run(session_factory)
    stale = LeaseFence(owner=fence.owner, generation=fence.generation + 1)
    saver = checkpoint_manager.fenced(run_id=run_id, thread_id=thread_id, fence=stale)
    with pytest.raises(CheckpointFenceError):
        await saver.aput(_config(thread_id), _checkpoint(1), {"source": "loop", "step": 0}, {})
    assert not isinstance(CheckpointBusyError("x"), CheckpointFenceError)


async def test_checkpoint_pool_timeout_does_not_release_valid_lease(
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    run_id, thread_id, fence = await _create_checkpoint_run(session_factory)
    saver = checkpoint_manager.fenced(run_id=run_id, thread_id=thread_id, fence=fence)
    async with checkpoint_manager.pool.connection():
        with pytest.raises(CheckpointBusyError):
            await saver.aput(_config(thread_id), _checkpoint(1), {"source": "loop", "step": 0}, {})
    async with session_factory() as session:
        run = await session.get(ExecutionRun, run_id)
    assert run is not None
    assert run.execution_owner == fence.owner
    assert run.lease_generation == fence.generation
    assert run.status in ("running", "waiting_approval")
