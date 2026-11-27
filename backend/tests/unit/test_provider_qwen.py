"""Qwen HTTP Provider 的传输、重试、错误分类与 Tool Calling 解析测试。

全部请求由 FakeTransport 脚本化，不访问外网，也不消耗任何真实模型余额。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import Settings
from app.providers.exceptions import (
    AuthenticationError,
    InvalidRequestError,
    InvalidResponseError,
    ProviderConfigurationError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RateLimitError,
    RetryBudgetExhaustedError,
    UnsupportedCapabilityError,
)
from app.providers.factory import build_provider, provider_configuration_status
from app.providers.fake import (
    FakeProtocolAdapter,
    FakeTransport,
    ResponseSpec,
    fake_payload,
    json_response,
)
from app.providers.qwen import QwenProvider
from app.providers.schemas import (
    ChatMessage,
    LLMRequest,
    ModelCapabilities,
    ToolCall,
    ToolDefinition,
    ToolResponse,
)
from tests.conftest import make_settings

API_KEY = "test-key-do-not-log"


@asynccontextmanager
async def _provider(
    responses: Sequence[ResponseSpec],
    *,
    capabilities: ModelCapabilities | None = None,
    max_retries: int = 2,
    max_output_tokens: int = 512,
    sleeps: list[float] | None = None,
) -> AsyncIterator[tuple[QwenProvider, FakeTransport]]:
    transport = FakeTransport(responses)
    client = transport.client()
    delays = sleeps if sleeps is not None else []

    async def _record_sleep(delay: float) -> None:
        delays.append(delay)

    provider = QwenProvider(
        adapter=FakeProtocolAdapter(),
        api_key=SecretStr(API_KEY),
        base_url="https://example.invalid/v1",
        chat_path="/chat/completions",
        model="test-model",
        capabilities=capabilities or ModelCapabilities(tool_calling=True),
        timeout_seconds=5.0,
        max_retries=max_retries,
        max_output_tokens=max_output_tokens,
        retry_base_delay_seconds=0.01,
        retry_max_delay_seconds=0.02,
        http_client=client,
        sleep=_record_sleep,
    )
    try:
        yield provider, transport
    finally:
        await provider.aclose()
        await client.aclose()


def _request(*messages: ChatMessage, tools: list[ToolDefinition] | None = None) -> LLMRequest:
    return LLMRequest(messages=list(messages), tools=tools or [])


def test_endpoint_and_headers_are_configured_not_guessed() -> None:
    # 该断言证明 Base URL 与路径完全来自显式配置，不存在内置默认网关。
    with pytest.raises(ProviderConfigurationError):
        QwenProvider(
            adapter=FakeProtocolAdapter(),
            api_key=SecretStr(API_KEY),
            base_url="not-a-url",
            chat_path="/chat",
            model="m",
            capabilities=ModelCapabilities(tool_calling=True),
        )


def test_rejects_base_url_with_embedded_credentials() -> None:
    with pytest.raises(ProviderConfigurationError):
        QwenProvider(
            adapter=FakeProtocolAdapter(),
            api_key=SecretStr(API_KEY),
            base_url="https://user:pass@example.invalid/v1",
            chat_path="/chat",
            model="m",
            capabilities=ModelCapabilities(tool_calling=True),
        )


async def test_text_response_usage_and_request_shape() -> None:
    payload = fake_payload(
        content="你好",
        finish_reason="stop",
        usage={"input_tokens": 3, "output_tokens": 2},
    )
    async with _provider([payload]) as (provider, transport):
        response = await provider.chat_completion(
            _request(ChatMessage(role="user", content="你好"))
        )

    assert response.content == "你好"
    assert response.finish_reason == "stop"
    assert response.usage.input_tokens == 3
    assert response.usage.output_tokens == 2
    assert response.usage.total_tokens == 5
    assert response.usage.usage_reported is True
    assert response.request_id == "fake-request-1"

    sent = transport.requests[0]
    assert str(sent.url) == "https://example.invalid/v1/chat/completions"
    assert sent.headers["x-fake-api-key"] == API_KEY
    body = json.loads(sent.content)
    assert body["model"] == "test-model"
    assert body["max_output_tokens"] == 512
    assert body["messages"][0]["role"] == "user"


async def test_missing_usage_stays_unknown_and_never_zero() -> None:
    payload = fake_payload(content="ok", finish_reason="stop")
    async with _provider([payload]) as (provider, _):
        response = await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
    assert response.usage.usage_reported is False
    assert response.usage.input_tokens is None
    assert response.usage.output_tokens is None
    assert response.usage.total_tokens is None


async def test_single_tool_call_with_json_string_arguments() -> None:
    payload = fake_payload(
        tool_calls=[
            {
                "id": "call-1",
                "name": "calculator",
                "arguments": '{"expression":"(128*36)+579"}',
            }
        ],
        finish_reason="tool_calls",
    )
    async with _provider([payload]) as (provider, _):
        response = await provider.chat_completion(
            _request(
                ChatMessage(role="user", content="计算"),
                tools=[
                    ToolDefinition(
                        name="calculator",
                        description="calc",
                        parameters={"type": "object", "properties": {}},
                    )
                ],
            )
        )
    assert response.finish_reason == "tool_calls"
    assert len(response.tool_calls) == 1
    assert response.tool_calls[0].id == "call-1"
    assert response.tool_calls[0].arguments == {"expression": "(128*36)+579"}
    assert response.tool_calls[0].id_generated is False


async def test_multiple_tool_calls_are_preserved_in_order() -> None:
    payload = fake_payload(
        tool_calls=[
            {"id": "a", "name": "calculator", "arguments": {"expression": "1+1"}},
            {"id": "b", "name": "get_current_time", "arguments": {"timezone": "UTC"}},
        ],
        finish_reason="tool_calls",
    )
    async with _provider([payload]) as (provider, _):
        response = await provider.chat_completion(
            _request(ChatMessage(role="user", content="both"))
        )
    assert [call.id for call in response.tool_calls] == ["a", "b"]
    assert [call.name for call in response.tool_calls] == [
        "calculator",
        "get_current_time",
    ]


async def test_assistant_content_and_tool_calls_can_coexist() -> None:
    payload = fake_payload(
        content="先计算：",
        tool_calls=[{"id": "a", "name": "calculator", "arguments": {"expression": "2*2"}}],
        finish_reason="tool_calls",
    )
    async with _provider([payload]) as (provider, _):
        response = await provider.chat_completion(_request(ChatMessage(role="user", content="go")))
    message = response.assistant_message()
    assert message.content == "先计算："
    assert message.tool_calls is not None


async def test_missing_tool_call_id_is_generated_stably() -> None:
    payload = fake_payload(
        tool_calls=[{"name": "calculator", "arguments": {"expression": "1+1"}}],
        finish_reason="tool_calls",
        request_id="stable-request",
    )
    adapter = FakeProtocolAdapter()
    first = adapter.parse_response(payload, headers={}, request_id="stable-request")
    second = adapter.parse_response(payload, headers={}, request_id="stable-request")
    assert first.tool_calls[0].id_generated is True
    assert first.tool_calls[0].id.startswith("gen-")
    assert first.tool_calls[0].id == second.tool_calls[0].id


async def test_invalid_json_arguments_are_rejected_without_retry() -> None:
    payload = fake_payload(
        tool_calls=[{"id": "a", "name": "calculator", "arguments": "{not json"}],
        finish_reason="tool_calls",
    )
    async with _provider([payload]) as (provider, transport):
        with pytest.raises(InvalidResponseError):
            await provider.chat_completion(_request(ChatMessage(role="user", content="bad")))
    assert len(transport.requests) == 1


async def test_non_object_arguments_are_rejected() -> None:
    payload = fake_payload(
        tool_calls=[{"id": "a", "name": "calculator", "arguments": "[1,2,3]"}],
        finish_reason="tool_calls",
    )
    async with _provider([payload]) as (provider, _):
        with pytest.raises(InvalidResponseError):
            await provider.chat_completion(_request(ChatMessage(role="user", content="bad")))


async def test_authentication_failure_is_not_retried() -> None:
    response = json_response({"error": {"message": "invalid key"}}, status_code=401)
    async with _provider([response, fake_payload(content="should not be used")]) as (
        provider,
        transport,
    ):
        with pytest.raises(AuthenticationError) as exc_info:
            await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
    assert len(transport.requests) == 1
    assert API_KEY not in str(exc_info.value)


async def test_rate_limit_is_retried_and_retry_after_is_bounded() -> None:
    limited = json_response(
        {"error": {"message": "slow down"}},
        status_code=429,
        headers={"Retry-After": "1"},
    )
    success = fake_payload(content="ok", finish_reason="stop")
    sleeps: list[float] = []
    async with _provider([limited, success], sleeps=sleeps) as (provider, transport):
        response = await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
    assert response.content == "ok"
    assert len(transport.requests) == 2
    # Retry-After 被限制在配置的最大退避内，避免无限等待。
    assert sleeps == [0.02]


async def test_server_error_is_retried() -> None:
    failure = json_response({"error": {"message": "boom"}}, status_code=503)
    success = fake_payload(content="recovered", finish_reason="stop")
    async with _provider([failure, success]) as (provider, transport):
        response = await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
    assert response.content == "recovered"
    assert len(transport.requests) == 2


async def test_timeout_is_retried_then_succeeds() -> None:
    success = fake_payload(content="after timeout", finish_reason="stop")
    async with _provider([httpx.ReadTimeout("timed out"), success]) as (
        provider,
        transport,
    ):
        response = await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
    assert response.content == "after timeout"
    assert len(transport.requests) == 2


async def test_retry_budget_exhaustion_is_explicit() -> None:
    failures = [json_response({"error": {"message": "boom"}}, status_code=500) for _ in range(3)]
    async with _provider(failures, max_retries=2) as (provider, transport):
        with pytest.raises(RetryBudgetExhaustedError) as exc_info:
            await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
    assert len(transport.requests) == 3
    assert exc_info.value.attempts == 3
    assert isinstance(exc_info.value.last_error, ProviderUnavailableError)


async def test_timeout_budget_exhaustion_keeps_timeout_type() -> None:
    async with _provider([httpx.ReadTimeout("t1"), httpx.ReadTimeout("t2")], max_retries=1) as (
        provider,
        transport,
    ):
        with pytest.raises(RetryBudgetExhaustedError) as exc_info:
            await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
    assert len(transport.requests) == 2
    assert isinstance(exc_info.value.last_error, ProviderTimeoutError)


async def test_non_json_success_response_is_invalid() -> None:
    bad = httpx.Response(200, content=b"<html>not json</html>")
    async with _provider([bad]) as (provider, transport):
        with pytest.raises(InvalidResponseError):
            await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
    assert len(transport.requests) == 1


async def test_schema_invalid_success_response_is_rejected() -> None:
    malformed = {"content": "no model field", "finish_reason": "stop"}
    async with _provider([malformed]) as (provider, _):
        with pytest.raises(InvalidResponseError):
            await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))


async def test_tool_calling_capability_is_enforced_before_http() -> None:
    async with _provider([], capabilities=ModelCapabilities(tool_calling=False)) as (
        provider,
        transport,
    ):
        with pytest.raises(UnsupportedCapabilityError):
            await provider.chat_completion(
                _request(
                    ChatMessage(role="user", content="calc"),
                    tools=[
                        ToolDefinition(
                            name="calculator",
                            description="calc",
                            parameters={"type": "object", "properties": {}},
                        )
                    ],
                )
            )
    assert len(transport.requests) == 0


async def test_output_token_capability_is_enforced() -> None:
    async with _provider(
        [],
        capabilities=ModelCapabilities(tool_calling=True, max_output_tokens=100),
        max_output_tokens=100,
    ) as (provider, transport):
        with pytest.raises(InvalidRequestError):
            await provider.chat_completion(
                LLMRequest(
                    messages=[ChatMessage(role="user", content="hi")],
                    max_output_tokens=200,
                )
            )
    assert len(transport.requests) == 0


async def test_rate_limit_error_exposes_retry_after_metadata() -> None:
    limited = json_response(
        {"error": {"message": "slow"}}, status_code=429, headers={"Retry-After": "7"}
    )
    async with _provider([limited], max_retries=0) as (provider, _):
        with pytest.raises(RetryBudgetExhaustedError) as exc_info:
            await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
    assert isinstance(exc_info.value.last_error, RateLimitError)
    assert exc_info.value.retry_after_seconds == 7.0


def _enabled_qwen_settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "database_url": "postgresql+asyncpg://user:pass@localhost/db",
        "jwt_secret_key": "test-secret-key-0123456789abcdef0123456789abcdef",
        "environment": "test",
        "qwen_enabled": True,
        "qwen_api_protocol": "unconfirmed_protocol",
        "qwen_base_url": "https://example.invalid/v1",
        "qwen_chat_path": "/chat/completions",
        "qwen_api_key": "test-key",
        "qwen_model": "test-model",
        "qwen_tool_calling": True,
    }
    base.update(overrides)
    return make_settings(str(base["database_url"]), **base)


def test_provider_configuration_status_reports_missing_fields() -> None:
    settings = make_settings("postgresql+asyncpg://user:pass@localhost/db")
    status = provider_configuration_status(settings)
    assert status.ready is False
    assert "TASKFORGE_QWEN_ENABLED" in status.missing


def test_factory_fails_closed_without_confirmed_adapter() -> None:
    settings = _enabled_qwen_settings()
    status = provider_configuration_status(settings)
    assert status.missing == ()
    assert status.adapter_available is False
    assert status.ready is False
    with pytest.raises(ProviderConfigurationError) as exc_info:
        build_provider(settings)
    assert "尚未实现已确认的协议 Adapter" in str(exc_info.value)


async def test_factory_accepts_explicitly_injected_test_adapter() -> None:
    settings = _enabled_qwen_settings()
    transport = FakeTransport([fake_payload(content="ok", finish_reason="stop")])
    client = transport.client()
    provider = build_provider(settings, adapter=FakeProtocolAdapter(), http_client=client)
    try:
        response = await provider.chat_completion(_request(ChatMessage(role="user", content="hi")))
        assert response.content == "ok"
    finally:
        await provider.aclose()
        await client.aclose()


def test_enabled_provider_requires_all_settings() -> None:
    with pytest.raises(ValidationError):
        _enabled_qwen_settings(qwen_model="")


def test_integration_flag_requires_enabled_provider() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            database_url="postgresql+asyncpg://user:pass@localhost/db",
            jwt_secret_key="test-secret-key-0123456789abcdef0123456789abcdef",
            environment="test",
            qwen_integration_test_enabled=True,
        )


def test_parallel_tool_calls_requires_confirmed_tool_calling() -> None:
    with pytest.raises(ValidationError):
        _enabled_qwen_settings(qwen_parallel_tool_calls=True, qwen_tool_calling=False)


def test_base_url_must_not_embed_credentials() -> None:
    with pytest.raises(ValidationError):
        _enabled_qwen_settings(qwen_base_url="https://user:pass@example.invalid/v1")


def test_tool_call_model_default_is_empty_but_main_model_is_required() -> None:
    settings = _enabled_qwen_settings(qwen_tool_model="")
    assert settings.qwen_tool_model == ""
    assert settings.qwen_model == "test-model"
    assert isinstance(settings.qwen_api_key, SecretStr)
    assert "test-key" not in repr(settings.qwen_api_key)


async def test_injected_client_is_not_closed_by_provider() -> None:
    transport = FakeTransport([fake_payload(content="ok", finish_reason="stop")])
    client = transport.client()
    provider = QwenProvider(
        adapter=FakeProtocolAdapter(),
        api_key=SecretStr(API_KEY),
        base_url="https://example.invalid/v1",
        chat_path="/chat",
        model="test-model",
        capabilities=ModelCapabilities(tool_calling=True),
        http_client=client,
    )
    await provider.aclose()
    assert client.is_closed is False
    await client.aclose()


async def test_owned_client_is_closed_on_aclose() -> None:
    provider = QwenProvider(
        adapter=FakeProtocolAdapter(),
        api_key=SecretStr(API_KEY),
        base_url="https://example.invalid/v1",
        chat_path="/chat",
        model="test-model",
        capabilities=ModelCapabilities(tool_calling=True),
    )
    await provider.aclose()
    assert provider._client.is_closed is True


def test_tool_response_maps_to_tool_message() -> None:
    call = ToolCall(id="call-1", name="calculator", arguments={"expression": "1"})
    tool_response = ToolResponse(
        tool_call_id=call.id,
        name=call.name,
        content='{"outcome":"succeeded","data":{"value":1}}',
    )
    message = tool_response.to_message()
    assert message.role == "tool"
    assert message.tool_call_id == "call-1"
    assert message.name == "calculator"
    assert message.content is not None and '"value":1' in message.content
