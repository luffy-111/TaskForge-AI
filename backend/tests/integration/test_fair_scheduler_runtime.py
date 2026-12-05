"""FakeProvider Runtime end-to-end scheduling acceptance (Batch 03-B-C)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.checkpoint import CheckpointManager
from app.agent.coordinator import ExecutionCoordinator
from app.agent.manager import ExecutionContext, ExecutionOutcome
from app.core.config import Settings
from app.models.approval import Approval
from app.models.execution_run import ExecutionRun
from app.models.execution_step import ExecutionStep
from app.models.task import Task
from app.providers.exceptions import ProviderError
from app.providers.fake import FakeProvider
from app.repositories.user import UserRepository
from app.services.finalization import FinalizationService
from app.tools.calculator import CalculatorTool
from app.tools.registry import ToolRegistry
from tests.conftest import make_settings
from tests.integration.test_agent_graph_db import (
    _handler,
    _plan_payload,
    _response,
    _step_payload,
)
from tests.integration.test_approval_recovery_finalization_db import _ApprovalTool
from tests.support.graph_provider import VerificationAwareProvider


@pytest.fixture
def graph_settings(migrated_db: str) -> Settings:
    return make_settings(
        migrated_db,
        checkpoint_pool_min_size=1,
        checkpoint_pool_max_size=4,
        checkpoint_lock_timeout_seconds=2,
        checkpoint_statement_timeout_seconds=10,
        dispatcher_interval_seconds=0.02,
        lease_heartbeat_seconds=0.2,
        max_concurrent_tasks=5,
        max_user_concurrent=3,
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


async def _user(factory: async_sessionmaker[AsyncSession]) -> uuid.UUID:
    async with factory() as session:
        user = await UserRepository(session).create(
            email=f"runtime-fair-{uuid.uuid4().hex}@example.com",
            password_hash="h",
            nickname=None,
        )
        await session.commit()
        return user.id


async def _seed_task(
    factory: async_sessionmaker[AsyncSession],
    user_id: uuid.UUID,
    objective: str,
    *,
    created=None,  # type: ignore[no-untyped-def]
) -> tuple[uuid.UUID, uuid.UUID]:
    async with factory() as session:
        task = Task(user_id=user_id, objective=objective, status="pending")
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
        if created is not None:
            task.created_at = created
            run.created_at = created
        await session.commit()
        return task.id, run.id


async def _wait_tasks(
    factory: async_sessionmaker[AsyncSession],
    task_ids: list[uuid.UUID],
    *,
    expected: str = "completed",
    limit_seconds: float = 20.0,
) -> None:
    deadline = asyncio.get_running_loop().time() + limit_seconds
    while True:
        async with factory() as session:
            count = (
                await session.execute(
                    select(func.count())
                    .select_from(Task)
                    .where(Task.id.in_(task_ids), Task.status == expected)
                )
            ).scalar_one()
        if count == len(task_ids):
            return
        if asyncio.get_running_loop().time() > deadline:
            async with factory() as session:
                rows = (
                    await session.execute(select(Task.id, Task.status).where(Task.id.in_(task_ids)))
                ).all()
            raise AssertionError(f"tasks did not reach {expected}: {rows}")
        await asyncio.sleep(0.02)


class TrackingHandler:
    def __init__(self, inner: object) -> None:
        self._inner = inner
        self.active = 0
        self.max_active = 0
        self.per_user_active: dict[uuid.UUID, int] = {}
        self.max_per_user = 0
        self.calls = 0

    async def run(self, context: ExecutionContext) -> ExecutionOutcome:
        self.calls += 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        user_active = self.per_user_active.get(context.user_id, 0) + 1
        self.per_user_active[context.user_id] = user_active
        self.max_per_user = max(self.max_per_user, user_active)
        try:
            return await self._inner.run(context)  # type: ignore[attr-defined]
        finally:
            self.active -= 1
            self.per_user_active[context.user_id] -= 1


class BlockingFirstPlanProvider(FakeProvider):
    """Blocks the first planner call, then delegates to scripted responses."""

    def __init__(self, responses):  # type: ignore[no-untyped-def]
        super().__init__(responses)
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0

    async def chat_completion(self, request, *, attempt_guard=None):  # type: ignore[no-untyped-def]
        self.calls += 1
        if self.calls == 1:
            self.started.set()
            await self.release.wait()
        return await super().chat_completion(request, attempt_guard=attempt_guard)


def _real_handler(
    settings: Settings,
    factory: async_sessionmaker[AsyncSession],
    checkpoints: CheckpointManager,
    provider: FakeProvider,
):
    return _handler(
        graph_settings=settings,
        session_factory=factory,
        checkpoint_manager=checkpoints,
        provider=provider,
    )


def _coordinator(
    settings: Settings,
    factory: async_sessionmaker[AsyncSession],
    handler: object,
    *,
    finalization: bool = True,
) -> ExecutionCoordinator:
    return ExecutionCoordinator(
        settings=settings,
        session_factory=factory,
        handler=handler,  # type: ignore[arg-type]
        finalization=FinalizationService(factory) if finalization else None,
    )


@pytest.mark.asyncio
async def test_fake_provider_multi_user_runtime_completes_within_capacity(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first = await _user(session_factory)
    second = await _user(session_factory)
    tasks = [await _seed_task(session_factory, first, f"user-a-{index}") for index in range(3)] + [
        await _seed_task(session_factory, second, f"user-b-{index}") for index in range(3)
    ]
    task_ids = [task_id for task_id, _run_id in tasks]

    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")])) for _ in range(6)])
    tracking = TrackingHandler(
        _real_handler(graph_settings, session_factory, checkpoint_manager, provider)
    )
    coordinator = _coordinator(graph_settings, session_factory, tracking)
    await coordinator.start()
    try:
        await _wait_tasks(session_factory, task_ids)
    finally:
        report = await coordinator.stop()
    assert report.clean

    assert tracking.calls == 6
    assert tracking.max_active <= graph_settings.max_concurrent_tasks
    assert tracking.max_per_user <= graph_settings.max_user_concurrent
    async with session_factory() as session:
        runs = (
            (await session.execute(select(ExecutionRun).where(ExecutionRun.task_id.in_(task_ids))))
            .scalars()
            .all()
        )
        steps = (
            await session.execute(select(func.count()).select_from(ExecutionStep))
        ).scalar_one()
        completed_tasks = (
            (
                await session.execute(
                    select(Task).where(Task.id.in_(task_ids), Task.status == "completed")
                )
            )
            .scalars()
            .all()
        )
    assert len(runs) == 6 and all(run.status == "completed" for run in runs)
    assert steps > 0
    assert len(completed_tasks) == 6
    assert all(task.final_answer for task in completed_tasks)


class WaitingApprovalHandler:
    """Persist waiting_approval with the claimed fence, then stop the handler."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = session_factory
        self.calls = 0
        self.users: list[uuid.UUID] = []

    async def run(self, context: ExecutionContext) -> ExecutionOutcome:
        self.calls += 1
        self.users.append(context.user_id)
        async with self._factory() as session:
            result = await session.execute(
                update(ExecutionRun)
                .where(
                    ExecutionRun.id == context.run_id,
                    ExecutionRun.execution_owner == context.fence.owner,
                    ExecutionRun.lease_generation == context.fence.generation,
                    ExecutionRun.status == "running",
                )
                .values(status="waiting_approval", version=ExecutionRun.version + 1)
            )
            if result.rowcount:
                await session.execute(
                    update(Task)
                    .where(Task.id == context.task_id, Task.status == "running")
                    .values(status="waiting_approval", version=Task.version + 1)
                )
                await session.commit()
            else:
                await session.rollback()
        return ExecutionOutcome(status="waiting_approval", approval_id=uuid.uuid4())


