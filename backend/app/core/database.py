"""Async database engine, session factory and health probing."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings


class Database:
    """Owns the async engine. Connections are created lazily, never at import time."""

    def __init__(self, settings: Settings) -> None:
        self._pool_timeout_seconds = settings.database_pool_timeout_seconds
        # The business engine always uses READ COMMITTED. Batch 03-B-B's
        # post-advisory-lock COUNT relies on a fresh statement snapshot; we do
        # not depend on the PostgreSQL server default or on a pooled
        # connection inheriting an isolation level from an earlier use.
        #
        # statement_timeout/lock_timeout are connection-level defaults for the
        # business pool only. Alembic, the psycopg checkpoint pool and
        # administrative tooling keep their own bounded settings.
        connect_args: dict[str, Any] = {
            "timeout": settings.database_pool_timeout_seconds,
            "server_settings": {
                "statement_timeout": str(
                    max(1, round(settings.database_statement_timeout_seconds * 1000))
                ),
                "lock_timeout": str(max(1, round(settings.database_lock_timeout_seconds * 1000))),
            },
        }
        self._engine: AsyncEngine = create_async_engine(
            settings.database_url,
            pool_size=settings.database_pool_size,
            max_overflow=settings.database_max_overflow,
            pool_timeout=settings.database_pool_timeout_seconds,
            pool_pre_ping=True,
            isolation_level="READ COMMITTED",
            connect_args=connect_args,
            echo=settings.database_echo,
            future=True,
        )
        self._session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
            self._engine, expire_on_commit=False, class_=AsyncSession
        )

    @property
    def engine(self) -> AsyncEngine:
        return self._engine

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        """供后台 Runtime 组件共用的会话工厂。"""
        return self._session_factory

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """Transactional session scope. Callers decide commit points via get_db."""
        async with self._session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    async def check(self) -> None:
        """Bounded readiness probe; never waits indefinitely for a connection."""
        async with asyncio.timeout(self._pool_timeout_seconds):
            async with self._engine.connect() as conn:
                await conn.execute(text("SELECT 1"))

    async def dispose(self) -> None:
        await self._engine.dispose()
