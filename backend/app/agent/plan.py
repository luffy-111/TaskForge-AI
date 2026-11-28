"""结构化执行计划 Schema 与 DAG 校验器（Batch 03-B）。

模型生成的内容一律视为不可信输入：本模块只接受严格 Pydantic 模型，拒绝未知
字段、可执行代码、风险/审批/预算覆盖字段，并在进入 Executor 之前完成 DAG、
工具白名单与参数 Schema 校验。
"""

from __future__ import annotations

import hashlib
import heapq
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.agent.errors import RuntimeErrorBase
from app.tools.exceptions import ToolValidationError
from app.tools.registry import ToolRegistry
from app.tools.schemas import ToolDefinition

STEP_ID_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
TOOL_NAME_PATTERN = r"^[a-z][a-z0-9_]{0,99}$"
MAX_PLAN_STEPS = 50
MAX_ACCEPTANCE_CRITERIA = 20
MAX_COMPLETION_CRITERIA = 20
MAX_NAME_CHARS = 200
MAX_DESCRIPTION_CHARS = 2000
MAX_CRITERIA_CHARS = 500
MAX_DEPENDENCIES = 50
MAX_TOOL_ARGS_BYTES = 16 * 1024
MAX_TOOL_ARGS_DEPTH = 8
MAX_PLAN_BYTES = 128 * 1024


def _json_size(value: Any) -> int:
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("计划数据必须是可序列化的 JSON") from exc
    return len(encoded)


def _json_depth(value: Any, depth: int = 0) -> int:
    if isinstance(value, Mapping):
        return max((_json_depth(item, depth + 1) for item in value.values()), default=depth)
    if isinstance(value, list):
        return max((_json_depth(item, depth + 1) for item in value), default=depth)
    return depth


class PlanStep(BaseModel):
    """计划中的一个逻辑步骤。没有执行所有者、租约或审批字段。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=STEP_ID_PATTERN)
    name: str = Field(min_length=1, max_length=MAX_NAME_CHARS)
    description: str = Field(min_length=1, max_length=MAX_DESCRIPTION_CHARS)
    tool_name: str | None = Field(default=None, pattern=TOOL_NAME_PATTERN)
    tool_args: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list, max_length=MAX_DEPENDENCIES)
    completion_criteria: list[str] = Field(default_factory=list, max_length=MAX_COMPLETION_CRITERIA)

    @field_validator("depends_on")
    @classmethod
    def _validate_dependencies(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("depends_on 不得包含重复的步骤 ID")
        for item in value:
            if re.fullmatch(STEP_ID_PATTERN, item) is None:
                raise ValueError(f"非法依赖步骤 ID: {item!r}")
        return value

    @field_validator("completion_criteria")
    @classmethod
    def _validate_criteria(cls, value: list[str]) -> list[str]:
        for item in value:
            if not item.strip():
                raise ValueError("完成条件不得为空字符串")
            if len(item) > MAX_CRITERIA_CHARS:
                raise ValueError("完成条件过长")
        return value

    @field_validator("tool_args")
    @classmethod
    def _validate_tool_args(cls, value: dict[str, Any]) -> dict[str, Any]:
        if _json_size(value) > MAX_TOOL_ARGS_BYTES:
            raise ValueError("工具参数超过大小限制")
        if _json_depth(value) > MAX_TOOL_ARGS_DEPTH:
            raise ValueError("工具参数嵌套过深")
        return value

    @model_validator(mode="after")
    def _validate_type_consistency(self) -> PlanStep:
        if self.tool_name is None and self.tool_args:
            raise ValueError("纯推理步骤不得携带工具参数")
        if self.tool_name is not None and not self.tool_args:
            # 注册工具可以为空参数，但显式空对象比缺失更清晰；此处不拒绝。
            pass
        return self

    @property
    def execution_type(self) -> Literal["tool", "reasoning"]:
        return "tool" if self.tool_name is not None else "reasoning"


class ExecutionPlan(BaseModel):
    """模型输出的执行计划；字段与冻结设计 §8.1 一致。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    steps: list[PlanStep] = Field(min_length=1, max_length=MAX_PLAN_STEPS)
    acceptance_criteria: list[str] = Field(min_length=1, max_length=MAX_ACCEPTANCE_CRITERIA)

    @field_validator("acceptance_criteria")
    @classmethod
    def _validate_acceptance(cls, value: list[str]) -> list[str]:
        for item in value:
            if not item.strip():
                raise ValueError("验收标准不得为空字符串")
            if len(item) > MAX_CRITERIA_CHARS:
                raise ValueError("验收标准过长")
        return value

    @model_validator(mode="after")
    def _validate_steps(self) -> ExecutionPlan:
        ids = [step.id for step in self.steps]
        if len(set(ids)) != len(ids):
            raise ValueError("计划步骤 ID 必须唯一")
        if _json_size(self.model_dump(mode="json")) > MAX_PLAN_BYTES:
            raise ValueError("计划超过大小限制")
        return self

    @property
    def step_map(self) -> dict[str, PlanStep]:
        return {step.id: step for step in self.steps}

    def step_index(self, step_id: str) -> int:
        for index, step in enumerate(self.steps):
            if step.id == step_id:
                return index
        raise KeyError(step_id)


