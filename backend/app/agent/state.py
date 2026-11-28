"""Serializable Agent State base contracts for Phase 02.

This module intentionally contains no graph, provider, database session,
connection pool or HTTP client. State must survive LangGraph checkpoint
serialization and must never carry execution ownership or secrets.

Batch 03-B calibrates the token accounting contract: a missing platform Usage is
never written as zero. ``calls_with_usage``/``calls_without_usage`` distinguish
"no model call yet", "Usage missing", "partly missing" and a legitimate zero.
"""

from __future__ import annotations

from operator import add
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.agent.stage import StageOutcome
from app.providers.schemas import TokenUsage as ProviderTokenUsage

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
# StageOutcome is defined in app.agent.stage and re-exported for existing imports.


class ExecutionIdentity(BaseModel):
    """Immutable execution coordinates. Lease ownership is deliberately absent."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    task_id: str
    run_id: str
    user_id: str
    thread_id: str


class ExecutionBudget(BaseModel):
    """Budgets are program-controlled; model output must not set or widen them.

    ``max_retries`` is intentionally absent (Batch 03 D06): provider retries,
    tool attempts and replans are tracked by their own mechanisms.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_tokens: int = Field(default=100_000, ge=0)
    max_time_seconds: int = Field(default=1800, ge=1)
    max_replans: int = Field(default=3, ge=0)
    max_steps: int = Field(default=50, ge=0)
    # D01: 30 real Provider requests per run, including retry attempts.
    max_llm_calls: int = Field(default=30, ge=0)
    max_tool_calls: int = Field(default=100, ge=0)
    max_tool_calls_per_step: int = Field(default=10, ge=0)


class TokenUsage(BaseModel):
    """Aggregated model Usage with explicit unknown/missing semantics.

    - no call yet: all counters ``None``, both call counters ``0``;
    - real Usage: counters reported, ``usage_reported=True``;
    - Usage missing: counters ``None``, ``calls_without_usage > 0``;
    - partly unknown: both call counters ``> 0`` and ``usage_reported=False``;
    - a legitimate zero: counters ``0`` with ``usage_reported=True``.

    Counters are only summed when both sides know that counter; a missing value
    is never coerced to zero. This mirrors Batch 02's verified accounting.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    usage_reported: bool = False
    extra: dict[str, int] = Field(default_factory=dict)
    calls_with_usage: int = Field(default=0, ge=0)
    calls_without_usage: int = Field(default=0, ge=0)

    @model_validator(mode="before")
    @classmethod
    def _accept_legacy_shape(cls, data: Any) -> Any:
        """Accept the pre-03-B checkpoint shape without inventing a real zero."""
        if not isinstance(data, dict):
            return data
        values = dict(data)
        if "input_tokens" not in values and "prompt_tokens" in values:
            values["input_tokens"] = values.pop("prompt_tokens")
        if "output_tokens" not in values and "completion_tokens" in values:
            values["output_tokens"] = values.pop("completion_tokens")

        has_call_markers = "calls_with_usage" in values or "calls_without_usage" in values
        if has_call_markers:
            return values

        reported = bool(values.get("usage_reported", False))
        counters = (
            values.get("input_tokens"),
            values.get("output_tokens"),
            values.get("total_tokens"),
        )
        if reported and any(value is not None and value > 0 for value in counters):
            values["calls_with_usage"] = 1
            values["usage_reported"] = True
        else:
            # The legacy default was "reported=True, all zeros". That cannot be
            # distinguished from a missing Usage, so it is conservatively unknown.
            values["input_tokens"] = None
            values["output_tokens"] = None
            values["total_tokens"] = None
            values["usage_reported"] = False
            values["calls_with_usage"] = 0
            values["calls_without_usage"] = 0
        return values

    @model_validator(mode="after")
    def _validate_counters(self) -> TokenUsage:
        if any(value < 0 for value in self.extra.values()):
            raise ValueError("Token 附加计数不得为负数")
        if self.usage_reported:
            if self.calls_with_usage < 1:
                raise ValueError("已上报 Usage 必须至少记录一次带 Usage 的调用")
            if self.calls_without_usage != 0:
                raise ValueError("完全上报的 Usage 不得包含缺失 Usage 的调用")
            if all(
                value is None
                for value in (self.input_tokens, self.output_tokens, self.total_tokens)
            ):
                raise ValueError("已上报 Usage 至少需要一个 Token 计数")
        return self

    def is_empty(self) -> bool:
        return (
            self.calls_with_usage == 0
            and self.calls_without_usage == 0
            and self.input_tokens is None
            and self.output_tokens is None
            and self.total_tokens is None
            and not self.extra
        )

    def add(self, other: TokenUsage) -> TokenUsage:
        if other.is_empty():
            return self
        if self.is_empty():
            return other

        def _sum(left: int | None, right: int | None) -> int | None:
            if left is None or right is None:
                return None
            return left + right

        merged_extra: dict[str, int] = dict(self.extra)
        for key, value in other.extra.items():
            merged_extra[key] = merged_extra.get(key, 0) + value

        calls_with_usage = self.calls_with_usage + other.calls_with_usage
        calls_without_usage = self.calls_without_usage + other.calls_without_usage
        input_tokens = _sum(self.input_tokens, other.input_tokens)
        output_tokens = _sum(self.output_tokens, other.output_tokens)
        total_tokens = _sum(self.total_tokens, other.total_tokens)
        usage_reported = (
            calls_with_usage > 0
            and calls_without_usage == 0
            and not (input_tokens is None and output_tokens is None and total_tokens is None)
        )
        return TokenUsage(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            usage_reported=usage_reported,
            extra=merged_extra,
            calls_with_usage=calls_with_usage,
            calls_without_usage=calls_without_usage,
        )

    def total_or_none(self) -> int | None:
        """Only derive a total when it is genuinely known; never pad with zero."""
        if self.total_tokens is not None:
            return self.total_tokens
        if self.input_tokens is not None and self.output_tokens is not None:
            return self.input_tokens + self.output_tokens
        return None

    @classmethod
    def from_provider(cls, usage: ProviderTokenUsage) -> TokenUsage:
        if not usage.usage_reported:
            return cls(usage_reported=False, calls_without_usage=1)
        return cls(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            total_tokens=usage.total_tokens,
            usage_reported=True,
            extra=dict(usage.extra),
            calls_with_usage=1,
        )

    @classmethod
    def unreported_call(cls) -> TokenUsage:
        return cls(usage_reported=False, calls_without_usage=1)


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
    return current_usage.add(update_usage).model_dump(mode="json")


class ToolCallSpec(BaseModel):
    """A logical tool call summary; not an audit record."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    logical_call_id: str = Field(min_length=1, max_length=100)
    tool_name: str = Field(min_length=1, max_length=100)
    arguments: dict[str, Any] = Field(default_factory=dict)
    model_tool_call_id: str | None = Field(default=None, max_length=255)


