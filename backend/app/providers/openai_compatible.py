"""千问 AI 平台 OpenAI Compatible Chat Completions 协议适配器。

该 Adapter 只负责本平台已确认的线上格式：Bearer 鉴权、OpenAI 兼容 messages /
tools / tool_calls、stream=false、enable_thinking=false 与 usage 字段。HTTP 客户端
生命周期、超时、重试、错误重试预算与能力检查继续复用现有 QwenProvider。

本模块不读取任何其他项目的密钥，也不内置 Base URL 或模型 ID。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from app.providers.base import ProtocolAdapter
from app.providers.exceptions import (
    AuthenticationError,
    InvalidRequestError,
    InvalidResponseError,
    ProviderConfigurationError,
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
    TokenUsage,
    ToolCall,
    ToolDefinition,
)

_ALLOWED_FINISH_REASONS: frozenset[str] = frozenset(
    {"stop", "length", "tool_calls", "content_filter", "error", "unknown"}
)
_USAGE_TOP_LEVEL_KEYS = frozenset({"prompt_tokens", "completion_tokens", "total_tokens"})


def _safe_message(payload: object) -> str:
    """只提取有限长度的平台错误信息，不回显完整响应体或请求头。"""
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


def _counter(raw: Mapping[str, Any], key: str) -> int | None:
    value = raw.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InvalidResponseError(f"usage.{key} 必须是非负整数")
    return int(value)


def _flatten_usage(value: object, prefix: str, out: dict[str, int], *, depth: int = 0) -> None:
    """把平台附加 Usage 明细扁平化为 int 字段，不参与主计数累加。"""
    if depth > 2 or not isinstance(value, Mapping):
        return
    for key, item in value.items():
        if not isinstance(key, str):
            continue
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(item, Mapping):
            _flatten_usage(item, name, out, depth=depth + 1)
        elif isinstance(item, int) and not isinstance(item, bool) and item >= 0:
            out[name] = item


class OpenAICompatibleProtocolAdapter(ProtocolAdapter):
    """千问平台已确认的 OpenAI Compatible 协议适配器。"""

    name = "openai_compatible"

    def __init__(
        self,
        *,
        parallel_tool_calls: bool = False,
        enable_thinking: bool = False,
        stream: bool = False,
    ) -> None:
        if stream:
            raise ProviderConfigurationError("当前 Provider 只实现非流式调用，stream 必须为 false")
        self._parallel_tool_calls = parallel_tool_calls
        self._enable_thinking = enable_thinking

    def build_headers(self, api_key: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def build_payload(
        self, request: LLMRequest, *, model: str, max_output_tokens: int
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [self._encode_message(message) for message in request.messages],
            "stream": False,
            "enable_thinking": self._enable_thinking,
            "max_tokens": max_output_tokens,
        }
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.tools:
            payload["tools"] = [self._encode_tool(tool) for tool in request.tools]
            payload["tool_choice"] = request.tool_choice or "auto"
            payload["parallel_tool_calls"] = self._parallel_tool_calls
        return payload

    @staticmethod
    def _encode_message(message: ChatMessage) -> dict[str, Any]:
        if message.role == "tool":
            # 按已确认协议只发送 role / tool_call_id / content；内容视为不可信数据。
            return {
                "role": "tool",
                "tool_call_id": message.tool_call_id,
                "content": message.content,
            }
        if message.role == "assistant":
            encoded: dict[str, Any] = {"role": "assistant", "content": message.content}
            if message.tool_calls:
                encoded["tool_calls"] = [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.name,
                            "arguments": json.dumps(
                                call.arguments,
                                ensure_ascii=False,
                                separators=(",", ":"),
                                default=str,
                            ),
                        },
                    }
                    for call in message.tool_calls
                ]
            return encoded
        encoded = {"role": message.role, "content": message.content}
        if message.name is not None:
            encoded["name"] = message.name
        return encoded

    @staticmethod
    def _encode_tool(tool: ToolDefinition) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            },
        }

    def parse_request_id(self, payload: object, headers: Mapping[str, str]) -> str | None:
        if isinstance(payload, Mapping):
            value = payload.get("id")
            if isinstance(value, str) and value:
                return value
        return headers.get("x-request-id") or headers.get("X-Request-Id") or None

    def parse_response(
        self,
        payload: object,
        *,
        headers: Mapping[str, str],
        request_id: str | None,
    ) -> LLMResponse:
        if not isinstance(payload, Mapping):
            raise InvalidResponseError("Chat Completions 响应必须是 JSON object")
        model = payload.get("model")
        if not isinstance(model, str) or not model:
            raise InvalidResponseError("Chat Completions 响应缺少 model")
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise InvalidResponseError("Chat Completions 响应缺少 choices")
        first = choices[0]
        if not isinstance(first, Mapping):
            raise InvalidResponseError("choices[0] 必须是 JSON object")
        message = first.get("message")
        if not isinstance(message, Mapping):
            raise InvalidResponseError("choices[0].message 必须是 JSON object")

        content = message.get("content")
        if content is not None and not isinstance(content, str):
            raise InvalidResponseError("choices[0].message.content 必须是字符串或 null")
        raw_calls = message.get("tool_calls") or []
        if not isinstance(raw_calls, list):
            raise InvalidResponseError("choices[0].message.tool_calls 必须是数组")
        tool_calls = [self._parse_tool_call(raw) for raw in raw_calls]
        ids = [call.id for call in tool_calls]
        if len(ids) != len(set(ids)):
            # 重复 ID 无法可靠关联工具结果；拒绝而不是猜测。
            raise InvalidResponseError("Chat Completions 响应包含重复的 tool_call id")

        response_id = payload.get("id")
        effective_request_id = request_id or (
            response_id if isinstance(response_id, str) and response_id else None
        )
        finish_reason = self._finish_reason(first.get("finish_reason"), bool(tool_calls))
        usage = self._usage(payload.get("usage"))
        try:
            return LLMResponse(
                model=model,
                request_id=effective_request_id,
                content=content,
                tool_calls=tool_calls,
                finish_reason=finish_reason,
                usage=usage,
            )
        except ValueError as exc:
            raise InvalidResponseError("Chat Completions 响应未通过校验") from exc

    def classify_http_error(
        self, status_code: int, payload: object, headers: Mapping[str, str]
    ) -> ProviderError:
        message = _safe_message(payload)
        if status_code in {401, 403}:
            return AuthenticationError(f"千问平台鉴权失败（HTTP {status_code}）")
        if status_code == 408:
            return ProviderTimeoutError("千问平台报告请求超时")
        if status_code == 429:
            return RateLimitError(
                "千问平台触发限流",
                retry_after_seconds=_safe_retry_after(headers),
            )
        if status_code in {400, 404, 409, 422}:
            return InvalidRequestError(f"千问平台拒绝请求: {message}")
        if status_code >= 500:
            return ProviderUnavailableError(f"千问平台不可用（HTTP {status_code}）")
        return InvalidResponseError(f"未预期的千问平台状态码（HTTP {status_code}）")

    def _parse_tool_call(self, raw: object) -> ToolCall:
        if not isinstance(raw, Mapping):
            raise InvalidResponseError("tool_call 必须是 JSON object")
        raw_type = raw.get("type")
        if raw_type is not None and raw_type != "function":
            raise InvalidResponseError("只支持 type=function 的工具调用")
        function = raw.get("function")
        if not isinstance(function, Mapping):
            raise InvalidResponseError("tool_call.function 必须是 JSON object")
        name = function.get("name")
        if not isinstance(name, str) or not name:
            raise InvalidResponseError("tool_call.function.name 缺失")

        raw_arguments = function.get("arguments", "{}")
        if isinstance(raw_arguments, str):
            try:
                arguments = json.loads(raw_arguments)
            except ValueError as exc:
                raise InvalidResponseError("tool_call.function.arguments 不是合法 JSON") from exc
            if not isinstance(arguments, dict):
                raise InvalidResponseError("tool_call.function.arguments 必须解码为 object")
        elif isinstance(raw_arguments, Mapping):
            # 兼容个别网关直接返回 object；仍按严格 object 校验。
            arguments = dict(raw_arguments)
        else:
            raise InvalidResponseError("tool_call.function.arguments 必须是 JSON 字符串或 object")

        raw_id = raw.get("id")
        if not isinstance(raw_id, str):
            raise InvalidResponseError("tool_call.id 缺失或不是字符串")
        if not raw_id or raw_id != raw_id.strip():
            raise InvalidResponseError("tool_call.id 为空或包含首尾空白")
        if len(raw_id) > 255:
            raise InvalidResponseError("tool_call.id 超过 255 个字符")
        try:
            return ToolCall(
                id=raw_id,
                name=name,
                arguments=arguments,
                id_generated=False,
            )
        except ValueError as exc:
            raise InvalidResponseError("tool_call 未通过校验") from exc

    @staticmethod
    def _finish_reason(raw: object, has_tool_calls: bool) -> FinishReason:
        if raw == "function_call":
            return "tool_calls"
        if isinstance(raw, str) and raw in _ALLOWED_FINISH_REASONS:
            return raw  # type: ignore[return-value]
        if has_tool_calls:
            return "tool_calls"
        # 未知或缺失 finish_reason 不得静默当作 stop。
        return "unknown"

    @staticmethod
    def _usage(raw: object) -> TokenUsage:
        if raw is None:
            return TokenUsage.unreported()
        if not isinstance(raw, Mapping):
            raise InvalidResponseError("usage 必须是 object 或 null")
        input_tokens = _counter(raw, "prompt_tokens")
        output_tokens = _counter(raw, "completion_tokens")
        total_tokens = _counter(raw, "total_tokens")
        if total_tokens is None and input_tokens is not None and output_tokens is not None:
            total_tokens = input_tokens + output_tokens
        if input_tokens is None and output_tokens is None and total_tokens is None:
            # 没有主计数时按“未上报”处理，绝不伪造为 0；附加明细不参与主计数。
            return TokenUsage.unreported()
        extra: dict[str, int] = {}
        for key, value in raw.items():
            if not isinstance(key, str) or key in _USAGE_TOP_LEVEL_KEYS:
                continue
            if isinstance(value, Mapping):
                _flatten_usage(value, key, extra)
            elif isinstance(value, int) and not isinstance(value, bool) and value >= 0:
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
