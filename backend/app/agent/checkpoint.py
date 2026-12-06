"""Checkpoint infrastructure: independent psycopg pool and atomic fence writes.

The business database is accessed through SQLAlchemy/asyncpg. LangGraph's
PostgreSQL checkpointer speaks psycopg 3, so it gets its own pool and its own
connections. No connection, transaction or pool is shared between the two.

Execution-side checkpoint writes are only available through
``FencedAsyncPostgresSaver``: the lease fence check and the official saver write
run on one connection inside one explicit transaction, while a ``FOR UPDATE``
lock on the execution run serialises the write against lease takeover.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any

import psycopg
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    DeltaChannelHistory,
)
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.conninfo import make_conninfo
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool, PoolTimeout
from sqlalchemy.engine import make_url

from app.core.config import Settings
from app.repositories.execution_run import LeaseFence

logger = logging.getLogger(__name__)

CHECKPOINT_TABLES = (
    "checkpoints",
    "checkpoint_blobs",
    "checkpoint_writes",
    "checkpoint_migrations",
)
# Session-level advisory lock for setup(). Fixed key, documented in PHASE_02_DESIGN.
CHECKPOINT_SETUP_ADVISORY_LOCK = 0x54464B43  # "TFKC"
ALLOWED_LIBPQ_QUERY_PARAMS = frozenset(
    {
        "application_name",
        "channel_binding",
        "client_encoding",
        "connect_timeout",
        "gssencmode",
        "gsslib",
        "hostaddr",
        "keepalives",
        "keepalives_count",
        "keepalives_idle",
        "keepalives_interval",
        "options",
        "passfile",
        "requiressl",
        "service",
        "sslcert",
        "sslcrl",
        "sslkey",
        "sslpassword",
        "sslrootcert",
        "sslmode",
        "target_session_attrs",
        "tcp_user_timeout",
    }
)

Pool = AsyncConnectionPool[AsyncConnection[DictRow]]


class CheckpointError(RuntimeError):
    """Base class for checkpoint infrastructure failures."""


class CheckpointDisabledError(CheckpointError):
    pass


class CheckpointSchemaError(CheckpointError):
    pass


class CheckpointFenceError(CheckpointError):
    """The write was rejected because the execution fence is no longer valid."""


class CheckpointBusyError(CheckpointError):
    """A transient checkpoint resource failure; NOT evidence of a lost lease."""


class CheckpointThreadMismatchError(CheckpointError):
    pass


def build_libpq_conninfo(database_url: str) -> str:
    """Convert an asyncpg SQLAlchemy URL into a libpq conninfo string safely.

    Values are passed to ``make_conninfo`` separately so passwords containing
    ``@``, ``:``, ``/``, spaces or quotes are escaped by psycopg rather than by
    string substitution. Unsupported query parameters (for example asyncpg-only
    ``statement_cache_size``) are rejected instead of being silently forwarded.
    """
    url = make_url(database_url)
    if url.drivername not in {"postgresql+asyncpg", "postgresql", "postgres"}:
        raise ValueError(f"Unsupported database driver for checkpoint pool: {url.drivername}")

    query = {str(key): str(value) for key, value in url.query.items()}
    unknown = sorted(set(query) - ALLOWED_LIBPQ_QUERY_PARAMS)
    if unknown:
        raise ValueError(
            "Unsupported DATABASE_URL query parameters for the checkpoint pool: "
            + ", ".join(unknown)
        )

    params: dict[str, str] = dict(query)
    if url.host is not None:
        params["host"] = url.host
    if url.port is not None:
        params["port"] = str(url.port)
    if url.database:
        params["dbname"] = url.database
    if url.username:
        params["user"] = url.username
    if url.password is not None:
        params["password"] = url.password
    if "host" not in params and "hostaddr" not in params:
        raise ValueError("DATABASE_URL must include a host for the checkpoint pool")
    return make_conninfo(**params)


class FencedAsyncPostgresSaver(AsyncPostgresSaver):
    """Execution-side saver: fence verification and checkpoint writes are atomic.

    Only ``aput`` and ``aput_writes`` are allowed to mutate checkpoint state.
    Reads are restricted to the bound thread. Administrative and synchronous
    writes fail closed with ``PermissionError``.
    """

    def __init__(
        self,
        pool: Pool,
        *,
        run_id: uuid.UUID,
        thread_id: str,
        fence: LeaseFence,
        lock_timeout_seconds: int,
        statement_timeout_seconds: int,
        fence_hook: Callable[[], Any] | None = None,
    ) -> None:
        super().__init__(pool)
        self._pool = pool
        self._run_id = run_id
        self._thread_id = thread_id
        self._owner = fence.owner
        self._generation = fence.generation
        self._lock_timeout_seconds = int(lock_timeout_seconds)
        self._statement_timeout_seconds = int(statement_timeout_seconds)
        self._fence_hook = fence_hook

    # ---- read path: bound to one thread -----------------------------------
    @staticmethod
    def _config_thread(config: RunnableConfig | None) -> str:
        if config is None:
            raise CheckpointThreadMismatchError("A thread-bound config is required")
        thread_id = config.get("configurable", {}).get("thread_id")
        if not isinstance(thread_id, str) or not thread_id:
            raise CheckpointThreadMismatchError("Checkpoint config has no thread_id")
        return thread_id

    def _assert_thread(self, config: RunnableConfig | None) -> None:
        if self._config_thread(config) != self._thread_id:
            raise CheckpointThreadMismatchError(
                "Checkpoint thread is not the bound execution thread"
            )

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        self._assert_thread(config)
        try:
            return await super().aget_tuple(config)
        except (PoolTimeout, psycopg.OperationalError) as exc:
            raise CheckpointBusyError("Checkpoint read could not acquire a connection") from exc
        except (psycopg.errors.LockNotAvailable, psycopg.errors.QueryCanceled) as exc:
            raise CheckpointBusyError("Checkpoint read timed out") from exc

    async def aget(self, config: RunnableConfig) -> Checkpoint | None:
        self._assert_thread(config)
        try:
            return await super().aget(config)
        except (PoolTimeout, psycopg.OperationalError) as exc:
            raise CheckpointBusyError("Checkpoint read could not acquire a connection") from exc
        except (psycopg.errors.LockNotAvailable, psycopg.errors.QueryCanceled) as exc:
            raise CheckpointBusyError("Checkpoint read timed out") from exc

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        self._assert_thread(config)
        if before is not None:
            self._assert_thread(before)
        try:
            async for item in super().alist(config, filter=filter, before=before, limit=limit):
                yield item
        except (PoolTimeout, psycopg.OperationalError) as exc:
            raise CheckpointBusyError("Checkpoint list could not acquire a connection") from exc
        except (psycopg.errors.LockNotAvailable, psycopg.errors.QueryCanceled) as exc:
            raise CheckpointBusyError("Checkpoint list timed out") from exc

    async def aget_delta_channel_history(
        self, *, config: RunnableConfig, channels: Sequence[str]
    ) -> dict[str, DeltaChannelHistory]:
        self._assert_thread(config)
        try:
            result = await super().aget_delta_channel_history(
                config=config,
                channels=channels,
            )
        except (PoolTimeout, psycopg.OperationalError) as exc:
            raise CheckpointBusyError(
                "Checkpoint delta history read could not acquire a connection"
            ) from exc
        except (psycopg.errors.LockNotAvailable, psycopg.errors.QueryCanceled) as exc:
            raise CheckpointBusyError("Checkpoint delta history read timed out") from exc
        return dict(result)

    # ---- fenced write path -------------------------------------------------
    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        self._assert_thread(config)
        async with self._fence_transaction() as conn:
            writer = AsyncPostgresSaver(conn=conn, serde=self.serde)
            return await writer.aput(config, checkpoint, metadata, new_versions)

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        self._assert_thread(config)
        async with self._fence_transaction() as conn:
            writer = AsyncPostgresSaver(conn=conn, serde=self.serde)
            await writer.aput_writes(config, writes, task_id, task_path)

    @asynccontextmanager
    async def _fence_transaction(self) -> AsyncIterator[AsyncConnection[DictRow]]:
        try:
            async with self._pool.connection() as conn:
                try:
                    async with conn.transaction():
                        await conn.execute(
                            "SELECT set_config('lock_timeout', %s, true)",
                            (f"{self._lock_timeout_seconds}s",),
                        )
                        await conn.execute(
                            "SELECT set_config('statement_timeout', %s, true)",
                            (f"{self._statement_timeout_seconds}s",),
                        )
                        # Account gate first: disable holds users FOR UPDATE, so
                        # a committed disable cannot be followed by a checkpoint
                        # write, and this path never takes Run -> User.
                        user_row = await (
                            await conn.execute(
                                """
                                SELECT u.status AS user_status, u.deleted_at
                                FROM users u
                                JOIN tasks t ON t.user_id = u.id
                                JOIN execution_runs r ON r.task_id = t.id
                                WHERE r.id = %s
                                FOR SHARE OF u
                                """,
                                (self._run_id,),
                            )
                        ).fetchone()
                        if (
                            user_row is None
                            or user_row["user_status"] == "disabled"
                            or user_row["deleted_at"] is not None
                        ):
                            raise CheckpointFenceError(
                                "Account is disabled or deleted for checkpoint writes"
                            )
                        row = await (
                            await conn.execute(
                                """
                                SELECT execution_owner, lease_generation, status, thread_id,
                                       lease_expires_at
                                FROM execution_runs
                                WHERE id = %s
                                FOR UPDATE
                                """,
                                (self._run_id,),
                            )
                        ).fetchone()
                        # FOR UPDATE 已获得行锁；锁后的 clock_timestamp() 才是
                        # 有效的租约判断基准，事务开始时间 now() 可能早于锁等待。
                        clock_row = await (
                            await conn.execute("SELECT clock_timestamp() AS db_now")
                        ).fetchone()
                        if clock_row is None:
                            raise CheckpointFenceError("Unable to sample database time")
                        self._assert_fence_row(row, clock_row["db_now"])
                        if self._fence_hook is not None:
                            hook_result = self._fence_hook()
                            if asyncio.iscoroutine(hook_result):
                                await hook_result
                        yield conn
                except (
                    psycopg.errors.LockNotAvailable,
                    psycopg.errors.QueryCanceled,
                    psycopg.OperationalError,
                ) as exc:
                    raise CheckpointBusyError(
                        "Checkpoint write could not complete due to a transient resource wait"
                    ) from exc
        except PoolTimeout as exc:
            raise CheckpointBusyError("Checkpoint connection pool timed out") from exc
        except psycopg.OperationalError as exc:
            raise CheckpointBusyError("Checkpoint connection is unavailable") from exc

    def _assert_fence_row(self, row: dict[str, Any] | None, db_now: Any) -> None:
        if row is None:
            raise CheckpointFenceError("Execution run does not exist")
        if row["thread_id"] != self._thread_id:
            raise CheckpointFenceError("Execution run is bound to a different thread")
        if row["execution_owner"] != self._owner:
            raise CheckpointFenceError("Execution lease owner changed")
        if row["lease_generation"] != self._generation:
            raise CheckpointFenceError("Execution lease generation changed")
        if row["status"] not in {"running", "waiting_approval"}:
            raise CheckpointFenceError(f"Execution run is not active: {row['status']}")
        lease_expires_at = row["lease_expires_at"]
        if lease_expires_at is None or lease_expires_at <= db_now:
            raise CheckpointFenceError("Execution lease has expired")

    # ---- fail-closed administrative / synchronous writes -------------------
    def setup(self) -> Any:
        raise PermissionError("Checkpoint setup is not available on the fenced saver")

    def put(self, *args: Any, **kwargs: Any) -> Any:
        raise PermissionError("Synchronous checkpoint writes are forbidden")

    def put_writes(self, *args: Any, **kwargs: Any) -> Any:
        raise PermissionError("Synchronous checkpoint writes are forbidden")

    def delete_thread(self, *args: Any, **kwargs: Any) -> Any:
        raise PermissionError("Checkpoint deletion is not exposed to execution code")

    def delete_for_runs(self, *args: Any, **kwargs: Any) -> Any:
        raise PermissionError("Checkpoint deletion is not exposed to execution code")

    def copy_thread(self, *args: Any, **kwargs: Any) -> Any:
        raise PermissionError("Checkpoint copy is not exposed to execution code")

    def prune(self, *args: Any, **kwargs: Any) -> Any:
        raise PermissionError("Checkpoint pruning is not exposed to execution code")

    async def adelete_thread(self, thread_id: str) -> None:
        raise PermissionError("Checkpoint deletion is not exposed to execution code")

    async def adelete_for_runs(self, run_ids: Sequence[str]) -> None:
        raise PermissionError("Checkpoint deletion is not exposed to execution code")

    async def acopy_thread(self, source_thread_id: str, target_thread_id: str) -> None:
        raise PermissionError("Checkpoint copy is not exposed to execution code")

    async def aprune(self, thread_ids: Sequence[str], *, strategy: str = "keep_latest") -> None:
        raise PermissionError("Checkpoint pruning is not exposed to execution code")


class CheckpointManager:
    """Owns the independent psycopg pool; no connection is created at import time."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._pool: Pool | None = None

    @property
    def enabled(self) -> bool:
        return self.settings.checkpoint_enabled

    @property
    def pool(self) -> Pool:
        if self._pool is None:
            raise CheckpointDisabledError("CheckpointManager has not been started")
        return self._pool

    async def _configure_connection(self, conn: AsyncConnection[DictRow]) -> None:
        """Apply server-side statement and lock bounds to every pooled connection.

        These are session-level PostgreSQL settings, not Python-side timeouts.
        The fenced write path still applies tighter transaction-local settings;
        those overrides are reset on COMMIT/ROLLBACK while these defaults remain
        available for reads, schema checks and setup/advisory-lock waits.
        """
        statement_ms = max(1, int(self.settings.checkpoint_statement_timeout_seconds) * 1000)
        lock_ms = max(1, int(self.settings.checkpoint_lock_timeout_seconds) * 1000)
        await conn.execute(
            "SELECT set_config('statement_timeout', %s, false)",
            (f"{statement_ms}ms",),
        )
        await conn.execute(
            "SELECT set_config('lock_timeout', %s, false)",
            (f"{lock_ms}ms",),
        )

    async def start(self, *, verify: bool = True) -> None:
        if not self.enabled:
            return
        if self._pool is not None:
            return
        conninfo = build_libpq_conninfo(self.settings.database_url)
        pool: Pool = AsyncConnectionPool(
            conninfo=conninfo,
            min_size=self.settings.checkpoint_pool_min_size,
            max_size=self.settings.checkpoint_pool_max_size,
            open=False,
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
            },
            configure=self._configure_connection,
            timeout=self.settings.checkpoint_pool_timeout_seconds,
        )
        await pool.open(wait=True, timeout=self.settings.checkpoint_pool_timeout_seconds)
        self._pool = pool
        try:
            if self.settings.checkpoint_setup_on_startup:
                await self.setup()
            if verify:
                await self.check()
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            try:
                await pool.close(timeout=self.settings.checkpoint_pool_timeout_seconds)
            except Exception:  # noqa: BLE001 - shutdown must not hang or mask exit
                logger.warning("checkpoint_pool_close_failed")

    async def check(self) -> None:
        """Read-only schema check. Never executes DDL."""
        pool = self.pool
        try:
            async with pool.connection() as conn:
                for table in CHECKPOINT_TABLES:
                    row = await (
                        await conn.execute(
                            "SELECT to_regclass(%s) IS NOT NULL AS present",
                            (table,),
                        )
                    ).fetchone()
                    if not row or not row["present"]:
                        raise CheckpointSchemaError(
                            f"Checkpoint table '{table}' is missing; run "
                            "`python -m app.agent.checkpoint_cli setup` first"
                        )
                # A real table read makes the schema check participate in
                # relation-lock waits, so the pool-level lock_timeout applies.
                await conn.execute("SELECT 1 FROM checkpoints LIMIT 1")
        except (
            PoolTimeout,
            psycopg.errors.LockNotAvailable,
            psycopg.errors.QueryCanceled,
            psycopg.OperationalError,
        ) as exc:
            raise CheckpointBusyError(
                "Checkpoint schema check could not complete due to a transient resource wait"
            ) from exc

    async def setup(self) -> None:
        """Idempotent DDL through the official saver, serialised by advisory lock."""
        pool = self.pool
        try:
            async with pool.connection() as conn:
                await conn.execute("SELECT pg_advisory_lock(%s)", (CHECKPOINT_SETUP_ADVISORY_LOCK,))
                try:
                    saver = AsyncPostgresSaver(conn=conn)
                    await saver.setup()
                finally:
                    await conn.execute(
                        "SELECT pg_advisory_unlock(%s)", (CHECKPOINT_SETUP_ADVISORY_LOCK,)
                    )
        except (
            PoolTimeout,
            psycopg.errors.LockNotAvailable,
            psycopg.errors.QueryCanceled,
            psycopg.OperationalError,
        ) as exc:
            raise CheckpointBusyError(
                "Checkpoint setup could not complete due to a transient resource wait"
            ) from exc

    def fenced(
        self,
        *,
        run_id: uuid.UUID,
        thread_id: str,
        fence: LeaseFence,
        fence_hook: Callable[[], Any] | None = None,
    ) -> FencedAsyncPostgresSaver:
        return FencedAsyncPostgresSaver(
            self.pool,
            run_id=run_id,
            thread_id=thread_id,
            fence=fence,
            lock_timeout_seconds=self.settings.checkpoint_lock_timeout_seconds,
            statement_timeout_seconds=self.settings.checkpoint_statement_timeout_seconds,
            fence_hook=fence_hook,
        )

    def _raw_saver(self) -> AsyncPostgresSaver:
        """Private administrative access. Never expose through app.state."""
        return AsyncPostgresSaver(self.pool)

    async def delete_thread(self, thread_id: str) -> None:
        """Delete one thread through the official LangGraph saver API.

        Only the trusted maintenance CLI should call this after confirming the
        Run is terminal and past retention. The execution-side fenced saver
        deliberately has no delete capability.
        """
        await self._raw_saver().adelete_thread(thread_id)
