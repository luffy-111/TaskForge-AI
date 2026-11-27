"""Provider 构建与配置诊断。

已确认的 ``openai_compatible`` 协议在此登记真实 Adapter；其他未确认协议仍然
关闭式失败。FakeProtocolAdapter 绝不登记为生产默认协议。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx

from app.core.config import Settings
from app.providers.base import ProtocolAdapter
from app.providers.exceptions import ProviderConfigurationError
from app.providers.openai_compatible import OpenAICompatibleProtocolAdapter
from app.providers.qwen import QwenProvider
from app.providers.schemas import ModelCapabilities


def _build_openai_compatible(settings: Settings) -> ProtocolAdapter:
    return OpenAICompatibleProtocolAdapter(
        parallel_tool_calls=settings.qwen_parallel_tool_calls,
        enable_thinking=False,
        stream=False,
    )


# 只有协议被确认且 Adapter 实现完成后，才在此登记。
_CONFIRMED_ADAPTERS: dict[str, Callable[[Settings], ProtocolAdapter]] = {
    "openai_compatible": _build_openai_compatible,
}

SleepFn = Callable[[float], Awaitable[None]]


@dataclass(frozen=True)
class ProviderConfigurationStatus:
    enabled: bool
    missing: tuple[str, ...]
    protocol: str
    adapter_available: bool
    ready: bool
    reason: str | None = None


def provider_configuration_status(settings: Settings) -> ProviderConfigurationStatus:
    """只返回变量名与原因，不返回任何配置值或密钥。"""
    missing: list[str] = []
    if not settings.qwen_enabled:
        missing.append("TASKFORGE_QWEN_ENABLED")
    if not settings.qwen_api_protocol.strip():
        missing.append("TASKFORGE_QWEN_API_PROTOCOL")
    if not settings.qwen_base_url.strip():
        missing.append("TASKFORGE_QWEN_BASE_URL")
    if not settings.qwen_chat_path.strip():
        missing.append("TASKFORGE_QWEN_CHAT_PATH")
    if not settings.qwen_api_key.get_secret_value():
        missing.append("TASKFORGE_QWEN_API_KEY")
    if not settings.qwen_model.strip():
        missing.append("TASKFORGE_QWEN_MODEL")
    if settings.qwen_tool_calling is None:
        missing.append("TASKFORGE_QWEN_TOOL_CALLING")

    adapter_available = settings.qwen_api_protocol in _CONFIRMED_ADAPTERS
    reason: str | None = None
    if settings.qwen_api_protocol and not adapter_available:
        reason = (
            "尚未实现已确认的协议 Adapter："
            f"TASKFORGE_QWEN_API_PROTOCOL={settings.qwen_api_protocol!r}"
        )
    return ProviderConfigurationStatus(
        enabled=settings.qwen_enabled,
        missing=tuple(missing),
        protocol=settings.qwen_api_protocol,
        adapter_available=adapter_available,
        ready=not missing and adapter_available,
        reason=reason,
    )


def build_provider(
    settings: Settings,
    *,
    adapter: ProtocolAdapter | None = None,
    http_client: httpx.AsyncClient | None = None,
    sleep: SleepFn | None = None,
) -> QwenProvider:
    """构建已配置的 Provider，否则关闭式失败。

    ``adapter`` 仅用于测试注入确定性协议；它不是让模型输出或用户输入选择
    协议的手段。
    """
    status = provider_configuration_status(settings)
    if status.missing:
        raise ProviderConfigurationError(
            "千问 Provider 配置不完整，缺失: " + ", ".join(status.missing)
        )

    effective_adapter = adapter
    if effective_adapter is None:
        factory = _CONFIRMED_ADAPTERS.get(settings.qwen_api_protocol)
        if factory is None:
            raise ProviderConfigurationError(status.reason or "没有可用的已确认协议 Adapter")
        effective_adapter = factory(settings)

    capabilities = ModelCapabilities(
        tool_calling=bool(settings.qwen_tool_calling),
        parallel_tool_calls=settings.qwen_parallel_tool_calls,
        max_output_tokens=settings.qwen_max_output_tokens,
    )
    return QwenProvider(
        adapter=effective_adapter,
        api_key=settings.qwen_api_key,
        base_url=settings.qwen_base_url,
        chat_path=settings.qwen_chat_path,
        model=settings.qwen_model,
        capabilities=capabilities,
        timeout_seconds=settings.qwen_timeout_seconds,
        max_retries=settings.qwen_max_retries,
        max_output_tokens=settings.qwen_max_output_tokens,
        http_client=http_client,
        sleep=sleep,
    )
