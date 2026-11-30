"""Graph-level 03-C behavior: verification, replanning, budgets and deadline."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.budget import GraphLimits, RunBudgetGuard
from app.agent.checkpoint import CheckpointManager
from app.agent.errors import LeaseLostError
from app.agent.plan_store import PlanIdentity
from app.agent.runtime import GraphExecutionHandler
from app.agent.semantic_verifier import SEMANTIC_VERIFIER_MARKER
from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.providers.base import AttemptGuard, BaseProvider
from app.providers.fake import FakeProvider
from app.providers.schemas import (
    LLMRequest,
    LLMResponse,
    ModelCapabilities,
    TokenUsage,
)
from app.tools.registry import build_default_registry
from tests.conftest import make_settings
from tests.integration.test_agent_graph_db import (
    _calls,
    _create_run,
    _events,
    _handler,
    _plan_payload,
    _response,
    _step_payload,
    _steps,
)
from tests.support.graph_provider import VerificationAwareProvider


@pytest.fixture
def graph_settings(migrated_db: str):
    return make_settings(
        migrated_db,
        checkpoint_pool_min_size=1,
        checkpoint_pool_max_size=4,
        checkpoint_lock_timeout_seconds=2,
        checkpoint_statement_timeout_seconds=10,
    )


@pytest.fixture
async def checkpoint_manager(
    graph_settings, checkpoint_ready: str, session_factory: async_sessionmaker[AsyncSession]
) -> AsyncIterator[CheckpointManager]:
    manager = CheckpointManager(graph_settings)
    await manager.start()
    try:
        yield manager
    finally:
        await manager.close()


async def _delete_checkpoints(engine, thread_id: str) -> None:
    async with engine.begin() as connection:
        for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
            await connection.execute(
                text(f"DELETE FROM {table} WHERE thread_id = :thread_id"),  # noqa: S608
                {"thread_id": thread_id},
            )


async def _run_task(session_factory, run_id: uuid.UUID, task_id: uuid.UUID):
    async with session_factory() as session:
        run = await session.get(ExecutionRun, run_id)
        task = await session.get(Task, task_id)
        assert run is not None and task is not None
        return run.status, task.status, task.final_answer


async def _event_types(session_factory, run_id: uuid.UUID) -> list[str]:
    return [event.event_type for event in await _events(session_factory, run_id)]


class _BadEvidenceProvider(BaseProvider):
    """Verifier double that fabricates a non-existent evidence UUID."""

    def __init__(self, inner: BaseProvider) -> None:
        self._inner = inner

    @property
    def model(self) -> str:
        return self._inner.model

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._inner.capabilities

    async def chat_completion(
        self, request: LLMRequest, *, attempt_guard: AttemptGuard | None = None
    ) -> LLMResponse:
        if not any(
            message.content and SEMANTIC_VERIFIER_MARKER in message.content
            for message in request.messages
        ):
            return await self._inner.chat_completion(request, attempt_guard=attempt_guard)
        assert attempt_guard is not None
        permit = await attempt_guard.before_attempt(60.0)
        usage = TokenUsage(input_tokens=1, output_tokens=1, total_tokens=2)
        response = LLMResponse(
            model="bad-verifier",
            content=json.dumps(
                {
                    "status": "target_achieved",
                    "summary": "伪造证据",
                    "evidence": [{"kind": "tool_result", "id": str(uuid.uuid4())}],
                    "replannable": True,
                    "answer_basis": [],
                }
            ),
            finish_reason="stop",
            usage=usage,
        )
        await attempt_guard.after_attempt(permit, usage)
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


class _SemanticFailOnceProvider(BaseProvider):
    """Fail the first semantic verification, then delegate to the auto-pass helper."""

    def __init__(self, inner: BaseProvider) -> None:
        self._inner = inner
        self._auto = VerificationAwareProvider(inner)
        self.verifier_calls = 0

    @property
    def model(self) -> str:
        return self._inner.model

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._inner.capabilities

    async def chat_completion(
        self, request: LLMRequest, *, attempt_guard: AttemptGuard | None = None
    ) -> LLMResponse:
        is_verifier = any(
            message.content and SEMANTIC_VERIFIER_MARKER in message.content
            for message in request.messages
        )
        if not is_verifier:
            return await self._inner.chat_completion(request, attempt_guard=attempt_guard)

        self.verifier_calls += 1
        if self.verifier_calls > 1:
            return await self._auto.chat_completion(request, attempt_guard=attempt_guard)

        permit = await attempt_guard.before_attempt(60.0) if attempt_guard is not None else None
        usage = TokenUsage(input_tokens=1, output_tokens=1, total_tokens=2, usage_reported=True)
        response = LLMResponse(
            model="semantic-failure",
            content=json.dumps(
                {
                    "status": "target_not_achieved",
                    "summary": "目标尚未达成",
                    "unmet_criteria": ["结果不满足目标"],
                    "failure_reason": "semantic_mismatch",
                    "evidence": [],
                    "replannable": True,
                    "answer_basis": [],
                }
            ),
            finish_reason="stop",
            usage=usage,
        )
        if attempt_guard is not None and permit is not None:
            await attempt_guard.after_attempt(permit, usage)
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


def _frozen_limits(**overrides: int) -> GraphLimits:
    values: dict[str, int] = {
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
    values.update(overrides)
    return GraphLimits(**values)  # type: ignore[arg-type]


async def test_success_requires_verified_report_and_keeps_run_non_terminal(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="验证通过")
    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    outcome = await _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    ).run(fixture.context())

    assert outcome.status == "stage_completed"
    assert outcome.failure_reason is None
    assert outcome.stage_outcome == "verified"
    assert outcome.final_answer is not None
    answer = json.loads(outcome.final_answer)
    assert answer["verification"]["status"] == "passed"
    assert answer["verification"]["evidence"]
    assert "语义验证" in answer["verification"]["note"]

    assert len(provider.requests) == 1
    steps = await _steps(session_factory, fixture.run_id)
    calls = await _calls(session_factory, fixture.run_id)
    assert [step.status for step in steps] == ["completed"]
    assert [call.status for call in calls] == ["completed"]
    event_types = await _event_types(session_factory, fixture.run_id)
    assert event_types.count("llm_attempt_reserved") == 2
    assert event_types.count("llm_attempt_confirmed") == 2
    assert event_types.count("verification_completed") == 1
    assert "budget_initialized" in event_types
    assert "run_completed" not in event_types and "run_failed" not in event_types
    run_status, task_status, task_answer = await _run_task(
        session_factory, fixture.run_id, fixture.task_id
    )
    assert (run_status, task_status, task_answer) == ("running", "running", None)


async def test_failed_step_replans_advances_version_and_preserves_history(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="重规划")
    provider = FakeProvider(
        [
            _response(_plan_payload([_step_payload("bad", tool_args={"expression": "1/0"})])),
            _response(_plan_payload([_step_payload("fixed")])),
        ]
    )
    outcome = await _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    ).run(fixture.context())

    assert outcome.status == "stage_completed"
    assert outcome.failure_reason is None
    assert outcome.stage_outcome == "verified"
    assert len(provider.requests) == 2

    steps = await _steps(session_factory, fixture.run_id)
    by_version: dict[int, list] = {}
    for step in steps:
        by_version.setdefault(step.plan_version, []).append(step)
    assert set(by_version) == {1, 2}
    assert by_version[1][0].logical_id == "bad"
    assert by_version[1][0].status == "failed"
    assert by_version[2][0].logical_id == "fixed"
    assert by_version[2][0].status == "completed"
    assert len(await _calls(session_factory, fixture.run_id)) == 2

    event_types = await _event_types(session_factory, fixture.run_id)
    assert event_types.count("replan_started") == 1
    assert event_types.count("plan_updated") == 1
    assert event_types.count("verification_completed") == 1
    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
        assert run is not None and run.replan_count == 1


async def test_replan_exhaustion_stops_with_explicit_stage_outcome(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="重规划耗尽")
    provider = FakeProvider(
        [
            _response(_plan_payload([_step_payload("bad1", tool_args={"expression": "1/0"})])),
            _response(_plan_payload([_step_payload("bad2", tool_args={"expression": "1/0"})])),
        ]
    )
    outcome = await _handler(
        graph_settings=graph_settings.model_copy(update={"max_replans": 1}),
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    ).run(fixture.context())

    assert outcome.status == "stage_completed"
    assert outcome.stage_outcome == "replan_exhausted"
    assert outcome.failure_reason is not None
    assert "step_failed" in outcome.failure_reason
    assert outcome.final_answer is None
    assert len(provider.requests) == 2
    assert {step.plan_version for step in await _steps(session_factory, fixture.run_id)} == {1, 2}
    event_types = await _event_types(session_factory, fixture.run_id)
    assert event_types.count("replan_started") == 1
    assert "run_completed" not in event_types and "run_failed" not in event_types


async def test_llm_budget_exhaustion_blocks_semantic_verification(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="LLM 预算")
    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    outcome = await _handler(
        graph_settings=graph_settings.model_copy(update={"max_llm_calls": 1}),
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    ).run(fixture.context())

    assert outcome.stage_outcome == "budget_exhausted"
    assert outcome.final_answer is None
    assert len(provider.requests) == 1
    event_types = await _event_types(session_factory, fixture.run_id)
    assert event_types.count("llm_attempt_reserved") == 1
    assert "verification_completed" not in event_types


async def test_tool_budget_exhaustion_is_not_reported_as_success(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="工具预算")
    provider = FakeProvider(
        [_response(_plan_payload([_step_payload("one"), _step_payload("two")]))]
    )
    outcome = await _handler(
        graph_settings=graph_settings.model_copy(update={"max_tool_calls": 1}),
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    ).run(fixture.context())

    assert outcome.stage_outcome == "budget_exhausted"
    assert outcome.final_answer is None
    calls = await _calls(session_factory, fixture.run_id)
    assert len(calls) == 1
    assert len(provider.requests) == 1


async def test_step_budget_counts_across_plan_versions(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="步骤预算")
    provider = FakeProvider(
        [
            _response(_plan_payload([_step_payload("bad", tool_args={"expression": "1/0"})])),
            _response(_plan_payload([_step_payload("one"), _step_payload("two")])),
        ]
    )
    outcome = await _handler(
        graph_settings=graph_settings.model_copy(update={"max_steps": 2, "max_replans": 1}),
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    ).run(fixture.context())

    assert outcome.stage_outcome == "budget_exhausted"
    assert outcome.final_answer is None
    assert len(provider.requests) == 2
    steps = await _steps(session_factory, fixture.run_id)
    assert any(step.plan_version == 2 and step.status == "completed" for step in steps)
    assert any(step.plan_version == 2 and step.status == "pending" for step in steps)


async def test_global_deadline_prevents_new_model_and_tool_calls(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="全局期限")
    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE execution_runs SET started_at = clock_timestamp() "
                "- interval '10 seconds' WHERE id = :id"
            ),
            {"id": fixture.run_id},
        )
        await session.commit()
    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    outcome = await _handler(
        graph_settings=graph_settings.model_copy(update={"task_timeout_seconds": 1}),
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    ).run(fixture.context())

    assert outcome.stage_outcome == "deadline_exceeded"
    assert outcome.final_answer is None
    assert provider.requests == []
    assert await _steps(session_factory, fixture.run_id) == []
    assert await _calls(session_factory, fixture.run_id) == []
    event_types = await _event_types(session_factory, fixture.run_id)
    assert "budget_initialized" in event_types
    assert "llm_attempt_reserved" not in event_types


async def test_cached_verification_report_avoids_duplicate_llm_call(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
    engine,
) -> None:
    fixture = await _create_run(session_factory, objective="验证缓存")
    first = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    outcome = await _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=first,
    ).run(fixture.context())
    assert outcome.stage_outcome == "verified"

    await _delete_checkpoints(engine, fixture.thread_id)
    second = FakeProvider([])
    resumed = await _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=second,
    ).run(fixture.context())
    assert resumed.stage_outcome == "verified"
    assert second.requests == []
    assert (await _event_types(session_factory, fixture.run_id)).count(
        "verification_completed"
    ) == 1


async def test_invalid_semantic_evidence_blocks_without_extra_verifier_call(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="伪造证据")
    inner = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    provider = _BadEvidenceProvider(inner)
    handler = GraphExecutionHandler(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        provider=provider,
        registry=build_default_registry(),
    )
    outcome = await handler.run(fixture.context())

    assert outcome.stage_outcome == "execution_blocked"
    assert outcome.failure_reason is not None
    assert "invalid_evidence" in outcome.failure_reason
    assert outcome.final_answer is None
    assert len(inner.requests) == 1
    event_types = await _event_types(session_factory, fixture.run_id)
    assert event_types.count("llm_attempt_reserved") == 2
    assert event_types.count("verification_completed") == 0


async def test_final_answer_contains_real_tool_evidence_without_extra_call(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="最终答案证据")
    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    outcome = await _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    ).run(fixture.context())

    assert outcome.final_answer is not None
    answer = json.loads(outcome.final_answer)
    assert answer["tool_results"]
    calls = await _calls(session_factory, fixture.run_id)
    assert answer["tool_results"][0]["tool_call_id"] == str(calls[0].id)
    assert answer["completed_steps"][0]["id"] == "calc"
    assert len(provider.requests) == 1
    assert (await _event_types(session_factory, fixture.run_id)).count("llm_attempt_reserved") == 2


async def test_semantic_failure_with_replannable_flag_enters_replanning(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="语义失败后重规划")
    inner = FakeProvider(
        [
            _response(_plan_payload([_step_payload("calc")])),
            _response(_plan_payload([_step_payload("retry", tool_args={"expression": "2+2"})])),
        ]
    )
    provider = _SemanticFailOnceProvider(inner)
    handler = GraphExecutionHandler(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        provider=provider,
        registry=build_default_registry(),
    )
    outcome = await handler.run(fixture.context())

    assert outcome.stage_outcome == "verified"
    assert outcome.failure_reason is None
    assert provider.verifier_calls == 2
    assert len(inner.requests) == 2
    steps = await _steps(session_factory, fixture.run_id)
    assert {step.plan_version for step in steps} == {1, 2}
    assert any(step.plan_version == 2 and step.status == "completed" for step in steps)
    event_types = await _event_types(session_factory, fixture.run_id)
    assert event_types.count("replan_started") == 1
    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
        assert run is not None and run.replan_count == 1


async def test_persisted_budget_limits_override_changed_settings(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="预算冻结")
    identity = PlanIdentity(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        fence=fixture.fence,
    )
    first = RunBudgetGuard(
        session_factory=session_factory,
        identity=identity,
        limits=_frozen_limits(max_llm_calls=1, max_replans=1, max_steps=2),
    )
    await first.initialize()

    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    handler = _handler(
        graph_settings=graph_settings.model_copy(
            update={"max_llm_calls": 30, "max_replans": 3, "max_steps": 50}
        ),
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )
    outcome = await handler.run(fixture.context())

    assert outcome.stage_outcome == "budget_exhausted"
    assert outcome.final_answer is None
    assert len(provider.requests) == 1
    event_types = await _event_types(session_factory, fixture.run_id)
    assert event_types.count("llm_attempt_reserved") == 1


async def test_lease_loss_during_verification_cache_save_is_not_swallowed(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = await _create_run(session_factory, objective="验证缓存租约丢失")
    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )

    async def _lose_lease(*_args: object, **_kwargs: object) -> None:
        raise LeaseLostError("lease lost while saving verification cache")

    monkeypatch.setattr(handler._verification_store, "save", _lose_lease)

    with pytest.raises(LeaseLostError):
        await handler.run(fixture.context())
    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
    assert run is not None and run.status == "running"


async def test_invalid_replanner_output_stops_without_overwriting_persisted_plan(
    graph_settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """04-D-2 A4: an invalid replan candidate is bounded and cannot overwrite v1."""
    fixture = await _create_run(session_factory, objective="非法重规划有界失败")
    provider = FakeProvider(
        [
            _response(_plan_payload([_step_payload("bad", tool_args={"expression": "1/0"})])),
            # Replanner response: unknown tool -> valid JSON, invalid plan candidate.
            _response(
                _plan_payload([_step_payload("ghost", tool_name="ghost_tool", tool_args={})])
            ),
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
    assert outcome.stage_outcome == "invalid_plan"
    assert outcome.final_answer is None
    assert outcome.failure_reason is not None and "invalid_replan" in outcome.failure_reason
    # Initial plan + exactly one replanner attempt: no unbounded retry loop.
    assert len(provider.requests) == 2

    steps = await _steps(session_factory, fixture.run_id)
    assert {step.plan_version for step in steps} == {1}
    assert [step.logical_id for step in steps] == ["bad"]
    assert steps[0].status == "failed"
    assert all(step.logical_id != "ghost" for step in steps)
    assert len(await _calls(session_factory, fixture.run_id)) == 1

    event_types = await _event_types(session_factory, fixture.run_id)
    assert event_types.count("replan_started") == 1
    assert event_types.count("plan_updated") == 0
    assert event_types.count("run_completed") == 0
    assert event_types.count("run_failed") == 0

    async with session_factory() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
        task = await session.get(Task, fixture.task_id)
        assert run is not None and run.status == "running"
        assert task is not None and task.status == "running"
        assert task.final_answer is None
        assert run.replan_count == 1
