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

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.errors import CoordinatorStoppedError, RuntimeNotConfiguredError
from app.agent.instance import get_instance_id
from app.agent.manager import ExecutionHandler, ExecutionManager, ShutdownReport
from app.core.config import Settings
from app.repositories.execution_run import ClaimedRun, ExecutionRunRepository
from app.services.run import RunStateService

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CoordinatorShutdownReport:
    """Coordinator 停机结果；dispatcher 未停止或存在未确认执行都不得视为干净退出。"""

    execution: ShutdownReport
    dispatcher_stopped: bool

    @property
    def unconfirmed_run_ids(self) -> frozenset[uuid.UUID]:
        return self.execution.unconfirmed_run_ids

    @property
    def clean(self) -> bool:
        return self.dispatcher_stopped and not self.execution.unconfirmed_run_ids


class ExecutionCoordinator:
    """管理 Dispatcher、进程槽位与 ExecutionManager 的生命周期。"""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        handler: ExecutionHandler | None,
    ) -> None:
        self.settings = settings
        self.instance_id = get_instance_id()
        self._session_factory = session_factory
        self._handler = handler
        self._semaphore = asyncio.Semaphore(settings.max_concurrent_tasks)
        self._stopping = asyncio.Event()
        self._dispatcher_task: asyncio.Task[None] | None = None
        self._shutdown_started = False
        self._shutdown_report: CoordinatorShutdownReport | None = None
        self._stop_lock = asyncio.Lock()
        run_state = RunStateService(session_factory)
        self._manager = ExecutionManager(
            session_factory=session_factory,
            run_state=run_state,
            handler=handler,
            instance_id=self.instance_id,
            heartbeat_interval_seconds=settings.lease_heartbeat_seconds,
            lease_ttl_seconds=settings.lease_ttl_seconds,
        )

    @property
    def manager(self) -> ExecutionManager:
        return self._manager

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

    async def stop(self) -> CoordinatorShutdownReport:
        """在统一时间预算内停止调度与本地执行；不写 failed、不释放租约。"""
        async with self._stop_lock:
            if self._shutdown_report is not None:
                return self._shutdown_report
            self._shutdown_started = True
            self._stopping.set()
            self._manager.begin_shutdown()
            budget = max(0.0, self.settings.shutdown_timeout_seconds)
            deadline = time.monotonic() + budget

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
            )
            self._shutdown_report = report
            return report

    async def _dispatch_loop(self) -> None:
        backoff = self.settings.dispatcher_interval_seconds
        while not self._stopping.is_set():
            await self._semaphore.acquire()
            if self._stopping.is_set():
                self._semaphore.release()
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
                record = await self._manager.start(claimed)
            except asyncio.CancelledError:
                self._semaphore.release()
                raise
            except Exception:  # noqa: BLE001
                self._semaphore.release()
                logger.exception("dispatcher_start_failed")
                continue
            if record is None or record.task is None:
                self._semaphore.release()
                continue
            record.task.add_done_callback(lambda _task: self._semaphore.release())

    async def _claim_one(self) -> ClaimedRun | None:
        async with self._session_factory() as session:
            try:
                claimed = await ExecutionRunRepository(session).claim_next_pending(
                    owner=self.instance_id,
                    ttl_seconds=self.settings.lease_ttl_seconds,
                    max_user_concurrent=self.settings.max_user_concurrent,
                )
                await session.commit()
                return claimed
            except Exception:
                # COMMIT 结果不明确时可能已在服务端提交；不在本进程盲目重放同一
                # claim，保留带租约的 pending Run，由 TTL 过期后的恢复流程接管。
                await session.rollback()
                raise
