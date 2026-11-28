"""Agent State base contracts: serializable, lease-free and program-budgeted."""

from __future__ import annotations

import json

import pytest
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from pydantic import ValidationError

from app.agent.state import (
    AgentState,
    ExecutionBudget,
    ExecutionIdentity,
    TokenUsage,
    ToolCallSpec,
    ToolResult,
    VerificationResult,
    build_initial_state,
    token_usage_reducer,
)


def _identity() -> ExecutionIdentity:
    return ExecutionIdentity(
        task_id="task-1", run_id="run-1", user_id="user-1", thread_id="thread-1"
    )


def test_initial_state_contains_only_serializable_values() -> None:
    state = build_initial_state(identity=_identity(), objective="分析")
    assert state["status"] == "pending"
    assert state["plan_version"] == 0
    assert state["token_usage"] == {
        "input_tokens": None,
        "output_tokens": None,
        "total_tokens": None,
        "usage_reported": False,
        "extra": {},
        "calls_with_usage": 0,
        "calls_without_usage": 0,
    }
    # Plain JSON and LangGraph's strict-capable msgpack serializer both work.
    json.dumps(state)
    serializer = JsonPlusSerializer()
    encoded = serializer.dumps_typed(state)
    restored = serializer.loads_typed(encoded)
    assert restored["task_id"] == "task-1"
    assert isinstance(restored["token_usage"], dict)


def test_state_contains_no_lease_credentials_or_clients() -> None:
    state = build_initial_state(identity=_identity(), objective="x")
    forbidden = {
        "execution_owner",
        "lease_generation",
        "lease_expires_at",
        "password",
        "jwt_secret_key",
        "session",
        "pool",
        "client",
        "api_key",
    }
    assert forbidden.isdisjoint(state.keys())
    # Identity is explicit and immutable; it does not carry lease ownership.
    assert "owner" not in ExecutionIdentity.model_fields


def test_budget_is_program_managed_and_non_negative() -> None:
    budget = ExecutionBudget(max_steps=10)
    state = build_initial_state(identity=_identity(), objective="x", budget=budget)
    assert state["execution_budget"]["max_steps"] == 10
    assert state["execution_budget"]["max_llm_calls"] == 30
    assert "max_retries" not in state["execution_budget"]
    with pytest.raises(ValidationError):
        ExecutionBudget(max_steps=-1)
    with pytest.raises(ValidationError):
        ExecutionBudget(max_time_seconds=0)
    with pytest.raises(ValidationError):
        ExecutionBudget(risk_level="low")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        ExecutionBudget(max_llm_calls=-1)


def test_token_usage_reducer_accepts_dicts_and_models() -> None:
    first = token_usage_reducer(
        None,
        {
            "input_tokens": 3,
            "output_tokens": 2,
            "total_tokens": 5,
            "usage_reported": True,
            "calls_with_usage": 1,
        },
    )
    second = token_usage_reducer(
        first,
        TokenUsage(
            input_tokens=1,
            output_tokens=1,
            total_tokens=2,
            usage_reported=True,
            calls_with_usage=1,
        ),
    )
    assert second["input_tokens"] == 4
    assert second["output_tokens"] == 3
    assert second["total_tokens"] == 7
    assert second["usage_reported"] is True
    assert second["calls_with_usage"] == 2
    assert second["calls_without_usage"] == 0


def test_unreported_usage_is_explicit_and_never_zero() -> None:
    usage = token_usage_reducer(None, {"usage_reported": False})
    assert usage["usage_reported"] is False
    assert usage["input_tokens"] is None
    assert usage["output_tokens"] is None
    assert usage["total_tokens"] is None

    missing_call = TokenUsage.unreported_call()
    assert missing_call.calls_without_usage == 1
    assert missing_call.input_tokens is None


def test_legal_zero_usage_is_distinct_from_unknown() -> None:
    zero = TokenUsage(
        input_tokens=0,
        output_tokens=0,
        total_tokens=0,
        usage_reported=True,
        calls_with_usage=1,
    )
    assert zero.total_or_none() == 0
    merged = zero.add(
        TokenUsage(
            input_tokens=0,
            output_tokens=0,
            total_tokens=0,
            usage_reported=True,
            calls_with_usage=1,
        )
    )
    assert merged.total_tokens == 0
    assert merged.usage_reported is True
    assert merged.calls_with_usage == 2


def test_partial_unknown_usage_is_distinct_from_full_unknown() -> None:
    partial = TokenUsage(
        input_tokens=3,
        output_tokens=2,
        total_tokens=5,
        usage_reported=True,
        calls_with_usage=1,
    ).add(TokenUsage.unreported_call())
    assert partial.usage_reported is False
    assert partial.calls_with_usage == 1
    assert partial.calls_without_usage == 1
    assert partial.total_tokens is None

    unknown = TokenUsage.unreported_call().add(TokenUsage.unreported_call())
    assert unknown.usage_reported is False
    assert unknown.calls_with_usage == 0
    assert unknown.calls_without_usage == 2


def test_legacy_checkpoint_usage_shape_is_conservatively_migrated() -> None:
    reported = TokenUsage.model_validate(
        {
            "prompt_tokens": 5,
            "completion_tokens": 2,
            "total_tokens": 7,
            "usage_reported": True,
        }
    )
    assert reported.input_tokens == 5
    assert reported.output_tokens == 2
    assert reported.usage_reported is True
    assert reported.calls_with_usage == 1

    legacy_default_zeros = TokenUsage.model_validate(
        {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "usage_reported": True,
        }
    )
    # The old default "0 / reported" cannot be distinguished from missing Usage.
    assert legacy_default_zeros.input_tokens is None
    assert legacy_default_zeros.usage_reported is False
    assert legacy_default_zeros.calls_with_usage == 0


def test_tool_and_verification_contracts() -> None:
    call = ToolCallSpec(
        logical_call_id="call-1",
        tool_name="search",
        arguments={"q": "x"},
        model_tool_call_id="provider-id",
    )
    result = ToolResult(outcome="uncertain", attempt_number=2, error_type="timeout")
    verification = VerificationResult(passed=False, failure_reason="no evidence")
    assert call.logical_call_id == "call-1"
    assert result.outcome == "uncertain" and result.attempt_number == 2
    assert verification.passed is False
    with pytest.raises(ValidationError):
        ToolResult(outcome="bogus", attempt_number=1)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ToolResult(outcome="succeeded", attempt_number=0)


def test_agent_state_type_is_total_false_for_incremental_updates() -> None:
    # AgentState is the shared TypedDict contract used by later nodes.
    keys = set(AgentState.__annotations__)
    assert {
        "task_id",
        "run_id",
        "thread_id",
        "objective",
        "execution_budget",
        "current_step_uuid",
        "validation_errors",
        "stage_outcome",
        "token_usage",
    } <= keys
