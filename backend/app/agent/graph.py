"""LangGraph StateGraph 构建（Batch 03-C）。

真实 LangGraph 编排：planning → plan_validation → execution → tool_dispatch →
observation → verification → semantic_verification → finalize/replanning。
重规划必须重新经过 plan_validation；所有循环受持久化 LLM/replan 预算、
执行 Deadline、步骤/工具预算与 recursion_limit 约束。
"""

from __future__ import annotations

from typing import Any

from langgraph.graph import END, START, StateGraph

from app.agent.nodes import (
    approval_gate_node,
    execution_node,
    finalize_node,
    observation_node,
    plan_validation_node,
    planning_node,
    replanning_node,
    semantic_verification_node,
    tool_dispatch_node,
    verification_node,
)
from app.agent.nodes.context import GraphServices
from app.agent.state import AgentState

NODE_NAMES = (
    "planning",
    "plan_validation",
    "execution",
    "approval_gate",
    "tool_dispatch",
    "observation",
    "verification",
    "semantic_verification",
    "replanning",
    "finalize",
)


class GraphFactory:
    """为单个 Run 注入执行上下文并编译图；每个 Run 使用独立的 FencedSaver。"""

    def __init__(self, services: GraphServices) -> None:
        self._services = services

    def build(self, saver: Any) -> Any:
        builder: StateGraph[AgentState, None, AgentState, AgentState] = StateGraph(AgentState)
        builder.add_node("planning", self._planning)
        builder.add_node("plan_validation", self._plan_validation)
        builder.add_node("execution", self._execution)
        builder.add_node("approval_gate", self._approval_gate)
        builder.add_node("tool_dispatch", self._tool_dispatch)
        builder.add_node("observation", self._observation)
        builder.add_node("verification", self._verification)
        builder.add_node("semantic_verification", self._semantic_verification)
        builder.add_node("replanning", self._replanning)
        builder.add_node("finalize", self._finalize)

        builder.add_edge(START, "planning")
        builder.add_conditional_edges(
            "planning",
            _route_after_planning,
            {"plan_validation": "plan_validation", "finalize": "finalize"},
        )
        builder.add_conditional_edges(
            "plan_validation",
            _route_after_validation,
            {
                "execution": "execution",
                "planning": "planning",
                "finalize": "finalize",
            },
        )
        builder.add_conditional_edges(
            "execution",
            _route_after_execution,
            {
                "tool_dispatch": "tool_dispatch",
                "approval": "approval_gate",
                "observation": "observation",
                "execution": "execution",
                "verification": "verification",
                "finalize": "finalize",
            },
        )
        builder.add_conditional_edges(
            "approval_gate",
            _route_after_approval,
            {
                "tool_dispatch": "tool_dispatch",
                "observation": "observation",
                "finalize": "finalize",
            },
        )
        builder.add_conditional_edges(
            "tool_dispatch",
            _route_after_tool_dispatch,
            {
                "observation": "observation",
                "execution": "execution",
                "verification": "verification",
                "finalize": "finalize",
            },
        )
        builder.add_conditional_edges(
            "observation",
            _route_after_observation,
            {
                "execution": "execution",
                "verification": "verification",
                "finalize": "finalize",
            },
        )
        builder.add_conditional_edges(
            "verification",
            _route_after_verification,
            {
                "semantic_verification": "semantic_verification",
                "replanning": "replanning",
                "finalize": "finalize",
            },
        )
        builder.add_conditional_edges(
            "semantic_verification",
            _route_after_semantic,
            {"replanning": "replanning", "finalize": "finalize"},
        )
        builder.add_conditional_edges(
            "replanning",
            _route_after_replanning,
            {"plan_validation": "plan_validation", "finalize": "finalize"},
        )
        builder.add_edge("finalize", END)
        return builder.compile(checkpointer=saver)

    async def _planning(self, state: AgentState) -> dict[str, Any]:
        return await planning_node(self._services, state)

    async def _plan_validation(self, state: AgentState) -> dict[str, Any]:
        return await plan_validation_node(self._services, state)

    async def _execution(self, state: AgentState) -> dict[str, Any]:
        return await execution_node(self._services, state)

    async def _approval_gate(self, state: AgentState) -> dict[str, Any]:
        return await approval_gate_node(self._services, state)

    async def _tool_dispatch(self, state: AgentState) -> dict[str, Any]:
        return await tool_dispatch_node(self._services, state)

    async def _observation(self, state: AgentState) -> dict[str, Any]:
        return await observation_node(self._services, state)

    async def _verification(self, state: AgentState) -> dict[str, Any]:
        return await verification_node(self._services, state)

    async def _semantic_verification(self, state: AgentState) -> dict[str, Any]:
        return await semantic_verification_node(self._services, state)

    async def _replanning(self, state: AgentState) -> dict[str, Any]:
        return await replanning_node(self._services, state)

    async def _finalize(self, state: AgentState) -> dict[str, Any]:
        return await finalize_node(self._services, state)


def _route_after_planning(state: AgentState) -> str:
    if state.get("stage_outcome") == "failed" or state.get("failure_reason"):
        return "finalize"
    return "plan_validation"


def _route_after_validation(state: AgentState) -> str:
    action = state.get("next_action")
    if action == "execute":
        return "execution"
    if action == "planning":
        return "planning"
    return "finalize"


def _route_after_execution(state: AgentState) -> str:
    action = state.get("next_action")
    if action == "tool_dispatch":
        return "tool_dispatch"
    if action == "approval":
        return "approval"
    if action == "observation":
        return "observation"
    if action == "execute":
        return "execution"
    if action == "verify":
        return "verification"
    return "finalize"


def _route_after_approval(state: AgentState) -> str:
    action = state.get("next_action")
    if action == "tool_dispatch":
        return "tool_dispatch"
    if action == "observation":
        return "observation"
    return "finalize"


def _route_after_tool_dispatch(state: AgentState) -> str:
    action = state.get("next_action")
    if action == "observation":
        return "observation"
    if action == "execute":
        return "execution"
    if action == "verify":
        return "verification"
    return "finalize"


def _route_after_observation(state: AgentState) -> str:
    action = state.get("next_action")
    if action == "execute":
        return "execution"
    if action == "verify":
        return "verification"
    return "finalize"


def _route_after_verification(state: AgentState) -> str:
    action = state.get("next_action")
    if action == "semantic":
        return "semantic_verification"
    if action == "replan":
        return "replanning"
    return "finalize"


def _route_after_semantic(state: AgentState) -> str:
    if state.get("next_action") == "replan":
        return "replanning"
    return "finalize"


def _route_after_replanning(state: AgentState) -> str:
    if state.get("next_action") == "plan_validation":
        return "plan_validation"
    return "finalize"
