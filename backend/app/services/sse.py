"""SSE 流服务：数据库游标轮询、心跳与资源保护（Batch 04-B）。

可靠性不依赖任何进程内通知：每一轮都从 PostgreSQL ``task_events`` 按稳定
Run 级序号继续读取。连接资源（每用户并发数、最大生命周期、批量大小）均为
有界值；SSE 连接与 Agent 执行 Semaphore 完全独立。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from starlette.responses import StreamingResponse

from app.schemas.event import PublicEventType
from app.services.event_query import (
    TERMINAL_RUN_STATUSES,
    InvalidPublicEvent,
    RunEventQueryService,
    StreamAccess,
)
from app.services.public_event import PublicEvent

logger = logging.getLogger(__name__)

RETRY_PREFIX = "retry: "
HEARTBEAT_FRAME = ": heartbeat\n\n"
SERVER_SHUTDOWN_FRAME = ": server_shutdown\n\n"
TOKEN_EXPIRED_FRAME = ": token_expired\n\n"
CONNECTION_EXPIRED_FRAME = ": connection_expired\n\n"
MAX_SSE_EVENT_BYTES = 16_384
# watchdog 比生成器截止时间略晚，给生成器机会发送 token_expired/connection_expired
# 注释并正常结束；它是发送阻塞时的兜底，不是业务截止时间本身。
WATCHDOG_GRACE_SECONDS = 0.5
_EVENT_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class AcquireResult(StrEnum):
    OK = "ok"
    LIMIT = "limit"
    GLOBAL_LIMIT = "global_limit"
    SHUTDOWN = "shutdown"


@dataclass(frozen=True)
class SSEPrincipal:
    """SSE 长连接所需的认证事实（不携带完整 JWT 或用户实体）。"""

    user_id: uuid.UUID
    token_version: int
    token_expires_at: datetime | None


class ConnectionLease:
    """一次性连接配额凭证；响应结束与生成器 finally 都可安全调用。"""

    def __init__(self, manager: SSEConnectionManager, user_id: uuid.UUID) -> None:
        self._manager = manager
        self._user_id = user_id
        self._released = False

    @property
    def released(self) -> bool:
        return self._released

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        self._manager.release(self._user_id)


class SSEConnectionManager:
    """进程内每用户与全局 SSE 连接配额、停机协调。

    注意：这是单实例进程内配额，不具备跨进程全局语义；它与 Agent 执行
    Semaphore 是不同概念，绝不占用执行槽位。计数方法全部是同步方法：
    事件循环单线程执行且没有 await 点，因此天然原子。
    """

    def __init__(self, *, max_connections_per_user: int, max_global_connections: int) -> None:
        if max_connections_per_user < 1:
            raise ValueError("max_connections_per_user must be >= 1")
        if max_global_connections < max_connections_per_user:
            raise ValueError("max_global_connections must be >= max_connections_per_user")
        self._max = max_connections_per_user
        self._max_global = max_global_connections
        self._counts: dict[uuid.UUID, int] = {}
        self._active = 0
        self._shutdown = asyncio.Event()
        self._drained = asyncio.Event()
        self._drained.set()

    @property
    def shutting_down(self) -> bool:
        return self._shutdown.is_set()

    @property
    def shutdown_event(self) -> asyncio.Event:
        return self._shutdown

    @property
    def active_connections(self) -> int:
        return self._active

    def acquire(self, user_id: uuid.UUID) -> AcquireResult:
        if self._shutdown.is_set():
            return AcquireResult.SHUTDOWN
        # Joint admission: per-user and process-wide counters are checked and
        # incremented in one synchronous critical section. No partial
        # registration can occur when either limit is reached.
        if self._active >= self._max_global:
            return AcquireResult.GLOBAL_LIMIT
        current = self._counts.get(user_id, 0)
        if current >= self._max:
            return AcquireResult.LIMIT
        self._counts[user_id] = current + 1
        self._active += 1
        self._drained.clear()
        return AcquireResult.OK

    def lease(self, user_id: uuid.UUID) -> ConnectionLease:
        return ConnectionLease(self, user_id)

    def release(self, user_id: uuid.UUID) -> None:
        current = self._counts.get(user_id, 0)
        if current <= 0:
            # A late/duplicate release must never decrement another connection.
            return
        if current <= 1:
            self._counts.pop(user_id, None)
        else:
            self._counts[user_id] = current - 1
        if self._active > 0:
            self._active -= 1
        if self._active == 0:
            self._drained.set()

    async def shutdown(self, *, timeout_seconds: float) -> None:
        """请求所有流结束并有界等待退出；绝不无限阻塞停机流程。"""
        self.request_shutdown()
        if self._active == 0:
            return
        try:
            await asyncio.wait_for(self._drained.wait(), timeout=timeout_seconds)
        except TimeoutError:
            logger.warning(
                "sse_shutdown_timeout",
                extra={"extra_fields": {"active_connections": self._active}},
            )

    def request_shutdown(self) -> None:
        """非阻塞地通知所有活动流在下一轮询点安全结束。"""
        self._shutdown.set()


def format_event(event: PublicEvent) -> str:
    """严格序列化为标准 text/event-stream 帧。

    ``id`` 只能是数据库整数序号；``event`` 只能来自固定白名单；
    ``data`` 由 JSON 编码，换行会被转义，用户文本无法注入新的 SSE 字段。
    """
    name = event.event_type.value
    if not _EVENT_NAME_RE.fullmatch(name):
        raise ValueError("invalid public event type")
    sequence = event.sequence_number
    if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
        raise ValueError("invalid event sequence")
    payload = json.dumps(
        event.data,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )
    if "\n" in payload or "\r" in payload:
        # json.dumps 不会产生裸换行；防御性拒绝任何异常载荷。
        raise ValueError("invalid SSE data payload")
    frame = f"id: {sequence}\nevent: {name}\ndata: {payload}\n\n"
    if len(frame.encode("utf-8")) > MAX_SSE_EVENT_BYTES:
        raise ValueError("public event exceeds size limit")
    return frame


def stream_error_frame(error_type: str, message: str) -> str:
    """流级安全错误帧：无 id，不改变 Last-Event-ID，也不伪造业务进展。"""
    payload = json.dumps(
        {"error_type": error_type, "message": message},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return f"event: {PublicEventType.ERROR.value}\ndata: {payload}\n\n"


def history_expired_frame(floor: int) -> str:
    """Explicit finite signal that persisted events before ``floor`` are gone.

    No event id is emitted and no terminal business event is fabricated; the
    client must re-read authoritative Task/Run state over REST and stop
    automatic reconnects for this Run.
    """
    payload = json.dumps({"floor": int(floor)}, separators=(",", ":"))
    return f"event: history_expired\ndata: {payload}\n\n"


class SSEResponse(StreamingResponse):
    """SSE 响应；对发送阻塞、连接期限与停机提供独立于生成器的硬上界。

    Starlette 的 ``StreamingResponse`` 在 ``send()`` 阻塞时会使生成器悬挂在
    ``yield`` 上，生成器内部的生命周期检查无法运行。因此本响应：

    1. 对每次 ``send()`` 施加 ``send_timeout`` 上界；
    2. 运行独立 watchdog，在连接截止时间或停机信号到达时取消整个响应任务；
    3. 在 ``__call__`` 的 finally 中幂等释放连接配额并关闭生成器。

    这些都发生在应用层，不需要客户端配合，也不依赖生成器下一次迭代。
    """

    def __init__(
        self,
        content: Any,
        *,
        lease: ConnectionLease | None = None,
        deadline: float,
        shutdown_event: asyncio.Event | None = None,
        send_timeout_seconds: float,
        shutdown_grace_seconds: float = 0.0,
        **kwargs: Any,
    ) -> None:
        super().__init__(content, **kwargs)
        self._lease = lease
        self._deadline = deadline
        self._shutdown_event = shutdown_event
        self._send_timeout = send_timeout_seconds
        self._shutdown_grace = max(0.0, shutdown_grace_seconds)

    async def _watch_stop(self) -> None:
        loop = asyncio.get_running_loop()
        remaining = max(0.0, self._deadline - loop.time()) + WATCHDOG_GRACE_SECONDS
        if self._shutdown_event is None:
            await asyncio.sleep(remaining)
            return
        try:
            await asyncio.wait_for(self._shutdown_event.wait(), timeout=remaining)
        except TimeoutError:
            return
        # 停机后给出有界发送宽限，让生成器发送 : server_shutdown 并正常结束；
        # 宽限由调用方限制为不超过一个 SSE 轮询周期。响应任务提前完成时
        # asyncio.wait 会立即返回并取消本任务，不会追加固定延迟。
        if self._shutdown_grace > 0:
            await asyncio.sleep(self._shutdown_grace)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        async def bounded_send(message: Any) -> None:
            await asyncio.wait_for(send(message), timeout=self._send_timeout)

        response_task = asyncio.create_task(super().__call__(scope, receive, bounded_send))
        watch_task = asyncio.create_task(self._watch_stop())
        stop_reason = "closed"
        failure_type: str | None = None
        try:
            done, _pending = await asyncio.wait(
                {response_task, watch_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if response_task not in done:
                stop_reason = (
                    "shutdown"
                    if self._shutdown_event is not None and self._shutdown_event.is_set()
                    else "deadline"
                )
                response_task.cancel()
        finally:
            for task in (response_task, watch_task):
                if not task.done():
                    task.cancel()
            for task in (response_task, watch_task):
                if task.done() and not task.cancelled():
                    try:
                        task.result()
                    except asyncio.CancelledError:
                        pass
                    except Exception as exc:  # noqa: BLE001
                        if task is response_task:
                            if isinstance(exc, TimeoutError):
                                stop_reason = "send_timeout"
                            else:
                                stop_reason = "response_failed"
                                # 只记录异常类型，绝不记录消息/载荷/凭据。
                                failure_type = type(exc).__name__
                try:
                    await task
                except BaseException:  # noqa: BLE001 - 清理阶段
                    pass
            if self._lease is not None:
                self._lease.release()
            aclose = getattr(self.body_iterator, "aclose", None)
            if aclose is not None:
                try:
                    await aclose()
                except Exception:  # noqa: BLE001 - 关闭阶段不得掩盖主异常
                    pass
            if stop_reason == "response_failed":
                logger.warning(
                    "sse_response_failed",
                    extra={
                        "extra_fields": {
                            "exception_type": failure_type or "unknown",
                        }
                    },
                )
            elif stop_reason != "closed":
                logger.info(
                    "sse_connection_terminated",
                    extra={"extra_fields": {"reason": stop_reason}},
                )


class SSEStreamService:
    """单个订阅的持久化游标读取循环。"""

    def __init__(
        self,
        *,
        query: RunEventQueryService,
        poll_interval_seconds: float,
        heartbeat_interval_seconds: float,
        access_recheck_seconds: float,
        max_connection_seconds: float,
        batch_size: int,
        retry_milliseconds: int,
        db_error_retries: int,
    ) -> None:
        self._query = query
        self._poll_interval = poll_interval_seconds
        self._heartbeat_interval = heartbeat_interval_seconds
        self._access_recheck = access_recheck_seconds
        self._max_connection_seconds = max_connection_seconds
        self._batch_size = batch_size
        self._retry_frame = f"{RETRY_PREFIX}{retry_milliseconds}\n\n"
        self._db_error_retries = db_error_retries

    def connection_deadline(self, principal: SSEPrincipal) -> tuple[float, str]:
        """返回单调时钟截止点与到期原因（token 到期优先解释）。

        端点计算一次并同时传给流生成器与响应 watchdog，保证二者一致。
        """
        return self._deadline(asyncio.get_running_loop().time(), principal)

    def _deadline(self, started: float, principal: SSEPrincipal) -> tuple[float, str]:
        """返回单调时钟截止点与到期原因（token 到期优先解释）。"""
        connection_deadline = started + self._max_connection_seconds
        expires = principal.token_expires_at
        if expires is None:
            return connection_deadline, "connection_expired"
        remaining = (expires - datetime.now(UTC)).total_seconds()
        token_deadline = started + max(0.0, remaining)
        if token_deadline <= connection_deadline:
            return token_deadline, "token_expired"
        return connection_deadline, "connection_expired"

    @staticmethod
    def _access_allowed(access: StreamAccess, principal: SSEPrincipal) -> bool:
        """重新校验 token 版本与账户状态；与 REST 认证语义保持一致。"""
        if access.token_version != principal.token_version:
            return False
        if access.user_status == "disabled":
            return False
        if access.user_status == "locked":
            if access.locked_until is not None and access.locked_until > datetime.now(UTC):
                return False
        return True

    async def stream(
        self,
        *,
        run_id: uuid.UUID,
        principal: SSEPrincipal,
        last_event_id: int,
        shutdown: asyncio.Event | None = None,
        deadline: float | None = None,
        deadline_reason: str | None = None,
        history_floor: int = 0,
    ) -> AsyncIterator[str]:
        loop = asyncio.get_running_loop()
        started = loop.time()
        if deadline is None or deadline_reason is None:
            deadline, deadline_reason = self._deadline(started, principal)
        scan = last_event_id
        last_heartbeat = started
        next_access_check = started + self._access_recheck
        failures = 0

        yield self._retry_frame
        if history_floor > 0:
            # Whole-run event cleanup advances the floor past every persisted
            # event. Any cursor (including none or the floor itself) has no
            # readable live history, so end deterministically instead of
            # polling forever.
            yield history_expired_frame(history_floor)
            return
        try:
            while True:
                now = loop.time()
                if shutdown is not None and shutdown.is_set():
                    yield SERVER_SHUTDOWN_FRAME
                    return
                if now >= deadline:
                    yield (
                        TOKEN_EXPIRED_FRAME
                        if deadline_reason == "token_expired"
                        else CONNECTION_EXPIRED_FRAME
                    )
                    return

                if now >= next_access_check:
                    try:
                        access = await self._query.check_access(
                            run_id=run_id, user_id=principal.user_id
                        )
                    except SQLAlchemyError:
                        failures += 1
                        if failures > self._db_error_retries:
                            yield stream_error_frame(
                                "stream_unavailable",
                                "Event stream temporarily unavailable",
                            )
                            return
                        await self._wait_for_wake(self._backoff(failures), shutdown)
                        continue
                    failures = 0
                    next_access_check = loop.time() + self._access_recheck
                    if access is None or not self._access_allowed(access, principal):
                        return
                    if (
                        access.status in TERMINAL_RUN_STATUSES
                        and access.last_event_sequence <= scan
                    ):
                        return

                try:
                    result = await self._query.poll(
                        run_id=run_id,
                        user_id=principal.user_id,
                        after_sequence=scan,
                        limit=self._batch_size,
                    )
                except SQLAlchemyError:
                    failures += 1
                    if failures > self._db_error_retries:
                        yield stream_error_frame(
                            "stream_unavailable", "Event stream temporarily unavailable"
                        )
                        return
                    await self._wait_for_wake(self._backoff(failures), shutdown)
                    continue
                failures = 0

                if result.batch.scanned_through > scan:
                    scan = result.batch.scanned_through
                    for item in result.batch.items:
                        if isinstance(item, InvalidPublicEvent):
                            logger.warning(
                                "sse_public_event_projection_failed",
                                extra={
                                    "extra_fields": {
                                        "sequence_number": item.sequence_number,
                                        "event_type": item.event_type,
                                    }
                                },
                            )
                            yield stream_error_frame(
                                "event_projection_failed",
                                "A persisted public event could not be projected",
                            )
                            if item.terminal:
                                # 损坏的终态事件不得伪造成成功或静默跳过；
                                # 受控关闭，客户端通过授权 Task/Run 接口对账。
                                return
                            continue
                        try:
                            frame = format_event(item)
                        except ValueError:
                            logger.error(
                                "sse_event_serialization_failed",
                                extra={"extra_fields": {"sequence_number": item.sequence_number}},
                            )
                            yield stream_error_frame(
                                "event_projection_failed",
                                "A persisted public event could not be projected",
                            )
                            return
                        yield frame
                    last_heartbeat = loop.time()
                    continue

                access = result.access
                next_access_check = loop.time() + self._access_recheck
                if access is None or not self._access_allowed(access, principal):
                    return
                if access.last_event_sequence > scan:
                    # 状态快照显示存在尚未发送的事件；立即重试而不是等待。
                    # 极小让步防止异常数据导致紧凑循环。
                    await self._wait_for_wake(min(0.1, self._poll_interval), shutdown)
                    continue
                if access.status in TERMINAL_RUN_STATUSES:
                    return

                now = loop.time()
                next_heartbeat = last_heartbeat + self._heartbeat_interval
                wake_at = min(now + self._poll_interval, next_heartbeat, deadline)
                await self._wait_for_wake(max(0.0, wake_at - now), shutdown)
                if shutdown is not None and shutdown.is_set():
                    # 立即回到循环顶部发送 : server_shutdown 并结束；响应层
                    # 另有有界宽限/看门狗，绝不无限占用停机流程。
                    continue
                if loop.time() >= next_heartbeat:
                    yield HEARTBEAT_FRAME
                    last_heartbeat = loop.time()
        finally:
            # 取消/断开/正常结束都不允许遗留后台任务或会话。
            logger.info(
                "sse_stream_closed",
                extra={"extra_fields": {"run_id": str(run_id)}},
            )

    @staticmethod
    async def _wait_for_wake(delay: float, shutdown: asyncio.Event | None) -> None:
        """等待下一轮询点；停机事件立即唤醒，确保能发送停机注释。"""
        if shutdown is None:
            await asyncio.sleep(delay)
            return
        if shutdown.is_set() or delay <= 0:
            return
        try:
            await asyncio.wait_for(shutdown.wait(), timeout=delay)
        except TimeoutError:
            pass

    @staticmethod
    def _backoff(failures: int) -> float:
        return min(5.0, 0.25 * (2.0 ** (failures - 1)))


__all__ = [
    "AcquireResult",
    "ConnectionLease",
    "HEARTBEAT_FRAME",
    "MAX_SSE_EVENT_BYTES",
    "SERVER_SHUTDOWN_FRAME",
    "SSEConnectionManager",
    "SSEPrincipal",
    "SSEResponse",
    "SSEStreamService",
    "format_event",
    "history_expired_frame",
    "stream_error_frame",
]
