"""节点依赖容器。所有 Runtime 对象只存在于进程内，不进入 Graph State。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.budget import GraphLimits
from app.agent.errors import GraphShutdownError
from app.agent.manager import ExecutionContext
from app.agent.plan import PlanValidator
from app.agent.plan_store import PlanIdentity, PlanStore
from app.agent.planner import Planner
from app.providers.base import BaseProvider
from app.services.tool_execution import ToolExecutionContext, ToolExecutionService
from app.tools.registry import ToolRegistry


@dataclass(frozen=True)
class GraphServices:
    context: ExecutionContext
    session_factory: async_sessionmaker[AsyncSession]
    registry: ToolRegistry
    provider: BaseProvider
    planner: Planner
    validator: PlanValidator
    plan_store: PlanStore
    tool_execution: ToolExecutionService
    limits: GraphLimits

    @property
    def identity(self) -> PlanIdentity:
        return PlanIdentity(
            task_id=self.context.task_id,
            run_id=self.context.run_id,
            user_id=self.context.user_id,
            fence=self.context.fence,
        )

    def tool_context(
        self,
        *,
        step_logical_id: str,
        step_id: uuid.UUID | None,
        plan_version: int,
    ) -> ToolExecutionContext:
        return ToolExecutionContext(
            task_id=self.context.task_id,
            run_id=self.context.run_id,
            user_id=self.context.user_id,
            step_logical_id=step_logical_id,
            step_id=step_id,
            plan_version=plan_version,
        )

    def raise_if_shutdown(self) -> None:
        if self.context.shutdown_event.is_set():
            raise GraphShutdownError("shutdown requested")