class PlanValidationIssue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str
    path: str
    message: str


class PlanValidationError(RuntimeErrorBase):
    """结构化校验失败；不得执行任何工具。"""

    def __init__(self, issues: list[PlanValidationIssue]) -> None:
        self.issues = tuple(issues)
        summary = "; ".join(f"{issue.code}@{issue.path}: {issue.message}" for issue in issues[:5])
        super().__init__(summary or "计划校验失败")

    def as_state(self) -> list[dict[str, Any]]:
        return [issue.model_dump(mode="json") for issue in self.issues]


@dataclass(frozen=True)
class ValidatedPlan:
    plan: ExecutionPlan
    topological_order: tuple[str, ...]


class PlanValidator:
    """服务端计划校验器；模型通过 Schema 不代表通过业务校验。"""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        max_steps: int = MAX_PLAN_STEPS,
        allowed_risk_levels: frozenset[str] = frozenset({"low", "medium"}),
        allow_approval_required: bool = False,
        allow_external_side_effects: bool = False,
    ) -> None:
        self._registry = registry
        self._max_steps = max(1, min(max_steps, MAX_PLAN_STEPS))
        self._allowed_risk_levels = allowed_risk_levels
        self._allow_approval_required = allow_approval_required
        self._allow_external_side_effects = allow_external_side_effects

    def validate(self, plan: ExecutionPlan) -> ValidatedPlan:
        issues: list[PlanValidationIssue] = []
        steps = plan.steps
        if len(steps) > self._max_steps:
            issues.append(
                PlanValidationIssue(
                    code="too_many_steps",
                    path="steps",
                    message=f"步骤数 {len(steps)} 超过上限 {self._max_steps}",
                )
            )
        if not plan.acceptance_criteria:
            issues.append(
                PlanValidationIssue(
                    code="acceptance_criteria_empty",
                    path="acceptance_criteria",
                    message="验收标准不得为空",
                )
            )

        step_ids = [step.id for step in steps]
        step_id_set = set(step_ids)
        if len(step_id_set) != len(step_ids):
            issues.append(
                PlanValidationIssue(
                    code="duplicate_step_id",
                    path="steps",
                    message="计划步骤 ID 必须唯一",
                )
            )

        for index, step in enumerate(steps):
            self._validate_step(step, index, step_id_set, issues)

        topological_order = self._topological_order(steps, issues)
        if issues:
            raise PlanValidationError(issues)
        return ValidatedPlan(plan=plan, topological_order=tuple(topological_order))

    def _validate_step(
        self,
        step: PlanStep,
        index: int,
        step_ids: set[str],
        issues: list[PlanValidationIssue],
    ) -> None:
        base = f"steps[{index}]"
        for dependency in step.depends_on:
            if dependency == step.id:
                issues.append(
                    PlanValidationIssue(
                        code="self_dependency",
                        path=f"{base}.depends_on",
                        message="步骤不得依赖自身",
                    )
                )
            elif dependency not in step_ids:
                issues.append(
                    PlanValidationIssue(
                        code="missing_dependency",
                        path=f"{base}.depends_on",
                        message=f"依赖步骤不存在: {dependency}",
                    )
                )

        if step.tool_name is None:
            if step.tool_args:
                issues.append(
                    PlanValidationIssue(
                        code="reasoning_with_tool_args",
                        path=f"{base}.tool_args",
                        message="纯推理步骤不得携带工具参数",
                    )
                )
            return

        tool = self._registry.try_get(step.tool_name)
        if tool is None:
            issues.append(
                PlanValidationIssue(
                    code="unknown_tool",
                    path=f"{base}.tool_name",
                    message=f"工具未注册: {step.tool_name}",
                )
            )
            return
        definition = tool.definition
        self._validate_definition(definition, step, base, issues)
        try:
            tool.validate_params(step.tool_args)
        except ToolValidationError as exc:
            issues.append(
                PlanValidationIssue(
                    code="invalid_tool_args",
                    path=f"{base}.tool_args",
                    message=str(exc),
                )
            )

    def _validate_definition(
        self,
        definition: ToolDefinition,
        step: PlanStep,
        base: str,
        issues: list[PlanValidationIssue],
    ) -> None:
        if definition.requires_approval and not self._allow_approval_required:
            issues.append(
                PlanValidationIssue(
                    code="approval_required",
                    path=f"{base}.tool_name",
                    message="该工具需要人工审批，03-B 无审批执行链路，拒绝执行",
                )
            )
        if definition.has_external_side_effects and not self._allow_external_side_effects:
            issues.append(
                PlanValidationIssue(
                    code="external_side_effects_not_permitted",
                    path=f"{base}.tool_name",
                    message="03-B 不允许具有外部副作用的工具",
                )
            )
        if definition.risk_level not in self._allowed_risk_levels and not (
            definition.requires_approval and self._allow_approval_required
        ):
            issues.append(
                PlanValidationIssue(
                    code="risk_level_not_permitted",
                    path=f"{base}.tool_name",
                    message=f"工具风险等级 {definition.risk_level} 不允许自动执行",
                )
            )

    @staticmethod
    def _topological_order(steps: list[PlanStep], issues: list[PlanValidationIssue]) -> list[str]:
        """Kahn 拓扑排序；同时报告环。缺失依赖已单独报告，不参与排序。"""
        index_by_id = {step.id: index for index, step in enumerate(steps)}
        in_degree = {step.id: 0 for step in steps}
        dependents: dict[str, list[str]] = {step.id: [] for step in steps}
        for step in steps:
            for dependency in step.depends_on:
                if dependency == step.id or dependency not in index_by_id:
                    continue
                in_degree[step.id] += 1
                dependents[dependency].append(step.id)

        ready: list[tuple[int, str]] = [
            (index_by_id[step.id], step.id) for step in steps if in_degree[step.id] == 0
        ]
        heapq.heapify(ready)
        order: list[str] = []
        while ready:
            _, step_id = heapq.heappop(ready)
            order.append(step_id)
            for dependent in dependents[step_id]:
                in_degree[dependent] -= 1
                if in_degree[dependent] == 0:
                    heapq.heappush(ready, (index_by_id[dependent], dependent))

        if len(order) != len(steps):
            cycle_ids = sorted(step_id for step_id, degree in in_degree.items() if degree > 0)
            issues.append(
                PlanValidationIssue(
                    code="dependency_cycle",
                    path="steps",
                    message="计划存在循环依赖: " + ", ".join(cycle_ids),
                )
            )
        return order


def build_planned_logical_call_id(
    *,
    run_id: str,
    plan_version: int,
    step_logical_id: str,
    call_ordinal: int = 1,
) -> str:
    """稳定、Run 内唯一的计划调用 ID；绝不生成平台 ``tool_call_id``。"""
    if plan_version < 1:
        raise ValueError("plan_version 必须 >= 1")
    if call_ordinal < 1:
        raise ValueError("call_ordinal 必须 >= 1")
    seed = f"planned|{run_id}|{plan_version}|{step_logical_id}|{call_ordinal}"
    return "ptc-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:80]
