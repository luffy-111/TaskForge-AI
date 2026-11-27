"""真实 OpenAI Compatible 协议 Adapter 的契约测试。

这些测试使用 MockTransport，只验证线上格式与错误处理，不访问千问平台、不消耗
真实模型余额。真实验收默认关闭，需用户本地配置 API Key 后显式开启。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager

import httpx
import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.providers.exceptions import (
    AuthenticationError,
    InvalidRequestError,
    InvalidResponseError,
    ProviderConfigurationError,
    RetryBudgetExhaustedError,
)
from app.providers.factory import build_provider, provider_configuration_status
from app.providers.fake import FakeTransport, ResponseSpec, json_response
from app.providers.openai_compatible import OpenAICompatibleProtocolAdapter
from app.providers.qwen import QwenProvider
from app.providers.schemas import (
    ChatMessage,
    LLMRequest,
    ModelCapabilities,
    ToolCall,
    ToolDefinition,
)
from tests.conftest import make_settings

BASE_URL = "https://maas.qianwenaiapi.com/compatible-mode/v1"
CHAT_PATH = "/chat/completions"
MODEL = "qwen3.7-plus"
API_KEY = "contract-test-key-do-not-log"
USAGE = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}


@asynccontextmanager
async def _provider(
    responses: Sequence[ResponseSpec],
    *,
    parallel: bool = False,
    max_retries: int = 2,
    sleeps: list[float] | None = None,
) -> AsyncIterator[tuple[QwenProvider, FakeTransport, list[float]]]:
    transport = FakeTransport(responses)
    client = transport.client()
    delays = sleeps if sleeps is not None else []

    async def _record_sleep(delay: float) -> None:
        delays.append(delay)

    provider = QwenProvider(
        adapter=OpenAICompatibleProtocolAdapter(
            parallel_tool_calls=parallel, enable_thinking=False, stream=False
        ),
        api_key=SecretStr(API_KEY),
        base_url=BASE_URL,
        chat_path=CHAT_PATH,
        model=MODEL,
        capabilities=ModelCapabilities(
            tool_calling=True,
            parallel_tool_calls=parallel,
            max_output_tokens=4096,
        ),
        timeout_seconds=5.0,
        max_retries=max_retries,
        max_output_tokens=4096,
        retry_base_delay_seconds=0.01,
        retry_max_delay_seconds=0.02,
        http_client=client,
        sleep=_record_sleep,
    )
    try:
        yield provider, transport, delays
    finally:
        await provider.aclose()
        await client.aclose()


def _response(
    *,
    content: str | None = None,
    tool_calls: Sequence[dict[str, object]] | None = None,
    finish_reason: str | None = "stop",
    usage: dict[str, object] | None = USAGE,
    model: str = MODEL,
    request_id: str = "req-1",
) -> dict[str, object]:
    message: dict[str, object] = {"role": "assistant", "content": content}
    if tool_calls is not None:
        message["tool_calls"] = list(tool_calls)
    payload: dict[str, object] = {
        "id": request_id,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": message,
                "finish_reason": finish_reason,
            }
        ],
    }
    if usage is not None:
        payload["usage"] = usage
    return payload


def _tool_call(
    call_id: str | None = "call-1",
    name: str = "calculator",
    arguments: str = '{"expression":"(128*36)+579"}',
) -> dict[str, object]:
    call: dict[str, object] = {
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }
    if call_id is not None:
        call["id"] = call_id
    return call


def _calculator_definition() -> ToolDefinition:
    return ToolDefinition(
        name="calculator",
        description="执行受控数学表达式计算",
        parameters={
            "type": "object",
            "properties": {"expression": {"type": "string"}},
            "required": ["expression"],
        },
    )


def _request(*messages: ChatMessage, tools: Sequence[ToolDefinition] | None = None) -> LLMRequest:
    return LLMRequest(messages=list(messages), tools=list(tools or []))


async def test_request_url_headers_and_envelope() -> None:
    async with _provider([_response(content="你好")]) as (provider, transport, _):
        response = await provider.chat_completion(
            _request(
                ChatMessage(role="user", content="你好"),
                tools=[_calculator_definition()],
            )
        )

    sent = transport.requests[0]
    assert sent.method == "POST"
    assert str(sent.url) == f"{BASE_URL}{CHAT_PATH}"
    assert sent.headers["authorization"] == f"Bearer {API_KEY}"
    assert sent.headers["content-type"].startswith("application/json")

    body = json.loads(sent.content)
    assert body["model"] == MODEL
    assert body["stream"] is False
    assert body["enable_thinking"] is False
    assert body["max_tokens"] == 4096
    assert body["parallel_tool_calls"] is False
    assert body["tool_choice"] == "auto"
    assert body["tools"][0]["type"] == "function"
    assert body["tools"][0]["function"]["name"] == "calculator"
    assert body["tools"][0]["function"]["parameters"] == _calculator_definition().parameters
    assert body["messages"] == [{"role": "user", "content": "你好"}]

    assert response.content == "你好"
    assert response.finish_reason == "stop"
    assert response.usage.input_tokens == 11
    assert response.usage.output_tokens == 7
    assert response.usage.total_tokens == 18


async def test_parallel_tool_calls_option_is_forwarded() -> None:
    async with _provider([_response(content="ok")], parallel=True) as (provider, transport, _):
        await provider.chat_completion(
            _request(
                ChatMessage(role="user", content="hi"),
                tools=[_calculator_definition()],
            )
        )
    body = json.loads(transport.requests[0].content)
    assert body["parallel_tool_calls"] is True


async def test_text_only_request_omits_tool_fields() -> None:
    async with _provider([_response(content="ok")]) as (provider, transport, _):
        await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
    body = json.loads(transport.requests[0].content)
    assert "tools" not in body
    assert "tool_choice" not in body
    assert "parallel_tool_calls" not in body
    assert body["stream"] is False
    assert body["enable_thinking"] is False


async def test_single_tool_call_is_parsed() -> None:
    async with _provider([_response(tool_calls=[_tool_call()], finish_reason="tool_calls")]) as (
        provider,
        _,
        _,
    ):
        response = await provider.chat_completion(
            _request(ChatMessage(role="user", content="计算"))
        )
    assert response.finish_reason == "tool_calls"
    assert len(response.tool_calls) == 1
    call = response.tool_calls[0]
    assert call.id == "call-1"
    assert call.name == "calculator"
    assert call.arguments == {"expression": "(128*36)+579"}
    assert call.id_generated is False


async def test_multiple_tool_calls_keep_order() -> None:
    calls = [
        _tool_call("a", "calculator", '{"expression":"1+1"}'),
        _tool_call("b", "get_current_time", '{"timezone":"UTC"}'),
    ]
    async with _provider([_response(tool_calls=calls, finish_reason="tool_calls")]) as (
        provider,
        _,
        _,
    ):
        response = await provider.chat_completion(
            _request(ChatMessage(role="user", content="both"))
        )
    assert [call.id for call in response.tool_calls] == ["a", "b"]
    assert [call.name for call in response.tool_calls] == [
        "calculator",
        "get_current_time",
    ]


async def test_null_content_with_tool_calls() -> None:
    async with _provider(
        [_response(content=None, tool_calls=[_tool_call()], finish_reason="tool_calls")]
    ) as (provider, _, _):
        response = await provider.chat_completion(_request(ChatMessage(role="user", content="go")))
    assert response.content is None
    assistant = response.assistant_message()
    assert assistant.content is None
    assert assistant.tool_calls is not None and len(assistant.tool_calls) == 1


async def test_assistant_and_tool_messages_are_encoded() -> None:
    assistant = ChatMessage(
        role="assistant",
        content="计算中",
        tool_calls=[
            ToolCall(
                id="call-1",
                name="calculator",
                arguments={"expression": "1+1"},
            )
        ],
    )
    tool = ChatMessage(
        role="tool",
        tool_call_id="call-1",
        name="calculator",
        content='{"outcome":"succeeded","data":{"value":2}}',
    )
    async with _provider([_response(content="完成")]) as (provider, transport, _):
        await provider.chat_completion(
            _request(
                ChatMessage(role="user", content="计算"),
                assistant,
                tool,
            )
        )
    body = json.loads(transport.requests[0].content)
    assistant_payload = body["messages"][1]
    assert assistant_payload["role"] == "assistant"
    assert assistant_payload["content"] == "计算中"
    encoded_call = assistant_payload["tool_calls"][0]
    assert encoded_call["id"] == "call-1"
    assert encoded_call["type"] == "function"
    assert encoded_call["function"]["name"] == "calculator"
    assert isinstance(encoded_call["function"]["arguments"], str)
    assert json.loads(encoded_call["function"]["arguments"]) == {"expression": "1+1"}

    tool_payload = body["messages"][2]
    assert tool_payload == {
        "role": "tool",
        "tool_call_id": "call-1",
        "content": '{"outcome":"succeeded","data":{"value":2}}',
    }


async def test_tool_choice_is_forwarded() -> None:
    request = LLMRequest(
        messages=[ChatMessage(role="user", content="hi")],
        tools=[_calculator_definition()],
        tool_choice="none",
    )
    async with _provider([_response(content="ok")]) as (provider, transport, _):
        await provider.chat_completion(request)
    body = json.loads(transport.requests[0].content)
    assert body["tool_choice"] == "none"


async def test_invalid_arguments_json_is_rejected() -> None:
    async with _provider(
        [_response(tool_calls=[_tool_call(arguments="{not json")], finish_reason="tool_calls")]
    ) as (provider, transport, _):
        with pytest.raises(InvalidResponseError):
            await provider.chat_completion(_request(ChatMessage(role="user", content="bad")))
    assert len(transport.requests) == 1


async def test_non_object_arguments_are_rejected() -> None:
    async with _provider(
        [_response(tool_calls=[_tool_call(arguments="[1,2,3]")], finish_reason="tool_calls")]
    ) as (provider, _, _):
        with pytest.raises(InvalidResponseError):
            await provider.chat_completion(_request(ChatMessage(role="user", content="bad")))


async def test_unsupported_tool_call_type_is_rejected() -> None:
    call = _tool_call()
    call["type"] = "not_function"
    async with _provider([_response(tool_calls=[call], finish_reason="tool_calls")]) as (
        provider,
        _,
        _,
    ):
        with pytest.raises(InvalidResponseError):
            await provider.chat_completion(_request(ChatMessage(role="user", content="bad")))


async def test_missing_tool_call_id_is_rejected() -> None:
    adapter = OpenAICompatibleProtocolAdapter()
    payload = _response(tool_calls=[_tool_call(call_id=None)], finish_reason="tool_calls")
    with pytest.raises(InvalidResponseError, match="tool_call.id"):
        adapter.parse_response(payload, headers={}, request_id="req-1")


async def test_blank_tool_call_id_is_rejected() -> None:
    adapter = OpenAICompatibleProtocolAdapter()
    for blank in ("", "   ", " call-1 "):
        payload = _response(tool_calls=[_tool_call(call_id=blank)], finish_reason="tool_calls")
        with pytest.raises(InvalidResponseError, match="tool_call.id"):
            adapter.parse_response(payload, headers={}, request_id="req-1")


async def test_non_string_tool_call_id_is_rejected() -> None:
    adapter = OpenAICompatibleProtocolAdapter()
    call = _tool_call()
    call["id"] = 123
    payload = _response(tool_calls=[call], finish_reason="tool_calls")
    with pytest.raises(InvalidResponseError, match="tool_call.id"):
        adapter.parse_response(payload, headers={}, request_id="req-1")


async def test_overlong_tool_call_id_is_rejected_as_invalid_response() -> None:
    adapter = OpenAICompatibleProtocolAdapter()
    payload = _response(tool_calls=[_tool_call(call_id="x" * 256)], finish_reason="tool_calls")
    with pytest.raises(InvalidResponseError, match="tool_call.id"):
        adapter.parse_response(payload, headers={}, request_id="req-1")


async def test_duplicate_tool_call_ids_are_rejected() -> None:
    calls = [_tool_call("same"), _tool_call("same", "get_current_time", "{}")]
    async with _provider([_response(tool_calls=calls, finish_reason="tool_calls")]) as (
        provider,
        _,
        _,
    ):
        with pytest.raises(InvalidResponseError):
            await provider.chat_completion(_request(ChatMessage(role="user", content="bad")))


async def test_usage_missing_is_unreported() -> None:
    async with _provider([_response(content="ok", usage=None)]) as (provider, _, _):
        response = await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
    assert response.usage.usage_reported is False
    assert response.usage.input_tokens is None
    assert response.usage.output_tokens is None
    assert response.usage.total_tokens is None


async def test_usage_details_are_recorded_without_double_counting() -> None:
    usage = {
        "prompt_tokens": 11,
        "completion_tokens": 7,
        "total_tokens": 18,
        "prompt_tokens_details": {"cached_tokens": 3},
        "completion_tokens_details": {"reasoning_tokens": 0},
    }
    async with _provider([_response(content="ok", usage=usage)]) as (provider, _, _):
        response = await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
    assert response.usage.input_tokens == 11
    assert response.usage.output_tokens == 7
    assert response.usage.total_tokens == 18
    assert response.usage.extra["prompt_tokens_details.cached_tokens"] == 3
    assert response.usage.extra["completion_tokens_details.reasoning_tokens"] == 0


async def test_finish_reason_length_is_preserved() -> None:
    async with _provider([_response(content="partial", finish_reason="length")]) as (
        provider,
        _,
        _,
    ):
        response = await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
    assert response.finish_reason == "length"


async def test_unknown_finish_reason_is_controlled_unknown() -> None:
    async with _provider([_response(content="x", finish_reason="weird")]) as (
        provider,
        _,
        _,
    ):
        response = await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
    assert response.finish_reason == "unknown"


async def test_malformed_response_is_rejected() -> None:
    async with _provider([{"model": MODEL, "choices": []}]) as (provider, _, _):
        with pytest.raises(InvalidResponseError):
            await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))


async def test_401_is_not_retried_and_does_not_echo_key() -> None:
    response = json_response({"error": {"message": f"invalid key {API_KEY}"}}, status_code=401)
    async with _provider([response, _response(content="unused")]) as (
        provider,
        transport,
        _,
    ):
        with pytest.raises(AuthenticationError) as exc_info:
            await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
    assert len(transport.requests) == 1
    assert API_KEY not in str(exc_info.value)


async def test_error_body_echoing_key_is_redacted() -> None:
    response = json_response(
        {"error": {"message": f"bad request with key {API_KEY}"}}, status_code=400
    )
    async with _provider([response]) as (provider, _, _):
        with pytest.raises(InvalidRequestError) as exc_info:
            await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
    assert API_KEY not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)


async def test_400_is_not_retried() -> None:
    response = json_response({"error": {"message": "bad request"}}, status_code=400)
    async with _provider([response, _response(content="unused")]) as (
        provider,
        transport,
        _,
    ):
        with pytest.raises(InvalidRequestError):
            await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
    assert len(transport.requests) == 1


async def test_429_is_retried_with_bounded_retry_after() -> None:
    limited = json_response(
        {"error": {"message": "slow down"}},
        status_code=429,
        headers={"Retry-After": "1"},
    )
    async with _provider([limited, _response(content="ok")]) as (
        provider,
        transport,
        delays,
    ):
        response = await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
    assert response.content == "ok"
    assert len(transport.requests) == 2
    assert delays == [0.02]


async def test_5xx_is_retried() -> None:
    failure = json_response({"error": {"message": "boom"}}, status_code=503)
    async with _provider([failure, _response(content="ok")]) as (
        provider,
        transport,
        _,
    ):
        response = await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
    assert response.content == "ok"
    assert len(transport.requests) == 2


async def test_timeout_is_retried() -> None:
    async with _provider([httpx.ReadTimeout("timeout"), _response(content="ok")]) as (
        provider,
        transport,
        _,
    ):
        response = await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
    assert response.content == "ok"
    assert len(transport.requests) == 2


async def test_retry_budget_is_bounded() -> None:
    failures = [json_response({"error": {"message": "boom"}}, status_code=500) for _ in range(3)]
    async with _provider(failures, max_retries=2) as (provider, transport, _):
        with pytest.raises(RetryBudgetExhaustedError) as exc_info:
            await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
    assert len(transport.requests) == 3
    assert exc_info.value.attempts == 3


def test_real_acceptance_is_default_off() -> None:
    settings = make_settings("postgresql+asyncpg://user:pass@localhost/db")
    assert settings.qwen_integration_test_enabled is False


def _confirmed_settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "database_url": "postgresql+asyncpg://user:pass@localhost/db",
        "jwt_secret_key": "test-secret-key-0123456789abcdef0123456789abcdef",
        "environment": "test",
        "qwen_enabled": True,
        "qwen_api_protocol": "openai_compatible",
        "qwen_base_url": BASE_URL,
        "qwen_chat_path": CHAT_PATH,
        "qwen_api_key": "test-key",
        "qwen_model": MODEL,
        "qwen_tool_model": MODEL,
        "qwen_tool_calling": True,
        "qwen_parallel_tool_calls": False,
    }
    base.update(overrides)
    return make_settings(str(base["database_url"]), **base)


async def test_factory_builds_confirmed_openai_compatible_adapter() -> None:
    settings = _confirmed_settings()
    status = provider_configuration_status(settings)
    assert status.adapter_available is True
    assert status.ready is True
    transport = FakeTransport([_response(content="ok")])
    client = transport.client()
    provider = build_provider(settings, http_client=client)
    try:
        assert isinstance(provider._adapter, OpenAICompatibleProtocolAdapter)
        response = await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
        assert response.content == "ok"
    finally:
        await provider.aclose()
        await client.aclose()


async def test_unconfirmed_protocol_still_fails_closed() -> None:
    settings = _confirmed_settings(qwen_api_protocol="unconfirmed_protocol")
    with pytest.raises(ProviderConfigurationError):
        build_provider(settings)


async def test_default_client_does_not_follow_redirects() -> None:
    settings = _confirmed_settings()
    provider = build_provider(settings)
    try:
        assert provider._client.follow_redirects is False
    finally:
        await provider.aclose()
