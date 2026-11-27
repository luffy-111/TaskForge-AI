"""Calculator 安全边界与数值语义测试。"""

from __future__ import annotations

import pytest

from app.tools.calculator import CalculatorTool
from app.tools.exceptions import ToolValidationError
from app.tools.schemas import ToolContext, ToolResult

CTX = ToolContext(
    task_id="task",
    run_id="run",
    user_id="user",
    step_logical_id="step_1",
)


async def _calculate(expression: str) -> ToolResult:
    tool = CalculatorTool()
    params = tool.validate_params({"expression": expression})
    return await tool.execute(params, CTX)


async def test_normal_arithmetic() -> None:
    result = await _calculate("(128 * 36) + 579")
    assert result.outcome == "succeeded"
    assert result.data is not None
    assert result.data["value"] == 5187
    assert result.data["value_type"] == "int"
    assert result.data["expression"] == "(128 * 36) + 579"


async def test_parentheses_and_precedence() -> None:
    assert (await _calculate("2 + 3 * 4")).data["value"] == 14  # type: ignore[index]
    assert (await _calculate("(2 + 3) * 4")).data["value"] == 20  # type: ignore[index]


async def test_negative_numbers_and_unary_operators() -> None:
    assert (await _calculate("-5 + 2")).data["value"] == -3  # type: ignore[index]
    assert (await _calculate("--5")).data["value"] == 5  # type: ignore[index]
    assert (await _calculate("3 * -2")).data["value"] == -6  # type: ignore[index]


async def test_division_floor_division_and_modulo() -> None:
    assert (await _calculate("10 / 4")).data["value"] == 2.5  # type: ignore[index]
    assert (await _calculate("10 // 4")).data["value"] == 2  # type: ignore[index]
    assert (await _calculate("10 % 4")).data["value"] == 2  # type: ignore[index]


async def test_integer_exponent_and_negative_exponent() -> None:
    assert (await _calculate("2 ** 10")).data["value"] == 1024  # type: ignore[index]
    assert (await _calculate("2 ** -1")).data["value"] == 0.5  # type: ignore[index]


async def test_float_precision_is_explicitly_float64() -> None:
    result = await _calculate("1 / 3")
    assert result.data is not None
    assert result.data["value_type"] == "float"
    assert result.data["precision"] == "float64"
    assert result.data["value"] == 1 / 3


@pytest.mark.parametrize("expression", ["1/0", "1//0", "1%0", "0**-1"])
async def test_division_by_zero_is_a_structured_failure(expression: str) -> None:
    result = await _calculate(expression)
    assert result.outcome == "failed"
    assert result.error_type == "division_by_zero"


@pytest.mark.parametrize("expression", ["1+", "(", "1 2", "2 +"])
async def test_invalid_syntax_is_a_structured_failure(expression: str) -> None:
    result = await _calculate(expression)
    assert result.outcome == "failed"
    assert result.error_type == "invalid_expression"


@pytest.mark.parametrize(
    "expression",
    [
        "__import__('os')",
        "open('x')",
        "(1).real",
        "x + 1",
        "[1, 2]",
        "1 < 2",
        "lambda: 1",
        "1 if 2 else 3",
        "foo.bar",
    ],
)
async def test_forbidden_python_constructs_are_rejected(expression: str) -> None:
    result = await _calculate(expression)
    assert result.outcome == "failed"
    assert result.error_type in {"unsupported_expression", "unsupported_literal"}


async def test_boolean_literal_is_rejected() -> None:
    result = await _calculate("True")
    assert result.outcome == "failed"
    assert result.error_type == "unsupported_literal"


async def test_long_input_is_rejected_by_schema() -> None:
    tool = CalculatorTool()
    with pytest.raises(ToolValidationError):
        tool.validate_params({"expression": "1+" * 200})


async def test_ast_depth_limit() -> None:
    # 括号不产生 AST 节点；使用嵌套一元负号验证递归深度上限。
    expression = "-" * 30 + "1"
    result = await _calculate(expression)
    assert result.outcome == "failed"
    assert result.error_type == "depth_exceeded"


async def test_ast_node_limit() -> None:
    expression = "+".join(["1"] * 60)
    result = await _calculate(expression)
    assert result.outcome == "failed"
    assert result.error_type == "expression_too_complex"


async def test_large_literal_and_large_result_are_rejected() -> None:
    assert (await _calculate("1e13")).error_type == "result_too_large"
    assert (await _calculate("1e12 * 10")).error_type == "result_too_large"
    assert (await _calculate("10 ** 100")).error_type == "result_too_large"


async def test_exponent_scale_limit() -> None:
    assert (await _calculate("2 ** 101")).error_type == "exponent_too_large"
    assert (await _calculate("9 ** 9 ** 9")).error_type == "exponent_too_large"
    result = await _calculate("(-8) ** (1/3)")
    assert result.error_type == "unsupported_exponent"


async def test_non_finite_results_are_rejected() -> None:
    assert (await _calculate("1e309")).error_type == "non_finite_result"
    assert (await _calculate("1e12 * 1e12")).error_type == "result_too_large"


async def test_expression_is_echoed_but_not_executed() -> None:
    result = await _calculate("1 + 1")
    assert result.data is not None
    assert result.data["display"] == "2"
    assert "eval" not in result.data
