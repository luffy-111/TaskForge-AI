"""Provider 统一模型的严格性与使用量语义测试。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.providers.schemas import (
    ChatMessage,
    LLMRequest,
    LLMResponse,
    TokenUsage,
    ToolCall,
    ToolDefinition,
    ToolResponse,
)


def test_unreported_usage_is_not_zero() -> None:
    usage = TokenUsage.unreported()
    assert usage.usage_reported is False
    assert usage.input_tokens is None
    assert usage.output_tokens is None
    assert usage.total_tokens is None
    assert usage.total_or_none() is None


def test_unreported_usage_rejects_counters() -> None:
    with pytest.raises(ValidationError):
        TokenUsage(usage_reported=False, input_tokens=0)


def test_reported_usage_requires_a_counter() -> None:
    with pytest.raises(ValidationError):
        TokenUsage(usage_reported=True)


def test_total_is_derived_only_when_both_halves_exist() -> None:
    assert TokenUsage(input_tokens=3, output_tokens=4).total_or_none() == 7
    assert TokenUsage(input_tokens=3).total_or_none() is None


def test_assistant_message_can_carry_text_and_tool_calls() -> None:
    message = ChatMessage(
        role="assistant",
        content="让我计算一下。",
        tool_calls=[ToolCall(id="c1", name="calculator", arguments={"expression": "1+1"})],
    )
    assert message.tool_calls is not None
    assert message.tool_calls[0].name == "calculator"


def test_tool_message_requires_correlation_id() -> None:
    with pytest.raises(ValidationError):
        ChatMessage(role="tool", content="{}", name="calculator")


def test_only_assistant_messages_may_carry_tool_calls() -> None:
    with pytest.raises(ValidationError):
        ChatMessage(
            role="user",
            content="hi",
            tool_calls=[ToolCall(id="c1", name="calculator", arguments={})],
        )


def test_assistant_message_requires_content_or_calls() -> None:
    with pytest.raises(ValidationError):
        ChatMessage(role="assistant")


def test_tool_calls_finish_reason_requires_calls() -> None:
    with pytest.raises(ValidationError):
        LLMResponse(model="m", finish_reason="tool_calls")


def test_duplicate_tool_call_ids_are_rejected() -> None:
    with pytest.raises(ValidationError):
        LLMResponse(
            model="m",
            finish_reason="tool_calls",
            tool_calls=[
                ToolCall(id="same", name="calculator", arguments={}),
                ToolCall(id="same", name="get_current_time", arguments={}),
            ],
        )


def test_tool_definition_requires_object_schema() -> None:
    with pytest.raises(ValidationError):
        ToolDefinition(
            name="calculator",
            description="calc",
            parameters={"type": "string"},
        )


def test_llm_request_rejects_duplicate_tool_names() -> None:
    definition = ToolDefinition(
        name="calculator",
        description="calc",
        parameters={"type": "object", "properties": {}},
    )
    with pytest.raises(ValidationError):
        LLMRequest(
            messages=[ChatMessage(role="user", content="hi")],
            tools=[definition, definition],
        )


def test_tool_choice_requires_tools() -> None:
    with pytest.raises(ValidationError):
        LLMRequest(
            messages=[ChatMessage(role="user", content="hi")],
            tool_choice="auto",
        )


def test_tool_response_size_is_bounded() -> None:
    with pytest.raises(ValidationError):
        ToolResponse(tool_call_id="c1", name="calculator", content="x" * 1_048_577)
