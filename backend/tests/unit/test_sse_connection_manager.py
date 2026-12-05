"""SSE 进程内连接配额与停机协调单元验收（Batch 04-B）。"""

from __future__ import annotations

import asyncio
import uuid

import pytest

from app.services.sse import AcquireResult, SSEConnectionManager


async def test_per_user_limit_is_enforced_and_released() -> None:
    manager = SSEConnectionManager(max_connections_per_user=2, max_global_connections=1000)
    user = uuid.uuid4()
    assert manager.acquire(user) is AcquireResult.OK
    assert manager.acquire(user) is AcquireResult.OK
    assert manager.acquire(user) is AcquireResult.LIMIT
    # 其他用户不受影响：配额按用户隔离，而不是全局。
    assert manager.acquire(uuid.uuid4()) is AcquireResult.OK
    manager.release(user)
    assert manager.acquire(user) is AcquireResult.OK


async def test_lease_release_is_idempotent() -> None:
    manager = SSEConnectionManager(max_connections_per_user=1, max_global_connections=1000)
    user = uuid.uuid4()
    assert manager.acquire(user) is AcquireResult.OK
    lease = manager.lease(user)
    lease.release()
    lease.release()  # 生成器 finally 与响应 finally 双重调用必须只释放一次
    assert manager.active_connections == 0
    assert manager.acquire(user) is AcquireResult.OK


async def test_shutdown_refuses_new_connections_and_drains_active() -> None:
    manager = SSEConnectionManager(max_connections_per_user=5, max_global_connections=1000)
    user = uuid.uuid4()
    assert manager.acquire(user) is AcquireResult.OK
    manager.request_shutdown()
    assert manager.shutting_down is True
    assert manager.acquire(uuid.uuid4()) is AcquireResult.SHUTDOWN

    async def release_soon() -> None:
        await asyncio.sleep(0.05)
        manager.release(user)

    await asyncio.gather(release_soon(), manager.shutdown(timeout_seconds=1.0))
    assert manager.active_connections == 0


async def test_shutdown_wait_is_bounded() -> None:
    manager = SSEConnectionManager(max_connections_per_user=5, max_global_connections=1000)
    user = uuid.uuid4()
    assert manager.acquire(user) is AcquireResult.OK
    loop = asyncio.get_running_loop()
    started = loop.time()
    await manager.shutdown(timeout_seconds=0.1)
    elapsed = loop.time() - started
    assert elapsed < 1.0
    # 超时后仍然拒绝新连接，但不会无限等待。
    assert manager.shutting_down is True
    manager.release(user)


@pytest.mark.parametrize("value", [1, 5, 100])
async def test_limit_boundaries(value: int) -> None:
    manager = SSEConnectionManager(max_connections_per_user=value, max_global_connections=1000)
    user = uuid.uuid4()
    for _ in range(value):
        assert manager.acquire(user) is AcquireResult.OK
    assert manager.acquire(user) is AcquireResult.LIMIT
    for _ in range(value):
        manager.release(user)
    assert manager.active_connections == 0


async def test_global_limit_is_enforced_without_partial_registration() -> None:
    manager = SSEConnectionManager(max_connections_per_user=2, max_global_connections=3)
    first, second = uuid.uuid4(), uuid.uuid4()
    assert manager.acquire(first) is AcquireResult.OK
    assert manager.acquire(first) is AcquireResult.OK
    assert manager.acquire(second) is AcquireResult.OK
    assert manager.active_connections == 3
    # Global rejection must not increment the second user's count.
    assert manager.acquire(second) is AcquireResult.GLOBAL_LIMIT
    assert manager.active_connections == 3
    manager.release(first)
    assert manager.acquire(second) is AcquireResult.OK
    assert manager.active_connections == 3


async def test_per_user_limit_is_checked_before_global_count_is_consumed() -> None:
    manager = SSEConnectionManager(max_connections_per_user=1, max_global_connections=2)
    first, second = uuid.uuid4(), uuid.uuid4()
    assert manager.acquire(first) is AcquireResult.OK
    assert manager.acquire(first) is AcquireResult.LIMIT
    # The rejected per-user attempt did not consume the second global slot.
    assert manager.acquire(second) is AcquireResult.OK
    assert manager.active_connections == 2


async def test_global_release_with_unknown_user_does_not_go_negative() -> None:
    manager = SSEConnectionManager(max_connections_per_user=1, max_global_connections=2)
    user = uuid.uuid4()
    manager.release(user)  # unknown / late release
    assert manager.active_connections == 0
    assert manager.acquire(user) is AcquireResult.OK
    manager.release(user)
    manager.release(user)  # duplicate release
    assert manager.active_connections == 0
    assert manager._counts == {}


def test_global_limit_must_cover_per_user_limit() -> None:
    with pytest.raises(ValueError):
        SSEConnectionManager(max_connections_per_user=5, max_global_connections=4)
