"""Serializable Agent State base contracts for Phase 02.

This module intentionally contains no graph, provider, database session,
connection pool or HTTP client. State must survive LangGraph checkpoint
serialization and must never carry execution ownership or secrets.
"""

from __future__ import annotations

from operator import add
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, Field

RunStatus = Literal[
    "pending",
    "running",
    "waiting_approval",
    "completed",
    "failed",
    "cancelled",
]
ToolCallStatus = Literal[
    "pending",
    "running",
    "completed",
    "failed",
    "timeout",
    "uncertain",
]
ToolOutcome = Literal["succeeded", "failed", "uncertain"]


class ExecutionIdentity(BaseModel):
    """Immutable execution coordinates. Lease ownership is deliberately absent."""

    task_id: str
    run_id: str
    user_id: str
    thread_id: str


class ExecutionBudget(BaseModel):
    """Budgets are program-controlled; model output must not set or widen them."""

    max_tokens: int = Field(default=100_000, ge=0)
    max_time_seconds: int = Field(default=1800, ge=1)
    max_retries: int = Field(default=3, ge=0)
    max_replans: int = Field(default=3, ge=0)
    max_steps: int = Field(default=50, ge=0)
    max_llm_calls: int = Field(default=100, ge=0)
    max_tool_calls: int = Field(default=100, ge=0)
    max_tool_calls_per_step: int = Field(default=10, ge=0)


class TokenUsage(BaseModel):
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    usage_reported: bool = True

    def add(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
            total_tokens=self.total_tokens + other.total_tokens,
            usage_reported=self.usage_reported and other.usage_reported,
        )


def token_usage_reducer(
    current: TokenUsage | dict[str, Any] | None,
    update: TokenUsage | dict[str, Any] | None,
) -> dict[str, Any]:
    """Accept dicts from checkpoints and Pydantic objects from nodes.

    The state stores a plain dict so checkpoint serialization never has to
    register a project-specific class with LangGraph's msgpack allowlist.
    """
    current_usage = (
        current if isinstance(current, TokenUsage) else TokenUsage.model_validate(current or {})
    )
    update_usage = (
        update if isinstance(update, TokenUsage) else TokenUsage.model_validate(update or {})
    )
    return current_usage.add(update_usage).model_dump()


class ToolCallSpec(BaseModel):
    """A logical tool call requested by the model; not an audit record."""

    logical_call_id: str = Field(min_length=1, max_length=100)
    tool_name: str = Field(min_length=1, max_length=100)
    arguments: dict[str, Any] = Field(default_factory=dict)
    model_tool_call_id: str | None = Field(default=None, max_length=255)


class ToolResult(BaseModel):
    """Outcome of one physical tool attempt."""

    outcome: ToolOutcome
    attempt_number: int = Field(ge=1)
    data: Any = None
    error_type: str | None = None
    error_message: str | None = None
    execution_time_ms: int | None = Field(default=None, ge=0)


class VerificationResult(BaseModel):
    passed: bool
    details: list[str] = Field(default_factory=list)
    evidence: dict[str, Any] = Field(default_factory=dict)
    failure_reason: str | None = None


class AgentState(TypedDict, total=False):
    """LangGraph state. Only serializable values belong here."""

    task_id: str
    run_id: str
    user_id: str
    thread_id: str

    objective: str
    requirements: list[str]
    acceptance_criteria: list[str]

    plan: dict[str, Any] | None
    pending_steps: list[dict[str, Any]]
    completed_steps: Annotated[list[dict[str, Any]], add]
    current_step_id: str | None
    plan_version: int

    tool_calls: Annotated[list[dict[str, Any]], add]
    tool_results: Annotated[list[dict[str, Any]], add]
    observations: Annotated[list[str], add]

    verification_result: dict[str, Any] | None
    retry_count: int
    replan_count: int
    step_count: int
    llm_call_count: int
    failure_reason: str | None

    approval_request: dict[str, Any] | None
    token_usage: Annotated[dict[str, Any], token_usage_reducer]
    execution_budget: dict[str, Any]
    final_answer: str | None
    status: RunStatus
    next_action: str | None


def build_initial_state(
    *,
    identity: ExecutionIdentity,
    objective: str,
    budget: ExecutionBudget | None = None,
) -> AgentState:
    """Build the deterministic initial state; no lease or secret is included."""
    effective_budget = budget or ExecutionBudget()
    return AgentState(
        task_id=identity.task_id,
        run_id=identity.run_id,
        user_id=identity.user_id,
        thread_id=identity.thread_id,
        objective=objective,
        requirements=[],
        acceptance_criteria=[],
        plan=None,
        pending_steps=[],
        completed_steps=[],
        current_step_id=None,
        plan_version=0,
        tool_calls=[],
        tool_results=[],
        observations=[],
        verification_result=None,
        retry_count=0,
        replan_count=0,
        step_count=0,
        llm_call_count=0,
        failure_reason=None,
        approval_request=None,
        token_usage=TokenUsage().model_dump(),
        execution_budget=effective_budget.model_dump(),
        final_answer=None,
        status="pending",
        next_action=None,
    )
