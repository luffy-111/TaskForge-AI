"""ExecutionCoordinator / Dispatcher（Batch 03-A）。

单实例进程内调度：Semaphore 只限制本进程槽位；数据库租约是唯一执行所有权。
本模块不执行 Graph，只把领取到的 Run 交给 ExecutionManager。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.errors import CoordinatorStoppedError, RuntimeNotConfiguredError
from app.agent.instance import get_instance_id
from app.agent.manager import ExecutionHandler, ExecutionManager, ShutdownReport
from app.agent.scheduling import FairScheduler, claim_fair_pending
from app.core.config import Settings
from app.repositories.execution_run import MAX_PENDING_CANDIDATE_USERS, ClaimedRun
from app.services.run import RunStateService

if TYPE_CHECKING:
    from app.agent.recovery import RecoveryService
    from app.services.finalization import FinalizationService

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CoordinatorShutdownReport:
    """Coordinator 停机结果；任何组件未确认停止都不得视为干净退出。"""

    execution: ShutdownReport
    dispatcher_stopped: bool
    recovery_stopped: bool = True

    @property
    def unconfirmed_run_ids(self) -> frozenset[uuid.UUID]:
        return self.execution.unconfirmed_run_ids

    @property
    def clean(self) -> bool:
        return (
            self.dispatcher_stopped
            and self.recovery_stopped
            and not self.execution.unconfirmed_run_ids
        )


class ExecutionCoordinator:
    """管理 Dispatcher、进程槽位与 ExecutionManager 的生命周期。"""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        handler: ExecutionHandler | None,
        finalization: FinalizationService | None = None,
    ) -> None:
        self.settings = settings
        self.instance_id = get_instance_id()
        self._session_factory = session_factory
        self._handler = handler
        self._finalization = finalization
        self._recovery: RecoveryService | None = None
        self._semaphore = asyncio.Semaphore(settings.max_concurrent_tasks)
        self._stopping = asyncio.Event()
        self._dispatcher_task: asyncio.Task[None] | None = None
        self._shutdown_started = False
        self._shutdown_report: CoordinatorShutdownReport | None = None
        self._stop_lock = asyncio.Lock()
        self._scheduler = FairScheduler()
        run_state = RunStateService(session_factory)
        self._manager = ExecutionManager(
            session_factory=session_factory,
            run_state=run_state,
            handler=handler,
            instance_id=self.instance_id,
            heartbeat_interval_seconds=settings.lease_heartbeat_seconds,
            lease_ttl_seconds=settings.lease_ttl_seconds,
            finalization=finalization,
        )

    def attach_recovery(self, recovery: RecoveryService) -> None:
        if self._shutdown_started:
            raise CoordinatorStoppedError(
                "ExecutionCoordinator cannot attach recovery after shutdown"
            )
        self._recovery = recovery
        attach_scheduler = getattr(recovery, "attach_scheduler", None)
        if attach_scheduler is not None:
            attach_scheduler(self._scheduler)

    @property
    def manager(self) -> ExecutionManager:
        return self._manager

    @property
    def scheduler(self) -> FairScheduler:
        """Process-local fair rotation shared with RecoveryService."""
        return self._scheduler

    @property
    def stopping(self) -> bool:
        return self._stopping.is_set()

    @property
    def available_slots(self) -> int:
        """仅用于可观测性/测试；Semaphore 仍只代表本进程槽位。"""
        return self._semaphore._value

    async def start(self) -> None:
        if self._shutdown_started:
            raise CoordinatorStoppedError("ExecutionCoordinator cannot be restarted after shutdown")
        if self._handler is None:
            raise RuntimeNotConfiguredError(
                "ExecutionCoordinator requires an ExecutionHandler; refusing to claim work"
            )
        if self._dispatcher_task is not None:
            return
        self._stopping.clear()
        self._dispatcher_task = asyncio.create_task(self._dispatch_loop(), name="tf-dispatcher")
        if self._recovery is not None:
            await self._recovery.start()

    async def stop(self) -> CoordinatorShutdownReport:
        """在统一时间预算内停止调度、恢复与本地执行；不写 failed、不释放租约。"""
        async with self._stop_lock:
            if self._shutdown_report is not None:
                return self._shutdown_report
            self._shutdown_started = True
            self._stopping.set()
            self._manager.begin_shutdown()
            budget = max(0.0, self.settings.shutdown_timeout_seconds)
            deadline = time.monotonic() + budget

            recovery_stopped = True
            if self._recovery is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    recovery_stopped = False
                else:
                    try:
                        await asyncio.wait_for(self._recovery.stop(), timeout=remaining)
                    except TimeoutError:
                        recovery_stopped = False
                    except Exception:  # noqa: BLE001 - 停机结果必须如实报告
                        logger.exception("recovery_shutdown_failed")
                        recovery_stopped = False
                if not recovery_stopped:
                    logger.warning("recovery_shutdown_unfinished")

            dispatcher, self._dispatcher_task = self._dispatcher_task, None
            dispatcher_stopped = True
            if dispatcher is not None:
                dispatcher.cancel()
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    await asyncio.wait({dispatcher}, timeout=remaining)
                dispatcher_stopped = dispatcher.done()
                if dispatcher_stopped and not dispatcher.cancelled():
                    dispatcher_error = dispatcher.exception()
                    if dispatcher_error is not None:
                        logger.error(
                            "dispatcher_stopped_with_error",
                            exc_info=(
                                type(dispatcher_error),
                                dispatcher_error,
                                dispatcher_error.__traceback__,
                            ),
                        )
                        dispatcher_stopped = False
                if not dispatcher_stopped:
                    logger.warning("dispatcher_shutdown_unfinished")

            remaining = max(0.0, deadline - time.monotonic())
            execution = await self._manager.shutdown(timeout_seconds=remaining)
            report = CoordinatorShutdownReport(
                execution=execution,
                dispatcher_stopped=dispatcher_stopped,
                recovery_stopped=recovery_stopped,
            )
            self._shutdown_report = report
            return report

    def cancel_local(self, run_id: uuid.UUID) -> bool:
        """Best-effort local cancellation; DB state is already authoritative."""
        return self._manager.cancel_local(run_id)

    async def _acquire_execution_slot(self, *, wait: bool) -> bool:
        """Acquire the process-local execution slot; never a DB ownership claim.

        ``wait=True`` is used by the Dispatcher (D04: wait for a slot rather than
        rejecting work). Recovery uses ``wait=False`` so a scan never blocks and
        never acquires a DB lease when no local execution capacity exists.
        """
        if self._stopping.is_set() or self._shutdown_started:
            return False
        if not wait and self._semaphore.locked():
            return False
        if wait:
            await self._semaphore.acquire()
        else:
            await self._semaphore.acquire()
        if self._stopping.is_set() or self._shutdown_started:
            self._semaphore.release()
            return False
        return True

    async def try_acquire_execution_slot(self) -> bool:
        """Non-blocking local slot acquisition for RecoveryService."""
        return await self._acquire_execution_slot(wait=False)

    def release_execution_slot(self) -> None:
        """Return exactly one local slot. Caller must have acquired it."""
        self._semaphore.release()

    async def start_with_slot(self, claimed: ClaimedRun, resume: dict[str, Any] | None) -> bool:
        """Start a Run whose local slot is already held by the caller.

        Returns True only when the Manager started a task and owns the slot via
        its done callback. On False the caller still owns exactly one slot and
        must release it.
        """
        if self._stopping.is_set() or self._shutdown_started:
            return False
        try:
            record = (
                await self._manager.start(claimed)
                if resume is None
                else await self._manager.start(claimed, resume=resume)
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - 启动失败由调用方归还槽位
            logger.exception(
                "recovered_start_failed",
                extra={"extra_fields": {"run_id": str(claimed.run_id)}},
            )
            return False
        if record is None or record.task is None:
            return False
        record.task.add_done_callback(lambda _task: self._semaphore.release())
        return True

    async def _dispatch_loop(self) -> None:
        backoff = self.settings.dispatcher_interval_seconds
        while not self._stopping.is_set():
            if not await self._acquire_execution_slot(wait=True):
                break
            try:
                claimed = await self._claim_one()
            except asyncio.CancelledError:
                self._semaphore.release()
                raise
            except Exception:  # noqa: BLE001 - 调度循环必须能继续
                self._semaphore.release()
                logger.exception("dispatcher_claim_failed")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 10.0)
                continue

            if claimed is None:
                self._semaphore.release()
                backoff = self.settings.dispatcher_interval_seconds
                await asyncio.sleep(self.settings.dispatcher_interval_seconds)
                continue

            if self._stopping.is_set():
                # claim 已提交但尚未启动 Handler；停机窗口内不得再创建执行。
                # 不释放租约，Run 留待 TTL 过期后的恢复流程。
                self._semaphore.release()
                break

            backoff = self.settings.dispatcher_interval_seconds
            try:
                started = await self.start_with_slot(claimed, None)
            except asyncio.CancelledError:
                self._semaphore.release()
                raise
            if not started:
                self._semaphore.release()

    async def _claim_one(self) -> ClaimedRun | None:
        # Fair selection and the final PostgreSQL claim both live in the shared
        # helper. The rotation advances only after a successful COMMIT.
        return await claim_fair_pending(
            session_factory=self._session_factory,
            scheduler=self._scheduler,
            owner=self.instance_id,
            ttl_seconds=self.settings.lease_ttl_seconds,
            max_user_concurrent=self.settings.max_user_concurrent,
            candidate_limit=max(
                MAX_PENDING_CANDIDATE_USERS,
                self.settings.max_global_pending_tasks
                + self.settings.max_concurrent_tasks
                + self.settings.max_user_concurrent,
            ),
        )
