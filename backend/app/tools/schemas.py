"""工具层数据结构：工具契约、调用上下文与执行结果。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ToolOutcome = Literal["succeeded", "failed", "uncertain"]
ToolRisk = Literal["low", "medium", "high", "critical"]


class ToolDefinition(BaseModel):
    """服务端注册时确定的工具能力快照。

    风险等级、审批要求、超时和幂等能力只能由注册端声明，模型输出无法修改。
    因此该模型设为 frozen，并在注册表中以副本形式对外提供。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,99}$")
    description: str = Field(min_length=1, max_length=2000)
    parameters_schema: dict[str, Any]
    returns_schema: dict[str, Any] | None = None
    risk_level: ToolRisk = "low"
    timeout_seconds: int = Field(default=60, ge=1, le=300)
    supports_idempotency: bool = True
    requires_approval: bool = False
    # 本轮只允许无外部写入副作用的工具；该声明由注册端设置，模型无法覆盖。
    has_external_side_effects: bool = False
    max_retries: int = Field(default=3, ge=0, le=10)
    version: str = Field(default="1.0.0", pattern=r"^\d+\.\d+\.\d+$")

    @model_validator(mode="after")
    def _require_object_schema(self) -> ToolDefinition:
        if self.parameters_schema.get("type") != "object":
            raise ValueError("工具参数 Schema 必须是 JSON object")
        return self


class ToolResult(BaseModel):
    """一次工具执行的语义结果。

    ``uncertain`` 表示结果未知，不能与 ``failed`` 合并；调用方不得把未知结果
    当作确定失败并自动重试非幂等工具。
    """

    model_config = ConfigDict(extra="forbid")

    outcome: ToolOutcome
    data: dict[str, Any] | None = None
    error_type: str | None = Field(default=None, max_length=100)
    error_message: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_outcome_payload(self) -> ToolResult:
        if self.outcome == "succeeded" and self.error_type is not None:
            raise ValueError("成功结果不得携带 error_type")
        if self.outcome != "succeeded" and self.error_type is None:
            raise ValueError("失败或未知结果必须携带 error_type")
        return self


@dataclass(frozen=True)
class ToolContext:
    """执行工具所需的最小不可变上下文；不包含租约、密钥或数据库会话。"""

    task_id: str
    run_id: str
    user_id: str
    step_logical_id: str
    attempt_number: int = 1
