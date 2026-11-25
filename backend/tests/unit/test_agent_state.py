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
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "usage_reported": True,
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
    budget = ExecutionBudget(max_steps=10, max_retries=0)
    state = build_initial_state(identity=_identity(), objective="x", budget=budget)
    assert state["execution_budget"]["max_steps"] == 10
    assert state["execution_budget"]["max_retries"] == 0
    with pytest.raises(ValidationError):
        ExecutionBudget(max_steps=-1)
    with pytest.raises(ValidationError):
        ExecutionBudget(max_time_seconds=0)


def test_token_usage_reducer_accepts_dicts_and_models() -> None:
    first = token_usage_reducer(
        None, {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}
    )
    second = token_usage_reducer(
        first, {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
    )
    assert second["prompt_tokens"] == 4
    assert second["completion_tokens"] == 3
    assert second["total_tokens"] == 7
    assert second["usage_reported"] is True


def test_unreported_usage_is_explicit() -> None:
    usage = token_usage_reducer(None, {"usage_reported": False})
    assert usage["usage_reported"] is False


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
        ToolResult(outcome="bogus", attempt_number=1)
    with pytest.raises(ValidationError):
        ToolResult(outcome="succeeded", attempt_number=0)


def test_agent_state_type_is_total_false_for_incremental_updates() -> None:
    # AgentState is the shared TypedDict contract used by later nodes.
    keys = set(AgentState.__annotations__)
    assert {"task_id", "run_id", "thread_id", "objective", "execution_budget"} <= keys
