"""Provider 错误分类与明确的重试语义。

认证失败、请求非法与能力不支持绝不重试；限流、超时与平台不可用可以重试，
但必须受有界尝试预算约束，因为重试可能产生额外 Token 费用。错误消息由本模块
构造，绝不回显 API Key 或原始请求头。
"""

from __future__ import annotations


class ProviderError(Exception):
    """模型 Provider 异常基类。"""

    retryable: bool = False
    code: str = "provider_error"

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        request_id: str | None = None,
        retry_after_seconds: float | None = None,
    ) -> None:
        self.message = message
        self.status_code = status_code
        self.request_id = request_id
        self.retry_after_seconds = retry_after_seconds
        super().__init__(message)


class ProviderConfigurationError(ProviderError):
    """配置缺失、互相矛盾，或平台协议 Adapter 尚未确认。"""

    code = "provider_configuration_error"


class AuthenticationError(ProviderError):
    """401/403：凭据被拒绝，绝不重试。"""

    code = "authentication_error"


class RateLimitError(ProviderError):
    """429：平台要求降低请求频率。"""

    retryable = True
    code = "rate_limit_error"


class ProviderTimeoutError(ProviderError):
    """连接、读取或写入超时。"""

    retryable = True
    code = "provider_timeout"


class ProviderUnavailableError(ProviderError):
    """5xx 或传输层故障。"""

    retryable = True
    code = "provider_unavailable"


class InvalidRequestError(ProviderError):
    """400/422：请求对该平台或模型非法。"""

    code = "invalid_request"


class InvalidResponseError(ProviderError):
    """平台响应不符合已确认的协议 Schema。"""

    code = "invalid_response"


class UnsupportedCapabilityError(ProviderError):
    """请求需要尚未为该模型确认的能力。"""

    code = "unsupported_capability"


class RetryBudgetExhaustedError(ProviderError):
    """可重试错误在有界尝试预算耗尽后仍未恢复。"""

    code = "retry_budget_exhausted"

    def __init__(self, message: str, *, attempts: int, last_error: ProviderError) -> None:
        self.attempts = attempts
        self.last_error = last_error
        super().__init__(
            message,
            status_code=last_error.status_code,
            request_id=last_error.request_id,
            retry_after_seconds=last_error.retry_after_seconds,
        )


def _redact_text(message: str, secret: str) -> str:
    if not secret:
        return message
    return message.replace(secret, "[REDACTED]")


def redact_provider_error(error: ProviderError, secret: str) -> ProviderError:
    """在异常离开 Provider 前移除可能被平台回显的 API Key。"""
    if secret and secret in error.message:
        error.message = _redact_text(error.message, secret)
        error.args = (error.message,)
    return error
