"""真实 PostgreSQL 上的工具调用持久化、幂等、uncertain 与 fencing 测试。

并发测试依靠数据库唯一约束、行锁和独立连接，不使用随机 sleep 判定竞态。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.exceptions import InvalidStateError, LeaseConflictError, NotFoundError
from app.core.idempotency import build_tool_idempotency_key, build_tool_request_hash
from app.models.execution_run import ExecutionRun
from app.models.execution_step import ExecutionStep
from app.models.task import Task
from app.models.task_event import TaskEvent
from app.models.tool_call import ToolCall as ToolCallModel
from app.models.tool_result import ToolResult as ToolResultModel
from app.providers.schemas import ToolCall as ProviderToolCall
from app.repositories.execution_run import ExecutionRunRepository, LeaseFence
from app.repositories.user import UserRepository
from app.services.tool_execution import ToolExecutionContext, ToolExecutionService
from app.tools.base import BaseTool
from app.tools.current_time import CurrentTimeTool
from app.tools.exceptions import ToolConcurrentExecution, ToolIdempotencyConflict
from app.tools.registry import ToolRegistry, build_default_registry
from app.tools.schemas import ToolContext, ToolDefinition, ToolResult


@dataclass(frozen=True)
class RunFixture:
    user_id: uuid.UUID
    task_id: uuid.UUID
    run_id: uuid.UUID
    fence: LeaseFence
    step_id: uuid.UUID | None


class _UnitParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


UNIT_SCHEMA = _UnitParams.model_json_schema()


class _ScriptedTool(BaseTool):
    """测试用工具；能力声明完全由服务端构造。"""

    parameter_model = _UnitParams

    def __init__(
        self,
        name: str,
        *,
        risk: str = "low",
        requires_approval: bool = False,
        supports_idempotency: bool = True,
        has_external_side_effects: bool = False,
        timeout_seconds: int = 2,
        max_retries: int = 3,
        action: Callable[[], Awaitable[ToolResult]] | None = None,
    ) -> None:
        self.executed = 0
        self._action = action
        self._definition = ToolDefinition(
            name=name,
            description="测试工具",
            parameters_schema=UNIT_SCHEMA,
            risk_level=risk,  # type: ignore[arg-type]
            requires_approval=requires_approval,
            supports_idempotency=supports_idempotency,
            has_external_side_effects=has_external_side_effects,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
        )

    @property
    def definition(self) -> ToolDefinition:
        return self._definition

    async def execute(self, params: BaseModel, context: ToolContext) -> ToolResult:
        self.executed += 1
        if self._action is not None:
            return await self._action()
        return ToolResult(outcome="succeeded", data={"ok": True})


def _provider_call(
    name: str = "calculator",
    arguments: dict[str, Any] | None = None,
    *,
    call_id: str = "model-call-1",
) -> ProviderToolCall:
    return ProviderToolCall(
        id=call_id,
        name=name,
        arguments=arguments if arguments is not None else {"expression": "(128*36)+579"},
    )


def _context(fixture: RunFixture) -> ToolExecutionContext:
    return ToolExecutionContext(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        step_logical_id="step_1",
        step_id=fixture.step_id,
    )


async def _create_run(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    with_step: bool = False,
    owner: str = "worker-1",
) -> RunFixture:
    async with session_factory() as session:
        user = await UserRepository(session).create(
            email=f"{uuid.uuid4()}@example.com", password_hash="h", nickname=None
        )
        task = Task(user_id=user.id, objective="工具执行测试", status="pending")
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
        step_id: uuid.UUID | None = None
        if with_step:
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
            step_id = step.id
        await session.commit()
        user_id, task_id, run_id = user.id, task.id, run.id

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


async def _steal_lease(
    session_factory: async_sessionmaker[AsyncSession],
    run_id: uuid.UUID,
    *,
    owner: str = "worker-2",
) -> LeaseFence:
    """让租约过期后由新 owner 接管，generation 递增。"""
    async with session_factory() as session:
        await session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == run_id)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=5))
        )
        await session.commit()
    async with session_factory() as session:
        fence = await ExecutionRunRepository(session).acquire_lease(
            run_id, owner=owner, ttl_seconds=60
        )
        assert fence is not None
        await session.commit()
    return fence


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


async def _stored_run(
    session_factory: async_sessionmaker[AsyncSession], run_id: uuid.UUID
) -> ExecutionRun:
    async with session_factory() as session:
        run = await session.get(ExecutionRun, run_id)
        assert run is not None
        return run


def _service(
    session_factory: async_sessionmaker[AsyncSession],
    registry: ToolRegistry | None = None,
) -> ToolExecutionService:
    return ToolExecutionService(
        session_factory=session_factory,
        registry=registry or build_default_registry(),
    )


async def test_call_start_and_success_result_are_persisted(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, with_step=True)
    service = _service(session_factory)

    response = await service.execute(
        _provider_call(), context=_context(fixture), fence=fixture.fence
    )

    assert response.outcome == "succeeded"
    assert response.data is not None and response.data["value"] == 5187
    assert response.reused is False
    provider_response = response.to_provider_response()
    assert provider_response.tool_call_id == "model-call-1"
    assert provider_response.name == "calculator"
    assert provider_response.is_error is False
    assert "5187" in provider_response.content
    tool_message = provider_response.to_message()
    assert tool_message.role == "tool"
    assert tool_message.tool_call_id == "model-call-1"

    calls = await _calls(session_factory, fixture.run_id)
    assert len(calls) == 1
    call = calls[0]
    assert call.status == "completed"
    assert call.tool_name == "calculator"
    assert call.tool_version == "1.0.0"
    assert call.risk_level == "low"
    assert call.requires_approval is False
    assert call.supports_idempotency is True
    assert call.lease_generation == fixture.fence.generation
    assert call.model_tool_call_id == "model-call-1"
    assert call.step_id == fixture.step_id

    results = await _results(session_factory, call.id)
    assert len(results) == 1
    assert results[0].attempt_number == 1
    assert results[0].outcome == "succeeded"

    events = await _events(session_factory, fixture.run_id)
    assert [event.sequence_number for event in events] == [1, 2]
    assert [event.event_type for event in events] == [
        "tool_call_started",
        "tool_call_completed",
    ]
    run = await _stored_run(session_factory, fixture.run_id)
    assert run.last_event_sequence == 2


async def test_failure_result_is_persisted_without_overwriting_history(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory)
    service = _service(session_factory)

    response = await service.execute(
        _provider_call(arguments={"expression": "1/0"}),
        context=_context(fixture),
        fence=fixture.fence,
    )
    assert response.outcome == "failed"
    assert response.error_type == "division_by_zero"

    call = (await _calls(session_factory, fixture.run_id))[0]
    assert call.status == "failed"
    results = await _results(session_factory, call.id)
    assert len(results) == 1
    assert results[0].outcome == "failed"
    events = await _events(session_factory, fixture.run_id)
    assert [event.event_type for event in events] == [
        "tool_call_started",
        "tool_call_failed",
    ]


async def test_timeout_is_recorded_as_uncertain_not_failed(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async def _slow() -> ToolResult:
        await asyncio.sleep(2)
        return ToolResult(outcome="succeeded", data={"late": True})

    slow = _ScriptedTool("slow_tool", timeout_seconds=1, action=_slow)
    registry = ToolRegistry([slow])
    fixture = await _create_run(session_factory)
    service = _service(session_factory, registry)

    response = await service.execute(
        _provider_call("slow_tool", {}),
        context=_context(fixture),
        fence=fixture.fence,
    )
    assert response.outcome == "uncertain"
    assert response.error_type == "tool_timeout"

    call = (await _calls(session_factory, fixture.run_id))[0]
    assert call.status == "uncertain"
    results = await _results(session_factory, call.id)
    assert results[-1].outcome == "uncertain"
    events = await _events(session_factory, fixture.run_id)
    assert events[-1].event_type == "tool_call_uncertain"


async def test_non_idempotent_uncertain_is_not_retried(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async def _timeout() -> ToolResult:
        raise TimeoutError("simulated")

    tool = _ScriptedTool("timeout_tool", supports_idempotency=False, action=_timeout)
    fixture = await _create_run(session_factory)
    service = _service(session_factory, ToolRegistry([tool]))

    first = await service.execute(
        _provider_call("timeout_tool", {}),
        context=_context(fixture),
        fence=fixture.fence,
    )
    second = await service.execute(
        _provider_call("timeout_tool", {}),
        context=_context(fixture),
        fence=fixture.fence,
    )
    assert first.outcome == "uncertain"
    assert second.outcome == "uncertain"
    assert second.reused is True
    assert tool.executed == 1
    call = (await _calls(session_factory, fixture.run_id))[0]
    assert call.status == "uncertain"
    assert len(await _results(session_factory, call.id)) == 1


async def test_successful_current_time_call_is_reused_without_reinvoking_clock(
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
    provider_call = _provider_call("get_current_time", {"timezone": "Asia/Shanghai"})

    first = await service.execute(provider_call, context=_context(fixture), fence=fixture.fence)
    second = await service.execute(provider_call, context=_context(fixture), fence=fixture.fence)

    assert first.outcome == "succeeded"
    assert second.outcome == "succeeded"
    assert second.reused is True
    assert second.data == first.data
    assert calls == 1
    call = (await _calls(session_factory, fixture.run_id))[0]
    assert len(await _results(session_factory, call.id)) == 1
    assert len(await _events(session_factory, fixture.run_id)) == 2


async def test_concurrent_identical_calls_execute_only_once(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory)
    service = _service(session_factory)
    provider_call = _provider_call()
    context = _context(fixture)

    first, second = await asyncio.gather(
        service.begin_call(provider_call, context=context, fence=fixture.fence),
        service.begin_call(provider_call, context=context, fence=fixture.fence),
        return_exceptions=True,
    )
    prepared = [item for item in (first, second) if not isinstance(item, BaseException)]
    failures = [item for item in (first, second) if isinstance(item, ToolConcurrentExecution)]
    assert len(prepared) == 1
    assert len(failures) == 1
    assert len(await _calls(session_factory, fixture.run_id)) == 1

    winner = prepared[0]
    assert not isinstance(winner, BaseException)
    await service.complete_call(
        winner,
        ToolResult(outcome="succeeded", data={"value": 5187}),
        context=context,
        fence=fixture.fence,
        execution_time_ms=1,
    )

    reused = await service.begin_call(provider_call, context=context, fence=fixture.fence)
    assert reused.terminal is not None
    assert reused.terminal.reused is True
    assert len(await _calls(session_factory, fixture.run_id)) == 1


async def test_same_idempotency_key_with_different_request_hash_is_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory)
    params_a = {"expression": "1+1"}
    params_b = {"expression": "2+2"}
    key_a = build_tool_idempotency_key(
        run_id=fixture.run_id,
        step_logical_id="step_1",
        tool_name="calculator",
        params=params_a,
    )
    hash_b = build_tool_request_hash(tool_name="calculator", tool_version="1.0.0", params=params_b)
    async with session_factory() as session:
        session.add(
            ToolCallModel(
                run_id=fixture.run_id,
                logical_call_id="manual-conflict",
                model_tool_call_id="manual-1",
                tool_name="calculator",
                tool_version="1.0.0",
                request_hash=hash_b,
                idempotency_key=key_a,
                input_params=params_b,
                status="failed",
                retry_count=0,
                max_retries=0,
                timeout_seconds=2,
                risk_level="low",
                requires_approval=False,
                supports_idempotency=True,
                lease_generation=fixture.fence.generation,
                completed_at=datetime.now(UTC),
            )
        )
        await session.commit()

    with pytest.raises(ToolIdempotencyConflict):
        await _service(session_factory).begin_call(
            _provider_call(arguments=params_a),
            context=_context(fixture),
            fence=fixture.fence,
        )


async def test_same_logical_call_with_changed_params_is_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory)
    service = _service(session_factory)
    first = _provider_call(arguments={"expression": "1+1"})
    await service.execute(
        first,
        context=_context(fixture),
        fence=fixture.fence,
        logical_call_id="fixed-logical",
    )

    with pytest.raises(ToolIdempotencyConflict):
        await service.begin_call(
            _provider_call(arguments={"expression": "2+2"}),
            context=_context(fixture),
            fence=fixture.fence,
            logical_call_id="fixed-logical",
        )


async def test_retry_preserves_failed_attempt_history(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    attempts = 0

    async def _flaky() -> ToolResult:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return ToolResult(
                outcome="failed", error_type="transient", error_message="first attempt"
            )
        return ToolResult(outcome="succeeded", data={"attempt": attempts})

    tool = _ScriptedTool("flaky_tool", action=_flaky)
    fixture = await _create_run(session_factory)
    service = _service(session_factory, ToolRegistry([tool]))
    provider_call = _provider_call("flaky_tool", {})

    first = await service.execute(provider_call, context=_context(fixture), fence=fixture.fence)
    cached = await service.execute(provider_call, context=_context(fixture), fence=fixture.fence)
    retried = await service.execute(
        provider_call,
        context=_context(fixture),
        fence=fixture.fence,
        retry_failed=True,
    )

    assert first.outcome == "failed"
    assert cached.outcome == "failed" and cached.reused is True
    assert retried.outcome == "succeeded"
    assert retried.attempt_number == 2
    call = (await _calls(session_factory, fixture.run_id))[0]
    assert call.status == "completed"
    assert call.retry_count == 1
    results = await _results(session_factory, call.id)
    assert [(row.attempt_number, row.outcome) for row in results] == [
        (1, "failed"),
        (2, "succeeded"),
    ]


async def test_result_transaction_failure_leaves_call_running(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = await _create_run(session_factory)
    service = _service(session_factory)
    prepared = await service.begin_call(
        _provider_call(), context=_context(fixture), fence=fixture.fence
    )

    async def _boom(*args: object, **kwargs: object) -> ToolResultModel:
        raise RuntimeError("result write failed")

    monkeypatch.setattr(service, "_insert_result", _boom)
    with pytest.raises(RuntimeError):
        await service.complete_call(
            prepared,
            ToolResult(outcome="succeeded", data={"value": 1}),
            context=_context(fixture),
            fence=fixture.fence,
        )

    call = (await _calls(session_factory, fixture.run_id))[0]
    assert call.status == "running"
    assert await _results(session_factory, call.id) == []


async def test_start_transaction_failure_leaves_no_call(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = await _create_run(session_factory)
    service = _service(session_factory)

    async def _boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("event write failed")

    monkeypatch.setattr(service, "_append_event", _boom)
    with pytest.raises(RuntimeError):
        await service.begin_call(_provider_call(), context=_context(fixture), fence=fixture.fence)
    assert await _calls(session_factory, fixture.run_id) == []


async def test_cross_run_step_association_is_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    run_one = await _create_run(session_factory, owner="worker-a")
    run_two = await _create_run(session_factory, with_step=True, owner="worker-b")
    assert run_two.step_id is not None

    context = ToolExecutionContext(
        task_id=run_one.task_id,
        run_id=run_one.run_id,
        user_id=run_one.user_id,
        step_logical_id="step_1",
        step_id=run_two.step_id,
    )
    with pytest.raises(NotFoundError):
        await _service(session_factory).begin_call(
            _provider_call(), context=context, fence=run_one.fence
        )
    assert await _calls(session_factory, run_one.run_id) == []


async def test_stale_lease_cannot_write_result_and_takeover_reconciles(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory)
    service = _service(session_factory)
    prepared = await service.begin_call(
        _provider_call(), context=_context(fixture), fence=fixture.fence
    )

    new_fence = await _steal_lease(session_factory, fixture.run_id)
    assert new_fence.generation == fixture.fence.generation + 1

    with pytest.raises(LeaseConflictError):
        await service.complete_call(
            prepared,
            ToolResult(outcome="succeeded", data={"value": 5187}),
            context=_context(fixture),
            fence=fixture.fence,
        )
    call = (await _calls(session_factory, fixture.run_id))[0]
    assert call.status == "running"
    assert await _results(session_factory, call.id) == []

    reconciled = await service.reconcile_stale_running(context=_context(fixture), fence=new_fence)
    assert len(reconciled) == 1
    assert reconciled[0].outcome == "uncertain"
    call = (await _calls(session_factory, fixture.run_id))[0]
    assert call.status == "uncertain"
    results = await _results(session_factory, call.id)
    assert results[0].outcome == "uncertain"
    assert results[0].error_type == "lease_taken_over"

    retried = await service.execute(_provider_call(), context=_context(fixture), fence=new_fence)
    assert retried.outcome == "succeeded"
    assert retried.attempt_number == 2
    call = (await _calls(session_factory, fixture.run_id))[0]
    assert call.lease_generation == new_fence.generation
    assert call.status == "completed"
    assert [row.outcome for row in await _results(session_factory, call.id)] == [
        "uncertain",
        "succeeded",
    ]


async def test_reconcile_ignores_calls_of_current_generation(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory)
    service = _service(session_factory)
    await service.begin_call(_provider_call(), context=_context(fixture), fence=fixture.fence)
    responses = await service.reconcile_stale_running(
        context=_context(fixture), fence=fixture.fence
    )
    assert responses == []
    call = (await _calls(session_factory, fixture.run_id))[0]
    assert call.status == "running"


async def test_late_completion_after_same_generation_retry_is_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory)
    service = _service(session_factory)
    first = await service.begin_call(
        _provider_call(), context=_context(fixture), fence=fixture.fence
    )
    async with session_factory() as session:
        await session.execute(
            update(ToolCallModel)
            .where(ToolCallModel.id == first.tool_call_id)
            .values(started_at=datetime.now(UTC) - timedelta(seconds=10))
        )
        await session.commit()

    second = await service.begin_call(
        _provider_call(), context=_context(fixture), fence=fixture.fence
    )
    assert second.attempt_number == 2
    assert second.claim_retry_count == 1

    with pytest.raises(LeaseConflictError):
        await service.complete_call(
            first,
            ToolResult(outcome="succeeded", data={"value": 1}),
            context=_context(fixture),
            fence=fixture.fence,
        )

    call = (await _calls(session_factory, fixture.run_id))[0]
    assert call.status == "running"
    assert call.retry_count == 1
    assert [row.outcome for row in await _results(session_factory, call.id)] == ["uncertain"]

    completed = await service.complete_call(
        second,
        ToolResult(outcome="succeeded", data={"value": 5187}),
        context=_context(fixture),
        fence=fixture.fence,
        execution_time_ms=1,
    )
    assert completed.outcome == "succeeded"
    assert completed.attempt_number == 2


async def test_terminal_run_rejects_execution_writes(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory)
    service = _service(session_factory)
    prepared = await service.begin_call(
        _provider_call(), context=_context(fixture), fence=fixture.fence
    )
    async with session_factory() as session:
        await session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == fixture.run_id)
            .values(status="cancelled", completed_at=datetime.now(UTC))
        )
        await session.commit()

    with pytest.raises(InvalidStateError):
        await service.complete_call(
            prepared,
            ToolResult(outcome="succeeded", data={"value": 1}),
            context=_context(fixture),
            fence=fixture.fence,
        )
    call = (await _calls(session_factory, fixture.run_id))[0]
    assert await _results(session_factory, call.id) == []


async def test_expired_lease_rejects_result_write(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory)
    service = _service(session_factory)
    prepared = await service.begin_call(
        _provider_call(), context=_context(fixture), fence=fixture.fence
    )
    async with session_factory() as session:
        await session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == fixture.run_id)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()

    with pytest.raises(LeaseConflictError):
        await service.complete_call(
            prepared,
            ToolResult(outcome="succeeded", data={"value": 1}),
            context=_context(fixture),
            fence=fixture.fence,
        )


async def _wait_until_row_lock_waiter(engine: AsyncEngine) -> None:
    for _ in range(500):
        async with engine.connect() as conn:
            pid = (
                await conn.execute(
                    text(
                        """
                        SELECT pid FROM pg_stat_activity
                        WHERE datname = current_database()
                          AND wait_event_type = 'Lock'
                          AND pid <> pg_backend_pid()
                        LIMIT 1
                        """
                    )
                )
            ).scalar_one_or_none()
        if pid is not None:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("tool execution did not block on the execution run row lock")


async def test_tool_lock_uses_time_after_row_lock(
    session_factory: async_sessionmaker[AsyncSession],
    engine: AsyncEngine,
    migrated_db: str,
) -> None:
    """工具执行的事务若在行锁上等待并跨过租约过期，必须拒绝继续执行。"""
    fixture = await _create_run(session_factory)
    service = _service(session_factory)
    admin = await asyncpg.connect(migrated_db.replace("postgresql+asyncpg://", "postgresql://", 1))
    try:
        await admin.execute("BEGIN")
        await admin.execute(
            "SELECT id FROM execution_runs WHERE id = $1 FOR UPDATE", fixture.run_id
        )
        begin_task = asyncio.create_task(
            service.begin_call(_provider_call(), context=_context(fixture), fence=fixture.fence)
        )
        await _wait_until_row_lock_waiter(engine)
        await admin.execute(
            "UPDATE execution_runs "
            "SET lease_expires_at = clock_timestamp() + interval '0.05 seconds' "
            "WHERE id = $1",
            fixture.run_id,
        )
        for _ in range(500):
            if await admin.fetchval(
                "SELECT clock_timestamp() > lease_expires_at FROM execution_runs WHERE id = $1",
                fixture.run_id,
            ):
                break
            await asyncio.sleep(0.005)
        else:
            raise AssertionError("lease did not expire while tool execution was blocked")
        await admin.execute("COMMIT")
        with pytest.raises(LeaseConflictError):
            await asyncio.wait_for(begin_task, timeout=10)
    finally:
        await admin.close()


async def test_run_identity_mismatch_is_not_found(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory)
    service = _service(session_factory)
    wrong_user = ToolExecutionContext(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=uuid.uuid4(),
        step_logical_id="step_1",
    )
    wrong_task = ToolExecutionContext(
        task_id=uuid.uuid4(),
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        step_logical_id="step_1",
    )
    with pytest.raises(NotFoundError):
        await service.begin_call(_provider_call(), context=wrong_user, fence=fixture.fence)
    with pytest.raises(NotFoundError):
        await service.begin_call(_provider_call(), context=wrong_task, fence=fixture.fence)


async def test_unknown_tool_is_rejected_and_audited(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory)
    service = _service(session_factory)
    provider_call = _provider_call("os_system", {})

    first = await service.execute(provider_call, context=_context(fixture), fence=fixture.fence)
    second = await service.execute(provider_call, context=_context(fixture), fence=fixture.fence)
    assert first.outcome == "failed"
    assert first.error_type == "tool_not_found"
    assert second.reused is True
    calls = await _calls(session_factory, fixture.run_id)
    assert len(calls) == 1
    assert calls[0].status == "failed"
    results = await _results(session_factory, calls[0].id)
    assert results[0].error_type == "tool_not_found"
    events = await _events(session_factory, fixture.run_id)
    assert events[-1].event_type == "tool_call_rejected"


async def test_invalid_params_are_rejected_before_execution(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory)
    service = _service(session_factory)
    response = await service.execute(
        _provider_call(arguments={"expression": 123}),
        context=_context(fixture),
        fence=fixture.fence,
    )
    assert response.outcome == "failed"
    assert response.error_type == "validation_error"
    call = (await _calls(session_factory, fixture.run_id))[0]
    assert call.status == "failed"
    assert (await _results(session_factory, call.id))[0].error_type == "validation_error"


async def test_approval_required_tool_is_rejected_without_execution(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    tool = _ScriptedTool("needs_approval", requires_approval=True, risk="high")
    fixture = await _create_run(session_factory)
    service = _service(session_factory, ToolRegistry([tool]))
    response = await service.execute(
        _provider_call("needs_approval", {}),
        context=_context(fixture),
        fence=fixture.fence,
    )
    assert response.outcome == "failed"
    assert response.error_type == "approval_required"
    assert tool.executed == 0
    call = (await _calls(session_factory, fixture.run_id))[0]
    assert call.requires_approval is True
    assert call.status == "failed"


async def test_high_risk_tool_is_rejected_by_policy(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    tool = _ScriptedTool("high_risk", risk="high")
    fixture = await _create_run(session_factory)
    service = _service(session_factory, ToolRegistry([tool]))
    response = await service.execute(
        _provider_call("high_risk", {}),
        context=_context(fixture),
        fence=fixture.fence,
    )
    assert response.outcome == "failed"
    assert response.error_type == "risk_level_not_permitted"
    assert tool.executed == 0


async def test_external_side_effect_tool_is_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    tool = _ScriptedTool("external_effect", has_external_side_effects=True)
    fixture = await _create_run(session_factory)
    service = _service(session_factory, ToolRegistry([tool]))
    response = await service.execute(
        _provider_call("external_effect", {}),
        context=_context(fixture),
        fence=fixture.fence,
    )
    assert response.outcome == "failed"
    assert response.error_type == "external_side_effects_not_permitted"
    assert tool.executed == 0
    call = (await _calls(session_factory, fixture.run_id))[0]
    assert call.status == "failed"


async def test_event_sequences_stay_contiguous_under_concurrency(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory)
    service = _service(session_factory)
    context = _context(fixture)

    await asyncio.gather(
        service.execute(
            _provider_call(arguments={"expression": "1+1"}, call_id="a"),
            context=context,
            fence=fixture.fence,
        ),
        service.execute(
            _provider_call(arguments={"expression": "2+2"}, call_id="b"),
            context=context,
            fence=fixture.fence,
        ),
    )

    events = await _events(session_factory, fixture.run_id)
    assert [event.sequence_number for event in events] == [1, 2, 3, 4]
    assert len({event.sequence_number for event in events}) == 4
    run = await _stored_run(session_factory, fixture.run_id)
    assert run.last_event_sequence == 4


async def test_tool_calls_are_bound_to_run_and_user(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first = await _create_run(session_factory, owner="worker-a")
    second = await _create_run(session_factory, owner="worker-b")
    service = _service(session_factory)

    await service.execute(
        _provider_call(call_id="first"),
        context=_context(first),
        fence=first.fence,
    )
    await service.execute(
        _provider_call(call_id="second"),
        context=_context(second),
        fence=second.fence,
    )
    first_calls = await _calls(session_factory, first.run_id)
    second_calls = await _calls(session_factory, second.run_id)
    assert len(first_calls) == 1 and len(second_calls) == 1
    assert first_calls[0].id != second_calls[0].id
    assert first_calls[0].run_id == first.run_id
    assert second_calls[0].run_id == second.run_id
