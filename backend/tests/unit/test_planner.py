"""结构化 Planner 的 FakeProvider 单元测试；不访问真实千问。"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.agent.errors import PlannerError
from app.agent.plan import PlanValidationError, PlanValidator
from app.agent.planner import Planner
from app.providers.base import BaseProvider
from app.providers.fake import FakeProvider
from app.providers.schemas import (
    ChatMessage,
    LLMRequest,
    LLMResponse,
    ModelCapabilities,
    TokenUsage,
    ToolCall,
)
from app.tools.registry import build_default_registry


def _plan_payload(*, tool_name: str = "calculator") -> dict[str, object]:
    return {
        "steps": [
            {
                "id": "calc",
                "name": "计算",
                "description": "计算 1+1",
                "tool_name": tool_name,
                "tool_args": {"expression": "1+1"},
                "depends_on": [],
                "completion_criteria": ["得到数值结果"],
            }
        ],
        "acceptance_criteria": ["返回计算结果"],
    }


def _response(
    content: str | None,
    *,
    usage: TokenUsage | None = None,
    tool_calls: list[ToolCall] | None = None,
) -> LLMResponse:
    return LLMResponse(
        model="fake-model",
        content=content,
        tool_calls=tool_calls or [],
        finish_reason="tool_calls" if tool_calls else "stop",
        usage=usage or TokenUsage.unreported(),
    )


async def test_planner_returns_structured_plan_and_usage() -> None:
    usage = TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15)
    provider = FakeProvider([_response(json.dumps(_plan_payload()), usage=usage)])
    planner = Planner(provider, timeout_seconds=1.0)

    result = await planner.plan(
        objective="计算 1+1",
        requirements=["只使用已注册工具"],
        registry=build_default_registry(),
        max_steps=50,
    )

    assert result.plan.steps[0].id == "calc"
    assert result.usage == usage
    assert len(provider.requests) == 1
    request = provider.requests[0]
    assert [message.role for message in request.messages] == ["system", "user"]
    # 计划使用严格 JSON 文本契约，不依赖 Provider 原生 Tool Calling。
    assert request.tools == []
    assert "calculator" in (request.messages[1].content or "")


async def test_planner_rejects_invalid_json_but_keeps_usage() -> None:
    usage = TokenUsage(input_tokens=1, output_tokens=1, total_tokens=2)
    provider = FakeProvider([_response("not json", usage=usage)])
    planner = Planner(provider)

    with pytest.raises(PlannerError, match="invalid_plan_json") as exc:
        await planner.plan(
            objective="x", requirements=[], registry=build_default_registry(), max_steps=50
        )
    assert exc.value.usage == usage


async def test_planner_rejects_markdown_fences_and_schema_mismatch() -> None:
    fenced = FakeProvider([_response("```json\n{}\n```")])
    with pytest.raises(PlannerError, match="invalid_plan_json"):
        await Planner(fenced).plan(
            objective="x", requirements=[], registry=build_default_registry(), max_steps=50
        )

    mismatch = FakeProvider([_response(json.dumps({"steps": "bad"}))])
    with pytest.raises(PlannerError, match="invalid_plan_schema"):
        await Planner(mismatch).plan(
            objective="x", requirements=[], registry=build_default_registry(), max_steps=50
        )


async def test_planner_rejects_model_attempts_to_override_controls() -> None:
    for forbidden in ("risk_level", "requires_approval", "budget", "execution_owner"):
        payload = _plan_payload()
        payload[forbidden] = "model-controlled"
        provider = FakeProvider([_response(json.dumps(payload))])
        with pytest.raises(PlannerError, match="invalid_plan_schema"):
            await Planner(provider).plan(
                objective="x",
                requirements=[],
                registry=build_default_registry(),
                max_steps=50,
            )

    step_level = _plan_payload()
    step = step_level["steps"][0]
    assert isinstance(step, dict)
    step["timeout"] = 1
    provider = FakeProvider([_response(json.dumps(step_level))])
    with pytest.raises(PlannerError, match="invalid_plan_schema"):
        await Planner(provider).plan(
            objective="x", requirements=[], registry=build_default_registry(), max_steps=50
        )


async def test_planner_rejects_unexpected_tool_calls_and_empty_content() -> None:
    tool_call = ToolCall(id="call-1", name="calculator", arguments={"expression": "1+1"})
    with_tool_calls = FakeProvider([_response(None, tool_calls=[tool_call])])
    with pytest.raises(PlannerError, match="unexpected_tool_calls"):
        await Planner(with_tool_calls).plan(
            objective="x", requirements=[], registry=build_default_registry(), max_steps=50
        )

    empty = FakeProvider([_response("   ")])
    with pytest.raises(PlannerError, match="empty_plan_response"):
        await Planner(empty).plan(
            objective="x", requirements=[], registry=build_default_registry(), max_steps=50
        )


class _SlowProvider(BaseProvider):
    def __init__(self) -> None:
        self.closed = False

    @property
    def model(self) -> str:
        return "slow-model"

    @property
    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(tool_calling=False)

    async def chat_completion(
        self, request: LLMRequest, *, attempt_guard: object = None
    ) -> LLMResponse:
        await asyncio.sleep(10)
        return _response("{}")

    async def aclose(self) -> None:
        self.closed = True


async def test_planner_timeout_is_bounded_and_not_retried() -> None:
    provider = _SlowProvider()
    planner = Planner(provider, timeout_seconds=0.01)
    with pytest.raises(PlannerError, match="planner_timeout"):
        await planner.plan(
            objective="x", requirements=[], registry=build_default_registry(), max_steps=50
        )


async def test_planner_output_with_unknown_tool_is_rejected_by_validator() -> None:
    provider = FakeProvider([_response(json.dumps(_plan_payload(tool_name="ghost_tool")))])
    result = await Planner(provider).plan(
        objective="x", requirements=[], registry=build_default_registry(), max_steps=50
    )
    # Planner 只保证 Schema；业务校验由服务端 Validator 完成。
    with pytest.raises(PlanValidationError) as exc:
        PlanValidator(build_default_registry()).validate(result.plan)
    assert "unknown_tool" in {issue.code for issue in exc.value.issues}


async def test_planner_rejects_oversized_objective() -> None:
    provider = FakeProvider([])
    with pytest.raises(PlannerError, match="objective_too_long"):
        await Planner(provider).plan(
            objective="x" * 16_001,
            requirements=[],
            registry=build_default_registry(),
            max_steps=50,
        )


async def test_planner_prompt_is_provider_neutral() -> None:
    provider = FakeProvider([_response(json.dumps(_plan_payload()))])
    await Planner(provider).plan(
        objective="列出当前时间",
        requirements=[],
        registry=build_default_registry(),
        max_steps=50,
    )
    request = provider.requests[0]
    assert isinstance(request.messages[0], ChatMessage)
    assert "不得输出 risk_level" in (request.messages[0].content or "")
