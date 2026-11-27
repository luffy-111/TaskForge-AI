"""Batch 03-A 真实 PostgreSQL 16 验收脚本（不调用真实模型）。

安全边界：
    1. 在现有 PostgreSQL 实例中创建唯一命名的临时数据库，执行 Alembic 迁移；
    2. 所有验收数据只存在于该临时数据库；
    3. 结束后删除临时数据库。不 TRUNCATE、不删除现有 taskforge 库的任何数据，
       因此不会影响其他项目或既有用户数据；
    4. 不加载千问 Provider、不发起任何外部网络请求、不打印数据库凭据。

用法：
    uv run python scripts/verify_batch03a_runtime.py
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path

# 以 `uv run python scripts/verify_batch03a_runtime.py` 执行时，确保可导入 app。
_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

import subprocess  # noqa: E402

from sqlalchemy import delete, func, select, text, update  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.agent.coordinator import ExecutionCoordinator  # noqa: E402
from app.agent.instance import get_instance_id  # noqa: E402
from app.agent.manager import (  # noqa: E402
    ExecutionContext,
    ExecutionManager,
    ExecutionOutcome,
)
from app.core.config import Settings  # noqa: E402
from app.core.database import Database  # noqa: E402
from app.models.execution_run import ExecutionRun  # noqa: E402
from app.models.task import Task  # noqa: E402
from app.models.task_event import TaskEvent  # noqa: E402
from app.models.user import User  # noqa: E402
from app.repositories.execution_run import (  # noqa: E402
    ClaimedRun,
    ExecutionRunRepository,
    LeaseFence,
)
from app.repositories.task import TaskRepository  # noqa: E402
from app.repositories.user import UserRepository  # noqa: E402
from app.services.run import RunStateService  # noqa: E402

MAX_USER_CONCURRENT = 3
MAX_PROCESS_SLOTS = 4
PRIORITY = -2147483648


@dataclass
class AcceptanceReport:
    checks: list[str] = field(default_factory=list)

    def ok(self, message: str) -> None:
        self.checks.append(message)
        print(f"PASS {message}")


@dataclass
class TrackingHandler:
    """记录并发度并短暂执行，用于验证进程槽位与用户级准入。"""

    delay_seconds: float = 0.3
    active_total: int = 0
    max_total: int = 0
    active_by_user: dict[uuid.UUID, int] = field(default_factory=dict)
    max_by_user: dict[uuid.UUID, int] = field(default_factory=dict)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def run(self, context: ExecutionContext) -> ExecutionOutcome:
        async with self._lock:
            self.active_total += 1
            self.max_total = max(self.max_total, self.active_total)
            current = self.active_by_user.get(context.user_id, 0) + 1
            self.active_by_user[context.user_id] = current
            self.max_by_user[context.user_id] = max(
                self.max_by_user.get(context.user_id, 0), current
            )
        try:
            await asyncio.sleep(self.delay_seconds)
        finally:
            async with self._lock:
                self.active_total -= 1
                self.active_by_user[context.user_id] -= 1
        return ExecutionOutcome(status="completed", final_answer="batch03a-ok")


class BlockingHandler:
    def __init__(self) -> None:
        self.started = asyncio.Event()

    async def run(self, context: ExecutionContext) -> ExecutionOutcome:
        self.started.set()
        await asyncio.Event().wait()
        return ExecutionOutcome(status="completed")


async def _wait_until(predicate, *, timeout_seconds: float = 15.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while True:
        value = predicate()
        if asyncio.iscoroutine(value):
            value = await value
        if value:
            return
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(0.02)


async def _seed_user_runs(
    sessions: async_sessionmaker[AsyncSession],
    *,
    count: int,
    objective_prefix: str,
) -> tuple[uuid.UUID, list[uuid.UUID], list[uuid.UUID]]:
    async with sessions() as session:
        user = await UserRepository(session).create(
            email=f"batch03a-{uuid.uuid4()}@example.invalid",
            password_hash="acceptance-only",
            nickname=None,
        )
        task_ids: list[uuid.UUID] = []
        run_ids: list[uuid.UUID] = []
        for index in range(count):
            task = await TaskRepository(session).create(
                user_id=user.id,
                objective=f"{objective_prefix}-{index}",
            )
            task.priority = PRIORITY + index
            run = await ExecutionRunRepository(session).create(
                task_id=task.id,
                run_number=1,
                thread_id=f"tf-{task.id}-{uuid.uuid4()}",
            )
            task_ids.append(task.id)
            run_ids.append(run.id)
        await session.commit()
        return user.id, task_ids, run_ids


async def _claim_one(
    sessions: async_sessionmaker[AsyncSession], *, owner: str, max_user_concurrent: int
) -> ClaimedRun | None:
    async with sessions() as session:
        claimed = await ExecutionRunRepository(session).claim_next_pending(
            owner=owner, ttl_seconds=6, max_user_concurrent=max_user_concurrent
        )
        await session.commit()
        return claimed


async def _run_dispatcher_acceptance(
    report: AcceptanceReport,
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    user_a, tasks_a, runs_a = await _seed_user_runs(
        sessions, count=4, objective_prefix="batch03a-a"
    )
    user_b, tasks_b, runs_b = await _seed_user_runs(
        sessions, count=1, objective_prefix="batch03a-b"
    )
    all_tasks = tasks_a + tasks_b
    all_runs = runs_a + runs_b

    handler = TrackingHandler()
    coordinator = ExecutionCoordinator(
        settings=settings,
        session_factory=sessions,
        handler=handler,
    )
    try:
        await coordinator.start()
        await _wait_until(
            lambda: handler.max_by_user.get(user_a, 0) >= MAX_USER_CONCURRENT,
            timeout_seconds=8,
        )
        report.ok("dispatcher: user admission reaches 3 without exceeding it")
        assert handler.max_by_user[user_a] <= MAX_USER_CONCURRENT
        await _wait_until(
            lambda: _all_tasks_completed(sessions, all_tasks),
            timeout_seconds=20,
        )
        report.ok("dispatcher: all 5 pending runs completed")
        assert handler.max_total <= MAX_PROCESS_SLOTS
        report.ok(f"dispatcher: process slots respected (max={handler.max_total})")

        async with sessions() as session:
            runs = (
                (await session.execute(select(ExecutionRun).where(ExecutionRun.id.in_(all_runs))))
                .scalars()
                .all()
            )
            assert len(runs) == 5
            for run in runs:
                assert run.status == "completed"
                assert run.execution_owner == coordinator.instance_id
                assert run.lease_generation == 1
                assert run.heartbeat_at is not None
                events = (
                    (
                        await session.execute(
                            select(TaskEvent.event_type)
                            .where(TaskEvent.run_id == run.id)
                            .order_by(TaskEvent.sequence_number)
                        )
                    )
                    .scalars()
                    .all()
                )
                assert list(events) == ["run_started", "run_completed"]
        report.ok("dispatcher: owner/generation/fencing and events persisted")
    finally:
        await coordinator.stop()
        async with sessions() as session:
            await session.execute(delete(User).where(User.id.in_([user_a, user_b])))
            await session.commit()


async def _all_tasks_completed(
    sessions: async_sessionmaker[AsyncSession], task_ids: list[uuid.UUID]
) -> bool:
    async with sessions() as session:
        result = await session.execute(
            select(func.count())
            .select_from(Task)
            .where(Task.id.in_(task_ids), Task.status == "completed")
        )
        return int(result.scalar_one()) == len(task_ids)


async def _run_heartbeat_and_shutdown_acceptance(
    report: AcceptanceReport,
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    user_id, _, run_ids = await _seed_user_runs(
        sessions, count=2, objective_prefix="batch03a-heartbeat"
    )
    run_id = run_ids[0]
    owner = get_instance_id()
    try:
        claimed = await _claim_one(sessions, owner=owner, max_user_concurrent=MAX_USER_CONCURRENT)
        assert claimed is not None and claimed.run_id == run_id

        # owner / generation 不匹配时不能续约。
        async with sessions() as session:
            repo = ExecutionRunRepository(session)
            assert not await repo.renew_lease(
                run_id,
                LeaseFence(owner="someone-else", generation=claimed.fence.generation),
                ttl_seconds=6,
            )
            assert not await repo.renew_lease(
                run_id,
                LeaseFence(owner=owner, generation=claimed.fence.generation + 1),
                ttl_seconds=6,
            )
            await session.commit()
        report.ok("lease: fencing rejects wrong owner and generation")

        handler = BlockingHandler()
        manager = ExecutionManager(
            session_factory=sessions,
            run_state=RunStateService(sessions),
            handler=handler,
            instance_id=owner,
            heartbeat_interval_seconds=0.1,
            lease_ttl_seconds=6,
        )
        record = await manager.start(claimed)
        assert record is not None
        await asyncio.wait_for(handler.started.wait(), timeout=5)

        async with sessions() as session:
            first = await session.get(ExecutionRun, run_id)
            assert first is not None and first.heartbeat_at is not None
            first_heartbeat = first.heartbeat_at
            first_expiry = first.lease_expires_at
        await asyncio.sleep(0.45)
        async with sessions() as session:
            second = await session.get(ExecutionRun, run_id)
            assert second is not None and second.heartbeat_at is not None
            assert second.heartbeat_at > first_heartbeat
            assert second.lease_expires_at is not None
            assert first_expiry is not None and second.lease_expires_at > first_expiry
        report.ok("heartbeat: DB heartbeat_at and lease_expires_at advance")

        await manager.shutdown(timeout_seconds=0.2)
        async with sessions() as session:
            after_shutdown = await session.get(ExecutionRun, run_id)
            assert after_shutdown is not None and after_shutdown.status == "running"
            assert after_shutdown.execution_owner == owner
            assert after_shutdown.lease_expires_at is not None
            failed = await _count_events(session, run_id, "run_failed")
            assert failed == 0
        report.ok("shutdown: non-terminal run kept, lease not released, no fake failure")

        # 过期租约可被接管，generation 单调递增；旧 fence 仍然无效。
        async with sessions() as session:
            await session.execute(
                update(ExecutionRun)
                .where(ExecutionRun.id == run_id)
                .values(lease_expires_at=func.now() - text("interval '1 hour'"))
            )
            takeover = await ExecutionRunRepository(session).acquire_lease(
                run_id, owner=owner, ttl_seconds=6
            )
            await session.commit()
        assert takeover is not None
        assert takeover.generation == claimed.fence.generation + 1
        async with sessions() as session:
            assert not await ExecutionRunRepository(session).renew_lease(
                run_id, claimed.fence, ttl_seconds=6
            )
            await session.commit()
        report.ok("lease: expired lease takeover increments generation and fences the old owner")

        # 第二个 Run 用于验证心跳丢失时只取消本地执行，不写 FAILED。
        second_claimed = await _claim_one(
            sessions, owner=owner, max_user_concurrent=MAX_USER_CONCURRENT
        )
        assert second_claimed is not None and second_claimed.run_id == run_ids[1]
        expired_handler = BlockingHandler()
        manager2 = ExecutionManager(
            session_factory=sessions,
            run_state=RunStateService(sessions),
            handler=expired_handler,
            instance_id=owner,
            heartbeat_interval_seconds=0.1,
            lease_ttl_seconds=6,
        )
        record2 = await manager2.start(second_claimed)
        assert record2 is not None
        await asyncio.wait_for(expired_handler.started.wait(), timeout=5)
        async with sessions() as session:
            await session.execute(
                update(ExecutionRun)
                .where(ExecutionRun.id == second_claimed.run_id)
                .values(lease_expires_at=func.now() - text("interval '1 second'"))
            )
            await session.commit()
        await _wait_until(
            lambda: second_claimed.run_id not in manager2.active_run_ids,
            timeout_seconds=5,
        )
        async with sessions() as session:
            lost = await session.get(ExecutionRun, second_claimed.run_id)
            assert lost is not None and lost.status == "running"
            assert await _count_events(session, second_claimed.run_id, "run_failed") == 0
        report.ok("lease loss: local execution cancelled without writing FAILED")
    finally:
        async with sessions() as session:
            await session.execute(delete(User).where(User.id == user_id))
            await session.commit()


async def _count_events(session: AsyncSession, run_id: uuid.UUID, event_type: str) -> int:
    result = await session.execute(
        select(func.count())
        .select_from(TaskEvent)
        .where(TaskEvent.run_id == run_id, TaskEvent.event_type == event_type)
    )
    return int(result.scalar_one())


async def _create_temp_database(settings: Settings) -> tuple[str, str]:
    url = make_url(settings.database_url)
    name = f"taskforge_03a_{uuid.uuid4().hex[:12]}"
    admin_url = url.set(database="postgres")
    temp_url = url.set(database=name)
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        await engine.dispose()
    return name, temp_url.render_as_string(hide_password=False)


async def _drop_temp_database(settings: Settings, name: str) -> None:
    url = make_url(settings.database_url).set(database="postgres")
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        await engine.dispose()


def _run_migrations(database_url: str) -> None:
    import os

    env = os.environ.copy()
    env["DATABASE_URL"] = database_url
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=_BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"alembic upgrade failed with exit code {result.returncode}")


async def main() -> int:
    base_settings = Settings()
    report = AcceptanceReport()
    temp_name: str | None = None
    database: Database | None = None
    try:
        temp_name, temp_url = await _create_temp_database(base_settings)
        print(f"INFO temporary database created: {temp_name}")
        _run_migrations(temp_url)
        print("INFO migrations applied to temporary database")

        settings = base_settings.model_copy(
            update={
                "database_url": temp_url,
                "runtime_enabled": True,
                "max_concurrent_tasks": MAX_PROCESS_SLOTS,
                "max_user_concurrent": MAX_USER_CONCURRENT,
                "lease_ttl_seconds": 6,
                "lease_heartbeat_seconds": 0.1,
                "dispatcher_interval_seconds": 0.02,
                "shutdown_timeout_seconds": 0.5,
            }
        )
        database = Database(settings)
        await database.check()
        report.ok(f"database: PostgreSQL reachable, version={(await _server_version(database))}")
        sessions = database.session_factory

        await _run_dispatcher_acceptance(report, sessions, settings)
        await _run_heartbeat_and_shutdown_acceptance(report, sessions, settings)
        report.ok(f"acceptance checks passed: {len(report.checks)}")
        return 0
    except Exception as exc:  # noqa: BLE001 - 验收脚本必须清晰失败
        print(f"FAIL {type(exc).__name__}: {exc}")
        return 1
    finally:
        if database is not None:
            await database.dispose()
        if temp_name is not None:
            await _drop_temp_database(base_settings, temp_name)
            print(f"INFO temporary database dropped: {temp_name}")


async def _server_version(database: Database) -> str:
    async with database.engine.connect() as conn:
        version = (await conn.execute(text("show server_version"))).scalar_one()
    return str(version)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