class ToolResult(BaseModel):
    """Outcome of one physical tool attempt."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    outcome: ToolOutcome
    attempt_number: int = Field(ge=1)
    data: Any = None
    error_type: str | None = None
    error_message: str | None = None
    execution_time_ms: int | None = Field(default=None, ge=0)


class VerificationResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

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
    current_step_uuid: str | None
    plan_version: int
    validation_errors: list[dict[str, Any]]
    # "replanner" 只允许由 replanning 节点设置；用于选择受版本约束的持久化路径。
    plan_origin: Literal["planner", "replanner"] | None

    tool_calls: Annotated[list[dict[str, Any]], add]
    tool_results: Annotated[list[dict[str, Any]], add]
    observations: Annotated[list[str], add]
    current_logical_call_id: str | None
    current_tool_call_id: str | None
    tool_response: dict[str, Any] | None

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
    stage_outcome: StageOutcome | None
    next_action: str | None


def build_initial_state(
    *,
    identity: ExecutionIdentity,
    objective: str,
    budget: ExecutionBudget | None = None,
    requirements: list[str] | None = None,
    acceptance_criteria: list[str] | None = None,
) -> AgentState:
    """Build the deterministic initial state; no lease or secret is included."""
    effective_budget = budget or ExecutionBudget()
    return AgentState(
        task_id=identity.task_id,
        run_id=identity.run_id,
        user_id=identity.user_id,
        thread_id=identity.thread_id,
        objective=objective,
        requirements=list(requirements or []),
        acceptance_criteria=list(acceptance_criteria or []),
        plan=None,
        pending_steps=[],
        completed_steps=[],
        current_step_id=None,
        current_step_uuid=None,
        plan_version=0,
        validation_errors=[],
        plan_origin=None,
        tool_calls=[],
        tool_results=[],
        observations=[],
        current_logical_call_id=None,
        current_tool_call_id=None,
        tool_response=None,
        verification_result=None,
        retry_count=0,
        replan_count=0,
        step_count=0,
        llm_call_count=0,
        failure_reason=None,
        approval_request=None,
        token_usage=TokenUsage().model_dump(mode="json"),
        execution_budget=effective_budget.model_dump(mode="json"),
        final_answer=None,
        status="pending",
        stage_outcome=None,
        next_action=None,
    )
