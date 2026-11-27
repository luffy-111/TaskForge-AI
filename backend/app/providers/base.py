"""Provider 与协议适配器契约。

``ProtocolAdapter`` 是唯一允许了解平台线上格式的组件。默认不注册任何具体
Adapter：千问平台的协议、端点与能力必须先经过确认，才能编写对应实现。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Any

from app.providers.exceptions import ProviderError
from app.providers.schemas import LLMRequest, LLMResponse, ModelCapabilities


class ProtocolAdapter(ABC):
    """把 Provider 中立模型转换为某个已确认线上协议，并反向解析。"""

    name: str = "abstract"

    @abstractmethod
    def build_headers(self, api_key: str) -> dict[str, str]:
        """返回已确认鉴权方式所需的请求头。"""

    @abstractmethod
    def build_payload(
        self, request: LLMRequest, *, model: str, max_output_tokens: int
    ) -> dict[str, Any]:
        """把请求序列化为平台 JSON 请求体。"""

    @abstractmethod
    def parse_request_id(self, payload: object, headers: Mapping[str, str]) -> str | None:
        """提取平台请求 ID 用于日志关联（平台提供时）。"""

    @abstractmethod
    def parse_response(
        self,
        payload: object,
        *,
        headers: Mapping[str, str],
        request_id: str | None,
    ) -> LLMResponse:
        """解析并校验成功响应。"""

    @abstractmethod
    def classify_http_error(
        self, status_code: int, payload: object, headers: Mapping[str, str]
    ) -> ProviderError:
        """把 HTTP 错误响应映射为分类后的 Provider 异常。"""


class BaseProvider(ABC):
    """异步、非流式模型 Provider 接口。"""

    @property
    @abstractmethod
    def model(self) -> str:
        """该 Provider 配置的默认模型 ID。"""

    @property
    @abstractmethod
    def capabilities(self) -> ModelCapabilities:
        """运维为该模型确认的能力声明。"""

    @abstractmethod
    async def chat_completion(self, request: LLMRequest) -> LLMResponse:
        """执行一次非流式聊天补全。"""

    @abstractmethod
    async def aclose(self) -> None:
        """释放 Provider 持有的传输资源。"""
