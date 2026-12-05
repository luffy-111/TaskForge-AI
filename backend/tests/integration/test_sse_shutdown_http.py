"""真实 Uvicorn HTTP 停机验收：server_shutdown 注释与正常响应完成（04-B F3）。"""

from __future__ import annotations

import asyncio
import logging
import socket
import uuid
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI

from app.services.event_query import EventBatch, PollResult, StreamAccess
from app.services.sse import (
    SERVER_SHUTDOWN_FRAME,
    AcquireResult,
    SSEConnectionManager,
    SSEPrincipal,
    SSEResponse,
    SSEStreamService,
)


class _AccessQuery:
    """最小只读查询：运行中、无新事件；用于驱动真实 SSE 响应生命周期。"""

    def __init__(self, access: StreamAccess) -> None:
        self._access = access

    async def check_access(self, **_kwargs: Any) -> StreamAccess:
        return self._access

    async def poll(self, *, after_sequence: int, limit: int, **_kwargs: Any) -> PollResult:
        return PollResult(
            batch=EventBatch(
                items=[],
                scanned_through=after_sequence,
                terminal_emitted=False,
            ),
            access=self._access,
        )


class _LogCapture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _measure_shutdown_over_http() -> tuple[list[str], list[str], int]:
    manager = SSEConnectionManager(max_connections_per_user=2, max_global_connections=1000)
    user_id = uuid.uuid4()
    access = StreamAccess(
        task_id=uuid.uuid4(),
        status="running",
        last_event_sequence=0,
        token_version=0,
        user_status="active",
        locked_until=None,
    )
    service = SSEStreamService(
        query=_AccessQuery(access),  # type: ignore[arg-type]
        poll_interval_seconds=0.05,
        heartbeat_interval_seconds=30.0,
        access_recheck_seconds=30.0,
        max_connection_seconds=30.0,
        batch_size=10,
        retry_milliseconds=0,
        db_error_retries=1,
    )
    principal = SSEPrincipal(user_id=user_id, token_version=0, token_expires_at=None)
    run_id = uuid.uuid4()

    app = FastAPI()

    @app.get("/stream")
    async def stream() -> SSEResponse:
        assert manager.acquire(user_id) is AcquireResult.OK
        lease = manager.lease(user_id)
        deadline, reason = service.connection_deadline(principal)
        return SSEResponse(
            service.stream(
                run_id=run_id,
                principal=principal,
                last_event_id=0,
                shutdown=manager.shutdown_event,
                deadline=deadline,
                deadline_reason=reason,
            ),
            lease=lease,
            deadline=deadline,
            shutdown_event=manager.shutdown_event,
            send_timeout_seconds=2.0,
            shutdown_grace_seconds=0.05,
            media_type="text/event-stream",
        )

    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            lifespan="off",
            access_log=False,
            timeout_graceful_shutdown=5,
        )
    )
    server_task = asyncio.create_task(server.serve())
    for _ in range(200):
        if server.started:
            break
        if server_task.done():
            await server_task
            raise AssertionError("uvicorn exited before starting")
        await asyncio.sleep(0.02)
    assert server.started

    capture = _LogCapture()
    error_logger = logging.getLogger("uvicorn.error")
    error_logger.addHandler(capture)
    lines: list[str] = []
    started = asyncio.get_running_loop().time()
    try:
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}",
            timeout=httpx.Timeout(5.0, read=None),
        ) as client:
            async with client.stream("GET", "/stream") as response:
                assert response.status_code == 200
                trigger = asyncio.create_task(_request_shutdown(manager))
                async for line in response.aiter_lines():
                    lines.append(line)
                await trigger
        elapsed_ms = int((asyncio.get_running_loop().time() - started) * 1000)
        for _ in range(100):
            if manager.active_connections == 0:
                break
            await asyncio.sleep(0.01)
        assert manager.active_connections == 0
    finally:
        error_logger.removeHandler(capture)
        server.should_exit = True
        await asyncio.wait_for(server_task, 10)

    return lines, capture.messages, elapsed_ms


async def _request_shutdown(manager: SSEConnectionManager) -> None:
    await asyncio.sleep(0.1)
    manager.request_shutdown()


async def test_server_shutdown_comment_is_delivered_over_real_http() -> None:
    lines, log_messages, elapsed_ms = await _measure_shutdown_over_http()

    assert SERVER_SHUTDOWN_FRAME.strip() == ": server_shutdown"
    assert any(line.strip() == ": server_shutdown" for line in lines)
    assert elapsed_ms < 5_000
    incomplete = [message for message in log_messages if "without completing response" in message]
    assert incomplete == [], incomplete
    assert [message for message in log_messages if "Exception in ASGI application" in message] == []
