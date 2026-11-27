"""Provider 抽象、千问 HTTP 适配器与确定性测试替身。"""

from app.providers.base import BaseProvider, ProtocolAdapter
from app.providers.exceptions import (
    AuthenticationError,
    InvalidRequestError,
    InvalidResponseError,
    ProviderConfigurationError,
    ProviderError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RateLimitError,
    RetryBudgetExhaustedError,
    UnsupportedCapabilityError,
)
from app.providers.factory import (
    ProviderConfigurationStatus,
    build_provider,
    provider_configuration_status,
)
from app.providers.openai_compatible import OpenAICompatibleProtocolAdapter
from app.providers.qwen import QwenProvider
from app.providers.schemas import (
    ChatMessage,
    FinishReason,
    LLMRequest,
    LLMResponse,
    ModelCapabilities,
    TokenUsage,
    ToolCall,
    ToolDefinition,
    ToolResponse,
)

__all__ = [
    "AuthenticationError",
    "BaseProvider",
    "ChatMessage",
    "FinishReason",
    "InvalidRequestError",
    "InvalidResponseError",
    "LLMRequest",
    "LLMResponse",
    "ModelCapabilities",
    "OpenAICompatibleProtocolAdapter",
    "ProtocolAdapter",
    "ProviderConfigurationError",
    "ProviderConfigurationStatus",
    "ProviderError",
    "ProviderTimeoutError",
    "ProviderUnavailableError",
    "QwenProvider",
    "RateLimitError",
    "RetryBudgetExhaustedError",
    "TokenUsage",
    "ToolCall",
    "ToolDefinition",
    "ToolResponse",
    "UnsupportedCapabilityError",
    "build_provider",
    "provider_configuration_status",
]
