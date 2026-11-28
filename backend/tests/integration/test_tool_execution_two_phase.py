"""计划工具调用与两阶段 prepare/execute 的真实 PostgreSQL 测试。"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.exceptions import InvalidStateError, LeaseConflictError
from app.models.execution_run import ExecutionRun
from app.models.execution_step import ExecutionStep
from app.models.task import Task
from app.models.task_event import TaskEvent
from app.models.tool_call import ToolCall as ToolCallModel
from app.models.tool_result import ToolResult as ToolResultModel
from app.providers.schemas import ToolCall as ProviderToolCall
from app.repositories.execution_run import ExecutionRunRepository, LeaseFence
from app.repositories.user import UserRepository
from app.services.tool_execution import (
    PlannedToolCall,
    ToolExecutionContext,
    ToolExecutionPolicy,
    ToolExecutionService,
)
from app.tools.base import BaseTool
from app.tools.current_time import CurrentTimeTool
from app.tools.exceptions import (
    ToolApprovalRequired,
    ToolConcurrentExecution,
    ToolIdempotencyConflict,
)
from app.tools.registry import ToolRegistry, build_default_registry
from app.tools.schemas import ToolContext, ToolDefinition, ToolResult


@dataclass(frozen=True)
class RunFixture:
    user_id: uuid.UUID
    task_id: uuid.UUID
    run_id: uuid.UUID
    fence: LeaseFence
    step_id: uuid.UUID


class _UnitParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _ScriptedTool(BaseTool):
    parameter_model = _UnitParams

    def __init__(
        self,
        name: str,
        *,
        requires_approval: bool = False,
        supports_idempotency: bool = True,
        timeout_seconds: int = 2,
        action: Callable[[], Awaitable[ToolResult]] | None = None,
    ) -> None:
        self.executed = 0
        self._action = action
        self._definition = ToolDefinition(
            name=name,
            description="测试工具",
            parameters_schema=_UnitParams.model_json_schema(),
            requires_approval=requires_approval,
            supports_idempotency=supports_idempotency,
            timeout_seconds=timeout_seconds,
        )

    @property
    def definition(self) -> ToolDefinition:
        return self._definition

    async def execute(self, params: BaseModel, context: ToolContext) -> ToolResult:
        self.executed += 1
        if self._action is not None:
            return await self._action()
        return ToolResult(outcome="succeeded", data={"ok": True})


def _context(fixture: RunFixture) -> ToolExecutionContext:
    return ToolExecutionContext(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        step_logical_id="step_1",
        step_id=fixture.step_id,
        plan_version=1,
    )


def _planned(
    *,
    logical_id: str = "ptc-fixed-1",
    tool_name: str = "calculator",
    arguments: dict[str, Any] | None = None,
) -> PlannedToolCall:
    return PlannedToolCall(
        logical_call_id=logical_id,
        tool_name=tool_name,
        arguments=arguments if arguments is not None else {"expression": "2+2"},
    )


async def _create_run(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    owner: str = "worker-1",
) -> RunFixture:
    async with session_factory() as session:
        user = await UserRepository(session).create(
            email=f"{uuid.uuid4()}@example.com", password_hash="h", nickname=None
        )
        task = Task(user_id=user.id, objective="两阶段工具测试", status="pending")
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
        step = ExecutionStep(
            run_id=run.id,
            logical_id="step_1",
            plan_version=1,
            step_index=0,
            step_type="tool",
            name="step",
        )
        session.add(step)
        await session.flush()
        await session.commit()
        user_id, task_id, run_id, step_id = user.id, task.id, run.id, step.id

    async with session_factory() as session:
        repository = ExecutionRunRepository(session)
        fence = await repository.acquire_lease(run_id, owner=owner, ttl_seconds=60)
        assert fence is not None
        updated = await repository.update_status_fenced(
            run_id, fence, new_status="running", expected_from="pending"
        )
        assert updated is True
        await session.commit()
    return RunFixture(
        user_id=user_id,
        task_id=task_id,
        run_id=run_id,
        fence=fence,
        step_id=step_id,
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


def _service(
    session_factory: async_sessionmaker[AsyncSession],
    registry: ToolRegistry | None = None,
    policy: ToolExecutionPolicy | None = None,
) -> ToolExecutionService:
    return ToolExecutionService(
        session_factory=session_factory,
        registry=registry or build_default_registry(),
        policy=policy,
    )


async def test_prepare_creates_pending_without_started_event_or_execution(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    tool = _ScriptedTool("scripted")
    fixture = await _create_run(session_factory)
    service = _service(session_factory, ToolRegistry([tool]))

    prepared = await service.prepare_call(
        _planned(tool_name="scripted", arguments={}),
        context=_context(fixture),
        fence=fixture.fence,
    )

    assert prepared.phase == "prepared"
    assert prepared.provider_tool_call_id is None
    calls = await _calls(session_factory, fixture.run_id)
    assert len(calls) == 1
    assert calls[0].status == "pending"
    assert calls[0].started_at is None
    assert calls[0].model_tool_call_id is None
    assert calls[0].input_params == {}
    assert await _results(session_factory, calls[0].id) == []
    assert await _events(session_factory, fixture.run_id) == []
    assert tool.executed == 0


async def test_execute_prepared_runs_once_and_reuses_completed_result(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    calls = 0
    fixed = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

    def clock() -> datetime:
        nonlocal calls
        calls += 1
        return fixed

    registry = ToolRegistry([CurrentTimeTool(clock=clock)])
    fixture = await _create_run(session_factory)
    service = _service(session_factory, registry)
    planned = _planned(tool_name="get_current_time", arguments={"timezone": "UTC"})

    prepared = await service.prepare_call(planned, context=_context(fixture), fence=fixture.fence)
    response = await service.execute_prepared(
        prepared, context=_context(fixture), fence=fixture.fence
    )
    assert response.outcome == "succeeded"
    assert response.provider_tool_call_id is None
    assert response.reused is False
    assert calls == 1

    # 重复 prepare/execute 只能复用已完成结果，绝不重新执行工具。
    again = await service.prepare_call(planned, context=_context(fixture), fence=fixture.fence)
    assert again.terminal is not None and again.terminal.reused is True
    repeated = await service.execute_prepared(
        prepared, context=_context(fixture), fence=fixture.fence
    )
    assert repeated.outcome == "succeeded"
    assert repeated.reused is True
    assert calls == 1

    stored = (await _calls(session_factory, fixture.run_id))[0]
    assert stored.status == "completed"
    assert len(await _results(session_factory, stored.id)) == 1
    events = await _events(session_factory, fixture.run_id)
    assert [event.event_type for event in events] == [
        "tool_call_started",
        "tool_call_completed",
    ]


async def test_concurrent_execute_of_same_pending_call_runs_tool_once(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    tool_started = asyncio.Event()
    release = asyncio.Event()

    async def _blocked() -> ToolResult:
        tool_started.set()
        await release.wait()
        return ToolResult(outcome="succeeded", data={"ok": True})

    tool = _ScriptedTool("scripted", timeout_seconds=5, action=_blocked)
    fixture = await _create_run(session_factory)
    service = _service(session_factory, ToolRegistry([tool]))
    prepared = await service.prepare_call(
        _planned(tool_name="scripted", arguments={}),
        context=_context(fixture),
        fence=fixture.fence,
    )

    first_task = asyncio.create_task(
        service.execute_prepared(prepared, context=_context(fixture), fence=fixture.fence)
    )
    await asyncio.wait_for(tool_started.wait(), timeout=2)
    # 首个执行者已把调用推进到 running；第二个执行者必须被数据库状态拒绝，
    # 不得同时执行工具。
    with pytest.raises(ToolConcurrentExecution):
        await service.execute_prepared(prepared, context=_context(fixture), fence=fixture.fence)
    release.set()
    first = await asyncio.wait_for(first_task, timeout=5)
    assert first.outcome == "succeeded"
    assert first.reused is False
    assert tool.executed == 1

    stored = (await _calls(session_factory, fixture.run_id))[0]
    assert stored.status == "completed"
    assert len(await _results(session_factory, stored.id)) == 1


async def test_duplicate_prepare_is_idempotent(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory)
    service = _service(session_factory)
    planned = _planned()

    first = await service.prepare_call(planned, context=_context(fixture), fence=fixture.fence)
    second = await service.prepare_call(planned, context=_context(fixture), fence=fixture.fence)

    assert first.tool_call_id == second.tool_call_id
    assert first.phase == second.phase == "prepared"
    assert len(await _calls(session_factory, fixture.run_id)) == 1
    assert await _events(session_factory, fixture.run_id) == []


async def test_planned_call_never_fabricates_platform_id(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory)
    service = _service(session_factory)
    prepared = await service.prepare_call(
        _planned(), context=_context(fixture), fence=fixture.fence
    )
    response = await service.execute_prepared(
        prepared, context=_context(fixture), fence=fixture.fence
    )
    assert response.provider_tool_call_id is None
    with pytest.raises(InvalidStateError):
        response.to_provider_response()
    stored = (await _calls(session_factory, fixture.run_id))[0]
    assert stored.model_tool_call_id is None
    assert stored.logical_call_id == "ptc-fixed-1"


async def test_planned_call_parameter_fingerprint_conflict_is_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory)
    service = _service(session_factory)
    await service.prepare_call(
        _planned(arguments={"expression": "1+1"}),
        context=_context(fixture),
        fence=fixture.fence,
    )
    with pytest.raises(ToolIdempotencyConflict):
        await service.prepare_call(
            _planned(arguments={"expression": "2+2"}),
            context=_context(fixture),
            fence=fixture.fence,
        )


async def test_approval_required_tool_is_fail_closed_without_started_event(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    tool = _ScriptedTool("approval_tool", requires_approval=True)
    fixture = await _create_run(session_factory)

    # 默认策略（approval_supported=False）在 prepare 阶段即拒绝并留下审计。
    default_service = _service(session_factory, ToolRegistry([tool]))
    rejected = await default_service.prepare_call(
        _planned(tool_name="approval_tool", arguments={}),
        context=_context(fixture),
        fence=fixture.fence,
    )
    assert rejected.terminal is not None
    assert rejected.terminal.outcome == "failed"
    assert tool.executed == 0
    events = await _events(session_factory, fixture.run_id)
    assert [event.event_type for event in events] == ["tool_call_rejected"]
    assert all(event.event_type != "tool_call_started" for event in events)

    # 即使审批能力开启，execute_prepared 仍逐调用校验审批行；无审批时不得写 started。
    async with session_factory() as session:
        await session.execute(
            update(ToolCallModel)
            .where(ToolCallModel.run_id == fixture.run_id)
            .values(status="pending", started_at=None)
        )
        await session.commit()
    approval_service = _service(
        session_factory,
        ToolRegistry([tool]),
        ToolExecutionPolicy(approval_supported=True),
    )
    pending = await approval_service.prepare_call(
        _planned(tool_name="approval_tool", arguments={}),
        context=_context(fixture),
        fence=fixture.fence,
    )
    assert pending.phase == "prepared"
    with pytest.raises(ToolApprovalRequired):
        await approval_service.execute_prepared(
            pending, context=_context(fixture), fence=fixture.fence
        )
    assert tool.executed == 0
    events = await _events(session_factory, fixture.run_id)
    assert all(event.event_type != "tool_call_started" for event in events)


async def test_old_generation_and_expired_lease_are_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory)
    service = _service(session_factory)
    planned = _planned()
    prepared = await service.prepare_call(planned, context=_context(fixture), fence=fixture.fence)

    wrong_owner = LeaseFence(owner="wrong-owner", generation=fixture.fence.generation)
    with pytest.raises(LeaseConflictError):
        await service.execute_prepared(prepared, context=_context(fixture), fence=wrong_owner)

    async with session_factory() as session:
        await session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == fixture.run_id)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=5))
        )
        await session.commit()

    with pytest.raises(LeaseConflictError):
        await service.execute_prepared(prepared, context=_context(fixture), fence=fixture.fence)

    async with session_factory() as session:
        takeover = await ExecutionRunRepository(session).acquire_lease(
            fixture.run_id, owner="worker-2", ttl_seconds=60
        )
        assert takeover is not None
        await session.commit()

    with pytest.raises(LeaseConflictError):
        await service.execute_prepared(prepared, context=_context(fixture), fence=fixture.fence)

    new_prepared = await service.prepare_call(planned, context=_context(fixture), fence=takeover)
    response = await service.execute_prepared(
        new_prepared, context=_context(fixture), fence=takeover
    )
    assert response.outcome == "succeeded"


async def test_terminal_run_rejects_execute_prepared(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory)
    service = _service(session_factory)
    prepared = await service.prepare_call(
        _planned(), context=_context(fixture), fence=fixture.fence
    )
    async with session_factory() as session:
        await session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == fixture.run_id)
            .values(status="completed", completed_at=datetime.now(UTC))
        )
        await session.commit()

    with pytest.raises(InvalidStateError):
        await service.execute_prepared(prepared, context=_context(fixture), fence=fixture.fence)


async def test_uncertain_result_is_not_retried_automatically(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async def _slow() -> ToolResult:
        await asyncio.sleep(2)
        return ToolResult(outcome="succeeded", data={"late": True})

    tool = _ScriptedTool("slow_tool", timeout_seconds=1, action=_slow)
    fixture = await _create_run(session_factory)
    service = _service(session_factory, ToolRegistry([tool]))
    planned = _planned(tool_name="slow_tool", arguments={})

    prepared = await service.prepare_call(planned, context=_context(fixture), fence=fixture.fence)
    first = await service.execute_prepared(prepared, context=_context(fixture), fence=fixture.fence)
    assert first.outcome == "uncertain"
    assert tool.executed == 1

    again = await service.prepare_call(planned, context=_context(fixture), fence=fixture.fence)
    assert again.terminal is not None
    assert again.terminal.outcome == "uncertain"
    repeated = await service.execute_prepared(
        prepared, context=_context(fixture), fence=fixture.fence
    )
    assert repeated.outcome == "uncertain"
    assert tool.executed == 1
    stored = (await _calls(session_factory, fixture.run_id))[0]
    assert stored.status == "uncertain"


def test_provider_tool_call_still_requires_a_platform_id() -> None:
    with pytest.raises(ValidationError):
        ProviderToolCall(id="", name="calculator", arguments={"expression": "1+1"})


async def test_started_snapshot_is_confirmed_and_executed_only_once(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    tool = _ScriptedTool("scripted")
    fixture = await _create_run(session_factory)
    service = _service(session_factory, ToolRegistry([tool]))
    prepared = await service.begin_call(
        ProviderToolCall(id="call-1", name="scripted", arguments={}),
        context=_context(fixture),
        fence=fixture.fence,
    )
    assert prepared.phase == "started"

    first = await service.execute_prepared(prepared, context=_context(fixture), fence=fixture.fence)
    assert first.outcome == "succeeded"
    assert first.reused is False

    # 同一个 started 快照再次执行必须回查数据库并复用终态，不能重复产生副作用。
    second = await service.execute_prepared(
        prepared, context=_context(fixture), fence=fixture.fence
    )
    assert second.outcome == "succeeded"
    assert second.reused is True
    assert tool.executed == 1

    stored = (await _calls(session_factory, fixture.run_id))[0]
    assert len(await _results(session_factory, stored.id)) == 1
    events = await _events(session_factory, fixture.run_id)
    assert [event.event_type for event in events] == [
        "tool_call_started",
        "tool_call_completed",
    ]


async def test_started_snapshot_from_stale_generation_never_executes(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    tool = _ScriptedTool("scripted")
    fixture = await _create_run(session_factory)
    service = _service(session_factory, ToolRegistry([tool]))
    prepared = await service.begin_call(
        ProviderToolCall(id="call-1", name="scripted", arguments={}),
        context=_context(fixture),
        fence=fixture.fence,
    )

    async with session_factory() as session:
        await session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == fixture.run_id)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=5))
        )
        await session.commit()

    async with session_factory() as session:
        takeover = await ExecutionRunRepository(session).acquire_lease(
            fixture.run_id, owner="worker-2", ttl_seconds=60
        )
        assert takeover is not None
        await session.commit()

    with pytest.raises(LeaseConflictError):
        await service.execute_prepared(prepared, context=_context(fixture), fence=fixture.fence)
    assert tool.executed == 0
    stored = (await _calls(session_factory, fixture.run_id))[0]
    assert await _results(session_factory, stored.id) == []


async def test_timed_out_started_snapshot_becomes_uncertain_without_execution(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    tool = _ScriptedTool("scripted", timeout_seconds=1)
    fixture = await _create_run(session_factory)
    service = _service(session_factory, ToolRegistry([tool]))
    prepared = await service.begin_call(
        ProviderToolCall(id="call-1", name="scripted", arguments={}),
        context=_context(fixture),
        fence=fixture.fence,
    )

    async with session_factory() as session:
        await session.execute(
            update(ToolCallModel)
            .where(ToolCallModel.id == prepared.tool_call_id)
            .values(started_at=datetime.now(UTC) - timedelta(seconds=120))
        )
        await session.commit()

    response = await service.execute_prepared(
        prepared, context=_context(fixture), fence=fixture.fence
    )
    assert response.outcome == "uncertain"
    assert response.reused is True
    assert tool.executed == 0
    stored = (await _calls(session_factory, fixture.run_id))[0]
    assert stored.status == "uncertain"


async def test_concurrent_started_snapshot_execution_is_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    tool = _ScriptedTool("scripted")
    fixture = await _create_run(session_factory)
    service = _service(session_factory, ToolRegistry([tool]))
    prepared = await service.begin_call(
        ProviderToolCall(id="call-1", name="scripted", arguments={}),
        context=_context(fixture),
        fence=fixture.fence,
    )

    results = await asyncio.gather(
        service.execute_prepared(prepared, context=_context(fixture), fence=fixture.fence),
        service.execute_prepared(prepared, context=_context(fixture), fence=fixture.fence),
        return_exceptions=True,
    )
    successes = [item for item in results if not isinstance(item, BaseException)]
    errors = [item for item in results if isinstance(item, BaseException)]
    assert len(successes) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], ToolConcurrentExecution)
    assert tool.executed == 1
