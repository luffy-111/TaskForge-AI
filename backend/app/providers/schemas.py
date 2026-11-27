"""Provider 中立的消息、请求、响应与 Tool Calling 数据结构。

这些模型是 Agent Runtime 与任意模型平台之间的边界：不包含数据库 ID、租约、
密钥或传输细节，平台适配器不得把平台私有结构泄漏到上层。
"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

FinishReason = Literal[
    "stop",
    "length",
    "tool_calls",
    "content_filter",
    "error",
    "unknown",
]
MessageRole = Literal["system", "user", "assistant", "tool"]
ToolChoice = Literal["auto", "none", "required"]


class TokenUsage(BaseModel):
    """平台实际返回的 Token 计数。

    ``usage_reported=False`` 表示平台没有提供 Usage；此时所有计数均为 ``None``，
    绝不能把“缺失”写成 0。``extra`` 只保存平台真实提供的附加计数。
    """

    model_config = ConfigDict(extra="forbid")

    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    usage_reported: bool = True
    extra: dict[str, int] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_usage(self) -> TokenUsage:
        counters = (self.input_tokens, self.output_tokens, self.total_tokens)
        if not self.usage_reported:
            if any(value is not None for value in counters) or self.extra:
                raise ValueError("未上报的 Usage 不得携带 Token 计数")
        elif all(value is None for value in counters):
            raise ValueError("已上报的 Usage 至少需要一个 Token 计数")
        if any(value < 0 for value in self.extra.values()):
            raise ValueError("Token 计数不得为负数")
        return self

    def total_or_none(self) -> int | None:
        """仅当输入与输出都已知时才推导总量，绝不凭空补零。"""
        if self.total_tokens is not None:
            return self.total_tokens
        if self.input_tokens is not None and self.output_tokens is not None:
            return self.input_tokens + self.output_tokens
        return None

    @classmethod
    def unreported(cls) -> TokenUsage:
        return cls(usage_reported=False)


class ToolCall(BaseModel):
    """从模型响应中解析出的工具调用。

    ``id`` 是平台在单次响应内用于关联工具结果的协议 ID，不是跨 Run 的全局唯一
    标识。已确认的 Chat Completions 协议要求平台返回非空 ``id``；生产适配器在
    缺失、空白或非法时拒绝响应，不得自行生成并回传协议 ID。``id_generated``
    仅供虚构测试协议使用，生产适配器必须保持 ``False``。
    """

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=255)
    name: str = Field(min_length=1, max_length=100)
    arguments: dict[str, Any] = Field(default_factory=dict)
    id_generated: bool = False


class ToolDefinition(BaseModel):
    """发送给模型的工具契约子集。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,99}$")
    description: str = Field(min_length=1, max_length=2000)
    parameters: dict[str, Any]
    strict: bool = True

    @model_validator(mode="after")
    def _require_object_schema(self) -> ToolDefinition:
        if self.parameters.get("type") != "object":
            raise ValueError("工具参数必须是 JSON object Schema")
        return self


class ChatMessage(BaseModel):
    """一条 Provider 中立的对话消息。"""

    model_config = ConfigDict(extra="forbid")

    role: MessageRole
    content: str | None = None
    name: str | None = Field(default=None, max_length=100)
    tool_call_id: str | None = Field(default=None, max_length=255)
    tool_calls: list[ToolCall] | None = None

    @model_validator(mode="after")
    def _validate_message(self) -> ChatMessage:
        if self.role == "tool":
            if not self.tool_call_id:
                raise ValueError("tool 消息必须携带 tool_call_id")
            if self.content is None:
                raise ValueError("tool 消息必须携带 content")
            if self.tool_calls:
                raise ValueError("tool 消息不得包含 tool_calls")
            return self
        if self.role != "assistant" and self.tool_calls:
            raise ValueError("只有 assistant 消息可以包含 tool_calls")
        if self.role == "assistant":
            if self.tool_call_id is not None:
                raise ValueError("assistant 消息不得携带 tool_call_id")
            if self.content is None and not self.tool_calls:
                raise ValueError("assistant 消息必须包含 content 或 tool_calls")
            return self
        # system / user
        if self.content is None:
            raise ValueError(f"{self.role} 消息必须携带 content")
        if self.tool_call_id is not None:
            raise ValueError(f"{self.role} 消息不得携带 tool_call_id")
        return self


class LLMRequest(BaseModel):
    """一次非流式聊天补全请求。"""

    model_config = ConfigDict(extra="forbid")

    messages: list[ChatMessage] = Field(min_length=1)
    tools: list[ToolDefinition] = Field(default_factory=list)
    tool_choice: ToolChoice | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_output_tokens: int | None = Field(default=None, ge=1)
    model: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _validate_tools(self) -> LLMRequest:
        names = [tool.name for tool in self.tools]
        if len(names) != len(set(names)):
            raise ValueError("工具定义名称必须唯一")
        if self.tool_choice is not None and not self.tools:
            raise ValueError("tool_choice 需要至少一个工具定义")
        return self


class ModelCapabilities(BaseModel):
    """由运维为具体模型与平台账号确认的能力声明。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tool_calling: bool
    parallel_tool_calls: bool = False
    structured_output: bool = False
    streaming: bool = False
    streaming_usage: bool = False
    max_output_tokens: int | None = Field(default=None, ge=1)


class LLMResponse(BaseModel):
    """一次非流式 assistant 响应。"""

    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1, max_length=200)
    request_id: str | None = Field(default=None, max_length=255)
    content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    finish_reason: FinishReason = "unknown"
    usage: TokenUsage = Field(default_factory=TokenUsage.unreported)

    @model_validator(mode="after")
    def _validate_response(self) -> LLMResponse:
        if self.finish_reason == "tool_calls" and not self.tool_calls:
            raise ValueError("finish_reason=tool_calls 需要至少一个工具调用")
        names = {call.id for call in self.tool_calls}
        if len(names) != len(self.tool_calls):
            raise ValueError("同一响应内的工具调用 ID 必须唯一")
        return self

    def assistant_message(self) -> ChatMessage:
        return ChatMessage(
            role="assistant",
            content=self.content,
            tool_calls=self.tool_calls or None,
        )


class ToolResponse(BaseModel):
    """准备回传给模型的工具结果。"""

    model_config = ConfigDict(extra="forbid")

    tool_call_id: str = Field(min_length=1, max_length=255)
    name: str = Field(min_length=1, max_length=100)
    content: str
    is_error: bool = False

    @model_validator(mode="after")
    def _validate_content(self) -> ToolResponse:
        if len(self.content.encode("utf-8")) > 1_048_576:
            raise ValueError("工具响应内容超过 1 MiB")
        return self

    def to_message(self) -> ChatMessage:
        return ChatMessage(
            role="tool",
            tool_call_id=self.tool_call_id,
            name=self.name,
            content=self.content,
        )


def tool_result_content(
    *,
    outcome: str,
    data: dict[str, Any] | None = None,
    error_type: str | None = None,
    error_message: str | None = None,
) -> str:
    """把工具结果序列化为不可信 JSON 内容，供 tool 消息使用。"""
    if outcome == "succeeded":
        payload: dict[str, Any] = {"outcome": outcome, "data": data}
    else:
        payload = {
            "outcome": outcome,
            "error": {"type": error_type, "message": error_message},
        }
    return json.dumps(payload, ensure_ascii=False, default=str, separators=(",", ":"))
