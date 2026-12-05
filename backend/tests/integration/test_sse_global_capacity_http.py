"""Real Uvicorn multi-connection SSE capacity lifecycle (Batch 03-B-D D3)."""

from __future__ import annotations

import asyncio
import socket
import uuid
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.agent.coordinator import ExecutionCoordinator
from app.services.event_query import StreamAccess
from app.services.sse import (
    AcquireResult,
    SSEConnectionManager,
    SSEPrincipal,
    SSEResponse,
    SSEStreamService,
)
from tests.conftest import make_settings
from tests.integration.test_sse_shutdown_http import _AccessQuery


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _wait_until(predicate: Any, *, limit_seconds: float = 10.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + limit_seconds
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition was not reached before timeout")


async def test_sse_connections_are_independent_from_runtime_execution_slots(
    migrated_db: str, session_factory: Any
) -> None:
    manager = SSEConnectionManager(max_connections_per_user=5, max_global_connections=30)
    users = [uuid.uuid4() for _ in range(3)]
    for user in users:
        assert manager.acquire(user) is AcquireResult.OK
    settings = make_settings(migrated_db, max_concurrent_tasks=5)
    coordinator = ExecutionCoordinator(
        settings=settings,
        session_factory=session_factory,
        handler=object(),  # type: ignore[arg-type]
    )
    try:
        for _ in range(5):
            assert await coordinator.try_acquire_execution_slot() is True
        assert coordinator.available_slots == 0
        assert await coordinator.try_acquire_execution_slot() is False
        # SSE registrations do not consume or alter the execution semaphore.
        assert manager.active_connections == 3
    finally:
        for _ in range(5):
            coordinator.release_execution_slot()
        for user in users:
            manager.release(user)
    assert manager.active_connections == 0
    assert coordinator.available_slots == 5


async def test_global_and_user_sse_capacity_over_real_http() -> None:
    manager = SSEConnectionManager(max_connections_per_user=2, max_global_connections=5)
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
        heartbeat_interval_seconds=0.1,
        access_recheck_seconds=30.0,
        max_connection_seconds=30.0,
        batch_size=10,
        retry_milliseconds=0,
        db_error_retries=1,
    )
    users = [uuid.uuid4() for _ in range(4)]
    app = FastAPI()

    @app.get("/stream/{index}")
    async def stream(index: int) -> Any:
        principal = SSEPrincipal(user_id=users[index], token_version=0, token_expires_at=None)
        acquired = manager.acquire(principal.user_id)
        if acquired is AcquireResult.LIMIT:
            return JSONResponse(status_code=429, content={"code": 42901})
        if acquired is AcquireResult.GLOBAL_LIMIT:
            return JSONResponse(status_code=503, content={"code": 50301})
        if acquired is AcquireResult.SHUTDOWN:
            return JSONResponse(status_code=503, content={"code": 50301})
        lease = manager.lease(principal.user_id)
        deadline, reason = service.connection_deadline(principal)
        return SSEResponse(
            service.stream(
                run_id=uuid.uuid4(),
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

    releases = [asyncio.Event() for _ in range(6)]
    statuses: dict[int, int] = {}
    responses: dict[int, httpx.Response] = {}
    clients: list[httpx.AsyncClient] = []

    async def hold(index: int, release: asyncio.Event, slot: int) -> None:
        client = httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}",
            timeout=httpx.Timeout(5.0, read=None),
        )
        clients.append(client)
        request = client.build_request("GET", f"/stream/{index}")
        response = await client.send(request, stream=True)
        responses[slot] = response
        statuses[index] = response.status_code
        try:
            if response.status_code == 200:
                await response.aiter_lines().__anext__()
                await release.wait()
        finally:
            await response.aclose()
            await client.aclose()

    async def open_held(index: int) -> None:
        slot = len(tasks)
        task = asyncio.create_task(hold(index, releases[slot], slot))
        tasks.append(task)
        await _wait_until(lambda: len(responses) >= slot + 1)

    tasks: list[asyncio.Task[None]] = []
    try:
        # user0 fills its per-user quota (2); user1 holds one more (global 3/5).
        await open_held(0)
        await open_held(0)
        await open_held(1)
        assert manager.active_connections == 3

        # Per-user rejection happens before any registration while global room
        # remains (global 5, active 3).
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=5.0) as client:
            per_user = await client.get("/stream/0")
        assert per_user.status_code == 429
        assert per_user.json()["code"] == 42901
        assert manager.active_connections == 3

        # Fill the remaining global capacity with a third user.
        await open_held(2)
        await open_held(2)
        assert manager.active_connections == 5

        # A fourth user is rejected by the process-wide cap with 503/50301.
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=5.0) as client:
            global_reject = await client.get("/stream/3")
        assert global_reject.status_code == 503
        assert global_reject.json()["code"] == 50301
        assert manager.active_connections == 5
    finally:
        # Shutdown wakes every held stream; all quota is released exactly once.
        manager.request_shutdown()
        for event in releases:
            event.set()
        for response in responses.values():
            await response.aclose()
        for client in clients:
            await client.aclose()
        try:
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=5)
        except TimeoutError:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        await _wait_until(lambda: manager.active_connections == 0, limit_seconds=10)
        server.should_exit = True
        await asyncio.wait_for(server_task, 10)
