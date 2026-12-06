"""Physical retention cleanup for expired Refresh Sessions (Phase 03-C C-B).

The service only deletes rows whose ``expires_at`` is strictly older than the
UTC cutoff. The minimum retention window is seven days after expiry, so a
caller can never configure a cutoff that removes a still-valid or recently
expired session. Deletion is a real ``DELETE`` (not a flag), executed in stable
``expires_at, id`` order with ``FOR UPDATE SKIP LOCKED`` and one short
transaction per bounded batch.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.refresh_session import RefreshSessionRepository

MIN_RETENTION_DAYS = 7
DEFAULT_BATCH_SIZE = 100
MAX_BATCH_SIZE = 1_000
DEFAULT_MAX_BATCHES = 10
MAX_MAX_BATCHES = 100
MAX_RETENTION_DAYS = 3_650


class RetentionConfigurationError(ValueError):
    """The requested retention bounds are outside the trusted policy."""


@dataclass(frozen=True, slots=True)
class RefreshSessionRetentionStats:
    cutoff: str
    retention_days: int
    dry_run: bool
    batch_size: int
    max_batches: int
    eligible_total: int
    batches: int
    deleted: int
    exhausted: bool

    def as_payload(self) -> dict[str, object]:
        return asdict(self)


class RefreshSessionRetentionService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.refresh_sessions = RefreshSessionRepository(session)

    async def run(
        self,
        *,
        apply: bool,
        retention_days: int = MIN_RETENTION_DAYS,
        batch_size: int = DEFAULT_BATCH_SIZE,
        max_batches: int = DEFAULT_MAX_BATCHES,
        now: datetime | None = None,
    ) -> RefreshSessionRetentionStats:
        if not MIN_RETENTION_DAYS <= retention_days <= MAX_RETENTION_DAYS:
            raise RetentionConfigurationError(
                f"retention_days must be between {MIN_RETENTION_DAYS} and {MAX_RETENTION_DAYS}"
            )
        if not 1 <= batch_size <= MAX_BATCH_SIZE:
            raise RetentionConfigurationError(f"batch_size must be between 1 and {MAX_BATCH_SIZE}")
        if not 1 <= max_batches <= MAX_MAX_BATCHES:
            raise RetentionConfigurationError(
                f"max_batches must be between 1 and {MAX_MAX_BATCHES}"
            )

        observed_at = (now or datetime.now(UTC)).astimezone(UTC)
        cutoff = observed_at - timedelta(days=retention_days)
        eligible_total = await self.refresh_sessions.count_expired_before(cutoff)

        if not apply:
            return RefreshSessionRetentionStats(
                cutoff=cutoff.isoformat(),
                retention_days=retention_days,
                dry_run=True,
                batch_size=batch_size,
                max_batches=max_batches,
                eligible_total=eligible_total,
                batches=0,
                deleted=0,
                exhausted=eligible_total == 0,
            )

        batches = 0
        deleted = 0
        previous_ids: set[uuid.UUID] | None = None
        while batches < max_batches:
            ids = await self.refresh_sessions.lock_expired_ids(cutoff, batch_size)
            if not ids:
                # A concurrent transaction may hold the remaining eligible rows.
                # Only report exhaustion when a fresh count confirms none remain.
                remaining = await self.refresh_sessions.count_expired_before(cutoff)
                await self.session.rollback()
                return RefreshSessionRetentionStats(
                    cutoff=cutoff.isoformat(),
                    retention_days=retention_days,
                    dry_run=False,
                    batch_size=batch_size,
                    max_batches=max_batches,
                    eligible_total=eligible_total,
                    batches=batches,
                    deleted=deleted,
                    exhausted=remaining == 0,
                )
            current = set(ids)
            if previous_ids is not None and current == previous_ids:
                # Defensive guard: SKIP LOCKED already prevents selecting rows
                # this transaction holds, but a driver anomaly must not lead to
                # an unbounded loop.
                await self.session.rollback()
                raise RuntimeError("retention batch made no progress")
            previous_ids = current
            deleted += await self.refresh_sessions.delete_ids(ids)
            batches += 1
            await self.session.commit()

        remaining = await self.refresh_sessions.count_expired_before(cutoff)
        await self.session.rollback()
        return RefreshSessionRetentionStats(
            cutoff=cutoff.isoformat(),
            retention_days=retention_days,
            dry_run=False,
            batch_size=batch_size,
            max_batches=max_batches,
            eligible_total=eligible_total,
            batches=batches,
            deleted=deleted,
            exhausted=remaining == 0,
        )


__all__ = [
    "DEFAULT_BATCH_SIZE",
    "DEFAULT_MAX_BATCHES",
    "MAX_BATCH_SIZE",
    "MAX_MAX_BATCHES",
    "MIN_RETENTION_DAYS",
    "RefreshSessionRetentionService",
    "RefreshSessionRetentionStats",
    "RetentionConfigurationError",
]
