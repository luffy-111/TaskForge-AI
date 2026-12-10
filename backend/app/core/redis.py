"""Redis client wrapper used for readiness checks and future coordination."""

from __future__ import annotations

import redis.asyncio as aioredis

from app.core.config import Settings


class RedisClient:
    def __init__(self, settings: Settings) -> None:
        password = settings.redis_password.get_secret_value() or None
        # Annotation is a string (PEP 563); Redis is not subscriptable at runtime.
        self._client: aioredis.Redis[str] = aioredis.from_url(
            settings.redis_url,
            password=password,
            encoding="utf-8",
            decode_responses=True,
        )

    @property
    def client(self) -> aioredis.Redis[str]:
        return self._client

    async def check(self) -> None:
        await self._client.ping()

    async def close(self) -> None:
        await self._client.aclose()  # type: ignore[attr-defined]
