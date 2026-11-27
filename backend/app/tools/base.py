"""工具抽象基类与参数校验契约。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Any, ClassVar

from pydantic import BaseModel, ValidationError

from app.tools.exceptions import ToolValidationError
from app.tools.schemas import ToolContext, ToolDefinition, ToolResult


def format_validation_errors(exc: ValidationError) -> str:
    """只输出字段位置与错误信息，不回显模型提供的完整参数值。"""
    parts: list[str] = []
    for error in exc.errors(include_input=False, include_url=False):
        location = ".".join(str(item) for item in error.get("loc", ()))
        message = str(error.get("msg", "invalid value"))
        parts.append(f"{location or '<root>'}: {message}")
    return "; ".join(parts) or "参数校验失败"


class BaseTool(ABC):
    """所有工具的基类。

    每个工具必须绑定一个严格的 Pydantic 参数模型；模型数据只作为不可信输入
    校验，不得把模型输出中的风险等级、审批要求等能力字段传回注册表。
    """

    parameter_model: ClassVar[type[BaseModel]]

    @property
    @abstractmethod
    def definition(self) -> ToolDefinition:
        """返回服务端注册时确定的能力声明。"""

    @abstractmethod
    async def execute(self, params: BaseModel, context: ToolContext) -> ToolResult:
        """执行工具；params 必须已经通过 ``validate_params``。"""

    def validate_params(self, raw: Mapping[str, Any]) -> BaseModel:
        try:
            return self.parameter_model.model_validate(dict(raw))
        except ValidationError as exc:
            raise ToolValidationError(format_validation_errors(exc)) from exc
