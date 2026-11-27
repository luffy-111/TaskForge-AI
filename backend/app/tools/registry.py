"""只读工具白名单注册表。

注册表只在启动时构建，运行期不允许模型或用户新增工具。名称查找只命中已注册
实例，绝不根据模型输出动态导入 Python 模块或执行任意代码。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel

from app.providers.schemas import ToolDefinition as ProviderToolDefinition
from app.tools.base import BaseTool
from app.tools.calculator import CalculatorTool
from app.tools.current_time import Clock, CurrentTimeTool
from app.tools.exceptions import ToolAlreadyRegistered, ToolNotFound
from app.tools.schemas import ToolDefinition


class ToolRegistry:
    def __init__(self, tools: Iterable[BaseTool] | None = None) -> None:
        self._tools: dict[str, BaseTool] = {}
        for tool in tools or ():
            self.register(tool)

    def register(self, tool: BaseTool) -> None:
        name = tool.definition.name
        if name in self._tools:
            raise ToolAlreadyRegistered(name)
        self._tools[name] = tool

    def get(self, name: str) -> BaseTool:
        tool = self._tools.get(name)
        if tool is None:
            raise ToolNotFound(name)
        return tool

    def try_get(self, name: str) -> BaseTool | None:
        return self._tools.get(name)

    def names(self) -> frozenset[str]:
        return frozenset(self._tools)

    def definitions(self) -> tuple[ToolDefinition, ...]:
        return tuple(tool.definition for tool in self._tools.values())

    def provider_definitions(self) -> list[ProviderToolDefinition]:
        """转换为 Provider 需要的 JSON Schema 工具定义。"""
        return [
            ProviderToolDefinition(
                name=definition.name,
                description=definition.description,
                parameters=definition.parameters_schema,
            )
            for definition in self.definitions()
        ]

    def validate_params(self, name: str, raw: Mapping[str, Any]) -> tuple[BaseTool, BaseModel]:
        tool = self.get(name)
        return tool, tool.validate_params(raw)


def build_default_registry(clock: Clock | None = None) -> ToolRegistry:
    """首版仅注册两个低风险、无外部写入副作用的工具。"""
    return ToolRegistry([CalculatorTool(), CurrentTimeTool(clock=clock)])
