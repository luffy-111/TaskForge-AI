"""Real PostgreSQL multi-user fair scheduling tests (Batch 03-B-C)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.scheduling import FairScheduler, claim_fair_pending
from app.core.config import Settings
from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.repositories.execution_run import ExecutionRunRepository
from app.repositories.user import UserRepository
from app.schemas.task import TaskCreate
from app.services.task import TaskService
from tests.conftest import make_settings

BASE = datetime(2026, 1, 1, tzinfo=UTC)


async def _user(
    factory: async_sessionmaker[AsyncSession],
    *,
    status: str = "active",
) -> uuid.UUID:
    async with factory() as session:
        user = await UserRepository(session).create(
            email=f"fair-{uuid.uuid4().hex}@example.com",
            password_hash="not-used",
            nickname=None,
        )
        user.status = status
        await session.commit()
        return user.id


async def _seed(
    factory: async_sessionmaker[AsyncSession],
    *,
    user_id: uuid.UUID | None = None,
    count: int = 1,
    offset: int = 0,
    priority: int = 0,
    status: str = "active",
) -> tuple[uuid.UUID, list[uuid.UUID], list[uuid.UUID]]:
    """Seed pending Tasks/Runs with explicit, deterministic timestamps."""
    if user_id is None:
        user_id = await _user(factory, status=status)
    task_ids: list[uuid.UUID] = []
    run_ids: list[uuid.UUID] = []
    async with factory() as session:
        for index in range(count):
            created = BASE + timedelta(seconds=offset + index)
            task = Task(
                user_id=user_id,
                objective=f"fair-{offset}-{index}",
                status="pending",
                priority=priority,
                created_at=created,
                updated_at=created,
            )
            session.add(task)
            await session.flush()
            run = ExecutionRun(
                task_id=task.id,
                run_number=1,
                thread_id=f"tf-{task.id}-{uuid.uuid4()}",
                status="pending",
                created_at=created,
                updated_at=created,
            )
            session.add(run)
            await session.flush()
            task_ids.append(task.id)
            run_ids.append(run.id)
        await session.commit()
    return user_id, task_ids, run_ids


async def _claim(
    factory: async_sessionmaker[AsyncSession],
    scheduler: FairScheduler,
    *,
    cap: int = 10,
    owner: str = "fair-test",
):
    return await claim_fair_pending(
        session_factory=factory,
        scheduler=scheduler,
        owner=owner,
        ttl_seconds=60,
        max_user_concurrent=cap,
    )


async def _active_count(factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID) -> int:
    async with factory() as session:
        return await ExecutionRunRepository(session).count_active_for_user(user_id)


async def test_users_rotate_while_each_user_stays_fifo(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first, first_tasks, first_runs = await _seed(session_factory, count=3, offset=0)
    second, _second_tasks, second_runs = await _seed(session_factory, count=3, offset=10)
    third, _third_tasks, third_runs = await _seed(session_factory, count=3, offset=20)

    scheduler = FairScheduler()
    claims = [await _claim(session_factory, scheduler) for _ in range(9)]
    assert all(claimed is not None for claimed in claims)
    selected_users = [claimed.user_id for claimed in claims if claimed is not None]
    assert selected_users == [first, second, third, first, second, third, first, second, third]

    expected_by_user = {
        first: first_runs,
        second: second_runs,
        third: third_runs,
    }
    actual_by_user: dict[uuid.UUID, list[uuid.UUID]] = {first: [], second: [], third: []}
    for claimed in claims:
        assert claimed is not None
        actual_by_user[claimed.user_id].append(claimed.run_id)
    assert actual_by_user == expected_by_user


async def test_single_user_uses_its_own_capacity_without_waiting(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id, _tasks, _runs = await _seed(session_factory, count=5)
    scheduler = FairScheduler()

    claims = [await _claim(session_factory, scheduler, cap=3) for _ in range(4)]
    assert sum(1 for claimed in claims if claimed is not None) == 3
    assert claims[3] is None
    assert await _active_count(session_factory, user_id) == 3


async def test_saturated_earlier_users_do_not_block_later_eligible_user(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first, _first_tasks, _first_runs = await _seed(session_factory, count=3, offset=0)
    second, _second_tasks, _second_runs = await _seed(session_factory, count=3, offset=10)
    scheduler = FairScheduler()
    for _ in range(6):
        assert await _claim(session_factory, scheduler, cap=3) is not None
    assert await _active_count(session_factory, first) == 3
    assert await _active_count(session_factory, second) == 3

    # The globally earliest unclaimed candidates now belong to saturated users.
    await _seed(session_factory, user_id=first, count=1, offset=100)
    await _seed(session_factory, user_id=second, count=1, offset=101)
    third, _third_tasks, third_runs = await _seed(session_factory, count=1, offset=200)

    claimed = await _claim(session_factory, scheduler, cap=3)
    assert claimed is not None
    assert claimed.user_id == third
    assert claimed.run_id == third_runs[0]


async def test_new_user_enters_rotation_within_bounded_turns(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first, _first_tasks, _first_runs = await _seed(session_factory, count=5, offset=0)
    second, _second_tasks, _second_runs = await _seed(session_factory, count=5, offset=10)
    scheduler = FairScheduler()

    initial = [await _claim(session_factory, scheduler) for _ in range(4)]
    assert [item.user_id for item in initial if item is not None] == [
        first,
        second,
        first,
        second,
    ]

    third, _third_tasks, _third_runs = await _seed(session_factory, count=2, offset=20)
    next_claims = [await _claim(session_factory, scheduler) for _ in range(3)]
    assert next_claims[-1] is not None
    assert next_claims[-1].user_id == third


async def test_continuous_submission_does_not_reset_other_users_rotation(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first, _first_tasks, _first_runs = await _seed(session_factory, count=6, offset=0)
    second, _second_tasks, _second_runs = await _seed(session_factory, count=3, offset=10)
    third, _third_tasks, _third_runs = await _seed(session_factory, count=3, offset=20)
    scheduler = FairScheduler()

    claimed_users: list[uuid.UUID] = []
    for index in range(9):
        # The high-frequency user keeps replenishing older-looking backlog.
        if index % 3 == 0:
            await _seed(session_factory, user_id=first, count=1, offset=30 + index)
        claimed = await _claim(session_factory, scheduler)
        assert claimed is not None
        claimed_users.append(claimed.user_id)

    assert claimed_users == [first, second, third] * 3


async def test_concurrent_claims_respect_user_capacity_and_do_not_duplicate(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _first, _first_tasks, _first_runs = await _seed(session_factory, count=4, offset=0)
    _second, _second_tasks, _second_runs = await _seed(session_factory, count=4, offset=10)
    scheduler = FairScheduler()

    results = await asyncio.gather(
        *[_claim(session_factory, scheduler, cap=2, owner=f"worker-{i}") for i in range(8)],
        return_exceptions=True,
    )
    assert all(not isinstance(result, BaseException) for result in results)
    claimed = [result for result in results if result is not None]
    # A concurrent contender may exhaust its bounded attempts after its selected
    # user saturates; the Dispatcher's next work-conserving round must drain the
    # remaining capacity without duplicating a Run.
    for _ in range(4):
        extra = await _claim(session_factory, scheduler, cap=2, owner="drain")
        if extra is None:
            break
        claimed.append(extra)
    run_ids = [item.run_id for item in claimed]
    assert len(run_ids) == len(set(run_ids)) == 4
    assert len({item.user_id for item in claimed}) == 2

    async with session_factory() as session:
        rows = (await session.execute(select(ExecutionRun.task_id, ExecutionRun.id))).all()
    assert len(rows) == 8
    for user_id in {item.user_id for item in claimed}:
        assert await _active_count(session_factory, user_id) == 2


async def test_dispatcher_and_recovery_share_one_rotation_without_duplicates(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first, _first_tasks, first_runs = await _seed(session_factory, count=3, offset=0)
    second, _second_tasks, second_runs = await _seed(session_factory, count=3, offset=10)
    scheduler = FairScheduler()

    async def drain(owner: str):
        claimed = []
        while True:
            item = await _claim(session_factory, scheduler, cap=5, owner=owner)
            if item is None:
                return claimed
            claimed.append(item)

    results = await asyncio.gather(drain("dispatcher"), drain("recovery"))
    claimed = [item for batch in results for item in batch]
    run_ids = [item.run_id for item in claimed]
    assert len(run_ids) == len(set(run_ids)) == 6
    assert {first, second} <= {item.user_id for item in claimed}
    assert set(run_ids) == set(first_runs + second_runs)


async def test_same_run_has_one_winner_under_fair_claims(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _user_id, _tasks, runs = await _seed(session_factory, count=1)
    scheduler = FairScheduler()
    results = await asyncio.gather(
        _claim(session_factory, scheduler, owner="a"),
        _claim(session_factory, scheduler, owner="b"),
    )
    assert sum(1 for result in results if result is not None) == 1
    winner = next(result for result in results if result is not None)
    assert winner.run_id == runs[0]


async def test_candidate_cancelled_after_selection_is_not_claimed(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _user_id, _tasks, runs = await _seed(session_factory, count=1)
    async with session_factory() as session:
        repository = ExecutionRunRepository(session)
        candidates = await repository.list_pending_candidates(max_user_concurrent=3)
        assert [candidate.run_id for candidate in candidates] == runs
        async with session_factory() as other:
            await other.execute(
                update(ExecutionRun).where(ExecutionRun.id == runs[0]).values(status="cancelled")
            )
            await other.commit()
        assert (
            await repository.claim_pending_candidate(
                candidates[0],
                owner="fair-test",
                ttl_seconds=60,
                max_user_concurrent=3,
            )
            is None
        )
        await session.rollback()


async def test_user_capacity_recheck_after_selection(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id, _tasks, runs = await _seed(session_factory, count=4)
    async with session_factory() as session:
        repository = ExecutionRunRepository(session)
        candidates = await repository.list_pending_candidates(max_user_concurrent=3)
        assert candidates[0].run_id == runs[0]
        for run_id in runs[1:4]:
            await session.execute(
                update(ExecutionRun)
                .where(ExecutionRun.id == run_id)
                .values(
                    execution_owner="other",
                    lease_expires_at=func.clock_timestamp() + _interval(60),
                )
            )
        await session.commit()
        assert (
            await repository.claim_pending_candidate(
                candidates[0],
                owner="fair-test",
                ttl_seconds=60,
                max_user_concurrent=3,
            )
            is None
        )
        await session.rollback()
    assert await _active_count(session_factory, user_id) == 3


def _interval(seconds: int):
    return text("make_interval(secs => :seconds)").bindparams(seconds=seconds)


async def test_disabled_user_pending_is_skipped_without_deleting_history(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    disabled_user, _disabled_tasks, disabled_runs = await _seed(
        session_factory, count=1, status="disabled"
    )
    active_user, _active_tasks, active_runs = await _seed(session_factory, count=1, offset=10)
    scheduler = FairScheduler()

    claimed = await _claim(session_factory, scheduler, cap=3)
    assert claimed is not None
    assert claimed.user_id == active_user
    assert claimed.run_id == active_runs[0]

    async with session_factory() as session:
        disabled_run = await session.get(ExecutionRun, disabled_runs[0])
        assert disabled_run is not None
        assert disabled_run.status == "pending"
        assert disabled_run.execution_owner is None
        assert (
            await session.execute(
                select(func.count()).select_from(Task).where(Task.status == "pending")
            )
        ).scalar_one() == 2

    # The legacy single-candidate entry point also refuses disabled users.
    async with session_factory() as session:
        assert (
            await ExecutionRunRepository(session).claim_next_pending(
                owner="legacy",
                ttl_seconds=60,
                max_user_concurrent=3,
            )
            is None
        )


async def test_fair_claim_is_compatible_with_task_admission_locks(
    session_factory: async_sessionmaker[AsyncSession],
    migrated_db: str,
) -> None:
    claimant, _tasks, _runs = await _seed(session_factory, count=2, offset=0)
    creator = await _user(session_factory)
    settings: Settings = make_settings(migrated_db)
    scheduler = FairScheduler()

    async def create_task() -> bool:
        async with session_factory() as session:
            try:
                await TaskService(session, creator, settings).create(
                    TaskCreate(objective="concurrent admission"), None
                )
                await session.commit()
                return True
            except BaseException:
                await session.rollback()
                raise

    claim, created = await asyncio.wait_for(
        asyncio.gather(_claim(session_factory, scheduler, owner="fair"), create_task()),
        timeout=5.0,
    )
    assert created is True
    assert claim is not None
    async with session_factory() as session:
        pending = (
            await session.execute(
                select(func.count()).select_from(Task).where(Task.status == "pending")
            )
        ).scalar_one()
    assert pending >= 3
    assert claimant is not None


async def test_recreated_scheduler_resumes_from_database_state(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first, _first_tasks, first_runs = await _seed(session_factory, count=2, offset=0)
    second, _second_tasks, second_runs = await _seed(session_factory, count=2, offset=10)
    initial = FairScheduler()
    first_claim = await _claim(session_factory, initial)
    assert first_claim is not None
    assert first_claim.user_id == first

    restarted = FairScheduler()
    next_claim = await _claim(session_factory, restarted)
    assert next_claim is not None
    assert next_claim.user_id == first  # restart resumes deterministic priority order
    third_claim = await _claim(session_factory, restarted)
    assert third_claim is not None
    assert third_claim.user_id == second

    # Already leased Run is never re-offered, and the ring stays bounded.
    all_claimed = {first_claim.run_id, next_claim.run_id, third_claim.run_id}
    assert all_claimed <= set(first_runs + second_runs)
    assert len(restarted.ring) <= 2
