"""Batch 03-B 有界执行保护。

这不是 03-C 的完整持久化全局预算体系：只提供有限的模型请求、步骤、工具调用
与 Token 上限，以及 LangGraph 递归硬上限。节点在执行前读取这些上限；任何上限
都不得由模型输出修改。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.agent.state import ExecutionBudget, TokenUsage
from app.core.config import Settings

BudgetReason = str | None


def build_execution_budget(settings: Settings) -> ExecutionBudget:
    return ExecutionBudget(
        max_tokens=settings.max_tokens,
        max_time_seconds=settings.task_timeout_seconds,
        max_replans=settings.max_replans,
        max_steps=settings.max_steps,
        max_llm_calls=settings.max_llm_calls,
        max_tool_calls=settings.max_tool_calls,
        max_tool_calls_per_step=settings.max_tool_calls_per_step,
    )


@dataclass(frozen=True)
class GraphLimits:
    """Graph 级硬上限；与 State 中冻结的执行预算互为补充。"""

    max_steps: int
    max_llm_calls: int
    max_tool_calls: int
    max_tool_calls_per_step: int
    max_tokens: int
    graph_recursion_limit: int
    step_timeout_seconds: float

    @classmethod
    def from_settings(cls, settings: Settings) -> GraphLimits:
        return cls(
            max_steps=settings.max_steps,
            max_llm_calls=settings.max_llm_calls,
            max_tool_calls=settings.max_tool_calls,
            max_tool_calls_per_step=settings.max_tool_calls_per_step,
            max_tokens=settings.max_tokens,
            graph_recursion_limit=settings.graph_recursion_limit,
            step_timeout_seconds=settings.step_timeout_seconds,
        )


def state_token_usage(state: Any) -> TokenUsage:
    value = state.get("token_usage") if isinstance(state, dict) else None
    if isinstance(value, TokenUsage):
        return value
    return TokenUsage.model_validate(value or {})


def state_budget(state: Any) -> ExecutionBudget:
    value = state.get("execution_budget") if isinstance(state, dict) else None
    return ExecutionBudget.model_validate(value or {})


def _counted_tool_calls(state: Any) -> int:
    if not isinstance(state, dict):
        return 0
    ids = {
        str(item.get("tool_call_id"))
        for item in state.get("tool_calls", [])
        if isinstance(item, dict) and item.get("tool_call_id")
    }
    return len(ids)


def llm_budget_reason(state: Any, limits: GraphLimits) -> BudgetReason:
    if int(state.get("llm_call_count", 0)) >= limits.max_llm_calls:
        return "budget_exceeded:max_llm_calls"
    usage = state_token_usage(state)
    if usage.usage_reported:
        total = usage.total_or_none()
        if total is not None and total >= limits.max_tokens:
            return "budget_exceeded:max_tokens"
    # Usage 未知时不能假装 Token 预算已被精确执行；03-C 负责完整预算。
    return None


def step_budget_reason(state: Any, limits: GraphLimits) -> BudgetReason:
    if int(state.get("step_count", 0)) >= limits.max_steps:
        return "budget_exceeded:max_steps"
    return None


def tool_budget_reason(state: Any, limits: GraphLimits) -> BudgetReason:
    if _counted_tool_calls(state) >= limits.max_tool_calls:
        return "budget_exceeded:max_tool_calls"
    return None
