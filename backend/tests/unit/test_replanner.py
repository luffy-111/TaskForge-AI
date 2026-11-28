"""Structured Replanner: untrusted candidate plan, server owns version/validation."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import pytest

from app.agent.plan import ExecutionPlan, PlanStep, PlanValidationError, PlanValidator
from app.agent.replanner import REPLANNER_MARKER, Replanner, ReplannerError
from app.agent.verification import (
    StepEvidence,
    ToolCallEvidence,
    ToolResultEvidence,
    VerificationFacts,
    VerificationReport,
)
from app.providers.base import BaseProvider
from app.providers.exceptions import ProviderUnavailableError
from app.providers.fake import FakeProvider
from app.providers.schemas import (
    LLMRequest,
    LLMResponse,
    ModelCapabilities,
    TokenUsage,
    ToolCall,
)
from app.tools.registry import build_default_registry


def _plan_payload(*, tool_name: str = "calculator") -> dict[str, Any]:
    return {
        "steps": [
            {
                "id": "calc2",
                "name": "重新计算",
                "description": "换一种表达式计算",
                "tool_name": tool_name,
                "tool_args": {"expression": "2+2"},
                "depends_on": [],
                "completion_criteria": ["得到数值结果"],
            }
        ],
        "acceptance_criteria": ["返回计算结果"],
    }


def _response(payload: dict[str, Any] | str) -> LLMResponse:
    content = payload if isinstance(payload, str) else json.dumps(payload)
    return LLMResponse(
        model="fake-model",
        content=content,
        finish_reason="stop",
        usage=TokenUsage(input_tokens=4, output_tokens=2, total_tokens=6),
    )


def _context() -> dict[str, Any]:
    step_id = uuid.uuid4()
    call_id = uuid.uuid4()
    result_id = uuid.uuid4()
    step = StepEvidence(
        id=step_id,
        plan_version=1,
        logical_id="bad",
        name="失败步骤",
        description="失败的步骤",
        status="failed",
        tool_name="calculator",
        completion_criteria=("成功",),
        depends_on=(),
        depends_on_logical=(),
        output_data=None,
        error_message="division by zero",
    )
    facts = VerificationFacts(
        plan_version=1,
        objective="计算 4",
        acceptance_criteria=("返回计算结果",),
        steps=(step,),
        historical_completed_steps=(),
        calls=(
            ToolCallEvidence(
                id=call_id,
                step_id=step_id,
                logical_call_id="bad-1",
                tool_name="calculator",
                status="failed",
            ),
        ),
        results=(
            ToolResultEvidence(
                id=result_id,
                tool_call_id=call_id,
                attempt_number=1,
                outcome="failed",
                data=None,
                error_type="calculation_error",
                error_message="division by zero",
            ),
        ),
    )
    report = VerificationReport(
        status="target_not_achieved",
        passed=False,
        summary="step_failed:bad",
        failure_reason="step_failed:bad",
        replannable=True,
    )
    plan = ExecutionPlan(
        steps=[
            PlanStep(
                id="bad",
                name="失败步骤",
                description="失败的步骤",
                tool_name="calculator",
                tool_args={"expression": "1/0"},
                completion_criteria=["成功"],
            )
        ],
        acceptance_criteria=["返回计算结果"],
    )
    return {
        "facts": facts,
        "report": report,
        "plan": plan,
    }


def _kwargs(context: dict[str, Any]) -> dict[str, Any]:
    return {
        "objective": "计算 4",
        "acceptance_criteria": ["返回计算结果"],
        "current_plan": context["plan"],
        "facts": context["facts"],
        "report": context["report"],
        "registry": build_default_registry(),
        "max_steps": 50,
        "remaining_llm_calls": 27,
        "remaining_time_seconds": 900.0,
    }


async def test_replanner_returns_candidate_without_control_fields() -> None:
    context = _context()
    provider = FakeProvider([_response(_plan_payload())])
    result = await Replanner(provider).replan(**_kwargs(context))

    assert result.plan.steps[0].id == "calc2"
    assert result.usage.total_tokens == 6
    request = provider.requests[0]
    assert REPLANNER_MARKER in (request.messages[0].content or "")
    assert request.tools == []
    payload = json.loads(
        (request.messages[1].content or "")[(request.messages[1].content or "").index("{") :]
    )
    assert payload["objective"] == "计算 4"
    assert payload["remaining_budget"] == {"llm_calls": 27, "time_seconds": 900}
    assert payload["completed_steps"] == []
    assert payload["current_plan"]["steps"][0]["id"] == "bad"
    assert any(tool["name"] == "calculator" for tool in payload["available_tools"])


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("not json", "invalid_replan_json"),
        ("[]", "replan_not_object"),
        (json.dumps({"steps": []}), "invalid_replan_schema"),
        (
            json.dumps({**_plan_payload(), "plan_version": 2}),
            "invalid_replan_schema",
        ),
        (
            json.dumps(
                {
                    **_plan_payload(),
                    "steps": [{**_plan_payload()["steps"][0], "risk_level": "low"}],
                }
            ),
            "invalid_replan_schema",
        ),
        ("", "empty_replan_response"),
    ],
)
async def test_untrusted_candidate_plan_is_strictly_rejected(content: str, message: str) -> None:
    context = _context()
    with pytest.raises(ReplannerError, match=message):
        await Replanner(FakeProvider([_response(content)])).replan(**_kwargs(context))


async def test_replanner_plan_version_is_overwritten_by_server_schema() -> None:
    # ExecutionPlan 没有 plan_version 字段；模型无法控制版本推进。
    context = _context()
    result = await Replanner(FakeProvider([_response(_plan_payload())])).replan(**_kwargs(context))
    assert not hasattr(result.plan, "plan_version")


async def test_replanner_output_with_unknown_tool_needs_validator() -> None:
    context = _context()
    result = await Replanner(
        FakeProvider([_response(_plan_payload(tool_name="ghost_tool"))])
    ).replan(**_kwargs(context))
    with pytest.raises(PlanValidationError) as exc:
        PlanValidator(build_default_registry()).validate(result.plan)
    assert "unknown_tool" in {issue.code for issue in exc.value.issues}


async def test_replanner_rejects_native_tool_calls() -> None:
    context = _context()
    response = LLMResponse(
        model="fake-model",
        content=None,
        tool_calls=[ToolCall(id="c1", name="calculator", arguments={})],
        finish_reason="tool_calls",
        usage=TokenUsage.unreported(),
    )
    with pytest.raises(ReplannerError, match="unexpected_tool_calls"):
        await Replanner(FakeProvider([response])).replan(**_kwargs(context))


async def test_replanner_provider_error_is_bounded() -> None:
    context = _context()
    provider = FakeProvider([ProviderUnavailableError("down")])
    with pytest.raises(ReplannerError, match="provider_error:provider_unavailable"):
        await Replanner(provider).replan(**_kwargs(context))
    assert len(provider.requests) == 1


class _SlowProvider(BaseProvider):
    @property
    def model(self) -> str:
        return "slow"

    @property
    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(tool_calling=False)

    async def chat_completion(
        self, request: LLMRequest, *, attempt_guard: object = None
    ) -> LLMResponse:
        await asyncio.sleep(10)
        raise AssertionError("unreachable")

    async def aclose(self) -> None:
        return None


async def test_replanner_timeout_is_bounded() -> None:
    context = _context()
    with pytest.raises(ReplannerError, match="replanner_timeout"):
        await Replanner(_SlowProvider(), timeout_seconds=0.01).replan(**_kwargs(context))
