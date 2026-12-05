"""SSEResponse 在 ASGI send 阻塞下的硬上界与配额生命周期验收（Batch 04-B）。"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from app.services.event_query import RunEventQueryService
from app.services.sse import (
    AcquireResult,
    SSEConnectionManager,
    SSEPrincipal,
    SSEResponse,
    SSEStreamService,
)

SCOPE: dict[str, Any] = {
    "type": "http",
    "method": "GET",
    "path": "/",
    "headers": [],
    "asgi": {"version": "3.0", "spec_version": "2.3"},
}


class RecordingSend:
    """确定性 ASGI send：可在第 N 个 body 之后永久阻塞。"""

    def __init__(self, *, block_after_bodies: int | None = None) -> None:
        self.messages: list[dict[str, Any]] = []
        self.blocked = asyncio.Event()
        self._release = asyncio.Event()
        self._block_after = block_after_bodies
        self.body_count = 0

    async def __call__(self, message: dict[str, Any]) -> None:
        self.messages.append(message)
        if message["type"] != "http.response.body":
            return
        self.body_count += 1
        if self._block_after is not None and self.body_count > self._block_after:
            self.blocked.set()
            await self._release.wait()

    def unblock(self) -> None:
        self._release.set()


async def _never_disconnect() -> dict[str, Any]:
    await asyncio.Event().wait()
    return {}


def _disconnect_after(delay: float) -> Any:
    async def receive() -> dict[str, Any]:
        await asyncio.sleep(delay)
        return {"type": "http.disconnect"}

    return receive


def _body(closed: asyncio.Event) -> Any:
    async def generator() -> Any:
        try:
            yield "retry: 0\n\n"
            yield "id: 1\nevent: task_started\ndata: {}\n\n"
        finally:
            closed.set()

    return generator()


class _Lease:
    def __init__(self) -> None:
        self.manager = SSEConnectionManager(max_connections_per_user=5, max_global_connections=1000)
        self.user = uuid.uuid4()
        assert self.manager.acquire(self.user) is AcquireResult.OK
        self.lease = self.manager.lease(self.user)


def _response(
    body: Any,
    lease: Any,
    *,
    deadline_in: float = 30.0,
    shutdown: asyncio.Event | None = None,
    send_timeout: float = 5.0,
    shutdown_grace: float = 0.0,
) -> SSEResponse:
    return SSEResponse(
        body,
        lease=lease,
        deadline=asyncio.get_running_loop().time() + deadline_in,
        shutdown_event=shutdown,
        send_timeout_seconds=send_timeout,
        shutdown_grace_seconds=shutdown_grace,
        media_type="text/event-stream",
    )


async def test_normal_send_completes_and_releases() -> None:
    lease = _Lease()
    closed = asyncio.Event()
    send = RecordingSend()
    response = _response(_body(closed), lease.lease)
    await asyncio.wait_for(response(SCOPE, _never_disconnect, send), 5)
    assert closed.is_set()
    assert lease.manager.active_connections == 0
    assert send.body_count == 3  # retry + event + 结束空 body
    assert [m["type"] for m in send.messages][0] == "http.response.start"


async def test_send_timeout_bounds_permanently_blocked_send() -> None:
    lease = _Lease()
    closed = asyncio.Event()
    send = RecordingSend(block_after_bodies=0)
    response = _response(_body(closed), lease.lease, send_timeout=0.1)
    started = asyncio.get_running_loop().time()
    await asyncio.wait_for(response(SCOPE, _never_disconnect, send), 2)
    elapsed = asyncio.get_running_loop().time() - started
    assert send.blocked.is_set()
    assert elapsed < 1.5
    assert closed.is_set()
    assert lease.manager.active_connections == 0
    # 超时后配额可恢复；重复释放不会把计数减成负数。
    lease.lease.release()
    assert lease.manager.acquire(lease.user) is AcquireResult.OK
    assert lease.manager.active_connections == 1


async def test_connection_deadline_cancels_blocked_send() -> None:
    lease = _Lease()
    closed = asyncio.Event()
    send = RecordingSend(block_after_bodies=0)
    response = _response(_body(closed), lease.lease, deadline_in=0.1, send_timeout=5.0)
    started = asyncio.get_running_loop().time()
    await asyncio.wait_for(response(SCOPE, _never_disconnect, send), 2)
    elapsed = asyncio.get_running_loop().time() - started
    assert elapsed < 1.5
    assert closed.is_set()
    assert lease.manager.active_connections == 0


async def test_shutdown_cancels_blocked_send() -> None:
    lease = _Lease()
    closed = asyncio.Event()
    send = RecordingSend(block_after_bodies=0)
    shutdown = asyncio.Event()
    response = _response(_body(closed), lease.lease, shutdown=shutdown, send_timeout=5.0)
    asyncio.get_running_loop().call_later(0.05, shutdown.set)
    await asyncio.wait_for(response(SCOPE, _never_disconnect, send), 2)
    assert closed.is_set()
    assert lease.manager.active_connections == 0


async def test_client_disconnect_cancels_blocked_send() -> None:
    lease = _Lease()
    closed = asyncio.Event()
    send = RecordingSend(block_after_bodies=0)
    response = _response(_body(closed), lease.lease, send_timeout=5.0)
    await asyncio.wait_for(response(SCOPE, _disconnect_after(0.05), send), 2)
    assert lease.manager.active_connections == 0


async def test_send_failure_after_partial_delivery_still_releases() -> None:
    lease = _Lease()
    closed = asyncio.Event()
    send = RecordingSend(block_after_bodies=2)
    response = _response(_body(closed), lease.lease, send_timeout=0.1)
    await asyncio.wait_for(response(SCOPE, _never_disconnect, send), 2)
    # 前两条 body（retry + 首个公开事件）已发送，第三条阻塞后超时。
    assert send.blocked.is_set()
    assert send.body_count == 3
    bodies = [
        message["body"]
        for message in send.messages
        if message["type"] == "http.response.body" and message.get("body")
    ]
    assert b"task_started" in b"".join(bodies)
    assert closed.is_set()
    assert lease.manager.active_connections == 0


async def test_shutdown_grace_delivers_comment_and_releases_lease() -> None:
    lease = _Lease()
    shutdown = asyncio.Event()
    closed = asyncio.Event()

    async def body() -> Any:
        try:
            yield "retry: 0\n\n"
            await shutdown.wait()
            yield ": server_shutdown\n\n"
        finally:
            closed.set()

    send = RecordingSend()
    response = _response(body(), lease.lease, shutdown=shutdown, shutdown_grace=0.5)
    asyncio.get_running_loop().call_later(0.05, shutdown.set)
    await asyncio.wait_for(response(SCOPE, _never_disconnect, send), 2)

    bodies = [
        message["body"]
        for message in send.messages
        if message["type"] == "http.response.body" and message.get("body")
    ]
    assert any(b": server_shutdown" in chunk for chunk in bodies)
    assert closed.is_set()
    assert lease.manager.active_connections == 0


async def test_shutdown_grace_is_bounded_when_generator_is_stuck() -> None:
    lease = _Lease()
    shutdown = asyncio.Event()
    closed = asyncio.Event()

    async def body() -> Any:
        try:
            yield "retry: 0\n\n"
            await asyncio.Event().wait()
        finally:
            closed.set()

    send = RecordingSend()
    response = _response(body(), lease.lease, shutdown=shutdown, shutdown_grace=0.2)
    asyncio.get_running_loop().call_later(0.05, shutdown.set)
    loop = asyncio.get_running_loop()
    started = loop.time()
    await asyncio.wait_for(response(SCOPE, _never_disconnect, send), 2)
    elapsed = loop.time() - started
    assert 0.1 <= elapsed < 1.5
    assert closed.is_set()
    assert lease.manager.active_connections == 0


async def test_response_failure_logs_safe_exception_type(
    caplog: Any,
) -> None:
    lease = _Lease()
    marker = "FICTIONAL_SECRET_MARKER_F5"

    async def body() -> Any:
        yield "retry: 0\n\n"
        raise RuntimeError(f"provider response {marker}")

    send = RecordingSend()
    response = _response(body(), lease.lease)
    with caplog.at_level(logging.WARNING, logger="app.services.sse"):
        await asyncio.wait_for(response(SCOPE, _never_disconnect, send), 2)

    assert lease.manager.active_connections == 0
    failures = [record for record in caplog.records if record.getMessage() == "sse_response_failed"]
    assert failures
    assert getattr(failures[-1], "extra_fields", {})["exception_type"] == "RuntimeError"
    assert marker not in caplog.text
    assert marker not in str(getattr(failures[-1], "extra_fields", {}))


def _service(*, max_connection_seconds: float) -> SSEStreamService:
    return SSEStreamService(
        query=cast(RunEventQueryService, object()),
        poll_interval_seconds=1.0,
        heartbeat_interval_seconds=30.0,
        access_recheck_seconds=30.0,
        max_connection_seconds=max_connection_seconds,
        batch_size=200,
        retry_milliseconds=3000,
        db_error_retries=3,
    )


async def test_token_expiry_deadline_is_selected_when_shorter() -> None:
    service = _service(max_connection_seconds=900)
    principal = SSEPrincipal(
        user_id=uuid.uuid4(),
        token_version=0,
        token_expires_at=datetime.now(UTC) + timedelta(seconds=1),
    )
    deadline, reason = service.connection_deadline(principal)
    assert reason == "token_expired"
    remaining = deadline - asyncio.get_running_loop().time()
    assert 0.0 < remaining <= 1.5


async def test_max_connection_deadline_is_selected_when_shorter() -> None:
    service = _service(max_connection_seconds=0.5)
    principal = SSEPrincipal(
        user_id=uuid.uuid4(),
        token_version=0,
        token_expires_at=datetime.now(UTC) + timedelta(seconds=1000),
    )
    deadline, reason = service.connection_deadline(principal)
    assert reason == "connection_expired"
    remaining = deadline - asyncio.get_running_loop().time()
    assert 0.0 < remaining <= 1.0
