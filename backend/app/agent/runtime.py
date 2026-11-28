"""内部 Graph ExecutionHandler（Batch 03-C）。

该 Handler 执行真实 LangGraph、真实 PostgreSQL Checkpoint 与真实工具审计，但
**不**写 Task/Run 终态：图正常结束只返回 ``stage_completed``，Run 保持 running，
由 03-D 完成终态提交与最终答案可靠补写。生产 Runtime 仍默认关闭，本 Handler
不会被 ``create_app`` 自动装配。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from typing import Any, cast

from langchain_core.runnables import RunnableConfig
from langgraph.errors import GraphRecursionError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.budget import (
    GraphLimits,
    RunBudgetGuard,
    execution_budget_from_limits,
)
from app.agent.checkpoint import (
    CheckpointBusyError,
    CheckpointDisabledError,
    CheckpointFenceError,
    CheckpointManager,
)
from app.agent.errors import (
    GraphBudgetExceededError,
    GraphShutdownError,
    LeaseLostError,
    RuntimeNotConfiguredError,
)
from app.agent.fencing import lock_run_fenced
from app.agent.graph import GraphFactory
from app.agent.manager import ExecutionContext, ExecutionOutcome
from app.agent.nodes.context import GraphServices
from app.agent.plan import PlanValidator
from app.agent.plan_store import PlanIdentity, PlanStore
from app.agent.planner import Planner
from app.agent.replanner import Replanner
from app.agent.semantic_verifier import SemanticVerifier
from app.agent.stage import StageOutcome
from app.agent.state import ExecutionIdentity, build_initial_state
from app.agent.verification import (
    DeterministicVerifier,
    VerificationReport,
    VerificationStore,
)
from app.core.config import Settings
from app.core.execution_errors import (
    BudgetExceededError,
    BudgetPersistenceError,
    DeadlineExceededError,
)
from app.models.task import Task
from app.providers.base import BaseProvider
from app.services.tool_execution import ToolExecutionPolicy, ToolExecutionService
from app.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _RunInfo:
    thread_id: str
    objective: str
    acceptance_criteria: list[str]


class GraphExecutionHandler:
    """03-B 内部 Handler：响应取消/停机/租约丢失，退出后不再访问 Runtime 资源。"""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        checkpoints: CheckpointManager,
        provider: BaseProvider,
        registry: ToolRegistry,
        tool_policy: ToolExecutionPolicy | None = None,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._checkpoints = checkpoints
        self._provider = provider
        self._registry = registry
        self._limits = GraphLimits.from_settings(settings)
        self._planner = Planner(
            provider,
            timeout_seconds=settings.step_timeout_seconds,
            max_output_tokens=settings.qwen_max_output_tokens,
        )
        self._plan_store = PlanStore(session_factory)
        self._tool_execution = ToolExecutionService(
            session_factory=session_factory,
            registry=registry,
            policy=tool_policy or ToolExecutionPolicy(),
        )
        self._deterministic_verifier = DeterministicVerifier(session_factory)
        self._verification_store = VerificationStore(session_factory)
        self._semantic_verifier = SemanticVerifier(
            provider,
            timeout_seconds=settings.step_timeout_seconds,
            max_output_tokens=settings.qwen_max_output_tokens,
        )
        self._replanner = Replanner(
            provider,
            timeout_seconds=settings.step_timeout_seconds,
            max_output_tokens=settings.qwen_max_output_tokens,
        )

    async def run(self, context: ExecutionContext) -> ExecutionOutcome:
        self._raise_if_shutdown(context)
        try:
            run_info = await self._load_run_info(context)
        except LeaseLostError:
            raise
        except Exception as exc:  # noqa: BLE001 - 数据不一致必须转为受控结果
            return self._stage_failure(f"run_context_unavailable:{type(exc).__name__}")

        identity = ExecutionIdentity(
            task_id=str(context.task_id),
            run_id=str(context.run_id),
            user_id=str(context.user_id),
            thread_id=run_info.thread_id,
        )
        budget = RunBudgetGuard(
            session_factory=self._session_factory,
            identity=PlanIdentity(
                task_id=context.task_id,
                run_id=context.run_id,
                user_id=context.user_id,
                fence=context.fence,
            ),
            limits=self._limits,
        )
        try:
            deadline = await budget.initialize()
        except LeaseLostError:
            raise
        except BudgetPersistenceError as exc:
            return self._stage_failure(
                f"budget_initialization_failed:{exc}", stage_outcome="execution_blocked"
            )
        except Exception as exc:  # noqa: BLE001 - 初始化失败必须受控
            return self._stage_failure(
                f"budget_initialization_error:{type(exc).__name__}",
                stage_outcome="execution_blocked",
            )

        # The persistent ledger freezes the per-Run limits at first
        # initialization. Build State and every node-level budget check from the
        # effective limits, not from possibly changed application settings.
        effective_limits = budget.effective_limits
        initial = build_initial_state(
            identity=identity,
            objective=run_info.objective,
            budget=execution_budget_from_limits(effective_limits),
            acceptance_criteria=run_info.acceptance_criteria,
        )
        initial["status"] = "running"

        try:
            saver = self._checkpoints.fenced(
                run_id=context.run_id,
                thread_id=run_info.thread_id,
                fence=context.fence,
                fence_hook=lambda: self._fence_hook(context),
            )
        except CheckpointDisabledError as exc:
            raise RuntimeNotConfiguredError(
                "Graph execution requires an active checkpoint manager"
            ) from exc

        services = GraphServices(
            context=context,
            session_factory=self._session_factory,
            registry=self._registry,
            provider=self._provider,
            planner=self._planner,
            validator=PlanValidator(self._registry, max_steps=effective_limits.max_steps),
            plan_store=self._plan_store,
            tool_execution=self._tool_execution,
            limits=effective_limits,
            budget=budget,
            deterministic_verifier=self._deterministic_verifier,
            semantic_verifier=self._semantic_verifier,
            replanner=self._replanner,
            verification_store=self._verification_store,
            deadline_at=deadline,
        )
        graph = GraphFactory(services).build(saver)
        config: RunnableConfig = {
            "configurable": {"thread_id": run_info.thread_id},
            "recursion_limit": self._settings.graph_recursion_limit,
        }

        try:
            existing = await saver.aget_tuple(config)
            input_state: Any = None if existing is not None else initial
            result = await self._invoke_with_shutdown(graph, input_state, config, context)
        except (CheckpointFenceError, CheckpointBusyError) as exc:
            raise LeaseLostError(f"checkpoint fence rejected the execution: {exc}") from exc
        except GraphShutdownError as exc:
            raise asyncio.CancelledError() from exc
        except GraphRecursionError:
            logger.warning(
                "graph_recursion_limit_reached",
                extra={"extra_fields": {"run_id": str(context.run_id)}},
            )
            return self._stage_failure("graph_recursion_limit", stage_outcome="execution_blocked")
        except GraphBudgetExceededError as exc:
            return self._stage_failure(str(exc), stage_outcome="budget_exhausted")
        except DeadlineExceededError as exc:
            return self._stage_failure(str(exc), stage_outcome="deadline_exceeded")
        except BudgetExceededError as exc:
            return self._stage_failure(str(exc), stage_outcome="budget_exhausted")
        except BudgetPersistenceError as exc:
            return self._stage_failure(str(exc), stage_outcome="execution_blocked")
        except asyncio.CancelledError:
            raise
        except LeaseLostError:
            raise
        except Exception as exc:  # noqa: BLE001 - 不能把未知异常伪造成成功
            logger.exception(
                "graph_execution_failed",
                extra={"extra_fields": {"run_id": str(context.run_id)}},
            )
            return self._stage_failure(f"graph_error:{type(exc).__name__}:{str(exc)[:1000]}")

        return self._stage_outcome(result)

    async def _load_run_info(self, context: ExecutionContext) -> _RunInfo:
        async with self._session_factory() as session:
            locked = await lock_run_fenced(
                session,
                run_id=context.run_id,
                task_id=context.task_id,
                user_id=context.user_id,
                fence=context.fence,
            )
            task = (
                await session.execute(select(Task).where(Task.id == context.task_id))
            ).scalar_one_or_none()
            if task is None:
                raise LeaseLostError("Task not found for the execution run")
            acceptance = task.acceptance_criteria
            criteria = (
                [item for item in acceptance if isinstance(item, str)]
                if isinstance(acceptance, list)
                else []
            )
            info = _RunInfo(
                thread_id=locked.run.thread_id,
                objective=task.objective,
                acceptance_criteria=criteria,
            )
            await session.rollback()
            return info

    async def _invoke_with_shutdown(
        self,
        graph: Any,
        input_state: Any,
        config: RunnableConfig,
        context: ExecutionContext,
    ) -> Any:
        graph_task = asyncio.create_task(graph.ainvoke(input_state, config))
        shutdown_task = asyncio.create_task(context.shutdown_event.wait())
        try:
            done, _ = await asyncio.wait(
                {graph_task, shutdown_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if graph_task not in done:
                graph_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await graph_task
                raise asyncio.CancelledError
            return await graph_task
        except asyncio.CancelledError:
            graph_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await graph_task
            raise
        finally:
            shutdown_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await shutdown_task

    def _stage_outcome(self, result: Any) -> ExecutionOutcome:
        if not isinstance(result, dict):
            return self._stage_failure("graph_result_missing")
        report = self._verification_report(result)
        final_answer = result.get("final_answer")
        stage = result.get("stage_outcome")
        failure_reason = result.get("failure_reason")
        if stage == "verified" or (report is not None and report.passed):
            if report is not None and report.passed and report.semantic_checked and final_answer:
                return ExecutionOutcome(
                    status="stage_completed",
                    final_answer=str(final_answer),
                    failure_reason=None,
                    stage_outcome="verified",
                )
            return self._stage_failure(
                "verified_without_passed_verification_report",
                stage_outcome="execution_blocked",
            )
        explicit = {
            "verification_failed",
            "invalid_plan",
            "replan_exhausted",
            "budget_exhausted",
            "deadline_exceeded",
            "execution_blocked",
            "incomplete",
        }
        if stage in explicit:
            return ExecutionOutcome(
                status="stage_completed",
                final_answer=None,
                failure_reason=(str(failure_reason) if failure_reason else f"graph_stage_{stage}")[
                    :2000
                ],
                stage_outcome=cast(StageOutcome, stage),
            )
        if stage == "failed":
            return self._stage_failure(
                str(failure_reason) if failure_reason else "graph_stage_failed",
                stage_outcome="execution_blocked",
            )
        return self._stage_failure("graph_incomplete", stage_outcome="incomplete")

    @staticmethod
    def _verification_report(result: dict[str, Any]) -> VerificationReport | None:
        raw = result.get("verification_result")
        if not isinstance(raw, dict):
            return None
        try:
            return VerificationReport.model_validate(raw)
        except Exception:  # noqa: BLE001 - 损坏的验证结果不得当作成功
            return None

    @staticmethod
    def _stage_failure(
        reason: str, *, stage_outcome: StageOutcome = "execution_blocked"
    ) -> ExecutionOutcome:
        return ExecutionOutcome(
            status="stage_completed",
            final_answer=None,
            failure_reason=reason[:2000],
            stage_outcome=stage_outcome,
        )

    @staticmethod
    def _raise_if_shutdown(context: ExecutionContext) -> None:
        if context.shutdown_event.is_set():
            raise asyncio.CancelledError()

    @staticmethod
    def _fence_hook(context: ExecutionContext) -> None:
        if context.shutdown_event.is_set():
            raise GraphShutdownError("shutdown requested during checkpoint write")

    @property
    def limits(self) -> GraphLimits:
        return self._limits


def build_graph_execution_handler(
    *,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    checkpoints: CheckpointManager,
    provider: BaseProvider,
    registry: ToolRegistry,
) -> GraphExecutionHandler:
    """显式构建内部 Handler；不得在 03-C/03-D 完成前加入生产默认装配。"""
    return GraphExecutionHandler(
        settings=settings,
        session_factory=session_factory,
        checkpoints=checkpoints,
        provider=provider,
        registry=registry,
    )
