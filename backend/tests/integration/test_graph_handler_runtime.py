"""Graph Handler 的取消、停机、租约丢失与生产 fail-closed 测试。"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.checkpoint import CheckpointManager
from app.agent.errors import LeaseLostError, RuntimeNotConfiguredError
from app.agent.manager import ExecutionManager, ExecutionOutcome
from app.core.config import Settings
from app.main import create_app
from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.models.task_event import TaskEvent
from app.providers.base import BaseProvider
from app.providers.schemas import LLMRequest, LLMResponse, ModelCapabilities
from app.repositories.execution_run import ClaimedRun, ExecutionRunRepository
from app.repositories.user import UserRepository
from app.services.run import RunStateService
from tests.conftest import make_settings
from tests.integration.test_agent_graph_db import (
    _create_run,
    _handler,
    _plan_payload,
    _response,
    _step_payload,
)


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


class _BlockingProvider(BaseProvider):
    """在模型调用处阻塞，直到测试放行；用于确定性取消/租约丢失测试。"""

    def __init__(self, *, payload: dict[str, object] | None = None) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = False
        self._payload = payload

    @property
    def model(self) -> str:
        return "blocking-model"

    @property
    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(tool_calling=False)

    async def chat_completion(
        self, request: LLMRequest, *, attempt_guard: object = None
    ) -> LLMResponse:
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        if self._payload is None:
            raise AssertionError("BlockingProvider 没有配置响应")
        return _response(self._payload)

    async def aclose(self) -> None:
        return None


async def _run_fixture(session_factory: async_sessionmaker[AsyncSession], objective: str):
    return await _create_run(session_factory, objective=objective)


async def test_handler_responds_to_shutdown_event_and_keeps_run_non_terminal(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _run_fixture(session_factory, "停机测试")
    provider = _BlockingProvider()
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,  # type: ignore[arg-type]
    )
    task = asyncio.create_task(handler.run(fixture.context()))
    await asyncio.wait_for(provider.started.wait(), timeout=5)
    fixture.shutdown_event.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=5)
    assert provider.cancelled is True

    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
        task_row = await session.get(Task, fixture.task_id)
        events = list(
            (await session.execute(select(TaskEvent).where(TaskEvent.run_id == fixture.run_id)))
            .scalars()
            .all()
        )
    assert run is not None and run.status == "running"
    assert task_row is not None and task_row.status == "running"
    assert all(event.event_type not in ("run_failed", "run_completed") for event in events)


async def test_handler_cancellation_propagates_and_stops_provider(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _run_fixture(session_factory, "取消测试")
    provider = _BlockingProvider()
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,  # type: ignore[arg-type]
    )
    task = asyncio.create_task(handler.run(fixture.context()))
    await asyncio.wait_for(provider.started.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=5)
    assert provider.cancelled is True
    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
    assert run is not None and run.status == "running"


async def test_lease_loss_during_graph_is_not_written_as_business_failure(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _run_fixture(session_factory, "租约丢失测试")
    provider = _BlockingProvider(payload=_plan_payload([_step_payload("calc")]))
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,  # type: ignore[arg-type]
    )
    task = asyncio.create_task(handler.run(fixture.context()))
    await asyncio.wait_for(provider.started.wait(), timeout=5)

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
            fixture.run_id, owner="other-worker", ttl_seconds=60
        )
        assert takeover is not None
        await session.commit()

    provider.release.set()
    with pytest.raises(LeaseLostError):
        await asyncio.wait_for(task, timeout=10)

    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
        events = list(
            (await session.execute(select(TaskEvent).where(TaskEvent.run_id == fixture.run_id)))
            .scalars()
            .all()
        )
    assert run is not None and run.status == "running"
    assert all(event.event_type not in ("run_failed", "run_completed") for event in events)


async def test_production_runtime_fails_closed_without_handler(
    migrated_db: str, checkpoint_ready: str
) -> None:
    settings = make_settings(migrated_db, runtime_enabled=True)
    app = create_app(settings)
    with pytest.raises(RuntimeNotConfiguredError):
        async with app.router.lifespan_context(app):
            pass


async def test_graph_handler_is_not_default_wiring(migrated_db: str, checkpoint_ready: str) -> None:
    settings = make_settings(migrated_db, runtime_enabled=False)
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        assert app.state.coordinator is None


class _StageCompletedHandler:
    async def run(self, context: object) -> ExecutionOutcome:
        return ExecutionOutcome(
            status="stage_completed",
            final_answer=None,
            failure_reason="stage_only",
        )


async def _create_pending_claimed(
    session_factory: async_sessionmaker[AsyncSession],
) -> ClaimedRun:
    async with session_factory() as session:
        user = await UserRepository(session).create(
            email=f"stage-{uuid.uuid4().hex}@example.com",
            password_hash="h",
            nickname=None,
        )
        task = Task(user_id=user.id, objective="stage handler", status="pending")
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
        await session.commit()
        user_id, task_id, run_id = user.id, task.id, run.id
    async with session_factory() as session:
        fence = await ExecutionRunRepository(session).acquire_lease(
            run_id, owner="stage-worker", ttl_seconds=60
        )
        assert fence is not None
        await session.commit()
    return ClaimedRun(run_id=run_id, task_id=task_id, user_id=user_id, fence=fence)


async def test_manager_leaves_run_non_terminal_for_stage_completed(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    claimed = await _create_pending_claimed(session_factory)
    manager = ExecutionManager(
        session_factory=session_factory,
        run_state=RunStateService(session_factory),
        handler=_StageCompletedHandler(),  # type: ignore[arg-type]
        instance_id="stage-worker",
        heartbeat_interval_seconds=0.05,
        lease_ttl_seconds=60,
    )
    record = await manager.start(claimed)
    assert record is not None and record.task is not None
    await asyncio.wait_for(record.task, timeout=10)

    async with session_factory() as session:
        run = await session.get(ExecutionRun, claimed.run_id)
        task = await session.get(Task, claimed.task_id)
        events = list(
            (await session.execute(select(TaskEvent).where(TaskEvent.run_id == claimed.run_id)))
            .scalars()
            .all()
        )
    assert run is not None and run.status == "running"
    assert task is not None and task.status == "running"
    assert all(event.event_type not in ("run_completed", "run_failed") for event in events)
    assert manager.active_run_ids == frozenset()


class _CountingProvider(_BlockingProvider):
    """Blocking provider that also counts completed chat calls."""

    def __init__(self, *, payload: dict[str, object]) -> None:
        super().__init__(payload=payload)
        self.calls = 0

    async def chat_completion(
        self, request: LLMRequest, *, attempt_guard: object = None
    ) -> LLMResponse:
        response = await super().chat_completion(request, attempt_guard=attempt_guard)
        self.calls += 1
        return response


async def _disable_account(
    session_factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID
) -> None:
    from app.services.account_lifecycle import AccountLifecycleService

    async with session_factory() as session:
        await AccountLifecycleService(session).disable_user(
            user_id, actor_id="operator", reason="disabled during execution"
        )
        await session.commit()


async def _run_account_jobs(
    session_factory: async_sessionmaker[AsyncSession], graph_settings: Settings
) -> object:
    from app.services.account_lifecycle_jobs import AccountLifecycleJobService

    service = AccountLifecycleJobService(
        session_factory=session_factory,
        settings=graph_settings,
        owner=f"runtime-test-{uuid.uuid4()}",
    )
    return await service.run(apply=True)


async def test_disabled_before_model_call_blocks_execution_without_terminal_write(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _run_fixture(session_factory, "禁用后不再调用模型")
    provider = _CountingProvider(payload=_plan_payload([_step_payload("calc")]))
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,  # type: ignore[arg-type]
    )

    await _disable_account(session_factory, fixture.user_id)
    with pytest.raises(LeaseLostError):
        await asyncio.wait_for(handler.run(fixture.context()), timeout=10)
    assert provider.calls == 0

    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
        task_row = await session.get(Task, fixture.task_id)
        events = list(
            (await session.execute(select(TaskEvent).where(TaskEvent.run_id == fixture.run_id)))
            .scalars()
            .all()
        )
    assert run is not None and run.status == "running"
    assert task_row is not None and task_row.status == "running"
    assert all(event.event_type not in ("run_failed", "run_completed") for event in events)

    stats = await _run_account_jobs(session_factory, graph_settings)
    assert stats.tasks_cancelled == 1  # type: ignore[attr-defined]
    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
        task_row = await session.get(Task, fixture.task_id)
    assert run is not None and run.status == "cancelled"
    assert task_row is not None and task_row.status == "cancelled"


async def test_disabled_during_model_call_rejects_late_write_and_job_cancels(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _run_fixture(session_factory, "模型调用期间禁用")
    provider = _CountingProvider(payload=_plan_payload([_step_payload("calc")]))
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,  # type: ignore[arg-type]
    )
    task = asyncio.create_task(handler.run(fixture.context()))
    await asyncio.wait_for(provider.started.wait(), timeout=5)

    await _disable_account(session_factory, fixture.user_id)
    provider.release.set()
    with pytest.raises(LeaseLostError):
        await asyncio.wait_for(task, timeout=10)

    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
        task_row = await session.get(Task, fixture.task_id)
        events = list(
            (await session.execute(select(TaskEvent).where(TaskEvent.run_id == fixture.run_id)))
            .scalars()
            .all()
        )
    assert run is not None and run.status == "running"
    assert task_row is not None and task_row.status == "running"
    assert all(event.event_type not in ("run_failed", "run_completed") for event in events)

    stats = await _run_account_jobs(session_factory, graph_settings)
    assert stats.tasks_cancelled == 1  # type: ignore[attr-defined]
    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
    assert run is not None and run.status == "cancelled"


async def test_disabled_account_releases_execution_slot_and_leaves_run_non_terminal(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    claimed = await _create_pending_claimed(session_factory)
    provider = _CountingProvider(payload=_plan_payload([_step_payload("calc")]))
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,  # type: ignore[arg-type]
    )
    manager = ExecutionManager(
        session_factory=session_factory,
        run_state=RunStateService(session_factory),
        handler=handler,
        instance_id="graph-worker",
        heartbeat_interval_seconds=0.05,
        lease_ttl_seconds=60,
    )
    record = await manager.start(claimed)
    assert record is not None
    await asyncio.wait_for(provider.started.wait(), timeout=5)
    await _disable_account(session_factory, claimed.user_id)
    provider.release.set()
    await asyncio.wait_for(record.task, timeout=10)

    assert manager.active_run_ids == frozenset()
    async with session_factory() as session:
        run = await session.get(ExecutionRun, claimed.run_id)
        task_row = await session.get(Task, claimed.task_id)
    assert run is not None and run.status == "running"
    assert task_row is not None and task_row.status == "running"

    stats = await _run_account_jobs(session_factory, graph_settings)
    assert stats.tasks_cancelled == 1  # type: ignore[attr-defined]
    async with session_factory() as session:
        run = await session.get(ExecutionRun, claimed.run_id)
    assert run is not None and run.status == "cancelled"