class FailFirstThenCompleteHandler:
    def __init__(self) -> None:
        self.calls = 0
        self.users: list[uuid.UUID] = []

    async def run(self, context: ExecutionContext) -> ExecutionOutcome:
        self.calls += 1
        self.users.append(context.user_id)
        if self.calls == 1:
            return ExecutionOutcome(status="failed", failure_reason="controlled_failure")
        return ExecutionOutcome(status="completed", final_answer="done")


class BlockingUntilCancelledHandler:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.exited = asyncio.Event()

    async def run(self, context: ExecutionContext) -> ExecutionOutcome:
        self.started.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.exited.set()
        return ExecutionOutcome(status="completed", final_answer="unreachable")


class BlockingOrderHandler:
    def __init__(self) -> None:
        self.users: list[uuid.UUID] = []
        self.release = asyncio.Event()
        self.reached = asyncio.Event()

    async def run(self, context: ExecutionContext) -> ExecutionOutcome:
        self.users.append(context.user_id)
        if len(self.users) >= 5:
            self.reached.set()
        await self.release.wait()
        return ExecutionOutcome(status="completed", final_answer="done")


async def _wait_calls(handler: object, expected: int, *, limit_seconds: float = 10.0) -> None:
    deadline = asyncio.get_running_loop().time() + limit_seconds
    while handler.calls < expected:
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"handler calls did not reach {expected}")
        await asyncio.sleep(0.02)


async def _wait_terminal(
    factory: async_sessionmaker[AsyncSession],
    task_ids: list[uuid.UUID],
    *,
    limit_seconds: float = 15.0,
) -> None:
    deadline = asyncio.get_running_loop().time() + limit_seconds
    while True:
        async with factory() as session:
            rows = (
                await session.execute(select(Task.id, Task.status).where(Task.id.in_(task_ids)))
            ).all()
        if all(status in {"completed", "failed", "cancelled"} for _id, status in rows):
            return
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"tasks did not reach terminal states: {rows}")
        await asyncio.sleep(0.02)


