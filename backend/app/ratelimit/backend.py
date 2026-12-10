"""Redis Lua backend for atomic rate-limit decisions."""

from __future__ import annotations

from typing import Protocol, cast

from redis import asyncio as aioredis
from redis.exceptions import NoScriptError

from app.core.config import Settings
from app.ratelimit.decision import RateLimitDecision, RateLimitProtocolError
from app.ratelimit.identity import subject_hash
from app.ratelimit.policies import Algorithm, Policy

_TTL_GRACE_MS = 5_000

_FIXED_WINDOW_LUA = """
local now_parts = redis.call('TIME')
local now_ms = tonumber(now_parts[1]) * 1000 + math.floor(tonumber(now_parts[2]) / 1000)
local window_ms = tonumber(ARGV[1])
local limit = tonumber(ARGV[2])
local grace_ms = tonumber(ARGV[3])
local window = math.floor(now_ms / window_ms)
local key = KEYS[1] .. ':' .. window
local current = tonumber(redis.call('GET', key) or '0')
local allowed = 0
if current < limit then
  current = redis.call('INCR', key)
  allowed = 1
end
redis.call('PEXPIREAT', key, (window + 1) * window_ms + grace_ms)
local reset_at = (window + 1) * window_ms
local retry_after = 0
if allowed == 0 then
  retry_after = math.max(1, reset_at - now_ms)
end
local remaining = limit - current
if remaining < 0 then remaining = 0 end
return {allowed, limit, remaining, reset_at, retry_after}
"""

_SLIDING_WINDOW_LUA = """
local now_parts = redis.call('TIME')
local now_ms = tonumber(now_parts[1]) * 1000 + math.floor(tonumber(now_parts[2]) / 1000)
local window_ms = tonumber(ARGV[1])
local limit = tonumber(ARGV[2])
local grace_ms = tonumber(ARGV[3])
local window = math.floor(now_ms / window_ms)
local elapsed = now_ms - window * window_ms
local current_key = KEYS[1] .. ':cur:' .. window
local previous_key = KEYS[1] .. ':cur:' .. (window - 1)
local current = tonumber(redis.call('GET', current_key) or '0')
local previous = tonumber(redis.call('GET', previous_key) or '0')
local ratio = (window_ms - elapsed) / window_ms
local weighted = previous * ratio + current
local allowed = 0
if weighted < limit then
  allowed = 1
  current = redis.call('INCR', current_key)
  weighted = weighted + 1
end
-- A key written in window N is read as "previous" during window N+1, so it
-- must survive until the end of N+1 (absolute expiry from this Redis TIME).
redis.call('PEXPIREAT', current_key, (window + 2) * window_ms + grace_ms)
redis.call('PEXPIREAT', previous_key, (window + 1) * window_ms + grace_ms)
local remaining = math.floor(limit - weighted)
if remaining < 0 then remaining = 0 end
local reset_at = (window + 1) * window_ms
local retry_after = 0
if allowed == 0 then
  if current >= limit then
    local boundary_wait = reset_at - now_ms
    local decay_wait = 0
    if current > 0 then
      decay_wait = window_ms * (1 - limit / current)
    end
    retry_after = math.max(1, math.ceil(boundary_wait + decay_wait) + 1)
  elseif previous > 0 then
    local needed = window_ms * (1 - (limit - current) / previous)
    retry_after = math.max(1, math.ceil(needed - elapsed) + 1)
  else
    retry_after = 1
  end
end
return {allowed, limit, remaining, reset_at, retry_after}
"""


class RateLimitBackend(Protocol):
    async def evaluate(self, policy: Policy, subject: str) -> RateLimitDecision: ...

    async def close(self) -> None: ...


class RedisRateLimitBackend:
    """One isolated async Redis client/pool used only for rate limiting."""

    def __init__(self, settings: Settings) -> None:
        self._timeout = settings.rate_limit_redis_io_timeout_seconds
        self._prefix = settings.rate_limit_key_prefix
        self._environment = settings.environment
        self._client: aioredis.Redis[bytes] = cast(
            "aioredis.Redis[bytes]",
            aioredis.from_url(
                settings.redis_url,
                password=settings.redis_password.get_secret_value() or None,
                decode_responses=False,
                socket_timeout=self._timeout,
                socket_connect_timeout=self._timeout,
                max_connections=settings.rate_limit_redis_pool_size,
                retry_on_timeout=False,
            ),
        )
        self._fixed_sha: str | None = None
        self._sliding_sha: str | None = None

    def _base_key(self, policy: Policy, subject: str) -> str:
        return (
            f"{self._prefix}:{self._environment}:v1:{policy.name}:"
            f"{policy.dimension.value}:{subject_hash(policy.dimension, subject)}"
        )

    async def _load_script(self, script: str) -> str:
        sha = await self._client.script_load(script)  # type: ignore[no-untyped-call]
        if isinstance(sha, bytes):
            return sha.decode("ascii")
        if isinstance(sha, str):
            return sha
        raise RateLimitProtocolError("unexpected SCRIPT LOAD response")

    async def _run_script(
        self, *, script: str, sha: str | None, key: str, args: list[int | float]
    ) -> tuple[RateLimitDecision, str]:
        current_sha = sha or await self._load_script(script)
        result = await self._client.evalsha(  # type: ignore[no-untyped-call]
            current_sha, 1, key, *args
        )
        if not isinstance(result, list | tuple) or len(result) != 5:
            raise RateLimitProtocolError("unexpected rate-limit script response")
        try:
            decision = RateLimitDecision(
                allowed=int(result[0]) == 1,
                limit=int(result[1]),
                remaining=max(0, int(result[2])),
                reset_at_ms=int(result[3]),
                retry_after_ms=max(0, int(result[4])),
                policy_name="",
            )
        except (TypeError, ValueError, OverflowError) as exc:
            raise RateLimitProtocolError("invalid rate-limit script response") from exc
        return decision, current_sha

    async def evaluate(self, policy: Policy, subject: str) -> RateLimitDecision:
        key = self._base_key(policy, subject)
        if policy.algorithm is Algorithm.FIXED:
            script = _FIXED_WINDOW_LUA
            sha = self._fixed_sha
        else:
            script = _SLIDING_WINDOW_LUA
            sha = self._sliding_sha

        args: list[int | float] = [
            policy.window_seconds * 1000,
            policy.limit,
            _TTL_GRACE_MS,
        ]
        try:
            decision, current_sha = await self._run_script(
                script=script, sha=sha, key=key, args=args
            )
        except NoScriptError:
            # A missing script was never executed, so one reload-and-run is safe.
            current_sha = await self._load_script(script)
            decision, current_sha = await self._run_script(
                script=script, sha=current_sha, key=key, args=args
            )
        if policy.algorithm is Algorithm.FIXED:
            self._fixed_sha = current_sha
        else:
            self._sliding_sha = current_sha
        return RateLimitDecision(
            allowed=decision.allowed,
            limit=decision.limit,
            remaining=decision.remaining,
            reset_at_ms=decision.reset_at_ms,
            retry_after_ms=decision.retry_after_ms,
            policy_name=policy.name,
        )

    async def close(self) -> None:
        await self._client.aclose()  # type: ignore[attr-defined]


__all__ = ["RateLimitBackend", "RedisRateLimitBackend"]
