"""Graph 编译与条件路由的轻量单元测试。"""

from __future__ import annotations

from typing import cast

from app.agent.graph import (
    NODE_NAMES,
    GraphFactory,
    _route_after_execution,
    _route_after_observation,
    _route_after_planning,
    _route_after_replanning,
    _route_after_semantic,
    _route_after_tool_dispatch,
    _route_after_validation,
    _route_after_verification,
)
from app.agent.nodes.context import GraphServices


def test_graph_compiles_with_real_langgraph_nodes() -> None:
    factory = GraphFactory(cast(GraphServices, object()))
    compiled = factory.build(None)
    assert set(NODE_NAMES) <= set(compiled.nodes)
    assert "__start__" in compiled.nodes


def test_conditional_routes_are_explicit() -> None:
    assert _route_after_planning({"failure_reason": "x"}) == "finalize"
    assert _route_after_planning({"plan": {"steps": []}}) == "plan_validation"

    assert _route_after_validation({"next_action": "execute"}) == "execution"
    assert _route_after_validation({"next_action": "planning"}) == "planning"
    assert _route_after_validation({"next_action": "finalize"}) == "finalize"

    assert _route_after_execution({"next_action": "tool_dispatch"}) == "tool_dispatch"
    assert _route_after_execution({"next_action": "observation"}) == "observation"
    assert _route_after_execution({"next_action": "execute"}) == "execution"
    assert _route_after_execution({"next_action": "verify"}) == "verification"
    assert _route_after_execution({"next_action": "finalize"}) == "finalize"

    assert _route_after_tool_dispatch({"next_action": "observation"}) == "observation"
    assert _route_after_tool_dispatch({"next_action": "execute"}) == "execution"
    assert _route_after_tool_dispatch({"next_action": "verify"}) == "verification"
    assert _route_after_tool_dispatch({"next_action": "finalize"}) == "finalize"

    assert _route_after_observation({"next_action": "execute"}) == "execution"
    assert _route_after_observation({"next_action": "verify"}) == "verification"
    assert _route_after_observation({"next_action": "finalize"}) == "finalize"

    assert _route_after_verification({"next_action": "semantic"}) == "semantic_verification"
    assert _route_after_verification({"next_action": "replan"}) == "replanning"
    assert _route_after_verification({"next_action": "finalize"}) == "finalize"

    assert _route_after_semantic({"next_action": "replan"}) == "replanning"
    assert _route_after_semantic({"next_action": "finalize"}) == "finalize"

    assert _route_after_replanning({"next_action": "plan_validation"}) == "plan_validation"
    assert _route_after_replanning({"next_action": "finalize"}) == "finalize"
