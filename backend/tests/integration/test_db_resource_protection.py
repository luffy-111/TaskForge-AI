"""Batch 03-B-D D1: PostgreSQL resource protection and admission budget.

All database behaviour is exercised against real pgserver PostgreSQL. The
isolation test creates an isolated database whose server default is deliberately
REPEATABLE READ, then proves the application business engine overrides it with
READ COMMITTED.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import httpx
import pytest
import pytest_asyncio
from jose import jwt
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.testclient import TestClient

from app.agent.scheduling import FairScheduler, claim_fair_pending
from app.core.admission import (
    ADMISSION_LOCK_NAMESPACE,
    GLOBAL_TASK_ADMISSION_KEY,
    begin_task_admission_budget,
)
from app.core.config import Settings
from app.core.database import Database
from app.core.db_errors import (
    extract_sqlstate,
    is_lock_timeout,
    is_pool_timeout,
    is_transient_database_error,
)
from app.core.exceptions import GlobalPendingLimitError, ServiceUnavailableError
from app.main import create_app
from app.models.conversation import Conversation
from app.models.execution_run import ExecutionRun
from app.models.message import Message
from app.models.task import Task
from app.repositories.conversation import ConversationRepository
from app.repositories.user import UserRepository
from app.schemas.task import TaskCreate
from app.services.conversation import ConversationService
from app.services.task import TaskService
from tests.conftest import BACKEND_DIR, TEST_SECRET, make_settings


def _raw(dsn: str) -> str:
    return dsn.replace("postgresql+asyncpg://", "postgresql://", 1)


async def _migrate(database_url: str) -> None:
    env = os.environ.copy()
    env["DATABASE_URL"] = database_url
    env["JWT_SECRET_KEY"] = TEST_SECRET
    env["ENVIRONMENT"] = "test"
    env["TASKFORGE_DISABLE_DOTENV"] = "1"
    result = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"alembic upgrade failed:\n{result.stdout}\n{result.stderr}")


@pytest_asyncio.fixture
async def repeatable_db(pg_uri: str) -> AsyncIterator[str]:
    """Isolated migrated database whose *server default* isolation is RR."""
    admin = await asyncpg.connect(_raw(pg_uri))
    name = f"tf_rr_{uuid.uuid4().hex[:12]}"
    await admin.execute(f'CREATE DATABASE "{name}"')
    await admin.execute(
        f"ALTER DATABASE \"{name}\" SET default_transaction_isolation TO 'repeatable read'"
    )
    database_url = make_url(pg_uri).set(database=name).render_as_string(hide_password=False)
    try:
        await _migrate(database_url)
        yield database_url
    finally:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


def _settings(db_url: str, **overrides: object) -> Settings:
    return make_settings(db_url, **overrides)


async def _user(factory: async_sessionmaker[AsyncSession], email: str) -> uuid.UUID:
    async with factory() as session:
        user = await UserRepository(session).create(
            email=email, password_hash="not-used", nickname=None
        )
        await session.commit()
        return user.id


async def _conversation(factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID) -> uuid.UUID:
    async with factory() as session:
        conversation = await ConversationRepository(session, user_id).create("c")
        await session.commit()
        return conversation.id


async def _task_and_run(
    factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID, objective: str
) -> tuple[uuid.UUID, uuid.UUID]:
    async with factory() as session:
        task = Task(user_id=user_id, objective=objective, status="pending")
        session.add(task)
        await session.flush()
        run = ExecutionRun(
            task_id=task.id,
            run_number=1,
            thread_id=f"tf-{task.id}-{uuid.uuid4()}",
            status="pending",
        )
        session.add(run)
        await session.flush()
        await session.commit()
        return task.id, run.id


async def _count(factory: async_sessionmaker[AsyncSession], model: Any) -> int:
    async with factory() as session:
        return int((await session.execute(select(func.count()).select_from(model))).scalar_one())


async def test_business_engine_forces_read_committed_and_bounded_timeouts(
    repeatable_db: str,
) -> None:
    settings = _settings(
        repeatable_db,
        database_pool_size=2,
        database_max_overflow=0,
        database_pool_timeout_seconds=3,
        database_statement_timeout_seconds=5,
        database_lock_timeout_seconds=2,
    )
    db = Database(settings)
    try:
        async with db.engine.connect() as conn:
            isolation = (await conn.execute(text("SHOW transaction_isolation"))).scalar_one()
            statement = (await conn.execute(text("SHOW statement_timeout"))).scalar_one()
            lock = (await conn.execute(text("SHOW lock_timeout"))).scalar_one()
        assert str(isolation).lower() == "read committed"
        assert statement == "5s"
        assert lock == "2s"
        assert db.engine.pool.size() == 2
        assert db.engine.pool._max_overflow == 0  # type: ignore[attr-defined]
        assert db.engine.pool._timeout == 3  # type: ignore[attr-defined]
    finally:
        await db.dispose()


async def test_global_admission_sees_committed_rows_under_repeatable_server_default(
    repeatable_db: str,
) -> None:
    # Correctness depends on READ COMMITTED statement snapshots after the
    # advisory lock wait. The database default is deliberately REPEATABLE READ.
    settings = _settings(
        repeatable_db,
        max_user_pending_tasks=2,
        max_global_pending_tasks=2,
    )
    db = Database(settings)
    users = [
        await _user(db.session_factory, f"rr-{index}-{uuid.uuid4().hex[:8]}@example.com")
        for index in range(4)
    ]

    async def create(user_id: uuid.UUID, index: int) -> tuple[uuid.UUID, bool]:
        async with db.session_factory() as session:
            try:
                task, created = await TaskService(session, user_id, settings).create(
                    TaskCreate(objective=f"rr-{index}"), None
                )
                await session.commit()
                return task.id, created
            except BaseException:
                await session.rollback()
                raise

    try:
        results = await asyncio.gather(
            *(create(user_id, index) for index, user_id in enumerate(users)),
            return_exceptions=True,
        )
        successes = [result for result in results if isinstance(result, tuple)]
        rejected = [result for result in results if isinstance(result, GlobalPendingLimitError)]
        assert len(successes) == 2, results
        assert len(rejected) == 2, results
        assert await _count(db.session_factory, Task) == 2
        assert await _count(db.session_factory, ExecutionRun) == 2
    finally:
        await db.dispose()


async def test_pool_exhaustion_is_bounded_and_classified(migrated_db: str) -> None:
    settings = _settings(
        migrated_db,
        database_pool_size=1,
        database_max_overflow=0,
        database_pool_timeout_seconds=0.3,
    )
    db = Database(settings)
    blocker = await db.engine.connect()
    try:
        started = time.monotonic()
        with pytest.raises(SQLAlchemyTimeoutError) as caught:
            async with db.session() as session:
                await session.execute(text("SELECT 1"))
        elapsed = time.monotonic() - started
        assert is_pool_timeout(caught.value)
        assert elapsed < 2.0
    finally:
        await blocker.close()
    async with db.session() as session:
        assert (await session.execute(text("SELECT 1"))).scalar_one() == 1
    await db.dispose()


async def test_statement_timeout_and_transaction_local_settings_do_not_leak(
    migrated_db: str,
) -> None:
    settings = _settings(
        migrated_db,
        database_pool_size=1,
        database_max_overflow=0,
        database_statement_timeout_seconds=2,
    )
    db = Database(settings)
    try:
        started = time.monotonic()
        with pytest.raises(DBAPIError) as caught:
            async with db.session() as session:
                await session.execute(text("SELECT set_config('statement_timeout', '50ms', true)"))
                await session.execute(text("SELECT pg_sleep(0.3)"))
        elapsed = time.monotonic() - started
        assert extract_sqlstate(caught.value) == "57014"
        assert elapsed < 1.5
        # Same one-connection pool: the next transaction must see the
        # connection default, not the aborted transaction's 50ms setting.
        async with db.session() as session:
            value = (await session.execute(text("SHOW statement_timeout"))).scalar_one()
            assert value == "2s"
            assert (await session.execute(text("SELECT 1"))).scalar_one() == 1
    finally:
        await db.dispose()


async def test_admission_budget_remaining_applies_after_locks(
    migrated_db: str, clean_db: None
) -> None:
    settings = _settings(
        migrated_db,
        database_pool_size=1,
        database_max_overflow=0,
        database_statement_timeout_seconds=5,
        database_lock_timeout_seconds=2,
    )
    db = Database(settings)
    try:
        async with db.session_factory() as session:
            await begin_task_admission_budget(
                session,
                total_seconds=0.3,
                default_lock_timeout_seconds=2,
                statement_timeout_seconds=5,
            )
            started = time.monotonic()
            with pytest.raises(DBAPIError) as caught:
                await session.execute(text("SELECT pg_sleep(1)"))
            assert extract_sqlstate(caught.value) == "57014"
            assert time.monotonic() - started < 1.5
            await session.rollback()
        assert await _count(db.session_factory, Task) == 0
    finally:
        await db.dispose()


async def test_user_row_lock_timeout_maps_to_503_and_rolls_back(
    migrated_db: str, clean_db: None
) -> None:
    settings = _settings(
        migrated_db,
        database_lock_timeout_seconds=0.2,
        task_admission_lock_timeout_seconds=0.2,
        task_admission_transaction_timeout_seconds=2,
    )
    db = Database(settings)
    user_id = await _user(db.session_factory, f"lock-{uuid.uuid4().hex[:8]}@example.com")
    try:
        async with db.engine.connect() as blocker:
            async with blocker.begin():
                await blocker.execute(
                    text("SELECT id FROM users WHERE id = :id FOR UPDATE"), {"id": user_id}
                )
                started = time.monotonic()
                with pytest.raises(ServiceUnavailableError):
                    async with db.session_factory() as session:
                        try:
                            await TaskService(session, user_id, settings).create(
                                TaskCreate(objective="blocked"), None
                            )
                            await session.commit()
                        except BaseException:
                            await session.rollback()
                            raise
                assert time.monotonic() - started < 2.0
        assert await _count(db.session_factory, Task) == 0
        # The transaction-scoped advisory lock and user lock are both released.
        async with db.session_factory() as session:
            task, created = await TaskService(session, user_id, settings).create(
                TaskCreate(objective="after-release"), None
            )
            await session.commit()
        assert created is True and task.objective == "after-release"
    finally:
        await db.dispose()


async def test_global_advisory_lock_wait_is_bounded_and_released(
    migrated_db: str, clean_db: None
) -> None:
    settings = _settings(
        migrated_db,
        database_lock_timeout_seconds=0.2,
        task_admission_lock_timeout_seconds=0.2,
        task_admission_transaction_timeout_seconds=2,
    )
    db = Database(settings)
    user_id = await _user(db.session_factory, f"advisory-{uuid.uuid4().hex[:8]}@example.com")
    try:
        async with db.engine.connect() as blocker:
            async with blocker.begin():
                await blocker.execute(
                    text("SELECT pg_advisory_xact_lock(:namespace, :key)"),
                    {
                        "namespace": ADMISSION_LOCK_NAMESPACE,
                        "key": GLOBAL_TASK_ADMISSION_KEY,
                    },
                )
                started = time.monotonic()
                with pytest.raises(ServiceUnavailableError):
                    async with db.session_factory() as session:
                        try:
                            await TaskService(session, user_id, settings).create(
                                TaskCreate(objective="advisory blocked"), None
                            )
                            await session.commit()
                        except BaseException:
                            await session.rollback()
                            raise
                assert time.monotonic() - started < 2.0
        assert await _count(db.session_factory, Task) == 0
        async with db.session_factory() as session:
            task, created = await TaskService(session, user_id, settings).create(
                TaskCreate(objective="after-advisory"), None
            )
            await session.commit()
        assert created is True
    finally:
        await db.dispose()


async def test_admission_budget_bounds_post_lock_write_and_rolls_back_all_rows(
    migrated_db: str, clean_db: None
) -> None:
    settings = _settings(
        migrated_db,
        database_lock_timeout_seconds=0.2,
        database_statement_timeout_seconds=5,
        task_admission_lock_timeout_seconds=2,
        task_admission_transaction_timeout_seconds=2,
    )
    db = Database(settings)
    user_id = await _user(db.session_factory, f"budget-{uuid.uuid4().hex[:8]}@example.com")
    conversation_id = await _conversation(db.session_factory, user_id)
    try:
        async with db.engine.connect() as blocker:
            async with blocker.begin():
                await blocker.execute(
                    text("SELECT id FROM conversations WHERE id = :id FOR UPDATE"),
                    {"id": conversation_id},
                )
                started = time.monotonic()
                with pytest.raises(DBAPIError) as caught:
                    async with db.session_factory() as session:
                        try:
                            await TaskService(session, user_id, settings).create(
                                TaskCreate(
                                    objective="message blocked", conversation_id=conversation_id
                                ),
                                None,
                            )
                            await session.commit()
                        except BaseException:
                            await session.rollback()
                            raise
                assert is_lock_timeout(caught.value)
                assert time.monotonic() - started < 2.0
        # Task, Run and Message writes all roll back together.
        assert await _count(db.session_factory, Task) == 0
        assert await _count(db.session_factory, ExecutionRun) == 0
        assert await _count(db.session_factory, Message) == 0
        async with db.session_factory() as session:
            task, created = await TaskService(session, user_id, settings).create(
                TaskCreate(objective="after-budget", conversation_id=conversation_id), None
            )
            await session.commit()
        assert created is True
    finally:
        await db.dispose()


async def test_conversation_user_lock_wait_is_bounded_and_mapped(
    migrated_db: str, clean_db: None
) -> None:
    settings = _settings(migrated_db, database_lock_timeout_seconds=0.2)
    db = Database(settings)
    user_id = await _user(db.session_factory, f"conv-{uuid.uuid4().hex[:8]}@example.com")
    try:
        async with db.engine.connect() as blocker:
            async with blocker.begin():
                await blocker.execute(
                    text("SELECT id FROM users WHERE id = :id FOR UPDATE"), {"id": user_id}
                )
                started = time.monotonic()
                with pytest.raises(ServiceUnavailableError):
                    async with db.session_factory() as session:
                        await ConversationService(session, user_id).create("blocked")
                assert time.monotonic() - started < 2.0
        assert await _count(db.session_factory, Conversation) == 0
    finally:
        await db.dispose()


async def test_dispatcher_lock_contention_skips_user_and_claims_another(
    migrated_db: str, clean_db: None
) -> None:
    settings = _settings(migrated_db, database_lock_timeout_seconds=0.2)
    db = Database(settings)
    first = await _user(db.session_factory, f"disp-a-{uuid.uuid4().hex[:8]}@example.com")
    second = await _user(db.session_factory, f"disp-b-{uuid.uuid4().hex[:8]}@example.com")
    await _task_and_run(db.session_factory, first, "a")
    _task_b, run_b = await _task_and_run(db.session_factory, second, "b")
    scheduler = FairScheduler()
    try:
        async with db.engine.connect() as blocker:
            async with blocker.begin():
                await blocker.execute(
                    text("SELECT id FROM users WHERE id = :id FOR UPDATE"), {"id": first}
                )
                started = time.monotonic()
                claimed = await claim_fair_pending(
                    session_factory=db.session_factory,
                    scheduler=scheduler,
                    owner="dispatcher-test",
                    ttl_seconds=60,
                    max_user_concurrent=3,
                    max_attempts=8,
                )
                assert time.monotonic() - started < 2.0
        assert claimed is not None and claimed.user_id == second
        assert claimed.run_id == run_b
        assert scheduler.successful_claims == 1
    finally:
        await db.dispose()


async def test_api_and_readiness_return_503_when_pool_is_exhausted(
    migrated_db: str, checkpoint_ready: str, clean_db: None
) -> None:
    now = datetime.now(UTC)
    settings = _settings(
        migrated_db,
        database_pool_size=1,
        database_max_overflow=0,
        database_pool_timeout_seconds=0.2,
        rate_limit_enabled=False,
    )
    token = jwt.encode(
        {
            "sub": str(uuid.uuid4()),
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=5)).timestamp()),
            "jti": str(uuid.uuid4()),
            "type": "access",
            "tv": 0,
        },
        settings.jwt_secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        blocker = await app.state.db.engine.connect()
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as client:
                started = time.monotonic()
                response = await client.get(
                    "/api/v1/tasks", headers={"Authorization": f"Bearer {token}"}
                )
                assert response.status_code == 503
                assert response.json()["code"] == 50301
                assert time.monotonic() - started < 2.0
                ready = await client.get("/health/ready")
                assert ready.status_code == 503
        finally:
            await blocker.close()


async def test_cancelled_session_releases_pool_for_next_request(migrated_db: str) -> None:
    settings = _settings(
        migrated_db,
        database_pool_size=1,
        database_max_overflow=0,
        database_pool_timeout_seconds=0.3,
        database_statement_timeout_seconds=30,
    )
    db = Database(settings)
    try:

        async def slow_query() -> None:
            async with db.session() as session:
                await session.execute(text("SELECT pg_sleep(10)"))

        task = asyncio.create_task(slow_query())
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        async with db.session() as session:
            assert (await session.execute(text("SELECT 1"))).scalar_one() == 1
    finally:
        await db.dispose()


async def test_terminated_connection_is_still_classified_as_transient(
    migrated_db: str,
) -> None:
    settings = _settings(
        migrated_db,
        database_pool_size=1,
        database_max_overflow=0,
        database_pool_timeout_seconds=0.3,
    )
    db = Database(settings)
    admin = await asyncpg.connect(_raw(migrated_db))
    try:
        async with db.engine.connect() as conn:
            pid = (await conn.execute(text("SELECT pg_backend_pid()"))).scalar_one()
            await admin.execute("SELECT pg_terminate_backend($1)", pid)
            with pytest.raises(DBAPIError) as caught:
                await conn.execute(text("SELECT 1"))
            assert caught.value.connection_invalidated is True
            assert is_transient_database_error(caught.value) is True
        # The pool discards the dead connection and can establish a new one.
        async with db.session() as session:
            assert (await session.execute(text("SELECT 1"))).scalar_one() == 1
    finally:
        await admin.close()
        await db.dispose()


async def test_api_returns_503_when_database_socket_is_refused() -> None:
    settings = make_settings(
        "postgresql+asyncpg://u:p@127.0.0.1:1/db",
        checkpoint_enabled=False,
        rate_limit_enabled=False,
        database_pool_timeout_seconds=3,
    )
    now = datetime.now(UTC)
    token = jwt.encode(
        {
            "sub": str(uuid.uuid4()),
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=5)).timestamp()),
            "jti": str(uuid.uuid4()),
            "type": "access",
            "tv": 0,
        },
        settings.jwt_secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            started = time.monotonic()
            response = await client.get(
                "/api/v1/tasks", headers={"Authorization": f"Bearer {token}"}
            )
            assert response.status_code == 503
            assert response.json()["code"] == 50301
            assert time.monotonic() - started < 5.0


@pytest.mark.parametrize(
    "kind",
    ["non_resource_operational", "context_value_error", "fake_sqlstate_operational"],
)
def test_api_non_transient_database_failures_are_500(kind: str) -> None:
    settings = make_settings(
        "postgresql+asyncpg://u:p@127.0.0.1:1/db",
        checkpoint_enabled=False,
        rate_limit_enabled=False,
    )
    app = create_app(settings)

    @app.get("/raise")
    async def raise_failure() -> None:
        if kind == "non_resource_operational":
            raise OperationalError(
                "SELECT 1",
                {},
                Exception("driver error without resource evidence"),
            )
        if kind == "fake_sqlstate_operational":

            class FakeDriverError(Exception):
                sqlstate = "55P03"

            raise OperationalError("SELECT 1", {}, FakeDriverError("application failure"))
        try:
            raise OperationalError("SELECT 1", {}, Exception("connection lost"))
        except OperationalError:
            raise ValueError("application bug") from None

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/raise")
    assert response.status_code == 500
    assert response.json()["code"] == 50001
