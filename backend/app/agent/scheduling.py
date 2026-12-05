"""Process-local user-level fair scheduling for pending Runs (Batch 03-B-C).

The scheduler owns a bounded rotation ring of user IDs and a shared claim
primitive used by both the Dispatcher and RecoveryService. It does not replace
PostgreSQL ownership: every selection is re-validated under the existing user
row lock and Run fence/lease checks by ``ExecutionRunRepository``.

Fairness scope:
- user-level round robin over users that are continuously eligible;
- FIFO (priority, created_at, Run id) inside one user;
- no cross-process or cross-restart fairness guarantee;
- a saturated, disabled, or task-less user leaves the ring naturally.
"""

from __future__ import annotations

import uuid
from collections import deque
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db_errors import is_contention_error
from app.repositories.execution_run import (
    MAX_PENDING_CANDIDATE_USERS,
    ClaimedRun,
    ExecutionRunRepository,
    PendingCandidate,
)

MAX_FAIR_SCHEDULING_ATTEMPTS = 8


@dataclass
class FairScheduler:
    """Bounded in-process round-robin state shared by Dispatcher and Recovery.

    The ring contains at most the users present in the current eligible
    candidate set, so it cannot grow with historical users. A successful claim
    moves the user to the tail; failed attempts leave the ring unchanged.
    """

    ring: deque[uuid.UUID] = field(default_factory=deque)
    successful_claims: int = 0
    last_user_id: uuid.UUID | None = None

    def sync(self, candidates: Sequence[PendingCandidate]) -> None:
        """Reconcile the ring with the current eligible user set.

        Users without an eligible candidate are removed; newly eligible users
        are appended in the repository's frozen priority/created_at order.
        """
        eligible_order = [candidate.user_id for candidate in candidates]
        eligible = set(eligible_order)
        self.ring = deque(user_id for user_id in self.ring if user_id in eligible)
        present = set(self.ring)
        for user_id in eligible_order:
            if user_id not in present:
                self.ring.append(user_id)
                present.add(user_id)

    def select(
        self,
        candidates: Sequence[PendingCandidate],
        *,
        exclude: Collection[uuid.UUID] = (),
    ) -> PendingCandidate | None:
        """Pick the first eligible candidate in rotation order."""
        by_user = {candidate.user_id: candidate for candidate in candidates}
        excluded = set(exclude)
        for user_id in self.ring:
            if user_id in excluded:
                continue
            candidate = by_user.get(user_id)
            if candidate is not None:
                return candidate
        # Defensive fallback: a candidate not yet observed is still selectable.
        for candidate in candidates:
            if candidate.user_id not in excluded:
                return candidate
        return None

    def record_success(self, user_id: uuid.UUID) -> None:
        """Advance rotation only after a committed successful claim."""
        self.successful_claims += 1
        self.last_user_id = user_id
        try:
            self.ring.remove(user_id)
        except ValueError:
            pass
        self.ring.append(user_id)

    def reset(self) -> None:
        self.ring.clear()
        self.last_user_id = None


async def claim_fair_pending(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    scheduler: FairScheduler,
    owner: str,
    ttl_seconds: int,
    max_user_concurrent: int,
    max_attempts: int = MAX_FAIR_SCHEDULING_ATTEMPTS,
    candidate_limit: int = MAX_PENDING_CANDIDATE_USERS,
) -> ClaimedRun | None:
    """Select and atomically claim one eligible Run with user-level rotation.

    Each attempt uses a fresh session/transaction. A candidate that becomes
    ineligible between selection and locking is skipped for this call (bounded),
    and the rotation is advanced only after ``COMMIT`` succeeds. If the commit
    outcome is uncertain the exception propagates and the fairness ring is not
    advanced; the existing lease/Recovery path owns any server-side claim.
    """
    excluded: set[uuid.UUID] = set()
    attempts = max(1, max_attempts)
    for _ in range(attempts):
        async with session_factory() as session:
            candidate: PendingCandidate | None = None
            commit_attempted = False
            try:
                repository = ExecutionRunRepository(session)
                candidates = await repository.list_pending_candidates(
                    max_user_concurrent=max_user_concurrent,
                    limit=candidate_limit,
                )
                scheduler.sync(candidates)
                candidate = scheduler.select(candidates, exclude=excluded)
                if candidate is None:
                    await session.rollback()
                    return None
                claimed = await repository.claim_pending_candidate(
                    candidate,
                    owner=owner,
                    ttl_seconds=ttl_seconds,
                    max_user_concurrent=max_user_concurrent,
                )
                if claimed is None:
                    await session.rollback()
                    excluded.add(candidate.user_id)
                    continue
                commit_attempted = True
                await session.commit()
                scheduler.record_success(claimed.user_id)
                return claimed
            except DBAPIError as exc:
                await session.rollback()
                # A lock/statement/deadlock timeout on a candidate is a failed
                # scheduling opportunity, not a lease loss. A timeout after a
                # COMMIT was issued is ambiguous and must propagate: the
                # server-side claim may exist and the rotation must not advance.
                if not commit_attempted and is_contention_error(exc):
                    if candidate is not None:
                        excluded.add(candidate.user_id)
                    continue
                raise
            except BaseException:
                await session.rollback()
                raise
    return None


__all__ = [
    "FairScheduler",
    "MAX_FAIR_SCHEDULING_ATTEMPTS",
    "claim_fair_pending",
]
