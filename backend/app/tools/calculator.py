"""确定性计算器工具。

安全边界：只解析 AST 白名单节点，绝不使用 eval/exec，也不执行属性访问、函数
调用、导入、文件或 Shell。所有资源消耗都受长度、节点数、深度、指数与数值范围
限制。浮点运算遵循 IEEE-754 double，不宣称财务级精确计算。
"""

from __future__ import annotations

import ast
import math

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.tools.base import BaseTool
from app.tools.schemas import ToolContext, ToolDefinition, ToolResult

MAX_EXPRESSION_LENGTH = 256
MAX_AST_NODES = 100
MAX_AST_DEPTH = 20
MAX_EXPONENT = 100
MAX_ABS_VALUE = 1e12

_ALLOWED_BINARY = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow)
_ALLOWED_UNARY = (ast.UAdd, ast.USub)


class CalculatorParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expression: str = Field(min_length=1, max_length=MAX_EXPRESSION_LENGTH)

    @field_validator("expression")
    @classmethod
    def _reject_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("expression must not be blank")
        return stripped


class _EvaluationError(Exception):
    def __init__(self, error_type: str, message: str) -> None:
        self.error_type = error_type
        self.message = message
        super().__init__(message)


def _check_number(value: object) -> int | float:
    """拒绝布尔、复数和超范围/非有限数值。"""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _EvaluationError("unsupported_value", "expression produced a non-numeric value")
    if isinstance(value, float):
        if not math.isfinite(value):
            raise _EvaluationError("non_finite_result", "result is not finite")
        if abs(value) > MAX_ABS_VALUE:
            raise _EvaluationError("result_too_large", "result exceeds the numeric limit")
    elif abs(value) > MAX_ABS_VALUE:
        raise _EvaluationError("result_too_large", "result exceeds the numeric limit")
    return value


def _evaluate(node: ast.AST, depth: int) -> int | float:
    if depth > MAX_AST_DEPTH:
        raise _EvaluationError("depth_exceeded", "expression nesting is too deep")

    if isinstance(node, ast.Expression):
        return _evaluate(node.body, depth + 1)

    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, int | float):
            raise _EvaluationError("unsupported_literal", "only numeric literals are allowed")
        return _check_number(node.value)

    if isinstance(node, ast.UnaryOp):
        if not isinstance(node.op, _ALLOWED_UNARY):
            raise _EvaluationError("unsupported_operator", "unary operator is not allowed")
        operand = _evaluate(node.operand, depth + 1)
        return _check_number(-operand if isinstance(node.op, ast.USub) else +operand)

    if isinstance(node, ast.BinOp):
        if not isinstance(node.op, _ALLOWED_BINARY):
            raise _EvaluationError("unsupported_operator", "binary operator is not allowed")
        left = _evaluate(node.left, depth + 1)
        right = _evaluate(node.right, depth + 1)

        if isinstance(node.op, ast.Pow):
            if isinstance(right, float):
                raise _EvaluationError("unsupported_exponent", "exponent must be an integer")
            if abs(right) > MAX_EXPONENT:
                raise _EvaluationError("exponent_too_large", "exponent exceeds the limit")
            if left == 0 and right < 0:
                raise _EvaluationError(
                    "division_by_zero", "zero cannot be raised to a negative power"
                )
            try:
                return _check_number(left**right)
            except OverflowError as exc:
                raise _EvaluationError("result_too_large", "result overflows") from exc

        try:
            if isinstance(node.op, ast.Add):
                return _check_number(left + right)
            if isinstance(node.op, ast.Sub):
                return _check_number(left - right)
            if isinstance(node.op, ast.Mult):
                return _check_number(left * right)
            if isinstance(node.op, ast.Div):
                return _check_number(left / right)
            if isinstance(node.op, ast.FloorDiv):
                return _check_number(left // right)
            if isinstance(node.op, ast.Mod):
                return _check_number(left % right)
        except ZeroDivisionError as exc:
            raise _EvaluationError("division_by_zero", "division by zero") from exc
        except OverflowError as exc:
            raise _EvaluationError("result_too_large", "result overflows") from exc

    raise _EvaluationError("unsupported_expression", "expression contains a forbidden construct")


def _format_display(value: int | float) -> str:
    return str(value) if isinstance(value, int) else repr(value)


class CalculatorTool(BaseTool):
    """纯函数计算器；只支持白名单算术运算。"""

    parameter_model = CalculatorParams

    def __init__(self) -> None:
        self._definition = ToolDefinition(
            name="calculator",
            description=(
                "Evaluate a deterministic arithmetic expression using numbers, "
                "parentheses and the operators + - * / // % ** (integer exponents only)."
            ),
            parameters_schema=CalculatorParams.model_json_schema(),
            returns_schema={
                "type": "object",
                "properties": {
                    "expression": {"type": "string"},
                    "value": {"type": ["number", "integer"]},
                    "value_type": {"type": "string", "enum": ["int", "float"]},
                    "display": {"type": "string"},
                },
                "required": ["expression", "value", "value_type", "display"],
            },
            risk_level="low",
            timeout_seconds=2,
            supports_idempotency=True,
            requires_approval=False,
            has_external_side_effects=False,
            max_retries=3,
            version="1.0.0",
        )

    @property
    def definition(self) -> ToolDefinition:
        return self._definition

    async def execute(self, params: BaseModel, context: ToolContext) -> ToolResult:
        if not isinstance(params, CalculatorParams):
            raise TypeError("calculator 参数类型不正确")
        expression = params.expression
        try:
            tree = ast.parse(expression, mode="eval")
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            return ToolResult(
                outcome="failed",
                error_type="invalid_expression",
                error_message="expression is not valid arithmetic syntax",
            )

        node_count = sum(1 for _ in ast.walk(tree))
        if node_count > MAX_AST_NODES:
            return ToolResult(
                outcome="failed",
                error_type="expression_too_complex",
                error_message="expression has too many syntax nodes",
            )

        try:
            value = _evaluate(tree, 0)
        except _EvaluationError as exc:
            return ToolResult(
                outcome="failed",
                error_type=exc.error_type,
                error_message=exc.message,
            )
        except RecursionError:
            return ToolResult(
                outcome="failed",
                error_type="depth_exceeded",
                error_message="expression nesting is too deep",
            )

        value_type = "int" if isinstance(value, int) else "float"
        return ToolResult(
            outcome="succeeded",
            data={
                "expression": expression,
                "value": value,
                "value_type": value_type,
                "display": _format_display(value),
                "precision": "exact_integer" if value_type == "int" else "float64",
            },
        )
