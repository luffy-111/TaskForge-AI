"""Plan Schema、DAG Validator 与计划调用 ID 的单元测试。"""

from __future__ import annotations

import json

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from app.agent.plan import (
    MAX_PLAN_STEPS,
    ExecutionPlan,
    PlanStep,
    PlanValidationError,
    PlanValidator,
    build_planned_logical_call_id,
)
from app.tools.base import BaseTool
from app.tools.registry import ToolRegistry, build_default_registry
from app.tools.schemas import ToolContext, ToolDefinition, ToolResult


def _step(
    step_id: str = "step_one",
    *,
    tool_name: str | None = "calculator",
    tool_args: dict[str, object] | None = None,
    depends_on: list[str] | None = None,
    name: str = "步骤",
    description: str = "执行一个步骤",
) -> dict[str, object]:
    return {
        "id": step_id,
        "name": name,
        "description": description,
        "tool_name": tool_name,
        "tool_args": ({"expression": "1+1"} if tool_args is None else tool_args),
        "depends_on": depends_on or [],
        "completion_criteria": ["结果可用"],
    }


def _plan(*steps: dict[str, object]) -> ExecutionPlan:
    return ExecutionPlan(steps=steps or (_step(),), acceptance_criteria=["任务完成"])


def test_single_and_multi_step_plans_are_valid() -> None:
    single = _plan()
    assert len(single.steps) == 1
    assert single.steps[0].execution_type == "tool"

    multi = _plan(
        _step("step_one"),
        _step(
            "step_two",
            tool_name="get_current_time",
            tool_args={"timezone": "UTC"},
            depends_on=["step_one"],
        ),
    )
    assert [step.id for step in multi.steps] == ["step_one", "step_two"]


def test_plan_rejects_unknown_fields_and_model_control_fields() -> None:
    for forbidden in (
        "risk_level",
        "requires_approval",
        "budget",
        "timeout",
        "execution_owner",
        "lease_generation",
    ):
        with pytest.raises(ValidationError):
            ExecutionPlan.model_validate(
                {
                    "steps": [_step()],
                    "acceptance_criteria": ["ok"],
                    forbidden: "forbidden",
                }
            )
    with pytest.raises(ValidationError):
        PlanStep.model_validate({**_step(), "risk_level": "low"})


def test_plan_rejects_invalid_types_and_empty_values() -> None:
    with pytest.raises(ValidationError):
        ExecutionPlan.model_validate({"steps": "not-a-list", "acceptance_criteria": ["ok"]})
    with pytest.raises(ValidationError):
        ExecutionPlan.model_validate({"steps": [], "acceptance_criteria": ["ok"]})
    with pytest.raises(ValidationError):
        ExecutionPlan.model_validate({"steps": [_step()], "acceptance_criteria": []})
    with pytest.raises(ValidationError):
        PlanStep.model_validate({**_step("Bad-ID")})
    with pytest.raises(ValidationError):
        PlanStep.model_validate({**_step(tool_args={"expression": "1+1"}), "name": ""})


def test_plan_rejects_duplicate_step_ids() -> None:
    with pytest.raises(ValidationError):
        _plan(_step("same"), _step("same"))


def test_plan_rejects_oversized_inputs() -> None:
    with pytest.raises(ValidationError):
        _plan(*[_step(f"step_{index}") for index in range(MAX_PLAN_STEPS + 1)])
    with pytest.raises(ValidationError):
        PlanStep.model_validate({**_step(), "description": "x" * 2001})
    with pytest.raises(ValidationError):
        PlanStep.model_validate({**_step(), "tool_args": {"expression": "x" * (17 * 1024)}})
    with pytest.raises(ValidationError):
        ExecutionPlan(
            steps=[PlanStep(**_step())],
            acceptance_criteria=["x"] * 21,
        )


def test_reasoning_step_cannot_carry_tool_args() -> None:
    with pytest.raises(ValidationError):
        PlanStep.model_validate(
            {
                **_step(tool_name=None),
                "tool_args": {"expression": "1+1"},
            }
        )
    reasoning = PlanStep.model_validate({**_step("reason"), "tool_name": None, "tool_args": {}})
    assert reasoning.execution_type == "reasoning"


def test_plan_serialization_roundtrip() -> None:
    plan = _plan(_step())
    dumped = plan.model_dump(mode="json")
    json.dumps(dumped)
    assert ExecutionPlan.model_validate(dumped) == plan


def test_validator_accepts_a_valid_dag() -> None:
    registry = build_default_registry()
    plan = _plan(
        _step("step_one"),
        _step("step_two", depends_on=["step_one"]),
        _step("step_three", depends_on=["step_one"]),
    )
    validated = PlanValidator(registry).validate(plan)
    assert validated.topological_order == ("step_one", "step_two", "step_three")