@pytest.mark.asyncio
async def test_waiting_approval_releases_process_slot_for_other_user(
    graph_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    settings = graph_settings.model_copy(update={"max_concurrent_tasks": 1})
    first = await _user(session_factory)
    second = await _user(session_factory)
    _first_task, first_run = await _seed_task(session_factory, first, "approval-a")
    _second_task, second_run = await _seed_task(session_factory, second, "approval-b")
    handler = WaitingApprovalHandler(session_factory)
    coordinator = _coordinator(settings, session_factory, handler)

    await coordinator.start()
    try:
        await _wait_calls(handler, 2, limit_seconds=15)
    finally:
        report = await coordinator.stop()
    assert report.clean
    assert set(handler.users) == {first, second}
    assert handler.calls == 2
    async with session_factory() as session:
        runs = [
            await session.get(ExecutionRun, first_run),
            await session.get(ExecutionRun, second_run),
        ]
    assert all(run is not None and run.status == "waiting_approval" for run in runs)


@pytest.mark.asyncio
async def test_failed_run_releases_slot_and_next_user_is_scheduled(
    graph_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    settings = graph_settings.model_copy(update={"max_concurrent_tasks": 1})
    first = await _user(session_factory)
    second = await _user(session_factory)
    first_task, first_run = await _seed_task(session_factory, first, "fails")
    second_task, second_run = await _seed_task(session_factory, second, "succeeds")
    handler = FailFirstThenCompleteHandler()
    coordinator = _coordinator(settings, session_factory, handler)

    await coordinator.start()
    try:
        await _wait_terminal(session_factory, [first_task, second_task])
    finally:
        report = await coordinator.stop()
    assert report.clean
    assert handler.calls == 2

    async with session_factory() as session:
        first_task_row = await session.get(Task, first_task)
        second_task_row = await session.get(Task, second_task)
        first_run_row = await session.get(ExecutionRun, first_run)
        second_run_row = await session.get(ExecutionRun, second_run)
    assert first_task_row is not None and first_task_row.status == "failed"
    assert first_run_row is not None and first_run_row.status == "failed"
    assert second_task_row is not None and second_task_row.status == "completed"
    assert second_run_row is not None and second_run_row.status == "completed"


async def _wait_run_status(
    factory: async_sessionmaker[AsyncSession],
    run_id: uuid.UUID,
    expected: str,
    *,
    limit_seconds: float = 15.0,
) -> None:
    deadline = asyncio.get_running_loop().time() + limit_seconds
    while True:
        async with factory() as session:
            run = await session.get(ExecutionRun, run_id)
        if run is not None and run.status == expected:
            return
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"run did not reach {expected}: {run.status if run else None}")
        await asyncio.sleep(0.02)


@pytest.mark.asyncio
async def test_fake_provider_approval_wait_frees_slot_for_other_user(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    settings = graph_settings.model_copy(update={"max_concurrent_tasks": 1})
    base = datetime(2026, 1, 1, tzinfo=UTC)
    first = await _user(session_factory)
    second = await _user(session_factory)
    _first_task, first_run = await _seed_task(
        session_factory, first, "approval-graph", created=base
    )
    second_task, _second_run = await _seed_task(
        session_factory, second, "calc-graph", created=base + timedelta(seconds=1)
    )
    approval_tool = _ApprovalTool()
    provider = FakeProvider(
        [
            _response(
                _plan_payload([_step_payload("ask", tool_name="approval_tool", tool_args={})])
            ),
            _response(
                _plan_payload(
                    [_step_payload("calc", tool_name="calculator", tool_args={"expression": "1+1"})]
                )
            ),
        ]
    )
    handler = _handler(
        graph_settings=settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
        registry=ToolRegistry([approval_tool, CalculatorTool()]),
    )
    coordinator = _coordinator(settings, session_factory, handler)

    await coordinator.start()
    try:
        await _wait_run_status(session_factory, first_run, "waiting_approval")
        await _wait_tasks(session_factory, [second_task], limit_seconds=20)
    finally:
        report = await coordinator.stop()
    assert report.clean
    async with session_factory() as session:
        first_task_row = await session.get(Task, _first_task)
        approval = (
            await session.execute(select(Approval).where(Approval.run_id == first_run))
        ).scalar_one_or_none()
    assert first_task_row is not None and first_task_row.status == "waiting_approval"
    assert approval is not None and approval.status == "pending"
    assert approval_tool.executed == 0


@pytest.mark.asyncio
async def test_fake_provider_failure_releases_slot_for_next_user(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    settings = graph_settings.model_copy(update={"max_concurrent_tasks": 1})
    base = datetime(2026, 1, 1, tzinfo=UTC)
    first = await _user(session_factory)
    second = await _user(session_factory)
    first_task, _first_run = await _seed_task(
        session_factory, first, "provider-failure", created=base
    )
    second_task, _second_run = await _seed_task(
        session_factory, second, "after-failure", created=base + timedelta(seconds=1)
    )
    provider = FakeProvider(
        [
            ProviderError("controlled provider failure"),
            _response(
                _plan_payload(
                    [_step_payload("calc", tool_name="calculator", tool_args={"expression": "1+1"})]
                )
            ),
        ]
    )
    handler = _handler(
        graph_settings=settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
        registry=ToolRegistry([CalculatorTool()]),
    )
    coordinator = _coordinator(settings, session_factory, handler)

    await coordinator.start()
    try:
        await _wait_terminal(session_factory, [first_task, second_task], limit_seconds=20)
    finally:
        report = await coordinator.stop()
    assert report.clean
    async with session_factory() as session:
        first_row = await session.get(Task, first_task)
        second_row = await session.get(Task, second_task)
    assert first_row is not None and first_row.status == "failed"
    assert second_row is not None and second_row.status == "completed"


@pytest.mark.asyncio
async def test_shutdown_stops_claiming_and_keeps_queued_task_pending(
    graph_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    settings = graph_settings.model_copy(
        update={"max_concurrent_tasks": 1, "shutdown_timeout_seconds": 1.0}
    )
    first = await _user(session_factory)
    second = await _user(session_factory)
    _first_task, first_run = await _seed_task(session_factory, first, "running-at-stop")
    second_task, _second_run = await _seed_task(session_factory, second, "queued-at-stop")
    handler = BlockingUntilCancelledHandler()
    coordinator = _coordinator(settings, session_factory, handler)

    await coordinator.start()
    try:
        await asyncio.wait_for(handler.started.wait(), timeout=10)
        report = await coordinator.stop()
    finally:
        if coordinator._dispatcher_task is not None:  # defensive cleanup only
            await coordinator.stop()
    assert report.dispatcher_stopped is True
    await asyncio.wait_for(handler.exited.wait(), timeout=5)

    async with session_factory() as session:
        queued = await session.get(Task, second_task)
        running_run = await session.get(ExecutionRun, first_run)
    assert queued is not None
    assert queued.status == "pending"
    assert queued.version == 0
    assert running_run is not None
    assert running_run.status in {"pending", "running"}
    assert running_run.execution_owner is not None
    assert running_run.completed_at is None


@pytest.mark.asyncio
async def test_dispatcher_start_order_is_user_round_robin(
    graph_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    settings = graph_settings.model_copy(update={"max_concurrent_tasks": 5})
    base = datetime(2026, 1, 1, tzinfo=UTC)
    users = [await _user(session_factory) for _ in range(3)]
    for index, user_id in enumerate(users):
        for item in range(2):
            await _seed_task(
                session_factory,
                user_id,
                f"order-{index}-{item}",
                created=base + timedelta(seconds=index * 10 + item),
            )
    handler = BlockingOrderHandler()
    coordinator = _coordinator(settings, session_factory, handler, finalization=False)

    await coordinator.start()
    try:
        await asyncio.wait_for(handler.reached.wait(), timeout=10)
        assert handler.users[:5] == [users[0], users[1], users[2], users[0], users[1]]
    finally:
        handler.release.set()
        report = await coordinator.stop()
    assert report.dispatcher_stopped is True


@pytest.mark.asyncio
async def test_slow_first_task_does_not_block_new_user(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first = await _user(session_factory)
    first_task, first_run = await _seed_task(session_factory, first, "slow-first")
    provider = BlockingFirstPlanProvider(
        [_response(_plan_payload([_step_payload("calc")])) for _ in range(2)]
    )
    tracking = TrackingHandler(
        _real_handler(
            graph_settings,
            session_factory,
            checkpoint_manager,
            VerificationAwareProvider(provider),
        )
    )
    coordinator = _coordinator(graph_settings, session_factory, tracking)
    await coordinator.start()
    try:
        await asyncio.wait_for(provider.started.wait(), timeout=10)

        second = await _user(session_factory)
        second_task, _second_run = await _seed_task(session_factory, second, "new-user")
        await _wait_tasks(session_factory, [second_task], limit_seconds=15)

        async with session_factory() as session:
            first_state = await session.get(Task, first_task)
        assert first_state is not None and first_state.status != "completed"

        provider.release.set()
        await _wait_tasks(session_factory, [first_task], limit_seconds=15)
    finally:
        provider.release.set()
        report = await coordinator.stop()
    assert report.clean

    async with session_factory() as session:
        first_run_row = await session.get(ExecutionRun, first_run)
    assert first_run_row is not None and first_run_row.status == "completed"
