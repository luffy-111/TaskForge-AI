"""Checkpoint lag must never roll a Run back to an older persisted plan version."""

from __future__ import annotations

from types import SimpleNamespace

from app.agent.budget import GraphLimits
from app.agent.nodes.execution import execution_node
from app.agent.nodes.planning import planning_node
from app.agent.nodes.validation import plan_validation_node
from app.agent.plan import ExecutionPlan, PlanStep
from app.agent.planner import PlannerResult
from app.providers.schemas import TokenUsage


class _Store:
    def __init__(self, latest: int) -> None:
        self.latest = latest
        self.check_active_calls = 0

    async def check_active(self, identity: object) -> None:
        self.check_active_calls += 1

    async def latest_plan_version(self, identity: object) -> int:
        return self.latest

    async def load_latest_plan(self, identity: object) -> None:
        return None


class _Budget:
    async def assert_not_expired(self, purpose: str) -> None:
        return None

    async def assert_available(self, purpose: str) -> None:
        return None

    def view(self, purpose: str) -> None:
        return None


class _Planner:
    async def plan(self, **_kwargs: object) -> PlannerResult:
        return PlannerResult(
            plan=ExecutionPlan(
                steps=[
                    PlanStep(
                        id="fresh",
                        name="新计划",
                        description="忽略陈旧版本",
                        tool_name=None,
                        tool_args={},
                        depends_on=[],
                        completion_criteria=["完成"],
                    )
                ],
                acceptance_criteria=["完成"],
            ),
            usage=TokenUsage.unreported(),
        )


def _limits() -> GraphLimits:
    return GraphLimits(
        max_steps=50,
        max_llm_calls=30,
        max_tool_calls=100,
        max_tool_calls_per_step=10,
        max_tokens=100_000,
        max_replans=3,
        max_time_seconds=1800,
        graph_recursion_limit=256,
        step_timeout_seconds=30.0,
    )


async def test_plan_validation_reloads_when_database_has_a_newer_version() -> None:
    plan = {
        "steps": [
            {
                "id": "old",
                "name": "旧步骤",
                "description": "旧计划",
                "tool_name": None,
                "tool_args": {},
                "depends_on": [],
                "completion_criteria": ["完成"],
            }
        ],
        "acceptance_criteria": ["完成"],
    }
    store = _Store(latest=2)
    services = SimpleNamespace(
        identity=object(),
        plan_store=store,
        raise_if_shutdown=lambda: None,
    )
    update = await plan_validation_node(
        services,  # type: ignore[arg-type]
        {"plan_version": 1, "plan": plan, "plan_origin": "planner"},
    )

    assert update["next_action"] == "planning"
    assert update["plan_version"] == 2
    assert update["plan"] is None
    assert update["stage_outcome"] is None


async def test_execution_reloads_when_database_has_a_newer_version() -> None:
    store = _Store(latest=2)
    services = SimpleNamespace(
        identity=object(),
        plan_store=store,
        limits=_limits(),
        budget=_Budget(),
        raise_if_shutdown=lambda: None,
    )
    update = await execution_node(
        services,  # type: ignore[arg-type]
        {"plan_version": 1, "step_count": 0},
    )

    assert update["next_action"] == "planning"
    assert update["plan_version"] == 2
    assert update["plan"] is None


async def test_planning_starts_at_version_one_when_business_db_has_no_plan() -> None:
    services = SimpleNamespace(
        identity=object(),
        plan_store=_Store(latest=0),
        budget=_Budget(),
        planner=_Planner(),
        registry=object(),
        limits=_limits(),
        raise_if_shutdown=lambda: None,
    )
    update = await planning_node(
        services,  # type: ignore[arg-type]
        {"plan_version": 2, "objective": "陈旧 Checkpoint"},
    )

    assert update["plan_version"] == 1
    assert update["plan_origin"] == "planner"
    assert update["next_action"] == "plan_validation"