def test_validator_rejects_self_dependency_and_cycle() -> None:
    registry = build_default_registry()
    with pytest.raises(PlanValidationError) as self_dep:
        PlanValidator(registry).validate(_plan(_step("a", depends_on=["a"])))
    assert {issue.code for issue in self_dep.value.issues} == {"self_dependency"}

    with pytest.raises(PlanValidationError) as cycle:
        PlanValidator(registry).validate(
            _plan(
                _step("a", depends_on=["c"]),
                _step("b", depends_on=["a"]),
                _step("c", depends_on=["b"]),
            )
        )
    assert "dependency_cycle" in {issue.code for issue in cycle.value.issues}


def test_validator_rejects_missing_dependency_and_unknown_tool() -> None:
    registry = build_default_registry()
    with pytest.raises(PlanValidationError) as missing:
        PlanValidator(registry).validate(_plan(_step("a", depends_on=["nope"])))
    assert "missing_dependency" in {issue.code for issue in missing.value.issues}

    with pytest.raises(PlanValidationError) as unknown:
        PlanValidator(registry).validate(_plan(_step("a", tool_name="not_registered")))
    assert "unknown_tool" in {issue.code for issue in unknown.value.issues}


def test_validator_rejects_invalid_tool_args() -> None:
    with pytest.raises(PlanValidationError) as exc:
        PlanValidator(build_default_registry()).validate(
            _plan(_step("a", tool_args={"wrong": "shape"}))
        )
    assert "invalid_tool_args" in {issue.code for issue in exc.value.issues}


def test_validator_rejects_step_limit_and_approval_tools() -> None:
    registry = _scripted_registry()
    plan = _plan(
        _step("a"),
        _step("b"),
    )
    with pytest.raises(PlanValidationError) as limit:
        PlanValidator(registry, max_steps=1).validate(plan)
    assert "too_many_steps" in {issue.code for issue in limit.value.issues}

    with pytest.raises(PlanValidationError) as approval:
        PlanValidator(registry).validate(_plan(_step("a", tool_name="approval_tool", tool_args={})))
    assert "approval_required" in {issue.code for issue in approval.value.issues}


def test_validator_rejects_external_side_effects_and_high_risk() -> None:
    registry = _scripted_registry()
    with pytest.raises(PlanValidationError) as external:
        PlanValidator(registry).validate(_plan(_step("a", tool_name="external_tool", tool_args={})))
    assert "external_side_effects_not_permitted" in {issue.code for issue in external.value.issues}

    with pytest.raises(PlanValidationError) as high_risk:
        PlanValidator(registry).validate(
            _plan(_step("a", tool_name="high_risk_tool", tool_args={}))
        )
    assert "risk_level_not_permitted" in {issue.code for issue in high_risk.value.issues}


def _scripted_registry() -> ToolRegistry:
    return ToolRegistry(
        [
            _StubTool("approval_tool", requires_approval=True),
            _StubTool("external_tool", has_external_side_effects=True),
            _StubTool("high_risk_tool", risk="high"),
        ]
    )


class _StubParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _StubTool(BaseTool):
    parameter_model = _StubParams

    def __init__(
        self,
        name: str,
        *,
        requires_approval: bool = False,
        has_external_side_effects: bool = False,
        risk: str = "low",
    ) -> None:
        self._definition = ToolDefinition(
            name=name,
            description="stub",
            parameters_schema=_StubParams.model_json_schema(),
            requires_approval=requires_approval,
            has_external_side_effects=has_external_side_effects,
            risk_level=risk,  # type: ignore[arg-type]
        )

    @property
    def definition(self) -> ToolDefinition:
        return self._definition

    async def execute(self, params: object, context: ToolContext) -> ToolResult:
        return ToolResult(outcome="succeeded", data={})


def test_planned_logical_call_id_is_stable_and_never_a_platform_id() -> None:
    first = build_planned_logical_call_id(
        run_id="run-1", plan_version=1, step_logical_id="step_one"
    )
    second = build_planned_logical_call_id(
        run_id="run-1", plan_version=1, step_logical_id="step_one"
    )
    assert first == second
    assert first.startswith("ptc-")
    assert len(first) <= 100
    assert first != build_planned_logical_call_id(
        run_id="run-2", plan_version=1, step_logical_id="step_one"
    )
    assert first != build_planned_logical_call_id(
        run_id="run-1", plan_version=2, step_logical_id="step_one"
    )
    with pytest.raises(ValueError):
        build_planned_logical_call_id(run_id="run-1", plan_version=0, step_logical_id="step_one")
