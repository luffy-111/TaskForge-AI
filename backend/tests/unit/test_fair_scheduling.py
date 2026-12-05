"""Unit tests for the process-local user-level fair scheduler."""

from __future__ import annotations

import uuid

from app.agent.scheduling import FairScheduler
from app.repositories.execution_run import PendingCandidate


def _candidate(user_id: uuid.UUID) -> PendingCandidate:
    return PendingCandidate(
        run_id=uuid.uuid4(),
        task_id=uuid.uuid4(),
        user_id=user_id,
    )


def _three_users() -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, list[PendingCandidate]]:
    first, second, third = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    candidates = [
        _candidate(first),
        _candidate(second),
        _candidate(third),
    ]
    return first, second, third, candidates


def test_initial_order_follows_repository_priority_then_rotates() -> None:
    first, second, third, candidates = _three_users()
    scheduler = FairScheduler()
    scheduler.sync(candidates)

    claimed: list[uuid.UUID] = []
    for _ in range(6):
        selected = scheduler.select(candidates)
        assert selected is not None
        claimed.append(selected.user_id)
        scheduler.record_success(selected.user_id)

    assert claimed == [first, second, third, first, second, third]
    assert scheduler.successful_claims == 6


def test_failed_attempt_does_not_advance_rotation() -> None:
    first, second, third, candidates = _three_users()
    scheduler = FairScheduler()
    scheduler.sync(candidates)

    selected = scheduler.select(candidates)
    assert selected is not None and selected.user_id == first
    # A failed claim is not recorded; the next selection still offers first.
    again = scheduler.select(candidates)
    assert again is not None and again.user_id == first

    scheduler.record_success(first)
    assert scheduler.select(candidates).user_id == second  # type: ignore[union-attr]


def test_excluded_user_is_skipped_without_reordering() -> None:
    first, second, _third, candidates = _three_users()
    scheduler = FairScheduler()
    scheduler.sync(candidates)

    selected = scheduler.select(candidates, exclude={first})
    assert selected is not None and selected.user_id == second
    # Exclusion is per-attempt; the ring itself is unchanged.
    assert scheduler.select(candidates).user_id == first  # type: ignore[union-attr]


def test_new_user_joins_tail_and_gets_a_turn_within_ring_size() -> None:
    first, second, _third, candidates = _three_users()
    scheduler = FairScheduler()
    scheduler.sync(candidates[:2])
    scheduler.record_success(first)
    scheduler.record_success(second)

    third = uuid.uuid4()
    joined = [*candidates[:2], _candidate(third)]
    scheduler.sync(joined)

    seen: list[uuid.UUID] = []
    for _ in range(3):
        selected = scheduler.select(joined)
        assert selected is not None
        seen.append(selected.user_id)
        scheduler.record_success(selected.user_id)
    assert third in seen
    assert seen[0] == first  # existing rotation was not reset by the new user


def test_users_without_candidates_leave_the_ring() -> None:
    first, second, third, candidates = _three_users()
    scheduler = FairScheduler()
    scheduler.sync(candidates)
    assert len(scheduler.ring) == 3

    scheduler.sync(candidates[:1])
    assert list(scheduler.ring) == [first]

    # Re-eligible users re-enter at the tail, not at their old position.
    scheduler.sync(candidates)
    assert list(scheduler.ring)[-2:] == [second, third]
    assert len(scheduler.ring) == 3


def test_ring_is_bounded_by_current_candidate_users() -> None:
    users = [uuid.uuid4() for _ in range(20)]
    candidates = [_candidate(user) for user in users]
    scheduler = FairScheduler()
    scheduler.sync(candidates)
    assert len(scheduler.ring) == 20

    scheduler.sync(candidates[:3])
    assert len(scheduler.ring) == 3
    assert list(scheduler.ring) == [users[0], users[1], users[2]]


def test_duplicate_success_does_not_duplicate_ring_entries() -> None:
    first, _second, _third, candidates = _three_users()
    scheduler = FairScheduler()
    scheduler.sync(candidates)
    scheduler.record_success(first)
    scheduler.record_success(first)
    assert list(scheduler.ring).count(first) == 1
    assert scheduler.successful_claims == 2


def test_reset_clears_process_local_rotation() -> None:
    _first, _second, _third, candidates = _three_users()
    scheduler = FairScheduler()
    scheduler.sync(candidates)
    scheduler.record_success(scheduler.ring[0])
    scheduler.reset()
    assert list(scheduler.ring) == []
    assert scheduler.last_user_id is None
