"""Opt-in real Redis integration tests for A2 Lua rate limiting.

Set TASKFORGE_TEST_REDIS_URL to a dedicated loopback test Redis and
TASKFORGE_TEST_REDIS_ALLOW=1 to run. The fixture refuses the default dev ports
and never falls back to the application REDIS_URL.

Every test uses a unique key prefix and only deletes keys under that prefix.
The short windows used here are test-local policies; production policy windows
remain 60 seconds.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from redis import asyncio as aioredis

from app.ratelimit.backend import RedisRateLimitBackend
from app.ratelimit.policies import Algorithm, Dimension
from tests.integration._rate_limit_redis_support import (
    cleanup_prefix,
    make_policy,
    redis_now_ms,
    redis_settings,
    redis_test_available,
    resolve_redis_url,
    sleep_past_window_boundary,
    unique_prefix,
    wait_for_fresh_window,
    wait_for_late_window,
)

pytestmark = pytest.mark.skipif(
    not redis_test_available(),
    reason="real Redis integration requires TASKFORGE_TEST_REDIS_URL and ALLOW=1",
)


@pytest_asyncio.fixture
async def redis_env() -> AsyncIterator[tuple[str, str, list[RedisRateLimitBackend]]]:
    url = resolve_redis_url()
    prefix = unique_prefix()
    backends: list[RedisRateLimitBackend] = []
    try:
        yield url, prefix, backends
    finally:
        for backend in backends:
            await backend.close()
        await cleanup_prefix(url, prefix)


def _backend(url: str, prefix: str, backends: list[RedisRateLimitBackend]) -> RedisRateLimitBackend:
    backend = RedisRateLimitBackend(redis_settings(url, prefix))
    backends.append(backend)
    return backend


@pytest.mark.asyncio
async def test_two_clients_share_fixed_window_limit(
    redis_env: tuple[str, str, list[RedisRateLimitBackend]],
) -> None:
    url, prefix, backends = redis_env
    first = _backend(url, prefix, backends)
    second = _backend(url, prefix, backends)
    policy = make_policy("it_fixed_shared", limit=2, window_seconds=60)
    subject = "203.0.113.10"
    await wait_for_fresh_window(1)
    assert (await first.evaluate(policy, subject)).allowed is True
    assert (await first.evaluate(policy, subject)).allowed is True
    third = await second.evaluate(policy, subject)
    assert third.allowed is False
    assert third.remaining == 0
    assert third.retry_after_ms >= 1


@pytest.mark.asyncio
async def test_fixed_window_rotation_allows_again(
    redis_env: tuple[str, str, list[RedisRateLimitBackend]],
) -> None:
    url, prefix, backends = redis_env
    backend = _backend(url, prefix, backends)
    policy = make_policy("it_fixed_rotation", limit=2, window_seconds=1)
    subject = "198.51.100.20"
    await wait_for_fresh_window(1)
    first = await backend.evaluate(policy, subject)
    second = await backend.evaluate(policy, subject)
    rejected = await backend.evaluate(policy, subject)
    assert first.allowed is True and first.remaining == 1
    assert second.allowed is True and second.remaining == 0
    assert rejected.allowed is False and rejected.remaining == 0
    await sleep_past_window_boundary(1)
    rotated = await backend.evaluate(policy, subject)
    assert rotated.allowed is True
    assert rotated.remaining == 1


@pytest.mark.asyncio
async def test_fixed_window_boundary_burst_is_allowed(
    redis_env: tuple[str, str, list[RedisRateLimitBackend]],
) -> None:
    """Fixed windows allow up to 2×limit across a boundary by design."""
    url, prefix, backends = redis_env
    backend = _backend(url, prefix, backends)
    policy = make_policy("it_fixed_boundary", limit=2, window_seconds=1)
    subject = "198.51.100.21"
    await wait_for_late_window(1)
    before = [await backend.evaluate(policy, subject) for _ in range(2)]
    await sleep_past_window_boundary(1)
    after = [await backend.evaluate(policy, subject) for _ in range(2)]
    assert all(decision.allowed for decision in before + after)


@pytest.mark.asyncio
async def test_sliding_window_decays_and_retry_after_is_usable(
    redis_env: tuple[str, str, list[RedisRateLimitBackend]],
) -> None:
    url, prefix, backends = redis_env
    backend = _backend(url, prefix, backends)
    policy = make_policy(
        "it_sliding_decay",
        limit=2,
        window_seconds=2,
        algorithm=Algorithm.SLIDING,
        dimension=Dimension.USER,
    )
    subject = "sliding-user-1"
    await wait_for_fresh_window(2)
    assert (await backend.evaluate(policy, subject)).allowed is True
    assert (await backend.evaluate(policy, subject)).allowed is True
    rejected = await backend.evaluate(policy, subject)
    assert rejected.allowed is False
    assert rejected.remaining == 0
    assert 1 <= rejected.retry_after_ms <= 2100
    await asyncio.sleep(rejected.retry_after_ms / 1000 + 0.05)
    decayed = await backend.evaluate(policy, subject)
    assert decayed.allowed is True
    assert decayed.remaining == 0
    again_rejected = await backend.evaluate(policy, subject)
    assert again_rejected.allowed is False


@pytest.mark.asyncio
async def test_sliding_window_recovers_after_idle_windows(
    redis_env: tuple[str, str, list[RedisRateLimitBackend]],
) -> None:
    url, prefix, backends = redis_env
    backend = _backend(url, prefix, backends)
    policy = make_policy(
        "it_sliding_idle",
        limit=2,
        window_seconds=2,
        algorithm=Algorithm.SLIDING,
        dimension=Dimension.USER,
    )
    subject = "sliding-user-2"
    await wait_for_fresh_window(2)
    assert (await backend.evaluate(policy, subject)).allowed is True
    assert (await backend.evaluate(policy, subject)).allowed is True
    await asyncio.sleep(2 * 2 + 0.2)
    recovered = await backend.evaluate(policy, subject)
    assert recovered.allowed is True
    assert recovered.remaining == 1


@pytest.mark.asyncio
async def test_sliding_window_rejections_do_not_consume_extra_quota(
    redis_env: tuple[str, str, list[RedisRateLimitBackend]],
) -> None:
    url, prefix, backends = redis_env
    backend = _backend(url, prefix, backends)
    policy = make_policy(
        "it_sliding_no_extra",
        limit=3,
        window_seconds=60,
        algorithm=Algorithm.SLIDING,
        dimension=Dimension.USER,
    )
    subject = "sliding-user-3"
    decisions = [await backend.evaluate(policy, subject) for _ in range(6)]
    assert sum(1 for decision in decisions if decision.allowed) == 3
    assert all(decision.remaining >= 0 for decision in decisions)
    assert all(decision.remaining == 0 for decision in decisions[3:])
    other = await backend.evaluate(policy, "sliding-user-4")
    assert other.allowed is True
    assert other.remaining == 2


@pytest.mark.asyncio
async def test_concurrent_clients_do_not_exceed_limit(
    redis_env: tuple[str, str, list[RedisRateLimitBackend]],
) -> None:
    url, prefix, backends = redis_env
    clients = [_backend(url, prefix, backends) for _ in range(4)]
    policy = make_policy(
        "it_concurrent",
        limit=12,
        window_seconds=2,
        algorithm=Algorithm.SLIDING,
        dimension=Dimension.USER,
    )
    subject = "concurrent-user"
    await wait_for_fresh_window(2)
    results = await asyncio.gather(
        *[client.evaluate(policy, subject) for client in clients for _ in range(10)]
    )
    assert sum(1 for decision in results if decision.allowed) == 12
    assert all(decision.remaining >= 0 for decision in results)


@pytest.mark.asyncio
async def test_noscript_reload_and_key_isolation(
    redis_env: tuple[str, str, list[RedisRateLimitBackend]],
) -> None:
    url, prefix, backends = redis_env
    backend = _backend(url, prefix, backends)
    policy = make_policy("it_noscript", limit=1, window_seconds=60)
    assert (await backend.evaluate(policy, "198.51.100.1")).allowed is True
    assert (await backend.evaluate(policy, "198.51.100.2")).allowed is True
    client = aioredis.from_url(url=url, decode_responses=True)
    try:
        # This is a dedicated test instance for this round, not a shared Redis.
        await client.execute_command("SCRIPT", "FLUSH")
    finally:
        await client.aclose()
    # NOSCRIPT must reload and continue; the same subject is now rejected.
    rejected = await backend.evaluate(policy, "198.51.100.1")
    assert rejected.allowed is False
    assert rejected.remaining == 0
    # A different subject still has its own isolated counter.
    assert (await backend.evaluate(policy, "198.51.100.3")).allowed is True


@pytest.mark.asyncio
async def test_ttl_is_finite_and_keys_are_namespaced(
    redis_env: tuple[str, str, list[RedisRateLimitBackend]],
) -> None:
    url, prefix, backends = redis_env
    backend = _backend(url, prefix, backends)
    fixed = make_policy("it_ttl_fixed", limit=1, window_seconds=1)
    sliding = make_policy(
        "it_ttl_sliding",
        limit=1,
        window_seconds=1,
        algorithm=Algorithm.SLIDING,
        dimension=Dimension.USER,
        fail_open=True,
    )
    await wait_for_fresh_window(1)
    assert (await backend.evaluate(fixed, "198.51.100.30")).allowed is True
    assert (await backend.evaluate(fixed, "198.51.100.31")).allowed is True
    assert (await backend.evaluate(sliding, "ttl-user")).allowed is True

    client = aioredis.from_url(url=url, decode_responses=True)
    try:
        now_ms = await redis_now_ms(url)
        window_start = now_ms // 1000 * 1000
        fixed_expiry = window_start + 1000 + 5000
        sliding_expiry = window_start + 2000 + 5000
        fixed_expiries: list[int] = []
        sliding_expiries: list[int] = []
        keys = [key async for key in client.scan_iter(match=f"{prefix}:*")]
        assert len(keys) == 3
        for key in keys:
            assert ":test:v1:" in key
            assert "198.51.100." not in key
            assert "ttl-user" not in key
            assert 0 < await client.pttl(key)
            expiry = await client.pexpiretime(key)
            if ":it_ttl_fixed:" in key:
                assert abs(expiry - fixed_expiry) <= 1_200
                fixed_expiries.append(expiry)
            else:
                assert ":it_ttl_sliding:" in key
                assert abs(expiry - sliding_expiry) <= 1_200
                sliding_expiries.append(expiry)
        assert len(fixed_expiries) == 2
        assert len(sliding_expiries) == 1
        # Sliding keys must outlive fixed keys by the next window, because they
        # are still read as "previous" during that next window.
        assert sliding_expiries[0] - max(fixed_expiries) == 1000

        wait_until = window_start + 2000 + 5000 + 300
        current = await redis_now_ms(url)
        if current < wait_until:
            await asyncio.sleep((wait_until - current) / 1000)
        remaining = [key async for key in client.scan_iter(match=f"{prefix}:*")]
        assert remaining == []
    finally:
        await client.aclose()

    fresh = await backend.evaluate(fixed, "198.51.100.30")
    assert fresh.allowed is True
    assert fresh.remaining == 0


@pytest.mark.asyncio
async def test_sliding_previous_window_participates_beyond_grace(
    redis_env: tuple[str, str, list[RedisRateLimitBackend]],
) -> None:
    """A 10s window is longer than the 5s grace; previous weight must survive."""
    url, prefix, backends = redis_env
    backend = _backend(url, prefix, backends)
    policy = make_policy(
        "it_sliding_ttl",
        limit=10,
        window_seconds=10,
        algorithm=Algorithm.SLIDING,
        dimension=Dimension.USER,
    )
    subject = "sliding-ttl-user"
    await wait_for_fresh_window(10, max_fraction=0.1)
    decisions = [await backend.evaluate(policy, subject) for _ in range(10)]
    assert sum(1 for decision in decisions if decision.allowed) == 10
    window_end = decisions[0].reset_at_ms
    window_start = window_end - 10_000

    client = aioredis.from_url(url=url, decode_responses=True)
    try:
        keys = [key async for key in client.scan_iter(match=f"{prefix}:*")]
        assert len(keys) == 1
        assert abs(await client.pexpiretime(keys[0]) - (window_start + 25_000)) <= 1_200

        # 5.3s into the next window: past the old 5s TTL bug boundary.
        wait_until = window_start + 10_000 + 5_300
        current = await redis_now_ms(url)
        if current < wait_until:
            await asyncio.sleep((wait_until - current) / 1000)
        surviving = [key async for key in client.scan_iter(match=f"{prefix}:*")]
        assert len(surviving) == 1
    finally:
        await client.aclose()

    second_window = [await backend.evaluate(policy, subject) for _ in range(10)]
    allowed_again = sum(1 for decision in second_window if decision.allowed)
    # Weighted previous window ≈ 10 × (10 - 5.3) / 10 = 4.7 → 5 allowed.
    assert 4 <= allowed_again <= 6
    assert allowed_again < 10
    assert second_window[0].remaining in {4, 5}


@pytest.mark.asyncio
async def test_production_60s_window_ttl_covers_next_window(
    redis_env: tuple[str, str, list[RedisRateLimitBackend]],
) -> None:
    url, prefix, backends = redis_env
    backend = _backend(url, prefix, backends)
    fixed = make_policy("it_prod_fixed", limit=1, window_seconds=60)
    sliding = make_policy(
        "it_prod_sliding",
        limit=1,
        window_seconds=60,
        algorithm=Algorithm.SLIDING,
        dimension=Dimension.USER,
    )
    fixed_decision = await backend.evaluate(fixed, "198.51.100.60")
    sliding_decision = await backend.evaluate(sliding, "prod-user")
    assert fixed_decision.allowed is True
    assert sliding_decision.allowed is True

    client = aioredis.from_url(url=url, decode_responses=True)
    try:
        keys = [key async for key in client.scan_iter(match=f"{prefix}:*")]
        assert len(keys) == 2
        for key in keys:
            expiry = await client.pexpiretime(key)
            if ":it_prod_fixed:" in key:
                assert abs(expiry - (fixed_decision.reset_at_ms + 5_000)) <= 1_200
            else:
                assert ":it_prod_sliding:" in key
                # Full participation: next window end + grace.
                assert abs(expiry - (sliding_decision.reset_at_ms + 65_000)) <= 1_200
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_namespaces_isolate_subjects_policies_and_dimensions(
    redis_env: tuple[str, str, list[RedisRateLimitBackend]],
) -> None:
    url, prefix, backends = redis_env
    backend = _backend(url, prefix, backends)
    fixed_ip = make_policy("it_ns_fixed", limit=1, window_seconds=60)
    sliding_user = make_policy(
        "it_ns_sliding",
        limit=1,
        window_seconds=60,
        algorithm=Algorithm.SLIDING,
        dimension=Dimension.USER,
    )
    assert (await backend.evaluate(fixed_ip, "203.0.113.50")).allowed is True
    assert (await backend.evaluate(fixed_ip, "203.0.113.51")).allowed is True
    assert (await backend.evaluate(sliding_user, "shared-looking-id")).allowed is True

    client = aioredis.from_url(url=url, decode_responses=True)
    try:
        keys = [key async for key in client.scan_iter(match=f"{prefix}:*")]
        assert len(keys) == len(set(keys)) == 3
        assert sum(":ip:" in key for key in keys) == 2
        assert sum(":user:" in key for key in keys) == 1
        assert sum(":it_ns_fixed:" in key for key in keys) == 2
        assert sum(":it_ns_sliding:" in key for key in keys) == 1
    finally:
        await client.aclose()
