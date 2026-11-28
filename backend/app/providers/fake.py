"""确定性的测试用 Provider 替身。

``FakeProtocolAdapter`` 使用刻意虚构的 JSON 线上格式，它不是对任何真实平台
协议的声明；它只用于证明 Provider 的传输、重试、错误分类与 Tool Calling 解析
正确。``FakeTransport`` 脚本化 HTTP 响应，不访问网络。

自动化回归必须使用这些替身。真实模型调用是显式 opt-in，绝不进入默认测试。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import httpx

from app.providers.base import AttemptGuard, AttemptPermit, BaseProvider, ProtocolAdapter
from app.providers.exceptions import (
    AuthenticationError,
    InvalidRequestError,
    InvalidResponseError,
    ProviderError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RateLimitError,
)
from app.providers.schemas import (
    ChatMessage,
    FinishReason,
    LLMRequest,
    LLMResponse,
    ModelCapabilities,
    TokenUsage,
    ToolCall,
)

ResponseSpec = (
    httpx.Response | Exception | Mapping[str, Any] | Callable[[httpx.Request], httpx.Response]
)


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _safe_message(payload: object) -> str:
    """只提取有限长度的错误信息，绝不回显完整响应体。"""
    if isinstance(payload, Mapping):
        error = payload.get("error")
        if isinstance(error, Mapping):
            message = error.get("message")
            code = error.get("code")
            if isinstance(message, str) and message:
                return message[:200]
            if isinstance(code, str) and code:
                return f"错误码 {code[:50]}"
        message = payload.get("message")
        if isinstance(message, str) and message:
            return message[:200]
    return "平台拒绝了请求"


def _safe_retry_after(headers: Mapping[str, str]) -> float | None:
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if raw is None:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if value >= 0 else None


class FakeProtocolAdapter(ProtocolAdapter):
    """虚构的测试协议；绝不用于真实平台请求。"""

    name = "fake_test_protocol"

    def build_headers(self, api_key: str) -> dict[str, str]:
        return {"X-Fake-Api-Key": api_key}

    def build_payload(
        self, request: LLMRequest, *, model: str, max_output_tokens: int
    ) -> dict[str, Any]:
        return {
            "model": model,
            "messages": [message.model_dump(exclude_none=True) for message in request.messages],
            "tools": [tool.model_dump() for tool in request.tools] or None,
            "tool_choice": request.tool_choice,
            "temperature": request.temperature,
            "max_output_tokens": max_output_tokens,
        }

    def parse_request_id(self, payload: object, headers: Mapping[str, str]) -> str | None:
        if isinstance(payload, Mapping):
            value = payload.get("request_id")
            if isinstance(value, str) and value:
                return value
        header = headers.get("x-request-id")
        return header or None

    def parse_response(
        self,
        payload: object,
        *,
        headers: Mapping[str, str],
        request_id: str | None,
    ) -> LLMResponse:
        if not isinstance(payload, Mapping):
            raise InvalidResponseError("测试协议响应必须是 JSON object")
        model = payload.get("model")
        if not isinstance(model, str) or not model:
            raise InvalidResponseError("测试协议响应缺少 model")
        content = payload.get("content")
        if content is not None and not isinstance(content, str):
            raise InvalidResponseError("测试协议 content 必须是字符串或 null")
        raw_calls = payload.get("tool_calls") or []
        if not isinstance(raw_calls, list):
            raise InvalidResponseError("测试协议 tool_calls 必须是数组")
        tool_calls = [
            self._parse_tool_call(raw, index=index, request_id=request_id)
            for index, raw in enumerate(raw_calls)
        ]
        finish_reason = self._finish_reason(payload.get("finish_reason"), bool(tool_calls))
        usage = self._usage(payload.get("usage"))
        try:
            return LLMResponse(
                model=model,
                request_id=request_id,
                content=content,
                tool_calls=tool_calls,
                finish_reason=finish_reason,
                usage=usage,
            )
        except ValueError as exc:
            raise InvalidResponseError("测试协议响应未通过校验") from exc

    def classify_http_error(
        self, status_code: int, payload: object, headers: Mapping[str, str]
    ) -> ProviderError:
        message = _safe_message(payload)
        if status_code in {401, 403}:
            return AuthenticationError(f"Provider 鉴权失败（HTTP {status_code}）")
        if status_code == 408:
            return ProviderTimeoutError("Provider 报告请求超时")
        if status_code == 429:
            return RateLimitError(
                "Provider 触发限流",
                retry_after_seconds=_safe_retry_after(headers),
            )
        if status_code in {400, 404, 409, 422}:
            return InvalidRequestError(f"Provider 拒绝请求: {message}")
        if status_code >= 500:
            return ProviderUnavailableError(f"Provider 不可用（HTTP {status_code}）")
        return InvalidResponseError(f"未预期的 Provider 状态码（HTTP {status_code}）")

    @staticmethod
    def _finish_reason(raw: object, has_tool_calls: bool) -> FinishReason:
        allowed: set[str] = {
            "stop",
            "length",
            "tool_calls",
            "content_filter",
            "error",
            "unknown",
        }
        if isinstance(raw, str) and raw in allowed:
            return raw  # type: ignore[return-value]
        if has_tool_calls:
            return "tool_calls"
        return "unknown"

    def _parse_tool_call(self, raw: object, *, index: int, request_id: str | None) -> ToolCall:
        if not isinstance(raw, Mapping):
            raise InvalidResponseError("tool call 必须是 JSON object")
        name = raw.get("name")
        if not isinstance(name, str) or not name:
            raise InvalidResponseError("tool call 缺少 name")
        raw_arguments = raw.get("arguments", {})
        if isinstance(raw_arguments, str):
            try:
                arguments = json.loads(raw_arguments)
            except ValueError as exc:
                raise InvalidResponseError("tool call arguments 不是合法 JSON") from exc
            if not isinstance(arguments, dict):
                raise InvalidResponseError("tool call arguments 必须解码为 object")
        elif isinstance(raw_arguments, Mapping):
            arguments = dict(raw_arguments)
        else:
            raise InvalidResponseError("tool call arguments 必须是 object 或 JSON 字符串")

        raw_id = raw.get("id")
        call_id: str
        if isinstance(raw_id, str) and raw_id:
            generated = False
            call_id = raw_id
        else:
            generated = True
            seed = _canonical(
                {
                    "request_id": request_id,
                    "index": index,
                    "name": name,
                    "arguments": arguments,
                }
            )
            call_id = "gen-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:40]
        return ToolCall(
            id=call_id,
            name=name,
            arguments=arguments,
            id_generated=generated,
        )

    @staticmethod
    def _usage(raw: object) -> TokenUsage:
        if raw is None:
            return TokenUsage.unreported()
        if not isinstance(raw, Mapping):
            raise InvalidResponseError("usage 必须是 object 或 null")

        def _counter(key: str) -> int | None:
            raw_value = raw.get(key)
            if raw_value is None:
                return None
            if isinstance(raw_value, bool) or not isinstance(raw_value, int):
                raise InvalidResponseError(f"usage.{key} 必须是非负整数")
            if raw_value < 0:
                raise InvalidResponseError(f"usage.{key} 必须是非负整数")
            return int(raw_value)

        input_tokens = _counter("input_tokens")
        output_tokens = _counter("output_tokens")
        total_tokens = _counter("total_tokens")
        if total_tokens is None and input_tokens is not None and output_tokens is not None:
            total_tokens = input_tokens + output_tokens
        extra_raw = raw.get("extra") or {}
        if not isinstance(extra_raw, Mapping):
            raise InvalidResponseError("usage.extra 必须是 object")
        extra: dict[str, int] = {}
        for key, value in extra_raw.items():
            if not isinstance(key, str) or isinstance(value, bool) or not isinstance(value, int):
                raise InvalidResponseError("usage.extra 必须把名称映射到整数")
            if value < 0:
                raise InvalidResponseError("usage.extra 计数不得为负数")
            extra[key] = value
        try:
            return TokenUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=total_tokens,
                usage_reported=True,
                extra=extra,
            )
        except ValueError as exc:
            raise InvalidResponseError("usage 未通过校验") from exc


class FakeTransport:
    """脚本化 HTTP 传输；响应按顺序消费。"""

    def __init__(self, responses: Sequence[ResponseSpec]) -> None:
        self.requests: list[httpx.Request] = []
        self._responses = list(responses)

    @property
    def remaining(self) -> int:
        return len(self._responses)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not self._responses:
            raise AssertionError("FakeTransport 已没有剩余脚本响应")
        spec = self._responses.pop(0)
        if isinstance(spec, Exception):
            raise spec
        if isinstance(spec, httpx.Response):
            return spec
        if isinstance(spec, Mapping):
            return httpx.Response(200, json=dict(spec))
        return spec(request)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


def json_response(
    payload: Mapping[str, Any],
    *,
    status_code: int = 200,
    headers: Mapping[str, str] | None = None,
) -> httpx.Response:
    return httpx.Response(status_code, json=dict(payload), headers=headers)


def fake_payload(
    *,
    content: str | None = None,
    tool_calls: Sequence[Mapping[str, Any]] | None = None,
    finish_reason: str | None = None,
    usage: Mapping[str, Any] | None = None,
    model: str = "fake-model",
    request_id: str | None = "fake-request-1",
) -> dict[str, Any]:
    payload: dict[str, Any] = {"model": model, "content": content}
    if tool_calls is not None:
        payload["tool_calls"] = [dict(call) for call in tool_calls]
    if finish_reason is not None:
        payload["finish_reason"] = finish_reason
    if usage is not None:
        payload["usage"] = dict(usage)
    if request_id is not None:
        payload["request_id"] = request_id
    return payload


class FakeProvider(BaseProvider):
    """用于工具执行与 Runtime 测试的脚本化进程内 Provider。

    ``responses`` 可包含 ``LLMResponse``、异常，或按请求动态生成响应的 callable。
    ``max_retries`` 仅用于模拟 Provider 重试测试；每个逻辑调用仍只在
    ``requests`` 中记录一次，``attempts`` 记录实际脚本尝试次数。
    """

    def __init__(
        self,
        responses: Sequence[LLMResponse | Exception | Callable[[LLMRequest], LLMResponse]],
        *,
        capabilities: ModelCapabilities | None = None,
        model: str = "fake-model",
        max_retries: int = 0,
        timeout_seconds: float = 60.0,
    ) -> None:
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be > 0")
        self.requests: list[LLMRequest] = []
        self.attempts: list[str] = []
        self.closed = False
        self._responses = list(responses)
        self._capabilities = capabilities or ModelCapabilities(tool_calling=True)
        self._model = model
        self._max_retries = max_retries
        self._timeout_seconds = timeout_seconds

    @property
    def model(self) -> str:
        return self._model

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._capabilities

    async def chat_completion(
        self,
        request: LLMRequest,
        *,
        attempt_guard: AttemptGuard | None = None,
    ) -> LLMResponse:
        self.requests.append(request)
        attempts = self._max_retries + 1
        for attempt in range(1, attempts + 1):
            permit: AttemptPermit | None = None
            if attempt_guard is not None:
                permit = await attempt_guard.before_attempt(self._timeout_seconds)
            if not self._responses:
                raise AssertionError("FakeProvider 已没有剩余脚本响应")
            spec = self._responses.pop(0)
            if callable(spec):
                spec = spec(request)
            self.attempts.append(f"attempt-{attempt}")
            if isinstance(spec, Exception):
                if attempt_guard is not None and permit is not None:
                    await attempt_guard.after_failed_attempt(permit, spec)
                if isinstance(spec, ProviderError) and spec.retryable and attempt < attempts:
                    continue
                raise spec
            if attempt_guard is not None and permit is not None:
                await attempt_guard.after_attempt(permit, spec.usage, request_id=spec.request_id)
            return spec
        raise AssertionError("FakeProvider 未返回响应")

    async def aclose(self) -> None:
        self.closed = True


def assistant_text(text: str, *, usage: Mapping[str, Any] | None = None) -> LLMResponse:
    return LLMResponse(
        model="fake-model",
        content=text,
        finish_reason="stop",
        usage=TokenUsage.model_validate(dict(usage)) if usage else TokenUsage.unreported(),
    )


def assistant_tool_calls(calls: Sequence[ToolCall], *, content: str | None = None) -> LLMResponse:
    return LLMResponse(
        model="fake-model",
        content=content,
        tool_calls=list(calls),
        finish_reason="tool_calls",
        usage=TokenUsage.unreported(),
    )


def tool_message(content: str, tool_call_id: str, name: str = "calculator") -> ChatMessage:
    return ChatMessage(role="tool", content=content, tool_call_id=tool_call_id, name=name)
