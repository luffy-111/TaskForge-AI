"""真实 LangGraph + 真实 PostgreSQL Checkpoint + 真实工具审计（03-B）。"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
import pytest_asyncio
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.agent.checkpoint import CheckpointManager
from app.agent.errors import LeaseLostError
from app.agent.manager import ExecutionContext
from app.agent.plan import ExecutionPlan, PlanStep
from app.agent.plan_store import PlanIdentity, PlanStore
from app.agent.runtime import GraphExecutionHandler
from app.models.execution_run import ExecutionRun
from app.models.execution_step import ExecutionStep
from app.models.task import Task
from app.models.task_event import TaskEvent
from app.models.tool_call import ToolCall as ToolCallModel
from app.models.tool_result import ToolResult as ToolResultModel
from app.providers.fake import FakeProvider
from app.providers.schemas import LLMResponse, TokenUsage
from app.repositories.execution_run import ClaimedRun, ExecutionRunRepository, LeaseFence
from app.repositories.user import UserRepository
from app.services.run import RunStateService
from app.tools.calculator import CalculatorTool
from app.tools.current_time import CurrentTimeTool
from app.tools.registry import ToolRegistry, build_default_registry
from tests.conftest import make_settings
from tests.support.graph_provider import VerificationAwareProvider


def _plan_payload(
    steps: list[dict[str, object]],
    *,
    acceptance: list[str] | None = None,
) -> dict[str, object]:
    return {
        "steps": steps,
        "acceptance_criteria": acceptance or ["阶段性验收"],
    }


def _step_payload(
    step_id: str,
    *,
    tool_name: str = "calculator",
    tool_args: dict[str, object] | None = None,
    depends_on: list[str] | None = None,
) -> dict[str, object]:
    return {
        "id": step_id,
        "name": f"步骤 {step_id}",
        "description": "执行步骤",
        "tool_name": tool_name,
        "tool_args": tool_args if tool_args is not None else {"expression": "1+1"},
        "depends_on": depends_on or [],
        "completion_criteria": ["完成"],
    }


def _response(payload: dict[str, object] | str, *, usage: TokenUsage | None = None) -> LLMResponse:
    content = payload if isinstance(payload, str) else json.dumps(payload)
    return LLMResponse(
        model="fake-model",
        content=content,
        finish_reason="stop",
        usage=usage or TokenUsage.unreported(),
    )


@pytest.fixture
def graph_settings(migrated_db: str):
    return make_settings(
        migrated_db,
        checkpoint_pool_min_size=1,
        checkpoint_pool_max_size=4,
        checkpoint_lock_timeout_seconds=2,
        checkpoint_statement_timeout_seconds=10,
    )


@pytest_asyncio.fixture
async def checkpoint_manager(
    graph_settings, checkpoint_ready: str, session_factory: async_sessionmaker[AsyncSession]
) -> AsyncIterator[CheckpointManager]:
    manager = CheckpointManager(graph_settings)
    await manager.start()
    try:
        yield manager
    finally:
        await manager.close()


class RunFixture:
    def __init__(
        self,
        *,
        user_id: uuid.UUID,
        task_id: uuid.UUID,
        run_id: uuid.UUID,
        thread_id: str,
        fence: LeaseFence,
    ) -> None:
        self.user_id = user_id
        self.task_id = task_id
        self.run_id = run_id
        self.thread_id = thread_id
        self.fence = fence
        self.shutdown_event = asyncio.Event()

    def context(self) -> ExecutionContext:
        return ExecutionContext(
            run_id=self.run_id,
            task_id=self.task_id,
            user_id=self.user_id,
            instance_id=self.fence.owner,
            fence=self.fence,
            shutdown_event=self.shutdown_event,
        )


async def _create_run(
    session_factory: async_sessionmaker[AsyncSession], *, objective: str
) -> RunFixture:
    async with session_factory() as session:
        user = await UserRepository(session).create(
            email=f"graph-{uuid.uuid4().hex}@example.com", password_hash="h", nickname=None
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
        await session.flush()
        await session.commit()
        user_id, task_id, run_id, thread_id = user.id, task.id, run.id, run.thread_id

    async with session_factory() as session:
        fence = await ExecutionRunRepository(session).acquire_lease(
            run_id, owner="graph-worker", ttl_seconds=60
        )
        assert fence is not None
        await session.commit()

    started = await RunStateService(session_factory).start_run(
        ClaimedRun(run_id=run_id, task_id=task_id, user_id=user_id, fence=fence)
    )
    assert started
    return RunFixture(
        user_id=user_id,
        task_id=task_id,
        run_id=run_id,
        thread_id=thread_id,
        fence=fence,
    )


def _handler(
    *,
    graph_settings,
    session_factory: async_sessionmaker[AsyncSession],
    checkpoint_manager: CheckpointManager,
    provider: FakeProvider,
    registry: ToolRegistry | None = None,
    wrap_verifier: bool = True,
) -> GraphExecutionHandler:
    effective_provider = VerificationAwareProvider(provider) if wrap_verifier else provider
    return GraphExecutionHandler(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        provider=effective_provider,
        registry=registry or build_default_registry(),
    )


async def _steps(
    session_factory: async_sessionmaker[AsyncSession], run_id: uuid.UUID
) -> list[ExecutionStep]:
    async with session_factory() as session:
        return list(
            (
                await session.execute(
                    select(ExecutionStep)
                    .where(ExecutionStep.run_id == run_id)
                    .order_by(ExecutionStep.step_index)
                )
            )
            .scalars()
            .all()
        )


async def _calls(
    session_factory: async_sessionmaker[AsyncSession], run_id: uuid.UUID
) -> list[ToolCallModel]:
    async with session_factory() as session:
        return list(
            (
                await session.execute(
                    select(ToolCallModel)
                    .where(ToolCallModel.run_id == run_id)
                    .order_by(ToolCallModel.created_at)
                )
            )
            .scalars()
            .all()
        )


async def _results(
    session_factory: async_sessionmaker[AsyncSession], call_id: uuid.UUID
) -> list[ToolResultModel]:
    async with session_factory() as session:
        return list(
            (
                await session.execute(
                    select(ToolResultModel)
                    .where(ToolResultModel.tool_call_id == call_id)
                    .order_by(ToolResultModel.attempt_number)
                )
            )
            .scalars()
            .all()
        )


async def _events(
    session_factory: async_sessionmaker[AsyncSession], run_id: uuid.UUID
) -> list[TaskEvent]:
    async with session_factory() as session:
        return list(
            (
                await session.execute(
                    select(TaskEvent)
                    .where(TaskEvent.run_id == run_id)
                    .order_by(TaskEvent.sequence_number)
                )
            )
            .scalars()
            .all()
        )


async def _count_checkpoints(engine: AsyncEngine, thread_id: str) -> int:
    async with engine.connect() as connection:
        result = await connection.execute(
            text("SELECT count(*) FROM checkpoints WHERE thread_id = :thread_id"),
            {"thread_id": thread_id},
        )
        return int(result.scalar_one())


async def _delete_checkpoints(engine: AsyncEngine, thread_id: str) -> None:
    async with engine.begin() as connection:
        await connection.execute(
            text("DELETE FROM checkpoint_writes WHERE thread_id = :thread_id"),
            {"thread_id": thread_id},
        )
        await connection.execute(
            text("DELETE FROM checkpoint_blobs WHERE thread_id = :thread_id"),
            {"thread_id": thread_id},
        )
        await connection.execute(
            text("DELETE FROM checkpoints WHERE thread_id = :thread_id"),
            {"thread_id": thread_id},
        )


async def test_single_step_graph_executes_tool_and_does_not_finish_run(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
    engine: AsyncEngine,
) -> None:
    fixture = await _create_run(session_factory, objective="计算 1+1")
    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )

    outcome = await handler.run(fixture.context())

    assert outcome.status == "stage_completed"
    assert outcome.failure_reason is None
    assert outcome.final_answer is not None
    assert len(provider.requests) == 1

    steps = await _steps(session_factory, fixture.run_id)
    assert len(steps) == 1
    assert steps[0].status == "completed"
    assert steps[0].step_type == "tool"
    assert steps[0].output_data is not None
    assert steps[0].output_data["data"]["value"] == 2

    calls = await _calls(session_factory, fixture.run_id)
    assert len(calls) == 1
    assert calls[0].status == "completed"
    assert calls[0].model_tool_call_id is None
    assert calls[0].logical_call_id.startswith("ptc-")
    assert len(await _results(session_factory, calls[0].id)) == 1

    event_types = [event.event_type for event in await _events(session_factory, fixture.run_id)]
    assert "plan_created" in event_types
    assert "step_started" in event_types
    assert "tool_call_started" in event_types
    assert "tool_call_completed" in event_types
    assert "step_completed" in event_types
    assert "run_completed" not in event_types
    assert "run_failed" not in event_types

    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
        task = await session.get(Task, fixture.task_id)
    assert run is not None and run.status == "running"
    assert task is not None and task.status == "running"
    assert task.final_answer is None
    assert await _count_checkpoints(engine, fixture.thread_id) >= 1


async def test_multi_step_dag_executes_ready_steps_in_order(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="先计算再取时间")
    provider = FakeProvider(
        [
            _response(
                _plan_payload(
                    [
                        _step_payload("one"),
                        _step_payload(
                            "two",
                            tool_name="get_current_time",
                            tool_args={"timezone": "UTC"},
                            depends_on=["one"],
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
    )

    outcome = await handler.run(fixture.context())
    assert outcome.status == "stage_completed" and outcome.failure_reason is None

    steps = await _steps(session_factory, fixture.run_id)
    assert [step.logical_id for step in steps] == ["one", "two"]
    assert all(step.status == "completed" for step in steps)
    assert steps[1].depends_on == [steps[0].id]

    events = await _events(session_factory, fixture.run_id)
    started = [event for event in events if event.event_type == "step_started"]
    assert [event.event_data["logical_id"] for event in started] == ["one", "two"]
    assert len(await _calls(session_factory, fixture.run_id)) == 2


async def test_invalid_plan_is_not_executed_and_planning_retries(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="非法计划后重试")
    provider = FakeProvider(
        [
            _response(_plan_payload([_step_payload("ghost", tool_name="ghost_tool")])),
            _response(_plan_payload([_step_payload("calc")])),
        ]
    )
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )

    outcome = await handler.run(fixture.context())
    assert outcome.status == "stage_completed" and outcome.failure_reason is None
    assert len(provider.requests) == 2

    steps = await _steps(session_factory, fixture.run_id)
    assert [step.logical_id for step in steps] == ["calc"]
    assert len(await _calls(session_factory, fixture.run_id)) == 1
    plan_events = [
        event
        for event in await _events(session_factory, fixture.run_id)
        if event.event_type in ("plan_created", "plan_updated")
    ]
    assert len(plan_events) == 1


async def test_invalid_plan_with_exhausted_llm_budget_fails_without_execution(
    migrated_db: str,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    settings = make_settings(
        migrated_db,
        checkpoint_pool_min_size=1,
        max_llm_calls=1,
    )
    fixture = await _create_run(session_factory, objective="预算耗尽")
    provider = FakeProvider(
        [_response(_plan_payload([_step_payload("ghost", tool_name="ghost_tool")]))]
    )
    handler = _handler(
        graph_settings=settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )

    outcome = await handler.run(fixture.context())
    assert outcome.status == "stage_completed"
    assert outcome.failure_reason is not None
    assert "unknown_tool" in outcome.failure_reason
    assert len(provider.requests) == 1
    assert await _steps(session_factory, fixture.run_id) == []
    assert await _calls(session_factory, fixture.run_id) == []


async def test_persisted_invalid_plan_is_not_replanned_or_executed(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """已持久化的计划校验失败时不得回到 planning 覆盖同一计划。"""
    fixture = await _create_run(session_factory, objective="持久化非法计划")
    store = PlanStore(session_factory)
    await store.persist_plan(
        PlanIdentity(
            task_id=fixture.task_id,
            run_id=fixture.run_id,
            user_id=fixture.user_id,
            fence=fixture.fence,
        ),
        ExecutionPlan(
            steps=[
                PlanStep(
                    id="ghost",
                    name="幽灵步骤",
                    description="引用未注册工具",
                    tool_name="ghost_tool",
                    tool_args={},
                    completion_criteria=["完成"],
                )
            ],
            acceptance_criteria=["完成"],
        ),
        plan_version=1,
    )

    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )

    outcome = await handler.run(fixture.context())

    assert outcome.status == "stage_completed"
    assert outcome.failure_reason is not None
    assert "unknown_tool" in outcome.failure_reason
    # 已持久化的计划不得被重新规划静默覆盖，也不得发起新的 Provider 请求。
    assert provider.requests == []

    steps = await _steps(session_factory, fixture.run_id)
    assert [step.logical_id for step in steps] == ["ghost"]
    assert steps[0].status == "pending"
    assert await _calls(session_factory, fixture.run_id) == []


async def test_failed_step_skips_dependents_and_stops_controlled(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="失败传播")
    provider = FakeProvider(
        [
            _response(
                _plan_payload(
                    [
                        _step_payload("one", tool_args={"expression": "1/0"}),
                        _step_payload("two", depends_on=["one"]),
                    ]
                )
            )
        ]
    )
    handler = _handler(
        graph_settings=graph_settings.model_copy(update={"max_replans": 0}),
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )

    outcome = await handler.run(fixture.context())
    assert outcome.status == "stage_completed"
    assert outcome.failure_reason is not None
    assert "step_failed:one" in outcome.failure_reason

    steps = await _steps(session_factory, fixture.run_id)
    assert steps[0].status == "failed"
    assert steps[1].status == "skipped"
    calls = await _calls(session_factory, fixture.run_id)
    assert len(calls) == 1
    assert calls[0].status == "failed"


async def test_plan_persisted_but_checkpoint_missing_is_reused(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
    engine: AsyncEngine,
) -> None:
    fixture = await _create_run(session_factory, objective="计划已持久化")
    first_provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=first_provider,
    )
    outcome = await handler.run(fixture.context())
    assert outcome.status == "stage_completed" and outcome.failure_reason is None
    assert len(await _calls(session_factory, fixture.run_id)) == 1

    await _delete_checkpoints(engine, fixture.thread_id)

    # 新的 Provider 没有脚本响应；如果 planning 再次调用模型会立即失败。
    second_provider = FakeProvider([])
    second_handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=second_provider,
    )
    second = await second_handler.run(fixture.context())
    assert second.status == "stage_completed" and second.failure_reason is None
    assert second_provider.requests == []
    assert len(await _calls(session_factory, fixture.run_id)) == 1
    assert len(await _steps(session_factory, fixture.run_id)) == 1


async def test_completed_tool_is_reused_when_step_and_checkpoint_are_lost(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
    engine: AsyncEngine,
) -> None:
    clock_calls = 0
    fixed = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

    def clock():
        nonlocal clock_calls
        clock_calls += 1
        return fixed

    registry = ToolRegistry([CurrentTimeTool(clock=clock)])
    fixture = await _create_run(session_factory, objective="复用已完成工具结果")
    provider = FakeProvider(
        [
            _response(
                _plan_payload(
                    [
                        _step_payload(
                            "now",
                            tool_name="get_current_time",
                            tool_args={"timezone": "UTC"},
                        )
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
    outcome = await handler.run(fixture.context())
    assert outcome.status == "stage_completed" and outcome.failure_reason is None
    assert clock_calls == 1

    await _delete_checkpoints(engine, fixture.thread_id)
    async with session_factory() as session:
        await session.execute(
            update(ExecutionStep)
            .where(ExecutionStep.run_id == fixture.run_id)
            .values(status="running", completed_at=None)
        )
        await session.commit()

    second_provider = FakeProvider([])
    second_handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=second_provider,
        registry=registry,
    )
    second = await second_handler.run(fixture.context())
    assert second.status == "stage_completed" and second.failure_reason is None
    assert second_provider.requests == []
    assert clock_calls == 1
    calls = await _calls(session_factory, fixture.run_id)
    assert len(calls) == 1
    assert calls[0].status == "completed"
    assert len(await _results(session_factory, calls[0].id)) == 1
    steps = await _steps(session_factory, fixture.run_id)
    assert steps[0].status == "completed"


async def test_graph_recursion_limit_is_explicit_and_controlled(
    migrated_db: str,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    settings = make_settings(
        migrated_db,
        checkpoint_pool_min_size=1,
        graph_recursion_limit=20,
    )
    fixture = await _create_run(session_factory, objective="递归上限")
    reasoning_steps = [
        {
            "id": f"reason_{index}",
            "name": f"推理 {index}",
            "description": "纯推理步骤",
            "tool_name": None,
            "tool_args": {},
            "depends_on": [],
            "completion_criteria": ["完成推理"],
        }
        for index in range(10)
    ]
    provider = FakeProvider([_response(_plan_payload(reasoning_steps))])
    handler = _handler(
        graph_settings=settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )

    outcome = await handler.run(fixture.context())
    assert outcome.status == "stage_completed"
    assert outcome.failure_reason == "graph_recursion_limit"


async def _read_checkpoint_state(
    graph_settings,
    *,
    run_id: uuid.UUID,
    thread_id: str,
    fence: LeaseFence,
) -> dict[str, object]:
    manager = CheckpointManager(graph_settings)
    await manager.start()
    try:
        saver = manager.fenced(run_id=run_id, thread_id=thread_id, fence=fence)
        checkpoint = await saver.aget_tuple({"configurable": {"thread_id": thread_id}})
        assert checkpoint is not None
        values = checkpoint.checkpoint["channel_values"]
        return dict(values)
    finally:
        await manager.close()


async def test_checkpoint_reopen_preserves_state_and_reported_usage(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="Usage 持久化")
    usage = TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15)
    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]), usage=usage)])
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )
    outcome = await handler.run(fixture.context())
    assert outcome.status == "stage_completed" and outcome.failure_reason is None

    state = await _read_checkpoint_state(
        graph_settings,
        run_id=fixture.run_id,
        thread_id=fixture.thread_id,
        fence=fixture.fence,
    )
    token_usage = state["token_usage"]
    assert isinstance(token_usage, dict)
    # planner 10/5/15 + 自动语义验证替身 1/1/2，均上报 Usage。
    assert token_usage["input_tokens"] == 11
    assert token_usage["output_tokens"] == 6
    assert token_usage["total_tokens"] == 17
    assert token_usage["usage_reported"] is True
    assert token_usage["calls_with_usage"] == 2
    assert token_usage["calls_without_usage"] == 0
    assert state["stage_outcome"] == "verified"
    assert state["status"] == "running"
    assert state["final_answer"]


async def test_checkpoint_preserves_missing_usage_as_unknown_not_zero(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="Usage 缺失")
    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )
    outcome = await handler.run(fixture.context())
    assert outcome.status == "stage_completed" and outcome.failure_reason is None

    state = await _read_checkpoint_state(
        graph_settings,
        run_id=fixture.run_id,
        thread_id=fixture.thread_id,
        fence=fixture.fence,
    )
    token_usage = state["token_usage"]
    assert isinstance(token_usage, dict)
    assert token_usage["input_tokens"] is None
    assert token_usage["output_tokens"] is None
    assert token_usage["total_tokens"] is None
    assert token_usage["usage_reported"] is False
    assert token_usage["calls_with_usage"] == 1
    # 语义验证替身上报 1/1/2；planner 缺失 Usage 使总量保持 unknown。
    assert token_usage["calls_without_usage"] == 1


async def test_prepared_but_never_started_tool_call_is_safely_resumed(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
    engine: AsyncEngine,
) -> None:
    clock_calls = 0
    fixed = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

    def clock() -> datetime:
        nonlocal clock_calls
        clock_calls += 1
        return fixed

    registry = ToolRegistry([CurrentTimeTool(clock=clock)])
    fixture = await _create_run(session_factory, objective="prepared 后崩溃恢复")
    provider = FakeProvider(
        [
            _response(
                _plan_payload(
                    [
                        _step_payload(
                            "now",
                            tool_name="get_current_time",
                            tool_args={"timezone": "UTC"},
                        )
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
    assert first.status == "stage_completed" and first.failure_reason is None
    assert clock_calls == 1
    call = (await _calls(session_factory, fixture.run_id))[0]

    await _delete_checkpoints(engine, fixture.thread_id)
    async with session_factory() as session:
        await session.execute(
            update(ExecutionStep)
            .where(ExecutionStep.run_id == fixture.run_id)
            .values(status="running", completed_at=None)
        )
        await session.execute(
            update(ToolCallModel)
            .where(ToolCallModel.id == call.id)
            .values(status="pending", started_at=None, completed_at=None)
        )
        await session.execute(
            delete(ToolResultModel).where(ToolResultModel.tool_call_id == call.id)
        )
        await session.commit()

    second_provider = FakeProvider([])
    second_handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=second_provider,
        registry=registry,
    )
    second = await second_handler.run(fixture.context())
    assert second.status == "stage_completed" and second.failure_reason is None
    assert second_provider.requests == []
    assert clock_calls == 2
    calls = await _calls(session_factory, fixture.run_id)
    assert len(calls) == 1 and calls[0].status == "completed"
    assert len(await _results(session_factory, calls[0].id)) == 1


async def test_graph_exception_returns_stage_failure_without_terminal_write(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="异常退出")
    provider = FakeProvider([])  # 任何模型调用都会立即抛出 AssertionError
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )

    outcome = await handler.run(fixture.context())
    assert outcome.status == "stage_completed"
    assert outcome.failure_reason is not None
    assert "graph_error" in outcome.failure_reason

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


async def test_new_generation_can_resume_a_completed_checkpoint(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="新代际恢复")
    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )
    first = await handler.run(fixture.context())
    assert first.status == "stage_completed" and first.failure_reason is None
    assert len(await _calls(session_factory, fixture.run_id)) == 1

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

    new_context = ExecutionContext(
        run_id=fixture.run_id,
        task_id=fixture.task_id,
        user_id=fixture.user_id,
        instance_id=takeover.owner,
        fence=takeover,
        shutdown_event=asyncio.Event(),
    )
    second = await handler.run(new_context)
    assert second.status == "stage_completed" and second.failure_reason is None
    assert len(await _calls(session_factory, fixture.run_id)) == 1
    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
    assert run is not None and run.status == "running"
    assert run.lease_generation == takeover.generation


async def test_old_generation_cannot_resume_graph(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="旧代际拒绝")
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

    provider = FakeProvider([])
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )
    with pytest.raises(LeaseLostError):
        await handler.run(fixture.context())
    assert provider.requests == []


async def test_complex_dag_executes_multiple_ready_steps_and_multi_dependencies_in_order(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """04-D-2 A1: two ready roots, a multi-dependency step and a reasoning tail."""
    fixture = await _create_run(session_factory, objective="复杂 DAG 顺序验收")
    provider = FakeProvider(
        [
            _response(
                _plan_payload(
                    [
                        _step_payload("calc_a", tool_args={"expression": "1+1"}),
                        _step_payload("calc_b", tool_args={"expression": "2+2"}),
                        _step_payload(
                            "calc_c",
                            tool_args={"expression": "3+3"},
                            depends_on=["calc_a", "calc_b"],
                        ),
                        _step_payload(
                            "summary",
                            tool_name=None,
                            tool_args={},
                            depends_on=["calc_c"],
                        ),
                    ],
                    acceptance=["三个计算结果依次为 2、4、6"],
                )
            )
        ]
    )
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )

    outcome = await handler.run(fixture.context())
    assert outcome.status == "stage_completed"
    assert outcome.stage_outcome == "verified"
    assert outcome.failure_reason is None
    assert outcome.plan_version == 1

    steps = await _steps(session_factory, fixture.run_id)
    assert [step.logical_id for step in steps] == ["calc_a", "calc_b", "calc_c", "summary"]
    assert [step.step_index for step in steps] == [0, 1, 2, 3]
    assert all(step.status == "completed" for step in steps)
    assert steps[2].depends_on == [steps[0].id, steps[1].id]

    events = await _events(session_factory, fixture.run_id)
    started = [event for event in events if event.event_type == "step_started"]
    assert [event.event_data["logical_id"] for event in started] == [
        "calc_a",
        "calc_b",
        "calc_c",
        "summary",
    ]

    calls = await _calls(session_factory, fixture.run_id)
    assert [call.tool_name for call in calls] == ["calculator", "calculator", "calculator"]
    assert [call.status for call in calls] == ["completed", "completed", "completed"]
    for step, call in zip(steps[:3], calls, strict=True):
        assert (step.output_data or {}).get("tool_call_id") == str(call.id)
        assert (step.output_data or {}).get("outcome") == "succeeded"
    completed = [event for event in events if event.event_type == "step_completed"]
    assert len(completed) == 4
    assert [event.event_data["logical_id"] for event in completed] == [
        "calc_a",
        "calc_b",
        "calc_c",
        "summary",
    ]
    assert steps[3].error_message is None
    assert steps[3].output_data == {
        "type": "reasoning",
        "description": "执行步骤",
    }
    assert [step.output_data["tool_call_id"] for step in steps[:3]] == [
        str(call.id) for call in calls
    ]


async def test_two_production_tools_share_one_run_and_final_answer_uses_real_results(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """04-D-2 A2: calculator + get_current_time in one real Runtime Run."""
    fixed = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    registry = ToolRegistry([CalculatorTool(), CurrentTimeTool(clock=lambda: fixed)])
    fixture = await _create_run(session_factory, objective="多工具闭环验收")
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
                        _step_payload(
                            "summary",
                            tool_name=None,
                            tool_args={},
                            depends_on=["clock"],
                        ),
                    ],
                    acceptance=["calculator 结果 5187 且 UTC 时间来自持久化工具结果"],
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

    outcome = await handler.run(fixture.context())
    assert outcome.status == "stage_completed"
    assert outcome.stage_outcome == "verified"
    assert outcome.final_answer is not None
    assert "5187" in outcome.final_answer
    assert "2026-01-02T03:04:05" in outcome.final_answer

    steps = await _steps(session_factory, fixture.run_id)
    calls = await _calls(session_factory, fixture.run_id)
    assert [call.tool_name for call in calls] == ["calculator", "get_current_time"]
    results = [await _results(session_factory, call.id) for call in calls]
    assert [[item.outcome for item in group] for group in results] == [
        ["succeeded"],
        ["succeeded"],
    ]
    assert results[0][0].output_data["value"] == 5187
    assert results[0][0].output_data["display"] == "5187"
    assert results[1][0].output_data["timezone"] == "UTC"
    assert results[1][0].output_data["iso8601"].startswith("2026-01-02T03:04:05")

    for step, call, attempt_results in zip(steps[:2], calls, results, strict=True):
        output = step.output_data or {}
        assert output["tool_call_id"] == str(call.id)
        assert output["attempt_number"] == attempt_results[0].attempt_number
        assert output["data"] == attempt_results[0].output_data
