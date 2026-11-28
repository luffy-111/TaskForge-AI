"""千问平台的 HTTP 聊天 Provider。

Provider 本身与协议无关：已确认的 ``ProtocolAdapter`` 提供线上格式、鉴权头和
错误映射。由于本项目尚未确认千问协议，工厂默认不注册任何具体 Adapter。本模块
的传输、有界重试、错误分类、Usage 处理与能力校验均可通过测试 Adapter 完整
验证。

注意：这里没有内置 Base URL、鉴权 Header 或模型 ID；这些必须由配置显式提供。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, cast
from urllib.parse import urlparse

import httpx
from pydantic import SecretStr

from app.providers.base import AttemptGuard, AttemptPermit, BaseProvider, ProtocolAdapter
from app.providers.exceptions import (
    InvalidRequestError,
    InvalidResponseError,
    ProviderConfigurationError,
    ProviderError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RetryBudgetExhaustedError,
    UnsupportedCapabilityError,
    redact_provider_error,
)
from app.providers.schemas import LLMRequest, LLMResponse, ModelCapabilities

logger = logging.getLogger(__name__)

SleepFn = Callable[[float], Awaitable[None]]


def _validate_endpoint(base_url: str, chat_path: str) -> str:
    """端点完全来自显式配置；不猜测、不跟随用户输入、不允许内嵌凭据。"""
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ProviderConfigurationError("Provider Base URL 必须是绝对的 http(s) URL")
    if parsed.username is not None or parsed.password is not None:
        raise ProviderConfigurationError("Provider Base URL 不得内嵌凭据")
    if not chat_path.strip():
        raise ProviderConfigurationError("Provider 聊天路径不得为空")
    if "://" in chat_path:
        raise ProviderConfigurationError("Provider 聊天路径必须是相对路径")
    return base_url.rstrip("/") + "/" + chat_path.lstrip("/")


class QwenProvider(BaseProvider):
    """绑定一个已确认协议 Adapter 的有界重试 HTTP Provider。"""

    def __init__(
        self,
        *,
        adapter: ProtocolAdapter,
        api_key: SecretStr,
        base_url: str,
        chat_path: str,
        model: str,
        capabilities: ModelCapabilities,
        timeout_seconds: float = 60.0,
        max_retries: int = 3,
        max_output_tokens: int = 4096,
        retry_base_delay_seconds: float = 1.0,
        retry_max_delay_seconds: float = 30.0,
        http_client: httpx.AsyncClient | None = None,
        sleep: SleepFn | None = None,
    ) -> None:
        if not api_key.get_secret_value():
            raise ProviderConfigurationError("Provider API Key 未配置")
        if not model.strip():
            raise ProviderConfigurationError("Provider 模型 ID 未配置")
        if timeout_seconds <= 0:
            raise ProviderConfigurationError("Provider 超时必须 > 0")
        if max_retries < 0 or max_retries > 10:
            raise ProviderConfigurationError("Provider 最大重试次数必须在 0 到 10 之间")
        if max_output_tokens <= 0:
            raise ProviderConfigurationError("Provider 最大输出 Token 必须 > 0")
        if retry_base_delay_seconds < 0 or retry_max_delay_seconds < 0:
            raise ProviderConfigurationError("重试退避时间不得为负数")
        if capabilities.max_output_tokens is not None and (
            max_output_tokens > capabilities.max_output_tokens
        ):
            raise ProviderConfigurationError("配置的最大输出 Token 超过已确认的模型能力")

        self._adapter = adapter
        self._api_key = api_key
        self._model = model
        self._capabilities = capabilities
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._max_output_tokens = max_output_tokens
        self._retry_base_delay_seconds = retry_base_delay_seconds
        self._retry_max_delay_seconds = retry_max_delay_seconds
        self._sleep: SleepFn = sleep or asyncio.sleep
        self._url = _validate_endpoint(base_url, chat_path)
        self._client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds), follow_redirects=False
        )
        self._owns_client = http_client is None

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
        if request.tools and not self._capabilities.tool_calling:
            raise UnsupportedCapabilityError("配置模型尚未确认支持 Tool Calling")
        if request.tool_choice == "required" and not self._capabilities.tool_calling:
            raise UnsupportedCapabilityError("tool_choice=required 需要已确认的 Tool Calling 能力")

        model = request.model or self._model
        max_output_tokens = request.max_output_tokens or self._max_output_tokens
        if (
            self._capabilities.max_output_tokens is not None
            and max_output_tokens > self._capabilities.max_output_tokens
        ):
            raise InvalidRequestError("请求的最大输出 Token 超过已确认的模型能力")

        payload = self._adapter.build_payload(
            request, model=model, max_output_tokens=max_output_tokens
        )
        headers = self._adapter.build_headers(self._api_key.get_secret_value())
        attempts = self._max_retries + 1

        for attempt in range(1, attempts + 1):
            permit: AttemptPermit | None = None
            timeout_seconds = self._timeout_seconds
            if attempt_guard is not None:
                # 预算/期限/租约异常不是 ProviderError，绝不会进入下面的重试分支。
                permit = await attempt_guard.before_attempt(self._timeout_seconds)
                timeout_seconds = permit.timeout_seconds
            try:
                response = await self._attempt(payload, headers, timeout_seconds=timeout_seconds)
            except ProviderError as error:
                redact_provider_error(error, self._api_key.get_secret_value())
                if attempt_guard is not None and permit is not None:
                    # 请求已经发出；先确认实际尝试，再决定是否重试。
                    await attempt_guard.after_failed_attempt(permit, error)
                if not error.retryable:
                    raise
                if attempt >= attempts:
                    raise RetryBudgetExhaustedError(
                        f"Provider 请求在 {attempts} 次尝试后仍失败: {error.code}",
                        attempts=attempts,
                        last_error=error,
                    ) from error
                delay = self._retry_delay(attempt, error.retry_after_seconds)
                if permit is not None and permit.deadline_monotonic is not None:
                    remaining = permit.deadline_monotonic - time.monotonic()
                    delay = 0.0 if remaining <= 0 else min(delay, remaining)
                logger.warning(
                    "provider_retry",
                    extra={
                        "extra_fields": {
                            "provider": "qwen",
                            "attempt": attempt,
                            "max_attempts": attempts,
                            "error_code": error.code,
                            "delay_seconds": delay,
                        }
                    },
                )
                await self._sleep(delay)
            else:
                if attempt_guard is not None and permit is not None:
                    # 先持久化 Usage/确认；失败时不得重试同一 HTTP 请求。
                    await attempt_guard.after_attempt(
                        permit, response.usage, request_id=response.request_id
                    )
                return response

        raise InvalidResponseError("Provider 未返回响应")

    async def _attempt(
        self,
        payload: dict[str, Any],
        headers: dict[str, str],
        *,
        timeout_seconds: float,
    ) -> LLMResponse:
        """执行一次 HTTP 尝试；成功返回解析结果，失败抛出分类异常。"""
        try:
            response = await self._client.post(
                self._url,
                json=payload,
                headers=headers,
                timeout=timeout_seconds,
            )
        except httpx.TimeoutException:
            raise ProviderTimeoutError("Provider 请求超时") from None
        except httpx.HTTPError:
            raise ProviderUnavailableError("Provider 传输失败") from None

        body = self._safe_json(response)
        request_id = self._safe_request_id(body, response)
        if response.status_code >= 400:
            error = self._adapter.classify_http_error(response.status_code, body, response.headers)
            if error.status_code is None:
                error.status_code = response.status_code
            if error.request_id is None:
                error.request_id = request_id
            raise error

        if body is None:
            raise InvalidResponseError("Provider 成功响应不是合法 JSON")
        try:
            return self._adapter.parse_response(
                body, headers=response.headers, request_id=request_id
            )
        except ProviderError:
            raise
        except Exception as exc:
            raise InvalidResponseError("Provider 响应不符合已确认的协议 Schema") from exc

    def _retry_delay(self, attempt: int, retry_after: float | None) -> float:
        if retry_after is not None and retry_after > 0:
            delay: float = min(retry_after, self._retry_max_delay_seconds)
            return delay
        backoff: float = self._retry_base_delay_seconds * float(2 ** (attempt - 1))
        return min(backoff, self._retry_max_delay_seconds)

    def _safe_request_id(self, body: object | None, response: httpx.Response) -> str | None:
        try:
            return self._adapter.parse_request_id(body, response.headers)
        except Exception:
            return None

    @staticmethod
    def _safe_json(response: httpx.Response) -> object | None:
        try:
            return cast(object | None, response.json())
        except ValueError:
            return None

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
