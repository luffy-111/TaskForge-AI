"""执行生命周期管理（Batch 03-A）。

本模块只管理进程内的 asyncio Task 与 Heartbeat；数据库租约才是执行所有权。
尚未接入 Graph，生产 Handler 由 03-B 提供；没有 Handler 时 Coordinator 必须 fail-closed。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.errors import CoordinatorStoppedError, LeaseLostError, RuntimeResourceBusyError
from app.agent.stage import StageOutcome
from app.core.db_errors import is_transient_database_error
from app.repositories.execution_run import ClaimedRun, ExecutionRunRepository, LeaseFence
from app.services.run import RunStateService

if TYPE_CHECKING:
    from app.services.finalization import FinalizationService

logger = logging.getLogger(__name__)

ExecutionStatus = Literal["completed", "failed", "stage_completed", "waiting_approval"]

# 停机总预算按单调时间统一分配：先等待安全点，再给取消一个有界宽限。
_SAFE_POINT_FRACTION = 0.8


@dataclass(frozen=True)
class ShutdownReport:
    """停机结果；未确认退出的执行必须被如实报告，不能伪装成已安全退出。"""

    confirmed_run_ids: frozenset[uuid.UUID]
    unconfirmed_run_ids: frozenset[uuid.UUID]
    budget_exhausted: bool


@dataclass(frozen=True)
class ExecutionContext:
    """交给 ExecutionHandler 的最小执行上下文；不包含数据库连接或密钥。"""

    run_id: uuid.UUID
    task_id: uuid.UUID
    user_id: uuid.UUID
    instance_id: str
    fence: LeaseFence
    shutdown_event: asyncio.Event
    resume: dict[str, Any] | None = None


@dataclass(frozen=True)
class ExecutionOutcome:
    """Handler 返回结果。

    ``stage_completed`` 表示 03-C Graph 阶段结束但**不是**正式 Task 成功终态：
    Manager 不会写入 Task/Run 终态，Run 保持 running，等待 03-D 的图外终态提交。
    ``stage_outcome`` 进一步区分 verified / verification_failed / budget_exhausted /
    deadline_exceeded / execution_blocked / incomplete 等阶段结论；取消、停机与
    租约丢失仍以异常传播，不属于本结果的终态。
    """

    status: ExecutionStatus
    final_answer: str | None = None
    failure_reason: str | None = None
    stage_outcome: StageOutcome | None = None
    plan_version: int | None = None
    approval_id: uuid.UUID | None = None


class ExecutionHandler(Protocol):
    """03-B 的真实 Graph Handler 必须实现该接口。

    合同要求：
    - 收到 CancelledError 后必须停止外部调用并尽快退出；不得把停机/取消映射为
      业务 failed 结果；
    - 停机事件只是协作信号，Handler 必须自行确保在退出后不再使用数据库、
      Checkpointer 或 Provider 资源；
    - 返回 ExecutionOutcome 即表示一次真实业务结束，不能用于伪造退出。
    """

    async def run(self, context: ExecutionContext) -> ExecutionOutcome: ...


@dataclass
class ExecutionRecord:
    claimed: ClaimedRun
    context: ExecutionContext
    shutdown_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None
    heartbeat_task: asyncio.Task[None] | None = None
    lease_lost: bool = False
    shutdown_timed_out: bool = False


class ExecutionManager:
    """管理本进程内的 Run 执行与心跳；不宣称跨进程所有权。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        run_state: RunStateService,
        handler: ExecutionHandler | None,
        instance_id: str,
        heartbeat_interval_seconds: float = 15.0,
        lease_ttl_seconds: int = 60,
        finalization: FinalizationService | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._run_state = run_state
        self._handler = handler
        self._instance_id = instance_id
        self._heartbeat_interval = heartbeat_interval_seconds
        self._lease_ttl = lease_ttl_seconds
        self._finalization = finalization
        self._records: dict[uuid.UUID, ExecutionRecord] = {}
        self._shutting_down = False
        self._shutdown_report: ShutdownReport | None = None

    @property
    def active_run_ids(self) -> frozenset[uuid.UUID]:
        return frozenset(self._records)

    def begin_shutdown(self) -> None:
        """停止接收新的执行；必须与 start 的检查配合，避免停机期间启动 Handler。"""
        self._shutting_down = True

    def cancel_local(self, run_id: uuid.UUID) -> bool:
        """Best-effort local cancellation after the DB cancellation committed.

        This is an optimization only: it is not proof that the handler stopped,
        and execution-side writes remain fenced by the cancelled Run and lease.
        """
        record = self._records.get(run_id)
        if record is None:
            return False
        record.shutdown_event.set()
        if record.task is not None:
            record.task.cancel()
        return True

    async def start(
        self,
        claimed: ClaimedRun,
        *,
        resume: dict[str, Any] | None = None,
    ) -> ExecutionRecord | None:
        """Start or resume an already leased Run; failures leave no orphan handler."""
        if self._shutting_down:
            raise CoordinatorStoppedError("ExecutionManager is shutting down")
        if self._handler is None:
            raise RuntimeError("ExecutionManager requires an ExecutionHandler")
        if claimed.run_id in self._records:
            return None

        try:
            started = await self._run_state.begin_execution(
                claimed,
                resume_reason="resume" if resume is not None else None,
            )
        except Exception:
            await self._run_state.release_claim(claimed)
            raise
        if not started:
            await self._run_state.release_claim(claimed)
            return None
        if self._shutting_down:
            # 停机在 begin_execution 提交后到达：Run 已 running，但没有本地
            # Handler。不伪造失败、不提前释放租约；保留给恢复流程。
            logger.warning(
                "execution_started_during_shutdown",
                extra={"run_id": str(claimed.run_id)},
            )
            return None

        shutdown_event = asyncio.Event()
        context = ExecutionContext(
            run_id=claimed.run_id,
            task_id=claimed.task_id,
            user_id=claimed.user_id,
            instance_id=self._instance_id,
            fence=claimed.fence,
            shutdown_event=shutdown_event,
            resume=resume,
        )
        record = ExecutionRecord(
            claimed=claimed,
            context=context,
            shutdown_event=shutdown_event,
        )
        self._records[claimed.run_id] = record
        record.task = asyncio.create_task(self._execute(record))
        record.heartbeat_task = asyncio.create_task(self._heartbeat(record))
        return record

    async def _execute(self, record: ExecutionRecord) -> None:
        assert self._handler is not None
        try:
            outcome = await self._handler.run(record.context)
            if not record.lease_lost and not record.shutdown_timed_out:
                if outcome.status in ("completed", "failed"):
                    await self._finish(record, outcome)
                elif outcome.status == "waiting_approval":
                    # The approval gate already committed Task/Run waiting and
                    # the graph invocation has stopped. No heartbeat continues,
                    # so the lease expires and Recovery resumes after a decision.
                    logger.info(
                        "execution_waiting_approval",
                        extra={
                            "extra_fields": {
                                "run_id": str(record.claimed.run_id),
                                "approval_id": str(outcome.approval_id)
                                if outcome.approval_id
                                else None,
                            }
                        },
                    )
                elif self._finalization is not None:
                    result = await self._finalization.finalize_outcome(record.context, outcome)
                    logger.info(
                        "execution_finalization",
                        extra={
                            "extra_fields": {
                                "run_id": str(record.claimed.run_id),
                                "status": result.status,
                                "reason": result.reason,
                                "stage_outcome": outcome.stage_outcome,
                            }
                        },
                    )
                else:
                    logger.info(
                        "execution_stage_completed",
                        extra={
                            "extra_fields": {
                                "run_id": str(record.claimed.run_id),
                                "stage_outcome": outcome.stage_outcome,
                                "failure_reason": outcome.failure_reason,
                            }
                        },
                    )
        except asyncio.CancelledError:
            # 停机或租约丢失时，Run 必须保持非终态，等待租约过期后的新执行者接管。
            raise
        except LeaseLostError:
            record.lease_lost = True
        except RuntimeResourceBusyError as exc:
            # Transient checkpoint/database resource failure. Do not write a
            # terminal Task/Run state and do not replay the graph in-process.
            # The lease is left to expire and the existing Recovery scan can
            # take over from the last durable checkpoint.
            logger.warning(
                "execution_resource_busy",
                extra={
                    "extra_fields": {
                        "run_id": str(record.claimed.run_id),
                        "reason": type(exc).__name__,
                    }
                },
            )
        except Exception as exc:  # noqa: BLE001 - 执行异常必须转为受控失败
            if is_transient_database_error(exc):
                logger.warning(
                    "execution_database_busy",
                    extra={
                        "extra_fields": {
                            "run_id": str(record.claimed.run_id),
                            "reason": type(exc).__name__,
                        }
                    },
                )
                return
            logger.exception(
                "execution_handler_failed",
                extra={"run_id": str(record.claimed.run_id)},
            )
            if not record.lease_lost and not record.shutdown_timed_out:
                if self._finalization is not None:
                    await self._finalization.finalize_failure(
                        record.context,
                        stage_outcome="execution_blocked",
                        failure_reason=f"{type(exc).__name__}: {str(exc)[:2000]}",
                    )
                else:
                    await self._finish(
                        record,
                        ExecutionOutcome(
                            status="failed",
                            failure_reason=f"{type(exc).__name__}: {str(exc)[:2000]}",
                        ),
                    )
        finally:
            record.shutdown_event.set()
            await self._stop_heartbeat(record)
            self._records.pop(record.claimed.run_id, None)

    async def _finish(self, record: ExecutionRecord, outcome: ExecutionOutcome) -> None:
        status = outcome.status
        if status not in ("completed", "failed"):
            return
        try:
            await self._run_state.finish_run(
                record.claimed,
                status=status,
                final_answer=outcome.final_answer,
                failure_reason=outcome.failure_reason,
            )
        except Exception:
            # 数据库/租约写入失败绝不能伪造成业务终态。
            logger.exception(
                "execution_finish_failed",
                extra={"run_id": str(record.claimed.run_id)},
            )

    async def _heartbeat(self, record: ExecutionRecord) -> None:
        while True:
            try:
                await asyncio.sleep(self._heartbeat_interval)
            except asyncio.CancelledError:
                return
            renewed = False
            try:
                async with self._session_factory() as session:
                    renewed = await ExecutionRunRepository(session).renew_lease(
                        record.claimed.run_id,
                        record.claimed.fence,
                        ttl_seconds=self._lease_ttl,
                    )
                    await session.commit()
            except Exception as exc:  # noqa: BLE001 - DB 异常不得当作续约成功
                logger.exception(
                    "heartbeat_renew_failed",
                    extra={"run_id": str(record.claimed.run_id)},
                )
                if is_transient_database_error(exc):
                    # A saturated/temporarily unavailable pool is not evidence
                    # that this executor lost the lease. Keep the handler alive;
                    # a later renewal will fail cleanly if the lease actually
                    # expired or was taken over.
                    continue
                renewed = False
            if not renewed:
                record.lease_lost = True
                record.shutdown_event.set()
                if record.task is not None:
                    record.task.cancel()
                return

    async def _stop_heartbeat(self, record: ExecutionRecord) -> None:
        task, record.heartbeat_task = record.heartbeat_task, None
        if task is not None and not task.done():
            task.cancel()
        if task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def shutdown(self, *, timeout_seconds: float) -> ShutdownReport:
        """在统一单调时间预算内停止本地执行。

        - 不写 failed、不释放仍可能被使用的租约；
        - 安全点等待与取消宽限共享同一个总预算，绝不各自等待完整超时；
        - 未确认退出的 Handler 保留在跟踪表中，并如实返回；
        - 超时后停止心跳，Run 留待租约过期后的恢复流程。
        """
        if self._shutdown_report is not None:
            return self._shutdown_report
        self._shutting_down = True
        budget = max(0.0, timeout_seconds)
        deadline = time.monotonic() + budget
        records = list(self._records.values())
        for record in records:
            record.shutdown_event.set()

        tasks = {record.task for record in records if record.task is not None}
        if tasks:
            # 安全点等待占用大部分预算，剩余时间用于传递取消后的有界退出。
            safe_point_budget = budget * _SAFE_POINT_FRACTION
            await asyncio.wait(tasks, timeout=safe_point_budget)
            pending = {task for task in tasks if not task.done()}
            for task in pending:
                task.cancel()
            remaining = deadline - time.monotonic()
            if pending and remaining > 0:
                await asyncio.wait(pending, timeout=remaining)
            elif pending:
                # 预算已耗尽；仅让出一次事件循环以交付已发出的取消信号。
                await asyncio.sleep(0)
            for record in records:
                if record.task is not None and not record.task.done():
                    record.shutdown_timed_out = True

        # 超时后不再允许心跳延续租约；停止心跳本身也受同一预算约束。
        heartbeat_tasks: set[asyncio.Task[None]] = set()
        for record in records:
            heartbeat, record.heartbeat_task = record.heartbeat_task, None
            if heartbeat is not None and not heartbeat.done():
                heartbeat.cancel()
                heartbeat_tasks.add(heartbeat)
        if heartbeat_tasks:
            remaining = deadline - time.monotonic()
            if remaining > 0:
                await asyncio.wait(heartbeat_tasks, timeout=remaining)

        confirmed: set[uuid.UUID] = set()
        unconfirmed: set[uuid.UUID] = set()
        for record in records:
            if record.task is None or record.task.done():
                confirmed.add(record.claimed.run_id)
            else:
                unconfirmed.add(record.claimed.run_id)
        self._records = {
            run_id: record for run_id, record in self._records.items() if run_id in unconfirmed
        }
        report = ShutdownReport(
            confirmed_run_ids=frozenset(confirmed),
            unconfirmed_run_ids=frozenset(unconfirmed),
            budget_exhausted=bool(unconfirmed),
        )
        self._shutdown_report = report
        if unconfirmed:
            logger.warning(
                "execution_shutdown_unfinished",
                extra={"run_ids": sorted(str(run_id) for run_id in unconfirmed)},
            )
        return report
