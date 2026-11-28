"""Deterministic verification facts, plan versions and evidence integrity (03-C)."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from app.agent.plan import ExecutionPlan
from app.agent.plan_store import PlanIdentity, PlanStore
from app.agent.verification import (
    DeterministicVerifier,
    EvidenceRef,
    VerificationReport,
    VerificationStore,
    verification_fingerprint,
)
from app.core.exceptions import InvalidStateError
from app.models.task_event import TaskEvent
from app.models.tool_call import ToolCall as ToolCallModel
from app.models.tool_result import ToolResult as ToolResultModel
from app.services.tool_execution import (
    PlannedToolCall,
    ToolExecutionContext,
    ToolExecutionService,
)
from app.tools.registry import build_default_registry
from tests.integration.test_agent_graph_db import _create_run


def _identity(fixture) -> PlanIdentity:
    return PlanIdentity(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        fence=fixture.fence,
    )


def _plan(*steps: dict[str, object], acceptance: list[str] | None = None) -> ExecutionPlan:
    return ExecutionPlan.model_validate(
        {
            "steps": list(steps),
            "acceptance_criteria": acceptance or ["返回计算结果"],
        }
    )


def _step(
    step_id: str = "calc",
    *,
    tool_name: str | None = "calculator",
    expression: str = "1+1",
    depends_on: list[str] | None = None,
) -> dict[str, object]:
    return {
        "id": step_id,
        "name": f"步骤 {step_id}",
        "description": "执行步骤",
        "tool_name": tool_name,
        "tool_args": {} if tool_name is None else {"expression": expression},
        "depends_on": depends_on or [],
        "completion_criteria": ["完成"],
    }


async def _execute_step(
    sessions,
    fixture,
    step,
    *,
    expression: str = "1+1",
):
    service = ToolExecutionService(session_factory=sessions, registry=build_default_registry())
    context = ToolExecutionContext(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        step_logical_id=step.logical_id,
        step_id=step.id,
        plan_version=step.plan_version,
    )
    prepared = await service.prepare_call(
        PlannedToolCall(
            logical_call_id=f"ptc-{fixture.run_id}-{step.plan_version}-{step.logical_id}",
            tool_name=step.tool_name or "calculator",
            arguments={"expression": expression},
        ),
        context=context,
        fence=fixture.fence,
    )
    return await service.execute_prepared(prepared, context=context, fence=fixture.fence)


async def _complete_step(sessions, identity, step, response) -> None:
    await PlanStore(sessions).mark_step_completed(
        identity,
        step.id,
        output_data={
            "tool_call_id": str(response.tool_call_id),
            "tool_name": response.tool_name,
            "outcome": response.outcome,
            "attempt_number": response.attempt_number,
            "data": response.data,
        },
    )


async def _fail_step(sessions, identity, step, response) -> None:
    await PlanStore(sessions).mark_step_failed(
        identity,
        step.id,
        error_message=response.error_message or response.error_type or "failed",
        output_data={
            "tool_call_id": str(response.tool_call_id),
            "tool_name": response.tool_name,
            "outcome": response.outcome,
            "attempt_number": response.attempt_number,
            "data": response.data,
        },
    )


def _check(result, code: str):
    return next(check for check in result.checks if check.code == code)


async def test_completed_tool_evidence_passes_all_deterministic_checks(
    session_factory,
) -> None:
    fixture = await _create_run(session_factory, objective="verification pass")
    identity = _identity(fixture)
    store = PlanStore(session_factory)
    await store.persist_plan(identity, _plan(_step()), plan_version=1)
    selection = await store.claim_next_step(identity, plan_version=1)
    assert selection.step is not None
    response = await _execute_step(session_factory, fixture, selection.step)
    assert response.outcome == "succeeded"
    await _complete_step(session_factory, identity, selection.step, response)

    result = await DeterministicVerifier(session_factory).verify(identity)
    assert result.data_passed is True
    assert result.status == "passed"
    assert result.facts.plan_version == 1
    assert all(check.passed for check in result.checks)
    assert (
        result.catalog.validate(
            [EvidenceRef(kind="step", id=str(selection.step.id))],
            require_success=True,
        )
        == []
    )
    prompt = result.catalog.to_prompt()
    assert prompt["current_steps"][0]["id"] == str(selection.step.id)
    assert str(response.tool_call_id) in prompt["evidence_catalog"]["tool_call_ids"]


async def test_running_step_is_incomplete_not_success(session_factory) -> None:
    fixture = await _create_run(session_factory, objective="verification incomplete")
    identity = _identity(fixture)
    store = PlanStore(session_factory)
    await store.persist_plan(identity, _plan(_step()), plan_version=1)
    await store.claim_next_step(identity, plan_version=1)

    result = await DeterministicVerifier(session_factory).verify(identity)
    assert result.data_passed is False
    assert result.status == "incomplete"
    assert result.replannable is False
    assert _check(result, "all_steps_terminal").passed is False


async def test_failed_step_is_replannable_with_real_reason(session_factory) -> None:
    fixture = await _create_run(session_factory, objective="verification failed")
    identity = _identity(fixture)
    store = PlanStore(session_factory)
    await store.persist_plan(identity, _plan(_step(expression="1/0")), plan_version=1)
    selection = await store.claim_next_step(identity, plan_version=1)
    assert selection.step is not None
    response = await _execute_step(session_factory, fixture, selection.step, expression="1/0")
    assert response.outcome != "succeeded"
    await _fail_step(session_factory, identity, selection.step, response)

    result = await DeterministicVerifier(session_factory).verify(identity)
    assert result.status == "target_not_achieved"
    assert result.replannable is True
    assert result.failure_reason is not None
    assert result.failure_reason.startswith("step_failed:calc")
    assert _check(result, "no_failed_or_skipped_steps").passed is False


async def test_completed_tool_step_without_call_evidence_is_inconsistent(
    session_factory,
) -> None:
    fixture = await _create_run(session_factory, objective="missing evidence")
    identity = _identity(fixture)
    store = PlanStore(session_factory)
    await store.persist_plan(identity, _plan(_step()), plan_version=1)
    selection = await store.claim_next_step(identity, plan_version=1)
    assert selection.step is not None
    await store.mark_step_completed(identity, selection.step.id, output_data={"type": "reasoning"})

    result = await DeterministicVerifier(session_factory).verify(identity)
    assert result.status == "inconsistent_data"
    assert result.replannable is False
    assert _check(result, "tool_evidence_complete").passed is False


async def test_unresolved_tool_call_blocks_target_claimed_success(
    session_factory,
) -> None:
    fixture = await _create_run(session_factory, objective="unresolved call")
    identity = _identity(fixture)
    store = PlanStore(session_factory)
    await store.persist_plan(identity, _plan(_step()), plan_version=1)
    selection = await store.claim_next_step(identity, plan_version=1)
    assert selection.step is not None
    response = await _execute_step(session_factory, fixture, selection.step)
    await _complete_step(session_factory, identity, selection.step, response)

    async with session_factory() as session:
        session.add(
            ToolCallModel(
                run_id=fixture.run_id,
                step_id=selection.step.id,
                logical_call_id="pending-extra",
                tool_name="calculator",
                request_hash="a" * 64,
                input_params={"expression": "2+2"},
                status="pending",
                timeout_seconds=60,
                risk_level="low",
                max_retries=0,
            )
        )
        await session.commit()

    result = await DeterministicVerifier(session_factory).verify(identity)
    assert result.status == "blocked"
    assert result.replannable is False
    assert _check(result, "no_unresolved_tool_calls").passed is False


async def test_dependency_check_uses_database_step_statuses(session_factory) -> None:
    fixture = await _create_run(session_factory, objective="dependency")
    identity = _identity(fixture)
    store = PlanStore(session_factory)
    await store.persist_plan(
        identity,
        _plan(_step("one"), _step("two", depends_on=["one"])),
        plan_version=1,
    )
    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE execution_steps SET status = 'completed' "
                "WHERE run_id = :run_id AND logical_id = 'two'"
            ),
            {"run_id": fixture.run_id},
        )
        await session.commit()

    result = await DeterministicVerifier(session_factory).verify(identity)
    assert _check(result, "dependencies_satisfied").passed is False


async def test_latest_plan_version_is_the_only_verified_plan(session_factory) -> None:
    fixture = await _create_run(session_factory, objective="plan version")
    identity = _identity(fixture)
    store = PlanStore(session_factory)
    await store.persist_plan(identity, _plan(_step("old")), plan_version=1)
    await store.persist_replan(
        identity,
        _plan(_step("new")),
        plan_version=2,
        previous_version=1,
    )
    selection = await store.claim_next_step(identity, plan_version=2)
    assert selection.step is not None and selection.step.logical_id == "new"
    response = await _execute_step(session_factory, fixture, selection.step)
    await _complete_step(session_factory, identity, selection.step, response)

    result = await DeterministicVerifier(session_factory).verify(identity)
    assert result.data_passed is True
    assert result.facts.plan_version == 2
    assert [step.logical_id for step in result.facts.steps] == ["new"]
    assert result.facts.historical_completed_steps == ()


async def test_verifier_never_mixes_evidence_from_another_run(session_factory) -> None:
    first = await _create_run(session_factory, objective="run one")
    second = await _create_run(session_factory, objective="run two")
    store = PlanStore(session_factory)
    await store.persist_plan(_identity(first), _plan(_step()), plan_version=1)
    selection = await store.claim_next_step(_identity(first), plan_version=1)
    assert selection.step is not None
    response = await _execute_step(session_factory, first, selection.step)
    await _complete_step(session_factory, _identity(first), selection.step, response)

    await store.persist_plan(_identity(second), _plan(_step("calc")), plan_version=1)
    result = await DeterministicVerifier(session_factory).verify(_identity(second))
    assert result.data_passed is False
    assert result.catalog.to_prompt()["tool_results"] == []
    assert str(response.tool_call_id) not in json.dumps(result.catalog.to_prompt())


async def test_persist_replan_skips_pending_but_preserves_history(session_factory) -> None:
    fixture = await _create_run(session_factory, objective="replan persistence")
    identity = _identity(fixture)
    store = PlanStore(session_factory)
    await store.persist_plan(
        identity,
        _plan(
            _step("done"),
            _step("bad", expression="1/0"),
            _step("pending"),
        ),
        plan_version=1,
    )
    done = await store.claim_next_step(identity, plan_version=1)
    assert done.step is not None
    response = await _execute_step(session_factory, fixture, done.step)
    await _complete_step(session_factory, identity, done.step, response)
    bad = await store.claim_next_step(identity, plan_version=1)
    assert bad.step is not None
    failed = await _execute_step(session_factory, fixture, bad.step, expression="1/0")
    await _fail_step(session_factory, identity, bad.step, failed)

    new_steps = await store.persist_replan(
        identity,
        _plan(_step("recovered")),
        plan_version=2,
        previous_version=1,
    )
    assert [step.logical_id for step in new_steps] == ["recovered"]
    old = await store.load_steps(identity, plan_version=1)
    by_id = {step.logical_id: step for step in old}
    assert by_id["done"].status == "completed"
    assert by_id["bad"].status == "failed"
    assert by_id["pending"].status == "skipped"
    assert by_id["pending"].error_message == "superseded_by_replan"

    async with session_factory() as session:
        events = list(
            (
                await session.execute(
                    select(TaskEvent).where(
                        TaskEvent.run_id == fixture.run_id,
                        TaskEvent.event_type.in_(("step_skipped", "plan_updated")),
                    )
                )
            )
            .scalars()
            .all()
        )
    assert {event.event_type for event in events} == {"step_skipped", "plan_updated"}
    assert any(event.event_data.get("reason") == "superseded_by_replan" for event in events)


async def test_replan_rejects_running_old_step_and_version_jumps(session_factory) -> None:
    fixture = await _create_run(session_factory, objective="replan conflicts")
    identity = _identity(fixture)
    store = PlanStore(session_factory)
    await store.persist_plan(identity, _plan(_step("running")), plan_version=1)
    await store.claim_next_step(identity, plan_version=1)
    with pytest.raises(InvalidStateError, match="running"):
        await store.persist_replan(
            identity, _plan(_step("new")), plan_version=2, previous_version=1
        )

    with pytest.raises(ValueError, match="previous_version"):
        await store.persist_replan(
            identity, _plan(_step("new")), plan_version=3, previous_version=1
        )


async def test_verification_report_cache_roundtrip_and_invalid_payload(
    session_factory,
) -> None:
    fixture = await _create_run(session_factory, objective="report cache")
    identity = _identity(fixture)
    store = PlanStore(session_factory)
    await store.persist_plan(identity, _plan(_step()), plan_version=1)
    step = (await store.claim_next_step(identity, plan_version=1)).step
    assert step is not None
    response = await _execute_step(session_factory, fixture, step)
    await _complete_step(session_factory, identity, step, response)
    deterministic = await DeterministicVerifier(session_factory).verify(identity)
    assert deterministic.data_passed is True
    report = VerificationReport(
        status="passed",
        passed=True,
        summary="deterministic and semantic checks passed",
        evidence=[EvidenceRef(kind="step", id=str(step.id))],
        checks=list(deterministic.checks),
        semantic_checked=True,
    )
    cache = VerificationStore(session_factory)
    fingerprint = verification_fingerprint(deterministic.facts)
    await cache.save(identity, plan_version=1, report=report, fingerprint=fingerprint)
    loaded = await cache.load(identity, plan_version=1, fingerprint=fingerprint)
    assert loaded == report
    # The same IDs with different verification inputs must not reuse the report.
    assert await cache.load(identity, plan_version=1, fingerprint="0" * 64) is None
    # Legacy/tests may still load without an expected fingerprint.
    assert await cache.load(identity, plan_version=1) == report

    async with session_factory() as session:
        event = (
            await session.execute(
                select(TaskEvent).where(
                    TaskEvent.run_id == fixture.run_id,
                    TaskEvent.event_type == "verification_completed",
                )
            )
        ).scalar_one()
        event.event_data = {"plan_version": 1, "report": {"status": "passed"}}
        await session.commit()
    assert await cache.load(identity, plan_version=1) is None


async def test_tool_evidence_is_not_truncated_by_page_limits(session_factory) -> None:
    """A late successful attempt must be visible even after many earlier calls."""
    fixture = await _create_run(session_factory, objective="large evidence set")
    identity = _identity(fixture)
    store = PlanStore(session_factory)
    await store.persist_plan(identity, _plan(_step()), plan_version=1)
    selection = await store.claim_next_step(identity, plan_version=1)
    assert selection.step is not None
    step = selection.step

    base = datetime(2026, 1, 1, tzinfo=UTC)
    success_call_id = uuid.uuid4()
    async with session_factory() as session:
        for index in range(205):
            call_id = uuid.uuid4()
            session.add(
                ToolCallModel(
                    id=call_id,
                    run_id=fixture.run_id,
                    step_id=step.id,
                    logical_call_id=f"bulk-{index}",
                    tool_name="calculator",
                    request_hash="a" * 64,
                    input_params={"expression": f"{index}+1"},
                    status="failed",
                    timeout_seconds=60,
                    risk_level="low",
                    max_retries=0,
                    created_at=base + timedelta(seconds=index),
                )
            )
            session.add(
                ToolResultModel(
                    tool_call_id=call_id,
                    attempt_number=1,
                    outcome="failed",
                    error_type="bulk_failure",
                    error_message="bulk failure",
                    created_at=base + timedelta(seconds=index),
                )
            )
        session.add(
            ToolCallModel(
                id=success_call_id,
                run_id=fixture.run_id,
                step_id=step.id,
                logical_call_id="bulk-success",
                tool_name="calculator",
                request_hash="b" * 64,
                input_params={"expression": "1+1"},
                status="completed",
                timeout_seconds=60,
                risk_level="low",
                max_retries=0,
                created_at=base + timedelta(seconds=300),
            )
        )
        await session.flush()
        session.add(
            ToolResultModel(
                tool_call_id=success_call_id,
                attempt_number=1,
                outcome="succeeded",
                output_data={"value": 2},
                created_at=base + timedelta(seconds=300),
            )
        )
        await session.commit()

    await store.mark_step_completed(
        identity,
        step.id,
        output_data={
            "tool_call_id": str(success_call_id),
            "tool_name": "calculator",
            "outcome": "succeeded",
            "attempt_number": 1,
            "data": {"value": 2},
        },
    )

    result = await DeterministicVerifier(session_factory).verify(identity)
    assert result.data_passed is True
    assert _check(result, "tool_evidence_complete").passed is True


async def test_unresolved_call_on_historical_evidence_step_blocks_success(
    session_factory,
) -> None:
    fixture = await _create_run(session_factory, objective="historical unresolved call")
    identity = _identity(fixture)
    store = PlanStore(session_factory)
    await store.persist_plan(identity, _plan(_step("old")), plan_version=1)
    old = await store.claim_next_step(identity, plan_version=1)
    assert old.step is not None
    old_response = await _execute_step(session_factory, fixture, old.step)
    await _complete_step(session_factory, identity, old.step, old_response)

    await store.persist_replan(
        identity,
        _plan(_step("new")),
        plan_version=2,
        previous_version=1,
    )
    new = await store.claim_next_step(identity, plan_version=2)
    assert new.step is not None
    new_response = await _execute_step(session_factory, fixture, new.step)
    await _complete_step(session_factory, identity, new.step, new_response)

    async with session_factory() as session:
        session.add(
            ToolCallModel(
                run_id=fixture.run_id,
                step_id=old.step.id,
                logical_call_id="historical-pending",
                tool_name="calculator",
                request_hash="c" * 64,
                input_params={"expression": "3+3"},
                status="pending",
                timeout_seconds=60,
                risk_level="low",
                max_retries=0,
            )
        )
        await session.commit()

    result = await DeterministicVerifier(session_factory).verify(identity)
    assert result.status == "blocked"
    assert result.data_passed is False
    assert _check(result, "no_unresolved_tool_calls").passed is False
