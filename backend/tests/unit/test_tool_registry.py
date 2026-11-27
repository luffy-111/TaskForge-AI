"""工具注册表、能力声明不可变性与 Provider Schema 转换测试。"""

from __future__ import annotations

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from app.tools.base import BaseTool
from app.tools.exceptions import (
    ToolAlreadyRegistered,
    ToolNotFound,
    ToolValidationError,
)
from app.tools.registry import ToolRegistry, build_default_registry
from app.tools.schemas import ToolContext, ToolDefinition, ToolResult


class _ApprovalParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: int = 0


class _ApprovalTool(BaseTool):
    parameter_model = _ApprovalParams

    def __init__(self) -> None:
        self._definition = ToolDefinition(
            name="needs_approval",
            description="测试用审批工具",
            parameters_schema=_ApprovalParams.model_json_schema(),
            risk_level="high",
            requires_approval=True,
        )

    @property
    def definition(self) -> ToolDefinition:
        return self._definition

    async def execute(self, params: BaseModel, context: ToolContext) -> ToolResult:
        raise AssertionError("审批工具在本轮绝不应被执行")


def test_default_registry_contains_only_two_low_risk_tools() -> None:
    registry = build_default_registry()
    assert registry.names() == frozenset({"calculator", "get_current_time"})
    for definition in registry.definitions():
        assert definition.risk_level == "low"
        assert definition.requires_approval is False
        assert definition.supports_idempotency is True
        assert definition.has_external_side_effects is False


def test_duplicate_registration_is_rejected() -> None:
    registry = build_default_registry()
    calculator = registry.get("calculator")
    with pytest.raises(ToolAlreadyRegistered):
        registry.register(calculator)


def test_unknown_tool_is_rejected_without_dynamic_import() -> None:
    registry = build_default_registry()
    with pytest.raises(ToolNotFound):
        registry.get("os_system")
    assert registry.try_get("os_system") is None


def test_parameter_validation_is_strict() -> None:
    registry = build_default_registry()
    with pytest.raises(ToolValidationError):
        registry.validate_params("calculator", {"expression": "1+1", "extra": True})
    with pytest.raises(ToolValidationError):
        registry.validate_params("calculator", {"expression": 123})
    with pytest.raises(ToolValidationError):
        registry.validate_params("get_current_time", {"timezone": ""})


def test_provider_definitions_carry_only_input_schema() -> None:
    registry = build_default_registry()
    definitions = registry.provider_definitions()
    names = {definition.name for definition in definitions}
    assert names == {"calculator", "get_current_time"}
    for definition in definitions:
        assert definition.parameters["type"] == "object"
        # 风险、审批、超时不会下发给模型，模型无法据此改变服务端策略。
        dumped = definition.model_dump()
        assert "risk_level" not in dumped
        assert "requires_approval" not in dumped


def test_definition_risk_cannot_be_mutated() -> None:
    registry = build_default_registry()
    definition = registry.get("calculator").definition
    with pytest.raises(ValidationError):
        definition.risk_level = "critical"  # type: ignore[misc]


def test_approval_definition_is_server_defined_and_ignores_model_fields() -> None:
    registry = ToolRegistry([_ApprovalTool()])
    tool, params = registry.validate_params("needs_approval", {"value": 1})
    assert tool.definition.requires_approval is True
    assert tool.definition.risk_level == "high"
    assert isinstance(params, _ApprovalParams)
    with pytest.raises(ToolValidationError):
        registry.validate_params("needs_approval", {"requires_approval": False})
